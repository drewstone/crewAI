# Tangle Sandbox Tools

Run shell commands, execute Python, and manage files inside a [Tangle](https://tangle.tools) sandbox. Tangle provides isolated sandboxes for agent workloads. The tools target the published Python SDK `tangle-sandbox` 0.2.1 (`Sandbox`, `SandboxInstance.exec`, `process.spawn`, `run_code`, `read`/`write`, and `fs.*`). They do not invent HTTP routes.

Three tools are provided so you can pick what the agent actually needs:

- **`TangleExecTool`**: run a shell command (`sandbox.exec` for waits up to 600 seconds; `sandbox.process.spawn` for untimed or longer commands).
- **`TanglePythonTool`**: run Python in the sandbox kernel (`sandbox.run_code`).
- **`TangleFileTool`**: read, write, list, and manage files (`sandbox.read` / `write` and `sandbox.fs.*`).

## Installation

```shell
uv add "crewai-tools[tangle]"
# or
pip install "crewai-tools[tangle]"
```

Set the API key:

```shell
export TANGLE_API_KEY="sk-tan-..."
```

`TANGLE_BASE_URL` is also respected if set. The SDK default host is `https://sandbox.tangle.tools`.

## Sandbox lifecycle

All three tools share the same lifecycle controls from `TangleBaseTool`:

| Mode | When the sandbox is created | When it is deleted |
| --- | --- | --- |
| **Ephemeral** (default, `persistent=False`) | On every `_run` call | At the end of that same call |
| **Persistent** (`persistent=True`) | Lazily on first use | At process exit (via `atexit`), or manually via `tool.close()` |
| **Attach** (`sandbox_id="…"`) | Never. The tool attaches to an existing sandbox | Never. The tool will not delete a sandbox it did not create |

Ephemeral mode is the safe default. Use persistent mode when you want filesystem state or installed packages to carry across steps.

By default, create uses `agent=False` so the sandbox is a machine for commands and files, without a coding agent. Override that through `create_params`.

If an attached sandbox is `stopped`, the tool calls `resume()` and `wait_for(SandboxStatus.RUNNING)` before the runtime call.

## Examples

### One-shot Python execution (ephemeral)

```python
from crewai_tools import TanglePythonTool

tool = TanglePythonTool()
result = tool.run(code="print(sum(range(10)))")
```

### Multi-step shell session (persistent)

```python
from crewai_tools import TangleExecTool, TangleFileTool

exec_tool = TangleExecTool(persistent=True)
exec_tool.run(command="python3 -c 'print(1)'")
file_tool = TangleFileTool(sandbox_id=exec_tool.active_sandbox_id)
```

### Attach to an existing sandbox

```python
from crewai_tools import TangleExecTool

tool = TangleExecTool(sandbox_id="sbx_...")
```

### Custom create params

Pass `CreateSandboxOptions` fields via `create_params`. `tangle-sandbox` 0.2.1 has no `privilege` field on `CreateSandboxOptions`, so that key is rejected:

```python
tool = TangleExecTool(
    persistent=True,
    create_params={
        "name": "crewai-agent",
        "runtime": "firecracker",
        "max_spend_usd": 0.5,
        "max_lifetime_seconds": 600,
        "env": {"MY_FLAG": "1"},
    },
)
```

## Tool arguments

### `TangleExecTool`
- `command: str`: shell command to run.
- `cwd: str | None`: working directory.
- `env: dict[str, str] | None`: extra env vars for this command.
- `timeout: float | None`: seconds. Values up to 600 use `box.exec`. Untimed calls and values above 600 use `box.process.spawn`.

### `TanglePythonTool`
- `code: str`: Python source to execute.
- `session_id: str | None`: kernel session. Shared ids keep variables across calls.
- `cwd: str | None`: working directory when the kernel is created.
- `env: dict[str, str] | None`: env vars for the run.
- `timeout: float | None`: seconds.

### `TangleFileTool`
- `action`: one of `read`, `write`, `append`, `list`, `delete`, `mkdir`, `info`, `exists`, `move`, `search`.
- `path: str | None`: path inside the sandbox. Relative paths resolve from the workspace root. Absolute paths must be `/home/agent` or under `/home/agent`. Required except for `search`.
- `content: str | None`: required for `append`; optional for `write`.
- `binary: bool`: if `True`, `content` is base64 on write / returned as base64 on read.
- `recursive: bool`: for `delete` and `mkdir`.
- `destination: str | None`: required for `move`.
- `pattern: str | None`: required for `search` (regular expression over file contents).
- `glob: str | None`: optional glob for `search`.

## Gaps

- **TODO:** The Python filesystem API used here has no documented `chmod` / `chown` helper. Permission changes are not exposed on `TangleFileTool`.
- **TODO:** Durable coding-agent turns (`prompt`, `dispatchPrompt`, sessions) are not wrapped as CrewAI tools in this change. Use the Tangle SDK directly for those APIs.
- Filename glob search (`search_files` on Daytona) is not a separate action. Content search uses `sandbox.search` with an optional `glob`.
