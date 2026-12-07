"""Structured ticket classification — keyword rules now, LLM later.

Returns a TicketClassification Pydantic model (SPEC.md section 4):
category, priority, sentiment, department, suggested_action.
The seam is classify_ticket(title, description): Phase 4 replaces
the inside with an LLM call returning the SAME model, so no route
or schema changes. Every auto-created ticket (low-confidence ask)
and every new ticket gets classified at creation.
"""
import re

from .schemas import TicketClassification

RULES = [
    # (keywords, category, department, suggested_action)
    (["refund", "charged twice", "charge", "billing", "invoice", "payment", "price", "subscription", "plan"],
     "billing", "Billing", "Check the order/invoice in the billing system, then confirm the refund or charge status."),
    (["password", "login", "log in", "sign in", "account", "delete my account", "reset"],
     "account", "Accounts", "Verify the account, then walk the customer through the reset or account step."),
    (["ship", "delivery", "tracking", "arrived", "package", "order status", "courier"],
     "shipping", "Logistics", "Check the tracking status and give the customer the latest update."),
    (["warranty", "broken", "defect", "crack", "repair", "replace"],
     "warranty", "Support", "Ask for the order number and photos, then start a warranty claim."),
    (["export", "csv", "download", "api", "error", "crash", "bug", "not working", "slow"],
     "technical", "Engineering", "Reproduce the issue, collect steps and logs, then escalate to engineering if needed."),
    (["pricing", "cost", "upgrade", "downgrade", "trial"],
     "pricing", "Sales", "Share the plan comparison and the upgrade steps."),
]

URGENT_WORDS = ["urgent", "down", "cannot", "can't", "charged twice", "immediately", "asap", "blocked"]
NEGATIVE_WORDS = ["angry", "furious", "frustrated", "terrible", "awful", "worst", "never", "broken", "still not", "unacceptable"]
POSITIVE_WORDS = ["thanks", "thank you", "great", "love", "awesome", "perfect"]


def classify_ticket(title: str, description: str) -> TicketClassification:
    text = f"{title} {description}".lower()
    for keywords, category, department, action in RULES:
        if any(k in text for k in keywords):
            break
    else:
        category, department, action = "general", "Support", "Acknowledge the ticket and ask for the missing details."
    if any(w in text for w in URGENT_WORDS):
        priority = "high"
    elif "refund" in text or "warranty" in text:
        priority = "medium"
    else:
        priority = "medium"
    if any(w in text for w in NEGATIVE_WORDS):
        sentiment = "negative"
    elif any(w in text for w in POSITIVE_WORDS):
        sentiment = "positive"
    else:
        sentiment = "neutral"
    return TicketClassification(
        category=category, priority=priority, sentiment=sentiment,
        department=department, suggested_action=action,
    )
