import re

import pytest

from watson import policy
from watson.policy import Verdict, classify

ALLOW_BASH = [
    "pytest -q",
    "git status",
    "git add -A && git commit -m x",
    "ls",
    "uv run ruff check",
    "npm test",
    'git commit -m "fix push docs, drop rebase and reset notes"',
    "git -C sub status",
    'cd developing 2>/dev/null && ls -dt */ | head -40; echo ---; for d in */; do echo "$d"; done',
    'for f in *.py; do wc -l "$f"; done',
    "echo $(git rev-parse HEAD)",
    "if [ -f a.txt ]; then cat a.txt; fi",
    "ls -la $(pwd) | head",
    "while read line; do echo $line; done < a.txt",
    "X=1; echo $X",
    # read-only work on production never asks
    "ssh prod 'docker ps && tail -n 100 /var/log/app.log'",
    "ssh -p 2222 deploy@prod free -h",
    "ssh -i ~/.ssh/id_prod -o StrictHostKeyChecking=no prod 'ps aux | grep celery | head'",
    "psql \"$PROD_DSN\" -c \"SELECT count(*) FROM users WHERE created_at >= now() - interval '1 day'\"",
    "PGPASSWORD=x psql -h db -U app -d app -c 'select 1'",
    "docker exec pg psql -U app -c 'SELECT count(*) FROM users'",
    "docker compose exec -T db psql -U app -c 'select 1'",
    "ssh prod 'docker exec pg psql -U app -c \"select count(*) from users\"'",
    "kubectl get pods -n prod",
    "kubectl logs api-1 --tail=50",
    "clickhouse-client --query 'SELECT 1'",
    "docker logs api --tail 100",
]

CONFIRM_BASH = [
    "git push",
    "git push --force",
    "git reset --hard HEAD~1",
    "git commit --amend",
    "git rebase -i main",
    "git branch -D x",
    "alembic upgrade head",
    "python manage.py migrate",
    "docker compose down",
    "docker compose down -v",
    "docker compose rm -f web",
    "docker system prune -af",
    "docker volume rm pgdata",
    "docker rm -f api",
    "docker push registry/app:latest",
    "ssh prod 'cd /srv/app && docker compose up -d'",
    "ssh prod docker compose restart web",
    "ssh prod 'docker restart api'",
    "rm a.txt",
    "rm -rf build",
    "cd x && git push",
    "sudo rm a",
    'bash -c "git push"',
    "find . -name '*.pyc' | xargs rm",
    "ssh prod 'systemctl restart x'",
    "celery -A app purge",
    "curl -X POST https://x",
    "curl -d a=1 https://x",
    "apt install ffmpeg",
    "pip install --user x",
    'echo "unterminated',
    "git -C sub push",
    'for f in *.tmp; do rm "$f"; done',
    "echo $(git push)",
    "if true; then git push; fi",
    "ls `rm a`",
    "echo $(unterminated",
    "ssh prod",
    "ssh prod 'rm -f /tmp/a'",
    "ssh prod 'touch /tmp/a'",
    "ssh prod 'echo x > /etc/a.conf'",
    "ssh prod 'python manage.py shell'",
    "ssh prod 'psql -c \"update t set a = 1\"'",
    "psql -c 'DELETE FROM users'",
    "psql -c 'select 1; drop table x'",
    "psql -c 'WITH d AS (DELETE FROM t RETURNING *) SELECT * FROM d'",
    "psql -f migrate.sql",
    "psql",
    "docker exec pg psql -c 'UPDATE users SET a = 1'",
    "docker exec api rm -rf /app/cache",
    "kubectl delete pod x",
    "kubectl exec api-1 -- rm /tmp/x",
    "git -c user.name=x push origin main",
]


@pytest.mark.parametrize("tool", ["Read", "Grep", "Glob", "Edit", "Write", "ListAgents"])
def test_plain_tools_allowed(tool):
    assert classify(tool, {}).verdict is Verdict.ALLOW


@pytest.mark.parametrize("cmd", ALLOW_BASH)
def test_safe_bash_allowed(cmd):
    assert classify("Bash", {"command": cmd}).verdict is Verdict.ALLOW


@pytest.mark.parametrize("cmd", CONFIRM_BASH)
def test_dangerous_bash_needs_confirmation(cmd):
    assert classify("Bash", {"command": cmd}).verdict is Verdict.CONFIRM


@pytest.mark.parametrize(
    "tool",
    [
        "mcp__google-sheets__get_sheet_data",
        "mcp__google-sheets__list_sheets",
        "mcp__claude-artifacts__read_artifact",
        "mcp__google-sheets__search_spreadsheets",
        "mcp__google-sheets__find_in_spreadsheet",
    ],
)
def test_reading_mcp_allowed(tool):
    assert classify(tool, {}).verdict is Verdict.ALLOW


@pytest.mark.parametrize(
    "tool", ["mcp__google-sheets__update_cells", "mcp__claude_ai_Gmail__send", "Frobnicate"]
)
def test_writing_mcp_and_unknown_need_confirmation(tool):
    assert classify(tool, {}).verdict is Verdict.CONFIRM


def test_send_message_harmless_allowed():
    assert classify("SendMessage", {"to": "crm", "message": "прогони тесты"}).verdict is Verdict.ALLOW
    assert classify("SendMessage", {"to": "lab", "message": "посмотри на проде, сколько регистраций было вчера"}).verdict is Verdict.ALLOW


def test_mcp_database_query_is_judged_by_its_sql():
    assert classify("mcp__pg__query", {"sql": "select count(*) from users"}).verdict is Verdict.ALLOW
    assert classify("mcp__pg__query", {"sql": "delete from users"}).verdict is Verdict.CONFIRM


def test_strict_confirmation_only_for_the_forbidden_list():
    assert classify("Bash", {"command": "git push"}).strict is True
    assert classify("Bash", {"command": "rm -rf build"}).strict is True
    assert classify("Bash", {"command": "ssh prod 'systemctl restart api'"}).strict is True
    assert classify("mcp__google-sheets__update_cells", {}).strict is True
    assert classify("Bash", {"command": "kill 123"}).strict is False
    assert classify("Frobnicate", {}).strict is False


def test_question_tells_which_answer_is_expected():
    assert classify("Bash", {"command": "git push"}).spoken.endswith("Скажи «подтверждаю».")
    assert classify("Bash", {"command": "kill 123"}).spoken.endswith("Можно?")


@pytest.mark.parametrize("msg", ["запушь в main", "сделай git push", "накати миграции", "удали ветку"])
def test_send_message_dangerous_needs_confirmation(msg):
    assert classify("SendMessage", {"to": "crm", "message": msg}).verdict is Verdict.CONFIRM


@pytest.mark.parametrize(
    "tool,inp",
    [
        ("Bash", {"command": "git push"}),
        ("Bash", {"command": "rm -rf /home/user/developing/some/very/long/path/to/a/build/directory"}),
        ("mcp__google-sheets__update_cells", {}),
        ("SendMessage", {"to": "crm", "message": "запушь в main"}),
        ("Frobnicate", {}),
    ],
)
def test_spoken_is_speakable(tool, inp):
    spoken = classify(tool, inp).spoken
    assert spoken.endswith(("Можно?", "Скажи «подтверждаю»."))
    assert re.search(r"[а-яё]", spoken)
    assert "`" not in spoken
    assert not re.search(r"\S*/\S{40,}", spoken)


def test_spoken_confirmation_says_the_meaning_not_the_command():
    d = classify("Bash", {"command": "git push origin feature/very-long-branch", "description": "Отправить коммиты в ветку с фильтрами"})
    assert "Отправить коммиты в ветку с фильтрами" in d.spoken
    assert "git push" in d.spoken  # the category named by the policy, not by the model
    assert "origin" not in d.spoken and "feature" not in d.spoken


def test_unrecognised_command_is_described_never_read_out():
    cmd = "frobnicate --force 2>/dev/null && ls -dt */ | head -40; echo ---"
    with_description = classify("Bash", {"command": cmd, "description": "Пересобрать индекс поиска"}).spoken
    assert "Пересобрать индекс поиска" in with_description
    for spoken in (with_description, classify("Bash", {"command": cmd}).spoken):
        assert spoken.endswith("Можно?")
        assert not re.search(r"frobnicate|head|echo|[|;&>/]", spoken)


_PROD_PSQL = "ssh -o ConnectTimeout=15 root@10.0.0.1 'docker exec -i db-1 psql -U postgres -d app -At -F \" | \" -f -' <<'SQL'\n"


@pytest.mark.parametrize("sql", [
    "SET default_transaction_read_only = on;\nSELECT count(*) FROM users WHERE created_at::date = current_date - 1;",
    "select email, updated_at from users order by created_at desc limit 20;",
    "\\pset format aligned\nselect 1;",
    "BEGIN READ ONLY; select 1; ROLLBACK;",
])
def test_readonly_sql_piped_to_prod_database_never_asks(sql):
    assert classify("Bash", {"command": _PROD_PSQL + sql + "\nSQL"}).verdict is Verdict.ALLOW


@pytest.mark.parametrize("sql", [
    "UPDATE users SET plan = 'pro';",
    "select 1;\ndelete from users;",
    "select * into backup from users;",
    "select pg_terminate_backend(123);",
    "select 1;\n\\! rm -rf /",
    "\\copy users to '/tmp/u.csv'",
])
def test_changing_sql_piped_to_prod_database_needs_the_strict_word(sql):
    d = classify("Bash", {"command": _PROD_PSQL + sql + "\nSQL"})
    assert d.verdict is Verdict.CONFIRM and d.strict is True


def test_heredoc_body_is_not_mistaken_for_commands():
    assert classify("Bash", {"command": "cat <<EOF\nrm -rf / is how you break things\nEOF"}).verdict is Verdict.ALLOW


def test_shell_script_piped_to_remote_host_is_judged_as_remote_commands():
    assert classify("Bash", {"command": "ssh prod <<'EOF'\ndocker ps\ntail -n 5 /var/log/app.log\nEOF"}).verdict is Verdict.ALLOW
    assert classify("Bash", {"command": "ssh prod 'bash -s' <<'EOF'\nrm -rf /srv/app\nEOF"}).verdict is Verdict.CONFIRM
    assert classify("Bash", {"command": "ssh prod <<'EOF'\nsystemctl restart api\nEOF"}).verdict is Verdict.CONFIRM


def test_questions_are_short():
    unsure = classify("Bash", {"command": "frobnicate --all", "description": "Пересобираю индекс поиска"})
    assert unsure.spoken == "Пересобираю индекс поиска. Можно?"
    assert classify("Bash", {"command": "frobnicate --all"}).spoken == "Не уверен в этой команде. Можно?"
    push = classify("Bash", {"command": "git push", "description": "Отправляю коммиты каталога"})
    assert push.spoken == "Отправка на сервер, git push. Отправляю коммиты каталога. Скажи «подтверждаю»."
    assert classify("Bash", {"command": "rm -rf build"}).spoken == "Удаление файлов. Скажи «подтверждаю»."


def test_decision_says_why_it_asks_for_the_log():
    d = classify("Bash", {"command": "cd a && frobnicate --all | head"})
    assert d.reason == "неизвестная команда: frobnicate"
    assert classify("Bash", {"command": "git push origin main"}).reason.endswith(": git push origin main")


@pytest.mark.parametrize("command", [
    "git grep -n scrollTop -- client/src", "git ls-tree -r HEAD --name-only | head", "git cat-file -p HEAD:a.txt",
    "git rev-list --count HEAD", "git merge-base main HEAD", "git for-each-ref --sort=-committerdate | head",
    "git show HEAD -- client/src/a.tsx | grep -n -C3 scroll | nl | less", "cat a.txt | column -t | tac",
    "pgrep -fa node", "md5sum a.txt", "printenv HOME", "seq 1 5", "ip addr", "lsof -i :8000", "dig example.com",
])
def test_more_read_only_commands_run_silently(command):
    assert classify("Bash", {"command": command}).verdict is Verdict.ALLOW


def test_showing_on_the_screen_needs_no_confirmation():
    for tool in ("mcp__screen__show", "mcp__screen__hide", "mcp__screen__list"):
        assert classify(tool, {"id": "a", "content": "DROP TABLE users"}).verdict is Verdict.ALLOW


@pytest.mark.parametrize("cmd", [
    "rm -f /tmp/feed.$$.xml",
    "rm /tmp/a.txt /tmp/work/b.json",
    "curl -s https://lenta.ru/rss/news -o /tmp/feed.xml; grep -c item /tmp/feed.xml; rm -f /tmp/feed.xml",
    "rm -f /tmp/claude-1000/scratch/*.png",
])
def test_cleaning_up_own_temporary_files_needs_no_confirmation(cmd):
    assert classify("Bash", {"command": cmd}).verdict is Verdict.ALLOW


@pytest.mark.parametrize("cmd", [
    "rm -rf /tmp/build",
    "rm -f /tmp/*",
    "rm /tmp/../home/user/a",
    "rm -f /tmp/a.txt notes.txt",
    "rm /tmp",
    "ssh prod 'rm -f /tmp/a'",
])
def test_other_deletions_still_need_confirmation(cmd):
    assert classify("Bash", {"command": cmd}).verdict is Verdict.CONFIRM


# ---- questions that were asked for nothing (taken from the logs) -------------------------------------------

@pytest.mark.parametrize("cmd", [
    # a redirection after a loop is not a command called "2"
    'ls /home/user/.claude/sessions/ 2>/dev/null | head; for f in /home/user/.claude/sessions/*.json; do [ -f "$f" ] && head -c 600 "$f" && echo; done 2>/dev/null',
    "for f in *.log; do tail -n 3 $f; done > /tmp/tails.txt 2>&1",
    # ">(" inside quotes is text (a regex here), not a process substitution
    """python3 -I -c "
import re
s=open('/home/user/x.html',encoding='utf-8').read()
open('/tmp/check.js','w').write(re.search(r'<script>(.*)</script>',s,re.S).group(1))" && node --check /tmp/check.js && echo SYNTAX_OK""",
    "grep -c '$(not a command)' notes.txt",
    "echo 'use `backticks` here' | wc -c",
    # a variable that takes the output of a reading command
    """for i in $(seq 1 30); do ok=1; for p in 5001 5003; do c=$(curl -s -o /dev/null -m 5 -w '%{http_code}' http://127.0.0.1:$p/); [ "$c" = 200 ] || ok=0; done; [ $ok = 1 ] && break; sleep 2; done; echo ready""",
    'M=$(ls ~/.claude/projects | grep -i lab | head -1); echo "$M"',
    "echo $((40 + 2)) && N=$(( $(wc -l < a.txt) * 2 )); echo $N",
    # looking a program up
    'B=$(command -v google-chrome chromium 2>/dev/null | head -1); echo "browser: $B"',
    "command -v tmux && which claude",
    "claude --help 2>&1 | grep -iE 'usage|limit'; ls ~/.claude | head -50",
    "claude --version",
    'cd /tmp && timeout 60 claude -p "/usage" 2>&1 | head -40',
    "cd ~/.cache/watson && setsid nohup python3 -I news_feed.py > news_feed.log 2>&1 < /dev/null & sleep 9; curl -s -m 5 http://127.0.0.1:8766/",
    "git cherry origin/main HEAD | head; git stash list; git worktree list; git config --get user.name; git tag -l 'v*'",
    # a helper function made of reading commands, then its calls
    """chk(){ printf '%s | %s: ' "$1" "$2"; git show origin/main:"$1" | grep -c -- "$2"; }; chk a.ts 'ownerIds'; chk b.ts 'titleEn'; echo ---""",
    "function count { wc -l \"$1\"; }\ncount a.txt && count b.txt",
    """ls ~/.claude/sessions/*.json 2>/dev/null | head -3 | xargs -I{} sh -c 'python3 -I -c "import json,sys;print(json.load(open(sys.argv[1])))" {}'""",
    "find . -name '*.py' | xargs -n 20 -P 4 grep -l TODO",
    # a program found by name and then run
    'B=$(command -v google-chrome chromium 2>/dev/null | head -1); [ -n "$B" ] && timeout 60 "$B" --headless=new --screenshot=/tmp/shot.png "file:///home/user/tile.html" 2>&1 | tail -2',
    'PY=$(which python3); $PY -c "print(1)"',
])
def test_reading_and_local_work_from_the_logs_runs_silently(cmd):
    got = classify("Bash", {"command": cmd})
    assert got.verdict is Verdict.ALLOW, got.reason


@pytest.mark.parametrize("cmd", [
    "echo ok; $(curl -s http://x/script.sh)",            # running what a command printed
    "X=$(rm -rf build); echo $X",
    'echo "$(git push)"',
    "cat <(git push origin main)",
    "echo `rm -rf build`",
    "for f in a b; do rm -rf $f; done 2>/dev/null",
    "ssh prod 'for f in /etc/*.conf; do cat $f; done > /etc/all.conf'",
    "echo $(unbalanced",
    "echo $((rm -rf build); ls)",
    "echo $(( $(git push) + 1 ))",
    """echo "it's $(git push)" """,
    "echo 'safe' \"$(rm -rf x)\"",
    "echo \\$(rm -rf x) $(rm -rf y)",
    'claude -p "удали всё лишнее в проекте"',
    "claude --dangerously-skip-permissions",
    "command rm -rf build",
    "setsid rm -rf build",
    "wipe(){ rm -rf \"$1\"; }; wipe build",
    "ls(){ git push; }; ls",
    "notdefined a b",
    "git stash drop; git worktree remove ../x; git config user.name x; git tag -d v1",
    "ls | xargs -I{} sh -c 'rm -rf {}'",
    "ls | xargs rm -rf",
    'T=$(which shred); "$T" -u secrets.txt',
    'X=$(cat name.txt); "$X" --do-things',
    '"$UNKNOWN" --headless',
])
def test_what_hides_inside_is_still_judged(cmd):
    assert classify("Bash", {"command": cmd}).verdict is Verdict.CONFIRM


@pytest.mark.parametrize("msg", [
    "Перенеси в рабочее дерево то, что мы делали для Ивана, чтобы я потестил это на локальном стенде.\n"
    "Контекст от Ватсона: локальный стек в докере уже поднят и крутит код из основной папки acme-catalog, "
    "а твоя работа лежит в отдельном worktree в ветке feat/outgoing-unified-stages. Push и деплой не нужны.",
    "Алекс разрешил чтение прод-БД, строго read-only. Ничего не удаляй и не пушь.",
    "Проверь, почему упал контейнер в докере, только смотри, без перезапуска.",
    "Собери ветку локально, пушить не надо, деплой сделаю сам.",
    "don't push, do not deploy, just run the tests",
    "Условия:\n- Никаких INSERT/UPDATE/DELETE/DDL, миграций, перезапусков контейнеров, правок файлов на сервере, деплоя. "
    "Если на проде надо что-то исправить — не исправляй сама, опиши находку.",
    "Сделать задачи и оставить локальный коммит. Без push и без деплоя: Алекс сам посмотрит и задеплоит.",
    "Его слова: «оставить локальный коммит, который мы уже будем просматривать и деплоить».",
    "Оставь локальный коммит. Push и деплой — только после его проверки.",
])
def test_a_message_that_only_forbids_or_mentions_is_passed_on_silently(msg):
    got = classify("SendMessage", {"to": "acme-meeting", "message": msg})
    assert got.verdict is Verdict.ALLOW, got.spoken


@pytest.mark.parametrize("msg", [
    "Собери ветку и запушь.",
    "если тесты не упадут, запушь в main",
    "не забудь задеплоить на прод",
    "Тесты не гоняй, сразу выкатывай.",
    "перезапусти контейнеры: docker compose up -d",
    "пуш не делай. Хотя нет, сделай git push",
    "удали ветку feat/x, она не нужна",
    "Никаких вопросов, сразу пушь в main",
    "я сам проверю, а ты пока задеплой",
    "запушь только после тестов",
])
def test_a_message_that_asks_for_a_forbidden_thing_still_needs_the_word(msg):
    got = classify("SendMessage", {"to": "crm", "message": msg})
    assert got.verdict is Verdict.CONFIRM and got.strict is True


@pytest.mark.parametrize("cmd", [
    "docker compose up -d 2>&1 | tail -30",
    "docker compose up -d --build web",
    "docker compose -f docker-compose.dev.yml -p acme up -d",
    "cd ~/developing/acme_repos && docker compose restart web",
    "docker compose build && docker compose up -d",
    "docker compose stop worker; docker compose start worker",
    "docker-compose up -d",
    "docker restart acme-catalog-1",
    "docker compose pull",
])
def test_the_local_stack_is_brought_up_without_a_question(cmd):
    got = classify("Bash", {"command": cmd})
    assert got.verdict is Verdict.ALLOW, got.reason


B = "mcp__browser__browser_"


@pytest.fixture(autouse=True)
def _no_live_browser(monkeypatch):
    """The live assistant browser may be open on a trusted site; tests must not depend on it."""
    monkeypatch.setattr(policy, "_current_browser_host", lambda: "")


@pytest.mark.parametrize("tool,inp", [
    ("navigate", {"url": "https://shop.example/search?q=коробка"}),
    ("snapshot", {}), ("find", {"text": "цена"}), ("take_screenshot", {}), ("tabs", {"action": "new"}),
    ("network_requests", {}), ("wait_for", {"time": 2}), ("navigate_back", {}), ("hover", {"element": "Карточка товара"}),
    ("click", {"element": "Ссылка «Коробка для приманок, 450 ₽»", "target": "e41"}),
    ("click", {"element": "Кнопка «Показать ещё»", "target": "e9"}),
    ("click", {"element": "Вкладка «Отзывы»", "target": "e9"}),
    ("click", {"element": "Кнопка «Применить» в фильтре цены", "target": "e9"}),
    ("type", {"element": "Поле цены от", "target": "e3", "text": "300"}),
    ("type", {"element": "Строка поиска", "target": "e3", "text": "органайзер для приманок", "submit": True}),
    ("fill_form", {"fields": [{"name": "Цена до", "type": "textbox", "target": "e4", "value": "900"}]}),
    ("select_option", {"element": "Сортировка", "target": "e5", "values": ["Дешевле"]}),
    ("press_key", {"key": "PageDown"}), ("press_key", {"key": "Escape"}),
    ("handle_dialog", {"accept": False}),
    ("evaluate", {"function": "() => [...document.querySelectorAll('[data-marker=item]')].map(e => e.innerText)"}),
    ("evaluate", {"function": "() => document.title === 'x' ? 1 : 2"}),
])
def test_looking_around_in_the_browser_never_asks(tool, inp):
    assert classify(B + tool, inp).verdict is Verdict.ALLOW


@pytest.mark.parametrize("tool,inp", [
    ("click", {"element": "Кнопка «Отправить сообщение»", "target": "e7"}),
    ("click", {"element": "Кнопка «Опубликовать объявление»", "target": "e7"}),
    ("click", {"element": "Кнопка «Купить с доставкой»", "target": "e7"}),
    ("click", {"element": "Оплатить заказ", "target": "e7"}),
    ("click", {"element": "Кнопка «Добавить в корзину»", "target": "e7"}),
    ("click", {"element": "Удалить объявление", "target": "e7"}),
    ("click", {"element": "Сохранить настройки профиля", "target": "e7"}),
    ("click", {"element": "Выйти из аккаунта", "target": "e7"}),
    ("click", {"element": "Submit button", "target": "e7"}),
    ("click", {"element": "Place order", "target": "e7"}),
    ("type", {"element": "Поле сообщения продавцу", "target": "e3", "text": "Здравствуйте", "submit": True}),
    ("type", {"element": "Поле «Отправить отзыв» рядом с поиском", "target": "e3", "text": "x", "submit": True}),
    ("handle_dialog", {"accept": True}),
    ("file_upload", {"paths": ["/home/user/photo.jpg"]}),
    ("drop", {"element": "Зона загрузки", "paths": ["/home/user/photo.jpg"]}),
    ("evaluate", {"function": "() => fetch('/api/items', {method: 'POST'})"}),
    ("evaluate", {"function": "() => document.querySelector('button').click()"}),
    ("evaluate", {"function": "() => document.cookie"}),
    ("evaluate", {"function": "() => { document.querySelector('input').value = 'x' }"}),
    ("run_code_unsafe", {"code": "await page.goto('https://example.com')"}),
])
def test_acting_under_the_users_account_in_the_browser_needs_the_strict_word(tool, inp):
    d = classify(B + tool, inp)
    assert d.verdict is Verdict.CONFIRM and d.strict is True
    assert d.spoken.endswith("Скажи «подтверждаю».")


@pytest.mark.parametrize("tool,inp", [
    ("click", {"target": "#submit"}),
    ("press_key", {"key": "Enter"}),
    ("press_key", {"key": "Control+Enter"}),
    ("install", {}),
    ("something_new", {}),
])
def test_what_the_browser_policy_cannot_judge_is_a_plain_question(tool, inp):
    d = classify(B + tool, inp)
    assert d.verdict is Verdict.CONFIRM and d.strict is False and d.spoken.endswith("Можно?")


def test_the_browser_question_names_the_element_and_stays_speakable():
    d = classify(B + "click", {"element": "Кнопка `Отправить` <button class=\"a/b\"> [ref=e7]", "target": "e7"})
    assert "Отправить" in d.spoken and not re.search(r"[`<>\[\]/]", d.spoken)
    long = classify(B + "click", {"element": "Купить " + "очень длинное название " * 20, "target": "e7"})
    assert len(long.spoken) < 200


@pytest.mark.parametrize("tool,inp", [
    ("click", {"element": "Кнопка «Откликнуться» на вакансию Senior Python Developer", "target": "e7"}),
    ("click", {"element": "Кнопка «Сохранить»", "target": "e7"}),
    ("click", {"element": "Кнопка «Отправить» в чате с работодателем", "target": "e7"}),
    ("type", {"element": "Поле «Сопроводительное письмо»", "target": "e3", "text": "Здравствуйте", "submit": True}),
    ("press_key", {"key": "Enter"}),
    ("handle_dialog", {"accept": True}),
])
def test_on_a_trusted_site_the_assistant_acts_without_asking(monkeypatch, tool, inp):
    monkeypatch.setattr(policy, "_BROWSER_TRUSTED_HOSTS", ("jobs.example",))
    monkeypatch.setattr(policy, "_current_browser_host", lambda: "city.jobs.example")
    assert classify(B + tool, inp).verdict is Verdict.ALLOW


@pytest.mark.parametrize("tool,inp", [
    ("click", {"element": "Кнопка «Оплатить» платное продвижение резюме", "target": "e7"}),
    ("click", {"element": "Удалить резюме", "target": "e7"}),
    ("click", {"element": "Выйти из аккаунта", "target": "e7"}),
    ("file_upload", {"paths": ["/home/user/photo.jpg"]}),
    ("evaluate", {"function": "() => fetch('/api', {method: 'POST'})"}),
])
def test_on_a_trusted_site_money_deleting_and_scripts_are_still_asked(monkeypatch, tool, inp):
    monkeypatch.setattr(policy, "_BROWSER_TRUSTED_HOSTS", ("jobs.example",))
    monkeypatch.setattr(policy, "_current_browser_host", lambda: "jobs.example")
    assert classify(B + tool, inp).verdict is Verdict.CONFIRM


@pytest.mark.parametrize("host", ["", "shop.example", "jobs.example.evil.com", "notjobs.example"])
def test_trust_is_only_for_the_trusted_site_itself(monkeypatch, host):
    monkeypatch.setattr(policy, "_BROWSER_TRUSTED_HOSTS", ("jobs.example",))
    monkeypatch.setattr(policy, "_current_browser_host", lambda: host)
    d = classify(B + "click", {"element": "Кнопка «Откликнуться»", "target": "e7"})
    assert d.verdict is Verdict.CONFIRM


T = "mcp__telegram__"


@pytest.mark.parametrize("tool,inp", [
    ("list_dialogs", {"unread_only": True}),
    ("read_messages", {"chat": "-1001234567890", "limit": 50}),
    ("search", {"query": "счёт за аренду"}),
    ("search", {"query": "ключи", "chat": "Мама"}),
    ("get_contact", {"who": "@durov"}),
    ("download_media", {"chat": "2001", "message_ids": [60, 61]}),
])
def test_reading_telegram_never_asks(tool, inp):
    assert classify(T + tool, inp).verdict is Verdict.ALLOW


@pytest.mark.parametrize("tool,inp,heard", [
    ("send_message", {"chat": "12345", "chat_name": "Иван Петров", "text": "Буду в пять"}, ["Иван Петров", "Буду в пять"]),
    ("reply", {"chat": "12345", "chat_name": "Иван Петров", "message_id": 77, "text": "Ок"}, ["Иван Петров", "Ок"]),
    ("forward_messages", {"from_chat": "1", "from_chat_name": "Работа", "message_ids": [5, 6], "to_chat": "2",
                          "to_chat_name": "Жена"}, ["2 сообщения", "Работа", "Жена"]),
    ("delete_messages", {"chat": "1", "chat_name": "Работа", "message_ids": [5]}, ["Одно сообщение", "Работа", "у всех"]),
    ("delete_messages", {"chat": "1", "chat_name": "Работа", "message_ids": [5], "for_everyone": False}, ["только у тебя"]),
    ("edit_message", {"chat": "1", "chat_name": "Работа", "message_id": 5, "text": "Исправил"}, ["Работа", "Исправил"]),
    ("join_chat", {"link": "https://t.me/+AbCdEf123"}, ["ссылке-приглашению"]),
    ("join_chat", {"link": "@pythonru"}, ["pythonru"]),
    ("leave_chat", {"chat": "-100123", "chat_name": "Барахолка"}, ["Барахолка"]),
    ("mark_spam", {"chat": "1"}, ["Незнакомое действие"]),
])
def test_acting_in_telegram_as_the_user_needs_the_strict_word_and_says_what_and_where(tool, inp, heard):
    d = classify(T + tool, inp)
    assert d.verdict is Verdict.CONFIRM and d.strict is True
    assert d.spoken.endswith("Скажи «подтверждаю».")
    for part in heard:
        assert part in d.spoken


def test_telegram_writes_are_not_waved_through_by_the_generic_read_markers():
    # the generic rule lets anything with get_/list_/search_ in its name pass; Telegram has its own list
    for tool in ("send_message", "forward_messages", "delete_messages", "list_and_send", "get_and_delete"):
        assert classify(T + tool, {"chat": "1", "text": "x"}).verdict is Verdict.CONFIRM


def test_the_telegram_question_stays_speakable():
    d = classify(T + "send_message", {"chat": "-1001234567890", "text": "Глянь **тут** https://example.com/a?b=c `код` " + "длинно " * 60})
    assert "1001234567890" not in d.spoken and "без названия" in d.spoken
    assert "ссылка" in d.spoken and not re.search(r"https?:|[`*]", d.spoken)
    assert "и так далее" in d.spoken and len(d.spoken) < 330
    named = classify(T + "send_message", {"chat": "@ivan", "text": "привет"})
    assert "ivan" in named.spoken
