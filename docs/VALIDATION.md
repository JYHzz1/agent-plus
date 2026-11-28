# 本地验证记录

日期：2026-11-28。环境：Windows / uv 管理的 Python 3.12.16。

已验证：

- 自动化测试 9 项通过：任务审批与重启、拒绝、取消与恢复、发布门禁、SSE cursor、路径/来源校验、模型缺少配置时的明确失败、实际 Deep Agents 图的工具审批、MCP stdio 子进程、记忆与输入、OpenSandbox SDK 替身调用。部分测试同时覆盖多个行为。
- `node --check workbench/static/app.js` 通过。
- `uv sync --frozen` 成功，版本与哈希已锁定。
- 浏览器实际提交演示任务、审批、查看报告链接，完成固定任务评测并发布版本。

尚未验证：

- 真实 LLM 服务调用与生成质量：当前未配置模型密钥。
- 真实 OpenSandbox 容器执行及 Docker Compose 部署：当前机器没有 Docker。
- GitHub Actions 的 Linux 运行结果：已提供 workflow，尚未推送远端运行。

演示报告和演示评测使用内置资料，不作为模型能力、真实搜索或生产性能的证据。
