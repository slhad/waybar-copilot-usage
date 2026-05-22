#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

COPILOT_INTERNAL_USER_URL = "https://api.github.com/copilot_internal/user"
GITHUB_API_VERSION = "2026-03-10"
DEFAULT_PRODUCT = "Copilot"
DEFAULT_TEXT_FORMAT = "{icon} {percent_used}% {days_left}d"
DEFAULT_TOOLTIP_FORMAT = (
    "GitHub Copilot\n"
    "Source: {source_label}\n"
    "Plan: {plan}\n"
    "Left: {percent_left}%\n"
    "Remaining: {remaining}/{entitlement}\n"
    "Reset: {reset}\n"
    "{scope_note}\n"
    "{history_note}"
)
DEFAULT_CACHE_TTL_SECONDS = 300
DEFAULT_STALE_CACHE_MAX_AGE_SECONDS = 86400
MAX_HISTORY_ENTRIES = 24
FALLBACK_HOME = str(Path.home())


@dataclass
class RuntimeDirs:
    data_dir: Path
    config_dir: Path
    cache_dir: Path
    state_dir: Path
    data_candidates: list[Path]
    config_candidates: list[Path]
    cache_candidates: list[Path]
    state_candidates: list[Path]


@dataclass
class ManagedConfig:
    path: Path
    token: str
    tier: str
    organization: str | None = None
    enterprise: str | None = None
    username: str | None = None
    product: str | None = None
    model: str | None = None


@dataclass
class CopilotSummary:
    source: str
    source_label: str
    auth_source: str
    plan: str
    percent_left: int
    remaining: int
    entitlement: int
    used: int
    days_left: int
    reset: str
    unlimited: bool
    scope_note: str
    history_note: str
    cache_note: str
    overage: int


@dataclass
class CacheEntry:
    saved_at: str
    summary: CopilotSummary
    history: list[dict[str, Any]]


class CopilotUsageError(RuntimeError):
    pass


def read_json_file(path: Path) -> Any:
    return json.loads(path.read_text())


def write_json_file(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def parse_iso_datetime(value: str) -> datetime | None:
    text = value.strip()
    if not text:
        return None
    try:
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        if len(text) == 10:
            return datetime.fromisoformat(text + "T00:00:00+00:00")
        parsed = datetime.fromisoformat(text)
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except ValueError:
        return None


def seconds_between(now: datetime, then: datetime) -> int:
    return max(0, int((now - then).total_seconds()))


def days_until(reset: str) -> int:
    parsed = parse_iso_datetime(reset)
    if parsed is None:
        return 0
    return max(0, (parsed.date() - now_utc().date()).days)


def compact_duration(seconds: int) -> str:
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m"
    if seconds < 86400:
        return f"{seconds // 3600}h"
    return f"{seconds // 86400}d"


def dedupe_paths(paths: list[Path]) -> list[Path]:
    seen: set[str] = set()
    output: list[Path] = []
    for path in paths:
        key = str(path)
        if key in seen:
            continue
        seen.add(key)
        output.append(path)
    return output


def xdg_base(env_key: str, fallback: str) -> Path:
    value = os.environ.get(env_key, "").strip()
    return Path(value) if value else Path(FALLBACK_HOME) / fallback


def opencode_runtime_dirs() -> RuntimeDirs:
    home = Path(FALLBACK_HOME)
    data_base = xdg_base("XDG_DATA_HOME", ".local/share")
    config_base = xdg_base("XDG_CONFIG_HOME", ".config")
    cache_base = xdg_base("XDG_CACHE_HOME", ".cache")
    state_base = xdg_base("XDG_STATE_HOME", ".local/state")

    primary = RuntimeDirs(
        data_dir=data_base / "opencode",
        config_dir=Path(os.environ.get("OPENCODE_CONFIG_DIR", "").strip() or config_base / "opencode"),
        cache_dir=cache_base / "opencode",
        state_dir=state_base / "opencode",
        data_candidates=[],
        config_candidates=[],
        cache_candidates=[],
        state_candidates=[],
    )

    primary.data_candidates = dedupe_paths(
        [
            primary.data_dir,
            home / ".local/share/opencode",
        ]
    )
    primary.config_candidates = dedupe_paths(
        [
            primary.config_dir,
            config_base / "opencode",
            home / ".config/opencode",
        ]
    )
    primary.cache_candidates = dedupe_paths(
        [
            primary.cache_dir,
            home / ".cache/opencode",
        ]
    )
    primary.state_candidates = dedupe_paths(
        [
            primary.state_dir,
            home / ".local/state/opencode",
        ]
    )
    return primary


def app_cache_path() -> Path:
    cache_base = xdg_base("XDG_CACHE_HOME", ".cache")
    return cache_base / "waybar-copilot-usage" / "cache.json"


def clear_app_cache() -> Path:
    path = app_cache_path()
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    return path


def opencode_auth_paths(runtime: RuntimeDirs) -> list[Path]:
    return [candidate / "auth.json" for candidate in runtime.data_candidates]


def managed_config_paths(runtime: RuntimeDirs) -> list[Path]:
    override = os.environ.get("COPILOT_QUOTA_TOKEN_PATH", "").strip()
    candidates: list[Path] = []
    if override:
        candidates.append(Path(override))
    candidates.extend(candidate / "copilot-quota-token.json" for candidate in runtime.config_candidates)
    return dedupe_paths(candidates)


def locate_existing_path(paths: list[Path]) -> Path | None:
    for path in paths:
        if path.exists():
            return path
    return None


def load_opencode_auth(runtime: RuntimeDirs) -> tuple[dict[str, Any], Path]:
    errors: list[str] = []
    for path in opencode_auth_paths(runtime):
        try:
            return read_json_file(path), path
        except FileNotFoundError:
            continue
        except json.JSONDecodeError as exc:
            errors.append(f"{path}: invalid JSON ({exc})")
    joined = "; ".join(errors)
    if joined:
        raise CopilotUsageError(f"Unable to read OpenCode auth.json cleanly: {joined}")
    raise CopilotUsageError(
        "OpenCode auth file not found. Checked: "
        + ", ".join(str(path) for path in opencode_auth_paths(runtime))
    )


def load_opencode_copilot_access_token(runtime: RuntimeDirs) -> tuple[str, str]:
    data, path = load_opencode_auth(runtime)
    keys = [
        "github-copilot",
        "copilot",
        "copilot-chat",
        "github-copilot-chat",
    ]
    entry = None
    entry_key = None
    for key in keys:
        candidate = data.get(key)
        if isinstance(candidate, dict):
            entry = candidate
            entry_key = key
            break
    if entry is None or entry_key is None:
        raise CopilotUsageError("No Copilot OAuth entry found in OpenCode auth.json")
    token = str(entry.get("access") or "").strip()
    if not token:
        raise CopilotUsageError("Copilot OAuth entry is present but missing an access token")
    return token, f"OpenCode auth ({entry_key}) at {path}"


def load_managed_config(runtime: RuntimeDirs) -> ManagedConfig | None:
    found = locate_existing_path(managed_config_paths(runtime))
    if found is None:
        return None
    try:
        payload = read_json_file(found)
    except json.JSONDecodeError as exc:
        raise CopilotUsageError(f"Invalid copilot-quota-token.json at {found}: {exc}") from exc

    token = str(payload.get("token") or "").strip()
    tier = str(payload.get("tier") or "").strip().lower()
    organization = str(payload.get("organization") or "").strip() or None
    enterprise = str(payload.get("enterprise") or "").strip() or None
    username = str(payload.get("username") or payload.get("user") or "").strip() or None
    product = str(payload.get("product") or "").strip() or None
    model = str(payload.get("model") or "").strip() or None

    if not token:
        raise CopilotUsageError(f'Invalid copilot-quota-token.json at {found}: missing "token"')
    if tier not in {"business", "enterprise", "user"}:
        raise CopilotUsageError(
            f'Invalid copilot-quota-token.json at {found}: "tier" must be business, enterprise, or user'
        )
    if tier == "business" and not organization:
        raise CopilotUsageError(
            f'Invalid copilot-quota-token.json at {found}: business tier needs "organization"'
        )
    if tier == "enterprise" and not enterprise:
        raise CopilotUsageError(
            f'Invalid copilot-quota-token.json at {found}: enterprise tier needs "enterprise"'
        )

    return ManagedConfig(
        path=found,
        token=token,
        tier=tier,
        organization=organization,
        enterprise=enterprise,
        username=username,
        product=product,
        model=model,
    )


def try_load_managed_config(runtime: RuntimeDirs) -> tuple[ManagedConfig | None, str | None]:
    try:
        return load_managed_config(runtime), None
    except Exception as exc:
        return None, str(exc)


def fetch_json(url: str, headers: dict[str, str], timeout: int = 15) -> dict[str, Any]:
    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace").strip()
        detail = body or exc.reason
        raise CopilotUsageError(f"GitHub API error {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise CopilotUsageError(f"Network error: {exc.reason}") from exc


def fetch_copilot_internal_user(token: str) -> dict[str, Any]:
    return fetch_json(
        COPILOT_INTERNAL_USER_URL,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "User-Agent": "waybar-copilot-usage",
        },
    )


def gh_login() -> str:
    proc = subprocess.run(
        ["gh", "api", "user", "--jq", ".login"],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        stderr = proc.stderr.strip() or proc.stdout.strip()
        raise CopilotUsageError(stderr or "Unable to resolve GitHub login via gh")
    login = proc.stdout.strip()
    if not login:
        raise CopilotUsageError("GitHub login is empty")
    return login


def run_gh_json(args: list[str]) -> Any:
    proc = subprocess.run(
        ["gh", "api", "-H", f"X-GitHub-Api-Version: {GITHUB_API_VERSION}", *args],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        stderr = proc.stderr.strip() or proc.stdout.strip()
        raise CopilotUsageError(stderr or "GitHub CLI API call failed")
    return json.loads(proc.stdout)


def billing_query_pairs(args: argparse.Namespace, managed: ManagedConfig | None) -> list[tuple[str, str]]:
    product = managed.product if managed and managed.product else args.product
    model = managed.model if managed and managed.model else args.model
    pairs: list[tuple[str, str]] = []
    if args.year is not None:
        pairs.append(("year", str(args.year)))
    if args.month is not None:
        pairs.append(("month", str(args.month)))
    if args.day is not None:
        pairs.append(("day", str(args.day)))
    if model:
        pairs.append(("model", model))
    if product:
        pairs.append(("product", product))
    if args.scope in {"org", "enterprise"} and args.user:
        pairs.append(("user", args.user))
    if args.scope == "enterprise" and args.org:
        pairs.append(("organization", args.org))
    return pairs


def endpoint_for_scope(scope: str, username: str | None, org: str | None, enterprise: str | None) -> str:
    if scope == "user":
        return f"/users/{username or gh_login()}/settings/billing/premium_request/usage"
    if scope == "org":
        if not org:
            raise CopilotUsageError("--org is required for org billing scope")
        return f"/organizations/{org}/settings/billing/premium_request/usage"
    if scope == "enterprise":
        if not enterprise:
            raise CopilotUsageError("--enterprise is required for enterprise billing scope")
        return f"/enterprises/{enterprise}/settings/billing/premium_request/usage"
    raise CopilotUsageError(f"Unsupported scope: {scope}")


def fetch_billing_usage_via_gh(args: argparse.Namespace) -> dict[str, Any]:
    endpoint = endpoint_for_scope(args.scope, args.username, args.org, args.enterprise)
    query = [f"-f{key}={value}" for key, value in billing_query_pairs(args, None)]
    return run_gh_json([endpoint, *query])


def managed_scope_and_query(managed: ManagedConfig) -> tuple[str, str, list[tuple[str, str]]]:
    if managed.tier == "business":
        endpoint = f"/organizations/{managed.organization}/settings/billing/premium_request/usage"
        pairs: list[tuple[str, str]] = [("product", managed.product or DEFAULT_PRODUCT)]
        if managed.username:
            pairs.append(("user", managed.username))
        if managed.model:
            pairs.append(("model", managed.model))
        return "org", endpoint, pairs
    if managed.tier == "enterprise":
        endpoint = f"/enterprises/{managed.enterprise}/settings/billing/premium_request/usage"
        pairs = [("product", managed.product or DEFAULT_PRODUCT)]
        if managed.organization:
            pairs.append(("organization", managed.organization))
        if managed.username:
            pairs.append(("user", managed.username))
        if managed.model:
            pairs.append(("model", managed.model))
        return "enterprise", endpoint, pairs
    username = managed.username or gh_login()
    endpoint = f"/users/{username}/settings/billing/premium_request/usage"
    pairs = [("product", managed.product or DEFAULT_PRODUCT)]
    if managed.model:
        pairs.append(("model", managed.model))
    return "user", endpoint, pairs


def fetch_billing_usage_via_managed_config(managed: ManagedConfig) -> dict[str, Any]:
    _, endpoint, pairs = managed_scope_and_query(managed)
    url = "https://api.github.com" + endpoint
    if pairs:
        url += "?" + urllib.parse.urlencode(pairs)
    return fetch_json(
        url,
        headers={
            "Authorization": f"Bearer {managed.token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": GITHUB_API_VERSION,
            "User-Agent": "waybar-copilot-usage",
        },
    )


def normalize_internal_quota(payload: dict[str, Any]) -> tuple[int, int, int, bool, str]:
    quota = payload.get("quota") or {}
    premium = ((payload.get("quota_snapshots") or {}).get("premium_interactions") or {})

    entitlement = premium.get("entitlement", quota.get("limit", 0))
    remaining = premium.get("remaining", premium.get("quota_remaining", None))
    reset = (
        premium.get("quota_reset_at")
        or payload.get("quota_reset_date_utc")
        or payload.get("quota_reset_date")
        or quota.get("reset_at")
        or "unknown"
    )
    unlimited = bool(premium.get("unlimited", False))

    entitlement_int = int(float(entitlement or 0))
    if remaining is None and "used" in quota and entitlement_int:
        remaining = entitlement_int - int(float(quota.get("used") or 0))
    remaining_int = int(float(remaining or 0))

    explicit_percent = premium.get("percent_remaining")
    if explicit_percent is not None:
        percent_left = int(float(explicit_percent))
    elif unlimited:
        percent_left = 100
    elif entitlement_int > 0:
        percent_left = int((remaining_int / entitlement_int) * 100)
    else:
        percent_left = 0

    return remaining_int, entitlement_int, percent_left, unlimited, str(reset)


def summarize_internal(payload: dict[str, Any], auth_source: str) -> CopilotSummary:
    remaining, entitlement, percent_left, unlimited, reset = normalize_internal_quota(payload)
    used = max(0, entitlement - remaining) if entitlement else max(0, int(float((payload.get("quota") or {}).get("used", 0) or 0)))
    overage = max(0, used - entitlement) if entitlement else 0

    return CopilotSummary(
        source="opencode",
        source_label="OpenCode OAuth",
        auth_source=auth_source,
        plan=str(payload.get("copilot_plan") or payload.get("access_type_sku") or "unknown"),
        percent_left=percent_left,
        remaining=remaining,
        entitlement=entitlement,
        used=used,
        days_left=days_until(reset),
        reset=reset,
        unlimited=unlimited,
        scope_note="Personal Copilot quota from /copilot_internal/user",
        history_note="Recent trend unavailable yet",
        cache_note="Live fetch",
        overage=overage,
    )


def summarize_billing(
    payload: dict[str, Any],
    scope: str,
    scope_label: str,
    auth_source: str,
) -> CopilotSummary:
    usage_items = payload.get("usageItems") or []
    premium_items = [
        item
        for item in usage_items
        if "premium" in str(item.get("sku") or "").lower()
    ]
    used = sum(int(float(item.get("grossQuantity", item.get("netQuantity", 0)) or 0)) for item in premium_items)

    return CopilotSummary(
        source=scope,
        source_label=scope_label,
        auth_source=auth_source,
        plan="managed",
        percent_left=0,
        remaining=0,
        entitlement=0,
        used=used,
        days_left=0,
        reset="usage-only",
        unlimited=False,
        scope_note=(
            f"{scope_label} via billing API. Public billing endpoints expose period usage totals, "
            f"not remaining quota percentages. Used this period: {used}"
        ),
        history_note="Recent trend unavailable for billing-only mode",
        cache_note="Live fetch",
        overage=0,
    )


def history_row(summary: CopilotSummary) -> dict[str, Any]:
    return {
        "timestamp": now_utc().isoformat(),
        "percent_left": summary.percent_left,
        "remaining": summary.remaining,
        "entitlement": summary.entitlement,
        "used": summary.used,
        "reset": summary.reset,
        "source": summary.source,
        "plan": summary.plan,
        "overage": summary.overage,
    }


def load_cache_entry(path: Path) -> CacheEntry | None:
    if not path.exists():
        return None
    try:
        payload = read_json_file(path)
        summary = CopilotSummary(**payload["summary"])
        history = payload.get("history") or []
        saved_at = str(payload.get("saved_at") or "")
        if not saved_at:
            return None
        return CacheEntry(saved_at=saved_at, summary=summary, history=history)
    except Exception:
        return None


def save_cache_entry(path: Path, summary: CopilotSummary, history: list[dict[str, Any]]) -> None:
    payload = {
        "saved_at": now_utc().isoformat(),
        "summary": asdict(summary),
        "history": history[-MAX_HISTORY_ENTRIES:],
    }
    write_json_file(path, payload)


def age_seconds_from_iso(value: str) -> int | None:
    parsed = parse_iso_datetime(value)
    if parsed is None:
        return None
    return seconds_between(now_utc(), parsed)


def merge_history_note(summary: CopilotSummary, cache_entry: CacheEntry | None) -> CopilotSummary:
    history = list(cache_entry.history) if cache_entry else []
    previous = history[-1] if history else None

    if summary.overage > 0:
        summary.history_note = f"Overage: {summary.overage} over included quota"
        return summary

    if previous is None or previous.get("source") != summary.source:
        summary.history_note = "Recent trend unavailable yet"
        return summary

    prev_percent = int(previous.get("percent_left", summary.percent_left))
    prev_remaining = int(previous.get("remaining", summary.remaining))
    prev_timestamp = str(previous.get("timestamp") or "")
    delta_percent = summary.percent_left - prev_percent
    delta_remaining = summary.remaining - prev_remaining
    age = age_seconds_from_iso(prev_timestamp)
    age_text = compact_duration(age) if age is not None else "previous check"

    if delta_percent == 0 and delta_remaining == 0:
        summary.history_note = f"Stable since {age_text} ago"
    else:
        direction = "up" if delta_percent > 0 or delta_remaining > 0 else "down"
        summary.history_note = (
            f"Trend: {abs(delta_percent)} pts, {abs(delta_remaining)} req {direction} since {age_text} ago"
        )
    return summary


def cache_history_with(summary: CopilotSummary, cache_entry: CacheEntry | None) -> list[dict[str, Any]]:
    history = list(cache_entry.history) if cache_entry else []
    history.append(history_row(summary))
    return history[-MAX_HISTORY_ENTRIES:]


def format_data(summary: CopilotSummary) -> dict[str, str]:
    icon_plain = ""
    time_icon_plain = "󰥔"
    icon_styled = "<span color=\"#25c2f5\"></span>"
    time_icon_styled = "<span color=\"#25c2f5\">󰥔</span>"
    if summary.entitlement > 0:
        percent_used = int((summary.used / summary.entitlement) * 100)
    else:
        percent_used = max(0, 100 - summary.percent_left)
    return {
        "icon": icon_plain,
        "icon_plain": icon_plain,
        "icon_styled": icon_styled,
        "source": summary.source,
        "source_label": summary.source_label,
        "auth_source": summary.auth_source,
        "plan": summary.plan,
        "percent_left": str(summary.percent_left),
        "percent_used": str(percent_used),
        "remaining": str(summary.remaining),
        "entitlement": str(summary.entitlement),
        "used": str(summary.used),
        "days_left": str(summary.days_left),
        "reset": summary.reset,
        "scope_note": summary.scope_note,
        "history_note": summary.history_note,
        "cache_note": summary.cache_note,
        "overage": str(summary.overage),
        "time_icon": time_icon_styled,
        "time_icon_plain": time_icon_plain,
        "time_icon_styled": time_icon_styled,
    }


def safe_format(template: str, data: dict[str, str]) -> str:
    try:
        return template.format(**data)
    except KeyError as exc:
        raise CopilotUsageError(f"Unknown format key: {exc.args[0]}") from exc


def waybar_class(summary: CopilotSummary) -> str:
    if summary.unlimited:
        return "copilot-unlimited"
    if summary.percent_left < 0 or summary.overage > 0:
        return "copilot-over"
    if summary.percent_left >= 60:
        return "copilot-low"
    if summary.percent_left >= 25:
        return "copilot-mid"
    return "copilot-high"


def print_waybar_error(message: str) -> None:
    print(
        json.dumps(
            {
                "text": "<span foreground='#ff5555'> Copilot Err</span>",
                "tooltip": f"GitHub Copilot usage error\n{message}",
                "class": "critical",
            }
        )
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    parser.add_argument("--waybar", action="store_true", help="Emit JSON for Waybar custom module.")
    parser.add_argument("--clear-cache", action="store_true", help="Delete the local cache file and exit.")
    parser.add_argument(
        "--diagnostics",
        action="store_true",
        help="Emit diagnostics JSON including path discovery and source selection.",
    )
    parser.add_argument(
        "--source",
        choices=["auto", "opencode", "billing"],
        default="auto",
        help="Quota source. auto tries managed config, then OpenCode auth, then gh billing.",
    )
    parser.add_argument(
        "--scope",
        choices=["user", "org", "enterprise"],
        default="user",
        help="Billing scope when gh billing is used.",
    )
    parser.add_argument("--username", help="GitHub username for user billing scope.")
    parser.add_argument("--org", help="Organization slug for org billing scope or enterprise filter.")
    parser.add_argument("--enterprise", help="Enterprise slug for enterprise billing scope.")
    parser.add_argument("--user", help="Optional user filter for org or enterprise billing scope.")
    parser.add_argument("--year", type=int)
    parser.add_argument("--month", type=int)
    parser.add_argument("--day", type=int)
    parser.add_argument("--model")
    parser.add_argument("--product", default=DEFAULT_PRODUCT)
    parser.add_argument("--format", default=DEFAULT_TEXT_FORMAT)
    parser.add_argument("--tooltip-format", default=DEFAULT_TOOLTIP_FORMAT)
    parser.add_argument("--cache-ttl", type=int, default=DEFAULT_CACHE_TTL_SECONDS)
    parser.add_argument("--stale-cache-max-age", type=int, default=DEFAULT_STALE_CACHE_MAX_AGE_SECONDS)
    parser.add_argument("--no-cache", action="store_true", help="Disable reading and writing the local cache.")
    return parser


def summary_from_cache(cache_entry: CacheEntry, note: str) -> CopilotSummary:
    summary = cache_entry.summary
    summary.cache_note = note
    summary.history_note = summary.history_note or "Recent trend unavailable yet"
    return summary


def diagnostics_payload(
    args: argparse.Namespace,
    runtime: RuntimeDirs,
    cache_path: Path,
    cache_entry: CacheEntry | None,
    managed: ManagedConfig | None,
    summary: CopilotSummary | None,
    attempts: list[dict[str, Any]],
    error: str | None,
) -> dict[str, Any]:
    return {
        "ok": error is None,
        "requested_source": args.source,
        "summary": asdict(summary) if summary else None,
        "error": error,
        "runtime": {
            "opencode_data_dir": str(runtime.data_dir),
            "opencode_config_dir": str(runtime.config_dir),
            "auth_candidates": [str(path) for path in opencode_auth_paths(runtime)],
            "managed_config_candidates": [str(path) for path in managed_config_paths(runtime)],
            "cache_path": str(cache_path),
        },
        "managed_config": {
            "present": managed is not None,
            "path": str(managed.path) if managed else None,
            "tier": managed.tier if managed else None,
            "organization": managed.organization if managed else None,
            "enterprise": managed.enterprise if managed else None,
            "username": managed.username if managed else None,
        },
        "cache": {
            "enabled": not args.no_cache,
            "present": cache_entry is not None,
            "saved_at": cache_entry.saved_at if cache_entry else None,
            "age_seconds": age_seconds_from_iso(cache_entry.saved_at) if cache_entry else None,
            "history_entries": len(cache_entry.history) if cache_entry else 0,
        },
        "attempts": attempts,
    }


def cache_matches_request(args: argparse.Namespace, cache_entry: CacheEntry, managed: ManagedConfig | None) -> bool:
    source = cache_entry.summary.source
    if args.source == "auto" and managed is not None:
        return False
    if args.source == "auto":
        return True
    if args.source == "opencode":
        return source == "opencode"
    if args.source == "billing":
        return source in {"user", "org", "enterprise"}
    return False


def fetch_summary(args: argparse.Namespace) -> tuple[CopilotSummary, dict[str, Any]]:
    runtime = opencode_runtime_dirs()
    cache_path = app_cache_path()
    cache_entry = None if args.no_cache else load_cache_entry(cache_path)
    managed = load_managed_config(runtime)
    attempts: list[dict[str, Any]] = []

    if cache_entry and not args.no_cache and cache_matches_request(args, cache_entry, managed):
        age = age_seconds_from_iso(cache_entry.saved_at)
        if age is not None and age <= max(0, args.cache_ttl):
            summary = merge_history_note(summary_from_cache(cache_entry, f"Cache hit ({compact_duration(age)} old)"), cache_entry)
            diagnostics = diagnostics_payload(args, runtime, cache_path, cache_entry, managed, summary, attempts, None)
            return summary, diagnostics

    errors: list[str] = []

    def attempt(name: str, func: Any) -> CopilotSummary | None:
        try:
            summary = func()
            attempts.append({"source": name, "ok": True})
            return summary
        except Exception as exc:
            attempts.append({"source": name, "ok": False, "error": str(exc)})
            errors.append(f"{name}: {exc}")
            return None

    summary: CopilotSummary | None = None

    if args.source == "auto" and managed is not None:
        summary = attempt(
            "managed config",
            lambda: summarize_billing(
                fetch_billing_usage_via_managed_config(managed),
                "enterprise" if managed.tier == "enterprise" else ("org" if managed.tier == "business" else "user"),
                f"Managed {managed.tier} billing",
                f"copilot-quota-token.json at {managed.path}",
            ),
        )
        if summary is None:
            diagnostics = diagnostics_payload(
                args,
                runtime,
                cache_path,
                cache_entry,
                managed,
                None,
                attempts,
                errors[-1] if errors else "managed config failed",
            )
            if cache_entry and not args.no_cache:
                age = age_seconds_from_iso(cache_entry.saved_at)
                if age is not None and age <= max(0, args.stale_cache_max_age):
                    cached = merge_history_note(
                        summary_from_cache(cache_entry, f"Using stale cache after managed config failure ({compact_duration(age)} old)"),
                        cache_entry,
                    )
                    return cached, diagnostics
            raise CopilotUsageError(errors[-1])

    if summary is None and args.source in {"auto", "opencode"}:
        summary = attempt(
            "opencode auth",
            lambda: summarize_internal(
                fetch_copilot_internal_user(load_opencode_copilot_access_token(runtime)[0]),
                load_opencode_copilot_access_token(runtime)[1],
            ),
        )
        if summary is None and args.source == "opencode":
            if cache_entry and not args.no_cache:
                age = age_seconds_from_iso(cache_entry.saved_at)
                if age is not None and age <= max(0, args.stale_cache_max_age):
                    cached = merge_history_note(
                        summary_from_cache(cache_entry, f"Using stale cache after OpenCode failure ({compact_duration(age)} old)"),
                        cache_entry,
                    )
                    diagnostics = diagnostics_payload(args, runtime, cache_path, cache_entry, managed, cached, attempts, None)
                    return cached, diagnostics
            diagnostics = diagnostics_payload(args, runtime, cache_path, cache_entry, managed, None, attempts, errors[-1] if errors else None)
            raise CopilotUsageError(errors[-1] if errors else "OpenCode source failed")

    if summary is None and args.source in {"auto", "billing"}:
        summary = attempt(
            "gh billing",
            lambda: summarize_billing(
                fetch_billing_usage_via_gh(args),
                args.scope,
                {
                    "user": "GitHub user billing",
                    "org": "GitHub organization billing",
                    "enterprise": "GitHub enterprise billing",
                }[args.scope],
                "gh auth",
            ),
        )

    if summary is None:
        diagnostics = diagnostics_payload(
            args,
            runtime,
            cache_path,
            cache_entry,
            managed,
            None,
            attempts,
            " | ".join(errors) if errors else "No Copilot quota source succeeded",
        )
        if cache_entry and not args.no_cache:
            age = age_seconds_from_iso(cache_entry.saved_at)
            if age is not None and age <= max(0, args.stale_cache_max_age):
                cached = merge_history_note(
                    summary_from_cache(cache_entry, f"Using stale cache after live fetch failure ({compact_duration(age)} old)"),
                    cache_entry,
                )
                return cached, diagnostics
        raise CopilotUsageError(diagnostics["error"])

    summary = merge_history_note(summary, cache_entry)
    if not args.no_cache:
        save_cache_entry(cache_path, summary, cache_history_with(summary, cache_entry))

    diagnostics = diagnostics_payload(args, runtime, cache_path, cache_entry, managed, summary, attempts, None)
    return summary, diagnostics


def print_cli(summary: CopilotSummary, args: argparse.Namespace) -> None:
    data = format_data(summary)
    print(safe_format(args.format, data))
    print()
    print(safe_format(args.tooltip_format, data))


def print_waybar(summary: CopilotSummary, args: argparse.Namespace) -> None:
    data = format_data(summary)
    print(
        json.dumps(
            {
                "text": safe_format(args.format, data),
                "tooltip": safe_format(args.tooltip_format, data),
                "class": waybar_class(summary),
                "percentage": summary.percent_left,
            }
        )
    )


def main() -> int:
    args = build_parser().parse_args()
    try:
        if args.clear_cache:
            clear_app_cache()
            return 0
        summary, diagnostics = fetch_summary(args)
        if args.diagnostics:
            print(json.dumps(diagnostics, indent=2, sort_keys=True))
        elif args.waybar:
            print_waybar(summary, args)
        else:
            print_cli(summary, args)
        return 0
    except Exception as exc:
        if args.diagnostics:
            runtime = opencode_runtime_dirs()
            cache_path = app_cache_path()
            cache_entry = None if args.no_cache else load_cache_entry(cache_path)
            managed, managed_error = try_load_managed_config(runtime)
            print(
                json.dumps(
                    diagnostics_payload(
                        args,
                        runtime,
                        cache_path,
                        cache_entry,
                        managed,
                        None,
                        [],
                        f"{exc} | {managed_error}" if managed_error and managed_error != str(exc) else str(exc),
                    ),
                    indent=2,
                    sort_keys=True,
                )
            )
            return 1
        if args.waybar:
            print_waybar_error(str(exc))
            return 0
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
