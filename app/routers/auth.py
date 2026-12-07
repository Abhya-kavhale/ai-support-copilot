# Auth routes — register, login, "who am I", refresh tokens,
# and the forgot-password / email-verification stubs.
#
# Register design (documented in schemas.RegisterIn too):
#   - org_name given -> create a new org, you are its first admin.
#   - org_id given   -> join that org as a customer.
#   - neither        -> 422. Both -> 422 (pick one).
# The server decides the role. Clients never pick their own.
#
# Phase 2 additions (SPEC.md section 1):
#   POST /auth/refresh — swap a refresh token for a new access token.
#   POST /auth/logout  — revoke a refresh token.
#   POST /auth/forgot-password / reset-password — STUB: the reset
#     token is logged to the console (no real email service) and,
#     in DEV_MODE only, returned in the response for testing.
#   POST /auth/request-verification / verify-email — same stub
#     pattern for email verification.

from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, Form, HTTPException, status
from fastapi.responses import RedirectResponse
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy.orm import Session

from ..config import DEV_MODE, REQUIRE_EMAIL_VERIFICATION
from ..database import get_db
from ..models import Organisation, User, VerificationToken
from ..schemas import (
    ForgotPasswordIn, RefreshIn, RegisterIn, RequestVerificationIn,
    ResetPasswordIn, TokenOut, UserOut, VerifyEmailIn,
)
from ..security import (
    RefreshTokenReuse,
    create_access_token,
    create_refresh_token,
    get_current_user,
    hash_password,
    hash_token,
    new_verification_token,
    password_needs_rehash,
    revoke_all_refresh_tokens,
    revoke_refresh_token,
    rotate_refresh_token,
    verify_password,
)


def _require_verified(user: User):
    """Phase 5: email-verification enforcement. A user whose
    email is not verified cannot log in (403, with a pointer to
    the verification endpoint). Gated by the
    REQUIRE_EMAIL_VERIFICATION flag so a throwaway demo can turn
    it off; it defaults ON. Seed users are created verified, so
    the demo logins are unaffected."""
    if REQUIRE_EMAIL_VERIFICATION and not user.email_verified:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Email not verified — request a verification link "
                   "at POST /auth/request-verification, then verify it "
                   "at POST /auth/verify-email before logging in",
        )

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/register", response_model=UserOut, status_code=201)
def register(data: RegisterIn, db: Session = Depends(get_db)):
    """Create an account. New org (org_name) -> you are admin.
    Existing org (org_id) -> you join as customer."""
    if bool(data.org_name) == bool(data.org_id):
        raise HTTPException(
            status_code=422,
            detail="Give exactly one of org_name (new org) or org_id (join org)",
        )
    if db.query(User).filter(User.email == data.email).first():
        raise HTTPException(status_code=400, detail="Email already registered")

    if data.org_id is not None:
        org = db.query(Organisation).filter(Organisation.id == data.org_id).first()
        if org is None:
            raise HTTPException(status_code=404, detail="Organisation not found")
        role = "customer"
    else:
        org = Organisation(name=data.org_name)
        db.add(org)
        db.flush()  # assigns org.id without committing yet
        role = "admin"

    user = User(
        org_id=org.id,
        email=data.email,
        hashed_password=hash_password(data.password),
        role=role,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


@router.post("/login", response_model=TokenOut)
def login(
    form: OAuth2PasswordRequestForm = Depends(),
    db: Session = Depends(get_db),
):
    """Log in with email + password, get a JWT access token.
    OAuth2PasswordRequestForm is the standard FastAPI login form:
    Swagger UI's "Authorize" button knows how to fill it in, and
    it sends username=<email>&password=<...>. Wrong password (or
    unknown email) -> 401. We return the same message for both,
    so an attacker can't probe which emails exist.
    Also returns a refresh token (stored hashed, revocable).
    Phase 5: login is refused for unverified emails (403), and a
    successful login with a legacy bcrypt hash silently re-hashes
    the password to Argon2 — the transparent migration path."""
    user = db.query(User).filter(User.email == form.username).first()
    if user is None or not verify_password(form.password, user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password",
        )
    _require_verified(user)
    if password_needs_rehash(user.hashed_password):
        user.hashed_password = hash_password(form.password)
        db.commit()
    return TokenOut(
        access_token=create_access_token(user),
        refresh_token=create_refresh_token(user, db),
        user_id=user.id,
        role=user.role,
        org_id=user.org_id,
    )


@router.post("/refresh", response_model=TokenOut)
def refresh(data: RefreshIn, db: Session = Depends(get_db)):
    """Swap a refresh token for a fresh access token — AND a fresh
    refresh token (Phase 5 rotation). The old refresh token is
    consumed: presenting it again is reuse, and reuse revokes
    every refresh token the user owns (their sessions included)
    and answers 401. A token revoked by logout is simply invalid,
    not reuse."""
    try:
        user, new_refresh = rotate_refresh_token(data.refresh_token, db)
    except RefreshTokenReuse:
        # Find whose token this was, then burn all of their tokens.
        from ..security import hash_token as _ht
        from ..models import RefreshToken as _RT
        row = db.query(_RT).filter(_RT.token_hash == _ht(data.refresh_token)).first()
        if row is not None:
            revoke_all_refresh_tokens(row.user_id, db)
        raise HTTPException(
            status_code=401,
            detail="Refresh token reuse detected — all sessions revoked. "
                   "Log in again.",
        )
    if user is None or new_refresh is None:
        raise HTTPException(status_code=401, detail="Invalid or expired refresh token")
    return TokenOut(
        access_token=create_access_token(user),
        refresh_token=new_refresh,
        user_id=user.id,
        role=user.role,
        org_id=user.org_id,
    )


@router.post("/logout")
def logout(data: RefreshIn, db: Session = Depends(get_db)):
    """Revoke a refresh token. The access token still works until
    its 60 minutes are up — that is the accepted trade-off of
    short-lived access tokens (see SPEC.md interview questions)."""
    revoke_refresh_token(data.refresh_token, db)
    return {"detail": "Logged out"}


def _issue_token(db: Session, user: User, purpose: str) -> str:
    """Create a one-time token, store only its hash, log the plain
    token (dev stub for the email that would be sent)."""
    plain = new_verification_token()
    db.add(VerificationToken(
        user_id=user.id, purpose=purpose, token_hash=hash_token(plain),
        expires_at=datetime.utcnow() + timedelta(hours=1),
    ))
    db.commit()
    print(f"[DEV] {purpose} token for {user.email}: {plain}")
    return plain


@router.post("/forgot-password")
def forgot_password(data: ForgotPasswordIn, db: Session = Depends(get_db)):
    """STUB (no email service yet): if the email exists, create a
    reset token and log it. Always returns the same message, so
    nobody can probe which emails are registered."""
    user = db.query(User).filter(User.email == data.email).first()
    out = {"detail": "If that email is registered, a password-reset link was sent."}
    if user:
        token = _issue_token(db, user, "password_reset")
        if DEV_MODE:
            out["dev_reset_token"] = token  # dev only — remove in production
    return out


@router.post("/reset-password")
def reset_password(data: ResetPasswordIn, db: Session = Depends(get_db)):
    row = db.query(VerificationToken).filter(
        VerificationToken.purpose == "password_reset",
        VerificationToken.token_hash == hash_token(data.token),
    ).first()
    if row is None or row.used or row.expires_at < datetime.utcnow():
        raise HTTPException(status_code=400, detail="Invalid or expired reset token")
    user = db.query(User).filter(User.id == row.user_id).first()
    if user is None:
        raise HTTPException(status_code=400, detail="Invalid or expired reset token")
    user.hashed_password = hash_password(data.new_password)
    row.used = True
    db.commit()
    # Phase 5: a password change signs the user out everywhere —
    # every refresh token they own is revoked, so a stolen
    # session cannot survive the reset.
    revoke_all_refresh_tokens(user.id, db)
    return {"detail": "Password updated — log in with the new password."}


@router.post("/request-verification")
def request_verification(data: RequestVerificationIn, db: Session = Depends(get_db)):
    """STUB: same pattern as forgot-password, for email verification."""
    user = db.query(User).filter(User.email == data.email).first()
    out = {"detail": "If that email is registered, a verification link was sent."}
    if user:
        token = _issue_token(db, user, "email_verify")
        if DEV_MODE:
            out["dev_verify_token"] = token  # dev only
    return out


@router.post("/verify-email")
def verify_email(data: VerifyEmailIn, db: Session = Depends(get_db)):
    row = db.query(VerificationToken).filter(
        VerificationToken.purpose == "email_verify",
        VerificationToken.token_hash == hash_token(data.token),
    ).first()
    if row is None or row.used or row.expires_at < datetime.utcnow():
        raise HTTPException(status_code=400, detail="Invalid or expired verification token")
    user = db.query(User).filter(User.id == row.user_id).first()
    if user is None:
        raise HTTPException(status_code=400, detail="Invalid or expired verification token")
    user.email_verified = True
    row.used = True
    db.commit()
    return {"detail": "Email verified."}


@router.get("/me", response_model=UserOut)
def me(current_user: User = Depends(get_current_user)):
    """Who am I? Proves your token works and shows your role/org."""
    return current_user


# --- HTML form login (no JavaScript) ---
# The plain HTML page can't set an Authorization header, so this
# route logs in from a form and stores the token in an HttpOnly
# cookie instead. Same token, same checks — different transport.

@router.post("/login-form")
def login_form(
    email: str = Form(...),
    password: str = Form(...),
    db: Session = Depends(get_db),
):
    user = db.query(User).filter(User.email == email).first()
    if user is None or not verify_password(password, user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password",
        )
    _require_verified(user)
    if password_needs_rehash(user.hashed_password):
        user.hashed_password = hash_password(password)
        db.commit()
    response = RedirectResponse(url="/", status_code=303)
    response.set_cookie(
        "access_token", create_access_token(user),
        httponly=True,  # JavaScript can't read it (XSS protection)
        samesite="lax",
    )
    return response


@router.get("/logout")
def logout_cookie():
    """Clear the cookie and go back to the login page."""
    response = RedirectResponse(url="/", status_code=303)
    response.delete_cookie("access_token")
    return response
