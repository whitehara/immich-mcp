"""Cloudflare Access が付与する JWT (Cf-Access-Jwt-Assertion) の検証。

複数の server で同じファイルをそのままコピーして使う (依存は PyJWT[crypto] だけ)。
変更は正本で行い、各コピーへ反映する。

HTTP で起動するときだけ呼び出すこと (stdio では呼ばない)。
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import re
import threading
import time
import urllib.request
from collections.abc import Awaitable, Callable, Mapping, MutableMapping
from concurrent.futures import Future
from dataclasses import dataclass
from typing import Any

import jwt

logger = logging.getLogger("mcp_access")

MODE_ACCESS = "cloudflare-access"
MODE_DISABLED = "disabled"
ASSERTION_HEADER = b"cf-access-jwt-assertion"
CLAIMS_SCOPE_KEY = "mcp_access.claims"

_STRIPPED_HEADERS = (ASSERTION_HEADER, b"authorization")
_JWKS_LIFESPAN_SEC = 3600
_JWKS_TIMEOUT_SEC = 10
# 取得を待つ側の全体の上限 (urllib の timeout はソケット操作ごとのため)
_JWKS_WAIT_SEC = 10
_UNKNOWN_KID_REFRESH_INTERVAL_SEC = 30
# 鍵の取得に失敗した後、次に取りに行くまでの間隔 (その間はすぐ 503)
_FETCH_FAILURE_COOLDOWN_SEC = 5
_JWKS_MAX_BYTES = 1_000_000
# Access 側とこのホストの時計のずれを許容する幅
_CLOCK_SKEW_LEEWAY_SEC = 60
_TEAM_DOMAIN_RE = re.compile(r"https://[a-z0-9-]+\.cloudflareaccess\.com")
_AUD_RE = re.compile(r"[0-9a-fA-F]{64}")
_TRUE_VALUES = ("1", "true", "on")

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]


@dataclass(frozen=True)
class AccessConfig:
    team_domain: str
    audience: str
    certs_url: str
    allowed_emails: frozenset[str] = frozenset()
    log_claim_names: bool = False


def load_config(env: Mapping[str, str]) -> AccessConfig | None:
    """環境変数から設定を読む。None は検証の明示的な無効化。

    設定の不足や誤りは例外にして起動を失敗させる (検証なしで公開しないため)。
    """
    mode = env.get("MCP_AUTH_MODE", "").strip()
    if mode == MODE_DISABLED:
        return None
    if mode != MODE_ACCESS:
        raise RuntimeError(f"MCP_AUTH_MODE must be '{MODE_ACCESS}' or '{MODE_DISABLED}'")

    names = (
        "CF_ACCESS_TEAM_DOMAIN",
        "CF_ACCESS_AUD",
        "CF_ACCESS_ALLOWED_EMAILS",
        "CF_ACCESS_CERTS_URL",
    )
    values = {name: env.get(name, "").strip() for name in names}
    for name, value in values.items():
        if "[[" in value:
            raise RuntimeError(f"{name} contains an unresolved [[variable]]")

    team_domain = values["CF_ACCESS_TEAM_DOMAIN"].rstrip("/")
    if not _TEAM_DOMAIN_RE.fullmatch(team_domain):
        raise RuntimeError("CF_ACCESS_TEAM_DOMAIN must be 'https://<team>.cloudflareaccess.com'")
    audience = values["CF_ACCESS_AUD"]
    if not _AUD_RE.fullmatch(audience):
        raise RuntimeError("CF_ACCESS_AUD must be 64 hexadecimal characters")

    raw_emails = values["CF_ACCESS_ALLOWED_EMAILS"]
    emails = frozenset(e.strip().lower() for e in raw_emails.split(",") if e.strip())
    if raw_emails and not emails:
        raise RuntimeError("CF_ACCESS_ALLOWED_EMAILS has no address")

    certs_url = values["CF_ACCESS_CERTS_URL"] or f"{team_domain}/cdn-cgi/access/certs"
    if not certs_url.startswith(("https://", "http://")):
        raise RuntimeError("CF_ACCESS_CERTS_URL must be an http(s) URL")
    return AccessConfig(
        team_domain=team_domain,
        audience=audience,
        certs_url=certs_url,
        allowed_emails=emails,
        log_claim_names=env.get("MCP_ACCESS_LOG_CLAIM_NAMES", "").strip().lower() in _TRUE_VALUES,
    )


class Rejected(Exception):
    def __init__(self, status: int, reason: str) -> None:
        super().__init__(reason)
        self.status = status
        self.reason = reason


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """certs のリダイレクトは追わない (取得先を設定値に限る)。"""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


class AccessVerifier:
    """Access JWT を検証する。

    鍵の取得は専用の thread で同時に 1 つだけ実行し (single-flight)、待つ側は
    executor の thread を占有せずに await する。
    """

    def __init__(self, config: AccessConfig) -> None:
        self.config = config
        self._lock = threading.Lock()
        self._keys: dict[str, jwt.PyJWK] | None = None
        self._fetched_at = 0.0
        self._failed_at = float("-inf")
        self._last_forced_refresh = float("-inf")
        self._inflight: Future[dict[str, jwt.PyJWK]] | None = None
        self._claim_names_logged = False
        if config.certs_url != f"{config.team_domain}/cdn-cgi/access/certs":
            logger.warning("CF_ACCESS_CERTS_URL overrides the certs URL (test only)")

    def probe_keys(self) -> None:
        """起動時に 1 回鍵を取得し、成否だけをログに出す。失敗しても起動は続ける。"""
        try:
            with self._lock:
                future = self._start_fetch()
            try:
                future.result(timeout=_JWKS_WAIT_SEC)
            except TimeoutError:
                self._abandon(future)
                raise
        except Exception as exc:  # noqa: BLE001 - 起動は続ける
            logger.error("Access certs fetch at startup failed: %s", type(exc).__name__)
        else:
            logger.info("Access certs fetch at startup succeeded")

    async def verify(self, assertions: list[str]) -> dict[str, Any]:
        """assertion ヘッダの値の一覧を検証し、claim を返す。拒否は Rejected。"""
        if not assertions:
            raise Rejected(403, "missing")
        if len(assertions) > 1:
            raise Rejected(403, "duplicated")
        token = assertions[0]

        try:
            header = jwt.get_unverified_header(token)
        except (jwt.PyJWTError, ValueError, RecursionError):
            raise Rejected(403, "malformed") from None
        kid = header.get("kid")
        if header.get("alg") != "RS256" or not isinstance(kid, str):
            raise Rejected(403, "bad_header")

        key = await self._signing_key(kid)
        try:
            claims: dict[str, Any] = jwt.decode(
                token,
                key.key,
                algorithms=["RS256"],
                audience=self.config.audience,
                issuer=self.config.team_domain,
                options={"require": ["exp", "iss", "aud"]},
                leeway=_CLOCK_SKEW_LEEWAY_SEC,
            )
        except jwt.ExpiredSignatureError:
            raise Rejected(403, "expired") from None
        except jwt.InvalidAudienceError:
            raise Rejected(403, "bad_aud") from None
        except jwt.InvalidIssuerError:
            raise Rejected(403, "bad_iss") from None
        except jwt.ImmatureSignatureError:
            raise Rejected(403, "not_yet_valid") from None
        except (jwt.PyJWTError, ValueError, TypeError, OverflowError, RecursionError):
            raise Rejected(403, "invalid") from None

        iat = claims.get("iat")
        if isinstance(iat, (int, float)) and iat > time.time() + _CLOCK_SKEW_LEEWAY_SEC:
            raise Rejected(403, "not_yet_valid")
        if self.config.allowed_emails:
            email = claims.get("email")
            if not isinstance(email, str) or email.lower() not in self.config.allowed_emails:
                raise Rejected(403, "email_not_allowed")
        if self.config.log_claim_names and not self._claim_names_logged:
            self._claim_names_logged = True
            logger.warning("Access JWT claim names: %s", json.dumps(sorted(claims)))
        return claims

    async def _signing_key(self, kid: str) -> jwt.PyJWK:
        """kid に対応する公開鍵を返す。期限切れの鍵は、取得できなくても使わない。"""
        for _ in range(3):
            found = self._lookup(kid)
            if isinstance(found, jwt.PyJWK):
                return found
            if found is None:
                break
            try:
                keys = await asyncio.wait_for(asyncio.wrap_future(found), _JWKS_WAIT_SEC)
            except TimeoutError:
                self._abandon(found)
                raise Rejected(503, "certs_unavailable") from None
            except Exception:  # noqa: BLE001 - 取得失敗の種類を問わず 503
                raise Rejected(503, "certs_unavailable") from None
            if kid in keys:
                return keys[kid]
        raise Rejected(403, "unknown_kid")

    def _lookup(self, kid: str) -> jwt.PyJWK | Future[dict[str, jwt.PyJWK]] | None:
        """キャッシュの鍵、待つべき取得、または None (unknown kid) を返す。

        未知の kid による再取得は間隔を空ける (不正な token の連打で
        certs エンドポイントを叩き続けないため)。
        """
        with self._lock:
            now = time.monotonic()
            if self._keys is None or now - self._fetched_at >= _JWKS_LIFESPAN_SEC:
                return self._start_fetch()
            if kid in self._keys:
                return self._keys[kid]
            if self._inflight is not None:
                return self._inflight
            if now - self._last_forced_refresh < _UNKNOWN_KID_REFRESH_INTERVAL_SEC:
                return None
            future = self._start_fetch()
            self._last_forced_refresh = now
            return future

    def _start_fetch(self) -> Future[dict[str, jwt.PyJWK]]:
        """実行中の取得を返すか、新しく始める。self._lock を持って呼ぶ。"""
        if self._inflight is None:
            if time.monotonic() - self._failed_at < _FETCH_FAILURE_COOLDOWN_SEC:
                raise Rejected(503, "certs_unavailable")
            future: Future[dict[str, jwt.PyJWK]] = Future()
            future.set_running_or_notify_cancel()
            self._inflight = future
            try:
                threading.Thread(target=self._run_fetch, args=(future,), daemon=True).start()
            except Exception as exc:  # noqa: BLE001 - 次の要求でやり直せるように戻す
                self._inflight = None
                logger.error("Access certs fetch could not start: %s", type(exc).__name__)
                raise Rejected(503, "certs_unavailable") from None
        return self._inflight

    def _mark_failed(self) -> None:
        """失敗を記録する。self._lock を持って呼ぶ。

        失敗した取得は、未知の kid の再取得の枠を使わなかったことにする
        (鍵の入れ替え直後の 1 回の失敗で、新しい kid が拒否され続けないように)。
        """
        self._failed_at = time.monotonic()
        self._last_forced_refresh = float("-inf")
        self._inflight = None

    def _abandon(self, future: Future[dict[str, jwt.PyJWK]]) -> None:
        """終わらない取得を捨てる (次の取得を塞がないように)。"""
        with self._lock:
            if self._inflight is future:
                logger.error("Access certs unavailable: fetch did not finish in time")
                self._mark_failed()

    def _run_fetch(self, future: Future[dict[str, jwt.PyJWK]]) -> None:
        try:
            keys = _parse_jwks(self._download())
        except Exception as exc:  # noqa: BLE001 - 待っている全員へ失敗を伝える
            logger.error("Access certs unavailable: %s", type(exc).__name__)
            with self._lock:
                if self._inflight is future:
                    self._mark_failed()
            future.set_exception(exc)
        else:
            with self._lock:
                if self._inflight is future:
                    self._keys = keys
                    self._fetched_at = time.monotonic()
                    self._failed_at = float("-inf")
                    self._inflight = None
            future.set_result(keys)

    def _download(self) -> Any:
        opener = urllib.request.build_opener(_NoRedirect)
        with opener.open(self.config.certs_url, timeout=_JWKS_TIMEOUT_SEC) as response:
            return json.loads(response.read(_JWKS_MAX_BYTES))


def _parse_jwks(body: Any) -> dict[str, jwt.PyJWK]:
    """署名用の RSA 鍵を kid ごとに取り出す。壊れた鍵は飛ばす。1 本もなければ例外。"""
    keys: dict[str, jwt.PyJWK] = {}
    for data in body["keys"]:
        try:
            if data.get("kty") != "RSA" or data.get("use") not in (None, "sig"):
                continue
            if data.get("alg") not in (None, "RS256"):
                continue
            kid = data.get("kid")
            if isinstance(kid, str):
                keys[kid] = jwt.PyJWK(data, algorithm="RS256")
        except Exception:  # noqa: BLE001 - 壊れた鍵 1 本で全体を落とさない
            logger.warning("Access certs: skipped an unusable key")
    if not keys:
        raise ValueError("certs has no signing key")
    return keys


def _is_loopback(scope: Scope) -> bool:
    client = scope.get("client")
    if not client:
        return False
    try:
        address = ipaddress.ip_address(client[0])
    except ValueError:
        return False
    mapped = getattr(address, "ipv4_mapped", None)
    return bool((mapped or address).is_loopback)


class AccessJWTMiddleware:
    """全 HTTP リクエストの Access JWT を検証する ASGI middleware。

    401 と WWW-Authenticate は返さない。呼び出し元 (MCP portal) に
    OAuth のやり直しと解釈させないため。検証した claim は
    scope["mcp_access.claims"] に入れ、Authorization と assertion は後段へ渡さない。
    """

    def __init__(
        self,
        app: ASGIApp,
        config: AccessConfig,
        health_path: str | None = None,
        probe: bool = True,
    ) -> None:
        self.app = app
        self.verifier = AccessVerifier(config)
        self.health_path = health_path
        if probe:
            threading.Thread(target=self.verifier.probe_keys, daemon=True).start()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self.app(scope, receive, send)
            return
        if scope["type"] != "http":
            await send({"type": "websocket.close", "code": 1008})
            return

        headers = list(scope["headers"])
        forwarded = dict(scope)
        forwarded["headers"] = [(k, v) for k, v in headers if k.lower() not in _STRIPPED_HEADERS]
        forwarded.pop(CLAIMS_SCOPE_KEY, None)
        if not self._is_healthcheck(scope):
            assertions = [
                v.decode("latin-1") for k, v in headers if k.lower() == ASSERTION_HEADER
            ]
            try:
                claims = await self.verifier.verify(assertions)
            except Rejected as exc:
                logger.warning("Access JWT rejected: %s", exc.reason)
                await _reject(send, exc.status)
                return
            forwarded[CLAIMS_SCOPE_KEY] = claims
        await self.app(forwarded, receive, send)

    def _is_healthcheck(self, scope: Scope) -> bool:
        return (
            self.health_path is not None
            and scope.get("method") == "GET"
            and scope.get("path") == self.health_path
            and _is_loopback(scope)
        )


async def _reject(send: Send, status: int) -> None:
    body = b'{"error":"access_denied"}'
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


def protect(app: ASGIApp, env: Mapping[str, str], health_path: str | None = None) -> ASGIApp:
    """設定に従って ASGI app を包む。設定の誤りは例外 (起動失敗)。"""
    config = load_config(env)
    if config is None:
        logger.warning("MCP_AUTH_MODE=disabled: Access JWT verification is OFF")
        return app
    return AccessJWTMiddleware(app, config, health_path=health_path)
