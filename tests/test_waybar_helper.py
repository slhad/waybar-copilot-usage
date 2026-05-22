from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import waybar_helper


class WaybarHelperTests(unittest.TestCase):
    def test_insert_module_block_adds_signal_and_exec_if(self) -> None:
        text = "{\n}\n"
        block = waybar_helper.module_block(Path("/tmp/copilot_usage.py"), 12)

        updated = waybar_helper.insert_module_block(text, block)

        self.assertIn('"signal": 12', updated)
        self.assertIn('"exec-if":', updated)
        self.assertIn(waybar_helper.MODULE_MARKER_BEGIN, updated)

    def test_append_style_block_is_idempotent(self) -> None:
        block = waybar_helper.style_block()
        once = waybar_helper.append_style_block("", block)
        twice = waybar_helper.append_style_block(once, block)

        self.assertEqual(once, twice)

    def test_setup_and_cleanup_files_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config = Path(temp_dir) / "config.jsonc"
            style = Path(temp_dir) / "style.css"
            config.write_text("{\n}\n")
            style.write_text("")

            with patch("time.time", return_value=1234567890):
                backups = waybar_helper.setup_files(config, style, Path("/tmp/copilot_usage.py"), 12)

            self.assertEqual(len(backups), 2)
            self.assertIn(waybar_helper.MODULE_MARKER_BEGIN, config.read_text())
            self.assertIn(waybar_helper.STYLE_MARKER_BEGIN, style.read_text())

            with patch("time.time", return_value=1234567891):
                cleanup_backups = waybar_helper.cleanup_files(config, style)

            self.assertEqual(len(cleanup_backups), 2)
            self.assertNotIn(waybar_helper.MODULE_MARKER_BEGIN, config.read_text())
            self.assertNotIn(waybar_helper.STYLE_MARKER_BEGIN, style.read_text())

    def test_restore_files_uses_latest_backup(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config = Path(temp_dir) / "config.jsonc"
            style = Path(temp_dir) / "style.css"
            config.write_text("new-config\n")
            style.write_text("new-style\n")

            config_backup = config.with_name("config.jsonc.waybar-copilot-usage.bak.1")
            style_backup = style.with_name("style.css.waybar-copilot-usage.bak.2")
            config_backup.write_text("old-config\n")
            style_backup.write_text("old-style\n")

            restored = waybar_helper.restore_files(config, style)

            self.assertEqual(len(restored), 2)
            self.assertEqual(config.read_text(), "old-config\n")
            self.assertEqual(style.read_text(), "old-style\n")


if __name__ == "__main__":
    unittest.main()
