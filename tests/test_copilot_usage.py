from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import copilot_usage


class CopilotUsageTests(unittest.TestCase):
    def test_summarize_internal_snapshot(self) -> None:
        payload = {
            "copilot_plan": "business",
            "quota_reset_date_utc": "2026-06-01T00:00:00Z",
            "quota_snapshots": {
                "premium_interactions": {
                    "entitlement": 300,
                    "remaining": 173,
                    "percent_remaining": 57.7,
                    "unlimited": False,
                }
            },
        }

        summary = copilot_usage.summarize_internal(payload, "OpenCode auth")

        self.assertEqual(summary.plan, "business")
        self.assertEqual(summary.remaining, 173)
        self.assertEqual(summary.entitlement, 300)
        self.assertEqual(summary.percent_left, 57)
        self.assertEqual(summary.used, 127)
        self.assertFalse(summary.unlimited)

    def test_summarize_internal_quota_shape(self) -> None:
        payload = {
            "quota": {
                "used": 12,
                "limit": 300,
                "reset_at": "2026-02-01T00:00:00.000Z",
            }
        }

        summary = copilot_usage.summarize_internal(payload, "OpenCode auth")

        self.assertEqual(summary.remaining, 288)
        self.assertEqual(summary.entitlement, 300)
        self.assertEqual(summary.percent_left, 96)
        self.assertEqual(summary.used, 12)

    def test_summarize_internal_preserves_negative_percent(self) -> None:
        payload = {
            "quota_reset_date_utc": "2026-05-01T00:00:00.000Z",
            "quota_snapshots": {
                "premium_interactions": {
                    "entitlement": 300,
                    "remaining": -60,
                    "percent_remaining": -20,
                    "unlimited": False,
                }
            },
        }

        summary = copilot_usage.summarize_internal(payload, "OpenCode auth")

        self.assertEqual(summary.percent_left, -20)
        self.assertEqual(summary.used, 360)
        self.assertEqual(summary.overage, 60)

    def test_runtime_dirs_follow_xdg(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            env = {
                "XDG_DATA_HOME": f"{temp_dir}/data",
                "XDG_CONFIG_HOME": f"{temp_dir}/config",
                "XDG_CACHE_HOME": f"{temp_dir}/cache",
                "XDG_STATE_HOME": f"{temp_dir}/state",
            }
            with patch.dict("os.environ", env, clear=False):
                runtime = copilot_usage.opencode_runtime_dirs()

        self.assertEqual(runtime.data_dir, Path(temp_dir) / "data/opencode")
        self.assertEqual(runtime.config_dir, Path(temp_dir) / "config/opencode")
        self.assertEqual(runtime.cache_dir, Path(temp_dir) / "cache/opencode")
        self.assertEqual(runtime.state_dir, Path(temp_dir) / "state/opencode")

    def test_load_managed_config_from_xdg(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config_dir = Path(temp_dir) / "config/opencode"
            config_dir.mkdir(parents=True)
            config_path = config_dir / "copilot-quota-token.json"
            config_path.write_text(
                json.dumps(
                    {
                        "token": "github_pat_123",
                        "tier": "business",
                        "organization": "acme-corp",
                        "username": "alice",
                    }
                )
            )
            with patch.dict("os.environ", {"XDG_CONFIG_HOME": str(Path(temp_dir) / "config")}, clear=False):
                runtime = copilot_usage.opencode_runtime_dirs()
                managed = copilot_usage.load_managed_config(runtime)

        self.assertIsNotNone(managed)
        assert managed is not None
        self.assertEqual(managed.tier, "business")
        self.assertEqual(managed.organization, "acme-corp")
        self.assertEqual(managed.username, "alice")

    def test_merge_history_note_reports_trend(self) -> None:
        summary = copilot_usage.CopilotSummary(
            source="opencode",
            source_label="OpenCode OAuth",
            auth_source="OpenCode auth",
            plan="business",
            percent_left=57,
            remaining=173,
            entitlement=300,
            used=127,
            days_left=14,
            reset="2026-06-01T00:00:00.000Z",
            unlimited=False,
            scope_note="Personal Copilot quota from /copilot_internal/user",
            history_note="",
            cache_note="Live fetch",
            overage=0,
        )
        cache_entry = copilot_usage.CacheEntry(
            saved_at="2026-05-18T10:00:00+00:00",
            summary=summary,
            history=[
                {
                    "timestamp": "2026-05-18T10:00:00+00:00",
                    "percent_left": 60,
                    "remaining": 180,
                    "entitlement": 300,
                    "used": 120,
                    "reset": "2026-06-01T00:00:00.000Z",
                    "source": "opencode",
                    "plan": "business",
                    "overage": 0,
                }
            ],
        )

        with patch("copilot_usage.now_utc", return_value=copilot_usage.parse_iso_datetime("2026-05-18T11:00:00+00:00")):
            merged = copilot_usage.merge_history_note(summary, cache_entry)

        self.assertIn("Trend:", merged.history_note)
        self.assertIn("down", merged.history_note)

    def test_save_and_load_cache_entry_round_trip(self) -> None:
        summary = copilot_usage.CopilotSummary(
            source="opencode",
            source_label="OpenCode OAuth",
            auth_source="OpenCode auth",
            plan="business",
            percent_left=57,
            remaining=173,
            entitlement=300,
            used=127,
            days_left=14,
            reset="2026-06-01T00:00:00.000Z",
            unlimited=False,
            scope_note="Personal Copilot quota from /copilot_internal/user",
            history_note="Stable since 1h ago",
            cache_note="Live fetch",
            overage=0,
        )

        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "cache.json"
            with patch("copilot_usage.now_utc", return_value=copilot_usage.parse_iso_datetime("2026-05-18T12:00:00+00:00")):
                copilot_usage.save_cache_entry(path, summary, [copilot_usage.history_row(summary)])
            loaded = copilot_usage.load_cache_entry(path)

        self.assertIsNotNone(loaded)
        assert loaded is not None
        self.assertEqual(loaded.summary.percent_left, 57)
        self.assertEqual(len(loaded.history), 1)

    def test_safe_format_rejects_unknown_key(self) -> None:
        with self.assertRaises(copilot_usage.CopilotUsageError):
            copilot_usage.safe_format("{missing}", {"icon": "x"})

    def test_format_data_exposes_percent_used(self) -> None:
        summary = copilot_usage.CopilotSummary(
            source="opencode",
            source_label="OpenCode OAuth",
            auth_source="OpenCode auth",
            plan="business",
            percent_left=57,
            remaining=173,
            entitlement=300,
            used=127,
            days_left=15,
            reset="2026-06-01T00:00:00.000Z",
            unlimited=False,
            scope_note="Personal Copilot quota from /copilot_internal/user",
            history_note="Stable since 5m ago",
            cache_note="Cache hit",
            overage=0,
        )

        data = copilot_usage.format_data(summary)

        self.assertEqual(data["percent_left"], "57")
        self.assertEqual(data["percent_used"], "42")


if __name__ == "__main__":
    unittest.main()
