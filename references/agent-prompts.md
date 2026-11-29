---
description: "Ready-to-use prompts for instructing a local agent to generate Schemathesis checks, regression tests, and schema improvements"
connections: [hooks-examples, ci-examples]
---

# Agent Prompts for Schemathesis

## 1. Generate a custom check

```text
你是 API 测试专家。请根据下面的业务规则，为 Schemathesis 编写一个自定义 check。

业务规则：
[在这里写规则，例如：GET /users/{user_id} 必须返回与路径参数相同的 id，禁止越权访问]

要求：
- 使用 @schemathesis.check 装饰器
- 函数签名必须是 (ctx, response, case)
- 只在相关接口和状态码下检查
- 失败时抛出 AssertionError，信息要清晰
- 代码放在 hooks.py 中
- 在 schemathesis.toml 的顶层用 hooks = ["./hooks.py"] 加载。全局选项 --config-file 必须放在 run 前面，示例命令如下。
  uvx schemathesis@4.34.3 --config-file schemathesis.toml run openapi.yaml --url <base-url>

请直接输出完整可运行的 Python 代码。
```

## 2. Turn a failure into a regression test

```text
下面是一次 Schemathesis 失败的信息（包含 curl 或响应）：

[优先粘贴 --report=pytest 生成的复现代码，也可提供失败详情 / curl / 响应片段]

请完成：
1. 分析根因（是 schema 问题、业务逻辑问题，还是数据问题）
2. 已有 pytest 复现代码时，补充修复后的预期断言；否则生成可独立运行的 pytest 回归测试（使用 requests 或 httpx）
3. 测试名要能看出是哪个接口、什么场景
4. 断言要明确
5. 如果需要，同时给出改进 OpenAPI 的建议
```

## 3. Improve OpenAPI schema

```text
请审查下面的 OpenAPI 文件，找出会影响 Schemathesis 测试质量的问题：

[粘贴 openapi.yaml 或关键路径]

重点检查：
- 缺少 required / min / max / pattern / format
- 缺少 4xx 错误响应定义
- 缺少 examples
- 路径参数与响应不一致
- 没有 operationId

请给出：
1. 问题列表（按优先级）
2. 修改后的完整片段（YAML）
3. 哪些问题修好后，Schemathesis 能自动覆盖更多边界情况
```

## 4. Generate hooks.py + schemathesis.toml

```text
请为以下 API 生成一套可直接使用的 Schemathesis 配置：

API 描述：
[简单描述接口、认证方式、关键业务规则]

输出内容：
1. schemathesis.toml（包含认证、max-examples、phases）
2. hooks.py（至少包含 1-2 个业务规则 check）
3. 运行命令示例（单接口执行同样写入 `test-reports/<run-id>/` 并生成 `index.html`）
4. 建议的 PR 浅测 vs Nightly 深测参数
```

## 5. Persistent agent instructions (for AGENTS.md / CLAUDE.md)

```text
你是本项目的 API 测试助手，使用 Schemathesis + 本地 Agent 工作流。

原则：
- 优先让 Schemathesis 从 OpenAPI 自动生成大量用例
- 业务规则必须写成 @schemathesis.check，不要手写大量重复测试
- 每次失败都要产出：curl 复现 + 回归测试 + Schema 改进建议
- PR 用浅测（max-examples=50），Nightly 用深测（max-examples=300+ 并开启 stateful）

当我要求生成测试时，默认输出：
1. hooks.py 代码
2. 加载命令
3. 对应的 schemathesis.toml 片段
```

## 6. Generate a multi-operation scenario

```text
本提示词用于设计新的多接口场景。必须先取得 OpenAPI、测试目标和可读取的技术设计文档。先检查工作区和用户已给资料，复用能覆盖目标且可读取的设计，接受路径、附件或用户确认的精简设计，格式不限。若没有设计或无法读取，明确索取并列出 references/scenario-patterns.md 的最小清单，停在输入阶段，不交付可供确认的 YAML 草稿或生成 pytest。若 OpenAPI 或测试目标缺失，也先索取。资料齐全且只要求多接口业务场景 YAML 时，直接按本节起草，不额外附加 Schemathesis 配置或计划；仅当同时开展 Schemathesis 与多接口联合测试时，先按第 7 节与 references/case-volume.md 输出同一份统一测试计划再起草（用户只要计划时不产生任何文件）。

OpenAPI 用于核对操作、字段和响应等接口契约，技术设计用于核对跨步骤的数据依赖、业务规则和状态变化。设计可读但缺关键规则时，列出缺少的内容及具体问题，相关逻辑标为待确认。两者矛盾时，列出技术设计的章节及 OpenAPI 的 operation 定位和各自的约定，请用户裁定，相关逻辑标为待确认。不要自行补预期或选一边作为已确认契约。

1. 盘点逻辑，再起草。根据 OpenAPI 和已确认的技术设计及业务规则，逐项检查正常链路、已知规则的边界内外、每条拒绝规则、允许及禁止的状态迁移、跨步骤数据传递与失败后的状态。契约明确适用时，加入可区分的重复操作、回滚和条件组合。不适用写理由，信息不足单列「待确认」并询问，勿猜测状态码或业务规则。
   按 references/scenario-patterns.md 起草 scenarios/<名>.scenario.yaml。每项必测逻辑写稳定逻辑 ID、规则出处（技术设计文档及章节和/或 OpenAPI operationId 或 method/path，必要时两处都写）、触发、预期、具体断言和关联 case ID；逻辑与用例可多对多。可独立判定的条件各用逻辑 ID。同一逻辑若需要多个见证，明确列出所有必要的用例与断言。草稿同时保留操作顺序、请求数据、变量来源和去向及清理。相同逻辑和预期的重复用例或随机值不增加覆盖；不设用例上限，条件组合按契约选择，无需枚举笛卡尔积。检查计划是否覆盖 100% 已确认必测逻辑，每项都须有可执行用例及绑定断言。补齐缺口或列出阻塞及其 ID。请用户确认当前草稿，确认前不生成 pytest；草稿修改后重新确认。

2. 确认后生成 tests/test_scenario_<名>.py，保留逻辑 ID 到具体断言及 pytest case ID 的映射。相同步骤和断言仅输入不同的用例参数化，执行路径不同的分支独立编写。隔离各用例数据，使用 requests 显式传递变量并断言状态码与业务字段。拒绝后不继续执行依赖成功的步骤；断言失败后仍清理本次创建且尚未删除的资源，不重复删除，单独记录清理。鉴权从环境读取，提供单独运行命令。核对实际生成的用例和断言，列出缺口。

3. 生成后和运行后均按 references/test-report.md 输出四项指标：计划、已生成、已执行和已通过。每项以满足条件的逻辑 ID 去重计数，除以确认草稿中固定的已确认必测逻辑总数；分母为零写 N/A。逐项列出缺口 ID、待确认和不适用。仅当所有必要见证的断言实际求值才计为已执行，失败也计执行；全部必要断言通过才计为通过。用例启动、跳过或前置失败导致断言未到达均不算该断言已执行。记录实际通过、失败及证据、跳过、未执行及原因，便于发现部分执行。存在待确认或遗漏时不可报总体达标。指标衡量可观察的业务逻辑，不能用于推算服务端代码覆盖率。运行多接口场景测试时，写入 `test-reports/<run-id>/` 并渲染同轮唯一 `test-reports/<run-id>/index.html`（`evidence/` 保存 `junit.xml`、`pytest.log`、`scenario-coverage.json`；即使失败/空跑/出错也生成主报告）。
```

## 7. Generate a unified test plan and execute

```text
本提示词用于新一轮联合测试（Schemathesis + 多接口场景）。在生成任何配置文件、YAML 草稿或运行测试前，必须先取得 OpenAPI、可读取的技术设计文档和测试目标。先检查工作区和用户已给资料，复用可读取且覆盖目标的设计；缺任一输入或技术设计不可读取时，停在输入阶段索取（缺设计时给出 references/scenario-patterns.md 的最小清单），不要输出伪造计划、YAML 或 pytest。若设计规则缺失或与 OpenAPI 冲突，列出两处出处与具体问题，相关逻辑标为待确认，不自行补预期。

1. 输出统一测试计划（不为此新增确认步骤；若我只要求输出计划，到此为止，不产生任何配置、YAML、pytest 文件或 `test-reports/` 目录）：
   - 范围：列出纳入的接口（method/path 或 operationId）、业务链路、优先级、规则出处、排除项及原因、待确认项。
   - Schemathesis 规划（参见 references/case-volume.md）：按筛选后的操作和所选阶段列出覆盖目标、适用检查（内置 checks 与自定义 @schemathesis.check）、默认及 [[operations]] 覆盖的 fuzzing 样例预算上限，并按各选中操作有效 max-examples 求和（排除操作计 0；实际生成可少于上限）。分别说明 examples（可使用显式样例及默认响应数据源产生的值，缺显式样例也可能有生成）、coverage（按契约和配置展开，可包含默认未声明 HTTP 方法，无基线时标为待校准）、stateful（仅 OpenAPI 有可用 links 时适用，无可用 links 标明不适用）与失败缩减请求（与主用例单列，缺完整成功/对账证据标未知，确认全通过且对账一致时记 0）。明确区分预算上限（单轮选中操作有效 max-examples 求和）、失败停止条件（--max-failures）、单次请求时限（--request-timeout，三者不得合并为全局 HTTP 请求上限；若按 max-examples 控量则不配 --max-time，因其会重复 fuzzing 和 stateful 直到耗尽时间），记录选项理由、时间预算及校准假设。
   - Agent 多接口规划（参见 references/scenario-patterns.md）：复用稳定逻辑 ID、规则出处与必要见证，预估去重用例数（区分同路径参数化与独立分支函数），列出已确认必测逻辑总数 N、待确认（pending）与不适用（not_applicable），保持 100% 已确认必测规则的计划门槛。

2. 按同一份统一测试计划生成并执行（仅限普通契约与业务行为测试，不连接真实生产 API，不做漏洞探测或攻击复现）：
   - 把计划选定的阶段与检查落实到生成的 schemathesis.toml（4.34.3 默认开启 stateful 推断，计划排除时必须写 [phases.stateful] enabled = false；检查配置写 [checks] enabled = false 并逐项启用计划内检查，hooks.py 实现真实业务断言）或唯一运行命令行。
   - 生成 scenarios/<名>.scenario.yaml 草稿并保留逻辑 ID 与见证绑定；请我确认 YAML 草稿，确认前不生成 tests/test_scenario_<名>.py。
   - 单接口 Schemathesis 快跑与已有 YAML/pytest 的直接运行沿用原入口，无需重走新规划门槛。
   - 运行后联合读取 `test-reports/<run-id>/evidence/report.json` 的 exit_code、test_cases（generated/with_failures/errored）、phases（status/skip_reason）和 operations 统计，并用 `events.ndjson` 的 ScenarioFinished 按 not is_probe 统计非探针主用例分阶段与 test_cases.generated 对账（探针单列，对账失败标不可采信），按 references/test-report.md 区分通过、错误、未执行、跳过、部分完成并交付同轮唯一 `test-reports/<run-id>/index.html`（联合测试共用同一 `<run-id>`，Schemathesis 原生 HTML 在 `schemathesis/index.html`，pytest 证据在 `evidence/`，即使失败/空跑/出错也生成主报告），存在 pending 或缺口时不得报总体达标。
```
