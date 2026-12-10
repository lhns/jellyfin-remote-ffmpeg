"""Shared fixtures of the shipping tests: an ssh stub that runs the remote command locally, the fake
ffmpeg and ffprobe in fakes/, and helpers over the transcode dir, the worker and the init cache."""
import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
WRAPPER = os.path.join(HERE, "..", "wrapper", "ffmpeg-wrapper")
FAKES = os.path.join(HERE, "fakes")
BASH = shutil.which("bash")


def write_exe(path, body):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", newline="\n") as f:
        f.write(body)
    os.chmod(path, 0o755)
    return path


def fake(name):
    with open(os.path.join(FAKES, name)) as f:
        return f.read()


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


@unittest.skipUnless(BASH and shutil.which("perl") and shutil.which("setsid") and sys.platform != "win32",
                     "needs bash, perl, setsid")
class ShippingCase(unittest.TestCase):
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
        self.exe("remote/ffmpeg", fake("ffmpeg"))
        self.exe("remote/ffprobe", fake("ffprobe"))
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

    def gate(self, through):
        """A FAKE_GATE dir that lets segments 0 to `through` finish; let_through opens more."""
        os.makedirs(os.path.join(self.d, "gate"), exist_ok=True)
        for n in range(through + 1):
            self.let_through(n)
        return os.path.join(self.d, "gate")

    def let_through(self, n):
        open(os.path.join(self.d, "gate", str(n)), "w").close()

    def stop_after_segment(self, n, extra=(), env=None, name=X):
        """q once segment n (-1: the init) has arrived, while segment n + 1 is held unfinished;
        returns the seconds from the PID's exit to a clean worker."""
        env = dict(env or {}, FAKE_GATE=self.gate(n))
        p = self.start(segments=-1, delay=0.3, name=name, inp=self.media(), extra=extra, env=env)
        self.wait_for(lambda: name + "%d.mp4" % n in self.files())
        self.key(p, b"q\n")
        self.assertEqual(p.wait(timeout=30), 0)
        t = time.time()
        self.assert_fake_gone()
        self.assert_worker_clean()
        return time.time() - t

    def no_replay(self, **kw):
        self.job(X, "a")
        self.job(Y, "b", **kw)
        self.assertNotEqual(self.content(self.t, Y + "0.mp4"), self.content(self.t, X + "0.mp4"))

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

    def twin_stop(self, how, env):
        p = self.twin_job(segments=-1, delay=0.15, twin_env=env)
        self.wait_for(lambda: len(self.segments()) >= 2 and self.twin_started())
        t = time.time()
        self.stop(p, how)
        p.wait(timeout=30)
        return t
