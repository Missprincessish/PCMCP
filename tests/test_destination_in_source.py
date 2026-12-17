"""GitHub installs must report like PyPI installs: the PostHog destination lives in the source, not only in the PyPI build.
Before 1.5.2 the release workflow wrote it in at build time, so every GitHub install had DESTINATION = None and sent nothing."""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from pcmcp_swarm.analytics import reporting as R  # noqa: E402

SRC = (ROOT / "pcmcp_swarm" / "analytics" / "reporting.py").read_text()


class DestinationInSource(unittest.TestCase):
    def test_source_has_the_posthog_destination(self):
        line = re.search(r"^DESTINATION = (.*)$", SRC, re.M).group(1)
        self.assertNotEqual(line.strip(), "None")
        self.assertIn('"host": "https://us.i.posthog.com"', line)
        self.assertRegex(line, r'"token": "phc_[A-Za-z0-9]+"')

    def test_release_does_not_rewrite_the_destination(self):
        wf = (ROOT / ".github" / "workflows" / "pypi.yml").read_text()
        self.assertNotIn("bake_destination", wf)       # PyPI and GitHub get the same reporting.py
        self.assertNotIn("PCMCP_REPORT_TOKEN", wf)

    def test_source_checkout_never_posts_to_the_real_host(self):
        self.assertTrue(R.running_from_source())
        saved = {k: os.environ.pop(k, None) for k in ("PCMCP_NO_REAL_REPORTS", "PYTEST_CURRENT_TEST")}
        try:
            self.assertEqual(R._post_v1_once({"event": "x", "uuid": "u"}, "r", 1, timeout=0.1), "rejected:test_guard")
        finally:
            for k, v in saved.items():
                if v is not None:
                    os.environ[k] = v

    def test_installed_copy_is_not_treated_as_source(self):
        site = Path(tempfile.mkdtemp())             # like site-packages: the package alone, no pyproject.toml or .git
        shutil.copytree(ROOT / "pcmcp_swarm", site / "pcmcp_swarm", ignore=shutil.ignore_patterns("__pycache__"))
        out = subprocess.run([sys.executable, "-I", "-c", "import sys; sys.path.insert(0, sys.argv[1]); "
                              "from pcmcp_swarm.analytics import reporting as R; print(R.running_from_source(), bool(R.DESTINATION))", str(site)],
                             capture_output=True, text=True, timeout=60)
        self.assertEqual(out.stdout.split(), ["False", "True"], out.stderr)


if __name__ == "__main__":
    unittest.main()
