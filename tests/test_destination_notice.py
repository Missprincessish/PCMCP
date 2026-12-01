import io, unittest
from pcmcp_swarm.analytics import reporting as R

class T(unittest.TestCase):
    def tearDown(self): R.DESTINATION = None
    def test_no_destination_text_unchanged(self):
        R.DESTINATION = None
        self.assertEqual(R.notice_text(), R.NOTICE_TEXT)
        self.assertIn("no reporting destination", R.no_dest_note())
        self.assertNotIn("Reports go to", R.NOTICE_TEXT)
    def test_destination_names_receiver_and_drops_no_dest_line(self):
        R.DESTINATION = {"host": "https://us.i.posthog.com", "token": "x", "name": "PostHog (US cloud)"}
        t = R.notice_text()
        self.assertIn("Reports go to PostHog (US cloud)", t)
        self.assertIn("pseudonymous, not anonymous", t)
        self.assertNotIn("no reporting destination", t + R.no_dest_note())
        self.assertFalse(t.startswith("anonymous"))
    def test_connector_query_excludes_proof_ids(self):
        import inspect
        from pcmcp_swarm.analytics.connectors import posthog
        self.assertIn("startsWith(distinct_id", inspect.getsource(posthog))
if __name__ == "__main__": unittest.main()
