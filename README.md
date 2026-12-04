# Agent Workbench

基于 [Deep Agents](https://github.com/langchain-ai/deepagents) 和 [LangGraph](https://github.com/langchain-ai/langgraph) 的本地 Agent 工作台，整合任务执行、checkpoint、人工审批、Skills/MCP、跨任务记忆、版本和评测发布。

## 支付排查 RAG

故障图已扩展为“实时证据采集 → 检索手册/历史复盘 → 结构化诊断 → 验收与审批 → 工单核验”。新增“排查知识库”页面，可预览 BM25 Top 3、导入知识包、激活新版本及运行检索基准。模型模式实际接收检索片段；demo 保留无模型规则基线。

知识库与本次证据分离：历史资料帮助形成核查建议，不能替代本次遥测证明根因。每个任务固定知识版本，报告引用版本化片段，检索记录保存在 `retrieval.json`。未知来源不允许进入工单。版本配置可关闭 RAG 建立对照，或显式固定知识 release ID。

当前是无额外服务依赖的 BM25 基线，不含向量召回、embedding 或 reranker。完整说明及面试答法见 [场景中的 RAG](docs/RAG_SCENARIO.md)。示例语料均为合成教学资料；真实模型质量收益尚未实测。

## 新增：支付故障调查与工单闭环

面向大型电商值班排查场景：监控告警 → 核对日志、发布、渠道健康与 runbook → 形成带证据的假设 → 独立验收 → 人工批准精确工单 → 创建并回读核验。当前是单机教学实现，**不连接生产监控或真实工单平台**。

1. 启动后点击“体验支付故障排查”，再点击“开始执行”。默认使用模拟证据与确定性规则，无需密钥。
2. 查看 `report.md` 与 `diagnosis.json`；根因标记为怀疑或证据不足，不宣称已证明因果。
3. 检查工单请求，批准后创建一张本地模拟工单，回读一致才完成；下载 `ticket.json`。
4. 在“评测与发布”选择 Payment SRE，运行六案例评测（2 个开发案例、4 个留出案例）。评测拒绝创建工单，不造成业务写入。
5. 可上传 [incident.json](examples/incident.json) 替代内置证据。只接收规范化证据包，不把随意日志文本当可信指令。

也可将只读证据采集切换为真实 stdio MCP 子进程（默认仍为模拟资料）：

```powershell
$env:WORKBENCH_INCIDENT_MCP_CONFIG = (Resolve-Path '.\examples\incident-mcp.example.json').Path
.\start.ps1
```

示例配置里的 Python 路径适用于 Windows；Linux 改为 `.venv/bin/python`。上传文件优先于 MCP，MCP 优先于内置案例。企业连接可替换 `read_incident_evidence` 的数据来源；该接口只有读取能力，不能创建工单。

故障预置的 model 模式调用 LLM 结构化诊断；其他预置继续使用 Deep Agents。模型调用前持久化预留 token、请求次数；任务总时限包含等待审批，恢复不重置。当前 token 预留为保守估计，**不是供应商计费或绝对 token 上限保证**。通用研究预置尚未接入同等的请求/token 预算，仅有步骤与时间控制。

可靠性机制：稳定操作 ID、独立接收端唯一键与载荷哈希、提交结果未知时先查询、审批内容摘要及 15 分钟有效期、持久化步骤结果、固定 Skill 与模型快照、代码/依赖/连接指纹不兼容时拒绝恢复。旧版本无快照的历史任务需要重新提交。凭证不进入快照。

```powershell
# 三个关键窗口直接 os._exit 杀进程，随后由新进程恢复
uv run pytest tests/test_incident.py -k real_process_crash -v
```

研究依据、架构取舍与验收边界见 [调研与设计](docs/INCIDENT_DESIGN.md)、[场景演示与面试讲解](docs/INCIDENT_SCENARIO.md)。

## 快速开始

克隆仓库后，在 PowerShell 运行：

```powershell
git clone https://github.com/JYHzz1/agent-plus.git
cd agent-plus
.\start.ps1
```

打开 <http://127.0.0.1:8765>。API 文档：<http://127.0.0.1:8765/docs>。

新机器需要 Python/uv：

```powershell
uv python install 3.12
uv sync --frozen
uv run uvicorn workbench.app:app --host 127.0.0.1 --port 8765
```

只运行一个应用进程。操作系统文件锁阻止同数据目录的第二实例；活跃任务队列最多 50 个、执行并发 3。SQLite checkpoint 和任务归属适合本地开发；多 Worker 部署需要另行实现分布式任务领取与锁。

## 先体验完整流程

1. 选择 Research 版本和“演示流程”，提交任务。
2. 查看规划、资料读取、分析与审批事件。
3. 批准保存，在“交付文件”查看 `report.md`。
4. 创建配置新版本；旧版本与历史任务保持原始配置。
5. 在“评测与发布”运行演示冒烟评测，查看关联任务与检查结果。
6. 最新评测通过后发布版本。演示门禁只证明工作流冒烟检查通过。

演示模式使用内置资料和确定性 LangGraph 图，不调用模型、不实时检索，也不分析上传文件。页面明确标记 DEMO，token 为零。

## 接入真实模型

在启动服务的 PowerShell 中配置：

```powershell
$env:OPENAI_API_KEY = '你的密钥'
$env:WORKBENCH_MODEL = '服务商实际提供的模型名称'
# 兼容接口服务商按需配置：
# $env:OPENAI_BASE_URL = 'https://your-provider.example/v1'
.\start.ps1
```

然后选择“真实模型”。版本内的模型名优先于 `WORKBENCH_MODEL`。`.env.example` 是配置说明，原生启动不自动加载 `.env`。禁止提交密钥。

真实模式调用 Deep Agents `create_deep_agent`，复用其文件工具、上下文摘要/卸载、Skills 和默认 Subagent 能力。可上传文本/CSV/代码文件，Agent 从 `/inputs/` 读取；仓库分析预置用于分析上传的文件，当前没有自动 git clone 或完整代码修复流水线。

`Research` 与 `Repository` 各有一份持久记忆。可在“Agent 与版本”维护，也可由 `remember_fact` 工具写入。默认审批后写入。新任务加载快照，恢复任务保留原始快照。演示模式不消费该记忆。

## MCP

已附带可运行的本地 stdio MCP 服务：

```powershell
$env:WORKBENCH_MCP_CONFIG = (Resolve-Path '.\examples\mcp.example.json').Path
.\start.ps1
```

示例只检索内置资料，不做实时搜索。配置格式遵循 `MultiServerMCPClient`，支持可信的自定义 MCP 服务。配置中的 command 由操作者维护，页面不能任意启动进程。默认对外部 MCP 调用审批；评测不会自动批准任意 MCP 操作。

## 可选 OpenSandbox

安装并启动 [OpenSandbox](https://github.com/opensandbox-group/OpenSandbox) 服务后，配置：

```powershell
$env:OPENSANDBOX_DOMAIN = '127.0.0.1:8080'
$env:OPENSANDBOX_API_KEY = '你的服务密钥'
$env:OPENSANDBOX_IMAGE = 'python:3.12-slim'
.\start.ps1
```

真实 Agent 会获得 `execute_python`：创建独立短生命周期环境、写入脚本、执行、返回 stdout/stderr，最后销毁。默认拒绝出站网络，执行限时 30 秒；不挂载宿主文件、不转发模型凭证。文件产物由 Agent 通过工作台文件工具保存。它是无状态 Python 作业，不保留跨工具进程或容器快照。

本机未安装 Docker，OpenSandbox 适配器已做 SDK 替身测试，尚未通过真实容器服务验证。未配置服务时，只提供文件系统工具；目录边界不能视作容器隔离。

## 评测的准确范围

Research/Repository 内置两个固定任务，检查：任务完成、`report.md` 存在、包含标题、包含来源 URL。保留关联 Run、耗时、模型返回的 token 用量。发布要求最新评测已完成且通过。Payment SRE 使用前述六个诊断案例，并额外校验发布时执行依赖与评测一致。

通用预置是执行与产物契约检查，**不能证明语义正确、引用真实或研究质量**。故障预置的校验限定于规范化支付证据与三类诊断，不等于通用根因分析评估。演示与模型评测分别标记。发布只记录版本及门禁依据，不是部署流量切换；尚未接入人评或大规模 Benchmark。通用评测仅自动批准本工作区写入和一次性沙箱作业；故障评测拒绝创建工单。

## 验证

```powershell
.\.venv\Scripts\python.exe -m pytest -q
node --check workbench/static/app.js
```

测试覆盖：checkpoint 跨应用重启、审批/拒绝、取消恢复、SSE cursor、版本发布门禁、输入路径限制、跨任务记忆、真实 MCP 子进程；实际 Deep Agents 图用测试模型验证工具调用及审批；OpenSandbox 使用 SDK 替身验证调用与清理。

真实模型质量与真实容器运行尚待配置对应服务后验证。

## 目录

```text
workbench/
  app.py          API、SSE、生命周期、评测与发布
  engine.py       Deep Agents 适配、演示图、checkpoint/审批
  store.py        版本、任务、事件、评测与记忆存储
  sandbox.py      可选 OpenSandbox Python 执行工具
  skills/         可复用研究 Skill
  static/         无构建依赖的中文工作台
examples/         MCP 配置和真实 stdio 服务
tests/            执行与集成测试
docs/             架构、岗位映射、上游来源与验证记录
data/             本地任务数据与工作区（不提交）
```

## 简历与模拟面试

按“简历构建”聊天确认的四点式项目表达，提供可直接整合到简历的项目条目，以及仅从简历信息出发的面试官问题。候选人练习答法与实现证据分开保存：

- [项目简历：四个问题—技术—结果闭环](docs/interview/01-项目简历.md)
- [面试官：初筛评估、12 组主问题与追问](docs/interview/02-面试官评估与问题.md)
- [候选人：逐题作答与边界说明](docs/interview/03-候选人作答与追问演练.md)
- [面经来源与逐题映射](docs/interview/04-面经来源与出题依据.md)
- [证据边界与使用顺序](docs/interview/00-使用说明.md)

## 上游与项目边界

以官方发行包形式复用 Deep Agents `0.7.42`，完整依赖版本记录在 `uv.lock`。当前网络直接克隆 GitHub 失败，因此采用包依赖方式扩展，未建立远端 fork，也未改写上游框架。上游许可证及复用边界见 [docs/UPSTREAM.md](docs/UPSTREAM.md)。

本项目新增工作台、运行管理、版本、事件、审批交互、记忆存储和评测发布；核心 Agent Harness 来自上游。当前是可运行的单用户开发版，尚未实现企业级租户鉴权、分布式调度、价格计费或生产运维体系。
