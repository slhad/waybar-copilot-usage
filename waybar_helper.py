#!/usr/bin/env python3
from __future__ import annotations

import argparse
import shutil
import time
from pathlib import Path

MODULE_MARKER_BEGIN = "// BEGIN waybar-copilot-usage"
MODULE_MARKER_END = "// END waybar-copilot-usage"
STYLE_MARKER_BEGIN = "/* BEGIN waybar-copilot-usage */"
STYLE_MARKER_END = "/* END waybar-copilot-usage */"

DEFAULT_CONFIG = Path("~/.config/waybar/config.jsonc").expanduser()
DEFAULT_STYLE = Path("~/.config/waybar/style.css").expanduser()
DEFAULT_SCRIPT = Path("~/.local/bin/copilot-usage").expanduser()
DEFAULT_SIGNAL = 12


def backup_path(path: Path) -> Path:
    timestamp = int(time.time())
    return path.with_name(f"{path.name}.waybar-copilot-usage.bak.{timestamp}")


def write_backup(path: Path) -> Path:
    target = backup_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, target)
    return target


def latest_backup(path: Path) -> Path | None:
    matches = sorted(path.parent.glob(f"{path.name}.waybar-copilot-usage.bak.*"))
    return matches[-1] if matches else None


def module_block(script_path: Path, signal: int) -> str:
    return (
        f'{MODULE_MARKER_BEGIN}\n'
        '  "custom/copilot-usage": {\n'
        '    "exec-if": "/usr/bin/sh -lc \'test -f \\\"$HOME/.local/share/opencode/auth.json\\\" || test -f \\\"$HOME/.config/opencode/copilot-quota-token.json\\\"\'",\n'
        f'    "exec": "{script_path} --waybar --format \'{{icon_styled}} {{percent_used}}% {{time_icon}} {{days_left}}d\'",\n'
        '    "return-type": "json",\n'
        f'    "on-click": "{script_path} --clear-cache && /usr/bin/pkill -RTMIN+{signal} waybar",\n'
        f'    "signal": {signal},\n'
        '    "interval": 300\n'
        "  }\n"
        f"{MODULE_MARKER_END}\n"
    )


def style_block() -> str:
    return (
        f"{STYLE_MARKER_BEGIN}\n"
        "#custom-copilot-usage {\n"
        "  padding: 0 8px;\n"
        "  margin: 0 4px;\n"
        "  border-radius: 4px;\n"
        "  background: transparent;\n"
        "}\n\n"
        "#custom-copilot-usage:hover {\n"
        "  background: rgba(37, 194, 245, 0.15);\n"
        "}\n\n"
        "#custom-copilot-usage.critical {\n"
        "  color: #ff5555;\n"
        "  background: rgba(255, 85, 85, 0.1);\n"
        "}\n"
        f"{STYLE_MARKER_END}\n"
    )


def strip_marked_block(text: str, start_marker: str, end_marker: str) -> str:
    start = text.find(start_marker)
    if start == -1:
        return text
    end = text.find(end_marker, start)
    if end == -1:
        raise ValueError(f"Found {start_marker} without matching {end_marker}")
    end += len(end_marker)
    while end < len(text) and text[end] in "\r\n":
        end += 1
    return text[:start].rstrip() + "\n" + text[end:].lstrip("\r\n")


def insert_module_block(text: str, block: str) -> str:
    if MODULE_MARKER_BEGIN in text:
        return text
    stripped = text.rstrip()
    if not stripped.endswith("}"):
        raise ValueError("Waybar config must be a JSONC object ending with '}'")
    insert_at = stripped.rfind("}")
    prefix = stripped[:insert_at].rstrip()
    needs_comma = not prefix.endswith("{")
    new_text = prefix
    if needs_comma:
        new_text += ",\n"
    else:
        new_text += "\n"
    new_text += block
    new_text += "}\n"
    return new_text


def append_style_block(text: str, block: str) -> str:
    if STYLE_MARKER_BEGIN in text:
        return text
    if text and not text.endswith("\n"):
        text += "\n"
    if text:
        text += "\n"
    return text + block


def ensure_parent(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)


def setup_files(config_path: Path, style_path: Path, script_path: Path, signal: int) -> list[Path]:
    ensure_parent(config_path)
    ensure_parent(style_path)
    if not config_path.exists():
        config_path.write_text("{\n}\n")
    if not style_path.exists():
        style_path.write_text("")

    config_before = config_path.read_text()
    style_before = style_path.read_text()
    config_after = insert_module_block(config_before, module_block(script_path, signal))
    style_after = append_style_block(style_before, style_block())

    backups: list[Path] = []
    if config_after != config_before:
        backups.append(write_backup(config_path))
        config_path.write_text(config_after)
    if style_after != style_before:
        backups.append(write_backup(style_path))
        style_path.write_text(style_after)
    return backups


def cleanup_files(config_path: Path, style_path: Path) -> list[Path]:
    backups: list[Path] = []
    if config_path.exists():
        before = config_path.read_text()
        after = strip_marked_block(before, MODULE_MARKER_BEGIN, MODULE_MARKER_END)
        if after != before:
            backups.append(write_backup(config_path))
            config_path.write_text(after)
    if style_path.exists():
        before = style_path.read_text()
        after = strip_marked_block(before, STYLE_MARKER_BEGIN, STYLE_MARKER_END)
        if after != before:
            backups.append(write_backup(style_path))
            style_path.write_text(after)
    return backups


def restore_files(config_path: Path, style_path: Path) -> list[Path]:
    restored: list[Path] = []
    for path in (config_path, style_path):
        backup = latest_backup(path)
        if backup is None:
            continue
        shutil.copy2(backup, path)
        restored.append(backup)
    return restored


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Install or remove a Copilot Waybar module snippet.")
    parser.add_argument("command", choices=["setup", "cleanup", "restore", "print-snippets"])
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--style", type=Path, default=DEFAULT_STYLE)
    parser.add_argument("--script-path", type=Path, default=DEFAULT_SCRIPT)
    parser.add_argument("--signal", type=int, default=DEFAULT_SIGNAL)
    return parser


def main() -> int:
    args = build_parser().parse_args()
    if args.command == "print-snippets":
        print(module_block(args.script_path, args.signal).rstrip())
        print()
        print(style_block().rstrip())
        return 0
    if args.command == "setup":
        backups = setup_files(args.config, args.style, args.script_path, args.signal)
        print(f"Setup complete. Backups: {', '.join(str(path) for path in backups) if backups else 'none'}")
        return 0
    if args.command == "cleanup":
        backups = cleanup_files(args.config, args.style)
        print(f"Cleanup complete. Backups: {', '.join(str(path) for path in backups) if backups else 'none'}")
        return 0
    restored = restore_files(args.config, args.style)
    print(f"Restore complete. Used: {', '.join(str(path) for path in restored) if restored else 'none'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
