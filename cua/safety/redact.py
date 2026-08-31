"""Redaction — applied at every serialization boundary.

Two complementary mechanisms:

1. **Value-aware redaction.** Runtime parameter values whose declared
   ``Sensitivity`` is ``IDENTIFIER`` are masked (first + last char kept)
   wherever they appear in logged text; ``SECRET`` values are removed
   entirely and are additionally *rejected* from ever being persisted in
   artifacts (values in artifacts are templates, never literals).

2. **Pattern-based scrubbing.** Regardless of declared sensitivity, text
   that flows into logs/evidence (page text excerpts, DOM snapshots, LLM
   observations) is scrubbed for shapes that look like regulated data:
   SSN fragments, account numbers, phone numbers, card-like digit runs.

The redactor is injected into the run logger, so nothing reaches disk
without passing through it. This is deliberately a choke point: one code
path to audit, not N call sites to remember.
"""

from __future__ import annotations

import re

_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    # SSN forms: 123-45-6789 or masked fragments ***-**-1234
    (re.compile(r"\b\d{3}-\d{2}-\d{4}\b"), "[SSN]"),
    (re.compile(r"\*{3}-\*{2}-\d{4}"), "[SSN]"),
    # Account numbers like 724401-S01
    (re.compile(r"\b\d{6}-[A-Z]\d{2}\b"), "[ACCT]"),
    # Card-like digit runs (13-19 digits, allowing separators)
    (re.compile(r"\b(?:\d[ -]?){13,19}\b"), "[NUM]"),
    # US phone numbers
    (re.compile(r"\(\d{3}\)\s?\d{3}-\d{4}"), "[PHONE]"),
    # Common date-of-birth shape. Dates are conservatively treated as PII in
    # evidence; callers that need a date receive it through the result
    # contract rather than a persisted log.
    (
        re.compile(
            r"\b(?:0[1-9]|1[0-2])/(?:0[1-9]|[12]\d|3[01])/(?:19|20)\d{2}\b"
        ),
        "[DATE]",
    ),
    # Synthetic target's generated confirmation identifiers. This pattern
    # protects the value before the later READ step has had an opportunity to
    # register it from the output contract.
    (re.compile(r"\bSA-\d{4}-\d{4,}\b"), "[CONFIRMATION_REF]"),
    # Member headings co-locate an identifier and full name. Mask the whole
    # phrase so the name cannot survive after the identifier itself is
    # replaced (for example: "Member 1***3 (Marisol Vega)").
    (
        re.compile(r"\bMember\s+[A-Za-z0-9*_-]+\s+\([^)]+\)", re.IGNORECASE),
        "[MEMBER]",
    ),
    # US-style street address used by the mock target. This is intentionally
    # conservative: evidence is more useful with an occasional false positive
    # than with a persisted postal address.
    (
        re.compile(
            r"\b\d{1,6}\s+[A-Za-z0-9 .'-]+,\s*[A-Za-z .'-]+,\s*[A-Z]{2}\s+\d{5}(?:-\d{4})?\b"
        ),
        "[ADDRESS]",
    ),
]


def mask_identifier(value: str) -> str:
    """Mask a business identifier, keeping just enough to correlate runs.

    '10023' -> '1***3'; short values are fully masked.
    """
    if len(value) <= 2:
        return "*" * len(value)
    return value[0] + "*" * (len(value) - 2) + value[-1]


class Redactor:
    """Scrubs sensitive values and sensitive-looking patterns from text."""

    def __init__(self) -> None:
        self._identifier_values: dict[str, str] = {}
        self._secret_values: set[str] = set()

    def register_identifier(self, value: str) -> None:
        if value:
            self._identifier_values[value] = mask_identifier(value)

    def register_secret(self, value: str) -> None:
        if value:
            self._secret_values.add(value)

    @property
    def sensitive_literals(self) -> tuple[str, ...]:
        """Concrete values that must be visually masked in screenshots.

        Longest-first prevents a short identifier from partially masking a
        longer secret before the screenshot matcher sees it.
        """
        values = set(self._identifier_values) | self._secret_values
        return tuple(sorted(values, key=len, reverse=True))

    @property
    def screenshot_pattern_sources(self) -> tuple[str, ...]:
        """Regex sources mirrored into the browser for visual masking."""
        return tuple(pattern.pattern for pattern, _ in _PATTERNS)

    def scrub(self, text: str) -> str:
        if not text:
            return text
        for secret in self._secret_values:
            text = text.replace(secret, "[REDACTED]")
        for value, masked in self._identifier_values.items():
            text = text.replace(value, masked)
        for pattern, replacement in _PATTERNS:
            text = pattern.sub(replacement, text)
        return text

    def scrub_obj(self, obj):
        """Recursively scrub strings inside dicts/lists (for JSONL events)."""
        if isinstance(obj, str):
            return self.scrub(obj)
        if isinstance(obj, dict):
            return {k: self.scrub_obj(v) for k, v in obj.items()}
        if isinstance(obj, list):
            return [self.scrub_obj(v) for v in obj]
        return obj
