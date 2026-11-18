"""tools/release.py's guard: a release never carries game code or data - also not the Android build's APK, the compiled
game library inside it (libmain.so) or a signing key (docs/ANDROID.md).

    python -m unittest discover tools/tests
"""
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import release  # noqa: E402


class Guard(unittest.TestCase):
    def setUp(self):
        self.stage = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.stage, "tools"))
        with open(os.path.join(self.stage, "tools", "build.py"), "w") as f:
            f.write("print('fine')\n")

    def tearDown(self):
        shutil.rmtree(self.stage)

    def put(self, rel, data=b"x"):
        path = os.path.join(self.stage, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)

    def test_a_clean_stage_passes(self):
        release.guard(self.stage)  # no exit

    def test_android_builds_are_refused(self):
        for rel in ("vcs-debug.apk", "out/game.aab", "x/game.apks", "game.xapk", "lib/arm64-v8a/libmain.so",
                    "debug.keystore", "keys/release.jks", "VCS-DEBUG.APK"):
            self.put(rel)
            with self.assertRaises(SystemExit, msg=rel):
                release.guard(self.stage)
            os.remove(os.path.join(self.stage, rel))

    def test_other_libraries_and_files_pass(self):
        # a library of another name, a Java source with "apk" in it, the Android project's own files
        for rel in ("lib/libSDL3.so", "tools/apk_notes.txt", "android/java/com/gothamor/vcsrecomp/VCSActivity.java"):
            self.put(rel)
        release.guard(self.stage)


if __name__ == "__main__":
    unittest.main()
