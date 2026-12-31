#!/usr/bin/env python3
"""Клиент сокета Herdr для структурной доставки событий duty.
" 2>/dev/null; exec python3 -I "$0" "$@" # файл, переданный оболочке (bash файл.py), запускается python3

Только стандартная библиотека. Одно соединение — один запрос — один ответ
(§6.1.3 `final.md`): строка `{"id","method","params"}\\n`, чтение до первого
`\\n`, сверка `id`, ветки `error` (`code`, `message`) против `result`.

Транспорт:

- POSIX — `AF_UNIX`, путь из `HERDR_SOCKET_PATH` (или аргумент `path`);
- Windows — именованный канал `"\\\\.\\pipe\\" + name`, где `name` — значение
  `HERDR_SOCKET_PATH` так же, как `socketEndpoint` в integration Herdr
  (перед именем ровно один бэкслеш). Открытие — `open(path, "r+b",
  buffering=0)` (CPython использует `CreateFileW`, pywin32 не нужен), перед
  открытием — `WaitNamedPipeW` через `ctypes`; чтение с контролем срока —
  фоновый daemon-reader, копящий байты до `b"\\n"` в `queue.Queue`, и
  `get(timeout=...)`; файл/хендл закрывается в `finally` (закрытие хендла
  прерывает зависший `ReadFile`).

Прямой сокет выбран вместо CLI `herdr`: старый бинарь падает в `argparse` на
неизвестных флагах, а старый сервер молча игнорирует неизвестные поля
`queue`/`delivery_id` — поэтому клиент никогда не шлёт `agent.prompt` с
`queue: true` без предварительного read-only probe `agent.prompt_status`.

Классификация отказов — только по строковому `error.code` (в `ErrorBody`
Herdr ровно два поля, `data` нет).
"""

from __future__ import annotations

import json
import os
import queue
import socket
import sys
import threading
import time
import uuid

USAGE = "вызов: herdr_prompt.py call <метод> [<json>] [--timeout-s N] [--path P]"

DEFAULT_TIMEOUT_S = 5.0
PROBE_TIMEOUT_S = 1.0
MAX_LINE_BYTES = 8 * 1024 * 1024

#: Префикс именованного канала Windows — ровно 9 символов
#: (`\\.\pipe\`): два ведущих бэкслеша, точка, бэкслеш, `pipe`, бэкслеш.
PIPE_PREFIX = "\\\\.\\pipe\\"

#: Коды, после которых повтор безопасен: гарантированно 0 записанных байт
#: в PTY либо запись не принята в outbox. Повтор — после снятия причины.
RETRYABLE_CODES = frozenset(
    {
        "input_guard_active",  # отказ гейта до записи байта
        "agent_blocked",  # агент ждёт диалог
        "prompt_outbox_full",  # лимит outbox панели, запись не принята
        "pty_input_queue_full",  # 0 байт в канале
    }
)

#: Неоднозначный исход: часть текста могла попасть в PTY/редактор либо
#: исход неизвестен. Автоматический повтор запрещён.
AMBIGUOUS_CODES = frozenset(
    {
        "input_guard_cancelled_inflight",  # отмена уже начатой посылки гейтом
        "agent_prompt_lost",
        "agent_prompt_failed",
    }
)

#: Постоянные отказы: повтор с тем же запросом не поможет.
PERMANENT_CODES = frozenset(
    {
        "delivery_conflict",  # body_hash не совпал с записанным
        "input_guard_conflict",
        "input_guard_owner_mismatch",
        "input_guard_owner_not_pane_process",
        "input_guard_persistence_error",
        "input_guard_capability_unavailable",
    }
)

#: Владелец жив: автоматического долбления нет, повтор — только после
#: фактической смерти владельца.
HOLD_CODES = frozenset({"input_guard_owner_alive", "input_guard_dead_owner", "input_guard_stale"})

#: Сервер не знает метода (старый Herdr 0.9.5).
UNSUPPORTED_CODES = frozenset({"invalid_request"})


class HerdrError(Exception):
    """Базовый отказ клиента."""


class HerdrTransportError(HerdrError):
    """Сокета нет, таймаут, обрыв, ответ не разобран или `id` не совпал."""


class HerdrRpcError(HerdrError):
    """Сервер ответил ошибкой `{"error": {"code", "message"}}`."""

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(f"{code}: {message}" if message else code)
        self.code = code
        self.message = message

    @property
    def kind(self) -> str:
        return classify(self.code)


def classify(code: str | None) -> str:
    """Род отказа по строковому `error.code`.

    Возвращает одно из: `unsupported` (сервер не знает метод),
    `retry` (повтор безопасен после снятия причины), `hold` (не долбить),
    `ambiguous` (исход неоднозначен, повтор запрещён), `permanent`
    (повтор не поможет), `unknown` (код незнаком — повтор структурного
    enqueue идемпотентен по `delivery_id`, поэтому безопасен).
    """
    if not code:
        return "unknown"
    if code in UNSUPPORTED_CODES:
        return "unsupported"
    if code in RETRYABLE_CODES:
        return "retry"
    if code in HOLD_CODES:
        return "hold"
    if code in AMBIGUOUS_CODES:
        return "ambiguous"
    if code in PERMANENT_CODES:
        return "permanent"
    return "unknown"


def socket_path() -> str | None:
    """Путь сокета из окружения; `None` — не задан."""
    value = os.environ.get("HERDR_SOCKET_PATH")
    return value or None


def pipe_path(name: str) -> str:
    """Путь именованного канала Windows для значения `HERDR_SOCKET_PATH`.

    Итог — `"\\\\.\\pipe\\" + name`: перед именем ровно один бэкслеш.
    Значение, уже начинающееся с префикса канала, не удваивается.
    """
    if name.startswith(PIPE_PREFIX):
        return name
    return PIPE_PREFIX + name


def endpoint(path: str | None = None) -> str | None:
    """Куда подключаться: сокет на POSIX, именованный канал на Windows."""
    value = path or socket_path()
    if not value:
        return None
    if os.name == "nt":
        return pipe_path(value)
    return value


def _wait_named_pipe(pipe: str, timeout_s: float) -> None:
    """Дождаться готовности канала (`WaitNamedPipeW`); отказ — не ошибка."""
    try:  # pragma: no cover — ветка Windows
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        kernel32.WaitNamedPipeW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD]
        kernel32.WaitNamedPipeW.restype = wintypes.BOOL
        kernel32.WaitNamedPipeW(pipe, wintypes.DWORD(max(0, int(timeout_s * 1000))))
    except Exception:
        pass


def _write_all(handle, payload: bytes) -> None:
    view = memoryview(payload)
    while view:
        written = handle.write(view)
        if not written:
            raise HerdrTransportError("запись в канал Herdr не выполнена")
        view = view[written:]


def _roundtrip_unix(payload: bytes, timeout_s: float, path: str) -> bytes:
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.settimeout(timeout_s)
        sock.connect(path)
        sock.sendall(payload)
        buffer = bytearray()
        while b"\n" not in buffer:
            chunk = sock.recv(65536)
            if not chunk:
                break
            buffer += chunk
            if len(buffer) > MAX_LINE_BYTES:
                raise HerdrTransportError("ответ Herdr длиннее предела")
    except OSError as error:
        raise HerdrTransportError(f"сокет Herdr недоступен: {error}") from error
    finally:
        try:
            sock.close()
        except OSError:
            pass
    return bytes(buffer.split(b"\n", 1)[0])


def _roundtrip_pipe(payload: bytes, timeout_s: float, path: str) -> bytes:  # pragma: no cover — ветка Windows
    pipe = pipe_path(path)
    _wait_named_pipe(pipe, timeout_s)
    try:
        handle = open(pipe, "r+b", buffering=0)
    except OSError as error:
        raise HerdrTransportError(f"канал Herdr недоступен: {error}") from error
    lines: "queue.Queue[tuple[str, object]]" = queue.Queue()

    def reader() -> None:
        buffer = bytearray()
        try:
            while b"\n" not in buffer and len(buffer) <= MAX_LINE_BYTES:
                chunk = handle.read(65536)
                if not chunk:
                    break
                buffer += chunk
        except OSError as error:
            lines.put(("error", error))
            return
        lines.put(("line", bytes(buffer.split(b"\n", 1)[0])))

    thread = threading.Thread(target=reader, name="herdr-prompt-reader", daemon=True)
    thread.start()
    try:
        try:
            _write_all(handle, payload)
        except OSError as error:
            raise HerdrTransportError(f"запись в канал Herdr не выполнена: {error}") from error
        try:
            kind, value = lines.get(timeout=timeout_s)
        except queue.Empty:
            raise HerdrTransportError(f"таймаут ответа Herdr за {timeout_s:g} с") from None
    finally:
        try:
            handle.close()
        except OSError:
            pass
    if kind == "error":
        raise HerdrTransportError(f"чтение канала Herdr оборвано: {value}")
    return value  # type: ignore[return-value]


def _roundtrip(payload: bytes, *, timeout_s: float, path: str | None) -> bytes:
    target = endpoint(path)
    if not target:
        raise HerdrTransportError("не задан HERDR_SOCKET_PATH")
    if os.name == "nt":
        return _roundtrip_pipe(payload, timeout_s, path or target)
    return _roundtrip_unix(payload, timeout_s, target)


def _parse_response(raw: bytes, request_id: str) -> dict:
    if not raw:
        raise HerdrTransportError("пустой ответ Herdr (соединение закрыто без ответа)")
    try:
        response = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise HerdrTransportError(f"ответ Herdr не JSON: {error}") from error
    if not isinstance(response, dict):
        raise HerdrTransportError("ответ Herdr не объект")
    if response.get("id") != request_id:
        raise HerdrTransportError("id ответа Herdr не совпал с запросом")
    error = response.get("error")
    if error is not None:
        if isinstance(error, dict):
            code = error.get("code")
            message = error.get("message")
        else:
            code, message = None, str(error)
        raise HerdrRpcError(str(code or "unknown_error"), str(message or ""))
    result = response.get("result")
    if not isinstance(result, dict):
        raise HerdrTransportError("ответ Herdr без result и error")
    return result


def call(
    method: str,
    params: dict | None = None,
    *,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    path: str | None = None,
) -> dict:
    """Один запрос — один ответ; возвращает объект `result`.

    Бросает `HerdrRpcError` (сервер ответил ошибкой) или
    `HerdrTransportError` (сокет недоступен, таймаут, обрыв, мусор).
    """
    request_id = str(uuid.uuid4())
    payload = (
        json.dumps({"id": request_id, "method": method, "params": params or {}}, ensure_ascii=False).encode("utf-8")
        + b"\n"
    )
    started = time.monotonic()
    raw = _roundtrip(payload, timeout_s=timeout_s, path=path)
    _ = started  # срок соблюдается транспортом; запас для диагностики
    return _parse_response(raw, request_id)


# --- методы outbox -----------------------------------------------------------


def prompt_status(
    pane_id: str | None = None,
    delivery_id: str | None = None,
    *,
    timeout_s: float = PROBE_TIMEOUT_S,
    path: str | None = None,
) -> dict:
    """Read-only probe `agent.prompt_status` (поддержка outbox и consumer).

    Параметры оба опциональны: `{}`/`{pane_id}` — чистый probe. Старый
    сервер отвечает `invalid_request` (`HerdrRpcError.code == "invalid_request"`).
    """
    params: dict = {}
    if pane_id:
        params["pane_id"] = pane_id
    if delivery_id:
        params["delivery_id"] = delivery_id
    return call("agent.prompt_status", params, timeout_s=timeout_s, path=path)


def prompt_enqueue(
    target: str,
    text: str,
    delivery_id: str,
    metadata: dict | None = None,
    *,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    path: str | None = None,
) -> dict:
    """`agent.prompt` с `queue: true` — запись в durable outbox (0 байт в PTY).

    Идемпотентно по `(pane_id, delivery_id)`: повтор с тем же телом возвращает
    текущий `queue_status` без дубля, с другим телом — `delivery_conflict`.
    """
    params: dict = {
        "target": target,
        "text": text,
        "queue": True,
        "delivery_id": delivery_id,
    }
    if metadata:
        params["metadata"] = {str(key): str(value) for key, value in metadata.items()}
    return call("agent.prompt", params, timeout_s=timeout_s, path=path)


def prompt_consumer_register(
    pane_id: str,
    consumer_id: str,
    pid: int,
    session_id: str,
    *,
    session_file: str | None = None,
    previous_session_file: str | None = None,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    path: str | None = None,
) -> dict:
    params: dict = {
        "pane_id": pane_id,
        "consumer_id": consumer_id,
        "pid": pid,
        "session_id": session_id,
    }
    if session_file:
        params["session_file"] = session_file
    if previous_session_file:
        params["previous_session_file"] = previous_session_file
    return call("agent.prompt_consumer_register", params, timeout_s=timeout_s, path=path)


def prompt_next(
    pane_id: str,
    consumer_id: str,
    session_id: str,
    *,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    path: str | None = None,
) -> dict:
    return call(
        "agent.prompt_next",
        {"pane_id": pane_id, "consumer_id": consumer_id, "session_id": session_id},
        timeout_s=timeout_s,
        path=path,
    )


def prompt_ack(
    pane_id: str,
    delivery_id: str,
    body_hash: str,
    session_id: str,
    entry_id: str,
    *,
    persisted: bool = True,
    session_file: str | None = None,
    consumer_id: str | None = None,
    lease_generation: int | None = None,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    path: str | None = None,
) -> dict:
    params: dict = {
        "pane_id": pane_id,
        "delivery_id": delivery_id,
        "body_hash": body_hash,
        "persisted": bool(persisted),
        "session_id": session_id,
        "entry_id": entry_id,
    }
    if session_file:
        params["session_file"] = session_file
    if consumer_id:
        params["consumer_id"] = consumer_id
    if lease_generation is not None:
        params["lease_generation"] = int(lease_generation)
    return call("agent.prompt_ack", params, timeout_s=timeout_s, path=path)


def prompt_nack(
    pane_id: str,
    delivery_id: str,
    consumer_id: str,
    reason: str,
    *,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    path: str | None = None,
) -> dict:
    return call(
        "agent.prompt_nack",
        {
            "pane_id": pane_id,
            "delivery_id": delivery_id,
            "consumer_id": consumer_id,
            "reason": reason,
            "release_reservation": True,
        },
        timeout_s=timeout_s,
        path=path,
    )


def prompt_wait(
    pane_id: str,
    after_version: int,
    timeout_ms: int = 30000,
    *,
    timeout_s: float | None = None,
    path: str | None = None,
) -> dict:
    """Версионный edge-triggered long-poll `agent.prompt_wait`."""
    server_ms = max(0, min(int(timeout_ms), 30000))
    return call(
        "agent.prompt_wait",
        {"pane_id": pane_id, "after_version": int(after_version), "timeout_ms": server_ms},
        timeout_s=timeout_s if timeout_s is not None else server_ms / 1000 + 5,
        path=path,
    )


# --- guard -------------------------------------------------------------------


def guard_status(
    pane_id: str,
    *,
    timeout_s: float = PROBE_TIMEOUT_S,
    path: str | None = None,
) -> dict | None:
    """Read-only `pane.input_guard.status`; `None` — сервер не поддерживает.

    `HerdrTransportError` (сокета нет) наружу не гасится: при недоступном
    сокете состояние guard неизвестно и слепая отправка в PTY недопустима.
    """
    try:
        return call("pane.input_guard.status", {"pane_id": pane_id}, timeout_s=timeout_s, path=path)
    except HerdrRpcError as error:
        if error.kind == "unsupported":
            return None
        raise


def guard_active(status: dict | None) -> bool:
    """Активен ли guard по ответу `pane.input_guard.status`.

    Закрытый гейт — непустой `guard` со `state` в `active` или
    `suspended_dead_owner` (в т.ч. щель `idle` при reload/new/resume/fork).
    """
    if not status or not status.get("supported"):
        return False
    guard = status.get("guard")
    if not guard:
        return False
    return str(guard.get("state") or "") in ("active", "suspended_dead_owner")


# --- разбор ошибок CLI -------------------------------------------------------


def cli_error_code(stderr: str = "", stdout: str = "") -> tuple[str | None, str]:
    """Код и текст отказа `herdr` CLI.

    `print_response` Herdr при ошибке печатает в stderr JSON
    `{"id":…,"error":{"code":…,"message":…}}` и выходит с кодом 1. Сначала
    разбирается JSON; при невалидном JSON — подстроковый fallback по
    известным кодам.
    """
    for text in (stderr or "", stdout or ""):
        stripped = (text or "").strip()
        if not stripped:
            continue
        # Печать Herdr — одна строка JSON; на случай обёртки пробуем ещё
        # последнюю строку вывода.
        for attempt in (stripped, stripped.splitlines()[-1].strip()):
            if not attempt.startswith("{"):
                continue
            try:
                data = json.loads(attempt)
            except json.JSONDecodeError:
                continue
            if isinstance(data, dict) and isinstance(data.get("error"), dict):
                error = data["error"]
                code = error.get("code")
                message = error.get("message")
                return (str(code) if code else None), str(message or "")
    known = (
        "input_guard_cancelled_inflight",
        "input_guard_active",
        "agent_blocked",
        "agent_prompt_lost",
        "agent_prompt_failed",
        "prompt_outbox_full",
        "delivery_conflict",
        "pty_input_queue_full",
        "invalid_request",
        "agent_not_found",
        "agent_not_ready",
    )
    haystack = f"{stderr or ''}\n{stdout or ''}"
    for code in known:
        if code in haystack:
            return code, haystack.strip()
    return None, haystack.strip()


def main(argv: list[str] | None = None) -> int:
    """`herdr_prompt.py call <метод> [<json-параметры>] [--timeout-s N] [--path P]`."""
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] in ("-h", "--help"):
        print(USAGE)
        return 0
    if not argv or argv[0] != "call" or len(argv) < 2:
        print(USAGE, file=sys.stderr)
        return 2
    method = argv[1]
    rest = argv[2:]
    timeout_s = DEFAULT_TIMEOUT_S
    path = None
    positional: list[str] = []
    index = 0
    while index < len(rest):
        item = rest[index]
        if item == "--timeout-s":
            timeout_s = float(rest[index + 1])
            index += 2
        elif item == "--path":
            path = rest[index + 1]
            index += 2
        else:
            positional.append(item)
            index += 1
    params = json.loads(positional[0]) if positional else {}
    try:
        result = call(method, params, timeout_s=timeout_s, path=path)
    except HerdrRpcError as error:
        print(json.dumps({"error": {"code": error.code, "message": error.message}}, ensure_ascii=False))
        return 3
    except HerdrTransportError as error:
        print(f"herdr_prompt: {error}", file=sys.stderr)
        return 4
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
