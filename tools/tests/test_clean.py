"""tools/clean.py: test output goes, builds stay - the Android build folder too, wherever it is set inside build/
(android.py build_dir), and nothing outside build/ is ever a candidate (the debug keystore lives in ~/.android).

    python -m unittest discover tools/tests
"""
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import clean  # noqa: E402


class Candidates(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.build = os.path.join(self.root, "build")
        for rel in ("run/android-lifecycle.log", "android/game/vcs-debug.apk", "phones/game/libmain.so",
                    "release/vcs.exe", "screens/a.png"):
            path = os.path.join(self.build, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as f:
                f.write("x")
        os.makedirs(os.path.join(self.root, ".android"))
        with open(os.path.join(self.root, ".android", "debug.keystore"), "w") as f:
            f.write("key")

    def tearDown(self):
        shutil.rmtree(self.root)

    def found(self, android_dir):
        protected = clean.protected_paths(self.build, android_dir)
        return sorted(os.path.relpath(p, self.build).replace(os.sep, "/") for p, _ in
                      clean.candidates(self.build, protected, 0))

    def test_the_default_android_folder_is_kept(self):
        self.assertEqual(self.found(os.path.join(self.build, "android")), ["phones", "run", "screens"])

    def test_a_moved_android_folder_inside_build_is_kept(self):
        # the moved folder, and build/android as well (in PROTECTED: a build made before the move)
        self.assertEqual(self.found(os.path.join(self.build, "phones")), ["run", "screens"])

    def test_build_android_kept_without_android_py(self):
        # android.py could not be imported (android_build_dir None): build/android is in PROTECTED itself - a broken
        # import must not make --apply delete a half-hour build
        self.assertEqual(self.found(None), ["phones", "run", "screens"])


if __name__ == "__main__":
    unittest.main()
