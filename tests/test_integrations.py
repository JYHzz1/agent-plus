import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from workbench.app import create_app


def test_real_mcp_stdio_server():
    from langchain_mcp_adapters.client import MultiServerMCPClient

    async def check():
        client = MultiServerMCPClient({"references": {"transport": "stdio", "command": sys.executable,
            "args": [str(Path(__file__).resolve().parents[1] / "examples/reference_mcp.py")]}})
        tools = await client.get_tools()
        assert len(tools) == 1
        result = await tools[0].ainvoke({"query": "LangGraph"})
        assert "langchain-ai/langgraph" in str(result)
    asyncio.run(check())


def test_memory_and_input_contract(tmp_path):
    with TestClient(create_app(tmp_path)) as c:
        assert c.put("/api/memory/research", json={"content": "报告使用中文。"}).status_code == 200
        assert c.get("/api/memory/research").json()["content"] == "报告使用中文。"
        vid = next(v["id"] for v in c.get("/api/versions").json() if v["config"]["preset"] == "research")
        response = c.post("/api/runs", json={"version_id": vid, "task": "分析输入", "files": [{"path": "sample.csv", "content": "name,value\na,3"}]})
        assert response.status_code == 201
        rid = response.json()["id"]
        assert (tmp_path / "workspaces" / rid / "inputs" / "sample.csv").read_text() == "name,value\na,3"
        assert c.post("/api/runs", json={"version_id": vid, "task": "x", "files": [{"path": "../escape", "content": "x"}]}).status_code == 400


def test_opensandbox_adapter_cleanup(monkeypatch):
    """Verify SDK call shape and cleanup without claiming a live container test."""
    from workbench.sandbox import run_python
    fake = SimpleNamespace(files=SimpleNamespace(write_files=AsyncMock()),
                           commands=SimpleNamespace(run=AsyncMock(return_value=SimpleNamespace(
                               logs=SimpleNamespace(stdout=[SimpleNamespace(text="4")], stderr=[]), exit_code=0))),
                           destroy=AsyncMock())
    create = AsyncMock(return_value=fake)
    monkeypatch.setenv("OPENSANDBOX_DOMAIN", "localhost:8080")
    monkeypatch.setattr("opensandbox.Sandbox.create", create)
    result = asyncio.run(run_python("print(2 + 2)"))
    assert result["stdout"] == "4"
    assert create.call_args.kwargs["network_policy"].default_action == "deny"
    fake.destroy.assert_awaited_once()
    fake.commands.run.side_effect = RuntimeError("test failure")
    with pytest.raises(RuntimeError):
        asyncio.run(run_python("raise Exception()"))
    assert fake.destroy.await_count == 2
