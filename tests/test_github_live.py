"""Real-evidence test for the GitHub connector (GitHub Workshop territory).

Opt-in: runs only with PCMCP_LIVE_TESTS=1. It reads the live public GitHub API twice,
once through the connector and once directly, and requires exact agreement on the
public counters. Traffic metrics are token-gated and not exercised here.
"""
import json, os, unittest

from pcmcp_swarm.analytics.connectors.github import GitHub
from pcmcp_swarm.analytics.connectors._http import get_json

REPO = "Missprincessish/PCMCP"
WANT = ["github.stars", "github.forks", "github.open_issues", "github.watchers",
        "github.releases", "github.release_asset_downloads"]


@unittest.skipUnless(os.environ.get("PCMCP_LIVE_TESTS") == "1", "live network test; set PCMCP_LIVE_TESTS=1")
class T(unittest.TestCase):
    def test_public_stats_match_direct_api(self):
        conn = {"id": "live-test", "type": "github", "params": {"repo": REPO}}
        samples = GitHub().collect(conn, WANT, {})
        got = {s["metric"]: s["value"] for s in samples}
        self.assertEqual(set(got), set(WANT), "every requested public metric must produce a sample")
        d = get_json(f"https://api.github.com/repos/{REPO}", {"X-GitHub-Api-Version": "2022-11-28"})
        self.assertEqual(got["github.stars"], float(d["stargazers_count"]))
        self.assertEqual(got["github.forks"], float(d["forks_count"]))
        self.assertEqual(got["github.open_issues"], float(d["open_issues_count"]))
        self.assertEqual(got["github.watchers"], float(d["subscribers_count"]))
        rel = get_json(f"https://api.github.com/repos/{REPO}/releases?per_page=100", {"X-GitHub-Api-Version": "2022-11-28"}, expect=list)
        pub = [r for r in rel if not r.get("draft")]
        self.assertLess(len(rel), 100, "single page assumed; extend the check if the repo ever passes 100 releases")
        self.assertEqual(got["github.releases"], float(len(pub)))
        dl = sum(a.get("download_count", 0) for r in pub for a in (r.get("assets") or []))
        self.assertEqual(got["github.release_asset_downloads"], float(dl))

    def test_traffic_metrics_skipped_without_token_with_warning(self):
        conn = {"id": "live-test", "type": "github", "params": {"repo": REPO}}
        ctx = {}
        samples = GitHub().collect(conn, ["github.traffic_clones_daily"], ctx)
        self.assertEqual(samples, [])
        self.assertTrue(any("token" in w for w in ctx.get("warnings", [])))


if __name__ == "__main__":
    unittest.main()
