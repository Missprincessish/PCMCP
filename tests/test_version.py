import json, re, unittest
from pathlib import Path
import pcmcp_swarm
ROOT = Path(__file__).resolve().parents[1]

class Version(unittest.TestCase):
    def test_one_version_everywhere(self):
        v = re.search(r'^version = "([^"]+)"', (ROOT / "pyproject.toml").read_text(), re.M).group(1)
        self.assertEqual(pcmcp_swarm.__version__, v)
        s = json.loads((ROOT / "server.json").read_text())
        self.assertEqual(s["version"], v); self.assertTrue(all(p["version"] == v for p in s["packages"]))
        self.assertIn(f"## {v} ", (ROOT / "CHANGELOG.md").read_text())

if __name__ == "__main__":
    unittest.main()
