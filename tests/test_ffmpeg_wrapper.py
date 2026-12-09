"""ffmpeg-wrapper: argument rewrite, pre-flight fallback, stdout routing, segment shipping and the
init cache, with an ssh stub that runs the remote command locally and a fake ffmpeg."""
import os
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest

WRAPPER = os.path.join(os.path.dirname(__file__), "..", "wrapper", "ffmpeg-wrapper")
BASH = shutil.which("bash")


def write_exe(path, body):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", newline="\n") as f:
        f.write(body)
    os.chmod(path, 0o755)
    return path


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


# The remote command runs locally in its own session, as sshd would run it.
SSH_HEAD = '#!/bin/sh\nfor a; do last=$a; done\ncase "$last" in -version) exit 0;; esac\n'
SSH_EXEC = SSH_HEAD + 'exec setsid -w sh -c "$last"\n'
# The same over a link of about 1 MB/s, so a transfer takes a while.
SSH_SLOW = (SSH_HEAD +
            'setsid -w sh -c "$last" | perl -e \'$|=1; while (sysread(STDIN, $b, 65536)) '
            '{ print $b; select(undef, undef, undef, 0.06) }\'\n')

# The same, but the session's output is drained once the client is gone, as by an sshd that has
# not noticed yet: the worker then lives on until the relay ends it.
SSH_DRAIN = (SSH_HEAD +
             'setsid -w sh -c "$last" | perl -e \'$SIG{PIPE} = "IGNORE"; while (sysread(STDIN, $b, 65536)) '
             '{ syswrite(STDOUT, $b) or last } while (sysread(STDIN, $b, 65536)) {}\'\n')

# The same with the worker's stderr on the session's stdout: a stray shell message breaks the records.
SSH_ERR = SSH_HEAD + 'exec setsid -w sh -c "$last" 2>&1\n'
SSH_SLOW_ERR = SSH_SLOW.replace('"$last" |', '"$last" 2>&1 |')

# Playlist names as Jellyfin's: hashes, which no other argument contains.
X, Y = "0123456789abcdef", "fedcba9876543210"

# hlsenc's file handling with temp_file: the init file in place and before the first segment,
# segments and the playlist via .tmp + rename, the vod playlist at the end. q finishes the current
# segment, p/u pause before the next one. Writes a copy of every file to $FAKE_COPY. With
# FAKE_TRUNC a q cuts the segment being written and renames it into place, as ffmpeg's trailer
# does. A whole segment ends in #WHOLE#, which the fake ffprobe reads as 3.003 s of video.
FAKE_FFMPEG = r'''#!/usr/bin/env python3
import os, random, sys, threading, time
WHOLE = b"#WHOLE#"
a = sys.argv[1:]
if a[-1] == "-":  # the prefetch twin: records itself next to $FAKE_PID, then sleeps $FAKE_TWIN_SLEEP
    import signal
    t = os.path.join(os.path.dirname(os.environ["FAKE_PID"]), "twin.")
    if os.environ.get("FAKE_TWIN_NOTERM"):
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
    def isopen(x):
        try:
            return os.fstat(x) is not None
        except OSError:
            return False
    fds = " ".join("%d=%s" % (x, os.readlink("/proc/self/fd/%d" % x)) for x in range(10) if isopen(x))
    with open(t + "fds", "w") as f:
        f.write(fds)
    with open(t + "argv", "w") as f:
        f.write("\0".join(a))
    with open(t + "pid", "w") as f:
        f.write(str(os.getpid()))
    if os.environ.get("FAKE_TWIN_NOISE"):
        os.write(1, b"twin stdout\n"); os.write(2, b"twin stderr\n")
    time.sleep(float(os.environ.get("FAKE_TWIN_SLEEP", "0")))
    sys.exit(int(os.environ.get("FAKE_TWIN_RC", "0")))
with open(os.environ["FAKE_PID"], "w") as f:
    f.write(str(os.getpid()))
with open(os.environ["FAKE_ARGV"], "w") as f:
    f.write("\0".join(a))
opt = lambda k: a[a.index(k) + 1] if k in a else None
pl, pat, init = a[-1], opt("-hls_segment_filename"), opt("-hls_fmp4_init_filename")
tf = "temp_file" in (opt("-hls_flags") or "")
n, delay = int(os.environ["FAKE_SEGMENTS"]), float(os.environ["FAKE_DELAY"])
quit, run = threading.Event(), threading.Event()
run.set()
def keys():
    while True:
        c = os.read(0, 1)
        if not c:
            return
        if c == b"q":
            quit.set(); run.set()
        elif c == b"p":
            run.clear()
        elif c == b"u":
            run.set()
threading.Thread(target=keys, daemon=True).start()
rnd = random.Random(os.environ["FAKE_SEED"])
def write(path, data, temp):
    t = path + ".tmp" if temp else path
    with open(t, "wb") as f:
        f.write(data[:len(data) // 2]); f.flush()
        cut = lambda: temp and quit.is_set() and os.environ.get("FAKE_TRUNC")
        end = time.time() + delay
        while time.time() < end and not cut():
            time.sleep(0.01)
        if cut():
            data = data[:len(data) // 2]
        else:
            f.write(data[len(data) // 2:])
    if temp:
        os.rename(t, path)
    with open(os.path.join(os.environ["FAKE_COPY"], os.path.basename(path)), "wb") as f:
        f.write(data)
d = os.path.dirname(pl)
if init:
    write(os.path.join(d, init), rnd.randbytes(1500), False)
names, i = [], int(opt("-start_number"))
while (n < 0 or len(names) < n) and not quit.is_set():
    run.wait()
    name = pat.replace("%d", str(i))
    data = rnd.randbytes(rnd.randrange(100000, 1500000)) + WHOLE
    if os.environ.get("FAKE_SHORT_LAST") and len(names) == n - 1:
        data = data[:len(data) // 2]  # media ends mid-segment
    write(name, data, tf)
    names.append(os.path.basename(name)); i += int(os.environ.get("FAKE_STEP", "1"))
text = "#EXTM3U\n" + "".join("#EXTINF:3.0,\n%s\n" % x for x in names) + "#EXT-X-ENDLIST\n"
write(pl, text.encode(), tf)
sys.exit(int(os.environ.get("FAKE_RC", "0")))
'''
# Video packet durations of init + one segment: 72 frames if whole, 36 if cut.
# Leaves $FAKE_PROBED behind; sleeps $FAKE_PROBE_SLEEP first.
FAKE_FFPROBE = r'''#!/bin/sh
for a; do f=$a; done
[ -z "$FAKE_PROBED" ] || : >>"$FAKE_PROBED"
sleep "${FAKE_PROBE_SLEEP:-0}"
n=36; [ "$(tail -c 7 "$f")" = "#WHOLE#" ] && n=72
i=0; while [ $i -lt $n ]; do echo 0.041708; i=$((i + 1)); done
'''


@unittest.skipUnless(BASH and shutil.which("perl") and shutil.which("setsid") and sys.platform != "win32",
                     "needs bash, perl, setsid")
class Shipping(unittest.TestCase):
    """The transcode dir sees only the receiver's writes, ordered and bounded by its PID."""

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        self.t = self.mk("transcodes")
        self.ship = os.path.join(self.d, "ship")
        self.ic = os.path.join(self.ship, "init", "v2")
        self.copy = self.mk("copy")
        self.ssh = self.exe("ssh", SSH_EXEC)
        self.mk("remote")
        self.exe("remote/ffmpeg", FAKE_FFMPEG)
        self.exe("remote/ffprobe", FAKE_FFPROBE)
        self.wrapper = os.path.join(self.d, "ffmpeg")
        shutil.copy(WRAPPER, self.wrapper)
        self.procs = []
        self.addCleanup(self.reap)

    def mk(self, name):
        p = os.path.join(self.d, name)
        os.makedirs(p)
        return p

    def exe(self, name, body):
        return write_exe(os.path.join(self.d, name), body)

    def reap(self):
        for p in self.procs:
            if p.poll() is None:
                p.kill()
                p.wait()
            p.stdin.close()
        if os.path.exists(os.path.join(self.d, "fake.pid")):
            try:
                os.kill(self.fake_pid(), signal.SIGKILL)
            except OSError:
                pass

    def start(self, segments, delay=0.0, rc=0, start=0, seed="a", fmp4=True, name="x",
              inp="file:/media/a.mkv", ss=(), extra=(), env=None, pre=(), ht="3", stdio=subprocess.DEVNULL):
        ext = "mp4" if fmp4 else "ts"
        args = ["-analyzeduration", "200M", "-probesize", "1G", *pre, *ss, "-i", inp, *extra,
                "-f", "hls", "-hls_time", ht]
        if fmp4:
            args += ["-hls_segment_type", "fmp4", "-hls_fmp4_init_filename", name + "-1.mp4"]
        args += ["-start_number", str(start), "-hls_segment_filename", "%s/%s%%d.%s" % (self.t, name, ext),
                 "-hls_playlist_type", "vod", "-hls_list_size", "0", "-y", "%s/%s.m3u8" % (self.t, name)]
        env = dict(os.environ, FFMPEG_SSH_BIN=self.ssh, FFMPEG_SSH_WORKER="worker:22",
                   FFMPEG_SSH_TMPDIR=os.path.join(self.t, "tmp"), FFMPEG_SSH_SHIPDIR=self.ship,
                   FFMPEG_SSH_REMOTE=os.path.join(self.d, "remote"),
                   FFMPEG_SSH_LOCAL=os.path.join(self.d, "nolocal"),
                   FAKE_PID=os.path.join(self.d, "fake.pid"), FAKE_ARGV=os.path.join(self.d, "fake.argv"),
                   FAKE_COPY=self.copy, FAKE_SEGMENTS=str(segments), FAKE_DELAY=str(delay),
                   FAKE_RC=str(rc), FAKE_SEED=seed, **(env or {}))
        # Like Jellyfin: stdin a pipe held open, its own process (group) for Kill().
        p = subprocess.Popen([BASH, self.wrapper, *args], env=env, stdin=subprocess.PIPE,
                             stdout=stdio, stderr=stdio, start_new_session=True)
        self.procs.append(p)
        return p

    def key(self, p, k):
        p.stdin.write(k)
        p.stdin.flush()

    def stop(self, p, how):
        if how == "q":
            self.key(p, b"q\n")
        elif how == "kill":
            os.kill(p.pid, signal.SIGKILL)
        elif how == "term":
            os.kill(p.pid, signal.SIGTERM)
        elif how == "ffmpeg":
            os.kill(self.fake_pid(), signal.SIGKILL)
        elif how == "worker":  # the remote session dies: relay, shipper and ffmpeg at once
            os.killpg(os.getpgid(self.fake_pid()), signal.SIGKILL)

    def fake_pid(self):
        with open(os.path.join(self.d, "fake.pid")) as f:
            return int(f.read())

    def files(self):
        return sorted(f for f in os.listdir(self.t) if os.path.isfile(os.path.join(self.t, f)))

    def snap(self):
        return {f: (os.stat(os.path.join(self.t, f)).st_size, os.stat(os.path.join(self.t, f)).st_mtime_ns)
                for f in self.files()}

    def content(self, d, f):
        with open(os.path.join(d, f), "rb") as h:
            return h.read()

    def assert_quiet(self, secs):
        """Nothing in the transcode dir changes for secs."""
        before = self.snap()
        time.sleep(secs)
        self.assertEqual(self.snap(), before)

    def wait_for(self, cond, timeout=20):
        end = time.time() + timeout
        while time.time() < end:
            if cond():
                return
            time.sleep(0.02)
        self.fail("timed out")

    def segments(self):
        return [f for f in self.files() if f.startswith("x") and f.endswith(".mp4") and f != "x-1.mp4"]

    def assert_shipped_as_written(self):
        for f in self.files():
            self.assertEqual(self.content(self.t, f), self.content(self.copy, f), f)

    def assert_worker_clean(self):
        # The job dir goes first; staging after the stop's settle.
        self.wait_for(lambda: not [x for x in os.listdir(self.ship) if x != "init"] and not
                      [x for x in (os.listdir(self.ic) if os.path.isdir(self.ic) else []) if x.startswith(".")],
                      timeout=10)

    def assert_fake_gone(self):
        def gone():
            try:
                os.kill(self.fake_pid(), 0)
            except OSError:
                return True
        self.wait_for(gone, timeout=10)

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

    def numbered_segments(self):
        return {f: v for f, v in self.snap().items() if f.startswith("x") and f[1:-4].isdigit()}

    def stop_mid_stream(self, how):
        p = self.start(segments=-1, delay=0.15)
        self.wait_for(lambda: len(self.segments()) >= 3)
        self.stop(p, how)
        rc = p.wait(timeout=30)
        self.assert_quiet(5)
        self.assert_fake_gone()
        self.assert_worker_clean()
        return rc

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

    def restart_same_name(self, how):
        a = self.start(segments=-1, delay=0.15)
        self.wait_for(lambda: len(self.segments()) >= 3)
        self.stop(a, how)
        a.wait(timeout=30)
        before = self.numbered_segments()
        b = self.start(segments=3, delay=0.05, start=100, seed="b")
        self.assertEqual(b.wait(timeout=60), 0)
        time.sleep(2)
        self.assertEqual({f: v for f, v in self.numbered_segments().items() if int(f[1:-4]) < 100}, before)
        self.assertEqual(sorted(f for f in self.segments() if int(f[1:-4]) >= 100),
                         ["x100.mp4", "x101.mp4", "x102.mp4"])
        with open(os.path.join(self.t, "x.m3u8")) as f:
            self.assertNotIn("x0.mp4", f.read())

    def test_restart_after_q_same_name(self):
        self.restart_same_name("q")

    def test_restart_after_kill_same_name(self):
        self.restart_same_name("kill")

    def test_pause_resume(self):
        p = self.start(segments=-1, delay=0.1)
        self.wait_for(lambda: len(self.segments()) >= 2)
        self.key(p, b"p")
        time.sleep(1)
        n = len(self.segments())
        time.sleep(1.5)
        self.assertEqual(len(self.segments()), n)
        self.key(p, b"u")
        self.wait_for(lambda: len(self.segments()) > n + 1)
        self.key(p, b"q\n")
        self.assertEqual(p.wait(timeout=30), 0)

    # Init cache: a position-0 fMP4 job replays the cached init and segments 0 and 1 first.
    def media(self, name="a.mkv"):
        m = os.path.join(self.d, name)
        if not os.path.exists(m):
            with open(m, "wb") as f:
                f.write(b"media")
        return "file:" + m

    def job(self, name, seed, segments=4, **kw):
        kw.setdefault("inp", self.media())
        p = self.start(segments=segments, delay=0.05, name=name, seed=seed, **kw)
        self.assertEqual(p.wait(timeout=60), 0)
        self.assert_worker_clean()  # the worker settles the cache after the trailer

    def entries(self):
        return sorted(e for e in os.listdir(self.ic) if not e.startswith(".")) if os.path.isdir(self.ic) else []

    def entry(self):
        (e,) = self.entries()
        return {n: self.content(os.path.join(self.ic, e), n) for n in sorted(os.listdir(os.path.join(self.ic, e)))}

    def triple(self, name, d=None, depth=2):
        d = d or self.t
        return {n: self.content(d, name + f) for n, f in
                (("i", "-1.mp4"), ("0", "0.mp4"), ("1", "1.mp4"), ("2", "2.mp4"))[:depth + 1]}

    def assert_entry(self, name, depth):
        self.assertEqual([e[-2:] for e in self.entries()], ["." + str(depth)])
        self.assertEqual(self.entry(), self.triple(name, self.copy, depth))

    def replayed(self, src=X, dst=Y):
        return self.triple(dst) == self.triple(src)

    def ran(self, name):
        with open(os.path.join(self.d, "fake.argv")) as f:
            return f.read().endswith("/%s.m3u8" % name)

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

    def test_no_entry_for_cut_segment_1(self):
        # q while segment 1 is written: ffmpeg renames the cut segment into place; no entry.
        self.stop_after_segment(0, delay=0.6, env={"FAKE_TRUNC": "1"})
        self.assertEqual(self.entries(), [])

    def stop_after_segment(self, n, extra=(), delay=0.3, env=None):
        """q once segment n has arrived; returns the seconds from the PID's exit to a clean worker."""
        p = self.start(segments=-1, delay=delay, name=X, inp=self.media(), extra=extra, env=env)
        self.wait_for(lambda: X + "%d.mp4" % n in self.files())
        self.key(p, b"q\n")
        self.assertEqual(p.wait(timeout=30), 0)
        t = time.time()
        self.assert_fake_gone()
        self.assert_worker_clean()
        return time.time() - t

    def test_stop_after_segment_1_stores_verified(self):
        # A resume: Jellyfin stops the position-0 job right after segment 1, before segment 2
        # (slow segments: 2 is not done when the stop reaches the worker).
        probed = os.path.join(self.d, "probed")
        self.stop_after_segment(1, ("-g", "72"), delay=2, env={"FAKE_PROBED": probed})
        self.assertTrue(os.path.exists(probed))  # stored by the length check, not segment 2
        self.assert_entry(X, 2)
        self.job(Y, "a")
        self.assertTrue(self.replayed())

    def test_stop_with_cut_segment_1_stores_nothing(self):
        self.stop_after_segment(0, ("-g", "72"), delay=0.6, env={"FAKE_TRUNC": "1"})
        self.assertEqual(self.entries(), [])

    def test_stop_without_forced_keyframes_stores_nothing(self):
        self.stop_after_segment(1, (), delay=2)
        self.assertEqual(self.entries(), [])

    def test_stop_with_long_gop_stores_nothing(self):
        # -g 250 at -hls_time 3: a segment 3 s long need not end at a forced keyframe.
        self.stop_after_segment(1, ("-g", "250"), delay=2)
        self.assertEqual(self.entries(), [])

    def test_stop_with_jellyfin_keyframe_expression_stores(self):
        self.stop_after_segment(1, ("-force_key_frames:0", "expr:gte(t,n_forced*3)"), delay=2)
        self.assertEqual(len(self.entries()), 1)

    def test_stop_with_other_keyframe_expression_stores_nothing(self):
        self.stop_after_segment(1, ("-force_key_frames:0", "expr:gte(t,n_forced*10)"), delay=2)
        self.assertEqual(self.entries(), [])

    def test_stop_with_slow_ffprobe_stays_bounded(self):
        # The relay KILLs 5 s after its TERM; settle must not run into that.
        self.assertLess(self.stop_after_segment(1, ("-g", "72"), 2, {"FAKE_PROBE_SLEEP": "10"}), 5)
        self.assertEqual(self.entries(), [])

    def test_stop_of_video_copy_stores_nothing(self):
        self.stop_after_segment(1, ("-g", "72", "-c:v", "copy"), delay=2)
        self.assertEqual(self.entries(), [])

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

    def test_no_entry_for_short_media(self):
        self.job(X, "a", segments=2)
        self.assertEqual(self.entries(), [])

    def test_two_whole_segments_store_with_keyframes(self):
        self.job(X, "a", segments=2, extra=("-g", "72"))
        self.assert_entry(X, 2)

    def test_short_segment_1_stores_nothing(self):
        self.job(X, "a", segments=2, extra=("-g", "72"), env={"FAKE_SHORT_LAST": "1"})
        self.assertEqual(self.entries(), [])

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

    def no_replay(self, **kw):
        self.job(X, "a")
        self.job(Y, "b", **kw)
        self.assertNotEqual(self.content(self.t, Y + "0.mp4"), self.content(self.t, X + "0.mp4"))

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

    # N+1 links (README.md, "N+1 links").

    def links(self):
        return sorted(f for f in os.listdir(self.t) if os.path.islink(os.path.join(self.t, f)))

    def sampler(self):
        """Records (links, real segments) every few ms until stopped."""
        seen, stop = [], threading.Event()

        def run():
            while not stop.is_set():
                try:
                    ls = os.listdir(self.t)
                except OSError:
                    continue
                ln = []
                for f in ls:
                    q = os.path.join(self.t, f)
                    try:
                        if not stat.S_ISLNK(os.lstat(q).st_mode):
                            continue
                        target = os.readlink(q)
                    except OSError:
                        continue
                    ln.append(f)
                    # Dangling, to a path that cannot exist. (q itself may be real by now.)
                    if os.path.lexists(target) or not target.startswith("/dev/null/ffmpeg-wrapper-"):
                        errors.append((f, target))
                seen.append((ln, [f for f in ls if f not in ln]))
                time.sleep(0.003)
        errors = []
        t = threading.Thread(target=run, daemon=True)
        t.start()

        def done():
            stop.set()
            t.join()
            self.assertEqual(errors, [])
            return seen
        return done

    def play_to_end(self, fmp4, ext):
        done = self.sampler()
        p = self.start(segments=6, delay=0.15, fmp4=fmp4, env={"FAKE_SHORT_LAST": "1"})
        self.assertEqual(p.wait(timeout=60), 0)
        # End of file: the last segment has no successor, and no link outlives the PID.
        self.assertEqual(self.links(), [])
        seen = done()
        self.assertTrue(any(ln for ln, _ in seen), "no link ever seen")
        # Each link appears only once its predecessor is in place. A listing can miss a file being
        # renamed, so the predecessor may show up a few samples late, never a segment's time late.
        first = {}
        for i, (ln, real) in enumerate(seen):
            self.assertLessEqual(len(ln), 1, ln)
            for f in real:
                first.setdefault(f, i)
        for i, (ln, _) in enumerate(seen):
            for f in ln:
                pred = "x%d.%s" % (int(f[1:-len(ext) - 1]) - 1, ext)
                self.assertLessEqual(first.get(pred, len(seen)), i + 3, f)
        self.assertEqual(self.files(), sorted(os.listdir(self.copy)))
        self.assert_shipped_as_written()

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

    def linked_job(self):
        p = self.start(segments=-1, delay=0.15)
        self.wait_for(lambda: len(self.segments()) >= 3 and self.links())
        return p

    def stop_linked(self, how):
        p = self.linked_job()
        self.stop(p, how)
        p.wait(timeout=30)
        self.assertEqual(self.links(), [])  # gone before the PID Jellyfin holds exits
        self.assert_fake_gone()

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

    # Prefetch twin: a seeking job also runs a demux-only ffmpeg on its input, bounded and never
    # outliving the job (README, "Prefetch twin").
    TWIN_PRE = ("-f", "matroska", "-init_hw_device", "cuda=cu:0", "-filter_hw_device", "cu", "-hwaccel", "cuda",
                "-hwaccel_output_format", "cuda", "-noautorotate", "-threads", "1")
    TWIN_MAP = ("-noautoscale", "-map", "0:0", "-map", "0:1", "-map", "-0:s", "-codec:v:0", "h264_nvenc")

    def twin_job(self, segments=3, ss=("-ss", "30"), extra=TWIN_MAP, twin_env=None, **kw):
        kw.setdefault("inp", self.media())
        kw.setdefault("pre", self.TWIN_PRE)
        return self.start(segments, kw.pop("delay", 0.05), ss=ss, extra=extra, env=twin_env, **kw)

    def twin(self, what):
        with open(os.path.join(self.d, "twin." + what)) as f:
            return f.read()

    def twin_started(self):
        return os.path.exists(os.path.join(self.d, "twin.pid"))

    def twin_gone(self):
        try:
            os.kill(int(self.twin("pid")), 0)
        except OSError:
            return True
        return False

    def assert_no_twin(self, **kw):
        self.assertEqual(self.twin_job(**kw).wait(timeout=60), 0)
        time.sleep(0.5)
        self.assertFalse(self.twin_started())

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

    def twin_stop(self, how, env):
        p = self.twin_job(segments=-1, delay=0.15, twin_env=env)
        self.wait_for(lambda: len(self.segments()) >= 2 and self.twin_started())
        t = time.time()
        self.stop(p, how)
        p.wait(timeout=30)
        return t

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

    # A stop with the session's stdout and stderr both gone (SSH_ERR: the receiver held both). The
    # shipper must still clean up and settle, whatever its shell writes after the stop.

    def test_broken_stdio_stop_position_0(self):
        self.ssh = self.exe("ssh_err", SSH_ERR)
        self.stop_mid_stream("q")

    def test_broken_stdio_stop_position_0_settles(self):
        self.ssh = self.exe("ssh_err", SSH_ERR)
        probed = os.path.join(self.d, "probed")
        self.stop_after_segment(1, ("-g", "72"), delay=2, env={"FAKE_PROBED": probed})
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
