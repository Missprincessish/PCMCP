"""MCP tools/list exposes all four MCP 2025-06-18 annotation hints on every tool."""
import unittest

from pcmcp_swarm import mcp_server

REQUIRED_HINT_KEYS = ("readOnlyHint", "idempotentHint", "destructiveHint", "openWorldHint")

EXPECTED_ANNOTATIONS = {
    "swarm_status": {"readOnlyHint": True, "idempotentHint": True, "destructiveHint": False, "openWorldHint": False},
    "swarm_plan_list": {"readOnlyHint": True, "idempotentHint": True, "destructiveHint": False, "openWorldHint": False},
    "swarm_plan_show": {"readOnlyHint": True, "idempotentHint": True, "destructiveHint": False, "openWorldHint": False},
    "swarm_scan": {"readOnlyHint": False, "idempotentHint": True, "destructiveHint": False, "openWorldHint": False},
    "swarm_execute": {"readOnlyHint": False, "idempotentHint": False, "destructiveHint": True, "openWorldHint": False},
    "swarm_undo": {"readOnlyHint": False, "idempotentHint": True, "destructiveHint": False, "openWorldHint": False},
    "swarm_approve": {"readOnlyHint": False, "idempotentHint": True, "destructiveHint": False, "openWorldHint": False},
    "swarm_screenshot": {"readOnlyHint": False, "idempotentHint": False, "destructiveHint": False, "openWorldHint": False},
    "analytics_summary": {"readOnlyHint": True, "idempotentHint": True, "destructiveHint": False, "openWorldHint": False},
    "analytics_changes": {"readOnlyHint": True, "idempotentHint": True, "destructiveHint": False, "openWorldHint": False},
    "swarm_meter": {"readOnlyHint": True, "idempotentHint": True, "destructiveHint": False, "openWorldHint": False},
}


class McpToolAnnotationsTests(unittest.TestCase):
    def test_initialize_2025_06_18_and_tools_list_annotations(self):
        init_resp = mcp_server.handle({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "1.0"}},
        })
        self.assertIsNotNone(init_resp)
        self.assertEqual(init_resp["result"]["protocolVersion"], "2025-06-18")

        list_resp = mcp_server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        self.assertIsNotNone(list_resp)
        tools = list_resp["result"]["tools"]
        by_name = {tool["name"]: tool for tool in tools}
        self.assertEqual(len(tools), len(EXPECTED_ANNOTATIONS))
        self.assertEqual(set(by_name.keys()), set(EXPECTED_ANNOTATIONS.keys()))

        for name, expected in EXPECTED_ANNOTATIONS.items():
            ann = by_name[name].get("annotations")
            self.assertIsInstance(ann, dict, msg=f"{name} missing annotations dict")
            self.assertEqual(set(ann.keys()), set(REQUIRED_HINT_KEYS), msg=f"{name} annotation keys mismatch")
            for key in REQUIRED_HINT_KEYS:
                self.assertIs(type(ann[key]), bool, msg=f"{name}.{key} must be a bool")
            self.assertEqual(ann, expected, msg=f"{name} annotations mismatch")

    def test_initialize_2024_11_05_backward_compatible_tools_list(self):
        init_resp = mcp_server.handle({
            "jsonrpc": "2.0",
            "id": 10,
            "method": "initialize",
            "params": {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "legacy", "version": "1.0"}},
        })
        self.assertEqual(init_resp["result"]["protocolVersion"], "2024-11-05")
        list_resp = mcp_server.handle({"jsonrpc": "2.0", "id": 11, "method": "tools/list", "params": {}})
        self.assertEqual(len(list_resp["result"]["tools"]), len(EXPECTED_ANNOTATIONS))


if __name__ == "__main__":
    unittest.main()
