import unittest
from pcmcp_swarm.analytics import update
from pcmcp_swarm.analytics.connectors import ConnectorError


class T(unittest.TestCase):
    def setUp(self):
        update._cache.clear(); self.calls = []

    def fake(self, v):
        def f(url, timeout=0):
            self.calls.append(url); return {"info": {"version": v}}
        return f

    def test_newer_is_reported_with_notes_link(self):
        update._fetch = self.fake("1.4.1")
        r = update.check("1.4.0")
        self.assertTrue(r["newer"]); self.assertEqual(r["latest"], "1.4.1")
        self.assertTrue(r["notes_url"].endswith("/releases/tag/v1.4.1"))

    def test_same_or_older_is_not_newer(self):
        for latest in ("1.4.0", "1.3.9"):
            update._cache.clear(); update._fetch = self.fake(latest)
            r = update.check("1.4.0"); self.assertFalse(r["newer"]); self.assertIsNone(r["notes_url"])

    def test_numeric_not_text_compare(self):
        update._fetch = self.fake("1.4.10"); self.assertTrue(update.check("1.4.9")["newer"])

    def test_odd_versions_never_offered(self):
        update._fetch = self.fake("2.0.0rc1"); self.assertFalse(update.check("1.4.0")["newer"])

    def test_cached_for_six_hours(self):
        update._fetch = self.fake("1.4.1"); update.check("1.4.0"); update.check("1.4.0")
        self.assertEqual(len(self.calls), 1)

    def test_only_pypi_url_and_no_data_sent(self):
        update._fetch = self.fake("1.4.1"); update.check("1.4.0")
        self.assertEqual(self.calls, ["https://pypi.org/pypi/pcmcp/json"])

    def test_failure_is_honest_not_a_fake_answer(self):
        def boom(url, timeout=0): raise ConnectorError("could not reach pypi.org: URLError")
        update._fetch = boom; r = update.check("1.4.0")
        self.assertFalse(r["newer"]); self.assertIn("could not reach", r["error"])

    def tearDown(self):
        from pcmcp_swarm.analytics.connectors._http import get_json
        update._fetch = get_json
if __name__ == "__main__":
    unittest.main()
