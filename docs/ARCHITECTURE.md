# 架构与执行语义

## 组件

```mermaid
flowchart TD
  UI[中文工作台] --> API[FastAPI / SSE]
  API --> DB[(业务 SQLite WAL)]
  API --> Worker[单进程异步任务调度 / 并发上限 3]
  Worker --> Adapter[执行适配器]
  Adapter --> Demo[确定性演示 StateGraph]
  Adapter --> DA[Deep Agents Harness]
  Demo --> CP[(LangGraph SQLite Checkpoints)]
  DA --> CP
  DA --> Tools[文件工具 / MCP / Skills / Subagent]
  Tools --> WS[每任务独立工作区]
  Tools --> OS[可选 OpenSandbox]
  API --> Eval[固定任务评测]
  Eval --> Worker
  Eval --> Gate[最新评测通过后发布]
```

这里的 SQLite 用于本地开发，不声称多节点可靠调度。工作台与 API 是单用户本地控制面。

## 状态模型

- Version：不可变配置；Run 引用具体 version_id，后续创建版本不影响历史任务。
- Run：一次任务，同时对应 LangGraph thread_id；没有单独实现可容纳多个 Run 的长期聊天 Session。
- Event：业务可观察事件，单调递增 ID 支持 SSE Last-Event-ID；不暴露模型隐藏思考。
- Checkpoint：框架保存的执行状态；业务状态与图 checkpoint 不是同一个事务。
- Artifact：每任务工作区文件，输入、Skills 与 Memory 不列作交付产物。
- Evaluation：固定版本、固定任务和实际 Run 的检查结果，包含 demo/model 范围。

状态：queued → running → awaiting_approval → running → completed；另有 cancelled / failed / rejected。

## 恢复

启动时重新领取 running/queued 任务。优雅关闭将活跃任务留为 queued；审批中任务保持暂停。恢复时从同一 thread_id 的 checkpoint 继续。中断评测标为 interrupted，不作为发布依据。

Checkpoint 能恢复图状态，**不保证任意外部工具恰好执行一次**。外部副作用需要工具自身幂等与结果核验。OpenSandbox 每次调用创建并销毁独立环境，不提供容器状态恢复。对这些边界不作额外承诺。

## 上下文与记忆

模型模式由 Deep Agents 负责上下文摘要、工具结果卸载、Skills 按需使用和 Subagent 上下文隔离。工作台提供持久记忆存储和每任务记忆快照；remember_fact 默认需要审批。没有实现自动记忆巩固或训练。

## 权限

绑定 localhost，校验 Host 与浏览器 mutation Origin。无多用户身份系统。文件工具使用虚拟根目录；禁用宿主 shell。MCP 配置为操作者可信配置，MCP 进程不因 stdio 连接自动获得容器隔离。可选 execute_python 在 OpenSandbox 执行，默认拒绝出站网络。

评测自动批准范围限于工作区 write_file/edit_file 与 execute_python，其他工具请求拒绝。版本配置允许操作者关闭审批，适用于本地可信实验。

## 观测

保存执行更新、工具消息、审批、状态、耗时和提供商返回的 token。当前不是完整 OpenTelemetry span 树，没有成本定价换算。事件可能包含上传资料或工具结果，应按本地项目数据管理。

## 支付故障工作流（2026-12-04）

另有 incident 预置，由 LangGraph 固定流程承载规则或结构化模型诊断。详见 [调研与设计](INCIDENT_DESIGN.md)。独立 ticket-service.sqlite 模拟业务接收端；workbench.sqlite 保存 operations、approvals、step_results。它们刻意不是一个事务，通过稳定键、接收端唯一约束、载荷校验和读回核验协调，不宣称任意外部工具 exactly-once。

Run 保存 manifest、截止时间、累计步骤/模型请求/token 预留与验收、工单结果。任务 Skill 与解析后的模型名固定；代码、依赖与连接指纹变化则拒绝恢复。preparing 状态阻止不完整输入在启动时被执行。文件锁在 kill 后由操作系统释放，阻止重复实例，不提供分布式接管。

故障场景中的报告写入是固定工作流的本地产物操作；模型不能直接调用写工具。人工批准的是最终工单载荷。结构化 span 记录节点耗时与错误类型，仍不是完整 OTel。模型与 token 预算预留目前只覆盖 incident，其他预置仍只有步骤与任务时间控制。
