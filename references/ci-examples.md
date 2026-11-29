---
description: "GitHub Actions CI templates for PR and nightly Schemathesis runs"
connections: [hooks-examples]
---

# CI Examples

Set the repository secrets `STAGING_URL` and `STAGING_API_TOKEN` for the target API. The examples use Bearer auth. The PR job skips fork PRs, where GitHub Actions withholds repository secrets. Both workflows install Schemathesis 4.34.3, write all outputs under `test-reports/<run-id>/` (`index.html`, `schemathesis/index.html`, `evidence/`), render the offline `index.html` even when tests fail while preserving the original Schemathesis exit code, and upload `test-reports/`.

## PR workflow (shallow)

```yaml
# .github/workflows/api-test-pr.yml
name: API Test (PR)
on: [pull_request]
jobs:
  test:
    if: github.event.pull_request.head.repo.full_name == github.repository
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: '3.13'
      - run: python -m pip install schemathesis==4.34.3
      - name: Run Schemathesis
        env:
          STAGING_URL: ${{ secrets.STAGING_URL }}
          STAGING_API_TOKEN: ${{ secrets.STAGING_API_TOKEN }}
        run: |
          : "${STAGING_URL:?Set the STAGING_URL secret}"
          : "${STAGING_API_TOKEN:?Set the STAGING_API_TOKEN secret}"
          RUN_ID="$(python3 -c 'import datetime, uuid; print(datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ-") + uuid.uuid4().hex[:6])')"
          ST_RC=0
          schemathesis run openapi.yaml --url "$STAGING_URL" \
            --header "Authorization: Bearer $STAGING_API_TOKEN" \
            --max-examples=50 --phases=examples,coverage,fuzzing \
            --report=html,json,ndjson,pytest \
            --report-html-path="test-reports/${RUN_ID}/schemathesis" \
            --report-json-path="test-reports/${RUN_ID}/evidence/report.json" \
            --report-ndjson-path="test-reports/${RUN_ID}/evidence/events.ndjson" \
            --report-pytest-path="test-reports/${RUN_ID}/evidence/test_regression.py" || ST_RC=$?
          if [ -f scripts/render_report.py ]; then
            python3 scripts/render_report.py --run-dir "test-reports/${RUN_ID}" \
              --mode single --planned-phases examples,coverage,fuzzing \
              --schemathesis-exit-code "$ST_RC" --max-examples 50
          else
            RUN_DIR="test-reports/${RUN_ID}" ST_RC="$ST_RC" python3 - <<'PY'
          import html, json, os
          from pathlib import Path
          rd = Path(os.environ["RUN_DIR"])
          rd.mkdir(parents=True, exist_ok=True)
          rep_p = rd / "evidence" / "report.json"
          try:
              rep = json.loads(rep_p.read_text(encoding="utf-8"))
          except (OSError, ValueError, RecursionError):
              rep = None
          tc = rep.get("test_cases") if isinstance(rep, dict) else None

          def count(field):
              value = tc.get(field) if isinstance(tc, dict) else None
              return str(value) if type(value) is int and value >= 0 else "未知"

          links = [f'<li><a href="{html.escape(p)}">{html.escape(p)}</a></li>'
                   for p in ("schemathesis/index.html", "evidence/report.json", "evidence/events.ndjson", "evidence/test_regression.py")
                   if (rd / p).is_file()]
          (rd / "index.html").write_text(
              f'<!DOCTYPE html><html lang="zh-CN"><meta charset="utf-8"><title>API 测试报告 {html.escape(rd.name)}</title>'
              f'<body><h1>API 测试报告 ({html.escape(rd.name)})</h1>'
              f'<p>exit_code={html.escape(str(os.environ.get("ST_RC")))}, '
              f'generated={count("generated")}, '
              f'with_failures={count("with_failures")}, '
              f'errored={count("errored")}</p>'
              f'<ul>{"".join(links) or "<li>无可用产物</li>"}</ul></body></html>\n',
              encoding="utf-8",
          )
          PY
          fi
          exit "$ST_RC"
      - name: Upload Schemathesis reports
        if: ${{ !cancelled() }}
        uses: actions/upload-artifact@v4
        with:
          name: schemathesis-pr
          path: test-reports/
          if-no-files-found: warn
```

## Nightly workflow (deep)

```yaml
# .github/workflows/api-test-nightly.yml
name: API Test (Nightly)
on:
  schedule:
    - cron: '0 2 * * *'
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: '3.13'
      - run: python -m pip install schemathesis==4.34.3
      - name: Run Schemathesis
        env:
          STAGING_URL: ${{ secrets.STAGING_URL }}
          STAGING_API_TOKEN: ${{ secrets.STAGING_API_TOKEN }}
        run: |
          : "${STAGING_URL:?Set the STAGING_URL secret}"
          : "${STAGING_API_TOKEN:?Set the STAGING_API_TOKEN secret}"
          RUN_ID="$(python3 -c 'import datetime, uuid; print(datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ-") + uuid.uuid4().hex[:6])')"
          ST_RC=0
          schemathesis run openapi.yaml --url "$STAGING_URL" \
            --header "Authorization: Bearer $STAGING_API_TOKEN" \
            --max-examples=400 --phases=examples,coverage,fuzzing,stateful \
            --report=html,json,ndjson,pytest \
            --report-html-path="test-reports/${RUN_ID}/schemathesis" \
            --report-json-path="test-reports/${RUN_ID}/evidence/report.json" \
            --report-ndjson-path="test-reports/${RUN_ID}/evidence/events.ndjson" \
            --report-pytest-path="test-reports/${RUN_ID}/evidence/test_regression.py" || ST_RC=$?
          if [ -f scripts/render_report.py ]; then
            python3 scripts/render_report.py --run-dir "test-reports/${RUN_ID}" \
              --mode single --planned-phases examples,coverage,fuzzing,stateful \
              --schemathesis-exit-code "$ST_RC" --max-examples 400
          else
            RUN_DIR="test-reports/${RUN_ID}" ST_RC="$ST_RC" python3 - <<'PY'
          import html, json, os
          from pathlib import Path
          rd = Path(os.environ["RUN_DIR"])
          rd.mkdir(parents=True, exist_ok=True)
          rep_p = rd / "evidence" / "report.json"
          try:
              rep = json.loads(rep_p.read_text(encoding="utf-8"))
          except (OSError, ValueError, RecursionError):
              rep = None
          tc = rep.get("test_cases") if isinstance(rep, dict) else None

          def count(field):
              value = tc.get(field) if isinstance(tc, dict) else None
              return str(value) if type(value) is int and value >= 0 else "未知"

          links = [f'<li><a href="{html.escape(p)}">{html.escape(p)}</a></li>'
                   for p in ("schemathesis/index.html", "evidence/report.json", "evidence/events.ndjson", "evidence/test_regression.py")
                   if (rd / p).is_file()]
          (rd / "index.html").write_text(
              f'<!DOCTYPE html><html lang="zh-CN"><meta charset="utf-8"><title>API 测试报告 {html.escape(rd.name)}</title>'
              f'<body><h1>API 测试报告 ({html.escape(rd.name)})</h1>'
              f'<p>exit_code={html.escape(str(os.environ.get("ST_RC")))}, '
              f'generated={count("generated")}, '
              f'with_failures={count("with_failures")}, '
              f'errored={count("errored")}</p>'
              f'<ul>{"".join(links) or "<li>无可用产物</li>"}</ul></body></html>\n',
              encoding="utf-8",
          )
          PY
          fi
          exit "$ST_RC"
      - name: Upload Schemathesis reports
        if: ${{ !cancelled() }}
        uses: actions/upload-artifact@v4
        with:
          name: schemathesis-nightly
          path: test-reports/
          if-no-files-found: warn
```

## Local verification with 4.34.3

The local regression runs the PR shell block with the renderer and the nightly shell block with its standalone fallback. It uses a mock order server at `127.0.0.1` and a dummy `STAGING_API_TOKEN` for the passing case, then targets a closed local port for the failure case. It checks exit code `0` for success, a nonzero code for failure, and a valid offline `test-reports/<run-id>/index.html` in both cases. The shell blocks return the original Schemathesis exit code. Artifact upload was not exercised on GitHub Actions runners.
