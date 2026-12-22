import base64
import hashlib
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UI = ROOT / "pcmcp_swarm" / "analytics" / "ui"
INSTALL_SCRIPT = ROOT / "scripts" / "install_ui.py"


def _expected_js_name(js_bytes: bytes) -> str:
    h = base64.urlsafe_b64encode(hashlib.sha256(js_bytes).digest())[:8].decode().replace("_", "x")
    return f"index-{h}.js"


class T(unittest.TestCase):
    def test_js_name_is_content_hash_and_referenced(self):
        html = (UI / "index.html").read_text()
        names = re.findall(r'/assets/(index-[A-Za-z0-9_-]+\.js)', html)
        self.assertEqual(len(names), 1)
        data = (UI / "assets" / names[0]).read_bytes()
        h = base64.urlsafe_b64encode(hashlib.sha256(data).digest())[:8].decode().replace("_", "x")
        self.assertEqual(names[0], "index-%s.js" % h)
        self.assertEqual([p.name for p in (UI / "assets").glob("*.js")], names)


class TestInstallUiCheckMode(unittest.TestCase):
    def _create_fixture(self, tmp_path: Path):
        scripts_dir = tmp_path / "scripts"
        dist_assets = tmp_path / "ui_src" / "dist" / "assets"
        ui_dir = tmp_path / "pcmcp_swarm" / "analytics" / "ui"
        ui_assets = ui_dir / "assets"
        scripts_dir.mkdir(parents=True)
        dist_assets.mkdir(parents=True)
        ui_assets.mkdir(parents=True)

        script_copy = scripts_dir / "install_ui.py"
        shutil.copy2(INSTALL_SCRIPT, script_copy)

        js_bytes = b"console.log('pcmcp dashboard');\n"
        css_bytes = b"body { color: #111; }\n"
        css_name = "index-CSSHASH1.css"
        expected_js = _expected_js_name(js_bytes)

        dist_html = (
            '<!doctype html><html><head>'
            f'<script type="module" src="/assets/index-RAWBUILD.js"></script>'
            f'<link rel="stylesheet" href="/assets/{css_name}">'
            '</head><body><div id="root"></div></body></html>\n'
        )
        ui_html = dist_html.replace("/assets/index-RAWBUILD.js", f"/assets/{expected_js}")

        (dist_assets / "index-RAWBUILD.js").write_bytes(js_bytes)
        (dist_assets / css_name).write_bytes(css_bytes)
        (tmp_path / "ui_src" / "dist" / "index.html").write_text(dist_html, encoding="utf-8")

        extras = {
            "favicon.png": b"\x89PNG\r\nfavicon",
            "pcmcp-official-logo.png": b"\x89PNG\r\nlogo",
            "robots.txt": b"User-agent: *\nDisallow:\n",
        }
        for fname, content in extras.items():
            (tmp_path / "ui_src" / "dist" / fname).write_bytes(content)
            (ui_dir / fname).write_bytes(content)

        (ui_assets / expected_js).write_bytes(js_bytes)
        (ui_assets / css_name).write_bytes(css_bytes)
        (ui_dir / "index.html").write_text(ui_html, encoding="utf-8")

        return script_copy, ui_dir, expected_js, css_name

    def _snapshot(self, directory: Path) -> dict[str, bytes]:
        if not directory.exists():
            return {}
        return {
            str(p.relative_to(directory)): p.read_bytes()
            for p in sorted(directory.rglob("*"))
            if p.is_file()
        }

    def _run_check(self, script_path: Path):
        return subprocess.run(
            [sys.executable, str(script_path), "--check", "--no-build"],
            capture_output=True,
            text=True,
        )

    def test_matching_bundle_passes_without_side_effects(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            script_copy, ui_dir, _, _ = self._create_fixture(tmp_path)
            before = self._snapshot(ui_dir)

            res = self._run_check(script_copy)

            self.assertEqual(res.returncode, 0, msg=res.stderr + res.stdout)
            self.assertEqual(self._snapshot(ui_dir), before)
            self.assertFalse((tmp_path / "TRASH").exists())

    def test_drifted_js_bytes_fails_without_modifying_ui_or_trash(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            script_copy, ui_dir, expected_js, _ = self._create_fixture(tmp_path)
            (ui_dir / "assets" / expected_js).write_bytes(b"console.log('stale');\n")
            before = self._snapshot(ui_dir)

            res = self._run_check(script_copy)
            output = res.stdout + res.stderr

            self.assertNotEqual(res.returncode, 0)
            self.assertIn(f"assets/{expected_js}", output)
            self.assertIn("python3 scripts/install_ui.py", output)
            self.assertEqual(self._snapshot(ui_dir), before)
            self.assertFalse((tmp_path / "TRASH").exists())

    def test_drifted_css_bytes_fails_without_modifying_ui_or_trash(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            script_copy, ui_dir, _, css_name = self._create_fixture(tmp_path)
            (ui_dir / "assets" / css_name).write_bytes(b"body { color: #fff; }\n")
            before = self._snapshot(ui_dir)

            res = self._run_check(script_copy)
            output = res.stdout + res.stderr

            self.assertNotEqual(res.returncode, 0)
            self.assertIn(f"assets/{css_name}", output)
            self.assertIn("python3 scripts/install_ui.py", output)
            self.assertEqual(self._snapshot(ui_dir), before)
            self.assertFalse((tmp_path / "TRASH").exists())

    def test_drifted_index_html_fails_without_modifying_ui_or_trash(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            script_copy, ui_dir, _, _ = self._create_fixture(tmp_path)
            (ui_dir / "index.html").write_text("<html>stale</html>", encoding="utf-8")
            before = self._snapshot(ui_dir)

            res = self._run_check(script_copy)
            output = res.stdout + res.stderr

            self.assertNotEqual(res.returncode, 0)
            self.assertIn("index.html", output)
            self.assertIn("python3 scripts/install_ui.py", output)
            self.assertEqual(self._snapshot(ui_dir), before)
            self.assertFalse((tmp_path / "TRASH").exists())

    def test_missing_static_asset_fails_without_modifying_ui_or_trash(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            script_copy, ui_dir, _, _ = self._create_fixture(tmp_path)
            (ui_dir / "favicon.png").unlink()
            before = self._snapshot(ui_dir)

            res = self._run_check(script_copy)
            output = res.stdout + res.stderr

            self.assertNotEqual(res.returncode, 0)
            self.assertIn("favicon.png", output)
            self.assertIn("python3 scripts/install_ui.py", output)
            self.assertEqual(self._snapshot(ui_dir), before)
            self.assertFalse((tmp_path / "TRASH").exists())

    def test_stale_file_in_ui_assets_fails_without_modifying_ui_or_trash(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            script_copy, ui_dir, _, _ = self._create_fixture(tmp_path)
            (ui_dir / "assets" / "index-STALE123.js").write_bytes(b"old bundle")
            before = self._snapshot(ui_dir)

            res = self._run_check(script_copy)
            output = res.stdout + res.stderr

            self.assertNotEqual(res.returncode, 0)
            self.assertIn("assets/index-STALE123.js", output)
            self.assertIn("python3 scripts/install_ui.py", output)
            self.assertEqual(self._snapshot(ui_dir), before)
            self.assertFalse((tmp_path / "TRASH").exists())

    def test_missing_dist_fails_fast_with_clear_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            script_copy, ui_dir, _, _ = self._create_fixture(tmp_path)
            shutil.rmtree(tmp_path / "ui_src" / "dist")
            before = self._snapshot(ui_dir)

            res = self._run_check(script_copy)
            output = res.stdout + res.stderr

            self.assertNotEqual(res.returncode, 0)
            self.assertNotIn("StopIteration", output)
            self.assertIn("dist", output)
            self.assertEqual(self._snapshot(ui_dir), before)
            self.assertFalse((tmp_path / "TRASH").exists())


if __name__ == "__main__":
    unittest.main()
