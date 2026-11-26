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
    "message_reply",
    "message_explain",
    "message_revise",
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
    # Optional and last on purpose: with grammar-constrained decoding, required
    # keys are emitted first, and a small model that has written "confidence"
    # tends to close the object before the details (measured on qwen2.5-1.5b).
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)


INTERPRETATION_SCHEMA = Interpretation.model_json_schema()

# Keys removed from the schema handed to llama.cpp's grammar compiler. Length
# and range limits expand into thousands of nested grammar rules (a 2000-char
# maxLength crashed llama.cpp with an access violation on 2026-11-26). The
# limits are still enforced by Pydantic validation after generation.
_GRAMMAR_UNSAFE_KEYS = {"maxLength", "minLength", "maximum", "minimum", "exclusiveMaximum",
                        "exclusiveMinimum", "description", "title", "default", "maxItems", "minItems"}


def grammar_schema(schema: dict) -> dict:
    """Copy of ``schema`` that is cheap for grammar-constrained decoding."""
    return _strip(schema)


def _strip(schema):
    if isinstance(schema, dict):
        return {k: _strip(v) for k, v in schema.items() if k not in _GRAMMAR_UNSAFE_KEYS}
    if isinstance(schema, list):
        return [_strip(v) for v in schema]
    return schema


INTERPRETATION_GRAMMAR_SCHEMA = grammar_schema(INTERPRETATION_SCHEMA)
