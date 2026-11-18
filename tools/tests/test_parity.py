"""tools/parity.py: the deterministic part of a run's log - what must be equal on every platform (docs/ANDROID.md
"Reference on Windows": the same in four Windows runs, with D3D11 and the null renderer, whatever the totals).

    python -m unittest discover tools/tests
"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import parity  # noqa: E402

# lines as the Windows reference logs have them (build/run/m02-ref-*.log), totals made up
LOG_A = """\
[selftest] 0 failure(s)
[vu0verify] VCS VU0 sphere vs triangle (0x3A0): 20000 runs, 0 differed
[hle-verify] setup programs: 100 exact, 0 memory off, 0 kicks off
[vu0verify] VCS VU0 sphere vs triangle (0x3A0): 40000 runs, 0 differed
[hle-verify] world packets 1512233: culled 86182 (86182 ok / 0 drew), clipper 105312, fast 1297241 (1297224 exact, 8 within 1, 9 off; verts 59937399 exact / 83 off; off qwords ST 79 RGBA 0 XYZF 8); C++ clipper 104318 exact / 0 off / 0 not reproduced (GIF packets 2166201 ok / 0 off); env pass 23857 exact / 0 off (359 through the clipper)
[hle-verify] setup programs: 387648 exact, 0 memory off, 0 kicks off
[hle-verify] 0x02c0 re-draws: 103617 exact, 0 memory off, 0 kicks off (shine: 0 clipped, 0 culled)
"""

LOG_B = LOG_A.replace("1512233", "2224501").replace("1297224 exact", "1773273 exact").replace("387648", "488439") \
    .replace("40000 runs", "60000 runs")


class Extract(unittest.TestCase):
    def test_fields(self):
        r = parity.extract(LOG_A)
        self.assertEqual(r["selftest_failures"], 0)
        self.assertEqual(r["vu0_differed"], {"VCS VU0 sphere vs triangle (0x3A0)": 0})
        self.assertEqual(r["hle_setup"], {"memory_off": 0, "kicks_off": 0})
        self.assertEqual(r["hle_redraws"], {"memory_off": 0, "kicks_off": 0})
        self.assertEqual(r["hle_world"], {
            "culled_drew": 0, "fast_within_1": 8, "fast_off": 9, "verts_off": 83,
            "off_qwords": {"ST": 79, "RGBA": 0, "XYZF": 8},
            "clipper_off": 0, "clipper_not_reproduced": 0, "gif_off": 0,
            "env_exact": 23857, "env_off": 0, "env_clipped": 359})

    def test_totals_are_not_in_the_record(self):
        self.assertEqual(parity.extract(LOG_A), parity.extract(LOG_B))

    def test_last_line_wins(self):
        log = LOG_A + "[selftest] 2 failure(s)\n"
        self.assertEqual(parity.extract(log)["selftest_failures"], 2)

    def test_logcat_prefix(self):
        # the phone's lines come through logcat: "11-15 10:22:14.055  8333  8398 I VCS     : [selftest] ..."
        cat = "\n".join("11-15 10:22:14.055  8333  8398 I VCS     : " + l for l in LOG_A.splitlines())
        self.assertEqual(parity.extract(cat), parity.extract(LOG_A))

    def test_logcat_brief_prefix(self):
        # tools/android.py run writes logcat -v brief: "I/VCS     ( 2948): [selftest] ..."
        cat = "\n".join("I/VCS     ( 2948): " + l for l in LOG_A.splitlines())
        self.assertEqual(parity.extract(cat), parity.extract(LOG_A))

    def test_missing_fields(self):
        self.assertEqual(parity.extract("nothing here\n"), {})


class Compare(unittest.TestCase):
    def test_equal(self):
        self.assertEqual(parity.compare(parity.extract(LOG_A), parity.extract(LOG_B)), [])

    def test_differences_are_named(self):
        other = parity.extract(LOG_A.replace("23857 exact / 0 off", "23857 exact / 1 off").replace("[selftest] 0", "[selftest] 1"))
        diffs = parity.compare(parity.extract(LOG_A), other)
        self.assertIn("hle_world.env_off: 0 != 1", diffs)
        self.assertIn("selftest_failures: 0 != 1", diffs)

    def test_fast_path_rounding_is_bounded_not_exact(self):
        # the fast path's off packets follow the compiler (LINUX.md: clang-cl 8 / 13, llvm-mingw 11 / 14 on one PC;
        # MACOS.md 11 / 14; a phone 13 / 12): a note within the bound, a difference beyond it
        phone = parity.extract(LOG_A.replace("8 within 1, 9 off; verts 59937399 exact / 83 off; off qwords ST 79 RGBA 0 XYZF 8",
                                             "13 within 1, 12 off; verts 59937399 exact / 104 off; off qwords ST 97 RGBA 0 XYZF 13"))
        self.assertEqual(parity.compare(parity.extract(LOG_A), phone), [])
        notes = parity.notes(parity.extract(LOG_A), phone)
        self.assertIn("hle_world.fast_off: 9 -> 12 (rounding, bounded)", notes)
        broken = parity.extract(LOG_A.replace("9 off;", "40 off;"))
        self.assertIn("hle_world.fast_off: 9 != 40 (beyond the bound of 32)", parity.compare(parity.extract(LOG_A), broken))

    def test_same_build_is_exact(self):
        # --same-build compares the rounding exactly too: for looking into a change, not a gate (not always stable)
        phone = parity.extract(LOG_A.replace("9 off;", "12 off;"))
        self.assertEqual(parity.compare(parity.extract(LOG_A), phone), [])
        self.assertEqual(parity.compare(parity.extract(LOG_A), phone, same_build=True), ["hle_world.fast_off: 9 != 12"])

    def test_every_kind_is_required(self):
        # a format change that breaks one pattern on both sides must not compare equal
        only_selftest = parity.extract("[selftest] 0 failure(s)\n")
        diffs = parity.compare(only_selftest, only_selftest)
        for kind in ("hle_world", "hle_setup", "hle_redraws", "vu0_differed"):
            self.assertIn("%s: missing in both" % kind, diffs)

    def test_env_counts_follow_the_frame_rate(self):
        # the env pass's packet counts are what was drawn: frames x packets in one scene. A phone on the compat renderer (below
        # 30 fps with the verifies on) stopped at frame 2000 with 23810 / 362 against the PC's 23857 / 359
        # (docs/ANDROID.md "Speed and memory") - a note, not a difference; env_off stays exact
        compat_phone = parity.extract(LOG_A.replace("env pass 23857 exact / 0 off (359 through", "env pass 23810 exact / 0 off (362 through"))
        self.assertEqual(parity.compare(parity.extract(LOG_A), compat_phone), [])
        notes = parity.notes(parity.extract(LOG_A), compat_phone)
        self.assertIn("hle_world.env_exact: 23857 -> 23810 (a count of what was drawn: follows the frame rate)", notes)
        self.assertIn("hle_world.env_clipped: 359 -> 362 (a count of what was drawn: follows the frame rate)", notes)
        self.assertEqual(parity.compare(parity.extract(LOG_A), compat_phone, same_build=True),
                         ["hle_world.env_clipped: 359 != 362", "hle_world.env_exact: 23857 != 23810"])
        off = parity.extract(LOG_A.replace("23857 exact / 0 off", "23810 exact / 1 off"))
        self.assertEqual(parity.compare(parity.extract(LOG_A), off), ["hle_world.env_off: 0 != 1"])

    def test_env_counts_are_bounded(self):
        # a note within 10 % (both non-zero); beyond it, or a pass no longer taken, a difference
        gone = parity.extract(LOG_A.replace("env pass 23857 exact / 0 off (359 through", "env pass 0 exact / 0 off (0 through"))
        diffs = parity.compare(parity.extract(LOG_A), gone)
        self.assertIn("hle_world.env_exact: 23857 != 0 (beyond 10 %)", diffs)
        self.assertIn("hle_world.env_clipped: 359 != 0 (beyond 10 %)", diffs)
        far = parity.extract(LOG_A.replace("env pass 23857 exact", "env pass 20000 exact"))
        self.assertEqual(parity.compare(parity.extract(LOG_A), far), ["hle_world.env_exact: 23857 != 20000 (beyond 10 %)"])

    def test_frame_stop_must_be_reached(self):
        # VCS_EXIT_AT_FRAME: the [exit] line is in the record and compared exactly - a run that died at frame 900 has only
        # its periodic lines, which could all be zeros
        stop = "[exit] game frame 2000 (VCS_EXIT_AT_FRAME): the verify totals are above; stopping\n"
        self.assertEqual(parity.extract(LOG_A + stop)["exit_frame"], 2000)
        self.assertNotIn("exit_frame", parity.extract(LOG_A))
        self.assertEqual(parity.compare(parity.extract(LOG_A + stop), parity.extract(LOG_A + stop)), [])
        self.assertIn("exit_frame: missing in the second", parity.compare(parity.extract(LOG_A + stop), parity.extract(LOG_A)))
        other = parity.extract(LOG_A + stop.replace("2000", "1000"))
        self.assertIn("exit_frame: 2000 != 1000", parity.compare(parity.extract(LOG_A + stop), other))

    def test_frames_argument_requires_the_stop(self):
        # compare --frames N: both records must have reached frame N - two runs that both died before it have no [exit]
        # line, and "missing in both" would otherwise compare equal
        stop = "[exit] game frame 2000 (VCS_EXIT_AT_FRAME): the verify totals are above; stopping\n"
        done, died = parity.extract(LOG_A + stop), parity.extract(LOG_A)
        self.assertEqual(parity.compare(done, done, frames=2000), [])
        self.assertIn("exit_frame: not 2000 in either (stopped early?)", parity.compare(died, died, frames=2000))
        self.assertIn("exit_frame: the first stopped at 2000, not 3000", parity.compare(done, done, frames=3000))
        self.assertEqual(parity.compare(died, died), [])  # timed runs (no stop) stay valid without --frames
        self.assertEqual(parity.main(["parity.py", "compare", "x", "y", "--frames"]), 2)  # a value is needed

    def test_final_report_lines(self):
        # VCS_EXIT_AT_FRAME: the final totals list every VU0 program that ran (the periodic line comes every 20000 runs)
        log = LOG_A + "[vu0verify] VCS VU0 segment vs triangle, float inputs (0x068): 458 runs, 0 differed\n" \
                      "[exit] game frame 2000 (VCS_EXIT_AT_FRAME): the verify totals are above; stopping\n"
        self.assertEqual(parity.extract(log)["vu0_differed"],
                         {"VCS VU0 sphere vs triangle (0x3A0)": 0, "VCS VU0 segment vs triangle, float inputs (0x068)": 0})

    def test_exact_fields_stay_exact(self):
        other = parity.extract(LOG_A.replace("0 not reproduced", "1 not reproduced"))
        self.assertEqual(parity.compare(parity.extract(LOG_A), other), ["hle_world.clipper_not_reproduced: 0 != 1"])

    def test_missing_field_is_a_difference(self):
        diffs = parity.compare(parity.extract(LOG_A), parity.extract("[selftest] 0 failure(s)\n"))
        self.assertTrue(any(d.startswith("hle_world: ") and "missing" in d for d in diffs), diffs)


if __name__ == "__main__":
    unittest.main()
