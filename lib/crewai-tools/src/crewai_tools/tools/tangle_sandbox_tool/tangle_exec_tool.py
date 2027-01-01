from __future__ import annotations

from builtins import type as type_
from typing import Any

from pydantic import BaseModel, Field

from crewai_tools.tools.tangle_sandbox_tool.tangle_base_tool import TangleBaseTool


class TangleExecToolSchema(BaseModel):
    command: str = Field(..., description="Shell command to execute in the sandbox.")
    cwd: str | None = Field(
        default=None,
        description=(
            "Working directory to run the command in. Defaults to the sandbox "
            "work dir. A directory that does not exist is ignored by the SDK."
        ),
    )
    env: dict[str, str] | None = Field(
        default=None,
        description="Optional environment variables to set for this command.",
    )
    timeout: float | None = Field(
        default=None,
        description="Maximum seconds to wait for the command to finish.",
    )


class TangleExecTool(TangleBaseTool):
    """Run a shell command inside a Tangle sandbox."""

    name: str = "Tangle Sandbox Exec"
    description: str = (
        "Execute a shell command inside a Tangle sandbox and return the exit "
        "code, stdout, and stderr. Use this to run builds, package installs, "
        "git operations, or any one-off shell command."
    )
    args_schema: type_[BaseModel] = TangleExecToolSchema

    def _run(
        self,
        command: str,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> Any:
        sandbox, should_delete = self._acquire_sandbox()
        try:
            timeout_ms = int(timeout * 1000) if timeout is not None else None
            result = sandbox.exec(
                command,
                cwd=cwd,
                env=env,
                timeout_ms=timeout_ms,
            )
            return {
                "exit_code": getattr(result, "exit_code", None),
                "stdout": getattr(result, "stdout", None),
                "stderr": getattr(result, "stderr", None),
            }
        finally:
            self._release_sandbox(sandbox, should_delete)
