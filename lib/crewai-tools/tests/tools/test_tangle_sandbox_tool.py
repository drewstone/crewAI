from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

from crewai_tools.tools.tangle_sandbox_tool.tangle_base_tool import TangleBaseTool
from crewai_tools.tools.tangle_sandbox_tool.tangle_exec_tool import TangleExecTool
from crewai_tools.tools.tangle_sandbox_tool.tangle_file_tool import TangleFileTool
from crewai_tools.tools.tangle_sandbox_tool.tangle_python_tool import TanglePythonTool
import pytest


class _Status:
    def __init__(self, value: str) -> None:
        self.value = value


def _sdk() -> dict[str, Any]:
    return {
        "Sandbox": MagicMock(),
        "CreateSandboxOptions": dict,
        "BackendConfig": lambda **kwargs: SimpleNamespace(**kwargs),
        "GitConfig": lambda **kwargs: SimpleNamespace(**kwargs),
        "GitAuth": lambda **kwargs: SimpleNamespace(**kwargs),
        "SandboxResources": lambda **kwargs: SimpleNamespace(**kwargs),
        "SandboxAccelerator": lambda **kwargs: SimpleNamespace(**kwargs),
        "StorageConfig": lambda **kwargs: SimpleNamespace(**kwargs),
        "EgressPolicy": lambda **kwargs: SimpleNamespace(**kwargs),
        "ExecOptions": lambda **kwargs: SimpleNamespace(**kwargs),
        "CodeExecutionOptions": lambda **kwargs: SimpleNamespace(**kwargs),
        "SearchOptions": lambda **kwargs: SimpleNamespace(**kwargs),
        "SandboxStatus": SimpleNamespace(RUNNING="running", STOPPED="stopped"),
        "WaitForOptions": lambda **kwargs: SimpleNamespace(**kwargs),
    }


@pytest.fixture
def sdk(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    fake = _sdk()
    monkeypatch.setattr(TangleBaseTool, "_sdk_cache", fake)
    monkeypatch.setattr(TangleBaseTool, "_import_sdk", classmethod(lambda cls: fake))
    return fake


def _box(**overrides: Any) -> MagicMock:
    box = MagicMock()
    box.id = "sbx_123"
    box.status = _Status("running")
    box.exec.return_value = SimpleNamespace(exit_code=0, stdout="ok\n", stderr="")
    spawned = MagicMock()
    spawned.logs.return_value = [
        SimpleNamespace(type="stdout", data="ok\n", missed_bytes=None),
        SimpleNamespace(type="stderr", data="", missed_bytes=None),
    ]
    spawned.wait.return_value = 0
    box.process.spawn.return_value = spawned
    box.run_code.return_value = SimpleNamespace(
        exit_code=0,
        stdout="45\n",
        stderr="",
        duration_ms=12,
        results=[],
        error=None,
    )
    box.read.return_value = "hello"
    box.fs.exists.return_value = True
    box.fs.download.return_value = b"hello"
    box.fs.list.return_value = [
        SimpleNamespace(
            name="a.txt",
            path="/home/agent/a.txt",
            size=5,
            is_dir=False,
            is_file=True,
            is_symlink=False,
            permissions=0o644,
            owner="agent",
            group="agent",
            mod_time=None,
            access_time=None,
        )
    ]
    box.fs.stat.return_value = box.fs.list.return_value[0]
    box.fs.upload_data.return_value = SimpleNamespace(size=5)
    box.search.return_value = [
        SimpleNamespace(
            path="a.txt",
            line=1,
            column=1,
            text="hello",
            before=None,
            after=None,
        )
    ]
    for key, value in overrides.items():
        setattr(box, key, value)
    return box


def _client(box: MagicMock) -> MagicMock:
    client = MagicMock()
    client.create.return_value = box
    client.get.return_value = box
    return client


def test_exec_ephemeral_creates_agentless_sandbox_and_deletes(
    sdk: dict[str, Any],
) -> None:
    box = _box()
    tool = TangleExecTool()
    tool._client = _client(box)

    result = tool.run(command="echo ok", cwd="/tmp", env={"A": "1"}, timeout=2)

    tool._client.create.assert_called_once_with(agent=False)
    box.exec.assert_called_once_with(
        "echo ok", cwd="/tmp", env={"A": "1"}, timeout_ms=2000
    )
    box.delete.assert_called_once_with()
    assert result == {"exit_code": 0, "stdout": "ok\n", "stderr": ""}


def test_exec_persistent_reuses_sandbox(sdk: dict[str, Any]) -> None:
    box = _box()
    tool = TangleExecTool(persistent=True)
    tool._client = _client(box)

    tool.run(command="pwd", timeout=5)
    tool.run(command="ls", timeout=5)

    client = tool._client
    assert client is not None
    assert client.create.call_count == 1
    box.delete.assert_not_called()
    assert tool.active_sandbox_id == "sbx_123"

    tool.close()
    box.delete.assert_called_once_with()
    client.close.assert_called()


def test_attach_does_not_delete_and_resumes_stopped_sandbox(
    sdk: dict[str, Any],
) -> None:
    box = _box(status=_Status("stopped"))
    tool = TangleExecTool(sandbox_id="sbx_123")
    tool._client = _client(box)

    tool.run(command="uname -s", timeout=5)

    tool._client.get.assert_called_once_with("sbx_123")
    box.resume.assert_called_once_with()
    box.wait_for.assert_called()
    tool._client.create.assert_not_called()
    box.delete.assert_not_called()


def test_attach_missing_sandbox_raises(sdk: dict[str, Any]) -> None:
    tool = TangleExecTool(sandbox_id="missing")
    client = _client(_box())
    client.get.return_value = None
    tool._client = client

    with pytest.raises(ValueError, match="No Tangle sandbox found"):
        tool.run(command="true")


def test_create_params_are_forwarded(sdk: dict[str, Any]) -> None:
    box = _box()
    tool = TangleExecTool(
        create_params={
            "name": "crew",
            "runtime": "firecracker",
            "max_spend_usd": 0.25,
            "resources": {"cpu_cores": 2, "memory_mb": 4096},
        }
    )
    tool._client = _client(box)

    tool.run(command="nproc", timeout=5)

    kwargs = tool._client.create.call_args.kwargs
    assert kwargs["agent"] is False
    assert kwargs["name"] == "crew"
    assert kwargs["runtime"] == "firecracker"
    assert kwargs["max_spend_usd"] == 0.25
    assert kwargs["resources"].cpu_cores == 2
    assert kwargs["resources"].memory_mb == 4096


def test_python_tool_uses_run_code(sdk: dict[str, Any]) -> None:
    box = _box()
    tool = TanglePythonTool(persistent=True)
    tool._client = _client(box)

    result = tool.run(code="print(sum(range(10)))", session_id="analysis", timeout=5)

    box.run_code.assert_called_once()
    args, _kwargs = box.run_code.call_args
    assert args[0] == "python"
    assert args[1] == "print(sum(range(10)))"
    assert args[2].session_id == "analysis"
    assert args[2].timeout_ms == 5000
    assert result["exit_code"] == 0
    assert result["stdout"] == "45\n"
    tool.close()


def test_file_write_read_list_search(sdk: dict[str, Any]) -> None:
    box = _box()
    tool = TangleFileTool(persistent=True)
    tool._client = _client(box)

    written = tool.run(action="write", path="notes.md", content="hello")
    read = tool.run(action="read", path="notes.md")
    listed = tool.run(action="list", path=".")
    searched = tool.run(action="search", path=".", pattern="hello")

    box.write.assert_called_once_with("notes.md", "hello")
    box.read.assert_called_with("notes.md")
    assert written["status"] == "written"
    assert read["content"] == "hello"
    assert listed["entries"][0]["name"] == "a.txt"
    assert searched["matches"][0]["text"] == "hello"
    tool.close()


def test_file_append_and_binary_read(sdk: dict[str, Any]) -> None:
    box = _box()
    box.fs.exists.return_value = True
    box.fs.download.return_value = b"ab"
    tool = TangleFileTool(sandbox_id="sbx_123")
    tool._client = _client(box)

    appended = tool.run(action="append", path="notes.md", content="cd")
    binary = tool.run(action="read", path="notes.md", binary=True)

    box.fs.upload_data.assert_called_once_with("notes.md", b"abcd")
    assert appended["total_bytes"] == 5
    assert binary["encoding"] == "base64"


def test_untimed_and_long_commands_use_process_spawn(sdk: dict[str, Any]) -> None:
    box = _box()
    tool = TangleExecTool(persistent=True)
    tool._client = _client(box)

    untimed = tool.run(command="sleep 1")
    long_running = tool.run(command="make", timeout=601)

    assert box.process.spawn.call_count == 2
    box.exec.assert_not_called()
    box.process.spawn.assert_any_call(
        "sleep 1", cwd=None, env=None, timeout_ms=None
    )
    box.process.spawn.assert_any_call(
        "make", cwd=None, env=None, timeout_ms=601000
    )
    assert untimed == {"exit_code": 0, "stdout": "ok\n", "stderr": ""}
    assert long_running["exit_code"] == 0
    tool.close()


def test_privilege_create_param_is_rejected(sdk: dict[str, Any]) -> None:
    tool = TangleExecTool(create_params={"privilege": "rootless"})
    tool._client = _client(_box())

    with pytest.raises(ValueError, match="no 'privilege' field"):
        tool.run(command="true", timeout=5)


def test_file_paths_outside_home_agent_are_rejected(sdk: dict[str, Any]) -> None:
    tool = TangleFileTool(sandbox_id="sbx_123")
    tool._client = _client(_box())

    with pytest.raises(ValueError, match="limited to /home/agent"):
        tool.run(action="read", path="/tmp/notes.md")
    with pytest.raises(ValueError, match="limited to /home/agent"):
        tool.run(
            action="move",
            path="/home/agent/notes.md",
            destination="/tmp/notes.md",
        )


def test_missing_sdk_raises_import_error(monkeypatch: pytest.MonkeyPatch) -> None:
    TangleBaseTool._sdk_cache = {}

    def _boom(cls: type[TangleBaseTool]) -> dict[str, Any]:
        raise ImportError("The 'tangle-sandbox' package is required")

    monkeypatch.setattr(TangleBaseTool, "_import_sdk", classmethod(_boom))
    tool = TangleExecTool()
    with pytest.raises(ImportError, match="tangle-sandbox"):
        tool.run(command="true")
