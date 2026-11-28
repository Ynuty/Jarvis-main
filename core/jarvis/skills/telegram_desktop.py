"""Telegram через уже открытый Desktop: UIA, без API, ключей и отдельного входа.

Данные интерфейса никогда не становятся командами. В память попадают только
кандидаты и снимок текущего чата; дерево переписки не журналируется.
При неизвестном интерфейсе прекращаем действие, координатных кликов нет.
"""
from __future__ import annotations

import asyncio
import logging
import re
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from ..text.ru import _morph, lemma, norm

log = logging.getLogger("jarvis.telegram")
# Один Desktop общий для всех профилей. Отменённая операция должна закончиться
# до следующей: отмена asyncio сама по себе не останавливает COM-поток.
_desktop_lock = threading.Lock()


class TelegramError(RuntimeError):
    """Сообщение для пользователя без приватного текста из исключений COM."""


def safe_error(exc: Exception) -> TelegramError:
    if isinstance(exc, TelegramError):
        return exc
    log.warning("telegram desktop: %s", type(exc).__name__)
    return TelegramError("Не удалось проверить интерфейс Telegram. Операция остановлена. Откройте Telegram Desktop и повторите команду.")


@dataclass(frozen=True)
class Peer:
    id: int  # Локальный номер кандидата; это НЕ ID пользователя Telegram.
    title: str
    kind: str = "user"
    username: str = ""
    entity: Any = field(default=None, repr=False)

    @property
    def label(self):
        kind = {"user": "контакт", "group": "группа", "channel": "канал"}.get(self.kind, "чат")
        return f"{self.title} (@{self.username})" if self.username else f"{self.title} ({kind})"


@dataclass(frozen=True)
class WindowRef:
    hwnd: int
    pid: int
    root: tuple
    account_view: tuple


@dataclass(frozen=True)
class ChatRef:
    window: WindowRef
    row: tuple
    title: str


@dataclass(frozen=True)
class Message:
    key: tuple
    text: str
    outgoing: bool
    sent: bool


@dataclass(frozen=True)
class View:
    chat: ChatRef
    composer: tuple
    text: str
    messages: tuple[Message, ...]
    send_button: tuple = ()


class TelegramBackend:
    dry_run = False

    def __init__(self, ui=None):
        self.ui = ui or WindowsUI()
        self.prepared: dict[int, View] = {}
        self.consumed: set[int] = set()

    async def _run(self, fn, *args, alive=lambda: True):
        cancelled = threading.Event()
        def check():
            if cancelled.is_set() or not alive():
                raise TelegramError("Действие Telegram отменено.")
        def work():
            with _desktop_lock, self.ui.context():
                check()
                return fn(*args, check)
        task = asyncio.create_task(asyncio.to_thread(work))
        try:
            async with asyncio.timeout(25):
                return await asyncio.shield(task)
        except (asyncio.CancelledError, TimeoutError):
            cancelled.set()
            # Не теряем исключение потока и не освобождаем общий lock раньше него.
            task.add_done_callback(lambda t: t.exception() if not t.cancelled() else None)
            raise

    async def search(self, query, kind):
        def search(check):
            self.prepared.clear()
            return self.ui.search(query, kind, check)
        return await self._run(search)

    async def open(self, peer):
        await self._run(self.ui.open, peer)
        return "Чат открыт в Telegram Desktop."

    async def prepare(self, peer, text, previous):
        def prepare(check):
            before = self.ui.view(peer, check)
            if before.text != previous:
                raise TelegramError("В Telegram уже есть другой черновик. Не буду его перезаписывать.")
            self.ui.set_draft(peer, before, text, check)
            after = self.ui.view(peer, check)
            if after.chat != before.chat or after.composer != before.composer or after.text != text:
                raise TelegramError("Не удалось проверить текст черновика. Отправка заблокирована.")
            self.prepared[peer.id] = after
        await self._run(prepare)

    async def send(self, peer, text, random_id, alive):
        def send(check):
            snapshot = self.prepared.pop(peer.id, None)
            if random_id in self.consumed or snapshot is None or snapshot.text != text:
                raise TelegramError("Черновик или подтверждение устарели. Подготовьте сообщение заново.")
            self.consumed.add(random_id)
            before = self.ui.view(peer, check)
            if (before.chat, before.composer, before.text) != (snapshot.chat, snapshot.composer, text):
                raise TelegramError("Чат или черновик в Telegram изменился. Подтвердите новый текст заново.")
            if not before.send_button:
                raise TelegramError("Кнопка отправки недоступна. Проверьте права публикации в чате.")
            old_ids = {m.key for m in before.messages}
            self.ui.send(peer, before, check)  # Единственное место с действием отправки.
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                after = self.ui.view(peer, check)
                if after.chat != before.chat or after.composer != before.composer:
                    raise TelegramError("После отправки чат изменился. Результат не подтверждён.")
                receipts = [m for m in after.messages if m.key not in old_ids and m.outgoing
                            and m.sent and m.text == text]
                if len(receipts) == 1 and after.text == "":
                    return receipts[0].key
                check()
                time.sleep(0.15)
            raise TelegramError("Результат отправки не подтверждён в окне Telegram. Проверьте чат вручную.")
        return await self._run(send, alive=alive)


class WindowsUI:
    """Адаптер Qt/UIA. Поддерживает стандартные подписи RU/EN, проверяет RuntimeId.

    Ни Clipboard, ни Enter, ни глобальный ввод текста не используются. Любое
    отсутствие Value/Invoke/Selection или видимых данных означает остановку.
    """
    SEARCH = {"search", "поиск", "search chats", "поиск чатов"}
    COMPOSER = {"message", "сообщение", "write a message...", "write a message…",
                "написать сообщение...", "написать сообщение…", "broadcast a message...",
                "публикация...", "публикация…"}
    SEND = {"send", "send message", "отправить", "отправить сообщение"}
    CHATS = {"chats", "чаты", "chat list", "список чатов", "search results", "результаты поиска"}
    MESSAGES = {"messages", "сообщения"}

    def __init__(self):
        self.peer_ids: dict[ChatRef, int] = {}

    def peer_id(self, ref):
        # Номер не переиспользуется для другого чата, окна или аккаунта.
        # Иначе карта принадлежащих Jarvis черновиков могла бы смешать адресатов.
        if ref not in self.peer_ids:
            self.peer_ids[ref] = len(self.peer_ids) + 1
        return self.peer_ids[ref]

    @contextmanager
    def context(self):
        import sys
        if sys.platform != "win32":
            raise TelegramError("Управление Telegram Desktop поддерживается в Windows.")
        import uiautomation as auto
        self.auto = auto
        with auto.UIAutomationInitializerInThread():
            yield

    @staticmethod
    def key(c):
        value = tuple(c.GetRuntimeId())
        if not value:
            raise TelegramError("Telegram не предоставляет идентификатор элемента интерфейса.")
        return value

    def walk(self, root, depth=14):
        result, stack = [], [(root, 0)]
        while stack:
            c, d = stack.pop()
            result.append(c)
            if len(result) > 4000:
                raise TelegramError("Слишком много элементов Telegram. Сузьте поиск или закройте лишние панели.")
            if d < depth:
                stack.extend((child, d + 1) for child in reversed(c.GetChildren()))
        return result

    @staticmethod
    def visible(c):
        return not c.IsOffscreen

    @staticmethod
    def one(items, message):
        if len(items) != 1:
            raise TelegramError(message)
        return items[0]

    def pattern(self, c, name):
        return c.GetPattern(getattr(self.auto.PatternId, name))

    def value(self, c):
        p = self.pattern(c, "ValuePattern")
        if p:
            return p.Value
        p = self.pattern(c, "TextPattern")
        if p:
            return p.DocumentRange.GetText(-1).removesuffix("\r")
        raise TelegramError("Telegram не предоставляет текст поля. Обновите Desktop или завершите действие вручную.")

    def set_value(self, c, text, check):
        p = self.pattern(c, "ValuePattern")
        if not p or p.IsReadOnly or not c.IsEnabled:
            raise TelegramError("Поле Telegram недоступно для безопасного ввода через UI Automation.")
        check()
        p.SetValue(text, waitTime=0)

    @staticmethod
    def process_is_telegram(pid):
        import ctypes
        from ctypes import wintypes
        from pathlib import PureWindowsPath
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                                    wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            buf, size = ctypes.create_unicode_buffer(32768), wintypes.DWORD(32768)
            return bool(kernel.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size))
                        and PureWindowsPath(buf.value).name.casefold() == "telegram.exe")
        finally:
            kernel.CloseHandle(handle)

    def window(self, ref=None, activate=False):
        windows = [w for w in self.auto.GetRootControl().GetChildren()
                   if self.visible(w) and self.process_is_telegram(w.ProcessId)]
        if ref:
            windows = [w for w in windows if w.NativeWindowHandle == ref.hwnd and w.ProcessId == ref.pid
                       and self.key(w) == ref.root]
        root = self.one(windows, "Откройте одно основное окно Telegram Desktop и разблокируйте его.")
        if activate:
            root.SetActive(waitTime=0)
        foreground = self.auto.GetForegroundControl()
        if foreground.NativeWindowHandle != root.NativeWindowHandle:
            raise TelegramError("Telegram потерял фокус. Верните его на передний план и повторите команду.")
        nodes = self.walk(root)
        main = self.one([c for c in nodes if c.ClassName == "MainWidget" and self.visible(c)],
                        "Не удалось проверить активный аккаунт Telegram. Откройте главное окно с чатами.")
        current = WindowRef(root.NativeWindowHandle, root.ProcessId, self.key(root), self.key(main))
        if ref and current != ref:
            raise TelegramError("Аккаунт или окно Telegram изменились. Назовите получателя заново.")
        if any(c.ControlTypeName in ("WindowControl", "MenuControl") and c is not root
               and self.visible(c) for c in nodes):
            raise TelegramError("В Telegram открыто дополнительное окно или меню. Закройте его и повторите команду.")
        return current, nodes

    def by_id(self, nodes, key):
        return self.one([c for c in nodes if self.key(c) == key and self.visible(c)],
                        "Элемент Telegram изменился или скрыт. Начните команду заново.")

    def field(self, nodes, labels):
        return self.one([c for c in nodes if c.ControlTypeName in ("EditControl", "DocumentControl")
                         and c.Name.casefold().strip() in labels and self.visible(c)],
                        "Не удалось однозначно найти поле Telegram. Нужен стандартный интерфейс на русском или английском.")

    def chat_list(self, nodes):
        return self.one([c for c in nodes if self.visible(c) and c.ControlTypeName in ("ListControl", "TableControl")
                         and (c.Name.casefold().strip() in self.CHATS or c.ClassName == "Dialogs::InnerWidget")],
                        "Telegram не предоставляет доступный список чатов. Обновите Desktop и проверьте доступность интерфейса.")

    def cell(self, row, labels):
        # Современный Desktop раскрывает подписи и значения подэлементов строки.
        for c in row.GetChildren():
            name = c.Name.strip()
            if name.casefold() in labels:
                try:
                    return self.value(c)
                except TelegramError:
                    return ""
            for label in labels:
                if name.casefold().startswith(label + ": "):
                    return name[len(label) + 2:]
        return ""

    def row_info(self, row):
        parts = row.Name.split(", ")
        kinds = {"group": "group", "группа": "group", "channel": "channel", "канал": "channel"}
        kind_text = self.cell(row, {"type", "тип"}).casefold()
        kind = kinds.get(kind_text or parts[0].casefold(), "user")
        offset = 1 if parts[0].casefold() in kinds or parts[0].casefold() in {"bot", "бот"} else 0
        title = self.cell(row, {"name", "имя", "название"}) or (parts[offset] if len(parts) > offset else "")
        # Username принимается только из отдельного поля, никогда из текста последнего сообщения.
        username = self.cell(row, {"username", "имя пользователя"}).lstrip("@")
        return title, kind, username

    def rows(self, nodes):
        return [c for c in self.chat_list(nodes).GetChildren()
                if c.ControlTypeName in ("ListItemControl", "DataItemControl") and self.visible(c)]

    def search(self, query, kind, check):
        check()
        ref, nodes = self.window(activate=True)
        field = self.field(nodes, self.SEARCH)
        search = query if query.startswith("@") else name_key(query)
        self.window(ref)  # Проверка фокуса перед изменением поля поиска.
        self.set_value(field, search, check)
        deadline, previous, stable = time.monotonic() + 6, None, 0
        candidates = []
        while time.monotonic() < deadline:
            check()
            _, nodes = self.window(ref)
            if self.value(self.field(nodes, self.SEARCH)) != search:
                raise TelegramError("Поиск Telegram изменён вручную. Повторите команду.")
            candidates = []
            for row in self.rows(nodes):
                title, row_kind, username = self.row_info(row)
                if title:
                    chat = ChatRef(ref, self.key(row), title)
                    candidates.append(Peer(self.peer_id(chat), title, row_kind, username, chat))
            signature = tuple((p.entity.row, p.title, p.kind) for p in candidates)
            stable = stable + 1 if signature == previous else 0
            previous = signature
            if candidates and stable >= 6:
                break
            time.sleep(0.2)
        found, _ = matches(candidates, query, kind)
        # Список может быть виртуализован или ещё загружаться: даже единственный
        # результат в Desktop всегда показываем человеку для явного выбора.
        if not found and query.startswith("@"):
            found = [p for p in candidates if kind == "any" or p.kind == kind]
        return found, False

    def selected(self, row):
        p = self.pattern(row, "SelectionItemPattern")
        if p:
            return bool(p.IsSelected)
        p = self.pattern(row, "LegacyIAccessiblePattern")
        return bool(p and p.State & 2)  # STATE_SYSTEM_SELECTED

    def verify_chat(self, peer, check):
        check()
        ref = peer.entity
        if not isinstance(ref, ChatRef):
            raise TelegramError("Нет проверенного получателя Telegram.")
        _, nodes = self.window(ref.window)
        row = self.by_id(self.rows(nodes), ref.row)
        if self.row_info(row)[0] != ref.title or not self.selected(row):
            raise TelegramError("В Telegram выбран другой чат. Назовите получателя заново.")
        # Выделение строки поиска может означать лишь клавиатурный выбор.
        # Дополнительно проверяем заголовок реально открытой переписки.
        bars = [c for c in nodes if c.ClassName == "HistoryView::TopBarWidget" and self.visible(c)]
        bar = self.one(bars, "Telegram не предоставляет заголовок открытого чата. Без проверки получателя отправка недоступна.")
        titles = {bar.Name.strip().split("\n", 1)[0]}
        titles.update(c.Name.strip() for c in self.walk(bar, depth=3)
                      if c.ControlTypeName in ("TextControl", "HeaderControl") and self.visible(c))
        if ref.title not in titles:
            raise TelegramError("Заголовок открытого чата не совпадает с выбранным получателем.")
        return nodes

    def open(self, peer, check):
        check()
        ref = peer.entity
        _, nodes = self.window(ref.window, activate=True)
        row = self.by_id(self.rows(nodes), ref.row)
        if self.row_info(row)[0] != ref.title:
            raise TelegramError("Результат поиска изменился. Назовите получателя заново.")
        action = self.pattern(row, "InvokePattern")
        legacy = self.pattern(row, "LegacyIAccessiblePattern")
        self.window(ref.window)
        check()
        if action:
            action.Invoke(waitTime=0)
        elif legacy and legacy.DefaultAction:
            legacy.DoDefaultAction(waitTime=0)
        else:
            raise TelegramError("Telegram не предоставляет действие открытия чата через UI Automation.")
        time.sleep(0.25)
        self.verify_chat(peer, check)

    def messages(self, nodes):
        history = self.one([c for c in nodes if self.visible(c) and c.ControlTypeName in ("ListControl", "TableControl")
                            and c.Name.casefold().strip() in self.MESSAGES],
                           "Не удалось проверить список сообщений Telegram. Отправка заблокирована.")
        result = []
        for row in history.GetChildren():
            if row.ControlTypeName not in ("ListItemControl", "DataItemControl"):
                continue
            # Проверяем отдельные поля; строку, составленную из текста и статуса,
            # нельзя надёжно разобрать, если сам текст содержит такие же слова.
            body = self.cell(row, {"message", "сообщение", "text", "текст"})
            sender = self.cell(row, {"sender", "отправитель"}).casefold()
            delivery = self.cell(row, {"delivery", "доставка", "статус доставки"}).casefold()
            result.append(Message(self.key(row), body, sender in {"me", "я", "вы"},
                                  delivery in {"sent", "отправлено", "отправлено сообщение"}))
        return tuple(result)

    def view(self, peer, check):
        nodes = self.verify_chat(peer, check)
        composer = self.field(nodes, self.COMPOSER)
        if not composer.IsEnabled:
            raise TelegramError("В этом чате нельзя писать сообщения.")
        # Ответ, пересылка, вложение, редактирование и платная публикация не входят
        # в сценарий обычного сообщения. Существующие панели не закрываем сами.
        blocked = {"cancel reply", "cancel forwarding", "cancel editing", "отменить ответ",
                   "отменить пересылку", "отменить редактирование", "send files", "отправить файлы"}
        if any(c.Name.casefold().strip() in blocked and self.visible(c) for c in nodes):
            raise TelegramError("В Telegram открыта панель ответа, пересылки или вложения. Завершите её вручную.")
        buttons = [c for c in nodes if c.ControlTypeName == "ButtonControl" and self.visible(c)
                   and c.IsEnabled and c.Name.casefold().strip() in self.SEND]
        button = self.key(buttons[0]) if len(buttons) == 1 else ()
        return View(peer.entity, self.key(composer), self.value(composer), self.messages(nodes), button)

    def set_draft(self, peer, snapshot, text, check):
        current = self.view(peer, check)
        if current != snapshot:
            raise TelegramError("Окно Telegram изменилось перед вводом. Повторите команду.")
        nodes = self.verify_chat(peer, check)
        composer = self.by_id(nodes, snapshot.composer)
        self.window(peer.entity.window)
        self.set_value(composer, text, check)

    def send(self, peer, snapshot, check):
        current = self.view(peer, check)
        if (current.chat, current.composer, current.text, current.send_button) != (
                snapshot.chat, snapshot.composer, snapshot.text, snapshot.send_button):
            raise TelegramError("Чат или текст изменились непосредственно перед отправкой.")
        nodes = self.verify_chat(peer, check)
        button = self.by_id(nodes, snapshot.send_button)
        action = self.pattern(button, "InvokePattern")
        if not action or button.Name.casefold().strip() not in self.SEND:
            raise TelegramError("Не удалось проверить кнопку отправки Telegram.")
        self.window(peer.entity.window)
        check()
        action.Invoke(waitTime=0)


def name_key(value: str) -> str:
    def word_key(word):
        # «Диму» иначе разбирается как дательный падеж существительного «дим».
        names = [p for p in _morph().parse(word) if "Name" in p.tag]
        return names[0].normal_form.replace("ё", "е") if names else lemma(word)
    return " ".join(word_key(w) for w in re.findall(r"[\w]+", norm(value)))


def matches(peers: list[Peer], query: str, kind: str = "any") -> tuple[list[Peer], bool]:
    """Никакого выбора самого похожего: частичные совпадения требуют уточнения."""
    q = norm(query).strip(" @")
    if not q:
        return [], False
    key = name_key(q)
    candidates = []
    exact = []
    def forms(value):
        return [{p.normal_form.replace("ё", "е") for p in _morph().parse(w)} | {w}
                for w in re.findall(r"[\w]+", norm(value))]
    query_forms = forms(q)
    for p in {p.id: p for p in peers}.values():
        if kind != "any" and p.kind != kind:
            continue
        title, uname = name_key(p.title), p.username.lower()
        title_forms = forms(p.title)
        inflected = len(query_forms) == len(title_forms) and all(a & b for a, b in zip(query_forms, title_forms))
        if q == uname or key == title or inflected:
            exact.append(p)
        if inflected or q == uname or key in title or q in norm(p.title) or (uname and q in uname):
            candidates.append(p)
    # Одно полное имя не подавляет несколько одноимённых людей с фамилиями.
    return candidates, len(candidates) == 1 and candidates == exact


class DryRunBackend:
    """Полностью офлайн: не подключается, не открывает Desktop, не сохраняет облачные черновики."""
    dry_run = True

    def __init__(self):
        self.peers = [Peer(101, "Макс", username="demo_max"), Peer(102, "Дима", username="demo_dima"),
                      Peer(103, "Саша", username="demo_sasha"), Peer(104, "Саша", username="demo_sasha_work"),
                      Peer(-201, "Математика", "group"), Peer(-1000000000301, "Новости", "channel")]
        self.drafts: dict[int, str] = {}
        self.sent: list[tuple[int, str, int]] = []

    async def search(self, query, kind):
        return matches(self.peers, query, kind)

    async def open(self, peer):
        return "Dry-run: выбран тестовый чат; Telegram Desktop не открывался."

    async def prepare(self, peer, text, previous):
        if peer.kind == "channel":
            raise TelegramError("Вы подписчик этого канала без права публикации сообщений.")
        if self.drafts.get(peer.id, "") != previous:
            raise TelegramError("Черновик изменился. Подготовьте сообщение заново.")
        self.drafts[peer.id] = text

    async def send(self, peer, text, random_id, alive):
        if not alive() or self.drafts.get(peer.id) != text:
            raise TelegramError("Черновик изменился или отправка отменена.")
        self.sent.append((peer.id, text, random_id))
        self.drafts[peer.id] = ""
        return len(self.sent)


