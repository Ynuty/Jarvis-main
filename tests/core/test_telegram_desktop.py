"""Контракт Desktop и UIA проверяется без окон, аккаунтов, ввода и реальных отправок."""
import asyncio
import threading
from contextlib import nullcontext
from dataclasses import replace
from types import SimpleNamespace as NS

import pytest

from jarvis.skills import telegram_desktop as td


class FakeUI:
    def __init__(self):
        self.ref = td.ChatRef(td.WindowRef(100, 200, (1,), (2,)), (3,), "Любой контакт")
        self.peer = td.Peer(1, self.ref.title, entity=self.ref)
        self.current = td.View(self.ref, (4,), "", (), (5,))
        self.focused = True
        self.sends = []
        self.receipt = True
        self.view_calls = 0

    def context(self): return nullcontext()

    def view(self, peer, check):
        check()
        self.view_calls += 1
        if not self.focused:
            raise td.TelegramError("Telegram потерял фокус.")
        if self.current.chat != peer.entity:
            raise td.TelegramError("В Telegram выбран другой чат.")
        return self.current

    def set_draft(self, peer, snapshot, text, check):
        check()
        self.current = replace(self.current, text=text)

    def send(self, peer, snapshot, check):
        check()
        self.sends.append(snapshot.text)
        if self.receipt:
            self.current = replace(self.current, text="", messages=self.current.messages + (
                td.Message((100 + len(self.sends),), snapshot.text, True, True),))
        else:
            raise td.TelegramError("Неизвестный результат после нажатия кнопки.")


@pytest.fixture
def ui(): return FakeUI()


async def prepared(ui):
    backend = td.TelegramBackend(ui)
    await backend.prepare(ui.peer, "Привет, Ёж!", "")
    return backend


async def test_send_checks_receipt_and_cannot_repeat(ui):
    backend = await prepared(ui)
    await backend.send(ui.peer, "Привет, Ёж!", 9, lambda: True)
    with pytest.raises(td.TelegramError):
        await backend.send(ui.peer, "Привет, Ёж!", 9, lambda: True)
    assert ui.sends == ["Привет, Ёж!"]


@pytest.mark.parametrize("change", ["focus", "chat", "account", "window", "text", "field", "button"])
async def test_changes_after_confirmation_block_send(ui, change):
    backend = await prepared(ui)
    if change == "focus": ui.focused = False
    if change == "chat": ui.current = replace(ui.current, chat=replace(ui.ref, row=(99,)))
    if change == "account": ui.current = replace(ui.current, chat=replace(ui.ref, window=replace(ui.ref.window, account_view=(99,))))
    if change == "window": ui.current = replace(ui.current, chat=replace(ui.ref, window=replace(ui.ref.window, hwnd=99)))
    if change == "text": ui.current = replace(ui.current, text="Вручную изменено")
    if change == "field": ui.current = replace(ui.current, composer=(99,))
    if change == "button": ui.current = replace(ui.current, send_button=())
    with pytest.raises(td.TelegramError):
        await backend.send(ui.peer, "Привет, Ёж!", 1, lambda: True)
    assert not ui.sends


async def test_manual_draft_not_overwritten(ui):
    ui.current = replace(ui.current, text="Мой черновик")
    with pytest.raises(td.TelegramError):
        await td.TelegramBackend(ui).prepare(ui.peer, "Новый текст", "")
    assert ui.current.text == "Мой черновик"


async def test_no_receipt_is_error_and_no_retry(ui):
    backend = await prepared(ui)
    ui.receipt = False
    with pytest.raises(td.TelegramError):
        await backend.send(ui.peer, "Привет, Ёж!", 1, lambda: True)
    with pytest.raises(td.TelegramError):
        await backend.send(ui.peer, "Привет, Ёж!", 1, lambda: True)
    assert len(ui.sends) == 1


async def test_kill_before_send(ui):
    backend = await prepared(ui)
    with pytest.raises(td.TelegramError):
        await backend.send(ui.peer, "Привет, Ёж!", 1, lambda: False)
    assert not ui.sends


@pytest.mark.parametrize("receipt", [
    td.Message((8,), "Привет, Ёж!", False, True),
    td.Message((8,), "Привет, Ёж!", True, False),
    td.Message((8,), "Другой текст", True, True),
    td.Message((7,), "Привет, Ёж!", True, True),
])
async def test_incoming_pending_wrong_or_old_message_is_not_receipt(ui, receipt, monkeypatch):
    ui.current = replace(ui.current, messages=(td.Message((7,), "Привет, Ёж!", True, True),))
    backend = await prepared(ui)
    def send(peer, snapshot, check):
        ui.sends.append(snapshot.text)
        ui.current = replace(ui.current, text="", messages=(receipt,))
    ui.send = send
    # Одно чтение результата, затем немедленный timeout; не ждём 8 секунд.
    clock = iter([0, 1, 20])
    monkeypatch.setattr(td, "time", NS(monotonic=lambda: next(clock), sleep=lambda _: None))
    with pytest.raises(td.TelegramError, match="не подтверждён"):
        await backend.send(ui.peer, "Привет, Ёж!", 1, lambda: True)


async def test_cancellation_stops_worker_before_mutation_and_serializes_profiles(ui):
    backend = td.TelegramBackend(ui)
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()
    def blocked(peer, snapshot, text, check):
        entered.set()
        release.wait(3)
        try:
            check()
            ui.current = replace(ui.current, text=text)
        finally:
            finished.set()
    ui.set_draft = blocked
    task = asyncio.create_task(backend.prepare(ui.peer, "Не вводить", ""))
    assert await asyncio.to_thread(entered.wait, 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError): await task
    release.set()
    assert await asyncio.to_thread(finished.wait, 2)
    assert ui.current.text == ""


class Control:
    """Минимальный UIA double: тестируется адаптер, а не только его вызывающий код."""
    def __init__(self, key, name="", role="PaneControl", cls="", children=(), patterns=None):
        self.key, self.Name, self.ControlTypeName, self.ClassName = (key,), name, role, cls
        self.children, self.patterns = list(children), patterns or {}
        self.IsOffscreen, self.IsEnabled = False, True
        self.ProcessId, self.NativeWindowHandle = 200, 100
    def GetRuntimeId(self): return self.key
    def GetChildren(self): return self.children
    def GetPattern(self, key): return self.patterns.get(key)
    def SetActive(self, **kw): pass


@pytest.fixture
def tree(monkeypatch):
    def value(text): return NS(Value=text, IsReadOnly=False)
    cell = lambda key, name, text: Control(key, name, patterns={"ValuePattern": value(text)})
    row = Control(3, "Любой контакт, Seen, текст входящего @wrong", "ListItemControl", children=[
        cell(31, "Name", "Любой контакт")], patterns={"SelectionItemPattern": NS(IsSelected=True)})
    chats = Control(30, "Chats", "ListControl", children=[row])
    message = Control(10, "ignored", "ListItemControl", children=[
        cell(11, "Message", "Текст"), cell(12, "Sender", "Me"), cell(13, "Delivery", "Sent")])
    history = Control(6, "Messages", "ListControl", children=[message])
    composer = Control(4, "Message", "EditControl", patterns={"ValuePattern": value("")})
    search = Control(8, "Search", "EditControl", patterns={"ValuePattern": value("")})
    send = Control(5, "Send", "ButtonControl", patterns={"InvokePattern": NS(Invoke=lambda **kw: None)})
    header = Control(9, "Любой контакт", cls="HistoryView::TopBarWidget")
    main = Control(2, cls="MainWidget", children=[chats, history, composer, search, send, header])
    root = Control(1, "Telegram", "WindowControl", children=[main])
    desktop = Control(0, children=[root])
    ui = td.WindowsUI()
    ui.auto = NS(GetRootControl=lambda: desktop, GetForegroundControl=lambda: root,
                 PatternId=NS(**{n: n for n in ("ValuePattern", "TextPattern", "InvokePattern", "SelectionItemPattern", "LegacyIAccessiblePattern")}))
    monkeypatch.setattr(ui, "process_is_telegram", lambda pid: pid == 200)
    ref = td.ChatRef(td.WindowRef(100, 200, (1,), (2,)), (3,), "Любой контакт")
    return NS(ui=ui, peer=td.Peer(1, "Любой контакт", entity=ref), root=root, main=main, row=row,
              composer=composer, search=search, send=send, history=history, desktop=desktop, header=header)


def test_uia_reads_structured_receipt_and_ignores_message_username(tree):
    view = tree.ui.view(tree.peer, lambda: None)
    assert view.messages == (td.Message((10,), "Текст", True, True),)
    assert tree.ui.row_info(tree.row) == ("Любой контакт", "user", "")


@pytest.mark.parametrize("change", ["process", "focus", "account", "selection", "missing_field", "duplicate_field", "modal", "header", "missing_header"])
def test_uia_rejects_unverifiable_interface(tree, change):
    if change == "process": tree.root.ProcessId = 999
    if change == "focus": tree.ui.auto.GetForegroundControl = lambda: NS(NativeWindowHandle=999)
    if change == "account": tree.main.key = (99,)
    if change == "selection": tree.row.patterns["SelectionItemPattern"].IsSelected = False
    if change == "missing_field": tree.composer.IsOffscreen = True
    if change == "duplicate_field": tree.main.children.append(Control(99, "Message", "EditControl"))
    if change == "modal": tree.main.children.append(Control(99, "Payment", "WindowControl"))
    if change == "header": tree.header.Name = "Другой чат"
    if change == "missing_header": tree.header.IsOffscreen = True
    with pytest.raises(td.TelegramError): tree.ui.view(tree.peer, lambda: None)


def test_uia_uses_value_pattern_without_keyboard_and_checks_readback(tree):
    pattern = tree.composer.patterns["ValuePattern"]
    def set_value(text, **kw): pattern.Value = text
    pattern.SetValue = set_value
    before = tree.ui.view(tree.peer, lambda: None)
    tree.ui.set_draft(tree.peer, before, "Строка\nПривет {Enter}!", lambda: None)
    assert pattern.Value == "Строка\nПривет {Enter}!"


def test_uia_final_check_blocks_manual_edit(tree):
    snapshot = tree.ui.view(tree.peer, lambda: None)
    tree.composer.patterns["ValuePattern"].Value = "Другой текст"
    with pytest.raises(td.TelegramError): tree.ui.send(tree.peer, snapshot, lambda: None)


def test_uia_only_invokes_named_send_button(tree):
    calls = []
    tree.send.patterns["InvokePattern"].Invoke = lambda **kw: calls.append(1)
    snapshot = tree.ui.view(tree.peer, lambda: None)
    tree.ui.send(tree.peer, snapshot, lambda: None)
    assert calls == [1]


def test_uia_search_returns_visible_candidates_without_auto_select(tree, monkeypatch):
    pattern = tree.search.patterns["ValuePattern"]
    pattern.SetValue = lambda text, **kw: setattr(pattern, "Value", text)
    monkeypatch.setattr(td.time, "sleep", lambda _: None)
    peers, exact = tree.ui.search("Любой контакт", "any", lambda: None)
    assert len(peers) == 1 and not exact
    assert peers[0].entity.row == (3,)


def test_runtime_ids_do_not_reuse_peer_number_across_searches_or_accounts(tree):
    original = tree.peer.entity
    other_chat = replace(original, row=(99,), title="Другой")
    other_account = replace(original, window=replace(original.window, account_view=(77,)))
    assert tree.ui.peer_id(original) == tree.ui.peer_id(original)
    assert len({tree.ui.peer_id(ref) for ref in (original, other_chat, other_account)}) == 3
