"""tools/android.py's pure parts (docs/ANDROID.md "Toolchain and APK"): the build folder, the NDK configure line, the
manifest, the APK's layout and the phone's GPU class. No SDK, NDK or phone needed: the APK is assembled from fake parts.

    python -m unittest discover tools/tests
"""
import json
import os
import re
import sys
import shutil
import struct
import tempfile
import unittest
import zipfile
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import android  # noqa: E402
import android_checks  # noqa: E402
import toolchain as tc  # noqa: E402


class BuildDir(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.root = self.dir.name

    def tearDown(self):
        self.dir.cleanup()

    def test_default_is_inside_the_build_folder(self):
        self.assertEqual(android.build_dir(env={}, root=self.root, build=os.path.join(self.root, "build")),
                         os.path.join(self.root, "build", "android"))

    def test_saved_choice(self):
        with open(os.path.join(self.root, android.BUILD_DIR_FILE), "w", encoding="utf-8") as f:
            f.write("D:\\vcs-android\n")
        self.assertEqual(android.build_dir(env={}, root=self.root, build="x"), "D:\\vcs-android")

    def test_environment_wins(self):
        with open(os.path.join(self.root, android.BUILD_DIR_FILE), "w", encoding="utf-8") as f:
            f.write("D:\\saved\n")
        self.assertEqual(android.build_dir(env={"VCS_ANDROID_BUILD_DIR": "E:\\env"}, root=self.root, build="x"),
                         "E:\\env")

    def test_space_warnings(self):
        warnings = android.space_warnings({"build folder": "D:\\GitHub Projects\\x\\build\\android",
                                          "SDK": "C:\\Android\\Sdk"})
        self.assertEqual(len(warnings), 1)
        self.assertIn("build folder", warnings[0])
        self.assertIn("build-dir set", warnings[0])


class Configure(unittest.TestCase):
    def args(self, **kw):
        base = dict(ndk="C:\\Android\\Sdk\\ndk\\28.2.13676358", source="D:\\src", build="D:\\b", opt="none",
                    ninja="C:\\tools\\ninja.exe", python="C:\\Python\\python.exe", extra=[], jobs=4)
        base.update(kw)
        return android.configure_args(**base)

    def test_ndk_toolchain_and_target(self):
        a = self.args()
        self.assertIn("-DCMAKE_TOOLCHAIN_FILE=C:/Android/Sdk/ndk/28.2.13676358/build/cmake/android.toolchain.cmake", a)
        for d in ("-DANDROID_ABI=arm64-v8a", "-DANDROID_PLATFORM=30", "-DANDROID_STL=c++_static",
                  "-DVCS_BUILD_TOOLS=OFF", "-DPS2X_CPU=ARM64_ANDROID", "-DVCS_RHI_VULKAN=OFF",
                  "-DCMAKE_MAKE_PROGRAM=C:/tools/ninja.exe", "-DPython3_EXECUTABLE=C:/Python/python.exe"):
            self.assertIn(d, a)
        self.assertEqual(a[:5], ["-S", "D:\\src", "-B", "D:\\b", "-G"])

    def test_vulkan_with_glslang(self):
        # the Vulkan backend needs the host's glslang for its SPIR-V (tools/shader_tools.py builds it)
        a = self.args(glslang="D:\\tools\\glslang.exe")
        self.assertIn("-DVCS_RHI_VULKAN=ON", a)
        self.assertIn("-DVCS_GLSLANG=D:/tools/glslang.exe", a)
        self.assertIn("-DVCS_RHI_VULKAN=OFF", self.args())

    def test_compile_jobs(self):
        # the generated code's unity batches take ~2 GB each: the job count is set, not left to Ninja's cores + 2
        self.assertIn("-DVCS_COMPILE_JOBS=4", self.args(jobs=4))
        self.assertIn("-DPS2X_LTO_JOBS=4", self.args(jobs=4))
        self.assertEqual(android.default_jobs(16 * 1024), 4)  # MB of memory -> jobs: one per 4 GB, 1..cores
        self.assertEqual(android.default_jobs(4 * 1024), 1)
        self.assertEqual(android.default_jobs(64 * 1024, cores=8), 8)

    def test_opt_levels(self):
        self.assertIn("-DPS2X_LTO=OFF", self.args(opt="none"))
        self.assertIn("-DPS2X_LTO=THIN", self.args(opt="lto"))  # ReleaseMode.cmake's value for ThinLTO
        with self.assertRaises(ValueError):
            self.args(opt="pgo")  # no profile training on a phone yet

    def test_host_only_helpers_are_not_used(self):
        # the host's CPU level and its compiler must never reach an Android tree (toolchain.py assumes host = target)
        saved = tc.check_cpu, tc.compiler_defines, tc.drop_other_compiler

        def boom(*a, **k):
            raise AssertionError("host-only helper called")
        tc.check_cpu = tc.compiler_defines = tc.drop_other_compiler = boom
        try:
            a = self.args()
        finally:
            tc.check_cpu, tc.compiler_defines, tc.drop_other_compiler = saved
        self.assertFalse(any("AVX" in x or "x86" in x for x in a))

    def test_cpu_level_stays_out_of_host_builds(self):
        self.assertNotIn("ARM64_ANDROID", tc.CPU_LEVELS)


class Versions(unittest.TestCase):
    def test_version_code(self):
        self.assertEqual(android.version_code("0.3.0"), 300)
        self.assertEqual(android.version_code("1.2.3"), 10203)
        self.assertEqual(android.version_code("0.3.0-dev"), 300)
        for bad in ("three", "0.100.0", "0.1.100"):
            with self.subTest(bad), self.assertRaises(ValueError):
                android.version_code(bad)

    def test_manifest_reads_VERSION(self):
        with open(os.path.join(tc.ROOT, "VERSION"), encoding="utf-8") as f:
            version = f.read().strip()
        m = android.manifest_xml(debuggable=False)
        self.assertIn('android:versionName="%s"' % version, m)
        self.assertIn('android:versionCode="%d"' % android.version_code(version), m)


class Manifest(unittest.TestCase):
    NS = "{http://schemas.android.com/apk/res/android}"

    def activities(self, debuggable=True, label="VCS Recomp"):
        import xml.etree.ElementTree as ET
        root = ET.fromstring(android.manifest_xml(debuggable=debuggable, label=label).encode("utf-8"))
        return root.find("application"), {a.get(self.NS + "name"): a for a in root.find("application").findall("activity")}

    def test_is_well_formed_xml(self):
        app, acts = self.activities(label="Vic & Lance <test>")
        self.assertEqual(app.get(self.NS + "label"), "Vic & Lance <test>")
        game = acts[android.ACTIVITY]
        self.assertEqual(game.get(self.NS + "alwaysRetainTaskState"), "true")

    def test_the_launchers_icon(self):
        # the app's icon is VCSLauncher's picture: an adaptive icon over the dusk scene (launcher/make_icon.py)
        root = ET.fromstring(android.manifest_xml(True))
        app = root.find("application")
        self.assertEqual(app.get(self.NS + "icon"), "@mipmap/ic_launcher")
        self.assertEqual(app.get(self.NS + "roundIcon"), "@mipmap/ic_launcher")
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "launcher"))
        import make_icon
        with tempfile.TemporaryDirectory() as d:
            make_icon.write_android_res(d, sizes={"mdpi": 48})
            with open(os.path.join(d, "mipmap-anydpi-v26", "ic_launcher.xml"), encoding="utf-8") as f:
                xml = ET.fromstring(f.read())
            self.assertEqual(xml.tag, "adaptive-icon")
            self.assertEqual(xml.find("background").get(self.NS + "drawable"), "@mipmap/ic_launcher_scene")
            with open(os.path.join(d, "mipmap-mdpi", "ic_launcher_scene.png"), "rb") as f:
                png = f.read()
            self.assertEqual(png[:8], b"\x89PNG\r\n\x1a\n")
            self.assertEqual(struct.unpack(">II", png[16:24]), (48, 48))

    def test_the_launcher_is_the_entry(self):
        # the app opens on the launcher (a NativeActivity of liblauncher.so) in a process of its own - the game
        # ends with _Exit, which must not take the launcher along; the game is started by it (and directly by the
        # test tools: still exported, no MAIN entry)
        _, acts = self.activities()
        launcher = acts[android.LAUNCHER_ACTIVITY]
        self.assertEqual(launcher.get(self.NS + "process"), ":launcher")
        self.assertEqual(launcher.get(self.NS + "exported"), "true")
        self.assertEqual(launcher.get(self.NS + "screenOrientation"), "sensorLandscape")
        meta = {m.get(self.NS + "name"): m.get(self.NS + "value") for m in launcher.findall("meta-data")}
        self.assertEqual(meta.get("android.app.lib_name"), "launcher")
        actions = [a.get(self.NS + "name") for a in launcher.iter("action")]
        categories = [c.get(self.NS + "name") for c in launcher.iter("category")]
        self.assertEqual((actions, categories), (["android.intent.action.MAIN"], ["android.intent.category.LAUNCHER"]))
        game = acts[android.ACTIVITY]
        self.assertEqual(game.get(self.NS + "exported"), "true")
        self.assertEqual(list(game.iter("intent-filter")), [])
        self.assertIsNone(game.get(self.NS + "process"))

    def test_release(self):
        m = android.manifest_xml(debuggable=False)
        for want in ('package="com.gothamor.vcsrecomp"', 'android:minSdkVersion="30"', 'android:targetSdkVersion="35"',
                     'android:extractNativeLibs="false"', 'android:screenOrientation="sensorLandscape"',
                     'android:launchMode="singleInstance"', 'android:exported="true"', 'android.intent.action.MAIN',
                     'android:name="com.gothamor.vcsrecomp.VCSActivity"', 'android:hasCode="true"',
                     'android:name="com.gothamor.vcsrecomp.LauncherActivity"'):
            self.assertIn(want, m)
        self.assertIn('android:debuggable="false"', m)
        # the control channel is an abstract Unix socket: no network permission at all
        self.assertNotIn("android.permission.INTERNET", m)
        self.assertIn("screenSize", m)  # SDL's configChanges: no restart on rotation / resize

    def test_debug(self):
        self.assertIn('android:debuggable="true"', android.manifest_xml(debuggable=True))


class Apk(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        d = self.dir.name
        self.base = os.path.join(d, "base.apk")  # what aapt2 link writes: the binary manifest and resources
        with zipfile.ZipFile(self.base, "w") as z:
            z.writestr("AndroidManifest.xml", b"\x03\x00\x08\x00fake binary xml")
            z.writestr("resources.arsc", b"fake table")
        self.dex = os.path.join(d, "classes.dex")
        with open(self.dex, "wb") as f:
            f.write(b"dex\n035\0" + bytes(100))
        self.so = os.path.join(d, "libmain.so")
        with open(self.so, "wb") as f:
            f.write(b"\x7fELF" + bytes(50000))
        self.out = os.path.join(d, "unsigned.apk")

    def tearDown(self):
        self.dir.cleanup()

    def test_layout_and_alignment(self):
        android.assemble_apk(self.out, self.base, self.dex, {"libmain.so": self.so})
        self.assertEqual(android.verify_apk(self.out), [])
        with zipfile.ZipFile(self.out) as z:
            names = z.namelist()
            info = z.getinfo("lib/arm64-v8a/libmain.so")
            self.assertEqual(info.compress_type, zipfile.ZIP_STORED)
            self.assertEqual(z.getinfo("classes.dex").compress_type, zipfile.ZIP_DEFLATED)
            self.assertEqual(z.read("lib/arm64-v8a/libmain.so"), open(self.so, "rb").read())
        self.assertEqual(names[0], "AndroidManifest.xml")
        self.assertEqual(android.zip_data_offset(self.out, "lib/arm64-v8a/libmain.so") % 16384, 0)

    def test_the_launcher_library_is_required(self):
        # the game APK carries liblauncher.so next to libmain.so, stored and 16 KB aligned like it
        launcher = os.path.join(self.dir.name, "liblauncher.so")
        with open(launcher, "wb") as f:
            f.write(b"\x7fELF" + bytes(3000))
        android.assemble_apk(self.out, self.base, self.dex, {"libmain.so": self.so})
        self.assertIn("liblauncher.so", "\n".join(android.verify_apk(self.out, launcher=True)))
        android.assemble_apk(self.out, self.base, self.dex, {"libmain.so": self.so, "liblauncher.so": launcher})
        self.assertEqual(android.verify_apk(self.out, launcher=True), [])
        self.assertEqual(android.zip_data_offset(self.out, "lib/arm64-v8a/liblauncher.so") % 16384, 0)

    def test_verify_finds_problems(self):
        bad = os.path.join(self.dir.name, "bad.apk")
        with zipfile.ZipFile(bad, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("AndroidManifest.xml", b"x")
            z.write(self.so, "lib/arm64-v8a/libmain.so")          # compressed: not mappable
            z.write(self.so, "lib/armeabi-v7a/libmain.so")        # another ABI
        problems = "\n".join(android.verify_apk(bad))
        self.assertIn("classes.dex", problems)
        self.assertIn("stored", problems)
        self.assertIn("armeabi-v7a", problems)

    def test_alignment_whatever_comes_before(self):
        # several library names and sizes before the last one: every .so still starts on 16 KB
        libs = {}
        for i, size in enumerate((1, 4095, 16383, 16385, 70001)):
            path = os.path.join(self.dir.name, "lib%s.so" % ("x" * (i * 7 + 1)))
            with open(path, "wb") as f:
                f.write(b"\x7fELF" + bytes(size))
            libs[os.path.basename(path)] = path
        libs["libmain.so"] = self.so
        android.assemble_apk(self.out, self.base, self.dex, libs)
        self.assertEqual(android.verify_apk(self.out), [])
        for name in libs:
            self.assertEqual(android.zip_data_offset(self.out, "lib/arm64-v8a/" + name) % 16384, 0, name)

    def test_resources_table_is_stored_and_aligned(self):
        # targetSdk 30+ refuses an APK whose resources.arsc is compressed or not 4-aligned
        base = os.path.join(self.dir.name, "deflated.apk")
        with zipfile.ZipFile(base, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("AndroidManifest.xml", b"\x03\x00\x08\x00fake binary xml")
            z.writestr("resources.arsc", b"table" * 300)
        android.assemble_apk(self.out, base, self.dex, {"libmain.so": self.so})
        with zipfile.ZipFile(self.out) as z:
            self.assertEqual(z.getinfo("resources.arsc").compress_type, zipfile.ZIP_STORED)
        self.assertEqual(android.zip_data_offset(self.out, "resources.arsc") % 4, 0)
        self.assertEqual(android.verify_apk(self.out), [])
        self.assertIn("resources.arsc", "\n".join(android.verify_apk(base)))

    def test_assembly_is_deterministic(self):
        android.assemble_apk(self.out, self.base, self.dex, {"libmain.so": self.so})
        other = os.path.join(self.dir.name, "again.apk")
        android.assemble_apk(other, self.base, self.dex, {"libmain.so": self.so})
        self.assertEqual(open(self.out, "rb").read(), open(other, "rb").read())


def vkjson(api=(1, 3, 0), features=None, extensions=(), core13=None):
    v = (api[0] << 22) | (api[1] << 12) | api[2]
    f = {"dualSrcBlend": 1, "depthClamp": 1, "shaderClipDistance": 1}
    f.update(features or {})
    c13 = {"dynamicRendering": 1, "synchronization2": 1, "shaderDemoteToHelperInvocation": 1}
    c13.update(core13 or {})
    return {"devices": [{"properties": {"apiVersion": float(v), "deviceName": "GPU"}, "features": f,
                         "core13": {"features": c13},
                         "extensions": [{"extensionName": e, "specVersion": 1} for e in extensions]}]}


class DeviceClass(unittest.TestCase):
    FULL_EXT = ("VK_KHR_push_descriptor", "VK_KHR_swapchain")

    def test_full(self):
        self.assertEqual(android.classify_gpu(vkjson(extensions=self.FULL_EXT)), ("full", []))

    def test_compat_when_features_missing(self):
        profile, missing = android.classify_gpu(vkjson(api=(1, 1, 131), features={"dualSrcBlend": 0, "depthClamp": 0},
                                                       extensions=("VK_KHR_swapchain",)))
        self.assertEqual(profile, "compat")
        self.assertIn("Vulkan 1.3 (has 1.1)", missing)
        for m in ("dualSrcBlend", "depthClamp", "VK_KHR_push_descriptor"):
            self.assertIn(m, missing)

    def test_unsupported_below_1_1(self):
        self.assertEqual(android.classify_gpu(vkjson(api=(1, 0, 61)))[0], "unsupported")

    def test_no_devices(self):
        self.assertEqual(android.classify_gpu({"devices": []})[0], "unsupported")

    def test_vulkan_1_3_without_push_descriptors(self):
        self.assertEqual(android.classify_gpu(vkjson(extensions=("VK_KHR_swapchain",))),
                         ("compat", ["VK_KHR_push_descriptor"]))

    def test_no_core13_block(self):
        j = vkjson(extensions=self.FULL_EXT)
        del j["devices"][0]["core13"]
        profile, missing = android.classify_gpu(j)
        self.assertEqual(profile, "compat")
        self.assertEqual(missing, list(android.FULL_CORE13))


class Adb(unittest.TestCase):
    def test_parse_devices(self):
        text = ("List of devices attached\n"
                "SERIAL0001            device product:e3qxxx model:MODEL_X1 device:e3q transport_id:3\n"
                "SERIAL0002       unauthorized usb:1-1 transport_id:4\n"
                "emulator-5554          offline\n"
                "\n")
        self.assertEqual(android.parse_devices(text), [("SERIAL0001", "MODEL_X1")])
        self.assertEqual(android.parse_devices("List of devices attached\n\n"), [])

    def test_java_natives_have_their_jni_functions(self):
        # VCSActivity's `native` methods catch UnsatisfiedLinkError (android/hello shares the activity), which would hide
        # a JNI function missing from the game: each name must exist in the C++ (the surface handshake)
        root = os.path.dirname(os.path.dirname(HERE))
        java = open(os.path.join(root, "android", "java", "com", "gothamor", "vcsrecomp", "VCSActivity.java"),
                    encoding="utf-8").read()
        names = re.findall(r"\bnative\s+\w+\s+(\w+)\s*\(", java)
        self.assertIn("nativeSurfaceGoing", names)
        cpp = ""
        for folder, _, files in os.walk(os.path.join(root, "src")):
            for f in files:
                if f.endswith(".cpp"):
                    cpp += open(os.path.join(folder, f), encoding="utf-8", errors="replace").read()
        for name in names:
            self.assertIn("Java_com_gothamor_vcsrecomp_VCSActivity_" + name + "(", cpp, name)

    def test_the_games_calls_into_java(self):
        # the game's thread calls VCSActivity's methods by name and signature (src/platform/android_host.cpp): a
        # mismatch only shows on a phone, as a NoSuchMethodError in logcat and a quiet default
        root = os.path.dirname(os.path.dirname(HERE))
        java = open(os.path.join(root, "android", "java", "com", "gothamor", "vcsrecomp", "VCSActivity.java"),
                    encoding="utf-8").read()
        cpp = open(os.path.join(root, "src", "platform", "android_host.cpp"), encoding="utf-8").read()
        calls = re.findall(r'GetMethodID\(type, "(\w+)", "\(\)([^"]+)"\)', cpp)
        calls += [(n, "V") for n in re.findall(r'callVoid\("(\w+)"\)', cpp)]
        calls += [(n, "Z") for n in re.findall(r'callBool\("(\w+)"\)', cpp)]
        self.assertTrue({"pickDisc", "discName", "confirmDisc", "rejectDisc"} <= {n for n, _ in calls}, calls)
        java_type = {"V": "void", "Z": "boolean", "I": "int", "Ljava/lang/String;": "String"}
        for name, sig in calls:
            if name == "finishAndRemoveTask":
                continue  # android.app.Activity's own
            self.assertRegex(java, r"public\s+%s\s+%s\s*\(\s*\)" % (java_type[sig], name), name + " ()" + sig)

    def test_the_launchers_jni_both_ways(self):
        # LauncherActivity's natives live in liblauncher.so (launcher/), and the native side finds
        # LauncherActivity's methods by name - a rename on either side would only show on a phone
        root = os.path.dirname(os.path.dirname(HERE))
        java = open(os.path.join(root, "android", "java", "com", "gothamor", "vcsrecomp", "LauncherActivity.java"),
                    encoding="utf-8").read()
        cpp = ""
        for folder, _, files in os.walk(os.path.join(root, "launcher")):
            for f in files:
                if f.endswith(".cpp"):
                    cpp += open(os.path.join(folder, f), encoding="utf-8", errors="replace").read()
        natives = re.findall(r"^[ \t]*(?:\w+[ \t]+)*native[ \t]+\w+[ \t]+(\w+)\s*\(", java, re.M)  # declarations, not comments
        self.assertEqual(natives, ["nativeInsets", "nativeGraphics"])
        for name in natives:
            self.assertIn("Java_com_gothamor_vcsrecomp_LauncherActivity_" + name + "(", cpp, name)
        called = set(re.findall(r'GetMethodID\(\s*type,\s*"(\w+)"', cpp)) | set(re.findall(r'callString\("(\w+)"', cpp))
        self.assertTrue({"state", "start", "finished", "noRenderer"} <= called, called)
        for name in called:
            self.assertRegex(java, r"public\s+[\w<>\[\]]+\s+%s\s*\(" % name, name)
        # the actions' names (phone::actionName) are the cases LauncherActivity.perform takes
        model = open(os.path.join(root, "launcher", "phone", "phone_model.cpp"), encoding="utf-8").read()
        names = set(re.findall(r'case Action::\w+: return "(\w+)";', model))
        perform = java[java.index("private String perform("):]
        self.assertEqual(names, {"disc", "backup", "restore", "report", "play"})
        self.assertEqual(set(re.findall(r'^\s*case "(\w+)":', perform, re.M)), names)
        # Help says the report holds the GPU
        self.assertIn('"gpu: "', java)

    def test_wake_before_start(self):
        # `am start -W` waits for ever while the screen is off (some phones): every start wakes it first - with
        # the wake key, never POWER (that one turns a lit screen off)
        self.assertEqual(android.wake_args(), ["shell", "input", "keyevent", "KEYCODE_WAKEUP"])

    def test_start_args(self):
        args = android.start_args({"VCS_RHI": "null", "PS2X_CONTROL": 1, "SDL_HINT_X": "y"})
        self.assertEqual(args[:5], ["shell", "am", "start", "-W", "-n"])
        self.assertEqual(args[5], "com.gothamor.vcsrecomp/com.gothamor.vcsrecomp.VCSActivity")
        rest = args[6:]
        self.assertEqual(rest, ["--es", "env.PS2X_CONTROL", "1", "--es", "env.SDL_HINT_X", "y", "--es", "env.VCS_RHI", "null"])

    def test_test_env_pins_the_timing_like_the_pc(self):
        # the PC's test runs (toolchain.test_window): original timing at 30 fps - the baselines' timing. Without it
        # the phone ran at 60 with independent timing and drew other packets (the first parity run)
        env = android.test_env({"VCS_RHI": "null"})
        self.assertEqual(env["VCS_TIMING"], "0")
        self.assertEqual(env["VCS_FPS"], "30")
        self.assertEqual(env["VCS_KEEP_SETTINGS"], "1")  # a test never rewrites the phone's vcs.ini
        self.assertEqual(env["VCS_RHI"], "null")
        self.assertNotIn("PS2X_HIDDEN", env)            # no desktop to hide from: the window is the screen
        self.assertEqual(android.test_env({"VCS_FPS": "60"})["VCS_FPS"], "60")
        self.assertEqual(android.player_env({"VCS_RHI": "null"}), {"VCS_RHI": "null"})

    def test_test_env_without_desktop_settings(self):
        # VCS_TEST_VISIBLE=1 (the Mac's habit) makes test_window add a windowed size: meaningless on a phone
        saved = os.environ.get("VCS_TEST_VISIBLE")
        os.environ["VCS_TEST_VISIBLE"] = "1"
        try:
            env = android.test_env({})
        finally:
            if saved is None:
                os.environ.pop("VCS_TEST_VISIBLE")
            else:
                os.environ["VCS_TEST_VISIBLE"] = saved
        self.assertNotIn("VCS_FULLSCREEN", env)
        self.assertNotIn("PS2X_HIDDEN", env)

    def test_other_discs(self):
        listing = "vcs.chd\nold game (USA).iso\nnotes.txt\nGTA VCS.CHD\n\n"
        self.assertEqual(android.other_discs(listing, "vcs.chd"), ["old game (USA).iso", "GTA VCS.CHD"])
        self.assertEqual(android.remote_rm("/sdcard/x", "old game (USA).iso"),
                         ["shell", "rm", "-f", "'/sdcard/x/old game (USA).iso'"])

    def test_start_args_refuse_other_names(self):
        for name in ("LD_PRELOAD", "PATH", "vcs_lower"):
            with self.subTest(name), self.assertRaises(ValueError):
                android.start_args({name: "x"})

    def test_logcat_lines(self):
        text = ("--------- beginning of main\n"
                "11-15 10:22:14.055  8333  8398 I VCS     : [disc] chd (CD), 2025968 sectors: x\n"
                "11-15 10:22:15.500  8333  8340 V SDL     : onPause()\n"
                "I/VCS     ( 2948): [selftest] 0 failure(s)\n")
        lines = android.logcat_lines(text)
        self.assertEqual([l.text for l in lines], ["[disc] chd (CD), 2025968 sectors: x", "onPause()",
                                                   "[selftest] 0 failure(s)"])
        self.assertEqual([l.tag for l in lines], ["VCS", "SDL", "VCS"])
        self.assertAlmostEqual(lines[1].seconds - lines[0].seconds, 1.445, places=3)
        self.assertIsNone(lines[2].seconds)  # brief has no time

    ROUND = ("11-15 10:00:30.000  1  2 I VCS     : [platform] the app goes to the background\n"
             "11-15 10:00:30.010  1  3 I VCS     : [input] app in the background: the game thread waits\n"
             "11-15 10:00:35.000  1  4 V SDL     : nativePause()\n"
             "11-15 10:00:40.000  1  2 I VCS     : [platform] the app is in front again\n"
             "11-15 10:00:40.020  1  3 I VCS     : [input] app in front: the game thread goes on after 10.0 s\n")

    def test_lifecycle_ok(self):
        self.assertEqual(android_checks.lifecycle_report(android.logcat_lines(self.ROUND * 2), 2, 10), [])

    def test_lifecycle_game_ran_while_away(self):
        log = self.ROUND.replace("nativePause()\n", "nativePause()\n11-15 10:00:36.000  1  3 I VCS     : [hle] world packets 5\n")
        problems = android_checks.lifecycle_report(android.logcat_lines(log), 1, 10)
        self.assertEqual(len(problems), 1)
        self.assertIn("logged while in the background: [hle] world packets 5", problems[0])

    def test_lifecycle_hold_after_the_pause(self):
        # the time from the pause (SDL pauses the sound there) to the game thread's hold: the game runs on unseen in it
        # (up to ~1 s on a slow phone) - measured, and a failure above 2 s
        lines = android.logcat_lines(self.ROUND)
        self.assertEqual([round(g, 3) for g in android_checks.lifecycle_hold_gaps(lines)], [0.01])
        slow = self.ROUND.replace("10:00:30.010  1  3 I VCS     : [input] app in the background",
                                  "10:00:33.010  1  3 I VCS     : [input] app in the background")
        problems = android_checks.lifecycle_report(android.logcat_lines(slow), 1, 10)
        self.assertIn("the game thread held 3.0 s after the pause (more than 2 s)", problems)

    def test_lifecycle_discarded_away_is_bounded(self):
        # sound made while away is discarded (ps2AudioAway): more than 2 s of it in a return's line is a game that
        # ran on far too long
        line = ("11-15 10:00:45.000  1  2 I VCS     : [audio] produced 30%% of real time; played 1, underruns 0 (0 frames), "
                "skipped 0, discarded away %d, dropped 0; queued 60 / target 60 ms, rate 1.0 (1.0..1.0)\n")
        ok = android_checks.lifecycle_report(android.logcat_lines(self.ROUND + line % 40000), 1, 10, sound=True)
        self.assertEqual(ok, [])
        far = android_checks.lifecycle_report(android.logcat_lines(self.ROUND + line % 100000), 1, 10, sound=True)
        self.assertIn("100000 sound frames discarded while away before return 1 (more than 2 s)", far)

    def test_lifecycle_away_frames_per_return(self):
        # the first sound line after each return: what ps2AudioAway cleared and discarded (a 0 with sound on is a warning
        # - a lost call site; the self-test checks only the rule); None where the build has no counter
        line = ("11-15 10:00:45.000  1  2 I VCS     : [audio] produced 30%% of real time; played 1, underruns 0 (0 frames), "
                "skipped 0, %sdropped 0; queued 60 / target 60 ms, rate 1.0 (1.0..1.0)\n")
        self.assertEqual(android_checks.lifecycle_away_frames(android.logcat_lines(
            self.ROUND + line % "discarded away 4000, " + self.ROUND + line % "discarded away 0, ")), [4000, 0])
        self.assertEqual(android_checks.lifecycle_away_frames(android.logcat_lines(self.ROUND + line % "")), [None])

    def test_lifecycle_low_memory_while_away_is_fine(self):
        # below 6 GB the game answers Android's low-memory signal, which comes at the move to the background: the
        # platform's event, not the game running
        log = self.ROUND.replace("nativePause()\n", "nativePause()\n11-15 10:00:36.000  1  2 I VCS     : "
                                 "[rsl-world] the system is low on memory: recordings limit 48 MB from now on\n")
        self.assertEqual(android_checks.lifecycle_report(android.logcat_lines(log), 1, 10), [])

    def test_lifecycle_lines_after_the_return_are_fine(self):
        # the render thread logs as soon as the app is in front, before the game thread's line
        log = self.ROUND.replace("[platform] the app is in front again\n",
                                 "[platform] the app is in front again\n11-15 10:00:40.010  1  5 I VCS     : [gs-hw] motion blur: 245 blends\n")
        self.assertEqual(android_checks.lifecycle_report(android.logcat_lines(log), 1, 10), [])

    NEW_SURFACE = ("11-15 10:00:40.200  1  5 I VCS     : [rhi] vkAcquireNextImageKHR: the window surface is gone (made again)\n"
                   "11-15 10:00:40.210  1  5 I VCS     : [rhi] Vulkan swapchain 2340x1080, 5 images, fifo "
                   "(transform 0x1, the screen's 0x2; a new surface after the lost one)\n")

    def test_lifecycle_vulkan_swapchain_while_away_does_not_count(self):
        away = self.ROUND.replace("nativePause()\n", "nativePause()\n" + self.NEW_SURFACE.splitlines(True)[1].replace(
            "10:00:40.210", "10:00:36.000"))
        problems = "\n".join(android_checks.lifecycle_report(android.logcat_lines(away), 1, 10, rhi="vulkan"))
        self.assertIn("0 new swapchain(s) after 1 returns", problems)

    def test_lifecycle_vulkan_other_error_text(self):
        # rhi_vulkan's vkResultName prints "VkResult -N" for codes it has no name for
        log = self.ROUND + self.NEW_SURFACE + \
            "11-15 10:00:45.000  1  5 I VCS     : [rhi] vkQueueSubmit: VkResult -1000257000\n"
        problems = "\n".join(android_checks.lifecycle_report(android.logcat_lines(log), 1, 10, rhi="vulkan"))
        self.assertIn("renderer: [rhi] vkQueueSubmit: VkResult -1000257000", problems)

    def test_lifecycle_vulkan_swapchain_after_each_return(self):
        # Android destroys the window surface in the background; each return makes one again
        log = (self.ROUND + self.NEW_SURFACE) * 2
        self.assertEqual(android_checks.lifecycle_report(android.logcat_lines(log), 2, 10, rhi="vulkan"), [])

    def test_lifecycle_vulkan_no_new_surface(self):
        log = self.ROUND * 2 + self.NEW_SURFACE
        problems = "\n".join(android_checks.lifecycle_report(android.logcat_lines(log), 2, 10, rhi="vulkan"))
        self.assertIn("1 new swapchain(s) after 2 returns", problems)

    def test_lifecycle_null_renderer_needs_no_swapchain(self):
        self.assertEqual(android_checks.lifecycle_report(android.logcat_lines(self.ROUND), 1, 10, rhi="null"), [])

    def test_lifecycle_vulkan_lost_device(self):
        log = self.ROUND + self.NEW_SURFACE + \
            "11-15 10:00:45.000  1  5 I VCS     : [rhi] vkQueueSubmit: VK_ERROR_DEVICE_LOST (graphics device lost)\n"
        problems = "\n".join(android_checks.lifecycle_report(android.logcat_lines(log), 1, 10, rhi="vulkan"))
        self.assertIn("renderer: [rhi] vkQueueSubmit: VK_ERROR_DEVICE_LOST", problems)

    @staticmethod
    def audio(time, queued, dropped=0, produced=100):
        return ("11-15 10:00:%06.3f  1  6 I VCS     : [audio] produced %d%% of real time; played 240640, underruns 0 "
                "(0 frames), dropped %d; queued %d / target 60 ms, rate 1.0000 (1.0000..1.0000)\n"
                % (time, produced, dropped, queued))

    def test_lifecycle_sound_in_time_after_the_return(self):
        log = self.audio(25, 60) + self.ROUND + self.audio(45, 70) + self.audio(50, 62)
        self.assertEqual(android_checks.lifecycle_report(android.logcat_lines(log), 1, 10, sound=True), [])

    def test_lifecycle_sound_late_after_the_return(self):
        # IOP time replayed 1 s after the return; the buffer at its 400 ms cap, dropping
        log = self.audio(25, 60) + self.ROUND + self.audio(45, 71) + self.audio(50, 355, dropped=33589, produced=120)
        problems = "\n".join(android_checks.lifecycle_report(android.logcat_lines(log), 1, 10, sound=True))
        self.assertIn("sound made 120% of real time after return 1 (the time away replayed)", problems)
        self.assertIn("33589 sound frames dropped after return 1", problems)

    def test_lifecycle_sound_device_stall_is_not_a_replay(self):
        # the sound device played 192 ms less during the first cutscene's loading (round 1),
        # the buffer at 223 ms - a stall of the output, not the time away replayed: not this check's failure
        log = self.audio(25, 60) + self.ROUND + self.audio(45, 47, produced=15) + self.audio(55, 223)
        self.assertEqual(android_checks.lifecycle_report(android.logcat_lines(log), 1, 10, sound=True), [])
        self.assertEqual(android_checks.sound_fill(android.logcat_lines(log)), 223)

    def test_lifecycle_sound_line_with_skips(self):
        # the stats line names the catch-up's skipped frames before the dropped ones; a skip is not a failure
        line = ("11-15 10:00:50.000  1  6 I VCS     : [audio] produced 100% of real time; played 240640, underruns 0 "
                "(0 frames), skipped 14400, dropped 0; queued 61 / target 60 ms, rate 1.0000 (1.0000..1.0000)\n")
        log = self.audio(25, 60) + self.ROUND + self.audio(45, 47, produced=15) + line
        lines = android.logcat_lines(log)
        self.assertEqual(android_checks.lifecycle_report(lines, 1, 10, sound=True), [])
        self.assertEqual(android_checks.sound_fill(lines), 61)

    def test_lifecycle_sound_lines_missing(self):
        problems = "\n".join(android_checks.lifecycle_report(android.logcat_lines(self.ROUND), 1, 10, sound=True))
        self.assertIn("no [audio] line after return 1", problems)

    def test_gpu_debug_settings(self):
        # Android 10+: a debuggable app loads the layer from its own folder when these global settings name it
        on = android_checks.gpu_debug_settings(True)
        self.assertIn(["settings", "put", "global", "enable_gpu_debug_layers", "1"], on)
        self.assertIn(["settings", "put", "global", "gpu_debug_app", "com.gothamor.vcsrecomp"], on)
        self.assertIn(["settings", "put", "global", "gpu_debug_layers", "VK_LAYER_KHRONOS_validation"], on)
        off = android_checks.gpu_debug_settings(False)
        self.assertEqual(sorted(c[3] for c in off), ["enable_gpu_debug_layers", "gpu_debug_app", "gpu_debug_layers"])
        self.assertTrue(all(c[:3] == ["settings", "delete", "global"] for c in off))

    def test_validation_report(self):
        log = ("11-15 10:00:01.000  1  2 I VCS     : [rhi] Vulkan validation layer on\n"
               "11-15 10:00:02.000  1  2 I VCS     : [rhi] vulkan error: Validation Error: [ VUID-vkCmdDraw-None-08600 ] "
               "Object 0: handle = 0x1 | the pipeline layout...\n"
               "11-15 10:00:02.100  1  2 I VCS     : [rhi] vulkan error: Validation Error: [ VUID-vkCmdDraw-None-08600 ] "
               "Object 0: handle = 0x2 | the pipeline layout...\n"
               "11-15 10:00:03.000  1  2 I VCS     : [rhi] vulkan warning: Validation Performance Warning: [ BestPractices-x ]\n"
               "11-15 10:00:04.000  1  2 I VCS     : [rhi] vulkan error: something without an id\n")
        on, errors, warnings = android_checks.validation_report(android.logcat_lines(log))
        self.assertTrue(on)
        self.assertEqual(errors, {"VUID-vkCmdDraw-None-08600": 2, "something without an id": 1})
        self.assertEqual(warnings, {"BestPractices-x": 1})
        on, errors, _ = android_checks.validation_report(android.logcat_lines(""))
        self.assertFalse(on)

    def test_validation_report_message_id_first(self):
        # rhi_vulkan prints pMessageIdName first (newer layers keep the VUID there only); "-" when there is none
        log = ("11-15 10:00:02.000  1  2 I VCS     : [rhi] vulkan error: [ VUID-vkCmdDraw-None-02699 ] Validation Error: "
               "the descriptor set ...\n"
               "11-15 10:00:03.000  1  2 I VCS     : [rhi] vulkan error: [ - ] Validation Error: [ VUID-old-style ] x\n"
               "11-15 10:00:04.000  1  2 I VCS     : [rhi] vulkan warning: [ - ] a loader message\n")
        _, errors, warnings = android_checks.validation_report(android.logcat_lines(log))
        self.assertEqual(errors, {"VUID-vkCmdDraw-None-02699": 1, "VUID-old-style": 1})
        self.assertEqual(warnings, {"a loader message": 1})

    def test_gpu_debug_restore(self):
        # the phone's own values come back after `validate`; unset ones ("null" from `settings get`) are deleted
        commands = android_checks.gpu_debug_restore({"enable_gpu_debug_layers": "null", "gpu_debug_app": "com.example.x",
                                              "gpu_debug_layers": "null"})
        self.assertIn(["settings", "delete", "global", "enable_gpu_debug_layers"], commands)
        self.assertIn(["settings", "put", "global", "gpu_debug_app", "com.example.x"], commands)
        self.assertIn(["settings", "delete", "global", "gpu_debug_layers"], commands)
        self.assertEqual(len(commands), 3)

    def test_touch_layout(self):
        # vcs_touch.cpp logs its layout once per window size / Size setting; touch-check taps from it
        log = ("11-15 10:00:01.000  1  2 I VCS     : [touch] layout 2340x1080 stick 129.6: Triangle 2070.0,652.0,81.0 "
               "Cross 2070.0,922.0,81.0 START 1407.6,80.6,48.6 MENU 1083.6,77.4,45.4\n")
        layout = android_checks.touch_layout(android.logcat_lines(log))
        self.assertEqual(layout["size"], (2340, 1080))
        self.assertAlmostEqual(layout["stick"], 129.6)
        self.assertEqual(layout["START"], (1407.6, 80.6, 48.6))
        self.assertEqual(layout["MENU"], (1083.6, 77.4, 45.4))
        self.assertIsNone(android_checks.touch_layout(android.logcat_lines("")))

    def test_controller_shown(self):
        # the last `[touch] controller` line decides (a handheld with its own gamepad: hidden at the start)
        log = ("11-16 00:00:01.000  1  2 I VCS     : [touch] controller hidden (a gamepad in use; MENU / TRAINER stay ...)\n"
               "11-16 00:00:05.000  1  2 I VCS     : [touch] controller shown\n")
        self.assertTrue(android_checks.controller_shown(android.logcat_lines(log)))
        self.assertFalse(android_checks.controller_shown(android.logcat_lines(log.splitlines(True)[0])))
        # shown, then hidden by a gamepad press (touch-check's last step relies on it)
        hidden = log + "11-16 00:00:09.000  1  2 I VCS     : [touch] controller hidden (a gamepad in use; ...)\n"
        self.assertFalse(android_checks.controller_shown(android.logcat_lines(hidden)))
        self.assertIsNone(android_checks.controller_shown(android.logcat_lines("")))

    def test_gameinfo_camera_and_pause(self):
        info = ("ok frames=96 | [PLAYER  ped 01d3ebc0  model 0  state on foot (0x1)] | pos    -1614.15   -132.33    14.81   "
                "heading  58.0 | health 100.0 | [CAMERA  mode 4 follow ped] | pos   -1610.00  -130.00   16.00   heading -12.5  "
                "pitch -10.0  fov 70 | [WORLD] | clock 12:00")
        self.assertEqual(android_checks.camera_heading(info), -12.5)  # the camera's, not the player's 58.0
        self.assertFalse(android_checks.gameinfo_paused(info))
        self.assertTrue(android_checks.gameinfo_paused(info.replace("[WORLD] |", "[WORLD] | PAUSED (menu)  |")))
        self.assertIsNone(android_checks.camera_heading("ok frames=1 | [PLAYER] | no player ped yet"))
        # a script holds the player (the new game's intro walked him 40 m in 3.5 s): no test of the controls
        self.assertFalse(android_checks.controls_off(info))
        self.assertTrue(android_checks.controls_off(info.replace("[WORLD] |", "[WORLD] | player controls off |")))
        # in control: an ok reply, the follow camera, nothing holding him; a failed reply is not control (touch-check
        # once took one for it 80 s into the 200 s intro)
        self.assertTrue(android_checks.player_in_control(info.replace("mode 4 follow ped", "mode 4 follow ped")))
        self.assertFalse(android_checks.player_in_control("error: timed out"))
        self.assertFalse(android_checks.player_in_control(info.replace("mode 4 follow ped", "mode 17 flyby / cutscene")))
        self.assertFalse(android_checks.player_in_control(info.replace("[WORLD] |", "[WORLD] | player controls off |")))

    def test_picture_rounds(self):
        # (before Home, after the return): black before and after is the game's own black (a round at 50 s,
        # between the loading screen and the office), not a dead swapchain - not checked, but half must be
        self.assertEqual(android_checks.picture_rounds([(True, True), (False, False), (True, True)]), [])
        self.assertEqual(android_checks.picture_rounds([(True, False)]), ["no picture after return 1"])
        self.assertEqual(android_checks.picture_rounds([(False, False), (False, False), (True, True)]),
                         ["the picture checked after 1 of 3 returns only (black before Home)"])
        self.assertEqual(android_checks.picture_rounds([(True, "a screencap of 3 bytes")]),
                         ["screenshot after return 1: a screencap of 3 bytes"])
        # several screenshots after a return: one picture is enough (the game's own fade can take one or two:
        # the office cutscene fading out), a dead swapchain is black in all
        self.assertEqual(android_checks.picture_rounds([(True, [False, True, False])]), [])
        self.assertEqual(android_checks.picture_rounds([(True, [False, False, False])]), ["no picture after return 1"])
        self.assertEqual(android_checks.picture_rounds([(True, ["unreadable", False])]), ["no picture after return 1"])
        self.assertEqual(android_checks.picture_rounds([(True, ["e1", "e2"])]), ["screenshot after return 1: e1"])

    def test_picture_alive(self):
        flat = [bytes([12, 12, 12]) * 64] * 48
        self.assertFalse(android_checks.picture_alive(64, 48, flat))
        varied = [bytes((x * 4 + y) & 255 for x in range(64) for _ in range(3)) for y in range(48)]
        self.assertTrue(android_checks.picture_alive(64, 48, varied))
        # a black screen with one small spot (a loading spinner) still counts as dead
        spot = [bytes([0, 0, 0]) * 64 if y != 20 else bytes([0, 0, 0]) * 30 + bytes([255, 255, 255]) * 2 + bytes([0, 0, 0]) * 32
                for y in range(48)]
        self.assertFalse(android_checks.picture_alive(64, 48, spot))

    def test_raw_screencap_headers(self):
        import struct
        pixels = bytes(range(2 * 3 * 4))
        for header in (struct.pack("<III", 2, 3, 1), struct.pack("<IIII", 2, 3, 1, 1)):  # Android 10 / 11+
            width, height, rows = android_checks.raw_screencap(header + pixels)
            self.assertEqual((width, height), (2, 3))
            self.assertEqual(rows[1], pixels[8:16])
        with self.assertRaises(ValueError):
            android_checks.raw_screencap(struct.pack("<III", 2, 3, 5) + pixels)  # not RGBA_8888
        with self.assertRaises(ValueError):
            android_checks.raw_screencap(struct.pack("<III", 2, 3, 1) + pixels[:-4])

    def test_write_png_reads_back(self):
        rows = [bytes(v for x in range(5) for v in (x * 40 + y, y * 50, 255 - x, 255)) for y in range(4)]
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "a.png")
            android_checks.write_png(path, 5, 4, rows)
            width, height, rgb = tc.read_png(path)
        self.assertEqual((width, height), (5, 4))
        self.assertEqual(rgb, [bytes(v for k, v in enumerate(r) if k % 4 != 3) for r in rows])

    def test_lifecycle_missing_return(self):
        log = "\n".join(self.ROUND.splitlines()[:3]) + "\n"
        problems = "\n".join(android_checks.lifecycle_report(android.logcat_lines(log), 1, 10))
        self.assertIn("1 / 0 background / front events", problems)
        self.assertIn("waited 0 times", problems)

    def test_read_line_across_chunks(self):
        import socket
        a, b = socket.socketpair()
        try:
            a.sendall(b"vcs-hel")
            a.sendall(b"lo MODEL-X1\nextra")
            self.assertEqual(android.read_line(b, timeout=5), "vcs-hello MODEL-X1")
        finally:
            a.close()
            b.close()

    def test_read_line_on_close(self):
        import socket
        a, b = socket.socketpair()
        a.close()
        try:
            self.assertEqual(android.read_line(b, timeout=5), "")
        finally:
            b.close()


class Baseline(unittest.TestCase):
    """libmain.so must run on any arm64-v8a phone: Armv8.0-A only (an Exynos 9610's Cortex-A73 died of SIGILL on the
    first build, -march=armv8.2-a). verify-lib scans the disassembly with this classifier."""

    BEYOND = [
        "casal\tw8, w9, [x10]", "ldaddal\tx8, x9, [x10]", "swpal\tw0, w1, [x2]", "ldsetl\tw8, w8, [x9]",
        "stadd\tw8, [x9]", "sqrdmlah\tv0.4s, v1.4s, v2.4s", "sdot\tv0.4s, v1.16b, v2.16b", "ldapr\tw0, [x1]",
        "fadd\th0, h1, h2", "fmul\tv0.8h, v1.8h, v2.8h", "fjcvtzs\tw0, d1", "fcmla\tv0.4s, v1.4s, v2.4s, #90",
        "retaa", "ldraa\tx0, [x1]",
        # more of the same: SVE, more FP16, PAuth's zero forms, SHA3 / SM, MTE, MOPS, crypto / CRC
        "ld1w\t{ z0.s }, p0/z, [x0]", "ptrue\tp0.s", "fmov\th0, w1", "scvtf\th0, w1", "fcsel\th0, h1, h2, eq",
        "fccmp\th0, h1, #0, eq", "facge\tv0.8h, v1.8h, v2.8h", "frecpx\th0, h1", "paciza\tx0", "autdzb\tx1",
        "eor3\tv0.16b, v1.16b, v2.16b, v3.16b", "sha512h\tq0, q1, v2.2d", "sm4e\tv0.4s, v1.4s", "irg\tx0, x1",
        "stg\tx0, [x1]", "cpyfp\t[x0]!, [x1]!, x2!", "setp\t[x0]!, x1!, x2", "bfcvtn\tv0.4h, v1.4s", "cfinv",
        "crc32cx\tw0, w0, x1", "aese\tv0.16b, v1.16b", "pmull\tv0.1q, v1.1d, v2.1d", "sha256h\tq0, q1, v2.4s",
    ]
    V8_0 = [
        "ldaxr\tw8, [x9]", "stlxr\tw10, w8, [x9]", "add\tx0, x1, x2", "fadd\ts0, s1, s2", "fadd\tv0.4s, v1.4s, v2.4s",
        "fcvt\ts0, h1", "fcvt\th0, s1", "ldr\th0, [x1]", "paciasp", "autiasp", "bti\tc", "casing_label:",
        "sqrdmulh\tv0.4s, v1.4s, v2.4s", "fcvtn\tv0.4h, v1.4s", "fcvtl\tv0.4s, v1.4h", "hint\t#0x22",
        "pmull\tv0.8h, v1.8b, v2.8b", "mov\tx0, sp", "ldp\tx29, x30, [sp], #16", "stp\tq0, q1, [x0]",
        "sub\tx0, x0, #1", "subs\tx0, x1, x2", "setting:",
    ]

    def test_unknown_from_the_feature_table(self):
        # llvm-objdump --mattr=+neon prints <unknown> for what Armv8.0 + NEON cannot decode
        self.assertTrue(android_checks.objdump_unknown("  3b08a50:      \t<unknown>"))
        self.assertTrue(android_checks.objdump_unknown("  3b08a50: 88e07c41     \t<unknown>"))
        self.assertFalse(android_checks.objdump_unknown("  3380c24:      \tadd\tx0, x1, x2"))
        self.assertFalse(android_checks.objdump_unknown("0000000003b08a40 <__aarch64_cas4_acq_rel>:"))

    def test_beyond_v8_0(self):
        for insn in self.BEYOND:
            with self.subTest(insn):
                self.assertTrue(android_checks.beyond_armv8_0(insn), insn)

    def test_v8_0(self):
        for insn in self.V8_0:
            with self.subTest(insn):
                self.assertFalse(android_checks.beyond_armv8_0(insn), insn)

    def test_outline_atomics_helpers_are_allowed(self):
        # the NDK's outline atomics: LSE behind a run-time check of the CPU, with an Armv8.0 path beside it
        for f in ("__aarch64_ldadd8_acq_rel", "__aarch64_cas4_relax", "__aarch64_swp1_acq", "__aarch64_ldclr8_rel",
                  "__aarch64_ldset2_acq_rel", "__aarch64_cas16_acq", "__aarch64_ldeor4_relax"):
            with self.subTest(f):
                self.assertTrue(android_checks.runtime_checked(f))
        for f in ("_ZN3vcs11onFrameKickEv", "__aarch64_have_lse_atomics", "my__aarch64_ldadd8_acq_rel"):
            with self.subTest(f):
                self.assertFalse(android_checks.runtime_checked(f))

    def test_objdump_line(self):
        line = "  3380c24: b9000000     \tcasal\tw8, w9, [x10]"
        self.assertEqual(android_checks.objdump_instruction(line), "casal\tw8, w9, [x10]")
        self.assertEqual(android_checks.objdump_instruction("0000000003380c20 <_ZN3vcs14crashTestWriteEPVi>:"), None)
        self.assertEqual(android_checks.objdump_instruction("  3380c24:      \tadd\tx0, x1, x2"), "add\tx0, x1, x2")


class SdkLayout(unittest.TestCase):
    def test_newest_build_tools_at_least_35(self):
        with tempfile.TemporaryDirectory() as sdk:
            for v in ("30.0.3", "34.0.0", "35.0.1", "37.0.0-rc1", "36.0.0"):
                os.makedirs(os.path.join(sdk, "build-tools", v))
            self.assertEqual(os.path.basename(android.find_build_tools(sdk)), "36.0.0")
        with tempfile.TemporaryDirectory() as sdk:
            os.makedirs(os.path.join(sdk, "build-tools", "34.0.0"))
            self.assertIsNone(android.find_build_tools(sdk))

    def test_sdl_source_from_the_cache(self):
        self.assertEqual(android.sdl_source_dir("T", "X:STRING=1\nFETCHCONTENT_SOURCE_DIR_SDL3:PATH=D:/deps/SDL3\n"),
                         "D:/deps/SDL3")
        self.assertEqual(android.sdl_source_dir("T", "FETCHCONTENT_SOURCE_DIR_SDL3:PATH=\n"),
                         os.path.join("T", "_deps", "sdl3-src"))
        self.assertEqual(android.sdl_source_dir("T", ""), os.path.join("T", "_deps", "sdl3-src"))


if __name__ == "__main__":
    unittest.main()


class AndroidDeps(unittest.TestCase):
    """tools/deps.py's android platform: what an offline APK build needs (a release's deps/ with
    FETCHCONTENT_FULLY_DISCONNECTED): the Vulkan backend's libraries and libmpeg2 too, no FFmpeg."""

    def test_android_list(self):
        import deps
        found, ffmpeg = deps.declared("android")
        names = {d["name"].lower() for d in found}
        for name in ("libmpeg2", "volk", "libchdr", "sdl3"):
            self.assertIn(name, names)
        self.assertIsNone(ffmpeg)
        libmpeg2 = [d for d in found if d["name"].lower() == "libmpeg2"][0]
        self.assertEqual((libmpeg2["repo"], libmpeg2["tag"]), ("https://github.com/ittiam-systems/libmpeg2.git", "v1.3.0"))


class ApkLicenses(unittest.TestCase):
    """The game APK carries the licences of what is built into it (assets/licenses/): Apache-2.0 (libmpeg2) wants its
    LICENSE and NOTICE with every binary, BSD (libchdr, zstd) and MIT / zlib their texts."""

    def fake_tree(self, d, skip=None):
        tree = os.path.join(d, "tree")
        self.ndk = os.path.join(d, "ndk")
        for _, where, rel in android.APK_LICENSES:
            if where == "root" or rel == skip:
                continue
            base = self.ndk if where == "ndk" else os.path.join(tree, "_deps", where + "-src")
            path = os.path.join(base, rel.replace("*", "1.0"))
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                f.write("licence of " + where)
        return tree

    def test_every_library_found(self):
        with tempfile.TemporaryDirectory() as d:
            files = android.license_files(self.fake_tree(d), self.ndk)
        names = set(files)
        for name in ("libmpeg2-LICENSE.txt", "libmpeg2-NOTICE.txt", "libchdr.txt", "zstd.txt", "lzma.txt", "SDL3.txt",
                     "gta-vcs-recomp.txt", "miniz.txt", "SDL3-hidapi.txt", "SDL3-yuv2rgb.txt", "ProggyClean.txt",
                     "llvm-runtime.txt"):
            self.assertIn(name, names)
        self.assertEqual(len(names), len(android.APK_LICENSES))

    def test_a_missing_one_stops_the_build(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(SystemExit):
                android.license_files(self.fake_tree(d, skip="NOTICE"), self.ndk)

    def test_from_a_release_deps_folder(self):
        # deps/ supplied the source (FETCHCONTENT_SOURCE_DIR_<NAME> in the cache): read from there
        with tempfile.TemporaryDirectory() as d:
            tree = self.fake_tree(d)
            moved = os.path.join(d, "deps", "libmpeg2")
            shutil.move(os.path.join(tree, "_deps", "libmpeg2-src"), moved)
            with open(os.path.join(tree, "CMakeCache.txt"), "w", encoding="utf-8") as f:
                f.write("FETCHCONTENT_SOURCE_DIR_LIBMPEG2:PATH=%s\n" % moved.replace(os.sep, "/"))
            files = android.license_files(tree, self.ndk)
            self.assertEqual(os.path.normpath(files["libmpeg2-NOTICE.txt"]), os.path.join(moved, "NOTICE"))

    def test_in_the_apk(self):
        with tempfile.TemporaryDirectory() as d:
            base = os.path.join(d, "base.apk")
            with zipfile.ZipFile(base, "w") as z:
                z.writestr("AndroidManifest.xml", b"x")
            dex, so, out = os.path.join(d, "classes.dex"), os.path.join(d, "libmain.so"), os.path.join(d, "o.apk")
            for path in (dex, so):
                with open(path, "wb") as f:
                    f.write(b"x" * 100)
            files = android.license_files(self.fake_tree(d), self.ndk)
            android.assemble_apk(out, base, dex, {"libmain.so": so}, assets={"licenses/" + k: v for k, v in files.items()})
            self.assertEqual(android.verify_apk(out, licenses=True), [])
            with zipfile.ZipFile(out) as z:
                self.assertEqual(z.read("assets/licenses/libmpeg2-NOTICE.txt"), b"licence of libmpeg2")
            android.assemble_apk(out, base, dex, {"libmain.so": so})
            self.assertIn("licenses", "\n".join(android.verify_apk(out, licenses=True)))


class MovieCheck(unittest.TestCase):
    """android.py movie-check: the logos (STINGS.PSS) through the phone's decoder - every picture, none or few
    dropped, and no "skipped" line."""

    LINE = r"[movie] cdrom0:\MOVIES\STINGS.PSS;1: %d pictures shown, %d dropped, 10.8 s"

    def test_results(self):
        texts = ["[disc] x", self.LINE % (321, 0), r"[movie] cdrom0:\MOVIES\INTRO.PSS;1: 2527 pictures shown, 0 dropped, 84.3 s"]
        self.assertEqual(android_checks.movie_results(texts), {"STINGS.PSS": (321, 0), "INTRO.PSS": (2527, 0)})

    def test_good(self):
        self.assertEqual(android_checks.movie_problems(android_checks.movie_results([self.LINE % (321, 0)])), [])
        self.assertEqual(android_checks.movie_problems(android_checks.movie_results([self.LINE % (319, 2)])), [])  # a hitch: fine

    def test_bad(self):
        p = android_checks.movie_problems
        self.assertIn("STINGS.PSS", "\n".join(p({})))                                   # never played
        self.assertIn("321", "\n".join(p(android_checks.movie_results([self.LINE % (300, 0)]))))   # pictures lost
        self.assertIn("dropped", "\n".join(p(android_checks.movie_results([self.LINE % (200, 121)]))))
        self.assertIn("decoder", "\n".join(p({}, ["[movie] built without a video decoder: STINGS.PSS skipped"])))


class PhoneMemory(unittest.TestCase):
    """memcheck.py on a phone: the game's memory from /proc/<pid>/status - the fields memcheck reads on Linux."""

    STATUS = "Name:\tgothamor.vcsrecomp\nVmPeak:\t 9000000 kB\nVmData:\t 2097152 kB\nVmRSS:\t  524288 kB\n" \
             "RssAnon:\t  307200 kB\nRssFile:\t  200000 kB\nVmSwap:\t  102400 kB\n"

    def test_parse(self):
        # the memory column: anonymous pages in RAM + those swapped out - a phone compresses them into zram, where a leak
        # would go on while RssAnon stays flat
        self.assertEqual(android.proc_status_memory(self.STATUS), (2048.0, 512.0, 400.0))
        no_swap = self.STATUS.replace("VmSwap:\t  102400 kB\n", "")
        self.assertEqual(android.proc_status_memory(no_swap), (2048.0, 512.0, 300.0))

    def test_gone(self):
        self.assertIsNone(android.proc_status_memory(""))
        self.assertIsNone(android.proc_status_memory("cat: /proc/1/status: No such file or directory"))


class LicencesMatchTheBuild(unittest.TestCase):
    """Every library APK_LICENSES reads from a FetchContent folder is one the Android build declares (tools/deps.py's
    android list), and the libraries the Android build fetches are in deps.py's list - a release folder builds the APK
    offline only with all of them (sse2neon was missing)."""

    def test_sources_are_declared(self):
        import deps
        declared = {d["name"].lower() for d in deps.declared("android")[0]}
        for name, where, _ in android.APK_LICENSES:
            if where not in ("root", "ndk"):
                self.assertIn(where, declared, name)
        for name in ("sse2neon", "libmpeg2", "libchdr", "sdl3", "zlib", "imgui", "volk", "vulkanheaders",
                     "vulkanmemoryallocator"):
            self.assertIn(name, declared)


class PhoneLauncherDeps(unittest.TestCase):
    """The phone launcher's FreeType (the launcher's text on Android: no system FreeType for apps) is pinned with
    the other libraries and its licence travels in the APK."""

    def test_freetype_is_pinned_and_licensed(self):
        sys.path.insert(0, os.path.dirname(HERE))
        import deps
        names = {d["name"].lower() for d in deps.declared("android")[0]}
        self.assertIn("freetype", names)
        self.assertTrue(any(src == "freetype" for _, src, _ in android.APK_LICENSES), android.APK_LICENSES)


class PhoneLauncherCheck(unittest.TestCase):
    """android.py launcher-check's reading of the launcher's log and its taps (pure)."""

    READY = ("I/VCS ( 123): [launcher] renderer: Vulkan 1.3 (Adreno), FreeType, 3120x1440\n"
             "I/VCS ( 123): [launcher] ready: 3120x1440, scale 2.81, cutout 0,0,0,0, play 340.0,500.5,562.0,146.0\n")

    def test_ready_line(self):
        r = android_checks.parse_launcher_ready(self.READY)
        self.assertEqual((r["width"], r["height"], r["scale"]), (3120, 1440, 2.81))
        self.assertEqual(r["cutout"], (0, 0, 0, 0))
        self.assertEqual(r["play"], (340.0, 500.5, 562.0, 146.0))
        self.assertIsNone(android_checks.parse_launcher_ready("I/VCS: [launcher] start"))

    def test_without_a_disc_no_play(self):
        r = android_checks.parse_launcher_ready("[launcher] ready: 2340x1080, scale 2.62, cutout 96,0,0,0")
        self.assertIsNone(r["play"])
        self.assertEqual(r["cutout"], (96, 0, 0, 0))

    def test_the_last_ready_counts(self):
        r = android_checks.parse_launcher_ready(self.READY + "[launcher] ready: 1440x3120, scale 2.81, cutout 0,0,0,0\n")
        self.assertEqual(r["width"], 1440)

    def test_rail_points(self):
        r = {"width": 2340, "height": 1080, "scale": 2.0, "cutout": (100, 0, 0, 0), "play": None}
        # five items of 64 units (128 px) centred in 1080: from 220; the rail's middle at 100 + 42 * 2
        self.assertEqual(android_checks.rail_point(r, "home"), (184, 284))
        self.assertEqual(android_checks.rail_point(r, "help"), (184, 796))
        # a short screen: the items share its height
        r = {"width": 800, "height": 300, "scale": 1.0, "cutout": (0, 0, 0, 0), "play": None}
        self.assertEqual(android_checks.rail_point(r, "disc"), (42, 90))

    def test_pages_in_order(self):
        text = "[launcher] page settings\nx\n[launcher] page home\n"
        self.assertEqual(android_checks.launcher_pages(text), ["settings", "home"])

    def test_start_args(self):
        self.assertEqual(android_checks.launcher_start_args()[-1], android.PACKAGE + "/" + android.LAUNCHER_ACTIVITY)
        # the game's quit at a frame, passed on by the launcher's Play (debug builds): VCS_ / PS2X_ only
        args = android_checks.launcher_start_args({"VCS_EXIT_AT_FRAME": 300})
        self.assertEqual(args[6:], ["--es", "env.VCS_EXIT_AT_FRAME", "300"])
        with self.assertRaises(ValueError):
            android_checks.launcher_start_args({"SDL_HINT": "1"})

    def test_window_focus(self):
        dumpsys = ("  mCurrentFocus=Window{58c241e u0 com.gothamor.vcsrecomp/com.gothamor.vcsrecomp.LauncherActivity}\n"
                   "  mFocusedApp=ActivityRecord{32cf8ae u0 com.gothamor.vcsrecomp/.LauncherActivity t214}\n")
        self.assertTrue(android_checks.window_focused(dumpsys, android.LAUNCHER_ACTIVITY))
        self.assertFalse(android_checks.window_focused("  mCurrentFocus=Window{1 u0 NotificationShade}\n", android.LAUNCHER_ACTIVITY))


class LauncherLicenses(unittest.TestCase):
    """FreeType's licences come from the launcher's own tree (license_files' other trees)."""

    def test_from_the_launcher_tree(self):
        with tempfile.TemporaryDirectory() as d:
            game = ApkLicenses.fake_tree(ApkLicenses(), d)  # every library in the game's tree ...
            ndk = os.path.join(d, "ndk")
            shutil.rmtree(os.path.join(game, "_deps", "freetype-src"))  # ... but FreeType
            launcher = os.path.join(d, "launcher")
            for rel in ("LICENSE.TXT", "docs/FTL.TXT"):
                path = os.path.join(launcher, "_deps", "freetype-src", rel)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "w", encoding="utf-8") as f:
                    f.write("FTL")
            with self.assertRaises(SystemExit):
                android.license_files(game, ndk)
            files = android.license_files(game, ndk, (launcher,))
            self.assertTrue(os.path.normpath(files["FreeType-FTL.txt"]).startswith(os.path.normpath(launcher)))


class LauncherCommands(unittest.TestCase):
    """android.py's commands for the phone from the PC - doctor --json, the phones with their state, backup,
    log --save, start (docs/LAUNCHER.md)."""

    DEVICES = ("List of devices attached\n"
               "SERIAL0001            device usb:1-1 product:e3qxxx model:MODEL_X1 device:e3q transport_id:3\n"
               "SERIAL0002       unauthorized usb:1-2 transport_id:4\n"
               "SERIAL0003            offline transport_id:5\n\n")

    def test_phones_with_their_state(self):
        self.assertEqual(android.parse_device_states(self.DEVICES), [
            {"serial": "SERIAL0001", "model": "MODEL_X1", "state": "device"},
            {"serial": "SERIAL0002", "model": "", "state": "unauthorized"},
            {"serial": "SERIAL0003", "model": "", "state": "offline"}])
        self.assertEqual(android.parse_devices(self.DEVICES), [("SERIAL0001", "MODEL_X1")])  # unchanged

    def test_doctor_report(self):
        tools = {"sdk": "C:/Android/Sdk", "ndk": "", "build_tools": "", "platform": "", "jdk": "C:/jdk/bin/javac.exe"}
        r = android.doctor_report(tools, ["NDK 28.2"], ["the build folder has a space"],
                                  [{"serial": "S1", "model": "M", "state": "device"}], "D:/b/vcs-debug.apk", None, True,
                                  "D:/b")
        self.assertEqual(r["schema"], 1)
        self.assertEqual(r["tools"], tools)
        self.assertEqual(r["missing"], ["NDK 28.2"])
        self.assertEqual(r["warnings"], ["the build folder has a space"])
        self.assertEqual(r["apk"], {"path": "D:/b/vcs-debug.apk", "exists": False, "time": 0})
        self.assertTrue(r["generated"])
        self.assertEqual(r["build_dir"], "D:/b")
        self.assertEqual(r["phones"][0]["state"], "device")
        json.loads(json.dumps(r))  # what the launcher reads
        built = android.doctor_report(tools, [], [], [], "D:/b/vcs-debug.apk", 1763400000.5, False, "D:/b")
        self.assertEqual(built["apk"], {"path": "D:/b/vcs-debug.apk", "exists": True, "time": 1763400000})

    def test_installed_from_pm_path(self):
        # `adb shell pm path <package>`: "package:/data/app/.../base.apk" when installed, nothing (or an error) when not
        self.assertTrue(android.installed_from_pm("package:/data/app/~~x==/com.gothamor.vcsrecomp-y==/base.apk\n"))
        self.assertFalse(android.installed_from_pm(""))
        self.assertFalse(android.installed_from_pm("Error: no package\n"))

    def test_doctor_report_on_a_failure(self):
        # the launcher always gets JSON: a discovery that throws is an "error" field, not a traceback
        r = android.doctor_failure(RuntimeError("adb exploded"))
        self.assertEqual(r["schema"], 1)
        self.assertIn("adb exploded", r["error"])
        self.assertEqual(r["phones"], [])

    def test_backup_zip_from_the_phones_tar(self):
        # the phone's card (run-as tar of files/mc0) -> backup.py's zip: the manifest, folders, files, in time order
        import io
        import tarfile
        import zipfile
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as t:
            def add(name, data=None, mtime=0):
                info = tarfile.TarInfo(name)
                info.mtime = mtime
                if data is None:
                    info.type = tarfile.DIRTYPE
                    t.addfile(info)
                else:
                    info.size = len(data)
                    t.addfile(info, io.BytesIO(data))
            add("mc0", mtime=100)
            add("mc0/BASLUS-21590GTA40001", mtime=200)
            add("mc0/BASLUS-21590GTA40001/1 In the beginning", b"save", mtime=300)
            add("mc0/BASLUS-21590GTA40001/icon.sys", b"icon", mtime=250)
            add("../evil", b"x", mtime=1)  # never outside the card
        out = os.path.join(tempfile.mkdtemp(), "phone.zip")
        files, saves = android.backup_zip_from_tar(buf.getvalue(), out, "phone SERIAL0001")
        self.assertEqual((files, saves), (2, 1))
        with zipfile.ZipFile(out) as z:
            manifest = json.loads(z.read("backup.json"))
            paths = [e["path"] for e in manifest["entries"]]
            self.assertEqual(paths, ["mc0", "mc0/BASLUS-21590GTA40001", "mc0/BASLUS-21590GTA40001/icon.sys",
                                     "mc0/BASLUS-21590GTA40001/1 In the beginning"])
            self.assertEqual(z.read("mc0/BASLUS-21590GTA40001/1 In the beginning"), b"save")
            self.assertNotIn("../evil", z.namelist())
            self.assertEqual(manifest["source"], "phone SERIAL0001")
        shutil.rmtree(os.path.dirname(out))

    def test_backup_names_and_folder(self):
        # phone backups in a folder of their own (backups/android): not in the Saves sheet's Restore list until a phone
        # card restored onto the PC is checked (the card's order hangs on creation times; toybox tar keeps mtimes)
        before = os.environ.get("VCS_DATA_DIR")
        os.environ["VCS_DATA_DIR"] = tempfile.mkdtemp()
        try:
            folder = android.phone_backups_dir()
            self.assertEqual(os.path.dirname(folder), os.path.join(os.environ["VCS_DATA_DIR"], "backups"))
            self.assertEqual(os.path.basename(folder), "android")
            name = android.phone_backup_name("MODEL_X1", 1763400000)
            self.assertTrue(name.startswith("phone-MODEL_X1-"), name)
            self.assertEqual(android.phone_backup_name("A/B C?", 0)[:13], "phone-A_B_C_-")
        finally:
            shutil.rmtree(os.environ.pop("VCS_DATA_DIR"))
            if before is not None:
                os.environ["VCS_DATA_DIR"] = before

    def test_backup_folders_before_their_files(self):
        # a real tar: a folder's mtime is when its last file was added, later than the files - it must still come
        # first (the card's order hangs on creation order)
        import io
        import tarfile
        import zipfile
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as t:
            for name, data, mtime in (("mc0", None, 500), ("mc0/BASLUS-21590GTA40001", None, 400),
                                      ("mc0/BASLUS-21590GTA40001/icon.sys", b"i", 300),
                                      ("mc0/BASLUS-21590GTA40001/1 In the beginning", b"s", 350)):
                info = tarfile.TarInfo(name)
                info.mtime = mtime
                if data is None:
                    info.type = tarfile.DIRTYPE
                    t.addfile(info)
                else:
                    info.size = len(data)
                    t.addfile(info, io.BytesIO(data))
        folder = tempfile.mkdtemp()
        out = os.path.join(folder, "p.zip")
        android.backup_zip_from_tar(buf.getvalue(), out, "phone")
        with zipfile.ZipFile(out) as z:
            paths = [e["path"] for e in json.loads(z.read("backup.json"))["entries"]]
        shutil.rmtree(folder)
        self.assertEqual(paths, ["mc0", "mc0/BASLUS-21590GTA40001", "mc0/BASLUS-21590GTA40001/icon.sys",
                                 "mc0/BASLUS-21590GTA40001/1 In the beginning"])

    def test_start_answers(self):
        # am start -W: "Status: ok" and its times; an error, or another status (a timeout), is a failure
        self.assertFalse(android.start_failed("Starting: Intent { cmp=x }\nStatus: ok\nLaunchState: COLD\nComplete\n"))
        self.assertTrue(android.start_failed("Error: Activity class {x} does not exist.\n"))
        self.assertTrue(android.start_failed("Starting: Intent { cmp=x }\nStatus: timeout\n"))

    def test_log_dump_and_start(self):
        # log --save ends: logcat -d (no stream); a player's start: no test settings, the screen woken first
        self.assertIn("-d", android.logcat_dump_args())
        self.assertEqual(android.start_args({})[:4], ["shell", "am", "start", "-W"])
