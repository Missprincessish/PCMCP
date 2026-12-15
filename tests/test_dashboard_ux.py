"""Regression tests for v1.5.0 dashboard visual, layout, and UX fixes."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UI_SRC = ROOT / "ui_src" / "src"
APP_TSX = UI_SRC / "App.tsx"
INDEX_CSS = UI_SRC / "index.css"
GAME_REAL_TSX = UI_SRC / "pcmcp" / "game-real.tsx"
SOURCES_TSX = UI_SRC / "pcmcp" / "sources.tsx"
SHIPPED_UI = ROOT / "pcmcp_swarm" / "analytics" / "ui"


class DashboardUxFixesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = APP_TSX.read_text(encoding="utf-8")
        cls.css = INDEX_CSS.read_text(encoding="utf-8")
        cls.game = GAME_REAL_TSX.read_text(encoding="utf-8")
        cls.sources = SOURCES_TSX.read_text(encoding="utf-8")

    def test_modal_disclaimer_only_for_simulated_modals(self):
        # Modal footer must gate simulated disclaimer on modal.simulated, not !modal.live.
        self.assertRegex(self.app, r"modal\.simulated\s*\?\s*['\"]Simulated demo data")
        self.assertIn("Local PCMCP controls. Nothing leaves this computer.", self.app)
        # Boss Inspect modal in SideQuest must pass live: true.
        self.assertRegex(self.game, r"openModal\(\{\s*live:\s*true,\s*eyebrow:\s*['\"]BOSS · REAL DATA['\"]")

    def test_weekly_report_auto_save_defaults_off(self):
        # Both WeeklyReport and Settings must default P.weekly to false (opt-in).
        self.assertGreaterEqual(len(re.findall(r"usePref\(\s*P\.weekly\s*,\s*false\s*\)", self.app)), 2)
        self.assertIsNone(re.search(r"usePref\(\s*P\.weekly\s*,\s*true\s*\)", self.app))

    def test_bell_notifications_are_clickable_buttons(self):
        m = re.search(r"function NotificationMenu\b.*?\n\}(?:\n|\Z)", self.app, re.S)
        self.assertIsNotNone(m, "NotificationMenu component not found")
        body = m.group(0)
        self.assertRegex(body, r'<button\s+type="button"\s+key=\{n\.id\}')
        self.assertIn("openModal(", body)
        self.assertIn("<EvidenceDetail", body)
        self.assertIn("close()", body)

    def test_privacy_cards_rendered_above_live_privacy_disclosure(self):
        m = re.search(r"function PrivacyDashboard\b.*?\n\}(?:\n|\Z)", self.app, re.S)
        self.assertIsNotNone(m, "PrivacyDashboard component not found")
        body = m.group(0)
        grid_pos = body.find('<div className="privacy-grid">')
        live_pos = body.find("<LivePrivacy />")
        self.assertGreater(grid_pos, -1)
        self.assertGreater(live_pos, -1)
        self.assertLess(grid_pos, live_pos, "Privacy toggle cards must appear above LivePrivacy disclosure")

    def test_overview_and_signal_center_hide_unimplemented_placeholders(self):
        for removed in ("Overall health", "Time saved", "Goals achieved", "OPPORTUNITIES", "UPCOMING GOAL"):
            self.assertNotIn(removed, self.app)
        # Goal progress removed from Overview widget defaults and WidgetLibrary.
        self.assertNotIn("['performance','resources','growth','goals']", self.app)
        self.assertNotIn("goals:'Goal progress'", self.app)
        # Duplicate LiveOverviewStrip removed from Overview (consolidated into summary-grid).
        self.assertNotIn("<LiveOverviewStrip />", self.app)

    def test_custom_dashboards_picker_wraps_and_preview_separates_metrics(self):
        self.assertRegex(self.css, r"\.dashboard-widget-picker\s*\{[^}]*flex-wrap:\s*wrap")
        self.assertIn('className="preview-metric"', self.app)
        self.assertRegex(self.css, r"\.custom-dashboard-preview\s+\.preview-metric\s*\{[^}]*flex-direction:\s*column")

    def test_watch_rules_remove_button_compact_row(self):
        self.assertRegex(self.css, r"\[data-live-rules\]\s+\.permission-row\s*\{[^}]*flex-direction:\s*row")
        self.assertRegex(
            self.css,
            r"\[data-live-rules\]\s+\.permission-row\s*>\s*button\.disconnect\s*\{[^}]*white-space:\s*nowrap",
        )

    def test_advertising_and_business_key_badges_nowrap(self):
        self.assertIn('className="key-badge"', self.sources)
        self.assertRegex(
            self.css,
            r"\.sources-page\s+\.connection-card\s+header\s+\.key-badge\s*\{[^}]*white-space:\s*nowrap",
        )

    def test_sidequest_responsive_and_bounded_multi_stream_quests(self):
        self.assertIn("qc-stream-list", self.game)
        self.assertIn("qc-stream-more", self.game)
        self.assertRegex(self.css, r"@media\s*\(max-width:\s*1099px\)\s*\{[^@]*\.game-shell\s*\{")
        self.assertRegex(self.css, r"@media\s*\(max-width:\s*767px\)\s*\{[^@]*\.game-shell\s*\{")

    def test_shipped_ui_has_single_js_and_css_asset(self):
        assets = SHIPPED_UI / "assets"
        js_files = list(assets.glob("*.js"))
        css_files = list(assets.glob("*.css"))
        self.assertEqual(len(js_files), 1, f"Expected 1 JS asset, found {js_files}")
        self.assertEqual(len(css_files), 1, f"Expected 1 CSS asset, found {css_files}")
        html = (SHIPPED_UI / "index.html").read_text(encoding="utf-8")
        self.assertIn(f"/assets/{js_files[0].name}", html)
        self.assertIn(f"/assets/{css_files[0].name}", html)


if __name__ == "__main__":
    unittest.main()
