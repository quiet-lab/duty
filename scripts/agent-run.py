#!/usr/bin/env python3
"""Запуск дочерних агентов duty в дочерних workspace herdr с событиями.
" 2>/dev/null; exec python3 -I "$0" "$@" # файл, переданный оболочке (bash файл.py), запускается python3

Команда запускает интерактивный Pi в дочернем workspace herdr, передаёт
ему короткое приглашение прочитать файл задачи и сразу возвращает
управление. Агент сам пишет отчёт, затем вызывает `finish`: команда пишет
событие в `.labs/.state/events/`, уведомляет пользователя и доставляет
событие родительскому агенту, когда тот свободен; по `--close` закрывает
workspace. Ожидания завершения в команде start нет.

Команды:
  start <имя> --model <модель> [--task <файл>] [--report <файл>]
        [--role <роль>] [--thinking <уровень>] [--cwd <каталог>]
        [--parent <workspace>] [--symbol <символ>] [--start-timeout-ms <мс>]
        [--no-supervise]
  finish <имя> [--status succeeded|failed|blocked] [--report <файл>]
        [--summary <текст>] [--close]
  supervise <имя> [--nudges <число>] [--quantum-ms <мс>]
        [--nudge-timeout-ms <мс>]
  events [--parent <workspace>] [--all] [--json] [--ack <имя>]
  list [--json]
  close <имя>
  deliver <имя> [--timeout-ms <мс>]
  deliver --pending [--parent <workspace>] [--timeout-ms <мс>]

Состояние: `<корень>/.labs/.state/{agents,events}/`; отчёт по умолчанию —
`<корень>/.labs/reports/<имя>/report.md`. Корень состояния можно задать
переменной окружения `AGENT_RUN_ROOT` (изоляция фальшивых прогонов).

Доставка события родителю: сначала read-only probe `agent.prompt_status` по
сокету Herdr (`scripts/herdr_prompt.py`); структурная ветка кладёт запись в
durable outbox (`agent.prompt` с `queue: true`, идемпотентно по
`(pane_id, delivery_id)`), legacy-ветка — один `herdr agent prompt` после
проверки guard/`blocked`. Откат на legacy после начала структурной доставки
запрещён (sticky-флаг `structured_attempted` в файле события).

Надзор за остановкой без `finish`: `start` запускает отдельного сторожа
`supervise <имя>`. Сторож ждёт события состояния агента (`herdr agent wait`)
и, если агент остановился (`idle`/`done`) без события `finish` и без
незавершённых дочерних агентов, подталкивает его один раз; после
исчерпания подталкиваний или при исчезновении агента пишет видимое
событие (`failed`) и уведомляет пользователя. Ожидание — событийное,
квант вызова задаёт только технический предел блокирующего вызова.
"""

import argparse
import contextlib
import fcntl
import importlib.util
import json
import os
import re
import subprocess
import sys
import time
import uuid
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "dutylib", Path(__file__).with_name("dutylib.py")
)
dutylib = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(dutylib)

_hp_spec = importlib.util.spec_from_file_location(
    "herdr_prompt", Path(__file__).with_name("herdr_prompt.py")
)
herdr_prompt = importlib.util.module_from_spec(_hp_spec)
_hp_spec.loader.exec_module(herdr_prompt)

NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
SCRIPT = Path(__file__).resolve()
DEFAULT_SYMBOLS = ["🐋", "🐙", "🐚", "🐟", "🐠", "🐡", "🐬", "🐳", "🦀", "🦈", "🦐", "🦞", "🦭", "🪼", "🫍"]
FINAL_STATUSES = {"succeeded", "failed", "blocked", "closed"}
AGENT_STATES = ("idle", "working", "blocked", "done", "unknown")
SETTLED_STATES = ("idle", "done", "blocked", "unknown")
NUDGE_TEXT = (
    "Оснастка duty: ход остановлен без finish, а задача не завершена. "
    "Если работа закончена — запиши отчёт и вызови finish; "
    "если не закончена — продолжай работу."
)

# --- доставка событий (§7.2–7.5 final.md) -----------------------------------

#: Состояния доставки события.
DELIVERY_STATES = (
    "pending",
    "queued",
    "inflight",
    "in_memory",
    "persisted",
    "submitted_unconfirmed",
    "needs_manual",
)

#: Состояния, которые владелец повтора имеет право двигать дальше. Всё
#: остальное (`persisted`, `submitted_unconfirmed`, `needs_manual`) не
#: пересылается автоматически никогда.
AUTO_STATES = ("pending", "queued", "inflight", "in_memory")

#: Терминальные состояния доставки: серверный статус достигнут
#: (`persisted`), исход не подтверждается (`submitted_unconfirmed`) либо
#: нужен человек (`needs_manual`). Управление доставкой и зеркалирование
#: статуса останавливаются на них, но не на `acknowledged_at`.
SETTLED_DELIVERY_STATES = ("persisted", "submitted_unconfirmed", "needs_manual")

#: Поля доставки, которые `emit_event` обязан сохранить при перезаписи
#: файла события (второй `delivery_id`, сброс sticky-флага и «оживление»
#: `needs_manual`/`submitted_unconfirmed`/`persisted` недопустимы).
PRESERVED_EVENT_FIELDS = (
    "delivery_id",
    "delivery_body",
    "structured_attempted",
    "delivery_state",
    "delivery_quality",
    "delivery_error",
    "deferred_reason",
    "queued_at",
    "inflight_at",
    "persisted_at",
    "submitted_at",
    "delivered_at",
    "delivered_to",
    "acknowledged_at",
    "operator_notified_at",
)

#: Срок сокетных вызовов доставки (probe/enqueue) и короткой синхронизации
#: в `events`/`list`.
DELIVER_SOCKET_TIMEOUT_S = 5.0
SYNC_SOCKET_TIMEOUT_S = herdr_prompt.PROBE_TIMEOUT_S

#: Таймаут серверного ожидания `herdr agent prompt` в legacy-ветке.
LEGACY_PROMPT_TIMEOUT_S = 30

#: Предел однострочного legacy-текста (Pi сворачивает длинный ввод в
#: плейсхолдер `[paste #N]`).
LEGACY_BODY_LIMIT = 880

#: Отказы legacy-отправки, после которых байт в PTY точно не записано.
LEGACY_DEFER_CODES = ("agent_blocked", "input_guard_active")


def project_root() -> Path:
    override = os.environ.get("AGENT_RUN_ROOT")
    if override:
        return Path(override).resolve()
    try:
        cfg = dutylib.config()
        return Path(cfg.base or cfg.root or Path.cwd())
    except Exception:
        return Path.cwd()


def state_dir() -> Path:
    return project_root() / ".labs" / ".state"


def agents_dir() -> Path:
    return state_dir() / "agents"


def events_dir() -> Path:
    return state_dir() / "events"


def atomic_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def read_json(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return None


def now_utc() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def event_path_for(name: str) -> Path:
    return events_dir() / f"{name}.json"


def is_final(event: dict) -> bool:
    """Финально ли событие для **управления** доставкой.

    После `delivered_at`/`acknowledged_at` событие больше не «drivable»: его
    не пересылают, не откладывают, не снабжают `delivery_error`. Для
    structured доставки `delivered_at` появляется только при
    подтверждённом `persisted`, поэтому `queued`/`inflight`/`in_memory` не
    финальны, и владелец повтора следит за ними до `persisted`, не
    пересылая заново.

    Это **не** останавливает зеркалирование статуса (`is_settled`): файл
    события обязан догонять сервер и после ack.
    """
    return bool(event.get("acknowledged_at") or event.get("delivered_at"))


def is_settled(event: dict) -> bool:
    """Доставка уже в терминальном состоянии — зеркалировать нечего.

    В отличие от `is_final`, `acknowledged_at` здесь не учитывается:
    подтверждение модели не отменяет догоняющую синхронизацию
    `delivery_state`/`delivered_at` по записи outbox. `delivered_at` учтён
    на случай старых файлов без поля `delivery_state`.
    """
    return bool(event.get("delivered_at")) or event.get("delivery_state") in SETTLED_DELIVERY_STATES


def is_drivable(event: dict) -> bool:
    """Можно ли владельцу повтора трогать событие.

    Явные состояния `persisted`/`submitted_unconfirmed`/`needs_manual` не
    пересылаются никогда. Legacy-совместимость: только для старых событий,
    у которых поля `delivery_state` в JSON вообще нет.
    """
    if event.get("acknowledged_at"):
        return False
    state = event.get("delivery_state")
    if state is None:
        return event.get("delivered_at") is None
    return state in AUTO_STATES


def parent_safe_key(parent) -> str:
    """Безопасное имя файла лока из идентификатора родителя."""
    return re.sub(r"[^A-Za-z0-9_.-]", "_", str(parent)) or "unknown"


def parent_lock_path(parent) -> Path:
    """Per-parent лок доставки; глобальный `events/.deliver.lock` не используется."""
    return events_dir() / f".deliver-{parent_safe_key(parent)}.lock"


@contextlib.contextmanager
def parent_lock(parent, *, blocking: bool):
    """Лок доставки одного родителя.

    `blocking=True` — ждать (detached-воркер и ручной `deliver <имя>`);
    `blocking=False` — занято, значит выйти немедленно (проходы
    `reconcile` из `supervise_loop`, `events`/`list`, detached-воркера и
    `deliver --pending`).
    """
    path = parent_lock_path(parent)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(path, "a", encoding="utf-8")
    try:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        try:
            yield True
        finally:
            with contextlib.suppress(OSError):
                fcntl.flock(handle, fcntl.LOCK_UN)
    finally:
        handle.close()


def canonical_body(event: dict, event_path: Path) -> str:
    """Детерминированный текст события для модели (чистая функция полей).

    Зависит только от сохранённых полей события (`name`, статус, `report`,
    `summary`, полный `delivery_id`, путь к файлу события) — ни `time.now()`,
    ни `uuid`, ни `random` внутри текста нет, поэтому повторный enqueue
    даёт побайтово то же тело и не попадает в `delivery_conflict`.
    """
    name = str(event.get("name") or "")
    summary = str(event.get("summary") or "").strip()
    lines = [
        "[автоматическое сообщение от дочернего агента / системы duty — не ввод пользователя]",
        f"Событие duty: агент {name} завершился ({event.get('status')}).",
        f"Отчёт: {event.get('report') or ''}",
        f"Сводка: {summary}" if summary else "Сводка: (пусто)",
        f"Полный текст события: {event_path}",
        f"delivery_id: {event.get('delivery_id') or ''}",
        f"Подтвердить получение: python3 -I {SCRIPT} events --ack {name}",
    ]
    return "\n".join(lines)


def legacy_body(event: dict, event_path: Path) -> str:
    """Однострочный текст legacy-ветки (< 900 символов, без переводов строк)."""
    name = str(event.get("name") or "")
    tail = f" Полный текст: {event_path}."
    text = (
        "[автоматическое сообщение duty, не ввод пользователя] "
        f"Событие duty: агент {name} завершился ({event.get('status')}). "
        f"Отчёт: {event.get('report') or ''}. "
        f"Сводка: {event.get('summary') or ''}."
        f"{tail} "
        f"Подтвердить: python3 -I {SCRIPT} events --ack {name}"
    )
    text = re.sub(r"[\x00-\x1f\x7f]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > LEGACY_BODY_LIMIT:
        keep = max(0, LEGACY_BODY_LIMIT - len(tail) - 1)
        text = text[:keep].rstrip() + "…" + tail
    if len(text) >= 900:  # страховка на сверхдлинный путь
        text = text[:899]
    return text


def ensure_delivery_identity(event: dict, event_path: Path) -> dict:
    """Присвоить `delivery_id`/`delivery_body` и сохранить до любого RPC."""
    changed = False
    if not event.get("delivery_id"):
        event["delivery_id"] = str(uuid.uuid4())
        changed = True
    if not event.get("delivery_body"):
        event["delivery_body"] = canonical_body(event, event_path)
        changed = True
    if changed:
        atomic_json(event_path, event)
    return event


def herdr(args: list[str], *, timeout: int = 30) -> subprocess.CompletedProcess:
    return subprocess.run(["herdr", *args], capture_output=True, text=True, timeout=timeout)


def herdr_json(args: list[str], *, timeout: int = 30):
    out = herdr(args, timeout=timeout)
    if out.returncode != 0:
        raise RuntimeError((out.stderr or out.stdout).strip() or f"herdr {' '.join(args)}: код {out.returncode}")
    try:
        return json.loads(out.stdout)
    except json.JSONDecodeError as error:
        raise RuntimeError(f"herdr вернул не JSON: {error}") from error


def used_symbols() -> set[str]:
    data = herdr_json(["workspace", "list"])
    used = set()
    for ws in data.get("result", {}).get("workspaces", []):
        symbol = (ws.get("tokens") or {}).get("symbol")
        if symbol:
            used.add(symbol)
    return used


def pick_symbol(cfg_symbols: list | None) -> str | None:
    candidates = cfg_symbols or DEFAULT_SYMBOLS
    used = used_symbols()
    for symbol in candidates:
        if isinstance(symbol, str) and len(symbol) == 1 and symbol not in used:
            return symbol
    return None


def config_symbols() -> list:
    try:
        cfg = dutylib.config()
        value = cfg.get("symbols.tasks")
        return value if isinstance(value, list) else []
    except Exception:
        return []


def report_default(name: str) -> Path:
    return project_root() / ".labs" / "reports" / name / "report.md"


def spawn_detached(args: list[str]) -> None:
    subprocess.Popen(
        args,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        close_fds=True,
    )


def child_prompt(name: str, role: str, task: Path, report: Path) -> str:
    return (
        f"Ты — дочерний агент duty «{name}» (роль: {role}).\n"
        f"Прочитай файл задачи целиком: {task}\n"
        f"Рабочий каталог: {project_root()}\n"
        f"Отчёт запиши в: {report}\n"
        "В конце запиши отчёт и выполни (finish — только в конце задачи, не для завершения хода):\n"
        f"python3 -I {SCRIPT} finish {name} --status succeeded --summary '<кратко>' --close\n"
        "При неудаче — --status failed. Не жди других агентов блокирующим опросом; "
        "чтобы просто завершить ход, ответь текстом без finish.\n"
        "Координатор запускает подзадачи:\n"
        f"python3 -I {SCRIPT} start <имя> --model <модель> --task <файл> --role <роль> --report <отчёт> --parent \"$HERDR_WORKSPACE_ID\"\n"
        "События о завершении подзадач придут сообщением; опрашивать и блокироваться не нужно."
    )


def launch_blocked_reason(pane: str) -> str | None:
    """Причина не отправлять стартовый промпт сейчас (`None` — можно слать).

    Активный guard (`pane.input_guard.status`) или `agent_status == "blocked"`
    означают открытый диалог/защищённую панель: промпт не отправляется и
    сохраняется в `pending_prompt`.
    """
    guard = None
    if socket_configured():
        try:
            guard = herdr_prompt.guard_status(pane, timeout_s=DELIVER_SOCKET_TIMEOUT_S)
        except (herdr_prompt.HerdrTransportError, herdr_prompt.HerdrRpcError):
            guard = None
    if herdr_prompt.guard_active(guard):
        return "input_guard_active"
    info = agent_state(pane) or {}
    if info.get("agent_status") == "blocked":
        return "agent_blocked"
    return None


def cmd_start(args) -> int:
    name = args.name
    if not NAME_RE.match(name):
        raise SystemExit("недопустимое имя агента: [a-z][a-z0-9_-]{0,31}")
    if not os.environ.get("HERDR_ENV") == "1":
        raise SystemExit("agent-run: запуск только внутри herdr (HERDR_ENV=1)")
    parent = args.parent or os.environ.get("HERDR_WORKSPACE_ID")
    if not parent:
        raise SystemExit("agent-run: не задан родительский workspace (--parent или HERDR_WORKSPACE_ID)")
    cwd = Path(args.cwd).resolve() if args.cwd else project_root()
    task = Path(args.task).resolve() if args.task else None
    if task is None or not task.is_file():
        raise SystemExit("agent-run: нужен существующий файл задачи --task")
    report = Path(args.report).resolve() if args.report else report_default(name)
    report.parent.mkdir(parents=True, exist_ok=True)
    record_path = agents_dir() / f"{name}.json"
    if record_path.exists():
        raise SystemExit(f"agent-run: агент {name!r} уже зарегистрирован ({record_path})")

    model = args.model
    thinking = args.thinking
    role = args.role
    cfg_symbols = config_symbols()
    symbol = args.symbol or pick_symbol(cfg_symbols)
    label = f"{symbol} {name} · {model}" if symbol else f"{name} · {model}"
    created = herdr_json([
        "workspace", "create",
        "--cwd", str(cwd),
        "--label", label,
        "--parent", parent,
        "--no-focus",
    ])
    ws = created["result"]["workspace"]
    pane = created["result"]["root_pane"]["pane_id"]
    ws_id = ws["workspace_id"]
    if not symbol:
        token_symbol = (ws.get("tokens") or {}).get("symbol")
        if token_symbol:
            symbol = token_symbol
            label = f"{symbol} {name} · {model}"
            herdr(["workspace", "rename", ws_id, "--label", label], timeout=10)
    if symbol:
        herdr(["workspace", "report-metadata", ws_id, "--source", "duty", "--token", f"symbol={symbol}"], timeout=10)

    record = None
    try:
        started = herdr([
            "agent", "start", name,
            "--kind", "pi",
            "--pane", pane,
            "--timeout", str(args.start_timeout_ms),
            "--", "--model", model, "--thinking", thinking, "--name", name,
            "--approve", "--no-context-files",
        ], timeout=max(30, args.start_timeout_ms // 1000 + 15))
        if started.returncode != 0:
            raise RuntimeError((started.stderr or started.stdout).strip() or "herdr agent start завершился ошибкой")
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        record = {
            "name": name,
            "role": role,
            "model": model,
            "thinking": thinking,
            "task": str(task),
            "report": str(report),
            "cwd": str(cwd),
            "parent": parent,
            "workspace": ws_id,
            "pane": pane,
            "symbol": symbol,
            "label": label,
            "status": "launching",
            "created_at": now,
        }
        atomic_json(record_path, record)
        wait_seconds = max(10, args.start_timeout_ms // 1000 + 10)
        ready = False
        for _ in range(wait_seconds):
            listed = herdr_json(["agent", "list"])
            agent = next((item for item in listed.get("result", {}).get("agents", []) if item.get("name") == name), None)
            if agent and agent.get("interactive_ready"):
                ready = True
                break
            time.sleep(1)
        if not ready:
            raise RuntimeError(f"агент {name!r} не стал interactive_ready за {wait_seconds}с")
        prompt = child_prompt(name, role, task, report)
        # Перед отправкой: активный guard или blocked — не слать промпт, не
        # слать ctrl+c и не закрывать workspace; промпт целиком сохраняется
        # в `pending_prompt` и доставляется владельцем повтора.
        blocked_reason = launch_blocked_reason(pane)
        if blocked_reason is None:
            sent = herdr(["pane", "send-text", pane, prompt], timeout=30)
            if sent.returncode != 0:
                code, _ = herdr_prompt.cli_error_code(sent.stderr, sent.stdout)
                if code == "input_guard_active":
                    blocked_reason = "input_guard_active"
                else:
                    raise RuntimeError((sent.stderr or sent.stdout).strip() or "herdr pane send-text завершился ошибкой")
        if blocked_reason is None:
            time.sleep(3)
            screen_result = herdr(["pane", "read", pane], timeout=30)
            if screen_result.returncode != 0:
                raise RuntimeError((screen_result.stderr or screen_result.stdout).strip() or "herdr pane read завершился ошибкой")
            screen = screen_result.stdout
            first_line = prompt.splitlines()[0]
            last_line = prompt.strip().splitlines()[-1]
            problems = []
            if first_line not in screen:
                problems.append("нет первой строки промпта")
            if last_line not in screen:
                problems.append("нет последней строки промпта")
            if "[paste #" in screen:
                problems.append("промпт свёрнут в плейсхолдер [paste #...]")
            if problems:
                raise RuntimeError("промпт не отображён на экране: " + "; ".join(problems))
            submitted = herdr(["pane", "send-keys", pane, "enter"], timeout=30)
            if submitted.returncode != 0:
                code, _ = herdr_prompt.cli_error_code(submitted.stderr, submitted.stdout)
                if code == "input_guard_active":
                    blocked_reason = "input_guard_active"
                else:
                    raise RuntimeError(
                        (submitted.stderr or submitted.stdout).strip() or "herdr pane send-keys enter завершился ошибкой"
                    )
        if blocked_reason is not None:
            record["status"] = "launch_blocked"
            record["pending_prompt"] = prompt
            record["pending_prompt_state"] = "pending"
            record["pending_prompt_reason"] = blocked_reason
            atomic_json(record_path, record)
            print(
                f"name={name}\nworkspace={ws_id}\npane={pane}\nlabel={label}\nreport={report}\n"
                f"status=launch_blocked\nreason={blocked_reason}\n"
                f"event={events_dir() / (name + '.json')}"
            )
            # Владелец повтора для `pending_prompt` — сторож: его проход
            # reconcile доставит промпт, когда guard снимется и агент станет
            # idle. Подталкивание при неотправленном промпте сторож не делает.
            if not args.no_supervise:
                spawn_detached([sys.executable, "-I", str(SCRIPT), "supervise", name])
            return 0
        record["status"] = "working"
        atomic_json(record_path, record)
        if not args.no_supervise:
            spawn_detached([sys.executable, "-I", str(SCRIPT), "supervise", name])
    except Exception as error:
        if record is not None:
            record["status"] = "launch_failed"
            record["error"] = str(error)
            atomic_json(record_path, record)
            try:
                herdr(["pane", "send-keys", pane, "ctrl+c"], timeout=10)
            except Exception:
                pass
        close_workspace(ws_id)
        raise SystemExit(f"agent-run: {error}") from error

    print(f"name={name}\nworkspace={ws_id}\npane={pane}\nlabel={label}\nreport={report}\nevent={events_dir() / (name + '.json')}")
    return 0


def close_workspace(ws_id: str) -> None:
    try:
        herdr(["workspace", "close", ws_id], timeout=10)
    except Exception:
        pass


def parent_agent_pane(parent_ws: str) -> str | None:
    try:
        data = herdr_json(["agent", "list"])
    except Exception:
        return None
    candidates = []
    for agent in data.get("result", {}).get("agents", []):
        if agent.get("workspace_id") != parent_ws:
            continue
        pane = agent.get("pane_id")
        if pane:
            candidates.append((agent.get("agent") != "pi", pane))
    if not candidates:
        return None
    candidates.sort()
    return candidates[0][1]


def emit_event(
    record: dict,
    status: str,
    summary: str,
    report: str,
    *,
    extra: dict | None = None,
    only_if_absent: bool = False,
) -> dict | None:
    """Записать событие завершения, обновить запись, запустить доставку.

    `only_if_absent=True` — не затирать уже записанное событие (сторож
    уступает настоящему `finish`).
    """
    name = record.get("name")
    record_path = agents_dir() / f"{name}.json"
    event_path = events_dir() / f"{name}.json"
    events_dir().mkdir(parents=True, exist_ok=True)
    # Замок записи события: событие — ресурс, который нельзя размножить;
    # пишут его двое (`finish` и сторож `supervise`). Освобождается при
    # выходе из блока; устранить можно, когда писатель останется один.
    with open(events_dir() / ".event.lock", "a", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        old = read_json(event_path) or {}
        if only_if_absent and old:
            return None
        now = now_utc()
        event = {
            "name": name,
            "status": status,
            "summary": summary or "",
            "report": report,
            "parent": record.get("parent"),
            "workspace": record.get("workspace"),
            "model": record.get("model"),
            "role": record.get("role"),
            "finished_at": now,
        }
        # Поля доставки сохраняются при любой перезаписи: второй
        # `delivery_id`, сброс sticky-флага `structured_attempted` и
        # «оживление» `needs_manual`/`submitted_unconfirmed`/`persisted`
        # недопустимы.
        for field in PRESERVED_EVENT_FIELDS:
            if field in old and old[field] is not None:
                event[field] = old[field]
        if not event.get("delivery_id"):
            event["delivery_id"] = str(uuid.uuid4())
        if not event.get("delivery_state"):
            event["delivery_state"] = "pending"
        if not event.get("delivery_body"):
            event["delivery_body"] = canonical_body(event, event_path)
        if event.get("delivery_state") == "pending":
            event["delivered_at"] = None
        if extra:
            event.update(extra)
        # Файл события с `delivery_id` на диске гарантированно раньше
        # старта фонового доставщика и любого RPC.
        atomic_json(event_path, event)
        current = read_json(record_path) or record
        current["status"] = status
        current["report"] = report
        current["finished_at"] = now
        if extra:
            current.update(extra)
        atomic_json(record_path, current)
        record = current
    if not is_final(event) and event.get("delivery_state") == "pending":
        spawn_detached([sys.executable, "-I", str(SCRIPT), "deliver", name, "--sweep"])
    try:
        symbol = record.get("symbol") or ""
        herdr(["notification", "show", f"{symbol} {name}: {status}".strip(), "--body", summary or report, "--sound", "done"], timeout=5)
    except Exception:
        pass
    return event


def cmd_finish(args) -> int:
    name = args.name
    record_path = agents_dir() / f"{name}.json"
    record = read_json(record_path)
    if record is None:
        raise SystemExit(f"agent-run: запись запуска {name!r} не найдена")
    report = str(Path(args.report).resolve()) if args.report else record.get("report", "")
    event = emit_event(record, args.status, args.summary or "", report)
    if args.close and record.get("workspace"):
        spawn_detached(["herdr", "workspace", "close", str(record["workspace"])])
    print(f"event={events_dir() / (name + '.json')}\nreport={report}\nname={name}\nstatus={event['status'] if event else args.status}")
    return 0


def supervise_log(name: str, message: str) -> None:
    try:
        path = agents_dir() / f"{name}.supervise.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        with open(path, "a", encoding="utf-8") as log:
            log.write(f"{stamp}\t{message}\n")
    except Exception:
        pass


def agent_state(pane: str) -> dict | None:
    try:
        data = herdr_json(["agent", "get", pane], timeout=15)
    except Exception:
        return None
    info = data.get("result", {}).get("agent") or data.get("result", {}) or {}
    return info if info.get("agent_status") else None


def agent_present(name: str) -> bool:
    try:
        listed = herdr_json(["agent", "list"], timeout=15)
    except Exception:
        return False
    return any(item.get("name") == name for item in listed.get("result", {}).get("agents", []))


def supervise_finished(name: str) -> bool:
    if read_json(events_dir() / f"{name}.json") is not None:
        return True
    record = read_json(agents_dir() / f"{name}.json") or {}
    return record.get("status") in FINAL_STATUSES


def pending_children(workspace: str, self_name: str) -> list[str]:
    """Дочерние агенты, из-за которых остановка без `finish` законна."""
    pending: list[str] = []
    if not workspace or not agents_dir().is_dir():
        return pending
    for path in sorted(agents_dir().glob("*.json")):
        record = read_json(path)
        if not record or record.get("name") == self_name:
            continue
        if record.get("parent") != workspace:
            continue
        if record.get("status") in FINAL_STATUSES:
            continue
        event = read_json(events_dir() / f"{record.get('name')}.json")
        if event is None or not event.get("acknowledged_at"):
            pending.append(str(record.get("name")))
    return pending


def nudge_child(pane: str, timeout_ms: int) -> tuple[str, str]:
    """Подталкивание одним `herdr agent prompt`; `(состояние, текст)`.

    Состояния: `sent` — принято агентом; `deferred` — ребёнок ждёт
    пользователя (активный guard или `blocked`) либо сокет недоступен —
    байт не отправлено, ошибкой не является и не эскалируется;
    `problem` — настоящая неудача. Nudge никогда не ставится в outbox.
    """
    guard = None
    if socket_configured():
        try:
            guard = herdr_prompt.guard_status(pane, timeout_s=DELIVER_SOCKET_TIMEOUT_S)
        except herdr_prompt.HerdrTransportError as error:
            return "deferred", f"сокет Herdr недоступен: {error}"
        except herdr_prompt.HerdrRpcError:
            guard = None
    info = agent_state(pane) or {}
    status = info.get("agent_status")
    if herdr_prompt.guard_active(guard) or status == "blocked":
        return "deferred", "ребёнок ждёт пользователя (активный guard или blocked)"
    if not status or status == "unknown":
        return "deferred", "состояние ребёнка неизвестно"
    try:
        sent = herdr(
            [
                "agent", "prompt", pane, NUDGE_TEXT,
                "--wait", "--until", "working", "--until", "blocked",
                "--timeout", str(timeout_ms),
            ],
            timeout=max(40, timeout_ms // 1000 + 15),
        )
    except Exception as error:  # noqa: BLE001 — настоящая неудача вызова
        return "problem", str(error)
    if sent.returncode == 0:
        return "sent", ""
    code, message = herdr_prompt.cli_error_code(sent.stderr, sent.stdout)
    if code in LEGACY_DEFER_CODES:
        return "deferred", f"{code}: {message}"
    if code == "input_guard_cancelled_inflight":
        # Гейт закрылся во время посылки: ребёнок ждёт пользователя. Это не
        # сбой агента — эскалации в `failed` быть не должно; повтора здесь
        # нет (текст мог частично остаться в редакторе).
        return "deferred", f"{code}: {message}"
    return "problem", f"agent prompt код {sent.returncode}: {message}"


def supervise_escalate(name: str, record: dict, status: str, reason: str, stalls: int, info: dict | None) -> int:
    """Записать видимое событие вместо молчаливой остановки."""
    pane = str(record.get("pane") or "")
    diagnostics: dict = {"reason": reason, "nudges": stalls, "by": "supervise"}
    if info:
        diagnostics["agent_status"] = info.get("agent_status")
        diagnostics["state_change_seq"] = info.get("state_change_seq")
    try:
        explained = herdr(["agent", "explain", pane, "--json"], timeout=15)
        if explained.returncode == 0:
            diagnostics["explain"] = json.loads(explained.stdout)
    except Exception:
        pass
    try:
        screen = herdr(["pane", "read", pane], timeout=15)
        if screen.returncode == 0:
            diagnostics["screen_tail"] = screen.stdout[-800:]
    except Exception:
        pass
    summary = f"оснастка duty: агент {name} остановился без finish ({reason}); подталкиваний: {stalls}"
    written = emit_event(
        record,
        status,
        summary,
        str(record.get("report") or ""),
        extra={"supervision": diagnostics},
        only_if_absent=True,
    )
    supervise_log(name, f"событие {status}: {reason}" if written else "настоящее событие уже записано — сторож не вмешался")
    return 0


def supervise_loop(name: str, args) -> int:
    """Сторож остановки без `finish`.

    Состояние берётся из событий herdr (`herdr agent wait` — блокирующий
    вызов до смены состояния). `--quantum-ms` — только технический предел
    блокирующего вызова: после него ожидание того же события продолжается,
    состояние перечитывается заново, поэтому быстрые переходы не теряются.
    Таймер рабочий шаг не запускает.
    """
    stalls = 0
    current: str | None = None
    noted: tuple | None = None
    while True:
        if supervise_finished(name):
            supervise_log(name, "событие finish есть — сторож завершён")
            return 0
        record = read_json(agents_dir() / f"{name}.json") or {}
        pane = str(record.get("pane") or "")
        if not pane:
            return 1
        # Неблокирующий проход владельца повтора: доставка событий и
        # сохранённых `pending_prompt` этого родителя под LOCK_NB.
        try:
            reconcile_and_drive_deliveries(parent_filter=str(record.get("parent") or "") or None)
        except Exception as error:
            supervise_log(name, f"reconcile: {error}")
        until = list(SETTLED_STATES) if current is None else [state for state in AGENT_STATES if state != current]
        wait_args = ["agent", "wait", pane]
        for state in until:
            wait_args += ["--until", state]
        wait_args += ["--timeout", str(args.quantum_ms)]
        try:
            herdr(wait_args, timeout=max(30, args.quantum_ms // 1000 + 30))
        except Exception as error:
            supervise_log(name, f"agent wait: {error}")
        if supervise_finished(name):
            supervise_log(name, "событие finish есть — сторож завершён")
            return 0
        info = agent_state(pane)
        if info is None:
            if agent_present(name):
                # Состояние не читается, но агент жив: ждём смены состояния.
                current = "unknown"
                supervise_log(name, "agent get не дал состояния, агент в списке — ожидание продолжается")
                continue
            return supervise_escalate(name, record, "failed", "агент исчез из herdr без finish", stalls, None)
        status = info.get("agent_status")
        current = status
        if record.get("pending_prompt"):
            # Стартовый промпт ещё не доставлен: подталкивать нельзя — вместо
            # задачи ребёнок получил бы служебный текст. Доставку ведёт
            # владелец повтора в начале цикла (`drive_pending_prompts`).
            supervise_log(name, "стартовый промпт ещё не доставлен — подталкивание не выполняется")
            continue
        if status in ("idle", "done"):
            pending = pending_children(str(record.get("workspace") or ""), name)
            if pending:
                supervise_log(name, f"остановка законна: ждём дочерних агентов {pending}")
                continue
            if stalls >= args.nudges:
                return supervise_escalate(
                    name, record, "failed", f"остановлен без finish после {stalls} подталкиваний", stalls, info
                )
            try:
                outcome, detail = nudge_child(pane, args.nudge_timeout_ms)
            except Exception as error:
                outcome, detail = "problem", str(error)
            if outcome == "deferred":
                # Ребёнок ждёт пользователя: не неудача, не эскалация, статус
                # ребёнка не меняется, подталкивание не расходуется.
                supervise_log(name, f"подталкивание отложено: {detail}")
                continue
            if outcome == "problem":
                return supervise_escalate(name, record, "failed", f"подталкивание не удалось: {detail}", stalls, info)
            stalls += 1
            current = None
            supervise_log(name, f"подталкивание {stalls} принято агентом")
            continue
        if status in ("blocked", "unknown"):
            key = (status, info.get("state_change_seq"))
            if key != noted:
                noted = key
                reason = "агент ждёт диалог" if status == "blocked" else "состояние агента не классифицировано"
                supervise_log(name, f"{status}: {reason}")
                try:
                    herdr(
                        ["notification", "show", f"{name}: {status}", "--body", f"{reason}; finish не вызван"],
                        timeout=5,
                    )
                except Exception:
                    pass
            continue
        # working: ждём следующего события состояния


def cmd_supervise(args) -> int:
    name = args.name
    if read_json(agents_dir() / f"{name}.json") is None:
        return 1
    lock_path = agents_dir() / f".{name}.supervise.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "a", encoding="utf-8") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return 0  # второй сторож тому же агенту не нужен
        return supervise_loop(name, args)


def reload_or(path: Path, event: dict) -> dict:
    """Свежая копия события (чтобы не затереть параллельную запись `--ack`)."""
    current = read_json(path)
    return current if current is not None else dict(event or {})


def save_delivery_error(path: Path, event: dict, message: str) -> int:
    """Записать диагностический текст последней ошибки доставки."""
    current = reload_or(path, event)
    if is_final(current):
        return 0
    current["delivery_error"] = message
    atomic_json(path, current)
    return 1


def defer_event(path: Path, event: dict, reason: str, error_text: str | None = None, *, pending: bool = False) -> int:
    """Отложить доставку: событие остаётся `pending` (или в текущем статусе outbox).

    `pending=True` — вернуть именно `pending` (ошибка enqueue: запись в
    outbox не подтверждена, повтор будет только структурным).
    """
    current = reload_or(path, event)
    if is_final(current) or is_settled(current):
        return 0
    if pending or current.get("delivery_state") not in ("queued", "inflight", "in_memory"):
        current["delivery_state"] = "pending"
        current["delivered_at"] = None
    current["deferred_reason"] = reason
    if error_text:
        current["delivery_error"] = error_text
    else:
        current.pop("delivery_error", None)
    atomic_json(path, current)
    return 1


def mark_needs_manual(path: Path, event: dict, message: str) -> int:
    """Неоднозначный исход: автоматических повторов больше не будет."""
    current = reload_or(path, event)
    if is_final(current) or is_settled(current):
        return 0
    current["delivery_state"] = "needs_manual"
    current["delivery_error"] = f"{message}; полный текст: {path}"
    current.pop("deferred_reason", None)
    if not current.get("operator_notified_at"):
        try:
            herdr(
                [
                    "notification", "show",
                    f"duty: событие {current.get('name')} требует ручной проверки",
                    "--body", f"{message}; полный текст: {path}",
                ],
                timeout=5,
            )
        except Exception:
            pass
        current["operator_notified_at"] = now_utc()
    atomic_json(path, current)
    return 1


def apply_structured_status(path: Path, event: dict, status: str, pane: str | None = None) -> int:
    """Зеркалировать статус записи outbox в файл события.

    `delivered_at` ставится только при подтверждённом `persisted`.
    Останавливает только терминальное состояние доставки (`is_settled`):
    `acknowledged_at` зеркалирование не останавливает — после ack файл
    продолжает догонять сервер. Отправок здесь нет, поэтому дубль
    невозможен.
    """
    current = reload_or(path, event)
    if is_settled(current):
        return 0
    if status == "persisted":
        current["delivery_state"] = "persisted"
        if not current.get("persisted_at"):
            current["persisted_at"] = now_utc()
        if not current.get("delivered_at"):
            current["delivered_at"] = now_utc()
        if pane:
            current["delivered_to"] = pane
        current["delivery_quality"] = "persisted_session_entry"
        current.pop("delivery_error", None)
        current.pop("deferred_reason", None)
        atomic_json(path, current)
        return 0
    if status in ("queued", "inflight", "in_memory"):
        current["delivery_state"] = status
        if not current.get("queued_at"):
            current["queued_at"] = now_utc()
        if status == "inflight" and not current.get("inflight_at"):
            current["inflight_at"] = now_utc()
        current.pop("delivery_error", None)
        current.pop("deferred_reason", None)
        atomic_json(path, current)
        return 0
    current["delivery_error"] = f"неизвестный queue_status: {status!r}"
    atomic_json(path, current)
    return 1


STRUCTURED_GONE_MESSAGE = (
    "structured outbox стал недоступен после начала структурной доставки; "
    "проверьте сессию/историю вручную"
)


def handle_enqueue_error(path: Path, event: dict, error) -> int:
    """Разбор отказа `agent.prompt(queue: true)` — без отката на legacy."""
    code = error.code
    detail = f"{code}: {error.message}" if error.message else code
    if code == "invalid_request" or error.kind == "unsupported":
        return mark_needs_manual(path, event, f"{STRUCTURED_GONE_MESSAGE} (код {code})")
    if code == "prompt_outbox_full":
        return defer_event(path, event, "prompt_outbox_full", detail, pending=True)
    if code == "input_guard_active":
        # Гарантированный отказ до постановки в outbox: повтор после снятия guard.
        return defer_event(path, event, "guard_or_blocked", detail, pending=True)
    if code in ("delivery_conflict", "input_guard_cancelled_inflight", "agent_prompt_lost", "agent_prompt_failed"):
        return mark_needs_manual(path, event, detail)
    if error.kind == "retry":
        return defer_event(path, event, code, detail, pending=True)
    # Незнакомый код: повтор структурного enqueue идемпотентен по delivery_id.
    return defer_event(path, event, f"enqueue_error:{code}", detail, pending=True)


def deliver_structured(path: Path, event: dict, pane: str, probe: dict) -> int:
    """Structured-ветка: только outbox, никогда не PTY."""
    state = event.get("delivery_state")
    entry = probe.get("entry") if isinstance(probe.get("entry"), dict) else None
    if event.get("structured_attempted") and state in ("queued", "inflight", "in_memory"):
        # Запись уже принята сервером: повторный enqueue не нужен, только
        # синхронизация текущего статуса.
        if entry and entry.get("status"):
            return apply_structured_status(path, event, str(entry["status"]), pane)
        return 0
    current = reload_or(path, event)
    if is_final(current) or is_settled(current):
        return 0
    # Строгий порядок: sticky-флаг и delivery_id на диске ДО первого RPC.
    current["structured_attempted"] = True
    current["delivery_id"] = event.get("delivery_id") or current.get("delivery_id")
    current["delivery_body"] = event.get("delivery_body") or current.get("delivery_body")
    current["delivery_state"] = "pending"
    current["delivered_at"] = None
    # Панель получателя известна уже на enqueue: она нужна `events`/`list`
    # для `agent.prompt_status { pane_id, delivery_id }`.
    current.setdefault("delivered_to", pane)
    atomic_json(path, current)
    metadata = {"event_name": str(current.get("name") or ""), "source": "duty"}
    if current.get("task_id"):
        metadata["task_id"] = str(current.get("task_id"))
    try:
        result = herdr_prompt.prompt_enqueue(
            pane,
            str(current.get("delivery_body") or ""),
            str(current.get("delivery_id") or ""),
            metadata,
            timeout_s=DELIVER_SOCKET_TIMEOUT_S,
        )
    except herdr_prompt.HerdrRpcError as error:
        return handle_enqueue_error(path, current, error)
    except herdr_prompt.HerdrTransportError as error:
        return defer_event(path, current, "enqueue_timeout_or_disconnect", str(error), pending=True)
    status = result.get("queue_status")
    if not status:
        return defer_event(
            path, current, "enqueue_timeout_or_disconnect", "ответ enqueue без queue_status", pending=True
        )
    return apply_structured_status(path, current, str(status), pane)


def deliver_legacy(path: Path, event: dict, pane: str) -> int:
    """Legacy-ветка: один `herdr agent prompt` после проверки guard/blocked."""
    guard = None
    if socket_configured():
        try:
            guard = herdr_prompt.guard_status(pane, timeout_s=DELIVER_SOCKET_TIMEOUT_S)
        except herdr_prompt.HerdrTransportError as error:
            return defer_event(path, event, "herdr_socket_unreachable", str(error))
        except herdr_prompt.HerdrRpcError as error:
            return defer_event(path, event, "guard_status_unavailable", f"{error.code}: {error.message}")
    info = agent_state(pane) or {}
    status = info.get("agent_status")
    if herdr_prompt.guard_active(guard) or status == "blocked":
        return defer_event(path, event, "guard_or_blocked")
    if not status or status == "unknown":
        return defer_event(path, event, "parent_unknown")
    text = legacy_body(event, path)
    try:
        sent = herdr(
            [
                "agent", "prompt", pane, text,
                "--wait", "--until", "working", "--until", "done", "--until", "blocked",
                "--timeout", str(LEGACY_PROMPT_TIMEOUT_S),
            ],
            timeout=LEGACY_PROMPT_TIMEOUT_S + 30,
        )
    except subprocess.TimeoutExpired:
        return mark_needs_manual(path, event, "таймаут herdr agent prompt: исход не определён, повтор не выполняется")
    except Exception as error:  # noqa: BLE001 — исход не определён
        return mark_needs_manual(path, event, f"herdr agent prompt: {error}; исход не определён, повтор не выполняется")
    if sent.returncode == 0:
        current = reload_or(path, event)
        if is_settled(current):
            return 0
        # Исход отправки записывается и при ack, пришедшем во время вызова:
        # иначе файл навсегда остался бы `pending`/`delivered_at: null`.
        current["delivery_state"] = "submitted_unconfirmed"
        current["submitted_at"] = now_utc()
        current["delivered_at"] = now_utc()
        current["delivered_to"] = pane
        current["delivery_quality"] = "pty_echo_unconfirmed"
        current.pop("delivery_error", None)
        current.pop("deferred_reason", None)
        atomic_json(path, current)
        return 0
    code, message = herdr_prompt.cli_error_code(sent.stderr, sent.stdout)
    if code in LEGACY_DEFER_CODES:
        return defer_event(path, event, "guard_or_blocked")
    if code and herdr_prompt.classify(code) == "retry":
        return defer_event(path, event, code)
    detail = f"{code}: {message}" if code else (message or f"код {sent.returncode}")
    return mark_needs_manual(
        path, event, f"исход legacy-отправки не определён ({detail}); повтор не выполняется"
    )


def socket_configured() -> bool:
    """Задан ли путь сокета Herdr (без него доступен только CLI-legacy)."""
    return bool(herdr_prompt.socket_path())


def deliver_locked(name: str, *, timeout_ms: int = 600000) -> int:
    """Доставка одного события; вызывается под per-parent локом."""
    path = event_path_for(name)
    event = read_json(path)
    if event is None:
        return 0
    if is_final(event):
        # После ack событие не пересылается и не «дожимается», но его файл
        # обязан догонять сервер: только чтение `agent.prompt_status`,
        # без единой отправки.
        if can_mirror_status(event):
            mirror_outbox_status(event, path)
        return 0
    if is_settled(event):
        return 0
    parent = event.get("parent")
    if not parent:
        return 1
    # Под локом первым делом — атомарное сохранение delivery_id до любого RPC.
    event = ensure_delivery_identity(event, path)
    pane = parent_agent_pane(parent)
    if not pane:
        return save_delivery_error(path, event, "agent родительского workspace не найден")
    attempted = bool(event.get("structured_attempted"))
    if not socket_configured():
        # Сокет не настроен в этом процессе: structured-отправка невозможна
        # в принципе (без успешного probe `queue: true` не отправляется
        # никогда). Для уже начатой структурной доставки probe недоступен —
        # состояние outbox неизвестно, поэтому событие остаётся `pending` и
        # drivable: `needs_manual` здесь был бы ложной необратимой тревогой
        # (запись в outbox жива и доставится Herdr'ом).
        if attempted:
            return defer_event(
                path, event, "herdr_socket_unreachable", "HERDR_SOCKET_PATH не задан", pending=True
            )
        return deliver_legacy(path, event, pane)
    try:
        probe = herdr_prompt.prompt_status(
            pane, str(event.get("delivery_id") or ""), timeout_s=DELIVER_SOCKET_TIMEOUT_S
        )
    except herdr_prompt.HerdrRpcError as error:
        if error.kind == "unsupported":
            if attempted:
                return mark_needs_manual(path, event, f"{STRUCTURED_GONE_MESSAGE} (код {error.code})")
            return deliver_legacy(path, event, pane)
        return defer_event(path, event, "prompt_status_unavailable", f"{error.code}: {error.message}")
    except herdr_prompt.HerdrTransportError as error:
        # Ни структурного, ни слепого legacy PTY RPC при недоступном сокете.
        return defer_event(path, event, "herdr_socket_unreachable", str(error))
    supported = bool(probe.get("supported"))
    consumer = bool(probe.get("structured_consumer"))
    if attempted or (supported and consumer):
        return deliver_structured(path, event, pane, probe)
    return deliver_legacy(path, event, pane)


def can_mirror_status(event: dict) -> bool:
    """Есть ли что синхронизировать из outbox.

    Только начатая структурная доставка (`structured_attempted` и
    `delivery_id`) в автоматическом состоянии и при настроенном сокете.
    Legacy-события и терминальные состояния сервер не опрашивают.
    """
    if not event.get("structured_attempted") or not event.get("delivery_id"):
        return False
    if event.get("delivery_state") not in AUTO_STATES:
        return False
    return socket_configured()


def mirror_outbox_status(event: dict, path: Path) -> dict:
    """Прочитать `agent.prompt_status` и зеркалировать `entry.status` в файл.

    Выполняется под per-parent локом вызывающего. Никаких отправок: при
    недоступном сокете, отказе сервера или отсутствии записи в outbox
    возвращается переданное локальное состояние, файл не меняется.
    """
    try:
        result = herdr_prompt.prompt_status(
            event.get("delivered_to") or None,
            str(event.get("delivery_id")),
            timeout_s=SYNC_SOCKET_TIMEOUT_S,
        )
    except (herdr_prompt.HerdrRpcError, herdr_prompt.HerdrTransportError):
        return event
    entry = result.get("entry")
    if not isinstance(entry, dict) or not entry.get("status"):
        return event
    apply_structured_status(path, event, str(entry["status"]), event.get("delivered_to"))
    return read_json(path) or event


def sync_event_status(event: dict, path: Path) -> dict:
    """Короткая синхронизация локальных полей из `agent.prompt_status`.

    Только чтение сокета (срок 1 с) и запись локального файла: никаких
    отправок и никакой блокировки при недоступном сокете. Запись файла
    выполняется под per-parent `LOCK_NB`: лок занят доставщиком — показывается
    последнее локальное состояние. Работает и для событий с
    `acknowledged_at`: подтверждение модели не замораживает
    `delivery_state`/`delivered_at`.
    """
    if not can_mirror_status(event):
        return event
    parent = event.get("parent")
    if not parent:
        return event
    with parent_lock(parent, blocking=False) as acquired:
        if not acquired:
            return event
        return mirror_outbox_status(event, path)


def drive_pending_prompts(parent) -> int:
    """Доставить сохранённые `pending_prompt` записей агентов этого родителя."""
    driven = 0
    if not agents_dir().is_dir():
        return 0
    for path in sorted(agents_dir().glob("*.json")):
        record = read_json(path)
        if not record or str(record.get("parent") or "") != str(parent):
            continue
        prompt = record.get("pending_prompt")
        if not prompt or record.get("pending_prompt_state") == "needs_manual":
            continue
        pane = str(record.get("pane") or "")
        if not pane:
            continue
        guard = None
        if socket_configured():
            try:
                guard = herdr_prompt.guard_status(pane, timeout_s=DELIVER_SOCKET_TIMEOUT_S)
            except herdr_prompt.HerdrTransportError:
                continue
            except herdr_prompt.HerdrRpcError:
                guard = None
        info = agent_state(pane) or {}
        status = info.get("agent_status")
        if herdr_prompt.guard_active(guard) or status == "blocked":
            continue
        if status != "idle":
            continue
        try:
            sent = herdr(["agent", "prompt", pane, str(prompt)], timeout=LEGACY_PROMPT_TIMEOUT_S + 30)
        except Exception as error:  # noqa: BLE001 — исход не определён
            record["pending_prompt_state"] = "needs_manual"
            record["pending_prompt_error"] = str(error)
            atomic_json(path, record)
            continue
        if sent.returncode == 0:
            record.pop("pending_prompt", None)
            record.pop("pending_prompt_state", None)
            record.pop("pending_prompt_reason", None)
            record["status"] = "working"
            atomic_json(path, record)
            driven += 1
            continue
        code, message = herdr_prompt.cli_error_code(sent.stderr, sent.stdout)
        if code in LEGACY_DEFER_CODES or (code and herdr_prompt.classify(code) == "retry"):
            continue
        record["pending_prompt_state"] = "needs_manual"
        record["pending_prompt_error"] = f"{code or sent.returncode}: {message}"
        atomic_json(path, record)
    return driven


def reconcile_parent_locked(parent, *, timeout_ms: int = 600000) -> int:
    """Обход событий одного родителя под уже взятым per-parent локом."""
    driven = 0
    if not events_dir().is_dir():
        return drive_pending_prompts(parent)
    pending: list[tuple[str, str, Path]] = []
    for path in sorted(events_dir().glob("*.json")):
        event = read_json(path)
        if not event or str(event.get("parent") or "") != str(parent):
            continue
        if not is_drivable(event):
            continue
        pending.append((str(event.get("finished_at") or ""), path.name, path))
    for _, _, path in sorted(pending):
        event = read_json(path)
        if not event or not is_drivable(event):
            continue
        try:
            deliver_locked(path.stem, timeout_ms=timeout_ms)
        except Exception as error:  # noqa: BLE001 — сбой одного события не прерывает обход
            try:
                save_delivery_error(path, event, f"проход владельца повтора: {error}")
            except Exception:
                pass
        driven += 1
    drive_pending_prompts(parent)
    return driven


def reconcile_and_drive_deliveries(parent_filter=None, *, timeout_ms: int = 600000) -> int:
    """Владелец повтора: неблокирующий проход по событиям и `pending_prompt`."""
    parents: set[str] = set()
    if events_dir().is_dir():
        for path in sorted(events_dir().glob("*.json")):
            event = read_json(path)
            if not event or not is_drivable(event):
                continue
            parent = event.get("parent")
            if parent:
                parents.add(str(parent))
    if agents_dir().is_dir():
        for path in sorted(agents_dir().glob("*.json")):
            record = read_json(path)
            if not record or not record.get("pending_prompt"):
                continue
            if record.get("pending_prompt_state") == "needs_manual":
                continue
            parent = record.get("parent")
            if parent:
                parents.add(str(parent))
    driven = 0
    for parent in sorted(parents):
        if parent_filter and str(parent) != str(parent_filter):
            continue
        with parent_lock(parent, blocking=False) as acquired:
            if not acquired:
                continue  # этого родителя уже обслуживает другой процесс
            try:
                driven += reconcile_parent_locked(parent, timeout_ms=timeout_ms)
            except Exception:  # noqa: BLE001 — сбой одного родителя не прерывает проход
                continue
    return driven


def cmd_deliver(args) -> int:
    if args.pending:
        reconcile_and_drive_deliveries(args.parent, timeout_ms=args.timeout_ms)
        return 0
    name = args.name
    if not name:
        raise SystemExit("agent-run: deliver требует имя события или --pending")
    event = read_json(event_path_for(name))
    if event is None:
        return 0
    parent = event.get("parent")
    if not parent:
        return 1
    with parent_lock(parent, blocking=True) as acquired:
        if not acquired:
            return 0
        try:
            if args.sweep:
                # FIFO: сначала старые `pending` того же родителя, затем новое
                # событие — оно входит в отсортированный обход `finished_at`.
                reconcile_parent_locked(parent, timeout_ms=args.timeout_ms)
                return 0
            return deliver_locked(name, timeout_ms=args.timeout_ms)
        except Exception as error:  # noqa: BLE001 — диагностика вместо traceback
            current = read_json(event_path_for(name))
            if current:
                try:
                    save_delivery_error(event_path_for(name), current, f"доставка: {error}")
                except Exception:
                    pass
            return 1


def write_ack(path: Path, event: dict, name: str) -> int:
    """Записать `acknowledged_at` в свежую копию файла (не затирая прочие поля)."""
    current = reload_or(path, event)
    current["acknowledged_at"] = now_utc()
    atomic_json(path, current)
    print(f"ack={name}")
    return 0


def ack_event(name: str) -> int:
    """Подтверждение события моделью (`events --ack <имя>`).

    До записи `acknowledged_at` статус записи outbox синхронизируется
    (`mirror_outbox_status`), чтобы файл был корректен уже в момент ack:
    тело события просит модель подтвердить получение сразу, и без этого
    ack почти всегда обгонял бы синхронизацию владельца повтора. Синхронизация
    и запись ack выполняются под per-parent `LOCK_NB`; лок занят
    доставщиком — ack записывается без ожидания, как прежде, а файл
    догоняется позже (`events --all`, `list`, `deliver <имя>`). Поля события,
    вывод и коды возврата не меняются.
    """
    path = events_dir() / f"{name}.json"
    event = read_json(path)
    if event is None:
        raise SystemExit(f"agent-run: событие {name!r} не найдено")
    parent = event.get("parent")
    if parent and can_mirror_status(event):
        with parent_lock(parent, blocking=False) as acquired:
            if acquired:
                try:
                    mirror_outbox_status(event, path)
                except Exception:  # noqa: BLE001 — синхронизация — лучшая попытка, ack важнее
                    pass
                return write_ack(path, event, name)
    return write_ack(path, event, name)


def cmd_events(args) -> int:
    if args.ack:
        return ack_event(args.ack)
    parent = args.parent or os.environ.get("HERDR_WORKSPACE_ID")
    events = []
    for path in sorted(events_dir().glob("*.json")) if events_dir().is_dir() else []:
        event = read_json(path)
        if not event:
            continue
        if parent and event.get("parent") != parent:
            continue
        if not args.all and event.get("acknowledged_at"):
            continue
        # Короткая синхронизация статуса outbox: только чтение сокета (1 с),
        # без блокировки при недоступном сокете и без отправок. Для
        # подтверждённых событий (`--all`) — догоняющее зеркалирование: ack
        # не замораживает `delivery_state`/`delivered_at`.
        events.append(sync_event_status(event, path))
    if args.json:
        print(json.dumps(events, ensure_ascii=False, indent=2))
        return 0
    if not events:
        print("событий нет")
        return 0
    for event in events:
        mark = "✓" if event.get("acknowledged_at") else ("→" if event.get("delivered_at") else "…")
        # Прежние колонки сохранены; состояние доставки — дополнительное
        # поле в конце строки.
        print(
            f"{mark} {event.get('name')}\t{event.get('status')}\t{event.get('report')}\t"
            f"{event.get('summary', '')}\t{event.get('delivery_state') or '—'}"
        )
    return 0


def cmd_list(args) -> int:
    records = []
    if agents_dir().is_dir():
        for path in sorted(agents_dir().glob("*.json")):
            rec = read_json(path)
            if rec:
                records.append(rec)
    # Короткая синхронизация статусов событий этих агентов (только чтение
    # сокета, срок 1 с, без отправок).
    for rec in records:
        name = rec.get("name")
        if not name:
            continue
        path = event_path_for(str(name))
        event = read_json(path)
        if event:
            sync_event_status(event, path)
    if args.json:
        print(json.dumps(records, ensure_ascii=False, indent=2))
        return 0
    if not records:
        print("агентов нет")
        return 0
    for rec in records:
        print(
            f"{rec.get('name')}\t{rec.get('status')}\t{rec.get('workspace')}\t{rec.get('model')}\t"
            f"{rec.get('report')}\t{'pending_prompt' if rec.get('pending_prompt') else ''}"
        )
    return 0


def cmd_close(args) -> int:
    record = read_json(agents_dir() / f"{args.name}.json")
    if not record:
        raise SystemExit(f"agent-run: агент {args.name!r} не найден")
    close_workspace(str(record.get("workspace")))
    record["status"] = "closed"
    atomic_json(agents_dir() / f"{args.name}.json", record)
    print(f"closed={record.get('workspace')}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="agent-run")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("start")
    p.add_argument("name")
    p.add_argument("--model", default=os.environ.get("PI_MODEL", "minimax/DeepSeek-Flash"))
    p.add_argument("--thinking", default="low")
    p.add_argument("--task", required=True)
    p.add_argument("--report")
    p.add_argument("--role", default="coordinator")
    p.add_argument("--cwd")
    p.add_argument("--parent")
    p.add_argument("--symbol")
    p.add_argument("--start-timeout-ms", type=int, default=30000)
    p.add_argument("--no-supervise", action="store_true")
    p.set_defaults(func=cmd_start)

    p = sub.add_parser("supervise")
    p.add_argument("name")
    p.add_argument("--nudges", type=int, default=2)
    p.add_argument("--quantum-ms", type=int, default=60000)
    p.add_argument("--nudge-timeout-ms", type=int, default=30000)
    p.set_defaults(func=cmd_supervise)

    p = sub.add_parser("finish")
    p.add_argument("name")
    p.add_argument("--status", default="succeeded")
    p.add_argument("--report")
    p.add_argument("--summary", default="")
    p.add_argument("--close", action="store_true")
    p.set_defaults(func=cmd_finish)

    p = sub.add_parser("deliver")
    p.add_argument("name", nargs="?")
    p.add_argument("--pending", action="store_true")
    p.add_argument("--parent")
    p.add_argument("--sweep", action="store_true")
    p.add_argument("--timeout-ms", type=int, default=600000)
    p.set_defaults(func=cmd_deliver)

    p = sub.add_parser("events")
    p.add_argument("--parent")
    p.add_argument("--all", action="store_true")
    p.add_argument("--json", action="store_true")
    p.add_argument("--ack")
    p.set_defaults(func=cmd_events)

    p = sub.add_parser("list")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("close")
    p.add_argument("name")
    p.set_defaults(func=cmd_close)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(130)
