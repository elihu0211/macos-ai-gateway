"""Who is calling, and which models they may use.

Documents requests arrive through a pass-through route of the gateway. The gateway checks the key on
/v1/documents/... but forwards POST /v1/documents unchecked, so the service asks it about every key
before reading anything else. A key may use documents when its `allowed_routes` cover them (the
gateway applies the same list), and the master key always may. A job belongs to the key's user when it
has one, otherwise to the key itself.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from fastapi import HTTPException

# the headers the gateway accepts a key in, its own first
KEY_HEADERS = ("x-litellm-api-key", "authorization", "api-key", "x-api-key")
# the gateway files keys made without a user under one shared name
NO_USER = (None, "", "default_user_id")
# loopback calls must never go through a proxy taken from the environment
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
NOT_GRANTED = ("this key may not use documents: its allowed_routes need llm_api_routes, info_routes, "
               "/v1/documents and /v1/documents/* (scripts/documents-key.sh)")


def covers_documents(allowed_routes: list[str] | None) -> bool:
    return any(route.endswith("*") and "/v1/documents/x".startswith(route[:-1]) for route in allowed_routes or [])


@dataclass(frozen=True)
class Caller:
    owner: str
    models: frozenset[str] | None  # None: no restriction

    def may_use(self, model: str) -> bool:
        return self.models is None or model in self.models


class Gateway:
    def __init__(self, url: str, ttl: float = 30.0,
                 get: Callable[[str, Mapping[str, str]], tuple[int, dict]] | None = None):
        self.url, self.ttl = url.rstrip("/"), ttl
        self.get = get or self._get
        self.cache: dict[str, tuple[float, Caller]] = {}

    async def identify(self, headers: Mapping[str, str]) -> Caller:
        sent = {name: headers[name] for name in KEY_HEADERS if headers.get(name)}
        if not sent:
            raise HTTPException(401, "an API key is required")
        digest = hashlib.sha256(json.dumps(sent, sort_keys=True).encode()).hexdigest()
        now = time.monotonic()
        cached = self.cache.get(digest)
        if cached and cached[0] > now:
            return cached[1]
        caller = await asyncio.to_thread(self._ask, sent)
        self.cache = {key: value for key, value in self.cache.items() if value[0] > now}
        self.cache[digest] = (now + self.ttl, caller)
        return caller

    def _ask(self, sent: dict[str, str]) -> Caller:
        status, models = self.get("/v1/models", sent)
        if status in (401, 403):
            raise HTTPException(401, "invalid API key")
        if status != 200:
            raise HTTPException(503, "the gateway cannot confirm the API key, retry later")
        allowed: frozenset[str] | None = frozenset(model["id"] for model in models.get("data", []))
        status, body = self.get("/key/info", sent)
        if status == 404:  # the master key: valid, with no record of its own
            key = next(iter(sent.values())).removeprefix("Bearer ")
            owner = "key:" + hashlib.sha256(key.encode()).hexdigest()
        elif status == 200:
            info = body.get("info", {})
            if not covers_documents(info.get("allowed_routes")):
                raise HTTPException(403, NOT_GRANTED)
            user = info.get("user_id")
            owner = (f"user:{user}" if user not in NO_USER
                     else "key:" + hashlib.sha256(str(body.get("key")).encode()).hexdigest())
            # The gateway lists no models for a key whose user_id has no user record (the Admin UI files
            # admin keys under default_user_id, for one), yet lets it call them. A registered user with
            # an empty list, or a key or team with its own list, is restricted as listed.
            if not allowed and user and not info.get("models") and not info.get("team_id"):
                if self.get("/user/info?user_id=" + urllib.parse.quote(user, safe=""), sent)[0] == 404:
                    allowed = None
        elif status in (401, 403):  # a key that may not even read its own record
            raise HTTPException(403, NOT_GRANTED)
        else:  # never turn a user's key into another owner because the gateway is unwell
            raise HTTPException(503, "the gateway cannot confirm the API key, retry later")
        return Caller(owner, allowed)

    def _get(self, path: str, headers: Mapping[str, str]) -> tuple[int, dict]:
        request = urllib.request.Request(self.url + path, headers=dict(headers))
        try:
            with _OPENER.open(request, timeout=10) as reply:
                return reply.status, json.load(reply)
        except urllib.error.HTTPError as error:
            return error.code, {}
        except (OSError, ValueError):
            return 0, {}
