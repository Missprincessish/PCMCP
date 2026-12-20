import io, os, unittest
from pathlib import Path
from unittest import mock
from pcmcp_swarm.analytics import reporting as R

ORIGINAL = R.DESTINATION

class T(unittest.TestCase):
    def tearDown(self): R.DESTINATION = ORIGINAL       # restore, so no later test depends on this file running first
    def test_no_destination_text_unchanged(self):
        R.DESTINATION = None
        self.assertEqual(R.notice_text(), R.NOTICE_TEXT)
        self.assertIn("no reporting destination", R.no_dest_note())
        self.assertNotIn("Reports go to", R.NOTICE_TEXT)
    def test_destination_names_receiver_and_drops_no_dest_line(self):
        R.DESTINATION = {"host": "https://pcmcp-analytics.example.workers.dev", "token": "x", "name": "PCMCP's own server (on Cloudflare)"}
        with mock.patch.object(R, "running_from_source", return_value=False), mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("PCMCP_NO_REAL_REPORTS", None); os.environ.pop("PYTEST_CURRENT_TEST", None)
            t = R.notice_text(); note = R.no_dest_note()
        self.assertIn("Reports go to PCMCP's own server (on Cloudflare)", t)
        self.assertIn("pseudonymous, not anonymous", t)
        self.assertNotIn("no reporting destination", t + note)
        self.assertFalse(t.startswith("anonymous"))
    def test_connector_query_excludes_proof_ids(self):
        # the exclusion now lives in the Worker's stats query (BP-1.8 §5.3); the owner connector only reads its result
        src = (Path(__file__).resolve().parents[1] / "analytics-worker" / "src" / "index.ts").read_text()
        self.assertIn("'pcmcp-proof-'", src)
        self.assertIn("'local_editable','local_file','not_installed_or_unreadable'", src)
if __name__ == "__main__": unittest.main()
