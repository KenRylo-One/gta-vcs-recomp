#!/usr/bin/env python3
"""The Android build (docs/ANDROID.md): the game as an arm64 APK, built on this PC with the NDK, installed with adb.

    python tools/android.py doctor                 the SDK, NDK, JDK, build tools and phones; what is missing
    python tools/android.py check [--serial S]     the phone's GPU: the full Vulkan path, the compat profile, or none
    python tools/android.py build-dir show|set P|reset    where the Android build goes (default: <build>/android)
    python tools/android.py hello [--serial S]     the pipeline's smoke test: a 60-line SDL_main as an APK, installed
                                                   and started; its log line and its socket answer
    python tools/android.py install APK [--serial S]
    python tools/android.py log [--serial S]       follow the phone's log (the game's lines and SDL's)

The APK holds the game's code (the player's own build, like vcs.exe): never publish or commit one. It is built
without Gradle: aapt2 (manifest), javac + d8 (SDL's Java glue), Python's zipfile (the .so stored and aligned to
16 KB, so no zipalign) and apksigner with the debug key in ~/.android (one key per PC: a new key means uninstalling,
which deletes the game's saves on the phone).

The phone checks (lifecycle, launcher-check, validate, verify-lib ...) are tools/android_checks.py; this command line
runs them too.
"""
import argparse
import glob
import hashlib
import json
import os
import re
import shlex
import shutil
import struct
import subprocess
import sys
import time
import datetime
import io
import tarfile
import zipfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import toolchain as tc  # noqa: E402
import backup  # noqa: E402  (the backup zip's format: a phone's card the same way as the PC's)

PACKAGE = "com.gothamor.vcsrecomp"  # permanent: the app id, the saves belong to it (DECISIONS.md 2026-11-15)
ACTIVITY = PACKAGE + ".VCSActivity"
# the phone launcher: the app's entry, a NativeActivity of liblauncher.so in a process of its own
LAUNCHER_ACTIVITY = PACKAGE + ".LauncherActivity"
MIN_SDK = 30     # Android 11: statx (the card's creation times)
TARGET_SDK = 35
ABI = "arm64-v8a"
NDK_VERSION = "28.2.13676358"   # r28c: clang 19, which the build requires (CMakeLists.txt's compiler check)
MIN_BUILD_TOOLS = (35, 0, 0)    # apksigner / aapt2 that know API 35
PAGE_ALIGN = 16384              # .so data in the APK: 16 KB pages (Android 15+ devices may use them)
CONTROL_PORT = 47615            # the game's control channel (src/debug/rig.cpp, ps2_control.cpp)
PC_PORT = CONTROL_PORT + 1  # the phone's control channel on the PC (adb forward): a game on this PC keeps 47615
BUILD_DIR_FILE = ".vcs-android-build-dir"
ANDROID_DIR = os.path.join(tc.ROOT, "android")


# ---- the build folder -----------------------------------------------------------------------------------------------

def build_dir(env=None, root=None, build=None):
    """VCS_ANDROID_BUILD_DIR, else the folder saved by `build-dir set` (.vcs-android-build-dir), else <build>/android."""
    env = os.environ if env is None else env
    root = root or tc.ROOT
    if env.get("VCS_ANDROID_BUILD_DIR"):
        return env["VCS_ANDROID_BUILD_DIR"]
    try:
        with open(os.path.join(root, BUILD_DIR_FILE), encoding="utf-8") as f:
            saved = f.read().strip()
        if saved:
            return saved
    except OSError:
        pass
    return os.path.join(build or tc.BUILD, "android")


def space_warnings(paths):
    """{"what": path} -> lines for every path with a space (the NDK and FFmpeg's configure handle them badly)."""
    out = []
    for what, path in paths.items():
        if path and " " in path:
            out.append("%s has a space: %s - if the Android build fails on it: python tools/android.py build-dir set "
                       "<a folder without spaces>" % (what, path) if what == "build folder" else
                       "%s has a space: %s - the NDK can fail on it; move it to a folder without spaces" % (what, path))
    return out


# ---- the NDK configure line ----------------------------------------------------------------------------------------

def _fwd(path):
    return path.replace("\\", "/")


def default_jobs(memory_mb, cores=None):
    """Compile jobs for the generated code: its unity batches take up to ~2 GB each, and the PC keeps running other
    things (a build with Ninja's cores + 2 ran a 16 GB PC out of memory): one job per 4 GB, 1..cores."""
    cores = cores or os.cpu_count() or 1
    return max(1, min(cores, memory_mb // 4096))


def total_memory_mb():
    if tc.IS_WINDOWS:
        import ctypes

        class Status(ctypes.Structure):
            _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong), ("total", ctypes.c_ulonglong),
                        ("avail", ctypes.c_ulonglong), ("page_total", ctypes.c_ulonglong),
                        ("page_avail", ctypes.c_ulonglong), ("virtual_total", ctypes.c_ulonglong),
                        ("virtual_avail", ctypes.c_ulonglong), ("extended", ctypes.c_ulonglong)]
        s = Status()
        s.length = ctypes.sizeof(Status)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(s))
        return s.total // (1024 * 1024)
    try:
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") // (1024 * 1024)
    except (ValueError, OSError, AttributeError):
        return 8192


def configure_args(ndk, source, build, opt, ninja, python, extra, jobs, glslang=None):
    """CMake's arguments for an Android tree. Pure: none of toolchain.py's host helpers (check_cpu, compiler_defines,
    drop_other_compiler) - they read and assume this PC. glslang: the host's (tools/shader_tools.py) - the Vulkan
    backend on; None: the null renderer only."""
    if opt not in ("none", "lto"):
        raise ValueError("--opt %s: none or lto on Android (no PGO training on a phone yet)" % opt)
    return ["-S", source, "-B", build, "-G", "Ninja",
            "-DVCS_COMPILE_JOBS=%d" % jobs, "-DPS2X_LTO_JOBS=%d" % jobs,
            "-DCMAKE_BUILD_TYPE=Release",
            "-DCMAKE_TOOLCHAIN_FILE=" + _fwd(os.path.join(ndk, "build", "cmake", "android.toolchain.cmake")),
            "-DANDROID_ABI=" + ABI,
            "-DANDROID_PLATFORM=%d" % MIN_SDK,
            "-DANDROID_STL=c++_static",
            "-DVCS_BUILD_TOOLS=OFF",
            "-DPS2X_CPU=ARM64_ANDROID",
            "-DVCS_RHI_VULKAN=" + ("ON" if glslang else "OFF"),
            "-DPS2X_ENABLE_AGRESSIVE_LOGS=OFF",
            "-DPS2X_LTO=" + ("THIN" if opt == "lto" else "OFF"),  # ReleaseMode.cmake: THIN / FULL / OFF
            "-DCMAKE_MAKE_PROGRAM=" + _fwd(ninja),
            "-DPython3_EXECUTABLE=" + _fwd(python)] + (["-DVCS_GLSLANG=" + _fwd(glslang)] if glslang else []) + \
        list(extra)


# ---- the manifest and the APK ---------------------------------------------------------------------------------------

# SDL's own list (android-project/app/src/main/AndroidManifest.xml): the activity is not restarted on these
CONFIG_CHANGES = ("layoutDirection|locale|grammaticalGender|fontScale|fontWeightAdjustment|orientation|uiMode|"
                  "screenLayout|screenSize|smallestScreenSize|keyboard|keyboardHidden|navigation")


def read_version():
    with open(os.path.join(tc.ROOT, "VERSION"), encoding="utf-8") as f:
        return f.read().strip()


def version_code(version=None):
    """VERSION (0.3.0) as Android's increasing number: 0.3.0 -> 300. Minor and patch below 100, or the numbers
    would not grow with the versions."""
    version = read_version() if version is None else version
    m = re.match(r"(\d+)\.(\d+)\.(\d+)", version)
    if not m or int(m.group(2)) >= 100 or int(m.group(3)) >= 100:
        raise ValueError("VERSION %r: major.minor.patch with minor and patch below 100" % version)
    return int(m.group(1)) * 10000 + int(m.group(2)) * 100 + int(m.group(3))


def manifest_xml(debuggable, label="VCS Recomp", version=None):
    from xml.sax.saxutils import quoteattr
    version = read_version() if version is None else version
    return """<?xml version="1.0" encoding="utf-8"?>
<manifest xmlns:android="http://schemas.android.com/apk/res/android"
    package="{pkg}" android:versionCode="{code}" android:versionName={version}>
    <uses-sdk android:minSdkVersion="{min}" android:targetSdkVersion="{target}" />
    <uses-feature android:name="android.hardware.touchscreen" android:required="false" />
    <uses-feature android:name="android.hardware.gamepad" android:required="false" />
    <uses-feature android:name="android.hardware.vulkan.level" android:required="false" />
    <!-- no network permission: the control channel for the test tools is an abstract Unix socket, reached through adb
         forward (DECISIONS.md 2026-11-15) -->
    <uses-permission android:name="android.permission.VIBRATE" />
    <application android:label={label} android:hasCode="true" android:extractNativeLibs="false"
        android:debuggable="{debug}" android:isGame="true" android:appCategory="game"
        android:hardwareAccelerated="true"
        android:icon="@mipmap/ic_launcher" android:roundIcon="@mipmap/ic_launcher">
        <!-- the launcher (launcher/ on Android): the app opens on it; its own process, as the game ends with
             _Exit; it starts the game (VCSActivity) with the disc chosen -->
        <activity android:name="{launcher}" android:exported="true" android:process=":launcher"
            android:launchMode="singleTask" android:screenOrientation="sensorLandscape"
            android:configChanges="{changes}"
            android:theme="@android:style/Theme.DeviceDefault.NoActionBar.Fullscreen">
            <meta-data android:name="android.app.lib_name" android:value="launcher" />
            <intent-filter>
                <action android:name="android.intent.action.MAIN" />
                <category android:name="android.intent.category.LAUNCHER" />
            </intent-filter>
        </activity>
        <!-- the game: started by the launcher, or directly by the test tools (tools/android.py run) -->
        <activity android:name="{activity}" android:exported="true" android:launchMode="singleInstance"
            android:alwaysRetainTaskState="true"
            android:screenOrientation="sensorLandscape" android:preferMinimalPostProcessing="true"
            android:configChanges="{changes}"
            android:theme="@android:style/Theme.DeviceDefault.NoActionBar.Fullscreen">
        </activity>
    </application>
</manifest>
""".format(pkg=PACKAGE, code=version_code(version), version=quoteattr(version), min=MIN_SDK, target=TARGET_SDK,
           debug="true" if debuggable else "false", label=quoteattr(label), activity=ACTIVITY, changes=CONFIG_CHANGES,
           launcher=LAUNCHER_ACTIVITY)


_FIXED_TIME = (1981, 1, 1, 0, 0, 0)  # every entry the same date: the same inputs give the same APK


def _entry(name, compress):
    info = zipfile.ZipInfo(name, date_time=_FIXED_TIME)
    info.compress_type = zipfile.ZIP_DEFLATED if compress else zipfile.ZIP_STORED
    info.external_attr = 0o644 << 16
    return info


def _write_aligned(zf, info, data, align):
    """A STORED entry whose data starts on `align` in the file: the local header's extra field is padded, in
    zipalign's own form (header 0xD935: the alignment, then zeros). zipfile writes the next local header at
    start_dir. An entry of 2 GB or more would get a zip64 extra after ours and lose the alignment: verify_apk reads
    the real header and says so."""
    name_len = len(info.filename.encode("utf-8"))
    start = zf.start_dir + 30 + name_len + 6
    pad = (-start) % align
    info.extra = struct.pack("<HHH", 0xD935, 2 + pad, align) + bytes(pad)
    zf.writestr(info, data)


def assemble_apk(out, base_apk, dex, libs, assets=None):
    """aapt2's base.apk (manifest, resources) + classes.dex + lib/arm64-v8a/<name> for libs {name: path} + assets/<name>
    for assets {name: path} -> an unsigned APK: the .so stored and 16 KB aligned (mapped from the APK:
    extractNativeLibs=false), other stored entries 4-aligned, the dex and the assets deflated."""
    tmp = out + ".tmp"
    with zipfile.ZipFile(base_apk) as base, zipfile.ZipFile(tmp, "w") as zf:
        names = base.namelist()
        ordered = (["AndroidManifest.xml"] if "AndroidManifest.xml" in names else []) + \
            [n for n in names if n != "AndroidManifest.xml"]
        for name in ordered:
            src = base.getinfo(name)
            data = base.read(name)
            # resources.arsc stored and 4-aligned whatever aapt2 did: targetSdk 30+ refuses it otherwise
            if src.compress_type == zipfile.ZIP_STORED or name == "resources.arsc":
                _write_aligned(zf, _entry(name, False), data, 4)
            else:
                zf.writestr(_entry(name, True), data, compresslevel=9)
        with open(dex, "rb") as f:
            zf.writestr(_entry("classes.dex", True), f.read(), compresslevel=9)
        for name in sorted(assets or {}):
            with open(assets[name], "rb") as f:
                zf.writestr(_entry("assets/" + name, True), f.read(), compresslevel=9)
        for name in sorted(libs):
            with open(libs[name], "rb") as f:
                _write_aligned(zf, _entry("lib/%s/%s" % (ABI, name), False), f.read(), PAGE_ALIGN)
    os.replace(tmp, out)


def zip_data_offset(path, name):
    """Where an entry's data starts in the file (its local header's own name / extra lengths)."""
    with zipfile.ZipFile(path) as z:
        info = z.getinfo(name)
    with open(path, "rb") as f:
        f.seek(info.header_offset)
        header = f.read(30)
    name_len, extra_len = struct.unpack("<HH", header[26:30])
    return info.header_offset + 30 + name_len + extra_len


def verify_apk(path, licenses=False, launcher=False):
    """Problems with an APK's layout, [] when fine: manifest, dex, libmain.so; only arm64-v8a; every .so stored and
    16 KB aligned (or Android extracts / refuses it); with licenses, every APK_LICENSES file under assets/licenses/
    (the game APK)."""
    problems = []
    with zipfile.ZipFile(path) as z:
        infos = {i.filename: i for i in z.infolist()}
    for need in ("AndroidManifest.xml", "classes.dex", "lib/%s/libmain.so" % ABI) + \
            (("lib/%s/liblauncher.so" % ABI,) if launcher else ()):
        if need not in infos:
            problems.append("missing " + need)
    if licenses:
        missing = [name for name, _, _ in APK_LICENSES if "assets/licenses/" + name not in infos]
        if missing:
            problems.append("missing assets/licenses/: " + ", ".join(missing))
    arsc = infos.get("resources.arsc")
    if arsc and (arsc.compress_type != zipfile.ZIP_STORED or zip_data_offset(path, "resources.arsc") % 4):
        problems.append("resources.arsc must be stored and 4-aligned (Android 11+ refuses the install)")
    for name, info in sorted(infos.items()):
        if not name.startswith("lib/"):
            continue
        abi = name.split("/")[1] if name.count("/") >= 2 else "?"
        if abi != ABI:
            problems.append("%s: ABI %s (only %s is built)" % (name, abi, ABI))
            continue
        if name.endswith(".so"):
            if info.compress_type != zipfile.ZIP_STORED:
                problems.append("%s is compressed: it must be stored to be mapped from the APK" % name)
            elif zip_data_offset(path, name) % PAGE_ALIGN:
                problems.append("%s is not %d-aligned" % (name, PAGE_ALIGN))
    return problems


# ---- the phone's GPU ------------------------------------------------------------------------------------------------

FULL_FEATURES = ("dualSrcBlend", "depthClamp", "shaderClipDistance")
FULL_CORE13 = ("dynamicRendering", "synchronization2", "shaderDemoteToHelperInvocation")
FULL_EXTENSIONS = ("VK_KHR_push_descriptor", "VK_KHR_swapchain")


def classify_gpu(vkjson):
    """`adb shell cmd gpu vkjson` (Android 10+) -> ("full" | "compat" | "unsupported", what the full path lacks).
    full: src/rhi/vulkan's requirements (rhi_vulkan.cpp, Vulkan 1.3 + those features); compat: Vulkan 1.1 with a
    swapchain (rhi_vulkan.cpp's compat profile, docs/ANDROID.md "Compat profile")."""
    devices = vkjson.get("devices") or []
    if not devices:
        return "unsupported", ["no Vulkan device"]
    d = devices[0]
    api = int(d.get("properties", {}).get("apiVersion", 0))
    major, minor = api >> 22, (api >> 12) & 0x3FF
    feats = d.get("features", {})
    core13 = (d.get("core13") or {}).get("features", {})
    exts = {e.get("extensionName") for e in d.get("extensions", [])}
    missing = []
    if (major, minor) < (1, 3):
        missing.append("Vulkan 1.3 (has %d.%d)" % (major, minor))
    missing += [f for f in FULL_FEATURES if not feats.get(f)]
    missing += [f for f in FULL_CORE13 if not core13.get(f)]
    missing += [e for e in FULL_EXTENSIONS if e not in exts]
    if not missing:
        return "full", []
    if (major, minor) >= (1, 1) and "VK_KHR_swapchain" in exts:
        return "compat", missing
    return "unsupported", missing


# ---- the SDK, NDK, JDK ----------------------------------------------------------------------------------------------

def find_sdk(env=None):
    env = os.environ if env is None else env
    candidates = [env.get("ANDROID_HOME"), env.get("ANDROID_SDK_ROOT")]
    if tc.IS_WINDOWS:
        candidates += [os.path.join(env.get("LOCALAPPDATA", ""), "Android", "Sdk"), "C:\\Android\\Sdk"]
    else:
        candidates += [os.path.expanduser("~/Android/Sdk"), os.path.expanduser("~/Library/Android/sdk")]
    for c in candidates:
        if c and os.path.isdir(os.path.join(c, "platform-tools")):
            return os.path.abspath(c)
    return None


def _version(name):
    return tuple(int(x) for x in re.findall(r"\d+", name)[:3])


def find_ndk(sdk):
    path = os.path.join(sdk, "ndk", NDK_VERSION)
    return path if os.path.isfile(os.path.join(path, "build", "cmake", "android.toolchain.cmake")) else None


def find_build_tools(sdk):
    dirs = [d for d in glob.glob(os.path.join(sdk, "build-tools", "*")) if os.path.isdir(d)]
    dirs = [d for d in dirs if "rc" not in os.path.basename(d) and _version(os.path.basename(d)) >= MIN_BUILD_TOOLS]
    return max(dirs, key=lambda d: _version(os.path.basename(d))) if dirs else None


def find_platform_jar(sdk):
    jar = os.path.join(sdk, "platforms", "android-%d" % TARGET_SDK, "android.jar")
    return jar if os.path.isfile(jar) else None


def exe(name):
    return name + (".exe" if tc.IS_WINDOWS else "")


def bat(name):
    return name + (".bat" if tc.IS_WINDOWS else "")


def find_java_tool(name, env=None):
    env = os.environ if env is None else env
    home = env.get("JAVA_HOME")
    if home and os.path.isfile(os.path.join(home, "bin", exe(name))):
        return os.path.join(home, "bin", exe(name))
    return shutil.which(name)


class Sdk:
    def __init__(self, env=None):
        self.root = find_sdk(env)
        self.ndk = find_ndk(self.root) if self.root else None
        self.build_tools = find_build_tools(self.root) if self.root else None
        self.jar = find_platform_jar(self.root) if self.root else None
        self.adb = os.path.join(self.root, "platform-tools", exe("adb")) if self.root else shutil.which("adb")
        self.javac = find_java_tool("javac", env)
        self.keytool = find_java_tool("keytool", env)

    def tool(self, name):
        """A build-tools program: aapt2 / zipalign are .exe, d8 / apksigner .bat on Windows."""
        for n in (exe(name), bat(name)):
            path = os.path.join(self.build_tools, n)
            if os.path.isfile(path):
                return path
        return None

    def missing(self):
        out = []
        if not self.root:
            out.append("the Android SDK (Android Studio, or the command-line tools; ANDROID_HOME)")
            return out
        if not self.ndk:
            out.append("NDK %s: %s \"ndk;%s\"" % (NDK_VERSION, self.sdkmanager(), NDK_VERSION))
        if not self.build_tools:
            out.append("build-tools 35 or newer: %s \"build-tools;35.0.0\"" % self.sdkmanager())
        if not self.jar:
            out.append("platform android-%d: %s \"platforms;android-%d\"" % (TARGET_SDK, self.sdkmanager(), TARGET_SDK))
        if not self.javac or not self.keytool:
            out.append("a JDK 17 or newer (javac, keytool; JAVA_HOME)")
        return out

    def sdkmanager(self):
        found = glob.glob(os.path.join(self.root, "cmdline-tools", "*", "bin", bat("sdkmanager")))
        return found[0] if found else "sdkmanager"


# ---- adb ------------------------------------------------------------------------------------------------------------

def adb(sdk, serial, *args, check=True, capture=True, binary=False, timeout=None):
    """adb with the arguments as given (Python passes them unchanged; Git Bash's path conversion only touches the
    command line that starts Python, so /sdcard/... paths given to this tool on Git Bash need MSYS_NO_PATHCONV=1)."""
    if not sdk.adb or not os.path.isfile(sdk.adb):
        tc.fail("adb not found: install the Android SDK's platform-tools (python tools/android.py doctor)", "no_adb")
    cmd = [sdk.adb] + (["-s", serial] if serial else []) + list(args)
    text = {} if binary else {"text": True, "encoding": "utf-8", "errors": "replace"}
    try:
        p = subprocess.run(cmd, capture_output=capture, timeout=timeout, **text)
    except subprocess.TimeoutExpired:  # a hung adb or phone (the launcher's page must not wait for ever)
        if check:
            tc.fail("adb %s did not answer within %d s" % (" ".join(args), timeout), "adb_failed")
        empty = b"" if binary else ""
        return subprocess.CompletedProcess(cmd, -1, empty, empty)
    if check and p.returncode != 0:
        tc.fail("adb %s failed: %s" % (" ".join(args), (p.stderr or p.stdout or "").strip() if capture else ""),
                "adb_failed")
    return p


def parse_devices(text):
    """`adb devices -l` -> [(serial, model)] of the phones ready for use (not unauthorized or offline)."""
    found = []
    for line in text.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2 and parts[1] == "device":
            model = next((p.split(":", 1)[1] for p in parts if p.startswith("model:")), "?")
            found.append((parts[0], model))
    return found


def devices(sdk):
    return parse_devices(adb(sdk, None, "devices", "-l").stdout)


def parse_device_states(text):
    """`adb devices -l` -> [{serial, model, state}] of every phone adb sees: "device" (ready), "unauthorized" (the USB
    debugging prompt on the phone not accepted yet), "offline" (a cable or adb hiccup) - `doctor --json` says which. The
    model only where adb gives it (a ready phone); never the name the owner gave the phone."""
    found = []
    for line in text.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2:
            model = next((p.split(":", 1)[1] for p in parts if p.startswith("model:")), "")
            found.append({"serial": parts[0], "model": model, "state": parts[1]})
    return found


def installed_from_pm(text):
    """`adb shell pm path <package>` -> the game is installed on that phone."""
    return any(line.strip().startswith("package:") for line in text.splitlines())


def doctor_report(tools, missing, warnings, phones, apk_path, apk_time, generated, build):
    """`doctor --json`: schema 1 - the tools' paths ("" when missing), what is missing,
    the warnings, whether generated/ is there (the build needs it), the game's APK, the phones with their state."""
    return {"schema": 1, "tools": dict(tools), "missing": list(missing), "warnings": list(warnings),
            "generated": bool(generated), "build_dir": build,
            "apk": {"path": apk_path, "exists": apk_time is not None, "time": int(apk_time or 0)},
            "phones": list(phones)}


def doctor_failure(error):
    """`doctor --json` when looking failed: still JSON, the reason in "error" (the launcher never gets a traceback)."""
    return {"schema": 1, "error": "%s: %s" % (type(error).__name__, error), "tools": {}, "missing": [], "warnings": [],
            "generated": False, "build_dir": "", "apk": {"path": "", "exists": False, "time": 0}, "phones": []}


def phone_backups_dir():
    """Phone backups: a folder of their own under the PC's backups (backup.py), so the Saves sheet's Restore list never
    offers one for the PC's card - a phone's card order (creation times) is not kept by its tar."""
    return os.path.join(backup.backups_dir(), "android")


def phone_backup_name(model, when):
    return "phone-%s-%s" % (re.sub(r"[^A-Za-z0-9_-]", "_", model or "phone"),
                            datetime.datetime.fromtimestamp(when).strftime("%Y%m%d-%H%M%S"))


def backup_zip_from_tar(data, out, source):
    """A phone's card (`run-as ... tar` of files/mc0, mc1) -> `out`, a zip in backup.py's format: its manifest, then
    folders and files in time order (the tar's modification times stand in for creation times). Only paths inside the
    cards. Returns (files, saves)."""
    entries, contents = [], {}
    with tarfile.open(fileobj=io.BytesIO(data)) as t:
        for m in t.getmembers():
            name = m.name.replace("\\", "/").strip("/")
            parts = name.split("/")
            if not name or parts[0] not in backup.CARDS or ".." in parts or not (m.isdir() or m.isfile()):
                continue
            entries.append((name, m.isdir(), float(m.mtime), float(m.mtime)))
            if m.isfile():
                contents[name] = t.extractfile(m).read()
    # a folder's mtime moves when a file is added to it, so a folder takes its earliest file's time when that is
    # earlier: folders before what is in them, as they were made
    earliest = {}
    for path, _, t, _ in entries:
        parts = path.split("/")
        for k in range(1, len(parts)):
            parent = "/".join(parts[:k])
            earliest[parent] = min(earliest.get(parent, t), t)
    entries = [(p, d, min(c, earliest.get(p, c)), m) for p, d, c, m in entries]
    entries.sort(key=lambda e: (e[2], e[0].count("/"), e[0]))
    manifest = {"created": int(time.time()), "source": source,
                "entries": [{"path": p, "dir": d, "ctime": c, "mtime": m} for p, d, c, m in entries]}
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(backup.MANIFEST, json.dumps(manifest, indent=1))
        for path, is_dir, _, _ in entries:
            if is_dir:
                z.writestr(path + "/", b"")
            else:
                z.writestr(path, contents[path])
    files = [e[0] for e in entries if not e[1]]
    return len(files), backup.count_saves(files)


def logcat_dump_args():
    """`adb logcat` once (-d: what the phone holds, then exit) with the game's tags - a command that ends."""
    return ["-d", "-v", "threadtime", "VCS:V", "SDL:V", "AndroidRuntime:E", "DEBUG:V", "libc:F", "*:S"]


ENV_PREFIXES = ("VCS_", "PS2X_", "SDL_")  # what VCSActivity takes from intent extras (debug builds only)


def wake_args():
    """`adb shell` to light the screen: `am start -W` waits for ever while it is off (some phones). The wake
    key, not POWER (that one toggles: it would turn a lit screen off)."""
    return ["shell", "input", "keyevent", "KEYCODE_WAKEUP"]


def start_args(env):
    """`adb shell am start` for the game with {NAME: value} as its environment (VCSActivity: intent extras "env.NAME",
    names VCS_ / PS2X_ / SDL_ only)."""
    args = ["shell", "am", "start", "-W", "-n", PACKAGE + "/" + ACTIVITY]
    for name in sorted(env):
        if not name.startswith(ENV_PREFIXES):
            raise ValueError("%s: only %s variables reach the game" % (name, " / ".join(ENV_PREFIXES)))
        # quoted for the phone's shell (adb shell joins the arguments): an empty value must stay one argument, and a
        # value with spaces or ; must not split or run
        args += ["--es", "env." + name, shlex.quote(str(env[name]))]
    return args


def test_env(env):
    """The PC's test-run settings (toolchain.test_window: original timing at 30 fps, the player's vcs.ini kept) for a
    run on the phone, with `env` on top. Not PS2X_HIDDEN: on a phone the window is the screen."""
    pinned = tc.test_window(dict(env))
    for desktop in ("PS2X_HIDDEN", "VCS_FULLSCREEN"):  # a phone has no desktop: the window is the screen
        if desktop not in env:
            pinned.pop(desktop, None)
    pinned["VCS_KEEP_SETTINGS"] = "1"
    return pinned


def player_env(env):
    """A run as the player starts it: only what was asked for."""
    return dict(env)


class LogLine:
    __slots__ = ("seconds", "tag", "text")

    def __init__(self, seconds, tag, text):
        self.seconds, self.tag, self.text = seconds, tag, text


_THREADTIME = re.compile(r"^(\d\d)-(\d\d) (\d\d):(\d\d):(\d\d\.\d+)\s+\d+\s+\d+ [VDIWEF] ([^:]*?)\s*: ?(.*)$")
_BRIEF = re.compile(r"^[VDIWEF]/([^(]*?)\s*\(\s*\d+\): ?(.*)$")


def logcat_lines(text):
    """logcat's text (-v threadtime or -v brief) -> LogLine(seconds since the day began or None, tag, the line)."""
    out = []
    for raw in text.splitlines():
        m = _THREADTIME.match(raw)
        if m:
            seconds = int(m.group(3)) * 3600 + int(m.group(4)) * 60 + float(m.group(5))
            out.append(LogLine(seconds, m.group(6), m.group(7)))
            continue
        m = _BRIEF.match(raw)
        if m:
            out.append(LogLine(None, m.group(1), m.group(2)))
    return out


def read_line(sock, timeout):
    """One line from a socket (without its newline), "" when it closes first: an answer can come in pieces."""
    sock.settimeout(timeout)
    data = b""
    while b"\n" not in data:
        chunk = sock.recv(4096)
        if not chunk:
            break
        data += chunk
    return data.split(b"\n", 1)[0].decode("utf-8", "replace") if b"\n" in data else ""


def pick_serial(sdk, serial):
    if serial:
        return serial
    seen = parse_device_states(adb(sdk, None, "devices", "-l").stdout)
    found = [(d["serial"], d["model"]) for d in seen if d["state"] == "device"]
    if len(found) == 1:
        return found[0][0]
    if not found and any(d["state"] == "unauthorized" for d in seen):
        tc.fail("the phone does not allow this PC yet: accept the USB debugging prompt on its screen", "unauthorized")
    if not found:
        tc.fail("no phone over adb (USB debugging on, the cable in, the prompt on the phone accepted)", "no_device")
    tc.fail("several phones: pick one with --serial (%s)" % ", ".join("%s %s" % f for f in found), "several_devices")


# ---- commands -------------------------------------------------------------------------------------------------------

def doctor_json():
    """`doctor --json`: always one JSON object on stdout."""
    try:
        sdk = Sdk()
        tools = {"sdk": sdk.root or "", "ndk": sdk.ndk or "", "build_tools": sdk.build_tools or "",
                 "platform": sdk.jar or "", "jdk": sdk.javac or ""}
        phones = []
        if sdk.root and os.path.isfile(sdk.adb or ""):
            phones = parse_device_states(adb(sdk, None, "devices", "-l", check=False, timeout=30).stdout)
            for phone in phones:  # the page offers Install or Play by it
                phone["installed"] = phone["state"] == "device" and installed_from_pm(
                    adb(sdk, phone["serial"], "shell", "pm", "path", PACKAGE, check=False, timeout=15).stdout)
        apk = os.path.join(game_tree(), "vcs-debug.apk")
        generated = os.path.isdir(os.path.join(tc.ROOT, "generated"))  # what cmd_build asks for
        report = doctor_report(tools, sdk.missing(), space_warnings({"build folder": build_dir(), "SDK": sdk.root,
                                                                      "NDK": sdk.ndk}),
                               phones, apk, os.path.getmtime(apk) if os.path.isfile(apk) else None, generated, build_dir())
    except Exception as e:  # noqa: BLE001 - the launcher must get an answer
        report = doctor_failure(e)
    print(json.dumps(report))
    return 0


def cmd_doctor(args):
    if getattr(args, "json", False):
        return doctor_json()
    sdk = Sdk()
    print("[android] SDK        %s" % (sdk.root or "missing"))
    print("[android] NDK        %s" % (sdk.ndk or "missing (%s)" % NDK_VERSION))
    print("[android] build-tools %s" % (sdk.build_tools or "missing (35+)"))
    print("[android] platform   %s" % (sdk.jar or "missing (android-%d)" % TARGET_SDK))
    print("[android] JDK        %s" % (sdk.javac or "missing"))
    print("[android] build dir  %s" % build_dir())
    for w in space_warnings({"build folder": build_dir(), "SDK": sdk.root, "NDK": sdk.ndk}):
        print("[android] warning: " + w)
    missing = sdk.missing()
    for m in missing:
        print("[android] missing: " + m)
    if sdk.root and os.path.isfile(sdk.adb or ""):
        for serial, model in devices(sdk):
            print("[android] phone      %s %s" % (serial, model))
    tc.event(type="android_doctor", sdk=sdk.root, ndk=sdk.ndk, missing=missing)
    return 1 if missing else 0


def cmd_check(args):
    sdk = Sdk()
    serial = pick_serial(sdk, args.serial)
    raw = adb(sdk, serial, "shell", "cmd", "gpu", "vkjson").stdout
    try:
        info = json.loads(raw)
    except ValueError:
        tc.fail("the phone did not describe its GPU (cmd gpu vkjson needs Android 10+): %s" % raw.strip()[:200],
                "no_vkjson")
    profile, missing = classify_gpu(info)
    model = adb(sdk, serial, "shell", "getprop", "ro.product.model").stdout.strip()
    release = adb(sdk, serial, "shell", "getprop", "ro.build.version.sdk").stdout.strip()
    print("[android] %s (API %s): %s" % (model, release, {"full": "the full Vulkan path", "compat":
          "the Vulkan compat profile (docs/ANDROID.md 'Compat profile')", "unsupported": "not supported"}[profile]))
    if missing:
        print("[android] the full path lacks: " + ", ".join(missing))
    if release.isdigit() and int(release) < MIN_SDK:
        print("[android] Android API %s is older than %d: not supported" % (release, MIN_SDK))
    tc.event(type="android_check", serial=serial, model=model, profile=profile, missing=missing)
    return 0 if profile != "unsupported" else 1


def cmd_build_dir(args):
    path = os.path.join(tc.ROOT, BUILD_DIR_FILE)
    if args.action == "set":
        with open(path, "w", encoding="utf-8") as f:
            f.write(os.path.abspath(args.path) + "\n")
    elif args.action == "reset" and os.path.isfile(path):
        os.remove(path)
    print(build_dir())
    for w in space_warnings({"build folder": build_dir()}):
        print("[android] warning: " + w)
    return 0


def debug_keystore():
    """~/.android/debug.keystore (Android Studio's; made with keytool when missing): the same key for every build on
    this PC, so updates install over the old APK and keep the game's saves."""
    return os.path.join(os.path.expanduser("~"), ".android", "debug.keystore")


def ensure_keystore(sdk):
    ks = debug_keystore()
    if not os.path.isfile(ks):
        os.makedirs(os.path.dirname(ks), exist_ok=True)
        subprocess.run([sdk.keytool, "-genkeypair", "-keystore", ks, "-storepass", "android", "-keypass", "android",
                        "-alias", "androiddebugkey", "-keyalg", "RSA", "-keysize", "2048", "-validity", "10000",
                        "-dname", "CN=Android Debug,O=Android,C=US"], check=True, capture_output=True)
    return ks


def dep_source_dir(tree, name, cache_text=None):
    """A FetchContent library's source folder in a configured tree: FETCHCONTENT_SOURCE_DIR_<NAME> when deps/ supplied
    it (a release), else FetchContent's own (_deps/<name>-src)."""
    if cache_text is None:
        try:
            with open(os.path.join(tree, "CMakeCache.txt"), encoding="utf-8", errors="replace") as f:
                cache_text = f.read()
        except OSError:
            cache_text = ""
    m = re.search(r"^FETCHCONTENT_SOURCE_DIR_%s:[A-Z]+=(.+)$" % re.escape(name.upper()), cache_text, re.M)
    return m.group(1).strip() if m else os.path.join(tree, "_deps", name.lower() + "-src")


def sdl_source_dir(tree, cache_text=None):
    """SDL3's source folder of a configured tree. The Java glue must come from the same SDL as the native code
    (SDLActivity refuses a version mismatch)."""
    return dep_source_dir(tree, "sdl3", cache_text)


# The licences of what is built into the game APK, as assets/licenses/<name> (Apache-2.0 - libmpeg2,
# LLVM's runtime - wants its LICENSE and NOTICE with every binary; BSD, MIT and zlib their texts). (name in the APK,
# where: "root" for this repository, "ndk" for the NDK, or a FetchContent name; the file inside - a * matches one
# folder). Files libchdr's copies lack are in android/licenses/: zstd v1.5.7's, miniz 3.1.1's (its MIT header), and
# ImGui's built-in font ProggyClean (MIT). SDL3's static library carries two BSD parts of its own (hidapi, the YUV
# conversion); c++_static links libc++ / libc++abi / compiler-rt (the NDK toolchain's NOTICE). A new library in the APK
# gets its line here; test_android.py checks the FetchContent names against tools/deps.py's android list.
APK_LICENSES = (
    ("gta-vcs-recomp.txt", "root", "LICENSE"),
    ("PS2Recomp.txt", "root", "third_party/PS2Recomp/LICENSE"),
    ("SDL3.txt", "sdl3", "LICENSE.txt"),
    ("SDL3-hidapi.txt", "sdl3", "src/hidapi/LICENSE-bsd.txt"),
    ("SDL3-yuv2rgb.txt", "sdl3", "src/video/yuv2rgb/LICENSE"),
    ("libmpeg2-LICENSE.txt", "libmpeg2", "LICENSE"),
    ("libmpeg2-NOTICE.txt", "libmpeg2", "NOTICE"),
    ("libchdr.txt", "libchdr", "LICENSE.txt"),
    ("lzma.txt", "libchdr", "deps/lzma-*/LICENSE"),
    ("zstd.txt", "root", "android/licenses/zstd-LICENSE.txt"),
    ("miniz.txt", "root", "android/licenses/miniz-LICENSE.txt"),
    ("ProggyClean.txt", "root", "android/licenses/ProggyClean-LICENSE.txt"),
    ("llvm-runtime.txt", "ndk", "toolchains/llvm/prebuilt/*/NOTICE"),
    ("zlib.txt", "zlib", "LICENSE"),
    ("imgui.txt", "imgui", "LICENSE.txt"),
    ("sse2neon.txt", "sse2neon", "LICENSE"),
    ("volk.txt", "volk", "LICENSE.md"),
    ("Vulkan-Headers.txt", "vulkanheaders", "LICENSE.md"),
    ("Vulkan-Headers-Apache-2.0.txt", "vulkanheaders", "LICENSES/Apache-2.0.txt"),
    ("Vulkan-Headers-MIT.txt", "vulkanheaders", "LICENSES/MIT.txt"),
    ("VulkanMemoryAllocator.txt", "vulkanmemoryallocator", "LICENSE.txt"),
    # the phone launcher's text (liblauncher.so, its own tree): FreeType under the FTL, whose credit the launcher's
    # Help page shows
    ("FreeType.txt", "freetype", "LICENSE.TXT"),
    ("FreeType-FTL.txt", "freetype", "docs/FTL.TXT"),
)


def license_files(tree, ndk, other_trees=()):
    """{name in assets/licenses/: path} for APK_LICENSES in configured trees (the game's, then others: the launcher's)
    and the NDK they were built with; stops the build when one is missing."""
    caches = []
    for t in (tree,) + tuple(other_trees):
        try:
            with open(os.path.join(t, "CMakeCache.txt"), encoding="utf-8", errors="replace") as f:
                caches.append((t, f.read()))
        except OSError:
            caches.append((t, ""))
    files = {}
    for name, where, rel in APK_LICENSES:
        bases = [tc.ROOT] if where == "root" else [ndk] if where == "ndk" else \
            [dep_source_dir(t, where, text) for t, text in caches]
        found = []
        for base in bases:
            found = found or sorted(glob.glob(os.path.join(base, *rel.split("/"))))
        if not found:
            tc.fail("the licence for %s is missing: %s" % (name, os.path.join(base, rel)), "apk_failed")
        files[name] = found[-1]
    return files


def sdl_java_dir(source_dir):
    return os.path.join(source_dir, "android-project", "app", "src", "main", "java")


def icon_res():
    """The app's icon as Android resources: the launcher's own picture (launcher/make_icon.py write_android_res),
    drawn into the Android build folder once and again only when make_icon.py changes (it takes about two minutes)."""
    make_icon_py = os.path.join(tc.ROOT, "launcher", "make_icon.py")
    folder = os.path.join(build_dir(), "icon", "res")  # only resources in it: aapt2 compiles the whole folder
    stamp = os.path.join(build_dir(), "icon", "source-sha256")
    with open(make_icon_py, "rb") as f:
        digest = hashlib.sha256(f.read()).hexdigest()
    try:
        with open(stamp, encoding="utf-8") as f:
            if f.read().strip() == digest:
                return folder
    except OSError:
        pass
    print("[android] drawing the app's icon (once; about two minutes)")
    shutil.rmtree(folder, ignore_errors=True)
    sys.path.insert(0, os.path.dirname(make_icon_py))
    import make_icon
    make_icon.write_android_res(folder)
    with open(stamp, "w", encoding="utf-8") as f:
        f.write(digest)
    return folder


def package_apk(sdk, out_dir, libs, sdl_source, debuggable=True, label="VCS Recomp", licenses=None):
    """libs {name: path} (libmain.so among them) -> a signed APK in out_dir. SDL's Java + ours (android/java);
    licenses {name: path} as assets/licenses/ (the game APK: license_files)."""
    os.makedirs(out_dir, exist_ok=True)
    work = os.path.join(out_dir, "apk-work")
    shutil.rmtree(work, ignore_errors=True)
    os.makedirs(os.path.join(work, "classes"))
    manifest = os.path.join(work, "AndroidManifest.xml")
    with open(manifest, "w", encoding="utf-8", newline="\n") as f:
        f.write(manifest_xml(debuggable, label=label))
    base = os.path.join(work, "base.apk")
    tc.stage("apk", "Packaging the APK")
    run = lambda cmd, what: _run(cmd, os.path.join(work, what + ".log"), what)  # noqa: E731
    compiled = os.path.join(work, "res.zip")
    run([sdk.tool("aapt2"), "compile", "--dir", icon_res(), "-o", compiled], "aapt2-compile")
    run([sdk.tool("aapt2"), "link", "-o", base, "-I", sdk.jar, "--manifest", manifest,
         "--min-sdk-version", str(MIN_SDK), "--target-sdk-version", str(TARGET_SDK), compiled], "aapt2")
    sdl_java = sorted(glob.glob(os.path.join(sdl_java_dir(sdl_source), "org", "libsdl", "app", "*.java")))
    if not sdl_java:
        tc.fail("SDL's Java sources are missing (android-project under %s)" % sdl_source, "apk_failed")
    sources = sdl_java + sorted(glob.glob(os.path.join(ANDROID_DIR, "java", "**", "*.java"), recursive=True))
    listing = os.path.join(work, "sources.txt")
    with open(listing, "w", encoding="utf-8") as f:
        f.write("\n".join('"%s"' % s.replace("\\", "/") for s in sources))
    run([sdk.javac, "-source", "8", "-target", "8", "-nowarn", "-Xlint:-options", "-encoding", "UTF-8",
         "-bootclasspath", sdk.jar, "-d", os.path.join(work, "classes"), "@" + listing], "javac")
    # one jar for d8: its .bat on Windows goes through cmd.exe, whose command line ends at 8191 characters
    jar = os.path.join(work, "classes.jar")
    classes_dir = os.path.join(work, "classes")
    with zipfile.ZipFile(jar, "w") as z:
        for path in sorted(glob.glob(os.path.join(classes_dir, "**", "*.class"), recursive=True)):
            z.write(path, os.path.relpath(path, classes_dir).replace(os.sep, "/"))
    run([sdk.tool("d8"), "--release", "--min-api", str(MIN_SDK), "--lib", sdk.jar, "--output", work, jar], "d8")
    unsigned = os.path.join(work, "unsigned.apk")
    assets = {"licenses/" + k: v for k, v in (licenses or {}).items()}
    assemble_apk(unsigned, base, os.path.join(work, "classes.dex"), libs, assets=assets)
    problems = verify_apk(unsigned, licenses=licenses is not None, launcher="liblauncher.so" in libs)
    if problems:
        tc.fail("the APK's layout is wrong: " + "; ".join(problems), "apk_failed")
    apk = os.path.join(out_dir, "vcs-%s.apk" % ("debug" if debuggable else "release"))
    run([sdk.tool("apksigner"), "sign", "--ks", ensure_keystore(sdk), "--ks-pass", "pass:android",
         "--key-pass", "pass:android", "--out", apk, unsigned], "apksigner")
    problems = verify_apk(apk, licenses=licenses is not None, launcher="liblauncher.so" in libs)  # signing rewrites the file
    if problems:
        tc.fail("the signed APK's layout is wrong: " + "; ".join(problems), "apk_failed")
    return apk


def _run(cmd, log, what):
    with open(log, "w", encoding="utf-8") as f:
        p = subprocess.run(cmd, stdout=f, stderr=subprocess.STDOUT, cwd=tc.ROOT)
    if p.returncode != 0:
        print(tc.tail(log, 30))
        tc.fail("%s failed (log: %s)" % (what, tc.show(log)), "apk_failed", log)


def configure_and_build(source, tree, target, opt, label, jobs=None, vulkan=False):
    sdk = Sdk()
    missing = sdk.missing()
    if missing:
        tc.fail("missing for the Android build: " + "; ".join(missing), "android_missing")
    env = dict(os.environ)
    tools = tc.build_tools(env)
    tc.fix_future_files()
    jobs = jobs or default_jobs(total_memory_mb())
    glslang = None
    if vulkan:  # the host's glslang for the SPIR-V shaders (built once from pinned sources)
        import shader_tools
        glslang = shader_tools.ensure(tc.build_env())["glslang"]
    force = tc.drop_foreign_cache(tree, source) or tc.stale_tools(tree) or tc.python_changed(tree)
    lto = "THIN" if opt == "lto" else "OFF"
    if os.path.isfile(os.path.join(tree, "CMakeCache.txt")) and \
            (tc.cached_value(tree, "PS2X_LTO") != lto or tc.cached_value(tree, "VCS_COMPILE_JOBS") != str(jobs) or
             (tc.cached_value(tree, "VCS_RHI_VULKAN") or "OFF") != ("ON" if vulkan else "OFF")):
        force = True
    if force or not os.path.isfile(os.path.join(tree, "build.ninja")):
        args = configure_args(sdk.ndk, source, tree, opt, tools["ninja"], sys.executable, tc.deps_defines(), jobs,
                              glslang)
        print("[android] configuring %s: --opt %s, %d compile jobs" % (tc.show(tree), opt, jobs))
        tc.stage("configure", "Configuring the Android build (CMake, NDK %s)" % NDK_VERSION)
        log = os.path.join(tree, "configure.log")
        if tc.run_with_progress([tools["cmake"]] + args, log, "[android] configure " + label, env=env) != 0:
            print(tc.tail(log, 30))
            tc.fail("CMake configure failed (log: %s)" % tc.show(log), "configure_failed", log)
    if not tc.cmake_build(env, target, "android-%s-build.log" % label, build_dir=tree):
        tc.fail("the Android build of %s failed (log: build/android-%s-build.log)" % (target, label), "build_failed")
    return sdk


def game_tree():
    return os.path.join(build_dir(), "game")


def launcher_tree():
    return os.path.join(build_dir(), "launcher")


def cmd_build(args):
    """The game as libmain.so (docs/ANDROID.md "Null renderer"): the PC's generated/ (python tools/build.py --recompile)
    compiled with the NDK, then the APK."""
    if not os.path.isdir(os.path.join(tc.ROOT, "generated")):
        tc.fail("no generated code yet: python tools/build.py --recompile <your disc> first", "no_generated")
    tree = game_tree()
    sdk = configure_and_build(tc.ROOT, tree, "ps2EntryRunner", args.opt, "game", args.jobs, vulkan=not args.no_vulkan)
    lib = os.path.join(tree, "libmain.so")
    if not os.path.isfile(lib):
        tc.fail("the build made no libmain.so in %s" % tc.show(tree), "build_failed")
    # the phone launcher: launcher/ as liblauncher.so, the app's entry; always with Vulkan (its only renderer)
    launcher = launcher_tree()
    configure_and_build(os.path.join(tc.ROOT, "launcher"), launcher, "launcher", args.opt, "launcher", args.jobs, vulkan=True)
    if not os.path.isfile(os.path.join(launcher, "liblauncher.so")):
        tc.fail("the build made no liblauncher.so in %s" % tc.show(launcher), "build_failed")
    apk = package_game(sdk, tree, launcher)
    print("[android] %s (libmain.so %.1f MB, APK %.1f MB)" % (tc.show(apk), os.path.getsize(lib) / 1e6,
                                                              os.path.getsize(apk) / 1e6))
    tc.event(type="android_build", apk=apk)
    return 0


def package_game(sdk, tree, launcher):
    """The APK: libmain.so (the game) and liblauncher.so (the phone launcher, the app's entry), each a copy without its
    debug sections (the trees keep the full ones for llvm-symbolizer / ndk-stack): the dynamic symbols stay, so the
    crash handler still names functions."""
    strip = os.path.join(sdk.ndk, "toolchains", "llvm", "prebuilt", ndk_host(), "bin", exe("llvm-strip"))
    libs = {}
    for name, where in (("libmain.so", tree), ("liblauncher.so", launcher)):
        stripped = os.path.join(tree, "apk-lib", name)
        os.makedirs(os.path.dirname(stripped), exist_ok=True)
        subprocess.run([strip, "--strip-debug", "-o", stripped, os.path.join(where, name)], check=True)
        libs[name] = stripped
    return package_apk(sdk, tree, libs, sdl_source_dir(tree), licenses=license_files(tree, sdk.ndk, (launcher,)))


def ndk_host():
    return "windows-x86_64" if tc.IS_WINDOWS else "darwin-x86_64" if tc.IS_MACOS else "linux-x86_64"


def external_files_dir():
    """The app's external folder as adb sees it (SDL_GetAndroidExternalStoragePath on the phone)."""
    return "/sdcard/Android/data/%s/files" % PACKAGE


def cmd_install_game(args):
    sdk = Sdk()
    apk = os.path.join(game_tree(), "vcs-debug.apk")
    if not os.path.isfile(apk):
        tc.fail("no game APK yet: python tools/android.py build", "no_apk")
    install(sdk, pick_serial(sdk, args.serial), apk)
    print("[android] installed " + tc.show(apk))
    return 0


def cmd_push(args):
    """The disc (.iso or .chd) into the app's external folder, where the game looks for it (src/main.cpp locateIso).
    Only one disc there: the game takes the first it finds."""
    sdk = Sdk()
    serial = pick_serial(sdk, args.serial)
    if not os.path.isfile(args.disc):
        tc.fail("no such disc image: " + args.disc, "no_disc")
    remote_dir = external_files_dir()
    adb(sdk, serial, "shell", "mkdir", "-p", shlex.quote(remote_dir))
    name = os.path.basename(args.disc)
    tc.stage("push", "Copying the disc to the phone")
    adb(sdk, serial, "push", args.disc, remote_dir + "/" + name, capture=False)
    print("[android] %s -> %s/%s" % (args.disc, remote_dir, name))
    # the others only once the new one is there (a failed copy keeps the old disc)
    listing = adb(sdk, serial, "shell", "ls", "-1", shlex.quote(remote_dir), check=False).stdout
    for old in other_discs(listing, name):
        adb(sdk, serial, *remote_rm(remote_dir, old))
        print("[android] removed the other disc " + old)
    return 0


def other_discs(listing, keep):
    """`ls -1` of the app's folder -> the disc images in it but `keep` (names may have spaces)."""
    return [n for n in (l.strip("\r") for l in listing.split("\n")) if n and n != keep and n.lower().endswith((".iso", ".chd"))]


def remote_rm(remote_dir, name):
    """adb's arguments to remove one file: adb shell joins them into one command line for the phone's shell, so the
    path is quoted for it."""
    return ["shell", "rm", "-f", shlex.quote(remote_dir + "/" + name)]


def parse_env(items):
    env = {}
    for item in items or []:
        name, sep, value = item.partition("=")
        if not sep:
            raise SystemExit("--env %s: NAME=VALUE" % item)
        env[name] = value
    return env


def run_game(sdk, serial, env, seconds, log_path, stop=True, actions=()):
    """Starts the game with `env`, follows its log into log_path for `seconds` (0: until the process ends); the
    process is stopped at the end unless stop=False. actions: [(seconds after the start, callable)], each run once
    when its time has come (the lifecycle check's Home / back). Returns (log text, still running at the end)."""
    pending = sorted(actions, key=lambda a: a[0])
    adb(sdk, serial, "shell", "am", "force-stop", PACKAGE)  # singleInstance: a running game would keep its old env
    adb(sdk, serial, "logcat", "-c", check=False)
    # from this moment on, by the phone's clock: lines of an earlier run never count, even where -c failed
    since = adb(sdk, serial, "shell", "date", "+%m-%d\\ %H:%M:%S.000").stdout.strip()
    adb(sdk, serial, *wake_args(), check=False)  # am start -W hangs with the screen off
    adb(sdk, serial, *start_args(env))
    os.makedirs(os.path.dirname(os.path.abspath(log_path)), exist_ok=True)
    cmd = [sdk.adb, "-s", serial, "logcat", "-v", "threadtime", "-T", since, "VCS:V", "SDL:V", "SDL/APP:V",
           "AndroidRuntime:E", "DEBUG:V", "libc:F", "*:S"]
    start = time.time()
    running = True
    with open(log_path, "w", encoding="utf-8", errors="replace") as f:
        proc = subprocess.Popen(cmd, stdout=f, stderr=subprocess.STDOUT)
        try:
            while True:
                time.sleep(1 if pending else 2)
                elapsed = time.time() - start
                while pending and pending[0][0] <= elapsed:
                    pending.pop(0)[1]()
                pid = adb(sdk, serial, "shell", "pidof", PACKAGE, check=False).stdout.strip()
                running = bool(pid)
                if not running and elapsed > 5:
                    break
                if seconds and elapsed >= seconds:
                    break
        finally:
            time.sleep(1)
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
    if stop and running:
        adb(sdk, serial, "shell", "am", "force-stop", PACKAGE)
    with open(log_path, encoding="utf-8", errors="replace") as f:
        return f.read(), running


# ---- the rig on a phone: rig.Game.start with VCS_TARGET=android[:serial] -------------------------------------

CONTROL_SOCKET = "vcs-control"  # the phone's control channel: an abstract Unix socket (ps2_control.cpp on Android)


def session_data_dir(name):
    """The game's VCS_DATA_DIR for a rig run: a folder of its own inside the app's internal storage, set up through
    run-as (debug builds), so the app owns what is in it. Not the external folder: what shell creates there the app
    cannot write. The player's own card (files/mc0) is never touched."""
    return "/data/user/0/%s/files/%s" % (PACKAGE, name)


def card_tar(local_mc0):
    """A card folder (mc0) as an uncompressed tar, its entries under mc0/ - for card_install_args' stdin."""
    import io
    import tarfile
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.USTAR_FORMAT) as t:
        t.add(local_mc0, arcname="mc0")
    return buffer.getvalue()


def card_install_args(name):
    """adb's arguments that unpack card_tar's bytes (stdin) into the session folder, as the app (run-as). One string:
    adb exec-in joins its arguments with spaces for the phone's shell, so sh -c's command is quoted as a whole."""
    command = "mkdir -p files/%s && tar -xf - -C files/%s" % (name, name)
    return ["exec-in", "run-as %s sh -c %s" % (PACKAGE, shlex.quote(command))]


def app_path(data_name, relative):
    """A file in a session's folder as the game on the phone names it (for gamectl screenshot)."""
    return session_data_dir(data_name) + "/" + relative


def pull_args(data_name, relative):
    """adb's arguments that print a session file to stdout as the app: exec-out keeps binary data (PNG) intact."""
    return ["exec-out", "run-as %s cat %s" % (PACKAGE, shlex.quote("files/%s/%s" % (data_name, relative)))]


def pull_app_file(sdk, serial, data_name, relative, local_path):
    """A session file (a screenshot) to the PC. False when it is not there."""
    p = subprocess.run([sdk.adb, "-s", serial] + pull_args(data_name, relative), capture_output=True)
    if p.returncode != 0 or not p.stdout or p.stdout.startswith(b"cat:"):
        return False
    os.makedirs(os.path.dirname(os.path.abspath(local_path)), exist_ok=True)
    with open(local_path, "wb") as f:
        f.write(p.stdout)
    return True


def run_as(sdk, serial, command, check=True):
    return adb(sdk, serial, "shell", "run-as", PACKAGE, "sh", "-c", shlex.quote(command), check=check)


def session_env(env, data_dir):
    """A rig run's environment on the phone: the PC's test settings, the control channel on, its own data folder."""
    out = test_env(dict(env))
    out.pop("PS2X_CONTROL_PORT", None)  # a TCP port number means nothing on the phone (an abstract socket there)
    out["PS2X_CONTROL"] = "1"
    out["VCS_DATA_DIR"] = data_dir
    return out


def forward_args(pc_port):
    return ["forward", "tcp:%d" % pc_port, "localabstract:" + CONTROL_SOCKET]


def proc_status_memory(text):
    """/proc/<pid>/status -> (VmData, VmRSS, RssAnon + VmSwap) in MB - memcheck.py's private bytes, working set and
    memory; None when the fields are not there (the process gone). The swapped-out part counts: a phone compresses
    anonymous pages into zram, where a leak would go on while RssAnon stays flat."""
    v = {}
    for line in text.splitlines():
        k, _, rest = line.partition(":")
        if k in ("VmData", "VmRSS", "RssAnon", "VmSwap") and rest.split():
            v[k] = int(rest.split()[0]) / 1024.0  # kB
    if "VmData" not in v:
        return None
    anon = v["RssAnon"] + v.get("VmSwap", 0.0) if "RssAnon" in v else None
    return v["VmData"], v.get("VmRSS"), anon


class PhoneProcess:
    """A game on the phone as rig.Game holds a process: poll() / wait() / kill() / memory(); its logcat followed into a
    file."""

    remote = True

    def __init__(self, sdk, serial, logcat, pc_port=None):
        self.sdk, self.serial, self.logcat, self.pc_port = sdk, serial, logcat, pc_port
        self.pid = None        # no PC process
        self.returncode = None

    def memory(self):
        """The game's (VmData, VmRSS, RssAnon) in MB, as memcheck.py's memory() gives them on the PC; None when it is
        not running. Read as the app (run-as): its /proc entry belongs to it."""
        pid = adb(self.sdk, self.serial, "shell", "pidof", PACKAGE, check=False).stdout.strip().split()
        if not pid:
            return None
        r = adb(self.sdk, self.serial, "shell", "run-as %s cat /proc/%s/status" % (PACKAGE, pid[0]), check=False)
        return proc_status_memory(r.stdout or "")

    def poll(self):
        r = adb(self.sdk, self.serial, "shell", "pidof", PACKAGE, check=False)
        if r.stdout.strip():
            return None
        # pidof finds nothing: exit 1, no output. adb itself failing (the cable out, the phone offline) is not an
        # exit of the game - it says so on stderr or with another code
        if r.returncode not in (0, 1) or "error" in (r.stderr or "").lower():
            raise RuntimeError("the phone %s does not answer: %s" % (self.serial, (r.stderr or "").strip()))
        self._end()
        self.returncode = 0
        return 0

    def wait(self, timeout=None):
        end = time.time() + (timeout if timeout is not None else 1e9)
        while time.time() < end:
            if self.poll() is not None:
                return 0
            time.sleep(1)
        raise subprocess.TimeoutExpired("game on " + self.serial, timeout)

    def kill(self):
        adb(self.sdk, self.serial, "shell", "am", "force-stop", PACKAGE, check=False)
        self._end()
        self.returncode = -9

    def _end(self):
        """The forward removed (a stale one accepts and closes at once: gamectl would read "" instead of failing to
        connect) and the log closed."""
        if self.pc_port:
            adb(self.sdk, self.serial, "forward", "--remove", "tcp:%d" % self.pc_port, check=False)
            self.pc_port = None
        if self.logcat and self.logcat.poll() is None:
            time.sleep(1)
            self.logcat.terminate()
            try:
                self.logcat.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.logcat.kill()


def start_session(serial=None, env=None, name="rig", card_mc0=None, data_name="rig-data", pc_port=PC_PORT):
    """Starts the game on the phone for the rig: its own data folder (a card copy pushed in, or empty), the control
    channel forwarded to pc_port, logcat into build/run/<name>.log. Returns (PhoneProcess, log path).
    One game per phone: one package and one socket name - a game already running there is stopped (with a word)."""
    sdk = Sdk()
    serial = pick_serial(sdk, serial)
    data = session_data_dir(data_name)
    if adb(sdk, serial, "shell", "pidof", PACKAGE, check=False).stdout.strip():
        print("[android] a game was running on %s: stopped for this one (one game per phone)" % serial)
    adb(sdk, serial, "shell", "am", "force-stop", PACKAGE)
    run_as(sdk, serial, "rm -rf files/%s" % data_name)  # the game makes the folder itself (as the app)
    if card_mc0:
        p = subprocess.run([sdk.adb, "-s", serial] + card_install_args(data_name), input=card_tar(card_mc0),
                           capture_output=True)
        # exec-in reports adb's own failures only, not the phone's command: the card is checked where it should be
        # (which also waits out the unpack before the start)
        there = run_as(sdk, serial, "test -d files/%s/mc0 && echo yes" % data_name, check=False).stdout.strip()
        if p.returncode != 0 or there != "yes":
            tc.fail("the card copy did not reach the phone: %s" % (p.stderr.decode("utf-8", "replace").strip()
                                                                    or "no files/%s/mc0 after the copy" % data_name),
                    "card_failed")
    adb(sdk, serial, *forward_args(pc_port))
    adb(sdk, serial, "logcat", "-c", check=False)
    since = adb(sdk, serial, "shell", "date", "+%m-%d\\ %H:%M:%S.000").stdout.strip()
    adb(sdk, serial, *wake_args(), check=False)  # am start -W hangs with the screen off
    adb(sdk, serial, *start_args(session_env(env or {}, data)))
    log_path = os.path.join(tc.ROOT, "build", "run", name + ".log")
    os.makedirs(os.path.dirname(log_path), exist_ok=True)
    log_file = open(log_path, "w", encoding="utf-8", errors="replace")
    logcat = subprocess.Popen([sdk.adb, "-s", serial, "logcat", "-v", "threadtime", "-T", since, "VCS:V", "SDL:V",
                               "AndroidRuntime:E", "DEBUG:V", "libc:F", "*:S"], stdout=log_file, stderr=subprocess.STDOUT,
                              stdin=subprocess.DEVNULL)
    log_file.close()  # the child has its own handle
    return PhoneProcess(sdk, serial, logcat, pc_port=pc_port), log_path


def cmd_run(args):
    sdk = Sdk()
    serial = pick_serial(sdk, args.serial)
    log_path = os.path.join(tc.ROOT, "build", "run", "android-%s.log" % args.name)
    tc.stage("run", "Running the game on the phone")
    env = (player_env if args.player else test_env)(parse_env(args.env))
    text, running = run_game(sdk, serial, env, args.seconds, log_path)
    print("[android] log: %s (%d lines)%s" % (tc.show(log_path), text.count("\n"),
                                              "" if running else "; the game ended by itself"))
    return 0


def ask_control_port(sdk, serial, message, timeout=30):
    """adb forward tcp:47616 -> the phone's abstract socket @vcs-control, then one connection: send `message`, read
    what comes back."""
    import socket
    adb(sdk, serial, *forward_args(PC_PORT))
    try:
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                with socket.create_connection(("127.0.0.1", PC_PORT), timeout=5) as s:
                    if message:
                        s.sendall(message)
                    line = read_line(s, timeout=5)
                    if line:  # adb accepts even when nothing listens on the phone yet, then closes: retry
                        return line
            except OSError:
                pass
            time.sleep(0.5)
        return ""
    finally:
        adb(sdk, serial, "forward", "--remove", "tcp:%d" % PC_PORT, check=False)


def install(sdk, serial, apk):
    tc.stage("install", "Installing on the phone")
    p = adb(sdk, serial, "install", "-r", apk, check=False)
    out = (p.stdout + p.stderr).strip()
    if p.returncode != 0 or "Success" not in p.stdout:
        if "INSTALL_FAILED_UPDATE_INCOMPATIBLE" in out:
            tc.fail("the phone has the game signed with another key (another PC's ~/.android/debug.keystore). "
                    "Uninstalling it deletes the game's saves on the phone: back them up first (the launcher's Android "
                    "page, or python tools/android.py backup), then adb uninstall %s" % PACKAGE, "install_key_mismatch")
        # not "install_failed": the launcher's table has that for the Visual Studio installer
        tc.fail("adb install failed: %s" % out, "phone_install_failed")


def cmd_verify_apk(args):
    problems = verify_apk(args.apk)
    for p in problems:
        print("[android] " + p)
    print("[android] %s: %s" % (tc.show(args.apk), "layout ok" if not problems else "%d problem(s)" % len(problems)))
    return 1 if problems else 0


def cmd_install(args):
    sdk = Sdk()
    install(sdk, pick_serial(sdk, args.serial), args.apk)
    return 0


def require_ready(sdk, serial):
    """The phone `serial` as adb sees it now (the launcher passes --serial from its last check: the phone may have gone
    since): a clear failure instead of a misleading one further on."""
    state = next((d["state"] for d in parse_device_states(adb(sdk, None, "devices", "-l", timeout=30).stdout)
                  if d["serial"] == serial), None)
    if state is None:
        tc.fail("the phone (%s) is not connected any more" % serial, "no_device")
    if state == "unauthorized":
        tc.fail("the phone does not allow this PC yet: accept the USB debugging prompt on its screen", "unauthorized")
    if state != "device":
        tc.fail("the phone does not answer (%s): unplug it and plug it in again" % state, "adb_failed")


def start_failed(out):
    """`am start -W`'s answer -> a failure: an error, or a status other than ok."""
    return "Error" in out or ("Status:" in out and "Status: ok" not in out)


def cmd_start(args):
    """The game on the phone as the player starts it: the screen woken, no test settings, back at once."""
    sdk = Sdk()
    serial = pick_serial(sdk, args.serial)
    require_ready(sdk, serial)
    tc.stage("start", "Starting the game on the phone")
    adb(sdk, serial, *wake_args(), check=False, timeout=20)
    try:
        p = subprocess.run([sdk.adb, "-s", serial] + start_args({}), capture_output=True, text=True, timeout=60)
    except subprocess.TimeoutExpired:
        tc.fail("the phone did not show the game within a minute (is its screen locked?)", "start_timeout")
    if p.returncode != 0 or start_failed(p.stdout + p.stderr):
        tc.fail("the game did not start: %s" % (p.stdout + p.stderr).strip()[:300], "start_failed")
    print("[android] the game is starting on the phone")
    tc.event(result="ok")
    return 0


def cmd_backup(args):
    """The phone's memory card (the player's own, files/mc0 and mc1) zipped on the PC: read only - the phone is
    never written. backups/android/phone-<model>-<time>.zip, backup.py's format."""
    sdk = Sdk()
    serial = pick_serial(sdk, args.serial)
    require_ready(sdk, serial)
    tc.stage("backup", "Copying the phone's saves")
    model = next((m for s_, m in devices(sdk) if s_ == serial), "phone")
    there = run_as(sdk, serial, "ls files", check=False).stdout.split()
    cards = [c for c in backup.CARDS if c in there]
    if not cards:
        tc.fail("no memory card on the phone (the game has not saved there yet, or it is not installed)", "no_card")
    try:
        p = subprocess.run([sdk.adb, "-s", serial, "exec-out",
                            "run-as %s tar -cf - -C files %s" % (PACKAGE, " ".join(cards))], capture_output=True, timeout=300)
    except subprocess.TimeoutExpired:
        tc.fail("the phone's card was not read within 5 minutes", "backup_failed")
    if p.returncode != 0 or not p.stdout:
        tc.fail("the phone's card could not be read: %s" % p.stderr.decode("utf-8", "replace").strip()[:300],
                "backup_failed")
    name = phone_backup_name(model, time.time())
    out = os.path.join(phone_backups_dir(), name + ".zip")
    try:  # exec-out returns 0 whatever the phone's command did, its errors in the stream: not a tar then
        files, saves = backup_zip_from_tar(p.stdout, out, "phone %s" % model)
    except tarfile.TarError as e:
        if os.path.isfile(out):
            os.remove(out)
        tc.fail("the phone's card could not be read (%s): %s" % (e, p.stdout[:200].decode("utf-8", "replace")),
                "backup_failed")
    print("[android] %s: %d files, %d saves" % (out, files, saves))
    tc.event(result="ok", path=out, name=name, saves=saves)
    return 0


def cmd_log(args):
    sdk = Sdk()
    serial = pick_serial(sdk, args.serial)
    if args.save:
        require_ready(sdk, serial)
        # --save: what the phone holds now, into a file - not the endless stream below
        out = os.path.join(tc.BUILD, "run", "android-phone.log")
        os.makedirs(os.path.dirname(out), exist_ok=True)
        try:
            with open(out, "wb") as f:
                p = subprocess.run([sdk.adb, "-s", serial, "logcat"] + logcat_dump_args(), stdout=f, timeout=120)
        except subprocess.TimeoutExpired:
            tc.fail("the phone's log was not read within 2 minutes", "log_failed")
        if p.returncode != 0:
            tc.fail("adb logcat failed (%d)" % p.returncode, "log_failed")
        print("[android] the phone's log: " + tc.show(out))
        tc.event(result="ok", path=out.replace(os.sep, "/"))
        return 0
    return subprocess.call([sdk.adb, "-s", serial, "logcat", "-v", "brief", "ps2x:V", "SDL:V", "SDL/APP:V",
                            "VCS:V", "AndroidRuntime:E", "DEBUG:V", "*:S"])


def main(argv):
    import android_checks as checks  # noqa: PLC0415 - the phone checks (they import this module)
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("doctor")
    p.add_argument("--json", action="store_true", help="one JSON object")
    p.set_defaults(fn=cmd_doctor)
    p = sub.add_parser("start")
    p.add_argument("--serial")
    p.set_defaults(fn=cmd_start)
    p = sub.add_parser("backup")
    p.add_argument("--serial")
    p.set_defaults(fn=cmd_backup)
    p = sub.add_parser("check")
    p.add_argument("--serial")
    p.set_defaults(fn=cmd_check)
    p = sub.add_parser("build-dir")
    p.add_argument("action", choices=("show", "set", "reset"))
    p.add_argument("path", nargs="?")
    p.set_defaults(fn=cmd_build_dir)
    p = sub.add_parser("hello")
    p.add_argument("--serial")
    p.set_defaults(fn=checks.cmd_hello)
    p = sub.add_parser("verify-apk")
    p.add_argument("apk")
    p.set_defaults(fn=cmd_verify_apk)
    p = sub.add_parser("verify-lib")
    p.add_argument("lib", nargs="?", help="default: the game's libmain.so")
    p.set_defaults(fn=checks.cmd_verify_lib)
    p = sub.add_parser("build")
    p.add_argument("--opt", choices=("none", "lto"), default="none")
    p.add_argument("--jobs", type=int, help="compile jobs (default: one per 4 GB of memory)")
    p.add_argument("--no-vulkan", action="store_true", help="the null renderer only (no glslang needed)")
    p.set_defaults(fn=cmd_build)
    p = sub.add_parser("install")
    p.add_argument("apk", nargs="?", help="default: the game's APK")
    p.add_argument("--serial")
    p.set_defaults(fn=lambda a: cmd_install(a) if a.apk else cmd_install_game(a))
    p = sub.add_parser("push")
    p.add_argument("disc", help="the disc image (.iso or .chd) for the phone")
    p.add_argument("--serial")
    p.set_defaults(fn=cmd_push)
    p = sub.add_parser("run")
    p.add_argument("seconds", type=float, nargs="?", default=60, help="0: until the game ends")
    p.add_argument("name", nargs="?", default="run", help="the log: build/run/android-<name>.log")
    p.add_argument("--env", action="append", help="NAME=VALUE for the game (VCS_ / PS2X_ / SDL_ names)")
    p.add_argument("--player", action="store_true",
                   help="as the player starts it; default: a test run (the PC's: original timing, 30 fps, vcs.ini kept)")
    p.add_argument("--serial")
    p.set_defaults(fn=cmd_run)
    p = sub.add_parser("lifecycle")
    p.add_argument("--rounds", type=int, default=3)
    p.add_argument("--away", type=int, default=10, help="seconds in the background each round")
    p.add_argument("--rhi", default="null", help="null or vulkan (the surface goes away in the background)")
    p.add_argument("--first", type=int, default=30,
                   help="seconds before the first round (a slow phone loads for ~2 min from a CHD: no sound before)")
    p.add_argument("--env", action="append", help="NAME=VALUE for the game (VCS_ / PS2X_ / SDL_ names)")
    p.add_argument("--serial")
    p.set_defaults(fn=checks.cmd_lifecycle)
    p = sub.add_parser("relaunch")
    p.add_argument("--times", type=int, default=5)
    p.add_argument("--serial")
    p.set_defaults(fn=checks.cmd_relaunch)
    p = sub.add_parser("rig-check")
    p.add_argument("--serial")
    p.set_defaults(fn=checks.cmd_rig_check)
    p = sub.add_parser("movie-check")
    p.add_argument("--serial")
    p.set_defaults(fn=checks.cmd_movie_check)
    p = sub.add_parser("launcher-check")
    p.add_argument("--no-play", action="store_true", help="leave out Play (the game's start)")
    p.add_argument("--quit-seconds", type=int, default=300, help="the game's start to its quit, at most (a slow loader: more)")
    p.add_argument("--serial")
    p.set_defaults(fn=checks.cmd_launcher_check)
    p = sub.add_parser("crash-test")
    p.add_argument("--abort", action="store_true", help="std::abort() instead of a null write")
    p.add_argument("--serial")
    p.set_defaults(fn=checks.cmd_crash_test)
    p = sub.add_parser("touch-check")
    p.add_argument("--rhi", default="vulkan", help="vulkan, or null for a phone without the compat profile")
    p.add_argument("--serial")
    p.set_defaults(fn=checks.cmd_touch_check)
    p = sub.add_parser("validate")
    p.add_argument("--seconds", type=float, default=70)
    p.add_argument("--serial")
    p.set_defaults(fn=checks.cmd_validate)
    p = sub.add_parser("log")
    p.add_argument("--serial")
    p.add_argument("--save", action="store_true", help="what the phone holds now into build/run/android-phone.log, then end")
    p.set_defaults(fn=cmd_log)
    args = ap.parse_args(argv[1:])
    if args.cmd == "build-dir" and args.action == "set" and not args.path:
        ap.error("build-dir set needs a folder")
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
