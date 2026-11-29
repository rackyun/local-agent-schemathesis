---
name: local-agent-schemathesis
description: "Design and run a fully self-hosted API testing workflow that combines Schemathesis property-based testing with a local AI agent (Claude Code, Cursor, etc.) for schema improvement, custom checks, and failure analysis."
type: workflow
lifecycle: active
---

# Local Agent + Schemathesis Workflow

Use this skill when the user wants a free, self-hosted alternative to paid AI API testing tools (Keploy, Karate Agent, Postman Agent). Generate comprehensive API tests from OpenAPI/GraphQL using Schemathesis, and use a local agent to handle business rules, failure analysis, and schema quality.

## Core Workflow

1. **Prepare environment**
   - Ensure Schemathesis is available: `uv tool install schemathesis` or `uvx schemathesis`.
   - Confirm the user has a local agent (Claude Code, Cursor, Continue + Ollama, etc.).

2. **Schema & input quality gate**
   - Ask the agent to review the OpenAPI for missing constraints, error responses, and examples.
   - Prefer storing the spec in the repo as `openapi.yaml` or generating it from code.
   - For a combined run (Schemathesis + multi-operation scenarios) or a new multi-operation scenario, require OpenAPI, a test objective, and a readable technical design first. Reuse a sufficient design from the workspace or supplied materials; if any required input is missing or unreadable, stop at input collection (see [[scenario-patterns#技术设计清单]]). Record rule gaps or OpenAPI-vs-design conflicts as pending for user confirmation without guessing.

3. **Unified test plan (combined runs)**
   - Before generating configs, scenario drafts, or running a new combined run, output one unified test plan based on OpenAPI, the readable technical design, and the test objective (no extra confirmation step is required for the plan itself; if the user asks only for a plan, stop after outputting it). See [[case-volume#统一测试计划]] for the template and worked example.
   - **Scope**: list selected operations (`method/path` or `operationId`), business flows, priorities, rule sources, exclusions with reasons, and pending items.
   - **Schemathesis target**: per filtered operation and selected phase, state coverage target, applicable built-in/custom checks, and fuzzing sample budget ceiling (`generation.max-examples` default + `[[operations]]` overrides, summed over selected operations; actual fuzzing cases may be fewer). Materialize the planned phases (explicitly setting `[phases.stateful] enabled = false` when excluding `stateful`, because 4.34.3 enables `stateful` by default and infers transitions via `location-headers` and `dependency-analysis` even without OpenAPI `links`) and planned checks (`[checks] enabled = false` plus explicit `enabled = true` entries, with actual assertions in `hooks.py`) into `schemathesis.toml` or the single CLI run command. Account separately for `examples` (explicit schema examples plus default response data sources, so operations without explicit examples may still generate cases), `coverage` (contract- and config-driven expansion including default undeclared HTTP methods; mark pending calibration when no baseline exists), `stateful` (only when OpenAPI exposes usable `links`), and failure shrinking requests (listed separately from main cases; `0` only when verified passed and reconciled, otherwise `unknown` when evidence is missing). Distinguish budget/estimates, post-run actuals (`exit_code`, `test_cases.generated`/`with_failures`/`errored`, `phases.*.status`/`skip_reason`, `operations` counts in CLI/`--report=json`, plus non-probe `ScenarioFinished` counts in `--report=ndjson` with `is_probe` probes listed separately and reconciled against `generated`), fuzzing sample ceilings (`max-examples`), failure stop conditions (`--max-failures`), and per-request timeouts (`--request-timeout`) — never combine those three into a global HTTP request cap; avoid `--max-time` when capping a single round by `max-examples` because `--max-time` repeats fuzzing and stateful until time expires. Record option rationale, time budget, and calibration assumptions. See [[test-report#schemathesis-判定与回填规则]].
   - **Agent scenario target**: reuse stable logic IDs, sources, and necessary witnesses; estimate deduplicated cases (parameterized vs separate functions); list confirmed required logic total `N`, `pending`, and `not_applicable`, keeping the 100% confirmed logic planning gate.

4. **Run Schemathesis**
   - Standalone single-operation Schemathesis runs keep the direct CLI/TOML workflow without requiring a multi-operation technical design.
   - Start with CLI for speed: `schemathesis run openapi.yaml --url <base-url> --max-examples=100`.
   - Write every actual test run's output under the tested project's unique `test-reports/<run-id>/` directory (`YYYYMMDDTHHMMSSZ-<suffix>`): native Schemathesis HTML in `schemathesis/index.html`, structured JSON/NDJSON/pytest reproducers in `evidence/`, and render the offline entry `test-reports/<run-id>/index.html` with `scripts/render_report.py` (even when tests fail, run empty, or error; plan-only runs create no `test-reports/` directory). Combined runs share the same `run-id`.
   - Add `schemathesis.toml` for auth, phases, and per-operation overrides. See [[case-volume]] for validated examples.
   - Select phases with `--phases`:
     - `examples` runs explicit examples from the schema.
     - `coverage` generates targeted cases for schema constraints and boundary values.
     - `fuzzing` generates cases with Hypothesis. `--max-examples` applies per operation.
     - `stateful` chains dependent operations when the schema exposes usable links.

5. **Enhance with local agent**
   - Generate custom `@schemathesis.check` functions for business rules (user isolation, audit headers, etc.).
   - Place them in `hooks.py` and load via `hooks = ["./hooks.py"]` in `schemathesis.toml`. See [[hooks-examples]] for the environment-variable form.
   - Generate pytest reproducers with `--report=pytest` into `test-reports/<run-id>/evidence/test_regression.py` and adapt their assertions into permanent regression tests.
   - Improve schema based on real failures.
   - For standalone multi-operation scenario requests (with OpenAPI, readable technical design, and objective, without requesting Schemathesis or combined testing), go directly to drafting `scenarios/<name>.scenario.yaml` under [[agent-prompts#6-generate-a-multi-operation-scenario]]. For combined runs, draft from the unified plan first. In both cases, confirm the YAML draft with the user before generating `tests/test_scenario_<name>.py`. Existing confirmed YAML drafts and generated pytest files keep their direct execution path (keep `tests/test_scenario_*.py` in place, write `junit.xml`/logs to `test-reports/<run-id>/evidence/`, and render `test-reports/<run-id>/index.html`). See [[scenario-patterns]].

6. **CI dual-track**
   - PR: shallow run (`max-examples=50`).
   - Nightly/main: deep run (`max-examples=300+`, stateful enabled).
   - Pin Schemathesis, render `test-reports/<run-id>/index.html` even on failure while preserving the test exit code, and upload `test-reports/` in both workflows. See [[ci-examples]].

## Key Files to Produce

| File | Purpose | Who generates it |
|------|---------|------------------|
| `schemathesis.toml` | Auth, rate limits, phases, filters | Agent or user |
| `hooks.py` | Custom checks and hooks | Local agent |
| `tests/test_regression.py` | Fixed cases from failures | Local agent |
| `test-reports/<run-id>/index.html` | Offline unified HTML entry (`schemathesis/`, `evidence/`) | `scripts/render_report.py` / Agent |
| `.github/workflows/api-test-*.yml` | CI pipelines | Agent |
| `AGENTS.md` / `CLAUDE.md` | Project rules for the agent | Agent |

## Common Commands

```bash
# Quick smoke (outputs into test-reports/<run-id>/ and renders offline index.html even on failure)
RUN_ID="$(python3 scripts/render_report.py --new-run-id)"
ST_RC=0
uvx schemathesis@4.34.3 run openapi.yaml --url http://localhost:8080 --max-examples=50 \
  --phases=examples,coverage,fuzzing \
  --report=html,json,ndjson \
  --report-html-path="test-reports/${RUN_ID}/schemathesis" \
  --report-json-path="test-reports/${RUN_ID}/evidence/report.json" \
  --report-ndjson-path="test-reports/${RUN_ID}/evidence/events.ndjson" || ST_RC=$?
python3 scripts/render_report.py --run-dir "test-reports/${RUN_ID}" \
  --mode single --planned-phases examples,coverage,fuzzing \
  --schemathesis-exit-code "$ST_RC" --max-examples 50
(exit "$ST_RC")

# Load configured hooks and write unified HTML, Schemathesis HTML, JSON, NDJSON, and pytest reproducer
RUN_ID="$(python3 scripts/render_report.py --new-run-id)"
ST_RC=0
uvx schemathesis@4.34.3 --config-file schemathesis.toml run openapi.yaml \
  --url http://localhost:8080 --report=html,json,ndjson,pytest \
  --report-html-path="test-reports/${RUN_ID}/schemathesis" \
  --report-json-path="test-reports/${RUN_ID}/evidence/report.json" \
  --report-ndjson-path="test-reports/${RUN_ID}/evidence/events.ndjson" \
  --report-pytest-path="test-reports/${RUN_ID}/evidence/test_regression.py" || ST_RC=$?
python3 scripts/render_report.py --run-dir "test-reports/${RUN_ID}" \
  --mode single --planned-phases examples,coverage,fuzzing \
  --schemathesis-exit-code "$ST_RC"
(exit "$ST_RC")

# Set API_TOKEN to the token used for the original run.
# Replace <schema-key> and <crash-file> with names from the crash directory.
uvx schemathesis@4.34.3 replay --keep ".schemathesis/default/cache/crashes/<schema-key>/<crash-file>.json" \
  -H "Authorization: Bearer ${API_TOKEN}"
```

Open `test-reports/<run-id>/index.html` offline (and follow its relative link to `schemathesis/index.html` or `evidence/`). Keep the entire `test-reports/<run-id>/` directory together when copying or archiving. The generated pytest reproducer under `evidence/test_regression.py` captures observed failures; restore redacted auth from your test environment and add business-specific assertions where needed before promoting it into `tests/test_regression.py`.

`replay` accepts a saved crash file or a crash directory. The crash file stores the Authorization value as `[Filtered]`, so pass the original credentials again when replaying an authenticated request. If the JSON has been moved away from its crash directory and `manifest.json`, pass `--schema-location openapi.yaml` and set `--url` to the original API base URL. In 4.34.3 it also resolves a test case ID when a corresponding crash file is available in the cache. For failures without a saved crash, use the printed curl command or the generated pytest reproducer.

## Local verification with 4.34.3

The commands below use a local OpenAPI fixture. `"$BASE_URL"`, `"$CRASH_FILE"`, and `"$CASE_ID"` stand for values from that run.

| Command | Observed output |
|---------|-----------------|
| `uvx schemathesis@4.34.3 --help` | Listed `--config-file PATH` and the `replay` command. |
| `uvx schemathesis@4.34.3 replay --help` | `Usage: schemathesis replay [OPTIONS] [PATH]` |
| `uvx schemathesis@4.34.3 replay --keep "$CRASH_FILE" --url "$BASE_URL" -H "Authorization: Bearer local-demo"` | `Replaying 1 case from` the saved JSON file and `ST103 Undocumented status code` for the fixture's HTTP 201. |
| `uvx schemathesis@4.34.3 replay --keep "$CASE_ID" --url "$BASE_URL" -H "Authorization: Bearer local-demo"` | Replayed the same saved case by its test case ID. |
| `uvx schemathesis@4.34.3 run --help` | Listed all four phases, `--report-html-path DIRECTORY`, and `--report-pytest-path FILENAME`. |
| `uvx schemathesis@4.34.3 run openapi.json --url "$BASE_URL" -H "Authorization: Bearer local-demo" --mode=positive --max-examples=2 --phases=examples,coverage,fuzzing,stateful` | Examples, Coverage, and Fuzzing passed. The fixture had no links, so output reported `Stateful (not applicable)`. |

## When to Read More

- For multi-operation scenario drafts and pytest examples → see [[scenario-patterns]]
- For custom check patterns and hook examples → see [[hooks-examples]]
- For CI templates → see [[ci-examples]]
- For ready-to-use agent prompts → see [[agent-prompts]]
- For case generation volume recommendations and the unified test plan template → see [[case-volume]]
- For post-run test analysis report template → see [[test-report]]
- Full knowledge graph → `references/INDEX.md`

## Knowledge Graph

Start at `references/INDEX.md` for the full map.

## Success Criteria

- Schema is reviewed before the first deep run.
- At least one custom check exists for a business rule the schema cannot express.
- Failures produce both a curl repro and a regression test.
- PR pipeline stays under 5 minutes; nightly can run longer.
