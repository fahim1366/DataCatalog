from __future__ import annotations

import logging
from typing import List, Optional
import uuid
from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.src.api.dependencies.rbac import UserContext, get_current_user, user_rule_matches
from backend.src.core.database import get_db_session
from backend.src.models.audit import AuditLog
from backend.src.models.identity import Group, GroupRole, Role, User, UserGroup, UserRole
from backend.src.models.rbac import (
    EntityType,
    PermissionAction,
    PermissionEffect,
    PermissionRule,
    ResourceType,
)
from backend.src.services.auth.jwt_service import (
    InactiveUserError,
    InvalidCredentialsError,
    auth_service,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/auth", tags=["Authentication"])


class LoginRequest(BaseModel):
    username_or_email: Optional[str] = Field(None, description="Username or email address")
    username: Optional[str] = Field(None, description="Username alternative")
    email: Optional[str] = Field(None, description="Email alternative")
    password: str = Field(..., min_length=1, description="Account password")


class AuthUserContext(BaseModel):
    id: str
    username: str
    email: str
    roles: List[str]
    is_superadmin: bool
    permissions: List[str] = Field(default_factory=list)


class AuthResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: AuthUserContext


async def resolve_effective_permissions(
    session: AsyncSession,
    user: User,
    role_ids: Optional[List[uuid.UUID]] = None,
    role_names: Optional[List[str]] = None,
    user_ctx: Optional[UserContext] = None,
) -> List[str]:
    """
    Computes effective uppercase permission action strings for an authenticated user
    by querying PermissionRule via unified user_rule_matches(user_ctx) with DENY precedence.
    SuperAdmin receives all permissions unconditionally.
    """
    if user.is_superadmin:
        return [action.value for action in PermissionAction]

    if user_ctx is None:
        direct_roles = list(role_ids or [])
        groups_stmt = (
            select(UserGroup.group_id)
            .join(Group, Group.id == UserGroup.group_id)
            .where(UserGroup.user_id == user.id, Group.is_active == True)
        )
        group_ids = list((await session.execute(groups_stmt)).scalars().all())
        group_role_ids: List[uuid.UUID] = []
        if group_ids:
            group_roles_stmt = select(GroupRole.role_id).where(GroupRole.group_id.in_(group_ids))
            group_role_ids = list((await session.execute(group_roles_stmt)).scalars().all())
        all_role_ids = list(set(direct_roles + group_role_ids))
        user_ctx = UserContext(
            user=user,
            role_ids=all_role_ids,
            is_superadmin=False,
            group_ids=group_ids,
            direct_role_ids=direct_roles,
        )

    stmt = select(PermissionRule).where(user_rule_matches(user_ctx))
    rules = (await session.execute(stmt)).scalars().all()

    allowed: set[str] = set()
    denied: set[str] = set()
    for rule in rules:
        if rule.effect == PermissionEffect.ALLOW:
            allowed.add(rule.action.value)
        elif rule.effect == PermissionEffect.DENY:
            if rule.resource_type == ResourceType.GLOBAL or rule.action not in (
                PermissionAction.VIEW_METADATA,
                PermissionAction.EDIT_DESCRIPTION,
            ):
                denied.add(rule.action.value)

    return sorted(allowed - denied)


@router.post(
    "/login",
    response_model=AuthResponse,
    summary="Authenticate user and receive JWT access token",
)
async def login(
    payload: LoginRequest,
    request: Request,
    db: AsyncSession = Depends(get_db_session),
) -> AuthResponse:
    """
    Authenticates user credentials against Argon2id hashes, validates account active status,
    and returns a signed JWT access token with effective permissions.
    """
    identifier = payload.username_or_email or payload.username or payload.email
    if not identifier:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="A username, username_or_email, or email must be provided.",
        )

    try:
        user = await auth_service.authenticate_user(
            session=db,
            username_or_email=identifier,
            password=payload.password,
        )
    except InvalidCredentialsError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid username or password.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    except InactiveUserError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc

    roles = await auth_service.get_user_roles(db, user.id)

    # Get role IDs
    role_ids_stmt = select(UserRole.role_id).where(UserRole.user_id == user.id)
    role_ids_res = await db.execute(role_ids_stmt)
    role_ids = list(role_ids_res.scalars().all())

    permissions = await resolve_effective_permissions(db, user, role_ids, roles)

    # Log USER_LOGIN audit event
    audit_entry = AuditLog(
        actor_id=user.id,
        actor_username=user.username,
        ip_address=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
        action="USER_LOGIN",
        entity_type=EntityType.USER,
        entity_id=user.id,
        diff_jsonb={"event": "user_logged_in", "username": user.username},
    )
    db.add(audit_entry)
    await db.commit()

    token = auth_service.create_access_token(
        data={
            "sub": str(user.id),
            "username": user.username,
            "email": user.email,
            "roles": roles,
            "is_superadmin": user.is_superadmin,
            "permissions": permissions,
        }
    )

    user_ctx = AuthUserContext(
        id=str(user.id),
        username=user.username,
        email=user.email,
        roles=roles,
        is_superadmin=user.is_superadmin,
        permissions=permissions,
    )

    return AuthResponse(
        access_token=token,
        token_type="bearer",
        user=user_ctx,
    )


@router.post(
    "/logout",
    status_code=status.HTTP_200_OK,
    summary="Sign out user and emit audit log",
)
async def logout(
    request: Request,
    user_ctx: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> dict:
    audit_entry = AuditLog(
        actor_id=user_ctx.user_id,
        actor_username=user_ctx.user.username,
        ip_address=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
        action="USER_LOGOUT",
        entity_type=EntityType.USER,
        entity_id=user_ctx.user_id,
        diff_jsonb={"event": "user_logged_out", "username": user_ctx.user.username},
    )
    db.add(audit_entry)
    await db.commit()
    return {"message": "Logged out successfully"}


@router.get(
    "/me",
    response_model=AuthUserContext,
    summary="Get current authenticated user claims",
)
async def get_current_user_profile(
    user_ctx: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> AuthUserContext:
    """
    Returns the authenticated user context extracted from JWT claims with permissions.
    """
    roles = await auth_service.get_user_roles(db, user_ctx.user_id)
    permissions = await resolve_effective_permissions(
        db, user_ctx.user, user_ctx.role_ids, roles, user_ctx=user_ctx
    )

    return AuthUserContext(
        id=str(user_ctx.user_id),
        username=user_ctx.user.username,
        email=user_ctx.user.email,
        roles=roles,
        is_superadmin=user_ctx.is_superadmin,
        permissions=permissions,
    )
