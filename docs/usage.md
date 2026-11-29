# 操作指南

## 准备输入

将 [SKILL.md](../SKILL.md) 提供给本地 Agent，按其中的工作流使用。手动执行下面的命令需要 Bash、Python 3.11 或更新版本、`uv` 以及已启动的测试环境。命令从**被测项目根目录**执行，测试会向目标服务发出请求，请使用可写入测试数据的环境。

单接口测试需要 OpenAPI 文件和服务地址。新建多接口场景或联合测试还需要可读取的技术设计和测试目标。可以提供设计路径、附件或你确认的精简设计，并参考[技术设计清单](../references/scenario-patterns.md#技术设计清单)补齐输入。

## 选择测试入口

| 目标 | 操作 |
| --- | --- |
| 检查接口是否符合 OpenAPI | 设置 `MODE=single`，运行下方命令。该入口无需先拟定联合计划。若 OpenAPI 提供可用的 `links`，可在 `ST_PHASES` 中加入 `stateful` 验证接口依赖。 |
| 新建多接口业务场景 | 使用 [Agent 场景提示词](../references/agent-prompts.md#6-generate-a-multi-operation-scenario)生成 YAML 草稿。确认后生成 pytest，设置 `MODE=scenario` 运行。 |
| 运行已有场景 | 若已有与确认过的 YAML 对应的 pytest，直接设置 `MODE=scenario` 运行。 |
| 开展联合测试 | 使用 [Agent 联合测试提示词](../references/agent-prompts.md#7-generate-a-unified-test-plan-and-execute)制定[统一测试计划](../references/case-volume.md#统一测试计划)，再生成配置与 YAML 草稿。确认 YAML 并生成 pytest 后，设置 `MODE=combined`，两类测试共用同一 `RUN_ID`。 |
| 只做规划 | 告诉 Agent「只提供统一测试计划」。到交付计划为止，既不生成配置、YAML 或 pytest，也不运行测试或创建报告目录。 |

例如，可以请 Agent 读取 `openapi.yaml` 和 `docs/order-flow.md`，验证建单后能按返回的 ID 查到同一笔订单，并在测试结束后清理，先给你看 YAML 草稿。Agent 先复用工作区或已提供的资料。缺少必要输入时先补齐，业务规则缺失或与 OpenAPI 冲突时，将受影响的逻辑标为待确认。

仅需要场景时，直接出 `scenarios/create_then_get_order.scenario.yaml` 草稿。联合测试先交付计划，列出两类测试的规模和覆盖目标，随后生成配置和草稿。生成 `tests/test_scenario_create_then_get_order.py` 前需要确认当前 YAML 草稿。完整示例见[场景化多接口测试](../references/scenario-patterns.md)。

## 运行测试

先导出 `SKILL_DIR`（本技能仓库的绝对路径）和 `API_BASE_URL`（被测服务地址）。需要 Bearer 鉴权时，从环境提供测试令牌 `API_TOKEN`。Schemathesis 将它用作 Authorization 请求头。运行本文链接的订单 pytest 示例时也需设置 `API_TOKEN`，因为示例夹具会直接读取它。其他鉴权方式参见[自定义检查与鉴权示例](../references/hooks-examples.md)。

以下命令默认运行单接口测试。可事先导出 `MODE=scenario` 或 `MODE=combined` 切换入口。若文件名不同，可导出 `OPENAPI_FILE` 或 `SCENARIO_TEST` 覆盖示例路径。场景测试源文件保留原位。

```bash
(
  : "${SKILL_DIR:?请设置 SKILL_DIR 为技能仓库的绝对路径}"
  : "${API_BASE_URL:?请设置 API_BASE_URL 为测试服务地址}"

  MODE="${MODE:-single}"
  ST_PHASES="${ST_PHASES:-examples,coverage,fuzzing}"
  OPENAPI_FILE="${OPENAPI_FILE:-openapi.yaml}"
  SCENARIO_TEST="${SCENARIO_TEST:-tests/test_scenario_create_then_get_order.py}"
  case "$MODE" in
    single|scenario|combined) ;;
    *) printf '不支持的 MODE: %s\n' "$MODE" >&2; exit 2 ;;
  esac

  RENDERER="$SKILL_DIR/scripts/render_report.py"
  RUN_ID="$(python3 "$RENDERER" --new-run-id)" || exit "$?"
  RUN_DIR="test-reports/$RUN_ID"
  mkdir -p "$RUN_DIR/evidence" || exit "$?"

  REPORT_ARGS=()
  ST_RC=0
  PY_RC=0
  if [[ "$MODE" == single || "$MODE" == combined ]]; then
    ST_ARGS=()
    ST_CONFIG_ARGS=()
    if [[ -n "${API_TOKEN:-}" ]]; then
      ST_ARGS+=(-H "Authorization: Bearer ${API_TOKEN}")
    fi
    if [[ "$MODE" == combined ]]; then
      ST_CONFIG_ARGS+=(--config-file "${ST_CONFIG:-schemathesis.toml}")
    else
      ST_ARGS+=(--phases "$ST_PHASES" --max-examples 10)
      REPORT_ARGS+=(--max-examples 10)
    fi
    uvx schemathesis@4.34.3 "${ST_CONFIG_ARGS[@]}" run "$OPENAPI_FILE" --url "$API_BASE_URL" "${ST_ARGS[@]}" \
      --report=html,json,ndjson \
      --report-html-path="$RUN_DIR/schemathesis" \
      --report-json-path="$RUN_DIR/evidence/report.json" \
      --report-ndjson-path="$RUN_DIR/evidence/events.ndjson" || ST_RC=$?
    REPORT_ARGS+=(--planned-phases "$ST_PHASES" --schemathesis-exit-code "$ST_RC")
  fi

  if [[ "$MODE" == scenario || "$MODE" == combined ]]; then
    uvx --with requests pytest -q "$SCENARIO_TEST" \
      --junitxml="$RUN_DIR/evidence/junit.xml" > "$RUN_DIR/evidence/pytest.log" 2>&1 || PY_RC=$?
    REPORT_ARGS+=(--pytest-exit-code "$PY_RC")
  fi

  REPORT_RC=0
  python3 "$RENDERER" --run-dir "$RUN_DIR" --mode "$MODE" "${REPORT_ARGS[@]}" || REPORT_RC=$?
  if [[ "$ST_RC" -ne 0 ]]; then exit "$ST_RC"; fi
  if [[ "$PY_RC" -ne 0 ]]; then exit "$PY_RC"; fi
  exit "$REPORT_RC"
)
```

单接口命令中的 `--max-examples 10` 限制每个接口操作在 `fuzzing` 阶段生成的用例数。规范示例和边界覆盖阶段会另行生成用例。

联合测试使用计划生成的 `schemathesis.toml`（可用 `ST_CONFIG` 指向其他配置）。阶段、检查项和用例预算都由该配置落实。将 `ST_PHASES` 设置成计划启用的阶段，供报告核对证据。任一路测试失败、空跑或出错时，命令仍会尝试写 HTML 并保留测试退出码。两路都返回非零时，Shell 返回 Schemathesis 的退出码，两路状态分别记录在报告中。

## 打开报告和证据

每轮报告位于被测项目根目录的 `test-reports/<run-id>/`。可离线打开 `index.html`，然后查看状态、阶段条形图、场景覆盖以及失败详情。报告会标明缺失或无法核对的证据。

- `schemathesis/index.html` 保存 Schemathesis 原生报告。
- `evidence/report.json` 和 `evidence/events.ndjson` 提供测试结果与阶段事件。
- `evidence/junit.xml` 和 `evidence/pytest.log` 保存 pytest 的结果与日志。请 Agent 按[场景覆盖规则](../references/test-report.md#报告模板可直接要求-agent-填充)补充 `evidence/scenario-coverage.json`，记录固定分母及各阶段实际覆盖。

搬移或打包时保留整个单轮目录，相对链接仍有效。需要补充失败根因时，请 Agent 根据[测试分析报告规范](../references/test-report.md)读取已隐藏凭据的失败信息。
