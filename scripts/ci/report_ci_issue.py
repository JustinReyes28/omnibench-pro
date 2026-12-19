"""Stdlib-only helper for reporting, deduplicating, and resolving CI failure issues via gh CLI."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Iterable, Mapping

ROOT_DIR = Path(__file__).resolve().parents[2]
RAW_DATA_DIR = ROOT_DIR / "data" / "raw"
EXPECTED_SOURCES = ("artificial_analysis", "livebench", "arena", "vals")
DEFAULT_LABEL = "ci-failure"
DEFAULT_MAX_LINES = 150
DEFAULT_MAX_CHARS = 25_000
DEFAULT_STALE_HOURS = 30.0

_ANSI_ESCAPE_RE = re.compile(r"\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])")
_AUTH_HEADER_RE = re.compile(
    r"(?i)(authorization\s*:\s*(?:bearer|token|basic)\s+)(\S+)"
)
_KV_SECRET_RE = re.compile(
    r"(?i)((?:api[_-]?key|x-api-key|access[_-]?token|auth[_-]?token|secret|password)\s*[=:]\s*[\"']?)([^\s\"'&,;]+)"
)
_GH_CLASSIC_TOKEN_RE = re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{20,}\b")
_GH_PAT_RE = re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b")
_HF_TOKEN_RE = re.compile(r"\bhf_[A-Za-z0-9]{20,}\b")
_INGEST_WARNING_RE = re.compile(
    r"(?:Live fetch unavailable|cached_fallback|\bWARNING\b|\bERROR\b)"
)


def dedup_marker(workflow_key: str, kind: str) -> str:
    """Returns the hidden HTML marker used to deduplicate issues per workflow and failure kind."""
    return f"<!-- ci-failure-key: {workflow_key}:{kind} -->"


def redact_secrets(text: str, extra_secret_values: Iterable[str] = ()) -> str:
    """Masks explicit secret values (>=4 chars) and common token/credential patterns."""
    redacted = text
    secrets = sorted(
        {v for v in extra_secret_values if isinstance(v, str) and len(v) >= 4},
        key=len,
        reverse=True,
    )
    for secret in secrets:
        redacted = redacted.replace(secret, "[REDACTED]")

    redacted = _AUTH_HEADER_RE.sub(r"\1[REDACTED]", redacted)
    redacted = _KV_SECRET_RE.sub(r"\1[REDACTED]", redacted)
    redacted = _GH_CLASSIC_TOKEN_RE.sub("[REDACTED_GH_TOKEN]", redacted)
    redacted = _GH_PAT_RE.sub("[REDACTED_GH_TOKEN]", redacted)
    redacted = _HF_TOKEN_RE.sub("[REDACTED_HF_TOKEN]", redacted)
    return redacted


def _collect_secret_values(env_names: Iterable[str], env: Mapping[str, str] | None = None) -> list[str]:
    source = os.environ if env is None else env
    values: list[str] = []
    for name in env_names:
        val = source.get(name, "")
        if val:
            values.append(val)
    return values


def _escape_fences(text: str) -> str:
    return text.replace("```", "`` `")


def extract_log_tail(
    log_path: Path | None,
    max_lines: int = DEFAULT_MAX_LINES,
    max_chars: int = DEFAULT_MAX_CHARS,
    secret_values: Iterable[str] = (),
) -> str:
    """Reads a log file, strips ANSI codes, redacts secrets before truncation, and returns the tail."""
    if log_path is None or not log_path.exists():
        return ""
    raw = log_path.read_text(encoding="utf-8", errors="replace")
    if not raw.strip():
        return ""

    cleaned = _ANSI_ESCAPE_RE.sub("", raw)
    # Redact before truncating so a secret split at a line/char boundary can never leak partially.
    cleaned = redact_secrets(cleaned, secret_values)

    lines = cleaned.splitlines()
    if max_lines > 0 and len(lines) > max_lines:
        lines = lines[-max_lines:]
    tail = "\n".join(lines).strip()

    if max_chars > 0 and len(tail) > max_chars:
        prefix = "... [truncated]\n"
        budget = max(0, max_chars - len(prefix))
        tail = prefix + tail[-budget:] if budget else prefix.strip()

    return _escape_fences(tail)


def parse_step_outcomes(raw: str | None) -> list[tuple[str, str]]:
    """Parses comma-separated 'step_id=outcome' pairs."""
    if not raw:
        return []
    pairs: list[tuple[str, str]] = []
    for item in raw.split(","):
        item = item.strip()
        if not item or "=" not in item:
            continue
        step_id, outcome = item.split("=", 1)
        step_id = step_id.strip()
        outcome = outcome.strip()
        if step_id:
            pairs.append((step_id, outcome))
    return pairs


def failed_steps(outcomes: Iterable[tuple[str, str]]) -> list[str]:
    """Returns step IDs whose recorded outcome is 'failure'."""
    return [step_id for step_id, outcome in outcomes if outcome == "failure"]


def _parse_iso_utc(value: Any) -> dt.datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    normalized = value.strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    try:
        parsed = dt.datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.astimezone(dt.timezone.utc)


def check_stale_sources(
    raw_dir: Path,
    max_age_hours: float = DEFAULT_STALE_HOURS,
    now: dt.datetime | None = None,
) -> list[dict[str, Any]]:
    """Checks expected upstream snapshot files for missing, corrupt, or stale data."""
    current_time = now.astimezone(dt.timezone.utc) if now else dt.datetime.now(dt.timezone.utc)
    issues: list[dict[str, Any]] = []

    for source in EXPECTED_SOURCES:
        snapshot_path = raw_dir / source / "latest.json"
        if not snapshot_path.exists():
            issues.append(
                {
                    "source": source,
                    "reason": "missing_or_invalid_snapshot",
                    "detail": f"Snapshot file not found: {snapshot_path}",
                    "fetched_at": None,
                    "age_hours": None,
                }
            )
            continue

        try:
            payload = json.loads(snapshot_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            issues.append(
                {
                    "source": source,
                    "reason": "missing_or_invalid_snapshot",
                    "detail": f"Unreadable JSON snapshot ({exc})",
                    "fetched_at": None,
                    "age_hours": None,
                }
            )
            continue

        if not isinstance(payload, dict):
            issues.append(
                {
                    "source": source,
                    "reason": "missing_or_invalid_snapshot",
                    "detail": "Snapshot JSON root is not an object",
                    "fetched_at": None,
                    "age_hours": None,
                }
            )
            continue

        fetched_at_raw = payload.get("fetched_at")
        fetched_at = _parse_iso_utc(fetched_at_raw)
        if fetched_at is None:
            issues.append(
                {
                    "source": source,
                    "reason": "missing_or_invalid_snapshot",
                    "detail": f"Missing or invalid fetched_at: {fetched_at_raw!r}",
                    "fetched_at": fetched_at_raw,
                    "age_hours": None,
                }
            )
            continue

        age_hours = (current_time - fetched_at).total_seconds() / 3600.0
        if age_hours > max_age_hours:
            issues.append(
                {
                    "source": source,
                    "reason": "stale_snapshot",
                    "detail": f"Last live update was {age_hours:.1f}h ago (threshold: {max_age_hours:.1f}h)",
                    "fetched_at": fetched_at.isoformat().replace("+00:00", "Z"),
                    "age_hours": round(age_hours, 1),
                    "fetch_status": payload.get("fetch_status") or payload.get("status"),
                }
            )

    return issues


def extract_ingest_warnings(
    log_path: Path | None,
    secret_values: Iterable[str] = (),
    max_lines: int = 40,
) -> list[str]:
    """Extracts redacted, deduplicated ingestion warning/error lines from the run log."""
    if log_path is None or not log_path.exists():
        return []
    raw = log_path.read_text(encoding="utf-8", errors="replace")
    cleaned = redact_secrets(_ANSI_ESCAPE_RE.sub("", raw), secret_values)

    seen: set[str] = set()
    matches: list[str] = []
    for line in cleaned.splitlines():
        stripped = line.strip()
        if not stripped or not _INGEST_WARNING_RE.search(stripped):
            continue
        safe_line = _escape_fences(stripped)
        if safe_line in seen:
            continue
        seen.add(safe_line)
        matches.append(safe_line)
        if len(matches) >= max_lines:
            break
    return matches


def build_run_url(env: Mapping[str, str]) -> str:
    """Constructs the GitHub Actions run URL from standard runner env vars."""
    server = env.get("GITHUB_SERVER_URL", "").rstrip("/")
    repo = env.get("GITHUB_REPOSITORY", "").strip("/")
    run_id = env.get("GITHUB_RUN_ID", "").strip()
    if server and repo and run_id:
        return f"{server}/{repo}/actions/runs/{run_id}"
    return "(local run)"


def _format_metadata_section(
    workflow_name: str,
    env: Mapping[str, str],
    failed: list[str] | None = None,
) -> str:
    run_url = build_run_url(env)
    event = env.get("GITHUB_EVENT_NAME") or "local"
    ref = env.get("GITHUB_REF_NAME") or env.get("GITHUB_REF") or "unknown"
    sha = (env.get("GITHUB_SHA") or "unknown")[:12]
    timestamp = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    lines = [
        f"- **Workflow:** {workflow_name}",
        f"- **Run:** {run_url}",
        f"- **Event:** `{event}`",
        f"- **Ref:** `{ref}`",
        f"- **Commit:** `{sha}`",
        f"- **Timestamp (UTC):** `{timestamp}`",
    ]
    if failed is not None:
        failed_label = ", ".join(f"`{s}`" for s in failed) if failed else "(unknown — check run link)"
        lines.append(f"- **Failed step(s):** {failed_label}")
    return "\n".join(lines)


def _format_log_section(log_tail: str, failed: list[str]) -> str:
    if log_tail:
        return f"### Error Log Tail (redacted)\n\n```text\n{log_tail}\n```"
    note = (
        "No shell output was captured for this failure. "
        "This usually happens when a third-party GitHub Action step "
        "(for example, `deploy` / `cloudflare/wrangler-action@v3`) or runner setup failed."
    )
    if failed:
        note += f" Check the failed step(s) ({', '.join(f'`{s}`' for s in failed)}) in the run link above."
    return f"### Error Log Tail\n\n> {note}"


def build_failure_issue_body(
    workflow_key: str,
    workflow_name: str,
    kind: str,
    env: Mapping[str, str],
    failed: list[str],
    log_tail: str,
) -> str:
    """Builds the issue body for a newly opened workflow failure issue."""
    return "\n\n".join(
        [
            dedup_marker(workflow_key, kind),
            f"Automated failure report for **{workflow_name}**.",
            "### Run Details\n\n" + _format_metadata_section(workflow_name, env, failed),
            _format_log_section(log_tail, failed),
            "### Next Steps\n\nOpen a fix PR against `main` after verifying root cause. "
            "This issue will auto-close the next time the workflow succeeds.",
        ]
    )


def build_failure_comment_body(
    workflow_name: str,
    env: Mapping[str, str],
    failed: list[str],
    log_tail: str,
) -> str:
    """Builds a follow-up comment body when a duplicate failure occurs."""
    return "\n\n".join(
        [
            f"Recurring failure detected for **{workflow_name}**.",
            "### Run Details\n\n" + _format_metadata_section(workflow_name, env, failed),
            _format_log_section(log_tail, failed),
        ]
    )


def _format_stale_sources_table(stale_sources: list[dict[str, Any]]) -> str:
    rows = [
        "| Source | Reason | Last Fetched (UTC) | Detail |",
        "| --- | --- | --- | --- |",
    ]
    for item in stale_sources:
        fetched = item.get("fetched_at") or "N/A"
        rows.append(
            f"| `{item['source']}` | `{item['reason']}` | `{fetched}` | {item['detail']} |"
        )
    return "\n".join(rows)


def _format_warnings_section(warnings: list[str]) -> str:
    if not warnings:
        return ""
    body = "\n".join(warnings)
    return f"### Ingestion Warnings (redacted)\n\n```text\n{body}\n```"


def build_stale_ingest_body(
    workflow_key: str,
    workflow_name: str,
    env: Mapping[str, str],
    stale_sources: list[dict[str, Any]],
    warnings: list[str],
    max_age_hours: float,
) -> str:
    """Builds the issue body when one or more upstream benchmark snapshots are stale or invalid."""
    parts = [
        dedup_marker(workflow_key, "stale-ingest"),
        f"One or more upstream data snapshots exceeded the **{max_age_hours:.1f}h** freshness threshold "
        f"(or are missing/invalid) during **{workflow_name}**. The job still exited green via Last-Known-Good fallback.",
        "### Run Details\n\n" + _format_metadata_section(workflow_name, env),
        "### Affected Sources\n\n" + _format_stale_sources_table(stale_sources),
    ]
    warnings_section = _format_warnings_section(warnings)
    if warnings_section:
        parts.append(warnings_section)
    parts.append(
        "### Next Steps\n\nInspect the affected ingestion adapter(s) in `scripts/ingest/`. "
        "This issue will auto-close once all upstream snapshots are fresh again."
    )
    return "\n\n".join(parts)


def build_stale_ingest_comment_body(
    workflow_name: str,
    env: Mapping[str, str],
    stale_sources: list[dict[str, Any]],
    warnings: list[str],
    max_age_hours: float,
) -> str:
    """Builds a follow-up comment body for an existing stale-ingest issue."""
    parts = [
        f"Upstream snapshot staleness persists (>{max_age_hours:.1f}h) during **{workflow_name}**.",
        "### Run Details\n\n" + _format_metadata_section(workflow_name, env),
        "### Affected Sources\n\n" + _format_stale_sources_table(stale_sources),
    ]
    warnings_section = _format_warnings_section(warnings)
    if warnings_section:
        parts.append(warnings_section)
    return "\n\n".join(parts)


def build_resolve_comment_body(workflow_name: str, kind: str, env: Mapping[str, str]) -> str:
    """Builds the closing comment body when a previously failing workflow/health check recovers."""
    if kind == "stale-ingest":
        summary = f"All upstream benchmark snapshots are fresh again during **{workflow_name}**."
    else:
        summary = f"**{workflow_name}** succeeded. Closing this automated failure report."
    return "\n\n".join([summary, "### Recovery Run\n\n" + _format_metadata_section(workflow_name, env)])


def _run_gh(args: list[str], input_text: str | None = None, repo: str | None = None) -> str:
    cmd = ["gh", *args]
    if repo:
        cmd.extend(["--repo", repo])
    result = subprocess.run(
        cmd,
        input=input_text,
        text=True,
        capture_output=True,
        check=True,
    )
    return result.stdout


def ensure_label(label: str, repo: str | None = None) -> None:
    """Creates the target label if missing (idempotent via --force)."""
    _run_gh(
        [
            "label",
            "create",
            label,
            "--color",
            "B60205",
            "--description",
            "Automated CI/workflow failure report",
            "--force",
        ],
        repo=repo,
    )


def find_open_issue(label: str, marker: str, repo: str | None = None) -> dict[str, Any] | None:
    """Finds an open issue carrying the given label and dedup marker."""
    out = _run_gh(
        [
            "issue",
            "list",
            "--label",
            label,
            "--state",
            "open",
            "--limit",
            "50",
            "--json",
            "number,title,body,author",
        ],
        repo=repo,
    )
    issues = json.loads(out or "[]")
    for issue in issues:
        if marker in (issue.get("body") or ""):
            return issue
    return None


def upsert_issue(
    title: str,
    body: str,
    comment_body: str,
    label: str,
    marker: str,
    repo: str | None = None,
    dry_run: bool = False,
) -> str:
    """Creates a new labeled issue or comments on the existing matching open issue."""
    if dry_run:
        print(f"[dry-run] Would upsert issue (label={label}, marker={marker})")
        print(f"[dry-run] Title: {title}")
        print(body)
        return "dry-run"

    ensure_label(label, repo=repo)
    existing = find_open_issue(label, marker, repo=repo)
    if existing is not None:
        number = str(existing["number"])
        _run_gh(["issue", "comment", number, "--body-file", "-"], input_text=comment_body, repo=repo)
        print(f"[report_ci_issue] Commented on existing issue #{number} ({marker})")
        return f"commented:{number}"

    out = _run_gh(
        ["issue", "create", "--title", title, "--label", label, "--body-file", "-"],
        input_text=body,
        repo=repo,
    ).strip()
    print(f"[report_ci_issue] Created issue: {out} ({marker})")
    return f"created:{out}"


def resolve_open_issue(
    label: str,
    marker: str,
    comment_body: str,
    repo: str | None = None,
    dry_run: bool = False,
) -> bool:
    """Closes an open issue matching the marker with a recovery comment."""
    if dry_run:
        print(f"[dry-run] Would close any open issue matching label={label}, marker={marker}")
        print(comment_body)
        return False

    existing = find_open_issue(label, marker, repo=repo)
    if existing is None:
        print(f"[report_ci_issue] No open issue found for {marker}")
        return False

    number = str(existing["number"])
    _run_gh(["issue", "comment", number, "--body-file", "-"], input_text=comment_body, repo=repo)
    _run_gh(["issue", "close", number, "--reason", "completed"], repo=repo)
    print(f"[report_ci_issue] Closed resolved issue #{number} ({marker})")
    return True


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Report, deduplicate, and close CI failure issues.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_fail = sub.add_parser("report-failure", help="Open or update a CI failure issue.")
    p_fail.add_argument("--workflow-key", required=True)
    p_fail.add_argument("--workflow-name", required=True)
    p_fail.add_argument("--kind", default="failure")
    p_fail.add_argument("--log-file", default="")
    p_fail.add_argument("--step-outcomes", default="")
    p_fail.add_argument("--label", default=DEFAULT_LABEL)
    p_fail.add_argument("--max-lines", type=int, default=DEFAULT_MAX_LINES)
    p_fail.add_argument("--max-chars", type=int, default=DEFAULT_MAX_CHARS)
    p_fail.add_argument("--redact-env", action="append", default=[])
    p_fail.add_argument("--repo", default=None)
    p_fail.add_argument("--dry-run", action="store_true")

    p_res = sub.add_parser("resolve", help="Auto-close a matching open CI failure issue.")
    p_res.add_argument("--workflow-key", required=True)
    p_res.add_argument("--workflow-name", required=True)
    p_res.add_argument("--kind", default="failure")
    p_res.add_argument("--label", default=DEFAULT_LABEL)
    p_res.add_argument("--repo", default=None)
    p_res.add_argument("--dry-run", action="store_true")

    p_health = sub.add_parser("check-ingest-health", help="Check upstream raw snapshot freshness.")
    p_health.add_argument("--workflow-key", required=True)
    p_health.add_argument("--workflow-name", required=True)
    p_health.add_argument("--raw-dir", default=str(RAW_DATA_DIR))
    p_health.add_argument("--log-file", default="")
    p_health.add_argument("--max-age-hours", type=float, default=DEFAULT_STALE_HOURS)
    p_health.add_argument("--label", default=DEFAULT_LABEL)
    p_health.add_argument("--redact-env", action="append", default=[])
    p_health.add_argument("--repo", default=None)
    p_health.add_argument("--dry-run", action="store_true")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    env = os.environ

    if args.command == "report-failure":
        log_path = Path(args.log_file) if args.log_file else None
        secret_values = _collect_secret_values(args.redact_env, env)
        outcomes = parse_step_outcomes(args.step_outcomes)
        failed = failed_steps(outcomes)
        log_tail = extract_log_tail(
            log_path,
            max_lines=args.max_lines,
            max_chars=args.max_chars,
            secret_values=secret_values,
        )
        marker = dedup_marker(args.workflow_key, args.kind)
        title = f"[CI Failure] {args.workflow_name}"
        body = build_failure_issue_body(args.workflow_key, args.workflow_name, args.kind, env, failed, log_tail)
        comment_body = build_failure_comment_body(args.workflow_name, env, failed, log_tail)
        upsert_issue(
            title=title,
            body=body,
            comment_body=comment_body,
            label=args.label,
            marker=marker,
            repo=args.repo,
            dry_run=args.dry_run,
        )
        return 0

    if args.command == "resolve":
        marker = dedup_marker(args.workflow_key, args.kind)
        comment_body = build_resolve_comment_body(args.workflow_name, args.kind, env)
        resolve_open_issue(
            label=args.label,
            marker=marker,
            comment_body=comment_body,
            repo=args.repo,
            dry_run=args.dry_run,
        )
        return 0

    if args.command == "check-ingest-health":
        raw_dir = Path(args.raw_dir)
        stale_sources = check_stale_sources(raw_dir, max_age_hours=args.max_age_hours)
        marker = dedup_marker(args.workflow_key, "stale-ingest")
        if stale_sources:
            log_path = Path(args.log_file) if args.log_file else None
            secret_values = _collect_secret_values(args.redact_env, env)
            warnings = extract_ingest_warnings(log_path, secret_values=secret_values)
            source_list = ", ".join(item["source"] for item in stale_sources)
            title = f"[Stale Ingest] {args.workflow_name}: {source_list}"
            body = build_stale_ingest_body(
                args.workflow_key,
                args.workflow_name,
                env,
                stale_sources,
                warnings,
                args.max_age_hours,
            )
            comment_body = build_stale_ingest_comment_body(
                args.workflow_name,
                env,
                stale_sources,
                warnings,
                args.max_age_hours,
            )
            upsert_issue(
                title=title,
                body=body,
                comment_body=comment_body,
                label=args.label,
                marker=marker,
                repo=args.repo,
                dry_run=args.dry_run,
            )
        else:
            comment_body = build_resolve_comment_body(args.workflow_name, "stale-ingest", env)
            resolve_open_issue(
                label=args.label,
                marker=marker,
                comment_body=comment_body,
                repo=args.repo,
                dry_run=args.dry_run,
            )
        return 0

    parser.error(f"Unknown command: {args.command}")
    return 2


if __name__ == "__main__":
    sys.exit(main())
