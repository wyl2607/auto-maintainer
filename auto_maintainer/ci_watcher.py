from __future__ import annotations

import re
import time
from json import JSONDecodeError
from subprocess import TimeoutExpired
from typing import Any

from auto_maintainer.github import GitHubCliError, run_gh_json, run_gh_text


FAILED_CONCLUSIONS = {"failure", "timed_out", "cancelled", "action_required", "error"}
STATE_BUCKETS = {
    "SUCCESS": "pass",
    "SKIPPED": "skipping",
    "NEUTRAL": "skipping",
    "ERROR": "fail",
    "FAILURE": "fail",
    "TIMED_OUT": "fail",
    "ACTION_REQUIRED": "fail",
    "CANCELLED": "cancel",
    **dict.fromkeys(("EXPECTED", "REQUESTED", "WAITING", "QUEUED", "PENDING", "IN_PROGRESS", "STALE"), "pending"),
}
GH_READ_ERRORS = (OSError, TimeoutExpired, JSONDecodeError, GitHubCliError)
GH_QUERY_TIMEOUT = 30
PR_JSON_FIELDS = "number,state,isDraft,mergeStateStatus,reviewDecision,baseRefName,headRefName,headRefOid,url"

PATTERNS: list[tuple[str, list[str]]] = [
    ("merge_conflict", [r"merge conflict", r"CONFLICT \(", r"Automatic merge failed"]),
    ("dependency_install_failure", [r"npm ERR!", r"pip install", r"No matching distribution found", r"ResolutionImpossible"]),
    ("security_guard_failure", [r"CodeQL", r"Dependabot", r"npm audit", r"gitleaks", r"secret scanning", r"CVE-"]),
    ("contract_type_drift", [r"generated type drift", r"OpenAPI", r"schema drift", r"TS23\d+", r"Type .* is not assignable"]),
    ("schemathesis_failure", [r"schemathesis", r"Falsifying example", r"Response violates schema", r"5xx status code"]),
    ("frontend_build_failure", [r"next build", r"Failed to compile", r"webpack", r"vite build", r"Module not found"]),
    ("lint_failure", [r"eslint", r"ruff", r"flake8", r"pylint", r"black --check", r"Lint failed"]),
    ("unit_test_failure", [r"FAILED tests/", r"AssertionError", r"pytest", r"jest", r"vitest", r"test failed"]),
    ("flaky_infra", [r"timed out", r"ECONNRESET", r"503 Service Unavailable", r"rate limit exceeded", r"hosted runner"]),
]


def _optional_json(args: list[str], *, timeout: float = GH_QUERY_TIMEOUT) -> Any:
    try:
        # Never treat stdout from a nonzero command as a passing observation.
        return run_gh_json(args, allow_failure=True, timeout=timeout)
    except GH_READ_ERRORS:
        return None


def watch_and_classify(repo: str, pr: str, *, timeout_seconds: int = 1800, poll_seconds: int = 20) -> dict[str, Any]:
    observation = wait_for_pr_checks(repo, pr, timeout_seconds=timeout_seconds, poll_seconds=poll_seconds)
    checks = observation["checks"]
    logs = collect_failing_logs(repo, pr)
    return {
        "status": observation["status"],
        "check_status": observation["check_status"],
        "classification": classify_failure(checks if checks is not None else [], logs),
        "failed_checks": extract_failed_checks(checks) if checks is not None else None,
        "evidence": logs[:5],
    }


def _read_pr(repo: str, pr: str) -> dict[str, Any] | None:
    data = _optional_json(["pr", "view", pr, "--repo", repo, "--json", PR_JSON_FIELDS])
    return data if isinstance(data, dict) else None


def _pr_blockers(pr_data: dict[str, Any] | None) -> list[str]:
    if pr_data is None:
        return ["PR metadata is unavailable."]
    blockers = []
    if pr_data.get("state") != "OPEN":
        blockers.append("PR is not open.")
    if pr_data.get("isDraft") is True:
        blockers.append("PR is still draft.")
    elif pr_data.get("isDraft") is not False:
        blockers.append("PR draft status is unavailable.")
    merge_state = pr_data.get("mergeStateStatus")
    if merge_state == "DIRTY":
        blockers.append("PR has merge conflicts.")
    elif merge_state != "CLEAN":
        blockers.append("PR merge state is not confirmed clean.")
    review = pr_data.get("reviewDecision", "UNKNOWN")
    if review in ("CHANGES_REQUESTED", "REVIEW_REQUIRED"):
        blockers.append(f"Review decision is {review}.")
    elif review not in ("APPROVED", "", None):
        blockers.append("PR review decision is unavailable.")
    head = pr_data.get("headRefOid")
    if not isinstance(head, str) or re.fullmatch(r"[a-fA-F0-9]{40}", head) is None:
        blockers.append("PR head commit is unavailable.")
    return blockers


def _check_status(checks: list[dict[str, Any]] | None) -> str:
    if checks is None:
        return "unavailable"
    return "observed" if checks else "empty"


def evaluate_merge_gate(repo: str, pr: str, *, required_checks: tuple[str, ...] = ()) -> dict[str, Any]:
    pr_data = _read_pr(repo, pr)
    checks = collect_check_runs(repo, pr)
    blockers = _pr_blockers(pr_data)
    failed = extract_failed_checks(checks) if checks is not None else None
    pending = [check for check in checks if check["bucket"] == "pending"] if checks is not None else None
    if checks is None:
        blockers.append("PR check results are unavailable.")
    elif not checks:
        blockers.append("PR has no reported checks.")
    elif not any(check["bucket"] == "pass" for check in checks) and not (failed or pending):
        blockers.append("PR has no successful checks.")
    if failed:
        blockers.append("PR has failed checks.")
    if pending:
        blockers.append("PR has pending checks.")
    if checks is not None:
        for name in dict.fromkeys(required_checks):
            matches = [check for check in checks if check["name"] == name]
            if not matches:
                blockers.append(f"Required check is missing: {name}.")
            elif any(check["bucket"] != "pass" for check in matches):
                blockers.append(f"Required check is not successful: {name}.")
    if not blockers:
        # gh reports checks by PR, not by a caller-pinned commit. Reconfirm
        # policy and head after the check read; this is still a point-in-time gate.
        current = _read_pr(repo, pr)
        blockers.extend(_pr_blockers(current))
        if current is not None and pr_data is not None and current.get("headRefOid") != pr_data.get("headRefOid"):
            blockers.append("PR head changed while checking CI.")
    return {
        "ready": not blockers,
        "blockers": blockers,
        "pr": pr_data if pr_data is not None else {},
        "check_status": _check_status(checks),
        "failed_checks": failed,
        "pending_checks": pending,
    }


def wait_for_pr_checks(repo: str, pr: str, *, timeout_seconds: int = 1800, poll_seconds: int = 20) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_seconds
    checks = None
    observation = "not_polled"
    while (remaining := deadline - time.monotonic()) > 0:
        checks = collect_check_runs(repo, pr, timeout=min(GH_QUERY_TIMEOUT, remaining))
        observation = _check_status(checks)
        if checks:
            if extract_failed_checks(checks):
                return {"status": "failed", "check_status": observation, "checks": checks}
            if not any(check["bucket"] == "pending" for check in checks) and any(
                check["bucket"] == "pass" for check in checks
            ):
                return {"status": "passed", "check_status": observation, "checks": checks}
        remaining = deadline - time.monotonic()
        if remaining > 0:
            time.sleep(min(max(poll_seconds, 0.1), remaining))
    return {"status": "timeout", "check_status": observation, "checks": checks}


CHECK_JSON_FIELDS = "name,state,bucket,workflow,link,startedAt,completedAt"
BUCKET_CONCLUSIONS = {"fail": "failure", "cancel": "cancelled"}


def collect_check_runs(repo: str, pr: str, *, timeout: float = GH_QUERY_TIMEOUT) -> list[dict[str, Any]] | None:
    """Return None for unreadable/malformed results and [] for a valid empty result."""
    checks = _optional_json(
        ["pr", "checks", pr, "--repo", repo, "--json", CHECK_JSON_FIELDS],
        timeout=timeout,
    )
    if not isinstance(checks, list):
        return None
    for check in checks:
        if not isinstance(check, dict):
            return None
        name, state, bucket = check.get("name"), check.get("state"), check.get("bucket")
        if not isinstance(name, str) or not name.strip() or not isinstance(state, str):
            return None
        expected_bucket = STATE_BUCKETS.get(state)
        if expected_bucket is None or bucket != expected_bucket:
            return None
    return [normalize_check(check) for check in checks]


def normalize_check(check: dict[str, Any]) -> dict[str, Any]:
    """Map the fields exported by gh to the keys used by CI reporting."""
    normalized = dict(check)
    normalized["workflowName"] = check.get("workflow")
    normalized["detailsUrl"] = check.get("link")
    normalized["conclusion"] = BUCKET_CONCLUSIONS.get(str(check.get("bucket", "")))
    return normalized


def collect_failing_logs(repo: str, pr: str) -> list[dict[str, str]]:
    pr_data = _optional_json(["pr", "view", pr, "--repo", repo, "--json", "headRefName,headRefOid,mergeStateStatus"])
    if not isinstance(pr_data, dict):
        return []
    if pr_data.get("mergeStateStatus") == "DIRTY":
        return [{"category": "merge_conflict", "excerpt": "PR mergeStateStatus is DIRTY."}]
    head, branch = pr_data.get("headRefOid"), pr_data.get("headRefName")
    if not isinstance(head, str) or not head or not isinstance(branch, str) or not branch:
        return []
    runs = _optional_json(
        ["run", "list", "--repo", repo, "--branch", branch, "--limit", "50", "--json", "databaseId,name,status,conclusion,headSha,workflowName,url"]
    )
    if not isinstance(runs, list):
        return []
    evidence: list[dict[str, str]] = []
    for run in runs:
        if not isinstance(run, dict) or run.get("headSha") != head:
            continue
        conclusion, run_id = run.get("conclusion"), run.get("databaseId")
        if not isinstance(conclusion, str) or conclusion not in FAILED_CONCLUSIONS or type(run_id) is not int:
            continue
        try:
            log = run_gh_text(["run", "view", str(run_id), "--repo", repo, "--log-failed"], allow_failure=True, timeout=GH_QUERY_TIMEOUT)
        except GH_READ_ERRORS:
            continue
        if not log:
            continue
        category, excerpt = classify_text(log)
        evidence.append({"check_name": run.get("name", ""), "category": category, "excerpt": excerpt})
    return evidence


def classify_failure(checks: list[dict[str, Any]], logs: list[dict[str, str]]) -> str:
    check_text = "\n".join(" ".join(str(check.get(key, "")) for key in ("name", "workflowName", "conclusion")) for check in checks)
    category, _ = classify_text(check_text)
    if category != "unknown":
        return category
    for item in logs:
        if item.get("category") and item["category"] != "unknown":
            return item["category"]
    return "unknown"


def classify_text(text: str) -> tuple[str, str]:
    sample = text[:200_000]
    for category, patterns in PATTERNS:
        for pattern in patterns:
            match = re.search(pattern, sample, flags=re.IGNORECASE | re.MULTILINE)
            if match:
                start = max(0, match.start() - 180)
                end = min(len(sample), match.end() + 180)
                return category, sample[start:end].replace("\r", "")
    return "unknown", sample[:500].replace("\r", "")


def extract_failed_checks(checks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [check for check in checks if check.get("conclusion") in FAILED_CONCLUSIONS]
