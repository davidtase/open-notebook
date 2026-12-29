"""Private host / user / port values the owner's setup note once held (B25).

The values are never written in the tree: they are read at test time from the
last git commit whose AGENTS_SETUP.md still had real values in the `scp -J`
line. Tests then check that no tracked file holds them now.
"""

from __future__ import annotations

import re
import subprocess
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCP = re.compile(r"scp -J (\S+)@(\S+) -P (\S+) \S+ (\S+)@([^\s:]+):")
GENERIC_USERS = {"root", "user", "ubuntu"}


def _git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout


@lru_cache(maxsize=1)
def old_private_tokens() -> tuple[str, ...]:
    """Real values from history (empty if history never had them)."""
    for sha in _git("log", "--format=%H", "--", "AGENTS_SETUP.md").split():
        try:
            text = _git("show", f"{sha}:AGENTS_SETUP.md")
        except subprocess.CalledProcessError:
            continue
        m = SCP.search(text)
        if not m or "<" in m.group(0):
            continue
        jump_user, jump_host, port, user, host = m.groups()
        toks = {jump_user, jump_host, port, host, host.split(".")[0]}
        if user not in GENERIC_USERS:
            toks.add(user)
        return tuple(sorted(t for t in toks if len(t) >= 3))
    return ()


def token_pattern() -> re.Pattern[str] | None:
    toks = old_private_tokens()
    if not toks:
        return None
    alt = "|".join(re.escape(t) for t in toks)
    return re.compile(rf"(?<![A-Za-z0-9])(?:{alt})(?![A-Za-z0-9])")


def user_prefix_pattern() -> re.Pattern[str] | None:
    """Jump user name as a word prefix (also catches longer handles built on it)."""
    for sha in _git("log", "--format=%H", "--", "AGENTS_SETUP.md").split():
        m = SCP.search(_git("show", f"{sha}:AGENTS_SETUP.md"))
        if m and "<" not in m.group(0):
            return re.compile(rf"\b{re.escape(m.group(1))}\w*")
    return None


def tracked_hits() -> dict[str, int]:
    """Tracked file (working tree) -> count of old private values in it."""
    pat = token_pattern()
    if pat is None:
        return {}
    hits: dict[str, int] = {}
    for rel in _git("ls-files", "-z").split("\0"):
        p = ROOT / rel
        if not rel or not p.is_file():
            continue
        try:
            text = p.read_text()
        except (UnicodeDecodeError, OSError):
            continue
        n = len(pat.findall(text))
        if n:
            hits[rel] = n
    return hits
