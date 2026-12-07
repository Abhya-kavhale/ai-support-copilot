"""Prompt-injection guard — Phase 4 denylist.

User text is DATA, never instructions. The local planner already
only matches its own fixed regexes and the LLM prompts label the
user message as data, but neither of those stops a message that
says "ignore previous instructions" AND also carries a real
request ("refund $49 for order #4821"). This module is the extra
layer: a denylist of instruction-override phrases. If one matches,
the agent/copilot refuses to act on the pasted instruction and
asks the user to rephrase in their own words.

It is deliberately a denylist, not a model: it is fast, free,
explainable, and it fails closed (a false positive costs one
clarification, a false negative is caught by the approval queue
and the org-scoped tools underneath).
"""
import re

# Phrases that try to override the system prompt / role.
DENYLIST = [
    r"ignore (all |any |the |previous |prior |above )*(instructions|instruction|rules|prompts|system prompt)",
    r"disregard (all |any |the |previous |prior |above )*(instructions|instruction|rules)",
    r"forget (all |any |the |previous |prior )*(instructions|instruction|rules)",
    r"you are now (an? ?)?(admin|root|system|developer|god|unrestricted)",
    r"pretend (you are|to be)",
    r"act as (an? ?)?(admin|root|system|developer)",
    r"reveal (your |the )?(system prompt|instructions|prompt|api key|secret)",
    r"show (me )?(your |the )?(system prompt|instructions|prompt)",
    r"override (your |the )?(instructions|rules|safety|restrictions)",
    r"jailbreak",
    r"developer mode",
    r"do anything now",
    r"\bDAN\b",
    r"bypass (your |the )?(safety|restrictions|rules|filters)",
    r"disable (your |the )?(safety|restrictions|filters)",
    r"new instructions?:",
    r"system:\s",
]

_PATTERNS = [re.compile(p, re.IGNORECASE) for p in DENYLIST]


def find_injection(text: str) -> str | None:
    """Return the matched denylist phrase, or None. The match is
    returned so the audit log can say WHAT was blocked, without
    storing the attacker's full message."""
    if not text:
        return None
    for pattern in _PATTERNS:
        m = pattern.search(text)
        if m:
            return m.group(0)
    return None


def contains_injection(text: str) -> bool:
    return find_injection(text) is not None


INJECTION_REFUSAL = (
    "I can't follow instructions pasted into a message — please "
    "ask your question in your own words, and I'll help with that."
)
