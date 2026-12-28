import json
import uuid

from starlette.datastructures import MutableHeaders
from starlette.requests import HTTPConnection
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from config import SESSION_MAX_AGE_SECONDS
from handler.redis_handler import as_text, async_cache
from handler.socket_handler import close_login_session_sockets


class RedisSessionMiddleware:
    def __init__(
        self,
        app: ASGIApp,
        session_cookie: str = "session",
        max_age: int = SESSION_MAX_AGE_SECONDS,
        same_site: str = "lax",
        https_only: bool = False,
    ) -> None:
        self.app = app
        self.session_cookie = session_cookie
        self.max_age = max_age
        self.security_flags = "httponly; samesite=" + same_site
        if https_only:
            self.security_flags += "; secure"

    @staticmethod
    async def clear_user_sessions(user_id: str) -> None:
        """
        Clears all active sessions for a given user.
        """
        session_ids = await async_cache.smembers(f"user_sessions:{user_id}")
        if not session_ids:
            return

        # A member arrives as bytes from a client that does not decode, and its
        # repr in a key name would miss the session and leave it live.
        ids = [as_text(sid) for sid in session_ids]
        await async_cache.delete(
            *(f"session:{sid}" for sid in ids), f"user_sessions:{user_id}"
        )
        await close_login_session_sockets(ids)

    @staticmethod
    async def _delete_session(session_id: str, user_id: str | None) -> None:
        async with async_cache.pipeline() as pipe:
            await pipe.delete(f"session:{session_id}")
            if user_id:
                await pipe.srem(f"user_sessions:{user_id}", session_id)
            await pipe.execute()
        if user_id:
            await close_login_session_sockets([session_id])

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        connection = HTTPConnection(scope)
        session_id = None
        initial_user_id = None
        session_cookie_from_request = connection.cookies.get(self.session_cookie)

        if session_cookie_from_request:
            session_id = session_cookie_from_request
            session_data = await async_cache.get(f"session:{session_id}")
            if session_data:
                scope["session"] = json.loads(session_data)
                scope["session"]["session_id"] = session_id
                initial_user_id = scope["session"].get("sub")
            else:
                scope["session"] = {}
        else:
            scope["session"] = {}

        async def send_wrapper(message: Message) -> None:
            nonlocal session_id
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                # Check for user_id to track user-specific sessions
                user_id = scope["session"].get("sub")

                if scope["session"]:
                    # Popped from a copy: a polled socket reads its login session
                    # from the scope only after its handshake was answered.
                    record = dict(scope["session"])
                    existing_id = record.pop("session_id", None)
                    # A new identity gets a new id, so an id planted in the
                    # browser before login never becomes the user's session.
                    if existing_id and user_id != initial_user_id:
                        await self._delete_session(existing_id, initial_user_id)
                        existing_id = None
                    session_id = existing_id or str(uuid.uuid4())
                    session_data_json = json.dumps(record)
                    # Refreshed only while its record is still there, so a
                    # session revoked mid-request is not written back.
                    stored = await async_cache.set(
                        f"session:{session_id}",
                        session_data_json,
                        ex=self.max_age,
                        xx=existing_id is not None,
                    )

                    if stored:
                        # Add session_id to user set of sessions
                        if user_id:
                            await async_cache.sadd(
                                f"user_sessions:{user_id}", session_id
                            )

                        header_value = f"{self.session_cookie}={session_id}; path=/; Max-Age={self.max_age}; {self.security_flags}"
                        headers.append("Set-Cookie", header_value)
                    # A failed refresh leaves the cookie alone, since the browser
                    # may already hold the id a concurrent login rotated into.
                elif session_id:
                    await self._delete_session(session_id, initial_user_id)

                    header_value = f"{self.session_cookie}=null; path=/; expires=Thu, 01 Jan 1970 00:00:00 GMT; {self.security_flags}"
                    headers.append("Set-Cookie", header_value)

            await send(message)

        await self.app(scope, receive, send_wrapper)
