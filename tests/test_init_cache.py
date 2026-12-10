"""Init cache (README.md, "Init cache"): a position-0 fMP4 job replays the cached init and first
segments, and stores only whole segments."""
import os
import shutil
import time
import unittest

from helpers import ShippingCase, SSH_SLOW, X, Y


class InitCache(ShippingCase):
    def test_replay(self):
        self.job(X, "a")
        self.assert_entry(X, 3)
        self.job(Y, "b")
        self.assertTrue(self.replayed())
        self.assertTrue(self.ran(Y))  # ffmpeg still ran; its own 0, 1 and 2 were dropped
        self.assertEqual(self.content(self.t, Y + "2.mp4"), self.content(self.t, X + "2.mp4"))
        for n in ("3.mp4", ".m3u8"):
            self.assertEqual(self.content(self.t, Y + n), self.content(self.copy, Y + n))
        self.assertNotEqual(self.content(self.t, Y + "0.mp4"), self.content(self.copy, Y + "0.mp4"))
        self.assert_worker_clean()

    def test_depth_2_hit_upgrades_entry(self):
        self.job(X, "a", segments=3)  # segment 2 is the last: not known whole
        self.assert_entry(X, 2)
        self.job(Y, "a")  # replays 0 and 1; its own 2 is whole once 3 exists
        self.assertTrue(self.replayed())
        self.assert_entry(X, 3)

    def test_mismatch_on_depth_2_hit_is_not_rebuilt(self):
        self.job(X, "a", segments=3)
        self.assert_entry(X, 2)
        self.job(Y, "b", segments=5)  # its own 0 and 1 differ; its 2 would make depth 3
        self.assertTrue(self.replayed())
        self.assertEqual(self.entries(), [])

    def test_cut_segment_1_is_not_stored(self):
        # q while segment 1 is written: ffmpeg renames the cut segment into place. Segment 0 is
        # whole only if the cut 1 got shipped before the stop: depth 1 or nothing, never 2.
        self.stop_after_segment(0, delay=0.6, env={"FAKE_TRUNC": "1"})
        if self.entries():
            self.assert_entry(X, 1)

    def test_stop_after_segment_0_stores_depth_1(self):
        # A resume: Jellyfin stops its position-0 job once segment 0 is in place (N+1 links).
        probed = os.path.join(self.d, "probed")
        self.stop_after_segment(0, ("-g", "72"), delay=2, env={"FAKE_PROBED": probed})
        self.assertTrue(os.path.exists(probed))  # stored by the length check, not segment 1
        self.assert_entry(X, 1)
        # The next start replays init and segment 0 before ffmpeg writes any segment (paused),
        # then ffmpeg's own segment 1 follows and the job deepens the entry.
        p = self.start(segments=4, delay=0.5, name=Y, seed="a", inp=self.media(), extra=("-g", "72"))
        self.key(p, b"p")
        self.wait_for(lambda: Y + "0.mp4" in self.files())
        time.sleep(1)
        self.assertNotIn(Y + "1.mp4", self.files())
        self.assertEqual(self.triple(Y, depth=1), self.triple(X, self.copy, 1))
        self.key(p, b"u")
        self.assertEqual(p.wait(timeout=60), 0)
        self.assertEqual(self.content(self.t, Y + "1.mp4"), self.content(self.copy, Y + "1.mp4"))
        self.assert_worker_clean()
        self.assert_entry(Y, 3)  # X's init and 0, equal to Y's own, and Y's 1 and 2

    def test_depth_1_hit_upgrades_to_depth_2(self):
        self.job(X, "a", segments=2)  # segment 1 is the last: not known whole
        self.assert_entry(X, 1)
        self.job(Y, "a", segments=3)  # its own 1 is whole once 2 exists; its 2 is the last
        self.assertTrue(self.replayed())
        self.assert_entry(X, 2)

    def test_depth_1_hit_stopped_early_keeps_entry(self):
        self.job(X, "a", segments=1, extra=("-g", "72"))
        self.assert_entry(X, 1)
        self.stop_after_segment(0, ("-g", "72"), delay=2, name=Y)  # the replayed 0; nothing of its own
        self.assert_entry(X, 1)

    def test_no_downgrade_by_overtaken_miss(self):
        # A slow miss reaches segment 1 (depth 1 known) after a concurrent job of the same key
        # stored depth 3, then stops.
        slow = self.start(segments=-1, delay=3, name=Y, inp=self.media(), extra=("-g", "72"))
        self.wait_for(lambda: Y + "0.mp4" in self.files())
        fast = self.start(segments=4, delay=0.05, name=X, inp=self.media(), extra=("-g", "72"))
        self.assertEqual(fast.wait(timeout=60), 0)
        self.wait_for(lambda: [e[-2:] for e in self.entries()] == [".3"])
        self.assertNotIn(Y + "1.mp4", self.files())
        self.wait_for(lambda: Y + "1.mp4" in self.files())
        self.key(slow, b"q\n")
        self.assertEqual(slow.wait(timeout=30), 0)
        self.assert_worker_clean()
        self.assert_entry(X, 3)

    def test_mismatch_on_depth_1_hit_evicts(self):
        # Same init, other segments: only segment 0's compare can catch it.
        self.job(X, "a", segments=2)
        self.assert_entry(X, 1)
        # Segments slower than the sweep: segment 0 is taken long before its successor exists.
        p = self.start(segments=4, delay=0.4, name=Y, inp=self.media(), env={"FAKE_SEG_SEED": "z"})
        self.assertEqual(p.wait(timeout=60), 0)
        self.assert_worker_clean()
        self.assertEqual(self.content(self.t, Y + "-1.mp4"), self.content(self.t, X + "-1.mp4"))
        self.assertEqual(self.entries(), [])  # and not rebuilt from the job's own segments

    def test_mismatch_on_depth_3_hit_evicts(self):
        self.job(X, "a")
        self.assert_entry(X, 3)
        p = self.start(segments=5, delay=0.4, name=Y, inp=self.media(), env={"FAKE_SEG_SEED": "z"})
        self.assertEqual(p.wait(timeout=60), 0)
        self.assertEqual(self.entries(), [])

    def test_last_replayed_segment_without_successor_is_not_compared(self):
        # Its own copy may be cut: only a successor shows it whole.
        self.job(X, "a", segments=2)
        self.assert_entry(X, 1)
        self.job(Y, "a", segments=1, env={"FAKE_SEG_SEED": "z"})
        self.assertEqual(self.triple(Y, depth=1), self.triple(X, self.copy, 1))
        self.assert_entry(X, 1)

    def test_ffmpeg_starts_while_the_entry_ships(self):
        # Over a slow link the depth-3 replay takes seconds; ffmpeg must not wait for it, and its
        # own output must not overtake it.
        self.job(X, "a")
        entry = self.entry()
        self.ssh = self.exe("ssh_slow", SSH_SLOW)
        os.remove(os.path.join(self.d, "fake.pid"))  # the first job's
        p = self.start(segments=-1, delay=0.05, name=Y, seed="b", inp=self.media())
        self.wait_for(lambda: os.path.exists(os.path.join(self.d, "fake.pid")), 5)
        self.assertNotIn(Y + "2.mp4", self.files())  # the replay's last file is still on its way
        self.wait_for(lambda: Y + "2.mp4" in self.files(), 90)
        self.assertEqual(self.content(self.t, Y + "-1.mp4"), entry["i"])
        self.assertEqual(self.content(self.t, Y + "2.mp4"), entry["2"])
        self.key(p, b"q\n")
        self.assertEqual(p.wait(timeout=30), 0)
        self.assert_worker_clean()

    def test_stop_during_cut_segment_0_stores_nothing(self):
        self.stop_after_segment(-1, ("-g", "72"), delay=2, env={"FAKE_TRUNC": "1"})
        self.assertEqual(self.entries(), [])

    def test_one_whole_segment_stores_depth_1_with_keyframes(self):
        self.job(X, "a", segments=1, extra=("-g", "72"))
        self.assert_entry(X, 1)

    def test_short_segment_0_stores_nothing(self):
        self.job(X, "a", segments=1, extra=("-g", "72"), env={"FAKE_SHORT_LAST": "1"})
        self.assertEqual(self.entries(), [])

    def test_stop_after_segment_1_stores_verified(self):
        # A resume: Jellyfin stops the position-0 job right after segment 1, before segment 2
        # (slow segments: 2 is not done when the stop reaches the worker).
        probed = os.path.join(self.d, "probed")
        self.stop_after_segment(1, ("-g", "72"), delay=2, env={"FAKE_PROBED": probed})
        self.assertTrue(os.path.exists(probed))  # stored by the length check, not segment 2
        self.assert_entry(X, 2)
        self.job(Y, "a")
        self.assertTrue(self.replayed())

    # Stopped after segment 1: segment 0 is whole (its successor exists), segment 1 only by the
    # length check. Where that check does not apply or fails, the entry stays at depth 1.
    def test_stop_with_cut_segment_1_stores_depth_1(self):
        self.stop_after_segment(0, ("-g", "72"), delay=0.6, env={"FAKE_TRUNC": "1"})
        self.assert_entry(X, 1)

    def test_stop_without_forced_keyframes_stores_depth_1(self):
        self.stop_after_segment(1, (), delay=2)
        self.assert_entry(X, 1)

    def test_stop_with_long_gop_stores_depth_1(self):
        # -g 250 at -hls_time 3: a segment 3 s long need not end at a forced keyframe.
        self.stop_after_segment(1, ("-g", "250"), delay=2)
        self.assert_entry(X, 1)

    def test_stop_with_jellyfin_keyframe_expression_stores(self):
        self.stop_after_segment(1, ("-force_key_frames:0", "expr:gte(t,n_forced*3)"), delay=2)
        self.assert_entry(X, 2)

    def test_stop_with_other_keyframe_expression_stores_depth_1(self):
        self.stop_after_segment(1, ("-force_key_frames:0", "expr:gte(t,n_forced*10)"), delay=2)
        self.assert_entry(X, 1)

    def test_stop_with_slow_ffprobe_stays_bounded(self):
        # The relay KILLs 5 s after its TERM; settle must not run into that.
        self.assertLess(self.stop_after_segment(1, ("-g", "72"), 2, {"FAKE_PROBE_SLEEP": "10"}), 5)
        self.assert_entry(X, 1)

    def test_stop_of_video_copy_stores_depth_1(self):
        self.stop_after_segment(1, ("-g", "72", "-c:v", "copy"), delay=2)
        self.assert_entry(X, 1)

    def test_replay_matching_ffmpeg_keeps_entry(self):
        self.job(X, "a")
        self.job(Y, "a")
        self.assertEqual(len(self.entries()), 1)

    def test_replay_keeps_entry_when_own_segment_is_cut(self):
        # ffmpeg's own last segment is short: not comparable, so it cannot evict.
        self.job(X, "a")
        self.job(Y, "a", segments=2, env={"FAKE_SHORT_LAST": "1"})
        self.assertEqual(len(self.entries()), 1)

    def test_replay_differing_from_ffmpeg_evicts_entry(self):
        self.job(X, "a")
        self.job(Y, "b")
        self.assertTrue(self.replayed())
        self.assertEqual(self.entries(), [])

    def test_no_entry_for_one_segment(self):
        self.job(X, "a", segments=1)
        self.assertEqual(self.entries(), [])

    def test_two_segments_store_depth_1(self):
        self.job(X, "a", segments=2)
        self.assert_entry(X, 1)

    def test_two_whole_segments_store_with_keyframes(self):
        self.job(X, "a", segments=2, extra=("-g", "72"))
        self.assert_entry(X, 2)

    def test_short_segment_1_stores_depth_1(self):
        self.job(X, "a", segments=2, extra=("-g", "72"), env={"FAKE_SHORT_LAST": "1"})
        self.assert_entry(X, 1)

    def test_stale_staging_dir_not_reused(self):
        # Junk staging dirs for the PIDs a shipper may get next: none may leak into the entry.
        for pid in range(os.getpid(), os.getpid() + 400):
            os.makedirs(os.path.join(self.ic, ".%d" % pid))
            for n in ("i", "0", "1"):
                with open(os.path.join(self.ic, ".%d" % pid, n), "wb") as f:
                    f.write(b"junk")
        p = self.start(segments=4, delay=0.05, name=X, inp=self.media())
        self.assertEqual(p.wait(timeout=60), 0)
        self.wait_for(lambda: not [x for x in os.listdir(self.ship) if x != "init"])
        self.assert_entry(X, 3)

    def test_concurrent_misses_one_entry(self):
        ps = [self.start(segments=4, delay=0.05, name=n, seed=s, inp=self.media())
              for n, s in ((X, "a"), (Y, "b"))]
        for p in ps:
            self.assertEqual(p.wait(timeout=60), 0)
        self.assertIn(self.entry(), (self.triple(X, self.copy, 3), self.triple(Y, self.copy, 3)))

    def test_eviction_over_budget(self):
        for k, age in (("old1", 300), ("old2", 200), ("old3", 100)):
            os.makedirs(os.path.join(self.ic, k))
            with open(os.path.join(self.ic, k, "i"), "wb") as f:
                f.truncate(900 << 20)  # sparse: counted by apparent size
            os.utime(os.path.join(self.ic, k), (time.time() - age, time.time() - age))
        self.job(X, "a")
        self.wait_for(lambda: len(self.entries()) == 3)
        self.assertNotIn("old1", self.entries())
        self.assertIn("old3", self.entries())

    def test_eviction_during_replay(self):
        self.job(X, "a")
        (e,) = self.entries()
        self.ssh = self.exe("ssh_slow", SSH_SLOW)
        p = self.start(segments=3, delay=0.05, name=Y, seed="b", inp=self.media())
        self.wait_for(lambda: Y + ".ship" in self.files())
        shutil.rmtree(os.path.join(self.ic, e))
        self.assertEqual(p.wait(timeout=60), 0)
        self.assertTrue(self.replayed())

    def test_no_replay_with_ss(self):
        self.no_replay(ss=("-ss", "10"))
        self.assertEqual(len(self.entries()), 1)  # and nothing staged from the -ss job

    def test_no_replay_after_input_change(self):
        self.job(X, "a")
        os.utime(self.media()[5:], (1, 1))
        self.job(Y, "b")
        self.assertFalse(self.replayed())

    def test_no_replay_with_other_bitrate(self):
        self.job(X, "a", extra=("-b:v", "1M"))
        self.job(Y, "b", extra=("-b:v", "2M"))
        self.assertFalse(self.replayed())

    def test_no_replay_after_ffmpeg_change(self):
        self.job(X, "a")
        os.utime(os.path.join(self.d, "remote", "ffmpeg"), (1, 1))
        self.job(Y, "b")
        self.assertFalse(self.replayed())

    def test_no_cache_for_ts_or_non_file_input(self):
        self.job(X, "a", fmp4=False)
        self.job(Y, "b", inp="file:" + self.d)  # a directory
        self.assertEqual(self.entries(), [])

    def test_keys_before_ffmpeg_starts_reach_it(self):
        # Sent while the worker replays: they wait in the pipe until ffmpeg starts.
        self.job(X, "a")
        p = self.start(segments=-1, delay=0.05, name=Y, seed="b", inp=self.media())
        self.key(p, b"p")
        self.wait_for(lambda: Y + "2.mp4" in self.files())  # the depth-3 replay's last file
        time.sleep(2)
        self.assertNotIn(Y + "3.mp4", self.files())
        self.key(p, b"u")
        self.wait_for(lambda: Y + "3.mp4" in self.files())
        self.key(p, b"q\n")
        self.assertEqual(p.wait(timeout=30), 0)

    def test_q_during_replay(self):
        self.job(X, "a")
        entry = self.entry()
        self.ssh = self.exe("ssh_slow", SSH_SLOW)
        p = self.start(segments=-1, delay=0.05, name=Y, seed="b", inp=self.media())
        self.wait_for(lambda: Y + ".ship" in self.files())
        self.key(p, b"q\n")
        t = time.time()
        self.assertEqual(p.wait(timeout=30), 0)
        self.assertLess(time.time() - t, 1)
        self.assert_quiet(3)
        names = [f for f in self.files() if f.startswith(Y)]
        self.assertNotIn(Y + ".ship", names)
        self.assertNotIn(Y + "2.mp4", names)
        for n in names:  # whatever landed is a whole replayed file
            self.assertIn(self.content(self.t, n), entry.values())
        self.assert_fake_gone()
        self.assert_worker_clean()
        self.assertEqual(self.entry(), entry)


if __name__ == "__main__":
    unittest.main()
