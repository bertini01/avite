"""Optional model help for research plans: sub-questions and extra keyword queries.

Used only when the local model is enabled. Its output is validated (schema, lengths,
privacy screening in discovery.Planner) and every model-suggested query is labelled
in the plan the user approves. Any failure falls back to the rule-based plan.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict
from pydantic import ValidationError as PydanticValidationError

from avite.intelligence.model_manager import ModelManager
from avite.intelligence.schemas import grammar_schema


class PlanProposal(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    objective: str
    subquestions: list[str]
    queries: list[str]


PLAN_SCHEMA = grammar_schema(PlanProposal.model_json_schema())

PROMPT = """\
Plan web research for the question. Return JSON:
- objective: one sentence, what the user wants to find out.
- subquestions: 2 or 3 short questions that together answer it.
- queries: 2 or 3 short keyword searches (2-6 words each, no full sentences, no personal names,
  emails or phone numbers).
Use only the topic of the question; do not add facts."""


class LLMResearchPlanner:
    def __init__(self, manager: ModelManager) -> None:
        self.manager = manager

    def propose(self, question: str):
        result = self.manager.generate(
            [{"role": "system", "content": PROMPT}, {"role": "user", "content": f"Question: {question}"}],
            json_schema=PLAN_SCHEMA, max_tokens=220, temperature=0.2, timeout=120)
        try:
            p = PlanProposal.model_validate_json(result.text)
        except PydanticValidationError:
            return None
        subs = [s[:200].rstrip("?") + "?" for s in p.subquestions if 5 <= len(s) <= 200][:3]
        queries = [q for q in p.queries if 2 <= len(q) <= 80 and len(q.split()) <= 6][:3]
        objective = p.objective[:300] if p.objective else None
        if not objective or not (subs or queries):
            return None
        return objective, subs, queries
