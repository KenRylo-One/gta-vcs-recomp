"""The phone launcher's card backups (android/java CardBackup) against tools/backup.py, on the PC's JDK: a backup
made on the phone restores on the PC and the other way round, with the same files, times and order. Made-up card
files only (no game data). Skipped without a JDK (tests/jdk.py)."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
import backup  # noqa: E402
import jdk  # noqa: E402

T0 = 1700000000  # the made-up card's times: 10 s apart, so the order holds on any file system's time steps


def make_card(root, saves=("1 Test save one", "2 Test save two")):
    """A made-up card: a save folder with icon.sys, the slots and the order file, in a known order (their times)."""
    folder = os.path.join(root, "mc0", "BASLUS-21590VCS")
    os.makedirs(folder)
    os.makedirs(os.path.join(root, "mc1"))
    files = [os.path.join(folder, n) for n in ("icon.sys",) + tuple(saves) + (".ps2x-order",)]
    for path in files:
        with open(path, "wb") as f:
            f.write((os.path.basename(path) + "\n").encode() * 40)
        if sys.platform == "darwin":
            time.sleep(0.02)  # macOS: backup.set_times sets no birth time of its own, so the files get theirs apart
    # the times last: writing a file changes its folder's modification time
    dirs = [os.path.join(root, "mc0"), folder, os.path.join(root, "mc1")]
    for i, path in enumerate(dirs):
        backup.set_times(path, T0 - 10 * (len(dirs) - i), T0 - 10 * (len(dirs) - i), True)
    for i, path in enumerate(files):
        backup.set_times(path, T0 + 10 * i, T0 + 10 * i, False)
    return folder


def backup_py(data, *args):
    env = dict(os.environ, VCS_DATA_DIR=data)
    p = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "backup.py")] + list(args), env=env,
                       capture_output=True, text=True)
    if p.returncode != 0:
        raise AssertionError(p.stdout + p.stderr)
    return p.stdout


def manifest(path):
    with zipfile.ZipFile(path) as z:
        return json.loads(z.read("backup.json"))


def card_files(root):
    found = {}
    for card in ("mc0", "mc1"):
        for folder, _, files in os.walk(os.path.join(root, card)):
            for f in files:
                path = os.path.join(folder, f)
                with open(path, "rb") as h:
                    found[os.path.relpath(path, root).replace(os.sep, "/")] = (h.read(), os.path.getmtime(path))
    return found


@unittest.skipUnless(jdk.JAVAC and jdk.JAVA, "no JDK (javac / java)")
class CardBackupOnTheJdk(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.classes = os.path.join(cls.tmp.name, "classes")
        jdk.compile_classes(cls.classes, ["CardBackup.java", "MiniJson.java"], "CardBackupRun.java")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def run_java(self, *args):
        code, out = jdk.run(self.classes, "CardBackupRun", *args)
        self.assertEqual(code, 0, out)
        return out.strip()

    def test_round_trip_with_backup_py(self):
        with tempfile.TemporaryDirectory() as d:
            src, phone, pc = (os.path.join(d, n) for n in ("src", "phone", "pc"))
            make_card(src)
            backup_py(src, "create", "--name", "pc")
            pc_zip = os.path.join(src, "backups", "pc.zip")
            # the PC's backup restored by the phone's code: the same files and times
            self.assertEqual(self.run_java("restore", phone, pc_zip, os.path.join(phone, "backups")), "ok Restored 2 saves")
            original, restored = card_files(src), card_files(phone)
            self.assertEqual(set(original), set(restored))
            for path in original:
                self.assertEqual(original[path][0], restored[path][0], path)
                self.assertAlmostEqual(original[path][1], restored[path][1], delta=0.002, msg=path)
            self.assertFalse(os.path.exists(os.path.join(phone, "restore-tmp")))
            # the phone's backup of it: backup.py's entries in backup.py's order, the same bytes
            phone_zip = os.path.join(d, "phone.zip")
            self.assertEqual(self.run_java("backup", phone, phone_zip), "ok Backed up 2 saves")
            a, b = manifest(pc_zip), manifest(phone_zip)
            # the same entries; the files in the same order (the PC's by birth, the phone's by the modification times
            # the restore put back); every folder before what it holds. Folders of different cards may change places:
            # with modification times only a folder's birth is unknown, and the card's order is per folder.
            self.assertEqual(sorted((e["path"], e["dir"]) for e in a["entries"]), sorted((e["path"], e["dir"]) for e in b["entries"]))
            self.assertEqual([e["path"] for e in a["entries"] if not e["dir"]], [e["path"] for e in b["entries"] if not e["dir"]])
            order = [e["path"] for e in b["entries"]]
            for i, path in enumerate(order):
                parent = path.rsplit("/", 1)[0] if "/" in path else None
                if parent:
                    self.assertLess(order.index(parent), i, path)
            with zipfile.ZipFile(pc_zip) as za, zipfile.ZipFile(phone_zip) as zb:
                for e in a["entries"]:
                    if not e["dir"]:
                        self.assertEqual(za.read(e["path"]), zb.read(e["path"]), e["path"])
            # ... restored on the PC by backup.py
            os.makedirs(os.path.join(pc, "backups"))
            os.replace(phone_zip, os.path.join(pc, "backups", "phone.zip"))
            self.assertIn("2 saves", backup_py(pc, "restore", "phone"))
            self.assertEqual({k: v[0] for k, v in card_files(pc).items()}, {k: v[0] for k, v in original.items()})

    def test_the_old_card_is_kept(self):
        with tempfile.TemporaryDirectory() as d:
            src, phone = os.path.join(d, "src"), os.path.join(d, "phone")
            make_card(src)
            backup_py(src, "create", "--name", "pc")
            make_card(phone, saves=("1 Old save",))
            safety = os.path.join(phone, "backups")
            self.assertTrue(self.run_java("restore", phone, os.path.join(src, "backups", "pc.zip"), safety).startswith("ok"))
            kept = os.listdir(safety)
            self.assertEqual(len(kept), 1)
            self.assertTrue(kept[0].startswith("before-restore-"))
            self.assertIn("mc0/BASLUS-21590VCS/1 Old save", [e["path"] for e in manifest(os.path.join(safety, kept[0]))["entries"]])

    def test_a_damaged_backup_leaves_the_card(self):
        with tempfile.TemporaryDirectory() as d:
            phone = os.path.join(d, "phone")
            make_card(phone, saves=("1 Old save",))
            before = card_files(phone)
            bad = os.path.join(d, "bad.zip")
            with zipfile.ZipFile(bad, "w") as z:  # the manifest names a file the zip does not hold
                z.writestr("backup.json", json.dumps({"entries": [
                    {"path": "mc0", "dir": True, "ctime": 1, "mtime": 1},
                    {"path": "mc0/BASLUS-21590VCS/1 Gone", "dir": False, "ctime": 2, "mtime": 2}]}))
            self.assertTrue(self.run_java("restore", phone, bad, os.path.join(phone, "backups")).startswith("fail "))
            self.assertEqual(card_files(phone), before)

    def test_nothing_outside_the_cards(self):
        with tempfile.TemporaryDirectory() as d:
            phone = os.path.join(d, "phone")
            os.makedirs(phone)
            evil = os.path.join(d, "evil.zip")
            entries = [{"path": "mc0", "dir": True, "ctime": 1, "mtime": 1},
                       {"path": "mc0/BASLUS-21590VCS", "dir": True, "ctime": 2, "mtime": 2},
                       {"path": "mc0/BASLUS-21590VCS/1 Fine", "dir": False, "ctime": 3, "mtime": 3}]
            bad_paths = ["../outside", "mc0/../../outside", "/outside", "mc2/outside", "C:/outside", "mc0//x", "mc0\\..\\x"]
            entries += [{"path": p, "dir": False, "ctime": 4, "mtime": 4} for p in bad_paths]
            with zipfile.ZipFile(evil, "w") as z:
                z.writestr("backup.json", json.dumps({"entries": entries}))
                z.writestr("mc0/BASLUS-21590VCS/1 Fine", b"fine")
                for p in bad_paths:
                    z.writestr(p, b"evil")
            self.assertEqual(self.run_java("restore", phone, evil, os.path.join(phone, "backups")), "ok Restored 1 save")
            self.assertFalse(os.path.exists(os.path.join(d, "outside")))
            self.assertEqual(sorted(os.listdir(phone)), ["mc0", "mc1"])
            self.assertEqual(self.run_java("safe", *bad_paths).split(), ["false"] * len(bad_paths))
            self.assertEqual(self.run_java("safe", "mc0", "mc1/x", "mc0/BASLUS-21590VCS/1 Fine").split(), ["true"] * 3)

    def test_no_card_no_backup(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertTrue(self.run_java("backup", d, os.path.join(d, "x.zip")).startswith("fail No memory card"))


if __name__ == "__main__":
    unittest.main()
