"""Execution manifests, persistent cumulative budgets, and single-process ownership."""
import hashlib
import importlib.metadata
import json
import os
import platform
import time
from pathlib import Path


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


class RuntimeViolation(ValueError):
    pass


def runtime_fingerprint():
    root = Path(__file__).parent
    code = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(root.glob("*.py"))}
    packages = {}
    for name in ("deepagents", "langgraph", "langgraph-checkpoint-sqlite", "langchain-openai", "pydantic"):
        packages[name] = importlib.metadata.version(name)
    lock = root.parent / "uv.lock"
    return digest({"code": code, "packages": packages, "python": platform.python_version(),
                   "lock": hashlib.sha256(lock.read_bytes()).hexdigest() if lock.exists() else None})


LOADED_RUNTIME = runtime_fingerprint()


def make_manifest(config, mode, skill):
    if runtime_fingerprint() != LOADED_RUNTIME:
        raise RuntimeViolation("Worker files changed; restart the application before submitting or resuming")
    mcp = os.getenv("WORKBENCH_MCP_CONFIG")
    incident_mcp = os.getenv("WORKBENCH_INCIDENT_MCP_CONFIG")
    return {"schema": 1, "runtime": LOADED_RUNTIME, "config": config,
            "mode": mode, "skill": skill, "skill_hash": digest(skill),
            "resolved_model": config.get("model") or os.getenv("WORKBENCH_MODEL", ""),
            # Only fingerprints, never credentials or server configuration contents.
            "environment_hash": digest({"base_url": os.getenv("OPENAI_BASE_URL", ""),
                "mcp": Path(mcp).read_text(encoding="utf-8") if mcp else "",
                "incident_mcp": Path(incident_mcp).read_text(encoding="utf-8") if incident_mcp else "",
                "sandbox": [os.getenv(k, "") for k in ("OPENSANDBOX_DOMAIN", "OPENSANDBOX_IMAGE", "OPENSANDBOX_PROTOCOL")]})}


def validate_manifest(manifest):
    current = make_manifest(manifest["config"], manifest["mode"], manifest["skill"])
    if current["runtime"] != manifest["runtime"] or current["environment_hash"] != manifest["environment_hash"]:
        raise RuntimeViolation("Execution dependencies changed; create a new run (checkpoint migration is not automatic)")


def charge(store, rid, *, calls=0, tokens=0, steps=0):
    """Reserve before work. A crashed/unknown model request keeps its reservation."""
    with store.connect() as c:
        c.execute("BEGIN IMMEDIATE")
        r = c.execute("SELECT * FROM runs WHERE id=?", (rid,)).fetchone()
        manifest = json.loads(r["manifest"])
        limits = manifest["config"]
        if time.time() > r["deadline"]:
            raise RuntimeViolation("Task deadline exhausted; resume does not reset it")
        for field, delta, limit in (("used_steps", steps, limits.get("max_steps", 40)),
                                    ("model_calls", calls, limits.get("max_model_calls", 4)),
                                    ("reserved_tokens", tokens, limits.get("max_tokens", 40000))):
            if r[field] + delta > limit:
                raise RuntimeViolation(f"Cumulative {field} budget exhausted")
        c.execute("UPDATE runs SET used_steps=used_steps+?,model_calls=model_calls+?,reserved_tokens=reserved_tokens+? WHERE id=?",
                  (steps, calls, tokens, rid))


class ProcessLock:
    """OS lock released even on kill. Multi-worker operation is intentionally rejected."""
    def __init__(self, path):
        self.path = path
        self.file = None

    def acquire(self):
        self.file = open(self.path, "a+b")
        self.file.seek(0)
        self.file.write(b"0")
        self.file.flush()
        self.file.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.file.close()
            self.file = None
            raise RuntimeError("This data directory already has an active workbench process") from None

    def release(self):
        if self.file:
            self.file.close()
            self.file = None
