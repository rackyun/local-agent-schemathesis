#!/usr/bin/env python3
"""Render an offline, self-contained HTML test report under test-reports/<run-id>/index.html."""

from __future__ import annotations

import argparse
import ast
import html
import json
import re
import sys
import uuid
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
EVALS_DIR = REPO_ROOT / "evals"
if str(EVALS_DIR) not in sys.path:
    sys.path.insert(0, str(EVALS_DIR))

from verify_artifacts import reconcile_schemathesis_report  # noqa: E402

_SECRET_PATTERNS = [
    (re.compile(r"(?i)(Authorization\s*:\s*Bearer\s+)[^\s\"']+"), r"\1[Filtered]"),
    (re.compile(r"(?i)(Bearer\s+)[A-Za-z0-9._\-+=]+"), r"\1[Filtered]"),
    (re.compile(r"(?i)(Authorization\s*:\s*Basic\s+)[^\s\"']+"), r"\1[Filtered]"),
    (re.compile(r"(?i)((?:X-API-Key|Api-Key|X-Auth-Token)\s*:\s*)[^\s\"']+"), r"\1[Filtered]"),
    (re.compile(r"(?i)((?:API_TOKEN|TOKEN|PASSWORD|SECRET|API_KEY)\s*=\s*)[^\s\"']+"), r"\1[Filtered]"),
]

_STATUS_LABELS = {
    "passed": ("通过", "ok"),
    "errored": ("错误", "err"),
    "not_executed": ("未执行（空跑）", "warn"),
    "skipped": ("跳过", "warn"),
    "partial": ("部分完成", "warn"),
    "untrusted": ("不可采信", "err"),
    "missing": ("缺失", "err"),
}

_STATUS_SEVERITY = {
    "untrusted": 6,
    "errored": 5,
    "missing": 4,
    "partial": 3,
    "not_executed": 2,
    "skipped": 1,
    "passed": 0,
}


def _combine_status_keys(statuses: list[str]) -> str:
    """Return the most severe status across evidence tracks without downgrading errors/empty/untrusted."""
    valid = [s for s in statuses if s in _STATUS_SEVERITY]
    if not valid:
        return "missing"
    return max(valid, key=lambda s: _STATUS_SEVERITY[s])


def _extract_required_total(cov_json: dict[str, Any]) -> tuple[int | None, str]:
    """Return (fixed denominator or None, human note) without fabricating N=0."""
    if "required_total" in cov_json:
        raw = cov_json["required_total"]
        key_name = "required_total"
    elif "n" in cov_json:
        raw = cov_json["n"]
        key_name = "n"
    else:
        return None, "分母未知（未提供 required_total）"
    if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 0:
        return raw, f"固定分母 N={raw}"
    return None, f"分母未知（{key_name} 非有效非负整数）"


def _has_coverage_gap(cov_json: dict[str, Any], req_total: int | None) -> bool:
    if req_total is None or req_total == 0:
        return True
    raw_gaps = cov_json.get("gaps")
    if isinstance(raw_gaps, dict) and any(raw_gaps.get(k) for k in ("planned", "generated", "executed", "passed")):
        return True
    if isinstance(raw_gaps, list) and raw_gaps:
        return True
    for k in ("planned", "generated", "executed", "passed"):
        val = cov_json.get(k, 0)
        if not isinstance(val, int) or isinstance(val, bool) or val < req_total:
            return True
    return False


def generate_run_id() -> str:
    """Return a collision-resistant UTC timestamp + hex suffix run ID."""
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"{ts}-{uuid.uuid4().hex[:6]}"


def sanitize_text(value: Any) -> str:
    """Redact credentials and coerce to plain string before HTML escaping."""
    text = "" if value is None else str(value)
    for pattern, repl in _SECRET_PATTERNS:
        text = pattern.sub(repl, text)
    return text


def esc(value: Any) -> str:
    return html.escape(sanitize_text(value), quote=True)


_FIELD_LABELS = {
    "operation": "接口",
    "check": "检查项",
    "type": "类型",
    "title": "标题",
    "message": "消息",
    "detail": "详情",
    "request": "请求",
    "response": "响应",
    "method": "请求方法",
    "url": "地址",
    "status_code": "响应状态码",
    "headers": "请求或响应头",
    "body": "正文",
    "expected": "预期",
    "actual": "实际",
    "reason": "原因",
    "id": "标识",
}
_SECRET_FIELDS = {
    "authorization", "proxyauthorization", "xapikey", "apikey", "xauthtoken",
    "apitoken", "authtoken", "token", "accesstoken", "refreshtoken", "password", "secret",
    "clientsecret", "cookie", "setcookie",
}
_JSON_DECODER = json.JSONDecoder()
_STRUCTURED_START = re.compile(r'[\[{("]')
_MAX_DIAGNOSTIC_CHARS = 262_144
_MAX_STRUCTURED_CANDIDATES = 2_048
_DIAGNOSTIC_LIMIT_NOTE = '<span class="muted">明细超出展示范围，完整内容见本轮证据</span>'


def _is_secret_field(key: str) -> bool:
    return key.lower().replace("-", "").replace("_", "") in _SECRET_FIELDS


def _render_diagnostic(value: Any, depth: int = 0) -> str:
    if depth >= 24:
        return '<span class="muted">层级过深，完整内容见证据文件</span>'
    if isinstance(value, dict):
        if not value:
            return '<span class="muted">空对象</span>'
        header_name = value.get("name")
        named_secret = isinstance(header_name, str) and _is_secret_field(header_name)
        rows = []
        for key, item in value.items():
            field = str(key)
            label = _FIELD_LABELS.get(field, field)
            masked = _is_secret_field(field) or (named_secret and field == "value")
            detail = "[Filtered]" if masked else _render_diagnostic(item, depth + 1)
            rows.append(f'<dt>{esc(label)}</dt><dd>{detail}</dd>')
        return f'<dl class="fields">{"".join(rows)}</dl>'
    if isinstance(value, (list, tuple, set)):
        if not value:
            return '<span class="muted">空列表</span>'
        if (
            isinstance(value, (list, tuple)) and len(value) == 2
            and isinstance(value[0], str) and _is_secret_field(value[0])
        ):
            return _render_diagnostic({value[0]: value[1]}, depth + 1)
        items = "".join(f"<li>{_render_diagnostic(item, depth + 1)}</li>" for item in value)
        return f'<ol class="diagnostic-list">{items}</ol>'
    if isinstance(value, str):
        return _render_diagnostic_text(value, depth)
    if isinstance(value, bool):
        return "是" if value else "否"
    return "—" if value is None else esc(value)


def _structured_text_at(text: str, start: int) -> tuple[Any, int] | None:
    opening = text[start]
    try:
        value, end = _JSON_DECODER.raw_decode(text, start)
    except json.JSONDecodeError:
        # Pytest may emit a standalone Python container. Keep that fallback line-scoped.
        if opening not in "{[(":
            return None
        line_start = text.rfind("\n", 0, start) + 1
        if text[line_start:start].strip():
            return None
        line_end = text.find("\n", start)
        if line_end < 0:
            line_end = len(text)
        if line_end - start > 16_384:
            return None
        try:
            value, end = ast.literal_eval(text[start:line_end].strip()), line_end
        except (ValueError, SyntaxError, RecursionError):
            return None
    if opening == "[" and isinstance(value, list) and len(value) == 1 and type(value[0]) in (int, str):
        # Preserve common path and expression subscripts such as /orders/[7] and values[0].
        before = text[start - 1] if start else ""
        after = text[end:end + 1]
        if before and (before.isalnum() or before in "_./\\") or after in ("/", "\\"):
            return None
    if isinstance(value, str) and value.lstrip().startswith(("{", "[")):
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            return None
    return (value, end) if isinstance(value, (dict, list, tuple)) else None


def _render_diagnostic_text(text: str, depth: int) -> str:
    """Replace parsed containers while retaining the escaped text around each fragment."""
    if len(text) > _MAX_DIAGNOSTIC_CHARS:
        return _DIAGNOSTIC_LIMIT_NOTE

    parts = []
    cursor = plain_start = 0
    for _ in range(_MAX_STRUCTURED_CANDIDATES):
        candidate = _STRUCTURED_START.search(text, cursor)
        if candidate is None:
            break
        start = candidate.start()
        try:
            record = _structured_text_at(text, start)
        except (ValueError, RecursionError):
            return "".join(parts) + _DIAGNOSTIC_LIMIT_NOTE
        if record is None:
            cursor = start + 1
            continue
        if start > plain_start:
            parts.append(f'<span class="diagnostic-text">{esc(text[plain_start:start])}</span>')
        value, cursor = record
        parts.append(_render_diagnostic(value, depth + 1))
        plain_start = cursor
    else:
        # The unscanned tail may contain structured credentials. Leave it in the evidence.
        if _STRUCTURED_START.search(text, cursor) is not None:
            return "".join(parts) + _DIAGNOSTIC_LIMIT_NOTE

    if plain_start < len(text):
        parts.append(f'<span class="diagnostic-text">{esc(text[plain_start:])}</span>')
    return "".join(parts) or "—"


def _render_diagnostic_group(title: str, records: Any) -> str:
    if records is None or records == []:
        return ""
    format_note = "" if isinstance(records, list) else '<p class="muted">证据字段应为列表</p>'
    return f"<section><h3>{title}</h3>{format_note}{_render_diagnostic(records)}</section>"


def _load_json_safe(path: Path) -> tuple[Any | None, str | None]:
    if not path.is_file():
        return None, f"缺失文件：{path.name}"
    try:
        return json.loads(path.read_text(encoding="utf-8")), None
    except (OSError, ValueError, RecursionError) as exc:
        return None, f"解析失败（{path.name}）：{exc}"


def _parse_junit_xml(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {"present": False, "error": f"缺失文件：{path.name}", "cases": []}
    try:
        root = ET.fromstring(path.read_text(encoding="utf-8"))
        suites = root.findall("testsuite") if root.tag == "testsuites" else [root]
        if any(suite.tag != "testsuite" for suite in suites):
            raise ValueError("预期 testsuite 元素")
        total, failures, errors, skipped = (
            sum(int(suite.get(field, "0") or "0") for suite in suites)
            for field in ("tests", "failures", "errors", "skipped")
        )
        duration = sum(float(suite.get("time", "0") or "0") for suite in suites)
    except (OSError, ET.ParseError, ValueError):
        return {"present": False, "error": "JUnit XML 解析失败：无法读取或格式无效", "cases": []}

    cases: list[dict[str, Any]] = []
    for suite in suites:
        for tc in suite.findall("testcase"):
            name = tc.attrib.get("name", "<unknown>")
            cls = tc.attrib.get("classname", "")
            t = tc.attrib.get("time", "0")
            fail_el = tc.find("failure")
            err_el = tc.find("error")
            skip_el = tc.find("skipped")
            if fail_el is not None:
                st = "失败"
                detail_element = fail_el
            elif err_el is not None:
                st = "错误"
                detail_element = err_el
            elif skip_el is not None:
                st = "跳过"
                detail_element = skip_el
            else:
                st = "通过"
                detail_element = None
            detail: Any = None
            if detail_element is not None:
                message = detail_element.get("message")
                body = detail_element.text
                detail = {"message": message, "body": body} if message and body and message != body else message or body
            cases.append(
                {
                    "classname": cls,
                    "name": name,
                    "time": t,
                    "status": st,
                    "detail": detail,
                }
            )

    if total == 0 and cases:
        total = len(cases)
    passed = max(0, total - failures - errors - skipped)
    return {
        "present": True,
        "error": None,
        "tests": total,
        "passed": passed,
        "failures": failures,
        "errors": errors,
        "skipped": skipped,
        "time": round(duration, 3),
        "cases": cases,
    }


def _collect_existing_links(run_dir: Path) -> list[tuple[str, str]]:
    """Return (relative_href, label) only for deliverable files that exist on disk."""
    candidates = [
        ("schemathesis/index.html", "Schemathesis 原生 HTML 报告"),
        ("evidence/report.json", "Schemathesis 结构化 JSON 报告"),
        ("evidence/events.ndjson", "Schemathesis NDJSON 阶段事件"),
        ("evidence/test_regression.py", "Schemathesis 生成的 pytest 复现文件"),
        ("evidence/junit.xml", "Pytest JUnit XML 证据"),
        ("evidence/pytest.log", "Pytest 执行日志"),
        ("evidence/scenario-coverage.json", "多接口场景逻辑覆盖数据"),
    ]
    return [(rel, label) for rel, label in candidates if (run_dir / rel).is_file()]


def _render_badge(status_key: str, custom_label: str | None = None) -> str:
    label, cls = _STATUS_LABELS.get(status_key, ("未知", "warn"))
    if custom_label:
        label = custom_label
    return f'<span class="badge badge-{cls}">{esc(label)}</span>'


_PHASE_NAMES = ("examples", "coverage", "fuzzing", "stateful")
_COVERAGE_LABELS = (("planned", "计划"), ("generated", "已生成"), ("executed", "已执行"), ("passed", "已通过"))


def _chart_row(label: str, text: str, value: int | None, maximum: int) -> str:
    bar = (
        f'<progress aria-hidden="true" value="{value}" max="{maximum}"></progress>'
        if value is not None else ""
    )
    return f'<li><div><span>{esc(label)}</span><strong>{esc(text)}</strong></div>{bar}</li>'


def _coverage_measure(value: Any, total: int | None) -> tuple[str, int | None]:
    if value is None:
        return "计数未知", None
    if type(value) is not int or value < 0:
        return "计数无效", None
    if total is None:
        return f"{value}（分母未知）", None
    if total == 0:
        return f"{value}/0（N/A）", None
    if value > total:
        return f"{value}/{total}（计数超出分母）", None
    return f"{value}/{total}（{value / total:.1%}）", value


def render_report(
    run_dir: Path,
    *,
    mode: str,
    planned_phases: set[str],
    title: str | None = None,
    schemathesis_exit_code: int | None = None,
    pytest_exit_code: int | None = None,
    max_examples: str | None = None,
) -> Path:
    """Build test-reports/<run-id>/index.html from whatever evidence exists in run_dir."""
    run_dir.mkdir(parents=True, exist_ok=True)
    evidence_dir = run_dir / "evidence"
    run_id = run_dir.name
    generated_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")

    report_json, json_err = _load_json_safe(evidence_dir / "report.json")
    ndjson_path = evidence_dir / "events.ndjson"
    ndjson_missing = not ndjson_path.is_file()
    ndjson_error = None
    ndjson_lines = []
    if not ndjson_missing:
        try:
            ndjson_lines = ndjson_path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeError):
            ndjson_error = "无法读取 UTF-8 阶段事件文件"

    st_summary: dict[str, Any] | None = None
    if mode in {"single", "combined"} or report_json is not None or not ndjson_missing:
        if report_json is not None:
            st_summary = reconcile_schemathesis_report(
                report_json, ndjson_lines, planned_phases=planned_phases
            )
            if ndjson_error:
                st_summary["status"] = "untrusted"
                st_summary["trustworthy"] = st_summary["reconciled"] = False
                st_summary["shrinking"] = "unknown"
                st_summary["evidence_issues"].append(ndjson_error)
        else:
            st_summary = {
                "status": "missing",
                "trustworthy": False,
                "reconciled": False,
                "exit_code": schemathesis_exit_code,
                "generated": None,
                "with_failures": None,
                "errored": None,
                "main_cases_by_phase": {},
                "main_cases_total": 0,
                "probes_total": 0,
                "shrinking": "unknown",
                "skip_reasons": [],
                "evidence_issues": [json_err or "缺少 report.json"],
            }

    junit_info = (
        _parse_junit_xml(evidence_dir / "junit.xml")
        if mode in {"scenario", "combined"} or (evidence_dir / "junit.xml").is_file()
        else None
    )
    cov_json, cov_err = (
        _load_json_safe(evidence_dir / "scenario-coverage.json")
        if (evidence_dir / "scenario-coverage.json").is_file()
        else (None, None)
    )
    if (evidence_dir / "scenario-coverage.json").is_file() and cov_err is None and not isinstance(cov_json, dict):
        cov_err = "场景覆盖证据应为对象（scenario-coverage.json）"
    pytest_log_path = evidence_dir / "pytest.log"
    pytest_log_text = (
        pytest_log_path.read_text(encoding="utf-8", errors="replace")
        if pytest_log_path.is_file()
        else None
    )

    # Compute per-track status and keep the most severe status at page header.
    st_status: str | None = None
    if st_summary is not None:
        st_status = st_summary["status"]
        if st_status == "passed" and not st_summary["trustworthy"]:
            st_status = "untrusted"

    py_status: str | None = None
    if junit_info is not None or cov_json is not None or cov_err is not None:
        if cov_err:
            py_status = "untrusted"
        elif junit_info is None or not junit_info["present"]:
            py_status = "missing"
        elif junit_info["errors"] > 0:
            py_status = "errored"
        elif junit_info["tests"] == 0 and pytest_exit_code in (None, 0, 5):
            py_status = "not_executed"
        elif junit_info["failures"] > 0 or (pytest_exit_code not in (None, 0)):
            py_status = "partial"
        elif junit_info["skipped"] > 0:
            py_status = "skipped"
        elif isinstance(cov_json, dict):
            req_total, _ = _extract_required_total(cov_json)
            has_gap = _has_coverage_gap(cov_json, req_total)
            if cov_json.get("claimed_overall_met") is True and (
                cov_json.get("pending") or cov_json.get("cleanup_failed") or has_gap
            ):
                py_status = "untrusted"
            elif cov_json.get("pending") or cov_json.get("cleanup_failed") or has_gap:
                py_status = "partial"
            else:
                py_status = "passed"
        else:
            py_status = "passed"

    track_statuses = [s for s in (st_status, py_status) if s is not None]
    overall_key = _combine_status_keys(track_statuses)

    track_badges: list[str] = []
    if st_status is not None:
        track_badges.append(f"<span><strong>Schemathesis:</strong> {_render_badge(st_status)}</span>")
    if py_status is not None:
        track_badges.append(f"<span><strong>Pytest 场景:</strong> {_render_badge(py_status)}</span>")

    existing_links = _collect_existing_links(run_dir)
    missing_notes: list[str] = []
    if mode in {"single", "combined"}:
        if not (run_dir / "schemathesis" / "index.html").is_file():
            missing_notes.append("schemathesis/index.html（未生成原生 HTML 报告）")
        if json_err:
            missing_notes.append(f"evidence/report.json（{json_err}）")
        if ndjson_missing:
            missing_notes.append("evidence/events.ndjson（缺失阶段事件文件，无法分阶段对账）")
        elif ndjson_error:
            missing_notes.append(f"evidence/events.ndjson（{ndjson_error}）")
    if mode in {"scenario", "combined"}:
        if junit_info and not junit_info["present"]:
            missing_notes.append(f"evidence/junit.xml（{junit_info['error']}）")
        if not pytest_log_path.is_file():
            missing_notes.append("evidence/pytest.log（未提供原始运行日志）")

    nav = []
    metrics = []
    charts = []
    phase_counts = dict.fromkeys(_PHASE_NAMES)
    if st_summary is not None:
        nav.append('<a href="#schemathesis-results">Schemathesis 明细</a>')
        stages = report_json.get("phases") if isinstance(report_json, dict) else None
        can_chart = st_summary["trustworthy"] and st_summary["reconciled"] and not ndjson_missing
        if can_chart:
            counts = st_summary["main_cases_by_phase"]
            for phase in _PHASE_NAMES:
                zero_confirmed = phase in stages and (st_summary["main_cases_total"] == 0 or stages[phase]["status"] == "skip")
                phase_counts[phase] = counts.get(phase, 0 if zero_confirmed else None)
            metrics.extend((
                ("非探针主用例", st_summary["main_cases_total"]),
                ("探针请求", st_summary["probes_total"]),
            ))
            scale = max(1, *counts.values()) if counts else 1
            rows = "".join(
                _chart_row(phase, str(count) if count is not None else "未知", count, scale)
                for phase, count in phase_counts.items()
            )
            charts.append(
                f'<section class="card" id="phase-chart"><h2>各阶段主用例</h2>'
                f'<p class="muted">非探针计数 · 同一尺度 0–{scale}</p><ul class="chart">{rows}</ul></section>'
            )
        else:
            charts.append('<section class="card"><h2>各阶段主用例</h2>'
                          '<p>阶段数据无法对账，请查看证据与阶段明细。</p></section>')

    coverage = {}
    if py_status is not None or pytest_log_text is not None:
        nav.append('<a href="#scenario-results">场景覆盖与 Pytest</a>')
        if junit_info and junit_info["present"]:
            metrics.append(("Pytest 用例", junit_info["tests"]))
            metrics.append(("Pytest 失败 / 错误", f"{junit_info['failures']} / {junit_info['errors']}"))
        if isinstance(cov_json, dict):
            total, denominator_note = _extract_required_total(cov_json)
            coverage = {key: _coverage_measure(cov_json.get(key), total) for key, _ in _COVERAGE_LABELS}
            has_bars = any(value is not None for _, value in coverage.values())
            rows = "".join(_chart_row(label, *coverage[key], total or 1) for key, label in _COVERAGE_LABELS)
            chart_id = ' id="coverage-chart"' if has_bars else ""
            charts.append(
                f'<section class="card"{chart_id}><h2>Agent 场景覆盖</h2>'
                f'<p class="muted">{esc(denominator_note)}</p><ul class="chart">{rows}</ul></section>'
            )
        else:
            charts.append('<section class="card"><h2>Agent 场景覆盖</h2>'
                          '<p>缺少可读取的覆盖计数，请查看本轮证据。</p></section>')

    nav.append('<a href="#evidence">本轮证据</a>')
    metrics_html = "".join(f'<div><dt>{esc(label)}</dt><dd>{esc(value)}</dd></div>' for label, value in metrics)
    needs_attention = overall_key in {"untrusted", "errored", "partial", "missing"}
    mode_label = {"single": "单接口", "scenario": "多接口场景", "combined": "联合测试"}.get(mode, mode)

    # Build HTML sections
    parts: list[str] = []
    report_title = title or "API 测试分析报告"
    parts.append(
        f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(report_title)}</title>
<style>
  :root {{ --bg:#eef3f8; --card:#ffffff; --fg:#0f172a; --muted:#475569; --border:#e2e8f0;
           --ok:#166534; --ok-bg:#dcfce7; --warn:#92400e; --warn-bg:#fef3c7; --err:#991b1b; --err-bg:#fee2e2; --link:#1455a3; --chart:#165e83; }}
  * {{ box-sizing: border-box; }}
  body {{ overflow-wrap:anywhere; margin:0; padding:24px; font:14px/1.6 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif; background:var(--bg); color:var(--fg); }}
  .container {{ max-width:1080px; margin:0 auto; }}
  .card {{ background:var(--card); border:1px solid var(--border); border-radius:14px; padding:20px 24px; margin-bottom:16px; }}
  h1 {{ margin:0 0 12px; font-size:clamp(22px, 4vw, 32px); line-height:1.3; }}
  .hero {{ border-top:5px solid var(--chart); }}
  .dashboard {{ display:grid; gap:16px; grid-template-columns:repeat(auto-fit,minmax(min(100%, 340px), 1fr)); }}
  .metrics {{ display:grid; gap:10px; grid-template-columns:repeat(auto-fit,minmax(min(100%, 126px),1fr)); margin:18px 0 12px; }}
  .metrics > div {{ background:var(--bg); padding:8px 12px; border-radius:8px; }}
  .metrics dt {{ color:var(--muted); }}
  .metrics dd {{ margin:0; font-weight:700; font-size:22px; font-variant-numeric:tabular-nums; }}
  nav {{ display:flex; gap:8px 16px; flex-wrap:wrap; padding-top:8px; }}
  nav a {{ padding:4px 0; }}
  .notice {{ background:var(--warn-bg); color:var(--warn); border-left:4px solid currentColor; padding:8px 12px; }}
  .chart {{ list-style:none; padding:0; margin:0; }}
  .chart li {{ margin:10px 0; }}
  .chart li > div {{ display:flex; justify-content:space-between; gap:8px; }}
  .chart strong {{ font-variant-numeric:tabular-nums; text-align:right; }}
  progress {{ display:block; width:100%; height:14px; accent-color:var(--chart); }}
  summary {{ cursor:pointer; font-weight:600; padding:8px 0; }}
  a:focus-visible, summary:focus-visible {{ outline:2px solid var(--link); outline-offset:3px; }}
  :target {{ scroll-margin-top:12px; }}

  h2 {{ margin:0 0 12px; font-size:16px; border-bottom:1px solid var(--border); padding-bottom:6px; }}
  .meta {{ color:var(--muted); font-size:13px; display:flex; flex-wrap:wrap; gap:16px; }}
  .badge {{ display:inline-block; padding:2px 8px; border-radius:999px; font-size:12px; font-weight:600; }}
  .badge-ok {{ background:var(--ok-bg); color:var(--ok); }}
  .badge-warn {{ background:var(--warn-bg); color:var(--warn); }}
  .badge-err {{ background:var(--err-bg); color:var(--err); }}
  table {{ width:100%; border-collapse:collapse; margin-top:8px; font-size:13px; }}
  th, td {{ border:1px solid var(--border); padding:8px 10px; text-align:left; vertical-align:top; }}
  th {{ background:#f1f5f9; font-weight:600; }}
  h3 {{ font-size:14px; margin:16px 0 6px; }}
  .fields {{ margin:4px 0; padding-left:10px; border-left:2px solid var(--border); }}
  .fields dt {{ color:var(--muted); font-weight:600; }}
  .fields dd {{ margin:0 0 6px; }}
  .diagnostic-list {{ margin:4px 0; padding-inline-start:20px; }}
  .diagnostic-list > li + li {{ margin-top:6px; }}
  .diagnostic-text {{ white-space:pre-wrap; }}
  .log {{ padding:10px; background:#f1f5f9; border-radius:6px; }}
  .log > .diagnostic-text {{ display:block; }}
  @media (max-width:600px) {{
    body {{ padding:8px; }}
    .card {{ padding:14px 12px; }}
    th, td {{ padding:6px; }}
    .fields {{ padding-left:5px; }}
    .diagnostic-list {{ padding-inline-start:14px; }}
  }}
  a {{ color:var(--link); text-decoration:none; }}
  a:hover {{ text-decoration:underline; }}
  ul {{ margin:6px 0; padding-left:20px; }}
  .muted {{ color:var(--muted); }}
</style>
</head>
<body>
<main class="container">
  <header class="card hero">
    <h1>{esc(report_title)} {_render_badge(overall_key)}</h1>
    <div class="meta">
      <span><strong>Run ID:</strong> <code>{esc(run_id)}</code></span>
      <span><strong>模式:</strong> {esc(mode_label)} <code>{esc(mode)}</code></span>
      <span><strong>生成时间:</strong> {esc(generated_at)}</span>
      <span><strong>计划阶段:</strong> {esc(", ".join(sorted(planned_phases)) or "无")}</span>
      {f'<span><strong>max-examples:</strong> {esc(max_examples)}</span>' if max_examples else ''}
      {''.join(track_badges)}
    </div>
    {f'<dl class="metrics">{metrics_html}</dl>' if metrics_html else ''}
    {'<p class="notice">本轮有需关注的结果，请查看下方轨道明细与证据。</p>' if needs_attention else ''}
    <nav aria-label="报告章节">{''.join(nav)}</nav>
  </header>
  <div class="dashboard">{''.join(charts)}</div>"""
    )

    # Deliverable links & missing evidence
    links_html = (
        "".join(f'<li><a href="{esc(href)}">{esc(label)}</a> (<code>{esc(href)}</code>)</li>' for href, label in existing_links)
        or '<li class="muted">本轮无额外可链接证据文件</li>'
    )
    missing_html = (
        "".join(f"<li>{esc(m)}</li>" for m in missing_notes)
        if missing_notes
        else '<li class="muted">无缺失预期产物</li>'
    )
    evidence_section = f"""  <section class="card" id="evidence">
    <h2>本轮产物与证据导航（相对路径）</h2>
    <ul>{links_html}</ul>
    <p class="muted" style="margin:10px 0 4px;"><strong>缺失或未生成项：</strong></p>
    <ul>{missing_html}</ul>
  </section>"""

    # Schemathesis section
    if st_summary is not None:
        phases_dict = report_json.get("phases", {}) if isinstance(report_json, dict) else {}
        ops_dict = report_json.get("operations") if isinstance(report_json, dict) else None
        if not isinstance(ops_dict, dict):
            ops_dict = {}
        phase_rows = []
        for ph in _PHASE_NAMES:
            ph_info = phases_dict.get(ph, {}) if isinstance(phases_dict, dict) else {}
            ph_status = ph_info.get("status", "缺失") if isinstance(ph_info, dict) else "缺失"
            skip_reason = ph_info.get("skip_reason") if isinstance(ph_info, dict) else None
            main_cnt = phase_counts[ph] if phase_counts[ph] is not None else "未知"
            phase_rows.append(
                f"<tr><td><code>{esc(ph)}</code></td><td>{_render_diagnostic(ph_status)}</td>"
                f"<td>{_render_diagnostic(skip_reason or '—')}</td><td>{esc(main_cnt)}</td></tr>"
            )
        issues_html = (
            "".join(f"<li>{esc(i)}</li>" for i in st_summary.get("evidence_issues", []))
            or '<li class="muted">无对账或字段异常</li>'
        )

        failures_html = ""
        if isinstance(report_json, dict):
            failures_html = (
                _render_diagnostic_group("失败明细", report_json.get("failures"))
                + _render_diagnostic_group("错误明细", report_json.get("errors"))
            )
        if not failures_html:
            failures_html = '<p class="muted">无结构化失败或错误明细</p>'

        parts.append(
            f"""  <section class="card" id="schemathesis-results">
    <h2>Schemathesis 契约与模糊测试判定 {_render_badge(st_summary['status'])}</h2>
    <table>
      <tr><th>指标</th><th>值</th><th>说明</th></tr>
      <tr><td>退出码 (exit_code)</td><td><code>{_render_diagnostic(st_summary['exit_code'])}</code></td><td>状态以已核对证据为准（不单凭退出码判定）</td></tr>
      <tr><td>可信与对账</td><td>trustworthy={esc(st_summary['trustworthy'])}, reconciled={esc(st_summary['reconciled'])}</td><td>非探针合计 {esc(st_summary['main_cases_total'] if can_chart else '未知')} vs JSON generated {esc(st_summary['generated'])}</td></tr>
      <tr><td>主用例 / 失败 / 错误</td><td>generated={esc(st_summary['generated'])}, with_failures={esc(st_summary['with_failures'])}, errored={esc(st_summary['errored'])}</td><td>探针请求（单列）：{esc(st_summary['probes_total'] if can_chart else '未知')}</td></tr>
      <tr><td>操作覆盖</td><td>selected={_render_diagnostic(ops_dict.get('selected'))}, tested={_render_diagnostic(ops_dict.get('tested'))}, errored={_render_diagnostic(ops_dict.get('errored'))}, skipped={_render_diagnostic(ops_dict.get('skipped'))}</td><td>跳过原因：{_render_diagnostic(st_summary['skip_reasons'] or '无')}</td></tr>
      <tr><td>失败缩减（shrinking）</td><td><code>{esc(st_summary['shrinking'])}</code></td><td>仅在完整通过且对账一致时记 0，其余为 unknown</td></tr>
    </table>
    <table>
      <tr><th>阶段</th><th>状态</th><th>skip_reason</th><th>NDJSON 非探针主用例数</th></tr>
      {''.join(phase_rows)}
    </table>
    <p style="margin:10px 0 4px;"><strong>证据核验问题：</strong></p>
    <ul>{issues_html}</ul>
    <details><summary>失败与错误明细（已脱敏）</summary>{failures_html}</details>
  </section>"""
        )

    # Pytest / Multi-operation section
    if junit_info is not None or cov_json is not None or pytest_log_text is not None:
        tc_rows: list[str] = []
        if junit_info and junit_info["present"]:
            for c in junit_info["cases"]:
                tc_rows.append(
                    f"<tr><td><code>{esc(c['name'])}</code></td><td>{esc(c['status'])}</td>"
                    f"<td>{esc(c['time'])}s</td><td>{_render_diagnostic(c['detail'])}</td></tr>"
                )
            junit_summary = (
                f"tests={junit_info['tests']}, passed={junit_info['passed']}, "
                f"failures={junit_info['failures']}, errors={junit_info['errors']}, "
                f"skipped={junit_info['skipped']}, time={junit_info['time']}s"
            )
            if pytest_exit_code is not None:
                junit_summary += f", exit_code={pytest_exit_code}"
        else:
            junit_summary = junit_info["error"] if junit_info else "未提供 JUnit XML"

        cov_html = ""
        if isinstance(cov_json, dict):
            raw_gaps = cov_json.get("gaps")
            cov_rows = []
            for label_key, title_zh in _COVERAGE_LABELS:
                ratio_cell, _ = coverage[label_key]
                if isinstance(raw_gaps, dict):
                    gaps_list = raw_gaps.get(label_key, [])
                elif isinstance(raw_gaps, list) and label_key in {"generated", "executed", "passed"}:
                    gaps_list = raw_gaps
                else:
                    gaps_list = []
                cov_rows.append(
                    f"<tr><td>{esc(title_zh)}</td><td>{esc(ratio_cell)}</td>"
                    f"<td>{_render_diagnostic(gaps_list if gaps_list else '无')}</td></tr>"
                )
            cov_html = (
                f"<p><strong>场景逻辑覆盖（{esc(denominator_note)}）：</strong></p>"
                f"<table><tr><th>阶段</th><th>数量与比例</th><th>缺口逻辑 ID</th></tr>{''.join(cov_rows)}</table>"
                f"<div><strong>待确认 (pending)</strong> {_render_diagnostic(cov_json.get('pending') or '无')}</div>"
                f"<div><strong>不适用 (not_applicable)</strong> {_render_diagnostic(cov_json.get('not_applicable') or '无')}</div>"
            )
        elif cov_err:
            cov_html = f"<p class='badge badge-err'>{esc(cov_err)}</p>"

        log_html = (
            f'<details><summary>Pytest 日志（已脱敏）</summary>'
            f'<div class="log">{_render_diagnostic_text(pytest_log_text, 0)}</div></details>'
            if pytest_log_text else ""
        )

        parts.append(
            f"""  <section class="card" id="scenario-results">
    <h2>多接口 pytest 场景结果</h2>
    <p><strong>执行摘要：</strong> {esc(junit_summary)}</p>
    {f'<table><tr><th>用例</th><th>结果</th><th>耗时</th><th>详情（已脱敏）</th></tr>{"".join(tc_rows)}</table>' if tc_rows else ''}
    {cov_html}
    {log_html}
  </section>"""
        )

    parts.extend((evidence_section, "</main>\n</body>\n</html>\n"))
    out_file = run_dir / "index.html"
    out_file.write_text("\n".join(parts), encoding="utf-8")
    return out_file


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Render unified offline HTML test report under test-reports/<run-id>/index.html."
    )
    parser.add_argument("--new-run-id", action="store_true", help="Print a unique UTC run-id and exit.")
    parser.add_argument("--run-dir", type=Path, default=None, help="Target test-reports/<run-id> directory.")
    parser.add_argument("--output-root", type=Path, default=Path("test-reports"))
    parser.add_argument("--run-id", type=str, default=None)
    parser.add_argument("--mode", choices=["single", "scenario", "combined"], default="single")
    parser.add_argument("--planned-phases", type=str, default="examples,coverage,fuzzing")
    parser.add_argument("--title", type=str, default=None)
    parser.add_argument("--schemathesis-exit-code", type=int, default=None)
    parser.add_argument("--pytest-exit-code", type=int, default=None)
    parser.add_argument("--max-examples", type=str, default=None)
    args = parser.parse_args(argv)

    if args.new_run_id:
        print(generate_run_id())
        return 0

    run_dir = args.run_dir or (args.output_root / (args.run_id or generate_run_id()))
    planned = {p.strip() for p in args.planned_phases.split(",") if p.strip()}
    out = render_report(
        run_dir,
        mode=args.mode,
        planned_phases=planned,
        title=args.title,
        schemathesis_exit_code=args.schemathesis_exit_code,
        pytest_exit_code=args.pytest_exit_code,
        max_examples=args.max_examples,
    )
    print(str(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
