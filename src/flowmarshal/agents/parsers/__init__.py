"""One output parser per provider.

Deliberately not a shared "universal" parser. The providers emit genuinely
different things - a JSON document at the end, a line per tool call, plain
prose - and a regular expression that appeared to handle all three would be
wrong in a way nobody noticed until a run was misclassified.

What *is* shared: reading JSON lines, keeping unknown fields, and pulling
FlowMarshal's final envelope out of free text.
"""

from __future__ import annotations

from flowmarshal.agents.parsers.claude_stream import ClaudeStreamParser
from flowmarshal.agents.parsers.codex_jsonl import CodexJsonlParser
from flowmarshal.agents.parsers.common import JsonLinesParser, extract_envelope
from flowmarshal.agents.parsers.text import TextStreamParser

__all__ = [
    "ClaudeStreamParser",
    "CodexJsonlParser",
    "JsonLinesParser",
    "TextStreamParser",
    "extract_envelope",
]
