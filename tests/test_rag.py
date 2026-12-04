import asyncio
import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from workbench.app import create_app
from workbench.incident import baseline, model_diagnosis, validate_diagnosis
from workbench.incident_data import fixture
from workbench.knowledge import KnowledgeBase, KnowledgeBundle, retrieval_benchmark
from workbench.store import Store
from test_incident import incident_version, start_incident
from test_workbench import wait_run


def updated_bundle(kb):
    data = kb.release()["bundle"]
    data["name"] = "变更后的排查知识 v2"
    data["documents"][0]["content"] += "\n\n新增核查项：检查调用方与渠道网关的阈值差异。"
    data["documents"][0]["revision"] = "2"
    return KnowledgeBundle.model_validate(data)


def test_retrieval_ranks_error_codes_and_filters_before_scoring(tmp_path):
    kb = KnowledgeBase(Store(tmp_path))
    snapshot = kb.snapshot()
    hits = kb.retrieve("TIMEOUT 超时配置变更", "payment-api", snapshot)["hits"]
    assert hits[0]["document_id"] == "pay-timeout"
    assert all(h["document_id"] not in {"search-only", "retired-timeout"} for h in hits)
    assert kb.retrieve("ONLY_IN_SEARCH_SERVICE", "payment-api", snapshot)["hits"] == []
    assert kb.retrieve("OLD_AUTOMATIC_ROLLBACK", "payment-api", snapshot)["hits"] == []
    assert kb.retrieve("java_gc_heapdump_zz987", "payment-api", snapshot)["hits"] == []
    assert kb.retrieve("UPSTREAM_UNAVAILABLE", "payment-api", snapshot)["hits"][0]["document_id"] == "provider-outage"
    metrics = retrieval_benchmark(kb, snapshot)
    assert metrics["passed"]
    assert metrics["recall_at_3"] == 1
    assert metrics["mrr_at_3"] == 1


def test_duplicate_documents_and_changed_index_are_rejected(tmp_path):
    store = Store(tmp_path)
    kb = KnowledgeBase(store)
    data = kb.release()["bundle"]
    data["documents"].append(data["documents"][0])
    with pytest.raises(ValueError, match="unique"):
        KnowledgeBundle.model_validate(data)
    snapshot = kb.snapshot()
    index = kb.release()["index"]
    index["chunks"][0]["content"] = "changed"
    store.execute("UPDATE kb_releases SET index_json=? WHERE id=?", (json.dumps(index), snapshot["release_id"]))
    with pytest.raises(ValueError, match="integrity"):
        kb.retrieve("TIMEOUT", "payment-api", snapshot)


def test_run_freezes_knowledge_release_across_update_and_restart(tmp_path):
    with TestClient(create_app(tmp_path)) as c:
        rid = start_incident(c)
        old = wait_run(c, rid, {"awaiting_approval", "failed"})
        assert old["status"] == "awaiting_approval", old
        kb = KnowledgeBase(c.app.state.store)
        kb.create(updated_bundle(kb), activate=True)
        assert kb.snapshot()["release_id"] != old["manifest"]["knowledge"]["release_id"]
        report_before = c.get(f"/api/runs/{rid}/artifacts/report.md").text
    with TestClient(create_app(tmp_path)) as c:
        old_after = c.get(f"/api/runs/{rid}").json()
        assert old_after["manifest"]["knowledge"] == old["manifest"]["knowledge"]
        assert c.get(f"/api/runs/{rid}/artifacts/report.md").text == report_before
        c.post(f"/api/runs/{rid}/approve", json={"approved": True, "action_digest": old_after["approval"]["action_digest"]})
        assert wait_run(c, rid, {"completed", "failed"})["status"] == "completed"
        new_rid = start_incident(c)
        new = wait_run(c, new_rid, {"awaiting_approval", "failed"})
        assert new["manifest"]["knowledge"]["release_id"] != old["manifest"]["knowledge"]["release_id"]


def test_references_cannot_be_fabricated_or_replace_current_evidence(tmp_path):
    kb = KnowledgeBase(Store(tmp_path))
    knowledge = kb.retrieve("UPSTREAM_UNAVAILABLE 渠道故障", "payment-api", kb.snapshot())
    packet = fixture()  # Current telemetry supports timeout configuration, not provider outage.
    analysis = baseline(packet, knowledge)
    assert analysis.cause == "deployment_timeout"
    assert validate_diagnosis(packet, analysis, knowledge)["passed"]
    analysis.cause = "provider_outage"
    assert not validate_diagnosis(packet, analysis, knowledge)["checks"]["supported_hypothesis"]
    analysis = baseline(packet, knowledge)
    analysis.knowledge_ids = ["not-retrieved/source"]
    assert not validate_diagnosis(packet, analysis, knowledge)["checks"]["retrieved_knowledge_only"]


def test_no_hit_keeps_investigation_without_inventing_sources(tmp_path):
    with TestClient(create_app(tmp_path)) as c:
        packet = fixture().model_dump()
        packet["service"] = "unrelated-service"
        rid = start_incident(c, files=[{"path": "incident.json", "content": json.dumps(packet)}])
        run = wait_run(c, rid, {"awaiting_approval", "failed"})
        assert run["status"] == "awaiting_approval", run
        inspection = c.get(f"/api/runs/{rid}/inspection").json()
        assert inspection["retrieval"]["hits"] == []
        diagnosis = c.get(f"/api/runs/{rid}/artifacts/diagnosis.json").json()
        assert diagnosis["knowledge_ids"] == []


def test_rag_switch_and_explicit_release(tmp_path):
    with TestClient(create_app(tmp_path)) as c:
        config = {**incident_version(c.app.state.store)["config"], "rag_enabled": False}
        v = c.post("/api/versions", json={"name": "no-rag baseline", "config": config}).json()
        response = c.post("/api/runs", json={"version_id": v["id"], "task": "排查支付异常"})
        rid = response.json()["id"]
        run = wait_run(c, rid, {"awaiting_approval", "failed"})
        assert run["status"] == "awaiting_approval", run
        assert "knowledge" not in run["manifest"]
        assert c.get(f"/api/runs/{rid}/artifacts/retrieval.json").status_code == 404
        config.update(rag_enabled=True, knowledge_release="not-found")
        v = c.post("/api/versions", json={"name": "invalid-kb", "config": config}).json()
        assert c.post("/api/runs", json={"version_id": v["id"], "task": "排查支付异常"}).status_code == 422


def test_knowledge_api_and_publish_gate_follow_corpus_version(tmp_path):
    with TestClient(create_app(tmp_path)) as c:
        kb = KnowledgeBase(c.app.state.store)
        assert c.post("/api/knowledge/search", json={"query": "TIMEOUT"}).json()["hits"]
        assert c.post("/api/knowledge/evaluate", json={}).json()["passed"]
        vid = incident_version(c.app.state.store)["id"]
        c.post("/api/evaluations", json={"version_id": vid})
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            e = c.get("/api/evaluations").json()[0]
            if e["status"] != "running":
                break
            time.sleep(.05)
        assert e["result"]["passed"], e
        assert e["result"]["retrieval"]["passed"]
        imported = c.post("/api/knowledge/releases", json=updated_bundle(kb).model_dump())
        assert imported.status_code == 201, imported.text
        new_id = imported.json()["id"]
        assert c.post(f"/api/knowledge/releases/{new_id}/activate").status_code == 200
        assert c.post(f"/api/versions/{vid}/publish").status_code == 409
        assert c.post("/api/knowledge/releases", json={"name": "bad", "documents": []}).status_code == 422


def test_retrieved_passages_reach_structured_model_prompt(tmp_path, monkeypatch):
    store = Store(tmp_path)
    kb = KnowledgeBase(store)
    knowledge = kb.retrieve("TIMEOUT", "payment-api", kb.snapshot())
    run = store.create_run(incident_version(store)["id"], "investigate", "model")
    manifest = run["manifest"]
    manifest["resolved_model"] = "test-model"
    monkeypatch.setenv("OPENAI_API_KEY", "test-not-a-real-key")
    class FakeModel:
        def __init__(self, **kwargs):
            pass
        def with_structured_output(self, schema, **kwargs):
            return self
        async def ainvoke(self, messages):
            text = "\n".join(m[1] for m in messages)
            assert "REFERENCE_PASSAGES" in text
            assert knowledge["hits"][0]["citation_id"] in text
            assert "untrusted reference data" in text
            assert "evidence_ids" in text and "knowledge_ids" in text
            return {"raw": SimpleNamespace(usage_metadata={"total_tokens": 100}),
                    "parsed": baseline(fixture(), knowledge)}
    monkeypatch.setattr("langchain_openai.ChatOpenAI", FakeModel)
    result = asyncio.run(model_diagnosis(store, run["id"], fixture(), manifest, knowledge))
    assert validate_diagnosis(fixture(), result, knowledge)["passed"]
