"""Small, immutable BM25 knowledge releases for evidence-first incident RAG.

No embeddings, vector database, or enterprise ACL are implied. Scope filtering is
applied before scoring; knowledge is reference material, never current telemetry.
"""
import json
import math
import re
from collections import Counter, defaultdict
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .runtime import canonical, digest
from .store import now

INDEX_VERSION = "bm25-zh-bigram-v1"


class KnowledgeDocument(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,59}$")
    title: str = Field(min_length=1, max_length=160)
    kind: str = Field(pattern=r"^(runbook|postmortem|service-guide)$")
    services: list[str] = Field(min_length=1, max_length=10)
    revision: str = Field(min_length=1, max_length=60)
    status: str = Field(default="active", pattern=r"^(active|retired)$")
    content: str = Field(min_length=1, max_length=24000)


class KnowledgeBundle(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=100)
    documents: list[KnowledgeDocument] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def limits(self):
        if len({d.id for d in self.documents}) != len(self.documents):
            raise ValueError("Document IDs must be unique")
        if len(self.model_dump_json().encode()) > 500000:
            raise ValueError("Knowledge bundle exceeds 500KB")
        return self


def tokens(text):
    result = []
    for word in re.findall(r"[a-zA-Z0-9_./-]+|[\u4e00-\u9fff]+", text.lower()):
        if re.fullmatch(r"[\u4e00-\u9fff]+", word):
            result.extend(word[i:i+2] for i in range(max(1, len(word)-1)))
        else:
            result.append(word)
    return result


def build_index(bundle):
    chunks = []
    for document in bundle.documents:
        heading = document.title
        number = 0
        for paragraph in re.split(r"\n\s*\n", document.content.strip()):
            lines = paragraph.splitlines()
            if lines and lines[0].startswith("#"):
                heading = lines[0].lstrip("# ")
            for offset in range(0, len(paragraph), 800):
                content = paragraph[offset:offset+800]
                number += 1
                chunks.append({"id": f"{document.id}:{number}", "document_id": document.id,
                    "title": document.title, "heading": heading, "kind": document.kind,
                    "services": document.services, "status": document.status,
                    "revision": document.revision, "content": content, "content_hash": digest(content),
                    "terms": dict(Counter(tokens(document.title + " " + heading + " " + content)))})
    return {"version": INDEX_VERSION, "chunks": chunks}


class KnowledgeBase:
    def __init__(self, store):
        self.store = store
        with store.connect() as c:
            c.executescript("""
            CREATE TABLE IF NOT EXISTS kb_releases(
              id TEXT PRIMARY KEY, name TEXT NOT NULL, bundle TEXT NOT NULL,
              index_json TEXT NOT NULL, created TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS kb_settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
            """)
        if not store.query("SELECT id FROM kb_releases LIMIT 1"):
            source = Path(__file__).parent / "knowledge" / "payment.json"
            self.create(KnowledgeBundle.model_validate_json(source.read_text(encoding="utf-8")), activate=True)

    def create(self, bundle, activate=False):
        index = build_index(bundle)
        rid = "kb-" + digest({"bundle": bundle.model_dump(), "index": INDEX_VERSION})[:20]
        with self.store.connect() as c:
            c.execute("INSERT OR IGNORE INTO kb_releases VALUES(?,?,?,?,?)",
                      (rid, bundle.name, canonical(bundle.model_dump()), canonical(index), now()))
            if activate:
                c.execute("INSERT OR REPLACE INTO kb_settings VALUES('active',?)", (rid,))
        return self.release(rid)

    def release(self, rid=None):
        if not rid:
            row = self.store.query("SELECT value FROM kb_settings WHERE key='active'")
            rid = row[0]["value"] if row else ""
        rows = self.store.query("SELECT * FROM kb_releases WHERE id=?", (rid,))
        if not rows:
            raise ValueError("Knowledge release not found")
        row = rows[0]
        row["bundle"] = json.loads(row["bundle"])
        row["index"] = json.loads(row.pop("index_json"))
        return row

    def snapshot(self, rid=None):
        release = self.release(rid)
        return {"release_id": release["id"], "index_version": release["index"]["version"],
                "index_hash": digest(release["index"]), "name": release["name"]}

    def activate(self, rid):
        self.release(rid)
        self.store.execute("INSERT OR REPLACE INTO kb_settings VALUES('active',?)", (rid,))
        return self.snapshot(rid)

    def list(self):
        active = self.snapshot()["release_id"]
        return [{**r, "active": r["id"] == active} for r in
                self.store.query("SELECT id,name,created FROM kb_releases ORDER BY created DESC")]

    def retrieve(self, query, service, snapshot, top_k=3):
        release = self.release(snapshot["release_id"])
        if digest(release["index"]) != snapshot["index_hash"] or release["index"]["version"] != INDEX_VERSION:
            raise ValueError("Knowledge index integrity/version mismatch")
        eligible = [c for c in release["index"]["chunks"] if c["status"] == "active"
                    and (service in c["services"] or "*" in c["services"])]
        # Build postings only over eligible chunks: other services cannot affect ranking.
        postings = defaultdict(list)
        lengths = []
        for i, chunk in enumerate(eligible):
            lengths.append(sum(chunk["terms"].values()))
            for term, tf in chunk["terms"].items():
                postings[term].append((i, tf))
        avg = sum(lengths) / len(lengths) if lengths else 1
        scores = defaultdict(float)
        for term in set(tokens(query)):
            matches = postings.get(term, [])
            idf = math.log(1 + (len(eligible)-len(matches)+.5) / (len(matches)+.5))
            for i, tf in matches:
                scores[i] += idf * tf * 2.2 / (tf + 1.2 * (.25 + .75 * lengths[i] / avg))
        ranked = sorted(scores, key=lambda i: (-scores[i], eligible[i]["id"]))[:top_k]
        hits = []
        for i in ranked:
            c = {k: v for k, v in eligible[i].items() if k != "terms"}
            c.update(citation_id=f"{release['id']}/{c['id']}", score=round(scores[i], 6))
            hits.append(c)
        return {"snapshot": snapshot, "query": query, "service": service, "retriever": INDEX_VERSION,
                "hits": hits, "empty_reason": None if hits else "No eligible lexical match; continue from current evidence without knowledge claims"}


def incident_query(packet, task):
    observations = []
    for evidence in packet.evidence:
        if evidence.kind in {"logs", "provider"}:
            observations.extend([evidence.summary, canonical(evidence.data)])
        if evidence.kind == "deployment" and evidence.data.get("timeout_after_ms") != evidence.data.get("timeout_before_ms"):
            observations.append("timeout 超时配置变更")
    return (task[:1000] + " " + " ".join(observations))[:2400]


def retrieval_benchmark(kb, snapshot):
    """Synthetic query relevance set, isolated from model generation and gold diagnoses."""
    cases = [
        ("TIMEOUT 超时配置变更", "payment-api", {"pay-timeout"}),
        ("UPSTREAM_UNAVAILABLE 渠道不可用", "payment-api", {"provider-outage"}),
        ("渠道健康探针冲突 证据不足", "payment-api", {"conflicting-probes"}),
        ("java_gc_heapdump_zz987", "payment-api", set()),
        ("ONLY_IN_SEARCH_SERVICE", "payment-api", set()),
    ]
    results = []
    for query, service, relevant in cases:
        hits = kb.retrieve(query, service, snapshot)["hits"]
        ids = [h["document_id"] for h in hits]
        found = relevant.intersection(ids)
        rank = next((i+1 for i, doc in enumerate(ids) if doc in relevant), None)
        results.append({"query": query, "relevant_documents": sorted(relevant), "returned_documents": ids,
                        "recall_at_3": len(found)/len(relevant) if relevant else None,
                        "reciprocal_rank": 1/rank if rank else 0,
                        "passed": bool(found) if relevant else not hits})
    answerable = [r for r in results if r["recall_at_3"] is not None]
    return {"scope": "synthetic payment corpus relevance checks; not LLM accuracy or universal generalization",
            "snapshot": snapshot, "cases": results, "passed": all(r["passed"] for r in results),
            "recall_at_3": sum(r["recall_at_3"] for r in answerable)/len(answerable),
            "mrr_at_3": sum(r["reciprocal_rank"] for r in answerable)/len(answerable)}
