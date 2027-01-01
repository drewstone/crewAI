from __future__ import annotations

from builtins import type as type_
from typing import Any

from pydantic import BaseModel, Field

from crewai_tools.tools.tangle_sandbox_tool.tangle_base_tool import TangleBaseTool


class TanglePythonToolSchema(BaseModel):
    code: str = Field(
        ...,
        description="Python source to execute inside the sandbox.",
    )
    session_id: str | None = Field(
        default=None,
        description=(
            "Kernel session id. Calls that share a session_id keep variables "
            "across runs when persistent=True or sandbox_id is set."
        ),
    )
    cwd: str | None = Field(
        default=None,
        description="Working directory applied when the kernel is created.",
    )
    env: dict[str, str] | None = Field(
        default=None,
        description="Optional environment variables for the run.",
    )
    timeout: float | None = Field(
        default=None,
        description="Maximum seconds to wait for the code to finish.",
    )


class TanglePythonTool(TangleBaseTool):
    """Run Python source inside a Tangle sandbox kernel."""

    name: str = "Tangle Sandbox Python"
    description: str = (
        "Execute a block of Python code inside a Tangle sandbox kernel and "
        "return the exit code, stdout, stderr, and typed results (text, json, "
        "image, html, dataframe, error). Use this for data processing, quick "
        "scripts, or analysis that should run in an isolated environment."
    )
    args_schema: type_[BaseModel] = TanglePythonToolSchema

    def _run(
        self,
        code: str,
        session_id: str | None = None,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> Any:
        sandbox, should_delete = self._acquire_sandbox()
        try:
            sdk = self._import_sdk()
            options_kwargs: dict[str, Any] = {}
            if session_id is not None:
                options_kwargs["session_id"] = session_id
            if cwd is not None:
                options_kwargs["cwd"] = cwd
            if env is not None:
                options_kwargs["env"] = env
            if timeout is not None:
                options_kwargs["timeout_ms"] = int(timeout * 1000)
            options = (
                sdk["CodeExecutionOptions"](**options_kwargs)
                if options_kwargs
                else None
            )
            result = sandbox.run_code("python", code, options)
            return self._serialize_execution(result)
        finally:
            self._release_sandbox(sandbox, should_delete)

    @staticmethod
    def _serialize_execution(result: Any) -> dict[str, Any]:
        error = getattr(result, "error", None)
        raw_results = getattr(result, "results", None) or []
        serialized_results: list[Any] = []
        for item in raw_results:
            dump = getattr(item, "model_dump", None)
            serialized_results.append(dump() if callable(dump) else item)
        error_payload: dict[str, Any] | None = None
        if error is not None:
            dump = getattr(error, "model_dump", None)
            if callable(dump):
                error_payload = dump()
            else:
                error_payload = {
                    "name": getattr(error, "name", None),
                    "message": getattr(error, "message", None),
                    "traceback": getattr(error, "traceback", None),
                }
        return {
            "exit_code": getattr(result, "exit_code", None),
            "stdout": getattr(result, "stdout", None),
            "stderr": getattr(result, "stderr", None),
            "duration_ms": getattr(result, "duration_ms", None),
            "results": serialized_results,
            "error": error_payload,
        }
