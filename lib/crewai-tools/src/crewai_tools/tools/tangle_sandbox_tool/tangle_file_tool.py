from __future__ import annotations

import base64
from builtins import type as type_
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from crewai_tools.tools.tangle_sandbox_tool.tangle_base_tool import TangleBaseTool


FileAction = Literal[
    "read",
    "write",
    "append",
    "list",
    "delete",
    "mkdir",
    "info",
    "exists",
    "move",
    "search",
]


class TangleFileToolSchema(BaseModel):
    action: FileAction = Field(
        ...,
        description=(
            "The filesystem action to perform: "
            "'read' (returns file contents); "
            "'write' (create or replace a file with content); "
            "'append' (append content to an existing file); "
            "'list' (lists a directory); "
            "'delete' (removes a file or directory); "
            "'mkdir' (creates a directory); "
            "'info' (returns file metadata); "
            "'exists' (returns whether a path exists); "
            "'move' (rename or relocate a path; requires 'destination'); "
            "'search' (ripgrep file contents; requires 'pattern')."
        ),
    )
    path: str | None = Field(
        default=None,
        description=(
            "Path inside the sandbox. Relative paths resolve from the "
            "workspace root. Absolute paths must be /home/agent or under "
            "/home/agent. Required for every action except 'search'; "
            "'search' uses it as the search cwd when set."
        ),
    )
    content: str | None = Field(
        default=None,
        description=(
            "Content to write or append. If omitted for 'write', an empty file "
            "is created. For files larger than a few KB, prefer one 'write' "
            "with empty content followed by multiple 'append' calls of ~4KB "
            "each to stay within tool-call payload limits."
        ),
    )
    binary: bool = Field(
        default=False,
        description=(
            "For 'write'/'append': treat content as base64 and upload raw "
            "bytes. For 'read': return contents as base64 instead of decoded "
            "utf-8."
        ),
    )
    recursive: bool = Field(
        default=False,
        description=(
            "For action='delete': remove directories recursively. "
            "For action='mkdir': create parent directories."
        ),
    )
    destination: str | None = Field(
        default=None,
        description=(
            "For action='move': destination path. Absolute paths must be "
            "/home/agent or under /home/agent."
        ),
    )
    pattern: str | None = Field(
        default=None,
        description="For action='search': regular expression matched against file contents.",
    )
    glob: str | None = Field(
        default=None,
        description="For action='search': optional glob limiting which files are searched.",
    )

    @model_validator(mode="after")
    def _validate_action_args(self) -> TangleFileToolSchema:
        if self.action != "search" and not self.path:
            raise ValueError(f"action={self.action!r} requires 'path'.")
        if self.action == "append" and self.content is None:
            raise ValueError(
                "action='append' requires 'content'. Pass the chunk to append "
                "in the 'content' field."
            )
        if self.action == "move" and not self.destination:
            raise ValueError("action='move' requires 'destination'.")
        if self.action == "search" and not self.pattern:
            raise ValueError("action='search' requires 'pattern'.")
        return self


class TangleFileTool(TangleBaseTool):
    """Read, write, and manage files inside a Tangle sandbox.

    Notes:
      - Most useful with `persistent=True` or an explicit `sandbox_id`. With the
        default ephemeral mode, files disappear when this tool call finishes.
    """

    name: str = "Tangle Sandbox Files"
    description: str = (
        "Perform filesystem operations inside a Tangle sandbox: read, write, "
        "append, list, delete, mkdir, info, exists, move, and search (content "
        "grep). For files larger than a few KB, create the file with "
        "action='write' and empty content, then send the body via multiple "
        "'append' calls of ~4KB each to stay within tool-call payload limits."
    )
    args_schema: type_[BaseModel] = TangleFileToolSchema

    def _run(
        self,
        action: FileAction,
        path: str | None = None,
        content: str | None = None,
        binary: bool = False,
        recursive: bool = False,
        destination: str | None = None,
        pattern: str | None = None,
        glob: str | None = None,
    ) -> Any:
        sandbox, should_delete = self._acquire_sandbox()
        try:
            if path is not None:
                self._require_home_agent_path(path)
            if destination is not None:
                self._require_home_agent_path(destination)
            if action == "read":
                if path is None:
                    raise ValueError("action='read' requires 'path'")
                return self._read(sandbox, path, binary=binary)
            if action == "write":
                if path is None:
                    raise ValueError("action='write' requires 'path'")
                return self._write(sandbox, path, content or "", binary=binary)
            if action == "append":
                if path is None:
                    raise ValueError("action='append' requires 'path'")
                return self._append(sandbox, path, content or "", binary=binary)
            if action == "list":
                if path is None:
                    raise ValueError("action='list' requires 'path'")
                return self._list(sandbox, path)
            if action == "delete":
                if path is None:
                    raise ValueError("action='delete' requires 'path'")
                sandbox.fs.delete(path, recursive=recursive)
                return {"status": "deleted", "path": path}
            if action == "mkdir":
                if path is None:
                    raise ValueError("action='mkdir' requires 'path'")
                sandbox.fs.mkdir(path, recursive=recursive)
                return {"status": "created", "path": path}
            if action == "info":
                if path is None:
                    raise ValueError("action='info' requires 'path'")
                return self._info(sandbox, path)
            if action == "exists":
                if path is None:
                    raise ValueError("action='exists' requires 'path'")
                return {"path": path, "exists": bool(sandbox.fs.exists(path))}
            if action == "move":
                if path is None or destination is None:
                    raise ValueError("action='move' requires 'path' and 'destination'")
                sandbox.fs.rename(path, destination)
                return {"status": "moved", "from": path, "to": destination}
            if action == "search":
                if pattern is None:
                    raise ValueError("action='search' requires 'pattern'")
                return self._search(sandbox, pattern, path=path, glob=glob)
            raise ValueError(f"Unknown action: {action}")
        finally:
            self._release_sandbox(sandbox, should_delete)

    @staticmethod
    def _require_home_agent_path(path: str) -> None:
        if not path.startswith("/"):
            return
        if path == "/home/agent" or path.startswith("/home/agent/"):
            return
        raise ValueError(
            "tangle-sandbox 0.2.1 filesystem calls are limited to /home/agent. "
            f"Refusing path {path!r}."
        )

    def _read(self, sandbox: Any, path: str, *, binary: bool) -> dict[str, Any]:
        if binary:
            data = sandbox.fs.download(path)
            if not isinstance(data, (bytes, bytearray)):
                raise TypeError("Tangle fs.download(path) did not return bytes.")
            return {
                "path": path,
                "encoding": "base64",
                "content": base64.b64encode(bytes(data)).decode("ascii"),
            }
        try:
            content: str = sandbox.read(path)
            return {"path": path, "encoding": "utf-8", "content": content}
        except UnicodeDecodeError:
            data = sandbox.fs.download(path)
            raw = bytes(data) if isinstance(data, (bytes, bytearray)) else b""
            return {
                "path": path,
                "encoding": "base64",
                "content": base64.b64encode(raw).decode("ascii"),
                "note": "File was not valid utf-8; returned as base64.",
            }

    def _write(
        self, sandbox: Any, path: str, content: str, *, binary: bool
    ) -> dict[str, Any]:
        if binary:
            payload = base64.b64decode(content)
            result = sandbox.fs.upload_data(path, payload)
            size = getattr(result, "size", len(payload))
            return {"status": "written", "path": path, "bytes": size}
        sandbox.write(path, content)
        return {
            "status": "written",
            "path": path,
            "bytes": len(content.encode("utf-8")),
        }

    def _append(
        self, sandbox: Any, path: str, content: str, *, binary: bool
    ) -> dict[str, Any]:
        chunk = base64.b64decode(content) if binary else content.encode("utf-8")
        existing = b""
        if sandbox.fs.exists(path):
            downloaded = sandbox.fs.download(path)
            if isinstance(downloaded, (bytes, bytearray)):
                existing = bytes(downloaded)
        payload = existing + chunk
        result = sandbox.fs.upload_data(path, payload)
        total = getattr(result, "size", len(payload))
        return {
            "status": "appended",
            "path": path,
            "appended_bytes": len(chunk),
            "total_bytes": total,
        }

    def _list(self, sandbox: Any, path: str) -> dict[str, Any]:
        entries = sandbox.fs.list(path)
        return {
            "path": path,
            "entries": [self._file_info_to_dict(entry) for entry in entries],
        }

    def _info(self, sandbox: Any, path: str) -> dict[str, Any]:
        return self._file_info_to_dict(sandbox.fs.stat(path))

    def _search(
        self,
        sandbox: Any,
        pattern: str,
        *,
        path: str | None,
        glob: str | None,
    ) -> dict[str, Any]:
        sdk = self._import_sdk()
        options_kwargs: dict[str, Any] = {}
        if path is not None:
            options_kwargs["cwd"] = path
        if glob is not None:
            options_kwargs["glob"] = glob
        options = sdk["SearchOptions"](**options_kwargs) if options_kwargs else None
        matches = sandbox.search(pattern, options)
        return {
            "pattern": pattern,
            "path": path,
            "matches": [
                {
                    "path": getattr(match, "path", None),
                    "line": getattr(match, "line", None),
                    "column": getattr(match, "column", None),
                    "text": getattr(match, "text", None),
                    "before": getattr(match, "before", None),
                    "after": getattr(match, "after", None),
                }
                for match in matches
            ],
        }

    @staticmethod
    def _isoformat_or_value(value: Any) -> Any:
        if value is None:
            return None
        isoformat = getattr(value, "isoformat", None)
        if callable(isoformat):
            return isoformat()
        return value

    @classmethod
    def _file_info_to_dict(cls, info: Any) -> dict[str, Any]:
        return {
            "name": getattr(info, "name", None),
            "path": getattr(info, "path", None),
            "size": getattr(info, "size", None),
            "is_dir": getattr(info, "is_dir", None),
            "is_file": getattr(info, "is_file", None),
            "is_symlink": getattr(info, "is_symlink", None),
            "permissions": getattr(info, "permissions", None),
            "owner": getattr(info, "owner", None),
            "group": getattr(info, "group", None),
            "mod_time": cls._isoformat_or_value(getattr(info, "mod_time", None)),
            "access_time": cls._isoformat_or_value(getattr(info, "access_time", None)),
        }
