from __future__ import annotations

import atexit
import logging
import os
import threading
from typing import Any, ClassVar

from crewai.tools import BaseTool, EnvVar
from pydantic import ConfigDict, Field, PrivateAttr, SecretStr


logger = logging.getLogger(__name__)

_NESTED_CREATE_TYPES: dict[str, str] = {
    "backend": "BackendConfig",
    "git": "GitConfig",
    "resources": "SandboxResources",
    "storage": "StorageConfig",
    "egress_policy": "EgressPolicy",
}


class TangleBaseTool(BaseTool):
    """Shared base for tools that act on a Tangle sandbox.

    Lifecycle modes:
      - persistent=False (default): create a fresh sandbox per `_run` call and
        delete it when the call returns. Safer and stateless; nothing leaks if
        the agent forgets cleanup.
      - persistent=True: lazily create a single sandbox on first use, cache it
        on the instance, and register an atexit hook to delete it at process
        exit. Cheaper across many calls and lets files/state carry over.
      - sandbox_id=<existing>: attach to a sandbox the caller already owns.
        Never deleted by the tool.
    """

    model_config = ConfigDict(arbitrary_types_allowed=True)

    package_dependencies: list[str] = Field(default_factory=lambda: ["tangle_sandbox"])

    api_key: SecretStr | None = Field(
        default_factory=lambda: (
            SecretStr(val) if (val := os.getenv("TANGLE_API_KEY")) else None
        ),
        description="Tangle API key. Falls back to TANGLE_API_KEY env var.",
        json_schema_extra={"required": False},
        repr=False,
    )
    base_url: str | None = Field(
        default_factory=lambda: os.getenv("TANGLE_BASE_URL"),
        description=(
            "Tangle Sandbox API URL override. Falls back to TANGLE_BASE_URL, "
            "then the SDK default https://sandbox.tangle.tools."
        ),
        json_schema_extra={"required": False},
    )

    persistent: bool = Field(
        default=False,
        description=(
            "If True, reuse one sandbox across all calls to this tool instance "
            "and delete it at process exit. Default False creates and deletes a "
            "fresh sandbox per call."
        ),
    )
    sandbox_id: str | None = Field(
        default=None,
        description=(
            "Attach to an existing sandbox by id instead of creating a new one. "
            "The tool will never delete a sandbox it did not create."
        ),
    )
    create_params: dict[str, Any] | None = Field(
        default=None,
        description=(
            "Optional kwargs forwarded to tangle_sandbox.Sandbox.create "
            "(CreateSandboxOptions fields such as name, runtime, env, "
            "max_spend_usd, max_lifetime_seconds, resources, egress_policy). "
            "tangle-sandbox 0.2.1 has no privilege field."
        ),
    )
    sandbox_timeout: float = Field(
        default=300.0,
        description=(
            "Timeout in seconds for Sandbox client requests, including create."
        ),
    )

    env_vars: list[EnvVar] = Field(
        default_factory=lambda: [
            EnvVar(
                name="TANGLE_API_KEY",
                description="API key for Tangle Sandbox",
                required=True,
            ),
            EnvVar(
                name="TANGLE_BASE_URL",
                description="Tangle Sandbox API base URL (optional)",
                required=False,
            ),
        ]
    )

    _client: Any | None = PrivateAttr(default=None)
    _persistent_sandbox: Any | None = PrivateAttr(default=None)
    _lock: threading.Lock = PrivateAttr(default_factory=threading.Lock)
    _cleanup_registered: bool = PrivateAttr(default=False)

    _sdk_cache: ClassVar[dict[str, Any]] = {}

    @classmethod
    def _import_sdk(cls) -> dict[str, Any]:
        if cls._sdk_cache:
            return cls._sdk_cache
        try:
            from tangle_sandbox import (  # type: ignore[import-untyped,unused-ignore]
                BackendConfig,
                CodeExecutionOptions,
                CreateSandboxOptions,
                EgressPolicy,
                ExecOptions,
                GitAuth,
                GitConfig,
                Sandbox,
                SandboxAccelerator,
                SandboxResources,
                SandboxStatus,
                SearchOptions,
                StorageConfig,
                WaitForOptions,
            )
        except ImportError as exc:
            raise ImportError(
                "The 'tangle-sandbox' package is required for Tangle sandbox "
                "tools. Install it with: uv add tangle-sandbox  (or) "
                "pip install tangle-sandbox"
            ) from exc
        cls._sdk_cache = {
            "Sandbox": Sandbox,
            "CreateSandboxOptions": CreateSandboxOptions,
            "BackendConfig": BackendConfig,
            "GitConfig": GitConfig,
            "GitAuth": GitAuth,
            "SandboxResources": SandboxResources,
            "SandboxAccelerator": SandboxAccelerator,
            "StorageConfig": StorageConfig,
            "EgressPolicy": EgressPolicy,
            "ExecOptions": ExecOptions,
            "CodeExecutionOptions": CodeExecutionOptions,
            "SearchOptions": SearchOptions,
            "SandboxStatus": SandboxStatus,
            "WaitForOptions": WaitForOptions,
        }
        return cls._sdk_cache

    def _get_client(self) -> Any:
        if self._client is not None:
            return self._client
        sdk = self._import_sdk()
        kwargs: dict[str, Any] = {
            "timeout_ms": int(self.sandbox_timeout * 1000),
        }
        if self.api_key is not None:
            kwargs["api_key"] = self.api_key.get_secret_value()
        if self.base_url:
            kwargs["base_url"] = self.base_url
        self._client = sdk["Sandbox"](**kwargs)
        return self._client

    def _coerce_nested(self, key: str, value: Any) -> Any:
        if not isinstance(value, dict):
            return value
        sdk = self._import_sdk()
        type_name = _NESTED_CREATE_TYPES[key]
        nested = dict(value)
        if key == "git" and isinstance(nested.get("auth"), dict):
            nested["auth"] = sdk["GitAuth"](**nested["auth"])
        if key == "resources" and isinstance(nested.get("accelerator"), dict):
            nested["accelerator"] = sdk["SandboxAccelerator"](**nested["accelerator"])
        return sdk[type_name](**nested)

    def _build_create_kwargs(self) -> dict[str, Any]:
        kwargs: dict[str, Any] = {"agent": False}
        if not self.create_params:
            return kwargs
        if "privilege" in self.create_params:
            raise ValueError(
                "tangle-sandbox 0.2.1 CreateSandboxOptions has no 'privilege' "
                "field. Omit privilege from create_params."
            )
        for key, value in self.create_params.items():
            if key in _NESTED_CREATE_TYPES:
                kwargs[key] = self._coerce_nested(key, value)
            else:
                kwargs[key] = value
        return kwargs

    @staticmethod
    def _status_value(sandbox: Any) -> str | None:
        status = getattr(sandbox, "status", None)
        if status is None:
            return None
        value = getattr(status, "value", status)
        return str(value) if value is not None else None

    def _ensure_running(self, sandbox: Any) -> Any:
        status = self._status_value(sandbox)
        if status == "running" or status is None:
            return sandbox
        sdk = self._import_sdk()
        running = sdk["SandboxStatus"].RUNNING
        wait_options = sdk["WaitForOptions"](
            timeout_ms=int(self.sandbox_timeout * 1000)
        )
        if status == "stopped":
            sandbox.resume()
        sandbox.wait_for(running, wait_options)
        return sandbox

    def _acquire_sandbox(self) -> tuple[Any, bool]:
        """Return (sandbox, should_delete_after_use)."""
        client = self._get_client()

        if self.sandbox_id:
            sandbox = client.get(self.sandbox_id)
            if sandbox is None:
                raise ValueError(
                    f"No Tangle sandbox found with id {self.sandbox_id!r}."
                )
            return self._ensure_running(sandbox), False

        if self.persistent:
            with self._lock:
                if self._persistent_sandbox is None:
                    self._persistent_sandbox = client.create(
                        **self._build_create_kwargs()
                    )
                    if not self._cleanup_registered:
                        atexit.register(self.close)
                        self._cleanup_registered = True
                return self._persistent_sandbox, False

        sandbox = client.create(**self._build_create_kwargs())
        return sandbox, True

    def _release_sandbox(self, sandbox: Any, should_delete: bool) -> None:
        if not should_delete:
            return
        try:
            sandbox.delete()
        except Exception:
            logger.debug(
                "Best-effort sandbox cleanup failed after ephemeral use; "
                "the sandbox may need manual deletion.",
                exc_info=True,
            )

    def close(self) -> None:
        """Delete the cached persistent sandbox if one exists."""
        with self._lock:
            sandbox = self._persistent_sandbox
            self._persistent_sandbox = None
        if sandbox is not None:
            try:
                sandbox.delete()
            except Exception:
                logger.debug(
                    "Best-effort persistent sandbox cleanup failed at close(); "
                    "the sandbox may need manual deletion.",
                    exc_info=True,
                )
        client = self._client
        self._client = None
        if client is not None:
            close = getattr(client, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    logger.debug(
                        "Best-effort Tangle client close failed.",
                        exc_info=True,
                    )

    @property
    def active_sandbox_id(self) -> str | None:
        """The id of the sandbox this tool is currently bound to, if any.

        Returns:
          - the explicitly attached `sandbox_id`, if set at construction;
          - the id of the lazily-created persistent sandbox, once a call has
            triggered creation;
          - None for ephemeral mode (where no sandbox lives between calls).
        """
        if self.sandbox_id:
            return self.sandbox_id
        with self._lock:
            sandbox = self._persistent_sandbox
        if sandbox is None:
            return None
        sandbox_id = getattr(sandbox, "id", None)
        return sandbox_id if isinstance(sandbox_id, str) else None
