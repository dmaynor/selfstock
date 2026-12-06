"""The task phase.

After learning, the agent is tasked. It no longer has corpus or
simulator access — only retrieval over its own knowledge base, which
surfaces source evidence, experiment results, and conclusions alike.
Conditions with no knowledge base retrieve nothing, by construction.
"""

from __future__ import annotations

from .meter import Meter, approx_tokens
from .store import KnowledgeBase


class TaskAgent:
    def __init__(self, driver, kb: KnowledgeBase | None = None,
                 seed_terms_text: str | None = None, retrieve_k: int = 8):
        self.driver = driver
        self.kb = kb
        self.seed_terms_text = seed_terms_text
        self.retrieve_k = retrieve_k
        self.meter = Meter()

    def answer(self, question: str) -> str:
        retrieved: list[str] = []
        if self.kb is not None:
            self.meter.retrieval_calls += 1
            entries = self.kb.search(question, k=self.retrieve_k)
            retrieved = [e.text for e in entries]
            self.meter.prompt_tokens += sum(approx_tokens(t) for t in retrieved)
        answer = self.driver.answer(question, retrieved, self.seed_terms_text)
        self.meter.completion_tokens += approx_tokens(answer)
        return answer
