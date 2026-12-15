"""What the assistant can do with the screen, as plain methods (Screen) and as the in-process MCP server
`screen` built from them: put tiles up and take them down, open, move and close windows, keep several desks."""
from __future__ import annotations

from typing import Any

from watson.board import SHOW_SCHEMA, BoardError
from watson.desks import SIDES
from watson.terminals import TerminalError
from watson.ui import FIXED_PANELS, UiHub

_NAMES = {"home": "главная", "talk": "разговор", "log": "журнал", "notes": "заметки"}
_READ_CHARS = 12000  # of a note read back to the assistant: more is told how much was left out
_SPLIT = {"row": "в ряд", "col": "в столбец"}


class Screen:
    """Every method returns (what to tell the assistant, ok)."""

    def __init__(self, hub: UiHub, browser: Any = None, notifier: Any = None) -> None:
        self._hub = hub
        self._browser = browser  # watson.browser.Browser, or None when the assistant has no browser of its own
        self._notifier = notifier  # watson.push.Notifier, or None when there are no phones to reach

    async def notify(self, text: str, title: str = "") -> tuple[str, bool]:
        """A notification on the user's phones, sent on purpose: whether he is at home or not."""
        text = " ".join(str(text or "").split())
        if not text:
            return "Нужен текст уведомления.", False
        if self._notifier is None:
            return "Уведомлений нет: экран выключен в настройках (ui в config.toml).", False
        delivered, devices = await self._notifier.send(" ".join(str(title or "").split())[:80] or "Ватсон", text)
        if not devices:
            return ("Ни один телефон не подписан на уведомления. Пусть включит их в меню ⋯ на телефоне; "
                    "на iPhone — только в приложении, добавленном на экран «Домой», и по https-адресу."), False
        if not delivered:
            return "Уведомление не ушло: сервис уведомлений не принял его. Подробности в журнале.", False
        return f"Отправил на {delivered} из {devices} устройств." if delivered < devices else "Отправил.", True

    def browser(self, url: str = "") -> tuple[str, bool]:
        if self._browser is None:
            return "Своего браузера у тебя нет: он выключен в настройках (browser в config.toml).", False
        return self._browser.open(url)

    def panel(self, said: str) -> str | None:
        """A panel id from what the assistant called it: an exact id, a tile id, a session name, a Russian name."""
        text = " ".join(str(said).split())
        low = text.lower()
        if low in FIXED_PANELS:
            return low
        for panel, name in _NAMES.items():
            if low == name:
                return panel
        snap = self._hub.snapshot()
        tiles = [t["id"] for t in snap["board"]]
        sessions = [s["name"] for s in snap["sessions"]]
        kind, _, name = text.partition(":")
        if kind == "shown" and name in tiles:
            return text
        if kind == "term":
            return text if self._hub.terminals and self._hub.terminals.exists(name) else None
        if kind == "session":
            low = name.lower()
        if low in tiles and kind != "session":
            return f"shown:{low}"
        exact = [s for s in sessions if s.lower() == low]
        close = exact or [s for s in sessions if low and low in s.lower()]
        titled = [s["name"] for s in snap["sessions"] if low and low in (s.get("title") or "").lower()]
        found = close or titled
        return f"session:{found[0]}" if len(found) == 1 else None

    def _describe(self, node: dict | None) -> str:
        if not node:
            return "пусто"
        if "tabs" in node:
            return "[" + ", ".join(p + ("*" if p == node["active"] and len(node["tabs"]) > 1 else "") for p in node["tabs"]) + "]"
        return f"{_SPLIT[node['split']]}(" + " | ".join(self._describe(c) for c in node["children"]) + ")"

    def now(self) -> str:
        snap = self._hub.snapshot()
        desk = snap["desk"]
        desks = ", ".join(("«%s»" % d["title"]) + (" (сейчас)" if d["name"] == desk["active"] else "") for d in desk["list"])
        tiles = ", ".join(f"shown:{t['id']} («{t['title']}»)" for t in snap["board"]) or "нет"
        sessions = ", ".join(f"session:{s['name']}" + (f" («{s['title']}»)" if s.get("title") else "")
                             + (f" [её терминал: term:{s['term']}]" if s.get("term") else "") for s in snap["sessions"]) or "нет"
        return (f"Столы: {desks}. На столе: {self._describe(desk['stage'])}. Звёздочка — вкладка на виду.\n"
                f"Показанное тобой: {tiles}.\nСессии, которым можно открыть окно: {sessions}.\n"
                + self._terminals() + "Постоянные панели: home (главная), talk (разговор), log (журнал), notes (заметки).")

    def _terminals(self) -> str:
        terms = self._hub.terminals
        if terms is None:
            return ""
        open_ = ", ".join(f"term:{t['id']} («{t['title']}»)" for t in terms.listing()) or "нет"
        return f"Терминалы: {open_}. Серверы, к которым можно открыть ssh: {', '.join(terms.hosts()) or 'нет'}.\n"

    def terminal(self, cwd: str = "", host: str = "", title: str = "", near: str = "", side: str = "tab",
                 claude: bool = False, text: str = "") -> tuple[str, bool]:
        """Opens a terminal for the user to work in, or a new Claude Code session in one. The assistant does
        not type into it."""
        terms = self._hub.terminals
        if terms is None:
            return "Терминалов на этом экране нет: не установлен tmux.", False
        if host and host not in terms.hosts():
            return ("К новому серверу пользователь подключается сам, кнопкой SSH на экране. "
                    f"Тебе доступны: {', '.join(terms.hosts()) or 'пока никакие'}."), False
        beside = self.panel(near) if near else None
        if near and (beside is None or not self._hub.desks.is_open(beside)):
            return f"Панель «{near}» не открыта на этом столе, рядом с ней не поставить. " + self.now(), False
        if side != "tab" and side not in SIDES:
            return "side — одно из: tab, right, left, below, above.", False
        if claude and host:
            return "Сессия Claude открывается на этой машине: без host.", False
        try:
            id = self._hub.open_session(cwd, text) if claude else terms.create(cwd, host, title)
        except TerminalError as e:
            return str(e), False
        self._hub.desks.open(f"term:{id}", beside, side)
        if claude:
            return (f"Открыл новую сессию Claude в терминале term:{id}. В списке сессий она появится через несколько "
                    "секунд; если папка для Claude новая, он сначала спросит пользователя, доверять ли ей."), True
        return f"Открыл терминал term:{id}. Печатает в нём пользователь, ты его содержимого не видишь.", True


    def show(self, **given: Any) -> tuple[str, bool]:
        try:
            tile = self._hub.board.show(**{k: given[k] for k in SHOW_SCHEMA["properties"] if given.get(k) not in (None, "")})
        except (BoardError, TypeError, ValueError) as e:
            return f"Не показал: {e}", False
        if tile["id"].startswith("home-"):
            return "Показал на главной, в её блоке.", True
        desk = self._hub.desks.snapshot()
        where = [d["title"] for d in desk["list"] if d["name"] in self._hub.desks.where(f"shown:{tile['id']}")]
        front = next(d["title"] for d in desk["list"] if d["name"] == desk["active"])
        if where and front not in where:
            return (f"Показал на столе «{where[0]}», сейчас перед пользователем стол «{front}». Переключить — "
                    "инструмент desk.", True)
        return "Показал: открыто вкладкой на текущем столе. Передвинуть — инструмент open с near и side.", True

    def hide(self, id: str) -> tuple[str, bool]:
        if id == "all":
            self._hub.board.clear()
            return "Убрал всё показанное.", True
        id = id.removeprefix("shown:")
        if not self._hub.board.hide(id):
            return "Такой плитки нет. " + self.now(), False
        return "Убрал.", True

    def open(self, panel: str, near: str = "", side: str = "tab") -> tuple[str, bool]:
        target = self.panel(panel)
        if target is None:
            return f"Не знаю панели «{panel}». " + self.now(), False
        beside = self.panel(near) if near else None
        if near and beside is None:
            return f"Не знаю панели «{near}», рядом с которой ставить. " + self.now(), False
        if side != "tab" and side not in SIDES:
            return "side — одно из: tab, right, left, below, above.", False
        if beside and not self._hub.desks.is_open(beside):
            return f"Панель {beside} не открыта на этом столе, рядом с ней не поставить. " + self.now(), False
        self._hub.desks.open(target, beside, side)
        return "Готово. " + self._describe(self._hub.snapshot()["desk"]["stage"]), True

    def close(self, panel: str) -> tuple[str, bool]:
        target = self.panel(panel)
        if target is None:
            return f"Не знаю панели «{panel}». " + self.now(), False
        if target.startswith("shown:"):  # off this desk only; from the last desk it is on, off the board too
            return ("Закрыл на этом столе.", True) if self._hub.close_panel(target) else ("Она и так не открыта на этом столе.", False)
        if not self._hub.desks.close(target):
            return "Она и так не открыта на этом столе.", False
        return "Закрыл. Сама сессия или панель никуда не делась, её можно открыть снова.", True

    def _session(self, said: str) -> str | None:
        target = self.panel(said)
        if target and target.startswith("term:"):  # a session may be named by the terminal it runs in
            inside = [s["name"] for s in self._hub.snapshot()["sessions"] if s.get("term") == target[5:]]
            return inside[0] if inside else None
        return target[8:] if target and target.startswith("session:") else None

    def note(self, session: str, text: str) -> tuple[str, bool]:
        """A note in the session's dossier: the user sees it beside the session, now and in later ones of the project."""
        name = self._session(session)
        if name is None:
            return f"Не знаю сессии «{session}». " + self.now(), False
        if not self._hub.note(name, text, by="assistant"):
            return "Заметка пустая, записывать нечего.", False
        return f"Записал в досье сессии {name}.", True

    async def dossier(self, session: str) -> tuple[str, bool]:
        """What the screen shows beside the session, as text: a cheap answer to «что там в сессии»."""
        name = self._session(session)
        got = await self._hub.dossier(name) if name else None
        if got is None:
            return f"Не знаю сессии «{session}». " + self.now(), False
        run = got["running"]
        ports = [f"порт {p['port']} ({p['proc']})" for p in run["ports"]]
        ports += [f"контейнер {c['name']}" + (" на портах " + ", ".join(str(p["port"]) for p in c["ports"]) if c["ports"] else "") for c in run["containers"]]
        git = got.get("git")
        lines = [f"Сессия {got['name']}, {got['cwd']}, состояние: {got['status']}.",
                 f"Ждёт: {got['waiting']}" if got["waiting"] else "",
                 f"Последняя задача: {got['task']}" if got["task"] else "",
                 "Последние шаги: " + "; ".join(s["text"] for s in got["steps"]) if got["steps"] else "",
                 f"Сводка прошлого:\n{got['summary']['text']}" if got["summary"]["text"] else "Сводки прошлого ещё нет.",
                 "Запущено из её папки: " + ", ".join(ports) if ports else "Из её папки ничего не запущено.",
                 f"Адреса машины: сеть {run['lan'] or 'нет'}, tailscale {run['tailscale'] or 'нет'}." if ports else "",
                 f"Git: ветка {git['branch']}, изменённых файлов {git['dirty']}." if git else "",
                 "Заметки: " + " | ".join(n["text"] for n in got["notes"]) if got["notes"] else ""]
        return "\n".join(line for line in lines if line), True

    # ---- the user's notes (the «Заметки» panel) ----

    def _which(self, said: str) -> tuple[dict | None, str]:
        note, candidates = self._hub.notebook.find(said)
        if note is not None:
            return note, ""
        if not candidates:
            return None, f"Заметки «{said}» нет. " + self._notes_list()
        names = "; ".join(f"«{c['title']}» (id {c['id']})" for c in candidates)
        return None, f"Под «{said}» подходит несколько заметок: {names}. Уточни у пользователя или назови id."

    def _notes_list(self, query: str = "") -> str:
        got = self._hub.notebook.search(query, limit=15)
        if not got["items"]:
            return "Заметок пока нет." if not query else f"По «{query}» заметок не нашлось."
        rows = [f"«{r['title']}» (id {r['id']}" + (", закреплена" if r["pinned"] else "") + ")"
                + (f": {r['snippet'][:80]}" if r["snippet"] else "") for r in got["items"]]
        more = f" И ещё {got['total'] - len(rows)}." if got["total"] > len(rows) else ""
        return "Заметки: " + "; ".join(rows) + "." + more

    def notes_find(self, query: str = "") -> tuple[str, bool]:
        return self._notes_list(" ".join(str(query or "").split())), True

    def notes_read(self, note: str) -> tuple[str, bool]:
        found, why = self._which(note)
        if found is None:
            return why, False
        text = found["text"].strip() or "(пусто)"
        cut = f"\n…дальше ещё {len(text) - _READ_CHARS} знаков." if len(text) > _READ_CHARS else ""
        return f"Заметка «{self._hub.notebook.title_of(found)}» (id {found['id']}):\n{text[:_READ_CHARS]}{cut}", True

    def notes_create(self, title: str, text: str = "", show: bool = False) -> tuple[str, bool]:
        title = " ".join(str(title or "").split())
        if not title:
            return "Нужно название заметки.", False
        same, _ = self._hub.notebook.find(title)
        if same is not None and self._hub.notebook.title_of(same).lower() == title.lower():
            return f"Заметка «{title}» уже есть (id {same['id']}): допиши в неё (notes_append) или выбери другое название.", False
        note = self._hub.notebook.create(title, text=str(text or ""))
        if show:
            self._bring_up(note["id"])
        return f"Создал заметку «{title}» (id {note['id']})." + (" Открыл её на экране." if show else ""), True

    def notes_append(self, note: str, text: str, show: bool = False) -> tuple[str, bool]:
        found, why = self._which(note)
        if found is None:
            return why, False
        from watson.notebook import NotebookError

        try:
            self._hub.notebook.append(found["id"], str(text or ""))
        except NotebookError as e:
            return str(e), False
        if show:
            self._bring_up(found["id"])
        return f"Дописал в заметку «{self._hub.notebook.title_of(found)}»." + (" Она открыта на экране." if show else ""), True

    def notes_open(self, note: str = "") -> tuple[str, bool]:
        if not str(note or "").strip():
            self._hub.desks.open("notes")
            return "Открыл заметки.", True
        found, why = self._which(note)
        if found is None:
            return why, False
        self._bring_up(found["id"])
        return f"Открыл заметку «{self._hub.notebook.title_of(found)}».", True

    def _bring_up(self, id: str) -> None:
        self._hub.desks.open("notes")
        self._hub.notebook.bring_up(id)

    def desk(self, action: str, title: str = "", new_title: str = "") -> tuple[str, bool]:
        desks = self._hub.desks
        if action == "new":
            if not title.strip():
                return "Нужно название стола.", False
            if desks.find(title):
                return "Стол с таким названием уже есть: переключись на него.", False
            desks.create(title)
            return f"Создал стол «{title.strip()}» и переключился на него.", True
        name = desks.find(title)
        if name is None:
            return f"Не знаю стола «{title}». " + self.now(), False
        if action == "switch":
            desks.switch(name)
            return "Переключил. " + self._describe(self._hub.snapshot()["desk"]["stage"]), True
        if action == "rename":
            return ("Переименовал.", True) if desks.rename(name, new_title) else ("Нужно новое название.", False)
        if action == "remove":
            return ("Убрал стол.", True) if desks.remove(name) else ("Последний стол убрать нельзя.", False)
        return "action — одно из: switch, new, rename, remove.", False


def screen_server(screen: Screen) -> Any:
    from claude_agent_sdk import create_sdk_mcp_server, tool

    def said(result: tuple[str, bool]) -> dict:
        return {"content": [{"type": "text", "text": result[0]}], "is_error": not result[1]}

    panel = {"type": "string", "description": "Панель: home, talk, log, shown:<id плитки>, session:<имя сессии>, term:<id терминала>; можно просто id плитки или имя сессии."}

    @tool("show", "Показать на экране пользователя плитку: текст, код, таблицу, график, картинку, HTML-страницу или файл (его открывают или скачивают, на телефоне тоже).", SHOW_SCHEMA)
    async def show(args: dict) -> dict:
        return said(screen.show(**args))

    @tool("hide", "Убрать показанную плитку по id; id «all» убирает все показанные.", {"id": str})
    async def hide(args: dict) -> dict:
        return said(screen.hide(str(args.get("id", ""))))

    @tool("open", "Открыть панель на текущем столе, вывести её вперёд или передвинуть: вкладкой к другой панели или сбоку от неё.", {
        "type": "object", "required": ["panel"], "properties": {
            "panel": panel,
            "near": {"type": "string", "description": "Рядом с какой панелью поставить. Без него панель встаёт к похожим."},
            "side": {"type": "string", "enum": ["tab", *SIDES], "description": "tab — вкладкой в ту же группу; right, left, below, above — отдельным окном с этой стороны."}}})
    async def open_(args: dict) -> dict:
        return said(screen.open(str(args.get("panel", "")), str(args.get("near") or ""), str(args.get("side") or "tab")))

    @tool("close", "Закрыть панель на текущем столе. Показанная плитка при этом убирается совсем.", {"type": "object", "required": ["panel"], "properties": {"panel": panel}})
    async def close(args: dict) -> dict:
        return said(screen.close(str(args.get("panel", ""))))

    @tool("desk", "Столы — отдельные раскладки под разные дела: переключить, создать, переименовать, убрать.", {
        "type": "object", "required": ["action", "title"], "properties": {
            "action": {"type": "string", "enum": ["switch", "new", "rename", "remove"]},
            "title": {"type": "string", "description": "Название стола (для new — нового)."},
            "new_title": {"type": "string", "description": "Только для rename."}}})
    async def desk(args: dict) -> dict:
        return said(screen.desk(str(args.get("action", "")), str(args.get("title") or ""), str(args.get("new_title") or "")))

    @tool("terminal", "Открыть пользователю терминал на экране: в папке на этой машине или ssh к известному серверу. Печатает в нём он сам.", {
        "type": "object", "properties": {
            "cwd": {"type": "string", "description": "Папка, полный путь. Без неё — домашняя."},
            "host": {"type": "string", "description": "Сервер для ssh, из списка известных (см. list). Без него — терминал на этой машине."},
            "title": {"type": "string", "description": "Короткое название вкладки."},
            "claude": {"type": "boolean", "description": "true — запустить в этом терминале новую сессию Claude Code в папке cwd."},
            "text": {"type": "string", "description": "Первое сообщение новой сессии, если пользователь его дал. Только с claude."},
            "near": {"type": "string", "description": "Рядом с какой панелью поставить."},
            "side": {"type": "string", "enum": ["tab", *SIDES]}}})
    async def terminal(args: dict) -> dict:
        return said(screen.terminal(*(str(args.get(k) or "") for k in ("cwd", "host", "title", "near")), str(args.get("side") or "tab"),
                                    claude=args.get("claude") is True, text=str(args.get("text") or "")))

    @tool("list", "Что сейчас на экране: столы, раскладка текущего стола, показанные плитки, сессии.", {})
    async def listing(args: dict) -> dict:
        return said((screen.now(), True))

    @tool("notify", "Уведомление на телефон пользователя, даже при погашенном экране: короткий текст и, если нужно, заголовок.", {
        "type": "object", "required": ["text"], "properties": {
            "text": {"type": "string", "description": "Что сказать, одной-двумя фразами."},
            "title": {"type": "string", "description": "Заголовок, пара слов. По умолчанию «Ватсон»."}}})
    async def notify(args: dict) -> dict:
        return said(await screen.notify(str(args.get("text") or ""), str(args.get("title") or "")))

    session = {"type": "string", "description": "Имя сессии, как в list."}

    @tool("note", "Записать заметку в досье сессии: пользователь видит её рядом с сессией, сейчас и в следующих сессиях этого проекта.", {
        "type": "object", "required": ["session", "text"], "properties": {
            "session": session, "text": {"type": "string", "description": "Сама заметка, одна-две фразы, как сказал пользователь."}}})
    async def note(args: dict) -> dict:
        return said(screen.note(str(args.get("session") or ""), str(args.get("text") or "")))

    @tool("dossier", "Досье сессии текстом: чего ждёт, последняя задача и шаги, сводка прошлого, что запущено из её папки (порты, контейнеры, адреса), git, заметки.", {
        "type": "object", "required": ["session"], "properties": {"session": session}})
    async def dossier(args: dict) -> dict:
        return said(await screen.dossier(str(args.get("session") or "")))

    @tool("browser", "Открыть на экране пользователя твой браузер (отдельный профиль с его входами на сайты) или вывести его окно вперёд. "
          "Вызывай перед первым инструментом mcp__browser__ и когда пользователю нужно войти на сайт самому.", {
        "type": "object", "properties": {"url": {"type": "string", "description": "Страница, которую открыть: полный адрес. Без него — просто окно."}}})
    async def browser(args: dict) -> dict:
        import asyncio

        return said(await asyncio.to_thread(screen.browser, str(args.get("url") or "")))

    which = {"type": "string", "description": "Какая заметка: её название (целиком или часть) или id из notes_find."}
    shown = {"type": "boolean", "description": "true — сразу открыть заметку на экране. Только если пользователь просил показать."}

    @tool("notes_find", "Заметки пользователя (панель «Заметки» на экране, не досье сессий): список с id, или поиск по словам в названии и тексте.", {
        "type": "object", "properties": {"query": {"type": "string", "description": "Слова для поиска. Без них — все, закреплённые и свежие первыми."}}})
    async def notes_find(args: dict) -> dict:
        return said(screen.notes_find(str(args.get("query") or "")))

    @tool("notes_read", "Прочитать заметку пользователя целиком, текстом: заголовки «# », списки «- », задачи «[ ] »/«[x] ».", {
        "type": "object", "required": ["note"], "properties": {"note": which}})
    async def notes_read(args: dict) -> dict:
        return said(screen.notes_read(str(args.get("note") or "")))

    lines = ("Текст строками: «# » заголовок, «- » пункт списка, «[ ] » задача (чек-лист), «1. » нумерованный, «> » цитата, "
             "остальное — абзацы. Пиши словами пользователя, без своих комментариев.")

    @tool("notes_create", "Создать новую заметку пользователя в панели «Заметки». " + lines, {
        "type": "object", "required": ["title"], "properties": {
            "title": {"type": "string", "description": "Название заметки, коротко."},
            "text": {"type": "string", "description": "Текст заметки. Можно пустой."}, "show": shown}})
    async def notes_create(args: dict) -> dict:
        return said(screen.notes_create(str(args.get("title") or ""), str(args.get("text") or ""), args.get("show") is True))

    @tool("notes_append", "Дописать в конец существующей заметки пользователя. Если такой заметки нет — спроси, создать ли (notes_create). " + lines, {
        "type": "object", "required": ["note", "text"], "properties": {
            "note": which, "text": {"type": "string", "description": "Что дописать."}, "show": shown}})
    async def notes_append(args: dict) -> dict:
        return said(screen.notes_append(str(args.get("note") or ""), str(args.get("text") or ""), args.get("show") is True))

    @tool("notes_open", "Открыть на экране панель «Заметки», а с note — сразу эту заметку.", {
        "type": "object", "properties": {"note": which}})
    async def notes_open(args: dict) -> dict:
        return said(screen.notes_open(str(args.get("note") or "")))

    return create_sdk_mcp_server("screen", tools=[show, hide, open_, close, desk, terminal, listing, note, dossier, browser, notify,
                                                  notes_find, notes_read, notes_create, notes_append, notes_open])
