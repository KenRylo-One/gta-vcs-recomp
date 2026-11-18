#!/usr/bin/env python3
"""Reference scenes: run the game along a fixed script, capture screenshots + perf, compare two captures.

    python tools/scenes.py capture OUT [--hidden]            the reference script (SCRIPT below) -> OUT/
    python tools/scenes.py explore OUT [--seconds 120] [--every 3] [--press 40:Return,45:Shift:300] [--hidden]
    python tools/scenes.py compare REF NEW [--out DIR]       per-scene difference + diff images

Every run starts from an empty memory card (VCS_DATA_DIR = build/scenes_data, wiped first), so the boot path is
the same each time: legal screens, loading, title, Start = new game, intro cutscene, Fort Baxter.
Timings are seconds after the control channel answers. The game is driven over the control channel
(tools/gamectl.py), so the window may be covered; it is shown unless --hidden.

capture writes OUT/<scene>.png, OUT/perf.csv (PS2X_PERF_LOG, the whole run), OUT/perf_<scene>.txt (the perf
overlay's numbers for the second before the shot), OUT/run.log and OUT/scenes.json.

compare: scenes marked static should match closely between runs (same renderer -> mean difference ~0);
moving scenes differ with timing, so they are reported but only fail when the picture is black or missing.
Needs Pillow for compare / contact sheets.
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gamectl  # noqa: E402
import toolchain as tc  # noqa: E402

# (seconds, action, argument, static?) - action: shot <scene> | press <key[:ms]> | perf <scene>
# Timeline from `explore` runs (empty card, PS2X_GS=hw, i7-7700K): legal screen ~0.5 s, loading screen 0.7-1.2 s (1.2-1.6 s
# before zlib's inflate ran natively, 2026-10-26: GAME.DTZ is inflated faster - with VCS_NATIVE_INFLATE=0 shoot it at 1.4),
# flyover ~3-38 s (a fade at ~40 s), intro cutscene from ~44 s (Cross skips it), gameplay next to Martinez's bike from
# ~100 s. (Until 2026-10-25 the boot took longer - loading 1-4 s, flyover 6-45 s: the game thread got ~2x faster.)
# Moving scenes drift by a second or two between runs; static ones are loading screen and the pause map.
SCRIPT = [
    (1.0, "shot", "loading", True),
    (12.0, "shot", "flyover_road", False),
    (24.0, "shot", "flyover_tower", False),
    (36.0, "shot", "flyover_base", False),
    (38.0, "perf", "flyover", False),
    (72.0, "shot", "cutscene_office", False),
    (86.0, "perf", "cutscene", False),
    (88.0, "press", "Shift", False),            # Cross: skip the cutscene
    (106.0, "shot", "gameplay_hud", False),
    (108.0, "perf", "gameplay", False),
    (110.0, "press", "Escape", False),          # Start: pause menu (map)
    (116.0, "shot", "pause_map", True),
    (118.0, "press", "Escape", False),          # back out of it (Triangle on the tab bar)
    (124.0, "shot", "gameplay_resumed", False),
]
STATIC_TOLERANCE = 2.0  # mean absolute difference (0-255) a static scene may have


# The game's control channel and, on a phone, where it runs (VCS_TARGET=android[:serial]; docs/ANDROID.md
# "Vulkan on a phone"): there the game starts through tools/android.py's session and its screenshots come back to the PC
# one by one.
PORT = gamectl.DEFAULT_PORT
PHONE = None  # {"sdk": ..., "serial": ...} for a run on a phone
PHONE_DATA = "rig-data"
# the original display settings whatever vcs.ini says (captures compare across runs); a caller's env wins
SCENE_SETTINGS = (("VCS_PERF_OVERLAY", "0"), ("VCS_ASPECT", "43"), ("VCS_HUD", "0"), ("VCS_FPS", "30"),
                  ("PS2X_HW_SCALE", "1"), ("PS2X_HW_MSAA", "1"), ("PS2X_HW_ANISO", "0"), ("VCS_SKIP_MOVIES", "1"),
                  ("PS2X_CAPTURE_SIZE", "960x672"))  # the last: screenshots independent of the window size


# The PC's own settings that mean nothing on a phone: where things are on the PC, which target, the PC's port
PHONE_ENV_SKIP = ("PS2X_PERF_LOG", "VCS_TARGET", "VCS_DATA_DIR", "VCS_BUILD_DIR", "VCS_ANDROID_BUILD_DIR", "PS2X_CONTROL_PORT",
                  "VCS_ISO", "VCS_EXE", "VCS_LLVM_MINGW", "VCS_CMAKE", "VCS_NINJA", "VCS_GLSLANG", "VCS_SPIRV_CROSS",
                  "VCS_TOOLCHAIN", "PS2X_FRAME_DUMP_DIR")


def phone_env(environ, extra_env):
    """The game's settings for a run on a phone: SCENE_SETTINGS, then the PC's VCS_* / PS2X_* variables (a switch set for
    the capture, as a PC run takes it - e.g. PS2X_THREAD_PLACEMENT; docs/ANDROID.md "Speed and memory"), then the
    caller's; never the PC-only ones (PHONE_ENV_SKIP, VCS_TEST_*, and any whose value is a PC path - a drive letter)."""
    env = dict(SCENE_SETTINGS)
    for source in (environ, extra_env or {}):
        env.update({k: v for k, v in source.items()
                    if k.startswith(("VCS_", "PS2X_")) and k not in PHONE_ENV_SKIP and not k.startswith("VCS_TEST_")
                    and not re.match(r"^[A-Za-z]:[\\/]", str(v))})
    return env


def launch_phone(out, serial, extra_env):
    global PORT, PHONE
    import android
    env = phone_env(os.environ, extra_env)
    proc, log_path = android.start_session(serial=serial, env=env, name="scenes-" + os.path.basename(os.path.abspath(out)))
    PORT = android.PC_PORT
    PHONE = {"sdk": android.Sdk(), "serial": proc.serial}
    if not gamectl.wait(port=PORT, timeout=120):
        proc.kill()
        tc.fail("the game on the phone did not open its control channel (see %s)" % log_path)
    return proc, None, time.time()


def launch(out, hidden, extra_env=None):
    kind, serial = tc.target()
    if kind == "android":
        return launch_phone(out, serial, extra_env)
    if not os.path.isfile(tc.VCS_EXE):
        tc.fail("not built yet: python tools/build.py --recompile")
    iso = tc.find_iso(None)
    data = os.path.join(tc.BUILD, "scenes_data")
    shutil.rmtree(data, ignore_errors=True)
    os.makedirs(data)
    env = dict(os.environ)
    for key, value in SCENE_SETTINGS:
        env.setdefault(key, value)
    env["PS2X_CONTROL"] = "1"
    env["VCS_DATA_DIR"] = data
    tc.test_window(env, visible=not hidden and os.environ.get("VCS_TEST_VISIBLE") == "1")
    env.update(extra_env or {})
    log = open(os.path.join(out, "run.log"), "w", encoding="utf-8")
    proc = subprocess.Popen([tc.VCS_EXE, iso], cwd=out, stdout=log, stderr=subprocess.STDOUT, env=env)
    if not gamectl.wait(timeout=60):
        proc.kill()
        tc.fail("the game did not open its control channel (see " + os.path.join(out, "run.log") + ")")
    return proc, log, time.time()


def stop(proc, log):
    try:
        gamectl.send("quit", port=PORT, timeout=5)
    except OSError:
        pass
    try:
        proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        proc.kill()
        if not PHONE:
            proc.wait()
    if log:
        log.close()


def wait_until(t0, seconds, proc):
    while time.time() - t0 < seconds:
        if proc.poll() is not None:
            tc.fail(f"the game exited early (code {proc.returncode})")
        time.sleep(0.05)


def press(arg):
    key, _, ms = arg.partition(":")
    gamectl.send(f"press {key} {ms or 150}", port=PORT)


def shot(path):
    if PHONE:  # shot inside the app, then to the PC (android.pull_app_file)
        import android
        relative = "shots/" + os.path.basename(path)
        android.run_as(PHONE["sdk"], PHONE["serial"], "mkdir -p files/%s/shots" % PHONE_DATA, check=False)
        reply = gamectl.send("screenshot " + android.app_path(PHONE_DATA, relative), port=PORT)
        if reply.startswith("ok") and not android.pull_app_file(PHONE["sdk"], PHONE["serial"], PHONE_DATA, relative, path):
            reply = "error the screenshot did not come off the phone"
    else:
        reply = gamectl.send("screenshot " + os.path.abspath(path), port=PORT)
    if not reply.startswith("ok"):
        print(f"  screenshot failed: {reply}")
    return reply


def run_script(out, steps, hidden):
    os.makedirs(out, exist_ok=True)
    proc, log, t0 = launch(out, hidden, {"PS2X_PERF_LOG": os.path.abspath(os.path.join(out, "perf.csv"))})
    taken = []
    try:
        for seconds, action, arg, static in steps:
            wait_until(t0, seconds, proc)
            if action == "press":
                press(arg)
            elif action == "perf":
                with open(os.path.join(out, f"perf_{arg}.txt"), "w") as f:
                    f.write(gamectl.send("perf", port=PORT) + "\n")
            elif action == "shot":
                shot(os.path.join(out, arg + ".png"))
                taken.append({"scene": arg, "t": round(time.time() - t0, 1), "static": static})
                print(f"  {time.time() - t0:6.1f}s {arg}")
    finally:
        stop(proc, log)
    with open(os.path.join(out, "scenes.json"), "w") as f:
        json.dump({"exe": tc.VCS_EXE, "gs": os.environ.get("PS2X_GS", "hw"), "scenes": taken}, f, indent=1)
    return taken


def contact_sheet(paths, out_path, columns=6, width=320):
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        return
    if not paths:
        return
    thumbs = []
    for p in paths:
        im = Image.open(p).convert("RGB")
        thumbs.append((os.path.splitext(os.path.basename(p))[0], im.resize((width, width * im.height // im.width))))
    h = max(t.height for _, t in thumbs) + 16
    rows = (len(thumbs) + columns - 1) // columns
    sheet = Image.new("RGB", (columns * width, rows * h), (32, 32, 32))
    draw = ImageDraw.Draw(sheet)
    for i, (name, t) in enumerate(thumbs):
        x, y = (i % columns) * width, (i // columns) * h
        sheet.paste(t, (x, y + 16))
        draw.text((x + 4, y + 2), name, fill=(230, 230, 230))
    sheet.save(out_path)


def cmd_explore(a):
    steps = []
    for item in filter(None, (a.press or "").split(",")):
        t, _, key = item.partition(":")
        steps.append((float(t), "press", key, False))
    t = a.every
    while t <= a.seconds:
        steps.append((t, "shot", f"t{t:05.1f}", False))
        t += a.every
    steps.sort(key=lambda s: (s[0], s[1] != "press"))
    run_script(a.out, steps, a.hidden)
    shots = sorted(os.path.join(a.out, f) for f in os.listdir(a.out) if f.startswith("t") and f.endswith(".png"))
    contact_sheet(shots, os.path.join(a.out, "sheet.png"))
    print("contact sheet: " + os.path.join(a.out, "sheet.png"))


def cmd_capture(a):
    if not SCRIPT:
        tc.fail("SCRIPT is empty")
    taken = run_script(a.out, SCRIPT, a.hidden)
    contact_sheet([os.path.join(a.out, s["scene"] + ".png") for s in taken], os.path.join(a.out, "sheet.png"))
    print(f"{len(taken)} scenes in {a.out}")


def compare_images(ref, new, diff_path):
    from PIL import Image, ImageChops, ImageStat
    a = Image.open(ref).convert("RGB")
    b = Image.open(new).convert("RGB")
    if a.size != b.size:
        b = b.resize(a.size)
    d = ImageChops.difference(a, b)
    mean = sum(ImageStat.Stat(d).mean) / 3.0
    big = sum(d.convert("L").histogram()[25:]) * 100.0 / (a.width * a.height)
    brightness = sum(ImageStat.Stat(b).mean) / 3.0
    d.point(lambda v: min(255, v * 4)).save(diff_path)
    return mean, big, brightness


def cmd_compare(a):
    try:
        import PIL  # noqa: F401
    except ImportError:
        tc.fail("compare needs Pillow (pip install pillow)")
    with open(os.path.join(a.ref, "scenes.json")) as f:
        scenes = json.load(f)["scenes"]
    out = a.out or os.path.join(a.new, "diff")
    os.makedirs(out, exist_ok=True)
    failed = 0
    print(f"{'scene':24} {'static':6} {'mean':>6} {'>24 %':>6} {'bright':>6}  result")
    for s in scenes:
        name = s["scene"]
        ref, new = os.path.join(a.ref, name + ".png"), os.path.join(a.new, name + ".png")
        if not os.path.isfile(new):
            print(f"{name:24} {'':6} {'':>6} {'':>6} {'':>6}  FAIL missing")
            failed += 1
            continue
        mean, big, bright = compare_images(ref, new, os.path.join(out, name + ".png"))
        ok = bright > 3.0 and (not s["static"] or mean <= STATIC_TOLERANCE)
        failed += not ok
        print(f"{name:24} {'yes' if s['static'] else 'no':6} {mean:6.2f} {big:6.2f} {bright:6.1f}  {'ok' if ok else 'FAIL'}")
    for f in sorted(os.listdir(a.ref)):
        if f.startswith("perf_") and f.endswith(".txt") and os.path.isfile(os.path.join(a.new, f)):
            print(f"\n{f[5:-4]}:\n  ref {open(os.path.join(a.ref, f)).read().strip()}\n  new {open(os.path.join(a.new, f)).read().strip()}")
    print(f"\ndiff images (x4): {out}")
    sys.exit(1 if failed else 0)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("capture")
    p.add_argument("out")
    p.add_argument("--hidden", action="store_true")
    p = sub.add_parser("explore")
    p.add_argument("out")
    p.add_argument("--seconds", type=float, default=120.0)
    p.add_argument("--every", type=float, default=3.0)
    p.add_argument("--press", help="T:KEY[:MS],... key presses at those seconds")
    p.add_argument("--hidden", action="store_true")
    p = sub.add_parser("compare")
    p.add_argument("ref")
    p.add_argument("new")
    p.add_argument("--out")
    a = ap.parse_args()
    {"capture": cmd_capture, "explore": cmd_explore, "compare": cmd_compare}[a.cmd](a)


if __name__ == "__main__":
    main()
