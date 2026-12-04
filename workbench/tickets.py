"""Independent local ticket receiver, with the contract expected of a real adapter."""
import json
import sqlite3
import uuid
from pathlib import Path
from contextlib import contextmanager

from .store import now
from .runtime import digest


class TicketService:
    def __init__(self, root: Path):
        self.db = root / "ticket-service.sqlite"
        with self.connect() as c:
            c.execute("""CREATE TABLE IF NOT EXISTS tickets(
                id TEXT PRIMARY KEY, operation_id TEXT UNIQUE NOT NULL,
                payload_hash TEXT NOT NULL, payload TEXT NOT NULL, created TEXT NOT NULL)""")

    @contextmanager
    def connect(self):
        c = sqlite3.connect(self.db, timeout=30)
        c.row_factory = sqlite3.Row
        try:
            with c:
                yield c
        finally:
            c.close()

    def find(self, operation_id):
        with self.connect() as c:
            row = c.execute("SELECT * FROM tickets WHERE operation_id=?", (operation_id,)).fetchone()
        return self.decode(row) if row else None

    @staticmethod
    def decode(row):
        return {**dict(row), "payload": json.loads(row["payload"])}

    def create(self, operation_id, payload_hash, payload):
        if digest(payload) != payload_hash:
            raise ValueError("Receiver payload hash mismatch")
        with self.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute("SELECT * FROM tickets WHERE operation_id=?", (operation_id,)).fetchone()
            if row:
                if row["payload_hash"] != payload_hash:
                    raise ValueError("Idempotency key reused with different parameters")
                return self.decode(row)
            tid = "PAY-" + uuid.uuid4().hex[:10]
            c.execute("INSERT INTO tickets VALUES(?,?,?,?,?)",
                      (tid, operation_id, payload_hash, json.dumps(payload, ensure_ascii=False), now()))
        return self.find(operation_id)

    def list(self):
        with self.connect() as c:
            return [self.decode(r) for r in c.execute("SELECT * FROM tickets ORDER BY created DESC")]
