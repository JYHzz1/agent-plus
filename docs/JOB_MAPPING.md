# 岗位与面经对应

调研基准：2026-11-28。项目采用现有生态做工程整合，不宣称发明新 Harness 或新算法。

| 要求 | 当前实现 | 深入阅读 |
|---|---|---|
| Harness / Agent Loop | Deep Agents 模型模式 + 演示 StateGraph | engine.py |
| Runtime / 恢复 | 后台执行、checkpoint、取消、恢复、审批重启保留 | engine.py、test_workbench.py |
| Context / Skills / Subagent | 上游 Harness 能力、项目研究 Skill | engine.py、skills/ |
| Memory | 持久存储、审批写入、每任务快照 | store.py、remember_fact |
| MCP | 真实 stdio 服务与 Client 集成 | examples/、test_integrations.py |
| Sandbox | 可选 OpenSandbox 无状态 Python 作业 | sandbox.py |
| Control Plane | 不可变版本、任务状态、发布门禁 | app.py |
| Evaluation / Trace | 固定任务、产物检查、事件流、版本关联 | app.py、static/ |
| 后端基础 | SQLite WAL、异步调度、SSE 重连、输入与路径校验 | store.py、app.py |

## 参考材料

- [小红书 AI Agent Infra 官方校招](https://job.xiaohongshu.com/campus/position/22062)
- [蔚来座舱 Harness 官方校招](https://nio.jobs.feishu.cn/campus/position/7673027279396161801/detail)
- [字节 2026-09-17 Agent Runtime 面经原帖](https://api-cdn.nowcoder.com/discuss/930155293864914944?sourceSSR=dynamic)
- [字节 Agent 开发面经原帖](https://www.nowcoder.com/discuss/921444774287003648)
- [小红书平台面经整理](https://www.agent-journey.cn/interview/redbook-ai-7)：编辑整理，经历未经独立认证，参考答案不当作真题答案。

## 推荐演示顺序

1. 创建 Agent 版本并提交演示任务，说明演示与模型模式边界。
2. 暂停在审批，重启服务后继续，查看 checkpoint 保留的进度。
3. 批准生成文件，观察事件、产物和耗时。
4. 配置真实模型与参考 MCP 服务，再运行同一类任务；解释真正复用的上游能力。
5. 创建新版本、跑评测、查看 Run 与产物检查，最后发布。
6. 说明单进程调度、外部副作用、语义评分和真实沙箱验证的当前边界。

简历只能描述实际实现与实际测得结果，不把演示成功率写成模型任务成功率。
