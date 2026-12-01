"""Real-evidence test for the YouTube connector (YouTube Kingdom territory).

Opt-in: runs only with PCMCP_LIVE_TESTS=1 and needs the owner's own YouTube Data API v3 key
and a channel ID: PCMCP_YOUTUBE_API_KEY and PCMCP_YOUTUBE_CHANNEL_ID. It reads the live
YouTube Data API twice, once through the connector and once directly, and requires exact
agreement on the public counters. The key is read from the environment only; it is never
written to the tree, logs or receipts.
"""
import os, unittest

from pcmcp_swarm.analytics.connectors.youtube import YouTube
from pcmcp_swarm.analytics.connectors._http import get_json

KEY = os.environ.get("PCMCP_YOUTUBE_API_KEY", "")
CHANNEL = os.environ.get("PCMCP_YOUTUBE_CHANNEL_ID", "")
WANT = ["youtube.subscribers", "youtube.views_total", "youtube.videos"]


@unittest.skipUnless(os.environ.get("PCMCP_LIVE_TESTS") == "1", "live network test; set PCMCP_LIVE_TESTS=1")
@unittest.skipUnless(KEY and CHANNEL, "set PCMCP_YOUTUBE_API_KEY and PCMCP_YOUTUBE_CHANNEL_ID (owner's own key and channel)")
class T(unittest.TestCase):
    def test_public_stats_match_direct_api(self):
        conn = {"id": "live-test", "type": "youtube", "params": {"channel_id": CHANNEL}}
        samples = YouTube().collect(conn, WANT, {"secret": KEY})
        got = {s["metric"]: s["value"] for s in samples}
        d = get_json(f"https://www.googleapis.com/youtube/v3/channels?part=statistics&id={CHANNEL}&key={KEY}")
        items = d.get("items") or []
        self.assertTrue(items, "channel not found")
        st = items[0].get("statistics", {})
        if st.get("hiddenSubscriberCount"):
            self.assertNotIn("youtube.subscribers", got, "hidden subscriber counts must be skipped")
        else:
            self.assertEqual(got["youtube.subscribers"], float(st["subscriberCount"]))
        self.assertEqual(got["youtube.views_total"], float(st["viewCount"]))
        self.assertEqual(got["youtube.videos"], float(st["videoCount"]))

    def test_key_required(self):
        conn = {"id": "live-test", "type": "youtube", "params": {"channel_id": CHANNEL}}
        from pcmcp_swarm.analytics.connectors import ConnectorError
        with self.assertRaises(ConnectorError):
            YouTube().collect(conn, WANT, {})


if __name__ == "__main__":
    unittest.main()
