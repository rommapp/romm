import base64
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import status
from fastapi.testclient import TestClient
from main import app
from tests.audit_events import recorded_events
from tests.auth_helpers import user_headers

from handler.auth import sign_in_failures
from handler.auth.base_handler import auth_handler
from handler.auth.password_attempts import (
    PASSWORD_ATTEMPT_LIMIT,
    PasswordAttempts,
    TooManyPasswordAttemptsException,
)
from handler.redis_handler import sync_cache
from models.user import User


@pytest.fixture(autouse=True)
def _no_earlier_attempts() -> Iterator[None]:
    sync_cache.flushall()
    yield
    sync_cache.flushall()


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(app) as client:
        yield client


def _basic(username: str, password: str) -> dict[str, str]:
    encoded = base64.b64encode(f"{username}:{password}".encode()).decode()
    return {"Authorization": f"Basic {encoded}"}


def _try_wrong(attempts: PasswordAttempts, password: str) -> None:
    attempts.reserve(password)
    attempts.settle(password, correct=False)


def _spend(username: str, address: str | None) -> PasswordAttempts:
    attempts = PasswordAttempts(username, address)
    for i in range(PASSWORD_ATTEMPT_LIMIT):
        _try_wrong(attempts, f"guess-{i}")
    return attempts


def test_different_wrong_passwords_use_up_the_attempts():
    attempts = _spend("maria", "10.0.0.1")
    with pytest.raises(TooManyPasswordAttemptsException):
        attempts.reserve("another")


def test_attempts_are_counted_per_account_and_address():
    _spend("maria", "10.0.0.1")

    PasswordAttempts("maria", "10.0.0.2").reserve("another")
    PasswordAttempts("other", "10.0.0.1").reserve("another")


def test_spellings_that_find_the_same_account_share_its_attempts():
    _spend("Maria", "10.0.0.1")

    with pytest.raises(TooManyPasswordAttemptsException):
        PasswordAttempts("mária", "10.0.0.1").reserve("another")


def test_a_client_repeating_an_outdated_password_uses_one_attempt():
    attempts = PasswordAttempts("maria", "10.0.0.1")

    for _ in range(PASSWORD_ATTEMPT_LIMIT * 2):
        _try_wrong(attempts, "outdated")

    attempts.reserve("current")


def test_guesses_sent_together_share_the_attempts(mocker):
    checked: list[str] = []

    def slow_check(password: str, _hash: str | None) -> bool:
        checked.append(password)
        time.sleep(0.05)
        return False

    mocker.patch.object(auth_handler, "verify_password", side_effect=slow_check)

    def guess(i: int) -> bool:
        try:
            auth_handler.check_password_attempt("maria", f"x{i}", None, "10.0.0.1")
        except TooManyPasswordAttemptsException:
            return False
        return True

    with ThreadPoolExecutor(PASSWORD_ATTEMPT_LIMIT * 4) as pool:
        answers = list(pool.map(guess, range(PASSWORD_ATTEMPT_LIMIT * 4)))

    assert len(checked) == PASSWORD_ATTEMPT_LIMIT
    assert sum(answers) == PASSWORD_ATTEMPT_LIMIT


def test_requests_signing_in_together_use_no_attempts(mocker):
    """Every request of a Basic auth client checks the password, many at a time."""
    attempts = PasswordAttempts("maria", "10.0.0.1")
    for i in range(PASSWORD_ATTEMPT_LIMIT - 1):
        _try_wrong(attempts, f"x{i}")

    def slow_check(_password: str, _hash: str | None) -> bool:
        time.sleep(0.05)
        return True

    mocker.patch.object(auth_handler, "verify_password", side_effect=slow_check)

    def sign_in(_: int) -> bool:
        return auth_handler.check_password_attempt("maria", "right", None, "10.0.0.1")

    with ThreadPoolExecutor(8) as pool:
        assert all(pool.map(sign_in, range(32)))

    attempts.reserve("one more guess")


def test_the_attempts_come_back_after_the_window():
    attempts = _spend("maria", "10.0.0.1")

    assert all(sync_cache.ttl(key) > 0 for key in sync_cache.keys("romm:password-*"))
    sync_cache.delete(attempts._key)
    attempts.reserve("another")


def test_a_redis_outage_refuses_nobody(mocker):
    mocker.patch.object(sync_cache, "transaction", side_effect=ConnectionError("redis"))
    mocker.patch.object(sync_cache, "pipeline", side_effect=ConnectionError("redis"))

    attempts = PasswordAttempts("maria", "10.0.0.1")
    _try_wrong(attempts, "guess")


@pytest.mark.parametrize("username", ["test_admin", "nobody"])
def test_sign_in_refuses_even_the_right_password_once_spent(
    client: TestClient, admin_user: User, username: str
):
    codes = [
        client.post("/api/login", headers=_basic(username, f"x{i}")).status_code
        for i in range(PASSWORD_ATTEMPT_LIMIT)
    ]
    assert set(codes) == {status.HTTP_401_UNAUTHORIZED}

    login = client.post("/api/login", headers=_basic(username, "test_admin_password"))
    grant = client.post(
        "/api/token",
        data={
            "grant_type": "password",
            "username": username,
            "password": "test_admin_password",
        },
    )

    assert login.status_code == status.HTTP_429_TOO_MANY_REQUESTS
    assert grant.status_code == status.HTTP_429_TOO_MANY_REQUESTS


@pytest.mark.parametrize(
    "respell",
    [
        str.upper,
        lambda name: f"{name} ",
        lambda name: f"{name}  ",
        lambda name: f" {name}",
        lambda name: name.replace("a", "\u00e1"),
        lambda name: name.replace("s", "\u00df"),
        lambda name: name.replace("s", "\u017f"),
        lambda name: name.replace("n", "\uff4e"),
        lambda name: name.replace("n", "n\u200b"),
        lambda name: name.replace("n", "n\u00ad"),
    ],
    ids=[
        "case",
        "trailing space",
        "trailing spaces",
        "leading space",
        "accent",
        "sharp s",
        "long s",
        "full width",
        "zero-width space",
        "soft hyphen",
    ],
)
def test_the_limit_answers_alike_whether_or_not_the_name_has_an_account(
    client: TestClient, admin_user: User, respell: Callable[[str], str]
):
    answers = []
    for username in (admin_user.username, "nobody_asks"):
        _spend(username, "testclient")
        spelling = respell(username)
        login = client.post("/api/login", headers=_basic(spelling, "guess"))
        grant = client.post(
            "/api/token",
            data={"grant_type": "password", "username": spelling, "password": "guess"},
        )
        basic = client.get("/api/users/me", headers=_basic(spelling, "guess"))
        answers.append((login.status_code, grant.status_code, basic.status_code))

    assert answers[0] == answers[1]


@pytest.mark.parametrize(
    "respell",
    [
        lambda name: f"{name} ",
        lambda name: name.replace("s", "\u00df"),
        lambda name: name.replace("a", "\u00e1"),
    ],
    ids=["trailing space", "sharp s", "accent"],
)
def test_another_spelling_gives_an_account_no_further_attempts(
    admin_user: User, respell: Callable[[str], str]
):
    _spend(admin_user.username, "10.0.0.1")
    spelling = respell(admin_user.username)

    try:
        user = auth_handler.authenticate_user(
            spelling, "test_admin_password", "10.0.0.1"
        )
    except TooManyPasswordAttemptsException:
        return
    assert user is None


@pytest.mark.parametrize("username", ["TEST_ADMIN", "Test_Admin"])
def test_a_name_typed_in_another_case_signs_in(
    client: TestClient, admin_user: User, username: str
):
    login = client.post("/api/login", headers=_basic(username, "test_admin_password"))

    assert login.status_code == status.HTTP_200_OK


def test_basic_auth_on_any_route_shares_the_limit(client: TestClient, admin_user: User):
    right = _basic("test_admin", "test_admin_password")
    assert client.get("/api/users/me", headers=right).status_code == 200

    for i in range(PASSWORD_ATTEMPT_LIMIT):
        client.get("/api/users/me", headers=_basic("test_admin", f"x{i}"))

    assert client.get("/api/users/me", headers=right).status_code == 401
    assert client.post("/api/login", headers=right).status_code == 429


def test_the_current_password_of_an_account_edit_shares_the_limit(
    client: TestClient, admin_user: User
):
    def edit(current_password: str) -> int:
        return client.put(
            f"/api/users/{admin_user.id}",
            data={"password": "a_new_password", "current_password": current_password},
            headers=user_headers(admin_user),
        ).status_code

    codes = {edit(f"x{i}") for i in range(PASSWORD_ATTEMPT_LIMIT)}

    assert codes == {status.HTTP_403_FORBIDDEN}
    assert edit("test_admin_password") == status.HTTP_429_TOO_MANY_REQUESTS
    [event] = recorded_events()
    assert event.action == "auth.login_failed"
    assert event.data["method"] == "confirm"


def test_a_basic_failure_is_logged_once_for_the_same_credentials(
    client: TestClient, admin_user: User, mocker
):
    log = mocker.patch.object(sign_in_failures, "log")

    for password in ("outdated", "outdated", "outdated", "other"):
        client.get("/api/users/me", headers=_basic("test_admin", password))

    lines = [c.args[0] for c in log.warning.call_args_list]
    assert (
        lines
        == [
            "auth.login_failed method=basic reason=credentials "
            "username=test_admin ip=testclient"
        ]
        * 2
    )
    [event] = recorded_events()
    assert event.action == "auth.login_failed"


def test_a_working_basic_client_records_nothing(client: TestClient, admin_user: User):
    for _ in range(PASSWORD_ATTEMPT_LIMIT + 1):
        response = client.get(
            "/api/users/me", headers=_basic("test_admin", "test_admin_password")
        )
        assert response.status_code == status.HTTP_200_OK

    assert recorded_events() == []
