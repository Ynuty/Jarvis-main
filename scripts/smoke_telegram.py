r"""Офлайн-проверка собранного интерфейса и ядра в отдельном тестовом профиле.

Запуск: core\.venv\Scripts\python scripts/smoke_telegram.py
Нужны playwright и Chromium (или установленный Edge). Реальные данные, микрофон,
хранилище Windows и Telegram не используются. Снимки — build/telegram-smoke/.
"""
from __future__ import annotations

import asyncio
import os
import re
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "build" / "telegram-smoke"
OUT.mkdir(parents=True, exist_ok=True)
os.environ["JARVIS_HOME"] = tempfile.mkdtemp(prefix="profile-", dir=OUT)
os.environ["JARVIS_SECRET"] = "isolated-smoke-secret"
sys.path.insert(0, str(ROOT / "core"))
sys.path.insert(0, str(ROOT / "tests" / "core"))

from fastapi.staticfiles import StaticFiles
from playwright.sync_api import sync_playwright, expect
import uvicorn

from jarvis import auth, config
from jarvis.api import server
from jarvis.db import get_db
from jarvis.engines import engines
from jarvis.settings import Settings


def main():
    # Изолируем внешние зависимости, сохраняя настоящий REST/WS и настоящий UI.
    engines.load_voice = lambda *a: None
    async def offline(*a): return False
    engines.ollama.alive = offline
    engines.llm_ok = False
    server.app.router.on_startup.clear()
    pid = auth.create_profile(get_db(), "Тест Telegram", "1234")
    Settings(get_db(), pid).update({"wizard_done": True, "telegram_dry_run": True, "listen_mode": "ptt"})
    server.app.mount("/", StaticFiles(directory=ROOT / "app" / "dist", html=True))
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    srv = uvicorn.Server(uvicorn.Config(server.app, log_level="error", access_log=False))
    thread = threading.Thread(target=lambda: srv.run(sockets=[sock]), daemon=True)
    thread.start()
    for _ in range(100):
        if srv.started: break
        time.sleep(0.05)
    assert srv.started
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge", headless=True,
                                         args=["--mute-audio", "--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
            page = browser.new_page(viewport={"width": 1440, "height": 1000})
            page.set_default_timeout(10000)
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.on("console", lambda e: errors.append(e.text) if e.type == "error" else None)
            page.goto(f"http://127.0.0.1:{port}/?port={port}&s={config.LAUNCH_SECRET}")
            page.get_by_role("button", name=re.compile("Тест Telegram")).click()
            page.get_by_label("PIN или пароль").fill("1234")
            page.get_by_role("button", name="Войти", exact=True).click()
            page.get_by_role("button", name="Настройки", exact=True).click()
            print("UI: профиль открыт, проверяю настройки", flush=True)
            expect(page.get_by_role("heading", name="Telegram", exact=True)).to_be_visible()
            dry = page.get_by_label("Dry-run: тестировать без подключения и отправки")
            expect(dry).to_be_checked()
            with page.expect_response(lambda r: r.url.endswith("/api/settings") and r.request.method == "PUT"):
                dry.uncheck()
            with page.expect_response(lambda r: r.url.endswith("/api/settings") and r.request.method == "PUT"):
                dry.check()
            expect(page.get_by_text("Уже открытый Telegram Desktop", exact=True)).to_be_visible()
            expect(page.get_by_label("API ID", exact=True)).to_have_count(0)
            page.screenshot(path=str(OUT / "settings.png"), full_page=True)
            # Проверяем карточку Telegram при узком окне, не переопределяя существующую тему.
            page.set_viewport_size({"width": 800, "height": 900})
            expect(page.get_by_role("heading", name="Telegram", exact=True)).to_be_visible()
            page.screenshot(path=str(OUT / "settings-800.png"), full_page=True)
            page.set_viewport_size({"width": 1440, "height": 1000})
            page.get_by_role("button", name="Джарвис", exact=True).click()
            command = page.get_by_role("textbox", name="Команда", exact=True)
            command.fill("Напиши Максу в Телеграм: Завтра буду!")
            command.press("Enter")
            expect(page.get_by_role("alertdialog")).to_contain_text("Завтра буду!")
            command.fill("Замени слово завтра на сегодня")
            command.press("Enter")
            expect(page.get_by_role("alertdialog")).to_contain_text("сегодня буду!")
            page.screenshot(path=str(OUT / "confirmation.png"), full_page=True, animations="disabled")
            page.get_by_role("button", name="Подтвердить", exact=True).click()
            expect(page.get_by_role("alertdialog")).to_have_count(0)
            expect(page.get_by_text("Dry-run завершён: сообщение не отправлялось.", exact=True)).to_be_visible()
            assert not errors, errors
            assert len(server.sessions[pid].flow.backend.sent) == 1
            browser.close()
        print("PASS: login, settings, dry-run toggle, Desktop without login, draft, edit, confirmation.")
        print("PASS: no JavaScript errors. No real Telegram requests or messages. Screenshots:", OUT)
    finally:
        srv.should_exit = True
        thread.join(timeout=5)
        sock.close()


if __name__ == "__main__":
    main()
