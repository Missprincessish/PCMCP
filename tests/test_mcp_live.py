"""Real-evidence test for the MCP connector (the "Other MCPs" path that AI Arena and future
territories use): runs the OFFICIAL MCP reference server (@modelcontextprotocol/server-everything)
as a real third-party stdio server and checks handshake, tool discovery, read-only enforcement and
numeric extraction end to end. The server's data is simulated by the server itself by design; what
this test proves is the connector path against a real server, not in-repo fakes.

Opt-in: PCMCP_LIVE_TESTS=1. Needs npx and network access for the one-time package fetch.
"""
import os, shutil, unittest

from pcmcp_swarm.analytics.connectors import ConnectorError
from pcmcp_swarm.analytics.connectors.mcp_client import McpServer

ARGV = ["npx", "-y", "@modelcontextprotocol/server-everything", "stdio"]
WANT = ["mcp.ref_temperature", "mcp.ref_humidity"]


def conn(tool="get-structured-content", arguments=None, mappings=None):
    return {"id": "live-test", "type": "mcp",
            "params": {"argv": ARGV, "tool": tool, "arguments": arguments or {"locationType": "city", "location": "Chicago"},
                       "mappings": mappings or [{"metric": "mcp.ref_temperature", "path": "temperature", "unit": "F"},
                                                {"metric": "mcp.ref_humidity", "path": "humidity", "unit": "%"}]}}


@unittest.skipUnless(os.environ.get("PCMCP_LIVE_TESTS") == "1", "live network test; set PCMCP_LIVE_TESTS=1")
@unittest.skipUnless(shutil.which("npx"), "needs npx to launch the reference server")
class T(unittest.TestCase):
    def test_real_server_handshake_and_numeric_extraction(self):
        samples = McpServer().collect(conn(), WANT, {})
        got = {s["metric"]: s for s in samples}
        self.assertEqual(set(got), set(WANT), "every mapped metric must produce a sample")
        for s in samples:
            self.assertIsInstance(s["value"], (int, float)); self.assertNotIsInstance(s["value"], bool)
            self.assertEqual(s["source"], "mcp")

    def test_non_readonly_tool_refused_on_real_server(self):
        with self.assertRaises(ConnectorError) as cm:
            McpServer().collect(conn(tool="gzip-file-as-resource", arguments={"path": "x"},
                                     mappings=[{"metric": "mcp.x", "path": "x"}]), ["mcp.x"], {})
        self.assertIn("read-only", str(cm.exception))

    def test_unknown_tool_rejected_on_real_server(self):
        with self.assertRaises(ConnectorError) as cm:
            McpServer().collect(conn(tool="no-such-tool"), WANT, {})
        self.assertIn("no tool named", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
