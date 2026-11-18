"""The PC's JDK for the tests of the app's plain-Java classes (android/java: CardBackup, DiscChoice): compiles them with
a driver from tools/tests/java and runs it. JAVAC / JAVA are None without a JDK (JAVA_HOME or PATH, as tools/android.py
finds them): the tests skip then."""
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.dirname(HERE))
import android  # noqa: E402

APP = os.path.join(ROOT, "android", "java", "com", "gothamor", "vcsrecomp")
DRIVERS = os.path.join(HERE, "java", "com", "gothamor", "vcsrecomp")
JAVAC, JAVA = android.find_java_tool("javac"), android.find_java_tool("java")


def compile_classes(dest, app_classes, driver):
    """android/java's `app_classes` (file names) and tools/tests/java's `driver` into `dest`, as the APK's Java 8."""
    sources = [os.path.join(APP, n) for n in app_classes] + [os.path.join(DRIVERS, driver)]
    p = subprocess.run([JAVAC, "-source", "8", "-target", "8", "-nowarn", "-Xlint:-options", "-encoding", "UTF-8",
                        "-d", dest] + sources, capture_output=True, text=True)
    if p.returncode != 0:
        raise AssertionError("javac: " + p.stdout + p.stderr)


def run(classes, main, *args):
    """The driver class `main` (com.gothamor.vcsrecomp.<main>): (exit code, its output with stderr after it)."""
    p = subprocess.run([JAVA, "-cp", classes, "com.gothamor.vcsrecomp." + main] + list(args), capture_output=True, text=True)
    return p.returncode, p.stdout + p.stderr
