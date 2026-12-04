import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from workbench.app import create_app
from workbench.incident import Diagnosis, baseline, fulfill_ticket, record_approval, validate_diagnosis
from workbench.incident_data import fixture
from workbench.runtime import ProcessLock, RuntimeViolation, charge, digest
from workbench.store import Store
from workbench.tickets import TicketService
from test_workbench import wait_run


def incident_version(store):
    return next(v for v in store.versions() if v["config"]["preset"] == "incident")


def start_incident(client, **kwargs):
    vid = next(v["id"] for v in client.get("/api/versions").json() if v["config"]["preset"] == "incident")
    response = client.post("/api/runs", json={"version_id": vid, "task": "调查支付成功率下降，审批后创建工单。", **kwargs})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def test_incident_review_and_verified_outcome(tmp_path):
    with TestClient(create_app(tmp_path)) as c:
        rid = start_incident(c)
        run = wait_run(c, rid, {"awaiting_approval", "failed"})
        assert run["status"] == "awaiting_approval", run
        assert run["validation"]["passed"]
        assert c.get("/api/tickets").json() == []
        approved_payload = run["approval"]["payload"]
        assert c.post(f"/api/runs/{rid}/approve", json={"approved": True, "action_digest": "wrong"}).status_code == 409
        response = c.post(f"/api/runs/{rid}/approve", json={"approved": True, "action_digest": run["approval"]["action_digest"]})
        assert response.status_code == 200, response.text
        run = wait_run(c, rid, {"completed", "failed"})
        assert run["status"] == "completed", run
        tickets = c.get("/api/tickets").json()
        assert len(tickets) == 1
        assert tickets[0]["payload"] == approved_payload
        assert run["ticket"]["verified"]
        inspection = c.get(f"/api/runs/{rid}/inspection").json()
        assert inspection["operations"][0]["authorization"][0]["actor"] == "local-operator"
        assert inspection["budget"]["used_steps"] == 6
        assert c.get(f"/api/runs/{rid}/artifacts/ticket.json").status_code == 200


def test_incident_rejection_is_not_completion(tmp_path):
    with TestClient(create_app(tmp_path)) as c:
        rid = start_incident(c)
        run = wait_run(c, rid, {"awaiting_approval"})
        c.post(f"/api/runs/{rid}/approve", json={"approved": False, "action_digest": run["approval"]["action_digest"]})
        assert wait_run(c, rid, {"rejected", "failed"})["status"] == "rejected"
        assert c.get("/api/tickets").json() == []


def test_approval_waits_for_previous_worker_cleanup(tmp_path):
    with TestClient(create_app(tmp_path)) as c:
        engine = c.app.state.engine
        execute = engine.execute

        async def delayed_cleanup(rid, decision=None):
            await execute(rid, decision)
            if engine.store.run(rid)["status"] == "awaiting_approval":
                await asyncio.sleep(.3)

        engine.execute = delayed_cleanup
        rid = start_incident(c)
        run = wait_run(c, rid, {"awaiting_approval"})
        assert not engine.tasks[rid].done()
        response = c.post(f"/api/runs/{rid}/approve", json={"approved": False,
                          "action_digest": run["approval"]["action_digest"]})
        assert response.status_code == 200, response.text
        assert wait_run(c, rid, {"rejected", "failed"})["status"] == "rejected"


@pytest.mark.parametrize("point", ["before_create", "after_receiver_commit", "after_ledger_commit"])
def test_real_process_crash_does_not_duplicate_ticket(tmp_path, point):
    store = Store(tmp_path)
    run = store.create_run(incident_version(store)["id"], "调查支付故障", "demo")
    command = [sys.executable, str(Path(__file__).with_name("crash_worker.py")), str(tmp_path), run["id"]]
    env = {**os.environ, "WORKBENCH_ENABLE_FAULTS": "1", "WORKBENCH_FAULT_POINT": point}
    killed = subprocess.run(command, env=env, capture_output=True, text=True, timeout=60)
    assert killed.returncode == 86, killed.stdout + killed.stderr
    service = TicketService(tmp_path)
    assert len(service.list()) == (0 if point == "before_create" else 1)
    recovered = subprocess.run(command, env={**env, "WORKBENCH_ENABLE_FAULTS": "0"}, capture_output=True, text=True, timeout=60)
    assert recovered.returncode == 0, recovered.stdout + recovered.stderr
    assert store.run(run["id"])["status"] == "completed", recovered.stdout
    assert len(service.list()) == 1
    assert store.run(run["id"])["ticket"]["id"] == service.list()[0]["id"]


def test_approval_survives_crash_before_resume(tmp_path):
    with TestClient(create_app(tmp_path)) as c:
        rid = start_incident(c)
        run = wait_run(c, rid, {"awaiting_approval"})
        record_approval(c.app.state.store, rid, True, run["approval"]["action_digest"])
        c.app.state.store.update_run(rid, status="queued")
    with TestClient(create_app(tmp_path)) as c:
        assert wait_run(c, rid, {"completed", "failed"})["status"] == "completed"
        assert len(c.get("/api/tickets").json()) == 1


def test_expired_approval_blocks_new_write_but_allows_reconciliation(tmp_path):
    with TestClient(create_app(tmp_path)) as c:
        rid = start_incident(c)
        r = wait_run(c, rid, {"awaiting_approval"})
        store = c.app.state.store
        payload = r["approval"]["payload"]
        record_approval(store, rid, True, r["approval"]["action_digest"], ttl=-1)
        service = TicketService(tmp_path)
        with pytest.raises(RuntimeViolation, match="expired"):
            fulfill_ticket(store, rid, payload, service)
        assert not service.list()
        service.create("incident-ticket-" + rid, digest(payload), payload)
        assert fulfill_ticket(store, rid, payload, service)["id"] == service.list()[0]["id"]
        with pytest.raises(RuntimeViolation, match="parameters"):
            fulfill_ticket(store, rid, {**payload, "owner": "different"}, service)


def test_budget_and_dependency_changes_cannot_be_bypassed_by_resume(tmp_path):
    with TestClient(create_app(tmp_path)) as c:
        rid = start_incident(c)
        run = wait_run(c, rid, {"awaiting_approval"})
        store = c.app.state.store
        deadline = run["deadline"]
        store.execute("UPDATE runs SET used_steps=40 WHERE id=?", (rid,))
        c.post(f"/api/runs/{rid}/approve", json={"approved": True, "action_digest": run["approval"]["action_digest"]})
        failed = wait_run(c, rid, {"failed"})
        assert "budget" in failed["error"]
        c.post(f"/api/runs/{rid}/resume")
        assert wait_run(c, rid, {"failed"})["deadline"] == deadline
        assert not c.get("/api/tickets").json()
        manifest = run["manifest"]
        manifest["runtime"] = "old-code"
        store.update_run(rid, manifest=manifest)
        c.post(f"/api/runs/{rid}/resume")
        assert "dependencies changed" in wait_run(c, rid, {"failed"})["error"]


def test_token_reservation_is_persistent(tmp_path):
    store = Store(tmp_path)
    rid = store.create_run(incident_version(store)["id"], "budget", "demo")["id"]
    charge(store, rid, calls=1, tokens=39999)
    with pytest.raises(RuntimeViolation, match="reserved_tokens"):
        charge(Store(tmp_path), rid, tokens=2)
    assert store.run(rid)["model_calls"] == 1
    assert store.run(rid)["reserved_tokens"] == 39999


def test_expired_approval_can_be_renewed_after_resume(tmp_path):
    with TestClient(create_app(tmp_path)) as c:
        rid = start_incident(c)
        r = wait_run(c, rid, {"awaiting_approval"})
        store = c.app.state.store
        record_approval(store, rid, True, r["approval"]["action_digest"], ttl=-1)
        c.portal.call(c.app.state.engine.launch, rid, True)
        failed = wait_run(c, rid, {"failed"})
        assert "expired" in failed["error"]
        assert failed["approval"]["action_digest"] == r["approval"]["action_digest"]
        response = c.post(f"/api/runs/{rid}/approve", json={"approved": True, "action_digest": r["approval"]["action_digest"]})
        assert response.status_code == 200, response.text
        assert wait_run(c, rid, {"completed", "failed"})["status"] == "completed"


def test_read_only_mcp_evidence_connector(tmp_path, monkeypatch):
    config = tmp_path / "mcp.json"
    config.write_text(json.dumps({"evidence": {"transport": "stdio", "command": sys.executable,
        "args": [str(Path(__file__).resolve().parents[1] / "examples" / "incident_mcp.py")]}}), encoding="utf-8")
    monkeypatch.setenv("WORKBENCH_INCIDENT_MCP_CONFIG", str(config))
    with TestClient(create_app(tmp_path)) as c:
        rid = start_incident(c)
        run = wait_run(c, rid, {"awaiting_approval", "failed"}, timeout=30)
        assert run["status"] == "awaiting_approval", run
        assert run["validation"]["passed"]


def test_validator_rejects_fabricated_and_overconfident_claims():
    packet = fixture("unknown")
    analysis = baseline(packet)
    assert validate_diagnosis(packet, analysis)["passed"]
    analysis.cause = "deployment_timeout"
    assert not validate_diagnosis(packet, analysis)["passed"]
    analysis = baseline(fixture())
    analysis.evidence_ids.append("fabricated")
    assert not validate_diagnosis(fixture(), analysis)["passed"]
    with pytest.raises(ValueError):
        Diagnosis.model_validate({**analysis.model_dump(), "certainty": "confirmed"})


def test_incident_suite_has_holdout_and_never_creates_tickets(tmp_path):
    with TestClient(create_app(tmp_path)) as c:
        vid = incident_version(c.app.state.store)["id"]
        c.post("/api/evaluations", json={"version_id": vid, "mode": "demo"})
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            e = c.get("/api/evaluations").json()[0]
            if e["status"] != "running":
                break
            time.sleep(.05)
        assert e["result"]["passed"], e
        assert len(e["result"]["cases"]) == 6
        assert sum(x["split"] == "holdout" for x in e["result"]["cases"]) == 4
        assert c.get("/api/tickets").json() == []
        assert c.post(f"/api/versions/{vid}/publish").json()["gate_scope"] == "incident-demo"


def test_single_process_ownership(tmp_path):
    lock = ProcessLock(tmp_path / "worker.lock")
    lock.acquire()
    try:
        with pytest.raises(RuntimeError, match="active"):
            ProcessLock(tmp_path / "worker.lock").acquire()
    finally:
        lock.release()
    other = ProcessLock(tmp_path / "worker.lock")
    other.acquire()
    other.release()


def test_incident_input_contract_and_forced_approval(tmp_path):
    with TestClient(create_app(tmp_path)) as c:
        vid = incident_version(c.app.state.store)["id"]
        base = {"version_id": vid, "task": "investigate", "files": [{"path": "incident.json", "content": "{}"}]}
        assert c.post("/api/runs", json=base).status_code == 422
        config = {**incident_version(c.app.state.store)["config"], "approval_required": False}
        new = c.post("/api/versions", json={"name": "Approval cannot be bypassed", "config": config}).json()
        response = c.post("/api/runs", json={"version_id": new["id"], "task": "investigate"})
        rid = response.json()["id"]
        assert wait_run(c, rid, {"awaiting_approval", "failed"})["status"] == "awaiting_approval"
        assert c.get("/api/tickets").json() == []


def test_manifest_preserves_skill_and_resolved_model(tmp_path, monkeypatch):
    monkeypatch.setenv("WORKBENCH_MODEL", "original-model")
    store = Store(tmp_path)
    rid = store.create_run(incident_version(store)["id"], "snapshot", "demo")["id"]
    original = store.run(rid)["manifest"]
    monkeypatch.setenv("WORKBENCH_MODEL", "new-model")
    from workbench.runtime import validate_manifest
    validate_manifest(original)
    assert store.run(rid)["manifest"]["resolved_model"] == "original-model"
    assert digest(original["skill"]) == original["skill_hash"]


def test_receiver_enforces_payload_contract(tmp_path):
    service = TicketService(tmp_path)
    payload = {"title": "one"}
    first = service.create("operation", digest(payload), payload)
    assert service.create("operation", digest(payload), payload)["id"] == first["id"]
    with pytest.raises(ValueError, match="different parameters"):
        service.create("operation", digest({"title": "two"}), {"title": "two"})
    with pytest.raises(ValueError, match="hash mismatch"):
        service.create("new-operation", "wrong-hash", payload)


def test_model_path_uses_structured_output_and_reserves_before_call(tmp_path, monkeypatch):
    from workbench.incident import model_diagnosis
    store = Store(tmp_path)
    rid = store.create_run(incident_version(store)["id"], "model", "model")["id"]
    manifest = store.run(rid)["manifest"]
    manifest["resolved_model"] = "test-model"
    monkeypatch.setenv("OPENAI_API_KEY", "test-not-a-secret")
    class FakeModel:
        def __init__(self, **kwargs):
            assert kwargs["max_retries"] == 0
        def with_structured_output(self, schema, **kwargs):
            return self
        async def ainvoke(self, messages):
            assert store.run(rid)["model_calls"] == 1
            assert store.run(rid)["reserved_tokens"] > 0
            return {"raw": SimpleNamespace(usage_metadata={"total_tokens": 50}), "parsed": baseline(fixture())}
    monkeypatch.setattr("langchain_openai.ChatOpenAI", FakeModel)
    diagnosis = asyncio.run(model_diagnosis(store, rid, fixture(), manifest))
    assert diagnosis.cause == "deployment_timeout"
    assert store.run(rid)["tokens"] == 50
