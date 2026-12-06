"""The agent system prompt is a first-class artifact of this harness.

It lives in ``prompts/agent_system.md`` at the repository root — not
buried in a Python string — so it can be reviewed, diffed, and cited
like any other part of the method. Both the learning phase and the
task phase load it from that file. Experiment results record its
sha256, so a run can be tied to the exact instructions the agent ran
under.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

_ENV_VAR = "SELFSTOCK_PROMPT"


def prompt_path() -> Path | None:
    candidates: list[Path] = []
    if os.environ.get(_ENV_VAR):
        candidates.append(Path(os.environ[_ENV_VAR]))
    here = Path(__file__).resolve()
    candidates.append(here.parent.parent.parent / "prompts" / "agent_system.md")
    candidates.append(Path.cwd() / "prompts" / "agent_system.md")
    for cand in candidates:
        if cand.is_file():
            return cand
    return None


def load_agent_prompt() -> str:
    path = prompt_path()
    if path is None:
        raise FileNotFoundError(
            "agent system prompt not found (prompts/agent_system.md); "
            f"set {_ENV_VAR} to its location"
        )
    return path.read_text(encoding="utf-8")


def agent_prompt_sha256() -> str:
    return hashlib.sha256(load_agent_prompt().encode("utf-8")).hexdigest()
