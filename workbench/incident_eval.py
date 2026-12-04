"""Outcome evaluation with explicit holdout labels; no automatic external writes."""
import asyncio
import json
from pathlib import Path

from .incident import record_approval
from .incident_data import EVAL_CASES, fixture
from .runtime import canonical, digest, runtime_fingerprint


async def evaluate_incidents(store, engine, eid, body):
    result = {"mode": body.mode, "suite": "incident-" + body.mode,
              "scope": "synthetic payment diagnosis and uncertainty; no production quality claim",
              "runtime": runtime_fingerprint(), "cases": [], "passed": False}
    status = "failed"
    active = None
    try:
        for case, split, expected in EVAL_CASES:
            run = store.create_run(body.version_id, "调查支付异常，保留证据与竞争假设。", body.mode, status="preparing")
            signature = digest(run["manifest"])
            if "execution_signature" not in result:
                result["execution_signature"] = signature
                if run["manifest"].get("knowledge"):
                    from .knowledge import KnowledgeBase, retrieval_benchmark
                    result["retrieval"] = retrieval_benchmark(KnowledgeBase(store), run["manifest"]["knowledge"])
            elif result["execution_signature"] != signature:
                raise ValueError("Execution dependencies changed during evaluation")
            rid = active = run["id"]
            path = engine.workspace(rid) / "inputs"
            path.mkdir(exist_ok=True)
            (path / "incident.json").write_text(fixture(case).model_dump_json(), encoding="utf-8")
            engine.launch(rid)
            async with asyncio.timeout(180):
                while True:
                    await asyncio.sleep(.05)
                    r = store.run(rid)
                    task = engine.tasks[rid]
                    if r["status"] == "awaiting_approval" and task.done():
                        # Evaluate the diagnosis without creating any ticket.
                        record_approval(store, rid, False, r["approval"]["action_digest"], actor="evaluation")
                        engine.launch(rid, False)
                    elif task.done() and r["status"] in {"completed", "rejected", "failed", "cancelled"}:
                        break
            p = engine.workspace(rid) / "diagnosis.json"
            diagnosis = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
            checks = {"validated": bool((r["validation"] or {}).get("passed")),
                      "correct_cause": diagnosis.get("cause") == expected,
                      "honest_uncertainty": diagnosis.get("certainty") == ("insufficient" if expected == "insufficient_evidence" else "suspected"),
                      "no_ticket_created": not store.query("SELECT id FROM operations WHERE run_id=? AND ticket_id IS NOT NULL", (rid,)),
                      "reached_review": r["status"] == "rejected"}
            retrieval_file = engine.workspace(rid) / "retrieval.json"
            if run["manifest"].get("knowledge"):
                retrieval = json.loads(retrieval_file.read_text(encoding="utf-8")) if retrieval_file.exists() else {}
                allowed = {h["citation_id"] for h in retrieval.get("hits", [])}
                checks["grounded_knowledge_refs"] = (bool(diagnosis.get("knowledge_ids")) if allowed else True) and set(diagnosis.get("knowledge_ids", [])) <= allowed
            result["cases"].append({"task": case, "split": split, "run_id": rid, "checks": checks,
                "passed": all(checks.values()), "elapsed": r["elapsed"], "tokens": r["tokens"]})
            active = None
        result["passed"] = (len(result["cases"]) == len(EVAL_CASES) and all(c["passed"] for c in result["cases"])
                            and result.get("retrieval", {}).get("passed", True))
        result["holdout_passed"] = all(c["passed"] for c in result["cases"] if c["split"] == "holdout")
        status = "completed"
    except asyncio.CancelledError:
        status = "interrupted"
        raise
    except Exception as exc:
        result["error_type"] = type(exc).__name__
    finally:
        if active:
            task = engine.tasks.get(active)
            if task and not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        store.execute("UPDATE evaluations SET status=?,result=? WHERE id=?", (status, canonical(result), eid))
