"""The saved disc choice (android/java DiscChoice; docs/ANDROID.md "Phone launcher") on the PC's JDK: the launcher's
pick is saved before the game checks it, so the disc from before stays - with its read permission, and its folder's -
until the game accepts the new one, and comes back when the game refuses it. Skipped without a JDK (tests/jdk.py)."""
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import jdk  # noqa: E402

# a disc from a folder's list is a document inside the folder's tree (read through the folder's permission); a disc
# picked as a single file (A, B ...) has a permission of its own
F1, F2 = "content://p/tree/F1", "content://p/tree/F2"
IN_F1, IN_F2 = F1 + "/document/one.iso", F2 + "/document/two.chd"


@unittest.skipUnless(jdk.JAVAC and jdk.JAVA, "no JDK (javac / java)")
class DiscChoiceOnTheJdk(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.classes = os.path.join(cls.tmp.name, "classes")
        jdk.compile_classes(cls.classes, ["DiscChoice.java"], "DiscChoiceRun.java")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def state(self, *steps):
        """The choice after the steps: disc, before, folder ("-": none), dropped and rejects (lists)."""
        code, out = jdk.run(self.classes, "DiscChoiceRun", *steps)
        self.assertEqual(code, 0, out)
        fields = dict(f.split("=", 1) for f in out.split())
        for k in ("dropped", "rejects", "holds"):
            fields[k] = fields[k].split(",") if fields[k] else []
        return fields

    def check(self, steps, disc, before="-", dropped=(), rejects=(), folder=None):
        s = self.state(*steps)
        self.assertEqual((s["disc"], s["before"], s["dropped"], s["rejects"]), (disc, before, list(dropped), list(rejects)),
                         steps)
        if folder is not None:
            self.assertEqual(s["folder"], folder, steps)

    def test_the_first_disc(self):
        self.check(["choose:A", "confirm:-"], "A")

    def test_a_wrong_pick_goes_back_to_the_disc_before(self):
        self.check(["choose:A", "confirm:-", "choose:B"], "B", before="A")
        self.check(["choose:A", "confirm:-", "choose:B", "reject:-"], "A", dropped=["B"], rejects=["true"])

    def test_a_good_pick_lets_the_disc_before_go(self):
        self.check(["choose:A", "confirm:-", "choose:B", "confirm:-"], "B", dropped=["A"])

    def test_picks_in_a_row_keep_the_checked_disc(self):
        # B was never checked: C replaces it, A stays the fallback
        self.check(["choose:A", "confirm:-", "choose:B", "choose:C"], "C", before="A", dropped=["B"])
        self.check(["choose:A", "confirm:-", "choose:B", "choose:C", "confirm:-"], "C", dropped=["B", "A"])
        self.check(["choose:A", "confirm:-", "choose:B", "choose:C", "reject:-"], "A", dropped=["B", "C"], rejects=["true"])
        # back to A before playing
        self.check(["choose:A", "confirm:-", "choose:B", "choose:A"], "A", dropped=["B"])

    def test_the_same_disc_again_changes_nothing(self):
        self.check(["choose:A", "confirm:-", "choose:A"], "A")

    def test_without_a_disc_before(self):
        # the first pick is wrong: nothing to go back to, the game asks again
        self.check(["choose:A", "reject:-"], "-", dropped=["A"], rejects=["false"])
        # the game's own picker: a wrong file is let go, a right one kept
        self.check(["reject:X"], "-", dropped=["X"], rejects=["false"])
        self.check(["confirm:P"], "P")

    def test_the_games_own_pick_replaces_the_saved_disc(self):
        self.check(["choose:A", "confirm:-", "confirm:P"], "P", dropped=["A"])
        # a wrong file picked in the game leaves the saved disc alone
        self.check(["choose:A", "confirm:-", "reject:X"], "A", dropped=["X"], rejects=["true"])
        # the game's pick is the saved disc itself: refused like the saved one
        self.check(["choose:A", "confirm:-", "reject:A"], "-", dropped=["A"], rejects=["false"])

    def test_another_folder_keeps_the_one_the_saved_disc_is_in(self):
        start = ["folder:" + F1, "choose:" + IN_F1, "confirm:-"]
        # a new folder, nothing picked from it yet (or the list cancelled): the disc is still read through F1
        self.check(start + ["folder:" + F2], IN_F1, folder=F2)
        # a disc from F2 that the game accepts: F1 and the old disc go
        self.check(start + ["folder:" + F2, "choose:" + IN_F2, "confirm:-"], IN_F2, dropped=[IN_F1, F1], folder=F2)
        # ... that the game refuses: back to the disc in F1, which is still readable
        self.check(start + ["folder:" + F2, "choose:" + IN_F2, "reject:-"], IN_F1, dropped=[IN_F2], rejects=["true"],
                   folder=F2)
        # a folder with no saved disc in it goes as soon as another is chosen
        self.check(["folder:" + F1, "folder:" + F2], "-", dropped=[F1], folder=F2)
        # the same folder again changes nothing
        self.check(["folder:" + F1, "folder:" + F1], "-", folder=F1)

    def test_what_the_choice_still_needs(self):
        s = self.state("folder:" + F1, "choose:" + IN_F1, "confirm:-", "folder:" + F2, "choose:B",
                       "holds:" + IN_F1, "holds:" + F1, "holds:" + F2, "holds:B", "holds:X")
        self.assertEqual(s["holds"], ["true", "true", "true", "true", "false"])
