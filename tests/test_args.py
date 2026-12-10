"""ffmpeg-wrapper outside shipping: argument rewrites, the pre-flight and its fallback, stdout routing."""
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

from helpers import BASH, WRAPPER, write_exe

# Records argv, NUL-separated, to $OUT.
STUB = '#!/bin/sh\nprintf "%s\\0" "$@" > "$OUT"\n'
# The preflight (-version) succeeds without recording; the real call is recorded.
# A shipping call also gets the receiver's trailer, so it exits 0.
SSH_STUB = ('#!/bin/sh\ncase "$*" in *" -version") exit 0;; esac\nprintf "%s\\0" "$@" > "$OUT"\n'
            'case "$*" in *FFSHIP*) echo "FFSHIP X 0";; esac\n')

HLS = ["-analyzeduration", "200M", "-probesize", "1G", "-i", "file:/media/a.mkv",
       "-f", "hls", "-hls_time", "6", "/cache/transcodes/x.m3u8"]
HLS_REWRITTEN = ["-analyzeduration", "5M", "-probesize", "50M"] + HLS[4:]
REFUSED = b"ffmpeg-wrapper: GPU worker unreachable; not running a hardware transcode locally\n"
SEEK = ["-ss", "30", "-i", "file:/media/a.mkv", "-map", "0:0"]

# Like ssh, the pre-flight reads the caller's stdin unless given -n; the real call runs the remote
# command locally. The remote ffmpeg records the first two bytes its stdin delivers.
SSH_STDIN = ('#!/bin/sh\nfor a; do last=$a; done\n'
             'case "$last" in -version) case " $* " in *" -n "*) ;; *) head -c 2 >/dev/null;; esac; exit 0;; esac\n'
             'exec setsid -w sh -c "$last"\n')
KEYS_FFMPEG = '#!/bin/sh\ntimeout 5 head -c 2 >"$KEYS"\n'


@unittest.skipUnless(BASH, "needs bash")
class Wrapper(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        self.out = os.path.join(self.d, "out")
        self.ssh = self.stub("ssh", SSH_STUB)
        os.makedirs(os.path.join(self.d, "local"))
        for n in ("ffmpeg", "ffprobe"):
            self.stub(os.path.join("local", n), STUB)
            shutil.copy(WRAPPER, os.path.join(self.d, n))

    def stub(self, name, body):
        return write_exe(os.path.join(self.d, name), body)

    def env(self, remote=True, **kw):
        env = dict(os.environ, FFMPEG_SSH_BIN=self.ssh, FFMPEG_SSH_TMPDIR=os.path.join(self.d, "tmp"),
                   FFMPEG_SSH_LOCAL=os.path.join(self.d, "local"), FFMPEG_SSH_REMOTE="/remote")
        env.pop("FFMPEG_SSH_WORKER", None)
        if remote:
            env["FFMPEG_SSH_WORKER"] = "worker:22"
        env.update(kw)
        return env

    def run_wrapper(self, self_name, args, remote=True, ssh_up=True, raw=False):
        subprocess.run([BASH, os.path.join(self.d, self_name), *args], env=self.env(remote, OUT=self.out),
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
        with open(self.out, "rb") as f:
            got = f.read().decode().split("\0")[:-1]
        if remote and ssh_up:  # the remote command line is the last ssh argument
            if raw:
                return got[-1]
            got = shlex.split(got[-1])
            got = got[got.index("/remote/" + self_name) + 1:]
        return got

    def test_hls_transcode_rewritten(self):
        self.assertEqual(self.run_wrapper("ffmpeg", HLS), HLS_REWRITTEN)

    def test_hls_detected_by_playlist_name_only(self):
        args = [a for a in HLS if a not in ("-f", "hls")]
        self.assertEqual(self.run_wrapper("ffmpeg", args), [
            "-analyzeduration", "5M", "-probesize", "50M"] + args[4:])

    def test_m3u8_input_is_not_hls_output(self):
        args = ["-analyzeduration", "200M", "-probesize", "1G", "-i", "http://x/in.m3u8", "-f", "mp4", "/cache/o.mp4"]
        self.assertEqual(self.run_wrapper("ffmpeg", args), args)

    def test_ffprobe_unchanged(self):
        args = ["-analyzeduration", "200M", "-probesize", "1G", "-print_format", "json", "/media/a.mkv"]
        self.assertEqual(self.run_wrapper("ffprobe", args), args)

    def test_ffprobe_with_m3u8_unchanged(self):
        self.assertEqual(self.run_wrapper("ffprobe", HLS), HLS)

    def test_subtitle_extract_unchanged(self):
        args = ["-analyzeduration", "200M", "-probesize", "1G", "-i", "file:/media/a.mkv",
                "-map", "0:s:0", "-f", "ass", "/cache/s.ass"]
        self.assertEqual(self.run_wrapper("ffmpeg", args), args)

    def test_capability_flag_unchanged(self):
        self.assertEqual(self.run_wrapper("ffmpeg", ["-version"]), ["-version"])

    def test_odd_arguments_survive(self):
        args = HLS + ["it's a file", "'", "''", "*.glob", r"back\slash", "trail\\", "new\nline", "", "$HOME"]
        self.assertEqual(self.run_wrapper("ffmpeg", args), HLS_REWRITTEN + args[len(HLS):])

    def test_local_fallback_rewrites(self):
        self.assertEqual(self.run_wrapper("ffmpeg", HLS, remote=False), HLS_REWRITTEN)

    def test_hung_preflight_falls_back(self):
        # A ControlMaster whose worker stopped answering: the pre-flight hangs, CPU within 3 s.
        self.ssh = self.stub("ssh_hung", '#!/bin/sh\ncase "$*" in *" -version") sleep 20;; esac\nexit 1\n')
        t = time.time()
        self.assertEqual(self.run_wrapper("ffmpeg", HLS, ssh_up=False), HLS_REWRITTEN)
        self.assertLess(time.time() - t, 8)

    def test_failed_preflight_falls_back_and_rewrites(self):
        self.ssh = self.stub("ssh_down", "#!/bin/sh\nexit 1\n")
        self.assertEqual(self.run_wrapper("ffmpeg", HLS, ssh_up=False), HLS_REWRITTEN)

    def test_no_twin_outside_shipping(self):
        # The prefetch twin lives in the shipper, which only shipping HLS calls carry.
        for name, args in (("ffmpeg", SEEK + ["-f", "null", "-"]), ("ffprobe", SEEK),
                           ("ffmpeg", SEEK + HLS[6:] + ["-version"])):
            self.assertNotIn("prefetch", self.run_wrapper(name, args, raw=True))
        self.assertIn("prefetch", self.run_wrapper("ffmpeg", SEEK + HLS[6:], raw=True))

    def test_no_twin_on_local_fallback(self):
        # The CPU fallback execs the local ffmpeg, once.
        self.stub(os.path.join("local", "ffmpeg"), '#!/bin/sh\nprintf "%s\\0" "$@" >> "$OUT"\n')
        self.assertEqual(self.run_wrapper("ffmpeg", SEEK + HLS[6:], remote=False), SEEK + HLS[6:])

    def fallback(self, name, args, worker=True):
        """Runs with the worker down (or unset); returns (exit code, stderr, local argv or None)."""
        self.ssh = self.stub("ssh_down", "#!/bin/sh\nexit 1\n")
        if os.path.exists(self.out):
            os.remove(self.out)
        t = time.time()
        p = subprocess.run([BASH, os.path.join(self.d, name), *args], env=self.env(worker, OUT=self.out),
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=30)
        self.assertLess(time.time() - t, 3)
        if not os.path.exists(self.out):
            return p.returncode, p.stderr, None
        with open(self.out, "rb") as f:
            return p.returncode, p.stderr, f.read().decode().split("\0")[:-1]

    def test_hardware_call_refused_without_worker(self):
        # Each marker alone must refuse: removing one from the wrapper's list fails its subtest.
        nvenc = ["-init_hw_device", "cuda=cu:0", "-filter_hw_device", "cu", "-hwaccel", "cuda",
                 "-hwaccel_output_format", "cuda", "-i", "file:/media/a.mkv", "-c:v", "h264_nvenc"] + HLS[6:]
        markers = [["-init_hw_device", "cuda=cu:0"], ["-hwaccel", "cuda"], ["-hwaccel_output_format", "cuda"],
                   ["-filter_hw_device", "cu"], ["-c:v", "h264_nvenc"], ["-c:v", "h264_cuvid"],
                   ["-c:v", "hevc_qsv"], ["-c:v", "h264_vaapi"], ["-vf", "scale_cuda=1280:720"],
                   ["-vf", "tonemap_opencl=format=nv12"], ["-vf", "format=nv12,hwupload"],
                   ["-vf", "hwdownload,format=nv12"]]
        for args in [nvenc] + [m + ["-i", "file:/media/a.mkv"] + HLS[6:] for m in markers]:
            with self.subTest(args=args[:2]):
                rc, err, ran = self.fallback("ffmpeg", args)
                self.assertNotEqual(rc, 0)
                self.assertEqual(err, REFUSED)
                self.assertIsNone(ran)

    def test_software_calls_fall_back_without_worker(self):
        cases = [
            ("ffprobe", ["-analyzeduration", "200M", "-print_format", "json", "-show_streams", "/media/a.mkv"]),
            ("ffmpeg", ["-i", "file:/media/a.mkv", "-map", "0:s:0", "-f", "ass", "/cache/s.ass"]),
            ("ffmpeg", ["-version"]),
            ("ffmpeg", ["-hide_banner", "-h", "filter=scale_cuda"]),
            ("ffmpeg", ["-h", "encoder=h264_nvenc", "-hide_banner"]),
            ("ffmpeg", ["-hide_banner", "-hwaccels"]),
            ("ffmpeg", ["-skip_frame", "nokey", "-i", "file:/media/a.mkv", "-f", "null", "-"]),
            ("ffmpeg", ["-i", "file:/media/a.mkv", "-t", "600", "-ac", "1", "-f", "chromaprint", "-"]),
            ("ffmpeg", ["-i", "file:/media/x_nvenc_cuda.mkv", "-f", "mp4", "/cache/hwupload_qsv.mp4"]),
        ]
        for name, args in cases:
            with self.subTest(args=args):
                self.assertEqual(self.fallback(name, args), (0, b"", args))

    # Jellyfin's startup probes (EncoderValidator, 10.11 and 12.4), as the argv it passes.
    PROBES = [
        ["-loglevel", "quiet", "-hwaccel_flags", "+low_priority", "-hide_banner", "-f", "lavfi", "-i",
         "nullsrc=s=1x1:d=100", "-f", "null", "-"],
        ["-v", "verbose", "-hide_banner", "-init_hw_device", "vaapi=va:/dev/dri/renderD128"],
        ["-v", "verbose", "-hide_banner", "-init_hw_device", "drm=dr:/dev/dri/renderD128", "-init_hw_device",
         "vulkan=vk@dr"],
    ]

    def test_startup_probes_fall_back_without_worker(self):
        for args in self.PROBES:
            with self.subTest(args=args[:4]):
                self.assertEqual(self.fallback("ffmpeg", args), (0, b"", args))

    def test_probe_lookalikes_refused_without_worker(self):
        flag, vaapi, vulkan = self.PROBES
        cases = [
            flag[:-1] + ["/cache/o.mp4"],                                  # a real output
            flag[:3] + ["+low_priority+x"] + flag[4:],                     # another flag value
            flag[:3] + ["+low priority"] + flag[4:],
            flag[:8] + ["file:/media/a.mkv"] + flag[9:],                   # a real input
            flag[:-3] + ["-c:v", "h264_nvenc"] + flag[-3:],
            vaapi + ["-i", "file:/media/a.mkv", "-c:v", "h264_vaapi", "/cache/o.mp4"],
            vaapi[:-1] + ["cuda=cu:0"],
            vulkan[:-1] + ["vulkan=vk@dr", "-i", "file:/media/a.mkv", "/cache/o.mp4"],
            vulkan[:4] + ["vaapi=va:/dev/dri/renderD128"] + vulkan[5:],
        ]
        for args in cases:
            with self.subTest(args=args):
                rc, err, ran = self.fallback("ffmpeg", args)
                self.assertEqual((rc, err, ran), (1, REFUSED, None))

    def test_unset_worker_runs_hardware_call_locally(self):
        # The disable switch is deliberate: Jellyfin's host has the hardware then.
        args = ["-hwaccel", "cuda", "-i", "file:/media/a.mkv", "-c:v", "h264_nvenc", "/cache/o.mp4"]
        self.assertEqual(self.fallback("ffmpeg", args, worker=False), (0, b"", args))

    def test_local_fallback_leaves_others(self):
        args = ["-analyzeduration", "200M", "-probesize", "1G", "/media/a.mkv"]
        self.assertEqual(self.run_wrapper("ffprobe", args, remote=False), args)

    def stdio(self, args, remote=True):
        # The fake remote ffmpeg writes known bytes to its stdout and a marker to stderr.
        self.ssh = self.stub("ssh_out", '#!/bin/sh\ncase "$*" in *" -version") exit 0;; esac\n'
                             'printf FRAMES; printf ERR >&2\n')
        self.stub(os.path.join("local", "ffmpeg"), '#!/bin/sh\nprintf FRAMES; printf ERR >&2\n')
        # Files, not pipes: the wrapper's background stdin feeder can outlive it and would hold a pipe open.
        with open(os.path.join(self.d, "o"), "wb") as o, open(os.path.join(self.d, "e"), "wb") as e:
            subprocess.run([BASH, os.path.join(self.d, "ffmpeg"), *args], env=self.env(remote), check=True,
                           stdin=subprocess.DEVNULL, stdout=o, stderr=e, timeout=30)
        with open(os.path.join(self.d, "o"), "rb") as o, open(os.path.join(self.d, "e"), "rb") as e:
            return o.read(), e.read()

    def test_stdout_output_stays_on_stdout(self):
        base = ["-hide_banner", "-skip_frame", "nokey", "-i", "file:/media/a.mkv", "-an", "-vf",
                "format=yuv420p,showinfo@id=checksum=0"]
        for remote in (True, False):
            for tail in (["-f", "rawvideo", "-"], ["-f", "rawvideo", "pipe:1"], ["-f", "rawvideo", "pipe:"]):
                with self.subTest(remote=remote, tail=tail):
                    self.assertEqual(self.stdio(base + tail, remote), (b"FRAMES", b"ERR"))

    def test_file_output_stdout_goes_to_stderr(self):
        out, err = self.stdio(["-i", "file:/media/a.mkv", "-f", "mp4", "/cache/o.mp4"])
        self.assertEqual((out, sorted(err)), (b"", sorted(b"FRAMESERR")))


    @unittest.skipUnless(shutil.which("setsid") and sys.platform != "win32", "needs setsid")
    def test_preflight_leaves_stdin_to_the_call(self):
        # Jellyfin's pause-key check writes "?q" at once and reads the answer; a pre-flight that
        # takes it leaves throttling off.
        self.ssh = self.stub("ssh_stdin", SSH_STDIN)
        self.stub("remote/ffmpeg", KEYS_FFMPEG)
        keys = os.path.join(self.d, "keys")
        env = self.env(FFMPEG_SSH_REMOTE=os.path.join(self.d, "remote"), KEYS=keys)
        p = subprocess.Popen([BASH, os.path.join(self.d, "ffmpeg"), "-i", "file:/media/a.mkv", "-f", "mp4",
                              os.path.join(self.d, "o.mp4")], env=env, stdin=subprocess.PIPE,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        p.stdin.write(b"?q")
        p.stdin.flush()
        p.wait(timeout=30)
        p.stdin.close()
        with open(keys, "rb") as f:
            self.assertEqual(f.read(), b"?q")


if __name__ == "__main__":
    unittest.main()
