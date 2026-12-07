# Security — passwords, JWT tokens, and the dependencies that
# prove "who are you?" and "are you allowed?" on every route.
#
# The flow, in one paragraph:
#   1. Login checks the password against the bcrypt hash.
#   2. We hand back a JWT: a signed JSON blob saying
#      {"sub": user_id, "role": ..., "org_id": ..., "exp": ...}.
#      "Signed" means anyone can READ it, but only the server
#      (which holds SECRET_KEY) can CREATE a valid one. Change
#      one letter and the signature stops matching.
#   3. The client sends the token back in the Authorization header
#      ("Bearer <token>") — or, for the no-JS HTML page, in a cookie.
#   4. get_current_user() decodes it, loads the user from the DB,
#      and hands the user to the route. Bad/expired token -> 401.
#   5. require_roles("admin") wraps that: right user, wrong role
#      -> 403. Authentication (who) and authorisation (allowed)
#      are two separate steps — keep them separate in your head.
#
# Phase 2 adds refresh tokens. Why two tokens?
# A JWT cannot be revoked — once issued, it is valid until it
# expires. So the access token is SHORT-lived (60 min): if it is
# stolen, the damage window is small. The refresh token is
# LONG-lived (7 days) but it is NOT a bare JWT floating around:
# we store its SHA-256 hash in the DB (RefreshToken table), so we
# can revoke it (logout / password change) by marking it revoked.
# That is the standard answer to the interview question
# "how do you revoke a JWT?".

import hashlib
import secrets
from datetime import datetime, timedelta
from typing import Optional

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jose import JWTError, jwt
from passlib.context import CryptContext
from sqlalchemy.orm import Session

from .config import (
    ACCESS_TOKEN_EXPIRE_MINUTES,
    ALGORITHM,
    REFRESH_TOKEN_EXPIRE_DAYS,
    SECRET_KEY,
)
from .database import get_db
from .models import User

# Phase 5: Argon2 is now the password hash (SPEC.md Phase 5).
# Argon2id won the Password Hashing Competition and is the
# current OWASP recommendation: it is memory-hard, so guessing
# passwords costs an attacker RAM as well as time, where bcrypt
# only costs time. argon2-cffi's PasswordHasher uses Argon2id
# with OWASP-sane defaults (time_cost=3, memory_cost=64 MiB).
#
# MIGRATION PATH (no password reset needed for existing users):
# hashes made before this change are bcrypt ($2b$...). They still
# verify — verify_password() falls back to bcrypt for those — and
# on the next successful login the hash is silently re-hashed to
# Argon2 (see password_needs_rehash(), called from the login
# route). Within one login each, every account is on Argon2 and
# no user ever notices. passlib stays ONLY as the bcrypt verifier
# for those legacy hashes; new hashes never go through it.
_argon2 = PasswordHasher()
_bcrypt_legacy = CryptContext(schemes=["bcrypt"], deprecated="auto")


def hash_password(password: str) -> str:
    return _argon2.hash(password)


def verify_password(plain: str, hashed: str) -> bool:
    """Verify against Argon2 (new) or bcrypt (legacy, pre-Phase 5).
    Unknown formats fail closed — never accept a password we
    cannot check."""
    if hashed.startswith("$argon2"):
        try:
            return _argon2.verify(hashed, plain)
        except VerifyMismatchError:
            return False
    if hashed.startswith("$2b$") or hashed.startswith("$2a$"):
        try:
            return _bcrypt_legacy.verify(plain, hashed)
        except Exception:
            return False
    return False


def password_needs_rehash(hashed: str) -> bool:
    """True for any hash that is not a current Argon2 hash — i.e.
    a legacy bcrypt hash that should be upgraded on next login."""
    return not hashed.startswith("$argon2")

# HTTPBearer reads the Authorization: Bearer <token> header.
# auto_error=False so we can fall back to the cookie ourselves
# and return a clean 401 instead of FastAPI's default error.
bearer = HTTPBearer(auto_error=False)


def create_access_token(user: User) -> str:
    """Build a JWT for this user. It expires after
    ACCESS_TOKEN_EXPIRE_MINUTES (60) — stolen tokens go stale."""
    payload = {
        "sub": str(user.id),      # "subject": whose token this is
        "email": user.email,
        "role": user.role,
        "org_id": user.org_id,
        "type": "access",
        "exp": datetime.utcnow() + timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES),
    }
    return jwt.encode(payload, SECRET_KEY, algorithm=ALGORITHM)


def create_refresh_token(user: User, db: Session) -> str:
    """Create a refresh token, store ONLY its hash in the DB, and
    return the plain token once to the caller. The caller must
    keep it safe — we can never show it again, only check hashes."""
    from .models import RefreshToken

    plain = secrets.token_urlsafe(48)
    db.add(RefreshToken(
        user_id=user.id,
        token_hash=hashlib.sha256(plain.encode()).hexdigest(),
        expires_at=datetime.utcnow() + timedelta(days=REFRESH_TOKEN_EXPIRE_DAYS),
    ))
    db.commit()
    return plain


def verify_refresh_token(plain: str, db: Session) -> Optional[User]:
    """Check a refresh token: hash it, find the row, make sure it
    is not revoked and not expired. Returns the user or None.
    NOTE: this does NOT rotate. POST /auth/refresh uses
    rotate_refresh_token() below — verify-only is what logout
    and internal checks want."""
    from .models import RefreshToken

    row = db.query(RefreshToken).filter(
        RefreshToken.token_hash == hashlib.sha256(plain.encode()).hexdigest()
    ).first()
    if row is None or row.revoked or row.expires_at < datetime.utcnow():
        return None
    return db.query(User).filter(User.id == row.user_id).first()


class RefreshTokenReuse(Exception):
    """Raised when a ROTATED refresh token is presented again:
    the token was already consumed by a refresh, so somebody is
    replaying it — almost certainly a stolen token. The caller
    must revoke every refresh token the user owns."""


def rotate_refresh_token(plain: str, db: Session) -> tuple[Optional[User], Optional[str]]:
    """Phase 5 rotation: consume a refresh token and issue a new
    one. The old token is revoked + marked rotated, so it can
    never be used again. Returns (user, new_plain_token), or
    (None, None) for an unknown/expired/revoked-by-logout token.
    Raises RefreshTokenReuse if the presented token was already
    rotated — the caller revokes ALL of the user's tokens and
    answers 401. That is the standard defence: if a token was
    stolen, the thief's replay is the signal that burns every
    session, including the thief's."""
    from .models import RefreshToken

    row = db.query(RefreshToken).filter(
        RefreshToken.token_hash == hashlib.sha256(plain.encode()).hexdigest()
    ).first()
    if row is None or row.expires_at < datetime.utcnow():
        return None, None
    if row.revoked:
        if row.rotated:
            raise RefreshTokenReuse()
        return None, None  # revoked by logout — just invalid
    user = db.query(User).filter(User.id == row.user_id).first()
    if user is None:
        return None, None
    row.revoked = True
    row.rotated = True
    db.commit()
    return user, create_refresh_token(user, db)


def revoke_all_refresh_tokens(user_id: int, db: Session) -> None:
    """Burn every refresh token a user owns (reuse detection,
    password change, "sign out everywhere")."""
    from .models import RefreshToken

    db.query(RefreshToken).filter(
        RefreshToken.user_id == user_id,
        RefreshToken.revoked.is_(False),
    ).update({"revoked": True})
    db.commit()


def revoke_refresh_token(plain: str, db: Session) -> None:
    from .models import RefreshToken

    row = db.query(RefreshToken).filter(
        RefreshToken.token_hash == hashlib.sha256(plain.encode()).hexdigest()
    ).first()
    if row:
        row.revoked = True
        db.commit()


def new_verification_token() -> str:
    """One-time token for the forgot-password / email-verify stubs."""
    return secrets.token_urlsafe(32)


def hash_token(plain: str) -> str:
    return hashlib.sha256(plain.encode()).hexdigest()


def _user_from_token(token: str, db: Session) -> Optional[User]:
    """Decode a token and load the user. Returns None if the token
    is bad, expired, or the user no longer exists. We look the user
    up in the DB (instead of trusting the token's role/org claims)
    so a role change takes effect immediately."""
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        if payload.get("type", "access") != "access":
            return None  # a refresh token is not an access token
        user_id = int(payload.get("sub"))
    except (JWTError, TypeError, ValueError):
        return None
    return db.query(User).filter(User.id == user_id).first()


def get_current_user(
    request: Request,
    creds: HTTPAuthorizationCredentials = Depends(bearer),
    db: Session = Depends(get_db),
) -> User:
    """Dependency for protected routes. Token comes from the
    Authorization header first, else the "access_token" cookie
    (set by the HTML login form). No valid token -> 401."""
    token = creds.credentials if creds else request.cookies.get("access_token")
    user = _user_from_token(token, db) if token else None
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated — log in first",
        )
    return user


def get_current_user_optional(request: Request, db: Session) -> Optional[User]:
    """Same as above, but returns None instead of raising — used
    by the HTML home page, which shows a login form when logged out."""
    token = request.cookies.get("access_token")
    if not token:
        return None
    return _user_from_token(token, db)


def require_roles(*roles: str):
    """Dependency factory: require_roles("admin") returns a
    dependency that only lets admins through, else 403.
    Usage:  current_user: User = Depends(require_roles("admin"))"""
    def checker(user: User = Depends(get_current_user)) -> User:
        if user.role not in roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Requires role: {', '.join(roles)} (you are {user.role})",
            )
        return user

    return checker


def check_same_org(user: User, org_id: int):
    """Multi-tenancy guard: a user may only touch their own org's
    data. Cross-org access is a 403, never a 404 — a 404 would
    still confirm the thing exists; 403 says "not yours"."""
    if user.org_id != org_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden: that belongs to another organisation",
        )
