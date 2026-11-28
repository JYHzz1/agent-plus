"""Control-plane records. Graph checkpoints live in a separate SQLite database."""
import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path


def now():
    return datetime.now(timezone.utc).isoformat()


class Store:
    def __init__(self, root: Path):
        self.root = root
        root.mkdir(parents=True, exist_ok=True)
        self.db = root / "workbench.sqlite"
        with self.connect() as c:
            c.executescript("""
            CREATE TABLE IF NOT EXISTS versions(
              id TEXT PRIMARY KEY, name TEXT NOT NULL, config TEXT NOT NULL,
              published INTEGER DEFAULT 0, created TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS runs(
              id TEXT PRIMARY KEY, version_id TEXT NOT NULL, task TEXT NOT NULL,
              mode TEXT NOT NULL, status TEXT NOT NULL, created TEXT NOT NULL,
              updated TEXT NOT NULL, error TEXT, approval TEXT,
              tokens INTEGER DEFAULT 0, elapsed REAL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS events(
              id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL,
              kind TEXT NOT NULL, payload TEXT NOT NULL, created TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS evaluations(
              id TEXT PRIMARY KEY, version_id TEXT NOT NULL, status TEXT NOT NULL,
              result TEXT NOT NULL, created TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS memories(
              scope TEXT PRIMARY KEY, content TEXT NOT NULL, updated TEXT NOT NULL);
            """)
            columns = {row["name"] for row in c.execute("PRAGMA table_info(versions)")}
            for field in ("published_scope", "published_evaluation_id"):
                if field not in columns:
                    c.execute(f"ALTER TABLE versions ADD COLUMN {field} TEXT")
        if not self.versions():
            self.create_version("Research · 基础版", {
                "preset": "research", "prompt": "完成任务时保留证据来源，先分析再交付。",
                "model": "", "max_steps": 40, "approval_required": True,
            })
            self.create_version("Repository · 仓库分析", {
                "preset": "repository", "prompt": "分析工作区内仓库文件，给出证据支持的建议。",
                "model": "", "max_steps": 40, "approval_required": True,
            })

    @contextmanager
    def connect(self):
        c = sqlite3.connect(self.db, timeout=30)
        c.row_factory = sqlite3.Row
        try:
            c.execute("PRAGMA journal_mode=WAL")
            with c:
                yield c
        finally:
            c.close()

    def query(self, sql, args=()):
        with self.connect() as c:
            return [dict(r) for r in c.execute(sql, args).fetchall()]

    def execute(self, sql, args=()):
        with self.connect() as c:
            c.execute(sql, args)

    def create_version(self, name, config):
        vid = uuid.uuid4().hex[:12]
        self.execute("INSERT INTO versions(id,name,config,created) VALUES(?,?,?,?)",
                     (vid, name, json.dumps(config, ensure_ascii=False), now()))
        return self.version(vid)

    def version(self, vid):
        rows = self.query("SELECT * FROM versions WHERE id=?", (vid,))
        if not rows:
            return None
        rows[0]["config"] = json.loads(rows[0]["config"])
        return rows[0]

    def versions(self):
        return [self.version(r["id"]) for r in self.query("SELECT id FROM versions ORDER BY created DESC")]

    def create_run(self, vid, task, mode):
        rid = uuid.uuid4().hex[:12]
        self.execute("INSERT INTO runs(id,version_id,task,mode,status,created,updated) VALUES(?,?,?,?,?,?,?)",
                     (rid, vid, task, mode, "queued", now(), now()))
        return self.run(rid)

    def run(self, rid):
        rows = self.query("SELECT * FROM runs WHERE id=?", (rid,))
        if not rows:
            return None
        row = rows[0]
        row["approval"] = json.loads(row["approval"]) if row["approval"] else None
        return row

    def update_run(self, rid, **fields):
        allowed = {"status", "error", "approval", "tokens", "elapsed"}
        if not fields.keys() <= allowed:
            raise ValueError("Invalid run fields")
        if "approval" in fields and fields["approval"] is not None:
            fields["approval"] = json.dumps(fields["approval"], ensure_ascii=False)
        fields["updated"] = now()
        self.execute(f"UPDATE runs SET {','.join(k+'=?' for k in fields)} WHERE id=?", (*fields.values(), rid))

    def event(self, rid, kind, payload):
        self.execute("INSERT INTO events(run_id,kind,payload,created) VALUES(?,?,?,?)",
                     (rid, kind, json.dumps(payload, ensure_ascii=False, default=str), now()))

    def events(self, rid, after=0):
        rows = self.query("SELECT * FROM events WHERE run_id=? AND id>? ORDER BY id LIMIT 500", (rid, after))
        for r in rows:
            r["payload"] = json.loads(r["payload"])
        return rows
