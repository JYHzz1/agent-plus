"""Deep Agents adapter and a deterministic LangGraph demonstration workflow.

Demo runs do not call an LLM; they exercise the same task lifecycle and checkpoints.
"""
import asyncio
import json
import os
import time
from pathlib import Path
from typing import TypedDict

from langgraph.graph import StateGraph, START, END
from langgraph.types import Command, interrupt
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from .store import Store
from .runtime import RuntimeViolation, charge, make_manifest, validate_manifest


class DemoState(TypedDict, total=False):
    task: str
    plan: list[str]
    evidence: list[dict]
    report: str
    approved: bool


def workspace_path(root: Path, relative: str) -> Path:
    path = (root / relative).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError("Path is outside this run's workspace")
    return path


class Engine:
    def __init__(self, store: Store):
        self.store = store
        self.tasks: dict[str, asyncio.Task] = {}
        self.eval_tasks: dict[str, asyncio.Task] = {}
        self.semaphore = asyncio.Semaphore(3)

    def launch(self, rid, decision=None):
        if rid in self.tasks and not self.tasks[rid].done():
            raise ValueError("Run is already executing")
        if sum(not t.done() for t in self.tasks.values()) >= 50:
            raise ValueError("Task queue is full (50 active tasks)")
        if decision is None:
            self.store.update_run(rid, status="queued")
        task = asyncio.create_task(self.execute(rid, decision))
        self.tasks[rid] = task

    def workspace(self, rid):
        root = self.store.root / "workspaces" / rid
        root.mkdir(parents=True, exist_ok=True)
        return root

    def demo_graph(self, saver, config, root):
        async def plan(state):
            await asyncio.sleep(.15)
            return {"plan": ["读取演示资料", "整理证据与结论", "请求交付审批", "保存报告"]}

        async def collect(state):
            await asyncio.sleep(.15)
            # Explicit fixture, not fabricated live search results.
            data = json.loads((Path(__file__).parent / "fixtures.json").read_text(encoding="utf-8"))
            return {"evidence": data}

        async def analyze(state):
            await asyncio.sleep(.15)
            lines = ["# 任务报告（确定性演示）", "", state["task"], "",
                     "> 使用项目内置资料，未调用模型或实时检索。", "", "## 证据"]
            for item in state["evidence"]:
                lines.append(f"- [{item['name']}]({item['url']})：{item['summary']}")
            lines += ["", "## 交付检查", "- 已保留资料来源。", "- 报告只覆盖内置样例，真实研究请使用模型模式。"]
            return {"report": "\n".join(lines)}

        def review(state):
            decision = interrupt({"type": "publish_report", "description": "允许保存本次报告到任务工作区？"}) if config["approval_required"] else True
            approved = decision is True or (isinstance(decision, dict) and decision.get("approved") is True)
            return {"approved": approved}

        def deliver(state):
            if state["approved"]:
                workspace_path(root, "report.md").write_text(state["report"], encoding="utf-8")
            return {}

        g = StateGraph(DemoState)
        for name, fn in [("plan", plan), ("collect", collect), ("analyze", analyze), ("review", review), ("deliver", deliver)]:
            g.add_node(name, fn)
        for a, b in [(START, "plan"), ("plan", "collect"), ("collect", "analyze"), ("analyze", "review"), ("review", "deliver"), ("deliver", END)]:
            g.add_edge(a, b)
        return g.compile(checkpointer=saver)

    async def real_graph(self, saver, config, root):
        from deepagents import create_deep_agent
        from deepagents.backends import FilesystemBackend
        from langchain_openai import ChatOpenAI
        from langchain_core.tools import tool

        if not os.getenv("OPENAI_API_KEY"):
            raise ValueError("Set OPENAI_API_KEY to use model mode")
        model_name = config.get("model") or os.getenv("WORKBENCH_MODEL")
        if not model_name:
            raise ValueError("Set a model name in the version or WORKBENCH_MODEL")

        @tool
        def project_references() -> str:
            """Return curated project references; these are not live web search results."""
            return (Path(__file__).parent / "fixtures.json").read_text(encoding="utf-8")

        tools = [project_references]
        @tool
        def remember_fact(note: str) -> str:
            """Remember a verified fact or user preference for future runs of this Agent type.

            Never store secrets, unverified assumptions or task-specific transient state.
            """
            scope = config["preset"]
            with self.store.connect() as c:
                c.execute("BEGIN IMMEDIATE")
                old = c.execute("SELECT content FROM memories WHERE scope=?", (scope,)).fetchone()
                content = ((old["content"] + "\n") if old else "") + "- " + note
                if len(content) > 12000:
                    return "Memory is full; ask the operator to consolidate it in the workbench."
                from .store import now
                c.execute("INSERT INTO memories VALUES(?,?,?) ON CONFLICT(scope) DO UPDATE SET content=excluded.content,updated=excluded.updated", (scope, content, now()))
            return "Saved for future runs."
        tools.append(remember_fact)
        if os.getenv("OPENSANDBOX_DOMAIN"):
            from .sandbox import python_tool
            tools.append(python_tool())
        mcp_path = os.getenv("WORKBENCH_MCP_CONFIG")
        if mcp_path:
            from langchain_mcp_adapters.client import MultiServerMCPClient
            connections = json.loads(Path(mcp_path).read_text(encoding="utf-8"))
            # Config is operator-owned. UI cannot launch arbitrary MCP commands.
            tools.extend(await MultiServerMCPClient(connections).get_tools())
        return create_deep_agent(
            model=ChatOpenAI(model=model_name, timeout=60, max_retries=2),
            tools=tools,
            system_prompt=config["prompt"] + "\nOnly use the isolated virtual workspace. Save final deliverables as files. Never claim tests or web searches you did not perform.",
            backend=FilesystemBackend(root_dir=str(root), virtual_mode=True),
            skills=["/skills/"],
            memory=["/memory/AGENTS.md"],
            interrupt_on={"write_file": True, "edit_file": True,
                          **({"execute_python": True} if os.getenv("OPENSANDBOX_DOMAIN") else {}),
                          **{t.name: True for t in tools if t.name != "project_references" and t.name != "execute_python"}}
                         if config["approval_required"] else None,
            checkpointer=saver,
        )

    async def execute(self, rid, decision=None):
        start = time.monotonic()
        previous = self.store.run(rid)["elapsed"]
        try:
            async with self.semaphore:
                run = self.store.run(rid)
                if run["status"] == "cancelled":
                    return
                manifest = run["manifest"]
                if not manifest:
                    # Explicit compatibility path for runs created before manifests.
                    raise RuntimeViolation("Legacy run has no execution manifest; create a new run")
                validate_manifest(manifest)
                config = dict(manifest["config"])
                config["model"] = manifest["resolved_model"]
                is_incident = config["preset"] == "incident"
                root = self.workspace(rid)
                skill_dir = root / "skills" / ("incident" if is_incident else "research")
                skill_dir.mkdir(parents=True, exist_ok=True)
                (skill_dir / "SKILL.md").write_text(manifest["skill"], encoding="utf-8")
                memory_dir = root / "memory"
                memory_dir.mkdir(exist_ok=True)
                notes = self.store.query("SELECT content FROM memories WHERE scope=?", (config["preset"],))
                memory_file = memory_dir / "AGENTS.md"
                # Preserve the original memory snapshot on checkpoint resume.
                if not memory_file.exists():
                    memory_file.write_text(notes[0]["content"] if notes else "No persistent notes yet.", encoding="utf-8")
                self.store.update_run(rid, status="running", error=None, approval=None)
                self.store.event(rid, "status", {"status": "running", "resuming": decision is not None})
                async with AsyncSqliteSaver.from_conn_string(str(self.store.root / "checkpoints.sqlite")) as saver:
                    if is_incident:
                        from .incident import build_graph
                        graph = build_graph(self, rid, saver, manifest, root)
                    else:
                        graph = self.demo_graph(saver, config, root) if run["mode"] == "demo" else await self.real_graph(saver, config, root)
                    opts = {"configurable": {"thread_id": rid}, "recursion_limit": config["max_steps"]}
                    snapshot = await graph.aget_state(opts)
                    if is_incident and decision is None:
                        receipts = self.store.query("SELECT approved FROM approvals WHERE operation_id=?", ("incident-ticket-" + rid,))
                        if receipts and any(t.interrupts for t in snapshot.tasks):
                            decision = bool(receipts[0]["approved"])
                    if decision is not None:
                        if is_incident or run["mode"] == "demo":
                            payload = {"approved": decision}
                        else:
                            requests = (run["approval"] or {}).get("action_requests", [])
                            payload = {"decisions": [{"type": "approve" if decision else "reject"} for _ in requests]}
                        argument = Command(resume=payload)
                        if is_incident and not any(t.interrupts for t in snapshot.tasks):
                            argument = None
                    else:
                        argument = None if snapshot.values else ({"task": run["task"]} if run["mode"] == "demo" else {"messages": [{"role": "user", "content": run["task"]}]})
                    remaining = run["deadline"] - time.time()
                    if remaining <= 0:
                        raise RuntimeViolation("Task deadline exhausted; resume does not reset it")
                    async with asyncio.timeout(remaining):
                        async for update in graph.astream(argument, opts, stream_mode="updates"):
                            for node, value in update.items():
                                if node == "__interrupt__":
                                    continue
                                if not is_incident:
                                    charge(self.store, rid, steps=1)
                                self.store.event(rid, "step", {"node": node, "output": self.serialize(value)})
                                if isinstance(value, dict):
                                    for message in value.get("messages", []):
                                        usage = getattr(message, "usage_metadata", None)
                                        if usage:
                                            current = self.store.run(rid)["tokens"]
                                            self.store.update_run(rid, tokens=current + usage.get("total_tokens", 0))
                    snapshot = await graph.aget_state(opts)
                    interruptions = [i for t in snapshot.tasks for i in t.interrupts]
                    if interruptions:
                        approval = self.serialize(interruptions[0].value)
                        self.store.update_run(rid, status="awaiting_approval", approval=approval)
                        self.store.event(rid, "approval", approval)
                    else:
                        rejected = (is_incident or run["mode"] == "demo") and not snapshot.values.get("approved", True)
                        status = "rejected" if rejected else "completed"
                        self.store.update_run(rid, status=status, approval=None)
                        self.store.event(rid, "status", {"status": status})
        except asyncio.CancelledError:
            self.store.update_run(rid, status="cancelled")
            self.store.event(rid, "status", {"status": "cancelled"})
            raise
        except Exception as exc:
            # Avoid persisting exception strings containing request headers or credentials.
            error = f"{type(exc).__name__}: execution failed; check model configuration, MCP configuration and step budget."
            if isinstance(exc, ValueError) and str(exc).startswith("Set "):
                error = str(exc)
            if isinstance(exc, RuntimeViolation):
                error = str(exc)
            self.store.update_run(rid, status="failed", error=error)
            if isinstance(exc, RuntimeViolation) and "Approval expired" in str(exc):
                operations = self.store.query("SELECT * FROM operations WHERE run_id=?", (rid,))
                if operations:
                    op = operations[0]
                    self.store.update_run(rid, approval={"type": "create_incident_ticket",
                        "operation_id": op["id"], "action_digest": op["payload_hash"],
                        "payload": json.loads(op["payload"]), "description": "授权已过期，请重新核对并批准工单内容。", "expires_in_seconds": 900})
            self.store.event(rid, "error", {"message": error, "error_type": type(exc).__name__})
        finally:
            self.store.update_run(rid, elapsed=previous + time.monotonic() - start)

    @staticmethod
    def serialize(value):
        if hasattr(value, "model_dump"):
            return value.model_dump(mode="json")
        if isinstance(value, dict):
            return {str(k): Engine.serialize(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [Engine.serialize(v) for v in value]
        if isinstance(value, (str, int, float, bool)) or value is None:
            return value
        return str(value)

    async def shutdown(self):
        for task in [*self.eval_tasks.values(), *self.tasks.values()]:
            if not task.done():
                task.cancel()
        await asyncio.gather(*self.eval_tasks.values(), *self.tasks.values(), return_exceptions=True)
