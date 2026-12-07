from __future__ import annotations

import json
import zipfile
from dataclasses import asdict, is_dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from auto_maintainer.models import Candidate, Config, ExecutionPlan, RepoState
from auto_maintainer.scoring import select_candidate


def new_run_id() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def write_run_report(config: Config, state: RepoState, candidates: list[Candidate], run_id: str | None = None) -> Path:
    run_id = run_id or new_run_id()
    report_dir = config.report_dir / run_id
    report_dir.mkdir(parents=True, exist_ok=True)
    selected = select_candidate(candidates)

    (report_dir / "summary.json").write_text(
        json.dumps(
            {
                "run_id": run_id,
                "repo": config.repo.slug,
                "selected": _jsonable(selected),
                "state": _jsonable(state),
                "candidates": [_jsonable(candidate) for candidate in candidates],
            },
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    path = report_dir / "final-report.md"
    path.write_text(render_markdown(config, state, candidates, run_id), encoding="utf-8")
    update_manifest(config.report_dir, run_id, "final_report", path)
    update_manifest(config.report_dir, run_id, "summary", report_dir / "summary.json")
    return path


def write_plan_report(config: Config, state: RepoState, candidates: list[Candidate], plan: ExecutionPlan, run_id: str | None = None) -> Path:
    run_id = run_id or new_run_id()
    report_dir = config.report_dir / run_id
    report_dir.mkdir(parents=True, exist_ok=True)
    (report_dir / "plan.json").write_text(json.dumps(_jsonable(plan), indent=2, ensure_ascii=False), encoding="utf-8")
    (report_dir / "summary.json").write_text(
        json.dumps(
            {
                "run_id": run_id,
                "repo": config.repo.slug,
                "plan": _jsonable(plan),
                "state": _jsonable(state),
                "candidates": [_jsonable(candidate) for candidate in candidates],
            },
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    path = report_dir / "execution-plan.md"
    path.write_text(render_plan_markdown(config, state, candidates, plan, run_id), encoding="utf-8")
    update_manifest(config.report_dir, run_id, "execution_plan", path)
    update_manifest(config.report_dir, run_id, "plan", report_dir / "plan.json")
    update_manifest(config.report_dir, run_id, "summary", report_dir / "summary.json")
    return path


def load_plan(report_dir: Path, run_id: str | None = None) -> ExecutionPlan | None:
    target_dir = _run_dir(report_dir, run_id)
    if target_dir is None:
        return None
    path = target_dir / "plan.json"
    if not path.exists():
        return None
    return _plan_from_dict(json.loads(path.read_text(encoding="utf-8")))


def latest_report(report_dir: Path) -> Path | None:
    if not report_dir.exists():
        return None
    run_dirs = sorted((path for path in report_dir.iterdir() if path.is_dir()), key=lambda path: path.name, reverse=True)
    for run_dir in run_dirs:
        for name in ("execution-plan.md", "ci-report.md", "final-report.md"):
            path = run_dir / name
            if path.exists():
                return path
    return None


def write_ci_report(config: Config, pr: str, result: dict[str, Any], run_id: str | None = None) -> Path:
    run_id = run_id or new_run_id()
    report_dir = config.report_dir / run_id
    report_dir.mkdir(parents=True, exist_ok=True)
    (report_dir / "ci-result.json").write_text(json.dumps(_jsonable(result), indent=2, ensure_ascii=False), encoding="utf-8")
    path = report_dir / "ci-report.md"
    path.write_text(render_ci_markdown(config, pr, result, run_id), encoding="utf-8")
    update_manifest(config.report_dir, run_id, "ci_result", report_dir / "ci-result.json")
    update_manifest(config.report_dir, run_id, "ci_report", path)
    return path


def write_handoff(config: Config, plan: ExecutionPlan, local_path: Path, run_id: str | None = None) -> Path:
    target_dir = _run_dir(config.report_dir, run_id) or config.report_dir / (run_id or new_run_id())
    target_dir.mkdir(parents=True, exist_ok=True)
    path = target_dir / "handoff.md"
    path.write_text(render_handoff_markdown(plan, local_path), encoding="utf-8")
    if run_id:
        update_manifest(config.report_dir, run_id, "handoff", path)
    return path


def write_worker_prompt(config: Config, plan: ExecutionPlan, local_path: Path, run_id: str | None = None) -> Path:
    target_dir = _run_dir(config.report_dir, run_id) or config.report_dir / (run_id or new_run_id())
    target_dir.mkdir(parents=True, exist_ok=True)
    path = target_dir / "worker-prompt.md"
    path.write_text(render_worker_prompt(plan, local_path), encoding="utf-8")
    if run_id:
        update_manifest(config.report_dir, run_id, "worker_prompt", path)
    return path


def write_pr_report(config: Config, pr: dict[str, Any], plan: ExecutionPlan, run_id: str | None = None) -> Path:
    run_id = run_id or new_run_id()
    report_dir = config.report_dir / run_id
    report_dir.mkdir(parents=True, exist_ok=True)
    (report_dir / "pr.json").write_text(json.dumps(_jsonable(pr), indent=2, ensure_ascii=False), encoding="utf-8")
    path = report_dir / "pr-report.md"
    path.write_text(render_pr_markdown(config, pr, plan, run_id), encoding="utf-8")
    update_manifest(config.report_dir, run_id, "pr", report_dir / "pr.json")
    update_manifest(config.report_dir, run_id, "pr_report", path)
    return path


def write_merge_gate_report(config: Config, pr: str, result: dict[str, Any], run_id: str | None = None) -> Path:
    run_id = run_id or new_run_id()
    report_dir = config.report_dir / run_id
    report_dir.mkdir(parents=True, exist_ok=True)
    (report_dir / "merge-gate.json").write_text(json.dumps(_jsonable(result), indent=2, ensure_ascii=False), encoding="utf-8")
    path = report_dir / "merge-gate.md"
    path.write_text(render_merge_gate_markdown(config, pr, result, run_id), encoding="utf-8")
    update_manifest(config.report_dir, run_id, "merge_gate", report_dir / "merge-gate.json")
    update_manifest(config.report_dir, run_id, "merge_gate_report", path)
    return path


def build_pr_body(plan: ExecutionPlan) -> str:
    lines = [
        "## Summary",
        f"- Draft PR created from auto-maintainer candidate `{plan.candidate.id}`.",
        f"- Worker: `{plan.worker}`; reviewer: `{plan.reviewer}`.",
        "",
        "## Scope",
        f"- {plan.candidate.title}",
        f"- Reason: {plan.candidate.reason}",
        "",
        "## Verification",
    ]
    lines.extend(f"- `{command}`" for command in plan.verification_commands)
    lines.extend(["", "## Stop Conditions"])
    lines.extend(f"- {condition}" for condition in plan.stop_conditions)
    lines.extend(["", "## Merge Gate", "- Draft PR only. Do not merge until CI is green and a human confirms scope.", ""])
    return "\n".join(lines)


def bundle_reports(report_dir: Path, run_id: str | None = None) -> Path | None:
    target_dir = _run_dir(report_dir, run_id)
    if target_dir is None:
        return None
    bundle_path = target_dir / "bundle.zip"
    with zipfile.ZipFile(bundle_path, "w", zipfile.ZIP_DEFLATED) as bundle:
        for path in sorted(target_dir.iterdir()):
            if path == bundle_path or not path.is_file():
                continue
            bundle.write(path, path.name)
    if target_dir.parent == report_dir:
        update_manifest(report_dir, target_dir.name, "bundle", bundle_path)
    return bundle_path


def update_manifest(report_dir: Path, run_id: str, key: str, path: Path) -> Path:
    run_dir = report_dir / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = run_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {"run_id": run_id, "artifacts": {}}
    try:
        artifact_path = str(path.relative_to(run_dir))
    except ValueError:
        artifact_path = str(path)
    manifest.setdefault("artifacts", {})[key] = artifact_path
    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    return manifest_path


def render_markdown(config: Config, state: RepoState, candidates: list[Candidate], run_id: str) -> str:
    selected = select_candidate(candidates)
    lines = [
        "# Auto Maintainer Report",
        "",
        "## Summary",
        f"- Run ID: `{run_id}`",
        f"- Repo: `{config.repo.slug}`",
        f"- Open PRs: {len(state.open_prs)}",
        f"- Open issues: {len(state.open_issues)}",
        f"- Security alerts visible to gh: {len(state.security_alerts)}",
        f"- Candidates: {len(candidates)}",
        f"- Selected: `{selected.id}` {selected.title}" if selected else "- Selected: none",
        "",
        "## Candidates",
        "| ID | Source | Value | Risk | Complexity | Confidence | Score | Decision |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | --- |",
    ]
    for candidate in candidates:
        lines.append(
            "| "
            + " | ".join(
                [
                    candidate.id,
                    candidate.source.value,
                    str(candidate.value),
                    str(candidate.risk),
                    str(candidate.complexity),
                    str(candidate.confidence),
                    str(candidate.score),
                    candidate.decision.value if candidate.decision else "unset",
                ]
            )
            + " |"
        )
    lines.extend(["", "## Decision Notes"])
    if not candidates:
        lines.append("- No actionable candidates were found. Current recommendation: stop.")
    for candidate in candidates:
        lines.append(f"- `{candidate.id}`: {candidate.decision_reason or candidate.reason}")
    lines.extend(["", "## Next Action"])
    if selected:
        lines.append("- A candidate passed gates. Assign it to a worker before implementation.")
    else:
        lines.append("- No candidate passed automatic execution gates. Stop or request human confirmation.")
    lines.append("")
    return "\n".join(lines)


def render_plan_markdown(config: Config, state: RepoState, candidates: list[Candidate], plan: ExecutionPlan, run_id: str) -> str:
    lines = [
        "# Auto Maintainer Execution Plan",
        "",
        "## Summary",
        f"- Run ID: `{run_id}`",
        f"- Repo: `{config.repo.slug}`",
        f"- Dry run: `{plan.dry_run}`",
        f"- Candidate: `{plan.candidate.id}` {plan.candidate.title}",
        f"- Decision: `{plan.candidate.decision.value if plan.candidate.decision else 'unset'}`",
        f"- Planned branch: `{plan.branch_name}`",
        "",
        "## Assignment",
        f"- Controller: `{plan.controller}`",
        f"- Worker: `{plan.worker}`",
        f"- Reviewer: `{plan.reviewer}`",
        "",
        "## Verification",
    ]
    lines.extend(f"- `{command}`" for command in plan.verification_commands)
    lines.extend(["", "## Stop Conditions"])
    lines.extend(f"- {condition}" for condition in plan.stop_conditions)
    lines.extend(["", "## Next Steps"])
    lines.extend(f"- {step}" for step in plan.next_steps)
    lines.extend(["", "## Candidate Table", "| ID | Source | Score | Decision |", "| --- | --- | ---: | --- |"])
    for candidate in candidates:
        lines.append(
            f"| {candidate.id} | {candidate.source.value} | {candidate.score} | {candidate.decision.value if candidate.decision else 'unset'} |"
        )
    lines.append("")
    return "\n".join(lines)


def render_ci_markdown(config: Config, pr: str, result: dict[str, Any], run_id: str) -> str:
    lines = [
        "# Auto Maintainer CI Report",
        "",
        "## Summary",
        f"- Run ID: `{run_id}`",
        f"- Repo: `{config.repo.slug}`",
        f"- PR: `{pr}`",
        f"- Status: `{result.get('status')}`",
        f"- Classification: `{result.get('classification')}`",
        "",
        "## Failed Checks",
    ]
    failed = result.get("failed_checks") or []
    if result.get("failed_checks") is None and result.get("check_status") in {"unavailable", "not_polled"}:
        lines.append(f"- Check results: {result['check_status']}")
    elif not failed:
        lines.append("- None")
    for check in failed:
        lines.append(f"- `{check.get('workflowName') or check.get('name')}` {check.get('detailsUrl') or ''}".rstrip())
    lines.extend(["", "## Evidence"])
    evidence = result.get("evidence") or []
    if not evidence:
        lines.append("- None")
    for item in evidence[:5]:
        excerpt = str(item.get("excerpt", "")).strip().replace("\n", " ")[:500]
        lines.append(f"- `{item.get('category', 'unknown')}`: {excerpt}")
    lines.append("")
    return "\n".join(lines)


def render_handoff_markdown(plan: ExecutionPlan, local_path: Path) -> str:
    lines = [
        "# Auto Maintainer Worker Handoff",
        "",
        "## Assignment",
        f"- Controller: `{plan.controller}`",
        f"- Worker: `{plan.worker}`",
        f"- Reviewer: `{plan.reviewer}`",
        f"- Local path: `{local_path}`",
        f"- Branch: `{plan.branch_name}`",
        "",
        "## Candidate",
        f"- ID: `{plan.candidate.id}`",
        f"- Title: {plan.candidate.title}",
        f"- Reason: {plan.candidate.reason}",
        "",
        "## Requirements",
        "- Make the smallest scoped change that addresses only this candidate.",
        "- Do not change auth, permissions, deployment, secrets, schema, public API deletion, major upgrades, or large refactors without confirmation.",
        "- Stop if the worktree has unrelated changes or the fix expands beyond this task.",
        "",
        "## Verification",
    ]
    lines.extend(f"- `{command}`" for command in plan.verification_commands)
    lines.append("")
    return "\n".join(lines)


def render_pr_markdown(config: Config, pr: dict[str, Any], plan: ExecutionPlan, run_id: str) -> str:
    lines = [
        "# Auto Maintainer PR Report",
        "",
        "## Summary",
        f"- Run ID: `{run_id}`",
        f"- Repo: `{config.repo.slug}`",
        f"- PR: {pr.get('url')}",
        f"- Draft: `{pr.get('draft')}`",
        f"- Base: `{pr.get('base')}`",
        f"- Head: `{pr.get('head')}`",
        "",
        "## Candidate",
        f"- `{plan.candidate.id}` {plan.candidate.title}",
        "",
    ]
    return "\n".join(lines)


def render_merge_gate_markdown(config: Config, pr: str, result: dict[str, Any], run_id: str) -> str:
    lines = [
        "# Auto Maintainer Merge Gate",
        "",
        "## Summary",
        f"- Run ID: `{run_id}`",
        f"- Repo: `{config.repo.slug}`",
        f"- PR: `{pr}`",
        f"- Ready: `{result.get('ready')}`",
        "",
        "## Blockers",
    ]
    blockers = result.get("blockers") or []
    if not blockers:
        lines.append("- None")
    else:
        lines.extend(f"- {blocker}" for blocker in blockers)
    lines.append("")
    return "\n".join(lines)


def render_worker_prompt(plan: ExecutionPlan, local_path: Path) -> str:
    lines = [
        "You are the worker agent for an auto-maintainer task.",
        "",
        "Repository:",
        f"- Path: `{local_path}`",
        f"- Branch: `{plan.branch_name}`",
        "",
        "Task:",
        f"- Candidate ID: `{plan.candidate.id}`",
        f"- Title: {plan.candidate.title}",
        f"- Reason: {plan.candidate.reason}",
        "",
        "Scope rules:",
        "- Make the smallest correct change for this candidate only.",
        "- Do not change auth, permissions, deployment, secrets, database schema, public API deletion, major dependency upgrades, or large refactors without confirmation.",
        "- Stop and report if the worktree contains unrelated changes or the required fix expands beyond scope.",
        "",
        "Verification commands:",
    ]
    lines.extend(f"- `{command}`" for command in plan.verification_commands)
    lines.extend([
        "",
        "Final response requirements:",
        "- Summarize files changed.",
        "- List verification commands and results.",
        "- State whether the task is ready for PR/CI watch or blocked.",
        "",
    ])
    return "\n".join(lines)


def _run_dir(report_dir: Path, run_id: str | None) -> Path | None:
    if run_id:
        path = report_dir / run_id
        return path if path.exists() else None
    if not report_dir.exists():
        return None
    run_dirs = sorted((path for path in report_dir.iterdir() if path.is_dir()), key=lambda path: path.name, reverse=True)
    return run_dirs[0] if run_dirs else None


def _plan_from_dict(data: dict[str, Any]) -> ExecutionPlan:
    from auto_maintainer.models import Candidate, CandidateSource, Decision

    candidate_data = data["candidate"]
    candidate = Candidate(
        id=candidate_data["id"],
        title=candidate_data["title"],
        source=CandidateSource(candidate_data["source"]),
        value=candidate_data["value"],
        risk=candidate_data["risk"],
        complexity=candidate_data["complexity"],
        confidence=candidate_data["confidence"],
        reason=candidate_data["reason"],
        files=list(candidate_data.get("files", [])),
        touches=list(candidate_data.get("touches", [])),
        decision=Decision(candidate_data["decision"]) if candidate_data.get("decision") else None,
        decision_reason=candidate_data.get("decision_reason", ""),
    )
    return ExecutionPlan(
        candidate=candidate,
        controller=data["controller"],
        worker=data["worker"],
        reviewer=data["reviewer"],
        dry_run=data["dry_run"],
        branch_name=data["branch_name"],
        verification_commands=list(data.get("verification_commands", [])),
        stop_conditions=list(data.get("stop_conditions", [])),
        next_steps=list(data.get("next_steps", [])),
    )


def _jsonable(value: Any) -> Any:
    if value is None:
        return None
    if is_dataclass(value):
        return _jsonable(asdict(value))
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {k: _jsonable(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_jsonable(item) for item in value]
    if isinstance(value, tuple):
        return [_jsonable(item) for item in value]
    if hasattr(value, "value"):
        return value.value
    return value
