#!/usr/bin/env python3
"""The parity record: the deterministic part of a verify run's log (docs/ANDROID.md "Reference on Windows"), equal on
every platform.

A run with VCS_SELFTEST=1 PS2X_VU0_VERIFY=1 PS2X_HLE_VERIFY=1 prints totals that follow the frame rate (how many
packets in 150 s) and results that do not: failures, differences and the fast path's off packets - the same set in
four Windows runs with D3D11 and the null renderer. The record holds only the latter; two records must be equal.

A run that stops at a frame count (VCS_EXIT_AT_FRAME=2000, docs/ANDROID.md "Speed and memory") prints every module's
totals at that frame and quits: the same frames on every device, however slow, instead of guessing a length.

    python tools/parity.py extract LOG [--out RECORD.json]     a log (the PC's, or the phone's logcat) -> its record
    python tools/parity.py compare A B [--same-build] [--frames N]   records or logs; exit 0 when equal (--frames N:
                                                               both stopped at frame N, VCS_EXIT_AT_FRAME; --same-build:
                                                               the rounding exact too, as run to run)
"""
import json
import os
import re
import sys

# logcat before the line: -v threadtime "11-15 10:22:14.055  8333  8398 I VCS     : ", -v brief "I/VCS     ( 2948): "
_LOGCAT = re.compile(r"^(\d\d-\d\d \d\d:\d\d:\d\d\.\d+\s+\d+\s+\d+ [VDIWEF] [^:]*: |[VDIWEF]/[^(]*\(\s*\d+\): )")

_SELFTEST = re.compile(r"^\[selftest\] (\d+) failure\(s\)")
_EXIT = re.compile(r"^\[exit\] game frame (\d+) \(VCS_EXIT_AT_FRAME\)")
_VU0 = re.compile(r"^\[vu0verify\] (.+): \d+ runs, (\d+) differed")
_SETUP = re.compile(r"^\[hle-verify\] setup programs: \d+ exact, (\d+) memory off, (\d+) kicks off")
_REDRAW = re.compile(r"^\[hle-verify\] 0x02c0 re-draws: \d+ exact, (\d+) memory off, (\d+) kicks off")
_WORLD = re.compile(
    r"^\[hle-verify\] world packets \d+: culled \d+ \(\d+ ok / (\d+) drew\), clipper \d+, fast \d+ "
    r"\(\d+ exact, (\d+) within 1, (\d+) off; verts \d+ exact / (\d+) off; off qwords ([^)]*)\); "
    r"C\+\+ clipper \d+ exact / (\d+) off / (\d+) not reproduced \(GIF packets \d+ ok / (\d+) off\); "
    r"env pass (\d+) exact / (\d+) off \((\d+) through the clipper\)")


def _lines(text):
    for line in text.splitlines():
        yield _LOGCAT.sub("", line).rstrip()


def extract(text):
    """A log's record: {field: value} for each kind of result line it has (the last one of each kind)."""
    r = {}
    vu0 = {}
    for line in _lines(text):
        m = _SELFTEST.match(line)
        if m:
            r["selftest_failures"] = int(m.group(1))
            continue
        m = _EXIT.match(line)
        if m:
            r["exit_frame"] = int(m.group(1))
            continue
        m = _VU0.match(line)
        if m:
            vu0[m.group(1)] = int(m.group(2))
            continue
        m = _SETUP.match(line)
        if m:
            r["hle_setup"] = {"memory_off": int(m.group(1)), "kicks_off": int(m.group(2))}
            continue
        m = _REDRAW.match(line)
        if m:
            r["hle_redraws"] = {"memory_off": int(m.group(1)), "kicks_off": int(m.group(2))}
            continue
        m = _WORLD.match(line)
        if m:
            g = m.groups()
            r["hle_world"] = {
                "culled_drew": int(g[0]), "fast_within_1": int(g[1]), "fast_off": int(g[2]), "verts_off": int(g[3]),
                "off_qwords": {k: int(v) for k, v in re.findall(r"(\w+) (\d+)", g[4])},
                "clipper_off": int(g[5]), "clipper_not_reproduced": int(g[6]), "gif_off": int(g[7]),
                "env_exact": int(g[8]), "env_off": int(g[9]), "env_clipped": int(g[10])}
    if vu0:
        r["vu0_differed"] = vu0
    return r


# The fast path's rounding against the VU1 (vcs_hle_world.cpp): which packets land within 1 or off follows the compiler
# and the CPU's reciprocal (x86 rcpps vs NEON vrecpe, through ST = S / Q) - LINUX.md: clang-cl 8 / 13 and llvm-mingw
# 11 / 14 on one PC; MACOS.md: 11 / 14; a phone 13 / 12 and 9 / 12. Often equal run to run, not always (compare's
# note), so bounded, never exact. A real break (a wrong path) shows thousands. Everything else is exact.
# Bounds about twice the largest seen (13 within 1, 14 off, 104 vertices / 97 ST): growth beyond that is a change to
# look at, not rounding.
BOUNDED = {"hle_world.fast_within_1": 32, "hle_world.fast_off": 32, "hle_world.verts_off": 256,
           "hle_world.off_qwords.ST": 256, "hle_world.off_qwords.RGBA": 256, "hle_world.off_qwords.XYZF": 256}
# Counts of what was drawn, not results: the env pass's packets are frames x packets in one scene, so they follow the
# frame rate there: a device below the 30 fps cap draws fewer frames of a scene (docs/ANDROID.md "Speed and memory").
# Loading runs by the wall clock, so no frame count or time step makes them equal on a slower device. A note when they
# differ within COUNT_SPREAD (both non-zero), a difference beyond it (a pass no longer taken); env_off is the result and
# stays exact.
COUNTS = {"hle_world.env_exact", "hle_world.env_clipped"}
COUNT_SPREAD = 0.10


def _close(x, y):
    return x > 0 and y > 0 and abs(x - y) <= COUNT_SPREAD * max(x, y)
# every kind a verify run prints: missing from both records is a difference too (a pattern broken on both sides)
REQUIRED = ("selftest_failures", "vu0_differed", "hle_setup", "hle_redraws", "hle_world")


def _walk(a, b, prefix=""):
    for key in sorted(set(a) | set(b)):
        name = prefix + key
        if key not in a or key not in b:
            yield name, a.get(key), b.get(key), "missing in %s" % ("the first" if key not in a else "the second")
        elif isinstance(a[key], dict) and isinstance(b[key], dict):
            for item in _walk(a[key], b[key], name + "."):
                yield item
        elif a[key] != b[key]:
            yield name, a[key], b[key], None


def compare(a, b, same_build=False, frames=None):
    """Differences between two records as "field: a != b" lines ([] when equal). BOUNDED fields differ only beyond
    their bound - unless same_build, which compares them exactly too. That is for looking into a change, not a gate:
    they are often equal run to run but not always (a phone: 13 / 12 / 104 in three runs in a row, then
    9 / 12 / 87 after a rebuild that touched no drawing code and many other runs - thread timing, a guess)."""
    out = ["%s: missing in both" % k for k in REQUIRED if k not in a and k not in b]
    if frames is not None:  # runs that stop at a frame count: both must have reached it (a hang leaves no [exit] line)
        got = [r.get("exit_frame") for r in (a, b)]
        if got[0] is None and got[1] is None:
            out.append("exit_frame: not %d in either (stopped early?)" % frames)
        for which, value in zip(("first", "second"), got):
            if value is not None and value != frames:
                out.append("exit_frame: the %s stopped at %d, not %d" % (which, value, frames))
    for name, x, y, missing in _walk(a, b):
        if missing:
            out.append("%s: %s" % (name, missing))
        elif name in BOUNDED and not same_build:
            if max(x, y) > BOUNDED[name]:
                out.append("%s: %s != %s (beyond the bound of %d)" % (name, x, y, BOUNDED[name]))
        elif name in COUNTS and not same_build:
            if not _close(x, y):
                out.append("%s: %s != %s (beyond %d %%)" % (name, x, y, round(COUNT_SPREAD * 100)))
        else:
            out.append("%s: %s != %s" % (name, x, y))
    return out


def notes(a, b):
    """The BOUNDED fields that differ within their bound and the COUNTS that differ (worth a line, not a failure)."""
    out = []
    for name, x, y, missing in _walk(a, b):
        if missing:
            continue
        if name in BOUNDED and max(x, y) <= BOUNDED[name]:
            out.append("%s: %s -> %s (rounding, bounded)" % (name, x, y))
        elif name in COUNTS and _close(x, y):
            out.append("%s: %s -> %s (a count of what was drawn: follows the frame rate)" % (name, x, y))
    return out


def load(path):
    """A record (.json) or a log."""
    with open(path, encoding="utf-8", errors="replace") as f:
        text = f.read()
    if path.lower().endswith(".json"):
        return json.loads(text)
    return extract(text)


def main(argv):
    if len(argv) >= 3 and argv[1] == "extract":
        record = load(argv[2])
        text = json.dumps(record, indent=2, sort_keys=True)
        if "--out" in argv:
            out = argv[argv.index("--out") + 1]
            os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
            with open(out, "w", encoding="utf-8") as f:
                f.write(text + "\n")
        print(text)
        return 0 if record else 1
    if len(argv) >= 4 and argv[1] == "compare":
        rest = list(argv[2:])
        same = "--same-build" in rest
        rest = [x for x in rest if x != "--same-build"]
        frames = None
        if "--frames" in rest:
            i = rest.index("--frames")
            if i + 1 >= len(rest) or not rest[i + 1].isdigit():
                print(__doc__)
                return 2
            frames = int(rest[i + 1])
            del rest[i:i + 2]
        if len(rest) != 2:
            print(__doc__)
            return 2
        a, b = load(rest[0]), load(rest[1])
        diffs = compare(a, b, same_build=same, frames=frames)
        for d in diffs:
            print("[parity] " + d)
        for n in notes(a, b):
            print("[parity] note: " + n)
        print("[parity] %s" % ("equal" if not diffs else "%d difference(s)" % len(diffs)))
        return 1 if diffs or not a else 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
