"""N+1 links (README.md, "N+1 links")."""
import os
import signal
import subprocess
import time
import unittest

from helpers import ShippingCase, X, Y


class Links(ShippingCase):
    def test_links_play_to_end_fmp4(self):
        self.play_to_end(True, "mp4")

    def test_links_play_to_end_ts(self):
        self.play_to_end(False, "ts")

    def test_links_skipped_number_leaves_no_stray_link(self):
        done = self.sampler()
        self.assertEqual(self.start(segments=4, delay=0.15, env={"FAKE_STEP": "2"}).wait(timeout=60), 0)
        self.assertEqual(self.links(), [])
        for ln, _ in done():
            self.assertLessEqual(len(ln), 1, ln)

    def test_links_q(self):
        self.stop_linked("q")

    def test_links_term(self):
        self.stop_linked("term")

    def test_links_ffmpeg_killed(self):
        self.stop_linked("ffmpeg")

    def test_links_worker_lost(self):
        self.stop_linked("worker")

    def test_links_receiver_sigkill(self):
        # The link outlives a SIGKILLed receiver (a 404 meanwhile); the wrapper's feed removes it.
        p = self.linked_job()
        os.kill(p.pid, signal.SIGKILL)
        p.wait(timeout=30)
        self.wait_for(lambda: not self.links(), timeout=4)
        self.assert_fake_gone()
        self.assert_quiet(2)
        self.assert_shipped_as_written()

    def test_links_receiver_sigkill_with_closed_stdio(self):
        # Jellyfin gone too: the feeder must remove the link with no stdout or stderr to write to.
        p = self.start(segments=-1, delay=0.15, stdio=subprocess.PIPE)
        p.stdout.close()
        p.stderr.close()
        self.wait_for(lambda: len(self.segments()) >= 3 and self.links())
        os.kill(p.pid, signal.SIGKILL)
        p.wait(timeout=30)
        self.wait_for(lambda: not self.links(), timeout=4)
        self.assert_fake_gone()

    def test_links_never_replaces_or_removes_a_real_file(self):
        # A restart below an old job's segments: x3 is real and stays.
        with open(os.path.join(self.t, "x3.mp4"), "wb") as f:
            f.write(b"old job")
        self.assertEqual(self.start(segments=3, delay=0.1).wait(timeout=60), 0)
        time.sleep(1.5)
        self.assertFalse(os.path.islink(os.path.join(self.t, "x3.mp4")))
        self.assertEqual(self.content(self.t, "x3.mp4"), b"old job")
        self.assertEqual(self.links(), [])

    def test_links_restart_same_name(self):
        # Stale links at this name: a SIGKILLed job's form goes, a foreign link stays.
        os.symlink("/dev/null/ffmpeg-wrapper-1-2.3", os.path.join(self.t, "x50.mp4"))
        os.symlink("/elsewhere", os.path.join(self.t, "x60.mp4"))
        os.symlink("/dev/null/ffmpeg-wrapper-1-2.3", os.path.join(self.t, "y7.mp4"))
        p = self.start(segments=2, delay=0.3, start=100)
        self.wait_for(lambda: not os.path.lexists(os.path.join(self.t, "x50.mp4")), timeout=10)
        self.assertEqual(p.wait(timeout=60), 0)
        self.assertEqual(self.links(), ["x60.mp4", "y7.mp4"])

    def test_links_restart_at_the_linked_index(self):
        # A stop with N+1 linked, then a new job starting at N+1: its real segment replaces any link.
        a = self.linked_job()
        os.kill(a.pid, signal.SIGKILL)
        a.wait(timeout=30)
        k = int(self.links()[0][1:-4]) if self.links() else len(self.segments())
        b = self.start(segments=2, delay=0.05, start=k, seed="b")
        self.assertEqual(b.wait(timeout=60), 0)
        self.wait_for(lambda: not self.links(), timeout=4)
        n = "x%d.mp4" % k
        self.assertFalse(os.path.islink(os.path.join(self.t, n)))
        self.assertEqual(self.content(self.t, n), self.content(self.copy, n))

    def test_links_replay(self):
        self.job(X, "a")
        done = self.sampler()
        self.job(Y, "b")
        self.assertTrue(self.replayed())
        self.assertEqual(self.links(), [])
        self.assertIn(Y + "3.mp4", [f for ln, _ in done() for f in ln])  # after the replayed 2


if __name__ == "__main__":
    unittest.main()
