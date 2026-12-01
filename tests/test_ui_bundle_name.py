import base64, hashlib, re, unittest
from pathlib import Path
UI = Path(__file__).resolve().parents[1] / "pcmcp_swarm" / "analytics" / "ui"

class T(unittest.TestCase):
    def test_js_name_is_content_hash_and_referenced(self):
        html = (UI / "index.html").read_text()
        names = re.findall(r'/assets/(index-[A-Za-z0-9_-]+\.js)', html)
        self.assertEqual(len(names), 1)
        data = (UI / "assets" / names[0]).read_bytes()
        h = base64.urlsafe_b64encode(hashlib.sha256(data).digest())[:8].decode().replace("_", "x")
        self.assertEqual(names[0], "index-%s.js" % h)
        self.assertEqual([p.name for p in (UI / "assets").glob("*.js")], names)
if __name__ == "__main__":
    unittest.main()
