# 上游来源与复用说明

| 项目 | 使用方式 | 许可证 |
|---|---|---|
| [langchain-ai/deepagents](https://github.com/langchain-ai/deepagents) | 官方包 0.7.42；create_deep_agent、FilesystemBackend、中间件、Skills、Subagent | MIT |
| [langchain-ai/langgraph](https://github.com/langchain-ai/langgraph) | StateGraph、interrupt、Command、SQLite checkpoint | MIT |
| [langchain-ai/langchain-mcp-adapters](https://github.com/langchain-ai/langchain-mcp-adapters) | MultiServerMCPClient 连接可信 MCP 服务 | MIT |
| [opensandbox-group/OpenSandbox](https://github.com/opensandbox-group/OpenSandbox) | 官方 Python SDK 1.2.1，可选独立 Python 作业执行 | Apache-2.0 |

使用依赖组合方式扩展上游，未复制 DeerFlow 应用或建立 GitHub fork。工作台自有代码位于 workbench/、examples/ 和 tests/，依赖精确版本及分发包哈希见 uv.lock。安装后的源码可在 .venv/Lib/site-packages/deepagents/ 阅读。

阅读入口：Deep Agents 的 graph.py、middleware/skills.py、middleware/summarization.py、middleware/subagents.py、backends/filesystem.py。对能力的复用与新增工作台代码在 ARCHITECTURE.md 中划分。

发行或再分发依赖时，应保留各包自带的许可证与版权声明。源码研究快照和环境不等同于对上游生产可靠性的认证。
