from unittest.mock import MagicMock
from urllib.parse import parse_qs, urlsplit

import pytest
from authlib.integrations.starlette_client.apps import StarletteOAuth2App
from fastapi import HTTPException, status
from joserfc.jwt import Token

from decorators.auth import oauth
from handler.auth.base_handler import OpenIDHandler, auth_handler
from handler.database import db_user_handler
from models.user import TEXT_FIELD_LENGTH, Role, User
from utils.validation import validate_username

# Mock constants
OIDC_SERVER_APPLICATION_URL = "http://mock-oidc-server"
OIDC_ENABLED = True


@pytest.fixture
def mock_oidc_disabled(mocker):
    mocker.patch("handler.auth.base_handler.OIDC_ENABLED", False)


@pytest.fixture
def mock_oidc_enabled(mocker):
    mocker.patch("handler.auth.base_handler.OIDC_ENABLED", True)


@pytest.fixture
def mock_oidc_allow_registration_enabled(mocker):
    mocker.patch("handler.auth.base_handler.OIDC_ALLOW_REGISTRATION", True)


@pytest.fixture
def mock_oidc_allow_registration_disabled(mocker):
    mocker.patch("handler.auth.base_handler.OIDC_ALLOW_REGISTRATION", False)


@pytest.fixture
def mock_token():
    return {
        "access_token": "",
        "token_type": "Bearer",
        "expires_in": 300,
        "id_token": "",
        "expires_at": 1735397872,
        "userinfo": {
            "iss": "http://localhost:9000/application/o/romm/",
            "sub": "",
            "aud": "",
            "exp": 1735397871,
            "iat": 1735397571,
            "auth_time": 1735397571,
            "acr": "goauthentik.io/providers/oauth2/default",
            "amr": ["pwd"],
            "nonce": "",
            "sid": "",
            "email": "test@example.com",
            "email_verified": True,
            "name": "Test User",
            "given_name": "Test User",
            "preferred_username": "testuser",
            "nickname": "testuser",
            "groups": ["Default Users"],
        },
    }


@pytest.fixture
def mock_openid_configuration():
    return {
        "issuer": "https://authentik.example.com/application/o/romm/",
        "authorization_endpoint": "https://authentik.example.com/application/o/authorize/",
        "token_endpoint": "https://authentik.example.com/application/o/token/",
        "userinfo_endpoint": "https://authentik.example.com/application/o/userinfo/",
        "end_session_endpoint": "https://authentik.example.com/application/o/romm/end-session/",
        "introspection_endpoint": "https://authentik.example.com/application/o/introspect/",
        "revocation_endpoint": "https://authentik.example.com/application/o/revoke/",
        "device_authorization_endpoint": "https://authentik.example.com/application/o/device/",
        "response_types_supported": [
            "code",
            "id_token",
            "id_token token",
            "code token",
            "code id_token",
            "code id_token token",
        ],
        "response_modes_supported": ["query", "fragment", "form_post"],
        "jwks_uri": "https://authentik.example.com/application/o/romm/jwks/",
        "grant_types_supported": [
            "authorization_code",
            "refresh_token",
            "implicit",
            "client_credentials",
            "password",
            "urn:ietf:params:oauth:grant-type:device_code",
        ],
        "id_token_signing_alg_values_supported": ["RS256"],
        "subject_types_supported": ["public"],
        "token_endpoint_auth_methods_supported": [
            "client_secret_post",
            "client_secret_basic",
        ],
        "acr_values_supported": ["goauthentik.io/providers/oauth2/default"],
        "scopes_supported": ["openid", "email", "profile"],
        "request_parameter_supported": False,
        "claims_supported": [
            "sub",
            "iss",
            "aud",
            "exp",
            "iat",
            "auth_time",
            "acr",
            "amr",
            "nonce",
            "email",
            "email_verified",
            "name",
            "given_name",
            "preferred_username",
            "nickname",
            "groups",
        ],
        "claims_parameter_supported": False,
        "code_challenge_methods_supported": ["plain", "S256"],
    }


async def test_oidc_disabled(mock_oidc_disabled, mock_token):
    """Test that OIDC is disabled."""
    oidc_handler = OpenIDHandler()
    user, userinfo = await oidc_handler.get_current_active_user_from_openid_token(
        mock_token
    )
    assert user is None
    assert userinfo is None


async def test_oidc_valid_token_decoding(
    mocker, mock_oidc_enabled, mock_token, mock_openid_configuration
):
    """Test token decoding with valid RSA key and token."""
    mock_jwt_payload = Token(
        header={"alg": "RS256"},
        claims={"iss": OIDC_SERVER_APPLICATION_URL, "email": "test@example.com"},
    )
    mock_user = MagicMock(
        email="test@example.com", enabled=True, has_password=False, role=Role.USER
    )
    mocker.patch(
        "handler.database.db_user_handler.get_user_by_email", return_value=mock_user
    )
    mocker.patch.object(
        StarletteOAuth2App,
        "load_server_metadata",
        return_value=mock_openid_configuration,
    )

    oidc_handler = OpenIDHandler()
    user, userinfo = await oidc_handler.get_current_active_user_from_openid_token(
        mock_token
    )

    assert user is not None
    assert userinfo is not None

    assert user == mock_user
    assert userinfo.get("email") == mock_jwt_payload.claims.get("email")


@pytest.mark.parametrize(
    "config_override,token_roles,romm_role",
    [
        # Without OIDC role mapping.
        [{"OIDC_CLAIM_ROLES": ""}, ["admin", "editor"], Role.USER],
        # OIDC role mapping.
        [{}, ["admin", "editor", "viewer"], Role.ADMIN],
        [{}, ["editor", "viewer"], Role.USER],
        [{}, ["viewer"], Role.USER],
        # OIDC viewer role fallback.
        [{"OIDC_ROLE_VIEWER": frozenset({"*"})}, [], Role.USER],
        [{"OIDC_ROLE_VIEWER": frozenset({"*"})}, None, Role.USER],
        # Any one of several mapped groups grants the role.
        [
            {"OIDC_ROLE_ADMIN": frozenset({"romm-admin", "platform-admins"})},
            ["users", "platform-admins"],
            Role.ADMIN,
        ],
        [
            {"OIDC_ROLE_VIEWER": frozenset({"romm-viewer", "family"})},
            ["family"],
            Role.USER,
        ],
        # A single-valued claim matches whole.
        [{}, "admin", Role.ADMIN],
    ],
    ids=[
        "no-mapping",
        "admin-role",
        "editor-role",
        "viewer-role",
        "viewer-fallback",
        "viewer-fallback-without-claim",
        "admin-any-of-groups",
        "viewer-any-of-groups",
        "string-claim",
    ],
)
async def test_oidc_valid_add_user(
    mocker,
    mock_oidc_enabled,
    mock_oidc_allow_registration_enabled,
    mock_token,
    mock_openid_configuration,
    config_override,
    token_roles,
    romm_role,
):
    """Test user creation & role assignment on login."""
    mocker.patch(
        "handler.auth.base_handler.OIDC_CLAIM_ROLES",
        config_override.get("OIDC_CLAIM_ROLES", "roles"),
    )
    mocker.patch(
        "handler.auth.base_handler.OIDC_ROLE_ADMIN",
        config_override.get("OIDC_ROLE_ADMIN", frozenset({"admin"})),
    )
    mocker.patch(
        "handler.auth.base_handler.OIDC_ROLE_EDITOR",
        config_override.get("OIDC_ROLE_EDITOR", frozenset({"editor"})),
    )
    mocker.patch(
        "handler.auth.base_handler.OIDC_ROLE_VIEWER",
        config_override.get("OIDC_ROLE_VIEWER", frozenset({"viewer"})),
    )
    if token_roles is not None:
        mock_token["userinfo"]["roles"] = token_roles
    mock_user = MagicMock(
        email="test@example.com", enabled=True, has_password=False, role=Role.USER
    )
    mock_add_user = mocker.patch(
        "handler.database.db_user_handler.add_user", return_value=mock_user
    )
    mocker.patch.object(
        StarletteOAuth2App,
        "load_server_metadata",
        return_value=mock_openid_configuration,
    )

    oidc_handler = OpenIDHandler()
    await oidc_handler.get_current_active_user_from_openid_token(mock_token)

    mock_add_user.assert_called_once()
    assert (
        mock_add_user.call_args.args[0].username
        == mock_token["userinfo"]["preferred_username"]
    )
    assert mock_add_user.call_args.args[0].email == mock_token["userinfo"]["email"]
    assert mock_add_user.call_args.args[0].enabled
    assert mock_add_user.call_args.args[0].role == romm_role


async def test_oidc_registration_disabled_rejects_unknown_user(
    mocker,
    mock_oidc_enabled,
    mock_oidc_allow_registration_disabled,
    mock_token,
    mock_openid_configuration,
):
    """Test that a login from an unknown email is rejected when registration is disabled."""
    mocker.patch(
        "handler.database.db_user_handler.get_user_by_email", return_value=None
    )
    mock_add_user = mocker.patch("handler.database.db_user_handler.add_user")
    mocker.patch.object(
        StarletteOAuth2App,
        "load_server_metadata",
        return_value=mock_openid_configuration,
    )

    oidc_handler = OpenIDHandler()
    with pytest.raises(HTTPException, match="registration is disabled"):
        await oidc_handler.get_current_active_user_from_openid_token(mock_token)

    mock_add_user.assert_not_called()


async def test_oidc_registration_enabled_creates_unknown_user(
    mocker,
    mock_oidc_enabled,
    mock_oidc_allow_registration_enabled,
    mock_token,
    mock_openid_configuration,
):
    """Test that a login from an unknown email creates a new user when registration is enabled."""
    mocker.patch(
        "handler.database.db_user_handler.get_user_by_email", return_value=None
    )
    mock_user = MagicMock(
        email="test@example.com", enabled=True, has_password=False, role=Role.USER
    )
    mock_add_user = mocker.patch(
        "handler.database.db_user_handler.add_user", return_value=mock_user
    )
    mocker.patch.object(
        StarletteOAuth2App,
        "load_server_metadata",
        return_value=mock_openid_configuration,
    )

    oidc_handler = OpenIDHandler()
    user, _ = await oidc_handler.get_current_active_user_from_openid_token(mock_token)

    mock_add_user.assert_called_once()
    assert user == mock_user


async def test_oidc_registration_rewrites_a_username_romm_would_reject(
    mocker,
    mock_oidc_enabled,
    mock_oidc_allow_registration_enabled,
    mock_token,
    mock_openid_configuration,
):
    """A provider name like `first.last` used to be stored verbatim, and the
    resulting account could not be edited afterwards."""
    mock_token["userinfo"]["preferred_username"] = "first.last"
    mocker.patch(
        "handler.database.db_user_handler.get_user_by_email", return_value=None
    )
    mocker.patch(
        "handler.database.db_user_handler.get_user_by_username", return_value=None
    )
    mock_add_user = mocker.patch(
        "handler.database.db_user_handler.add_user",
        return_value=MagicMock(
            email="test@example.com", enabled=True, has_password=False, role=Role.USER
        ),
    )
    mocker.patch.object(
        StarletteOAuth2App,
        "load_server_metadata",
        return_value=mock_openid_configuration,
    )

    oidc_handler = OpenIDHandler()
    await oidc_handler.get_current_active_user_from_openid_token(mock_token)

    assert mock_add_user.call_args.args[0].username == "first-last"


async def test_oidc_registration_rejects_a_taken_username(
    mocker,
    mock_oidc_enabled,
    mock_oidc_allow_registration_enabled,
    mock_token,
    mock_openid_configuration,
):
    """Two providers' `a.user` and `a-user` sanitize to the same name, and the
    column is unique."""
    mock_token["userinfo"]["preferred_username"] = "a.user"
    mocker.patch(
        "handler.database.db_user_handler.get_user_by_email", return_value=None
    )
    mocker.patch(
        "handler.database.db_user_handler.get_user_by_username",
        side_effect=lambda username: MagicMock() if username == "a-user" else None,
    )
    mock_add_user = mocker.patch(
        "handler.database.db_user_handler.add_user",
        return_value=MagicMock(
            email="test@example.com", enabled=True, has_password=False, role=Role.USER
        ),
    )
    mocker.patch.object(
        StarletteOAuth2App,
        "load_server_metadata",
        return_value=mock_openid_configuration,
    )

    oidc_handler = OpenIDHandler()
    with pytest.raises(HTTPException) as exc_info:
        await oidc_handler.get_current_active_user_from_openid_token(mock_token)

    assert exc_info.value.status_code == status.HTTP_409_CONFLICT
    mock_add_user.assert_not_called()


async def test_oidc_registration_keeps_a_long_username_inside_the_column(
    mocker,
    mock_oidc_enabled,
    mock_oidc_allow_registration_enabled,
    mock_token,
    mock_openid_configuration,
):
    """A provider is free to hand out a name longer than the column."""
    mock_token["userinfo"]["preferred_username"] = "b" * (TEXT_FIELD_LENGTH + 10)
    mocker.patch(
        "handler.database.db_user_handler.get_user_by_email", return_value=None
    )
    mocker.patch(
        "handler.database.db_user_handler.get_user_by_username", return_value=None
    )
    mock_add_user = mocker.patch(
        "handler.database.db_user_handler.add_user",
        return_value=MagicMock(
            email="test@example.com", enabled=True, has_password=False, role=Role.USER
        ),
    )
    mocker.patch.object(
        StarletteOAuth2App,
        "load_server_metadata",
        return_value=mock_openid_configuration,
    )

    oidc_handler = OpenIDHandler()
    await oidc_handler.get_current_active_user_from_openid_token(mock_token)

    username = mock_add_user.call_args.args[0].username
    assert len(username) == TEXT_FIELD_LENGTH
    validate_username(username)


async def test_oidc_registration_falls_back_to_the_email_local_part(
    mocker,
    mock_oidc_enabled,
    mock_oidc_allow_registration_enabled,
    mock_token,
    mock_openid_configuration,
):
    """Nothing survives sanitizing a name written in another script."""
    mock_token["userinfo"]["preferred_username"] = "ユーザー"
    mocker.patch(
        "handler.database.db_user_handler.get_user_by_email", return_value=None
    )
    mocker.patch(
        "handler.database.db_user_handler.get_user_by_username", return_value=None
    )
    mock_add_user = mocker.patch(
        "handler.database.db_user_handler.add_user",
        return_value=MagicMock(
            email="test@example.com", enabled=True, has_password=False, role=Role.USER
        ),
    )
    mocker.patch.object(
        StarletteOAuth2App,
        "load_server_metadata",
        return_value=mock_openid_configuration,
    )

    oidc_handler = OpenIDHandler()
    await oidc_handler.get_current_active_user_from_openid_token(mock_token)

    assert mock_add_user.call_args.args[0].username == "test"


async def test_oidc_registration_disabled_allows_existing_user(
    mocker,
    mock_oidc_enabled,
    mock_oidc_allow_registration_disabled,
    mock_token,
    mock_openid_configuration,
):
    """Test that an existing user can still log in when registration is disabled."""
    mock_user = MagicMock(
        email="test@example.com", enabled=True, has_password=False, role=Role.USER
    )
    mocker.patch(
        "handler.database.db_user_handler.get_user_by_email", return_value=mock_user
    )
    mock_add_user = mocker.patch("handler.database.db_user_handler.add_user")
    mocker.patch.object(
        StarletteOAuth2App,
        "load_server_metadata",
        return_value=mock_openid_configuration,
    )

    oidc_handler = OpenIDHandler()
    user, _ = await oidc_handler.get_current_active_user_from_openid_token(mock_token)

    assert user == mock_user
    mock_add_user.assert_not_called()


async def test_oidc_valid_edit_user_role(
    mocker,
    mock_oidc_enabled,
    mock_token,
    mock_openid_configuration,
):
    """Test role change for existing user on login based on OIDC role mapping."""
    mocker.patch("handler.auth.base_handler.OIDC_CLAIM_ROLES", "roles")
    mocker.patch("handler.auth.base_handler.OIDC_ROLE_ADMIN", frozenset({"admin"}))
    mock_token["userinfo"]["roles"] = ["admin"]
    mock_user = MagicMock(
        email="test@example.com", enabled=True, has_password=False, role=Role.USER
    )
    mocker.patch(
        "handler.database.db_user_handler.get_user_by_email", return_value=mock_user
    )
    mock_user_edited = MagicMock(
        email="test@example.com", enabled=True, has_password=False, role=Role.ADMIN
    )
    mock_edit_user = mocker.patch(
        "handler.database.db_user_handler.update_user", return_value=mock_user_edited
    )
    mocker.patch.object(
        StarletteOAuth2App,
        "load_server_metadata",
        return_value=mock_openid_configuration,
    )

    oidc_handler = OpenIDHandler()
    user, _ = await oidc_handler.get_current_active_user_from_openid_token(mock_token)

    assert user == mock_user_edited
    mock_edit_user.assert_called_once_with(
        mock_user.id, {"role": Role.ADMIN}, keep_an_admin=True
    )


async def test_oidc_valid_no_edit_user_role_if_mapping_disabled(
    mocker,
    mock_oidc_enabled,
    mock_token,
    mock_openid_configuration,
):
    """Test that role is not changed for existing user on login if OIDC role mapping is disabled."""
    mock_token["userinfo"]["roles"] = ["admin"]
    mock_user = MagicMock(
        email="test@example.com", enabled=True, has_password=False, role=Role.USER
    )
    mocker.patch(
        "handler.database.db_user_handler.get_user_by_email", return_value=mock_user
    )
    mock_edit_user = mocker.patch(
        "handler.database.db_user_handler.update_user", return_value=mock_user
    )
    mocker.patch.object(
        StarletteOAuth2App,
        "load_server_metadata",
        return_value=mock_openid_configuration,
    )

    oidc_handler = OpenIDHandler()
    user, _ = await oidc_handler.get_current_active_user_from_openid_token(mock_token)

    mock_edit_user.assert_not_called()


@pytest.mark.parametrize(
    "role_claim",
    [{"roles": ["not-mapped"]}, {"roles": "superadmin"}, {"roles": None}, {}],
    ids=["unmapped-group", "string-claim-substring", "null-claim", "missing-claim"],
)
@pytest.mark.parametrize("known_user", [True, False], ids=["existing", "new"])
async def test_oidc_invalid_user_no_roles(
    mocker,
    mock_oidc_enabled,
    mock_token,
    mock_openid_configuration,
    role_claim,
    known_user,
):
    """Test valid token response for user with no roles/access to this application."""
    mocker.patch("handler.auth.base_handler.OIDC_CLAIM_ROLES", "roles")
    mocker.patch("handler.auth.base_handler.OIDC_ROLE_ADMIN", frozenset({"admin"}))
    mocker.patch("handler.auth.base_handler.OIDC_ROLE_EDITOR", frozenset({"editor"}))
    mocker.patch("handler.auth.base_handler.OIDC_ROLE_VIEWER", frozenset({"viewer"}))
    mock_token["userinfo"].update(role_claim)
    mocker.patch(
        "handler.database.db_user_handler.get_user_by_email",
        return_value=(
            MagicMock(
                email="test@example.com",
                enabled=True,
                has_password=False,
                role=Role.ADMIN,
            )
            if known_user
            else None
        ),
    )
    mock_add_user = mocker.patch("handler.database.db_user_handler.add_user")
    mocker.patch.object(
        StarletteOAuth2App,
        "load_server_metadata",
        return_value=mock_openid_configuration,
    )

    oidc_handler = OpenIDHandler()
    with pytest.raises(HTTPException, match="has not been granted any roles") as exc:
        await oidc_handler.get_current_active_user_from_openid_token(mock_token)

    assert exc.value.status_code == status.HTTP_403_FORBIDDEN
    mock_add_user.assert_not_called()


@pytest.mark.parametrize("claim_supported", [True, False])
@pytest.mark.parametrize("email_verified", [False, "false", "False", "no", 0, ""])
async def test_oidc_token_unverified_email(
    mocker,
    mock_oidc_enabled,
    mock_token,
    mock_openid_configuration,
    email_verified,
    claim_supported,
):
    """Test token decoding for unverified email."""
    if not claim_supported:
        mock_openid_configuration["claims_supported"].remove("email_verified")
    mocker.patch.object(
        StarletteOAuth2App,
        "load_server_metadata",
        return_value=mock_openid_configuration,
    )

    unverified_token = mock_token
    unverified_token["userinfo"]["email_verified"] = email_verified

    oidc_handler = OpenIDHandler()
    with pytest.raises(HTTPException, match="Email is not verified"):
        await oidc_handler.get_current_active_user_from_openid_token(unverified_token)


async def test_oidc_token_without_email_verified_claim(
    mocker, mock_oidc_enabled, mock_token, mock_openid_configuration
):
    """Test token decoding with server not supporting email_verified claim."""
    mock_jwt_payload = Token(
        header={"alg": "RS256"},
        claims={"iss": OIDC_SERVER_APPLICATION_URL, "email": "test@example.com"},
    )
    mock_user = MagicMock(
        email="test@example.com", enabled=True, has_password=False, role=Role.USER
    )
    mocker.patch(
        "handler.database.db_user_handler.get_user_by_email", return_value=mock_user
    )

    openid_conf = mock_openid_configuration
    openid_conf["claims_supported"] = openid_conf["claims_supported"].remove(
        "email_verified"
    )
    mocker.patch.object(
        StarletteOAuth2App, "load_server_metadata", return_value=openid_conf
    )

    unverified_token = mock_token
    del unverified_token["userinfo"]["email_verified"]

    oidc_handler = OpenIDHandler()
    user, userinfo = await oidc_handler.get_current_active_user_from_openid_token(
        mock_token
    )

    assert user is not None
    assert userinfo is not None

    assert user == mock_user
    assert userinfo.get("email") == mock_jwt_payload.claims.get("email")


async def test_oidc_valid_no_edit_user_role_if_claim_not_in_userinfo(
    mocker,
    mock_oidc_enabled,
    mock_token,
    mock_openid_configuration,
):
    """A viewer wildcard lets in a user without the role claim, and leaves an existing user's role alone."""
    mocker.patch("handler.auth.base_handler.OIDC_CLAIM_ROLES", "roles")
    mocker.patch("handler.auth.base_handler.OIDC_ROLE_ADMIN", frozenset({"admin"}))
    mocker.patch("handler.auth.base_handler.OIDC_ROLE_VIEWER", frozenset({"*"}))
    # The OIDC provider does NOT include the roles claim in userinfo
    mock_token["userinfo"].pop("roles", None)
    mock_user = MagicMock(
        email="test@example.com", enabled=True, has_password=False, role=Role.ADMIN
    )
    mocker.patch(
        "handler.database.db_user_handler.get_user_by_email", return_value=mock_user
    )
    mock_edit_user = mocker.patch(
        "handler.database.db_user_handler.update_user", return_value=mock_user
    )
    mocker.patch.object(
        StarletteOAuth2App,
        "load_server_metadata",
        return_value=mock_openid_configuration,
    )

    oidc_handler = OpenIDHandler()
    user, _ = await oidc_handler.get_current_active_user_from_openid_token(mock_token)

    # The user's existing ADMIN role should be preserved
    mock_edit_user.assert_not_called()
    assert user is not None
    assert user.role == Role.ADMIN


async def test_oidc_invalid_token_signature(mock_oidc_enabled):
    """Test token decoding raises exception for invalid signature."""
    oidc_handler = OpenIDHandler()
    token = {"id_token": "invalid_signature_token"}
    with pytest.raises(HTTPException):
        await oidc_handler.get_current_active_user_from_openid_token(token)


@pytest.fixture
def mock_id_token_only_standard_claims(mock_token):
    """A token whose ID token carries only the standard claims, as Authelia sends it."""
    mock_token["access_token"] = "access-token"
    mock_token["userinfo"] = {
        "iss": "http://localhost:9000/application/o/romm/",
        "sub": "subject-id",
        "aud": "",
        "exp": 1735397871,
        "iat": 1735397571,
        "nonce": "",
    }
    return mock_token


async def test_oidc_fetches_missing_claims_from_userinfo_endpoint(
    mocker,
    mock_oidc_enabled,
    mock_oidc_allow_registration_enabled,
    mock_id_token_only_standard_claims,
    mock_openid_configuration,
):
    mocker.patch("handler.auth.base_handler.OIDC_CLAIM_ROLES", "groups")
    mocker.patch("handler.auth.base_handler.OIDC_ROLE_ADMIN", frozenset({"admins"}))
    mocker.patch.object(
        StarletteOAuth2App,
        "load_server_metadata",
        return_value=mock_openid_configuration,
    )
    mock_userinfo = mocker.patch.object(
        StarletteOAuth2App,
        "userinfo",
        return_value={
            "sub": "subject-id",
            "iss": "https://elsewhere.example.com",
            "email": "test@example.com",
            "email_verified": True,
            "preferred_username": "testuser",
            "groups": ["admins"],
        },
    )
    mocker.patch(
        "handler.database.db_user_handler.get_user_by_email", return_value=None
    )
    mock_add_user = mocker.patch(
        "handler.database.db_user_handler.add_user",
        return_value=MagicMock(enabled=True),
    )

    oidc_handler = OpenIDHandler()
    _, userinfo = await oidc_handler.get_current_active_user_from_openid_token(
        mock_id_token_only_standard_claims
    )

    mock_userinfo.assert_awaited_once_with(token=mock_id_token_only_standard_claims)
    new_user = mock_add_user.call_args.args[0]
    assert new_user.email == "test@example.com"
    assert new_user.username == "testuser"
    assert new_user.role == Role.ADMIN
    # ID token claims win over the UserInfo response
    assert userinfo is not None
    assert userinfo["iss"] == "http://localhost:9000/application/o/romm/"


async def test_oidc_skips_userinfo_endpoint_when_id_token_has_the_claims(
    mocker, mock_oidc_enabled, mock_token, mock_openid_configuration
):
    mock_token["access_token"] = "access-token"
    mock_token["userinfo"]["picture"] = "https://idp.example/me.png"
    mocker.patch("handler.auth.base_handler.OIDC_CLAIM_ROLES", "")
    mocker.patch.object(
        StarletteOAuth2App,
        "load_server_metadata",
        return_value=mock_openid_configuration,
    )
    mock_userinfo = mocker.patch.object(StarletteOAuth2App, "userinfo")
    mocker.patch(
        "handler.database.db_user_handler.get_user_by_email",
        return_value=MagicMock(
            email="test@example.com", enabled=True, has_password=False, role=Role.USER
        ),
    )

    oidc_handler = OpenIDHandler()
    await oidc_handler.get_current_active_user_from_openid_token(mock_token)

    mock_userinfo.assert_not_called()


async def test_oidc_ignores_userinfo_response_with_another_subject(
    mocker,
    mock_oidc_enabled,
    mock_id_token_only_standard_claims,
    mock_openid_configuration,
):
    mocker.patch.object(
        StarletteOAuth2App,
        "load_server_metadata",
        return_value=mock_openid_configuration,
    )
    mocker.patch.object(
        StarletteOAuth2App,
        "userinfo",
        return_value={"sub": "someone-else", "email": "test@example.com"},
    )

    oidc_handler = OpenIDHandler()
    with pytest.raises(HTTPException, match="Email is missing"):
        await oidc_handler.get_current_active_user_from_openid_token(
            mock_id_token_only_standard_claims
        )


async def test_oidc_userinfo_endpoint_failure_falls_back_to_id_token(
    mocker,
    mock_oidc_enabled,
    mock_id_token_only_standard_claims,
    mock_openid_configuration,
):
    mocker.patch.object(
        StarletteOAuth2App,
        "load_server_metadata",
        return_value=mock_openid_configuration,
    )
    mocker.patch.object(
        StarletteOAuth2App,
        "userinfo",
        side_effect=ConnectionError("connection refused"),
    )

    oidc_handler = OpenIDHandler()
    with pytest.raises(HTTPException, match="Email is missing"):
        await oidc_handler.get_current_active_user_from_openid_token(
            mock_id_token_only_standard_claims
        )


async def test_oidc_userinfo_verification_does_not_vouch_for_another_email(
    mocker, mock_oidc_enabled, mock_token, mock_openid_configuration
):
    mock_token["access_token"] = "access-token"
    del mock_token["userinfo"]["email_verified"]
    mocker.patch.object(
        StarletteOAuth2App,
        "load_server_metadata",
        return_value=mock_openid_configuration,
    )
    mocker.patch.object(
        StarletteOAuth2App,
        "userinfo",
        return_value={
            "sub": mock_token["userinfo"]["sub"],
            "email": "other@example.com",
            "email_verified": True,
        },
    )

    claims = await OpenIDHandler()._with_userinfo_endpoint_claims(
        mock_token, mock_token["userinfo"]
    )

    assert claims["email"] == mock_token["userinfo"]["email"]
    assert "email_verified" not in claims


async def test_oidc_userinfo_endpoint_supplies_a_missing_picture(
    mocker, mock_oidc_enabled, mock_token, mock_openid_configuration
):
    mock_token["access_token"] = "access-token"
    mock_token["userinfo"].pop("picture", None)
    mocker.patch.object(
        StarletteOAuth2App,
        "load_server_metadata",
        return_value=mock_openid_configuration,
    )
    mocker.patch.object(
        StarletteOAuth2App,
        "userinfo",
        return_value={
            "sub": mock_token["userinfo"]["sub"],
            "picture": "https://idp.example/me.png",
        },
    )

    claims = await OpenIDHandler()._with_userinfo_endpoint_claims(
        mock_token, mock_token["userinfo"]
    )

    assert claims["picture"] == "https://idp.example/me.png"


async def test_oidc_discovery_failure_falls_back_to_id_token(
    mocker, mock_oidc_enabled, mock_id_token_only_standard_claims
):
    mocker.patch.object(
        StarletteOAuth2App,
        "load_server_metadata",
        side_effect=ConnectionError("connection refused"),
    )

    claims = await OpenIDHandler()._with_userinfo_endpoint_claims(
        mock_id_token_only_standard_claims,
        mock_id_token_only_standard_claims["userinfo"],
    )

    assert claims == mock_id_token_only_standard_claims["userinfo"]


ISSUER = "http://localhost:9000/application/o/romm/"


def _add_user(
    username: str,
    email: str,
    oidc_sub: str | None = None,
    oidc_issuer: str | None = ISSUER,
    enabled: bool = True,
    password: str | None = None,
) -> User:
    return db_user_handler.add_user(
        User(
            username=username,
            hashed_password=(
                auth_handler.get_password_hash(password) if password else ""
            ),
            email=email,
            oidc_issuer=oidc_issuer if oidc_sub else None,
            oidc_sub=oidc_sub,
            enabled=enabled,
            role=Role.USER,
        )
    )


@pytest.fixture
def mock_discovery(mocker, mock_openid_configuration):
    mocker.patch.object(
        StarletteOAuth2App,
        "load_server_metadata",
        return_value=mock_openid_configuration,
    )


async def test_oidc_login_links_the_identity_to_the_user_matched_by_email(
    mock_oidc_enabled, mock_token, mock_discovery
):
    existing = _add_user("testuser", "test@example.com")
    mock_token["userinfo"]["sub"] = "sub-1"

    user, _ = await OpenIDHandler().get_current_active_user_from_openid_token(
        mock_token
    )

    assert user is not None
    assert user.id == existing.id
    assert (user.oidc_issuer, user.oidc_sub) == (ISSUER, "sub-1")


async def test_oidc_login_refuses_to_link_a_password_account_by_email(
    mocker, mock_oidc_enabled, mock_token, mock_discovery
):
    mocker.patch("handler.auth.base_handler.OIDC_CLAIM_ROLES", "roles")
    mocker.patch("handler.auth.base_handler.OIDC_ROLE_ADMIN", frozenset({"admin"}))
    mock_token["userinfo"]["roles"] = ["admin"]
    mock_token["userinfo"]["sub"] = "sub-1"
    existing = _add_user("testuser", "test@example.com", password="hunter22")

    with pytest.raises(HTTPException) as exc:
        await OpenIDHandler().get_current_active_user_from_openid_token(mock_token)

    assert exc.value.status_code == 403
    unchanged = db_user_handler.get_user(existing.id)
    assert unchanged is not None
    assert unchanged.oidc_sub is None
    assert unchanged.role == Role.USER


async def test_oidc_login_signs_in_a_linked_password_account(
    mock_oidc_enabled, mock_token, mock_discovery
):
    existing = _add_user(
        "testuser", "test@example.com", oidc_sub="sub-1", password="hunter22"
    )
    mock_token["userinfo"]["sub"] = "sub-1"

    user, _ = await OpenIDHandler().get_current_active_user_from_openid_token(
        mock_token
    )

    assert user is not None
    assert user.id == existing.id


async def test_oidc_login_follows_an_email_change_at_the_provider(
    mock_oidc_enabled,
    mock_oidc_allow_registration_disabled,
    mock_token,
    mock_discovery,
):
    existing = _add_user("testuser", "old@example.com", oidc_sub="sub-1")
    mock_token["userinfo"]["sub"] = "sub-1"
    mock_token["userinfo"]["email"] = "new@example.com"

    user, _ = await OpenIDHandler().get_current_active_user_from_openid_token(
        mock_token
    )

    assert user is not None
    assert user.id == existing.id
    assert user.email == "new@example.com"


async def test_oidc_login_keeps_the_email_when_another_user_holds_the_new_one(
    mock_oidc_enabled, mock_token, mock_discovery
):
    existing = _add_user("testuser", "old@example.com", oidc_sub="sub-1")
    _add_user("other", "new@example.com")
    mock_token["userinfo"]["sub"] = "sub-1"
    mock_token["userinfo"]["email"] = "new@example.com"

    user, _ = await OpenIDHandler().get_current_active_user_from_openid_token(
        mock_token
    )

    assert user is not None
    assert user.id == existing.id
    assert user.email == "old@example.com"


async def test_oidc_login_keeps_the_email_when_it_is_claimed_during_login(
    mocker, mock_oidc_enabled, mock_token, mock_discovery
):
    existing = _add_user("testuser", "old@example.com", oidc_sub="sub-1")
    mock_token["userinfo"]["sub"] = "sub-1"
    mock_token["userinfo"]["email"] = "new@example.com"
    # The availability check misses an account that claims the email right after
    mocker.patch(
        "handler.database.db_user_handler.get_user_by_email", return_value=None
    )
    _add_user("other", "new@example.com")

    user, _ = await OpenIDHandler().get_current_active_user_from_openid_token(
        mock_token
    )

    assert user is not None
    assert user.id == existing.id
    assert user.email == "old@example.com"


async def test_oidc_login_refuses_an_email_linked_to_another_subject(
    mock_oidc_enabled, mock_token, mock_discovery
):
    existing = _add_user("testuser", "test@example.com", oidc_sub="sub-1")
    mock_token["userinfo"]["sub"] = "sub-2"

    with pytest.raises(HTTPException) as exc:
        await OpenIDHandler().get_current_active_user_from_openid_token(mock_token)

    assert exc.value.status_code == 403
    unchanged = db_user_handler.get_user(existing.id)
    assert unchanged is not None
    assert unchanged.oidc_sub == "sub-1"


async def test_oidc_login_relinks_an_account_after_a_provider_switch(
    mock_oidc_enabled, mock_token, mock_discovery
):
    existing = _add_user(
        "testuser",
        "test@example.com",
        oidc_sub="sub-1",
        oidc_issuer="https://old-idp.example.com",
    )
    mock_token["userinfo"]["sub"] = "sub-2"

    user, _ = await OpenIDHandler().get_current_active_user_from_openid_token(
        mock_token
    )

    assert user is not None
    assert user.id == existing.id
    assert (user.oidc_issuer, user.oidc_sub) == (ISSUER, "sub-2")


async def test_oidc_login_matches_subjects_exactly(
    mock_oidc_enabled,
    mock_oidc_allow_registration_disabled,
    mock_token,
    mock_discovery,
):
    _add_user("testuser", "old@example.com", oidc_sub="abc")
    mock_token["userinfo"]["sub"] = "ABC"
    mock_token["userinfo"]["email"] = "unknown@example.com"

    with pytest.raises(HTTPException, match="registration is disabled"):
        await OpenIDHandler().get_current_active_user_from_openid_token(mock_token)


async def test_oidc_login_does_not_relink_a_disabled_account(
    mock_oidc_enabled, mock_token, mock_discovery
):
    existing = _add_user("testuser", "test@example.com", enabled=False)
    mock_token["userinfo"]["sub"] = "sub-1"

    with pytest.raises(HTTPException, match="Disabled user"):
        await OpenIDHandler().get_current_active_user_from_openid_token(mock_token)

    unchanged = db_user_handler.get_user(existing.id)
    assert unchanged is not None
    assert unchanged.oidc_sub is None


async def test_oidc_registration_stores_the_identity(
    mock_oidc_enabled,
    mock_oidc_allow_registration_enabled,
    mock_token,
    mock_discovery,
):
    mock_token["userinfo"]["sub"] = "sub-1"

    user, _ = await OpenIDHandler().get_current_active_user_from_openid_token(
        mock_token
    )

    assert user is not None
    assert user.oidc_sub == "sub-1"
    assert db_user_handler.get_user_by_oidc_identity(ISSUER, "sub-1") is not None


async def test_authorize_url_carries_extra_auth_params(mocker, mock_discovery):
    mocker.patch.object(oauth.openid, "authorize_params", {"prompt": "select_account"})

    first = await oauth.openid.create_authorization_url("https://romm.test/cb")
    second = await oauth.openid.create_authorization_url("https://romm.test/cb")

    query = parse_qs(urlsplit(first["url"]).query)
    assert query["prompt"] == ["select_account"]
    assert query["code_challenge_method"] == ["S256"]
    assert query["state"] == [first["state"]]
    assert query["nonce"] == [first["nonce"]]
    assert first["state"] != second["state"]
    assert first["nonce"] != second["nonce"]


@pytest.fixture
def signed_in_through_provider(
    mocker,
    mock_oidc_enabled,
    mock_oidc_allow_registration_enabled,
    mock_token,
    mock_openid_configuration,
):
    """Sign in through the provider with the given claims, admins being in `admins`."""
    mocker.patch("handler.auth.base_handler.OIDC_CLAIM_ROLES", "roles")
    mocker.patch("handler.auth.base_handler.OIDC_ROLE_ADMIN", frozenset({"admins"}))
    mocker.patch("handler.auth.base_handler.OIDC_ROLE_VIEWER", frozenset({"users"}))
    mocker.patch.object(
        StarletteOAuth2App,
        "load_server_metadata",
        return_value=mock_openid_configuration,
    )

    async def sign_in(**claims) -> User:
        mock_token["userinfo"].update({"sub": "subject", **claims})
        user, _ = await OpenIDHandler().get_current_active_user_from_openid_token(
            mock_token
        )
        assert user is not None
        return user

    return sign_in


def _add_oidc_user(username: str, email: str, role: Role = Role.ADMIN) -> User:
    return db_user_handler.add_user(
        User(username=username, email=email, hashed_password="unusable", role=role)
    )


async def test_the_provider_cannot_demote_the_last_admin(signed_in_through_provider):
    admin = _add_oidc_user("boss", "test@example.com")

    user = await signed_in_through_provider(roles=["users"])

    assert (user.id, user.role) == (admin.id, Role.ADMIN)
    # The rest of the sync still applies.
    assert user.oidc_sub == "subject"


async def test_the_provider_cannot_demote_the_last_enabled_admin(
    signed_in_through_provider,
):
    _add_oidc_user("boss", "test@example.com")
    other = _add_oidc_user("other_boss", "other@example.com")
    db_user_handler.update_user(other.id, {"enabled": False})

    user = await signed_in_through_provider(roles=["users"])

    assert user.role == Role.ADMIN


async def test_the_provider_demotes_an_admin_while_another_is_left(
    signed_in_through_provider, mocker
):
    apply = mocker.patch(
        "handler.auth.permission_events.apply_role_change", mocker.AsyncMock()
    )
    _add_oidc_user("boss", "test@example.com")
    _add_oidc_user("other_boss", "other@example.com")

    user = await signed_in_through_provider(roles=["users"])

    assert user.role == Role.USER
    apply.assert_awaited_once_with(user)


@pytest.mark.parametrize("email", ["tést@example.com", "test@éxample.com"])
async def test_a_look_alike_email_does_not_find_the_account(
    signed_in_through_provider, email: str
):
    account = _add_oidc_user("boss", "test@example.com")

    # PostgreSQL finds no account and registers one, MariaDB finds and refuses it.
    try:
        user = await signed_in_through_provider(email=email, roles=["users"])
    except HTTPException as exc:
        assert exc.status_code == status.HTTP_403_FORBIDDEN
    else:
        assert user.id != account.id

    stored = db_user_handler.get_user(account.id)
    assert stored is not None
    assert stored.oidc_sub is None


async def test_an_email_matches_whatever_its_case(signed_in_through_provider):
    account = _add_oidc_user("boss", "Test@Example.com")

    user = await signed_in_through_provider(
        email="test@example.COM", email_verified="true", roles=["admins"]
    )

    assert user.id == account.id
