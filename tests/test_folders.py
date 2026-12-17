"""1.5.0 Files & Storage: many named folders, project tabs, forgiving paths, real reasons, big folders keep totals."""
import os
import tempfile
import unittest
from pathlib import Path

from pcmcp_swarm import config as config_mod
from pcmcp_swarm.analytics.connectors import ConnectorError, filewatch
from pcmcp_swarm.analytics.connectors.filewatch import normalize_folder
from pcmcp_swarm.analytics.engine import Engine


class Paths(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp()) / "My Project Folder"
        self.d.mkdir()

    def test_forgiving_paths(self):
        want = os.path.abspath(str(self.d))
        home = str(Path.home())
        for raw in (str(self.d), f'"{self.d}"', f"'{self.d}'", f"  {self.d}/  ", str(self.d).replace(" ", "\\ "),
                    "file://" + str(self.d).replace(" ", "%20"), f"“{self.d}”", f"‘{self.d}/'", f"'{self.d}’"):
            self.assertEqual(normalize_folder(raw), want, raw)
        self.assertEqual(normalize_folder("~"), home)
        self.assertEqual(normalize_folder("~/Documents/"), os.path.join(home, "Documents"))

    def test_real_reasons(self):
        with self.assertRaisesRegex(ConnectorError, "does not exist"):
            filewatch.FileWatch().validate({"folder": str(self.d) + "-nope"})
        f = self.d / "a.txt"; f.write_text("x")
        with self.assertRaisesRegex(ConnectorError, "is a file, not a folder"):
            filewatch.FileWatch().validate({"folder": str(f)})
        with self.assertRaisesRegex(ConnectorError, "Folder is empty"):
            filewatch.FileWatch().validate({"folder": "  "})
        wrong_case = str(self.d).replace("My Project Folder", "my project folder")
        if not os.path.exists(wrong_case):      # case-sensitive file system only
            with self.assertRaisesRegex(ConnectorError, "Did you mean"):
                filewatch.FileWatch().validate({"folder": wrong_case})

    @unittest.skipIf(os.name == "nt" or not hasattr(os, "geteuid") or os.geteuid() == 0,
                     "POSIX permissions only; root can read anything")
    def test_permission_denied_reason(self):
        locked = self.d / "locked"; locked.mkdir()
        os.chmod(locked, 0)
        try:
            with self.assertRaisesRegex(ConnectorError, "Permission denied"):
                filewatch.FileWatch().validate({"folder": str(locked)})
        finally:
            os.chmod(locked, 0o700)

    def test_project_name_validated_and_path_cleaned(self):
        p = {"folder": f'"{self.d}/"', "project": "  Synomize  "}
        filewatch.FileWatch().validate(p)
        self.assertEqual(p, {"folder": os.path.abspath(str(self.d)), "project": "Synomize"})
        with self.assertRaises(ConnectorError):
            filewatch.FileWatch().validate({"folder": str(self.d), "project": "x" * 41})


class ManyFolders(unittest.TestCase):
    def setUp(self):
        tmp = Path(tempfile.mkdtemp())
        self.eng = Engine(config_mod.defaults(tmp), config_mod.data_paths(config_mod.defaults(tmp)))
        self.eng.dir.mkdir(parents=True, exist_ok=True)
        self.a = tmp / "A folder"; self.a.mkdir(); (self.a / "one.txt").write_text("hello")
        self.b = tmp / "B"; self.b.mkdir(); (self.b / "sub").mkdir(); (self.b / "sub" / "two.bin").write_bytes(b"12345678")

    def tearDown(self):
        self.eng.close()

    def test_each_folder_is_its_own_named_card_with_totals(self):
        a = self.eng.add("files", "Thesis drafts", {"folder": f"'{self.a}'", "project": "School"})
        b = self.eng.add("files", "Game assets", {"folder": str(self.b), "project": "Synomize"})
        self.assertNotEqual(a["id"], b["id"])
        self.assertIn("files.count", a["metrics"])
        res = {r["connection"]: r for r in self.eng.collect()}
        self.assertEqual(res[a["id"]]["status"], "ok"); self.assertEqual(res[b["id"]]["status"], "ok")
        latest = {(s["connection"], s["metric"]): s["value"] for s in self.eng.store.latest(b["id"])}
        self.assertEqual(latest[(b["id"], "files.count")], 1)
        self.assertEqual(latest[(b["id"], "files.total_bytes")], 8)
        self.assertEqual(latest[(b["id"], "files.changed_24h")], 1)

    def test_rename_and_move_tab(self):
        a = self.eng.add("files", "x", {"folder": str(self.a)})
        c = self.eng.update_meta(a["id"], label="Renamed", project="Work")
        self.assertEqual((c["label"], c["params"]["project"]), ("Renamed", "Work"))
        c = self.eng.update_meta(a["id"], project="")
        self.assertNotIn("project", c["params"])

    def test_big_folder_keeps_totals_and_says_so(self):
        for i in range(5):
            (self.a / f"f{i}").write_text("z")
        old = filewatch.MAX_FILES
        filewatch.MAX_FILES = 3
        try:
            a = self.eng.add("files", "big", {"folder": str(self.a)})
            r = self.eng.collect(a["id"])[0]
        finally:
            filewatch.MAX_FILES = old
        self.assertEqual(r["status"], "partial")
        self.assertIn("per-file change tracking is off", r["detail"])
        latest = {s["metric"]: s["value"] for s in self.eng.store.latest(a["id"])}
        self.assertEqual(latest["files.count"], 6)

    def test_folder_gone_later_gives_real_reason_and_deletes_nothing(self):
        a = self.eng.add("files", "temp", {"folder": str(self.a)})
        self.eng.collect(a["id"])
        os.rename(self.a, str(self.a) + "-moved")
        r = self.eng.collect(a["id"])[0]
        self.assertEqual(r["status"], "error")
        self.assertIn("does not exist", r["detail"])


if __name__ == "__main__":
    unittest.main()
