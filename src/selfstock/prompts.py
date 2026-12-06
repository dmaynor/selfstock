"""System prompts are first-class artifacts of this harness.

Every condition runs under its own prompt, kept as a file in
``prompts/`` at the repository root — never buried in a Python
string — so each can be reviewed, diffed, and cited. Each prompt was
written to be the strongest honest version of its method (see the
prompt-parity note in DESIGN.md §8):

* ``prompt_none`` — unaided agent (condition A)
* ``prompt_terms`` — terminology-primed agent (condition B)
* ``prompt_rag`` — handed knowledge base / classic RAG (condition C)
* ``prompt_rag_experiment`` — RAG + task-time experimentation (condition F)
* ``prompt_selfstock`` — self-built knowledge base (condition D)
* ``prompt_selfstock_minimal`` — D with the coaching withheld (ablation)

Experiment results record the sha256 of the prompt each condition
actually ran under.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

PROMPT_NAMES = (
    "prompt_none",
    "prompt_terms",
    "prompt_rag",
    "prompt_rag_experiment",
    "prompt_selfstock",
    "prompt_selfstock_minimal",
)


def _prompts_dir() -> Path | None:
    candidates = [
        Path(__file__).resolve().parent.parent.parent / "prompts",
        Path.cwd() / "prompts",
    ]
    for cand in candidates:
        if cand.is_dir():
            return cand
    return None


def prompt_path(name: str) -> Path | None:
    if name not in PROMPT_NAMES:
        raise ValueError(f"unknown prompt: {name!r} (known: {PROMPT_NAMES})")
    directory = _prompts_dir()
    if directory is None:
        return None
    path = directory / f"{name}.md"
    return path if path.is_file() else None


def load_prompt(name: str) -> str:
    path = prompt_path(name)
    if path is None:
        raise FileNotFoundError(f"prompt file not found: prompts/{name}.md")
    return path.read_text(encoding="utf-8")


def prompt_sha256(name: str) -> str:
    return hashlib.sha256(load_prompt(name).encode("utf-8")).hexdigest()


# Backwards-compatible helpers: "the agent prompt" means SelfStock's own.
def load_agent_prompt() -> str:
    return load_prompt("prompt_selfstock")


def agent_prompt_sha256() -> str:
    return prompt_sha256("prompt_selfstock")
