# local-agent-schemathesis

用 Schemathesis 从 OpenAPI 自动生成 API 测试，再用本地 Agent（如 Claude Code、Cursor 或 Continue）完善接口规范、编写业务断言、分析失败，并将用户描述的业务链路转成 pytest 测试。

| 测试目标 | 用法 |
| --- | --- |
| 检查接口是否符合 OpenAPI | Schemathesis 运行规范中的示例，并生成边界用例和正负例。 |
| 根据接口依赖自动串联请求 | OpenAPI 有可用的 `links`（接口间参数映射）时，使用 Schemathesis 的 `stateful` 阶段。 |
| 验证指定的多接口业务链路 | 提供 OpenAPI、可读取的技术设计文档和测试目标，直接走 [Agent 提示词第 6 节](references/agent-prompts.md#6-generate-a-multi-operation-scenario) 输出场景 YAML 草稿，确认后生成独立的 pytest 测试。 |
| 开展 Schemathesis + 多接口联合测试 | 提供 OpenAPI、可读取的技术设计文档和测试目标，先按[统一测试计划](references/case-volume.md#统一测试计划)输出两类规模与覆盖目标（只要计划时不产生文件），再生成配置、确认 YAML 草稿并生成 pytest。 |

## 快速开始

1. 准备 `uv`、待测项目的 OpenAPI 文件和一个已启动的测试环境。在下面的命令中换成实际的文件路径和服务地址。Schemathesis 会发出真实请求，请使用可写入测试数据的环境。
2. 在待测项目中运行下面的命令（统一将本轮产出写入被测项目根目录 `test-reports/<run-id>/`，即使测试失败或出错也会生成可离线打开的主报告 `index.html`）。需要 Bearer 鉴权时，先在环境中设置测试令牌 `API_TOKEN`，再给命令加上 `-H "Authorization: Bearer ${API_TOKEN}"`。

   ```bash
   export API_BASE_URL=http://127.0.0.1:8080
   RUN_ID="$(python3 /path/to/local-agent-schemathesis/scripts/render_report.py --new-run-id)"
   ST_RC=0
   uvx schemathesis@4.34.3 run openapi.yaml --url "$API_BASE_URL" \
     --phases=examples,coverage,fuzzing --max-examples=10 \
     --report=html,json,ndjson \
     --report-html-path="test-reports/${RUN_ID}/schemathesis" \
     --report-json-path="test-reports/${RUN_ID}/evidence/report.json" \
     --report-ndjson-path="test-reports/${RUN_ID}/evidence/events.ndjson" || ST_RC=$?
   python3 /path/to/local-agent-schemathesis/scripts/render_report.py \
     --run-dir "test-reports/${RUN_ID}" --mode single \
     --planned-phases examples,coverage,fuzzing \
     --schemathesis-exit-code "$ST_RC" --max-examples 10
   (exit "$ST_RC")
   ```

   `--max-examples=10` 在这条命令中限制每个 API 操作在 `fuzzing` 阶段生成的用例数。规范示例和边界覆盖阶段会另行生成用例。

3. 直接离线打开 `test-reports/<run-id>/index.html` 查看主分析报告，并通过相对链接跳转同轮 `schemathesis/index.html` 与 `evidence/` 证据文件（移动或打包整个 `test-reports/<run-id>/` 目录后链接仍有效）。需要人工补充根因时，在 Agent 中打开待测项目，请它读取本仓库的 [SKILL.md](SKILL.md) 和 [测试分析报告](references/test-report.md)，并提供已隐藏凭证的失败信息；若仅要求生成计划，不会创建 `test-reports/` 目录。

## 从业务描述生成多接口测试

1. 准备 OpenAPI 文件、可读取的技术设计文档和测试目标。可提供已有设计的路径、附件或你确认的精简设计，内容可按[技术设计清单](references/scenario-patterns.md#技术设计清单)填写。

   > 请读取 `openapi.yaml` 和 `docs/order-flow.md`，验证创建订单后能用返回的 ID 查到同一笔订单，并在测试结束后清理。先给我看 YAML 草稿。

2. Agent 先复用工作区或你已提供的资料。缺少 OpenAPI、测试目标或可读取的技术设计时，先索取并说明要填写哪些内容；设计可读但规则缺失或与 OpenAPI 冲突时，Agent 列出具体问题，受影响的逻辑标为待确认。
   - **仅要多接口业务 YAML**（如上面只说「先给我看 YAML 草稿」、未要求 Schemathesis 或联合测试）：直接走 [Agent 提示词第 6 节](references/agent-prompts.md#6-generate-a-multi-operation-scenario)，输出 `scenarios/create_then_get_order.scenario.yaml` 草稿，不额外附加 Schemathesis 计划或配置文件。
   - **开展新一轮联合测试**（Schemathesis + 多接口场景）：先走 [Agent 提示词第 7 节](references/agent-prompts.md#7-generate-a-unified-test-plan-and-execute) 输出[统一测试计划](references/case-volume.md#统一测试计划)（含两类规模与覆盖目标；若你只要计划则到此结束，不产生任何文件），计划本身无需额外确认，再生成配置与场景 YAML 草稿。
   - 两种路径均需你**确认当前 YAML 草稿后**，才生成 `tests/test_scenario_create_then_get_order.py`。
3. 单接口 Schemathesis 测试仍按上方「快速开始」直接运行；已有已确认 YAML 对应的 Python 测试也无需重新规划，在待测项目中保留手写源文件 `tests/test_scenario_*.py` 原位不动，设置 `API_BASE_URL` 和测试令牌 `API_TOKEN` 后将 JUnit XML 与日志写入 `test-reports/<run-id>/evidence/` 并渲染同轮 `index.html`（联合测试时与 Schemathesis 共用同一个 `RUN_ID`）：

   ```bash
   RUN_ID="$(python3 /path/to/local-agent-schemathesis/scripts/render_report.py --new-run-id)"
   mkdir -p "test-reports/${RUN_ID}/evidence"
   PY_RC=0
   uvx --with requests pytest -q tests/test_scenario_create_then_get_order.py \
     --junitxml="test-reports/${RUN_ID}/evidence/junit.xml" > "test-reports/${RUN_ID}/evidence/pytest.log" 2>&1 || PY_RC=$?
   python3 /path/to/local-agent-schemathesis/scripts/render_report.py \
     --run-dir "test-reports/${RUN_ID}" --mode scenario --pytest-exit-code "$PY_RC"
   (exit "$PY_RC")
   ```

完整的 YAML、pytest 和失败归因示例见 [场景化多接口测试](references/scenario-patterns.md)。单接口快速测试参见上方[快速开始](#快速开始)；多接口场景提示词参见 [Agent 提示词第 6 节](references/agent-prompts.md#6-generate-a-multi-operation-scenario)，联合测试提示词参见 [第 7 节](references/agent-prompts.md#7-generate-a-unified-test-plan-and-execute)。

## 参考资料

| 想做什么 | 文档 |
| --- | --- |
| 审查 OpenAPI、运行测试或重放失败 | [技能工作流](SKILL.md) |
| 配置生成量、单操作覆盖与统一测试计划 | [用例数量、配置与统一计划示例](references/case-volume.md) |
| 为接口添加业务断言 | [自定义检查与 hooks 示例](references/hooks-examples.md) |
| 配置 PR 快测和夜间测试 | [GitHub Actions 模板](references/ci-examples.md) |
