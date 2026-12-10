"""ffmpeg-wrapper: Jellyfin's font extraction (AttachmentExtractor) runs locally, or not at all when
the file has no attachment stream (README.md, "Font extraction")."""
import os
import shlex
import shutil
import subprocess
import tempfile
import time
import unittest

from helpers import BASH, WRAPPER, write_exe

JF_FFMPEG = "/usr/lib/jellyfin-ffmpeg"
REAL = os.path.isfile(os.path.join(JF_FFMPEG, "ffprobe")) and shutil.which("mkvpropedit")

# Records its argv, NUL-separated, to $OUT/<name>, one call per line.
REC = '#!/bin/sh\n{ printf "%s\\0" "$@"; echo; } >> "$OUT/{name}"\n'
# A pre-flight that succeeds; the real call's remote command line goes to $OUT/ssh.
SSH = '#!/bin/sh\ncase "$*" in *" -version") exit 0;; esac\nfor a; do last=$a; done\nprintf %s "$last" >"$OUT/ssh"\n'


def dump(path):
    """Jellyfin's argv for an input with audio or video (10.11 and 12.4)."""
    return ["-dump_attachment:t", "", "-y", "-i", "file:" + path, "-t", "0", "-f", "null", "null"]


@unittest.skipUnless(BASH, "needs bash")
class Fonts(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        self.rec = os.path.join(self.d, "rec")
        self.cwd = os.path.join(self.d, "cwd")                 # Jellyfin's attachment folder
        os.makedirs(self.rec)
        os.makedirs(self.cwd)
        shutil.copy(WRAPPER, os.path.join(self.d, "ffmpeg"))
        write_exe(os.path.join(self.d, "ssh"), SSH)
        self.local = os.path.join(self.d, "local")
        self.media = os.path.join(self.d, "a.mkv")
        open(self.media, "wb").close()

    def tools(self, probe):
        """Local ffmpeg records and fails; local ffprobe is $probe (a shell body)."""
        write_exe(os.path.join(self.local, "ffmpeg"), REC.replace("{name}", "local") + "exit 1\n")
        write_exe(os.path.join(self.local, "ffprobe"), REC.replace("{name}", "probe") + probe)

    def run_wrapper(self, args, name="ffmpeg"):
        if name != "ffmpeg":
            shutil.copy(WRAPPER, os.path.join(self.d, name))
        env = dict(os.environ, FFMPEG_SSH_BIN=os.path.join(self.d, "ssh"), FFMPEG_SSH_WORKER="worker:22",
                   FFMPEG_SSH_TMPDIR=os.path.join(self.d, "tmp"), FFMPEG_SSH_LOCAL=self.local,
                   FFMPEG_SSH_REMOTE="/remote", OUT=self.rec)
        p = subprocess.run([BASH, os.path.join(self.d, name), *args], env=env, cwd=self.cwd,
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=30)
        return p.returncode

    def calls(self, name):
        try:
            with open(os.path.join(self.rec, name), "rb") as f:
                return [c.split("\0")[:-1] for c in f.read().decode().split("\n")[:-1]]
        except FileNotFoundError:
            return []

    def remote_argv(self):
        """The argv the worker's ffmpeg got, or None if the call did not go out."""
        try:
            with open(os.path.join(self.rec, "ssh")) as f:
                got = shlex.split(f.read())
        except FileNotFoundError:
            return None
        return got[got.index("/remote/ffmpeg") + 1:]

    def test_no_attachment_answers_at_once(self):
        self.tools('echo video; echo audio; echo subtitle\n')
        self.assertEqual(self.run_wrapper(dump(self.media)), 0)
        self.assertEqual(len(self.calls("probe")), 1)
        self.assertEqual((self.remote_argv(), self.calls("local"), os.listdir(self.cwd)), (None, [], []))

    def test_audio_only_answers_at_once(self):
        self.tools('echo audio\n')
        self.assertEqual(self.run_wrapper(dump(self.media)), 0)
        self.assertEqual((self.remote_argv(), self.calls("local")), (None, []))

    def test_hung_probe_runs_the_call_as_before(self):
        self.tools('exec sleep 20\n')
        t = time.time()
        self.assertEqual(self.run_wrapper(dump(self.media)), 0)
        self.assertLess(time.time() - t, 10)
        self.assertEqual(self.remote_argv(), dump(self.media))

    def test_attachment_runs_locally_unchanged(self):
        self.tools('echo video; echo audio; echo attachment\n')
        self.assertEqual(self.run_wrapper(dump(self.media)), 1)     # the local stub's status
        self.assertEqual((self.calls("local"), self.remote_argv()), ([dump(self.media)], None))

    def test_unsure_probe_runs_the_call_as_before(self):
        cases = {
            "fails": "echo video; exit 1\n",
            "prints nothing": "",
            "no audio or video": "echo subtitle\n",                # .mks: ffmpeg would exit 1
            "garbage": "echo Segmentation fault\n",
        }
        for what, body in cases.items():
            with self.subTest(what):
                shutil.rmtree(self.rec)
                os.makedirs(self.rec)
                self.tools(body)
                self.assertEqual(self.run_wrapper(dump(self.media)), 0)
                self.assertEqual(self.remote_argv(), dump(self.media))
                self.assertEqual(self.calls("local"), [])

    def test_other_calls_untouched(self):
        self.tools('echo video\n')
        m = self.media
        cases = [
            ["-dump_attachment:t", "", "-y", "-f", "concat", "-safe", "0", "-i", "file:" + m,
             "-t", "0", "-f", "null", "null"],                                 # DVD/Blu-ray concat
            ["-dump_attachment:t", "", "-y", "-i", "file:" + m],               # 12.4, no audio or video
            ["-dump_attachment:3", "/config/data/attachments/x/f.ttf", "-i", "file:" + m,
             "-t", "0", "-f", "null", "null"],                                 # one attachment
            ["-dump_attachment:t", "x", "-y", "-i", "file:" + m, "-t", "0", "-f", "null", "null"],
            ["-dump_attachment:t", "", "-y", "-i", "file:" + m, "-t", "1", "-f", "null", "null"],
            ["-dump_attachment:t", "", "-y", "-i", "file:" + m, "-t", "0", "-f", "null", "out.mkv"],
            ["-dump_attachment:t", "", "-y", "-i", m, "-t", "0", "-f", "null", "null"],      # no file:
            dump(m + ".missing"),
            dump(m) + ["-y"],
        ]
        for i in range(10):                                  # each position on its own
            if i != 4:
                cases.append(dump(m)[:i] + ["x"] + dump(m)[i + 1:])
        for args in cases:
            with self.subTest(args=args):
                shutil.rmtree(self.rec)
                os.makedirs(self.rec)
                self.assertEqual(self.run_wrapper(args), 0)
                self.assertEqual(self.remote_argv(), args)
                self.assertEqual((self.calls("probe"), self.calls("local")), ([], []))
        with self.subTest("ffprobe"):
            shutil.rmtree(self.rec)
            os.makedirs(self.rec)
            self.assertEqual(self.run_wrapper(dump(m), "ffprobe"), 0)
            self.assertEqual((self.calls("probe"), self.calls("local")), ([], []))


@unittest.skipUnless(BASH and REAL, "needs Jellyfin's ffmpeg and mkvpropedit")
class RealFonts(unittest.TestCase):
    """Against Jellyfin's own ffmpeg: what the original call leaves behind, against the wrapper."""

    @classmethod
    def setUpClass(cls):
        cls.m = tempfile.mkdtemp()
        ff = [os.path.join(JF_FFMPEG, "ffmpeg"), "-nostdin", "-v", "error", "-y"]
        cls.font = os.urandom(4000)
        cls.png = b"\x89PNG\r\n\x1a\n" + os.urandom(500)
        for n, b in (("f.ttf", cls.font), ("c.png", cls.png)):
            with open(os.path.join(cls.m, n), "wb") as f:
                f.write(b)

        def mk(*a):
            subprocess.run([*ff, *a], cwd=cls.m, check=True)
        # Over ffmpeg's default probesize (5 MB), so a font at the end is found only through the SeekHead.
        mk("-f", "lavfi", "-i", "nullsrc=s=640x360:r=24:d=2,geq=random(1)*255:128:128", "-c:v", "libx264",
           "-preset", "ultrafast", "-qp", "0", "plain.mkv")
        mk("-i", "plain.mkv", "-c", "copy", "plain.mp4")
        mk("-i", "plain.mkv", "-c", "copy", "-attach", "f.ttf", "-metadata:s:t:0",
           "mimetype=application/x-truetype-font", "-metadata:s:t:0", "filename=Start.ttf", "start.mkv")
        for name, att, mime in (("end.mkv", "End.ttf", "application/x-truetype-font"),
                                ("cover.mkv", "Cover.png", "image/png")):
            shutil.copy(os.path.join(cls.m, "plain.mkv"), os.path.join(cls.m, name))
            subprocess.run(["mkvpropedit", "-q", name, "--attachment-name", att, "--attachment-mime-type", mime,
                            "--add-attachment", "f.ttf" if att.endswith("ttf") else "c.png"], cwd=cls.m,
                           check=True)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.m, True)

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        self.rec = os.path.join(self.d, "rec")
        os.makedirs(self.rec)
        shutil.copy(WRAPPER, os.path.join(self.d, "ffmpeg"))
        write_exe(os.path.join(self.d, "ssh"), SSH)
        # Jellyfin's ffprobe; its ffmpeg behind a recorder.
        self.local = os.path.join(self.d, "local")
        os.makedirs(self.local)
        os.symlink(os.path.join(JF_FFMPEG, "ffprobe"), os.path.join(self.local, "ffprobe"))
        write_exe(os.path.join(self.local, "ffmpeg"), REC.replace("{name}", "local") +
                  'exec %s/ffmpeg "$@"\n' % JF_FFMPEG)

    def media(self, name):
        return os.path.join(self.m, name)

    def run_in(self, argv, env=None):
        """Runs argv in a fresh dir, as Jellyfin does in the attachment folder; returns (rc, files)."""
        cwd = tempfile.mkdtemp(dir=self.d)
        p = subprocess.run(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=60)
        files = {}
        for n in os.listdir(cwd):
            with open(os.path.join(cwd, n), "rb") as f:
                files[n] = f.read()
        return p.returncode, files

    def wrapper(self, args):
        env = dict(os.environ, FFMPEG_SSH_BIN=os.path.join(self.d, "ssh"), FFMPEG_SSH_WORKER="worker:22",
                   FFMPEG_SSH_TMPDIR=os.path.join(self.d, "tmp"), FFMPEG_SSH_LOCAL=self.local,
                   FFMPEG_SSH_REMOTE="/remote", OUT=self.rec)
        return self.run_in([BASH, os.path.join(self.d, "ffmpeg"), *args], env)

    def ran(self, name):
        p = os.path.join(self.rec, name)
        return os.path.exists(p) and os.path.getsize(p) > 0

    def test_font_placement(self):
        # The fixtures test what they claim: a font before the first cluster, and one after it.
        cluster = bytes.fromhex("1F43B675")
        for name, before in (("start.mkv", True), ("end.mkv", False)):
            with open(self.media(name), "rb") as f:
                b = f.read()
            self.assertGreater(len(b), 5_000_000)
            self.assertEqual(b.find(self.font) < b.find(cluster), before, name)

    def test_no_attachment_same_as_original(self):
        # cover.mkv: an image attachment is an attached picture, not an attachment stream; Jellyfin
        # still lists it, so it calls this for such a file before every burn-in.
        for name in ("plain.mkv", "plain.mp4", "cover.mkv"):
            with self.subTest(name):
                args = dump(self.media(name))
                original = self.run_in([os.path.join(JF_FFMPEG, "ffmpeg"), *args])
                self.assertEqual(original, (0, {}))
                self.assertEqual(self.wrapper(args), original)
                self.assertFalse(self.ran("local") or self.ran("ssh"))

    def test_fonts_extracted_locally(self):
        for name, font in (("start.mkv", "Start.ttf"), ("end.mkv", "End.ttf")):
            with self.subTest(name):
                args = dump(self.media(name))
                original = self.run_in([os.path.join(JF_FFMPEG, "ffmpeg"), *args])
                self.assertEqual(original, (0, {font: self.font}))
                self.assertEqual(self.wrapper(args), original)
                self.assertTrue(self.ran("local"))
                self.assertFalse(self.ran("ssh"))
                os.remove(os.path.join(self.rec, "local"))


if __name__ == "__main__":
    unittest.main()
