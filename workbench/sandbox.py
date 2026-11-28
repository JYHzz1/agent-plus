"""Optional OpenSandbox execution tool; no host shell execution is exposed."""
import os
from datetime import timedelta

from langchain_core.tools import tool


async def run_python(code: str):
    from opensandbox import Sandbox
    from opensandbox.config import ConnectionConfig
    from opensandbox.models.execd import RunCommandOpts
    from opensandbox.models.filesystem import WriteEntry
    from opensandbox.models.sandboxes import NetworkPolicy

    config = ConnectionConfig(domain=os.environ["OPENSANDBOX_DOMAIN"],
                              api_key=os.getenv("OPENSANDBOX_API_KEY"),
                              protocol=os.getenv("OPENSANDBOX_PROTOCOL", "http"))
    sandbox = await Sandbox.create(
        os.getenv("OPENSANDBOX_IMAGE", "python:3.12-slim"), connection_config=config,
        timeout=timedelta(minutes=3), resource={"cpu": "1", "memory": "512Mi"},
        network_policy=NetworkPolicy(default_action="deny"),
    )
    try:
        await sandbox.files.write_files([WriteEntry(path="/tmp/workbench_task.py", data=code)])
        execution = await sandbox.commands.run("python /tmp/workbench_task.py", opts=RunCommandOpts(timeout=timedelta(seconds=30)))
        stdout = "\n".join(log.text for log in execution.logs.stdout)
        stderr = "\n".join(log.text for log in execution.logs.stderr)
        return {"stdout": stdout[:16000], "stderr": stderr[:4000], "exit_code": execution.exit_code,
                "truncated": len(stdout) > 16000 or len(stderr) > 4000}
    finally:
        await sandbox.destroy()


def python_tool():
    @tool
    async def execute_python(code: str) -> dict:
        """Execute a self-contained Python script in a disposable OpenSandbox with no outbound network.

        The sandbox has no host files or credentials. Only stdout/stderr are returned.
        Use inline data in the script. Save final report using write_file afterwards.
        """
        return await run_python(code)
    return execute_python
