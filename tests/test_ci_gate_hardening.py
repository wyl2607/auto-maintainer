"""Offline R4 acceptance tests for the CI gate, independent of production edits."""

import json
import subprocess

import pytest

from auto_maintainer import ci_watcher, github

REPO = "example/example"
PR = "7"
METADATA = {
    "number": 7,
    "state": "OPEN",
    "isDraft": False,
    "mergeStateStatus": "CLEAN",
    "reviewDecision": "APPROVED",
    "baseRefName": "main",
    "headRefName": "feature",
    "headRefOid": "0" * 40,
    "url": "https://github.com/example/example/pull/7",
}
PASSED = {
    "name": "test",
    "state": "SUCCESS",
    "bucket": "pass",
    "workflow": "Tests",
    "link": "https://github.com/example/example/actions/runs/7",
    "startedAt": "2026-01-01T00:00:00Z",
    "completedAt": "2026-01-01T00:00:01Z",
}
MISSING = object()


def mock_json(monkeypatch, *, checks, metadata=METADATA, required=MISSING):
    calls = []

    def invoke(args, **kwargs):
        calls.append(tuple(args))
        if args[:2] == ["pr", "view"]:
            return metadata
        if args[:2] == ["pr", "checks"]:
            return checks if "--required" not in args or required is MISSING else required
        if args[:2] == ["run", "list"]:
            return []
        raise AssertionError(f"Unexpected invocation: {args!r}")

    monkeypatch.setattr(ci_watcher, "run_gh_json", invoke)
    return calls


@pytest.mark.parametrize(
    "bad_row",
    [
        {},
        {k: v for k, v in PASSED.items() if k != "name"},
        dict(PASSED, name=3),
        dict(PASSED, name=" "),
        {k: v for k, v in PASSED.items() if k != "state"},
        dict(PASSED, state="NEW_SUCCESS_STATE"),
        dict(PASSED, state=["SUCCESS"]),
        {k: v for k, v in PASSED.items() if k != "bucket"},
        dict(PASSED, bucket={"pass": True}),
        dict(PASSED, bucket="future_unknown"),
        dict(PASSED, state="FAILURE", bucket="pass"),
        dict(PASSED, state="PENDING", bucket="pass"),
    ],
)
def test_malformed_or_inconsistent_check_blocks_readiness(monkeypatch, bad_row):
    mock_json(monkeypatch, checks=[bad_row, PASSED])
    assert ci_watcher.evaluate_merge_gate(REPO, PR)["ready"] is False


def test_empty_is_not_unknown_but_neither_is_ready(monkeypatch):
    mock_json(monkeypatch, checks=[])
    assert ci_watcher.collect_check_runs(REPO, PR) == []
    assert ci_watcher.evaluate_merge_gate(REPO, PR)["ready"] is False
    mock_json(monkeypatch, checks=None)
    assert ci_watcher.collect_check_runs(REPO, PR) is None
    assert ci_watcher.evaluate_merge_gate(REPO, PR)["ready"] is False


@pytest.mark.parametrize(
    "fields",
    [
        {"mergeStateStatus": "UNKNOWN"},
        {"mergeStateStatus": "BLOCKED"},
        {"mergeStateStatus": "BEHIND"},
        {"mergeStateStatus": "DIRTY"},
        {"mergeStateStatus": None},
        {"isDraft": None},
        {"isDraft": 0},
        {"reviewDecision": "UNRECOGNIZED"},
    ],
)
def test_unconfirmed_pr_metadata_can_never_be_ready(monkeypatch, fields):
    mock_json(monkeypatch, checks=[PASSED], metadata=dict(METADATA, **fields))
    assert ci_watcher.evaluate_merge_gate(REPO, PR)["ready"] is False


@pytest.mark.parametrize(
    "invalid_response",
    [
        subprocess.CompletedProcess(["gh"], 8, json.dumps([PASSED]).encode(), b"pending"),
        subprocess.CompletedProcess(["gh"], 1, json.dumps([PASSED]).encode(), b"HTTP 403"),
        subprocess.CompletedProcess(["gh"], 0, b"[bogus", b""),
        subprocess.CompletedProcess(["gh"], 0, b"{}", b""),
        subprocess.CompletedProcess(["gh"], 0, b"", b""),
        subprocess.TimeoutExpired(["gh"], timeout=1),
        FileNotFoundError("gh not installed"),
    ],
)
@pytest.mark.parametrize("operation", ["pr view", "pr checks"])
def test_command_transport_fails_closed(monkeypatch, invalid_response, operation):
    def invoke(argv, **kwargs):
        if " ".join(argv[1:3]) == operation:
            if isinstance(invalid_response, BaseException):
                raise invalid_response
            return invalid_response
        if argv[1:3] == ["pr", "view"]:
            return subprocess.CompletedProcess(argv, 0, json.dumps(METADATA).encode(), b"")
        if argv[1:3] == ["pr", "checks"]:
            return subprocess.CompletedProcess(argv, 0, json.dumps([PASSED]).encode(), b"")
        raise AssertionError(argv)

    monkeypatch.setattr(github.subprocess, "run", invoke)
    assert ci_watcher.evaluate_merge_gate(REPO, PR)["ready"] is False


def test_poll_and_watcher_do_not_report_unknown_as_passed(monkeypatch):
    mock_json(monkeypatch, checks=[{}])
    outcome = ci_watcher.wait_for_pr_checks(REPO, PR, timeout_seconds=0.01, poll_seconds=0.001)
    assert outcome["status"] != "passed"
    report = ci_watcher.watch_and_classify(REPO, PR, timeout_seconds=0.01, poll_seconds=0.001)
    assert report["status"] != "passed"


def test_success_path_still_ready(monkeypatch):
    mock_json(monkeypatch, checks=[PASSED])
    assert ci_watcher.evaluate_merge_gate(REPO, PR)["ready"] is True


def test_unrelated_success_is_not_evidence_for_required_ci(monkeypatch):
    docs_only = dict(PASSED, name="docs", workflow="Documentation")
    mock_json(monkeypatch, checks=[docs_only], required=[])
    assert ci_watcher.evaluate_merge_gate(REPO, PR, required_checks=("test",))["ready"] is False


@pytest.mark.parametrize(
    ("state", "bucket"),
    [("SKIPPED", "skipping"), ("NEUTRAL", "skipping"), ("IN_PROGRESS", "pending")],
)
def test_required_check_needs_a_positive_success(monkeypatch, state, bucket):
    docs_only = dict(PASSED, name="docs", workflow="Documentation")
    required = dict(PASSED, state=state, bucket=bucket)
    mock_json(monkeypatch, checks=[docs_only, required], required=[required])
    assert ci_watcher.evaluate_merge_gate(REPO, PR, required_checks=("test",))["ready"] is False


def test_required_check_positive_control(monkeypatch):
    mock_json(monkeypatch, checks=[PASSED], required=[PASSED])
    assert ci_watcher.evaluate_merge_gate(REPO, PR, required_checks=("test",))["ready"] is True


def test_required_ci_ambiguous_retry_cannot_be_used_as_success(monkeypatch):
    skipped = dict(PASSED, state="SKIPPED", bucket="skipping")
    mock_json(monkeypatch, checks=[PASSED, skipped], required=[PASSED, skipped])
    assert ci_watcher.evaluate_merge_gate(REPO, PR, required_checks=("test",))["ready"] is False


def test_head_change_between_metadata_and_check_read_blocks(monkeypatch):
    metadata = iter([METADATA, dict(METADATA, headRefOid="1" * 40)])
    seen = []

    def invoke(args, **kwargs):
        seen.append(args[:2])
        if args[:2] == ["pr", "view"]:
            return next(metadata)
        if args[:2] == ["pr", "checks"]:
            return [PASSED]
        raise AssertionError(args)

    monkeypatch.setattr(ci_watcher, "run_gh_json", invoke)
    assert ci_watcher.evaluate_merge_gate(REPO, PR)["ready"] is False
    assert seen == [["pr", "view"], ["pr", "checks"], ["pr", "view"]]


def test_watcher_does_not_replace_missing_checks_with_empty_failures(monkeypatch):
    calls = mock_json(monkeypatch, checks=None)
    report = ci_watcher.watch_and_classify(REPO, PR, timeout_seconds=0.01, poll_seconds=0.001)
    assert report["status"] != "passed"
    assert report["check_status"] == "unavailable"
    assert report["failed_checks"] is None
    assert sum(call[:2] == ("pr", "checks") for call in calls) == 1


def test_cli_required_check_wiring_prevents_false_ready(monkeypatch, capsys):
    from auto_maintainer.cli import main

    docs = dict(PASSED, name="docs", workflow="Documentation")
    extra = ["merge-gate", "--repo", REPO, "--pr", PR, "--required-check", "test", "--json"]
    mock_json(monkeypatch, checks=[docs])
    assert main(extra) == 1
    assert json.loads(capsys.readouterr().out)["ready"] is False

    mock_json(monkeypatch, checks=[docs, PASSED])
    assert main(extra) == 0
    assert json.loads(capsys.readouterr().out)["ready"] is True
