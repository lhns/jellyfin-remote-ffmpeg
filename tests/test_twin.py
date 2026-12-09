"""Prefetch twin (README.md, "Prefetch twin"): a seeking job also runs a demux-only ffmpeg on its
input, bounded and never outliving the job."""
import os
import time
import unittest

from helpers import ShippingCase, SSH_DRAIN, SSH_ERR, X, Y


class Twin(ShippingCase):
    def test_twin_reads_the_jobs_input_and_streams_only(self):
        p = self.twin_job()
        self.assertEqual(p.wait(timeout=60), 0)
        self.wait_for(self.twin_started)
        self.assertEqual(self.twin("argv").split("\0"), [
            "-nostdin", "-v", "error", "-analyzeduration", "5M", "-probesize", "50M", "-f", "matroska",
            "-ss", "30", "-i", self.media(), "-map", "0:0", "-map", "0:1",
            "-c", "copy", "-t", "7", "-f", "null", "-"])
        self.assert_shipped_as_written()

    def test_twin_length_follows_hls_time(self):
        self.assertEqual(self.twin_job(ht="6").wait(timeout=60), 0)
        self.wait_for(self.twin_started)
        self.assertEqual(self.twin("argv").split("\0")[-5:-3], ["-t", "13"])

    def test_twin_quotes_paths(self):
        inp = self.media("a b's $HOME.mkv")
        self.assertEqual(self.twin_job(inp=inp).wait(timeout=60), 0)
        self.wait_for(self.twin_started)
        a = self.twin("argv").split("\0")
        self.assertEqual(a[a.index("-i") + 1], inp)

    def test_no_twin_without_input_seek(self):
        self.assert_no_twin(ss=())

    def test_no_twin_for_output_seek(self):
        self.assert_no_twin(ss=(), extra=self.TWIN_MAP + ("-ss", "30"))

    def test_no_twin_for_non_file_input(self):
        self.assert_no_twin(inp="file:" + self.d)  # a directory
        self.assert_no_twin(inp="http://x/a.mkv", name="y")

    def test_no_twin_for_filter_output_map(self):
        self.assert_no_twin(extra=("-filter_complex", "[0:0]scale[v]", "-map", "[v]", "-map", "0:1"))

    def test_no_twin_without_input_0_map(self):
        self.assert_no_twin(extra=("-map", "1:0", "-map", "-0:s"))

    def test_no_twin_without_integer_hls_time(self):
        self.assert_no_twin(ht="2.5")
        self.assert_no_twin(ht="", name="y")

    def test_no_twin_on_init_cache_hit(self):
        self.job(X, "a", extra=self.TWIN_MAP)
        self.job(Y, "b", extra=self.TWIN_MAP)
        self.assertTrue(self.replayed())
        self.assertFalse(self.twin_started())

    def test_twin_fds_are_dev_null(self):
        self.assertEqual(self.twin_job().wait(timeout=60), 0)
        self.wait_for(self.twin_started)
        fds = dict(x.split("=", 1) for x in self.twin("fds").split())
        self.assertEqual([fds.get(x) for x in "012"], ["/dev/null"] * 3)
        self.assertNotIn("5", fds)  # the main job's key pipe

    def test_twin_failure_and_output_leave_the_job_alone(self):
        p = self.twin_job(rc=3, twin_env={"FAKE_TWIN_RC": "1", "FAKE_TWIN_NOISE": "1"})
        self.assertEqual(p.wait(timeout=60), 3)
        self.assertTrue(self.twin_started())
        self.assertEqual(self.files(), sorted(os.listdir(self.copy)))
        self.assert_shipped_as_written()
        self.assert_worker_clean()

    def test_twin_ends_with_the_job(self):
        t = time.time()
        p = self.twin_job(twin_env={"FAKE_TWIN_SLEEP": "60"})
        self.assertEqual(p.wait(timeout=60), 0)
        self.assertLess(time.time() - t, 8)  # a running twin holds nothing open
        self.wait_for(self.twin_gone, timeout=3)
        self.assert_shipped_as_written()
        self.assert_worker_clean()

    def test_twin_ends_on_q(self):
        self.twin_stop("q", {"FAKE_TWIN_SLEEP": "60"})
        self.wait_for(self.twin_gone, timeout=3)
        self.assert_fake_gone()
        self.assert_worker_clean()

    def test_twin_ends_when_the_client_dies(self):
        self.twin_stop("kill", {"FAKE_TWIN_SLEEP": "60"})
        self.wait_for(self.twin_gone, timeout=3)
        self.assert_fake_gone()

    def test_twin_ignoring_term_dies_with_the_session_group(self):
        # The relay KILLs its process group 5 s after the TERM, before the twin's own 10 s bound.
        self.ssh = self.exe("ssh_drain", SSH_DRAIN)
        t = self.twin_stop("kill", {"FAKE_TWIN_SLEEP": "60", "FAKE_TWIN_NOTERM": "1"})
        self.wait_for(self.twin_gone, timeout=8)
        self.assertLess(time.time() - t, 7.5)

    def test_stopping_a_finished_twin_writes_nothing(self):
        # Long gone by the job's end, the twin's pid is no file in /proc. A shell message about that
        # would corrupt the records here and, after a stop, SIGPIPE the shipper before its cleanup.
        self.ssh = self.exe("ssh_err", SSH_ERR)
        self.assertEqual(self.twin_job(segments=3, delay=0.3).wait(timeout=60), 0)
        self.assertTrue(self.twin_started())
        self.assertEqual(self.files(), sorted(os.listdir(self.copy)))
        self.assert_shipped_as_written()
        self.assert_worker_clean()

    def test_twin_bounded(self):
        p = self.twin_job(segments=-1, delay=0.15, twin_env={"FAKE_TWIN_SLEEP": "60", "FAKE_TWIN_NOTERM": "1"})
        self.wait_for(self.twin_started)
        t = time.time()
        self.wait_for(self.twin_gone, timeout=12)
        self.assertGreater(time.time() - t, 8)
        self.assertIsNone(p.poll())  # the job runs on
        self.key(p, b"q\n")
        self.assertEqual(p.wait(timeout=30), 0)


if __name__ == "__main__":
    unittest.main()
