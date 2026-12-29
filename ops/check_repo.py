#!/usr/bin/env python3
"""Fast repo checks: run before saying an item is done; ops/check_gate.sh runs it as a Stop hook.

Usage: python3 ops/check_repo.py [--base REF]    (changed files = diff against REF + untracked)
Exit 0: all ok. Exit 1: at least one FAIL. A check that crashes counts as FAIL.
Slow checks (full pytest, mypy, frontend) are not here; CI and the build step run them.
Pattern from davidtase/job-search-template tools/check_repo.py (MIT).
"""

import argparse
import ast
import json
import re
import subprocess
import sys
from collections import Counter
from collections.abc import Callable, Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CHANGELOG_SECTIONS = {
    "Added",
    "Changed",
    "Deprecated",
    "Removed",
    "Fixed",
    "Security",
}
ITEM_STATUS = "todo|doing|done|blocked|dropped"
BUG_STATUS = "open|fixed|verified|reopen"


def run(*cmd: str) -> Iterator[str]:
    """Yield the command's output as one problem if it fails."""
    p = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)
    if p.returncode:
        yield f"{' '.join(cmd[:5])}: exit {p.returncode}\n{(p.stdout + p.stderr)[-1500:]}"


def git_lines(*args: str) -> list[str]:
    out = subprocess.run(
        ["git", *args], cwd=ROOT, capture_output=True, text=True, check=True
    )
    return out.stdout.splitlines()


def duplicates(names: list[str]) -> list[str]:
    return [name for name, count in Counter(names).items() if count > 1]


def check_parse(base: str) -> Iterator[str]:
    json.loads((ROOT / ".claude/settings.json").read_text())
    for path in [*ROOT.glob("ops/*.py"), *ROOT.glob(".claude/hooks/*.py")]:
        ast.parse(path.read_text(), str(path))
    for path in ROOT.glob("ops/*.sh"):
        yield from run("bash", "-n", str(path))


def check_frontmatter(base: str) -> Iterator[str]:
    agents = list(ROOT.glob(".claude/agents/*.md"))
    for path in [*agents, *ROOT.glob(".claude/skills/*/SKILL.md")]:
        rel = path.relative_to(ROOT)
        parts = path.read_text().split("---\n", 2)
        if len(parts) < 3 or parts[0]:
            yield f"{rel}: no frontmatter"
            continue
        fields = dict(re.findall(r"^(name|description):[ \t]*(\S.*)$", parts[1], re.M))
        for key in ("name", "description"):
            if key not in fields:
                yield f"{rel}: no {key}"
        expected = path.stem if path in agents else path.parent.name
        if fields.get("name", expected) != expected:
            yield f"{rel}: name is {fields['name']}, expected {expected}"
    main_agent = json.loads((ROOT / ".claude/settings.json").read_text()).get("agent")
    if main_agent and main_agent not in {p.stem for p in agents}:
        yield f"settings.json: agent {main_agent} has no file in .claude/agents/"


def check_gpu_guard(base: str) -> Iterator[str]:
    yield from run("uv", "run", "pytest", "-q", "tests/test_gpu_guard.py")


def check_changelog(base: str) -> Iterator[str]:
    text = (ROOT / "CHANGELOG.md").read_text()
    match = re.search(
        r"^## \[Unreleased\][^\n]*\n(.*?)(?=^## \[|\Z)", text, re.M | re.S
    )
    if not match:
        yield "no ## [Unreleased]"
        return
    names = re.findall(r"^### (.+?)\s*$", match[1], re.M)
    for name in sorted(set(names) - CHANGELOG_SECTIONS):
        yield f"[Unreleased]: unknown section {name}"
    for name in duplicates(names):
        yield f"[Unreleased]: section {name} appears twice"


def check_items(file: str, letter: str, status: str) -> Iterator[str]:
    lines = [
        line
        for line in (ROOT / file).read_text().splitlines()
        if re.match(rf"{letter}\d\w*\s*\|", line)
    ]
    if not lines:
        yield f"{file}: no items found"
    for line in lines:
        if not re.search(rf" \| ({status})( \(.*\))?$", line):
            yield f"{file}: bad status: {line[:60]} ... {line[-30:]}"
    for name in duplicates([line.split("|")[0].strip() for line in lines]):
        yield f"{file}: {name} appears twice"


def check_backlog(base: str) -> Iterator[str]:
    yield from check_items(".agents/BACKLOG.md", "F", ITEM_STATUS)


def check_bugs(base: str) -> Iterator[str]:
    yield from check_items(".agents/bugs.md", "B", BUG_STATUS)


def check_links(base: str) -> Iterator[str]:
    yield from run(sys.executable, "scripts/check_md_links.py")


def check_ruff(base: str) -> Iterator[str]:
    changed = git_lines("diff", "--name-only", "--diff-filter=d", base)
    changed += git_lines("ls-files", "--others", "--exclude-standard")
    files = sorted({f for f in changed if f.endswith(".py")})
    if files:
        yield from run("uv", "run", "ruff", "check", "--force-exclude", *files)
        yield from run(
            "uv", "run", "ruff", "format", "--check", "--force-exclude", *files
        )


CHECKS: dict[str, Callable[[str], Iterator[str]]] = {
    "settings and scripts parse": check_parse,
    "agent and skill frontmatter": check_frontmatter,
    "gpu_guard cases": check_gpu_guard,
    "CHANGELOG sections": check_changelog,
    "BACKLOG format": check_backlog,
    "bugs format": check_bugs,
    "markdown links": check_links,
    "ruff on changed files": check_ruff,
}


def main() -> int:
    parser = argparse.ArgumentParser(description="Fast repo checks")
    parser.add_argument("--base", default="HEAD")
    base = parser.parse_args().base
    failed = False
    for name, check in CHECKS.items():
        try:
            problems = list(check(base))
        except Exception as exc:
            problems = [f"check crashed: {exc!r}"]
        failed |= bool(problems)
        print(f"{'FAIL' if problems else 'ok  '} {name}")
        for problem in problems:
            print("     " + problem.replace("\n", "\n     "))
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
