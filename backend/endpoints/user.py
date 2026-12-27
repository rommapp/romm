import asyncio
import html
import secrets
from typing import Annotated, Any, Final
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from fastapi import Body, Form, HTTPException
from fastapi import Path as PathVar
from fastapi import Query, Request, status
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from pydantic import Field

from adapters.services.steam import SteamOpenIDService
from config import STEAM_API_KEY
from decorators.auth import protected_route
from endpoints.forms.identity import UserForm
from endpoints.responses import TaskExecutionResponse
from endpoints.responses.base import BaseModel
from endpoints.responses.identity import (
    InviteLinkSchema,
    SteamLoginSchema,
    UserSchema,
)
from endpoints.tasks import assert_task_worker, build_task_execution_response
from exceptions.database_exceptions import LastAdminError
from handler.audit_handler import (
    AuditActor,
    AuditTarget,
    change,
    changed_fields,
    client_ip,
    record,
)
from handler.auth.base_handler import MAX_INVITE_EXPIRY_SECONDS, auth_handler
from handler.auth.constants import Scope
from handler.auth.dependencies import (
    assert_admin_for_admin,
    assert_can,
    get_permissions,
)
from handler.auth.oidc_avatar import discard_oidc_avatar
from handler.auth.password_attempts import TooManyPasswordAttemptsException
from handler.auth.permission_events import apply_role_change
from handler.auth.sign_in_failures import record_login_failure
from handler.database import (
    db_client_token_handler,
    db_device_handler,
    db_steam_library_handler,
    db_user_handler,
)
from handler.device_install import device_install_handler
from handler.filesystem import fs_app_data_handler, fs_asset_handler
from handler.filesystem.assets_handler import (
    build_asset_file_response,
    validate_image_upload,
)
from handler.notification_handler import notify
from handler.play_session_handler import queue_ra_progress_sync
from handler.redis_handler import QUEUES_BY_NAME
from handler.socket_handler import close_client_token_sockets
from handler.steam_library.account import (
    link_steam_profile,
    resolve_steam_account,
    unlink_steam_profile,
)
from handler.steam_library.client import STEAM_API_KEY_REQUIRED, SteamLibraryError
from islands.streaming.containers import ra_login
from islands.streaming.sessions.revocation import enforce_access
from logger.logger import log
from models.audit_event import AuditAction
from models.notification import NotificationKind, NotificationLevel
from models.permission import PermAction, PermEntity
from models.user import TEXT_FIELD_LENGTH, Role, User
from tasks.registry import (
    SYNC_STEAM_LIBRARIES_SPEC,
    SYNC_STEAM_LIBRARIES_TASK,
    enqueue_task,
)
from utils.background_tasks import fire_and_forget
from utils.json_module import loads_strict
from utils.rate_limit import enforce_rate_limit
from utils.router import APIRouter
from utils.urls import get_public_base_url
from utils.validation import (
    ValidationError,
    validate_email,
    validate_password,
    validate_username,
)

# One login2 call per click; this caps password guessing through RomM.
RA_LINK_RATE_LIMIT: Final = 5
RA_LINK_RATE_LIMIT_WINDOW_SECONDS: Final = 60
# RA allows far shorter passwords; this only bounds the request size.
RA_PASSWORD_MAX_LENGTH: Final = 256

router = APIRouter(
    prefix="/users",
    tags=["users"],
)


# What a user edit reports; ui_settings and avatars change too often to be news.
_USER_EDIT_AUDIT_FIELDS: Final = (
    "username",
    "email",
    "hashed_password",
    "role",
    "enabled",
    "ra_username",
)


def _record_user_edit(
    request: Request, before: User, after: User, cleaned_data: dict[str, Any]
) -> None:
    changed = changed_fields(
        before, after, [f for f in _USER_EDIT_AUDIT_FIELDS if f in cleaned_data]
    )
    if not changed:
        return
    data: dict[str, Any] = {
        "changed": ["password" if f == "hashed_password" else f for f in changed]
    }
    for field in ("username", "role", "enabled"):
        if field in changed:
            data[field] = change(before, after, field)
    record(AuditAction.USER_EDIT, request, AuditTarget.of_user(after), data)


async def _submitted_value(
    request: Request, name: str, parsed: str | None
) -> str | None:
    """Return a form-model field, keeping a submitted "" the model reads as absent."""
    if parsed is None and (await request.form()).get(name) == "":
        return ""
    return parsed


async def _verify_account_holder(
    request: Request, db_user: User, current_password: str | None
) -> None:
    """Require password or session proof for sensitive self-edits."""
    if db_user.has_password:
        if not current_password:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Your current password is required to change your username, password or email",
            )
        # bcrypt takes ~250ms, which would stall the event loop.
        try:
            matches = await asyncio.to_thread(
                auth_handler.check_password_attempt,
                db_user.username,
                current_password,
                db_user.hashed_password,
                client_ip(request),
            )
        except TooManyPasswordAttemptsException:
            record_login_failure(request, db_user.username, "confirm", "limited")
            raise  # route-errors: raises 429
        if not matches:
            record_login_failure(request, db_user.username, "confirm", "credentials")
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Current password is incorrect",
            )
        return

    # With no password to check, only a sign-in session (OIDC, for these
    # accounts) proves the holder; long-lived tokens are refused.
    if not auth_handler.is_session_authenticated(request, db_user.username):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Sign in to the web interface to change the username, password or email of this account",
        )


def _assert_can_manage_user(request: Request, target: User) -> None:
    """Allow acting on yourself, or on another user with USERS_WRITE in the credential."""
    if target.id == request.user.id:
        return
    if Scope.USERS_WRITE not in request.auth.scopes:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Forbidden")
    assert_admin_for_admin(
        request, target.role, "Only an administrator can manage admin users"
    )


@protected_route(
    router.post,
    "",
    [],
    status_code=status.HTTP_201_CREATED,
    responses={
        status.HTTP_400_BAD_REQUEST: {
            "description": "A field is invalid, or the username or email is already taken."
        },
        status.HTTP_403_FORBIDDEN: {
            "description": (
                "An admin exists and the caller lacks the `users.write` scope, or"
                " the new user is an admin and the caller is not one."
            )
        },
    },
)
def add_user(
    request: Request,
    username: str = Body(..., embed=True),
    email: str = Body(..., embed=True),
    password: str = Body(..., embed=True),
    role: str = Body(..., embed=True),
) -> UserSchema:
    """Create a user. Before the first admin exists, any caller can create one."""

    admins_exist = len(db_user_handler.get_admin_users()) > 0

    # If there are admin users already, enforce the USERS_WRITE scope.
    if Scope.USERS_WRITE not in request.auth.scopes and admins_exist:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden",
        )

    coerced_role = Role.coerce(role)
    if admins_exist:
        assert_admin_for_admin(
            request, coerced_role, "Only an administrator can create admin users"
        )

    try:
        validate_username(username)
        validate_password(password)
        validate_email(email)
    except ValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=exc.message,
        ) from exc

    if db_user_handler.get_user_by_username(username):
        msg = f"Username {username} already exists"
        log.error(msg)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=msg,
        )

    if email and db_user_handler.get_user_by_email(email):
        msg = f"User with email {email} already exists"
        log.error(msg)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=msg,
        )

    user = User(
        username=username.lower(),
        hashed_password=auth_handler.get_password_hash(password),
        email=email.lower() or None,
        role=coerced_role,
    )

    created_user = db_user_handler.add_user(user)
    record(
        AuditAction.USER_CREATE,
        request,
        AuditTarget.of_user(created_user),
        {"role": created_user.role},
    )

    return UserSchema.model_validate(created_user)


@protected_route(
    router.post,
    "/invite-link",
    [Scope.USERS_WRITE],
    status_code=status.HTTP_201_CREATED,
    responses={
        status.HTTP_400_BAD_REQUEST: {
            "description": "The role is not valid, or the expiration is not positive or is too long."
        },
        status.HTTP_403_FORBIDDEN: {
            "description": "The link is for an admin, and the caller is not one."
        },
    },
)
def create_invite_link(
    request: Request,
    role: Annotated[
        str,
        Query(
            description=(
                "The role of the invited user: `user` or `admin`. Only an admin"
                " can invite an admin."
            )
        ),
    ],
    expiration: Annotated[
        int | None,
        Query(
            description=(
                "The lifetime of the link, in seconds. Defaults to"
                " `INVITE_TOKEN_EXPIRY_SECONDS`, which is 600 unless changed. The"
                " maximum is 30 days, or that default if it is longer."
            )
        ),
    ] = None,
) -> InviteLinkSchema:
    """Create an invite link that lets someone register a user with the given role. It stops working if the caller loses the right to create it."""

    if role not in [r.value for r in Role]:
        msg = f"Role {role} is not valid"
        log.error(msg)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=msg,
        )

    assert_admin_for_admin(
        request,
        Role.coerce(role),
        "Only an administrator can create admin invite links",
    )

    if expiration is not None and expiration <= 0:
        msg = "Invite link expiration must be a positive integer"
        log.error(msg)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=msg,
        )

    if expiration is not None and expiration > MAX_INVITE_EXPIRY_SECONDS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invite link expiration must be at most {MAX_INVITE_EXPIRY_SECONDS} seconds",
        )

    token = auth_handler.generate_invite_link_token(
        request.user, role=role, expiration=expiration
    )
    return InviteLinkSchema.from_token(token)


@router.post(
    "/register",
    status_code=status.HTTP_201_CREATED,
    responses={
        status.HTTP_400_BAD_REQUEST: {
            "description": (
                "The invite token is not valid or already used, a field is invalid,"
                " or the username or email is already taken."
            )
        }
    },
)
def create_user_from_invite(
    request: Request,
    username: str = Body(..., embed=True),
    email: str = Body(..., embed=True),
    password: str = Body(..., embed=True),
    token: str = Body(..., embed=True),
) -> UserSchema:
    """Register a user from an invite link. The new user gets the role the link was created for."""

    # Ahead of the "already exists" checks, which would otherwise enumerate
    # accounts for an invalid token. Not consumed, so a retry keeps the invite.
    auth_handler.assert_invite_link_token_valid(token)

    try:
        validate_username(username)
        validate_password(password)
        validate_email(email)
    except ValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=exc.message,
        ) from exc

    if db_user_handler.get_user_by_username(username):
        msg = f"Username {username} already exists"
        log.error(msg)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=msg,
        )

    if email and db_user_handler.get_user_by_email(email):
        msg = f"User with email {email} already exists"
        log.error(msg)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=msg,
        )

    role = auth_handler.consume_invite_link_token(token)
    user = User(
        username=username.lower(),
        hashed_password=auth_handler.get_password_hash(password),
        email=email.lower() or None,
        role=Role.coerce(role),
    )

    created_user = db_user_handler.add_user(user)
    record(
        AuditAction.USER_REGISTER,
        AuditActor.for_user(created_user, ip_address=client_ip(request)),
        AuditTarget.of_user(created_user),
        {"role": created_user.role, "via": "invite"},
    )

    return UserSchema.model_validate(created_user)


@protected_route(router.get, "", [Scope.USERS_READ])
def get_users(request: Request) -> list[UserSchema]:
    """List all users."""

    return [UserSchema.model_validate(u) for u in db_user_handler.get_users()]


@protected_route(router.get, "/identifiers", [Scope.USERS_READ])
def get_user_identifiers(
    request: Request,
) -> list[int]:
    """List the IDs of all users."""

    users = db_user_handler.get_users(only_fields=[User.id])
    return [u.id for u in users]


@protected_route(router.get, "/me", [Scope.ME_READ])
def get_current_user(request: Request) -> UserSchema | None:
    """Get the user making the request."""

    return UserSchema.from_orm_with_request(request.user, request)


@protected_route(
    router.get,
    "/{id}",
    [Scope.USERS_READ],
    responses={status.HTTP_404_NOT_FOUND: {"description": "No user has this ID."}},
)
def get_user(
    request: Request, id: Annotated[int, PathVar(description="The ID of the user.")]
) -> UserSchema:
    """Get a user by ID."""

    user = db_user_handler.get_user(id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    return UserSchema.model_validate(user)


@protected_route(
    router.get,
    "/{id}/avatar",
    [Scope.ASSETS_READ],
    responses={
        status.HTTP_404_NOT_FOUND: {
            "description": "No user has this ID, or the user has no avatar."
        }
    },
)
def get_user_avatar(
    request: Request,
    id: Annotated[int, PathVar(description="The ID of the user.", ge=1)],
) -> FileResponse:
    """Serve a user's avatar image. Avatars are public to any authenticated
    user (rendered next to community content, activity, and user lists)."""
    user = db_user_handler.get_user(id)
    if not user or not user.avatar_path:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Avatar not found"
        )

    try:
        file_path = fs_asset_handler.validate_path(user.avatar_path)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Avatar not found"
        ) from None

    if not file_path.exists() or not file_path.is_file():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Avatar not found"
        )

    return build_asset_file_response(file_path)


@protected_route(
    router.put,
    "/{id}",
    [Scope.ME_WRITE],
    responses={
        status.HTTP_400_BAD_REQUEST: {
            "description": "A field is invalid or already taken, the current password is missing, or the change would demote or disable the last enabled admin."
        },
        status.HTTP_403_FORBIDDEN: {
            "description": "The caller cannot manage this user, the current password is wrong, or the email is managed by the identity provider."
        },
        status.HTTP_404_NOT_FOUND: {"description": "No user has this ID."},
        status.HTTP_429_TOO_MANY_REQUESTS: {
            "description": "This address tried too many wrong passwords for the user recently."
        },
    },
)
async def update_user(
    request: Request,
    id: Annotated[int, PathVar(description="The ID of the user.")],
    form_data: Annotated[UserForm, Form()],
) -> UserSchema:
    """Update a user. Changing your own username, password or email needs your current password."""

    db_user = db_user_handler.get_user(id)
    if not db_user:
        msg = f"Username with id {id} not found"
        log.error(msg)
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=msg)

    _assert_can_manage_user(request, db_user)

    email = await _submitted_value(request, "email", form_data.email)
    ra_username = await _submitted_value(request, "ra_username", form_data.ra_username)

    # Usernames and emails match case-insensitively, so a case-only edit is no change.
    new_username = (
        form_data.username
        if form_data.username and form_data.username.lower() != db_user.username.lower()
        else None
    )
    new_email = (
        email
        if email is not None and email.lower() != (db_user.email or "").lower()
        else None
    )

    if (
        db_user.id == request.user.id
        and new_email is not None
        and db_user.email_managed_by_oidc
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Your email is managed by your identity provider",
        )

    # Login is by username, so renaming locks the owner out as surely as a new password.
    if db_user.id == request.user.id and (
        new_username or form_data.password or new_email is not None
    ):
        await _verify_account_holder(request, db_user, form_data.current_password)

    cleaned_data: dict[str, Any] = {}

    if new_username:
        try:
            validate_username(new_username)
        except ValidationError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=exc.message,
            ) from exc

        if db_user_handler.get_user_by_username(new_username):
            msg = f"Username {new_username} already exists"
            log.error(msg)
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=msg,
            )

        cleaned_data["username"] = new_username.lower()

    if form_data.password:
        try:
            validate_password(form_data.password)
        except ValidationError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=exc.message,
            ) from exc
        cleaned_data["hashed_password"] = await asyncio.to_thread(
            auth_handler.get_password_hash, form_data.password
        )

    if new_email is not None:
        try:
            validate_email(new_email)
        except ValidationError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=exc.message,
            ) from exc

        if new_email and db_user_handler.get_user_by_email(new_email):
            msg = f"User with email {new_email} already exists"
            log.error(msg)
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=msg,
            )

        cleaned_data["email"] = new_email.lower() or None

    # You can't change your own role
    if form_data.role and request.user.id != id:
        cleaned_data["role"] = Role.coerce(form_data.role)
        assert_admin_for_admin(
            request,
            cleaned_data["role"],
            "Only an administrator can grant the admin role",
        )

    # You can't disable yourself
    if form_data.enabled is not None and request.user.id != id:
        cleaned_data["enabled"] = form_data.enabled

    # The synced progression belongs to the previously linked profile.
    if ra_username:
        cleaned_data["ra_username"] = ra_username
        if ra_username != db_user.ra_username:
            cleaned_data["ra_progression"] = {}
    elif ra_username == "" and db_user.ra_username:
        cleaned_data["ra_username"] = None
        cleaned_data["ra_progression"] = {}

    if form_data.ui_settings is not None:
        try:
            ui_settings = loads_strict(form_data.ui_settings)
            if not isinstance(ui_settings, dict):
                msg = "Invalid ui_settings JSON: not an object"
                log.error(msg)
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=msg,
                )
            cleaned_data["ui_settings"] = ui_settings
        except ValueError as exc:
            msg = f"Invalid ui_settings JSON: {str(exc)}"
            log.error(msg)
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=msg,
            ) from exc

    if form_data.avatar is not None and form_data.avatar.filename is not None:
        safe_extension = validate_image_upload(form_data.avatar, label="Avatar")

        user_avatar_path = fs_asset_handler.build_avatar_path(user=db_user)
        file_name = f"avatar.{safe_extension}"

        await fs_asset_handler.write_file(
            file=form_data.avatar.file, path=user_avatar_path, filename=file_name
        )
        file_location = f"{user_avatar_path}/{file_name}"
        cleaned_data["avatar_path"] = file_location

    if cleaned_data:
        # Sessions are keyed by username, so the old one is what identifies
        # them once the update has renamed the account.
        previous_username = db_user.username
        creds_updated = cleaned_data.get("username") or cleaned_data.get(
            "hashed_password"
        )
        disabled = cleaned_data.get("enabled") is False

        try:
            await auth_handler.apply_user_update(
                id,
                cleaned_data,
                revoke_sessions_for=(
                    previous_username if creds_updated or disabled else None
                ),
                keep_an_admin=True,
            )
        except LastAdminError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="You cannot demote or disable the last enabled admin",
            ) from exc

        if "avatar_path" in cleaned_data:
            await discard_oidc_avatar(db_user.avatar_path)

        # The linked login belongs to one RA account; naming another drops it.
        if (
            "ra_username" in cleaned_data
            and cleaned_data["ra_username"] != db_user.ra_username
        ):
            ra_login.drop_ra_login_not_for(id, cleaned_data["ra_username"])

        if creds_updated and request.user.id == id:
            request.session.clear()

        # A role change alters the user's effective permissions; tell their UI.
        if "role" in cleaned_data:
            if changed_user := db_user_handler.get_user(id):
                await apply_role_change(changed_user)
            if cleaned_data["role"] != db_user.role:
                await notify(
                    id,
                    NotificationKind.ROLE_CHANGED,
                    NotificationLevel.INFO,
                    {"role": cleaned_data["role"]},
                    actor_id=request.user.id,
                )

        if disabled:
            await close_client_token_sockets(
                db_client_token_handler.get_token_ids_by_users([id])
            )
            fire_and_forget(enforce_access([id]))

    before = db_user
    db_user = db_user_handler.get_user(id)
    if not db_user:
        msg = f"Username with id {id} not found"
        log.error(msg)
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=msg)
    _record_user_edit(request, before, db_user, cleaned_data)

    return UserSchema.model_validate(db_user)


@protected_route(
    router.delete,
    "/{id}",
    [Scope.USERS_WRITE],
    responses={
        status.HTTP_400_BAD_REQUEST: {
            "description": "The user is the caller, or the last enabled admin."
        },
        status.HTTP_403_FORBIDDEN: {
            "description": "The caller may not delete users, or the user is an admin and the caller is not one."
        },
        status.HTTP_404_NOT_FOUND: {"description": "No user has this ID."},
    },
)
async def delete_user(
    request: Request,
    id: Annotated[int, PathVar(description="The ID of the user.", ge=1)],
) -> None:
    """Delete a user by ID."""

    assert_can(get_permissions(request), PermEntity.USERS, PermAction.DELETE)

    user = db_user_handler.get_user(id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    # You can't delete the user you're logged in as
    if request.user.id == id:
        raise HTTPException(status_code=400, detail="You cannot delete yourself")

    _assert_can_manage_user(request, user)

    token_ids = db_client_token_handler.get_token_ids_by_users([id])
    device_ids = [device.id for device in db_device_handler.get_devices(user_id=id)]
    try:
        db_user_handler.delete_user(id, keep_an_admin=True)
    except LastAdminError as exc:
        raise HTTPException(
            status_code=400, detail="You cannot delete the last enabled admin"
        ) from exc
    await close_client_token_sockets(token_ids)
    # Keyed by username, so they would otherwise pass for whoever takes it next.
    await auth_handler.revoke_committed_credentials(user.username)
    fire_and_forget(enforce_access([id]))
    for device_id in device_ids:
        await device_install_handler.discard_for_device(device_id)
    record(
        AuditAction.USER_DELETE,
        request,
        AuditTarget.of_user(user),
        {"role": user.role},
    )

    # Remove the user's folder
    user_avatar_path = fs_asset_handler.build_avatar_path(user=user)
    try:
        await fs_asset_handler.remove_directory(user_avatar_path)
    except FileNotFoundError:
        log.warning(f"Couldn't find avatar directory to delete for {user.username}")
    await fs_app_data_handler.delete_all(user)


@protected_route(
    router.post,
    "/{id}/ra/refresh",
    [Scope.ME_WRITE],
    status_code=status.HTTP_202_ACCEPTED,
    summary="Refresh RetroAchievements",
    responses={
        status.HTTP_403_FORBIDDEN: {
            "description": "The user is not the caller, and the caller cannot manage this user."
        },
        status.HTTP_404_NOT_FOUND: {
            "description": "No user has this ID, or the user has no RetroAchievements username."
        },
        status.HTTP_503_SERVICE_UNAVAILABLE: {
            "description": "The sync job could not be added to the task queue."
        },
    },
)
async def refresh_retro_achievements(
    request: Request,
    id: Annotated[int, PathVar(description="The ID of the user.", ge=1)],
    incremental: Annotated[
        bool,
        Body(
            description="Whether to only retrieve RetroAchievements progression incrementally.",
            embed=True,
        ),
    ] = False,
) -> None:
    """Queue a refresh of a user's RetroAchievements progression; `ra:synced` reports when it ends."""
    user = db_user_handler.get_user(id)
    if user:
        _assert_can_manage_user(request, user)
    if not user or not user.ra_username:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User does not have a RetroAchievements username set",
        )

    if not queue_ra_progress_sync(id, refresh_all=not incremental):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Couldn't queue the RetroAchievements sync, try again later",
        )
    return None


def _get_manageable_user(request: Request, id: int) -> User:
    """The user with id `id`, if the caller may manage them."""
    user = db_user_handler.get_user(id)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="User not found"
        )
    _assert_can_manage_user(request, user)
    return user


# Steam signs the return_to it was given, so the flow's state rides in its query.
STEAM_OPENID_SESSION_KEY: Final = "steam_openid"


def _safe_next_path(next_path: str | None) -> str:
    """`next_path` when it points within RomM, or the app root otherwise."""
    # A path from the caller must never become an absolute or protocol-relative
    # URL, or the callback turns into an open redirect.
    if not next_path or not next_path.startswith("/"):
        return "/"
    if next_path.startswith("//") or "\\" in next_path:
        return "/"
    # URL parsers drop tabs and newlines, so "/\t/host" would come out as "//host".
    if any(ch < " " or ch == "\x7f" for ch in next_path):
        return "/"
    parts = urlsplit(next_path)
    if parts.scheme or parts.netloc:
        return "/"
    return next_path


@protected_route(
    router.get,
    "/{id}/steam/login",
    [Scope.ME_WRITE],
    summary="Start a Steam sign-in",
    responses={
        status.HTTP_400_BAD_REQUEST: {},
        status.HTTP_403_FORBIDDEN: {},
        status.HTTP_404_NOT_FOUND: {},
    },
)
def start_steam_login(
    request: Request,
    id: Annotated[int, PathVar(description="The ID of the user.", ge=1)],
    next_path: Annotated[
        str | None,
        Query(
            alias="next",
            description="Path within RomM to return to, defaulting to the app root.",
            max_length=TEXT_FIELD_LENGTH,
        ),
    ] = None,
) -> SteamLoginSchema:
    """Where to send the browser to link a user's Steam account."""
    user = _get_manageable_user(request, id)
    if not STEAM_API_KEY:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=STEAM_API_KEY_REQUIRED,
        )
    base_url = get_public_base_url()
    if base_url is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Set ROMM_BASE_URL to the address Steam should return to",
        )

    nonce = secrets.token_urlsafe(32)
    return_to = f"{base_url}/api/users/{user.id}/steam/callback?state={nonce}"
    request.session[STEAM_OPENID_SESSION_KEY] = {
        "nonce": nonce,
        "user_id": user.id,
        "next": _safe_next_path(next_path),
        "return_to": return_to,
    }
    return SteamLoginSchema(
        url=SteamOpenIDService().login_url(return_to=return_to, realm=base_url)
    )


@router.get(
    "/{id}/steam/callback",
    include_in_schema=False,
    response_class=HTMLResponse,
)
def steam_login_return(
    request: Request,
    id: Annotated[int, PathVar(description="The ID of the user.", ge=1)],
) -> HTMLResponse:
    """Hop from Steam's cross-site redirect to the authenticated completion route."""
    # Strict session cookies are withheld on a navigation Steam started, so the
    # page navigates again itself: that request is same-site and carries them.
    target = f"/api/users/{id}/steam/complete"
    if request.url.query:
        target = f"{target}?{request.url.query}"
    href = html.escape(target, quote=True)
    return HTMLResponse(
        '<!doctype html><meta charset="utf-8">'
        f'<meta http-equiv="refresh" content="0;url={href}">'
        f'<a href="{href}">Continue</a>',
        headers={"Referrer-Policy": "no-referrer", "Cache-Control": "no-store"},
    )


@protected_route(
    router.get,
    "/{id}/steam/complete",
    [Scope.ME_WRITE],
    summary="Finish a Steam sign-in",
    responses={
        status.HTTP_303_SEE_OTHER: {},
        status.HTTP_403_FORBIDDEN: {},
        status.HTTP_404_NOT_FOUND: {},
    },
)
async def finish_steam_login(
    request: Request,
    id: Annotated[int, PathVar(description="The ID of the user.", ge=1)],
    state: Annotated[str, Query(description="The nonce the sign-in started with.")],
) -> RedirectResponse:
    """Link the Steam account that just signed in, then return to the app."""
    user = _get_manageable_user(request, id)
    pending = request.session.pop(STEAM_OPENID_SESSION_KEY, None)
    destination = _safe_next_path(
        pending.get("next") if isinstance(pending, dict) else None
    )

    def back(error: str | None = None) -> RedirectResponse:
        # `next` can carry its own query and fragment, so the outcome joins its query.
        parts = urlsplit(destination)
        outcome = ("steam_error", error) if error else ("steam", "linked")
        query = urlencode([*parse_qsl(parts.query, keep_blank_values=True), outcome])
        return RedirectResponse(
            urlunsplit(parts._replace(query=query)),
            status_code=status.HTTP_303_SEE_OTHER,
        )

    if (
        not isinstance(pending, dict)
        or pending.get("user_id") != user.id
        or not secrets.compare_digest(str(pending.get("nonce", "")), state)
    ):
        return back("This Steam sign-in did not start here")

    # Only Steam's own answer says who signed in; the query alone is forgeable.
    steam_id = await SteamOpenIDService().verify(
        dict(request.query_params), return_to=str(pending.get("return_to", ""))
    )
    if steam_id is None:
        return back("Steam could not confirm the sign-in")

    try:
        summary = await resolve_steam_account(steam_id)
    except SteamLibraryError as exc:
        return back(str(exc))

    link_steam_profile(user, summary)
    enqueue_task(
        SYNC_STEAM_LIBRARIES_TASK,
        task_kwargs={"user_id": user.id},
        run_by_user_id=request.user.id,
    )
    return back()


@protected_route(
    router.delete,
    "/{id}/steam",
    [Scope.ME_WRITE],
    summary="Unlink a Steam account",
    responses={status.HTTP_403_FORBIDDEN: {}, status.HTTP_404_NOT_FOUND: {}},
)
async def unlink_steam_account(
    request: Request,
    id: Annotated[int, PathVar(description="The ID of the user.", ge=1)],
) -> UserSchema:
    """Unlink a user's Steam account and forget which games it owns."""
    user = _get_manageable_user(request, id)
    return UserSchema.model_validate(unlink_steam_profile(user))


@protected_route(
    router.get,
    "/{id}/steam/library",
    [Scope.ME_READ],
    summary="List owned Steam apps",
    responses={status.HTTP_403_FORBIDDEN: {}, status.HTTP_404_NOT_FOUND: {}},
)
def get_steam_library(
    request: Request,
    id: Annotated[int, PathVar(description="The ID of the user.", ge=1)],
) -> list[int]:
    """List the Steam app ids a user's linked account owned at its last sync."""
    user = _get_manageable_user(request, id)
    return db_steam_library_handler.get_owned_app_ids(user.id)


class RALoginPayload(BaseModel):
    """The RetroAchievements account to link. The password is used for one login and never stored."""

    # Checked in the route, not here: a 422 would echo the body, password included.
    username: str = ""
    password: str = Field(default="", repr=False)


def _user_or_404(id: int) -> User:
    db_user = db_user_handler.get_user(id)
    if not db_user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="User not found"
        )
    return db_user


def _own_user_or_403(request: Request, id: int) -> User:
    """Return the caller's own user. Nobody, admins included, can link or unlink for another user."""
    if id != request.user.id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Forbidden")
    return _user_or_404(id)


@protected_route(
    router.post,
    "/{id}/steam/sync",
    [Scope.ME_WRITE],
    summary="Sync a Steam library",
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        status.HTTP_400_BAD_REQUEST: {},
        status.HTTP_403_FORBIDDEN: {},
        status.HTTP_404_NOT_FOUND: {},
        status.HTTP_503_SERVICE_UNAVAILABLE: {},
    },
)
async def sync_steam_account(
    request: Request,
    id: Annotated[int, PathVar(description="The ID of the user.", ge=1)],
) -> TaskExecutionResponse:
    """Queue an import of the games a user's linked Steam account owns."""
    user = _get_manageable_user(request, id)
    if not STEAM_API_KEY:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=STEAM_API_KEY_REQUIRED,
        )
    if not user.steam_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Link a Steam account first",
        )
    assert_task_worker(QUEUES_BY_NAME[SYNC_STEAM_LIBRARIES_SPEC.queue_name], "the sync")

    job = enqueue_task(
        SYNC_STEAM_LIBRARIES_TASK,
        task_kwargs={"user_id": user.id},
        run_by_user_id=request.user.id,
    )
    return build_task_execution_response(
        job, SYNC_STEAM_LIBRARIES_TASK, job.meta["task_name"]
    )


@protected_route(
    router.post,
    "/{id}/ra/login",
    [Scope.ME_WRITE],
    summary="Link a RetroAchievements account",
    responses={
        status.HTTP_400_BAD_REQUEST: {
            "description": "The username or password is missing or too long, or RetroAchievements rejected them."
        },
        status.HTTP_403_FORBIDDEN: {"description": "The user is not the caller."},
        status.HTTP_404_NOT_FOUND: {"description": "No user has this ID."},
        status.HTTP_429_TOO_MANY_REQUESTS: {
            "description": "Too many link attempts. Try again in a minute."
        },
        status.HTTP_502_BAD_GATEWAY: {
            "description": "RetroAchievements could not be reached or gave no usable answer."
        },
        status.HTTP_504_GATEWAY_TIMEOUT: {
            "description": "RetroAchievements did not answer in time."
        },
    },
)
async def link_ra_login(
    request: Request,
    id: Annotated[int, PathVar(description="The ID of the user.", ge=1)],
    payload: RALoginPayload,
) -> UserSchema:
    """Log in to RetroAchievements and store only the encrypted token, for streamed games to use."""
    db_user = _own_user_or_403(request, id)
    if not (
        0 < len(payload.username) <= TEXT_FIELD_LENGTH
        and 0 < len(payload.password) <= RA_PASSWORD_MAX_LENGTH
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Enter your RetroAchievements username and password.",
        )
    enforce_rate_limit(
        f"ra_login:{id}",
        max_requests=RA_LINK_RATE_LIMIT,
        window_seconds=RA_LINK_RATE_LIMIT_WINDOW_SECONDS,
        detail="Too many RetroAchievements link attempts. Try again in a minute.",
    )
    outcome = await ra_login.link(
        db_user, payload.username, payload.password, AuditActor.from_request(request)
    )
    if isinstance(outcome, ra_login.Rejected):
        # 400, not 401: the frontend reads any 401 as a dead RomM session.
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="RetroAchievements rejected the username or password.",
        )
    if isinstance(outcome, ra_login.Unreachable):
        raise HTTPException(
            status_code=(
                status.HTTP_504_GATEWAY_TIMEOUT
                if outcome.reason == "timeout"
                else status.HTTP_502_BAD_GATEWAY
            ),
            detail="RetroAchievements could not be reached. Try again.",
        )
    return UserSchema.model_validate(_user_or_404(id))


@protected_route(
    router.delete,
    "/{id}/ra/login",
    [Scope.ME_WRITE],
    summary="Unlink the RetroAchievements account",
    responses={
        status.HTTP_403_FORBIDDEN: {"description": "The user is not the caller."},
        status.HTTP_404_NOT_FOUND: {"description": "No user has this ID."},
    },
)
def unlink_ra_login(
    request: Request,
    id: Annotated[int, PathVar(description="The ID of the user.", ge=1)],
) -> UserSchema:
    """Delete the stored RetroAchievements token. The RetroAchievements username and progression are kept."""
    db_user = _own_user_or_403(request, id)
    ra_login.unlink(db_user, AuditActor.from_request(request))
    return UserSchema.model_validate(_user_or_404(id))
