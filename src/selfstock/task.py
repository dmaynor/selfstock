"""The task phase.

After learning, the agent is tasked. In conditions A–D it has only
retrieval over its knowledge base (conditions with no knowledge base
retrieve nothing, by construction). Condition F additionally gets a
``probe_hook``: when an answer comes back unknown, the hook may run a
task-time experiment, store the resulting evidence and conclusion in
the knowledge base, and the question is re-answered from the enriched
base. That is RAG + experimentation with no prior learning phase —
the strongest natural competitor to a self-built base.

Each TaskAgent carries the system prompt of its condition
(``prompt_text``), recorded in the experiment results by hash.
"""

from __future__ import annotations

from typing import Callable

from .meter import Meter, approx_tokens
from .store import KnowledgeBase

ProbeHook = Callable[[str, KnowledgeBase], bool]


class TaskAgent:
    def __init__(self, driver, kb: KnowledgeBase | None = None,
                 seed_terms_text: str | None = None, retrieve_k: int = 8,
                 prompt_text: str | None = None, probe_hook: ProbeHook | None = None):
        self.driver = driver
        self.kb = kb
        self.seed_terms_text = seed_terms_text
        self.retrieve_k = retrieve_k
        self.prompt_text = prompt_text
        self.probe_hook = probe_hook
        self.meter = Meter()

    def _retrieve(self, question: str) -> list[str]:
        if self.kb is None:
            return []
        self.meter.retrieval_calls += 1
        entries = self.kb.search(question, k=self.retrieve_k)
        texts = [e.text for e in entries]
        self.meter.prompt_tokens += sum(approx_tokens(t) for t in texts)
        return texts

    def answer(self, question: str) -> str:
        answer = self.driver.answer(question, self._retrieve(question),
                                    self.seed_terms_text, self.prompt_text)
        self.meter.completion_tokens += approx_tokens(answer)
        if answer.strip().lower() == "unknown" and self.probe_hook is not None and self.kb is not None:
            self.meter.experiment_calls += 1
            if self.probe_hook(question, self.kb):
                answer = self.driver.answer(question, self._retrieve(question),
                                            self.seed_terms_text, self.prompt_text)
                self.meter.completion_tokens += approx_tokens(answer)
        return answer
