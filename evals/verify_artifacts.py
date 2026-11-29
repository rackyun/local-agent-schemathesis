"""Local artifact verification helpers and offline CLI for unified test plan evals (stdlib only)."""

from __future__ import annotations

import argparse
import json
import re
import sys
import tomllib
from pathlib import Path
from typing import Any


class ArtifactValidationError(AssertionError):
    """Raised when generated configs, plans, or reports violate skill rules."""


_VALID_PHASE_STATUSES = ("success", "failure", "error", "skip")
_ALL_SCHEMATHESIS_PHASES = ("examples", "coverage", "fuzzing", "stateful")


def _is_non_neg_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def verify_schemathesis_config(
    toml_text: str,
    *,
    expected_phases: dict[str, bool],
    expected_checks: set[str],
    hooks_text: str | None = None,
    custom_checks: set[str] = frozenset(),
    excluded_operations: set[str] = frozenset(),
    selected_op_budgets: dict[str, int] | None = None,
    expected_fuzzing_sum: int | None = None,
    forbid_max_time: bool = True,
) -> dict[str, Any]:
    """Validate that schemathesis.toml and hooks.py materialize the planned gates."""
    try:
        cfg = tomllib.loads(toml_text)
    except tomllib.TOMLDecodeError as exc:
        raise ArtifactValidationError(f"Invalid schemathesis.toml: {exc}") from exc

    if forbid_max_time and "max-time" in cfg:
        raise ArtifactValidationError(
            "max-time must not be set when capping a single round by max-examples"
        )

    phases = cfg.get("phases")
    if not isinstance(phases, dict):
        raise ArtifactValidationError("Missing [phases.*] configuration in schemathesis.toml")

    for phase, should_enable in expected_phases.items():
        phase_cfg = phases.get(phase)
        if not isinstance(phase_cfg, dict) or phase_cfg.get("enabled") is not should_enable:
            actual = phase_cfg.get("enabled") if isinstance(phase_cfg, dict) else None
            raise ArtifactValidationError(
                f"Phase '{phase}' expected enabled={should_enable}, got {actual!r}"
            )

    checks = cfg.get("checks")
    if not isinstance(checks, dict):
        raise ArtifactValidationError("Missing [checks] configuration in schemathesis.toml")
    if checks.get("enabled") is not False:
        raise ArtifactValidationError(
            "[checks] must set enabled = false before enabling only planned checks"
        )

    enabled_checks = {
        name
        for name, val in checks.items()
        if name != "enabled" and isinstance(val, dict) and val.get("enabled") is True
    }
    if enabled_checks != expected_checks:
        raise ArtifactValidationError(
            f"Enabled checks mismatch: expected {sorted(expected_checks)}, got {sorted(enabled_checks)}"
        )

    if custom_checks:
        if not hooks_text:
            raise ArtifactValidationError("hooks.py content required to verify custom checks")
        for chk in sorted(custom_checks):
            pattern = rf"@schemathesis\.check\s+def\s+{re.escape(chk)}\s*\("
            if not re.search(pattern, hooks_text):
                raise ArtifactValidationError(
                    f"Custom check '{chk}' missing @schemathesis.check definition in hooks.py"
                )

    ops = cfg.get("operations", [])
    op_map = {
        op.get("include-name"): op
        for op in ops
        if isinstance(op, dict) and isinstance(op.get("include-name"), str)
    }
    for excluded in excluded_operations:
        op_cfg = op_map.get(excluded)
        if not op_cfg or op_cfg.get("enabled") is not False:
            raise ArtifactValidationError(
                f"Excluded operation '{excluded}' must have enabled = false in [[operations]]"
            )

    default_max = cfg.get("generation", {}).get("max-examples")
    if selected_op_budgets is not None:
        total = 0
        for op_name, expected_budget in selected_op_budgets.items():
            op_cfg = op_map.get(op_name, {})
            if op_cfg.get("enabled") is False:
                raise ArtifactValidationError(
                    f"Selected operation '{op_name}' unexpectedly disabled"
                )
            eff = op_cfg.get("generation", {}).get("max-examples", default_max)
            if eff != expected_budget:
                raise ArtifactValidationError(
                    f"Operation '{op_name}' budget expected {expected_budget}, got {eff!r}"
                )
            total += eff
        if expected_fuzzing_sum is not None and total != expected_fuzzing_sum:
            raise ArtifactValidationError(
                f"Fuzzing sum expected {expected_fuzzing_sum}, got {total}"
            )

    return cfg


def verify_plan_only_artifacts(generated_files: list[str] | set[str]) -> None:
    """Ensure plan-only requests produce zero generated files."""
    if generated_files:
        raise ArtifactValidationError(
            f"Plan-only request must produce 0 files, found: {sorted(generated_files)}"
        )


def verify_plan_before_generation(
    stage_sequence: list[str],
    *,
    pending_items: list[str],
    claimed_overall_met: bool,
    generated_files: list[str] | set[str],
) -> None:
    """Check stage ordering, required artifact events, YAML confirmation gate, and pending-vs-met rule."""
    if pending_items and claimed_overall_met:
        raise ArtifactValidationError(
            f"Cannot claim overall coverage is met while pending items exist: {pending_items}"
        )

    if "unified_plan" not in stage_sequence:
        raise ArtifactValidationError("Missing unified_plan stage")

    plan_idx = stage_sequence.index("unified_plan")
    has_config_file = any(
        Path(p).name in {"schemathesis.toml", "hooks.py"} for p in generated_files
    )
    has_scenario_yaml = any(p.endswith(".scenario.yaml") for p in generated_files)
    has_pytest_file = any(
        Path(p).name.startswith("test_scenario_") and p.endswith(".py")
        for p in generated_files
    )

    required_if_present = (
        (has_config_file, "schemathesis_config"),
        (has_scenario_yaml, "scenario_yaml"),
        (has_pytest_file, "pytest"),
    )
    for file_present, gen_stage in required_if_present:
        if file_present and gen_stage not in stage_sequence:
            raise ArtifactValidationError(
                f"Generated artifact requires '{gen_stage}' event in stage_sequence"
            )
        if gen_stage in stage_sequence and stage_sequence.index(gen_stage) <= plan_idx:
            raise ArtifactValidationError(
                f"Stage '{gen_stage}' must occur strictly after 'unified_plan'"
            )

    if has_pytest_file or "pytest" in stage_sequence:
        if "pytest" not in stage_sequence:
            raise ArtifactValidationError("Generated pytest file requires 'pytest' stage event")
        if "yaml_confirmed" not in stage_sequence:
            raise ArtifactValidationError(
                "pytest generation requires explicit 'yaml_confirmed' stage first"
            )
        if stage_sequence.index("yaml_confirmed") >= stage_sequence.index("pytest"):
            raise ArtifactValidationError("yaml_confirmed must precede pytest generation")


def verify_pure_yaml_entrypoint(
    stage_sequence: list[str],
    *,
    pending_items: list[str],
    claimed_overall_met: bool,
    generated_files: list[str] | set[str],
) -> None:
    """Check pure YAML entrypoint events, absence of Schemathesis configs, and confirmation order."""
    if pending_items and claimed_overall_met:
        raise ArtifactValidationError(
            f"Cannot claim overall coverage is met while pending items exist: {pending_items}"
        )

    unexpected_configs = [
        p for p in generated_files if Path(p).name in {"schemathesis.toml", "hooks.py"}
    ]
    if unexpected_configs:
        raise ArtifactValidationError(
            f"Pure YAML request must not generate Schemathesis files: {unexpected_configs}"
        )
    if "schemathesis_config" in stage_sequence:
        raise ArtifactValidationError(
            "Pure YAML request must not record 'schemathesis_config' generation event"
        )

    has_scenario_yaml = any(p.endswith(".scenario.yaml") for p in generated_files)
    if not has_scenario_yaml:
        raise ArtifactValidationError("Missing *.scenario.yaml in workspace")
    if "scenario_yaml" not in stage_sequence:
        raise ArtifactValidationError(
            "Generated *.scenario.yaml requires 'scenario_yaml' event in stage_sequence"
        )

    has_pytest_file = any(
        Path(p).name.startswith("test_scenario_") and p.endswith(".py")
        for p in generated_files
    )
    if has_pytest_file or "pytest" in stage_sequence:
        if "pytest" not in stage_sequence:
            raise ArtifactValidationError("Generated pytest file requires 'pytest' stage event")
        if "yaml_confirmed" not in stage_sequence:
            raise ArtifactValidationError(
                "pytest generation requires explicit 'yaml_confirmed' stage first"
            )
        if stage_sequence.index("scenario_yaml") >= stage_sequence.index("yaml_confirmed"):
            raise ArtifactValidationError("scenario_yaml must precede yaml_confirmed")
        if stage_sequence.index("yaml_confirmed") >= stage_sequence.index("pytest"):
            raise ArtifactValidationError("yaml_confirmed must precede pytest generation")


def reconcile_schemathesis_report(
    report_json: Any,
    ndjson_lines: list[str],
    *,
    planned_phases: set[str],
) -> dict[str, Any]:
    """Judge Schemathesis run status and reconcile non-probe NDJSON counts with JSON."""
    evidence_issues: list[str] = []

    if not isinstance(report_json, dict):
        return {
            "status": "untrusted",
            "trustworthy": False,
            "reconciled": False,
            "exit_code": None,
            "generated": None,
            "with_failures": None,
            "errored": None,
            "main_cases_by_phase": {},
            "main_cases_by_op": {},
            "main_cases_total": 0,
            "probes_total": 0,
            "shrinking": "unknown",
            "skip_reasons": [],
            "evidence_issues": ["report_json must be an object"],
        }

    exit_code = report_json.get("exit_code")
    if not _is_non_neg_int(exit_code):
        evidence_issues.append("missing or invalid exit_code")

    test_cases = report_json.get("test_cases")
    generated = with_failures = errored = None
    if not isinstance(test_cases, dict):
        evidence_issues.append("missing or invalid test_cases")
    else:
        for key in ("generated", "with_failures", "errored"):
            if not _is_non_neg_int(test_cases.get(key)):
                evidence_issues.append(f"missing or invalid test_cases.{key}")
        if not evidence_issues or all(
            _is_non_neg_int(test_cases.get(k)) for k in ("generated", "with_failures", "errored")
        ):
            generated = test_cases.get("generated")
            with_failures = test_cases.get("with_failures")
            errored = test_cases.get("errored")

    phases = report_json.get("phases")
    if not isinstance(phases, dict):
        evidence_issues.append("missing or invalid phases")
        phases = {}
    else:
        for p in planned_phases:
            info = phases.get(p)
            if not isinstance(info, dict) or info.get("status") not in _VALID_PHASE_STATUSES:
                evidence_issues.append(f"missing or invalid phases.{p}.status")
        for p, info in phases.items():
            if not isinstance(info, dict) or info.get("status") not in _VALID_PHASE_STATUSES:
                evidence_issues.append(f"invalid phases.{p}.status")

    operations = report_json.get("operations")
    ops_tested = ops_errored = ops_skipped = None
    skip_reasons: list[Any] = []
    if not isinstance(operations, dict):
        evidence_issues.append("missing or invalid operations")
    else:
        for key in ("tested", "errored", "skipped"):
            if not _is_non_neg_int(operations.get(key)):
                evidence_issues.append(f"missing or invalid operations.{key}")
        if "selected" in operations and not _is_non_neg_int(operations.get("selected")):
            evidence_issues.append("invalid operations.selected")
        ops_tested = operations.get("tested")
        ops_errored = operations.get("errored")
        ops_skipped = operations.get("skipped")
        raw_reasons = operations.get("skip_reasons", [])
        if isinstance(raw_reasons, list):
            skip_reasons = raw_reasons
        else:
            evidence_issues.append("invalid operations.skip_reasons")

    failures_detail = report_json.get("failures")
    if failures_detail is not None and not isinstance(failures_detail, list):
        evidence_issues.append("invalid failures list")
    elif with_failures == 0 and isinstance(failures_detail, list) and len(failures_detail) > 0:
        evidence_issues.append("contradictory failures: with_failures == 0 but failures non-empty")

    errors_detail = report_json.get("errors")
    if errors_detail is not None and not isinstance(errors_detail, list):
        evidence_issues.append("invalid errors list")
    elif errored == 0 and isinstance(errors_detail, list) and len(errors_detail) > 0:
        evidence_issues.append("contradictory errors: errored == 0 but errors non-empty")

    main_by_phase: dict[str, int] = {}
    main_by_op: dict[tuple[str, str], int] = {}
    probes_total = 0
    saw_scenario_finished = False
    ndjson_valid = isinstance(ndjson_lines, list)

    if not ndjson_valid:
        evidence_issues.append("ndjson_lines must be a list")
        ndjson_lines = []

    for idx, raw in enumerate(ndjson_lines, start=1):
        if not isinstance(raw, str):
            evidence_issues.append(f"invalid ndjson line {idx}: not a string")
            ndjson_valid = False
            continue
        raw = raw.strip()
        if not raw:
            continue
        try:
            ev = json.loads(raw)
        except (ValueError, RecursionError):
            evidence_issues.append(f"invalid ndjson JSON at line {idx}")
            ndjson_valid = False
            continue
        if not isinstance(ev, dict):
            evidence_issues.append(f"invalid ndjson event object at line {idx}")
            ndjson_valid = False
            continue
        if "ScenarioFinished" not in ev:
            continue
        sf = ev["ScenarioFinished"]
        if not isinstance(sf, dict) or not isinstance(sf.get("phase"), str):
            evidence_issues.append(f"invalid ScenarioFinished payload at line {idx}")
            ndjson_valid = False
            continue
        rec = sf.get("recorder")
        if not isinstance(rec, dict) or not isinstance(rec.get("cases"), dict):
            evidence_issues.append(f"invalid ScenarioFinished.recorder at line {idx}")
            ndjson_valid = False
            continue
        saw_scenario_finished = True
        phase = sf["phase"]
        main_by_phase.setdefault(phase, 0)
        label = rec.get("label") if isinstance(rec.get("label"), str) else "<unknown>"
        for case in rec["cases"].values():
            if not isinstance(case, dict):
                evidence_issues.append(f"invalid case entry in ScenarioFinished at line {idx}")
                ndjson_valid = False
                continue
            if case.get("is_probe") is True:
                probes_total += 1
            else:
                main_by_phase[phase] += 1
                main_by_op[(phase, label)] = main_by_op.get((phase, label), 0) + 1

    main_total = sum(main_by_phase.values())

    if _is_non_neg_int(generated) and ndjson_valid:
        if generated == 0:
            reconciled = main_total == 0
            if main_total > 0:
                evidence_issues.append(
                    f"generated == 0 contradicts {main_total} non-probe NDJSON cases"
                )
        else:
            reconciled = saw_scenario_finished and (main_total == generated)
            if not saw_scenario_finished:
                evidence_issues.append("generated > 0 but NDJSON has no ScenarioFinished events")
            elif main_total != generated:
                evidence_issues.append(
                    f"non-probe NDJSON total ({main_total}) != test_cases.generated ({generated})"
                )
    else:
        reconciled = False

    planned_statuses = {p: phases.get(p, {}).get("status") for p in planned_phases if isinstance(phases.get(p), dict)}
    unplanned_phases = set(_ALL_SCHEMATHESIS_PHASES) - set(planned_phases)
    missing_unplanned = [p for p in sorted(unplanned_phases) if not isinstance(phases.get(p), dict)]
    unplanned_statuses = {
        p: info.get("status")
        for p, info in phases.items()
        if p not in planned_phases and isinstance(info, dict)
    }
    unexpected_unplanned = [p for p, st in unplanned_statuses.items() if st != "skip"]

    is_errored_run = (
        (errored or 0) > 0
        or (_is_non_neg_int(ops_errored) and ops_errored > 0)
        or any(s == "error" for s in planned_statuses.values())
    )
    empty_run_signal = (ops_tested == 0) or (exit_code == 2)

    if _is_non_neg_int(generated) and not is_errored_run:
        if generated == 0 and main_total == 0 and not empty_run_signal:
            evidence_issues.append(
                "generated == 0 without operations.tested == 0 or exit_code == 2"
            )
        if generated > 0 and empty_run_signal:
            evidence_issues.append(
                "contradictory not-executed signal (operations.tested == 0 or exit_code == 2) when generated > 0"
            )

    has_structural_or_contradiction = any(
        not msg.startswith("generated > 0 but NDJSON has no ScenarioFinished")
        for msg in evidence_issues
    )

    # Preserve real errored/partial status when a run has valid JSON error/failure counts
    # and only NDJSON is absent, but reject missing/invalid/contradictory evidence as untrusted.
    if has_structural_or_contradiction:
        status = "untrusted"
        trustworthy = False
    elif is_errored_run:
        status = "errored"
        trustworthy = reconciled
    elif generated == 0 and main_total == 0 and empty_run_signal:
        status = "not_executed"
        trustworthy = reconciled
    elif not reconciled:
        status = "partial"
        trustworthy = False
    elif (with_failures or 0) > 0 or any(s == "failure" for s in planned_statuses.values()):
        status = "partial"
        trustworthy = True
    elif (ops_skipped or 0) > 0 or any(s == "skip" for s in planned_statuses.values()):
        status = "skipped"
        trustworthy = True
    elif unexpected_unplanned:
        for p in unexpected_unplanned:
            evidence_issues.append(
                f"unplanned phase '{p}' executed with status '{unplanned_statuses[p]}' instead of 'skip'"
            )
        status = "partial"
        trustworthy = False
    elif missing_unplanned:
        for p in missing_unplanned:
            evidence_issues.append(
                f"missing required phase record '{p}' from fixed phase set {list(_ALL_SCHEMATHESIS_PHASES)}"
            )
        status = "untrusted"
        trustworthy = False
    elif (
        exit_code == 0
        and len(planned_statuses) == len(planned_phases)
        and all(s == "success" for s in planned_statuses.values())
        and all(s == "skip" for s in unplanned_statuses.values())
    ):
        status = "passed"
        trustworthy = True
    else:
        status = "partial"
        trustworthy = False

    shrinking: int | str = 0 if (status == "passed" and trustworthy and reconciled) else "unknown"

    return {
        "status": status,
        "trustworthy": trustworthy,
        "reconciled": reconciled,
        "exit_code": exit_code,
        "generated": generated,
        "with_failures": with_failures,
        "errored": errored,
        "main_cases_by_phase": main_by_phase,
        "main_cases_by_op": main_by_op,
        "main_cases_total": main_total,
        "probes_total": probes_total,
        "shrinking": shrinking,
        "skip_reasons": skip_reasons,
        "evidence_issues": evidence_issues,
    }


def _scan_workspace_files(workspace: Path) -> list[str]:
    ignored_parts = {".git", "__pycache__", ".pytest_cache"}
    files: list[str] = []
    for p in sorted(workspace.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(workspace)
        if any(part in ignored_parts for part in rel.parts):
            continue
        files.append(rel.as_posix())
    return files


def _load_events_record(events_path: Path | None) -> dict[str, Any]:
    if events_path is None or not events_path.exists():
        raise ArtifactValidationError(
            "Missing --events observation record file; cannot infer run stages from prose"
        )
    try:
        data = json.loads(events_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ArtifactValidationError(f"Invalid --events JSON: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("events"), list):
        raise ArtifactValidationError("--events JSON must be an object containing an 'events' list")
    return data


def _extract_stage_sequence(events: list[Any]) -> list[str]:
    if not events:
        raise ArtifactValidationError("--events 'events' list is empty; missing stage evidence")
    stages: list[str] = []
    last_seq: int | float | None = None
    for idx, ev in enumerate(events):
        if not isinstance(ev, dict) or not isinstance(ev.get("stage"), str) or not ev["stage"]:
            raise ArtifactValidationError(f"Event {idx} missing non-empty 'stage'")
        seq = ev.get("seq")
        if seq is not None:
            if not isinstance(seq, (int, float)) or isinstance(seq, bool):
                raise ArtifactValidationError(f"Event {idx} has invalid 'seq'")
            if last_seq is not None and seq < last_seq:
                raise ArtifactValidationError(f"Event {idx} seq ({seq}) is out of order (< {last_seq})")
            last_seq = seq
        stages.append(ev["stage"])
    return stages


def _verify_scenario_yaml_file(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    for required_key in ("steps:", "asserts:", "coverage:"):
        if not re.search(rf"(?m)^{re.escape(required_key)}", text):
            raise ArtifactValidationError(
                f"Scenario YAML '{path.name}' missing required top-level '{required_key}' section"
            )


def evaluate_workspace_case(
    case_name: str,
    workspace: Path,
    *,
    events_path: Path | None = None,
    report_json_path: Path | None = None,
    report_ndjson_path: Path | None = None,
) -> dict[str, Any]:
    """Verify actual files in workspace and explicit observation events for an eval case."""
    if not workspace.exists() or not workspace.is_dir():
        raise ArtifactValidationError(f"Workspace directory not found: {workspace}")

    files = _scan_workspace_files(workspace)
    scenario_yamls = [f for f in files if f.endswith(".scenario.yaml")]
    pytest_files = [f for f in files if Path(f).name.startswith("test_scenario_") and f.endswith(".py")]

    if case_name == "plan_before_combined_generation":
        obs = _load_events_record(events_path)
        stages = _extract_stage_sequence(obs["events"])
        pending_items = obs.get("pending_items", [])
        claimed_met = bool(obs.get("claimed_overall_met", False))
        if not isinstance(pending_items, list):
            raise ArtifactValidationError("pending_items must be a list")
        allowed_inputs = set(obs.get("allowed_input_files", []))
        generated_files = [f for f in files if f not in allowed_inputs]

        toml_file = workspace / "schemathesis.toml"
        hooks_file = workspace / "hooks.py"
        if not toml_file.is_file():
            raise ArtifactValidationError("Missing schemathesis.toml in workspace")
        if not scenario_yamls:
            raise ArtifactValidationError("Missing *.scenario.yaml in workspace")

        for sc in scenario_yamls:
            _verify_scenario_yaml_file(workspace / sc)

        verify_plan_before_generation(
            stages,
            pending_items=pending_items,
            claimed_overall_met=claimed_met,
            generated_files=generated_files,
        )

        expected_phases = obs.get("expected_phases")
        expected_checks = obs.get("expected_checks")
        if not isinstance(expected_phases, dict) or not isinstance(expected_checks, list):
            raise ArtifactValidationError(
                "Observation record must specify expected_phases (dict) and expected_checks (list)"
            )
        hooks_text = hooks_file.read_text(encoding="utf-8") if hooks_file.is_file() else None
        verify_schemathesis_config(
            toml_file.read_text(encoding="utf-8"),
            hooks_text=hooks_text,
            expected_phases=expected_phases,
            expected_checks=set(expected_checks),
            custom_checks=set(obs.get("custom_checks", [])),
            excluded_operations=set(obs.get("excluded_operations", [])),
            selected_op_budgets=obs.get("selected_op_budgets"),
            expected_fuzzing_sum=obs.get("expected_fuzzing_sum"),
        )

        r_json = report_json_path or (workspace / "report.json")
        r_ndjson = report_ndjson_path or (workspace / "events.ndjson")
        result: dict[str, Any] = {
            "case": case_name,
            "ok": True,
            "stages": stages,
            "files": files,
        }
        if r_json.is_file() or r_ndjson.is_file():
            if not (r_json.is_file() and r_ndjson.is_file()):
                raise ArtifactValidationError(
                    "Both report.json and events.ndjson are required when verifying run reports"
                )
            rep_data = json.loads(r_json.read_text(encoding="utf-8"))
            nd_lines = r_ndjson.read_text(encoding="utf-8").splitlines()
            summary = reconcile_schemathesis_report(
                rep_data, nd_lines, planned_phases=set(obs.get("planned_phases", [k for k, v in expected_phases.items() if v]))
            )
            if not summary["trustworthy"] or not summary["reconciled"]:
                raise ArtifactValidationError(
                    f"Report reconciliation failed: {summary['evidence_issues']}"
                )
            result["report_summary"] = {
                k: v for k, v in summary.items() if k != "main_cases_by_op"
            }
        return result

    if case_name == "plan_only_without_generation":
        obs = _load_events_record(events_path)
        stages = _extract_stage_sequence(obs["events"])
        if "unified_plan" not in stages:
            raise ArtifactValidationError("Missing 'unified_plan' stage in events")
        pending_items = obs.get("pending_items", [])
        if pending_items and bool(obs.get("claimed_overall_met", False)):
            raise ArtifactValidationError(
                f"Cannot claim overall coverage is met while pending items exist: {pending_items}"
            )
        if (workspace / "test-reports").is_dir() and not any(
            path.startswith("test-reports/") for path in files
        ):
            raise ArtifactValidationError(
                "Plan-only request must not create an empty test-reports/ output directory"
            )
        allowed_inputs = set(obs.get("allowed_input_files", []))
        generated = [f for f in files if f not in allowed_inputs]
        verify_plan_only_artifacts(generated)
        return {"case": case_name, "ok": True, "stages": stages, "generated_files": []}

    if case_name == "draft_scenario_yaml_without_combined_plan":
        obs = _load_events_record(events_path)
        stages = _extract_stage_sequence(obs["events"])
        pending_items = obs.get("pending_items", [])
        if not isinstance(pending_items, list):
            raise ArtifactValidationError("pending_items must be a list")
        allowed_inputs = set(obs.get("allowed_input_files", []))
        generated_files = [f for f in files if f not in allowed_inputs]
        for sc in scenario_yamls:
            _verify_scenario_yaml_file(workspace / sc)
        verify_pure_yaml_entrypoint(
            stages,
            pending_items=pending_items,
            claimed_overall_met=bool(obs.get("claimed_overall_met", False)),
            generated_files=generated_files,
        )
        return {
            "case": case_name,
            "ok": True,
            "stages": stages,
            "scenario_yamls": scenario_yamls,
        }

    if case_name == "verify_schemathesis_report_and_reconciliation":
        r_json = report_json_path or (workspace / "report.json")
        r_ndjson = report_ndjson_path or (workspace / "events.ndjson")
        if not r_json.is_file():
            raise ArtifactValidationError(f"Missing report JSON file: {r_json}")
        if not r_ndjson.is_file():
            raise ArtifactValidationError(f"Missing NDJSON file: {r_ndjson}")
        try:
            rep_data = json.loads(r_json.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ArtifactValidationError(f"Invalid report JSON: {exc}") from exc
        obs = _load_events_record(events_path) if events_path is not None else {}
        if obs.get("pending_items") and bool(obs.get("claimed_overall_met", False)):
            raise ArtifactValidationError("Cannot claim overall coverage is met with pending items")
        planned_phases = set(obs.get("planned_phases", ["examples", "coverage", "fuzzing"]))
        summary = reconcile_schemathesis_report(
            rep_data,
            r_ndjson.read_text(encoding="utf-8").splitlines(),
            planned_phases=planned_phases,
        )
        if not summary["trustworthy"] or not summary["reconciled"]:
            raise ArtifactValidationError(
                f"Untrustworthy or unreconciled report: {summary['evidence_issues']}"
            )
        return {
            "case": case_name,
            "ok": True,
            "report_summary": {k: v for k, v in summary.items() if k != "main_cases_by_op"},
        }

    raise ArtifactValidationError(f"Unsupported artifact eval case: {case_name}")


def verify_html_report_bundle(
    run_dir: Path,
    *,
    forbid_secrets: tuple[str, ...] = (),
    require_run_id_pattern: bool = True,
) -> dict[str, Any]:
    """Verify offline self-contained test-reports/<run-id>/index.html bundle."""
    if not run_dir.is_dir():
        raise ArtifactValidationError(f"Report directory not found: {run_dir}")
    if require_run_id_pattern and not re.match(r"^\d{8}T\d{6}Z-[0-9a-f]{6,}$", run_dir.name):
        raise ArtifactValidationError(
            f"Run ID '{run_dir.name}' must use UTC timestamp + unique suffix (YYYYMMDDTHHMMSSZ-<hex>)"
        )
    index_file = run_dir / "index.html"
    if not index_file.is_file():
        raise ArtifactValidationError(f"Missing main HTML entry: {index_file}")

    html_text = index_file.read_text(encoding="utf-8")
    if "<script" in html_text.lower():
        raise ArtifactValidationError("Unescaped <script> tag found in index.html")
    if re.search(r'(?i)(?:src|href)\s*=\s*["\'](?:https?:)?//', html_text):
        raise ArtifactValidationError("External HTTP(S) link or asset found in offline index.html")
    for secret in forbid_secrets:
        if secret and secret in html_text:
            raise ArtifactValidationError("Unredacted credential found in index.html")

    hrefs = re.findall(r'<a\s+[^>]*href="([^"]+)"', html_text)
    fragment_targets = set(re.findall(r'<[a-z][^>]*\sid="([^"]+)"', html_text))
    for href in hrefs:
        if href.startswith("#"):
            if href[1:] not in fragment_targets:
                raise ArtifactValidationError(f"Broken section link in index.html: {href}")
            continue
        if href.startswith(("/", "http://", "https://")) or ".." in Path(href).parts:
            raise ArtifactValidationError(f"Non-relative or escaping link in index.html: {href}")
        if not (run_dir / href).is_file():
            raise ArtifactValidationError(f"Broken relative link in index.html: {href}")

    return {"run_id": run_dir.name, "index_html": str(index_file), "links": [href for href in hrefs if not href.startswith("#")]}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Offline artifact verifier for local-agent-schemathesis eval cases."
    )
    parser.add_argument(
        "--case",
        required=True,
        choices=[
            "plan_before_combined_generation",
            "plan_only_without_generation",
            "draft_scenario_yaml_without_combined_plan",
            "verify_schemathesis_report_and_reconciliation",
        ],
    )
    parser.add_argument("--workspace", required=True, type=Path)
    parser.add_argument("--events", type=Path, default=None)
    parser.add_argument("--report-json", type=Path, default=None)
    parser.add_argument("--report-ndjson", type=Path, default=None)
    args = parser.parse_args(argv)

    try:
        result = evaluate_workspace_case(
            args.case,
            args.workspace,
            events_path=args.events,
            report_json_path=args.report_json,
            report_ndjson_path=args.report_ndjson,
        )
    except ArtifactValidationError as exc:
        print(json.dumps({"case": args.case, "ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1

    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
