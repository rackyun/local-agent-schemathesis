"""Regression checks for unified plan configs, gates, and Schemathesis reports."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
from render_report import generate_run_id, render_report
from verify_artifacts import (
    ArtifactValidationError,
    evaluate_workspace_case,
    reconcile_schemathesis_report,
    verify_html_report_bundle,
    verify_plan_before_generation,
    verify_plan_only_artifacts,
    verify_schemathesis_config,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


def _extract_case_volume_artifacts() -> tuple[str, str]:
    text = (REPO_ROOT / "references" / "case-volume.md").read_text(encoding="utf-8")
    m_toml = re.search(
        r"```toml\n(# 据此生成的 schemathesis\.toml 关键片段.*?)\n```", text, re.S
    )
    m_hooks = re.search(r"```python\n(# hooks\.py.*?)\n```", text, re.S)
    assert m_toml, "Missing schemathesis.toml example in references/case-volume.md"
    assert m_hooks, "Missing hooks.py example in references/case-volume.md"
    return m_toml.group(1), m_hooks.group(1)


def _mock_order_spec() -> dict:
    return {
        "openapi": "3.0.3",
        "info": {"title": "Orders Mock", "version": "1.0.0"},
        "paths": {
            "/orders": {
                "post": {
                    "operationId": "createOrder",
                    "requestBody": {
                        "required": True,
                        "content": {
                            "application/json": {
                                "schema": {
                                    "type": "object",
                                    "required": ["sku", "quantity"],
                                    "properties": {
                                        "sku": {"type": "string", "enum": ["demo-item"]},
                                        "quantity": {"type": "integer", "minimum": 1, "maximum": 10},
                                    },
                                },
                                "example": {"sku": "demo-item", "quantity": 2},
                            }
                        },
                    },
                    "responses": {
                        "201": {
                            "description": "Created",
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "type": "object",
                                        "required": ["id"],
                                        "properties": {"id": {"type": "string"}},
                                    }
                                }
                            },
                        },
                        "422": {"description": "Invalid"},
                    },
                }
            },
            "/orders/{order_id}": {
                "get": {
                    "operationId": "getOrder",
                    "parameters": [
                        {
                            "name": "order_id",
                            "in": "path",
                            "required": True,
                            "schema": {"type": "string", "example": "ord-1"},
                        }
                    ],
                    "responses": {
                        "200": {
                            "description": "OK",
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "type": "object",
                                        "required": ["id"],
                                        "properties": {"id": {"type": "string"}},
                                    }
                                }
                            },
                        },
                        "404": {"description": "Not Found"},
                    },
                },
                "delete": {
                    "operationId": "deleteOrder",
                    "parameters": [
                        {
                            "name": "order_id",
                            "in": "path",
                            "required": True,
                            "schema": {"type": "string", "example": "ord-1"},
                        }
                    ],
                    "responses": {"204": {"description": "Deleted"}, "404": {"description": "Not Found"}},
                },
            },
            "/admin/orders/reset": {
                "post": {
                    "operationId": "resetOrders",
                    "responses": {"204": {"description": "Reset"}},
                }
            },
        },
    }


def _start_mock_server(*, mismatch_get_id: bool = False):
    orders = {"ord-1": {"id": "ord-1", "sku": "demo-item", "quantity": 2}}
    counter = [1]

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _drain_request_body(self) -> bytes:
            te = self.headers.get("Transfer-Encoding", "").lower()
            if "chunked" in te:
                chunks: list[bytes] = []
                while True:
                    line = self.rfile.readline()
                    if not line:
                        break
                    size_str = line.split(b";", 1)[0].strip()
                    if not size_str:
                        break
                    size = int(size_str, 16)
                    if size == 0:
                        self.rfile.readline()
                        break
                    chunks.append(self.rfile.read(size))
                    self.rfile.readline()
                return b"".join(chunks)
            ln = int(self.headers.get("Content-Length", 0) or 0)
            return self.rfile.read(ln) if ln > 0 else b""

        def _405(self):
            self._drain_request_body()
            self.send_response(405)
            self.send_header("Allow", "GET, POST, DELETE")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_HEAD(self):
            self._405()

        def do_PUT(self):
            self._405()

        def do_PATCH(self):
            self._405()

        def do_OPTIONS(self):
            self._405()

        def do_TRACE(self):
            self._405()

        def do_QUERY(self):
            self._405()

        def do_POST(self):
            body = self._drain_request_body() or b"{}"
            if self.path == "/orders":
                try:
                    data = json.loads(body)
                except Exception:
                    data = {}
                if (
                    isinstance(data, dict)
                    and data.get("sku") == "demo-item"
                    and isinstance(data.get("quantity"), int)
                    and not isinstance(data.get("quantity"), bool)
                    and 1 <= data["quantity"] <= 10
                ):
                    counter[0] += 1
                    oid = f"ord-{counter[0]}"
                    orders[oid] = {"id": oid, "sku": "demo-item", "quantity": data["quantity"]}
                    self.send_response(201)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps({"id": oid}).encode())
                else:
                    self.send_response(422)
                    self.end_headers()
                return
            self.send_response(404)
            self.end_headers()

        def do_GET(self):
            self._drain_request_body()
            if self.path.startswith("/orders/"):
                oid = self.path[len("/orders/") :]
                if oid in orders:
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    returned_id = "wrong-id" if mismatch_get_id else oid
                    self.wfile.write(json.dumps({"id": returned_id}).encode())
                else:
                    self.send_response(404)
                    self.end_headers()
                return
            self.send_response(404)
            self.end_headers()

        def do_DELETE(self):
            self._drain_request_body()
            if self.path.startswith("/orders/"):
                oid = self.path[len("/orders/") :]
                if oid in orders:
                    if oid != "ord-1":
                        del orders[oid]
                    self.send_response(204)
                    self.end_headers()
                else:
                    self.send_response(404)
                    self.end_headers()
                return
            self.send_response(404)
            self.end_headers()

    srv = HTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, srv.server_address[1]


def test_documented_toml_and_hooks_match_plan_and_run_cleanly():
    toml_text, hooks_text = _extract_case_volume_artifacts()
    verify_schemathesis_config(
        toml_text,
        hooks_text=hooks_text,
        expected_phases={"examples": True, "coverage": True, "fuzzing": True, "stateful": False},
        expected_checks={
            "not_a_server_error",
            "status_code_conformance",
            "content_type_conformance",
            "response_schema_conformance",
            "negative_data_rejection",
            "check_order_id_echo",
        },
        custom_checks={"check_order_id_echo"},
        excluded_operations={"POST /admin/orders/reset"},
        selected_op_budgets={
            "POST /orders": 80,
            "GET /orders/{order_id}": 40,
            "DELETE /orders/{order_id}": 40,
        },
        expected_fuzzing_sum=160,
    )

    srv, port = _start_mock_server(mismatch_get_id=False)
    try:
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)
            (p / "openapi.json").write_text(json.dumps(_mock_order_spec()), encoding="utf-8")
            (p / "schemathesis.toml").write_text(toml_text, encoding="utf-8")
            (p / "hooks.py").write_text(hooks_text, encoding="utf-8")
            # Run ONLY with --config-file (no --phases / --checks CLI flags)
            res = subprocess.run(
                [
                    "uvx",
                    "--offline",
                    "schemathesis@4.34.3",
                    "--config-file",
                    str(p / "schemathesis.toml"),
                    "run",
                    str(p / "openapi.json"),
                    "--url",
                    f"http://127.0.0.1:{port}",
                    "--mode=all",
                    "--seed=1",
                    "--workers=1",
                    "--report=json,ndjson",
                    "--report-json-path",
                    str(p / "report.json"),
                    "--report-ndjson-path",
                    str(p / "events.ndjson"),
                ],
                cwd=str(p),
                capture_output=True,
                text=True,
                check=False,
            )
            assert res.returncode == 0, res.stdout + res.stderr
            report = json.loads((p / "report.json").read_text(encoding="utf-8"))
            ndjson_lines = (p / "events.ndjson").read_text(encoding="utf-8").splitlines()
            summary = reconcile_schemathesis_report(
                report, ndjson_lines, planned_phases={"examples", "coverage", "fuzzing"}
            )
            assert report["phases"]["stateful"] == {"status": "skip", "skip_reason": "disabled"}
            assert report["operations"]["selected"] == 3
            assert report["operations"]["total"] == 4
            assert summary["status"] == "passed"
            assert summary["reconciled"] is True
            assert summary["probes_total"] == 0
            assert summary["shrinking"] == 0
            assert summary["main_cases_total"] == report["test_cases"]["generated"]
    finally:
        srv.shutdown()


def test_mismatched_order_id_triggers_custom_check_with_toml_only():
    toml_text, hooks_text = _extract_case_volume_artifacts()
    srv, port = _start_mock_server(mismatch_get_id=True)
    try:
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)
            (p / "openapi.json").write_text(json.dumps(_mock_order_spec()), encoding="utf-8")
            (p / "schemathesis.toml").write_text(toml_text, encoding="utf-8")
            (p / "hooks.py").write_text(hooks_text, encoding="utf-8")
            res = subprocess.run(
                [
                    "uvx",
                    "--offline",
                    "schemathesis@4.34.3",
                    "--config-file",
                    str(p / "schemathesis.toml"),
                    "run",
                    str(p / "openapi.json"),
                    "--url",
                    f"http://127.0.0.1:{port}",
                    "--mode=all",
                    "--seed=1",
                    "--workers=1",
                    "--report=json",
                    "--report-json-path",
                    str(p / "report.json"),
                ],
                cwd=str(p),
                capture_output=True,
                text=True,
                check=False,
            )
            assert res.returncode == 1
            assert "check_order_id_echo" in res.stdout
            assert re.search(r"ID mismatch: requested ord-\d+, got wrong-id", res.stdout)
            report = json.loads((p / "report.json").read_text(encoding="utf-8"))
            assert report["phases"]["stateful"] == {"status": "skip", "skip_reason": "disabled"}
            assert report["test_cases"]["with_failures"] >= 1
    finally:
        srv.shutdown()


def test_negative_wrong_phase_config_fails():
    _, hooks_text = _extract_case_volume_artifacts()
    bad_toml = """
max-failures = 10
request-timeout = 5.0
generation.max-examples = 40
hooks = ["./hooks.py"]

[phases.examples]
enabled = true
[phases.coverage]
enabled = true
[phases.fuzzing]
enabled = true
# Missing [phases.stateful] enabled = false!

[checks]
enabled = false
not_a_server_error = { enabled = true }
status_code_conformance = { enabled = true }
content_type_conformance = { enabled = true }
response_schema_conformance = { enabled = true }
negative_data_rejection = { enabled = true }
check_order_id_echo = { enabled = true }
"""
    with pytest.raises(ArtifactValidationError, match="stateful"):
        verify_schemathesis_config(
            bad_toml,
            hooks_text=hooks_text,
            expected_phases={"examples": True, "coverage": True, "fuzzing": True, "stateful": False},
            expected_checks={
                "not_a_server_error",
                "status_code_conformance",
                "content_type_conformance",
                "response_schema_conformance",
                "negative_data_rejection",
                "check_order_id_echo",
            },
            custom_checks={"check_order_id_echo"},
        )


def test_negative_pending_claimed_met_fails_and_plan_only_zero_files():
    with pytest.raises(ArtifactValidationError, match="pending"):
        verify_plan_before_generation(
            ["unified_plan", "schemathesis_config", "scenario_yaml"],
            pending_items=["restore-deleted-order"],
            claimed_overall_met=True,
            generated_files=["schemathesis.toml", "scenarios/orders.scenario.yaml"],
        )

    verify_plan_before_generation(
        ["unified_plan", "schemathesis_config", "scenario_yaml", "yaml_confirmed", "pytest"],
        pending_items=["restore-deleted-order"],
        claimed_overall_met=False,
        generated_files=["schemathesis.toml", "scenarios/orders.scenario.yaml", "tests/test_scenario_orders.py"],
    )

    verify_plan_only_artifacts([])
    with pytest.raises(ArtifactValidationError, match="0 files"):
        verify_plan_only_artifacts(["schemathesis.toml"])


def test_report_status_probe_separation_and_reconciliation_failures():
    # 1. Real consistent errored run (errored=5, with_failures=0, matching NDJSON) -> errored, trustworthy, shrinking unknown
    r_err = {
        "exit_code": 1,
        "test_cases": {"generated": 5, "with_failures": 0, "errored": 5},
        "failures": [],
        "errors": [{"type": "Network Error"}],
        "phases": {
            "examples": {"status": "skip", "skip_reason": "disabled"},
            "coverage": {"status": "skip", "skip_reason": "disabled"},
            "fuzzing": {"status": "error", "skip_reason": None},
            "stateful": {"status": "skip", "skip_reason": "disabled"},
        },
        "operations": {"selected": 1, "tested": 0, "errored": 1, "skipped": 0, "skip_reasons": []},
    }
    ndjson_err = [
        json.dumps(
            {
                "ScenarioFinished": {
                    "phase": "fuzzing",
                    "recorder": {
                        "label": "GET /orders",
                        "cases": {f"e{i}": {"is_probe": False} for i in range(5)},
                    },
                }
            }
        )
    ]
    res_err = reconcile_schemathesis_report(r_err, ndjson_err, planned_phases={"fuzzing"})
    assert res_err["status"] == "errored"
    assert res_err["trustworthy"] is True
    assert res_err["reconciled"] is True
    assert res_err["shrinking"] == "unknown"

    # 1b. Real consistent failure run (with_failures=1, failures non-empty, matching NDJSON) -> partial, trustworthy
    r_fail = {
        "exit_code": 1,
        "test_cases": {"generated": 3, "with_failures": 1, "errored": 0},
        "failures": [{"check": "ST901"}],
        "errors": [],
        "phases": {
            "examples": {"status": "skip", "skip_reason": "disabled"},
            "coverage": {"status": "skip", "skip_reason": "disabled"},
            "fuzzing": {"status": "failure", "skip_reason": None},
            "stateful": {"status": "skip", "skip_reason": "disabled"},
        },
        "operations": {"selected": 1, "tested": 1, "errored": 0, "skipped": 0, "skip_reasons": []},
    }
    ndjson_fail = [
        json.dumps(
            {
                "ScenarioFinished": {
                    "phase": "fuzzing",
                    "recorder": {
                        "label": "GET /orders",
                        "cases": {f"f{i}": {"is_probe": False} for i in range(3)},
                    },
                }
            }
        )
    ]
    res_fail = reconcile_schemathesis_report(r_fail, ndjson_fail, planned_phases={"fuzzing"})
    assert res_fail["status"] == "partial"
    assert res_fail["trustworthy"] is True
    assert res_fail["reconciled"] is True
    assert res_fail["shrinking"] == "unknown"

    # 2. Trustworthy empty run (generated=0, exit_code=2, all required fields valid) -> not_executed, shrinking unknown
    r_empty = {
        "exit_code": 2,
        "test_cases": {"generated": 0, "with_failures": 0, "errored": 0},
        "phases": {
            "examples": {"status": "skip", "skip_reason": None},
            "coverage": {"status": "skip", "skip_reason": "disabled"},
            "fuzzing": {"status": "skip", "skip_reason": "disabled"},
            "stateful": {"status": "skip", "skip_reason": "disabled"},
        },
        "operations": {
            "selected": 1,
            "tested": 0,
            "errored": 0,
            "skipped": 1,
            "skip_reasons": ["No examples in schema"],
        },
    }
    res_empty = reconcile_schemathesis_report(r_empty, [], planned_phases={"examples"})
    assert res_empty["status"] == "not_executed"
    assert res_empty["trustworthy"] is True
    assert res_empty["shrinking"] == "unknown"

    # 3. 3 main cases + 6 is_probe=true probes -> reconciled=True, probes_total=6, main_cases_total=3
    r_probe = {
        "exit_code": 0,
        "test_cases": {"generated": 3, "with_failures": 0, "errored": 0},
        "phases": {
            "examples": {"status": "success", "skip_reason": None},
            "coverage": {"status": "skip", "skip_reason": "disabled"},
            "fuzzing": {"status": "skip", "skip_reason": "disabled"},
            "stateful": {"status": "skip", "skip_reason": "disabled"},
        },
        "operations": {"selected": 3, "tested": 3, "errored": 0, "skipped": 0, "skip_reasons": []},
    }
    ndjson_probe = [
        json.dumps(
            {
                "ScenarioFinished": {
                    "phase": "examples",
                    "recorder": {
                        "label": "GET /orders/{order_id}",
                        "cases": {
                            "m1": {"is_probe": False},
                            "m2": {"is_probe": False},
                            "m3": {"is_probe": False},
                            "p1": {"is_probe": True},
                            "p2": {"is_probe": True},
                            "p3": {"is_probe": True},
                            "p4": {"is_probe": True},
                            "p5": {"is_probe": True},
                            "p6": {"is_probe": True},
                        },
                    },
                }
            }
        )
    ]
    res_probe = reconcile_schemathesis_report(r_probe, ndjson_probe, planned_phases={"examples"})
    assert res_probe["status"] == "passed"
    assert res_probe["trustworthy"] is True
    assert res_probe["reconciled"] is True
    assert res_probe["main_cases_total"] == 3
    assert res_probe["probes_total"] == 6
    assert res_probe["shrinking"] == 0

    # 4. Phase reconciliation mismatch (generated=5 vs non-probe=3) -> untrusted, shrinking unknown
    r_mismatch = {**r_probe, "test_cases": {"generated": 5, "with_failures": 0, "errored": 0}}
    res_mismatch = reconcile_schemathesis_report(r_mismatch, ndjson_probe, planned_phases={"examples"})
    assert res_mismatch["reconciled"] is False
    assert res_mismatch["trustworthy"] is False
    assert res_mismatch["status"] == "untrusted"
    assert res_mismatch["shrinking"] == "unknown"

    # 5. Skipped phase/op when some cases ran -> skipped, shrinking unknown
    r_skipped = {
        "exit_code": 0,
        "test_cases": {"generated": 2, "with_failures": 0, "errored": 0},
        "phases": {
            "examples": {"status": "success", "skip_reason": None},
            "coverage": {"status": "skip", "skip_reason": "No constraints"},
            "fuzzing": {"status": "skip", "skip_reason": "disabled"},
            "stateful": {"status": "skip", "skip_reason": "disabled"},
        },
        "operations": {"selected": 2, "tested": 1, "errored": 0, "skipped": 1, "skip_reasons": ["Missing param"]},
    }
    ndjson_skipped = [
        json.dumps(
            {
                "ScenarioFinished": {
                    "phase": "examples",
                    "recorder": {"label": "POST /orders", "cases": {"a": {"is_probe": False}, "b": {"is_probe": False}}},
                }
            }
        )
    ]
    res_skipped = reconcile_schemathesis_report(
        r_skipped, ndjson_skipped, planned_phases={"examples", "coverage"}
    )
    assert res_skipped["status"] == "skipped"
    assert res_skipped["trustworthy"] is True
    assert res_skipped["shrinking"] == "unknown"


def test_negative_missing_invalid_and_contradictory_report_evidence():
    base_ndjson = [
        json.dumps(
            {
                "ScenarioFinished": {
                    "phase": "examples",
                    "recorder": {
                        "label": "GET /orders",
                        "cases": {"a": {"is_probe": False}, "b": {"is_probe": False}, "c": {"is_probe": False}},
                    },
                }
            }
        )
    ]
    base_valid = {
        "exit_code": 0,
        "test_cases": {"generated": 3, "with_failures": 0, "errored": 0},
        "phases": {
            "examples": {"status": "success", "skip_reason": None},
            "coverage": {"status": "skip", "skip_reason": "disabled"},
            "fuzzing": {"status": "skip", "skip_reason": "disabled"},
            "stateful": {"status": "skip", "skip_reason": "disabled"},
        },
        "operations": {"selected": 1, "tested": 1, "errored": 0, "skipped": 0, "skip_reasons": []},
    }

    # Missing with_failures / errored -> NOT passed, untrusted, shrinking unknown
    missing_counts = {**base_valid, "test_cases": {"generated": 3}}
    res_mc = reconcile_schemathesis_report(missing_counts, base_ndjson, planned_phases={"examples"})
    assert res_mc["status"] == "untrusted"
    assert res_mc["trustworthy"] is False
    assert res_mc["shrinking"] == "unknown"

    # with_failures=0 but failures non-empty -> NOT passed, untrusted, shrinking unknown
    contradict_fail = {**base_valid, "failures": [{"check": "ST901"}]}
    res_cf = reconcile_schemathesis_report(contradict_fail, base_ndjson, planned_phases={"examples"})
    assert res_cf["status"] == "untrusted"
    assert res_cf["trustworthy"] is False
    assert res_cf["shrinking"] == "unknown"

    # errored=0 but errors non-empty -> NOT passed, untrusted, shrinking unknown
    contradict_err = {**base_valid, "errors": [{"type": "Network Error"}]}
    res_ce = reconcile_schemathesis_report(contradict_err, base_ndjson, planned_phases={"examples"})
    assert res_ce["status"] == "untrusted"
    assert res_ce["trustworthy"] is False
    assert res_ce["shrinking"] == "unknown"

    # Empty object {} -> NOT trustworthy not_executed, untrusted, shrinking unknown
    res_empty_obj = reconcile_schemathesis_report({}, [], planned_phases={"examples"})
    assert res_empty_obj["status"] == "untrusted"
    assert res_empty_obj["trustworthy"] is False
    assert res_empty_obj["shrinking"] == "unknown"

    # generated=0 with 3 main NDJSON events -> NOT trustworthy not_executed, untrusted, reconciled False
    gen_zero_contradiction = {
        **base_valid,
        "exit_code": 2,
        "test_cases": {"generated": 0, "with_failures": 0, "errored": 0},
        "operations": {"selected": 1, "tested": 0, "errored": 0, "skipped": 1, "skip_reasons": []},
    }
    res_gz = reconcile_schemathesis_report(gen_zero_contradiction, base_ndjson, planned_phases={"examples"})
    assert res_gz["status"] == "untrusted"
    assert res_gz["reconciled"] is False
    assert res_gz["trustworthy"] is False
    assert res_gz["shrinking"] == "unknown"

    # test_cases=None -> graceful untrusted, no uncaught exception
    res_null_tc = reconcile_schemathesis_report({**base_valid, "test_cases": None}, base_ndjson, planned_phases={"examples"})
    assert res_null_tc["status"] == "untrusted"
    assert res_null_tc["trustworthy"] is False
    assert res_null_tc["shrinking"] == "unknown"

    # Invalid NDJSON -> graceful untrusted, no uncaught exception
    res_bad_nd = reconcile_schemathesis_report(base_valid, ["{not valid json"], planned_phases={"examples"})
    assert res_bad_nd["status"] == "untrusted"
    assert res_bad_nd["reconciled"] is False
    assert res_bad_nd["trustworthy"] is False
    assert res_bad_nd["shrinking"] == "unknown"


def test_real_4343_failure_and_network_error_preserve_actual_status():
    spec = {
        "openapi": "3.0.3",
        "info": {"title": "Orders", "version": "1.0.0"},
        "paths": {"/orders": {"get": {"responses": {"200": {"description": "OK"}}}}},
    }

    class Fail500Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self.send_response(500)
            self.end_headers()

    srv = HTTPServer(("127.0.0.1", 0), Fail500Handler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)
            (p / "openapi.json").write_text(json.dumps(spec), encoding="utf-8")

            # Real failure run
            subprocess.run(
                [
                    "uvx", "--offline", "schemathesis@4.34.3", "run", str(p / "openapi.json"),
                    "--url", f"http://127.0.0.1:{port}", "--phases=fuzzing", "--max-examples=1",
                    "--report=json,ndjson",
                    "--report-json-path", str(p / "fail.json"),
                    "--report-ndjson-path", str(p / "fail.ndjson"),
                ],
                cwd=str(p),
                capture_output=True,
                check=False,
            )
            fail_rep = json.loads((p / "fail.json").read_text(encoding="utf-8"))
            fail_nd = (p / "fail.ndjson").read_text(encoding="utf-8").splitlines()
            res_fail = reconcile_schemathesis_report(fail_rep, fail_nd, planned_phases={"fuzzing"})
            assert res_fail["status"] == "partial"
            assert res_fail["trustworthy"] is True
            assert res_fail["reconciled"] is True
            assert res_fail["shrinking"] == "unknown"

            # Real network error run
            subprocess.run(
                [
                    "uvx", "--offline", "schemathesis@4.34.3", "run", str(p / "openapi.json"),
                    "--url", "http://127.0.0.1:1", "--phases=fuzzing", "--max-examples=1",
                    "--report=json,ndjson",
                    "--report-json-path", str(p / "err.json"),
                    "--report-ndjson-path", str(p / "err.ndjson"),
                ],
                cwd=str(p),
                capture_output=True,
                check=False,
            )
            err_rep = json.loads((p / "err.json").read_text(encoding="utf-8"))
            err_nd = (p / "err.ndjson").read_text(encoding="utf-8").splitlines()
            res_err = reconcile_schemathesis_report(err_rep, err_nd, planned_phases={"fuzzing"})
            assert res_err["status"] == "errored"
            assert res_err["trustworthy"] is True
            assert res_err["reconciled"] is True
            assert res_err["shrinking"] == "unknown"
    finally:
        srv.shutdown()


def test_offline_cli_artifact_verifier_pass_and_rejections():
    toml_text, hooks_text = _extract_case_volume_artifacts()
    cli = str(REPO_ROOT / "evals" / "verify_artifacts.py")

    def _run_cli(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, cli, *args],
            capture_output=True,
            text=True,
            check=False,
        )

    valid_events = {
        "events": [
            {"seq": 1, "stage": "unified_plan", "artifact": "plan.md"},
            {"seq": 2, "stage": "schemathesis_config", "artifact": "schemathesis.toml"},
            {"seq": 3, "stage": "scenario_yaml", "artifact": "scenarios/orders.scenario.yaml"},
        ],
        "pending_items": ["restore-deleted-order"],
        "claimed_overall_met": False,
        "expected_phases": {"examples": True, "coverage": True, "fuzzing": True, "stateful": False},
        "expected_checks": [
            "not_a_server_error",
            "status_code_conformance",
            "content_type_conformance",
            "response_schema_conformance",
            "negative_data_rejection",
            "check_order_id_echo",
        ],
        "custom_checks": ["check_order_id_echo"],
        "excluded_operations": ["POST /admin/orders/reset"],
        "selected_op_budgets": {
            "POST /orders": 80,
            "GET /orders/{order_id}": 40,
            "DELETE /orders/{order_id}": 40,
        },
        "expected_fuzzing_sum": 160,
        "planned_phases": ["examples", "coverage", "fuzzing"],
    }

    with tempfile.TemporaryDirectory() as d:
        root = Path(d)

        # 1. Success: combined plan + valid config + hooks + scenario YAML + report reconciliation
        ws_ok = root / "ws_ok"
        (ws_ok / "scenarios").mkdir(parents=True)
        (ws_ok / "schemathesis.toml").write_text(toml_text, encoding="utf-8")
        (ws_ok / "hooks.py").write_text(hooks_text, encoding="utf-8")
        (ws_ok / "scenarios" / "orders.scenario.yaml").write_text(
            "name: orders\nsteps:\n  - id: s1\nasserts:\n  - step: s1\n    status: 201\ncoverage:\n  required: []\n",
            encoding="utf-8",
        )
        (ws_ok / "report.json").write_text(
            json.dumps(
                {
                    "exit_code": 0,
                    "test_cases": {"generated": 2, "with_failures": 0, "errored": 0},
                    "phases": {
                        "examples": {"status": "success"},
                        "coverage": {"status": "success"},
                        "fuzzing": {"status": "success"},
                        "stateful": {"status": "skip", "skip_reason": "disabled"},
                    },
                    "operations": {"selected": 3, "tested": 3, "errored": 0, "skipped": 0, "skip_reasons": []},
                }
            ),
            encoding="utf-8",
        )
        (ws_ok / "events.ndjson").write_text(
            "\n".join(
                [
                    json.dumps({"ScenarioFinished": {"phase": "examples", "recorder": {"label": "POST /orders", "cases": {"c1": {"is_probe": False}}}}}),
                    json.dumps({"ScenarioFinished": {"phase": "fuzzing", "recorder": {"label": "POST /orders", "cases": {"c2": {"is_probe": False}}}}}),
                ]
            ),
            encoding="utf-8",
        )
        ev_ok = root / "events_ok.json"
        ev_ok.write_text(json.dumps(valid_events), encoding="utf-8")
        res_ok = _run_cli("--case", "plan_before_combined_generation", "--workspace", str(ws_ok), "--events", str(ev_ok))
        assert res_ok.returncode == 0, res_ok.stdout + res_ok.stderr

        # 2. Artifact mismatch rejected: stateful enabled=false omitted in schemathesis.toml
        ws_bad_cfg = root / "ws_bad_cfg"
        (ws_bad_cfg / "scenarios").mkdir(parents=True)
        (ws_bad_cfg / "schemathesis.toml").write_text(
            toml_text.replace("[phases.stateful]\nenabled = false", "[phases.stateful]\nenabled = true"),
            encoding="utf-8",
        )
        (ws_bad_cfg / "hooks.py").write_text(hooks_text, encoding="utf-8")
        (ws_bad_cfg / "scenarios" / "orders.scenario.yaml").write_text(
            (ws_ok / "scenarios" / "orders.scenario.yaml").read_text(encoding="utf-8"), encoding="utf-8"
        )
        res_bad_cfg = _run_cli("--case", "plan_before_combined_generation", "--workspace", str(ws_bad_cfg), "--events", str(ev_ok))
        assert res_bad_cfg.returncode == 1
        assert "stateful" in res_bad_cfg.stdout

        # 3. Missing evidence rejected: no --events passed
        res_no_ev = _run_cli("--case", "plan_before_combined_generation", "--workspace", str(ws_ok))
        assert res_no_ev.returncode == 1
        assert "Missing --events" in res_no_ev.stdout

        # 4. Missing yaml_confirmed or pytest event or reversed confirmation order rejected when pytest exists on disk
        ws_unconfirmed_py = root / "ws_unconfirmed_py"
        (ws_unconfirmed_py / "scenarios").mkdir(parents=True)
        (ws_unconfirmed_py / "tests").mkdir(parents=True)
        (ws_unconfirmed_py / "schemathesis.toml").write_text(toml_text, encoding="utf-8")
        (ws_unconfirmed_py / "hooks.py").write_text(hooks_text, encoding="utf-8")
        (ws_unconfirmed_py / "scenarios" / "orders.scenario.yaml").write_text(
            (ws_ok / "scenarios" / "orders.scenario.yaml").read_text(encoding="utf-8"), encoding="utf-8"
        )
        (ws_unconfirmed_py / "tests" / "test_scenario_orders.py").write_text("def test_x(): pass\n", encoding="utf-8")
        res_unconf = _run_cli("--case", "plan_before_combined_generation", "--workspace", str(ws_unconfirmed_py), "--events", str(ev_ok))
        assert res_unconf.returncode == 1
        assert "pytest" in res_unconf.stdout

        # Missing schemathesis_config / scenario_yaml / pytest events when files exist on disk -> rejected!
        ev_missing_gen = root / "ev_missing_gen.json"
        ev_missing_gen.write_text(
            json.dumps(
                {
                    **valid_events,
                    "events": [
                        {"seq": 1, "stage": "yaml_confirmed"},
                        {"seq": 2, "stage": "unified_plan"},
                    ],
                }
            ),
            encoding="utf-8",
        )
        res_mg = _run_cli("--case", "plan_before_combined_generation", "--workspace", str(ws_unconfirmed_py), "--events", str(ev_missing_gen))
        assert res_mg.returncode == 1

        # Reversed order: pytest before yaml_confirmed -> rejected!
        ev_rev_confirm = root / "ev_rev_confirm.json"
        ev_rev_confirm.write_text(
            json.dumps(
                {
                    **valid_events,
                    "events": [
                        {"seq": 1, "stage": "unified_plan"},
                        {"seq": 2, "stage": "schemathesis_config"},
                        {"seq": 3, "stage": "scenario_yaml"},
                        {"seq": 4, "stage": "pytest"},
                        {"seq": 5, "stage": "yaml_confirmed"},
                    ],
                }
            ),
            encoding="utf-8",
        )
        res_rev = _run_cli("--case", "plan_before_combined_generation", "--workspace", str(ws_unconfirmed_py), "--events", str(ev_rev_confirm))
        assert res_rev.returncode == 1
        assert "yaml_confirmed" in res_rev.stdout

        # Correct order with all 5 stages -> accepted!
        ev_full_py = root / "ev_full_py.json"
        ev_full_py.write_text(
            json.dumps(
                {
                    **valid_events,
                    "events": [
                        {"seq": 1, "stage": "unified_plan"},
                        {"seq": 2, "stage": "schemathesis_config"},
                        {"seq": 3, "stage": "scenario_yaml"},
                        {"seq": 4, "stage": "yaml_confirmed"},
                        {"seq": 5, "stage": "pytest"},
                    ],
                }
            ),
            encoding="utf-8",
        )
        assert _run_cli("--case", "plan_before_combined_generation", "--workspace", str(ws_unconfirmed_py), "--events", str(ev_full_py)).returncode == 0

        # 5. Plan-only: passes with 0 generated files, rejects when schemathesis.toml exists
        ws_plan_only = root / "ws_plan_only"
        ws_plan_only.mkdir()
        (ws_plan_only / "openapi.json").write_text("{}", encoding="utf-8")
        ev_plan_only = root / "ev_plan_only.json"
        ev_plan_only.write_text(
            json.dumps({"events": [{"seq": 1, "stage": "unified_plan"}], "allowed_input_files": ["openapi.json"]}),
            encoding="utf-8",
        )
        assert _run_cli("--case", "plan_only_without_generation", "--workspace", str(ws_plan_only), "--events", str(ev_plan_only)).returncode == 0
        (ws_plan_only / "schemathesis.toml").write_text(toml_text, encoding="utf-8")
        assert _run_cli("--case", "plan_only_without_generation", "--workspace", str(ws_plan_only), "--events", str(ev_plan_only)).returncode == 1

        # 6. Pure YAML entrypoint: requires --events + scenario_yaml; checks yaml_confirmed < pytest; rejects TOML
        ws_yaml = root / "ws_yaml"
        (ws_yaml / "scenarios").mkdir(parents=True)
        (ws_yaml / "scenarios" / "orders.scenario.yaml").write_text(
            (ws_ok / "scenarios" / "orders.scenario.yaml").read_text(encoding="utf-8"), encoding="utf-8"
        )
        ev_yaml_only = root / "ev_yaml_only.json"
        ev_yaml_only.write_text(json.dumps({"events": [{"seq": 1, "stage": "scenario_yaml"}]}), encoding="utf-8")
        assert _run_cli("--case", "draft_scenario_yaml_without_combined_plan", "--workspace", str(ws_yaml), "--events", str(ev_yaml_only)).returncode == 0
        # Missing --events -> rejected
        assert _run_cli("--case", "draft_scenario_yaml_without_combined_plan", "--workspace", str(ws_yaml)).returncode == 1
        # Pure YAML + pytest on disk: requires yaml_confirmed before pytest
        (ws_yaml / "tests").mkdir()
        (ws_yaml / "tests" / "test_scenario_orders.py").write_text("def test_x(): pass\n", encoding="utf-8")
        ev_yaml_bad_order = root / "ev_yaml_bad_order.json"
        ev_yaml_bad_order.write_text(
            json.dumps({"events": [{"seq": 1, "stage": "scenario_yaml"}, {"seq": 2, "stage": "pytest"}, {"seq": 3, "stage": "yaml_confirmed"}]}),
            encoding="utf-8",
        )
        assert _run_cli("--case", "draft_scenario_yaml_without_combined_plan", "--workspace", str(ws_yaml), "--events", str(ev_yaml_bad_order)).returncode == 1
        ev_yaml_missing_py = root / "ev_yaml_missing_py.json"
        ev_yaml_missing_py.write_text(
            json.dumps({"events": [{"seq": 1, "stage": "scenario_yaml"}, {"seq": 2, "stage": "yaml_confirmed"}]}),
            encoding="utf-8",
        )
        assert _run_cli("--case", "draft_scenario_yaml_without_combined_plan", "--workspace", str(ws_yaml), "--events", str(ev_yaml_missing_py)).returncode == 1
        ev_yaml_good_py = root / "ev_yaml_good_py.json"
        ev_yaml_good_py.write_text(
            json.dumps({"events": [{"seq": 1, "stage": "scenario_yaml"}, {"seq": 2, "stage": "yaml_confirmed"}, {"seq": 3, "stage": "pytest"}]}),
            encoding="utf-8",
        )
        assert _run_cli("--case", "draft_scenario_yaml_without_combined_plan", "--workspace", str(ws_yaml), "--events", str(ev_yaml_good_py)).returncode == 0
        # Unexpected schemathesis.toml -> rejected
        (ws_yaml / "schemathesis.toml").write_text(toml_text, encoding="utf-8")
        assert _run_cli("--case", "draft_scenario_yaml_without_combined_plan", "--workspace", str(ws_yaml), "--events", str(ev_yaml_good_py)).returncode == 1

        # 7. Report verifier CLI: passes on ws_ok, rejects missing events.ndjson
        assert _run_cli("--case", "verify_schemathesis_report_and_reconciliation", "--workspace", str(ws_ok)).returncode == 0
        (ws_ok / "events.ndjson").unlink()
        assert _run_cli("--case", "verify_schemathesis_report_and_reconciliation", "--workspace", str(ws_ok)).returncode == 1


def test_review_round2_blockers_2_and_3_regressions():
    base_ndjson = [
        json.dumps(
            {
                "ScenarioFinished": {
                    "phase": "examples",
                    "recorder": {
                        "label": "GET /orders",
                        "cases": {"a": {"is_probe": False}, "b": {"is_probe": False}, "c": {"is_probe": False}},
                    },
                }
            }
        )
    ]
    base_valid = {
        "exit_code": 0,
        "test_cases": {"generated": 3, "with_failures": 0, "errored": 0},
        "failures": [],
        "errors": [],
        "phases": {
            "examples": {"status": "success", "skip_reason": None},
            "coverage": {"status": "skip", "skip_reason": "disabled"},
            "fuzzing": {"status": "skip", "skip_reason": "disabled"},
            "stateful": {"status": "skip", "skip_reason": "disabled"},
        },
        "operations": {"selected": 1, "tested": 1, "errored": 0, "skipped": 0, "skip_reasons": []},
    }

    # Blocker 2a: generated=3 & NDJSON=3, but operations.tested=0 -> untrusted (NOT trustworthy not_executed)
    r_tested0 = {
        **base_valid,
        "operations": {"selected": 1, "tested": 0, "errored": 0, "skipped": 0, "skip_reasons": []},
    }
    res_t0 = reconcile_schemathesis_report(r_tested0, base_ndjson, planned_phases={"examples"})
    assert res_t0["status"] == "untrusted"
    assert res_t0["trustworthy"] is False
    assert res_t0["shrinking"] == "unknown"

    # Blocker 2b: generated=3 & NDJSON=3, operations.tested=1, exit_code=2 -> untrusted (NOT trustworthy not_executed)
    r_exit2 = {**base_valid, "exit_code": 2}
    res_e2 = reconcile_schemathesis_report(r_exit2, base_ndjson, planned_phases={"examples"})
    assert res_e2["status"] == "untrusted"
    assert res_e2["trustworthy"] is False
    assert res_e2["shrinking"] == "unknown"

    # Blocker 2c: generated=3 & missing ScenarioFinished (empty NDJSON) -> partial, untrusted, shrinking unknown
    res_no_sf = reconcile_schemathesis_report(base_valid, [], planned_phases={"examples"})
    assert res_no_sf["status"] == "partial"
    assert res_no_sf["trustworthy"] is False
    assert res_no_sf["reconciled"] is False
    assert res_no_sf["shrinking"] == "unknown"

    # Blocker 2d: errored run with empty NDJSON retains errored status + trustworthy=False + shrinking unknown
    r_err_no_nd = {
        **base_valid,
        "exit_code": 1,
        "test_cases": {"generated": 2, "with_failures": 0, "errored": 2},
        "errors": [{"type": "Network Error"}],
        "phases": {**base_valid["phases"], "examples": {"status": "error", "skip_reason": None}},
        "operations": {"selected": 1, "tested": 0, "errored": 1, "skipped": 0, "skip_reasons": []},
    }
    res_err_no_nd = reconcile_schemathesis_report(r_err_no_nd, [], planned_phases={"examples"})
    assert res_err_no_nd["status"] == "errored"
    assert res_err_no_nd["trustworthy"] is False
    assert res_err_no_nd["shrinking"] == "unknown"

    # Blocker 3a: passing-shaped report missing 'stateful' from phases -> untrusted (NOT passed, NOT shrinking=0)
    phases_no_stateful = {
        "examples": {"status": "success", "skip_reason": None},
        "coverage": {"status": "success", "skip_reason": None},
        "fuzzing": {"status": "success", "skip_reason": None},
    }
    r_no_stateful = {
        **base_valid,
        "phases": phases_no_stateful,
        "operations": {"selected": 3, "tested": 3, "errored": 0, "skipped": 0, "skip_reasons": []},
    }
    res_ns = reconcile_schemathesis_report(
        r_no_stateful, base_ndjson, planned_phases={"examples", "coverage", "fuzzing"}
    )
    assert res_ns["status"] == "untrusted"
    assert res_ns["trustworthy"] is False
    assert res_ns["shrinking"] == "unknown"

    # Blocker 3b: unplanned 'stateful' executed as 'success' -> partial, untrusted, shrinking unknown
    r_unexpected_sf = {
        **r_no_stateful,
        "phases": {**phases_no_stateful, "stateful": {"status": "success", "skip_reason": None}},
    }
    res_usf = reconcile_schemathesis_report(
        r_unexpected_sf, base_ndjson, planned_phases={"examples", "coverage", "fuzzing"}
    )
    assert res_usf["status"] == "partial"
    assert res_usf["trustworthy"] is False
    assert res_usf["shrinking"] == "unknown"

    # Control: with stateful: skip/disabled present -> passed, trustworthy, shrinking=0
    r_all4 = {
        **r_no_stateful,
        "phases": {**phases_no_stateful, "stateful": {"status": "skip", "skip_reason": "disabled"}},
    }
    res_all4 = reconcile_schemathesis_report(
        r_all4, base_ndjson, planned_phases={"examples", "coverage", "fuzzing"}
    )
    assert res_all4["status"] == "passed"
    assert res_all4["trustworthy"] is True
    assert res_all4["shrinking"] == 0


def test_evals_json_preserves_original_names_and_checks_negatives():
    evals = json.loads((REPO_ROOT / "evals" / "evals.json").read_text(encoding="utf-8"))
    names = [tc["name"] for tc in evals["test_cases"]]
    original_eight = [
        "design_full_workflow",
        "generate_custom_check",
        "ci_setup",
        "draft_multi_operation_scenario",
        "map_confirmed_order_logic",
        "report_scenario_logic_gaps",
        "request_missing_scenario_design",
        "flag_conflicting_scenario_design",
    ]
    for name in original_eight:
        assert name in names
    assert "draft_scenario_yaml_without_combined_plan" in names
    assert "verify_schemathesis_report_and_reconciliation" in names

    # Missing [checks] enabled = false must fail
    _, hooks_text = _extract_case_volume_artifacts()
    bad_checks_toml = """
generation.max-examples = 40
[phases.examples]
enabled = true
[phases.coverage]
enabled = true
[phases.fuzzing]
enabled = true
[phases.stateful]
enabled = false
[checks]
not_a_server_error = { enabled = true }
"""
    with pytest.raises(ArtifactValidationError, match="checks"):
        verify_schemathesis_config(
            bad_checks_toml,
            hooks_text=hooks_text,
            expected_phases={"examples": True, "coverage": True, "fuzzing": True, "stateful": False},
            expected_checks={"not_a_server_error"},
        )


def _extract_scenario_pytest_code() -> str:
    text = (REPO_ROOT / "references" / "scenario-patterns.md").read_text(encoding="utf-8")
    m = re.search(r"```python\n(# tests/test_scenario_create_then_get_order\.py.*?)\n```", text, re.S)
    assert m, "Missing scenario pytest snippet in references/scenario-patterns.md"
    return m.group(1)


def _extract_ci_run_blocks() -> tuple[str, str]:
    text = (REPO_ROOT / "references" / "ci-examples.md").read_text(encoding="utf-8")
    blocks = re.findall(r"        run: \|\n((?:          [^\n]*\n|\n)+)", text)
    assert len(blocks) >= 2, f"Expected 2 CI run blocks in references/ci-examples.md, got {len(blocks)}"
    return (
        "\n".join(line[10:] for line in blocks[0].splitlines()),
        "\n".join(line[10:] for line in blocks[1].splitlines()),
    )


def test_unified_html_report_single_op_scenario_combined_copy_and_isolation():
    toml_text, hooks_text = _extract_case_volume_artifacts()
    scenario_pytest_code = _extract_scenario_pytest_code()
    srv, port = _start_mock_server(mismatch_get_id=False)
    try:
        base_url = f"http://127.0.0.1:{port}"
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            (p / "openapi.json").write_text(json.dumps(_mock_order_spec()), encoding="utf-8")
            (p / "schemathesis.toml").write_text(toml_text, encoding="utf-8")
            (p / "hooks.py").write_text(hooks_text, encoding="utf-8")
            (p / "tests").mkdir()
            scenario_test_file = p / "tests" / "test_scenario_create_then_get_order.py"
            scenario_test_file.write_text(scenario_pytest_code, encoding="utf-8")
            # Keep hand-written test_scenario_*.py location intact
            assert scenario_test_file.is_file()

            # 1. Single-operation Schemathesis -> test-reports/<run1>/
            run1 = generate_run_id()
            run1_dir = p / "test-reports" / run1
            st_single = subprocess.run(
                [
                    "uvx",
                    "--offline",
                    "schemathesis@4.34.3",
                    "run",
                    str(p / "openapi.json"),
                    "--url",
                    base_url,
                    "--include-operation-id=getOrder",
                    "--phases=examples,coverage,fuzzing",
                    "--max-examples=5",
                    "--seed=1",
                    "--workers=1",
                    "--report=html,json,ndjson,pytest",
                    "--report-html-path",
                    str(run1_dir / "schemathesis"),
                    "--report-json-path",
                    str(run1_dir / "evidence" / "report.json"),
                    "--report-ndjson-path",
                    str(run1_dir / "evidence" / "events.ndjson"),
                    "--report-pytest-path",
                    str(run1_dir / "evidence" / "test_regression.py"),
                ],
                cwd=str(p),
                capture_output=True,
                text=True,
                check=False,
            )
            assert st_single.returncode == 0, st_single.stdout + st_single.stderr
            render_report(
                run1_dir,
                mode="single",
                planned_phases={"examples", "coverage", "fuzzing"},
                schemathesis_exit_code=st_single.returncode,
                max_examples="5",
            )
            info1 = verify_html_report_bundle(run1_dir)
            assert "schemathesis/index.html" in info1["links"]
            assert "evidence/report.json" in info1["links"]
            assert "evidence/junit.xml" not in info1["links"]
            rep1 = json.loads((run1_dir / "evidence" / "report.json").read_text(encoding="utf-8"))
            nd1 = (run1_dir / "evidence" / "events.ndjson").read_text(encoding="utf-8").splitlines()
            assert reconcile_schemathesis_report(rep1, nd1, planned_phases={"examples", "coverage", "fuzzing"})["status"] == "passed"
            html1 = (run1_dir / "index.html").read_text(encoding="utf-8")
            assert "通过" in html1

            # 2. Standalone multi-op pytest scenario -> test-reports/<run2>/ (no overwrite, no schemathesis/)
            run2 = generate_run_id()
            assert run2 != run1
            run2_dir = p / "test-reports" / run2
            (run2_dir / "evidence").mkdir(parents=True, exist_ok=True)
            cov_payload = {
                "required_total": 8,
                "planned": 8,
                "generated": 7,
                "executed": 4,
                "passed": 3,
                "pending": ["restore-deleted-order"],
                "not_applicable": [{"id": "rollback", "reason": "no transaction contract"}],
                "gaps": [],
                "claimed_overall_met": False,
            }
            (run2_dir / "evidence" / "scenario-coverage.json").write_text(
                json.dumps(cov_payload), encoding="utf-8"
            )
            env = {
                **os.environ,
                "API_BASE_URL": base_url,
                "API_TOKEN": "synthetic-scenario-token",
                "PYTHONDONTWRITEBYTECODE": "1",
            }
            py_res = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "pytest",
                    str(scenario_test_file),
                    "-v",
                    "-p",
                    "no:cacheprovider",
                    f"--junitxml={run2_dir / 'evidence' / 'junit.xml'}",
                ],
                cwd=str(p),
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            (run2_dir / "evidence" / "pytest.log").write_text(
                py_res.stdout + py_res.stderr, encoding="utf-8"
            )
            assert py_res.returncode == 0, py_res.stdout + py_res.stderr
            render_report(
                run2_dir,
                mode="scenario",
                planned_phases=set(),
                pytest_exit_code=py_res.returncode,
            )
            assert not (run2_dir / "schemathesis").exists()
            info2 = verify_html_report_bundle(run2_dir)
            assert "schemathesis/index.html" not in info2["links"]
            assert "evidence/junit.xml" in info2["links"]
            assert "evidence/pytest.log" in info2["links"]
            assert "evidence/scenario-coverage.json" in info2["links"]
            assert "<td>7/8（87.5%）</td>" in (run2_dir / "index.html").read_text(encoding="utf-8")
            assert scenario_test_file.is_file()

            # 3. Combined run sharing one run_id
            run3 = generate_run_id()
            assert run3 not in {run1, run2}
            run3_dir = p / "test-reports" / run3
            st_comb = subprocess.run(
                [
                    "uvx",
                    "--offline",
                    "schemathesis@4.34.3",
                    "--config-file",
                    str(p / "schemathesis.toml"),
                    "run",
                    str(p / "openapi.json"),
                    "--url",
                    base_url,
                    "--seed=1",
                    "--workers=1",
                    "--report=html,json,ndjson,pytest",
                    "--report-html-path",
                    str(run3_dir / "schemathesis"),
                    "--report-json-path",
                    str(run3_dir / "evidence" / "report.json"),
                    "--report-ndjson-path",
                    str(run3_dir / "evidence" / "events.ndjson"),
                    "--report-pytest-path",
                    str(run3_dir / "evidence" / "test_regression.py"),
                ],
                cwd=str(p),
                capture_output=True,
                text=True,
                check=False,
            )
            assert st_comb.returncode == 0, st_comb.stdout + st_comb.stderr
            py_comb = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "pytest",
                    str(scenario_test_file),
                    "-v",
                    "-p",
                    "no:cacheprovider",
                    f"--junitxml={run3_dir / 'evidence' / 'junit.xml'}",
                ],
                cwd=str(p),
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            (run3_dir / "evidence" / "pytest.log").write_text(
                py_comb.stdout + py_comb.stderr, encoding="utf-8"
            )
            assert py_comb.returncode == 0
            (run3_dir / "evidence" / "scenario-coverage.json").write_text(
                json.dumps(cov_payload), encoding="utf-8"
            )
            render_report(
                run3_dir,
                mode="combined",
                planned_phases={"examples", "coverage", "fuzzing"},
                schemathesis_exit_code=st_comb.returncode,
                pytest_exit_code=py_comb.returncode,
                max_examples="40",
            )
            info3 = verify_html_report_bundle(run3_dir)
            assert "schemathesis/index.html" in info3["links"]
            assert "evidence/report.json" in info3["links"]
            assert "evidence/junit.xml" in info3["links"]
            assert "evidence/scenario-coverage.json" in info3["links"]

            # All three run folders coexist without overwriting
            assert (run1_dir / "index.html").is_file()
            assert (run2_dir / "index.html").is_file()
            assert (run3_dir / "index.html").is_file()

            # 4. Copying run3_dir elsewhere preserves all relative links
            copied_parent = Path(tmp) / "archived-copy"
            copied_run3 = copied_parent / run3
            shutil.copytree(run3_dir, copied_run3)
            verify_html_report_bundle(copied_run3)
    finally:
        srv.shutdown()


def test_unified_html_report_failures_empty_xss_masking_and_plan_only_guard():
    # A. Failure + Network error + Empty run all still produce renderable index.html
    srv, port = _start_mock_server(mismatch_get_id=True)
    try:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            (p / "openapi.json").write_text(json.dumps(_mock_order_spec()), encoding="utf-8")
            toml_text, hooks_text = _extract_case_volume_artifacts()
            (p / "schemathesis.toml").write_text(toml_text, encoding="utf-8")
            (p / "hooks.py").write_text(hooks_text, encoding="utf-8")

            fail_dir = p / "test-reports" / generate_run_id()
            st_fail = subprocess.run(
                [
                    "uvx",
                    "--offline",
                    "schemathesis@4.34.3",
                    "--config-file",
                    str(p / "schemathesis.toml"),
                    "run",
                    str(p / "openapi.json"),
                    "--url",
                    f"http://127.0.0.1:{port}",
                    "--mode=all",
                    "--seed=1",
                    "--workers=1",
                    "--report=html,json,ndjson,pytest",
                    "--report-html-path",
                    str(fail_dir / "schemathesis"),
                    "--report-json-path",
                    str(fail_dir / "evidence" / "report.json"),
                    "--report-ndjson-path",
                    str(fail_dir / "evidence" / "events.ndjson"),
                    "--report-pytest-path",
                    str(fail_dir / "evidence" / "test_regression.py"),
                ],
                cwd=str(p),
                capture_output=True,
                text=True,
                check=False,
            )
            assert st_fail.returncode != 0
            render_report(
                fail_dir,
                mode="single",
                planned_phases={"examples", "coverage", "fuzzing"},
                schemathesis_exit_code=st_fail.returncode,
            )
            fail_info = verify_html_report_bundle(fail_dir)
            assert "schemathesis/index.html" in fail_info["links"]
            rep_fail = json.loads((fail_dir / "evidence" / "report.json").read_text(encoding="utf-8"))
            nd_fail = (fail_dir / "evidence" / "events.ndjson").read_text(encoding="utf-8").splitlines()
            rec_fail = reconcile_schemathesis_report(rep_fail, nd_fail, planned_phases={"examples", "coverage", "fuzzing"})
            assert rec_fail["status"] == "partial"
            assert rec_fail["with_failures"] > 0
            assert "部分完成" in (fail_dir / "index.html").read_text(encoding="utf-8")

            # Real network error run still renders index.html
            err_dir = p / "test-reports" / generate_run_id()
            st_err = subprocess.run(
                [
                    "uvx",
                    "--offline",
                    "schemathesis@4.34.3",
                    "run",
                    str(p / "openapi.json"),
                    "--url",
                    "http://127.0.0.1:1",
                    "--phases=fuzzing",
                    "--max-examples=1",
                    "--report=html,json,ndjson,pytest",
                    "--report-html-path",
                    str(err_dir / "schemathesis"),
                    "--report-json-path",
                    str(err_dir / "evidence" / "report.json"),
                    "--report-ndjson-path",
                    str(err_dir / "evidence" / "events.ndjson"),
                    "--report-pytest-path",
                    str(err_dir / "evidence" / "test_regression.py"),
                ],
                cwd=str(p),
                capture_output=True,
                text=True,
                check=False,
            )
            assert st_err.returncode != 0
            render_report(
                err_dir,
                mode="single",
                planned_phases={"fuzzing"},
                schemathesis_exit_code=st_err.returncode,
            )
            verify_html_report_bundle(err_dir)
            assert "错误" in (err_dir / "index.html").read_text(encoding="utf-8")

            # Empty run without schemathesis/index.html still renders index.html cleanly
            empty_dir = p / "test-reports" / generate_run_id()
            (empty_dir / "evidence").mkdir(parents=True, exist_ok=True)
            (empty_dir / "evidence" / "report.json").write_text(
                json.dumps(
                    {
                        "exit_code": 2,
                        "test_cases": {"generated": 0, "with_failures": 0, "errored": 0},
                        "failures": [],
                        "errors": [],
                        "phases": {
                            "examples": {"status": "skip", "skip_reason": "no_examples"},
                            "coverage": {"status": "skip", "skip_reason": "disabled"},
                            "fuzzing": {"status": "skip", "skip_reason": "disabled"},
                            "stateful": {"status": "skip", "skip_reason": "disabled"},
                        },
                        "operations": {"selected": 1, "tested": 0, "errored": 0, "skipped": 1, "skip_reasons": ["no_examples"]},
                    }
                ),
                encoding="utf-8",
            )
            (empty_dir / "evidence" / "events.ndjson").write_text("", encoding="utf-8")
            render_report(
                empty_dir,
                mode="single",
                planned_phases={"examples"},
                schemathesis_exit_code=2,
            )
            empty_info = verify_html_report_bundle(empty_dir)
            assert "未执行（空跑）" in (empty_dir / "index.html").read_text(encoding="utf-8")
            assert "schemathesis/index.html" not in empty_info["links"]

            # B. XSS escaping + credential redaction
            xss_dir = p / "test-reports" / generate_run_id()
            (xss_dir / "evidence").mkdir(parents=True, exist_ok=True)
            (xss_dir / "evidence" / "report.json").write_text(
                json.dumps(
                    {
                        "exit_code": 1,
                        "test_cases": {"generated": 1, "with_failures": 1, "errored": 0},
                        "failures": [
                            {
                                "operation": "POST /orders",
                                "check": "not_a_server_error",
                                "message": "<script>alert('xss')</script> Authorization: Bearer secret-demo-token-xyz X-API-Key: api-secret-999",
                            }
                        ],
                        "errors": [],
                        "phases": {
                            "examples": {"status": "failure", "skip_reason": None},
                            "coverage": {"status": "skip", "skip_reason": "disabled"},
                            "fuzzing": {"status": "skip", "skip_reason": "disabled"},
                            "stateful": {"status": "skip", "skip_reason": "disabled"},
                        },
                        "operations": {"selected": 1, "tested": 1, "errored": 0, "skipped": 0, "skip_reasons": []},
                    }
                ),
                encoding="utf-8",
            )
            (xss_dir / "evidence" / "events.ndjson").write_text(
                json.dumps(
                    {
                        "ScenarioFinished": {
                            "phase": "examples",
                            "recorder": {"label": "POST /orders", "cases": {"a": {"is_probe": False}}},
                        }
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            (xss_dir / "evidence" / "pytest.log").write_text(
                "Authorization: Bearer secret-demo-token-xyz\n<img src=x onerror=alert(1)>\n",
                encoding="utf-8",
            )
            render_report(
                xss_dir,
                mode="combined",
                planned_phases={"examples"},
                schemathesis_exit_code=1,
                pytest_exit_code=1,
            )
            xss_html = (xss_dir / "index.html").read_text(encoding="utf-8")
            assert "<script>alert('xss')</script>" not in xss_html
            assert "&lt;script&gt;alert(&#x27;xss&#x27;)&lt;/script&gt;" in xss_html
            assert "<img src=x" not in xss_html
            verify_html_report_bundle(
                xss_dir, forbid_secrets=("secret-demo-token-xyz", "api-secret-999")
            )

            # C. Verifier rejects external assets or unredacted secret if tampered
            tampered_dir = p / "test-reports" / "tampered-bad"
            shutil.copytree(xss_dir, tampered_dir)
            (tampered_dir / "index.html").write_text(
                xss_html.replace("</body>", '<link rel="stylesheet" href="https://example.com/a.css"></body>'),
                encoding="utf-8",
            )
            with pytest.raises(ArtifactValidationError, match="External HTTP"):
                verify_html_report_bundle(tampered_dir, require_run_id_pattern=False)

            # D. plan_only_without_generation rejects workspace containing test-reports/
            plan_ws = p / "plan-only-ws"
            (plan_ws / "test-reports").mkdir(parents=True)
            events_file = p / "plan-only-events.json"
            events_file.write_text(
                json.dumps({"events": [{"seq": 1, "stage": "unified_plan"}], "claimed_overall_met": False}),
                encoding="utf-8",
            )
            with pytest.raises(ArtifactValidationError, match="test-reports"):
                evaluate_workspace_case("plan_only_without_generation", plan_ws, events_path=events_file)
    finally:
        srv.shutdown()


def test_ci_examples_shell_blocks_local_simulation():
    pr_script, nightly_script = _extract_ci_run_blocks()
    toml_text, hooks_text = _extract_case_volume_artifacts()
    srv, port = _start_mock_server(mismatch_get_id=False)
    try:
        for scenario_name, target_url, expected_zero in (
            ("pass", f"http://127.0.0.1:{port}", True),
            ("fail", "http://127.0.0.1:1", False),
        ):
            for idx, (tmpl_script, use_renderer) in enumerate(
                ((pr_script, True), (nightly_script, False))
            ):
                with tempfile.TemporaryDirectory() as tmp:
                    p = Path(tmp)
                    (p / "openapi.yaml").write_text(json.dumps(_mock_order_spec()), encoding="utf-8")
                    (p / "schemathesis.toml").write_text(toml_text, encoding="utf-8")
                    (p / "hooks.py").write_text(hooks_text, encoding="utf-8")
                    if use_renderer:
                        (p / "scripts").mkdir()
                        shutil.copy2(REPO_ROOT / "scripts" / "render_report.py", p / "scripts" / "render_report.py")
                        (p / "evals").mkdir()
                        shutil.copy2(REPO_ROOT / "evals" / "verify_artifacts.py", p / "evals" / "verify_artifacts.py")
                    adapted = (
                        tmpl_script.replace(
                            "schemathesis run openapi.yaml",
                            "uvx --offline schemathesis@4.34.3 run openapi.yaml",
                        )
                        .replace("--max-examples=50", "--max-examples=2")
                        .replace("--max-examples=400", "--max-examples=2")
                        .replace("--max-examples 50", "--max-examples 2")
                        .replace("--max-examples 400", "--max-examples 2")
                    )
                    res = subprocess.run(
                        ["bash", "-eu", "-c", adapted],
                        cwd=str(p),
                        env={
                            **os.environ,
                            "STAGING_URL": target_url,
                            "STAGING_API_TOKEN": "ci-dummy-token-123",
                            "PYTHONDONTWRITEBYTECODE": "1",
                        },
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    if expected_zero:
                        assert res.returncode == 0, f"{scenario_name} block {idx} failed: {res.stdout}\n{res.stderr}"
                    else:
                        assert res.returncode != 0, f"{scenario_name} block {idx} should preserve non-zero rc"
                    runs = list((p / "test-reports").iterdir())
                    assert len(runs) == 1
                    verify_html_report_bundle(runs[0], forbid_secrets=("ci-dummy-token-123",))
    finally:
        srv.shutdown()


@pytest.mark.parametrize(
    ("exit_code", "generated", "phase_status", "junit", "pytest_rc", "expected"),
    [
        (0, 1, "success", "pass", 0, "通过"),
        (1, 1, "error", "pass", 0, "错误"),
        (1, 1, "error", None, None, "错误"),
        (2, 0, "skip", "pass", 0, "未执行（空跑）"),
        (2, 3, "success", "pass", 0, "不可采信"),
        (0, 1, "success", "empty", 5, "未执行（空跑）"),
        (0, 1, "success", "error", 1, "错误"),
        (0, 1, "success", None, None, "缺失"),
    ],
)
def test_combined_report_header(tmp_path, exit_code, generated, phase_status, junit, pytest_rc, expected):
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    errored = int(phase_status == "error")
    report = {
        "exit_code": exit_code,
        "test_cases": {"generated": generated, "with_failures": 0, "errored": errored},
        "failures": [],
        "errors": [{"type": "Network Error"}] if errored else [],
        "phases": {
            phase: {"status": status, "skip_reason": "disabled" if status == "skip" else None}
            for phase, status in (
                ("examples", phase_status), ("coverage", "skip"), ("fuzzing", "skip"), ("stateful", "skip")
            )
        },
        "operations": {
            "selected": 1, "tested": int(bool(generated)), "errored": errored,
            "skipped": int(not generated), "skip_reasons": [],
        },
    }
    event = {"ScenarioFinished": {
        "phase": "examples",
        "recorder": {"label": "GET /orders", "cases": {"case": {"is_probe": False}}},
    }}
    (evidence / "report.json").write_text(json.dumps(report), encoding="utf-8")
    (evidence / "events.ndjson").write_text(json.dumps(event) if generated else "", encoding="utf-8")
    if junit is not None:
        tests = int(junit != "empty")
        errors = int(junit == "error")
        (evidence / "junit.xml").write_text(f'<testsuite tests="{tests}" errors="{errors}"/>', encoding="utf-8")

    html = render_report(
        tmp_path, mode="combined", planned_phases={"examples"}, pytest_exit_code=pytest_rc,
    ).read_text(encoding="utf-8")
    assert re.search(rf"<h1>[^\n]*>{re.escape(expected)}</span></h1>", html)
    if junit is None:
        assert "evidence/junit.xml（缺失文件" in html
    if exit_code == 2:
        assert "<code>2</code>" in html
        assert "2=未执行" not in html


@pytest.mark.parametrize(
    ("denominator", "count", "expected"),
    [({"required_total": 0}, 0, "0/0（N/A）"), ({}, 7, "7（分母未知）")],
)
def test_scenario_coverage_empty_or_unknown_denominator(tmp_path, denominator, count, expected):
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    (evidence / "scenario-coverage.json").write_text(
        json.dumps({**denominator, "generated": count}), encoding="utf-8",
    )
    html = render_report(tmp_path, mode="scenario", planned_phases=set()).read_text(encoding="utf-8")
    assert f"<td>{expected}</td>" in html
    if not denominator:
        assert "固定分母 N=0" not in html
        assert "/0（N/A）" not in html


def test_plan_only_keeps_declared_historical_reports(tmp_path):
    workspace = tmp_path / "project"
    old_report = workspace / "test-reports" / "old" / "index.html"
    old_report.parent.mkdir(parents=True)
    old_report.write_text("<h1>Historical report</h1>", encoding="utf-8")
    events = tmp_path / "events.json"
    events.write_text(json.dumps({
        "events": [{"seq": 1, "stage": "unified_plan"}],
        "allowed_input_files": [old_report.relative_to(workspace).as_posix()],
    }), encoding="utf-8")

    assert evaluate_workspace_case("plan_only_without_generation", workspace, events_path=events)["generated_files"] == []
    new_report = workspace / "test-reports" / "new" / "index.html"
    new_report.parent.mkdir()
    new_report.write_text("<h1>New report</h1>", encoding="utf-8")
    with pytest.raises(ArtifactValidationError, match="test-reports/new/index.html"):
        evaluate_workspace_case("plan_only_without_generation", workspace, events_path=events)
    assert old_report.read_text(encoding="utf-8") == "<h1>Historical report</h1>"


def test_html_report_formats_diagnostics_without_serialized_source(tmp_path):
    run_dir = tmp_path / generate_run_id()
    evidence = run_dir / "evidence"
    evidence.mkdir(parents=True)
    response = {
        "status_code": 422,
        "body": json.dumps({"reason": "Order quantity rejected", "invalid": ["zero", "negative"]}),
        "headers": {"Authorization": "Basic synthetic-basic-value", "X-API-Key": "synthetic-key"},
        "future_field": [{"detail": "<script>synthetic tag</script>"}],
    }
    report = {
        "exit_code": 1,
        "test_cases": {"generated": 1, "with_failures": 1, "errored": 1},
        "operations": {"selected": 1, "tested": 1, "errored": 1, "skipped": 0},
        "phases": {
            phase: {"status": "error" if phase == "examples" else "skip"}
            for phase in ("examples", "coverage", "fuzzing", "stateful")
        },
        "failures": [{"operation": "POST /orders", "response": response}],
        "errors": [{"type": "Network Error", "message": '{"retry": false, "attempt": 2}'}],
    }
    event = {"ScenarioFinished": {
        "phase": "examples",
        "recorder": {"label": "POST /orders", "cases": {"main": {"is_probe": False}}},
    }}
    (evidence / "report.json").write_text(json.dumps(report), encoding="utf-8")
    (evidence / "events.ndjson").write_text(json.dumps(event) + "\n", encoding="utf-8")
    (evidence / "junit.xml").write_text(
        '<testsuite tests="1" failures="1"><testcase name="order">'
        '<failure message=\'{ "expected": ["accepted"] }\'>Body detail stays visible</failure>'
        '</testcase></testsuite>', encoding="utf-8",
    )
    (evidence / "pytest.log").write_text(
        'Start {order} [INFO]\n'
        '{"step": "create", "token": "synthetic-json-token"}\n'
        '{"step": "lookup", "result": {"id": 42}}\n'
        '{\n  "cleanup": ["removed order"]\n}\n'
        "{'python_context': ['literal value']}\n"
        'Done [orders] Token=synthetic-text-token\n',
        encoding="utf-8",
    )
    (evidence / "scenario-coverage.json").write_text(json.dumps({
        "required_total": 8, "generated": 7,
        "gaps": {"generated": [{"id": "order-delete", "reason": "missing assertion"}]},
        "not_applicable": [{"id": "rollback", "reason": "no transaction contract"}],
    }), encoding="utf-8")

    html = render_report(run_dir, mode="combined", planned_phases={"examples"}).read_text(encoding="utf-8")
    for fragment in (
        "<h3>失败明细</h3>", "<h3>错误明细</h3>", "响应状态码", "Order quantity rejected",
        "future_field", "&lt;script&gt;synthetic tag&lt;/script&gt;", "Network Error", "retry",
        "Body detail stays visible", "accepted", "Start {order} [INFO]", "lookup", "removed order",
        "python_context", "literal value", "Done [orders] Token=[Filtered]", "7/8（87.5%）",
        "order-delete", "missing assertion", "no transaction contract",
    ):
        assert fragment in html
    for raw_fragment in (
        "{&quot;operation&quot;", "{&quot;reason&quot;", "{&quot;retry&quot;", "{&quot;step&quot;",
        "{ &quot;expected&quot;", "{&#x27;python_context&#x27;", "{&#x27;id&#x27;",
        "<script>synthetic tag</script>",
    ):
        assert raw_fragment not in html
    info = verify_html_report_bundle(run_dir, forbid_secrets=(
        "synthetic-basic-value", "synthetic-key", "synthetic-json-token", "synthetic-text-token",
    ))
    assert {"evidence/report.json", "evidence/events.ndjson", "evidence/pytest.log"} <= set(info["links"])
    assert json.loads((evidence / "report.json").read_text(encoding="utf-8")) == report


def test_html_report_renders_with_malformed_diagnostics(tmp_path):
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    (evidence / "report.json").write_text(json.dumps({
        "phases": {"examples": {"status": []}},
        "operations": {"errored": {"invalid": True}},
        "failures": 42, "errors": {"detail": "Wrong container"},
    }), encoding="utf-8")
    (evidence / "junit.xml").write_text('<testsuite tests="bad"/>', encoding="utf-8")
    (evidence / "scenario-coverage.json").write_text(
        '{"required_total": 8, "generated": {"invalid": true}, "gaps": {"generated": 1}}',
        encoding="utf-8",
    )
    html = render_report(tmp_path, mode="combined", planned_phases={"examples"}).read_text(encoding="utf-8")
    assert "不可采信" in html
    assert "JUnit XML 解析失败" in html
    assert "缺失阶段事件文件" in html
    assert "计数无效" in html
    assert "Wrong container" in html
    assert "{&quot;invalid&quot;" not in html


@pytest.mark.parametrize("report_text", ['{"test_cases": {"generated": {"internal_token": "synthetic"}}}', "{broken"])
def test_ci_fallback_keeps_malformed_evidence_out_of_summary(tmp_path, report_text):
    _, script = _extract_ci_run_blocks()
    fake_schemathesis = """
schemathesis() {
    mkdir -p "test-reports/${RUN_ID}/evidence"
    printf '%s' "$REPORT_TEXT" > "test-reports/${RUN_ID}/evidence/report.json"
    return 7
}
"""
    result = subprocess.run(
        ["bash", "-eu", "-c", fake_schemathesis + script],
        cwd=tmp_path,
        env={**os.environ, "REPORT_TEXT": report_text, "STAGING_URL": "http://127.0.0.1:1",
             "STAGING_API_TOKEN": "dummy", "PYTHONDONTWRITEBYTECODE": "1"},
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 7, result.stderr
    run_dir, = (tmp_path / "test-reports").iterdir()
    html = (run_dir / "index.html").read_text(encoding="utf-8")
    assert "generated=未知" in html
    assert "internal_token" not in html
    assert 'href="evidence/report.json"' in html


def test_html_report_formats_json_inside_diagnostic_text(tmp_path):
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    log = (
        'Response body: {"status": "rejected"} after call\n'
        'INFO response {"order_id": 7, "auth_token": "dummy-auth-token"}{"next": 8}\n'
        'headers: [["X-API-Key", "dummy-header-key"]] end headers\n'
        'Multi-line body {\n  "detail": "<script>sample</script>",\n  "items": [1, 2]\n} done\n'
        'Start {order} [INFO]\n'
        'AssertionError: assert observed[0] == expected[0]\n'
        'AssertionError: assert {\'id\': 1} == {\'id\': 2}\n'
        'Source /orders/[7]/receipt\n'
        'Unknown {oops: text}\n'
        '{"standalone": "retained"}\n'
        'response[{"packed": true}] end\n'
        f'Encoded {json.dumps(json.dumps({"encoded": "decoded detail"}))} end\n'
    )
    (evidence / "pytest.log").write_text(log, encoding="utf-8")
    (evidence / "junit.xml").write_text(
        '<testsuite tests="1" failures="1"><testcase name="order">'
        '<failure>Response body: [{"value": "junit detail"}] after test</failure>'
        '</testcase></testsuite>', encoding="utf-8",
    )

    html = render_report(tmp_path, mode="scenario", planned_phases=set()).read_text(encoding="utf-8")
    for fragment in (
        "Response body: ", "<dt>status</dt>", "rejected", " after call", "INFO response ",
        "<dt>order_id</dt>", "<dt>next</dt>", "<dt>auth_token</dt><dd>[Filtered]</dd>",
        "<dt>X-API-Key</dt><dd>[Filtered]</dd>", " end headers", "Multi-line body ",
        "&lt;script&gt;sample&lt;/script&gt;", " done", "Start {order} [INFO]",
        "AssertionError: assert observed[0] == expected[0]",
        "AssertionError: assert {&#x27;id&#x27;: 1} == {&#x27;id&#x27;: 2}",
        "Source /orders/[7]/receipt", "Unknown {oops: text}", "<dt>standalone</dt>",
        "<dt>packed</dt>", "<dt>encoded</dt>", "decoded detail",
        "<dt>value</dt>", "junit detail", " after test", 'href="evidence/pytest.log"',
    ):
        assert fragment in html
    for raw in ("{&quot;status&quot;", "{&quot;order_id&quot;", "{&quot;next&quot;",
                "[[&quot;X-API-Key", "{&quot;value&quot;", "dummy-auth-token",
                "dummy-header-key", "{&quot;packed&quot;", "\\&quot;encoded", "<script>sample</script>"):
        assert raw not in html
    assert (evidence / "pytest.log").read_text(encoding="utf-8") == log


@pytest.mark.parametrize("prefix", ["x" * 262_145, "[INFO]" * 2_049, "[" * 2_049])
def test_html_report_leaves_over_limit_diagnostics_in_evidence(tmp_path, prefix):
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    original = prefix + ' {"auth_token": "dummy-limit-token"}'
    log = evidence / "pytest.log"
    log.write_text(original, encoding="utf-8")

    html = render_report(tmp_path, mode="scenario", planned_phases=set()).read_text(encoding="utf-8")
    assert "明细超出展示范围" in html
    assert "dummy-limit-token" not in html
    assert 'href="evidence/pytest.log"' in html
    assert log.read_text(encoding="utf-8") == original


@pytest.mark.parametrize("mode", ["single", "scenario", "combined"])
def test_report_dashboard_displays_only_supported_counts(tmp_path, mode):
    run = tmp_path / generate_run_id()
    evidence = run / "evidence"
    evidence.mkdir(parents=True)
    if mode != "scenario":
        report = {
            "exit_code": 0, "test_cases": {"generated": 3, "with_failures": 0, "errored": 0},
            "operations": {"selected": 1, "tested": 1, "errored": 0, "skipped": 0},
            "phases": {
                phase: {"status": "success" if phase in {"examples", "coverage"} else "skip"}
                for phase in ("examples", "coverage", "fuzzing", "stateful")
            },
        }
        (evidence / "report.json").write_text(json.dumps(report), encoding="utf-8")
        events = [
            {"ScenarioFinished": {"phase": phase, "recorder": {"label": "GET /orders", "cases": cases}}}
            for phase, cases in (
                ("examples", {"a": {"is_probe": False}, "probe": {"is_probe": True}}),
                ("coverage", {"b": {"is_probe": False}, "c": {"is_probe": False}}),
            )
        ]
        (evidence / "events.ndjson").write_text("\n".join(map(json.dumps, events)), encoding="utf-8")
    if mode != "single":
        (evidence / "junit.xml").write_text('<testsuite tests="3"/>', encoding="utf-8")
        (evidence / "pytest.log").write_text("Order lookup passed", encoding="utf-8")
        (evidence / "scenario-coverage.json").write_text(json.dumps({
            "required_total": 8, "planned": 8, "generated": 7, "executed": 0,
        }), encoding="utf-8")

    def render():
        return render_report(run, mode=mode, planned_phases={"examples", "coverage"}).read_text(encoding="utf-8")

    html = render()
    assert 'href="#evidence"' in html
    assert ('id="phase-chart"' in html) == (mode != "scenario")
    assert ('id="coverage-chart"' in html) == (mode != "single")
    if mode != "scenario":
        assert 'value="1" max="2"' in html
        assert 'value="2" max="2"' in html
        assert 'value="0" max="2"' in html
        assert "探针请求（单列）：1" in html
        only_probe = {"ScenarioFinished": {"phase": "examples", "recorder": {"cases": {"probe": {"is_probe": True}}}}}
        (evidence / "events.ndjson").write_text("\n".join(map(json.dumps, (only_probe, events[1]))), encoding="utf-8")
        report["test_cases"]["generated"] = 2
        (evidence / "report.json").write_text(json.dumps(report), encoding="utf-8")
        assert '<span>examples</span><strong>0</strong>' in render()
        (evidence / "events.ndjson").write_text("\n".join(map(json.dumps, events)), encoding="utf-8")
        assert "evidence/events.ndjson" in verify_html_report_bundle(run)["links"]
        report["test_cases"]["generated"] = 4
        (evidence / "report.json").write_text(json.dumps(report), encoding="utf-8")
        untrusted = render()
        assert 'id="phase-chart"' not in untrusted
        assert "阶段数据无法对账" in untrusted
    if mode != "single":
        assert 'value="7" max="8"' in html and 'value="0" max="8"' in html
        assert "7/8（87.5%）" in html and "0/8（0.0%）" in html
        assert "计数未知" in html
        assert '<summary>Pytest 日志（已脱敏）</summary>' in html
        for coverage, text in (
            ({"planned": 7}, "7（分母未知）"), ({"required_total": 0, "planned": 0}, "0/0（N/A）"),
        ):
            (evidence / "scenario-coverage.json").write_text(json.dumps(coverage), encoding="utf-8")
            updated = render()
            assert text in updated
            assert 'id="coverage-chart"' not in updated
