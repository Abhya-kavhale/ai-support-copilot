# Platform admin routes (Phase 5: Super Admin).
#
# The Super Admin is a platform-level admin, not a company admin:
# they belong to the special "Platform" organisation (seeded by
# seed.py as super@platform.test) and they manage ORGANISATIONS,
# not tickets. A Company Admin runs one org; a Super Admin runs
# the platform all orgs live on.
#
#   GET  /platform/orgs            list every organisation
#   POST /platform/orgs            create an organisation
#   GET  /platform/orgs/{id}/users list that org's users
#   GET  /platform/users           list every user, all orgs
#   PATCH /platform/users/{id}/role  change ANY user's role
#        (the only way to grant/revoke super_admin — a Company
#        Admin's PATCH /users/{id}/role can never set it)
#
# Every route requires require_roles("super_admin"). A Company
# Admin hitting any of these gets 403 — that boundary is the
# test in tests/test_phase5.py. Super Admins never touch
# tickets, documents or copilot data: those stay org-scoped,
# and the platform role is for administration, not snooping.

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import Organisation, Ticket, User
from ..schemas import OrgCreate, OrgOut, RoleUpdate, UserOut
from ..security import require_roles

router = APIRouter(prefix="/platform", tags=["platform"])


@router.get("/orgs", response_model=list[OrgOut])
def list_orgs(
    _super: User = Depends(require_roles("super_admin")),
    db: Session = Depends(get_db),
):
    """Every organisation on the platform, with user/ticket counts."""
    orgs = db.query(Organisation).order_by(Organisation.id).all()
    out = []
    for org in orgs:
        out.append(OrgOut(
            id=org.id, name=org.name, created_at=org.created_at,
            user_count=db.query(func.count(User.id)).filter(User.org_id == org.id).scalar(),
            ticket_count=db.query(func.count(Ticket.id)).filter(Ticket.org_id == org.id).scalar(),
        ))
    return out


@router.post("/orgs", response_model=OrgOut, status_code=201)
def create_org(
    data: OrgCreate,
    _super: User = Depends(require_roles("super_admin")),
    db: Session = Depends(get_db),
):
    """Create an organisation (e.g. onboarding a new customer
    company). The org starts empty — its first admin registers
    with org_name... no: with org_id, then a Super Admin promotes
    them, or the company self-registers via /auth/register."""
    if db.query(Organisation).filter(Organisation.name == data.name).first():
        raise HTTPException(status_code=400, detail="Organisation already exists")
    org = Organisation(name=data.name)
    db.add(org)
    db.commit()
    db.refresh(org)
    return OrgOut(id=org.id, name=org.name, created_at=org.created_at,
                  user_count=0, ticket_count=0)


@router.get("/orgs/{org_id}/users", response_model=list[UserOut])
def list_org_users(
    org_id: int,
    _super: User = Depends(require_roles("super_admin")),
    db: Session = Depends(get_db),
):
    org = db.query(Organisation).filter(Organisation.id == org_id).first()
    if org is None:
        raise HTTPException(status_code=404, detail="Organisation not found")
    return db.query(User).filter(User.org_id == org_id).order_by(User.id).all()


@router.get("/users", response_model=list[UserOut])
def list_all_users(
    _super: User = Depends(require_roles("super_admin")),
    db: Session = Depends(get_db),
):
    """Every user on the platform, across all organisations."""
    return db.query(User).order_by(User.id).all()


@router.patch("/users/{user_id}/role", response_model=UserOut)
def change_any_role(
    user_id: int,
    data: RoleUpdate,
    super_admin: User = Depends(require_roles("super_admin")),
    db: Session = Depends(get_db),
):
    """Change any user's role, in any org — including granting
    super_admin (the one thing a Company Admin can never do).
    You still can't change your own role: locking yourself out
    of the platform is not a feature."""
    target = db.query(User).filter(User.id == user_id).first()
    if target is None:
        raise HTTPException(status_code=404, detail="User not found")
    if target.id == super_admin.id:
        raise HTTPException(status_code=400, detail="You can't change your own role")
    target.role = data.role
    db.commit()
    db.refresh(target)
    return target
