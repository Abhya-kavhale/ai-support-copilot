# User management routes — admin only.
#
# Why admin only? Changing roles is the most powerful action in
# the system after creating the org: promote a customer to agent
# and they can suddenly see every ticket in the org. So both
# routes require require_roles("admin"), and both scope to the
# admin's OWN org — an admin of org A can't even list org B's
# users (they get an empty list / 403, never org B's data).

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import User
from ..schemas import RoleUpdate, UserOut
from ..security import check_same_org, get_current_user, require_roles

router = APIRouter(prefix="/users", tags=["users"])


@router.get("", response_model=list[UserOut])
def list_users(
    admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
):
    """List every user in YOUR organisation."""
    return (
        db.query(User)
        .filter(User.org_id == admin.org_id)
        .order_by(User.id)
        .all()
    )


@router.patch("/{user_id}/role", response_model=UserOut)
def change_role(
    user_id: int,
    data: RoleUpdate,
    admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
):
    """Change a user's role (e.g. promote a customer to agent).
    Target must be in your org, and you can't change your own
    role — otherwise you could lock yourself out of admin.
    Phase 5: a Company Admin can never grant super_admin — that
    is a platform action, only POST /platform/users/{id}/role
    (Super Admin) can do it."""
    target = db.query(User).filter(User.id == user_id).first()
    if target is None:
        raise HTTPException(status_code=404, detail="User not found")
    check_same_org(admin, target.org_id)
    if data.role == "super_admin":
        raise HTTPException(
            status_code=403,
            detail="Only a Super Admin can grant the super_admin role "
                   "(see POST /platform/users/{id}/role)",
        )
    if target.id == admin.id:
        raise HTTPException(
            status_code=400, detail="You can't change your own role"
        )
    target.role = data.role
    db.commit()
    db.refresh(target)
    return target
