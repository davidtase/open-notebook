"""F17: README fork block + repo checks (ops/check_repo.py, ops/check_gate.sh) + GPU guard.

Negative cases run in ONE throwaway rsync copy of the repo (no node_modules, .next, .venv
(symlinked), surreal_data, notebook_data, .run, evidence). Each case edits the copy, runs, restores.
Main tree is never written. ~1 min.
Run: uv run --with pytest-playwright --with httpx pytest e2e/test_f17_repo_checks.py -q
"""

import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable, Iterator
from pathlib import Path

import httpx
import pytest
from conftest import API, ROOT
from private_tokens import token_pattern, user_prefix_pattern

README = (ROOT / "README.md").read_text()
FORK = README.split("## This fork", 1)[1].split("## A private, multi-model", 1)[0]
ENV = {**os.environ, "UV_NO_SYNC": "1"}


def run(cmd: list[str], cwd: Path, **env: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd, cwd=cwd, capture_output=True, text=True, env={**ENV, **env}, timeout=120
    )


@pytest.fixture(scope="module")
def copy(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    dst = tmp_path_factory.mktemp("f17") / "repo"
    excl = [
        "node_modules",
        ".next",
        ".venv",
        "surreal_data",
        "notebook_data",
        ".run",
        ".agents/evidence",
    ]
    args = ["rsync", "-a", *[f"--exclude={e}" for e in excl], f"{ROOT}/", f"{dst}/"]
    subprocess.run(args, check=True)
    (dst / ".venv").symlink_to(ROOT / ".venv")
    yield dst
    shutil.rmtree(dst.parent, ignore_errors=True)


def mutate(copy: Path, rel: str, fn: Callable[[str], str]) -> Callable[[], None]:
    p = copy / rel
    old = p.read_text()
    p.write_text(fn(old))

    def restore() -> None:
        p.write_text(old)

    return restore


def check_repo(copy: Path) -> subprocess.CompletedProcess[str]:
    return run([sys.executable, "ops/check_repo.py"], copy)


# 1 README claims


def test_readme_adds_match_backlog_done() -> None:
    backlog = (ROOT / ".agents/BACKLOG.md").read_text()
    done = set(re.findall(r"^(F\w+) \|.*\| done\s*$", backlog, re.M))
    assert {"F0", "F0b", "F0d", "F0f", "F0g", "F2"} <= done
    adds = re.findall(r"^- \*\*(.+?)\*\*", FORK, re.M)
    assert adds == [
        "Local AI stack",
        "Streaming chat",
        "Passage search in chat",
        "Full-screen notebook chat",
        "Reliable embedding",
    ]
    assert "In progress: exact-quote citations" in FORK
    assert "citation" not in " ".join(re.findall(r"^- .*$", FORK, re.M)).lower()


def test_readme_no_private_names() -> None:
    # old private values read from git history, never written here (B25)
    bad = re.findall(r"[\w.-]+@[\w-]+\.[\w.]+|\.local\b", README)
    for pat in (token_pattern(), user_prefix_pattern()):
        if pat is not None:
            bad += pat.findall(README)
    assert bad == []


# 2 commands, ports, live stack


def test_readme_commands_and_ports() -> None:
    stack = (ROOT / "ops/stack.sh").read_text()
    for cmd in re.findall(r"^ops/stack\.sh (\S+)", FORK, re.M):
        assert re.search(rf"^\s*{re.escape(cmd)}\)", stack, re.M), cmd
    assert (ROOT / "ops/bootstrap.sh").exists()
    env = (ROOT / "ops/env.sh").read_text()
    want = {
        "WEB": 3000,
        "API": 5055,
        "SURREAL": 8010,
        "LLM": 8011,
        "EMBED": 8002,
        "SPEECH": 8969,
    }
    for name, port in want.items():
        assert re.search(rf'{name}_PORT="\$\{{{name}_PORT:-{port}\}}"', env), name
        assert re.search(rf"^\| [^|]+ \| {port} \|", FORK, re.M), port


def test_stack_ports_answer() -> None:
    urls = [
        "http://127.0.0.1:3000/",
        "http://127.0.0.1:5055/health",
        "http://127.0.0.1:8010/health",
        "http://127.0.0.1:8011/v1/models",
        "http://127.0.0.1:8002/v1/models",
        "http://127.0.0.1:8969/health",
    ]
    for u in urls:
        assert httpx.get(u, timeout=15, follow_redirects=True).status_code == 200, u
    paths = httpx.get(f"{API}/openapi.json", timeout=15).json()["paths"]
    assert "/api/chat/execute/stream" in paths
    assert "/api/search/chunks" in paths


# 3 links + structure


def test_md_links_and_sections() -> None:
    r = run([sys.executable, "scripts/check_md_links.py"], ROOT)
    assert r.returncode == 0, r.stdout + r.stderr
    assert README.count("Need Help?") == 1
    assert README.count("**Community Support**") == 0
    assert "## 📄 License" in README and "[LICENSE](LICENSE)" in README
    assert "github.com/lfnovo/open-notebook" in README


# 4 check_repo on main tree (read only)


def test_check_repo_main_ok() -> None:
    r = run([sys.executable, "ops/check_repo.py"], ROOT)
    assert r.returncode == 0, r.stdout
    assert len(re.findall(r"^ok ", r.stdout, re.M)) == 8


# 5 negative cases in copy

NEG: list[tuple[str, str, Callable[[str], str], str]] = [
    (
        "dup_added",
        "CHANGELOG.md",
        lambda t: t.replace("### Fixed\n", "### Added\n- dup\n\n### Fixed\n", 1),
        "section Added appears twice",
    ),
    (
        "wip",
        ".agents/BACKLOG.md",
        lambda t: t.replace("chat about node | todo", "chat about node | wip", 1),
        "BACKLOG.md: bad status: F5",
    ),
    (
        "noname",
        ".claude/agents/tester.md",
        lambda t: t.replace("name: tester\n", "", 1),
        "tester.md: no name",
    ),
    (
        "ghost_agent",
        ".claude/settings.json",
        lambda t: json.dumps({**json.loads(t), "agent": "ghost"}),
        "agent ghost has no file",
    ),
]


@pytest.mark.parametrize(("case", "rel", "fn", "msg"), NEG, ids=[n[0] for n in NEG])
def test_check_repo_negative(
    copy: Path, case: str, rel: str, fn: Callable[[str], str], msg: str
) -> None:
    undo = mutate(copy, rel, fn)
    try:
        r = check_repo(copy)
    finally:
        undo()
    assert r.returncode == 1, r.stdout
    assert msg in r.stdout


def test_check_repo_crash_is_fail(copy: Path) -> None:
    src, dst = copy / "CHANGELOG.md", copy / "CHANGELOG.moved"
    src.rename(dst)
    try:
        r = check_repo(copy)
    finally:
        dst.rename(src)
    assert r.returncode == 1
    assert "FAIL CHANGELOG sections" in r.stdout and "check crashed" in r.stdout


def test_b24_backlog_status_strict(copy: Path) -> None:
    cases = [
        lambda t: t.replace("chat about node | todo", "chat about node | done wip", 1),
        lambda t: t.replace("F5 | concept", "F5| concept", 1).replace(
            "chat about node | todo", "chat about node | wip", 1
        ),
    ]
    codes = []
    for fn in cases:
        undo = mutate(copy, ".agents/BACKLOG.md", fn)
        try:
            codes.append(check_repo(copy).returncode)
        finally:
            undo()
    assert codes == [1, 1]


# 6 Stop gate


def test_check_gate_three_tries(copy: Path) -> None:
    gate = str(ROOT / "ops/check_gate.sh")
    undo = mutate(copy, "CHANGELOG.md", NEG[0][2])
    try:
        codes = [
            run(["bash", gate], copy, CLAUDE_PROJECT_DIR=str(copy)) for _ in range(4)
        ]
    finally:
        undo()
    assert [c.returncode for c in codes] == [2, 2, 2, 0]
    assert all("ops/check_repo.py failed:" in c.stderr for c in codes[:3])
    assert "systemMessage" in json.loads(codes[3].stdout.strip())
    assert not (copy / ".run/check_gate.tries").exists()
    (copy / ".run/check_gate.tries").write_text("try\ntry\n")
    ok = run(["bash", gate], copy, CLAUDE_PROJECT_DIR=str(copy))
    assert ok.returncode == 0
    assert not (copy / ".run/check_gate.tries").exists()


# 7 GPU guard


def test_gpu_guard_cases_and_tp2() -> None:
    r = run(
        [
            "uv",
            "run",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            "tests/test_gpu_guard.py",
        ],
        ROOT,
    )
    assert r.returncode == 0, r.stdout[-1500:]
    assert "2 xfailed" in r.stdout
    stdin = json.dumps(
        {"tool_name": "Bash", "tool_input": {"command": "vllm serve x -tp 2 --help"}}
    )
    g = subprocess.run(
        [sys.executable, str(ROOT / ".claude/hooks/gpu_guard.py")],
        input=stdin,
        capture_output=True,
        text=True,
        env={**os.environ, "ALLOWED_GPU": "1"},
    )
    assert g.returncode == 2 and "BLOCKED by gpu_guard" in g.stderr


# 9 no removed roles


def test_no_planner_executioner_refs() -> None:
    files = [
        *(ROOT / ".claude").rglob("*.md"),
        ROOT / "AGENTS_SETUP.md",
        ROOT / "README.md",
    ]
    files += [ROOT / ".claude/settings.json"]
    hits = [
        str(f)
        for f in files
        if re.search(r"\b(planner|executioner)\b", f.read_text(), re.I)
    ]
    assert hits == []
    agent = json.loads((ROOT / ".claude/settings.json").read_text())["agent"]
    assert (ROOT / f".claude/agents/{agent}.md").exists()
