"""The Mac app ships only in the Mac wheel; every other system gets a wheel without it (scripts/split_wheels.py)."""
import base64
import hashlib
import importlib.util
import re
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("split_wheels", ROOT / "scripts" / "split_wheels.py")
split_wheels = importlib.util.module_from_spec(spec)
spec.loader.exec_module(split_wheels)

DI = "pcmcp-9.9.9.dist-info/"
FILES = {
    "pcmcp_swarm/__init__.py": b"__version__ = '9.9.9'\n",
    "pcmcp_swarm/app/__init__.py": b"# installer\n",
    "pcmcp_swarm/app/bin/PCMCP": b"\xcf\xfa\xed\xfe" + b"\0" * 4000,
    "pcmcp_swarm/app/bin/AppIcon.icns": b"icns" + b"\0" * 4000,
    DI + "METADATA": b"Metadata-Version: 2.1\nName: pcmcp\nVersion: 9.9.9\n",
    DI + "WHEEL": b"Wheel-Version: 1.0\nGenerator: setuptools\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
}


def _h(b):
    return "sha256=" + base64.urlsafe_b64encode(hashlib.sha256(b).digest()).rstrip(b"=").decode()


def _check_record(test, path):
    """Every file is listed in RECORD with the right hash and size, and RECORD lists nothing that isn't there."""
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
        rows = [l.split(",") for l in z.read(DI + "RECORD").decode().splitlines() if l]
        listed = {r[0] for r in rows}
        test.assertEqual(listed, names)
        for name, h, size in rows:
            if name.endswith("RECORD"):
                continue
            data = z.read(name)
            test.assertEqual((h, int(size)), (_h(data), len(data)), name)
        return names, z.read(DI + "WHEEL").decode()


class SplitWheels(unittest.TestCase):
    def _dist(self):
        d = Path(tempfile.mkdtemp())
        with zipfile.ZipFile(d / "pcmcp-9.9.9-py3-none-any.whl", "w") as z:
            for n, b in FILES.items():
                z.writestr(n, b)
            z.writestr(DI + "RECORD", "".join(f"{n},{_h(b)},{len(b)}\n" for n, b in FILES.items()) + DI + "RECORD,,\n")
        return d

    def test_mac_wheel_has_app_and_mac_tag(self):
        mac, _ = split_wheels.split(self._dist())
        self.assertEqual(mac.name, "pcmcp-9.9.9-py3-none-macosx_12_0_universal2.whl")
        names, meta = _check_record(self, mac)
        self.assertIn("pcmcp_swarm/app/bin/PCMCP", names)
        self.assertIn("pcmcp_swarm/app/bin/AppIcon.icns", names)
        self.assertIn("Tag: py3-none-macosx_12_0_universal2", meta)
        self.assertNotIn("py3-none-any", meta)

    def test_other_systems_get_no_app(self):
        _, slim = split_wheels.split(self._dist())
        self.assertEqual(slim.name, "pcmcp-9.9.9-py3-none-any.whl")
        names, meta = _check_record(self, slim)
        self.assertFalse([n for n in names if n.startswith("pcmcp_swarm/app/bin/")])
        self.assertIn("pcmcp_swarm/app/__init__.py", names)     # `pcmcp app` still explains itself off a Mac
        self.assertIn("Tag: py3-none-any", meta)

    def test_refuses_a_wheel_without_the_app(self):
        d = self._dist()
        _, slim = split_wheels.split(d)
        (d / "pcmcp-9.9.9-py3-none-macosx_12_0_universal2.whl").unlink()
        with self.assertRaises(SystemExit):
            split_wheels.split(d)                               # splitting twice would publish a Mac wheel with no app

    def test_only_app_binaries_are_packaged_not_build_files(self):
        s = (ROOT / "pyproject.toml").read_text()
        line = re.search(r'^"pcmcp_swarm\.app" = \[(.*?)\]', s, re.M).group(1)
        self.assertNotIn("swift", line)
        self.assertNotIn("build.sh", line)

    def test_publish_workflow_splits_before_upload(self):
        wf = (ROOT / ".github" / "workflows" / "pypi.yml").read_text()
        self.assertLess(wf.index("python3 -m build"), wf.index("scripts/split_wheels.py dist"))
        self.assertLess(wf.index("scripts/split_wheels.py dist"), wf.index("gh-action-pypi-publish"))


if __name__ == "__main__":
    unittest.main()
