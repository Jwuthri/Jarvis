"""A short-lived xAI realtime client secret, minted from XAI_API_KEY, for the xAI voice.

The xAI voice WebSocket takes a client secret that expires (``XaiRealtimeTransport``); without
``--xai-secret-source`` the brain mints one per connect with ``POST /v1/realtime/client_secrets``
(https://docs.grok.com/developers/rest-api-reference/inference/voice): the key is read from the
environment at each call and sent only to api.grok.com, the secret only lives in the connect frame.
Neither the key, the secret nor the answer's body is ever logged or put in an error message.

Redirects are not followed: an answer that sends the request elsewhere is an error, so the key in
the Authorization header never goes to another address.
"""

from __future__ import annotations

import asyncio
import http.client
import json
import os
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

from jarvis.live.openai_realtime import ProviderConnectError

CLIENT_SECRETS_URL = "https://api.grok.com/v1/realtime/client_secrets"
SECRET_TTL_S = 600  # the documented default; at most 3600
KEY_NAME = "XAI_API_KEY"
MAX_ANSWER_BYTES = 65_536  # the answer is a token and a timestamp


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> None:
        return None  # the 3xx answer then raises HTTPError


_OPENER = urllib.request.build_opener(_NoRedirect)


async def mint_client_secret(*, urlopen: Callable[..., Any] = _OPENER.open, timeout_s: float = 10.0) -> str:
    """A fresh realtime client secret. Raises ProviderConnectError with a reason safe to show."""
    key = os.environ.get(KEY_NAME)
    if not key:
        raise ProviderConnectError(f"{KEY_NAME} is not set in the brain's environment")
    request = urllib.request.Request(
        CLIENT_SECRETS_URL,
        data=json.dumps({"expires_after": {"seconds": SECRET_TTL_S}}).encode("utf-8"),
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        method="POST",
    )

    def post() -> bytes:
        with urlopen(request, timeout=timeout_s) as answer:
            return answer.read(MAX_ANSWER_BYTES + 1)

    try:
        raw = await asyncio.to_thread(post)
    except urllib.error.HTTPError as exc:  # a subclass of URLError: tested first
        code = exc.code
        exc.close()
        if code in (401, 403):
            raise ProviderConnectError(f"xAI refused the key (HTTP {code})") from None
        raise ProviderConnectError(f"xAI could not mint a voice secret (HTTP {code})") from None
    except (OSError, http.client.HTTPException):  # URLError and timeouts are OSErrors; a broken answer is not
        raise ProviderConnectError("xAI could not be reached to mint a voice secret") from None
    try:
        answer = json.loads(raw) if len(raw) <= MAX_ANSWER_BYTES else None
    except ValueError:
        answer = None
    value = answer.get("value") if isinstance(answer, dict) else None
    if not isinstance(value, str) or not value:
        raise ProviderConnectError("xAI answered the secret request without a secret")
    return value
