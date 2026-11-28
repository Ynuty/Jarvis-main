"""Telegram целиком через Session: только моки, никаких живых аккаунтов и отправок."""
import asyncio
import json

import pytest

from conftest import say, wait_confirm
from jarvis import journal
from jarvis.intents.router import find
from jarvis.skills import telegram as tg
from jarvis.skills.base import Ctx
from jarvis.skills.telegram_desktop import DryRunBackend, Peer, TelegramError, matches
from jarvis.text.ru import norm


@pytest.fixture
def backend(session, monkeypatch):
    fake = DryRunBackend()
    fake.dry_run = False  # Только ответы как в реальном режиме; транспорт остаётся поддельным.
    fake.peers += [Peer(106, "Андрей")]
    monkeypatch.setattr(tg, "backend_for", lambda ctx: fake)
    return fake


async def draft(session, text="Напиши Максу в Телеграм: Привет, ты сегодня свободен?"):
    await session.handle_utterance(text)
    return await wait_confirm(session)


async def answer(session, text):
    await session.handle_utterance(text)
    await asyncio.wait_for(session.turn, 3)


async def decline(session):
    if session.pending:
        session.resolve_confirm(session.pending.id, False)
    if session.turn and not session.turn.done():
        await asyncio.wait_for(session.turn, 3)


@pytest.mark.parametrize("phrase", [
    "Напиши Саше в Телеграм, что я скоро буду", "отправь Максиму сообщение: привет",
    "открой переписку с Андреем", "найди группу по математике", "открой канал Новости",
    "напиши сюда: всем привет", "напиши Максу в Телеграм: поставь таймер и найди погоду",
])
def test_routing_before_broad_rules(phrase):
    assert find(norm(phrase))[0].id == "telegram"


@pytest.mark.parametrize("phrase", ["Да", "Отправляй", "Подтверждаю", "Можешь отправить", "Да, отправляй!",
                                   "Теперь отправляй", "Отправь это сообщение"])
def test_strict_yes(phrase):
    assert tg.confirm_yes(phrase)


@pytest.mark.parametrize("phrase", ["да, но не отправляй", "да измени получателя", "не отправляй", "да наверное",
                                   "отправь Максу сообщение: да", "может быть", "давай подумаем"])
def test_not_an_approval(phrase):
    assert not tg.confirm_yes(phrase)


def test_matching_names_partial_and_username():
    peers = [Peer(1, "Макс"), Peer(2, "Макс Работа"), Peer(3, "Андрей", username="andrew")]
    found, exact = matches(peers, "Максу")
    assert len(found) == 2 and not exact
    assert matches(peers, "@andrew") == ([peers[2]], True)
    assert matches(peers, "Андреем") == ([peers[2]], True)
    assert matches(peers, "Анд") == ([peers[2]], False)
    assert matches(peers, "никто") == ([], False)


async def test_open_existing_chat(session, backend):
    await say(session, "Открой переписку с Андреем")
    assert session.flow.current.id == 106
    assert session.flow.state == tg.State.CHAT_OPEN
    assert backend.sent == []


async def test_no_contact_clears_previous_recipient(session, backend):
    await say(session, "Открой чат с Димой")
    await say(session, "Открой чат с Несуществующим")
    assert session.flow.current is None
    assert "не найден" in session.last_reply
    await say(session, "Напиши ему, что привет")
    assert session.pending is None and not backend.sent


async def test_ambiguity_requires_choice_and_preserves_text(session, backend):
    await say(session, "Напиши Саше в Телеграм: Я скоро буду!")
    assert session.flow.state == tg.State.SEARCHING
    assert session.pending is None and not backend.drafts
    assert "demo_sasha_work" in session.last_reply
    p = await draft(session, "второй")
    assert "Я скоро буду!" in p.title and "demo_sasha_work" in p.title
    assert session.flow.current.id == 104
    await decline(session)


async def test_partial_single_match_still_asks(session, backend):
    await say(session, "Открой чат с Анд")
    assert session.flow.current is None
    assert len(session.flow.candidates) == 1
    await say(session, "первый")
    assert session.flow.current.id == 106


async def test_indistinguishable_contacts_require_better_query(session, backend):
    backend.peers = [Peer(1, "Саша"), Peer(2, "Саша")]
    await say(session, "Напиши Саше в Телеграм: Привет")
    assert "без видимых отличий" in session.last_reply
    assert not backend.drafts and not session.flow.candidates


async def test_prepare_preserves_original_text_and_never_sends(session, backend):
    text = "Привет, Ёж! URL: https://Example.org/A?b=1 — 15:30."
    p = await draft(session, "Джарвис, напиши Максу в Телеграм: " + text)
    assert text in p.title
    assert backend.drafts[101] == text
    assert session.flow.state == tg.State.AWAITING_CONFIRMATION
    assert backend.sent == []
    await decline(session)


async def test_context_edit_append_and_send(session, backend):
    await say(session, "Открой чат с Димой")
    old = await draft(session, "Напиши ему, что Завтра не приду.")
    old_draft = session.flow.draft
    new = await draft(session, "Замени слово завтра на сегодня")
    assert new.id != old.id and "сегодня не приду." in new.title
    assert session.flow.draft.id != old_draft.id
    session.resolve_confirm(old.id, True)
    assert not new.future.done() and not backend.sent
    newer = await draft(session, "Добавь, что заболел")
    assert "заболел" in newer.title
    await answer(session, "Теперь отправляй")
    assert backend.sent[0][:2] == (102, "сегодня не приду. заболел")
    assert session.flow.state == tg.State.COMPLETED
    assert "проверено" in session.last_reply


async def test_full_edit_and_read_require_new_confirmation(session, backend):
    p = await draft(session)
    await answer(session, "Измени сообщение")
    assert session.pending is None and session.flow.editing
    replacement = await draft(session, "Новый текст с Ё и точкой.")
    assert "Новый текст с Ё и точкой." in replacement.title
    session.resolve_confirm(p.id, True)
    assert backend.sent == []
    read = await draft(session, "Прочитай, что ты написал")
    assert "Новый текст с Ё и точкой." in read.title
    assert read.id != replacement.id
    await decline(session)


@pytest.mark.parametrize("cancel", ["Нет", "Нет, не отправляй", "Стоп", "Отмена"])
async def test_cancel(session, backend, cancel):
    await draft(session)
    await session.handle_utterance(cancel)
    await asyncio.sleep(0.05)
    assert backend.sent == []
    assert session.flow is None or session.flow.state == tg.State.CANCELLED


@pytest.mark.parametrize("yes", ["Да", "Отправляй", "Подтверждаю", "Можешь отправить", "Да, отправляй"])
async def test_confirm_and_duplicate_confirmation(session, backend, yes):
    await draft(session)
    await answer(session, yes)
    assert len(backend.sent) == 1
    await answer(session, yes)
    assert len(backend.sent) == 1


async def test_no_send_without_flow_approval_even_if_preconfirmed(session, backend):
    p = await draft(session)
    flow = session.flow
    r = await session.call_tool(Ctx(session, user_text="отправь"), "telegram.send",
                                {"draft_id": flow.draft.id}, origin="auto", preconfirmed=True)
    assert not r.ok and backend.sent == []
    assert not p.future.done()
    await decline(session)


async def test_recipient_change_invalidates_confirmation(session, backend):
    old = await draft(session)
    new = await draft(session, "Смени получателя на Диму")
    assert "Дима" in new.title
    session.resolve_confirm(old.id, True)
    assert not new.future.done()
    await answer(session, "Да")
    assert len(backend.sent) == 1 and backend.sent[0][0] == 102


async def test_wrong_current_chat_prevents_send(session, backend):
    await draft(session)
    session.flow.current = Peer(999, "Другой")
    await answer(session, "Да")
    assert backend.sent == []
    assert "устарело" in session.last_reply


async def test_manual_draft_change_prevents_send(session, backend):
    await draft(session)
    backend.drafts[101] = "Текст, изменённый вне Джарвиса"
    await answer(session, "Да")
    assert backend.sent == []
    assert session.flow.state == tg.State.ERROR


async def test_existing_manual_draft_not_overwritten(session, backend):
    backend.drafts[101] = "Чужой черновик"
    await say(session, "Напиши Максу в Телеграм: новый")
    assert backend.drafts[101] == "Чужой черновик"
    assert session.pending is None and not backend.sent


async def test_telegram_error_does_not_retry_or_leak(session, backend, monkeypatch, caplog):
    calls = []
    async def broken(*args):
        calls.append(1)
        raise RuntimeError("SECRET-MESSAGE-CONTENT")
    monkeypatch.setattr(backend, "send", broken)
    await draft(session)
    await answer(session, "Да")
    assert "автоматического повтора" in session.last_reply
    await answer(session, "Да")
    assert calls == [1]
    assert "SECRET-MESSAGE-CONTENT" not in caplog.text
    assert "SECRET-MESSAGE-CONTENT" not in json.dumps(journal.recent(session.db, session.profile_id))


async def test_channel_read_only_and_group_search(session, backend):
    await say(session, "Найди группу по математике")
    assert session.flow.current.kind == "group"
    await say(session, "Открой канал Новости")
    await say(session, "Напиши сюда: новости")
    assert "без права" in session.last_reply and not backend.sent


async def test_timeout_never_sends(session, backend, monkeypatch):
    async def timeout(*args, **kwargs):
        return False
    monkeypatch.setattr(session, "ask_confirm", timeout)
    await say(session, "Напиши Максу в Телеграм: привет")
    assert session.flow.state == tg.State.CANCELLED and not backend.sent


async def test_expired_context_no_pronoun_to_old_chat(session, backend):
    await say(session, "Открой чат с Димой")
    session.flow.started -= 181
    await say(session, "Напиши сюда: привет")
    assert session.pending is None and not backend.sent
    assert session.flow.current is None


async def test_unrelated_command_invalidates_old_telegram_context(session, backend):
    await say(session, "Открой чат с Димой")
    await say(session, "Который час")
    assert session.flow is None and "Сейчас" in session.last_reply


async def test_unrelated_command_clears_pending_contact_choices(session, backend):
    await say(session, "Напиши Саше в Телеграм: Привет")
    assert session.flow.candidates
    await say(session, "Который час")
    assert session.flow is None and "Сейчас" in session.last_reply
    assert not backend.drafts and not backend.sent


async def test_voice_uses_same_confirmation(session, backend):
    session.open_until = 0
    await session.handle_utterance("Джарвис, напиши Максу в Телеграм: Привет!", source="voice")
    await wait_confirm(session)
    await session.handle_utterance("Да, отправляй", source="voice")
    await asyncio.wait_for(session.turn, 3)
    assert backend.sent[0][1] == "Привет!"


async def test_content_excluded_from_history_dataset_and_technical_logs(session, backend, caplog):
    session.settings.set("collect_dataset", True)
    await draft(session, "Напиши Максу в Телеграм: СЕКРЕТНОЕ СООБЩЕНИЕ 999")
    await answer(session, "Да")
    rows = {table: [dict(r) for r in session.db.q(f"SELECT * FROM {table}")]
            for table in ("messages", "dataset", "events")}
    assert "СЕКРЕТНОЕ" not in json.dumps(rows, ensure_ascii=False)
    assert "СЕКРЕТНОЕ" not in caplog.text
    assert any(e["tool"] == "telegram.send" and e["status"] == "done" for e in rows["events"])


async def test_llm_can_parse_free_wording_but_not_approve(session, backend, llm):
    llm.queue({"action": "compose", "recipient": "Максу", "text": "Скоро буду!"})
    await draft(session, "В Телеграм передай Максу сообщение с текстом Скоро буду!")
    assert session.flow.draft.text == "Скоро буду!" and not backend.sent
    await decline(session)


async def test_llm_cannot_invent_message_or_recipient(session, backend, llm):
    llm.queue({"action": "compose", "recipient": "Максу", "text": "выдуманный текст"})
    await say(session, "В Телеграм передай Максу сообщение с текстом Привет!")
    assert session.pending is None and not backend.drafts


async def test_stop_during_search(session, backend, monkeypatch):
    started = asyncio.Event()
    async def blocked(*args):
        started.set()
        await asyncio.Event().wait()
    monkeypatch.setattr(backend, "search", blocked)
    await session.handle_utterance("Открой чат с Димой")
    await asyncio.wait_for(started.wait(), 2)
    await session.handle_utterance("Стоп")
    await asyncio.sleep(0)
    assert session.flow is None and not backend.sent


async def test_dry_run_end_to_end(session):
    session.settings.set("telegram_dry_run", True)
    p = await draft(session)
    assert "Dry-run" in p.title
    await answer(session, "Да")
    assert "не отправлялось" in session.last_reply
    assert isinstance(session.flow.backend, DryRunBackend)


async def test_changing_dry_run_before_confirmation_blocks_send(session, backend):
    await draft(session)
    session.settings.set("telegram_dry_run", True)
    await answer(session, "Да")
    assert not backend.sent


async def test_stale_voice_segment_cannot_confirm_new_draft(session, backend, monkeypatch):
    import numpy as np
    from types import SimpleNamespace
    from jarvis.engines import engines
    await draft(session)
    session.speaking = False
    session.speak_until = 0
    monkeypatch.setattr(engines, "stt", SimpleNamespace(ready=True, transcribe=lambda *a: ("Да", 0.1)))
    monkeypatch.setattr(session, "hotwords", lambda: "")
    await session._segment(np.zeros(16000, dtype="float32"), confirmation_id="previous-card")
    assert backend.sent == [] and not session.pending.future.done()
    await decline(session)


async def test_voice_cancel_interrupts_tts(session, backend, monkeypatch):
    import numpy as np
    from types import SimpleNamespace
    from jarvis.engines import engines
    await draft(session)
    session.speaking = True
    monkeypatch.setattr(engines, "stt", SimpleNamespace(ready=True, transcribe=lambda *a: ("Нет, не отправляй", 0.1)))
    monkeypatch.setattr(session, "hotwords", lambda: "")
    await session._segment(np.zeros(16000, dtype="float32"), confirmation_id=session.pending.id)
    await asyncio.sleep(0.05)
    assert not backend.sent
    assert session.flow.state == tg.State.CANCELLED


async def test_mixed_yes_and_edit_never_sends(session, backend, llm):
    await draft(session)
    llm.queue({"action": "none"})
    await answer(session, "Да, но не отправляй")
    assert not backend.sent


async def test_disabled_telegram_send_cannot_be_bypassed(session, backend):
    session.settings.set("disabled_tools", ["telegram.send"])
    await draft(session)
    await answer(session, "Да")
    assert not backend.sent and "отключено" in session.last_reply
