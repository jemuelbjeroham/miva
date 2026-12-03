"""Sign-in, roles and user management. Guardrail tests: never skip or weaken them."""

import httpx
import pytest
from fastapi.testclient import TestClient
from miva_auth.tokens import sign, signing_key
from miva_backend.auth.service import AuthError, AuthService
from miva_backend.auth.sessions import MemorySessions
from miva_backend.auth.sso import OidcSso, role_for
from miva_backend.auth.users import MemoryUserStore
from miva_backend.main import create_app
from miva_backend.testing import FakeGateway
from miva_config import Settings
from miva_contracts import Severity, Signal
from miva_contracts.auth import Principal, UserCreate
from pydantic import SecretStr

SECRET = "test-auth-secret"


@pytest.fixture
def client(make_backend, cfg):
    cfg.auth.enabled = True
    cfg.auth_secret = SecretStr(SECRET)
    cfg.meet_bot_token = SecretStr("svc-token")
    gw = FakeGateway()
    with TestClient(create_app(lambda: make_backend(approvals=gw), observability=False)) as c:
        c.gateway = gw
        yield c


def login(c, username="admin", password="admin") -> dict:
    r = c.post("/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return r.json()


def csrf(info: dict) -> dict:
    return {"X-CSRF-Token": info["csrf_token"]}


def add_user(c, admin: dict, username: str, role: str, password: str = "s3cret-pass") -> dict:
    r = c.post("/admin/users", json={"username": username, "display_name": username.title(), "role": role,
                                     "password": password}, headers=csrf(admin))  # fmt: skip
    assert r.status_code == 201, r.text
    return r.json()


# ------------------------------------------------------------------ sign-in
def test_the_bootstrap_admin_signs_in_and_is_asked_to_change_the_password(client):
    assert client.get("/auth/config").json() == {"local_enabled": True, "sso_enabled": False,
                                                 "sso_label": "Sign in with SSO"}  # fmt: skip
    assert client.get("/sre/triage").status_code == 401  # nothing without a session
    info = login(client)
    assert info["user"]["role"] == "admin" and info["default_password"] is True
    assert info["consoles"] == {"operator": "full", "sre": "full", "admin": "full"}
    assert "miva_session" in client.cookies and client.get("/auth/me").json()["user"]["username"] == "admin"
    assert client.get("/sre/triage").status_code == 200


def test_wrong_passwords_are_refused_the_same_way_and_lock_the_account(client):
    r1 = client.post("/auth/login", json={"username": "admin", "password": "nope"})
    r2 = client.post("/auth/login", json={"username": "nobody", "password": "nope"})
    assert r1.status_code == r2.status_code == 401 and r1.json() == r2.json()  # no account enumeration
    for _ in range(4):
        client.post("/auth/login", json={"username": "admin", "password": "nope"})
    assert client.post("/auth/login", json={"username": "admin", "password": "admin"}).status_code == 429


def test_changes_need_the_csrf_token_and_sign_out_ends_the_session(client):
    info = login(client)
    assert client.post("/sre/triage/TRI-x", json={"action": "dismiss"}).status_code == 403  # no CSRF header
    assert client.post("/sre/triage/TRI-x", json={"action": "dismiss"}, headers=csrf(info)).status_code == 409
    assert client.post("/auth/logout", headers=csrf(info)).status_code == 204
    assert client.get("/auth/me").status_code == 401


# ------------------------------------------------------------------ roles
def test_each_role_reaches_only_its_consoles(client):
    admin = login(client)
    add_user(client, admin, "opal", "operator")
    add_user(client, admin, "sam", "sre")
    op = login(client, "opal", "s3cret-pass")
    assert op["consoles"] == {"operator": "full", "sre": "none", "admin": "none"}
    assert client.get("/incidents").status_code == 200
    assert client.get("/sre/triage").status_code == 403 and client.get("/admin/users").status_code == 403
    assert client.post("/auth/ws-ticket", json={"console": "operator"}, headers=csrf(op)).status_code == 200
    assert client.post("/auth/ws-ticket", json={"console": "sre"}, headers=csrf(op)).status_code == 403
    sre = login(client, "sam", "s3cret-pass")
    assert sre["consoles"] == {"operator": "read", "sre": "full", "admin": "none"}
    assert client.get("/sre/triage").status_code == 200 and client.get("/admin/users").status_code == 403
    # the operator console is read-only for an SRE: no acting on it, no MIVA voice / chat there
    assert client.post("/operator/reports", json={}, headers=csrf(sre)).status_code == 403
    assert client.post("/auth/ws-ticket", json={"console": "operator"}, headers=csrf(sre)).status_code == 403
    assert client.post("/auth/ws-ticket", json={"console": "sre"}, headers=csrf(sre)).status_code == 200


def test_decisions_are_recorded_with_the_signed_in_user(client):
    admin = login(client)
    add_user(client, admin, "sam", "sre")
    sre = login(client, "sam", "s3cret-pass")
    be = client.app.state.backend
    out = client.portal.call(be.controller.on_signal, Signal(detector="x", channel="CH-04", summary="CH-04 black",
                                                             min_severity=Severity.SEV4))  # fmt: skip
    client.portal.call(be.controller.drain)
    r = client.post(f"/incidents/{out.incident_id}/close", json={"resolution_note": "fixed"}, headers=csrf(sre))
    assert r.status_code == 200 and r.json()["closure"]["closed_by"] == "Sam (sam)"

    async def executor_waits() -> None:
        be.waiters.expect("tok-1")

    client.portal.call(executor_waits)
    r = client.post("/sre/executor/approvals/tok-1", json={"approved": True}, headers=csrf(sre))
    assert r.status_code == 200 and be.waiters.decided_by["tok-1"] == "Sam (sam)"
    [who] = client.gateway.approvers
    assert who.display_name == "Sam (sam)" and who.role == "playout_sre" and who.speaker_id == "user:sam"


def test_the_voice_agent_acts_only_as_the_user_who_opened_the_socket(client):
    admin = login(client)
    op = add_user(client, admin, "opal", "operator")
    sre = add_user(client, admin, "sam", "sre")
    client.cookies.clear()
    key, _ = signing_key(SECRET)

    def as_user(u: dict) -> dict:
        p = Principal(user_id=u["id"], username=u["username"], display_name=u["display_name"], role=u["role"])
        return {"Authorization": "Bearer svc-token",
                "X-Miva-Act-As": sign({"user": p.model_dump()}, key, typ="act_as", ttl_s=60)}  # fmt: skip

    assert client.post("/sre/approvals/tok-2", json={"approved": True}, headers=as_user(op)).status_code == 403
    assert client.post("/sre/approvals/tok-3", json={"approved": True}, headers=as_user(sre)).status_code == 200
    assert client.gateway.approvers[-1].display_name == "Sam (sam)"
    forged = as_user(sre) | {"X-Miva-Act-As": "x.y"}
    assert client.post("/sre/approvals/tok-4", json={"approved": True}, headers=forged).status_code == 401
    assert client.get("/admin/users", headers={"Authorization": "Bearer svc-token"}).status_code == 403


# ------------------------------------------------------------------ user management
def test_admins_add_edit_and_delete_users_with_guards(client):
    admin = login(client)
    me = client.get("/auth/me").json()["user"]
    u = add_user(client, admin, "opal", "operator")
    dup = {"username": "opal", "display_name": "x", "role": "sre", "password": "another-pass"}
    assert client.post("/admin/users", json=dup, headers=csrf(admin)).status_code == 409
    r = client.patch(f"/admin/users/{u['id']}", json={"role": "sre", "display_name": "Opal R"}, headers=csrf(admin))
    assert r.status_code == 200 and r.json()["role"] == "sre"
    assert client.delete(f"/admin/users/{me['id']}", headers=csrf(admin)).status_code == 409  # not yourself
    assert client.patch(f"/admin/users/{me['id']}", json={"role": "sre"}, headers=csrf(admin)).status_code == 409
    assert client.delete(f"/admin/users/{u['id']}", headers=csrf(admin)).status_code == 204
    assert [x["username"] for x in client.get("/admin/users").json()] == ["admin"]
    assert client.post("/auth/login", json={"username": "opal", "password": "s3cret-pass"}).status_code == 401


def test_a_role_change_signs_the_user_out_and_passwords_change(client):
    admin = login(client)
    u = add_user(client, admin, "sam", "sre")
    sre = login(client, "sam", "s3cret-pass")
    sam_cookie = client.cookies.get("miva_session")
    login(client)  # back to the admin
    admin = client.get("/auth/me").json()
    client.patch(f"/admin/users/{u['id']}", json={"role": "operator"}, headers=csrf(admin))
    client.cookies.clear()
    client.cookies.set("miva_session", sam_cookie)
    assert client.get("/auth/me").status_code == 401 and sre  # the old session is gone
    client.cookies.clear()
    login(client)
    admin = client.get("/auth/me").json()
    bad = client.post("/auth/password", json={"current": "wrong", "new": "a-new-password"}, headers=csrf(admin))
    assert bad.status_code == 403
    ok = client.post("/auth/password", json={"current": "admin", "new": "a-new-password"}, headers=csrf(admin))
    assert ok.status_code == 204 and client.get("/auth/me").json()["default_password"] is False
    assert client.post("/auth/login", json={"username": "admin", "password": "a-new-password"}).status_code == 200


def test_sso_when_not_configured_sends_people_back_to_the_sign_in_page(client):
    r = client.get("/auth/sso/login", follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"].endswith("#/signin?error=sso_unavailable")


# ------------------------------------------------------------------ SSO (OIDC), against a fake IdP
def idp(groups: list[str]) -> httpx.AsyncClient:
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/.well-known/openid-configuration"):
            base = "https://idp.example.test/realms/miva"
            return httpx.Response(200, json={"issuer": base, "authorization_endpoint": f"{base}/auth",
                                             "token_endpoint": f"{base}/token",
                                             "userinfo_endpoint": f"{base}/userinfo"})  # fmt: skip
        if req.url.path.endswith("/token"):
            assert b"code_verifier=" in req.content and b"code=the-code" in req.content
            return httpx.Response(200, json={"access_token": "at"})
        return httpx.Response(200, json={"sub": "idp-42", "preferred_username": "jdoe", "name": "Jane Doe",
                                         "email": "jane@example.test", "groups": groups})  # fmt: skip

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def sso_service(groups: list[str]) -> AuthService:
    from miva_auth.policy import AccessPolicy

    cfg = Settings(_env_file=None)
    a = cfg.auth.model_copy(update={"sso_enabled": True, "sso_issuer": "https://idp.example.test/realms/miva",
                                    "sso_client_id": "miva"})  # fmt: skip
    from datetime import UTC, datetime

    return AuthService(MemoryUserStore(), MemorySessions(lambda: datetime.now(UTC)), AccessPolicy.load(cfg.policy_dir),
                       a, key=b"k" * 32, sso=OidcSso(a, None, client=idp(groups)))  # fmt: skip


async def test_sso_provisions_the_user_with_the_role_their_idp_group_maps_to():
    svc = await sso_service(["/MIVA-SRE", "Staff"])
    url = await svc.sso_start()
    assert url.startswith("https://idp.example.test/realms/miva/auth?") and "code_challenge_method=S256" in url
    state = url.split("state=")[1].split("&")[0]
    s, u = await svc.sso_finish("the-code", state)
    assert (u.username, u.role, u.provider, u.password_hash) == ("jdoe", "sre", "sso", None)
    with pytest.raises(AuthError, match="expired or was already used"):
        await svc.sso_finish("the-code", state)


async def test_sso_without_a_miva_group_is_refused():
    svc = await sso_service(["Staff"])
    url = await svc.sso_start()
    with pytest.raises(AuthError, match="not in a MIVA group"):
        await svc.sso_finish("the-code", url.split("state=")[1].split("&")[0])
    assert (
        role_for(["MIVA-Operators", "MIVA-Admins"], {"MIVA-Admins": "admin", "MIVA-Operators": "operator"}) == "admin"
    )


async def test_passwords_are_hashed_and_never_returned():
    svc = await sso_service([])
    p = Principal(user_id="x", username="root", display_name="Root", role="admin")
    prof = await svc.create_user(UserCreate(username="kim", display_name="Kim", role="operator",
                                            password="long-enough"), p)  # fmt: skip
    rec = await svc.users.get(prof.id)
    assert rec.password_hash.startswith("scrypt$") and "long-enough" not in rec.password_hash
    assert "password" not in prof.model_dump_json()
