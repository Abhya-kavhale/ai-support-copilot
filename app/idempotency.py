"""Idempotency — Phase 4.

The client sends Idempotency-Key: <key> with POST /tickets or
POST /copilot/ask. Same key + same user + same endpoint + same
payload -> the STORED response comes back, no duplicate ticket,
no duplicate ask, no duplicate audit row. Same key + different
payload -> 409 (the key is bound to the request it first saw).

Keys live in the IdempotencyKey table (not the cache) so a
restart does not lose them; they expire after 24 hours and are
checked lazily on lookup. The request hash is SHA-256 over the
canonical JSON of the payload, so two equal payloads hash equal
whatever key order the client used.
"""
import hashlib
import json
from datetime import datetime, timedelta

from fastapi import HTTPException

from .models import IdempotencyKey

TTL_HOURS = 24


def request_hash(payload: dict) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()


def lookup(db, user_id: int, endpoint: str, key: str, payload: dict):
    """Return (stored_response, status_code) on a replay, None if
    this key has never been seen, or raise 409 on a key reuse
    with a different payload."""
    row = (db.query(IdempotencyKey)
           .filter(IdempotencyKey.user_id == user_id,
                   IdempotencyKey.endpoint == endpoint,
                   IdempotencyKey.key == key)
           .first())
    if row is None:
        return None
    if row.expires_at < datetime.utcnow():
        db.delete(row)
        db.commit()
        return None
    if row.request_hash != request_hash(payload):
        raise HTTPException(
            status_code=409,
            detail="Idempotency-Key was already used with a different request body",
        )
    return json.loads(row.response_json), row.status_code


def store(db, user_id: int, org_id: int, endpoint: str, key: str,
          payload: dict, response: dict, status_code: int) -> None:
    """Store a response for replay. Never raises — idempotency
    bookkeeping must not break the request it is recording."""
    try:
        db.add(IdempotencyKey(
            user_id=user_id, org_id=org_id, endpoint=endpoint, key=key,
            request_hash=request_hash(payload),
            response_json=json.dumps(response, default=str),
            status_code=status_code,
            expires_at=datetime.utcnow() + timedelta(hours=TTL_HOURS),
        ))
        db.commit()
    except Exception:
        db.rollback()
