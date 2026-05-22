# Repo Guidance

- Keep the project dependency-free; prefer the Python standard library.
- Prefer the OpenCode Copilot OAuth path first when it yields live remaining quota.
- Follow XDG and OpenCode runtime path discovery instead of hardcoding only one Linux path.
- If `copilot-quota-token.json` exists, treat it as an explicit managed-mode choice and do not silently fall back on failure.
- Use `gh api` only for billing fallback or managed-tier reporting.
- Preserve a useful CLI mode and a Waybar JSON mode.
- Keep the Waybar helper marker-based and reversible; prefer explicit backups over broad config rewrites.
- Prefer runtime-safe module gating such as `exec-if` when the widget should disappear cleanly without credentials.
- When extending formatting, keep backward compatibility and add new placeholders instead of redefining old ones silently.
- Keep diagnostics and cache behavior understandable from the terminal without needing Waybar.
- Keep history notes lightweight; this repo is not trying to become a dashboard.
- If GitHub changes the billing endpoint again, prefer a clear error message over silent fallback.
