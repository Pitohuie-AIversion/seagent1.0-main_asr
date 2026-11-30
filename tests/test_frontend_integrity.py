"""
tests/test_frontend_integrity.py - Unit test to verify frontend assets integrity across decoupled HTML, JS, and CSS files.
"""

import unittest
from pathlib import Path
import re

class TestFrontendIntegrity(unittest.TestCase):
    def setUp(self):
        self.root_dir = Path(__file__).resolve().parent.parent
        self.html_path = self.root_dir / "frontend" / "index.html"
        self.js_path = self.root_dir / "frontend" / "js" / "index.js"
        self.css_path = self.root_dir / "frontend" / "css" / "index.css"

        self.assertTrue(self.html_path.exists(), "frontend/index.html does not exist!")
        self.assertTrue(self.js_path.exists(), "frontend/js/index.js does not exist!")
        self.assertTrue(self.css_path.exists(), "frontend/css/index.css does not exist!")

        with open(self.html_path, "r", encoding="utf-8") as f:
            self.html_content = f.read()
        with open(self.js_path, "r", encoding="utf-8") as f:
            self.js_content = f.read()
        with open(self.css_path, "r", encoding="utf-8") as f:
            self.css_content = f.read()

    def test_critical_dom_ids(self):
        """Assert that all interactive elements and metrics placeholders in frontend/index.html have expected IDs."""
        required_ids = [
            "messages",
            "messageInput",
            "voiceBtn",
            "asrPanel",
            "sendBtn",
            "resetBtn",
            "simulatedTimeDisplay",
            "timePicker",
            "setTimeBtn",
            "taskInfo",
            "collectedFields",
            "missingFields",
            "resultCard",
            "finalJson",
            "historyBtn",
            "historyList",
            "langSelect",
            "audioWaveformWrapper"
        ]
        
        for element_id in required_ids:
            pattern = rf'id=["\']{element_id}["\']'
            self.assertTrue(
                re.search(pattern, self.html_content) is not None,
                f"Missing critical DOM element with ID: '{element_id}' in frontend/index.html!"
            )

    def test_translation_dictionary_structure(self):
        """Verify that the translation configurations in frontend/js/index.js contain required keys in ZH and EN."""
        i18n_match = re.search(r'const I18N = (\{.*?\n\s*\};)', self.js_content, re.DOTALL)
        self.assertIsNotNone(i18n_match, "Could not locate I18N translation object inside frontend/js/index.js!")
        
        i18n_block = i18n_match.group(1)
        
        self.assertIn("zh:", i18n_block, "ZH translation language is missing in I18N dictionary!")
        self.assertIn("en:", i18n_block, "EN translation language is missing in I18N dictionary!")
        
        expected_keys = [
            "title", "subtitle", "simtime", "setBtn", "curtask", 
            "collected", "missing", "finaljson", "history", "resetBtn",
            "inputPlaceholder", "voiceBtn", "voiceStop", "sendBtn"
        ]
        
        for k in expected_keys:
            self.assertIn(k, i18n_block, f"Required translation key '{k}' is missing in I18N dictionary!")

    def test_no_legacy_emojis_in_titles(self):
        """Assert that raw legacy emojis are removed from headers in JS I18N, SVGs exist in HTML, and CSS classes exist in CSS."""
        forbidden_emojis = ["⏱️", "📋", "✅", "❓", "📄", "📜", "📡", "🌊", "🛠️"]
        
        i18n_match = re.search(r'const I18N = (\{.*?\n\s*\};)', self.js_content, re.DOTALL)
        self.assertIsNotNone(
            i18n_match,
            "Could not locate I18N translation object inside frontend/js/index.js!",
        )
        i18n_block = i18n_match.group(1)
        header_keys = [
            "simtime", "curtask", "collected", "missing", "finaljson", "history"
        ]
        for key in header_keys:
            matches = re.findall(rf'{key}:\s*["\'](.*?)["\']', i18n_block)
            for val in matches:
                for emoji in forbidden_emojis:
                    self.assertNotIn(
                        emoji, val,
                        f"Header translation key '{key}' value '{val}' still contains legacy emoji '{emoji}'!"
                    )

        # Verify SVGs are present in HTML
        self.assertTrue("<svg" in self.html_content, "frontend/index.html is missing high-tech inline SVG tags!")
        # Verify CSS class definition exists in CSS file
        self.assertTrue(".tech-icon" in self.css_content, "frontend/css/index.css is missing '.tech-icon' CSS class definition!")

    def test_html_tag_matching(self):
        """Basic check to ensure core structural tags match in frontend/index.html."""
        self.assertTrue(self.html_content.strip().startswith("<!DOCTYPE html>"), "frontend/index.html must start with <!DOCTYPE html>")
        self.assertIn("</html>", self.html_content, "frontend/index.html is missing closing </html> tag")
        self.assertIn("</head>", self.html_content, "frontend/index.html is missing closing </head> tag")
        self.assertIn("</body>", self.html_content, "frontend/index.html is missing closing </body> tag")
        self.assertIn("</script>", self.html_content, "frontend/index.html is missing closing </script> tag")

    def test_estimated_task_id_preview_contract(self):
        """Assert static contract for task_id_preview rendering in frontend/js/index.js."""
        self.assertIn("data.task_id_preview", self.js_content)
        self.assertIn("officialTaskId", self.js_content)
        self.assertIn("previewTaskId", self.js_content)
        self.assertIn("预计", self.js_content)
        self.assertIn("Estimated", self.js_content)
        self.assertIn("const taskIdStr = officialTaskId || previewTaskId;", self.js_content)

    def test_option_chips_are_for_current_list_fields(self):
        """Option chips should render any currently asked list field with explicit allowed values."""
        self.assertIn("function renderOptionChips(uiState)", self.js_content)
        render_block_match = re.search(
            r"function renderOptionChips\(uiState\) \{(.*?)\n    async function updateSimulatedTime",
            self.js_content,
            re.DOTALL,
        )
        self.assertIsNotNone(render_block_match)
        render_block = render_block_match.group(1)
        self.assertIn("listSlotsWithAllowed", render_block)
        self.assertIn("listSelectionCompleted", render_block)
        self.assertIn("const schemaType = s.schema_type || s.type", render_block)
        self.assertIn("schemaType === 'list'", render_block)
        self.assertIn("s.status === 'valid'", render_block)
        self.assertIn("Array.isArray(s.value)", render_block)
        self.assertIn("s.value.length > 0", render_block)
        self.assertIn("!listSelectionCompleted", render_block)
        self.assertNotIn("missingSlotsWithAllowed", render_block)
        self.assertNotIn("s.status === 'missing'", render_block)
        self.assertNotIn("s.status === 'candidate'", render_block)
        self.assertIn("sendMessage(fieldSelectionText)", self.js_content)
        self.assertNotIn("handleSend(", render_block)
        self.assertIn("selectedValues", self.js_content)
        self.assertIn("option-chip-confirm-btn", self.js_content)

    def test_hot_reload_events_are_polled_and_refresh_session_state(self):
        """Frontend should silently refresh UI state when backend hot reload events arrive."""
        self.assertIn("/api/dev/reload-events?after=", self.js_content)
        self.assertIn("async function refreshSessionStateAfterReload()", self.js_content)
        self.assertIn("function removeReloadNotificationBubbles()", self.js_content)
        self.assertIn("function startReloadEventPolling()", self.js_content)
        self.assertIn("setInterval(pollReloadEvents, 2000)", self.js_content)
        self.assertIn("/api/session/state?session_id=", self.js_content)
        self.assertIn("refresh_constraints=1", self.js_content)
        self.assertIn("await refreshSessionStateAfterReload()", self.js_content)
        self.assertIn("removeReloadNotificationBubbles()", self.js_content)
        self.assertIn("检测到文件更新", self.js_content)
        self.assertIn("File update detected", self.js_content)
        self.assertNotIn("function formatReloadEventMessage", self.js_content)
        self.assertNotIn("formatReloadEventMessage(event)", self.js_content)

    def test_option_chip_confirmation_names_the_selected_field(self):
        """Option chip submissions should carry field intent, not a bare value list."""
        self.assertIn("const fieldSelectionText", self.js_content)
        self.assertIn("`确认选择${labelText}：${selectedList.join('、')}`", self.js_content)
        self.assertIn("sendMessage(fieldSelectionText)", self.js_content)

    def test_payload_replacement_sections_are_labeled(self):
        """Mechanical arm and end effector payload sections represent replacement choices."""
        self.assertIn("机械臂（替换）", self.js_content)
        self.assertIn("末端执行器（替换）", self.js_content)

    def test_no_arm_disabled_card_integrity(self):
        """Verify CSS disabled classes and JS no-arm indicator logic exist."""
        self.assertIn(".payload-group-card.disabled", self.css_content, "Missing .payload-group-card.disabled rule in frontend/css/index.css!")
        self.assertIn(".badge-disabled", self.css_content, "Missing .badge-disabled rule in frontend/css/index.css!")
        self.assertIn("isDisabledNoArm", self.js_content, "Missing isDisabledNoArm check in frontend/js/index.js!")
        self.assertIn("本型号无机械臂", self.js_content, "Missing '本型号无机械臂' text in frontend/js/index.js!")

    def test_language_pref_include_order(self):
        """Verify language-pref.js is loaded before theme-toggle.js on both pages and dashLangSelect exists."""
        from pathlib import Path
        root = Path(__file__).resolve().parents[1]
        index_html = (root / "frontend" / "index.html").read_text(encoding="utf-8")
        dash_html = (root / "frontend" / "ros2_dashboard.html").read_text(encoding="utf-8")
        pref_js = (root / "frontend" / "js" / "language-pref.js").read_text(encoding="utf-8")

        for name, html in (("index.html", index_html), ("ros2_dashboard.html", dash_html)):
            pref_idx = html.find("language-pref.js")
            theme_idx = html.find("theme-toggle.js")
            self.assertNotEqual(pref_idx, -1, f"Missing language-pref.js in {name}")
            self.assertNotEqual(theme_idx, -1, f"Missing theme-toggle.js in {name}")
            self.assertLess(pref_idx, theme_idx, f"language-pref.js must be loaded before theme-toggle.js in {name}")

        self.assertIn('id="dashLangSelect"', dash_html)
        self.assertIn("SEAgentLanguage", pref_js)

if __name__ == "__main__":
    unittest.main()
