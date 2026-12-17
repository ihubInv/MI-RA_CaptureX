"""Login and roles (FR-30, NFR-11).

Roles, each including the ones before it: viewer < operator < approver < admin.
Write actions always need a login. Reads are open on the lab LAN unless
``auth.require_login_for_read`` is true in settings.yaml.
"""

from __future__ import annotations

import datetime as dt
import os
import secrets
from dataclasses import dataclass
from typing import Callable, Optional

import jwt
from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from ..config import settings
from ..db import models as m
from ..db.repository import ROLES, DomainError

bearer = HTTPBearer(auto_error=False)
_secret: Optional[str] = None


def jwt_secret() -> str:
    global _secret
    s = os.environ.get("VRCS_JWT_SECRET")
    if s:
        return s
    if _secret is None:
        # Development only: tokens stop working when the API restarts.
        _secret = secrets.token_urlsafe(32)
    return _secret


@dataclass
class Principal:
    id: Optional[int]
    name: str
    role: str

    def has(self, role: str) -> bool:
        return ROLES.index(self.role) >= ROLES.index(role)


ANONYMOUS = Principal(None, "anonymous", "viewer")


def issue_token(user: m.User) -> dict:
    hours = float(settings()["auth"].get("token_hours", 12))
    exp = dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=hours)
    token = jwt.encode({"sub": str(user.id), "name": user.name, "role": user.role, "exp": exp}, jwt_secret(), algorithm="HS256")
    return {"access_token": token, "token_type": "bearer", "name": user.name, "role": user.role, "expires_at": exp.isoformat()}


def decode_token(token: str) -> Principal:
    try:
        p = jwt.decode(token, jwt_secret(), algorithms=["HS256"])
    except jwt.ExpiredSignatureError:
        raise DomainError("TOKEN_EXPIRED", "login expired; sign in again", 401)
    except jwt.InvalidTokenError:
        raise DomainError("BAD_TOKEN", "invalid login token", 401)
    if p.get("role") not in ROLES:
        raise DomainError("BAD_TOKEN", "invalid role in token", 401)
    return Principal(int(p["sub"]), p.get("name", ""), p["role"])


def current_principal(request: Request, cred: Optional[HTTPAuthorizationCredentials] = Depends(bearer)) -> Principal:
    token = cred.credentials if cred else request.query_params.get("token")
    if token:
        return decode_token(token)
    return ANONYMOUS


def require(role: str) -> Callable[[Principal], Principal]:
    def dep(p: Principal = Depends(current_principal)) -> Principal:
        if role == "viewer" and p is ANONYMOUS and not settings()["auth"].get("require_login_for_read", False):
            return p
        if p is ANONYMOUS:
            raise DomainError("LOGIN_REQUIRED", "sign in to do this", 401)
        if not p.has(role):
            raise DomainError("FORBIDDEN", f"needs the {role} role (you are {p.role})", 403)
        return p

    return dep
