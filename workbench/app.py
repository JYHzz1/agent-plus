import asyncio
import json
import os
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse
from starlette.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ConfigDict

from .engine import Engine, workspace_path
from .store import Store, now
from .runtime import ProcessLock, RuntimeViolation, digest
from .knowledge import KnowledgeBase, KnowledgeBundle, retrieval_benchmark


class AgentConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    preset: Literal["research", "repository", "incident"] = "research"
    prompt: str = Field(min_length=1, max_length=12000)
    model: str = Field(default="", max_length=200)
    max_steps: int = Field(default=40, ge=5, le=100)
    approval_required: bool = True
    max_model_calls: int = Field(default=4, ge=1, le=20)
    max_tokens: int = Field(default=40000, ge=1000, le=500000)
    max_seconds: int = Field(default=1800, ge=30, le=86400)
    rag_enabled: bool = True
    knowledge_release: str = Field(default="", max_length=80)


class VersionInput(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    config: AgentConfig


class RunInput(BaseModel):
    version_id: str
    task: str = Field(min_length=1, max_length=20000)
    mode: Literal["demo", "model"] = "demo"
    files: list["InputFile"] = Field(default_factory=list, max_length=20)


class InputFile(BaseModel):
    path: str = Field(min_length=1, max_length=250)
    content: str = Field(max_length=100000)


RunInput.model_rebuild()


class MemoryInput(BaseModel):
    content: str = Field(max_length=12000)


class ApprovalInput(BaseModel):
    approved: bool
    action_digest: str | None = None


class EvaluationInput(BaseModel):
    version_id: str
    mode: Literal["demo", "model"] = "demo"


class KnowledgeQuery(BaseModel):
    query: str = Field(min_length=1, max_length=2400)
    service: str = Field(default="payment-api", min_length=1, max_length=100)
    release_id: str | None = Field(default=None, max_length=80)
    top_k: int = Field(default=3, ge=1, le=5)


class KnowledgeEvaluationInput(BaseModel):
    release_id: str | None = Field(default=None, max_length=80)


def create_app(data_dir=None):
    store = Store(Path(data_dir or os.getenv("WORKBENCH_DATA", "data")))
    engine = Engine(store)

    @asynccontextmanager
    async def lifespan(app):
        lock = ProcessLock(store.root / "worker.lock")
        lock.acquire()
        try:
            # Never execute a partially uploaded packet after a process crash.
            store.execute("UPDATE runs SET status='failed',error='Input preparation interrupted; submit again' WHERE status='preparing'")
            # Single application process owns scheduling; do not run multiple Uvicorn workers.
            for run in store.query("SELECT id FROM runs WHERE status IN ('running','queued')"):
                engine.launch(run["id"])
            # An interrupted evaluation must not silently qualify a release.
            store.execute("UPDATE evaluations SET status='interrupted' WHERE status='running'")
            yield
        finally:
            active = [rid for rid, task in engine.tasks.items() if not task.done()]
            await engine.shutdown()
            for rid in active:
                store.update_run(rid, status="queued")
            lock.release()

    app = FastAPI(title="Agent Workbench", lifespan=lifespan)
    app.state.store = store
    app.state.engine = engine

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        # Local development control plane; prevent browser cross-origin mutations/DNS rebinding.
        host = request.headers.get("host", "").split(":")[0]
        if host not in {"127.0.0.1", "localhost", "testserver"}:
            return JSONResponse({"detail": "Local access only"}, status_code=403)
        origin = request.headers.get("origin")
        if origin and request.method not in {"GET", "HEAD", "OPTIONS"}:
            from urllib.parse import urlsplit
            if urlsplit(origin).netloc != request.headers.get("host"):
                return JSONResponse({"detail": "Cross-origin request blocked"}, status_code=403)
        return await call_next(request)

    def require_version(vid):
        version = store.version(vid)
        if not version:
            raise HTTPException(404, "Version not found")
        return version

    def require_run(rid):
        run = store.run(rid)
        if not run:
            raise HTTPException(404, "Run not found")
        return run

    @app.get("/api/health")
    def health():
        return {"status": "ok", "model_key_configured": bool(os.getenv("OPENAI_API_KEY")),
                "model_name_configured": bool(os.getenv("WORKBENCH_MODEL")),
                "mcp_configured": bool(os.getenv("WORKBENCH_MCP_CONFIG")),
                "sandbox": "opensandbox-configured" if os.getenv("OPENSANDBOX_DOMAIN") else "filesystem-only",
                "demo": "deterministic fixtures; no LLM"}

    @app.get("/api/versions")
    def versions():
        return store.versions()

    @app.post("/api/versions", status_code=201)
    def add_version(body: VersionInput):
        return store.create_version(body.name, body.config.model_dump())

    @app.post("/api/versions/{vid}/publish")
    def publish(vid: str):
        require_version(vid)
        rows = store.query("SELECT * FROM evaluations WHERE version_id=? ORDER BY created DESC LIMIT 1", (vid,))
        if not rows or rows[0]["status"] != "completed" or not json.loads(rows[0]["result"]).get("passed"):
            raise HTTPException(409, "Latest evaluation must pass before publishing")
        result = json.loads(rows[0]["result"])
        if require_version(vid)["config"]["preset"] == "incident":
            from .runtime import runtime_fingerprint, make_manifest
            if result.get("runtime") != runtime_fingerprint():
                raise HTTPException(409, "Runtime changed since evaluation; evaluate again")
            skill = (Path(__file__).parent / "skills" / "incident" / "SKILL.md").read_text(encoding="utf-8")
            current = store.execution_manifest(require_version(vid)["config"], result["mode"], skill)
            if result.get("execution_signature") != digest(current):
                raise HTTPException(409, "Model, skill, knowledge release or connector changed since evaluation; evaluate again")
        scope = result.get("suite", result["mode"])
        store.execute("UPDATE versions SET published=1,published_scope=?,published_evaluation_id=? WHERE id=?", (scope, rows[0]["id"], vid))
        return {"version": store.version(vid), "gate_scope": scope}

    @app.get("/api/runs")
    def runs():
        return [store.run(r["id"]) for r in store.query("SELECT id FROM runs ORDER BY created DESC LIMIT 100")]

    @app.post("/api/runs", status_code=201)
    async def add_run(body: RunInput):
        version = require_version(body.version_id)
        if sum(not t.done() for t in engine.tasks.values()) >= 50:
            raise HTTPException(429, "Task queue is full")
        if sum(len(f.content.encode("utf-8")) for f in body.files) > 1000000:
            raise HTTPException(413, "Input files exceed 1MB total")
        for f in body.files:
            # Inputs stay under a dedicated directory, never overwrite skills or memory.
            if not Path(f.path).name or Path(f.path).is_reserved() or Path(f.path).is_absolute() or any(p in {"..", "."} for p in Path(f.path).parts) or ":" in f.path or "\\" in f.path:
                raise HTTPException(400, "Invalid input file path")
        if len({f.path for f in body.files}) != len(body.files):
            raise HTTPException(400, "Duplicate input paths")
        if version["config"]["preset"] == "incident":
            from .incident_data import IncidentPacket
            if body.files and (len(body.files) != 1 or body.files[0].path != "incident.json"):
                raise HTTPException(400, "Incident input must be one normalized incident.json packet")
            if body.files:
                try:
                    IncidentPacket.model_validate_json(body.files[0].content)
                except ValueError:
                    raise HTTPException(422, "Invalid normalized incident packet") from None
        try:
            run = store.create_run(body.version_id, body.task, body.mode, status="preparing")
        except RuntimeViolation as exc:
            raise HTTPException(409, str(exc)) from None
        except ValueError:
            raise HTTPException(422, "Invalid or missing knowledge release") from None
        for f in body.files:
            dest = workspace_path(engine.workspace(run["id"]) / "inputs", f.path)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(f.content, encoding="utf-8")
        if body.files:
            store.event(run["id"], "inputs", {"files": [f.path for f in body.files]})
        engine.launch(run["id"])
        return run

    @app.get("/api/runs/{rid}")
    def get_run(rid: str):
        return require_run(rid)

    @app.post("/api/runs/{rid}/approve")
    async def approve(rid: str, body: ApprovalInput):
        run = require_run(rid)
        previous = engine.tasks.get(rid)
        if run["status"] == "awaiting_approval" and previous and not previous.done():
            # The interrupt is persisted before saver cleanup and final accounting.
            # Finish that cleanup instead of rejecting an immediately clicked approval.
            await asyncio.shield(previous)
            run = require_run(rid)
        incident = (run["manifest"] or {}).get("config", {}).get("preset") == "incident"
        if run["status"] != "awaiting_approval" and not (incident and run["status"] == "failed" and run["approval"]):
            raise HTTPException(409, "Run is not awaiting approval")
        try:
            if rid in engine.tasks and not engine.tasks[rid].done():
                raise ValueError("Run is already executing")
            if incident:
                from .incident import record_approval
                record_approval(store, rid, body.approved, body.action_digest)
            engine.launch(rid, body.approved)
        except ValueError as exc:
            raise HTTPException(409, str(exc))
        return {"accepted": True}

    @app.get("/api/runs/{rid}/inspection")
    def inspection(rid: str):
        run = require_run(rid)
        operations = store.query("SELECT * FROM operations WHERE run_id=?", (rid,))
        for op in operations:
            op["payload"] = json.loads(op["payload"])
            op["authorization"] = store.query("SELECT * FROM approvals WHERE operation_id=?", (op["id"],))
        manifest = run["manifest"] or {}
        rows = store.query("SELECT result FROM step_results WHERE run_id=? AND node='retrieve'", (rid,))
        return {"manifest": manifest, "manifest_hash": digest(manifest), "operations": operations,
                "budget": {k: run[k] for k in ("deadline", "used_steps", "model_calls", "reserved_tokens", "tokens")},
                "validation": run["validation"], "ticket": run["ticket"],
                "retrieval": json.loads(rows[0]["result"]).get("knowledge") if rows else None,
                "identity_scope": "single-user local operator; no enterprise IAM"}

    @app.get("/api/tickets")
    def tickets():
        from .tickets import TicketService
        return TicketService(store.root).list()

    @app.get("/api/incidents/example")
    def incident_example():
        from .incident_data import fixture
        return fixture().model_dump()

    @app.get("/api/knowledge/releases")
    def knowledge_releases():
        return KnowledgeBase(store).list()

    @app.get("/api/knowledge/example")
    def knowledge_example():
        return json.loads((Path(__file__).parent / "knowledge" / "payment.json").read_text(encoding="utf-8"))

    @app.post("/api/knowledge/releases", status_code=201)
    def add_knowledge(body: KnowledgeBundle):
        release = KnowledgeBase(store).create(body)
        return {"id": release["id"], "name": release["name"], "chunk_count": len(release["index"]["chunks"])}

    @app.post("/api/knowledge/releases/{release_id}/activate")
    def activate_knowledge(release_id: str):
        try:
            return KnowledgeBase(store).activate(release_id)
        except ValueError:
            raise HTTPException(404, "Knowledge release not found") from None

    @app.post("/api/knowledge/search")
    def search_knowledge(body: KnowledgeQuery):
        try:
            kb = KnowledgeBase(store)
            return kb.retrieve(body.query, body.service, kb.snapshot(body.release_id), body.top_k)
        except ValueError:
            raise HTTPException(422, "Invalid knowledge release or index") from None

    @app.post("/api/knowledge/evaluate")
    def evaluate_knowledge(body: KnowledgeEvaluationInput):
        try:
            kb = KnowledgeBase(store)
            return retrieval_benchmark(kb, kb.snapshot(body.release_id))
        except ValueError:
            raise HTTPException(422, "Invalid knowledge release or index") from None

    @app.post("/api/runs/{rid}/resume")
    async def resume(rid: str):
        run = require_run(rid)
        if run["status"] not in {"failed", "cancelled", "queued"}:
            raise HTTPException(409, "Only stopped tasks can resume")
        try:
            engine.launch(rid)
        except ValueError as exc:
            raise HTTPException(409, str(exc))
        return {"accepted": True}

    @app.post("/api/runs/{rid}/cancel")
    async def cancel(rid: str):
        run = require_run(rid)
        if run["status"] in {"completed", "rejected", "cancelled"}:
            raise HTTPException(409, "Run has already stopped")
        task = engine.tasks.get(rid)
        if task and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        else:
            store.update_run(rid, status="cancelled", approval=None)
            store.event(rid, "status", {"status": "cancelled"})
        return store.run(rid)

    @app.get("/api/runs/{rid}/events")
    def event_history(rid: str, after: int = 0):
        require_run(rid)
        return store.events(rid, after)

    @app.get("/api/runs/{rid}/stream")
    async def event_stream(rid: str, request: Request, after: int = 0):
        require_run(rid)
        try:
            cursor = max(after, int(request.headers.get("last-event-id", "0")))
        except ValueError:
            raise HTTPException(400, "Invalid event cursor")

        async def generate():
            nonlocal cursor
            while not await request.is_disconnected():
                for event in store.events(rid, cursor):
                    cursor = event["id"]
                    yield f"id: {cursor}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"
                run = store.run(rid)
                if run["status"] not in {"running", "queued"}:
                    yield "event: settled\ndata: {}\n\n"
                    break
                yield ": heartbeat\n\n"
                await asyncio.sleep(.35)
        return StreamingResponse(generate(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})

    @app.get("/api/runs/{rid}/artifacts")
    def artifacts(rid: str):
        require_run(rid)
        root = engine.workspace(rid)
        return [{"path": p.relative_to(root).as_posix(), "bytes": p.stat().st_size}
                for p in root.rglob("*") if p.is_file() and not {"skills", "memory", "inputs"}.intersection(p.relative_to(root).parts)]

    @app.get("/api/runs/{rid}/artifacts/{path:path}")
    def artifact(rid: str, path: str):
        require_run(rid)
        try:
            p = workspace_path(engine.workspace(rid), path)
        except ValueError:
            raise HTTPException(403, "Outside workspace")
        if not p.is_file() or {"skills", "memory", "inputs"}.intersection(Path(path).parts):
            raise HTTPException(404, "Artifact not found")
        return FileResponse(p, filename=p.name)

    @app.get("/api/memory/{scope}")
    def get_memory(scope: Literal["research", "repository"]):
        rows = store.query("SELECT * FROM memories WHERE scope=?", (scope,))
        return rows[0] if rows else {"scope": scope, "content": "", "updated": None}

    @app.put("/api/memory/{scope}")
    def set_memory(scope: Literal["research", "repository"], body: MemoryInput):
        store.execute("INSERT INTO memories VALUES(?,?,?) ON CONFLICT(scope) DO UPDATE SET content=excluded.content,updated=excluded.updated",
                      (scope, body.content, now()))
        return get_memory(scope)

    @app.get("/api/evaluations")
    def evaluations():
        rows = store.query("SELECT * FROM evaluations ORDER BY created DESC LIMIT 50")
        for r in rows:
            r["result"] = json.loads(r["result"])
        return rows

    async def evaluate(eid, body):
        if require_version(body.version_id)["config"]["preset"] == "incident":
            from .incident_eval import evaluate_incidents
            await evaluate_incidents(store, engine, eid, body)
            return
        cases = ["比较 Deep Agents 和 LangGraph，生成带来源的 report.md。",
                 "整理 Agent 平台的执行、上下文与沙箱能力，生成 report.md 并列出限制。"]
        result = {"mode": body.mode, "scope": "workflow smoke and artifact contract; not semantic quality", "cases": [], "passed": False}
        try:
            for task in cases:
                run = store.create_run(body.version_id, task, body.mode)
                engine.launch(run["id"])
                for _ in range(1200):
                    await asyncio.sleep(.1)
                    r = store.run(run["id"])
                    if r["status"] == "awaiting_approval":
                        running = engine.tasks.get(run["id"])
                        if not running or running.done():
                            actions = (r["approval"] or {}).get("action_requests", [])
                            # Evaluation may write its own artifacts or execute a disposable
                            # sandbox job; it must not auto-approve arbitrary external MCP tools.
                            allowed = {"write_file", "edit_file", "execute_python"}
                            safe = body.mode == "demo" or bool(actions) and all(a.get("name") in allowed for a in actions)
                            engine.launch(run["id"], safe)
                    elif r["status"] in {"completed", "failed", "cancelled", "rejected"}:
                        break
                else:
                    t = engine.tasks.get(run["id"])
                    if t and not t.done():
                        t.cancel()
                        await asyncio.gather(t, return_exceptions=True)
                r = store.run(run["id"])
                report = engine.workspace(run["id"]) / "report.md"
                text = report.read_text(encoding="utf-8") if report.exists() else ""
                checks = {"completed": r["status"] == "completed", "report_exists": bool(text),
                          "source_url": "https://" in text, "heading": "#" in text}
                result["cases"].append({"task": task, "run_id": run["id"], "checks": checks,
                                         "passed": all(checks.values()), "elapsed": r["elapsed"], "tokens": r["tokens"]})
            result["passed"] = all(c["passed"] for c in result["cases"])
            status = "completed"
        except asyncio.CancelledError:
            status = "interrupted"
            raise
        except Exception:
            status = "failed"
        finally:
            store.execute("UPDATE evaluations SET status=?,result=? WHERE id=?",
                          (status, json.dumps(result, ensure_ascii=False), eid))

    @app.post("/api/evaluations", status_code=201)
    async def add_evaluation(body: EvaluationInput):
        require_version(body.version_id)
        eid = uuid.uuid4().hex[:12]
        store.execute("INSERT INTO evaluations VALUES(?,?,?,?,?)", (eid, body.version_id, "running", "{}", now()))
        engine.eval_tasks[eid] = asyncio.create_task(evaluate(eid, body))
        return {"id": eid, "status": "running"}

    app.mount("/", StaticFiles(directory=Path(__file__).parent / "static", html=True), name="ui")
    return app


app = create_app()
