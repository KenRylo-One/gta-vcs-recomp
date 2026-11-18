"""The rig on a phone (docs/ANDROID.md "Rig on a phone"): VCS_TARGET picks where rig.Game.start runs the game - this PC,
or a phone over adb. The pure parts: the target's parsing, the phone session's environment, folders and port forward.

    python -m unittest discover tools/tests
"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import android  # noqa: E402
import toolchain as tc  # noqa: E402


class Target(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(tc.target({}), ("local", None))
        self.assertEqual(tc.target({"VCS_TARGET": ""}), ("local", None))
        self.assertEqual(tc.target({"VCS_TARGET": "local"}), ("local", None))
        self.assertEqual(tc.target({"VCS_TARGET": "android"}), ("android", None))
        self.assertEqual(tc.target({"VCS_TARGET": "android:SERIAL0001"}), ("android", "SERIAL0001"))
        with self.assertRaises(ValueError):
            tc.target({"VCS_TARGET": "ios"})


class LocalOnly(unittest.TestCase):
    def test_refuses_a_phone(self):
        # run.py / scenes.py start the game themselves: on VCS_TARGET=android they must say so, not run on the PC
        with self.assertRaises(SystemExit):
            tc.local_only("scenes.py", {"VCS_TARGET": "android:S1"})
        tc.local_only("scenes.py", {})  # this PC: fine


class PhoneSession(unittest.TestCase):
    def test_data_dir_is_inside_the_app(self):
        # the app's internal folder, through run-as (debug builds): what shell creates in the external folder the app
        # cannot write ("cannot write .../rig-data/cache/SLUS_215.90")
        self.assertEqual(android.session_data_dir("rig-data"), "/data/user/0/com.gothamor.vcsrecomp/files/rig-data")

    def test_card_goes_in_as_the_app(self):
        import tarfile
        import io
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            mc0 = os.path.join(d, "mc0", "BASLUS-21590VCS")
            os.makedirs(mc0)
            with open(os.path.join(mc0, "save.bin"), "wb") as f:
                f.write(b"card bytes")
            data = android.card_tar(os.path.join(d, "mc0"))
        with tarfile.open(fileobj=io.BytesIO(data)) as t:
            self.assertEqual(sorted(t.getnames()), ["mc0", "mc0/BASLUS-21590VCS", "mc0/BASLUS-21590VCS/save.bin"])
        # one string for the phone's shell: adb exec-in joins its arguments with spaces, so `sh -c` must get the whole
        # command quoted (unquoted, sh ran a bare `mkdir` and tar never ran - silently)
        self.assertEqual(android.card_install_args("rig-data"),
                         ["exec-in", "run-as com.gothamor.vcsrecomp sh -c "
                          "'mkdir -p files/rig-data && tar -xf - -C files/rig-data'"])

    def test_env(self):
        env = android.session_env({"VCS_X": "1"}, "/data/user/0/com.gothamor.vcsrecomp/files/rig-data")
        self.assertEqual(env["PS2X_CONTROL"], "1")
        self.assertEqual(env["VCS_DATA_DIR"], "/data/user/0/com.gothamor.vcsrecomp/files/rig-data")
        self.assertEqual(env["VCS_TIMING"], "0")      # the PC's test settings (android.test_env)
        self.assertEqual(env["VCS_X"], "1")
        self.assertNotIn("PS2X_HIDDEN", env)
        self.assertNotIn("PS2X_CONTROL_PORT", env)  # the phone listens on its abstract socket, not a TCP port

    def test_forward(self):
        # the control channel is an abstract Unix socket on the phone (no INTERNET permission; whether SELinux keeps
        # other apps out is not verified - DECISIONS.md); the PC side a TCP port beside the PC game's 47615
        self.assertEqual(android.forward_args(47616), ["forward", "tcp:47616", "localabstract:vcs-control"])


class PhoneFiles(unittest.TestCase):
    def test_app_path(self):
        self.assertEqual(android.app_path("rig-data", "shots/flyover.png"),
                         "/data/user/0/com.gothamor.vcsrecomp/files/rig-data/shots/flyover.png")

    def test_pull_args(self):
        # exec-out: binary-safe stdout (a PNG); run-as: the file is the app's; one quoted string for the phone's shell
        self.assertEqual(android.pull_args("rig-data", "shots/a b.png"),
                         ["exec-out", "run-as com.gothamor.vcsrecomp cat 'files/rig-data/shots/a b.png'"])


class FakeAdb:
    """android.adb's stand-in: answers by the command, records what was asked."""

    def __init__(self, answers):
        self.answers = answers
        self.calls = []

    def __call__(self, sdk, serial, *args, check=True, **kw):
        self.calls.append(args)
        for key, (code, out) in self.answers.items():
            if key in " ".join(args):
                class R:
                    pass
                r = R()
                r.returncode, r.stdout, r.stderr = code, out, ""
                return r
        r = type("R", (), {})()
        r.returncode, r.stdout, r.stderr = 0, "", ""
        return r


class PhoneProcessTests(unittest.TestCase):
    def run_with(self, answers, fn):
        fake = FakeAdb(answers)
        saved = android.adb
        android.adb = fake
        try:
            return fn(android.PhoneProcess(None, "S1", None, pc_port=47616)), fake
        finally:
            android.adb = saved

    def test_running_and_gone(self):
        (alive, _), (gone, _) = (self.run_with({"pidof": (0, "1234\n")}, lambda p: (p.poll(), p.returncode)),
                                 self.run_with({"pidof": (1, "")}, lambda p: (p.poll(), p.returncode)))
        self.assertEqual(alive, (None, None))
        self.assertEqual(gone, (0, 0))

    def test_phone_unreachable_is_not_an_exit(self):
        # pidof's "not found" is exit 1 with no output; adb's own failure (cable out) says so on stderr / exit 255
        with self.assertRaises(RuntimeError):
            self.run_with({"pidof": (255, "")}, lambda p: p.poll())

    def test_kill_removes_the_forward(self):
        _, fake = self.run_with({}, lambda p: p.kill())
        self.assertIn(("forward", "--remove", "tcp:47616"), fake.calls)

    def test_start_args_quote_for_the_phones_shell(self):
        args = android.start_args({"VCS_TIMING": "", "VCS_NAME": "two words; rm x"})
        self.assertEqual(args[6:], ["--es", "env.VCS_NAME", "'two words; rm x'", "--es", "env.VCS_TIMING", "''"])


if __name__ == "__main__":
    unittest.main()


class ScenesPhoneEnv(unittest.TestCase):
    """scenes.py on a phone: the PC's VCS_* / PS2X_* switches go along (a capture with a setting, as on the PC), the
    PC-only ones do not, the caller's win."""

    def test_switches_go_paths_stay(self):
        import scenes
        env = scenes.phone_env({"PS2X_THREAD_PLACEMENT": "off", "VCS_RHI": "vulkan", "VCS_TARGET": "android:S1",
                                "VCS_DATA_DIR": "C:/x", "PS2X_PERF_LOG": "C:/p.csv", "VCS_TEST_PLAYER_DISC": "1",
                                "PATH": "C:/bin", "VCS_ASPECT": "169"}, {"VCS_RHI": "null"})
        self.assertEqual(env["PS2X_THREAD_PLACEMENT"], "off")
        self.assertEqual(env["VCS_RHI"], "null")       # the caller's wins
        self.assertEqual(env["VCS_ASPECT"], "169")     # a PC switch over the scene default
        self.assertEqual(env["VCS_FPS"], "30")         # the scene defaults stay
        for k in ("VCS_TARGET", "VCS_DATA_DIR", "PS2X_PERF_LOG", "VCS_TEST_PLAYER_DISC", "PATH"):
            self.assertNotIn(k, env)

    def test_pc_paths_stay(self):
        import scenes
        env = scenes.phone_env({"VCS_ISO": "D:/disc/vcs.iso", "VCS_SOMETHING_NEW": "C:\\Users\\x\\file",
                                "VCS_OTHER": "D:/y", "PS2X_HW_SCALE": "2"}, {})
        self.assertNotIn("VCS_ISO", env)            # by name
        self.assertNotIn("VCS_SOMETHING_NEW", env)  # by value: a drive letter and a backslash
        self.assertNotIn("VCS_OTHER", env)          # ... or a slash
        self.assertEqual(env["PS2X_HW_SCALE"], "2")
