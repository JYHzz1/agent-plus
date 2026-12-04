# 支付故障排查：调研与实现决策

调研日期：2026-12-04。先调研、再实施；下列为现有架构参考，不声称复刻商业产品。

## 已核对的现有方案

| 一手来源 | 可复用的原则 | 本项目决策 |
|---|---|---|
| [Datadog Bits AI SRE](https://www.datadoghq.com/blog/building-bits-ai-sre/) | 按假设调查、基于历史遥测评测 | 规范化证据包、结构化诊断、独立留出案例 |
| [incident.io Investigations](https://incident.io/blog/building-investigations-what-it-takes-to-build-an-ai-sre) | 遥测、发布、代码、历史事件组成证据；原型成功不代表可靠 | 来源 ID、竞争假设、证据不足时保留不确定性 |
| [PagerDuty SRE Agent](https://www.pagerduty.com/blog/ai/how-to-use-an-sre-agent-to-reduce-downtime/) | review 模式中人批准动作 | 批准精确工单载荷及摘要，限时授权 |
| [LangGraph](https://docs.langchain.com/oss/python/langgraph/interrupts) | 中断节点会重入；副作用需可重放 | 继续使用 StateGraph/SQLite checkpoint，工单操作另设账本 |
| [Temporal Activities](https://docs.temporal.io/activities) | 恢复机制与外部业务幂等分离 | 创建前查账，结果未知先查询接收端 |
| [Stripe 幂等请求](https://docs.stripe.com/api/idempotent_requests) | 稳定键、相同键不得更换参数 | 工单服务唯一键 + 参数哈希冲突检查 |

## 实施范围

新增 incident 预置。读取内置教学案例或上传的 `incident.json`（规范化的监控、日志、变更、渠道健康、runbook 证据），以 LangGraph 执行 collect → diagnose → validate → review → create_ticket → verify。demo 是明确标注的规则基线；model 是真实 LLM 结构化分析路径。模型不能直接创建工单或操作生产环境。

控制面 SQLite 保存审批、预算、操作账本与运行快照；**另一份 SQLite** 模拟工单接收端，使“远端已提交、本地未记账”窗口真实存在。它不是 Jira、PagerDuty 或真实生产系统。接收端接口与故障注入测试为后续企业适配保留契约。

每个任务固定证据包、Skill 文本、模型名与执行依赖指纹。恢复时拒绝运行代码/依赖发生变化的旧任务；不静默迁移 checkpoint。凭证不写入快照。证据包不是可信指令，只能作为分析数据。

## 验收

- 事实、证据引用、诊断支持、影响范围、待验证事项均需结构化；调查完成不等于根因已确认。
- 审批绑定动作摘要、local-operator（本地操作者标签，不是认证身份）和有效期；拒绝/过期/载荷变化禁止新写入。
- 已授权操作结果未知时可只读对账，即使授权随后过期；新写入需有效授权。
- 图节点与模型请求消耗持久化累计预算，恢复不重置。模型调用前保守预留 token，异常调用不退还预留。该额度是调用控制，不是供应商结算保证。
- 强制退出子进程，覆盖创建前、接收端提交后、账本提交后三个窗口；恢复只有一张工单。
- 规则基线与模型评测分别标记；演示通过不能证明 LLM 质量。

## 保留边界

单用户、单进程应用（启动锁阻止同数据目录的第二实例），不是分布式调度器。没有企业 IAM、生产监控凭证、真实 Jira 适配、自动回滚、完整 OpenTelemetry 或价格计费。真实模型及容器需有对应服务才可验证，不以替身测试替代。此阶段先做可靠的单机业务闭环，再扩展租约调度和企业连接。
