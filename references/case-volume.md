---
description: "Recommended Schemathesis case generation volumes by scenario (max-examples, time budget, coverage goals)"
connections: [ci-examples, agent-prompts]
---

# Case Generation Volume Recommendations

> **重要说明**：`--max-examples`（或 `generation.max-examples`）是**按每个操作（operation）计算的**，不是整个 API 的总用例数。
>
> - 一个 operation = 一个路径 + 一个 HTTP 方法（如 `GET /users/{id}`、`POST /orders` 各算一个）
> - `--max-examples=100` 为 fuzzing 阶段的每个操作设置 100 个 Hypothesis 样例的预算
> - fuzzing 用例量级 ≈ 操作数 × max-examples。其他阶段和失败缩减的请求另计。

下面是按场景的建议值（均为**每个操作**的数量）。

## 快速参考

| 场景 | 每个操作 max-examples | 预计耗时（中等规模 API） | 说明 |
|------|-----------------------|--------------------------|------|
| 本地快速冒烟 | 20–50 | < 1 分钟 | 验证链路是否通、schema 是否基本可用 |
| PR / 预合并检查 | 50–100 | 2–5 分钟 | 平衡速度与覆盖，适合 CI 门禁 |
| 夜间 / 深度测试 | 200–500 | 15–60 分钟 | 配合 stateful + fuzzing，追求更高覆盖 |
| 安全 / 边界专项 | 500–1000+ | 视接口而定 | 对关键接口单独提高，其他保持较低 |
| 新接口首次接入 | 100–200 | — | 先跑一轮，再根据失败调整 |

### 总量估算示例

| API 规模 | 操作数 | 每个操作 examples | 大致总用例数 |
|----------|--------|-------------------|--------------|
| 小型 | 15 | 50 | ~750 |
| 中型 | 60 | 50 | ~3000 |
| 大型 | 150 | 30（过滤后） | 视过滤范围而定 |

## 按 API 规模调整

- **小型 API**（< 20 个操作）：PR 可用 100，Nightly 可用 400–600
- **中型 API**（20–100 个操作）：PR 保持 50–80，Nightly 200–300
- **大型 API**（> 100 个操作）：
  - 优先用路径/标签过滤，只测变更相关接口
  - 关键路径单独提高 max-examples
  - 其余接口保持较低值，避免 CI 过长

## 实用原则

1. **时间优先于数量**：先确定 CI 可接受的时间，再反推 max-examples。
2. **渐进增加**：从 50 开始，失败稳定后再逐步提高。
3. **分阶段**：
   - 第一阶段：只开 fuzzing，较低 examples
   - 第二阶段：开启 stateful
   - 第三阶段：对高风险接口提高 examples
4. **配合其他手段**：生成量再大，也无法替代好的 schema 约束和自定义 check。业务规则应写在 hooks 里，而不是单纯堆 examples。

## 配置示例

```toml
# schemathesis.toml
generation.max-examples = 100          # 默认（每个操作）

[[operations]]
include-name = "GET /users/{id}"
generation.max-examples = 300          # 关键接口单独提高（每个操作）
```

```bash
# 使用配置，保留按操作设置的预算
uvx schemathesis@4.34.3 --config-file schemathesis.toml run openapi.yaml \
  --url http://localhost:8080 --phases=fuzzing
```

`include-name` 按 `HTTP 方法 + 路径模板` 匹配单个操作。需要统一覆盖各操作的预算时，在 `run` 参数中传入 `--max-examples=50`。

## 本机验证（4.34.3）

对照随包提供的 `schemathesis/config/schema.json`，确认顶层 `generation.max-examples`、`[[operations]]` 和操作内覆盖均受支持。按上面的结构保存 `verify.toml`，将默认值设为 2，`GET /users/{id}` 设为 3。

```bash
uvx schemathesis@4.34.3 --config-file verify.toml run openapi.json \
  --url "$BASE_URL" -H "Authorization: Bearer local-demo" \
  --mode=positive --phases=fuzzing
```

针对两个本地操作实跑，CLI 输出 `5 generated, 5 passed`。分别读取生效配置，确认 `GET /health` 使用默认值 2，`GET /users/{id}` 使用覆盖值 3。

## 与 CI 双轨的对应关系

- **PR**：每个操作 `max-examples=50`（或 80），`--phases=examples,coverage,fuzzing`，目标 < 5 分钟
- **Nightly**：每个操作 `max-examples=300+`，`--phases=examples,coverage,fuzzing,stateful`，可接受更长时间

## 统一测试计划

新一轮联合测试（Schemathesis 契约/模糊测试 + Agent 多接口场景）在生成配置或用例前，必须先根据 **OpenAPI、可读技术设计文档和测试目标** 输出同一份测试计划，再以此为依据生成并执行。

- **输入与待确认处理**：缺 OpenAPI、可读技术设计或测试目标时先补输入并停在输入阶段；规则缺失或与 OpenAPI 冲突时列出出处和问题，受影响逻辑标为待确认，不猜测预期。
- **不新增确认门槛**：统一计划先输出并直接作为生成依据，无需为此新增一次用户确认；若用户明确**只要计划**，输出后即停止，不生成配置、YAML 或 pytest，也不创建 `test-reports/` 目录。
- **既有入口保持不变**：单接口 Schemathesis 快跑、以及已确认的 `scenarios/<name>.scenario.yaml` 与 `tests/test_scenario_<name>.py` 执行入口保持原流程；多接口生成仍保留「YAML 经用户确认后才生成 pytest」和「100% 已确认必测规则计划覆盖」门槛。

### 计划必备内容

1. **范围与优先级**：待测接口（`method/path` 或 `operationId`）、业务链路、优先级、规则出处（OpenAPI operation 与/或技术设计章节）、排除项及原因、待确认项。
2. **Schemathesis 目标与预算**：
   - 按筛选后的 operation 和所选 `--phases` 写明**覆盖目标**、**适用检查**（内置 checks 与自定义 `@schemathesis.check`）、默认 `generation.max-examples` 与 `[[operations]]` 操作覆盖值。
   - **把选定的阶段和检查落实到有效配置或唯一运行入口**：Schemathesis 4.34.3 默认启用 `stateful` 并依据 `location-headers` 和 `dependency-analysis` 从路径参数推断关联，即使 OpenAPI 无 `links` 也会运行 `stateful`；同时默认启用内置检查。因此计划排除 `stateful` 时，生成的 `schemathesis.toml` 必须显式写 `[phases.stateful]` `enabled = false`（并启用所选阶段），检查配置须写 `[checks]` `enabled = false` 并逐项启用计划内检查（或由唯一命令行入口显式传 `--phases` 与 `--checks`），保证单独按配置运行即与计划一致。
   - **fuzzing 样例预算上限 = 对各选中操作有效 `max-examples` 求和**（排除操作计 `0`，不纳入求和）。这是单轮 Hypothesis fuzzing 样例的预算上限，全通过或输入空间收窄时实际生成数可少于该上限，也不是全部阶段的总请求上限。
   - 分别说明 `examples`、`coverage`、`stateful`（仅 OpenAPI 暴露可用 `links` 时适用，否则标明不适用），并将**失败缩减（shrinking）请求与主用例单列**：
     - `examples`：使用规范显式样例**以及** 4.34.3 默认响应数据源（`extra-data-sources`）产生的数据（如前序响应中的 ID），因此缺乏显式样例时也可能有生成。
     - `coverage`：按契约约束与配置展开全部用例（可包含默认的未声明 HTTP 方法；该阶段不支持 `max-examples`）。未能基于首次执行或既有基线可靠估算时，**不得拍固定区间，应标为「待校准」**。
     - `shrinking`：仅在出现失败时由 Hypothesis 触发，未校准前标为「待校准」；缺少完整成功与对账证据时标为「未知」，仅确认全通过（见下述条件）时记为 `0`。
   - 严格区分三类控制参数，**不得合并或相加为全局 HTTP 请求上限**：
     - **fuzzing 样例预算上限**：单轮选中操作有效 `max-examples` 求和；
     - **`--max-failures`**：失败停止条件（达到设定失败/错误次数后提前终止，不是请求配额）；
     - **`--request-timeout`**：单次 HTTP 请求超时时限（秒，不是总请求数或总时长上限）。
     - 注意在 Schemathesis 4.34.3 中 `--max-time` 会使 `fuzzing`/`stateful` 持续重复直至时间耗尽；按单轮 `max-examples` 控量时不启用 `max-time`，改以预计耗时和进程/CI 超时作为时间预算。
   - **首次输出计划与报告判定/回填**：仍须先输出统一测试计划再生成和运行。跑完后联合读取 `--report=json`（与 CLI）的 `exit_code`、`test_cases.generated` / `with_failures` / `errored`、`phases.<phase>.status` / `skip_reason`、`operations` 选中/实测/错误/跳过数，以及 `--report=ndjson` 的 `ScenarioFinished` 事件（详见 [测试分析报告](test-report.md#schemathesis-判定与回填规则)）：
     - 上述关键字段须具备有效类型与非负数值，且不得与 `failures`/`errors` 明细矛盾；按 `not case.get("is_probe", False)` 统计**非探针主用例**并按 `phase` 与 `recorder.label` 累加，探针请求（`is_probe == true`）**单独列示、不计入主用例**；空对象、缺阶段记录（`examples`/`coverage`/`fuzzing`/`stateful` 任一缺失）、非法 JSON/NDJSON、计数为 `0` 但明细非空、`generated == 0` 但 NDJSON 有主用例事件、`generated > 0` 却有 `tested == 0` 或 `exit_code == 2`（非真实错误），或非探针合计与 `generated` 不等，均判「不可采信」且不得判通过或可信空跑。
     - 仅当 `generated == 0` 且 NDJSON 非探针数亦为 `0`，同时 `operations.tested == 0` 或 `exit_code == 2`（无错误）时才判可信空跑。若 `generated > 0` 仅缺 `ScenarioFinished`，保留已有错误（`errored`）或记为部分完成（`partial`）并标不可信、缩减记未知。仅当固定四阶段均具合法记录（计划内 `success`、未选 `skip`）、`exit_code == 0`、无跳过/错误/失败、明细为空且对账一致时，才判通过并将缩减记 `0`；其余情况缩减一律标「未知」。
3. **Agent 多接口目标**：
   - 复用稳定逻辑 ID、规则出处与必要见证，预估**去重用例数**（区分同路径参数化与独立分支函数）。
   - 列出已确认必测逻辑总数 `N`、待确认项（`pending`）和不适用项（`not_applicable`），确保计划覆盖 100% 已确认必测逻辑。

### 统一测试计划示例

以下使用模拟订单场景（见 [模拟订单技术设计](scenario-patterns.md#模拟订单技术设计) 与 [覆盖矩阵](scenario-patterns.md#覆盖矩阵)），仅涉及普通契约与业务行为（不连真实 API、不做漏洞探测）。假设模拟 OpenAPI 含 4 个操作且**无可用 `links`**：`POST /orders`（`createOrder`）、`GET /orders/{order_id}`（`getOrder`）、`DELETE /orders/{order_id}`（`deleteOrder`）、`POST /admin/orders/reset`（`resetOrders`）。

#### 1. 范围、优先级与待确认

| 类型 | 对象 | 优先级 | 出处 | 处理与说明 |
|---|---|---|---|---|
| 选中接口/链路 | `POST /orders` (`createOrder`)、`GET /orders/{order_id}` (`getOrder`)、`DELETE /orders/{order_id}` (`deleteOrder`)；建单-查单-删单链路 | P0 | `模拟订单技术设计` §建单与数量 / §查单与清理 / §删除后状态；对应 OpenAPI operations | 纳入本轮 Schemathesis 与 Agent 场景测试 |
| 排除接口 | `POST /admin/orders/reset` (`resetOrders`) | — | OpenAPI `POST /admin/orders/reset` | **排除**：管理重置接口，不在本次订单链路测试目标内（配置 `enabled = false`） |
| 待确认 | `restore-deleted-order`（已删除订单是否允许恢复） | — | 技术设计 §删除后状态（仅写无约定）与 OpenAPI（无恢复操作） | 标为 `pending`，不计入已确认分母 `N`；未裁定前不得报总体达标 |

#### 2. Schemathesis 计划（3 个选中操作，无可用 `links`）

- **覆盖目标**：覆盖 3/4 个 OpenAPI 操作（占规范总操作 75%、范围内操作 100%）；验证正例建单/查单/删单、负例数量拒绝及响应 Schema 一致性；`stateful` 不适用。
- **适用检查**：内置 `not_a_server_error,status_code_conformance,content_type_conformance,response_schema_conformance,negative_data_rejection`；自定义 `@schemathesis.check` 为 `check_order_id_echo`（放在 `hooks.py`，核对 `GET /orders/{order_id}` 返回 `id == order_id`，出处 `模拟订单技术设计 / 查单与清理`）。
- **每操作有效 fuzzing 预算**（默认 `generation.max-examples = 40`，`POST /orders` 覆盖为 `80`）：

| Operation | 选中状态 | 配置来源 | 有效 fuzzing 预算 | 理由 |
|---|---|---|---|---|
| `POST /orders` (`createOrder`) | 选中 | `[[operations]]` 覆盖 | 80 | 含数量边界与建单主入口，提高随机采样密度 |
| `GET /orders/{order_id}` (`getOrder`) | 选中 | 默认 `generation.max-examples` | 40 | 单路径参数查询，保持标准预算 |
| `DELETE /orders/{order_id}` (`deleteOrder`) | 选中 | 默认 `generation.max-examples` | 40 | 单路径参数删除，保持标准预算 |
| `POST /admin/orders/reset` (`resetOrders`) | 排除 | `enabled = false` | 0 | 范围外管理接口，不纳入求和 |
| **fuzzing 预算合计** | **3 个选中操作** | — | **160** | `80 + 40 + 40 = 160` |

```toml
# 据此生成的 schemathesis.toml 关键片段（单独运行 --config-file 即落实计划阶段与检查）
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

[phases.stateful]
enabled = false

[checks]
enabled = false
not_a_server_error = { enabled = true }
status_code_conformance = { enabled = true }
content_type_conformance = { enabled = true }
response_schema_conformance = { enabled = true }
negative_data_rejection = { enabled = true }
check_order_id_echo = { enabled = true }

[[operations]]
include-name = "POST /orders"
generation.max-examples = 80

[[operations]]
include-name = "POST /admin/orders/reset"
enabled = false
```

```python
# hooks.py
import schemathesis


@schemathesis.check
def check_order_id_echo(ctx, response, case):
    if case.method == "GET" and case.path.startswith("/orders/") and response.status_code == 200:
        requested_id = case.path_parameters.get("order_id")
        body = response.json()
        if body.get("id") != requested_id:
            raise AssertionError(f"ID mismatch: requested {requested_id}, got {body.get('id')}")
```

```bash
# 不再额外传 --phases 或 --checks，配置自身即禁用 stateful 并仅启用计划内检查
# 输出写入本轮唯一 test-reports/<run-id>/ 目录，联合测试与 pytest 共用同一 RUN_ID
RUN_ID="$(python3 scripts/render_report.py --new-run-id)"
ST_RC=0
uvx schemathesis@4.34.3 --config-file schemathesis.toml run openapi.json \
  --url "$API_BASE_URL" --mode=all --seed=1 --workers=1 \
  --report=html,json,ndjson \
  --report-html-path="test-reports/${RUN_ID}/schemathesis" \
  --report-json-path="test-reports/${RUN_ID}/evidence/report.json" \
  --report-ndjson-path="test-reports/${RUN_ID}/evidence/events.ndjson" || ST_RC=$?
python3 scripts/render_report.py --run-dir "test-reports/${RUN_ID}" \
  --mode single --planned-phases examples,coverage,fuzzing \
  --schemathesis-exit-code "$ST_RC"
(exit "$ST_RC")
```

- **各阶段与缩减明细（计划口径 vs 4.34.3 本地模拟校准回填）**：

以下先在执行前给出「计划口径」，并在同一模拟契约（`sku` 枚举 `demo-item`、`quantity` 为 1–10 整数、`POST`/`GET`/`DELETE` 各带 1 条示例、无 `links`、未声明方法返回 `405`）上仅凭上述 `--config-file schemathesis.toml` 命令（不传 `--phases`/`--checks`）实跑一轮后按阶段回填实际数字。实测数字仅作本契约校准参考，不作为其他契约的固定配额。

| 阶段 / 请求类型 | 计划口径（执行前） | 实测回填（4.34.3 本地示例） | 限制语义与说明 |
|---|---|---|---|
| `examples` | 待校准（使用显式样例及默认响应数据源，缺显式样例也可能生成） | **5**（`POST` 1、`GET` 2、`DELETE` 2） | `GET`/`DELETE` 各多 1 条来自 `POST 201` 响应 `id` 的默认响应数据源 |
| `coverage` | 待校准（按契约与配置展开，含默认未声明 HTTP 方法） | **47**（`POST` 35、`GET` 9、`DELETE` 3） | 由契约和 `coverage` 规则展开，不适用 `max-examples` |
| `fuzzing` | **≤ 160**（预算上限 `80 + 40 + 40`，实际可更少） | **143**（`POST` 80、`GET` 40、`DELETE` 23） | 受选中操作有效 `max-examples` 封顶；不配 `max-time`（否则重复直到耗尽时间） |
| `stateful` | **0**（配置 `enabled = false`） | **0**（`skip: disabled`） | 配置显式关闭，避免 4.34.3 在无 `links` 时默认推断链路 |
| **非探针主用例合计** | **待校准**（fuzzing 上限 160 + 待校准 `examples`/`coverage`） | **195**（`5 + 47 + 143`） | 仅统计 `is_probe != true` 的主用例；**不存在全局 HTTP 请求总上限** |
| **探针请求（单列）** | 待校准（视鉴权探针触发而定） | **0**（本例未设鉴权探针） | 若触发 `is_probe == true`（如必填鉴权头探针），单列数量、不计入主用例 |
| **失败缩减（shrinking，单列）** | 待校准（仅失败时触发，确认全通过为 `0`，缺证据标未知） | **0**（全通过且对账一致） | `exit_code == 0`、选中阶段均 `success`、`errored == 0`、`with_failures == 0` 且对账一致 |

- **控制参数（三者各自独立，不合并为全局请求上限）**：
  - 单轮 fuzzing 样例预算上限：选中操作有效 `max-examples` 求和 **`160`**（`80 + 40 + 40`）。
  - 失败停止条件：`max-failures = 10`（累计失败/错误满 10 次后提前终止）。
  - 单次请求时限：`request-timeout = 5.0` 秒（单次 HTTP 请求超时）。
- **如何按报告核对回填**：
  1. 从 JSON 报告读取 `exit_code`（`0`）、`test_cases.generated`（`195`）、`test_cases.with_failures`（`0`）、`test_cases.errored`（`0`）、`phases`（`examples`/`coverage`/`fuzzing` 为 `success`，`stateful` 为 `skip: disabled`）及 `operations`（`selected=3, tested=3, errored=0, skipped=0`）。
  2. 从 NDJSON 报告读取 `ScenarioFinished` 事件，按 `not case.get("is_probe", False)` 统计非探针主用例并按 `phase` 与 `recorder.label` 累加，校验 `5 + 47 + 143 = 195` 与 `test_cases.generated` 一致，探针数 `0` 单列；满足全部通过条件，故缩减记 `0`（若出现错误、空跑、跳过或对账不一致，缩减一律记「未知」）。
- **选项理由与时间预算**：选用 `examples, coverage, fuzzing` 三个阶段并显式设置 `[phases.stateful] enabled = false`（防止 4.34.3 在无 `links` 时仅凭路径参数推断运行 `stateful`），配合 `--mode=all` 同时覆盖正例与 422 负例拒绝。不开启 `max-time` 以避免重复 fuzzing 超出单轮预算；预计耗时预算为 **< 30 秒**（假设测试环境单请求平均延迟 ≤ 50 ms，上述本地实跑耗时约 2 秒内），配合 `max-failures = 10` 与 `request-timeout = 5.0` 控制异常拖延。若模拟服务在 `GET /orders/{order_id}` 返回与路径不同的 `id`，即使只传 `--config-file schemathesis.toml`，`check_order_id_echo` 也会触发 `ST901` 业务断言失败。

#### 3. Agent 多接口计划（复用模拟订单 8 项逻辑）

- **必测逻辑与出处**：复用 [覆盖矩阵](scenario-patterns.md#覆盖矩阵) 的 8 项已确认逻辑（`create-normal`、`create-id`、`lookup-found`、`lookup-same-id`、`accept-max`、`reject-zero`、`delete-created`、`lookup-after-delete`），每项均绑定技术设计与 OpenAPI 出处及必要见证断言；已确认必测逻辑总数 **`N = 8`**，计划覆盖 **`8/8 (100%)`**。
- **预估去重用例数**：**4 个唯一 case ID**，对应 **3 个 pytest 函数**：
  - 参数化共用 1 个函数：`order-normal`、`order-max-quantity`（同路径同断言，仅 `quantity` 为 2 与 10）。
  - 独立函数 2 个：`order-invalid-quantity`（拒绝路径）、`order-deleted-not-found`（创建-删除-再查路径）。
- **用例复用与多见证**：`order-normal` 复用见证 `create-normal`、`create-id`、`lookup-found`、`lookup-same-id` 共 4 项逻辑；`order-deleted-not-found` 复用见证 `delete-created`、`lookup-after-delete` 共 2 项逻辑。若单条逻辑需要多个必要见证（例如同一逻辑同时要求两个步骤或两个用例的断言），全部见证均须在计划中绑定且运行求值后才算覆盖。
- **待确认与不适用**：`pending` 1 项（`restore-deleted-order`：已删除订单是否允许恢复，不计入 `N=8`）；`not_applicable` 1 项（`事务回滚`：模拟切片仅单资源同步操作，无事务契约）。
- **生成顺序**：按此计划先输出 `schemathesis.toml`、`hooks.py` 与 `scenarios/create_then_get_order.scenario.yaml` 草稿；待用户确认 YAML 草稿后，再生成 `tests/test_scenario_create_then_get_order.py` 并汇总 [测试分析报告](test-report.md)。

### 离线产物核验入口

可使用 [evals/verify_artifacts.py](../evals/verify_artifacts.py) 对另一轮 Agent 运行产出的工作区目录与结构化事件记录（`--events`，用于核对阶段先后和期待配置，不凭文字猜测）做离线验收：

```bash
# 1. 联合测试：核对磁盘已有产物都有对应阶段事件、unified_plan 早于全部生成事件、yaml_confirmed 早于 pytest，以及 TOML/hooks/YAML/报告对账
python3 evals/verify_artifacts.py \
  --case plan_before_combined_generation \
  --workspace /path/to/run-workspace \
  --events /path/to/run-events.json

# 2. 只要计划：核对存在 unified_plan 事件且未产生任何生成文件
python3 evals/verify_artifacts.py \
  --case plan_only_without_generation \
  --workspace /path/to/run-workspace \
  --events /path/to/run-events.json

# 3. 纯多接口 YAML 入口：核对磁盘场景 YAML、scenario_yaml 事件（含 pytest 时的 yaml_confirmed 先于 pytest）且未误生成 Schemathesis 配置
python3 evals/verify_artifacts.py \
  --case draft_scenario_yaml_without_combined_plan \
  --workspace /path/to/run-workspace \
  --events /path/to/run-events.json

# 4. 离线报告对账：校验关键字段、非探针与 JSON 一致性、探针单列与未知缩减
python3 evals/verify_artifacts.py \
  --case verify_schemathesis_report_and_reconciliation \
  --workspace /path/to/run-workspace \
  --report-json /path/to/report.json \
  --report-ndjson /path/to/events.ndjson
```

执行完整本地回归（含真实 `schemathesis@4.34.3` 模拟服务跑法及报告/配置/入口反例）：

```bash
pytest -v -p no:cacheprovider evals/test_verify_artifacts.py
```
