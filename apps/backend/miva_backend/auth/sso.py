"""SSO: the organisation's identity provider signs people in (OIDC authorization code + PKCE). Provisioned, off by
default (`auth.sso_enabled`); local accounts work without it.

    GET /auth/sso/login     -> 302 to the IdP's authorize endpoint (state, nonce and the PKCE verifier kept on the
                               server for 10 minutes)
    GET /auth/sso/callback  -> the code is exchanged for tokens at the IdP (server to server, with the client
                               secret from .env), the user's claims are read from the IdP's userinfo endpoint over
                               TLS, their groups are mapped to a MIVA role (`auth.sso_group_roles`: no mapped group,
                               no access), the user is provisioned or updated (provider "sso", no password), and a
                               normal MIVA session starts.
The IdP's endpoints come from its discovery document (<issuer>/.well-known/openid-configuration). Nothing the
browser sends can choose the role: it comes from the IdP, through code.
"""

from __future__ import annotations

import base64
import hashlib
import secrets
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import urlencode

import httpx
from miva_config.config import AuthSettings
from miva_observability import get_logger

log = get_logger(__name__)


class SsoError(RuntimeError):
    """The SSO sign-in failed (not configured, the IdP refused, the user has no MIVA role, the state is stale)."""


@dataclass
class SsoIdentity:
    subject: str  # the IdP's stable user id
    username: str
    display_name: str
    email: str | None
    role: str


class SsoProvider(Protocol):
    enabled: bool

    async def start(self) -> tuple[str, dict]: ...  # (authorize URL, what to keep until the callback)
    async def finish(self, code: str, pending: dict) -> SsoIdentity: ...


class DisabledSso:
    enabled = False

    async def start(self) -> tuple[str, dict]:
        raise SsoError("SSO is not configured for this MIVA")

    async def finish(self, code: str, pending: dict) -> SsoIdentity:
        raise SsoError("SSO is not configured for this MIVA")


def _pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def role_for(groups: list[str], mapping: dict[str, str]) -> str | None:
    """The strongest MIVA role any of the user's IdP groups maps to (admin > sre > operator), or None."""
    roles = {mapping[g] for g in groups if g in mapping}
    return next((r for r in ("admin", "sre", "operator") if r in roles), None)


class OidcSso:
    enabled = True

    def __init__(self, cfg: AuthSettings, client_secret: str | None, client: httpx.AsyncClient | None = None) -> None:
        if not cfg.sso_issuer or not cfg.sso_client_id:
            raise SsoError("auth.sso_issuer and auth.sso_client_id are required for SSO")
        self.cfg, self.secret = cfg, client_secret
        self.http = client or httpx.AsyncClient(timeout=10.0)
        self._meta: dict | None = None

    async def _discovery(self) -> dict:
        if self._meta is None:
            url = self.cfg.sso_issuer.rstrip("/") + "/.well-known/openid-configuration"
            r = await self.http.get(url)
            r.raise_for_status()
            meta = r.json()
            if meta.get("issuer", "").rstrip("/") != self.cfg.sso_issuer.rstrip("/"):
                raise SsoError("the IdP's discovery document names another issuer")
            self._meta = meta
        return self._meta

    async def start(self) -> tuple[str, dict]:
        meta = await self._discovery()
        verifier, challenge = _pkce()
        state, nonce = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
        q = {
            "response_type": "code", "client_id": self.cfg.sso_client_id, "redirect_uri": self.cfg.sso_redirect_url,
            "scope": self.cfg.sso_scopes, "state": state, "nonce": nonce, "code_challenge": challenge,
            "code_challenge_method": "S256",
        }  # fmt: skip
        return f"{meta['authorization_endpoint']}?{urlencode(q)}", {
            "state": state,
            "nonce": nonce,
            "verifier": verifier,
        }

    async def finish(self, code: str, pending: dict) -> SsoIdentity:
        meta = await self._discovery()
        data = {
            "grant_type": "authorization_code", "code": code, "redirect_uri": self.cfg.sso_redirect_url,
            "client_id": self.cfg.sso_client_id, "code_verifier": pending["verifier"],
        }  # fmt: skip
        if self.secret:
            data["client_secret"] = self.secret
        r = await self.http.post(meta["token_endpoint"], data=data)
        if r.status_code >= 400:
            raise SsoError(f"the IdP refused the code ({r.status_code})")
        access = r.json().get("access_token")
        if not access:
            raise SsoError("the IdP returned no access token")
        u = await self.http.get(meta["userinfo_endpoint"], headers={"Authorization": f"Bearer {access}"})
        if u.status_code >= 400:
            raise SsoError(f"the IdP's userinfo failed ({u.status_code})")
        claims = u.json()
        sub = claims.get("sub")
        if not sub:
            raise SsoError("the IdP's userinfo has no subject")
        groups = claims.get(self.cfg.sso_groups_claim) or []
        groups = [str(g).rsplit("/", 1)[-1] for g in (groups if isinstance(groups, list) else [groups])]
        role = role_for(groups, self.cfg.sso_group_roles)
        if role is None:
            log.warning("SSO sign-in refused: no MIVA group", extra={"groups": len(groups)})
            raise SsoError("your account is not in a MIVA group: ask your administrator for access")
        name = claims.get("preferred_username") or claims.get("email") or sub
        return SsoIdentity(
            subject=str(sub), username=str(name).split("@")[0].lower()[:63], email=claims.get("email"),
            display_name=str(claims.get("name") or name)[:120], role=role,
        )  # fmt: skip
