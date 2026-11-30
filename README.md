# local-agent-schemathesis

这是一个供本地 Agent（如 Claude Code、Cursor 或 Continue）使用的 API 测试 skill。它把接口契约检查、业务流程验证和失败分析放进同一套工作流，帮助发现实现与 OpenAPI 或业务规则的偏差。

- **Schemathesis 契约测试**根据 OpenAPI 运行示例并生成边界用例和正负例，检查请求和响应是否符合规范。
- **Agent 多接口场景测试**根据技术设计和测试目标整理业务断言。场景 YAML 确认后生成独立的 pytest 测试，例如验证建单后能按返回的 ID 查到同一笔订单。
- **联合测试**用一份计划统一两类测试的范围、规模和覆盖目标。离线 HTML 报告汇总运行状态、覆盖缺口、失败明细及本轮证据。

## 快速开始

1. 准备 OpenAPI 和可写入测试数据的环境。验证多接口场景时，再提供可读取的技术设计和测试目标。
2. 在[操作指南](docs/usage.md#选择测试入口)选择单接口、场景、联合测试或只做规划。
3. 执行后打开被测项目下的 `test-reports/<run-id>/index.html`。

## 报告预览

![合成订单联合测试的 HTML 仪表盘，展示运行状态、非探针用例数和业务覆盖率](docs/images/html-dashboard.png)

截图使用合成订单数据。左侧按统一尺度比较各阶段的非探针主用例数，探针在首屏单列。右侧按同一固定分母展示业务逻辑的计划、生成、执行和通过覆盖率。

## 参考资料

- [Agent 技能工作流](SKILL.md)
- [用例预算与联合计划](references/case-volume.md)
- [自定义检查](references/hooks-examples.md)与 [GitHub Actions 示例](references/ci-examples.md)
