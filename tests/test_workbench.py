import asyncio
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from workbench.app import create_app
from workbench.engine import workspace_path


def wait_run(client, rid, states, timeout=15):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        run = client.get(f"/api/runs/{rid}").json()
        if run["status"] in states:
            return run
        time.sleep(.05)
    raise AssertionError(run)


def start(client, **kwargs):
    version = next(v for v in client.get("/api/versions").json() if v["config"]["preset"] == "research")
    response = client.post("/api/runs", json={"version_id": version["id"], "task": "测试研究报告", **kwargs})
    assert response.status_code == 201, response.text
    return response.json()


def test_approval_persistence_and_sse_cursor(tmp_path):
    with TestClient(create_app(tmp_path)) as client:
        run = start(client)
        rid = run["id"]
        wait_run(client, rid, {"awaiting_approval"})
        assert client.get(f"/api/runs/{rid}/artifacts").json() == []
        events = client.get(f"/api/runs/{rid}/events").json()
        assert any(e["kind"] == "approval" for e in events)
        cursor = events[-1]["id"]
    # Reopen the app with the same business DB and graph checkpoints.
    with TestClient(create_app(tmp_path)) as client:
        assert client.get(f"/api/runs/{rid}").json()["status"] == "awaiting_approval"
        assert client.post(f"/api/runs/{rid}/approve", json={"approved": True}).status_code == 200
        wait_run(client, rid, {"completed"})
        report = client.get(f"/api/runs/{rid}/artifacts/report.md")
        assert report.status_code == 200
        assert "确定性演示" in report.text
        events = client.get(f"/api/runs/{rid}/events").json()
        assert sum(e["kind"] == "step" and e["payload"]["node"] == "collect" for e in events) == 1
        streamed = client.get(f"/api/runs/{rid}/stream", headers={"Last-Event-ID": str(cursor)}).text
        assert f"id: {cursor}\n" not in streamed
        assert "event: settled" in streamed


def test_rejection_prevents_artifact(tmp_path):
    with TestClient(create_app(tmp_path)) as client:
        run = start(client)
        wait_run(client, run["id"], {"awaiting_approval"})
        client.post(f"/api/runs/{run['id']}/approve", json={"approved": False})
        wait_run(client, run["id"], {"rejected"})
        assert not client.get(f"/api/runs/{run['id']}/artifacts").json()


def test_cancel_resume_and_publish_gate(tmp_path):
    with TestClient(create_app(tmp_path)) as client:
        run = start(client)
        assert client.post(f"/api/versions/{run['version_id']}/publish").status_code == 409
        assert client.post(f"/api/runs/{run['id']}/cancel").status_code == 200
        assert client.post(f"/api/runs/{run['id']}/resume").status_code == 200
        wait_run(client, run["id"], {"awaiting_approval"})
        client.post(f"/api/runs/{run['id']}/approve", json={"approved": True})
        wait_run(client, run["id"], {"completed"})
        client.post("/api/evaluations", json={"version_id": run["version_id"]})
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            evaluation = client.get("/api/evaluations").json()[0]
            if evaluation["status"] != "running":
                break
            time.sleep(.1)
        assert evaluation["result"]["passed"], evaluation
        release = client.post(f"/api/versions/{run['version_id']}/publish")
        assert release.status_code == 200
        assert release.json()["gate_scope"] == "demo"


def test_workspace_and_validation(tmp_path):
    with pytest.raises(ValueError):
        workspace_path(tmp_path, "../outside.txt")
    with TestClient(create_app(tmp_path)) as client:
        assert client.post("/api/runs", json={"version_id": "missing", "task": "x"}).status_code == 404
        assert client.post("/api/versions", json={"name": "bad", "config": {"prompt": "x", "max_steps": 0}}).status_code == 422
        assert client.post("/api/runs", json={}, headers={"Origin": "https://evil.example"}).status_code == 403


def test_missing_key_is_visible_failure(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with TestClient(create_app(tmp_path)) as client:
        run = start(client, mode="model")
        failed = wait_run(client, run["id"], {"failed"})
        assert "OPENAI_API_KEY" in failed["error"]


def test_real_deepagents_tool_and_approval(tmp_path, monkeypatch):
    """Exercise the actual Deep Agents graph with a fake model, not a fake engine."""
    from langchain_core.language_models.chat_models import BaseChatModel
    from langchain_core.messages import AIMessage, ToolMessage
    from langchain_core.outputs import ChatGeneration, ChatResult

    class FakeModel(BaseChatModel):
        @property
        def _llm_type(self):
            return "test-model"

        def bind_tools(self, tools, **kwargs):
            return self

        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            if any(isinstance(m, ToolMessage) for m in messages):
                msg = AIMessage(content="完成，报告已保存。")
            else:
                msg = AIMessage(content="", tool_calls=[{"name": "write_file", "args": {"file_path": "/report.md", "content": "# Test\nSource: https://github.com/langchain-ai/deepagents"}, "id": "write-1", "type": "tool_call"}])
            return ChatResult(generations=[ChatGeneration(message=msg)])

    monkeypatch.setenv("OPENAI_API_KEY", "test-not-a-real-key")
    monkeypatch.setenv("WORKBENCH_MODEL", "test-model")
    monkeypatch.delenv("WORKBENCH_MCP_CONFIG", raising=False)
    monkeypatch.setattr("langchain_openai.ChatOpenAI", lambda **kwargs: FakeModel())
    with TestClient(create_app(tmp_path)) as client:
        run = start(client, mode="model")
        state = wait_run(client, run["id"], {"awaiting_approval", "failed"})
        assert state["status"] == "awaiting_approval", state
        assert state["approval"]["action_requests"][0]["name"] == "write_file"
        assert not client.get(f"/api/runs/{run['id']}/artifacts").json()
        client.post(f"/api/runs/{run['id']}/approve", json={"approved": True})
        state = wait_run(client, run["id"], {"completed", "failed"})
        assert state["status"] == "completed", state
        assert client.get(f"/api/runs/{run['id']}/artifacts/report.md").status_code == 200
