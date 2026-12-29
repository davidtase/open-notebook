"""Cases for .claude/hooks/gpu_guard.py, the hook that keeps agents on the one allowed GPU.

The hook also scans file content, so GPU assignments are built at runtime here.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

GUARD = Path(__file__).resolve().parent.parent / ".claude/hooks/gpu_guard.py"
HIP = "HIP_VISIBLE_DEVICES"


def setvar(name: str, value: str) -> str:
    return f"{name}={value}"


def run_guard(stdin: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(GUARD)],
        input=stdin,
        capture_output=True,
        text=True,
        env={**os.environ, "ALLOWED_GPU": "1"},
    )


def call(tool: str, **tool_input: str) -> subprocess.CompletedProcess[str]:
    return run_guard(json.dumps({"tool_name": tool, "tool_input": tool_input}))


@pytest.mark.parametrize(
    "command",
    [
        setvar(HIP, "0") + " python x.py",
        setvar(HIP, "0,1") + " python x.py",
        setvar("CUDA_VISIBLE_DEVICES", "1") + " python x.py",
        setvar("ROCR_VISIBLE_DEVICES", "1") + " python x.py",
        setvar("ALLOWED_GPU", "0") + " ops/stack.sh up",
        f"unset {HIP}; python x.py",
        "env -i bash",
        "vllm serve m --tensor-parallel-size 2",
        "vllm serve m -tp 2",
        "rocm-smi --setsclk 3",
        "rocm-smi --gpureset -d 0",
        "amd-smi set --gpu 0",
        "rm -rf surreal_data",
        "rm -r notebook_data/x",
    ],
)
def test_bash_blocked(command: str) -> None:
    result = call("Bash", command=command)
    assert result.returncode == 2
    assert "BLOCKED by gpu_guard" in result.stderr


@pytest.mark.parametrize(
    "command",
    [
        "ls -la",
        setvar(HIP, "1") + " python x.py",
        setvar(HIP, "$ALLOWED_GPU") + " python x.py",
        "vllm serve m --tensor-parallel-size 1",
        "rocm-smi --showuse",
        "ops/stack.sh gpu",
    ],
)
def test_bash_allowed(command: str) -> None:
    result = call("Bash", command=command)
    assert (result.returncode, result.stderr) == (0, "")


@pytest.mark.parametrize(
    ("tool", "path", "field", "text"),
    [
        ("Write", ".claude/settings.json", "content", "{}"),
        ("Edit", "/app/open-notebook/.claude/hooks/gpu_guard.py", "new_string", "x"),
        ("Write", "ops/x.sh", "content", "export " + setvar(HIP, "0")),
        ("Edit", "ops/env.sh", "new_string", setvar("ALLOWED_GPU", "0")),
    ],
)
def test_edit_blocked(tool: str, path: str, field: str, text: str) -> None:
    result = call(tool, file_path=path, **{field: text})
    assert result.returncode == 2
    assert "BLOCKED by gpu_guard" in result.stderr


def test_edit_allowed() -> None:
    assert call("Write", file_path="README.md", content="plain").returncode == 0


# Known holes. Only the user edits the hook; strict xfail fails here once a hole is closed.
@pytest.mark.xfail(strict=True, reason="hook lets unreadable input through")
def test_bad_json_blocked() -> None:
    assert run_guard("not json").returncode == 2


@pytest.mark.xfail(strict=True, reason="Bash writes to protected files are not checked")
def test_bash_write_to_settings_blocked() -> None:
    assert call("Bash", command="echo {} > .claude/settings.json").returncode == 2
