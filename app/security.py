import os
from datetime import UTC, datetime, timedelta
from typing import Annotated

import jwt
from argon2 import PasswordHasher
from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from . import texts
from .db import DB
from .models import Audit, User

secret = os.environ["JWT_SECRET"]
if len(secret) < 32:
    raise RuntimeError("Потрібен JWT_SECRET довжиною від 32 символів")
hasher = PasswordHasher()


def issue(user):
    return jwt.encode(
        {
            "sub": str(user.id),
            "exp": datetime.now(UTC) + timedelta(hours=1),
            "ver": user.auth_version,
        },
        secret,
        algorithm="HS256",
    )


def current(
    db: DB,
    auth: Annotated[
        HTTPAuthorizationCredentials | None, Depends(HTTPBearer(auto_error=False))
    ],
):
    error = HTTPException(
        401, texts.SIGN_IN, headers={"WWW-Authenticate": "Bearer"}
    )
    if not auth:
        raise error
    try:
        data = jwt.decode(
            auth.credentials,
            secret,
            algorithms=["HS256"],
            options={"require": ["sub", "exp"]},
        )
        user = db.get(User, int(data["sub"]))
    except (jwt.InvalidTokenError, ValueError):
        raise error
    if not user or not user.active or data.get("ver", 0) != user.auth_version:
        raise error
    return user


Me = Annotated[User, Depends(current)]


def editor(db: DB, user: Me):
    if user.role != "admin":
        db.add(Audit(actor_id=user.id, action="access.denied"))
        db.commit()
        raise HTTPException(403, texts.EDITOR_REQUIRED)
    return user


Admin = Annotated[User, Depends(editor)]
