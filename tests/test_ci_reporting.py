"""Unit tests for scripts.ci.report_ci_issue."""

from __future__ import annotations

import datetime as dt
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.ci.report_ci_issue import (
    EXPECTED_SOURCES,
    check_stale_sources,
    dedup_marker,
    extract_ingest_warnings,
    extract_log_tail,
    failed_steps,
    main,
    parse_step_outcomes,
    redact_secrets,
    resolve_open_issue,
    upsert_issue,
)


class TestCIReporting(unittest.TestCase):
    def test_redact_secrets_masks_env_values_and_patterns(self) -> None:
        raw = "\n".join(
            [
                "AA key was my-super-secret-value-1234",
                "Authorization: Bearer abc.def.ghi",
                "api_key=should_not_leak_999",
                "X-API-Key: \"another_secret_token\"",
                "password='pwvalue!'",
                "ghp_1234567890abcdefghij1234567890",
                "hf_1234567890abcdefghij1234567890",
                "short=ok",
                "abc stays intact because len < 4",
            ]
        )
        redacted = redact_secrets(raw, extra_secret_values=["my-super-secret-value-1234", "abc"])
        self.assertNotIn("my-super-secret-value-1234", redacted)
        self.assertNotIn("abc.def.ghi", redacted)
        self.assertNotIn("should_not_leak_999", redacted)
        self.assertNotIn("another_secret_token", redacted)
        self.assertNotIn("pwvalue!", redacted)
        self.assertNotIn("ghp_1234567890abcdefghij1234567890", redacted)
        self.assertNotIn("hf_1234567890abcdefghij1234567890", redacted)
        self.assertIn("short=ok", redacted)
        self.assertIn("abc stays intact", redacted)
        self.assertIn("[REDACTED_GH_TOKEN]", redacted)
        self.assertIn("[REDACTED_HF_TOKEN]", redacted)

    def test_extract_log_tail_redacts_before_truncation_and_escapes_fences(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "ci.log"
            secret = "SECRET_BOUNDARY_TOKEN_XYZ"
            content = (
                "\x1b[31merror line 1\x1b[0m\n"
                + "x" * 100
                + "\n"
                + f"leaked ``` {secret} ``` end\n"
            )
            log_path.write_text(content, encoding="utf-8")

            # Missing log returns empty string
            self.assertEqual(extract_log_tail(Path(tmp) / "missing.log"), "")

            tail = extract_log_tail(log_path, max_lines=5, max_chars=45, secret_values=[secret])
            self.assertNotIn("\x1b", tail)
            self.assertNotIn("SECRET", tail)
            self.assertNotIn("TOKEN_XYZ", tail)
            self.assertNotIn("```", tail)
            self.assertTrue(tail.startswith("... [truncated]\n"))

    def test_extract_log_tail_line_cap(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "lines.log"
            log_path.write_text("\n".join(f"line-{i}" for i in range(1, 21)), encoding="utf-8")
            tail = extract_log_tail(log_path, max_lines=3, max_chars=500)
            self.assertEqual(tail, "line-18\nline-19\nline-20")

    def test_parse_step_outcomes_and_failed_steps(self) -> None:
        parsed = parse_step_outcomes("deps=success, ingest=failure, transform=skipped, deploy=failure")
        self.assertEqual(
            parsed,
            [
                ("deps", "success"),
                ("ingest", "failure"),
                ("transform", "skipped"),
                ("deploy", "failure"),
            ],
        )
        self.assertEqual(failed_steps(parsed), ["ingest", "deploy"])
        self.assertEqual(parse_step_outcomes(""), [])

    def test_check_stale_sources(self) -> None:
        now = dt.datetime(2026, 12, 19, 12, 0, 0, tzinfo=dt.timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            raw_dir = Path(tmp)
            for source in EXPECTED_SOURCES:
                d = raw_dir / source
                d.mkdir(parents=True)
                (d / "latest.json").write_text(
                    json.dumps({"fetched_at": "2026-12-19T06:00:00Z", "fetch_status": "live"}),
                    encoding="utf-8",
                )

            # All fresh
            self.assertEqual(check_stale_sources(raw_dir, max_age_hours=30.0, now=now), [])

            # One stale (>30h)
            (raw_dir / "arena" / "latest.json").write_text(
                json.dumps({"fetched_at": "2026-12-17T20:00:00Z", "fetch_status": "cached_fallback"}),
                encoding="utf-8",
            )
            # One corrupt
            (raw_dir / "vals" / "latest.json").write_text("{not-json", encoding="utf-8")
            # One missing
            (raw_dir / "livebench" / "latest.json").unlink()

            flagged = {item["source"]: item for item in check_stale_sources(raw_dir, max_age_hours=30.0, now=now)}
            self.assertEqual(set(flagged.keys()), {"arena", "vals", "livebench"})
            self.assertEqual(flagged["arena"]["reason"], "stale_snapshot")
            self.assertEqual(flagged["arena"]["age_hours"], 40.0)
            self.assertEqual(flagged["vals"]["reason"], "missing_or_invalid_snapshot")
            self.assertEqual(flagged["livebench"]["reason"], "missing_or_invalid_snapshot")

    def test_extract_ingest_warnings_deduplicates_and_redacts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "ingest.log"
            log_path.write_text(
                "\n".join(
                    [
                        "INFO starting",
                        "WARNING [arena] Live fetch unavailable (token=secret_abc123); using fallback",
                        "WARNING [arena] Live fetch unavailable (token=secret_abc123); using fallback",
                        "[ingest] Arena | status=cached_fallback | models=180",
                    ]
                ),
                encoding="utf-8",
            )
            warnings = extract_ingest_warnings(log_path, secret_values=["secret_abc123"])
            self.assertEqual(len(warnings), 2)
            self.assertNotIn("secret_abc123", "\n".join(warnings))

    @patch("scripts.ci.report_ci_issue.subprocess.run")
    def test_upsert_issue_creates_when_none_exists(self, mock_run) -> None:
        marker = dedup_marker("sync-benchmarks", "failure")
        mock_run.side_effect = [
            subprocess.CompletedProcess(["gh"], 0, stdout="", stderr=""),  # label create
            subprocess.CompletedProcess(["gh"], 0, stdout="[]", stderr=""),  # issue list
            subprocess.CompletedProcess(["gh"], 0, stdout="https://github.com/o/r/issues/42\n", stderr=""),  # issue create
        ]
        result = upsert_issue(
            title="[CI Failure] Sync",
            body=f"{marker}\nbody",
            comment_body="comment",
            label="ci-failure",
            marker=marker,
        )
        self.assertEqual(result, "created:https://github.com/o/r/issues/42")
        create_call = mock_run.call_args_list[2]
        self.assertEqual(create_call.args[0][:3], ["gh", "issue", "create"])
        self.assertEqual(create_call.kwargs["input"], f"{marker}\nbody")

    @patch("scripts.ci.report_ci_issue.subprocess.run")
    def test_upsert_issue_comments_when_matching_open_issue_exists(self, mock_run) -> None:
        marker = dedup_marker("sync-benchmarks", "failure")
        existing = json.dumps([{"number": 17, "title": "old", "body": f"header\n{marker}\n"}])
        mock_run.side_effect = [
            subprocess.CompletedProcess(["gh"], 0, stdout="", stderr=""),  # label create
            subprocess.CompletedProcess(["gh"], 0, stdout=existing, stderr=""),  # issue list
            subprocess.CompletedProcess(["gh"], 0, stdout="", stderr=""),  # issue comment
        ]
        result = upsert_issue(
            title="[CI Failure] Sync",
            body=f"{marker}\nnew",
            comment_body="recurring details",
            label="ci-failure",
            marker=marker,
        )
        self.assertEqual(result, "commented:17")
        comment_call = mock_run.call_args_list[2]
        self.assertEqual(comment_call.args[0][:4], ["gh", "issue", "comment", "17"])
        self.assertEqual(comment_call.kwargs["input"], "recurring details")

    @patch("scripts.ci.report_ci_issue.subprocess.run")
    def test_resolve_open_issue(self, mock_run) -> None:
        marker = dedup_marker("deploy-cloudflare-pages", "failure")
        existing = json.dumps([{"number": 9, "title": "fail", "body": marker}])
        mock_run.side_effect = [
            subprocess.CompletedProcess(["gh"], 0, stdout=existing, stderr=""),  # issue list
            subprocess.CompletedProcess(["gh"], 0, stdout="", stderr=""),  # issue comment
            subprocess.CompletedProcess(["gh"], 0, stdout="", stderr=""),  # issue close
        ]
        closed = resolve_open_issue("ci-failure", marker, "recovered")
        self.assertTrue(closed)
        self.assertEqual(mock_run.call_args_list[2].args[0][:4], ["gh", "issue", "close", "9"])

        mock_run.reset_mock()
        mock_run.side_effect = [subprocess.CompletedProcess(["gh"], 0, stdout="[]", stderr="")]
        self.assertFalse(resolve_open_issue("ci-failure", marker, "recovered"))

    def test_cli_dry_run_subcommands(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "run.log"
            log_path.write_text("boom traceback\n", encoding="utf-8")
            raw_dir = Path(tmp) / "raw"
            (raw_dir / "arena").mkdir(parents=True)
            (raw_dir / "arena" / "latest.json").write_text(
                json.dumps({"fetched_at": "2020-01-01T00:00:00Z"}), encoding="utf-8"
            )

            self.assertEqual(
                main(
                    [
                        "report-failure",
                        "--workflow-key",
                        "wf",
                        "--workflow-name",
                        "WF",
                        "--log-file",
                        str(log_path),
                        "--step-outcomes",
                        "build=failure",
                        "--dry-run",
                    ]
                ),
                0,
            )
            self.assertEqual(
                main(
                    [
                        "resolve",
                        "--workflow-key",
                        "wf",
                        "--workflow-name",
                        "WF",
                        "--dry-run",
                    ]
                ),
                0,
            )
            self.assertEqual(
                main(
                    [
                        "check-ingest-health",
                        "--workflow-key",
                        "wf",
                        "--workflow-name",
                        "WF",
                        "--raw-dir",
                        str(raw_dir),
                        "--log-file",
                        str(log_path),
                        "--dry-run",
                    ]
                ),
                0,
            )


if __name__ == "__main__":
    unittest.main()
