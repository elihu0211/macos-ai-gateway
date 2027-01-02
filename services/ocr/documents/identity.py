"""呼叫者是誰，以及可使用哪些模型。

Documents 請求經由閘道的 pass-through 路由抵達。閘道會檢查 /v1/documents/... 的金鑰，但 POST /v1/documents 不檢查就轉發，
因此服務在讀取其他任何內容之前，先向閘道查驗每一把金鑰。能呼叫 API 的金鑰都可使用（閘道端的規則在
gateway/documents_access.py）。金鑰有使用者時，工作屬於該使用者，否則屬於金鑰本身。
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

# 閘道接受金鑰的 header，自家的排在最前
KEY_HEADERS = ("x-litellm-api-key", "authorization", "api-key", "x-api-key")
# Bifrost 自訂本機 provider 的前綴；去除後與未加前綴的模型名稱一致
LOCAL_PROVIDER_PREFIXES = ("local-ocr/", "local-redact/", "local-mlx-ocr/")
# 閘道把沒有使用者的金鑰歸在同一個共用名稱下
NO_USER = (None, "", "default_user_id")
# loopback 呼叫絕不可經由環境變數取得的 proxy
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
NOT_GRANTED = "this key is limited to other routes and cannot use documents"


@dataclass(frozen=True)
class Caller:
    owner: str
    models: frozenset[str] | None  # None：不限制
    master: bool = False  # 主金鑰：回應才帶模型名稱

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
        def _bare(model_id: str) -> str:
            for prefix in LOCAL_PROVIDER_PREFIXES:
                if model_id.startswith(prefix):
                    return model_id.removeprefix(prefix)
            return model_id
        allowed: frozenset[str] | None = frozenset(_bare(model["id"]) for model in models.get("data", []))
        status, body = self.get("/key/info", sent)
        master = status == 404
        if master:  # master key：有效，但沒有自己的紀錄
            key = next(iter(sent.values())).removeprefix("Bearer ")
            owner = "key:" + hashlib.sha256(key.encode()).hexdigest()
        elif status == 200:
            info = body.get("info", {})
            user = info.get("user_id")
            owner = (f"user:{user}" if user not in NO_USER
                     else "key:" + hashlib.sha256(str(body.get("key")).encode()).hexdigest())
            # 金鑰的 user_id 若沒有對應的使用者紀錄（例如 Admin UI 把管理者金鑰歸在 default_user_id 之下），閘道不會列
            # 出任何模型，卻允許呼叫。已註冊且清單為空的使用者，或自帶清單的金鑰或團隊，則依清單限制。
            if not allowed and user and not info.get("models") and not info.get("team_id"):
                if self.get("/user/info?user_id=" + urllib.parse.quote(user, safe=""), sent)[0] == 404:
                    allowed = None
        elif status in (401, 403):  # 連自己的紀錄都不能讀的金鑰
            raise HTTPException(403, NOT_GRANTED)
        else:  # 絕不因閘道異常而把使用者的金鑰轉為另一個擁有者
            raise HTTPException(503, "the gateway cannot confirm the API key, retry later")
        return Caller(owner, allowed, master)

    def _get(self, path: str, headers: Mapping[str, str]) -> tuple[int, dict]:
        request = urllib.request.Request(self.url + path, headers=dict(headers))
        try:
            with _OPENER.open(request, timeout=10) as reply:
                return reply.status, json.load(reply)
        except urllib.error.HTTPError as error:
            return error.code, {}
        except (OSError, ValueError):
            return 0, {}
