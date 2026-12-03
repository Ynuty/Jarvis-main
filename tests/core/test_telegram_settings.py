"""Режим Telegram в защищённых настройках; отдельной авторизации Telegram нет."""
import httpx
import pytest

from jarvis import auth
from jarvis.skills import telegram as tg
from jarvis.skills.telegram_desktop import DryRunBackend, TelegramBackend
from jarvis.skills.base import Ctx
from conftest import wait_confirm


@pytest.fixture
async def api(session, monkeypatch):
    from jarvis.api import server
    from jarvis import config
    monkeypatch.setattr(config, "LAUNCH_SECRET", "test-launch-secret")
    monkeypatch.setitem(server.sessions, session.profile_id, session)
    token = auth.login(session.db, session.profile_id, "1234")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=server.app), base_url="http://127.0.0.1",
                                headers={"X-Jarvis-Secret": "test-launch-secret", "Authorization": "Bearer " + token}) as c:
        yield c


@pytest.mark.parametrize("headers", [{"Authorization": ""}, {"X-Jarvis-Secret": ""}, {"Host": "evil.example"}])
async def test_settings_require_auth(api, headers):
    assert (await api.put("/api/settings", headers=headers, json={"telegram_dry_run": True})).status_code in (401, 403)


async def test_no_login_endpoints_or_credentials(api, session):
    assert (await api.post("/api/telegram/login", json={})).status_code == 404
    assert (await api.post("/api/telegram/verify", json={})).status_code == 404
    assert (await api.put("/api/settings", json={"telegram_credential_ref": "x"})).status_code == 400
    assert isinstance(tg.backend_for(Ctx(session)), TelegramBackend)


async def test_mail_rules_roundtrip(api):
    rules = [{"match": "from", "value": "ivanov@", "category": "Работа"}]
    assert (await api.put("/api/settings", json={"mail_rules": rules})).status_code == 200
    assert (await api.get("/api/settings")).json()["settings"]["mail_rules"] == rules


async def test_boolean_only(api):
    assert (await api.put("/api/settings", json={"telegram_dry_run": "false"})).status_code == 400
    assert (await api.put("/api/settings", json={"telegram_dry_run": True})).status_code == 200
    assert (await api.get("/api/settings")).json()["settings"]["telegram_dry_run"] is True


@pytest.mark.parametrize("action", ["mode", "logout"])
async def test_mode_switch_or_logout_invalidates_pending(api, session, action):
    session.settings.set("telegram_dry_run", True)
    await session.handle_utterance("Напиши Максу в Телеграм: Привет!")
    pending = await wait_confirm(session)
    backend = session.flow.backend
    if action == "mode":
        response = await api.put("/api/settings", json={"telegram_dry_run": False})
    else:
        response = await api.post("/api/logout")
    assert response.status_code == 200
    session.resolve_confirm(pending.id, True)
    assert session.flow is None and not backend.sent
    assert "telegram_backend" not in session.extras


def test_dry_run_never_initializes_windows(session, monkeypatch):
    session.settings.set("telegram_dry_run", True)
    monkeypatch.setattr(tg, "TelegramBackend", lambda: pytest.fail("Desktop must stay untouched"))
    assert isinstance(tg.backend_for(Ctx(session)), DryRunBackend)
