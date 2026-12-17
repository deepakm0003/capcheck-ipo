"""Dependencies shared by the API routers: services, the signed-in user and role checks."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, HTTPException, Request

from capcheck.audit.chain import AuditLog
from capcheck.audit.checkpoints import Checkpoints
from capcheck.auth import Role, User, UserDirectory, read_token
from capcheck.config import get_settings
from capcheck.ingest.scan import VirusScanner
from capcheck.ingest.storage import ObjectStore
from capcheck.services import get_audit_log, get_checkpoints, get_repo, get_scanner, get_store
from capcheck.store.repo import Repository

RepoDep = Annotated[Repository, Depends(get_repo)]
StoreDep = Annotated[ObjectStore, Depends(get_store)]
AuditDep = Annotated[AuditLog, Depends(get_audit_log)]
CheckpointsDep = Annotated[Checkpoints | None, Depends(get_checkpoints)]
ScannerDep = Annotated[VirusScanner, Depends(get_scanner)]


SESSION_COOKIE = "capcheck_session"
CSRF_HEADER, CSRF_VALUE = "x-requested-with", "capcheck"
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def get_users() -> UserDirectory:
    return UserDirectory(get_settings().users_file)


UsersDep = Annotated[UserDirectory, Depends(get_users)]


def secret() -> bytes:
    return get_settings().session_secret.get_secret_value().encode("utf-8")


def current_user(request: Request, users: UsersDep) -> User:
    token = request.cookies.get(SESSION_COOKIE)
    claims = read_token(token, secret()) if token else None
    if claims is None:
        raise HTTPException(status_code=401, detail="sign in first")
    user = users.get(claims[0])
    if user is None or user.role.value != claims[1]:
        raise HTTPException(status_code=401, detail="your session is no longer valid; sign in again")
    return user


def require(*roles: Role):
    allowed = ", ".join(r.value for r in roles)

    def dependency(user: Annotated[User, Depends(current_user)]) -> User:
        if user.role not in roles:
            raise HTTPException(status_code=403, detail=f"a {user.role.value} cannot do this; needs: {allowed}")
        return user

    return dependency


UserDep = Annotated[User, Depends(current_user)]
MakerDep = Annotated[User, Depends(require(Role.MAKER))]
CheckerDep = Annotated[User, Depends(require(Role.CHECKER))]
PreparerOrCheckerDep = Annotated[User, Depends(require(Role.MAKER, Role.CHECKER))]
AdminDep = Annotated[User, Depends(require(Role.ADMIN))]
