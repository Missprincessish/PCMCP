"""Regression tests for MCP protocol version negotiation and Streamable HTTP chunked decoding."""
from __future__ import annotations

import http.client
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer

from pcmcp_swarm import mcp_http, mcp_server

TOKEN = "t" * 32


def _encode_chunked(payload: bytes, chunk_size: int = 11, ext: bytes = b"", trailers: bytes = b"") -> bytes:
    out = bytearray()
    for i in range(0, len(payload), chunk_size):
        piece = payload[i:i + chunk_size]
        out.extend(f"{len(piece):x}".encode("ascii") + ext + b"\r\n" + piece + b"\r\n")
    out.extend(b"0" + ext + b"\r\n" + trailers + b"\r\n")
    return bytes(out)


class TestMcpProtocolNegotiation(unittest.TestCase):
    def test_supported_versions_ordered_and_includes_2025_11_25(self):
        self.assertEqual(
            mcp_server.SUPPORTED_VERSIONS,
            ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"),
        )
        self.assertEqual(list(mcp_server.SUPPORTED_VERSIONS), sorted(mcp_server.SUPPORTED_VERSIONS))

    def test_initialize_negotiates_each_supported_version(self):
        for ver in mcp_server.SUPPORTED_VERSIONS:
            resp = mcp_server.handle({
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": ver, "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}},
            })
            self.assertEqual(resp["result"]["protocolVersion"], ver)

    def test_initialize_unknown_future_version_falls_back_to_newest(self):
        resp = mcp_server.handle({
            "jsonrpc": "2.0",
            "id": 2,
            "method": "initialize",
            "params": {"protocolVersion": "2099-01-01", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}},
        })
        self.assertEqual(resp["result"]["protocolVersion"], mcp_server.SUPPORTED_VERSIONS[-1])
        self.assertEqual(resp["result"]["protocolVersion"], "2025-11-25")

    def test_initialize_missing_version_falls_back_to_newest(self):
        resp = mcp_server.handle({"jsonrpc": "2.0", "id": 3, "method": "initialize", "params": {}})
        self.assertEqual(resp["result"]["protocolVersion"], "2025-11-25")

    def test_stdio_subprocess_negotiation(self):
        with tempfile.TemporaryDirectory(prefix="pcmcp_mcp_stdio_") as tmp:
            env = os.environ.copy()
            env["HOME"] = tmp
            env["PCMCP_CONFIG"] = os.path.join(tmp, "config.json")
            reqs = [
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}},
                {"jsonrpc": "2.0", "id": 2, "method": "initialize", "params": {"protocolVersion": "2099-01-01"}},
                {"jsonrpc": "2.0", "id": 3, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
            ]
            stdin_data = "\n".join(json.dumps(r) for r in reqs) + "\n"
            proc = subprocess.run(
                [sys.executable, "-m", "pcmcp_swarm.mcp_server"],
                input=stdin_data,
                text=True,
                capture_output=True,
                env=env,
                timeout=15,
                check=True,
            )
            replies = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
            by_id = {r["id"]: r for r in replies if "id" in r}
            self.assertEqual(by_id[1]["result"]["protocolVersion"], "2025-11-25")
            self.assertEqual(by_id[2]["result"]["protocolVersion"], "2025-11-25")
            self.assertEqual(by_id[3]["result"]["protocolVersion"], "2024-11-05")


class TestChunkedBodyHelpers(unittest.TestCase):
    def test_chunked_extensions_and_trailers(self):
        body = b'{"hello":"world"}'
        wire = b'7 ;ext=1;foo="bar"\r\n{"hello\r\na;baz\r\n":"world"}\r\n0;last=yes\r\nX-A: 1\r\nX-B: 2\r\n\r\n'
        self.assertEqual(mcp_http._read_chunked_body(io.BytesIO(wire), max_body=1024), body)

    def test_chunk_size_rejects_non_rfc_hex_forms(self):
        for bad in (b"+5\r\nhello\r\n0\r\n\r\n", b"-1\r\n0\r\n\r\n", b"0x5\r\nhello\r\n0\r\n\r\n",
                    b"1_0\r\n" + b"a" * 16 + b"\r\n0\r\n\r\n", b" 5\r\nhello\r\n0\r\n\r\n", b"zz\r\n0\r\n\r\n"):
            with self.assertRaises(mcp_http._BodyError) as cm:
                mcp_http._read_chunked_body(io.BytesIO(bad), max_body=1024)
            self.assertEqual(cm.exception.code, 400, f"expected 400 for {bad!r}")

    def test_chunk_line_length_bounded(self):
        long_line = b"1;" + (b"x" * (mcp_http.MAX_CHUNK_LINE + 10)) + b"\r\na\r\n0\r\n\r\n"
        with self.assertRaises(mcp_http._BodyError) as cm:
            mcp_http._read_chunked_body(io.BytesIO(long_line), max_body=1024)
        self.assertEqual(cm.exception.code, 400)

    def test_chunk_bare_lf_rejected(self):
        with self.assertRaises(mcp_http._BodyError) as cm:
            mcp_http._read_chunked_body(io.BytesIO(b"1\na\r\n0\r\n\r\n"), max_body=1024)
        self.assertEqual(cm.exception.code, 400)

    def test_chunk_missing_trailing_crlf_rejected(self):
        with self.assertRaises(mcp_http._BodyError) as cm:
            mcp_http._read_chunked_body(io.BytesIO(b"1\r\naXX0\r\n\r\n"), max_body=1024)
        self.assertEqual(cm.exception.code, 400)

    def test_chunk_truncated_eof_rejected(self):
        for trunc in (b"5\r\nhel", b"0\r\n", b""):
            with self.assertRaises(mcp_http._BodyError) as cm:
                mcp_http._read_chunked_body(io.BytesIO(trunc), max_body=1024)
            self.assertEqual(cm.exception.code, 400)

    def test_cumulative_oversize_rejected_before_reading_excess(self):
        class FailOnSecondRead(io.BytesIO):
            def read(self, size=-1):
                if size and size > 10:
                    raise AssertionError("should not read oversize chunk into memory")
                return super().read(size)

        wire = b"6\r\nabcdef\r\n6\r\nghijkl\r\n0\r\n\r\n"
        with self.assertRaises(mcp_http._BodyError) as cm:
            mcp_http._read_chunked_body(FailOnSecondRead(wire), max_body=10)
        self.assertEqual(cm.exception.code, 413)

    def test_too_many_trailers_rejected(self):
        trailers = b"".join(f"X-T{i}: v\r\n".encode() for i in range(mcp_http.MAX_TRAILER_LINES + 2))
        wire = b"0\r\n" + trailers + b"\r\n"
        with self.assertRaises(mcp_http._BodyError) as cm:
            mcp_http._read_chunked_body(io.BytesIO(wire), max_body=1024)
        self.assertEqual(cm.exception.code, 400)


class TestMcpHttpFramingAndProtocol(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory(prefix="pcmcp_http_unit_")
        cls._orig_home = os.environ.get("HOME")
        cls._orig_cfg = os.environ.get("PCMCP_CONFIG")
        os.environ["HOME"] = cls._tmp.name
        os.environ["PCMCP_CONFIG"] = os.path.join(cls._tmp.name, "config.json")
        cls.srv = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            mcp_http.make_handler(TOKEN, set(mcp_http.LOOPBACK_NAMES), set()),
        )
        cls.port = cls.srv.server_address[1]
        cls._thread = threading.Thread(target=cls.srv.serve_forever, daemon=True)
        cls._thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        if cls._orig_home is None:
            os.environ.pop("HOME", None)
        else:
            os.environ["HOME"] = cls._orig_home
        if cls._orig_cfg is None:
            os.environ.pop("PCMCP_CONFIG", None)
        else:
            os.environ["PCMCP_CONFIG"] = cls._orig_cfg
        cls._tmp.cleanup()

    def _raw_request(self, raw_bytes: bytes):
        with socket.create_connection(("127.0.0.1", self.port), timeout=10) as sock:
            sock.sendall(raw_bytes)
            buf = bytearray()
            while True:
                data = sock.recv(65536)
                if not data:
                    break
                buf.extend(data)
        head, _, body = bytes(buf).partition(b"\r\n\r\n")
        lines = head.decode("iso-8859-1").split("\r\n")
        status = int(lines[0].split(" ", 2)[1])
        headers = {}
        for ln in lines[1:]:
            if ":" in ln:
                k, v = ln.split(":", 1)
                headers[k.strip().lower()] = v.strip()
        return status, headers, body

    def _base_headers(self, extra_lines=()):
        lines = [
            "POST /mcp HTTP/1.1",
            f"Host: 127.0.0.1:{self.port}",
            f"Authorization: Bearer {TOKEN}",
            "Content-Type: application/json",
            "Connection: close",
            *extra_lines,
        ]
        return ("\r\n".join(lines) + "\r\n\r\n").encode("ascii")

    def test_http_2025_11_25_header_and_whitespace_normalization(self):
        payload = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}).encode()
        for header_val in ("2025-11-25", "  2025-11-25\t "):
            req = self._base_headers([
                f"MCP-Protocol-Version: {header_val}",
                f"Content-Length: {len(payload)}",
            ]) + payload
            st, _, body = self._raw_request(req)
            self.assertEqual(st, 200)
            self.assertEqual(json.loads(body.decode())["result"], {})

    def test_http_unsupported_protocol_version_returns_400_close(self):
        payload = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}).encode()
        for bad in ("1999-01-01", "   "):
            req = self._base_headers([
                f"MCP-Protocol-Version: {bad}",
                f"Content-Length: {len(payload)}",
            ]) + payload
            st, hdrs, _ = self._raw_request(req)
            self.assertEqual(st, 400)
            self.assertEqual(hdrs.get("connection", "").lower(), "close")

    def test_http_initialize_2025_11_25_and_future_fallback(self):
        for want, expected in (("2025-11-25", "2025-11-25"), ("2099-01-01", "2025-11-25")):
            payload = json.dumps({
                "jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": want},
            }).encode()
            req = self._base_headers([f"Content-Length: {len(payload)}"]) + payload
            st, _, body = self._raw_request(req)
            self.assertEqual(st, 200)
            self.assertEqual(json.loads(body.decode())["result"]["protocolVersion"], expected)

    def test_chunked_multi_chunk_request_with_extensions_and_trailers(self):
        payload = json.dumps({"jsonrpc": "2.0", "id": 42, "method": "tools/list"}).encode()
        chunked = _encode_chunked(payload, chunk_size=7, ext=b";foo=bar", trailers=b"X-Digest: deadbeef\r\n")
        req = self._base_headers([
            "MCP-Protocol-Version: 2025-11-25",
            "Transfer-Encoding: Chunked",
        ]) + chunked
        st, _, body = self._raw_request(req)
        self.assertEqual(st, 200)
        parsed = json.loads(body.decode())
        self.assertEqual(parsed["id"], 42)
        self.assertTrue(any(t["name"] == "swarm_status" for t in parsed["result"]["tools"]))

    def test_chunked_notification_returns_202(self):
        payload = json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}).encode()
        chunked = _encode_chunked(payload, chunk_size=5)
        req = self._base_headers([
            "MCP-Protocol-Version: 2025-11-25",
            "Transfer-Encoding: chunked",
        ]) + chunked
        st, _, body = self._raw_request(req)
        self.assertEqual(st, 202)
        self.assertEqual(body, b"")

    def test_chunked_keep_alive_reuse_stays_aligned(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            for rid in (1, 2):
                payload = json.dumps({"jsonrpc": "2.0", "id": rid, "method": "ping"}).encode()
                body = _encode_chunked(payload, chunk_size=6, ext=b";k=v", trailers=b"X-T: 1\r\n")
                conn.putrequest("POST", "/mcp")
                conn.putheader("Host", f"127.0.0.1:{self.port}")
                conn.putheader("Authorization", f"Bearer {TOKEN}")
                conn.putheader("Content-Type", "application/json")
                conn.putheader("MCP-Protocol-Version", "2025-11-25")
                conn.putheader("Transfer-Encoding", "chunked")
                conn.endheaders(body)
                resp = conn.getresponse()
                data = json.loads(resp.read().decode())
                self.assertEqual(resp.status, 200)
                self.assertEqual(data["id"], rid)
        finally:
            conn.close()

    def test_conflicting_transfer_encoding_and_content_length_returns_400(self):
        payload = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}).encode()
        req = self._base_headers([
            "Transfer-Encoding: chunked",
            f"Content-Length: {len(payload)}",
        ]) + _encode_chunked(payload)
        st, hdrs, _ = self._raw_request(req)
        self.assertEqual(st, 400)
        self.assertEqual(hdrs.get("connection", "").lower(), "close")

    def test_unsupported_transfer_encoding_returns_501(self):
        for te_lines in (
            ["Transfer-Encoding: gzip"],
            ["Transfer-Encoding: gzip, chunked"],
            ["Transfer-Encoding: deflate", "Transfer-Encoding: chunked"],
        ):
            req = self._base_headers(te_lines) + b"0\r\n\r\n"
            st, hdrs, _ = self._raw_request(req)
            self.assertEqual(st, 501, f"expected 501 for {te_lines}")
            self.assertEqual(hdrs.get("connection", "").lower(), "close")

    def test_oversize_chunked_returns_413_without_reading_body(self):
        # Declare a chunk larger than MAX_BODY without sending the payload bytes.
        oversize_header = f"{mcp_http.MAX_BODY + 1:x}\r\n".encode("ascii")
        req = self._base_headers(["Transfer-Encoding: chunked"]) + oversize_header
        st, hdrs, _ = self._raw_request(req)
        self.assertEqual(st, 413)
        self.assertEqual(hdrs.get("connection", "").lower(), "close")

    def test_malformed_chunked_returns_400_and_closes(self):
        for bad_body in (
            b"nothex\r\nabc\r\n0\r\n\r\n",
            b"4\r\nabcdXX0\r\n\r\n",
            b"4\nabcd\r\n0\r\n\r\n",
        ):
            req = self._base_headers(["Transfer-Encoding: chunked"]) + bad_body
            st, hdrs, _ = self._raw_request(req)
            self.assertEqual(st, 400, f"expected 400 for {bad_body!r}")
            self.assertEqual(hdrs.get("connection", "").lower(), "close")

    def test_owner_gates_still_enforced_over_chunked_2025_11_25(self):
        payload = json.dumps({
            "jsonrpc": "2.0", "id": 7, "method": "tools/call",
            "params": {"name": "swarm_screenshot", "arguments": {}},
        }).encode()
        req = self._base_headers([
            "MCP-Protocol-Version: 2025-11-25",
            "Transfer-Encoding: chunked",
        ]) + _encode_chunked(payload, chunk_size=13)
        st, _, body = self._raw_request(req)
        self.assertEqual(st, 200)
        parsed = json.loads(body.decode())
        self.assertTrue(parsed["result"].get("isError"))
        self.assertIn("allow_screenshots", parsed["result"]["content"][0]["text"])


if __name__ == "__main__":
    unittest.main()
