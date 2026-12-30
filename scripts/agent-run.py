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

Состояние: `<корень>/.labs/.state/{agents,events}/`; отчёт по умолчанию —
`<корень>/.labs/reports/<имя>/report.md`. Корень состояния можно задать
переменной окружения `AGENT_RUN_ROOT` (изоляция фальшивых прогонов).

Надзор за остановкой без `finish`: `start` запускает отдельного сторожа
`supervise <имя>`. Сторож ждёт события состояния агента (`herdr agent wait`)
и, если агент остановился (`idle`/`done`) без события `finish` и без
незавершённых дочерних агентов, подталкивает его один раз; после
исчерпания подталкиваний или при исчезновении агента пишет видимое
событие (`failed`) и уведомляет пользователя. Ожидание — событийное,
квант вызова задаёт только технический предел блокирующего вызова.
"""

import argparse
import fcntl
import importlib.util
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "dutylib", Path(__file__).with_name("dutylib.py")
)
dutylib = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(dutylib)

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
        sent = herdr(["pane", "send-text", pane, prompt], timeout=30)
        if sent.returncode != 0:
            raise RuntimeError((sent.stderr or sent.stdout).strip() or "herdr pane send-text завершился ошибкой")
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
            raise RuntimeError((submitted.stderr or submitted.stdout).strip() or "herdr pane send-keys enter завершился ошибкой")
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
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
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
        if old.get("delivered_at"):
            event["delivered_at"] = old["delivered_at"]
        if old.get("acknowledged_at"):
            event["acknowledged_at"] = old["acknowledged_at"]
        if extra:
            event.update(extra)
        atomic_json(event_path, event)
        current = read_json(record_path) or record
        current["status"] = status
        current["report"] = report
        current["finished_at"] = now
        if extra:
            current.update(extra)
        atomic_json(record_path, current)
        record = current
    if not event.get("delivered_at") and not event.get("acknowledged_at"):
        spawn_detached([sys.executable, "-I", str(SCRIPT), "deliver", name])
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


def nudge_child(pane: str, timeout_ms: int) -> str | None:
    """Отправить подталкивание и подтвердить приём; `None` — принято."""
    sent = herdr(["pane", "send-text", pane, NUDGE_TEXT], timeout=30)
    if sent.returncode != 0:
        return f"pane send-text код {sent.returncode}: {(sent.stderr or sent.stdout).strip()}"
    submitted = herdr(["pane", "send-keys", pane, "enter"], timeout=30)
    if submitted.returncode != 0:
        return (
            f"pane send-keys enter код {submitted.returncode}: "
            f"{(submitted.stderr or submitted.stdout).strip()}; текст остался в редакторе"
        )
    waited = herdr(
        ["agent", "wait", pane, "--until", "working", "--until", "blocked", "--timeout", str(timeout_ms)],
        timeout=max(40, timeout_ms // 1000 + 15),
    )
    if waited.returncode != 0:
        return (
            f"после Enter нет working/blocked за {timeout_ms} мс "
            f"(herdr agent wait код {waited.returncode}): {(waited.stderr or waited.stdout).strip()}"
        )
    info = agent_state(pane) or {}
    if info.get("agent_status") not in ("working", "blocked"):
        return f"после Enter ожидался working/blocked, получен agent_status={info.get('agent_status')!r}"
    return None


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
                problem = nudge_child(pane, args.nudge_timeout_ms)
            except Exception as error:
                problem = str(error)
            if problem:
                return supervise_escalate(name, record, "failed", f"подталкивание не удалось: {problem}", stalls, info)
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


def cmd_deliver(args) -> int:
    name = args.name
    lock_path = events_dir() / ".deliver.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "a", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        event_path = events_dir() / f"{name}.json"

        def reload_event():
            """Перечитать файл события под тем же lock.

            Нужно, чтобы не затереть поля, записанные параллельно
            (в частности acknowledged_at), старой копией события.
            """
            current = read_json(event_path)
            return current if current is not None else dict(event or {})

        def is_final(ev) -> bool:
            return bool(ev.get("acknowledged_at") or ev.get("delivered_at"))

        def save_failure(message: str):
            """Записать ошибку доставки, не затирая подтверждение/доставку."""
            current = reload_event()
            if is_final(current):
                return None
            current["delivery_error"] = message
            atomic_json(event_path, current)
            return current

        event = read_json(event_path)
        if event is None or is_final(event):
            return 0
        parent = event.get("parent")
        if not parent:
            return 1
        pane = parent_agent_pane(parent)
        if not pane:
            save_failure("agent родительского workspace не найден")
            return 1
        try:
            def diagnostics(extra: dict | None = None) -> str:
                """Собрать причину недоступности из agent get / agent explain."""
                parts = []
                if extra:
                    for key in ("agent_status", "state", "screen_detection_skip_reason", "skipped_update_reason", "visible_blocker", "warning"):
                        if extra.get(key) is not None:
                            parts.append(f"{key}={extra[key]}")
                try:
                    exp = herdr(["agent", "explain", pane, "--json"], timeout=15)
                    if exp.returncode == 0:
                        info = json.loads(exp.stdout)
                        for key in ("state", "screen_detection_skip_reason", "skipped_update_reason", "visible_blocker", "fallback_reason", "warning"):
                            if info.get(key) is not None and f"{key}={info[key]}" not in parts:
                                parts.append(f"{key}={info[key]}")
                except Exception:
                    pass
                return ("; " + ", ".join(parts)) if parts else ""

            waited = herdr(
                ["agent", "wait", pane, "--until", "idle", "--until", "done", "--timeout", str(args.timeout_ms)],
                timeout=max(30, args.timeout_ms // 1000 + 15),
            )
            if waited.returncode != 0:
                detail = (waited.stderr or waited.stdout).strip()
                save_failure(
                    f"родитель не перешёл в idle/done за {args.timeout_ms} мс "
                    f"(herdr agent wait код {waited.returncode}): {detail}{diagnostics()}"
                )
                return 1
            state = herdr_json(["agent", "get", pane])
            agent_info = (state.get("result", {}).get("agent") or state.get("result", {}) or {})
            status = agent_info.get("agent_status")
            if status not in ("idle", "done"):
                reason = {"blocked": "родитель на диалоге (blocked)", "working": "родитель занят (working)"}.get(
                    status, f"родитель недоступен (agent_status={status!r})"
                )
                save_failure(f"{reason}; отправка не выполнялась{diagnostics(agent_info)}")
                return 1
            event = reload_event()
            if is_final(event):
                return 0
            rec = read_json(agents_dir() / f"{name}.json") or {}
            symbol = rec.get("symbol") or ""
            text = (
                f"Событие duty: агент {name} завершился ({event.get('status')}). "
                f"{symbol} Отчёт: {event.get('report')}. {event.get('summary', '')}\n"
                f"Прочитай событие: python3 -I {SCRIPT} events --ack {name}"
            )
            prompt_timeout_ms = min(args.timeout_ms, 30000)
            sent = herdr(["pane", "send-text", pane, text], timeout=30)
            if sent.returncode != 0:
                detail = (sent.stderr or sent.stdout).strip()
                save_failure(
                    f"pane send-text не выполнен (herdr pane send-text код {sent.returncode}): "
                    f"{detail}{diagnostics(agent_info)}"
                )
                return 1
            submitted = herdr(["pane", "send-keys", pane, "enter"], timeout=30)
            if submitted.returncode != 0:
                detail = (submitted.stderr or submitted.stdout).strip()
                save_failure(
                    f"Enter не отправлен (herdr pane send-keys enter код {submitted.returncode}): "
                    f"{detail}; текст остался в редакторе, повтор не выполняется{diagnostics(agent_info)}"
                )
                return 1
            waited = herdr(
                [
                    "agent", "wait", pane, "--until", "working", "--until", "blocked",
                    "--timeout", str(prompt_timeout_ms),
                ],
                timeout=max(40, prompt_timeout_ms // 1000 + 15),
            )
            if waited.returncode != 0:
                detail = (waited.stderr or waited.stdout).strip()
                save_failure(
                    f"после Enter нет подтверждения working/blocked за {prompt_timeout_ms} мс "
                    f"(herdr agent wait код {waited.returncode}): {detail}; "
                    f"повтор не выполняется, текст мог быть принят{diagnostics(agent_info)}"
                )
                return 1
            try:
                state = herdr_json(["agent", "get", pane])
                agent_info = (state.get("result", {}).get("agent") or state.get("result", {}) or {})
            except Exception as error:
                save_failure(
                    f"после Enter не удалось проверить состояние (herdr agent get): {error}; "
                    f"повтор не выполняется, текст мог быть принят{diagnostics(agent_info)}"
                )
                return 1
            status = agent_info.get("agent_status")
            if status not in ("working", "blocked"):
                save_failure(
                    f"после Enter ожидался working/blocked, получен agent_status={status!r}; "
                    f"повтор не выполняется, текст мог быть принят{diagnostics(agent_info)}"
                )
                return 1
            event = reload_event()
            if is_final(event):
                return 0
            event["delivered_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            event["delivered_to"] = pane
            event.pop("delivery_error", None)
            atomic_json(event_path, event)
            return 0
        except Exception as error:
            save_failure(str(error))
            return 1


def cmd_events(args) -> int:
    if args.ack:
        path = events_dir() / f"{args.ack}.json"
        event = read_json(path)
        if event is None:
            raise SystemExit(f"agent-run: событие {args.ack!r} не найдено")
        event["acknowledged_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        atomic_json(path, event)
        print(f"ack={args.ack}")
        return 0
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
        events.append(event)
    if args.json:
        print(json.dumps(events, ensure_ascii=False, indent=2))
        return 0
    if not events:
        print("событий нет")
        return 0
    for event in events:
        mark = "✓" if event.get("acknowledged_at") else ("→" if event.get("delivered_at") else "…")
        print(f"{mark} {event.get('name')}\t{event.get('status')}\t{event.get('report')}\t{event.get('summary', '')}")
    return 0


def cmd_list(args) -> int:
    records = []
    if agents_dir().is_dir():
        for path in sorted(agents_dir().glob("*.json")):
            rec = read_json(path)
            if rec:
                records.append(rec)
    if args.json:
        print(json.dumps(records, ensure_ascii=False, indent=2))
        return 0
    if not records:
        print("агентов нет")
        return 0
    for rec in records:
        print(f"{rec.get('name')}\t{rec.get('status')}\t{rec.get('workspace')}\t{rec.get('model')}\t{rec.get('report')}")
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
    p.add_argument("name")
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
