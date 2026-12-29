"""Claude as the brain of both agents (official Anthropic SDK).

Credentials: ANTHROPIC_API_KEY in .env, or a profile from `ant auth login`.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import anthropic

VIEW_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["summary", "markets"],
    "properties": {
        "summary": {"type": "string"},
        "markets": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["symbol", "bias", "confidence", "reason"],
                "properties": {
                    "symbol": {"type": "string"},
                    "bias": {"type": "string", "enum": ["BUY", "SELL", "NEUTRAL"]},
                    "confidence": {"type": "integer"},
                    "reason": {"type": "string"},
                },
            },
        },
    },
}


def available() -> bool:
    if any(os.environ.get(k, "").strip() for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE")):
        return True
    return (Path.home() / ".config" / "anthropic").is_dir()


class Claude:
    def __init__(self, model: str):
        self.model = model
        self.client = anthropic.Anthropic(timeout=120.0)

    def ask(self, system: str, payload: dict) -> dict:
        # If a safety check declines, the API retries on another Claude model by itself.
        res = self.client.beta.messages.create(
            model=self.model,
            max_tokens=16000,
            system=system,
            messages=[{"role": "user", "content": json.dumps(payload, default=str)}],
            output_config={"effort": "medium", "format": {"type": "json_schema", "schema": VIEW_SCHEMA}},
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
        if res.stop_reason != "end_turn":
            raise RuntimeError(f"stopped: {res.stop_reason}")
        return json.loads(next(b.text for b in res.content if b.type == "text"))
