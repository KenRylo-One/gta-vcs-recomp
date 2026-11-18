"""vcs.exe reads a disc the same from an .iso and from a .chd (docs/DISC.md "CHD images").

VCS_DISC_COMPARE=<other image> makes vcs.exe open its disc and the other one, compare every sector, then read the
other one again from 4 threads, print `[disc] compare` lines and exit (0: equal, 1: different) before the game starts.
The images here are generated (tests/test_chd.py's tiny ISO 9660 disc, wrapped in a DVD CHD and a CD-mode CHD): no
game data. The player's whole
disc is a check, opt-in (VCS_TEST_PLAYER_DISC=1, test_chd.PLAYER_CHD / PLAYER_ISO).

Skips when the game is not built, or built before VCS_DISC_COMPARE existed (it would start the game instead).
"""
import hashlib
import os
import struct
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
import toolchain as tc  # noqa: E402
import test_chd as t  # noqa: E402

VCS = tc.VCS_EXE
SCATTERED = "[disc] compare: 4 threads, 256 scattered reads equal"


def run_compare(disc, other, timeout=600, env_extra=None, prefix="[disc] compare"):
    env = dict(os.environ, VCS_DISC_COMPARE=other, VCS_KEEP_SETTINGS="1", PS2X_HIDDEN="1", **(env_extra or {}))
    p = subprocess.run([VCS, disc], env=env, capture_output=True, text=True, errors="replace", timeout=timeout)
    lines = [l for l in (p.stdout + p.stderr).splitlines() if l.startswith(prefix)]
    return p.returncode, lines


class DiscBackends(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not os.path.isfile(VCS):
            raise unittest.SkipTest("the game is not built (%s)" % VCS)
        cls.dir = tempfile.TemporaryDirectory()
        sectors = t.iso_sectors()
        cls.iso = os.path.join(cls.dir.name, "disc.iso")
        with open(cls.iso, "wb") as f:
            f.write(b"".join(sectors))
        # a build without the compare mode would boot the game from this disc: give it seconds, not minutes
        try:
            _, lines = run_compare(cls.iso, cls.iso, timeout=60)
        except subprocess.TimeoutExpired:
            lines = []
        if not lines:
            cls.dir.cleanup()
            raise unittest.SkipTest("%s has no VCS_DISC_COMPARE (an older build): python tools/build.py" % VCS)
        cls.dvd = os.path.join(cls.dir.name, "disc_dvd.chd")
        with open(cls.dvd, "wb") as f:
            f.write(t.dvd_chd(sectors, [("c", i % 2) for i in range(len(sectors) // 2)]))
        cls.cd = os.path.join(cls.dir.name, "disc_cd.chd")
        with open(cls.cd, "wb") as f:
            f.write(t.cd_chd(sectors, [("c", i % 3) for i in range(len(sectors) // 2)]))
        bad = list(sectors)
        bad[21] = bytes(2048)
        cls.bad_iso = os.path.join(cls.dir.name, "bad.iso")
        with open(cls.bad_iso, "wb") as f:
            f.write(b"".join(bad))

    @classmethod
    def tearDownClass(cls):
        cls.dir.cleanup()

    def test_iso_against_itself(self):
        code, lines = run_compare(self.iso, self.iso)
        self.assertEqual((code, lines), (0, ["[disc] compare: 22 sectors equal", SCATTERED]))

    def test_dvd_chd_equals_the_iso(self):
        code, lines = run_compare(self.dvd, self.iso)
        self.assertEqual((code, lines), (0, ["[disc] compare: 22 sectors equal", SCATTERED]))

    def test_cd_mode_chd_equals_the_iso(self):
        code, lines = run_compare(self.cd, self.iso)
        self.assertEqual((code, lines), (0, ["[disc] compare: 22 sectors equal", SCATTERED]))

    # 1 and 4 decoders. The compare's second pass reads the CHD from 4 threads at once; a cache of 3 hunks makes them
    # evict each other's hunks while they wait for theirs.
    def test_parallel_decoders_read_the_same(self):
        for chd in (self.dvd, self.cd):
            for decoders in ("1", "4"):
                env = {"VCS_CHD_DECODERS": decoders, "VCS_CHD_CACHE_HUNKS": "3"}
                code, lines = run_compare(self.iso, chd, env_extra=env, prefix="[disc]")
                self.assertEqual(code, 0, (chd, decoders, lines))
                self.assertIn("[disc] chd: decoders %s, cache 3 hunks" % decoders, lines, (chd, decoders))
                self.assertIn("[disc] compare: 22 sectors equal", lines, (chd, decoders))
                self.assertIn(SCATTERED, lines, (chd, decoders))
                self.assertFalse([l for l in lines if "a decoder failed to open" in l], (chd, decoders))

    def test_a_damaged_hunk_fails_the_read_with_parallel_decoders(self):
        sectors = t.iso_sectors()
        bad = os.path.join(self.dir.name, "bad_hunk.chd")
        with open(bad, "wb") as f:  # hunk 5 (sectors 10-11) fails its CRC check
            f.write(t.dvd_chd(sectors, [("c", i % 2) for i in range(len(sectors) // 2)], break_crc=5))
        for decoders in ("1", "4"):
            code, lines = run_compare(self.iso, bad, env_extra={"VCS_CHD_DECODERS": decoders}, prefix="[disc]")
            self.assertEqual(code, 1, (decoders, lines))
            self.assertIn("[disc] compare: cannot read sectors 0-21", lines, decoders)
            self.assertTrue([l for l in lines if l.startswith("[disc] CHD hunk 5:")], (decoders, lines))

    def test_a_difference_is_found(self):
        code, lines = run_compare(self.dvd, self.bad_iso)
        self.assertEqual((code, lines), (1, ["[disc] compare: sector 21 differs"]))

    @unittest.skipUnless(t.PLAYER_DISC, t.PLAYER_DISC_WHY)
    def test_players_whole_disc(self):
        sectors = os.path.getsize(t.PLAYER_ISO) // 2048
        code, lines = run_compare(t.PLAYER_CHD, t.PLAYER_ISO, timeout=1800)
        self.assertEqual((code, lines), (0, ["[disc] compare: %d sectors equal" % sectors, SCATTERED]))


# ---- VCS_DISC_CHECK=1: what a disc picked on Android goes through (docs/ANDROID.md "Disc picker") --------------------
# vcs.exe opens the disc again through a file descriptor whose offset is not 0 (an Android provider's need not be),
# compares every sector with the path's, then checks it is the game's disc (main.cpp checkGameDisc: SLUS_215.90 with
# the known SHA-1). Exit codes: src/disc/vcs_disc_id.h (3 unreadable, 4 wrong disc).

ELF_NAME = b"SLUS_215.90;1"
WRONG_DISC = "SLUS_215.90 is not on it: it is not GTA: Vice City Stories (USA)"


def run_check(disc, timeout=600):
    env = dict(os.environ, VCS_DISC_CHECK="1", VCS_KEEP_SETTINGS="1", PS2X_HIDDEN="1")
    p = subprocess.run([VCS, disc], env=env, capture_output=True, text=True, errors="replace", timeout=timeout)
    out = (p.stdout + p.stderr).splitlines()
    return p.returncode, [l for l in out if l.startswith("[disc] check")], out


def dir_record(name, lba, size, is_dir=False, name_len=None):
    """An ISO 9660 directory record (test_chd.iso_sectors' layout); name_len overrides the stored name length."""
    n = len(name)
    rec = bytearray(33 + n + (1 - n % 2))
    rec[0] = len(rec)
    struct.pack_into("<I", rec, 2, lba)
    struct.pack_into(">I", rec, 6, lba)
    struct.pack_into("<I", rec, 10, size)
    struct.pack_into(">I", rec, 14, size)
    rec[25] = 2 if is_dir else 0
    rec[32] = n if name_len is None else name_len
    rec[33:33 + n] = name
    return bytes(rec)


def disc_with(extra_record, elf=None):
    """The tiny disc with one more record in its root; sector 20 holds `elf` when given."""
    sectors = t.iso_sectors()
    end = 0
    while sectors[18][end]:  # walk the root's records by their length bytes
        end += sectors[18][end]
    root = sectors[18][:end] + extra_record
    sectors[18] = root + bytes(2048 - len(root))
    if elf is not None:
        sectors[20] = elf + bytes(2048 - len(elf))
    return sectors


class DiscCheck(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not os.path.isfile(VCS):
            raise unittest.SkipTest("the game is not built (%s)" % VCS)
        cls.dir = tempfile.TemporaryDirectory()
        cls.iso = cls.write("tiny.iso", t.iso_sectors())
        try:
            _, lines, _ = run_check(cls.iso, timeout=60)
        except subprocess.TimeoutExpired:
            lines = []
        if not lines:
            cls.dir.cleanup()
            raise unittest.SkipTest("%s has no VCS_DISC_CHECK (an older build): python tools/build.py" % VCS)

    @classmethod
    def tearDownClass(cls):
        cls.dir.cleanup()

    @classmethod
    def write(cls, name, sectors_or_bytes):
        path = os.path.join(cls.dir.name, name)
        with open(path, "wb") as f:
            f.write(sectors_or_bytes if isinstance(sectors_or_bytes, bytes) else b"".join(sectors_or_bytes))
        return path

    def test_iso_by_fd_equals_by_path(self):
        code, lines, _ = run_check(self.iso)
        self.assertEqual((code, lines), (4, ["[disc] check: fd = path, 22 sectors", "[disc] check: " + WRONG_DISC]))

    def test_chds_by_fd_equal_by_path(self):
        sectors = t.iso_sectors()
        dvd = self.write("tiny_dvd.chd", t.dvd_chd(sectors, [("c", i % 2) for i in range(len(sectors) // 2)]))
        cd = self.write("tiny_cd.chd", t.cd_chd(sectors, [("c", i % 3) for i in range(len(sectors) // 2)]))
        for disc in (dvd, cd):
            code, lines, _ = run_check(disc)
            self.assertEqual((code, lines), (4, ["[disc] check: fd = path, 22 sectors", "[disc] check: " + WRONG_DISC]),
                             disc)

    def test_another_executable_is_refused(self):
        elf = t.pseudo_random(1500, 3)
        disc = self.write("wrong_elf.iso", disc_with(dir_record(ELF_NAME, 20, len(elf)), elf))
        code, lines, _ = run_check(disc)
        why = ("its game executable is another version or patched (sha1 %s): an unmodified GTA: Vice City Stories "
               "(USA) disc is needed" % hashlib.sha1(elf).hexdigest())
        self.assertEqual((code, lines), (4, ["[disc] check: fd = path, 22 sectors", "[disc] check: " + why]))

    def test_an_unreadable_executable(self):
        disc = self.write("far_elf.iso", disc_with(dir_record(ELF_NAME, 5000, 2048)))  # past the image's end
        code, lines, _ = run_check(disc)
        self.assertEqual((code, lines), (3, ["[disc] check: fd = path, 22 sectors",
                                             "[disc] check: its game executable cannot be read: the image is damaged"]))

    def test_a_record_past_its_length_is_refused(self):
        # the name length says 200 bytes in a 46-byte record: before the bound, the name was read past the record
        disc = self.write("bad_record.iso", disc_with(dir_record(ELF_NAME, 20, 10, name_len=200)))
        code, lines, out = run_check(disc)
        self.assertEqual((code, lines), (3, []))
        self.assertTrue(any("corrupt directory record" in l for l in out), out[-5:])

    @unittest.skipUnless(t.PLAYER_DISC, t.PLAYER_DISC_WHY)
    def test_players_disc(self):
        sectors = os.path.getsize(t.PLAYER_ISO) // 2048
        for disc in (t.PLAYER_ISO, t.PLAYER_CHD):
            code, lines, _ = run_check(disc, timeout=1800)
            self.assertEqual((code, lines), (0, ["[disc] check: fd = path, %d sectors" % sectors,
                                                 "[disc] check: the game disc"]), disc)


if __name__ == "__main__":
    unittest.main()
