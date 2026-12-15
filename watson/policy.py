"""Decide whether a tool call from the brain runs silently or needs a spoken confirmation.

Three outcomes:
- ALLOW: reading, searching, local edits, tests, local commits, and read-only work anywhere, production
  included (ssh with reading commands, SELECTs, logs).
- CONFIRM, strict: the user's forbidden list (push, migrations, docker up/down, deleting, writing to
  production or external services). Only the word "подтверждаю" lets it through.
- CONFIRM, lenient: something this file does not recognise. A plain "да" is enough.

Nobody is at the keyboard, so anything unrecognised is a question, never a silent pass.
"""
from __future__ import annotations

import json
import re
import shlex
import urllib.request
from urllib.parse import urlsplit
from dataclasses import dataclass, replace
from enum import Enum


class Verdict(Enum):
    ALLOW = "allow"
    CONFIRM = "confirm"


@dataclass(frozen=True)
class Decision:
    verdict: Verdict
    spoken: str = ""     # what to say out loud when verdict is CONFIRM
    strict: bool = True  # True: only "подтверждаю" confirms; False: a plain "да" does
    reason: str = ""     # for the log: what exactly made the policy ask


ALLOW = Decision(Verdict.ALLOW)

_ALLOWED_TOOLS = frozenset(
    {
        "Read", "Grep", "Glob", "Edit", "Write", "NotebookEdit", "LSP",
        "ListAgents", "ToolSearch", "Skill", "Task", "Agent", "TodoWrite", "TaskStop", "Monitor",
        "WebSearch", "WebFetch", "McpTaskCheck", "ListMcpResourcesTool", "ReadMcpResourceTool",
        "EnterPlanMode", "ExitPlanMode", "PushNotification",
    }
)
_MCP_READ_MARKERS = ("get_", "list_", "read_", "search_", "find_")
_MCP_SQL_MARKERS = ("query", "sql", "execute")

# `git`, then any global options (`-C dir`, `-c k=v`, `--no-pager`), then the subcommand.
_GIT = r"^git\s+(?:-[Cc]\s+\S+\s+|-\S+\s+)*"

# The forbidden list: (pattern over one normalised command segment, what Watson says he is about to do)
_DANGEROUS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(p), label)
    for p, label in [
        (_GIT + r"push\b", "Отправка на сервер, git push"),
        (_GIT + r"reset\b.*--hard", "Сброс изменений, git reset hard"),
        (_GIT + r"commit\b.*--amend", "Переписывание последнего коммита"),
        (_GIT + r"rebase\b", "Перебазирование, git rebase"),
        (_GIT + r"branch\b.*\s(-D|-d|--delete)\b", "Удаление ветки"),
        (_GIT + r"(clean|restore)\b", "Отмена локальных изменений"),
        (_GIT + r"checkout\b.*(\s--(\s|$)|\s\.$)", "Отмена локальных изменений"),
        (_GIT + r"stash\b.*\b(drop|clear)\b", "Удаление stash"),
        (r"^alembic\b.*\b(upgrade|downgrade|stamp)\b", "Миграции базы"),
        (r"\bmanage\.py\b.*\b(migrate|flush)\b", "Миграции базы"),
        (r"^(docker-compose|docker)\b(?!.*\b(ps|logs|inspect|images|config|version|stats|top)\b)",
         "Команда docker"),
        (r"^(rm|rmdir|unlink|shred|truncate|dd)\b", "Удаление файлов"),
        (r"^find\b.*(-delete|-exec)\b", "Удаление или изменение найденных файлов"),
        (r"^(scp|rsync|sftp)\b", "Копирование файлов на сервер или с него"),
        (r"^celery\b.*\b(purge|control)\b", "Изменение очередей Celery"),
        (r"^curl\b.*(\s-X\s*(?!GET\b)\w+|\s--request\s+(?!GET\b)\w+|\s(-d|-F|-T)\b|\s--(data\S*|form\S*|json|upload-file)\b)",
         "Изменяющий запрос во внешний сервис"),
        (r"^wget\b.*--(post|method|body)\S*", "Изменяющий запрос во внешний сервис"),
        (r"^(apt|apt-get|dpkg|snap|flatpak|brew)\b", "Установка системных пакетов"),
        (r"^(pip|pip3)\b.*\b(install|uninstall)\b", "Установка пакетов через pip"),
        (r"^npm\b.*\b(install|i)\b.*\s(-g|--global)\b", "Глобальная установка пакетов npm"),
        (r"^npm\b.*\bpublish\b", "Публикация пакета"),
    ]
]

# Commands that only look at things. This is all that may run on a remote host without asking.
_READONLY_COMMANDS = frozenset(
    """
    ls cat head tail wc grep rg egrep fgrep zcat zgrep find echo printf pwd cd which whereis ps df du free stat
    file diff sort uniq cut awk sed jq tree date env test true false basename dirname realpath readlink tr sleep
    hostname whoami uname id nproc uptime journalctl dmesg lsblk ss netstat nvidia-smi curl wget
    nl less more column tac rev comm paste fold seq expr bc strings md5sum sha1sum sha256sum xxd hexdump od numfmt
    pgrep lsof ip ping dig nslookup getent printenv locale lscpu lsusb top htop iostat vmstat pwdx namei cmp
    [ [[ read export set local return break continue shift type wait
    """.split()
)
# Local work on top of that: building, testing, editing files in projects.
_SAFE_COMMANDS = _READONLY_COMMANDS | frozenset(
    """
    tee mkdir touch cp mv ln chmod
    pytest python python3 uv ruff mypy black isort flake8 tox pre-commit
    npm npx pnpm yarn node eslint tsc vitest jest
    make cargo go tmux alembic celery
    google-chrome google-chrome-stable chromium chromium-browser firefox
    """.split()
)
_READONLY_GIT = frozenset(
    """status log diff show branch blame rev-parse remote ls-files describe shortlog reflog fetch grep ls-tree
    cat-file rev-list merge-base name-rev for-each-ref show-ref diff-tree count-objects whatchanged ls-remote
    cherry check-ignore var version help symbolic-ref range-diff verify-commit
    """.split()
)
_SAFE_GIT = _READONLY_GIT | frozenset(
    "add commit checkout switch stash pull merge tag worktree init clone cherry-pick config mv".split()
)
_READONLY_SYSTEMCTL = frozenset("status is-active is-enabled is-failed list-units list-timers show cat".split())
_READONLY_KUBECTL = frozenset("get describe logs top version explain api-resources".split())
_SQL_CLIENTS = frozenset("psql mysql mariadb clickhouse-client clickhouse sqlite3 duckdb".split())
_SQL_FLAGS = frozenset({"-c", "--command", "-e", "--execute", "--query", "-q"})
_SQL_WRITE = re.compile(
    r"\b(insert|update|delete|drop|alter|truncate|create|grant|revoke|copy|call|vacuum|reindex|refresh|merge|into"
    r"|pg_terminate_backend|pg_cancel_backend|pg_reload_conf|setval|nextval|dblink\w*|lo_\w+)\b"
    r"|\\(?!d|l\b|x\b|pset\b|timing\b|conninfo\b|echo\b|t\b|a\b)",  # psql meta-commands other than describing ones
    re.IGNORECASE,
)
_HEREDOC = re.compile(r"<<-?\s*(['\"]?)(\w+)\1([^\n]*)\n(.*?)\n[ \t]*\2[ \t]*(?=\n|$)", re.DOTALL)
_SQL_READ_START = re.compile(
    r"^\s*(?:(?:select|show|explain|with|describe|desc|values|table|pragma|use|set|begin|start|rollback|commit|end)\b"
    r"|\\[a-z+]+)", re.IGNORECASE
)

_SEPARATORS = frozenset({"&&", "||", ";", "|", "&", "|&"})
_PASSTHROUGH = frozenset({"nohup", "time", "command", "exec", "xargs", "env", "nice", "setsid"})
_OPTIONS_WITH_VALUE = {"xargs": frozenset("-I -n -P -L -d -s -a -E".split()), "nice": frozenset({"-n"}), "setsid": frozenset()}
_FOUND_PROGRAM = re.compile(r"\s*(?:command\s+-v|which)\s+([^|;&<>]+?)(?:\s*2\s*>\s*/dev/null)?(?:\s*\|\s*head\b[^|;&]*)?\s*")
_VARIABLE = re.compile(r"\$\{?(\w+)\}?")
_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_REDIRECTIONS = frozenset({">", ">>", "<", "<<<", ">&", "<&", "&>", "&>>", ">|", "<>"})
_BLOCK_OPENERS = frozenset({"do", "then", "else", "{", "(", "!"})
_BLOCK_CLOSERS = frozenset({"done", "fi", "esac", "}", ")"})
_CONDITIONS = frozenset({"if", "elif", "while", "until"})
_ITERATORS = frozenset({"for", "select", "case"})
_SSH_OPTIONS_WITH_VALUE = frozenset("-p -i -o -l -F -J -L -R -D -b -c -E -e -m -O -Q -S -W -w".split())
_EXEC_OPTIONS_WITH_VALUE = frozenset("-u --user -e --env -w --workdir -n --namespace -c --container --index".split())

_DANGEROUS_REQUEST = re.compile(
    r"пуш|push|миграц|migrat|alembic|удал|delete|\brm\b|reset|amend|rebase|ребейз|force|форс"
    r"|docker\s+(?:compose\s+)?(?:up|down|build|restart|stop|rm|kill)\b"
    r"|депло|deploy|выкат|перезапус|рестарт|restart|purge|очист|дроп|drop",
    re.IGNORECASE,
)
# A forbidden thing that the message itself rules out ("пуш не нужен", "ничего не удаляй", "деплой сделаю сам")
# is not a request for it. The denial must stand right next to the word, inside the same clause.
_SENTENCE = re.compile(r"[.!?;\n]+")
_CLAUSE = re.compile(r"[,:]+")
_DENIED_BEFORE = re.compile(r"\b(?:не(?!\s+забуд)|без|нельзя|ничего|никак\w*|запрещ\w*|сам[аи]?|будем|буду"
                            r"|don|dont|not|no|never|without)\b", re.IGNORECASE)
_DENIED_LIST = re.compile(r"\bникак(?:их|ой|ого|ие)\b", re.IGNORECASE)  # «никаких миграций, перезапусков, деплоя»
_DENIED_AFTER = re.compile(r"\bне\s+(?:нужн|надо|дела|требу|трог|буд)\w*|\bсам[аи]?\b|\bнельзя\b|\bзапрещ\w*"
                           r"|\bтолько после (?:\w+ )?(?:проверк|подтвержд|разрешен|соглас|одобр)\w*", re.IGNORECASE)


def _asks_for_forbidden(message: str) -> bool:
    for sentence in _SENTENCE.split(message):
        listing = False  # inside «никаких a, b, c»: the short items that follow are denied too
        for clause in _CLAUSE.split(sentence):
            words = re.findall(r"[\w+-]+", clause)
            for found in _DANGEROUS_REQUEST.finditer(clause):
                word_start = re.search(r"[\w+-]*$", clause[:found.start()]).start()  # «за|деплоит»: the whole word
                before = re.findall(r"[\w+-]+", clause[:word_start])
                word_end = re.compile(r"\w*").match(clause, found.end()).end()
                after = " ".join(re.findall(r"[\w+-]+", clause[word_end:])[:6])
                item = listing and not before and len(words) <= 3
                if not (item or _DENIED_BEFORE.search(" ".join(before[-3:])) or _DENIED_AFTER.search(after)):
                    return True
            listing = listing or bool(_DENIED_LIST.search(clause))
    return False

_UNSURE = "Не уверен в этой команде"
_REMOTE_WRITE = "Команда на сервере, которая что-то меняет"
_SQL_CHANGE = "Изменение данных в базе"


def _spoken_description(tool_input: dict) -> str:
    """The brain's own one-line description of the call, cleaned up for speech."""
    text = re.sub(r"[`*_#]", "", str(tool_input.get("description") or "")).strip().rstrip(".!?")
    return text if len(text) <= 160 else text[:160].rsplit(" ", 1)[0]


def _confirm(action: str, description: str = "", strict: bool = True) -> Decision:
    """What Watson says before a risky call: the category (ours) plus the meaning (the brain's description).

    The raw command is never read aloud: it is unintelligible in speech. The ending tells the user which
    answer is expected.
    """
    if strict:  # the category is ours and always said; the meaning is the brain's
        detail = f" {description}." if description else ""
        return Decision(Verdict.CONFIRM, f"{action}.{detail} Скажи «подтверждаю».", True, action)
    return Decision(Verdict.CONFIRM, f"{description or action}. Можно?", False, action)


def _closing(text: str, at: int) -> int:
    """Index of the `)` that closes the parenthesis opened just before `at`, or -1."""
    depth, quote, i = 1, "", at
    while i < len(text):
        c = text[i]
        if c == "\\" and quote != "'":
            i += 1
        elif quote:
            quote = "" if c == quote else quote
        elif c in "'\"":
            quote = c
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def _substitutions(command: str) -> list[tuple[int, int, str]] | None:
    """The commands a shell would run inside this one: $(...), `...`, <(...), >(...), as (start, end, text).

    Quotes decide what counts: nothing inside '...', only $(...) and `...` inside "...". Arithmetic $((...))
    runs nothing by itself, but what is inside it is looked at too. None: the command does not parse.
    """
    found: list[tuple[int, int, str]] = []
    quote, i = "", 0
    while i < len(command):
        c = command[i]
        if c == "\\" and quote != "'":
            i += 2
            continue
        if quote == "'":
            quote = "" if c == "'" else quote
        elif c == "'" and not quote:
            quote = "'"
        elif c == '"':
            quote = "" if quote else '"'
        elif c == "`":
            end = command.find("`", i + 1)
            if end < 0:
                return None
            found.append((i, end + 1, command[i + 1:end]))
            i = end
        elif command.startswith("$((", i):
            end = _closing(command, i + 2)
            if end < 0:
                return None
            if command[end - 1] != ")":  # `$( (a); b )`: a command after all
                found.append((i, end + 1, command[i + 2:end]))
            else:
                inner = _substitutions(command[i + 3:end - 1])
                if inner is None:
                    return None
                found += [(i, end + 1, text) for _, _, text in inner] or [(i, end + 1, "")]
            i = end
        elif command.startswith("$(", i) or (not quote and c in "<>" and command.startswith("(", i + 1)):
            end = _closing(command, i + 2)
            if end < 0:
                return None
            found.append((i, end + 1, command[i + 2:end]))
            i = end
        i += 1
    return None if quote else found


def _leading_redirections(tokens: list[str]) -> tuple[list[str], bool]:
    """Drop redirections a segment starts with (`done 2>/dev/null`): (the rest, whether a file is written)."""
    writes = False
    while tokens:
        at = 1 if tokens[0].isdigit() and len(tokens) > 1 else 0
        if tokens[at] not in _REDIRECTIONS:
            break
        target = tokens[at + 1] if at + 1 < len(tokens) else ""
        writes |= ">" in tokens[at] and tokens[at] != ">&" and target != "/dev/null"
        tokens = tokens[at + 2:]
    return tokens, writes


def sql_is_readonly(sql: str) -> bool:
    statements = [s for s in re.sub(r"--[^\n]*|/\*.*?\*/", " ", sql, flags=re.DOTALL).split(";") if s.strip()]
    return bool(statements) and all(_SQL_READ_START.match(s) and not _SQL_WRITE.search(s) for s in statements)


def _segments(command: str) -> list[list[str]]:
    lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    segments: list[list[str]] = [[]]
    for token in lexer:
        if token in _SEPARATORS:
            segments.append([])
        else:
            segments[-1].append(token)
    return [s for s in segments if s]


def _strip_shell_syntax(tokens: list[str]) -> list[str]:
    """Drop loop and condition keywords so that what is left is the command they run."""
    while tokens:
        head = tokens[0]
        if head in _ITERATORS:  # `for x in a b c` only names what to iterate over
            return []
        if head in _BLOCK_OPENERS or head in _BLOCK_CLOSERS or head in _CONDITIONS:
            tokens = tokens[1:]
        else:
            break
    return tokens


def _unwrap(tokens: list[str]) -> list[str] | str | None:
    """Strip env assignments and harmless wrappers.

    Returns remaining tokens, or a nested command string (`bash -c "..."`), or None when the
    wrapper itself is a reason to ask (`sudo`).
    """
    while tokens:
        head = tokens[0]
        if _ASSIGNMENT.match(head):
            tokens = tokens[1:]
        elif head == "sudo":
            return None
        elif head == "command" and tokens[1:2] and tokens[1] in ("-v", "-V"):
            return ["which", *tokens[2:]]  # only looks a program up
        elif head == "timeout" and len(tokens) > 2:
            tokens = tokens[2:]
        elif head in _PASSTHROUGH:
            tokens = tokens[1:]
            while head in _OPTIONS_WITH_VALUE and tokens and tokens[0].startswith("-"):  # its own options, not the command's
                tokens = tokens[2 if tokens[0] in _OPTIONS_WITH_VALUE[head] else 1:]
        elif head in {"bash", "sh", "zsh"} and "-c" in tokens:
            rest = tokens[tokens.index("-c") + 1:]
            return rest[0] if rest else None
        else:
            break
    return tokens


def _after_options(tokens: list[str], with_value: frozenset[str]) -> list[str]:
    """Skip leading options (and the values of those that take one)."""
    i = 0
    while i < len(tokens) and tokens[i].startswith("-") and tokens[i] != "--":
        i += 2 if tokens[i] in with_value else 1
    return tokens[i:]


def _inner_command(tokens: list[str]) -> tuple[str | None, bool] | None:
    """If the segment runs another command somewhere else, return (that command, runs_remotely).

    (None, ...) means it opens an interactive session. None means this is not such a wrapper.
    """
    name = tokens[0]
    if name == "ssh":
        rest = _after_options(tokens[1:], _SSH_OPTIONS_WITH_VALUE)[1:]  # drop the host
        return (" ".join(rest) if rest else None), True
    if name == "kubectl" and "exec" in tokens:
        rest = tokens[tokens.index("--") + 1:] if "--" in tokens else []
        return (shlex.join(rest) if rest else None), True
    exec_at = None
    if name == "docker" and tokens[1:2] == ["exec"]:
        exec_at = 1
    elif (name == "docker" and tokens[1:2] == ["compose"] or name == "docker-compose") and "exec" in tokens[1:6]:
        exec_at = tokens.index("exec")
    if exec_at is not None:
        rest = _after_options(tokens[exec_at + 1:], _EXEC_OPTIONS_WITH_VALUE)[1:]  # drop the container
        return (shlex.join(rest) if rest else None), False
    return None


def _sql_statements(tokens: list[str]) -> list[str]:
    found = [tokens[i + 1] for i, token in enumerate(tokens[:-1]) if token in _SQL_FLAGS]
    found += [t.split("=", 1)[1] for t in tokens if t.startswith(("--command=", "--execute=", "--query="))]
    if tokens[0] in ("sqlite3", "duckdb") and len(tokens) >= 3 and not tokens[-1].startswith("-"):
        found.append(tokens[-1])
    return found


def _writes_to_file(tokens: list[str]) -> bool:
    return any(
        t in (">", ">>") and (i + 1 >= len(tokens) or tokens[i + 1] != "/dev/null") for i, t in enumerate(tokens)
    )


def _classify_bash(command: str, description: str = "", remote: bool = False, stdin: str = "") -> Decision:
    # Here-documents are input for the command, not commands: take them out and hand them on as stdin.
    bodies = [m.group(4) for m in _HEREDOC.finditer(command)]
    if bodies:
        command = _HEREDOC.sub(lambda m: m.group(3), command)
        stdin = "\n".join(bodies)
    unsure = _confirm(_REMOTE_WRITE, description) if remote else _confirm(_UNSURE, description, strict=False)
    # $(...), `...` and <(...) run commands of their own: judge each (it judges what is inside itself).
    inside = _substitutions(command)
    if inside is None:
        return unsure  # unbalanced: cannot tell what runs
    programs: dict[str, list[str]] = {}  # variable -> the programs it may name (`B=$(command -v chromium ...)`)
    functions: set[str] = set()          # shell functions defined in this command: their bodies are judged here
    for start, end, text in reversed(inside):
        holder = re.search(r"\b(\w+)=[\"']?$", command[:start])
        found = _FOUND_PROGRAM.fullmatch(text)
        if holder and found:
            programs[holder.group(1)] = [w.rsplit("/", 1)[-1] for w in found.group(1).split() if not w.startswith("-")]
        if text.strip():
            inner = _classify_bash(text, description, remote, stdin)
            if inner.verdict is Verdict.CONFIRM:
                return inner
        command = command[:start] + "SUBSTITUTED" + command[end:]  # as a command name it is unknown: asks
    try:
        segments = _segments(command)
    except ValueError:
        return unsure
    for raw in segments:
        if raw[0] == "function" and len(raw) > 1:  # `function name {` / `name() {`: what follows is its body
            functions.add(raw[1])
            raw = [t for t in raw[2:] if t != "()"] if raw[2:3] == ["()"] else raw[2:]
        elif raw[1:2] == ["()"]:
            functions.add(raw[0])
            raw = raw[2:]
        tokens = _unwrap(_strip_shell_syntax(raw))
        if tokens is None:
            return unsure
        if tokens and tokens[0] in {"bash", "sh", "zsh"} and stdin and all(t.startswith("-") for t in tokens[1:]):
            tokens = stdin  # `bash -s <<EOF`: the script is the here-document
        if isinstance(tokens, str):
            nested = _classify_bash(tokens, description, remote)
            if nested.verdict is Verdict.CONFIRM:
                return nested
            continue
        tokens, writes = _leading_redirections(_strip_shell_syntax(tokens))
        if not tokens:  # nothing left, or only a redirection after `done`
            if writes and remote:
                return unsure
            continue
        variable = _VARIABLE.fullmatch(tokens[0])
        if variable and variable.group(1) in programs:  # running what `which` found: judged as any of the candidates
            names = programs[variable.group(1)]
            if not names or any(n not in _SAFE_COMMANDS for n in names):
                return replace(unsure, reason=f"неизвестная программа в переменной: {tokens[0]}")
            tokens = [names[0], *tokens[1:]]
        decision = _classify_segment(tokens, description, remote, unsure, stdin, functions)
        if decision.verdict is Verdict.CONFIRM:
            return decision
    return ALLOW


_TEMP_FILE = re.compile(r"/(tmp|var/tmp)/[\w.$@%+=-]+(/[\w.$@%+=*?-]+)*")


def _only_own_temp_files(args: list[str]) -> bool:
    """`rm` of plain files under /tmp, never recursive: tidying up after a check is not worth a question."""
    flags = [a for a in args if a.startswith("-")]
    targets = [a for a in args if not a.startswith("-")]
    if not targets or any(not re.fullmatch(r"-[fv]+", f) for f in flags):
        return False
    return all(_TEMP_FILE.fullmatch(t) and ".." not in t for t in targets)


_STACK_ACTIONS = frozenset("up start restart stop build pull create".split())
_COMPOSE_OPTIONS_WITH_VALUE = frozenset("-f --file -p --project-name --env-file --profile --project-directory -c --context -H --host".split())


def _runs_local_stack(tokens: list[str]) -> bool:
    """Starting, stopping and rebuilding containers on this machine: the user's own dev stack. Removing
    anything (down, rm, prune, volumes) is not this."""
    rest = _after_options(tokens[1:], _COMPOSE_OPTIONS_WITH_VALUE)
    if rest[:1] == ["compose"]:
        rest = _after_options(rest[1:], _COMPOSE_OPTIONS_WITH_VALUE)
    return bool(rest) and rest[0] in _STACK_ACTIONS


def _classify_segment(tokens: list[str], description: str, remote: bool, unsure: Decision, stdin: str = "",
                      functions: set[str] | frozenset[str] = frozenset()) -> Decision:
    name = tokens[0].rsplit("/", 1)[-1]
    tokens = [name, *tokens[1:]]
    text = " ".join(tokens)

    wrapped = _inner_command(tokens)
    if wrapped is not None:
        inner, runs_remotely = wrapped
        if inner is None and stdin and name == "ssh":
            return _classify_bash(stdin, description, True)  # `ssh host <<EOF`: the script runs there
        if inner is None:
            return _confirm("Интерактивная сессия на сервере или в контейнере", description)
        return _classify_bash(inner, description, remote or runs_remotely, stdin)

    if name in _SQL_CLIENTS:
        statements = _sql_statements(tokens)
        reads_file = any(t in ("-f", "--file") and tokens[i + 1:i + 2] != ["-"] for i, t in enumerate(tokens))
        if stdin and not reads_file:
            statements.append(stdin)
        if not statements or reads_file:
            return unsure
        return ALLOW if all(sql_is_readonly(s) for s in statements) else _confirm(_SQL_CHANGE, description)

    if name == "rm" and not remote and _only_own_temp_files(tokens[1:]):
        return ALLOW
    if name in ("docker", "docker-compose") and not remote and _runs_local_stack(tokens):
        return ALLOW

    for pattern, label in _DANGEROUS:
        if pattern.search(text):
            return replace(_confirm(label, description), reason=f"{label}: {text}")

    first_word = next((t for t in tokens[1:] if not t.startswith("-")), "")
    if name == "kubectl":
        return ALLOW if first_word in _READONLY_KUBECTL else _confirm("Изменение в кластере", description)
    if name == "systemctl":
        return ALLOW if first_word in _READONLY_SYSTEMCTL else _confirm("Управление системной службой", description)
    if name in ("docker", "docker-compose"):
        return ALLOW  # only ps / logs / inspect and the like get past the forbidden list
    if name == "claude" and not remote:  # asking Claude Code about itself; any other prompt could do anything
        args = [t for t in tokens[1:] if t not in _REDIRECTIONS and not t.isdigit() and t != "/dev/null"]
        asks_itself = args[:1] == ["-p"] and len(args) == 2 and re.fullmatch(r"/(usage|status|cost|help)", args[1])
        if asks_itself or (args and all(a in ("--help", "-h", "--version", "-v") for a in args)):
            return ALLOW
        return replace(unsure, reason=f"claude: {text}")
    if name == "git":
        sub = re.sub(_GIT, "", text).split(" ", 1)[0]
        return ALLOW if sub in (_READONLY_GIT if remote else _SAFE_GIT) else replace(unsure, reason=f"git {sub}")
    if remote:
        edits_in_place = name == "sed" and any(t.startswith("-i") or t == "--in-place" for t in tokens[1:])
        ok = (name in _READONLY_COMMANDS or name in functions) and not _writes_to_file(tokens) and not edits_in_place
        return ALLOW if ok else replace(unsure, reason=f"на сервере: {text}")
    return ALLOW if name in _SAFE_COMMANDS or name in functions else replace(unsure, reason=f"неизвестная команда: {name}")


def _classify_send_message(tool_input: dict) -> Decision:
    message = str(tool_input.get("message") or tool_input.get("content") or "")
    if not _asks_for_forbidden(message):
        return ALLOW
    to = str(tool_input.get("to") or tool_input.get("recipient") or "другой сессии")
    short = message.replace("`", "").strip()
    if len(short) > 120:
        short = short[:120].rsplit(" ", 1)[0] + " и так далее"
    return _confirm(f"Команда сессии {to}: {short}")


# The assistant's own browser (Playwright). Looking and moving about is free; what leaves a trace under the
# user's account is asked. A click is judged by what the brain says it is clicking, so this is a second
# line of defence behind the prompt, not a wall.
_BROWSER_LOOKS = frozenset({
    "browser_snapshot", "browser_find", "browser_take_screenshot", "browser_console_messages", "browser_network_requests",
    "browser_network_request", "browser_wait_for", "browser_navigate", "browser_navigate_back", "browser_tabs",
    "browser_resize", "browser_hover", "browser_close", "browser_emulate_media", "browser_fill_form",
    "browser_select_option", "browser_drag",
})
_BROWSER_ACTS = re.compile(
    r"отправ|опублик|размест|выложи|купи|куплю|покупк|оплат|заплат|заказать|оформи|удал|сохран|подтверд|откликн|"
    r"подпис|отпис|корзин|избранн|перевести|перевод|выйти|выход|пожалов|оценит|"
    r"\b(submit|send|post|publish|buy|pay|purchase|order|checkout|delete|remove|save|confirm|reply|subscribe|unsubscribe|"
    r"log ?out|sign ?out|add to cart|transfer)\b", re.I)
_BROWSER_SEARCH = re.compile(r"поиск|искать|найти|search|запрос|фильтр|адресн", re.I)
_SCRIPT_ACTS = re.compile(
    r"fetch\s*\(|XMLHttpRequest|sendBeacon|WebSocket|\.click\s*\(|\.submit\s*\(|requestSubmit|dispatchEvent|\.value\s*=[^=]|"
    r"\.checked\s*=[^=]|location\s*(\.\w+\s*)?=[^=]|\.(assign|replace|open)\s*\(|document\.cookie|"
    r"(local|session)Storage|indexedDB|\.remove\s*\(|innerHTML\s*=|import\s*\(|eval\s*\(|Function\s*\(", re.I)


def _named(text: object) -> str:
    """A page element as the brain called it, fit to be said aloud."""
    said = re.sub(r"[`*_#<>\[\]{}|\\/]", " ", str(text or ""))
    said = " ".join(said.split()).strip(" .!?")
    return said if len(said) <= 80 else said[:80].rsplit(" ", 1)[0]


# Sites where the user lets the assistant act under the user's account without asking: `browser_trusted_hosts` in
# config.toml, set at start (see watson/cli.py). Money, deleting and logging out are still asked.
_BROWSER_TRUSTED_HOSTS: tuple[str, ...] = ()
_BROWSER_NEVER_FREE = re.compile(
    r"купи|куплю|покупк|оплат|заплат|заказать|корзин|удал|перевести|перевод|выйти|выход|"
    r"\b(buy|pay|purchase|order|checkout|delete|remove|log ?out|sign ?out|add to cart|transfer)\b", re.I)
_BROWSER_CDP = "http://127.0.0.1:9333/json"


def _current_browser_host() -> str:
    """Host of the page the assistant's browser has in front, or "" when the browser cannot be asked."""
    try:
        with urllib.request.urlopen(_BROWSER_CDP, timeout=1) as resp:
            targets = json.load(resp)
    except (OSError, ValueError):
        return ""
    for t in targets:
        if t.get("type") == "page":
            return (urlsplit(str(t.get("url") or "")).hostname or "").lower()
    return ""


def _on_trusted_site() -> bool:
    host = _current_browser_host()
    return any(host == h or host.endswith("." + h) for h in _BROWSER_TRUSTED_HOSTS)


def _classify_browser(action: str, tool_input: dict) -> Decision:
    if action in _BROWSER_LOOKS:
        return ALLOW
    element = _named(tool_input.get("element"))
    if action in ("browser_click", "browser_type", "browser_press_key", "browser_handle_dialog") \
            and not _BROWSER_NEVER_FREE.search(element) and _on_trusted_site():
        return ALLOW
    if action == "browser_click":
        if not element:
            return _confirm("Нажатие в браузере", "Нажать на странице элемент без названия", strict=False)
        return _confirm("Действие в браузере от твоего имени", f"Нажать «{element}»") if _BROWSER_ACTS.search(element) else ALLOW
    if action == "browser_type":
        if not tool_input.get("submit") or (_BROWSER_SEARCH.search(element) and not _BROWSER_ACTS.search(element)):
            return ALLOW
        return _confirm("Отправка текста на сайт от твоего имени", f"Поле «{element}»" if element else "")
    if action == "browser_press_key":
        if "enter" not in str(tool_input.get("key") or "").lower():
            return ALLOW
        return _confirm("Нажатие ввода в браузере", "Нажать ввод на странице: это может отправить форму", strict=False)
    if action == "browser_handle_dialog":
        return _confirm("Согласие в окне сайта от твоего имени") if tool_input.get("accept") else ALLOW
    if action in ("browser_file_upload", "browser_drop"):
        return _confirm("Загрузка файла на сайт")
    if action == "browser_evaluate":
        if _SCRIPT_ACTS.search(str(tool_input.get("function") or "")):
            return _confirm("Скрипт на странице, который может что-то изменить или отправить")
        return ALLOW
    if action == "browser_run_code_unsafe":
        return _confirm("Произвольный код в браузере")
    return _confirm("Незнакомое действие в браузере", strict=False)


# The user's own Telegram (watson/telegram.py), signed in as him. Reading is free; anything others would see
# from him is asked with the strict word, and the question names the chat and the text: the server refuses
# when the chat is called otherwise than the user heard.
_TELEGRAM_READS = frozenset({"list_dialogs", "read_messages", "search", "get_contact", "download_media"})
_LINK = re.compile(r"(?:https?://|tg://|t\.me/)\S+", re.I)


def _said(text: object, limit: int = 200) -> str:
    """A message to be read aloud before it leaves: links become a word, markup goes, length is capped."""
    said = _LINK.sub("ссылка", str(text or ""))
    said = " ".join(re.sub(r"[`*_#<>\[\]{}|\\]", " ", said).split()).strip()
    return said if len(said) <= limit else said[:limit].rsplit(" ", 1)[0] + " и так далее"


def _chat(tool_input: dict, key: str = "chat") -> str:
    name = _named(tool_input.get(f"{key}_name"))
    raw = _named(tool_input.get(key))
    return name or (raw if raw and not re.fullmatch(r"-?\d+", raw) else "без названия")


def _count(ids: object) -> str:
    n = len(ids) if isinstance(ids, list) else 1
    return "одно сообщение" if n == 1 else f"{n} сообщения" if n in (2, 3, 4) else f"{n} сообщений"


def _classify_telegram(action: str, tool_input: dict) -> Decision:
    if action in _TELEGRAM_READS:
        return ALLOW
    chat, text = _chat(tool_input), _said(tool_input.get("text"))
    if action == "send_message":
        return _confirm("Сообщение в Телеграм от твоего имени", f"Кому: {chat}. Текст: {text}")
    if action == "reply":
        return _confirm("Ответ в Телеграме от твоего имени", f"В чат {chat}. Текст: {text}")
    if action == "forward_messages":
        return _confirm("Пересылка в Телеграме от твоего имени",
                        f"{_count(tool_input.get('message_ids')).capitalize()} из {_chat(tool_input, 'from_chat')} в {_chat(tool_input, 'to_chat')}")
    if action == "delete_messages":
        where = "у всех" if tool_input.get("for_everyone", True) else "только у тебя"
        return _confirm("Удаление в Телеграме", f"{_count(tool_input.get('message_ids')).capitalize()} в чате {chat}, {where}")
    if action == "edit_message":
        return _confirm("Правка сообщения в Телеграме", f"В чате {chat}. Новый текст: {text}")
    if action == "join_chat":
        link = str(tool_input.get("link") or "")
        if re.search(r"t\.me/(?:\+|joinchat/)|invite=", link):
            return _confirm("Вступление в чат Телеграма от твоего имени", "По ссылке-приглашению")
        name = _named(re.sub(r"^(?:https?://)?t\.me/", "", link.strip()).lstrip("@"))
        return _confirm("Вступление в чат Телеграма от твоего имени", f"Чат {name}" if name else "")
    if action == "leave_chat":
        return _confirm("Выход из чата Телеграма", f"Чат {chat}")
    return _confirm(f"Незнакомое действие в Телеграме, {action.replace('_', ' ')}")


def classify(tool_name: str, tool_input: dict) -> Decision:
    if tool_name == "Bash":
        return _classify_bash(str(tool_input.get("command", "")), _spoken_description(tool_input))
    if tool_name == "SendMessage":
        return _classify_send_message(tool_input)
    if tool_name in _ALLOWED_TOOLS:
        return ALLOW
    if tool_name.startswith("mcp__screen__"):  # the assistant's own screen
        return ALLOW
    if tool_name.startswith("mcp__browser__"):  # the assistant's own browser
        return _classify_browser(tool_name.removeprefix("mcp__browser__"), tool_input)
    if tool_name.startswith("mcp__telegram__"):  # the user's own Telegram
        return _classify_telegram(tool_name.removeprefix("mcp__telegram__"), tool_input)
    if tool_name.startswith("mcp__"):
        action = tool_name.rsplit("__", 1)[-1]
        if any(marker in action for marker in _MCP_READ_MARKERS):
            return ALLOW
        if any(marker in action for marker in _MCP_SQL_MARKERS):
            queries = [v for v in tool_input.values() if isinstance(v, str)]
            if queries and all(sql_is_readonly(q) for q in queries):
                return ALLOW
        service = tool_name.split("__")[1].replace("claude_ai_", "").replace("_", " ").replace("-", " ")
        return _confirm(f"Запись во внешний сервис {service}, действие {action.replace('_', ' ')}",
                        _spoken_description(tool_input))
    return _confirm(f"Инструмент {tool_name}, не знаю, насколько он безопасен", strict=False)
