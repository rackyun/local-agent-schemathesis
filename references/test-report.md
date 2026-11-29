---
description: "Post-run test analysis report requirements and template for Schemathesis results"
connections: [case-volume, agent-prompts, ci-examples]
---

# Test Analysis Report

测试完成后，本地 Agent **必须**输出一份可离线打开的结构化 HTML 分析报告（[统一目录规范](#统一-html-报告目录与渲染规范)），不要只丢原始日志。

## 统一 HTML 报告目录与渲染规范

每次实际执行测试（单接口 Schemathesis、多接口 pytest 场景、联合测试），均在**被测项目根目录**创建本轮唯一目录 `test-reports/<run-id>/`（联合测试共用同一个 `<run-id>`）：

- **Run ID 生成**：推荐使用可读 UTC 时间戳加唯一后缀（如 `20261129T025200Z-a1b2c3`，可由 `python3 scripts/render_report.py --new-run-id` 生成），确保连续或并发执行互不覆盖。
- **目录布局**：
  - `test-reports/<run-id>/index.html`：主分析报告入口（中文或项目语言，内联样式、无外部链接/CDN 依赖、对日志和响应执行 HTML 转义并隐藏 `Authorization` / 令牌等凭证）。
  - `test-reports/<run-id>/schemathesis/index.html`：Schemathesis 原生 HTML 报告（`--report-html-path="test-reports/${RUN_ID}/schemathesis"`）。
  - `test-reports/<run-id>/evidence/`：本轮结构化证据（`report.json`、`events.ndjson`、`test_regression.py`、`junit.xml`、`pytest.log`、`scenario-coverage.json` 等）。
- **仪表盘**：页首汇总测试状态、模式和有证据的关键计数，可跳到两路明细与本轮证据。Schemathesis 在阶段事件可对账时用共同尺度比较非探针主用例，探针单列。Agent 覆盖图沿用固定分母，条形图直接标注计数和比例。未知计数、未知分母及零分母各自标示。长日志和失败详情可展开查看。
- **可读明细**：主报告将失败和错误分组，以字段和列表展开请求、响应及覆盖数据。日志和诊断详情中的 JSON 对象、数组按字段和列表展开，保留片段前后的普通文本及换行。超出处理范围的内容可从本轮证据查阅。原始 JSON、NDJSON 和日志可从本轮证据链接查阅。
- **链接与缺失处理**：`index.html` 只使用相对路径（如 `schemathesis/index.html`、`evidence/report.json`）链接本轮实际存在且适合交付的文件，复制或打包整个 `test-reports/<run-id>/` 后相对链接保持有效；即使正常测试失败、空跑或出错，仍须按现有证据生成 `index.html` 并如实标记缺失证据。
- **边界约束**：只做计划（plan-only）时不创建 `test-reports/` 目录或任何新产物。历史报告留在原处，离线核验时在观察记录的 `allowed_input_files` 中逐个声明其相对路径。手写 `tests/test_scenario_*.py` 等源文件留在原位。
- **联合判定**：页首取两路证据中较严重的状态。优先级从高到低为不可采信、错误、缺失、部分完成、未执行、跳过、通过。页首也列出各路状态，缺失文件另列。退出码作为原始证据展示。

```bash
# 1. 单接口 Schemathesis（先获取 RUN_ID，再写报告并渲染 index.html）
RUN_ID="$(python3 scripts/render_report.py --new-run-id)"
ST_RC=0
uvx schemathesis@4.34.3 run openapi.yaml --url "$API_BASE_URL" \
  --phases=examples,coverage,fuzzing --max-examples=50 \
  --report=html,json,ndjson \
  --report-html-path="test-reports/${RUN_ID}/schemathesis" \
  --report-json-path="test-reports/${RUN_ID}/evidence/report.json" \
  --report-ndjson-path="test-reports/${RUN_ID}/evidence/events.ndjson" || ST_RC=$?
python3 scripts/render_report.py --run-dir "test-reports/${RUN_ID}" \
  --mode single --planned-phases examples,coverage,fuzzing \
  --schemathesis-exit-code "$ST_RC" --max-examples 50
(exit "$ST_RC")

# 2. 多接口 pytest 场景（手写测试保留原位，证据落 evidence/）
RUN_ID="$(python3 scripts/render_report.py --new-run-id)"
mkdir -p "test-reports/${RUN_ID}/evidence"
PY_RC=0
pytest -q tests/test_scenario_create_then_get_order.py \
  --junitxml="test-reports/${RUN_ID}/evidence/junit.xml" > "test-reports/${RUN_ID}/evidence/pytest.log" 2>&1 || PY_RC=$?
python3 scripts/render_report.py --run-dir "test-reports/${RUN_ID}" \
  --mode scenario --pytest-exit-code "$PY_RC"
(exit "$PY_RC")

# 3. 联合测试（共用同一个 RUN_ID，汇总渲染同一份 index.html）
python3 scripts/render_report.py --run-dir "test-reports/${RUN_ID}" \
  --mode combined --planned-phases examples,coverage,fuzzing \
  --schemathesis-exit-code "$ST_RC" --pytest-exit-code "$PY_RC"
```

## 必须包含的章节

1. **概览**
   - 运行时间、`exit_code`、主用例数（`test_cases.generated`）、通过/失败（`with_failures`）/错误（`errored`）/跳过数量，探针请求单独列示
   - 覆盖的操作数（`selected` / `tested` / `errored` / `skipped` 及 `skip_reasons`）/ 总操作数
   - 使用的 `max-examples`、各 `phases` 状态与 `skip_reason`、是否启用 `stateful`、缩减次数（缺证据标未知）
   - 若跑出错误、空跑、阶段跳过或对账不一致，不得仅因 `with_failures == 0` 报通过

2. **失败分析**（按优先级排序）
   - 失败接口 + 方法
   - 失败类型（schema 违反、业务逻辑、5xx、超时、认证等）
   - 根因判断
   - 复现 curl
   - 建议修复方向

3. **Schema 改进建议**
   - 缺失的约束、错误响应、examples
   - 哪些改进能让 Schemathesis 自动覆盖更多场景

4. **自定义 Check 建议**
   - 哪些业务规则 schema 表达不了，建议写成 `@schemathesis.check`

5. **回归测试产出**
   - 已生成或建议生成的 pytest 回归用例列表

6. **下一步行动**
   - 优先级排序的待办（修 schema / 加 check / 提 examples / 过滤噪声）

7. **多接口场景**（运行场景时填写）
   - 记录场景名、每步通过 / 失败 / 跳过、变量来源和去向，以及清理结果。
   - 用状态码、断言或异常说明首个失败步骤。证据不足时将根因标记为待确认。

## Schemathesis 判定与回填规则

Schemathesis 4.34.3 报告禁止仅凭 `with_failures == 0` 判为通过。请使用 `--report=json,ndjson` 并联合读取 `exit_code`、`test_cases`（`generated` / `with_failures` / `errored`）、`phases`（`status` / `skip_reason`）与 `operations`（`selected` / `tested` / `errored` / `skipped` / `skip_reasons`）。上述关键字段必须具备有效类型与非负数值（如 `test_cases` 不得为 `null`、计数与 `failures`/`errors` 明细不得矛盾）：

| 状态结论 | 触发条件 | 说明与缩减计数 |
|---|---|---|
| **通过** | `exit_code == 0`、固定四阶段 `examples`/`coverage`/`fuzzing`/`stateful` 均有有效记录（计划选中阶段均为 `success`，未选阶段均为 `skip`）、`operations.errored == 0`、无计划内跳过、`generated > 0`、`errored == 0`、`with_failures == 0`、`failures`/`errors` 明细均为空，且非探针分阶段合计与 `generated` 对账一致 | 唯一可判全通过的情况；缩减请求记 **`0`** |
| **错误** | 关键字段有效且 `test_cases.errored > 0`、任一选中阶段 `status == "error"` 或 `operations.errored > 0`（如网络不可达导致 `errored=5, with_failures=0, exit_code=1`）；若同时缺少 `ScenarioFinished` 仍保留错误状态并标不可信 | 保留实际错误状态，不得报通过；缩减记 **未知** |
| **未执行（空跑）** | 关键字段有效、`test_cases.generated == 0` 且 NDJSON 非探针数亦为 `0`，同时 `operations.tested == 0` 或 `exit_code == 2`（如 `No examples in schema`），且无错误 | 可信空跑，不得报通过；缩减记 **未知** |
| **跳过** | 关键字段有效、`operations.skipped > 0` 或计划选中阶段 `status == "skip"` | 记录 `skip_reason`；缩减记 **未知** |
| **部分完成** | 关键字段有效且存在 `with_failures > 0`、部分选中阶段/操作失败、未选阶段意外执行（非 `skip`），或 `generated > 0` 时仅缺少 `ScenarioFinished`（含通过形 JSON 缺 NDJSON 时） | 不可判总体通过，缺 `ScenarioFinished` 或未选阶段意外执行时同时标不可信；缩减记 **未知（缺证据）** |
| **不可采信** | 报告为空对象 `{}`、`test_cases` 等关键字段缺失/类型非法、固定四阶段缺记录（如缺 `stateful`）、计数为 `0` 但 `failures`/`errors` 明细非空、`generated == 0` 但 NDJSON 有主用例事件、`generated > 0` 却出现 `tested == 0` 或 `exit_code == 2`（非真实错误）、非法 NDJSON，或非探针合计与 `generated` 不一致 | 不得判通过或可信空跑；缩减记 **未知** |

- **非探针主用例统计与探针单列**：从 NDJSON `ScenarioFinished` 事件读取 `recorder.cases`，仅将 `not case.get("is_probe", False)` 计入非探针主用例，按 `phase` 与 `recorder.label` 累加；`is_probe == true` 的探针请求（如鉴权探针）**单独列示，不计入主用例**。
- **分阶段对账**：`sum(各阶段非探针主用例)` 必须等于 JSON `test_cases.generated`。两者不等或存在非法 NDJSON 行时标为**不可采信**；`generated > 0` 但缺少 `ScenarioFinished` 事件时对账失败、结果标**不可信**（保留已有错误状态或记为**部分完成**），均不得判通过，缩减记**未知**。可用 `evals/verify_artifacts.py` 离线核对（详见 [用例数量与统一计划](case-volume.md#离线产物核验入口)）。

## 报告模板（可直接要求 Agent 填充）

```markdown
# Schemathesis 测试分析报告

**运行时间**：YYYY-MM-DD HH:MM  
**配置**：max-examples=XX, phases=..., stateful=on/off  
**结果**：通过 X / 失败 Y / 总计 Z

## 失败摘要

| 接口 | 方法 | 失败类型 | 严重程度 | 简要原因 |
|------|------|----------|----------|----------|
| /users/{id} | GET | 业务逻辑 | 高 | 返回了其他用户数据 |

## 详细失败

### 1. GET /users/{id} — 数据越权

- **复现 curl**：
  ```bash
  curl ...
  ```
- **根因**：...
- **建议**：添加自定义 check `check_user_isolation`

## Schema 改进建议

- ...

## 建议新增的自定义 Check

- ...

## 已生成的回归测试

- `tests/test_regression_user_isolation.py`

## 多接口场景（运行场景时填写）

**场景名**：create_then_get_order

从确认草稿冻结去重后的已确认必测逻辑 ID 集合，令其数量为 N。待确认和不适用分别列出，不计入 N；确认范围有变更时另记基线。无论生成或执行时遗漏多少项，分母都用同一个 N。每列覆盖率 = 满足该列条件的逻辑 ID 数 ÷ N × 100%；N 为 0 时写 N/A。

在 `evidence/scenario-coverage.json` 中用非负整数 `required_total` 记录固定分母，生成后和执行后更新四个计数时沿用同一分母。明确记录 `required_total: 0` 时，HTML 显示 N/A。旧记录缺少分母时，HTML 仅显示实际计数，并标为「分母未知」。

```json
{
  "required_total": 8,
  "planned": 8,
  "generated": 7,
  "executed": 4,
  "passed": 3
}
```

这段示例只列覆盖计数。完整记录另列各阶段缺口、待确认和不适用项。

- **计划**要求该项的每个必要见证都有可执行用例和绑定断言。
- **已生成**要求每个必要见证都能定位到生成的 pytest 用例与具体断言。
- **已执行**要求每个必要见证的断言都实际求值，断言失败也算已执行。跳过、未选、漏生成或因前置失败未到达的断言均不计。若只到达部分见证，记录已到达及其结果，并列出余下缺口，该逻辑项暂不计入已执行。
- **已通过**要求每个必要见证的断言都实际通过。任一必要断言失败，保留失败证据，即使其他见证通过或未到达也一样。

生成后先填四列，尚未运行时执行和通过数为 0（N 为 0 时百分比仍为 N/A）。运行后据实更新。每列列出缺口 ID，待确认项给出问题，不适用项给出理由。只要有待确认、遗漏、执行缺口或必要断言失败，就不能报总体达标。N 为 0 时也不报满覆盖。这是可观察的业务逻辑覆盖；pytest 条数不能用来计算服务端代码覆盖率。

以下为八项 [模拟契约切片](scenario-patterns.md#覆盖矩阵) 的虚构运行记录。草稿八项均有计划，生成时漏了末项断言。本次模拟假设还存在待确认的恢复规则。

| 指标 | 数量及百分比 | 缺口逻辑 ID |
|---|---|---|
| 计划 | 8/8（100%） | 无 |
| 已生成 | 7/8（87.5%） | lookup-after-delete |
| 已执行 | 4/8（50%） | lookup-found、lookup-same-id、reject-zero、lookup-after-delete |
| 已通过 | 3/8（37.5%） | create-id、lookup-found、lookup-same-id、reject-zero、lookup-after-delete |

| 逻辑 ID | Case ID | 断言结果 | 证据或原因 |
|---|---|---|---|
| create-normal | order-normal | 通过 | POST 返回 201 |
| create-id | order-normal | 失败 | 201 响应缺少 ID |
| lookup-found | order-normal | 未执行 | 因 ID 断言失败未发 GET |
| lookup-same-id | order-normal | 未执行 | 因 ID 断言失败未发 GET |
| accept-max | order-max-quantity | 通过 | 数量 10 的 POST 返回 201 |
| reject-zero | order-invalid-quantity | 跳过 | pytest 标记模拟拒绝夹具不可用 |
| delete-created | order-deleted-not-found | 通过 | DELETE 返回 204 |
| lookup-after-delete | order-deleted-not-found | 未执行 | 生成阶段漏掉删除后查询断言 |

- **待确认**：已删除订单是否允许恢复，需提供契约。**不适用**：此模拟切片无事务回滚契约。
- **总体判定**：未达标，存在待确认、生成及执行缺口。
- **用例结果及清理**：逐个 case ID 保留通过、失败、跳过或未执行及原因。只有该用例的业务断言和必要清理都通过，才可标记用例通过。清理失败单独记录，且应阻止报告总体达标；已有逻辑断言的执行证据及结果仍保留。此例中，正常建单用例失败且未取得清理所需 ID，数量上限用例通过且清理成功，非法数量用例跳过，删除用例已运行并完成主动删除，但因漏断言不可认定其业务验证通过。

**失败用例**：order-normal

| 步骤 | 结果 | 传参或提取 | 实际结果 |
|---|---|---|---|
| create_order | 失败 | 从响应的 `$.id` 提取 `order_id`，提取失败 | 201，响应缺少 id |
| get_order | 跳过 | 需要 `order_id` | 未发请求 |

- **失败根因**：建单响应缺少约定字段 `id`，查单无法构造路径。服务端为何漏字段待确认。
- **清理结果**：未取得资源标识，未执行删除。

## 下一步

1. ...
2. ...
```

## 给 Agent 的指令（可追加到现有 prompt）

```text
测试完成后，请严格按照 references/test-report.md 中的模板输出完整分析报告。
不要只返回原始日志。必须包含失败分析、schema 改进建议、自定义 check 建议和下一步行动。运行多接口场景时填写场景章节。
```
