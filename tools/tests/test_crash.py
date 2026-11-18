"""The crash handler reports a fault (src/debug/crash.cpp; docs/ANDROID.md "Null renderer"): VCS_CRASH_TEST=1 makes
vcs.exe write through a null pointer right after the handlers are installed, before anything else. The report must name
the fault and the game's own module, and the exit must say it failed. The same switch runs on the phone
(tools/android.py crash-test): there the lines go to logcat and debuggerd writes its tombstone after them.

Skips when the game is not built, or built before VCS_CRASH_TEST existed (it would start the game instead).
"""
import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import toolchain as tc  # noqa: E402

VCS = tc.VCS_EXE


@unittest.skipUnless(os.path.isfile(VCS), "the game is not built (%s)" % VCS)
class CrashReport(unittest.TestCase):
    def test_null_write_is_reported(self):
        env = dict(os.environ, VCS_CRASH_TEST="1", VCS_KEEP_SETTINGS="1", PS2X_HIDDEN="1")
        try:
            p = subprocess.run([VCS], env=env, capture_output=True, text=True, errors="replace", timeout=60)
        except subprocess.TimeoutExpired as e:
            partial = (e.stdout or b"") + (e.stderr or b"")
            partial = partial.decode("utf-8", "replace") if isinstance(partial, bytes) else partial
            # the test fault happened and the process did not end: the handler hangs - a failure, not an old build
            self.assertNotIn("[crash-test]", partial, "the crash handler did not end the process:\n" + partial[-2000:])
            self.skipTest("%s has no VCS_CRASH_TEST (an older build): python tools/build.py" % VCS)
        out = p.stdout + p.stderr
        if "[crash-test]" not in out:
            self.skipTest("%s has no VCS_CRASH_TEST (an older build)" % VCS)
        self.assertNotEqual(p.returncode, 0)
        crash = [l for l in out.splitlines() if l.startswith("[crash]")]
        self.assertTrue(crash, out[-2000:])
        if tc.IS_WINDOWS:
            self.assertRegex(crash[0], r"exception 0xc0000005", out[-2000:])  # access violation
        else:
            self.assertRegex(crash[0], r"SIGSEGV at 0x[0-9a-f]+ bad address (0x0|\(nil\))")
        module = os.path.basename(VCS).lower()
        self.assertTrue(any(module in l.lower() or "crashtest" in l.lower() for l in crash[1:]),
                        "no frame in %s:\n%s" % (module, "\n".join(crash)))


@unittest.skipUnless(os.path.isfile(VCS), "the game is not built (%s)" % VCS)
class AbortReport(unittest.TestCase):
    def test_abort_is_reported(self):
        # VCS_CRASH_TEST=abort: std::abort() - the path FORTIFY, heap checks and std::terminate take
        env = dict(os.environ, VCS_CRASH_TEST="abort", VCS_KEEP_SETTINGS="1", PS2X_HIDDEN="1")
        try:
            p = subprocess.run([VCS], env=env, capture_output=True, text=True, errors="replace", timeout=60)
        except subprocess.TimeoutExpired as e:
            partial = (e.stdout or b"") + (e.stderr or b"")
            partial = partial.decode("utf-8", "replace") if isinstance(partial, bytes) else partial
            self.assertNotIn("[crash-test]", partial, "the abort handler did not end the process:\n" + partial[-2000:])
            self.skipTest("%s has no VCS_CRASH_TEST=abort (an older build)" % VCS)
        out = p.stdout + p.stderr
        if "[crash-test] abort" not in out:
            self.skipTest("%s has no VCS_CRASH_TEST=abort (an older build)" % VCS)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("[crash] abort()", out)


if __name__ == "__main__":
    unittest.main()
