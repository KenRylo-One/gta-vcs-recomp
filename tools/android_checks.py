#!/usr/bin/env python3
"""The phone checks of tools/android.py (docs/ANDROID.md): the commands that start the game or the launcher on a phone
and judge what it did - lifecycle, relaunch, rig-check, movie-check, launcher-check, touch-check, crash-test, validate,
hello - and verify-lib (the library against Armv8.0-A). Their pure parts are tested in tools/tests/test_android.py.
android.py builds, installs and reaches the phone; its command line runs these too (python tools/android.py
lifecycle ...).
"""
import hashlib
import os
import re
import shlex
import shutil
import struct
import subprocess
import sys
import time
import zipfile
import zlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import toolchain as tc  # noqa: E402
from android import (  # noqa: E402
    ABI, ACTIVITY, ANDROID_DIR, LAUNCHER_ACTIVITY, PACKAGE, Sdk, adb, ask_control_port, build_dir,
    configure_and_build, exe, game_tree, install, logcat_lines, ndk_host, package_apk, parse_env, pick_serial,
    run_as, run_game, sdl_source_dir, start_args, test_env, wake_args,
)

# Khronos' validation layer for `validate`: put into the debug app's folder, never into an APK
VALIDATION = {"version": "1.4.363.0",
              "url": "https://github.com/KhronosGroup/Vulkan-ValidationLayers/releases/download/vulkan-sdk-1.4.363.0/"
                     "android-binaries-1.4.363.0.zip",
              "sha256": "9a3b8e32cb3330406dd4f3651594201635baee4528da8e2a5300e4f55e1a9cc7",
              "lib": "libVkLayer_khronos_validation.so"}
VALIDATION_LAYER = "VK_LAYER_KHRONOS_validation"

# ---- the instruction set: Armv8.0-A only (arm64-v8a's promise) -----------------------------------------------------
# An Exynos 9610 phone (Cortex-A73 / A53) died of SIGILL on a -march=armv8.2-a build. What compilers emit from
# later levels: LSE atomics (8.1), RDM (8.1), FP16 arithmetic (8.2), dot product (8.2+), RCpc (8.3), JS conversion and
# complex numbers (8.3), and pointer authentication outside the hint space (8.3: the hint forms - paciasp, autiasp,
# bti - are NOPs on older CPUs and fine).
_LSE = re.compile(r"^(cas|casp|swp|ld(add|clr|eor|set|smax|smin|umax|umin)|st(add|clr|eor|set|smax|smin|umax|umin))"
                  r"(a|l|al)?(b|h)?$")
_LATER = {"sqrdmlah", "sqrdmlsh", "sdot", "udot", "usdot", "sudot", "ldapr", "ldaprb", "ldaprh", "ldapur", "ldapurb",
          "ldapurh", "ldapursb", "ldapursh", "ldapursw", "stlur", "stlurb", "stlurh", "fjcvtzs", "fcmla", "fcadd",
          "retaa", "retab", "braa", "brab", "blraa", "blrab", "braaz", "brabz", "blraaz", "blrabz", "eretaa", "eretab",
          "ldraa", "ldrab", "pacga", "xpaci", "xpacd", "pacia", "pacib", "pacda", "pacdb", "autia", "autib", "autda",
          "autdb", "frint32x", "frint32z", "frint64x", "frint64z", "bfcvt", "bfdot", "bfmmla", "smmla", "ummla",
          "usmmla", "fmlal", "fmlal2", "fmlsl", "fmlsl2"}
# float arithmetic that is 8.2's FP16 when it works on h registers or .4h / .8h vectors (conversions and moves of
# halves - fcvt, ldr h - are 8.0)
_FP_ARITH = re.compile(r"^f(add|sub|mul|div|madd|msub|nmadd|nmsub|nmul|mla|mls|max|min|maxnm|minnm|abs|neg|sqrt|cmp|cmpe|"
                       r"cm(eq|ge|gt|le|lt)|rint[ainmpxz]|recpe|recps|rsqrte|rsqrts|cvt[amnpz][su]|mulx|abd|addp|"
                       r"maxp|minp|maxv|minv|maxnmv|minnmv)$")
_HALF = re.compile(r"(^|[\s,])h\d+\b|\.[48]h\b")


# Also later than Armv8.0: SVE / SME, PAuth's zero-modifier forms, SHA3 / SHA512 / SM3 / SM4, MTE,
# MOPS, BFloat16, flag manipulation, LS64; and crypto / CRC, which Armv8.0 makes optional (the library has none).
_LATER |= {"paciza", "pacizb", "pacdza", "pacdzb", "autiza", "autizb", "autdza", "autdzb",
           "eor3", "rax1", "xar", "bcax", "sha512h", "sha512h2", "sha512su0", "sha512su1", "sm3ss1", "sm3tt1a",
           "sm3tt1b", "sm3tt2a", "sm3tt2b", "sm3partw1", "sm3partw2", "sm4e", "sm4ekey",
           "irg", "gmi", "stg", "stzg", "st2g", "stz2g", "stgp", "ldg", "addg", "subg", "subp", "subps", "ldgm", "stgm",
           "stzgm", "bfcvtn", "bfcvtn2", "bfmlalb", "bfmlalt", "cfinv", "rmif", "axflag", "xaflag", "ld64b", "st64b",
           "st64bv", "st64bv0", "frecpx", "fccmp", "fccmpe", "fcsel", "facge", "facgt", "fmaxnmp", "fminnmp",
           "aese", "aesd", "aesmc", "aesimc", "sha1c", "sha1h", "sha1m", "sha1p", "sha1su0", "sha1su1", "sha256h",
           "sha256h2", "sha256su0", "sha256su1"}
_MOPS = re.compile(r"^(cpyf?[pme]\w*|set(g)?[pme]\w*|setf(8|16))$")
_SVE_REG = re.compile(r"(^|[\s,{\[])(z|p)\d+(\.|/|\b)")
_HALF_ANY = {"fmov", "scvtf", "ucvtf", "frecpx", "fccmp", "fccmpe", "fcsel", "facge", "facgt", "fmaxnmp", "fminnmp"}


def objdump_unknown(line):
    """A `llvm-objdump --mattr=+neon` line the disassembler could not decode at Armv8.0 + NEON (<unknown>)."""
    return bool(re.match(r"^\s*[0-9a-f]+:\s+(?:[0-9a-f]{8}\s+)?\t?<unknown>", line))


def objdump_instruction(line):
    """`llvm-objdump -d` line -> "mnemonic\\toperands", or None for labels and other lines."""
    m = re.match(r"^\s*[0-9a-f]+:\s+(?:[0-9a-f]{8}\s+)?\t?([a-z][\w.]*)(.*)$", line)
    if not m:
        return None
    return (m.group(1) + m.group(2)).strip()


def beyond_armv8_0(insn):
    """Does this instruction need more than Armv8.0-A + NEON (arm64-v8a's promise)? The hand-made second check:
    verify-lib's first is llvm-objdump's own feature table (--mattr=+neon, objdump_unknown)."""
    mnemonic, _, operands = insn.partition("\t")
    mnemonic = mnemonic.strip()
    if mnemonic.endswith(":"):
        return False
    if _LSE.match(mnemonic) or _MOPS.match(mnemonic) or mnemonic.startswith("crc32"):
        return True
    if mnemonic in _LATER and mnemonic not in _HALF_ANY:
        return True
    if mnemonic in ("pmull", "pmull2") and (".1q" in operands or ".1d" in operands or ".2d" in operands):
        return True  # the 64-bit polynomial multiply is crypto; the 8-bit one (.8h from .8b) is plain NEON
    if mnemonic == "mrs" and ("RNDR" in operands.upper()):
        return True
    if _SVE_REG.search(operands) or mnemonic in ("ptrue", "pfalse", "whilelo", "whilelt", "ptest"):
        return True  # SVE / SME
    if mnemonic in _HALF_ANY and _HALF.search(operands):
        return True  # FP16: any of these on h registers (fmov h0, w1 / fcsel h0, h1, h2 ...)
    if mnemonic in ("fccmp", "fccmpe", "fcsel", "facge", "facgt", "fmaxnmp", "fminnmp", "frecpx") and not _HALF.search(operands):
        return False  # their single / double forms are Armv8.0
    return bool(_FP_ARITH.match(mnemonic) and _HALF.search(operands))


_OUTLINE_ATOMICS = re.compile(r"^__aarch64_(cas|swp|ldadd|ldclr|ldeor|ldset)(1|2|4|8|16)_(relax|acq|rel|acq_rel)$")


def runtime_checked(function):
    """The NDK's outline-atomics helpers (compiler-rt): they use LSE only after checking the CPU at run time
    (__aarch64_have_lse_atomics), with an Armv8.0 path beside it - fine on every phone."""
    return bool(_OUTLINE_ATOMICS.match(function))


def verify_baseline(lib, objdump, limit=20):
    """Disassembles `lib` and returns up to `limit` instructions beyond Armv8.0-A, as (instruction, function)."""
    # Decoded at Armv8.0 + NEON only: anything later comes out as <unknown> (the disassembler's own feature table,
    # complete where the hand-made beyond_armv8_0 is not). The outline-atomics helpers are told apart by their names,
    # so the library must keep its symbol table (package_game strips debug sections only).
    found = []
    function = "?"
    proc = subprocess.Popen([objdump, "-d", "--no-show-raw-insn", "--mattr=+neon", lib], stdout=subprocess.PIPE,
                            text=True, encoding="utf-8", errors="replace")
    try:
        for line in proc.stdout:
            if line.endswith(">:\n"):
                function = line.split("<", 1)[-1][:-3]
                continue
            if runtime_checked(function):
                continue
            if objdump_unknown(line):
                found.append(("<unknown> at " + line.split(":", 1)[0].strip(), function))
            else:
                insn = objdump_instruction(line)
                if not (insn and beyond_armv8_0(insn)):
                    continue
                found.append((insn, function))
            if len(found) >= limit:
                break
    finally:
        proc.kill()
        proc.wait()
    return found


def cmd_verify_lib(args):
    sdk = Sdk()
    lib = args.lib or os.path.join(game_tree(), "apk-lib", "libmain.so")
    objdump = os.path.join(sdk.ndk, "toolchains", "llvm", "prebuilt", ndk_host(), "bin", exe("llvm-objdump"))
    tc.stage("verify-lib", "Checking the library's instruction set")
    found = verify_baseline(lib, objdump)
    for insn, function in found:
        print("[android] beyond Armv8.0: %s  (in %s)" % (insn.replace("\t", " "), function))
    print("[android] %s: %s" % (tc.show(lib), "Armv8.0-A only" if not found else "uses later instructions"))
    return 1 if found else 0


def picture_alive(width, height, rows, bpp=3):
    """A screenshot shows a picture, not one flat colour (a dead swapchain: black, or one colour with a small spot).
    About 64 x 48 samples, colours in steps of 16; alive: 8 colours or more and 2 % of the samples off the main one.
    rows: RGB (bpp 3) or RGBA (4) bytes. It does not tell the game from another app's screen or a frozen frame: the
    lifecycle check relies on the log's front events and the new swapchain for those."""
    sx, sy = max(1, width // 64), max(1, height // 48)
    counts = {}
    for y in range(0, height, sy):
        row = rows[y]
        for x in range(0, width, sx):
            key = (row[bpp * x] >> 4, row[bpp * x + 1] >> 4, row[bpp * x + 2] >> 4)
            counts[key] = counts.get(key, 0) + 1
    total = sum(counts.values())
    return len(counts) >= 8 and total - max(counts.values()) >= total * 0.02


def sound_fill(lines):
    """The sound buffer's highest fill in ms over PS2X_AUDIO_STATS' lines (information: an output stall raises it too)."""
    fills = [int(m.group(1)) for m in (re.match(r"\[audio\] .*queued (\d+) ", l.text) for l in lines) if m]
    return max(fills) if fills else None


def picture_rounds(rounds):
    """The lifecycle check's pictures: [(before Home, after the return)], each True / False (picture_alive) or an
    error text. Black after the return fails only where the picture before Home was not black: black on both sides is
    the game's own (a fade, a loading gap) - not checked, but at least half the rounds must be."""
    problems, checked, usable = [], 0, 0
    for i, (before, after) in enumerate(rounds, 1):
        if isinstance(after, list):  # several after the return: one picture is enough (the game's own fades)
            after = True if True in after else False if False in after else after[0]
        if isinstance(after, str):
            problems.append("screenshot after return %d: %s" % (i, after))
            continue
        usable += 1
        if after is True or before is True:
            checked += 1
            if after is not True:
                problems.append("no picture after return %d" % i)
    if usable and checked * 2 < usable:
        problems.append("the picture checked after %d of %d returns only (black before Home)" % (checked, usable))
    return problems


def raw_screencap(data):
    """`adb exec-out screencap` without -p: width, height, format (1 = RGBA_8888) and, from Android 11 on, a colour
    space, then the pixels. -> (width, height, rows of RGBA bytes)."""
    if len(data) < 12:
        raise ValueError("a screencap of %d bytes" % len(data))
    width, height, fmt = struct.unpack("<III", data[:12])
    size = width * height * 4
    header = len(data) - size
    if fmt != 1 or header not in (12, 16):
        raise ValueError("a screencap of format %d, %dx%d, %d bytes" % (fmt, width, height, len(data)))
    return width, height, [data[header + y * width * 4:header + (y + 1) * width * 4] for y in range(height)]


def write_png(path, width, height, rows):
    """RGBA rows -> an 8-bit RGBA PNG (no filter)."""
    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)
    raw = b"".join(b"\0" + r for r in rows)
    with open(path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)) +
                chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


# lines allowed while the app is away: the platform's own, and the answer to Android's low-memory signal, which comes at
# the move to the background on a phone below 6 GB
LIFECYCLE_AWAY_OK = ("[platform]", "[rsl-world] the system is low on memory")


def lifecycle_hold_gaps(lines):
    """Seconds from each pause (SDL pauses the sound at that pump) to the game thread's hold: the game runs on unseen in
    between - up to ~1 s on a slow phone, whose game thread then waits on a render pipeline stopped with the main thread.
    Lines without a time (logcat -v brief) give none."""
    gaps, paused = [], None
    for l in lines:
        if l.text.startswith("[platform] the app goes to the background"):
            paused = l.seconds
        elif l.text.startswith("[input] app in the background") and paused is not None and l.seconds is not None:
            gaps.append(l.seconds - paused)
            paused = None
    return gaps


def lifecycle_away_frames(lines):
    """Per return, the first sound line's `discarded away` (ps2AudioAway: the stale queue cleared at the pause and the
    sound discarded while away) - None where that line has no such counter (an older build) or there is no line."""
    out, waiting = [], False
    for l in lines:
        if l.text.startswith("[platform] the app is in front again"):
            out.append(None)
            waiting = True
        elif waiting and l.text.startswith("[audio] produced"):
            m = re.search(r"discarded away (\d+)", l.text)
            out[-1] = int(m.group(1)) if m else None
            waiting = False
    return out


def lifecycle_report(lines, rounds, away, rhi="null", sound=False):
    """The lifecycle check's verdict from the log: [problems] ([] = ok). Each round: the app goes to the background,
    the game thread waits about `away` seconds, it comes back; nothing of the game's own (VCS lines but the pause's)
    is logged while it is away; no crash. With Vulkan: a new swapchain after each return (Android destroys the
    window surface in the background) and no Vulkan error."""
    problems = []
    texts = [l.text for l in lines]
    went = sum(1 for t in texts if t.startswith("[platform] the app goes to the background"))
    back = sum(1 for t in texts if t.startswith("[platform] the app is in front again"))
    waits = [float(m.group(1)) for m in (re.match(r"\[input\] app in front: the game thread goes on after ([\d.]+) s", t)
                                          for t in texts) if m]
    if went != rounds or back != rounds:
        problems.append("%d / %d background / front events for %d rounds" % (went, back, rounds))
    if len(waits) != rounds:
        problems.append("the game thread waited %d times for %d rounds" % (len(waits), rounds))
    problems += ["a wait of %.1f s for %d s away" % (w, away) for w in waits if not (away * 0.5 <= w <= away * 2 + 5)]
    problems += ["the game thread held %.1f s after the pause (more than 2 s)" % g for g in lifecycle_hold_gaps(lines)
                 if g > 2.0]
    # away: from the game thread's wait to the platform's return (the render thread may log at once after that)
    inside = False
    for l in lines:
        if l.text.startswith("[input] app in the background"):
            inside = True
        elif l.text.startswith("[platform] the app is in front again"):
            inside = False
        elif inside and l.tag == "VCS" and not l.text.startswith(LIFECYCLE_AWAY_OK) and l.text.strip():
            problems.append("the game logged while in the background: " + l.text[:120])
            break
    problems += ["crash: " + t[:160] for t in texts if t.startswith("[crash]") or "FATAL EXCEPTION" in t][:3]
    if rhi == "vulkan":
        made, waiting = 0, False  # a swapchain between a return and the next background
        for t in texts:
            if t.startswith("[platform] the app is in front again"):
                waiting = True
            elif t.startswith("[platform] the app goes to the background"):
                waiting = False
            elif waiting and t.startswith("[rhi] Vulkan swapchain"):
                made, waiting = made + 1, False
        if made != rounds:
            problems.append("%d new swapchain(s) after %d returns" % (made, rounds))
        problems += ["renderer: " + t[:160] for t in texts
                     if t.startswith("[rhi]") and ("VK_ERROR_" in t or "VkResult -" in t)][:3]
    if sound:
        # PS2X_AUDIO_STATS' lines from each return to the next background: the sound side makes no more than real
        # time and nothing is dropped (a replay of the time away would show as more than real time and a full
        # buffer). The first line after a return covers the time away (a few %).
        returns, current = [], None
        for t in texts:
            if t.startswith("[platform] the app is in front again"):
                current = []
                returns.append(current)
            elif t.startswith("[platform] the app goes to the background"):
                current = None
            elif current is not None:
                m = re.match(r"\[audio\] produced (\d+)% .*dropped (\d+); ", t)
                if m:
                    away_frames = re.search(r"discarded away (\d+)", t)  # ps2AudioAway; older builds have none
                    current.append((int(m.group(1)), int(m.group(2)), int(away_frames.group(1)) if away_frames else 0))
        for i, stats in enumerate(returns, 1):
            if not stats:
                problems.append("no [audio] line after return %d" % i)
                continue
            made, dropped = max(s[0] for s in stats), sum(s[1] for s in stats)
            discarded = stats[0][2]  # the first line covers the time away
            if discarded > 2 * 48000:
                problems.append("%d sound frames discarded while away before return %d (more than 2 s)" % (discarded, i))
            if made > 105:
                problems.append("sound made %d%% of real time after return %d (the time away replayed)" % (made, i))
            if dropped:
                problems.append("%d sound frames dropped after return %d" % (dropped, i))
    return problems


def cmd_lifecycle(args):
    """lifecycle: the game goes to the background and back `rounds` times (Home, then the launcher's start), stays
    paused while away, comes back alive."""
    sdk = Sdk()
    serial = pick_serial(sdk, args.serial)
    log_path = os.path.join(tc.ROOT, "build", "run", "android-lifecycle.log")
    first, away, gap = float(args.first), float(args.away), 15.0
    actions, shots = [], {}
    drawn = args.rhi != "null"  # a picture to look at before Home and after each return

    def shoot(i, when):
        path = os.path.join(tc.ROOT, "build", "run", "android-lifecycle-%d-%s.png" % (i + 1, when))
        try:
            width, height, rows = raw_screencap(adb(sdk, serial, "exec-out", "screencap", binary=True).stdout)
        except ValueError as e:
            shots[i, when] = str(e)
            return
        write_png(path, width, height, rows)
        shots[i, when] = picture_alive(width, height, rows, bpp=4)

    for i in range(args.rounds):
        at = first + i * (away + gap)
        if drawn:
            actions.append((at - 2, lambda i=i: shoot(i, "before")))
            for k, after in enumerate((6, 9, 12)):  # seconds after the return
                actions.append((at + away + after, lambda i=i, k=k: shoot(i, "after%d" % (k + 1))))
        actions.append((at, lambda: adb(sdk, serial, "shell", "input", "keyevent", "KEYCODE_HOME")))
        actions.append((at + away, lambda: adb(sdk, serial, "shell", "am", "start", "-n", PACKAGE + "/" + ACTIVITY)))
    total = first + args.rounds * (away + gap) + 5
    extra = parse_env(args.env)
    extra.update({"VCS_RHI": args.rhi, "PS2X_AUDIO_STATS": "1"})  # the sound buffer every 5 s
    env = test_env(extra)
    text, running = run_game(sdk, serial, env, total, log_path, actions=actions)
    lines = logcat_lines(text)
    problems = lifecycle_report(lines, args.rounds, away, rhi=args.rhi, sound=True)
    fill = sound_fill(lines)
    if fill is not None:
        print("[android] the sound buffer's highest fill: %d ms (target 60)" % fill)
    gaps = lifecycle_hold_gaps(lines)
    if gaps:
        print("[android] the game thread held %s ms after each pause" % ", ".join("%.0f" % (g * 1000) for g in gaps))
    away_frames = [n for n in lifecycle_away_frames(lines) if n is not None]
    if away_frames:
        print("[android] sound cleared / discarded while away: %s frames" % ", ".join(str(n) for n in away_frames))
        if 0 in away_frames:
            print("[android] warning: nothing cleared or discarded at a return - is ps2AudioAway still called?")
    if drawn:
        problems += picture_rounds([(shots.get((i, "before"), "not taken"),
                                     [shots.get((i, "after%d" % k), "not taken") for k in (1, 2, 3)])
                                    for i in range(args.rounds)])
    if not running:
        problems.append("the game was not running at the end")
    for p in problems:
        print("[android] " + p)
    print("[android] lifecycle %s (%d rounds, %d s away each; log %s)" % ("ok" if not problems else "FAILED",
                                                                         args.rounds, away, tc.show(log_path)))
    return 0 if not problems else 1


def cmd_relaunch(args):
    """Start, stop, start again `times` times: each start reaches the disc (a vanished process must not leave Android
    restarting the game, nor a start keep the last one's state)."""
    sdk = Sdk()
    serial = pick_serial(sdk, args.serial)
    failures = 0
    for i in range(args.times):
        log_path = os.path.join(tc.ROOT, "build", "run", "android-relaunch-%d.log" % (i + 1))
        text, running = run_game(sdk, serial, test_env({"VCS_RHI": "null"}), 20, log_path)
        texts = [l.text for l in logcat_lines(text)]
        ok = running and any(t.startswith("[disc] ") for t in texts) and not any(t.startswith("[crash]") for t in texts)
        failures += 0 if ok else 1
        print("[android] start %d: %s" % (i + 1, "ok" if ok else "FAILED (%s)" % tc.show(log_path)))
    print("[android] relaunch %s" % ("ok" if not failures else "FAILED"))
    return 0 if not failures else 1


STINGS_PICTURES = 321  # the logos movie (STINGS.PSS): 321 pictures on every platform (the PC's FFmpeg too)


def movie_results(texts):
    """[movie] lines -> {file name: (pictures shown, dropped)}."""
    results = {}
    for t in texts:
        m = re.match(r"\[movie\] .*?([A-Z0-9_]+\.PSS);?\d*: (\d+) pictures shown, (\d+) dropped", t)
        if m:
            results[m.group(1)] = (int(m.group(2)), int(m.group(3)))
    return results


def movie_problems(results, texts=()):
    """What is wrong with the logos' playback, [] when fine: every picture decoded (shown + dropped = 321), at most 1 %
    dropped (a hitch while the phone starts up), and no line saying the build cannot play movies."""
    problems = [t for t in texts if t.startswith("[movie]") and ("without a video decoder" in t or "takes nothing" in t)]
    if "STINGS.PSS" not in results:
        return problems + ["STINGS.PSS: no [movie] line (not played)"]
    shown, dropped = results["STINGS.PSS"]
    if shown + dropped != STINGS_PICTURES:
        problems.append("STINGS.PSS: %d pictures, not %d" % (shown + dropped, STINGS_PICTURES))
    if dropped * 100 > STINGS_PICTURES:
        problems.append("STINGS.PSS: %d dropped" % dropped)
    return problems


# ---- the phone launcher ---------------------------------------------------------------------------------------

LAUNCHER_PAGES = ("home", "disc", "saves", "settings", "help")  # the rail's order (launcher/phone/phone_screens.cpp)
_READY = re.compile(r"\[launcher\] ready: (\d+)x(\d+), scale ([\d.]+), cutout (-?\d+),(-?\d+),(-?\d+),(-?\d+)"
                    r"(?:, play ([\d.]+),([\d.]+),([\d.]+),([\d.]+))?")


def launcher_start_args(env=None):
    """`adb shell am start` for the phone launcher (the app's entry). env: {NAME: value} its Play passes on to the game
    (debug builds; LauncherActivity.gameIntent - VCS_ / PS2X_ names only)."""
    args = ["shell", "am", "start", "-W", "-n", PACKAGE + "/" + LAUNCHER_ACTIVITY]
    for name in sorted(env or {}):
        if not name.startswith(("VCS_", "PS2X_")):
            raise ValueError("%s: only VCS_ / PS2X_ variables go through the launcher" % name)
        args += ["--es", "env." + name, shlex.quote(str(env[name]))]
    return args


LAUNCHER_QUIT_FRAME = 300  # launcher-check's game quits by itself at this game frame (VCS_EXIT_AT_FRAME)


def parse_launcher_ready(text):
    """The launcher's "[launcher] ready" line -> {width, height, scale, cutout (l, t, r, b), play (x, y, w, h) or None};
    None when there is none. The last one counts (a new window logs it again)."""
    found = None
    for m in _READY.finditer(text):
        g = m.groups()
        found = {"width": int(g[0]), "height": int(g[1]), "scale": float(g[2]), "cutout": tuple(int(v) for v in g[3:7]),
                 "play": tuple(float(v) for v in g[7:11]) if g[7] else None}
    return found


def rail_point(ready, page):
    """Where to tap the rail's item for `page` (pixels): phone_screens.cpp's layout - the rail 84 units wide at the safe
    area's left, five items of at most 64 units, centred in its height."""
    s = ready["scale"]
    left, top, right, bottom = ready["cutout"]
    safe_h = ready["height"] - top - bottom
    item = min(64 * s, safe_h / 5.0)
    y0 = top + (safe_h - item * 5) / 2.0
    i = LAUNCHER_PAGES.index(page)
    return int(left + 42 * s), int(y0 + item * (i + 0.5))


def window_focused(dumpsys, activity):
    """`dumpsys window`: the window with the input focus is `activity`'s (a tap before it is lost, as on a slow
    phone after an install)."""
    return any("mCurrentFocus" in l and activity in l for l in dumpsys.splitlines())


def launcher_pages(text):
    """The pages the launcher showed, in order ("[launcher] page saves")."""
    return re.findall(r"\[launcher\] page (\w+)", text)


def cmd_launcher_check(args):
    """The phone launcher on a phone (docs/ANDROID.md "Phone launcher"): it starts and draws (a picture, not one
    colour), the rail opens a page and Back returns Home, Play starts the game while the launcher lets go of its window,
    the game's quit (at game frame LAUNCHER_QUIT_FRAME) brings the launcher back, Back on Home ends it, and opened again
    in the same process it draws again."""
    sdk = Sdk()
    serial = pick_serial(sdk, args.serial)
    problems = []

    def log():
        return adb(sdk, serial, "logcat", "-d", "-v", "brief", "VCS:V", "AndroidRuntime:E", "DEBUG:V", "*:S", check=False).stdout

    def wait_for(test, seconds):
        deadline = time.time() + seconds
        while time.time() < deadline:
            text = log()
            if test(text):
                return text
            time.sleep(0.5)
        return None

    def tap(x, y):
        adb(sdk, serial, "shell", "input", "tap", str(int(x)), str(int(y)), check=False)

    def key(name):
        adb(sdk, serial, "shell", "input", "keyevent", name, check=False)

    adb(sdk, serial, "shell", "am", "force-stop", PACKAGE)
    adb(sdk, serial, "logcat", "-c", check=False)
    adb(sdk, serial, *wake_args(), check=False)
    adb(sdk, serial, *launcher_start_args({"VCS_EXIT_AT_FRAME": LAUNCHER_QUIT_FRAME}))
    text = wait_for(lambda t: "[launcher] ready" in t or "FATAL" in t, 30) or log()
    ready = parse_launcher_ready(text)
    for line in text.splitlines():
        if "[launcher]" in line or "FATAL" in line:
            print("[android] log: " + line.strip())
    if not ready:
        problems.append("no \"[launcher] ready\" within 30 s")
    else:
        deadline = time.time() + 15
        while time.time() < deadline and not window_focused(
                adb(sdk, serial, "shell", "dumpsys", "window", check=False).stdout, LAUNCHER_ACTIVITY):
            time.sleep(0.5)
        time.sleep(1)
        try:
            width, height, rows = raw_screencap(adb(sdk, serial, "exec-out", "screencap", binary=True).stdout)
            if not picture_alive(width, height, rows, 4):
                problems.append("the launcher's screen is one colour")
        except ValueError as e:
            problems.append("screencap: %s" % e)
        # the rail, then Back
        tap(*rail_point(ready, "settings"))
        if not wait_for(lambda t: launcher_pages(t)[-1:] == ["settings"], 10):
            problems.append("a tap on the rail's Settings did not open it")
        key("KEYCODE_BACK")
        if not wait_for(lambda t: launcher_pages(t)[-1:] == ["home"], 10):
            problems.append("Back on Settings did not return Home")
        # Play: the game starts, the launcher lets go of its window
        if ready["play"] and not args.no_play:
            x, y, w, h = ready["play"]
            tap(x + w / 2, y + h / 2)
            if not wait_for(lambda t: "[launcher] play ->" in t, 15):
                problems.append("Play did not start the game")
            elif not wait_for(lambda t: "renderer released" in t, 15):
                problems.append("the launcher kept its window while the game played")
            time.sleep(3)
            if not adb(sdk, serial, "shell", "pidof", PACKAGE, check=False).stdout.strip():
                problems.append("no game process after Play")
            # the game quits by itself (VCS_EXIT_AT_FRAME, passed on by the launcher) as on the player's quit: its
            # task closes and the launcher is in front again, drawing (DECISIONS.md: finishAndRemoveTask)
            renderers = log().count("[launcher] renderer:")
            back = wait_for(lambda t: "[exit] game frame" in t and t.count("[launcher] renderer:") > renderers,
                            args.quit_seconds)
            if not back:
                problems.append("the launcher did not come back after the game quit (%d s)" % args.quit_seconds)
            else:
                deadline = time.time() + 10
                while time.time() < deadline and not window_focused(
                        adb(sdk, serial, "shell", "dumpsys", "window", check=False).stdout, LAUNCHER_ACTIVITY):
                    time.sleep(0.5)
                if not window_focused(adb(sdk, serial, "shell", "dumpsys", "window", check=False).stdout, LAUNCHER_ACTIVITY):
                    problems.append("after the game quit, the launcher's window does not have the focus")
        elif not ready["play"]:
            print("[android] no disc chosen on this phone: Play is not checked")
        key("KEYCODE_BACK")
        if not wait_for(lambda t: "[launcher] end" in t, 10):
            problems.append("Back on Home did not end the launcher")
        # opened again in the same (cached) process: it must draw again (it stayed blank)
        readies = log().count("[launcher] ready")
        adb(sdk, serial, *wake_args(), check=False)
        adb(sdk, serial, *launcher_start_args())
        if not wait_for(lambda t: t.count("[launcher] ready") > readies, 20):
            problems.append("opened again after Back, the launcher drew nothing")
    adb(sdk, serial, "shell", "am", "force-stop", PACKAGE)
    for p in problems:
        print("[android] launcher-check: " + p)
    ok = not problems
    print("[android] launcher-check %s" % ("ok" if ok else "FAILED"))
    tc.event(type="android_launcher_check", ok=ok, problems=problems)
    return 0 if ok else 1


def cmd_movie_check(args):
    """movie-check: the logos through the phone's decoder (libmpeg2), every picture."""
    sdk = Sdk()
    serial = pick_serial(sdk, args.serial)
    log_path = os.path.join(tc.ROOT, "build", "run", "android-movie-check.log")
    tc.stage("run", "Playing the logos on the phone")
    text, _ = run_game(sdk, serial, test_env({"VCS_SKIP_MOVIES": "0"}), 45, log_path)
    texts = [l.text for l in logcat_lines(text)]
    results = movie_results(texts)
    for name, (shown, dropped) in sorted(results.items()):
        print("[android] %s: %d shown, %d dropped" % (name, shown, dropped))
    problems = movie_problems(results, texts)
    for p in problems:
        print("[android] FAIL " + p)
    print("[android] movie check %s (%s)" % ("ok" if not problems else "FAILED", tc.show(log_path)))
    return 0 if not problems else 1


def cmd_rig_check(args):
    """rig-check: the normal rig with VCS_TARGET=android - start, the control channel (ping, perf, gameinfo), a new
    game from an empty card, the game's own quit (the process must stay gone: no restart by Android), a second
    start."""
    import gamectl
    import rig
    sdk = Sdk()
    serial = pick_serial(sdk, args.serial)
    os.environ["VCS_TARGET"] = "android:" + serial
    problems = []

    def pid():
        return adb(sdk, serial, "shell", "pidof", PACKAGE, check=False).stdout.strip()

    t0 = time.time()
    game = rig.Game.start(name="android-rig-check", env={"VCS_RHI": "null"})
    print("[android] the control channel answers after %.1f s" % (time.time() - t0))
    for command in ("ping", "perf", "gameinfo"):
        reply = gamectl.send(command, port=game.port)
        print("[android] %s: %s" % (command, reply[:160]))
        if not reply.startswith("ok"):
            problems.append("%s: %s" % (command, reply[:80]))
    game.new_game(timeout=300)
    info = gamectl.send("gameinfo", port=game.port)
    print("[android] in game: %s" % info[:200])
    if "no player ped" in info:
        problems.append("no player after new_game")
    game.quit()
    time.sleep(10)
    if pid():
        problems.append("the process is still there 10 s after the game's own quit")
    again = rig.Game.start(name="android-rig-check-2", env={"VCS_RHI": "null"})
    if gamectl.send("ping", port=again.port) != "ok":
        problems.append("the second start does not answer")
    again.quit()
    time.sleep(3)
    if pid():
        problems.append("the process is still there after the second quit")
    for p in problems:
        print("[android] " + p)
    print("[android] rig check %s" % ("ok" if not problems else "FAILED"))
    return 0 if not problems else 1


def touch_layout(lines):
    """The touch pad's layout as the game logged it last (vcs_touch.cpp `[touch] layout WxH stick R: label x,y,r ...`):
    {"size": (w, h), "stick": R, label: (x, y, r)}, or None."""
    found = None
    for l in lines:
        m = re.match(r"\[touch\] layout (\d+)x(\d+) stick ([\d.]+): (.*)", l.text)
        if m:
            found = {"size": (int(m.group(1)), int(m.group(2))), "stick": float(m.group(3))}
            for label, x, y, r in re.findall(r"(\S+) (-?[\d.]+),(-?[\d.]+),([\d.]+)", m.group(4)):
                found[label] = (float(x), float(y), float(r))
    return found


def controller_shown(lines):
    """The touch controller's state by the last `[touch] controller shown|hidden ...` line: True / False, None if none."""
    state = None
    for l in lines:
        if l.text.startswith("[touch] controller "):
            state = l.text.startswith("[touch] controller shown")
    return state


def camera_heading(info):
    """The camera's heading in a `gameinfo` reply (its [CAMERA] part, not the player's), or None."""
    m = re.search(r"\[CAMERA[^\]]*\][^\[]*?heading\s+(-?[\d.]+)", info)
    return float(m.group(1)) if m else None


def gameinfo_paused(info):
    return "PAUSED (menu)" in info


def controls_off(info):
    """A script holds the player (game_info.cpp: the pad's disabled-controls flag)."""
    return "player controls off" in info


def player_in_control(info):
    """The player plays: an ok reply (a failed one says nothing), the camera behind him, no script holding him."""
    return info.startswith("ok") and "follow ped" in info and not controls_off(info) and not gameinfo_paused(info)


def cmd_touch_check(args):
    """touch-check: real touches through Android (`adb shell input`) on a new game in play - the move stick
    walks the player, the camera stick turns the camera, START pauses, Back resumes, the MENU icon opens the settings
    menu and Back closes it. The positions come from the layout the game logs."""
    import gamectl
    import rig
    sdk = Sdk()
    serial = pick_serial(sdk, args.serial)
    os.environ["VCS_TARGET"] = "android:" + serial
    problems = []

    def info():
        return gamectl.send("gameinfo", port=game.port)

    def log_lines():
        with open(game.log_path, encoding="utf-8", errors="replace") as f:
            return logcat_lines(f.read())

    def tap(x, y):
        adb(sdk, serial, "shell", "input", "tap", str(int(x)), str(int(y)))

    def swipe(x0, y0, x1, y1, ms):
        adb(sdk, serial, "shell", "input", "swipe", str(int(x0)), str(int(y0)), str(int(x1)), str(int(y1)), str(ms))

    # a new game from an empty card (as rig-check): no card copy needed, the player on foot at Fort Baxter
    # Auto, the player's default: shown on a phone without a gamepad, hidden by a gamepad press, back with a touch
    game = rig.Game.start(name="android-touch-check", env={"VCS_RHI": args.rhi, "VCS_TOUCH": "1", "VCS_TOUCH_LOG": "1"})
    try:
        game.new_game(timeout=300)
        layout = touch_layout(log_lines())
        if not layout:
            raise RuntimeError("no [touch] layout line in the log")
        w, h = layout["size"]
        stick = layout["stick"]
        print("[android] layout %dx%d, stick radius %.0f" % (w, h, stick))
        def wait_shown(want, seconds=4.0):
            """The controller's state from the log, polled (logcat lags the game by a moment)."""
            end = time.time() + seconds
            while True:
                state = controller_shown(log_lines())
                if state is want or time.time() > end:
                    return state
                time.sleep(0.3)

        if controller_shown(log_lines()) is False:
            # a handheld with its own gamepad starts with the controller hidden: a touch shows it (and only that)
            tap(w * 0.5, h * 0.5)
            shown = wait_shown(True)
            print("[android] the controller started hidden (a gamepad connected); a tap showed it: %s" % shown)
            if shown is not True:
                problems.append("the controller started hidden and a tap did not show it")

        def dist(a, b):
            return ((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** 0.5

        # the new game's intro (its cutscene runs ~200 s) moves the player by script: wait until the controls
        # are the player's and he stands
        t0, p1 = time.time(), game.player()[1]
        while time.time() - t0 < 300:
            time.sleep(3.0)
            p0, p1 = p1, game.player()[1]
            if player_in_control(info()) and dist(p0, p1) < 0.3:
                break
        else:
            raise RuntimeError("the player had no control within 300 s of the new game")
        print("[android] the player has control after %.0f s" % (time.time() - t0))
        # 3.5 s untouched: how far the player goes by itself (nothing, when the game is settled)
        p0 = game.player()[1]
        time.sleep(3.5)
        p1 = game.player()[1]
        still = dist(p0, p1)
        # the move stick: a finger lands left of the middle, drags a stick radius and more up (forward), held 3 s
        x, y = w * 0.15, h * 0.65
        swipe(x, y, x, y - stick * 1.5, 3000)
        time.sleep(0.5)
        p2 = game.player()[1]
        moved = dist(p1, p2)
        print("[android] move stick: the player moved %.1f m (untouched before: %.1f m)" % (moved, still))
        if still > 0.5:
            problems.append("the player moved %.1f m untouched: not settled, the move test means nothing" % still)
        if moved < 1.5:
            problems.append("the move stick moved the player %.1f m" % moved)

        # the camera stick: a finger on the right's empty part, dragged a radius right, held 2 s
        h0 = camera_heading(info())
        x, y = w * 0.62, h * 0.5
        swipe(x, y, x + stick, y, 2000)
        time.sleep(0.5)
        h1 = camera_heading(info())
        turn = None if h0 is None or h1 is None else abs((h1 - h0 + 180.0) % 360.0 - 180.0)
        print("[android] camera stick: the camera turned %s degrees" % ("?" if turn is None else "%.1f" % turn))
        if turn is None or turn < 10.0:
            problems.append("the camera stick turned the camera %s degrees" % turn)

        # START pauses, Back resumes
        sx, sy, _ = layout["START"]
        tap(sx, sy)
        time.sleep(2.0)
        paused = gameinfo_paused(info())
        adb(sdk, serial, "shell", "input", "keyevent", "KEYCODE_BACK")
        time.sleep(2.0)
        resumed = not gameinfo_paused(info())
        print("[android] START: paused %s; Back: resumed %s" % (paused, resumed))
        if not paused:
            problems.append("START did not pause the game")
        if not resumed:
            problems.append("Back did not resume the game")

        # the MENU icon opens the settings menu, Back closes it
        mx, my, _ = layout["MENU"]
        tap(mx, my)
        time.sleep(1.5)
        adb(sdk, serial, "shell", "input", "keyevent", "KEYCODE_BACK")
        time.sleep(1.5)
        texts = [l.text for l in log_lines()]
        opened = "[ui] settings menu open" in texts
        closed = opened and "[ui] settings menu closed" in texts[texts.index("[ui] settings menu open"):]
        print("[android] MENU: opened %s; Back: closed %s" % (opened, closed))
        if not opened:
            problems.append("the MENU icon did not open the settings menu")
        if not closed:
            problems.append("Back did not close the settings menu")

        # the TRAINER icon opens the trainer, the X in its header closes it (by touch: a phone has no F5)
        before = len(log_lines())
        tx, ty, _ = layout["TRAINER"]
        tap(tx, ty)
        panel = None
        end = time.time() + 4.0
        while panel is None and time.time() < end:
            for l in log_lines()[before:]:
                m = re.match(r"\[ui\] trainer panel (-?[\d.]+),(-?[\d.]+) width ([\d.]+) header ([\d.]+)", l.text)
                if m:
                    panel = [float(v) for v in m.groups()]
            time.sleep(0.3)
        trainer_open = panel is not None
        trainer_closed = False
        if panel:
            px, py, pw, ph = panel
            tap(px + pw - ph * 0.5, py + ph * 0.5)  # the header's X
            end = time.time() + 4.0
            while not trainer_closed and time.time() < end:
                trainer_closed = "[ui] trainer closed" in [l.text for l in log_lines()[before:]]
                time.sleep(0.3)
        print("[android] TRAINER: opened %s; its X: closed %s" % (trainer_open, trainer_closed))
        if not trainer_open:
            problems.append("the TRAINER icon did not open the trainer")
        if not trainer_closed:
            problems.append("the trainer's X did not close it")

        # a gamepad press hides the controller (MENU / TRAINER stay), the next touch brings it back:
        # the control channel's gamepad goes the same way through readPad as a real one
        game.cmd("gamepad on")
        game.cmd("gamepad a 1")
        time.sleep(0.5)
        game.cmd("gamepad a 0")
        game.cmd("gamepad off")
        hidden = wait_shown(False) is False
        tap(w * 0.5, h * 0.5)
        back = wait_shown(True) is True
        print("[android] a gamepad press: controller hidden %s; a touch: shown again %s" % (hidden, back))
        if not hidden:
            problems.append("a gamepad press did not hide the touch controller")
        if not back:
            problems.append("a touch after the gamepad did not show the touch controller again")
        if not game.alive():
            problems.append("the game ended")
    finally:
        game.quit()
    for p in problems:
        print("[android] " + p)
    print("[android] touch check %s (log %s)" % ("ok" if not problems else "FAILED", tc.show(game.log_path)))
    return 0 if not problems else 1


def gpu_debug_settings(on):
    """`adb shell` commands that make Android (10+) load the validation layer into the debuggable app from its own
    folder, or stop it."""
    values = {"enable_gpu_debug_layers": "1", "gpu_debug_app": PACKAGE, "gpu_debug_layers": VALIDATION_LAYER}
    if on:
        return [["settings", "put", "global", k, v] for k, v in values.items()]
    return [["settings", "delete", "global", k] for k in values]


def gpu_debug_restore(previous):
    """`adb shell` commands that put the GPU debug settings back as `settings get` read them before ("null": unset)."""
    return [["settings", "delete", "global", k] if v in ("null", "") else ["settings", "put", "global", k, v]
            for k, v in previous.items()]


def validation_report(lines):
    """The validation layer's messages in a log (rhi_vulkan's `[rhi] vulkan error|warning: ...`): (the layer was on,
    {VUID or message: count} of errors, the same of warnings)."""
    on, errors, warnings = False, {}, {}
    for l in lines:
        if l.text.startswith("[rhi] Vulkan validation layer on"):
            on = True
        m = re.match(r"\[rhi\] vulkan (error|warning): (.*)", l.text)
        if not m:
            continue
        text = m.group(2)
        first = re.match(r"\[ (\S+) \] (.*)", text)  # the message id rhi_vulkan puts first ("-": none)
        if first and first.group(1) != "-":
            key = first.group(1)
        else:
            text = first.group(2) if first else text
            ident = re.search(r"\[ (\S+) \]", text)  # an older layer's VUID inside the text
            key = ident.group(1) if ident else text[:100]
        found = errors if m.group(1) == "error" else warnings
        found[key] = found.get(key, 0) + 1
    return on, errors, warnings


def validation_lib():
    """The pinned layer for arm64, downloaded and checked once (build/build-tools/vulkan-validation-<version>)."""
    folder = os.path.join(tc.TOOLS_DIR, "vulkan-validation-" + VALIDATION["version"])
    lib = os.path.join(folder, VALIDATION["lib"])
    if os.path.isfile(lib):
        return lib
    os.makedirs(folder, exist_ok=True)
    archive = os.path.join(folder, VALIDATION["url"].rsplit("/", 1)[1])
    if not os.path.isfile(archive):
        print("[android] downloading the Vulkan validation layer %s" % VALIDATION["version"])
        import urllib.request
        with urllib.request.urlopen(VALIDATION["url"], timeout=120) as r, open(archive + ".part", "wb") as f:
            shutil.copyfileobj(r, f)
        os.replace(archive + ".part", archive)
    with open(archive, "rb") as f:
        digest = hashlib.sha256(f.read()).hexdigest()
    if digest != VALIDATION["sha256"]:
        os.remove(archive)
        tc.fail("the validation layer's download is not the pinned one (sha256 %s)" % digest, "bad_download")
    with zipfile.ZipFile(archive) as z:
        name = next(n for n in z.namelist() if n.endswith("/%s/%s" % (ABI, VALIDATION["lib"])))
        with z.open(name) as src, open(lib + ".part", "wb") as dst:
            shutil.copyfileobj(src, dst)
    os.replace(lib + ".part", lib)
    return lib


def cmd_validate(args):
    """validate: Vulkan with Khronos' validation layer for `seconds` - no error. The layer goes into the app's own
    folder (the debug build only can load it) and is switched on through Android's GPU debug settings for this run."""
    sdk = Sdk()
    serial = pick_serial(sdk, args.serial)
    lib = validation_lib()
    tmp = "/data/local/tmp/" + VALIDATION["lib"]
    adb(sdk, serial, "push", lib, tmp)
    run_as(sdk, serial, "cp %s ." % tmp)  # the app's data folder, where Android looks for debug layers
    adb(sdk, serial, "shell", "rm", "-f", tmp, check=False)
    log_path = os.path.join(tc.ROOT, "build", "run", "android-validate.log")
    previous = {c[3]: adb(sdk, serial, "shell", "settings", "get", "global", c[3]).stdout.strip()
                for c in gpu_debug_settings(False)}
    try:
        for command in gpu_debug_settings(True):
            adb(sdk, serial, "shell", *command)
        text, running = run_game(sdk, serial, test_env({"VCS_RHI": "vulkan", "PS2X_RHI_DEBUG": "1"}), args.seconds,
                                 log_path)
    finally:
        # for this run only: the phone's own settings back, the layer out of the app's folder
        for command in gpu_debug_restore(previous):
            adb(sdk, serial, "shell", *command, check=False)
        run_as(sdk, serial, "rm -f ./" + VALIDATION["lib"], check=False)
    on, errors, warnings = validation_report(logcat_lines(text))
    for key, count in sorted(errors.items(), key=lambda kv: -kv[1]):
        print("[android] error x%d: %s" % (count, key))
    for key, count in sorted(warnings.items(), key=lambda kv: -kv[1])[:10]:
        print("[android] warning x%d: %s" % (count, key))
    problems = ([] if on else ["the validation layer did not load"]) + ([] if running else ["the game ended early"])
    problems += ["%d validation error(s)" % sum(errors.values())] if errors else []
    for p in problems:
        print("[android] " + p)
    print("[android] validate %s (%d s; log %s)" % ("ok" if not problems else "FAILED", args.seconds, tc.show(log_path)))
    return 0 if not problems else 1


def cmd_crash_test(args):
    """VCS_CRASH_TEST=1 on the phone: the crash report must reach logcat and name libmain.so; debuggerd's tombstone
    comes after it (the handler chains to it)."""
    sdk = Sdk()
    serial = pick_serial(sdk, args.serial)
    kind = "abort" if args.abort else "fault"
    log_path = os.path.join(tc.ROOT, "build", "run", "android-crash-test-%s.log" % kind)
    text, _ = run_game(sdk, serial, test_env({"VCS_CRASH_TEST": "abort" if args.abort else "1"}), 20, log_path)
    lines = [l.text for l in logcat_lines(text)]
    crash = [l for l in lines if l.startswith("[crash]")]
    for l in crash[:12]:
        print("[android] " + l)
    first = r"\[crash\] abort\(\)" if args.abort else r"\[crash\] SIGSEGV at 0x[0-9a-f]+ bad address 0x0"
    ok = bool(crash) and re.match(first, crash[0]) is not None and any("libmain.so" in l for l in crash[1:])
    # the chain to debuggerd is the feature: bionic's own "Fatal signal" line (written by its handler, which ours puts
    # back) must follow our report - 11 for the fault, 6 for abort()
    chained = any("Fatal signal %d" % (6 if args.abort else 11) in l for l in text.splitlines())
    tombstone = any("Tombstone written" in l or "*** *** ***" in l or "backtrace:" in l for l in text.splitlines())
    print("[android] handed on to Android's handler: %s; tombstone lines: %s" % ("yes" if chained else "NO",
                                                                                "yes" if tombstone else "not in the log"))
    ok = ok and chained
    print("[android] crash test %s" % ("ok" if ok else "FAILED"))
    return 0 if ok else 1


def cmd_hello(args):
    """hello, the smoke test: android/hello (SDL_main logs a line, answers on the control port) through the whole APK
    pipeline, onto the phone."""
    tree = os.path.join(build_dir(), "hello")
    sdk = configure_and_build(os.path.join(ANDROID_DIR, "hello"), tree, "main", "none", "hello")
    apk = package_apk(sdk, tree, {"libmain.so": os.path.join(tree, "libmain.so")}, sdl_source_dir(tree),
                      label="VCS hello")
    print("[android] " + tc.show(apk))
    serial = pick_serial(sdk, args.serial)
    install(sdk, serial, apk)
    # singleInstance: a start on a running activity goes to onNewIntent and its extras are lost - stop it first
    adb(sdk, serial, "shell", "am", "force-stop", PACKAGE)
    adb(sdk, serial, "logcat", "-c", check=False)  # some phones refuse to clear a buffer: not worth stopping for
    adb(sdk, serial, *wake_args(), check=False)  # am start -W hangs with the screen off
    adb(sdk, serial, *start_args({"VCS_HELLO": 1}))
    answer = ask_control_port(sdk, serial, b"", timeout=30)
    time.sleep(1)
    log = adb(sdk, serial, "logcat", "-d", "-s", "VCS:V", "AndroidRuntime:E", "DEBUG:V").stdout
    lines = [l for l in log.splitlines() if "[hello]" in l or "FATAL" in l]
    for l in lines:
        print("[android] log: " + l.strip())
    ok = answer.startswith("vcs-hello") and any("VCS_HELLO=1" in l for l in lines)
    print("[android] control port answered: %r" % answer.strip())
    print("[android] hello %s" % ("ok" if ok else "FAILED"))
    tc.event(type="android_hello", ok=ok, answer=answer.strip())
    return 0 if ok else 1
