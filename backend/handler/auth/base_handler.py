import functools
import hashlib
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Final

import bcrypt
from fastapi import HTTPException, status
from joserfc import jwt
from joserfc.errors import JoseError
from joserfc.jwk import OctKey
from redis.exceptions import RedisError
from sqlalchemy.exc import IntegrityError
from starlette.requests import HTTPConnection

import models.user
from config import (
    EMAIL_ENABLED,
    INVITE_TOKEN_EXPIRY_SECONDS,
    OAUTH_ACCESS_TOKEN_EXPIRE_SECONDS,
    OAUTH_REFRESH_TOKEN_EXPIRE_SECONDS,
    OIDC_ALLOW_REGISTRATION,
    OIDC_CLAIM_ROLES,
    OIDC_ENABLED,
    OIDC_ROLE_ADMIN,
    OIDC_ROLE_EDITOR,
    OIDC_ROLE_VIEWER,
    OIDC_USERNAME_ATTRIBUTE,
    ROMM_AUTH_SECRET_KEY,
    ROMM_BASE_URL,
)
from decorators.auth import oauth
from exceptions.auth_exceptions import OAuthCredentialsException, UserDisabledException
from exceptions.database_exceptions import LastAdminError
from handler.auth.constants import (
    ALGORITHM,
    CLIENT_TOKEN_PREFIX,
    DEFAULT_OAUTH_TOKEN_EXPIRY,
    Scope,
    TokenPurpose,
)
from handler.auth.middleware.redis_session_middleware import RedisSessionMiddleware
from handler.auth.password_attempts import PasswordAttempts, fold_username
from handler.email_handler import EmailError, send_email
from handler.redis_handler import async_cache, redis_client, sync_cache
from logger.formatter import CYAN, STDOUT_ONLY
from logger.formatter import highlight as hl
from logger.logger import log
from utils.urls import get_public_base_url

type UserWithClaims = tuple[models.user.User, dict[str, Any]]

oct_key = OctKey.import_key(ROMM_AUTH_SECRET_KEY)

# Anyone who knows a username can ask for its reset link, so its inbox gets at
# most one a minute.
RESET_EMAIL_COOLDOWN_SECONDS = 60
PASSWORD_RESET_TOKEN_EXPIRE_MINUTES: Final = 10
# The longest lifetime the web UI offers for an invite; a longer configured
# default is kept.
MAX_INVITE_EXPIRY_SECONDS: Final = max(30 * 24 * 60 * 60, INVITE_TOKEN_EXPIRY_SECONDS)


def reset_link_base_url() -> str | None:
    """Where an emailed reset link points; None when links can't be emailed."""
    return get_public_base_url() if EMAIL_ENABLED else None


def _romm_username(provided: str, fallback: str) -> str:
    """A valid, unused RomM username for the name an identity provider chose.

    Args:
        provided (str): The username as the provider sent it
        fallback (str): Stem to use when nothing usable survives sanitizing

    Returns:
        str: A username no other account holds

    Raises:
        HTTPException: If another account already holds that username
    """
    # Deferred: `utils.validation` reaches this module through `models.user`,
    # so importing it at module level closes a cycle.
    from handler.database import db_user_handler
    from utils.validation import sanitize_username

    username = sanitize_username(provided, fallback=fallback)
    if username != provided:
        log.info(
            "OIDC username '%s' is not a valid RomM username, registering as '%s'",
            hl(provided, color=CYAN),
            hl(username, color=CYAN),
        )

    if db_user_handler.get_user_by_username(username) is not None:
        log.error(
            "OIDC username '%s' is already taken by another account",
            hl(username, color=CYAN),
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Username '{username}' is already taken. Please contact an administrator.",
        )

    return username


def _invite_token_spent() -> HTTPException:
    """The one response for a spent or unusable invite, so neither caller
    distinguishes them."""
    return HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail="Invite token has already been used or is invalid.",
    )


# Outlives every OAuth token and reset link, so a revoked one can't come back
# once the key expires.
OAUTH_REVOCATION_TTL_SECONDS = max(
    OAUTH_ACCESS_TOKEN_EXPIRE_SECONDS,
    OAUTH_REFRESH_TOKEN_EXPIRE_SECONDS,
    PASSWORD_RESET_TOKEN_EXPIRE_MINUTES * 60,
)


def _oauth_revoked_before_key(username: str) -> str:
    return f"oauth-revoked-before:{username}"


def _issued_after(claims: dict[str, Any], revoked_before: str | bytes | None) -> bool:
    """Whether a token was issued after the user's last revocation, if any."""
    if revoked_before is None:
        return True
    # A token without `iat` predates revocation support, so it counts as old.
    issued_at = claims.get("iat")
    return isinstance(issued_at, int | float) and issued_at > float(revoked_before)


# bcrypt only reads the first 72 bytes and raises on longer secrets.
BCRYPT_MAX_SECRET_BYTES = 72


def _bcrypt_secret(password: str) -> bytes:
    return password.encode()[:BCRYPT_MAX_SECRET_BYTES]


@functools.cache
def _dummy_password_hash() -> str:
    return bcrypt.hashpw(secrets.token_bytes(32), bcrypt.gensalt()).decode()


class AuthHandler:
    def __init__(self) -> None:
        self.reset_passwd_token_expires_in_minutes = PASSWORD_RESET_TOKEN_EXPIRE_MINUTES

    @staticmethod
    def generate_client_token() -> str:
        return CLIENT_TOKEN_PREFIX + secrets.token_hex(32)

    @staticmethod
    def hash_client_token(raw: str) -> str:
        return hashlib.sha256(raw.encode()).hexdigest()

    def verify_password(self, plain_password: str, hashed_password: str | None) -> bool:
        secret = _bcrypt_secret(plain_password)
        if hashed_password:
            try:
                return bcrypt.checkpw(secret, hashed_password.encode())
            except ValueError:
                # OIDC-provisioned accounts hold a placeholder, not a bcrypt hash.
                pass
        # Hash anyway so the response time can't tell an unusable hash from a real one.
        bcrypt.checkpw(secret, _dummy_password_hash().encode())
        return False

    def get_password_hash(self, password: str) -> str:
        return bcrypt.hashpw(_bcrypt_secret(password), bcrypt.gensalt()).decode()

    def authenticate_user(
        self, username: str, password: str, address: str | None = None
    ) -> models.user.User | None:
        """The user these credentials belong to, enabled or not.

        Raises:
            TooManyPasswordAttemptsException: If the address used up its attempts.
        """
        from handler.database import db_user_handler

        user = db_user_handler.get_user_by_username(username)
        # A database may equate more spellings than the attempts do. Those find
        # nobody, or the limit would tell which names have an account.
        if user and fold_username(user.username) != fold_username(username):
            user = None
        matches = self.check_password_attempt(
            username,
            password,
            # Without a user it still hashes, so the response time can't tell
            # whether the user exists.
            user.hashed_password if user else None,
            address,
        )
        return user if matches else None

    def check_password_attempt(
        self,
        username: str,
        password: str,
        hashed_password: str | None,
        address: str | None,
    ) -> bool:
        """Verify a password someone supplied, counting it against the address unless it is right.

        Raises:
            TooManyPasswordAttemptsException: If the address used up its attempts.
        """
        attempts = PasswordAttempts(username, address)
        attempts.reserve(password)
        matches = self.verify_password(password, hashed_password)
        attempts.settle(password, correct=matches)
        return matches

    async def get_current_active_user_from_session(
        self, conn: HTTPConnection
    ) -> models.user.User | None:
        from handler.database import db_user_handler

        issuer = conn.session.get("iss")
        if not issuer or issuer != "romm:auth":
            return None

        username = conn.session.get("sub")
        if not username:
            return None

        # Key exists therefore user is probably authenticated
        user = db_user_handler.get_user_by_username(username)
        if user is None or not user.enabled:
            conn.session.clear()
            log.error(
                "User '%s' %s",
                hl(username, color=CYAN),
                "not found" if user is None else "not enabled",
            )
            return None

        return user

    @staticmethod
    def is_session_authenticated(conn: HTTPConnection, username: str) -> bool:
        """Whether the request runs on the user's sign-in session rather than
        a basic, bearer or client-token credential."""
        return (
            conn.session.get("iss") == "romm:auth"
            and conn.session.get("sub") == username
        )

    def generate_password_reset_token(self, user: Any) -> str:
        """A single-use reset token for the user, valid for a few minutes."""
        now = datetime.now(timezone.utc)

        jti = str(uuid.uuid4())

        to_encode = {
            "sub": user.username,
            "uid": user.id,
            "email": user.email,
            "type": TokenPurpose.RESET,
            # Sub-second, so a link requested right after a revocation outlives it.
            "iat": now.timestamp(),
            "exp": int(
                (
                    now + timedelta(minutes=self.reset_passwd_token_expires_in_minutes)
                ).timestamp()
            ),
            "jti": jti,
        }
        token = jwt.encode(
            {"alg": ALGORITHM},
            to_encode,
            oct_key,
        )
        redis_client.set(
            f"reset-jti:{jti}",
            "valid",
            ex=self.reset_passwd_token_expires_in_minutes * 60,
        )
        return token

    def send_password_reset_link(self, user: Any) -> None:
        """Email the user a reset link, or log it for an admin to pass on."""
        # ROMM_BASE_URL alone, so a forged Host header can't point it elsewhere.
        base_url = reset_link_base_url()
        if not (base_url and user.email):
            self._log_password_reset_link(
                user, self.generate_password_reset_token(user)
            )
            return

        if not redis_client.set(
            f"reset-email:{user.id}", "1", ex=RESET_EMAIL_COOLDOWN_SECONDS, nx=True
        ):
            log.info(
                f"A reset link went to {hl(user.username, color=CYAN)} less than a minute ago, not sending another"
            )
            return

        token = self.generate_password_reset_token(user)
        try:
            send_email(
                user.email,
                "Reset your RomM password",
                f"Someone asked to reset the password of your RomM account, "
                f"{user.username}.\n\nChoose a new one within "
                f"{self.reset_passwd_token_expires_in_minutes} minutes here:\n"
                f"{base_url}/reset-password?token={token}\n\n"
                "If it wasn't you, ignore this email and your password stays as it is.",
            )
        except EmailError as exc:
            log.error(
                f"Could not email the reset link to {hl(user.username, color=CYAN)}: {exc}"
            )
            self._log_password_reset_link(user, token)
            return
        log.info(f"Reset password link emailed to {hl(user.username, color=CYAN)}")

    def _log_password_reset_link(self, user: Any, token: str) -> None:
        log.info(
            f"Reset password link requested for {hl(user.username, color=CYAN)}. Reset link: {hl(f'{ROMM_BASE_URL}/reset-password?token={token}')}",
            extra=STDOUT_ONLY,
        )

    def verify_password_reset_token(self, token: str) -> Any:
        """Verify the password reset token.

        Args:
            token (str): The token to verify.

        Raises:
            HTTPException: If the token is invalid or expired.
            HTTPException: If the token is missing or malformed.
            HTTPException: If the user is not found.
            HTTPException: If the token is not for password reset.
            HTTPException: If the user's credentials changed after it was issued.
        """
        from handler.database import db_user_handler

        try:
            payload = jwt.decode(token, oct_key, algorithms=[ALGORITHM])
        except (JoseError, ValueError) as exc:
            raise HTTPException(status_code=400, detail="Invalid token") from exc

        if payload.claims.get("type") != TokenPurpose.RESET:
            raise HTTPException(status_code=400, detail="Invalid token purpose")

        username = payload.claims.get("sub")
        user_id = payload.claims.get("uid")
        jti = payload.claims.get("jti")
        if not username or not user_id or not jti:
            raise HTTPException(status_code=400, detail="Invalid token payload")

        # One atomic read-and-delete, so two workers can't both redeem the token.
        if redis_client.getdel(f"reset-jti:{jti}") != b"valid":
            raise HTTPException(
                status_code=400, detail="This token has already been used or is invalid"
            )

        user = db_user_handler.get_user(user_id)
        if not user:
            raise HTTPException(status_code=404, detail="User not found")

        # Revocations are keyed by username, so a renamed user's are not under `sub`.
        if user.username != username or not _issued_after(
            payload.claims, sync_cache.get(_oauth_revoked_before_key(username))
        ):
            raise HTTPException(
                status_code=400, detail="This token has already been used or is invalid"
            )

        now = datetime.now(timezone.utc).timestamp()
        if now > payload.claims.get("exp", 0.0):
            raise HTTPException(status_code=400, detail="Token has expired")

        return user

    async def apply_user_update(
        self,
        user_id: int,
        data: dict[str, Any],
        revoke_sessions_for: str | None = None,
        keep_an_admin: bool = False,
    ) -> None:
        """
        Write an update to a user, revoking the account's sessions and OAuth
        tokens around it.
        Args:
            user_id (int): The user the update applies to.
            data (dict[str, Any]): The fields to write.
            revoke_sessions_for (str | None): Username the sessions and tokens
                are keyed by, or None to write without revoking.
            keep_an_admin (bool): Refuse, with LastAdminError, a role change
                that would leave no admin.
        """
        from handler.database import db_user_handler
        from handler.database.base_handler import sync_session

        with sync_session.begin() as session:
            # First, so a refused update hasn't already logged the account out.
            if keep_an_admin:
                db_user_handler.refuse_removing_the_last_admin(
                    user_id, data, session=session
                )

            if revoke_sessions_for:
                # Ahead of the write: an unreachable Redis then aborts the change
                # rather than committing it with the account's sessions left live.
                await self._revoke_user_credentials(revoke_sessions_for)

            db_user_handler.update_user(user_id, data, session=session)

        if revoke_sessions_for:
            # After it, for a login the old password was still good for.
            await self.revoke_committed_credentials(revoke_sessions_for)

    async def revoke_committed_credentials(self, username: str) -> None:
        """Revoke the username's sessions and OAuth tokens after an account change
        has committed, logging a failure since the change can't be undone."""
        try:
            await self._revoke_user_credentials(username)
        except RedisError, OSError:
            log.error(
                "Account '%s' changed, but revoking its sessions and tokens "
                "afterwards failed; one created during the change may still be live",
                hl(username, color=CYAN),
                exc_info=True,
            )

    @staticmethod
    async def _revoke_user_credentials(username: str) -> None:
        OAuthHandler.revoke_user_tokens(username)
        await RedisSessionMiddleware.clear_user_sessions(username)

    async def set_user_new_password(self, user: Any, new_password: str) -> None:
        """
        Set the new password for the user.
        Args:
            user (Any): The user object.
            new_password (str): The new password to set.
        """
        await self.apply_user_update(
            user.id,
            {"hashed_password": self.get_password_hash(new_password)},
            revoke_sessions_for=user.username,
        )

    def generate_invite_link_token(
        self, user: Any, role: str, expiration: int | None = None
    ) -> str:
        """
        Generate an invite link token for the user.
        Args:
            user (Any): The user object.
            role (str): The role of the user.
            expiration (int | None): Token expiration in seconds. Defaults to
                the INVITE_TOKEN_EXPIRY_SECONDS environment variable.
        Returns:
            str: The generated invite link token.
        """
        expires_in = (
            expiration if expiration is not None else INVITE_TOKEN_EXPIRY_SECONDS
        )
        now = datetime.now(timezone.utc)

        jti = str(uuid.uuid4())

        to_encode = {
            "sub": user.username,
            "uid": user.id,
            "type": TokenPurpose.INVITE,
            "role": role.upper(),
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(seconds=expires_in)).timestamp()),
            "jti": jti,
        }
        token = jwt.encode(
            {"alg": ALGORITHM},
            to_encode,
            oct_key,
        )
        # The link is already in the response; the token registers an account on
        # its own, so the log gets only its id.
        log.info(
            f"Invite link created by {hl(user.username, color=CYAN)} (jti: {hl(jti)})"
        )
        redis_client.set(f"invite-jti:{jti}", "valid", ex=expires_in)
        return token

    def assert_invite_link_token_valid(self, token: str) -> None:
        """Raise unless the invite link token is valid, leaving it unspent.

        Args:
            token (str): The token to check.
        """
        jti, _ = self._decode_invite_link_token(token)
        if redis_client.get(f"invite-jti:{jti}") != b"valid":
            raise _invite_token_spent()

    def consume_invite_link_token(self, token: str) -> str:
        """
        Verify and consume the invite link token, which invalidates the token to prevent reuse.

        Args:
            token (str): The token to verify.

        Returns:
            str: The role associated with the token.
        """
        jti, role = self._decode_invite_link_token(token)

        # Read and invalidate in one operation, so two registrations racing on
        # one invite cannot both see it as valid and both create an account.
        if redis_client.getdel(f"invite-jti:{jti}") != b"valid":
            raise _invite_token_spent()

        return role

    def _decode_invite_link_token(self, token: str) -> tuple[str, str]:
        """Decode an invite link token and return its `(jti, role)`, refusing one
        whose inviter could no longer create it."""
        try:
            payload = jwt.decode(token, oct_key, algorithms=[ALGORITHM])
        except (JoseError, ValueError) as exc:
            raise HTTPException(status_code=400, detail="Invalid token") from exc

        if payload.claims.get("type") != TokenPurpose.INVITE:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid token type.",
            )

        jti = payload.claims.get("jti")
        role = payload.claims.get("role", "USER").upper()
        if not jti or not self._inviter_may_grant(payload.claims, role):
            raise _invite_token_spent()

        return jti, role

    @staticmethod
    def _inviter_may_grant(claims: dict[str, Any], role: str) -> bool:
        """Whether the account that created an invite may still invite this role."""
        from handler.database import db_user_handler

        # Links created before `uid` was added only name the inviter.
        user_id = claims.get("uid")
        inviter = (
            db_user_handler.get_user(user_id)
            if user_id is not None
            else db_user_handler.get_user_by_username(claims.get("sub") or "")
        )
        if inviter is None or not inviter.enabled:
            return False
        admin = models.user.Role.ADMIN
        if models.user.Role.coerce(role) == admin and inviter.role != admin:
            return False
        return Scope.USERS_WRITE in inviter.oauth_scopes


class OAuthHandler:
    def __init__(self) -> None:
        pass

    @staticmethod
    def revoke_user_tokens(username: str) -> None:
        """Invalidate every OAuth token issued to the username until now."""
        sync_cache.set(
            _oauth_revoked_before_key(username),
            repr(datetime.now(timezone.utc).timestamp()),
            ex=OAUTH_REVOCATION_TTL_SECONDS,
        )

    @staticmethod
    async def _assert_not_revoked(username: str, claims: dict[str, Any]) -> None:
        if not _issued_after(
            claims, await async_cache.get(_oauth_revoked_before_key(username))
        ):
            raise OAuthCredentialsException

    def _create_oauth_token(
        self,
        data: dict[str, Any],
        expires_delta: timedelta = DEFAULT_OAUTH_TOKEN_EXPIRY,
        issued_at: datetime | None = None,
    ) -> str:
        to_encode = data.copy()
        now = issued_at or datetime.now(timezone.utc)
        # Sub-second, so a login right after a revocation outlives it.
        to_encode["iat"] = now.timestamp()
        to_encode["exp"] = int((now + expires_delta).timestamp())

        return jwt.encode(
            {"alg": ALGORITHM},
            to_encode,
            oct_key,
        )

    def create_access_token(
        self,
        data: dict[str, Any],
        expires_delta: timedelta = DEFAULT_OAUTH_TOKEN_EXPIRY,
        issued_at: datetime | None = None,
    ) -> str:
        to_encode = data.copy()
        to_encode["type"] = "access"
        return self._create_oauth_token(to_encode, expires_delta, issued_at)

    def create_refresh_token(
        self,
        data: dict[str, Any],
        expires_delta: timedelta,
        issued_at: datetime | None = None,
    ) -> str:
        if expires_delta <= timedelta(0):
            raise ValueError("expires_delta must be positive for refresh tokens")

        to_encode = data.copy()
        jti = str(uuid.uuid4())
        to_encode.update(
            {
                "jti": jti,
                "type": "refresh",
            }
        )

        token = self._create_oauth_token(to_encode, expires_delta, issued_at)

        redis_client.set(
            f"refresh-jti:{jti}", "valid", ex=int(expires_delta.total_seconds())
        )

        return token

    async def consume_refresh_token(self, token: str) -> UserWithClaims:
        from handler.database import db_user_handler

        try:
            payload = jwt.decode(token, oct_key, algorithms=[ALGORITHM])
        except (JoseError, ValueError) as exc:
            raise OAuthCredentialsException from exc

        now = datetime.now(timezone.utc).timestamp()
        if now > payload.claims.get("exp", 0):
            raise OAuthCredentialsException

        if payload.claims.get("iss") != "romm:oauth":
            raise OAuthCredentialsException

        if payload.claims.get("type") != "refresh":
            raise OAuthCredentialsException

        jti = payload.claims.get("jti")
        if not jti or redis_client.getdel(f"refresh-jti:{jti}") != b"valid":
            raise OAuthCredentialsException

        username = payload.claims.get("sub")
        if not username:
            raise OAuthCredentialsException

        await self._assert_not_revoked(username, payload.claims)

        user = db_user_handler.get_user_by_username(username)
        if user is None:
            raise OAuthCredentialsException

        if not user.enabled:
            raise UserDisabledException

        return user, payload.claims

    async def get_current_active_user_from_bearer_token(
        self, token: str
    ) -> UserWithClaims | tuple[None, None]:
        from handler.database import db_user_handler

        try:
            payload = jwt.decode(token, oct_key, algorithms=[ALGORITHM])
        except (JoseError, ValueError) as exc:
            raise OAuthCredentialsException from exc

        now = datetime.now(timezone.utc).timestamp()
        if now > payload.claims.get("exp", 0):
            raise OAuthCredentialsException

        issuer = payload.claims.get("iss")
        if not issuer or issuer != "romm:oauth":
            return None, None

        username = payload.claims.get("sub")
        if username is None:
            raise OAuthCredentialsException

        await self._assert_not_revoked(username, payload.claims)

        user = db_user_handler.get_user_by_username(username)
        if user is None:
            raise OAuthCredentialsException

        if not user.enabled:
            raise UserDisabledException

        return user, payload.claims


class OpenIDHandler:
    async def _with_userinfo_endpoint_claims(
        self, token: Any, id_claims: dict[str, Any]
    ) -> dict[str, Any]:
        """Fill claims missing from the ID token from the UserInfo endpoint (OIDC Core 5.4)."""
        wanted = (
            "email",
            "email_verified",
            "picture",
            OIDC_USERNAME_ATTRIBUTE,
            OIDC_CLAIM_ROLES,
        )
        missing = [claim for claim in wanted if claim and claim not in id_claims]
        if not missing or not token.get("access_token"):
            return id_claims

        try:
            metadata = await oauth.openid.load_server_metadata()
            if not metadata.get("userinfo_endpoint"):
                return id_claims
            endpoint_claims = dict(await oauth.openid.userinfo(token=token))
        except Exception as exc:  # noqa: BLE001
            log.warning(f"Failed to fetch OIDC userinfo endpoint: {exc!r}")
            return id_claims

        # OIDC Core 5.3.2: the UserInfo sub must match the ID token's sub
        if endpoint_claims.get("sub") != id_claims.get("sub"):
            log.warning("Ignoring OIDC userinfo response: 'sub' does not match.")
            return id_claims

        # A verification flag only vouches for the email it came with
        id_email = id_claims.get("email")
        endpoint_email = endpoint_claims.get("email")
        if id_email is not None and (
            endpoint_email is None or endpoint_email.lower() != id_email.lower()
        ):
            endpoint_claims.pop("email_verified", None)

        return {**endpoint_claims, **id_claims}

    async def get_current_active_user_from_openid_token(
        self, token: Any
    ) -> UserWithClaims | tuple[None, None]:
        from handler.audit_handler import SYSTEM_ACTOR, AuditActor, AuditTarget, record
        from handler.auth.permission_events import apply_role_change
        from handler.database import db_user_handler
        from models.audit_event import AuditAction
        from models.user import Role, User

        if not OIDC_ENABLED:
            return None, None

        userinfo = token.get("userinfo")
        if userinfo is None:
            log.error("Userinfo is missing from token.")
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Userinfo is missing from token.",
            )

        userinfo = await self._with_userinfo_endpoint_claims(token, userinfo)

        email = userinfo.get("email")
        if email is None:
            log.error("Email is missing from token.")
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Email is missing from token.",
            )

        metadata = await oauth.openid.load_server_metadata()
        claims_supported = metadata.get("claims_supported")
        email_verified = userinfo.get("email_verified")

        # A provider that never mentions the claim is trusted. Some send it as
        # text, so only a value that reads as true counts as verified.
        claim_expected = email_verified is not None or (
            claims_supported and "email_verified" in claims_supported
        )
        if claim_expected and str(email_verified).lower() != "true":
            log.error("Email is not verified.")
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Email is not verified.",
            )

        preferred_username = userinfo.get(OIDC_USERNAME_ATTRIBUTE)
        if preferred_username is None:
            log.error(f"'{OIDC_USERNAME_ATTRIBUTE}' attribute is missing from token.")
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"'{OIDC_USERNAME_ATTRIBUTE}' attribute is missing from token.",
            )

        # Admin claim grants admin; the legacy editor/viewer claims both map to
        # the single `user` kind now (env var names kept to avoid a breaking
        # ops rename). No matching claim -> no access.
        role = Role.USER
        claims_provided = bool(OIDC_CLAIM_ROLES) and OIDC_CLAIM_ROLES in userinfo
        if OIDC_CLAIM_ROLES:
            if not claims_provided:
                log.warning(
                    "The OIDC provider sent no '%s' claim, so the user has no roles",
                    OIDC_CLAIM_ROLES,
                )
            # Providers like Keycloak leave the claim out for a user in no group.
            claim = userinfo.get(OIDC_CLAIM_ROLES) or []
            # A single-valued claim must match whole, not by its characters.
            roles = {claim} if isinstance(claim, str) else set(claim)
            if OIDC_ROLE_ADMIN & roles:
                role = Role.ADMIN
            elif (
                OIDC_ROLE_EDITOR & roles
                or OIDC_ROLE_VIEWER & roles
                or "*" in OIDC_ROLE_VIEWER
            ):
                role = Role.USER
            else:
                log.error("User has not been granted any roles for this application.")
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="User has not been granted any roles for this application.",
                )

        issuer = userinfo.get("iss") or None
        sub = userinfo.get("sub") or None
        identity = (issuer, sub) if issuer and sub else None
        user = (
            db_user_handler.get_user_by_oidc_identity(*identity) if identity else None
        )
        matched_by_identity = user is not None
        if user is None:
            user = db_user_handler.get_user_by_email(email)
            # The provider now vouches for another subject under this email, so
            # it was reassigned or the account recreated; linking it would hand
            # the account over.
            if (
                user is not None
                and identity is not None
                and user.oidc_issuer == issuer
                and user.oidc_sub is not None
            ):
                log.error(
                    "OIDC subject for '%s' does not match the one linked to %s",
                    hl(email, color=CYAN),
                    hl(user.username, color=CYAN),
                )
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="This account is linked to a different identity at the provider. Please contact an administrator.",
                )
            # A password account's owner can set its email to someone else's,
            # so only a password-less account's email identifies its owner.
            # MariaDB and MySQL also match an address that differs in accents or
            # trailing spaces, which can be someone else's mailbox.
            if user is not None and (
                user.has_password or (user.email or "").lower() != email.lower()
            ):
                log.error(
                    "Not linking OIDC sign-in for '%s' to %s: the account has %s",
                    hl(email, color=CYAN),
                    hl(user.username, color=CYAN),
                    "a password" if user.has_password else "a different email",
                )
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="An account with this email already exists. Please contact an administrator.",
                )

        if user is None:
            if not OIDC_ALLOW_REGISTRATION:
                log.error(
                    "User with email '%s' not found and OIDC registration is disabled",
                    hl(email, color=CYAN),
                )
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="User registration is disabled. Please contact an administrator to create an account.",
                )
            log.info(
                "User with email '%s' not found, creating new user",
                hl(email, color=CYAN),
            )
            username = _romm_username(preferred_username, fallback=email.split("@")[0])
            new_user = User(
                username=username,
                hashed_password=str(uuid.uuid4()),
                email=email,
                oidc_issuer=issuer if identity else None,
                oidc_sub=sub if identity else None,
                enabled=True,
                role=role,
            )
            user = db_user_handler.add_user(new_user)
            record(
                AuditAction.USER_REGISTER,
                AuditActor.for_user(user),
                AuditTarget.of_user(user),
                {"role": user.role, "via": "oidc"},
            )
        else:
            if not user.enabled:
                raise UserDisabledException

            updates: dict[str, Any] = {}
            if identity and (user.oidc_issuer, user.oidc_sub) != identity:
                updates["oidc_issuer"], updates["oidc_sub"] = identity
            if matched_by_identity and (user.email or "").lower() != email.lower():
                if db_user_handler.get_user_by_email(email) is None:
                    updates["email"] = email
                else:
                    log.warning(
                        "Not updating the email of %s: '%s' belongs to another user",
                        hl(user.username, color=CYAN),
                        hl(email, color=CYAN),
                    )
            if claims_provided and user.role != role:
                updates["role"] = role

            previous_role = user.role
            while updates:
                try:
                    user = db_user_handler.update_user(
                        user.id, updates, keep_an_admin=True
                    )
                    break
                except LastAdminError:
                    log.warning(
                        "Keeping %s an admin although the OIDC provider says otherwise: no other admin is left",
                        hl(user.username, color=CYAN),
                    )
                    del updates["role"]
                except IntegrityError:
                    # Another account claimed the email since the check above
                    if "email" not in updates:
                        raise
                    log.warning(
                        "Not updating the email of %s: '%s' belongs to another user",
                        hl(user.username, color=CYAN),
                        hl(email, color=CYAN),
                    )
                    del updates["email"]

            changed = [f for f in ("email", "role") if f in updates]
            if changed:
                data: dict[str, Any] = {"changed": changed, "via": "oidc"}
                if "role" in updates:
                    data["role"] = {"from": previous_role, "to": role}
                record(
                    AuditAction.USER_EDIT,
                    SYSTEM_ACTOR,
                    AuditTarget.of_user(user),
                    data,
                )
            if "role" in updates:
                await apply_role_change(user)

        log.info("User successfully authenticated: %s", hl(email, color=CYAN))
        return user, userinfo


auth_handler = AuthHandler()
oauth_handler = OAuthHandler()
oidc_handler = OpenIDHandler()
