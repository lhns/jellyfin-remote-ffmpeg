"""Segment shipping (README.md, "Segment shipping"): ordering, stops, restarts, keys, and stops
with the session's stdout and stderr gone."""
import os
import shutil
import signal
import time
import unittest

from helpers import ShippingCase, SSH_ERR, SSH_SLOW, SSH_SLOW_ERR, X, Y


class Shipping(ShippingCase):
    def test_natural_end_fmp4(self):
        p = self.start(segments=5, delay=0.05, rc=3)
        self.assertEqual(p.wait(timeout=60), 3)
        # Present when the PID exits, identical to what ffmpeg wrote, nothing else.
        self.assertEqual(self.files(), sorted(os.listdir(self.copy)))
        self.assertEqual(len(self.segments()), 5)
        self.assert_shipped_as_written()
        self.assert_worker_clean()

    def test_natural_end_ts(self):
        p = self.start(segments=3, delay=0.05, fmp4=False)
        self.assertEqual(p.wait(timeout=60), 0)
        self.assertEqual(self.files(), ["x.m3u8", "x0.ts", "x1.ts", "x2.ts"])
        self.assert_shipped_as_written()

    def test_worker_writes_only_its_own_dir(self):
        self.start(segments=1).wait(timeout=60)
        with open(os.path.join(self.d, "fake.argv")) as f:
            a = f.read().split("\0")
        out = os.path.join(self.ship, "")
        self.assertTrue(a[-1].startswith(out) and a[-1].endswith("/out/x.m3u8"), a[-1])
        seg = a[a.index("-hls_segment_filename") + 1]
        self.assertTrue(seg.startswith(out) and seg.endswith("/out/x%d.mp4"), seg)
        self.assertEqual(a[a.index("-hls_flags") + 1], "temp_file")
        self.assertEqual(a[a.index("-i") + 1], "file:/media/a.mkv")
        self.assertEqual(a[a.index("-hls_fmp4_init_filename") + 1], "x-1.mp4")

    def test_q_mid_stream(self):
        self.assertEqual(self.stop_mid_stream("q"), 0)
        # No tail: ffmpeg's final playlist, written after its last segment, never arrives.
        self.assertNotIn("x.m3u8", self.files())
        self.assertNotIn("x.ship", self.files())
        self.assert_shipped_as_written()

    def test_q_during_transfer(self):
        self.ssh = self.exe("ssh_slow", SSH_SLOW)
        p = self.start(segments=-1, delay=0.2)
        self.wait_for(lambda: len(self.segments()) >= 1 and "x.ship" in self.files())
        self.key(p, b"q\n")
        t = time.time()
        self.assertEqual(p.wait(timeout=30), 0)
        self.assertLess(time.time() - t, 1)
        self.assert_quiet(3)
        self.assertNotIn("x.ship", self.files())
        self.assert_shipped_as_written()
        self.assert_fake_gone()
        self.assert_worker_clean()

    def test_q_at_launch(self):
        # Before the receiver handles it, a q takes the slow path: ffmpeg ends, the tail ships.
        p = self.start(segments=-1, delay=0.05)
        self.key(p, b"q\n")
        self.assertEqual(p.wait(timeout=30), 0)
        self.assertNotIn("x.ship", self.files())
        self.assert_shipped_as_written()
        self.assert_fake_gone()

    def test_sigkill_mid_stream(self):
        self.assertEqual(self.stop_mid_stream("kill"), -signal.SIGKILL)
        # A kill during a transfer leaves x.ship (README, "Segment shipping"); all else is whole.
        for f in self.files():
            if f != "x.ship":
                self.assertEqual(self.content(self.t, f), self.content(self.copy, f), f)

    def test_shipper_failure_ends_ffmpeg(self):
        p = self.start(segments=-1, delay=0.15)
        self.wait_for(lambda: len(self.segments()) >= 2)
        shutil.rmtree(self.ship)
        self.assertNotEqual(p.wait(timeout=30), 0)
        self.assert_fake_gone()
        self.assertNotIn("x.ship", self.files())

    def test_restart_after_q_same_name(self):
        self.restart_same_name("q")

    def test_restart_after_kill_same_name(self):
        self.restart_same_name("kill")

    def test_pause_resume(self):
        p = self.start(segments=-1, delay=0.1)
        self.wait_for(lambda: len(self.segments()) >= 2)
        self.key(p, b"p")
        self.wait_for(lambda: os.path.exists(os.path.join(self.d, "fake.paused")))
        n = len([f for f in os.listdir(self.copy) if f.startswith("x") and f != "x-1.mp4"])
        self.wait_for(lambda: len(self.segments()) == n)  # all it wrote before the pause
        time.sleep(1.5)
        self.assertEqual(len(self.segments()), n)
        self.key(p, b"u")
        self.wait_for(lambda: len(self.segments()) > n + 1)
        self.key(p, b"q\n")
        self.assertEqual(p.wait(timeout=30), 0)

    def test_broken_stdio_stop_position_0(self):
        self.ssh = self.exe("ssh_err", SSH_ERR)
        self.stop_mid_stream("q")

    def test_broken_stdio_stop_position_0_settles(self):
        self.ssh = self.exe("ssh_err", SSH_ERR)
        probed = os.path.join(self.d, "probed")
        self.stop_after_segment(1, ("-g", "72"), env={"FAKE_PROBED": probed})
        self.assertTrue(os.path.exists(probed))
        self.assert_entry(X, 2)

    def test_broken_stdio_stop_with_twin(self):
        self.ssh = self.exe("ssh_err", SSH_ERR)
        self.twin_stop("q", {"FAKE_TWIN_SLEEP": "60"})
        self.wait_for(self.twin_gone, timeout=3)
        self.assert_fake_gone()
        self.assert_worker_clean()

    def test_broken_stdio_stop_during_replay(self):
        self.job(X, "a")
        entry = self.entry()
        self.ssh = self.exe("ssh_slow_err", SSH_SLOW_ERR)
        p = self.start(segments=-1, delay=0.05, name=Y, seed="b", inp=self.media())
        self.wait_for(lambda: Y + ".ship" in self.files())
        self.key(p, b"q\n")
        self.assertEqual(p.wait(timeout=30), 0)
        self.assert_fake_gone()
        self.assert_worker_clean()
        self.assertEqual(self.entry(), entry)

    def test_broken_stdio_stop_after_replay_settles(self):
        # A depth-2 hit stopped after its own segment 2: only settle can make the entry depth 3.
        self.job(X, "a", segments=3, extra=("-g", "72"), env={"FAKE_SHORT_LAST": "1"})
        self.assert_entry(X, 2)
        self.ssh = self.exe("ssh_err", SSH_ERR)
        p = self.start(segments=-1, delay=1.5, name=Y, seed="a", inp=self.media(), extra=("-g", "72"))
        self.wait_for(lambda: Y + "2.mp4" in self.files())
        self.key(p, b"q\n")
        self.assertEqual(p.wait(timeout=30), 0)
        self.assert_fake_gone()
        self.assert_worker_clean()
        self.assertNotIn(Y + "3.mp4", self.files())
        self.assert_entry(Y, 3)


if __name__ == "__main__":
    unittest.main()
