"""B25: AGENTS_SETUP.md holds no private host / user / port; no tracked file does.

Old values come from git history (e2e/private_tokens.py), never from the tree.
Evidence lists file names + counts only, never the values.
Run: uv run --with pytest-playwright --with httpx pytest e2e/test_b25_setup_private.py -q
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from conftest import ROOT
from private_tokens import old_private_tokens, tracked_hits

SETUP = (ROOT / "AGENTS_SETUP.md").read_text()


def test_b25_history_values_found() -> None:
    # guard: the check below is only meaningful if history had real values
    assert len(old_private_tokens()) >= 3


def test_b25_no_tracked_file_holds_old_values(evidence_dir: Path) -> None:
    hits = tracked_hits()
    (evidence_dir / "f17").mkdir(exist_ok=True)
    (evidence_dir / "f17/B25-tracked-hits.json").write_text(
        json.dumps({"n_values": len(old_private_tokens()), "hits": hits}, indent=2)
    )
    assert hits == {}, hits


def test_b25_setup_commands_use_placeholders() -> None:
    scp = re.search(r"^scp .*$", SETUP, re.M)
    ssh = re.search(r"^ssh -J .*\\\n.*$", SETUP, re.M)
    cfg = re.search(r"^Host notebook\n((?:  .*\n)+)", SETUP, re.M)
    assert scp and ssh and cfg
    assert "-J <jump-user>@<jump-host> -P <port>" in scp.group(0)
    assert scp.group(0).rstrip().endswith("<user>@<host>:/app/")
    assert "-J <jump-user>@<jump-host> -p <port> -N" in ssh.group(0)
    assert "-L 3000:127.0.0.1:3000 -L 5055:127.0.0.1:5055 <user>@<host>" in ssh.group(0)
    body = cfg.group(1)
    for line in (
        "HostName <host>",
        "Port <port>",
        "User <user>",
        "ProxyJump <jump-user>@<jump-host>",
    ):
        assert f"  {line}\n" in body, line
    # no other ssh-ish user@host left
    rest = re.sub(r"<[\w-]+>@<[\w-]+>", "", SETUP)
    assert not re.findall(r"\b[\w.-]+@[\w-]+\.[\w.-]+\b", rest)
    assert not re.search(r"\.local\b", SETUP)


def test_b29_placeholders_explained() -> None:
    """New reader must know what to put in <jump-user>@<jump-host>, <port>,
    <user>@<host>, that -J is only for a jump host, and <host> must mean
    one thing only (line 71 uses `<host>:5055` for the browser side)."""
    sec4 = SETUP.split("## 4.", 1)[1].split("## 5.", 1)[0]
    assert re.search(r"`<jump-host>`[^\n]*(jump|bastion|gateway)", SETUP, re.I)
    assert re.search(r"`<host>`[^\n]*(container|machine|server)", SETUP, re.I)
    assert re.search(r"(no jump host|without a jump|drop `?-J)", SETUP, re.I)
    assert "`<host>:5055`" not in sec4
