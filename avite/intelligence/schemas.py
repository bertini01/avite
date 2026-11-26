"""Structured model output contracts (Pydantic).

The JSON Schema generated from these models is given to llama.cpp for
grammar-constrained decoding, and the output is validated again here, so a
response that does not fit is rejected rather than "best-effort" parsed.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Action = Literal[
    "open_app",
    "open_website",
    "remember",
    "list_memory",
    "forget",
    "draft_email",
    "edit_draft",
    "show_queue",
    "show_request",
    "clarify",
    "unsupported",
]


class Interpretation(BaseModel):
    """One natural-language request mapped to at most one Avite action.

    There is deliberately no approve/reject/send action: those can only be
    typed by the user as exact commands.
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    action: Action
    target: str | None = Field(default=None, max_length=300, description="app name, site name, URL or domain")
    text: str | None = Field(default=None, max_length=2000, description="memory text, search words, new value, question or reason")
    item_id: int | None = Field(default=None, ge=1, le=999_999_999, description="memory or approval request number")
    email_to: str | None = Field(default=None, max_length=254)
    email_subject: str | None = Field(default=None, max_length=200)
    email_body: str | None = Field(default=None, max_length=20_000)
    edit_field: Literal["to", "subject", "body"] | None = None
    confidence: float = Field(ge=0.0, le=1.0)


INTERPRETATION_SCHEMA = Interpretation.model_json_schema()
