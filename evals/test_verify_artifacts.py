"""Regression checks for unified plan configs, gates, and Schemathesis reports."""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from verify_artifacts import (
    ArtifactValidationError,
    reconcile_schemathesis_report,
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

        def _405(self):
            self.send_response(405)
            self.send_header("Allow", "GET, POST, DELETE")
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
            ln = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(ln) if ln else b"{}"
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
