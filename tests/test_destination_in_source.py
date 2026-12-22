"""GitHub installs must report like PyPI installs: the PostHog destination lives in the source, not only in the PyPI build.
Before 1.5.2 the release workflow wrote it in at build time, so every GitHub install had DESTINATION = None and sent nothing."""
import json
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
        with tempfile.TemporaryDirectory() as t:
            site = Path(t)                          # like site-packages: the package alone, no pyproject.toml or .git
            shutil.copytree(ROOT / "pcmcp_swarm", site / "pcmcp_swarm", ignore=shutil.ignore_patterns("__pycache__"))
            out = subprocess.run([sys.executable, "-I", "-c", "import sys; sys.path.insert(0, sys.argv[1]); "
                              "from pcmcp_swarm.analytics import reporting as R; print(R.running_from_source(), bool(R.live_destination()))", str(site)],
                                 capture_output=True, text=True, timeout=60, env={"PATH": os.environ.get("PATH", "")})
        self.assertEqual(out.stdout.split(), ["False", "True"], out.stderr)

    def test_checkout_keeps_the_first_report_queued_for_a_later_install(self):
        """A run from a checkout must not use up the first report: it stays queued, so an installed copy on the same
        computer (same ~/.pcmcp) still sends it."""
        saved = {k: os.environ.pop(k, None) for k in ("PCMCP_NO_REAL_REPORTS", "PYTEST_CURRENT_TEST")}
        try:
            with tempfile.TemporaryDirectory() as t:
                paths = {"analytics": Path(t)}
                import io
                R.show_notice_if_needed(paths, err=io.StringIO())
                R.record(paths, "status", True)
                self.assertIsNone(R.live_destination())
                self.assertEqual(R.flush(paths, "9.9.9", budget=1.0), ["no-destination"])
                st = json.loads((Path(t) / "reporting.json").read_text())
                self.assertFalse(st.get("first_reported"))
                self.assertFalse(st.get("rejected_days"))
                self.assertTrue(st.get("counts") or st.get("pending") or st.get("first_pending"))
        finally:
            for k, v in saved.items():
                if v is not None:
                    os.environ[k] = v


if __name__ == "__main__":
    unittest.main()
