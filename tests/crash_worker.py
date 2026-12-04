"""Separate process deliberately killed by the incident fault harness."""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from workbench.engine import Engine
from workbench.incident import record_approval
from workbench.store import Store


async def main():
    store = Store(Path(sys.argv[1]))
    engine = Engine(store)
    rid = sys.argv[2]
    engine.launch(rid)
    await engine.tasks[rid]
    run = store.run(rid)
    if run["status"] == "awaiting_approval":
        record_approval(store, rid, True, run["approval"]["action_digest"])
        engine.launch(rid, True)
        await engine.tasks[rid]
    print(store.run(rid)["status"], flush=True)


asyncio.run(main())
