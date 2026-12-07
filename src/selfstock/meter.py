"""The meter.

The harness reports where the agent stands — calls made, entries
stored, approximate tokens, elapsed time — and never what to do about
it. Budgets are host-side limits (see DESIGN.md §5); the meter is how
both the host and the agent can see them being spent.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field


def approx_tokens(text: str) -> int:
    """Cheap, deterministic token estimate (~4 chars/token)."""
    return max(1, len(text) // 4)


@dataclass
class Meter:
    search_calls: int = 0
    web_calls: int = 0
    experiment_calls: int = 0
    experiments_executed: int = 0
    entries_stored: int = 0
    retrieval_calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    _start: float = field(default_factory=time.time, repr=False)

    def elapsed_s(self) -> float:
        return time.time() - self._start

    def summary(self) -> dict:
        return {
            "search_calls": self.search_calls,
            "web_calls": self.web_calls,
            "experiment_calls": self.experiment_calls,
            "experiments_executed": self.experiments_executed,
            "entries_stored": self.entries_stored,
            "retrieval_calls": self.retrieval_calls,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "elapsed_s": round(self.elapsed_s(), 3),
        }
