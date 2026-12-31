"""Проверки структурной доставки событий `agent-run.py`.

Запуск: `python3 -I scripts/tests/test_agent_run.py`.

Окружение теста: временный `AGENT_RUN_ROOT`, подставной исполняемый `herdr`
в `PATH` (журнал вызовов, управляемые ответы файлами в `$FAKE_DIR`) и mock
Herdr на временном Unix-сокете (одно соединение — один запрос — один ответ,
как в §6.1.3 `final.md`). Ожидания — событийные (файлы-отметки, сокет, конец
процесса); у каждого теста есть внешний предел по `SIGALRM`.
"""

import importlib.util
import itertools
import json
import os
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

SCRIPTS = Path(__file__).resolve().parents[1]
SCRIPT = SCRIPTS / "agent-run.py"

SPEC = importlib.util.spec_from_file_location("agent_run", SCRIPT)
assert SPEC and SPEC.loader
ar = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ar)

TEST_LIMIT_S = 90

FAKE_HERDR = r'''#!/usr/bin/env python3
"""Подставной herdr: журнал argv, управляемые ответы файлами в $FAKE_DIR."""
import json
import os
import sys
import time
from pathlib import Path

FAKE = Path(os.environ["FAKE_DIR"])
argv = sys.argv[1:]
with open(FAKE / "herdr.log", "a", encoding="utf-8") as log:
    log.write(json.dumps(argv, ensure_ascii=False) + "\n")


def read(name, default=""):
    try:
        return (FAKE / name).read_text(encoding="utf-8")
    except OSError:
        return default


def marker(text):
    with open(FAKE / "markers.log", "a", encoding="utf-8") as log:
        log.write(text + "\n")


cmd = argv[:2]
if cmd == ["agent", "list"]:
    print(read("agent_list.json", '{"result":{"agents":[]}}'))
    sys.exit(0)
if cmd == ["agent", "get"]:
    if (FAKE / "get_missing").exists():
        print('{"error":{"code":"agent_not_found"}}', file=sys.stderr)
        sys.exit(1)
    print(read("agent_get.json", '{"result":{"agent":{"agent_status":"idle"}}}'))
    sys.exit(0)
if cmd == ["agent", "prompt"]:
    pane = argv[2] if len(argv) > 2 else ""
    marker("enter\t%s\t%d" % (pane, os.getpid()))
    gate = FAKE / "prompt_gate"
    while gate.exists():
        time.sleep(0.01)
    marker("exit\t%s\t%d" % (pane, os.getpid()))
    mode = read("prompt_mode", "ok").strip()
    if mode == "ok":
        print('{"result":{"ok":true}}')
        sys.exit(0)
    print(json.dumps({"error": {"code": mode, "message": "m"}}), file=sys.stderr)
    sys.exit(1)
if cmd == ["pane", "read"]:
    print(read("screen.txt", ""))
    sys.exit(0)
if cmd == ["pane", "send-text"] and (FAKE / "send_text_error").exists():
    print(json.dumps({"error": {"code": read("send_text_error").strip(), "message": "m"}}), file=sys.stderr)
    sys.exit(1)
if cmd == ["pane", "send-keys"] and (FAKE / "send_keys_error").exists():
    print(json.dumps({"error": {"code": read("send_keys_error").strip(), "message": "m"}}), file=sys.stderr)
    sys.exit(1)
if cmd == ["workspace", "create"]:
    print('{"result":{"workspace":{"workspace_id":"w9","tokens":{"symbol":"X"}},"root_pane":{"pane_id":"w9:p2"}}}')
    sys.exit(0)
if cmd == ["workspace", "list"]:
    print('{"result":{"workspaces":[]}}')
    sys.exit(0)
print('{"result":{}}')
sys.exit(0)
'''

AGENT_LIST_BOTH = json.dumps(
    {
        "result": {
            "agents": [
                {"name": "parent1", "workspace_id": "w1", "pane_id": "w1:p1", "agent": "pi", "interactive_ready": True},
                {"name": "parent2", "workspace_id": "w2", "pane_id": "w2:p1", "agent": "pi", "interactive_ready": True},
            ]
        }
    }
)

IDLE = '{"result":{"agent":{"agent_status":"idle","state_change_seq":1}}}'
BLOCKED = '{"result":{"agent":{"agent_status":"blocked","state_change_seq":2}}}'


def result(request: dict, payload: dict) -> dict:
    return {"id": request["id"], "result": payload}


def error(request: dict, code: str, message: str = "m") -> dict:
    return {"id": request["id"], "error": {"code": code, "message": message}}


class MockHerdr:
    """Сокет-сервер с outbox, guard и управляемыми отказами."""

    def __init__(self, **options):
        self.requests: list[dict] = []
        self.outbox: dict[str, dict] = {}
        self.prompt_status_supported = options.get("prompt_status_supported", True)
        self.guard_supported = options.get("guard_supported", True)
        self.structured_consumer = options.get("structured_consumer", True)
        self.guard = options.get("guard")
        self.default_status = options.get("default_status", "queued")
        self.enqueue_error = options.get("enqueue_error")
        self.drop_response_ids: set[str] = set(options.get("drop_response_ids", ()))
        self.on_enqueue = options.get("on_enqueue")
        self.raw_writes = 0
        self.hold = threading.Event()
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "herdr.sock")
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.bind(self.path)
        self.sock.listen(16)
        self.sock.settimeout(0.2)
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def handle(self, request: dict):
        method = request.get("method")
        params = request.get("params") or {}
        self.requests.append(request)
        if method == "agent.prompt_status":
            if not self.prompt_status_supported:
                return error(request, "invalid_request", "unknown method")
            payload = {
                "supported": True,
                "state_version": 1,
                "structured_consumer": self.structured_consumer,
                "counts": {"queued": len(self.outbox), "inflight": 0, "in_memory": 0},
            }
            delivery_id = params.get("delivery_id")
            if delivery_id and delivery_id in self.outbox:
                record = self.outbox[delivery_id]
                payload["entry"] = {
                    "delivery_id": delivery_id,
                    "status": record["status"],
                    "queue_seq": record["queue_seq"],
                    "attempts": 0,
                    "body_hash": record["body_hash"],
                }
            return result(request, payload)
        if method == "pane.input_guard.status":
            if not self.guard_supported:
                return error(request, "invalid_request", "unknown method")
            return result(
                request,
                {
                    "supported": True,
                    "state_version": 1,
                    "guard": self.guard,
                    "outbox_queued_count": len(self.outbox),
                    "structured_consumer": self.structured_consumer,
                },
            )
        if method == "agent.prompt":
            if not params.get("queue"):
                self.raw_writes += 1
                return result(request, {"ok": True})
            if self.enqueue_error:
                return error(request, self.enqueue_error)
            delivery_id = params.get("delivery_id")
            body = params.get("text")
            if delivery_id in self.outbox:
                record = self.outbox[delivery_id]
                if record["body"] != body:
                    return error(request, "delivery_conflict", "body hash mismatch")
                status = record["status"]
            else:
                self.outbox[delivery_id] = {
                    "status": self.default_status,
                    "body": body,
                    "body_hash": "h-" + str(len(self.outbox)),
                    "queue_seq": len(self.outbox) + 1,
                }
                status = self.default_status
                if self.on_enqueue:
                    self.on_enqueue(request)
            if delivery_id in self.drop_response_ids:
                self.drop_response_ids.discard(delivery_id)
                return None  # запись применена, ответа нет
            return result(
                request,
                {
                    "delivery_id": delivery_id,
                    "queue_status": status,
                    "queue_seq": self.outbox[delivery_id]["queue_seq"],
                    "state_version": 1,
                },
            )
        return error(request, "invalid_request", "unknown method")

    def _serve(self) -> None:
        while not self.stop.is_set():
            try:
                conn, _ = self.sock.accept()
            except (TimeoutError, socket.timeout):
                continue
            except OSError:
                return
            with conn:
                conn.settimeout(5)
                buffer = bytearray()
                try:
                    while b"\n" not in buffer:
                        chunk = conn.recv(65536)
                        if not chunk:
                            break
                        buffer += chunk
                    if b"\n" not in buffer:
                        continue
                    request = json.loads(bytes(buffer.split(b"\n", 1)[0]).decode("utf-8"))
                except (OSError, json.JSONDecodeError, UnicodeDecodeError):
                    continue
                try:
                    response = self.handle(request)
                except Exception as failure:  # noqa: BLE001 — mock
                    response = error(request, "mock_failure", str(failure))
                if response is None:
                    continue
                try:
                    conn.sendall(json.dumps(response).encode("utf-8") + b"\n")
                except OSError:
                    continue

    def methods(self) -> list[str]:
        return [request.get("method") for request in self.requests]

    def close(self) -> None:
        self.stop.set()
        self.hold.set()
        try:
            self.sock.close()
        except OSError:
            pass
        self.thread.join(timeout=3)
        self.tmp.cleanup()


class Base(unittest.TestCase):
    def setUp(self) -> None:
        def limit(signum, frame):  # noqa: ANN001 — внешний предел прогона
            raise TimeoutError("тест превысил внешний предел")

        signal.signal(signal.SIGALRM, limit)
        signal.alarm(TEST_LIMIT_S)
        self.addCleanup(signal.alarm, 0)

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / ".labs" / ".state" / "agents").mkdir(parents=True)
        (self.root / ".labs" / ".state" / "events").mkdir(parents=True)
        self.fake = self.root / "fake"
        self.fake.mkdir()
        self.bin = self.root / "bin"
        self.bin.mkdir()
        fake_herdr = self.bin / "herdr"
        fake_herdr.write_text(FAKE_HERDR, encoding="utf-8")
        fake_herdr.chmod(fake_herdr.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

        self.saved_env = dict(os.environ)
        self.addCleanup(self._restore_env)
        os.environ["AGENT_RUN_ROOT"] = str(self.root)
        os.environ["FAKE_DIR"] = str(self.fake)
        os.environ["PATH"] = f"{self.bin}:{os.environ.get('PATH', '')}"
        os.environ["HERDR_ENV"] = "1"
        os.environ["HERDR_WORKSPACE_ID"] = "w1"
        os.environ["HERDR_SOCKET_PATH"] = str(self.fake / "нет.sock")

        self.spawned: list[list[str]] = []
        self._real_spawn = ar.spawn_detached
        ar.spawn_detached = lambda args: self.spawned.append(list(args))
        self.addCleanup(setattr, ar, "spawn_detached", self._real_spawn)

        self.server: MockHerdr | None = None
        self.write("agent_list.json", AGENT_LIST_BOTH)
        self.write("agent_get.json", IDLE)

    def _restore_env(self) -> None:
        os.environ.clear()
        os.environ.update(self.saved_env)

    # --- окружение ---------------------------------------------------------

    def start_server(self, **options) -> MockHerdr:
        server = MockHerdr(**options)
        self.addCleanup(server.close)
        self.server = server
        os.environ["HERDR_SOCKET_PATH"] = server.path
        return server

    def write(self, name: str, content: str) -> None:
        (self.fake / name).write_text(content, encoding="utf-8")

    def remove(self, name: str) -> None:
        try:
            (self.fake / name).unlink()
        except FileNotFoundError:
            pass

    def make_event(self, name: str = "e1", parent: str = "w1", **extra) -> dict:
        record = {
            "name": name,
            "parent": parent,
            "workspace": "w9",
            "model": "m",
            "role": "worker",
            "symbol": "X",
        }
        event = ar.emit_event(record, "succeeded", "сводка", "/tmp/report.md", extra=extra or None)
        assert event is not None
        return event

    def event(self, name: str = "e1") -> dict:
        data = ar.read_json(ar.event_path_for(name))
        assert data is not None
        return data

    def calls(self) -> list[list[str]]:
        path = self.fake / "herdr.log"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def legacy_prompts(self) -> list[list[str]]:
        return [call for call in self.calls() if call[:2] == ["agent", "prompt"]]

    def markers(self) -> list[list[str]]:
        path = self.fake / "markers.log"
        if not path.exists():
            return []
        return [line.split("\t") for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def manual_notifications(self) -> list[list[str]]:
        return [
            call
            for call in self.calls()
            if call[:2] == ["notification", "show"] and "ручной проверки" in " ".join(call)
        ]

    def assert_no_ctrl_c_or_close(self) -> None:
        for call in self.calls():
            self.assertNotIn("ctrl+c", call, "ни одного ctrl+c")
            self.assertNotEqual(call[:2], ["workspace", "close"], "workspace не закрывается")

    def wait_for(self, predicate, what: str, timeout: float = 30.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(0.01)
        self.fail(f"не дождались события: {what}")

    def deliver(self, name: str | None = None, *, pending: bool = False, parent: str | None = None, sweep: bool = False):
        args = SimpleNamespace(name=name, pending=pending, parent=parent, sweep=sweep, timeout_ms=2000)
        return ar.cmd_deliver(args)

    def cli(self, *args: str, timeout: int = 60) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-I", str(SCRIPT), *args],
            capture_output=True,
            text=True,
            env=dict(os.environ),
            timeout=timeout,
        )

    def cli_popen(self, *args: str) -> subprocess.Popen:
        return subprocess.Popen(
            [sys.executable, "-I", str(SCRIPT), *args],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=dict(os.environ),
        )


class NudgeAndStartTest(Base):
    """§12.4 п. 2: guard/blocked не эскалируются и не убивают панель."""

    def assert_no_raw_input(self) -> None:
        for call in self.calls():
            self.assertNotIn("send-keys", call, "ни одного send-keys")
            self.assertNotIn("ctrl+c", call, "ни одного ctrl+c")
            self.assertNotIn("send-text", call, "ни одного send-text")

    def test_nudge_deferred_on_active_guard(self) -> None:
        self.start_server(guard={"state": "active", "active_questions": ["q1"]})
        outcome, detail = ar.nudge_child("w1:p1", 1000)
        self.assertEqual(outcome, "deferred")
        self.assertTrue(detail)
        self.assertEqual(self.legacy_prompts(), [])
        self.assert_no_raw_input()

    def test_nudge_deferred_on_blocked(self) -> None:
        self.start_server()
        self.write("agent_get.json", BLOCKED)
        outcome, _ = ar.nudge_child("w1:p1", 1000)
        self.assertEqual(outcome, "deferred")
        self.assertEqual(self.legacy_prompts(), [])
        self.assert_no_raw_input()

    def test_nudge_deferred_on_input_guard_active_response(self) -> None:
        self.start_server()
        self.write("prompt_mode", "input_guard_active")
        outcome, detail = ar.nudge_child("w1:p1", 1000)
        self.assertEqual(outcome, "deferred")
        self.assertIn("input_guard_active", detail)
        self.assertEqual(len(self.legacy_prompts()), 1, "nudge — одним вызовом agent prompt")
        self.assert_no_raw_input()

    def test_nudge_sent_with_single_agent_prompt(self) -> None:
        self.start_server()
        outcome, _ = ar.nudge_child("w1:p1", 1000)
        self.assertEqual(outcome, "sent")
        prompts = self.legacy_prompts()
        self.assertEqual(len(prompts), 1)
        self.assertEqual(prompts[0][2], "w1:p1")
        self.assert_no_raw_input()

    def test_supervise_does_not_escalate_on_deferred_nudge(self) -> None:
        self.start_server(guard={"state": "active"})
        ar.atomic_json(
            ar.agents_dir() / "kid.json",
            {"name": "kid", "pane": "w9:p2", "parent": "w1", "workspace": "w9", "status": "working"},
        )
        counter = itertools.count()
        escalated: list[str] = []
        real_finished = ar.supervise_finished
        real_escalate = ar.supervise_escalate
        real_reconcile = ar.reconcile_and_drive_deliveries
        ar.supervise_finished = lambda name: next(counter) >= 3
        ar.supervise_escalate = lambda *a, **k: escalated.append(a[0]) or 0
        ar.reconcile_and_drive_deliveries = lambda *a, **k: 0
        # Подмены снимаются исходными значениями: иначе они текут в другие тесты.
        self.addCleanup(setattr, ar, "supervise_finished", real_finished)
        self.addCleanup(setattr, ar, "supervise_escalate", real_escalate)
        self.addCleanup(setattr, ar, "reconcile_and_drive_deliveries", real_reconcile)
        args = SimpleNamespace(nudges=2, quantum_ms=1000, nudge_timeout_ms=1000)
        self.assertEqual(ar.supervise_loop("kid", args), 0)
        self.assertEqual(escalated, [], "отложенное подталкивание не эскалируется")
        record = ar.read_json(ar.agents_dir() / "kid.json")
        self.assertNotEqual(record.get("status"), "failed")
        self.assertIsNone(ar.read_json(ar.event_path_for("kid")))
        self.assert_no_raw_input()

    def start_agent(self, name: str = "kid"):
        self.write(
            "agent_list.json",
            json.dumps(
                {
                    "result": {
                        "agents": [
                            {"name": name, "workspace_id": "w9", "pane_id": "w9:p2", "agent": "pi", "interactive_ready": True}
                        ]
                    }
                }
            ),
        )
        task = self.root / "task.md"
        task.write_text("задача", encoding="utf-8")
        args = SimpleNamespace(
            name=name,
            model="m",
            thinking="low",
            task=str(task),
            report=None,
            role="worker",
            cwd=None,
            parent="w1",
            symbol="X",
            start_timeout_ms=1000,
            no_supervise=True,
        )
        return ar.cmd_start(args)

    def test_start_launch_blocked_on_active_guard(self) -> None:
        self.start_server(guard={"state": "active"})
        self.assertEqual(self.start_agent(), 0)
        record = ar.read_json(ar.agents_dir() / "kid.json")
        self.assertEqual(record["status"], "launch_blocked")
        self.assertIn("Прочитай файл задачи целиком", record["pending_prompt"])
        self.assertEqual(record["pending_prompt_state"], "pending")
        self.assertEqual(self.legacy_prompts(), [])
        self.assert_no_raw_input()
        self.assertEqual([c for c in self.calls() if c[:2] == ["workspace", "close"]], [])

    def test_start_launch_blocked_on_blocked_agent(self) -> None:
        self.start_server()
        self.write("agent_get.json", BLOCKED)
        self.assertEqual(self.start_agent(), 0)
        record = ar.read_json(ar.agents_dir() / "kid.json")
        self.assertEqual(record["status"], "launch_blocked")
        self.assertTrue(record["pending_prompt"])
        self.assert_no_raw_input()
        self.assertEqual([c for c in self.calls() if c[:2] == ["workspace", "close"]], [])

    def test_start_launch_blocked_on_input_guard_active_send_text(self) -> None:
        self.start_server()
        self.write("send_text_error", "input_guard_active")
        self.assertEqual(self.start_agent(), 0)
        record = ar.read_json(ar.agents_dir() / "kid.json")
        self.assertEqual(record["status"], "launch_blocked")
        self.assertTrue(record["pending_prompt"])
        self.assertEqual([c for c in self.calls() if c[:2] == ["pane", "send-keys"]], [])
        self.assert_no_ctrl_c_or_close()

    def test_pending_prompt_delivered_after_guard_cleared(self) -> None:
        server = self.start_server(guard={"state": "active"})
        self.start_agent()
        record = ar.read_json(ar.agents_dir() / "kid.json")
        self.assertEqual(record["status"], "launch_blocked")
        server.guard = None
        ar.reconcile_and_drive_deliveries(parent_filter="w1")
        prompts = self.legacy_prompts()
        self.assertEqual(len(prompts), 1, "pending_prompt — одним вызовом agent prompt")
        self.assertEqual(prompts[0][2], "w9:p2")
        self.assertIn("Прочитай файл задачи целиком", prompts[0][3])
        record = ar.read_json(ar.agents_dir() / "kid.json")
        self.assertIsNone(record.get("pending_prompt"))
        self.assertEqual(record["status"], "working")


class ProbeTest(Base):
    """§12.4 п. 3: обязательный read-only probe перед `queue: true`."""

    def test_old_server_never_receives_queue_true(self) -> None:
        server = self.start_server(prompt_status_supported=False, guard_supported=False)
        self.make_event("e1")
        self.deliver("e1")
        self.assertNotIn("agent.prompt", server.methods(), "queue: true старому серверу не отправляется")
        self.assertEqual(server.raw_writes, 0)
        self.assertEqual(len(self.legacy_prompts()), 1, "выбрана legacy-ветка")
        event = self.event("e1")
        self.assertEqual(event["delivery_state"], "submitted_unconfirmed")
        self.assertFalse(event.get("structured_attempted"))

    def test_unreachable_socket_keeps_pending_without_blind_legacy(self) -> None:
        self.make_event("e1")
        self.deliver("e1")
        event = self.event("e1")
        self.assertEqual(event["delivery_state"], "pending")
        self.assertEqual(event["deferred_reason"], "herdr_socket_unreachable")
        self.assertIsNone(event.get("delivered_at"))
        self.assertEqual(self.legacy_prompts(), [], "слепой legacy PTY отправки нет")

    def test_transport_failure_on_probe_defers_even_for_attempted_event(self) -> None:
        server = self.start_server()
        self.make_event("e1")
        self.deliver("e1")
        self.assertEqual(self.event("e1")["delivery_state"], "queued")
        os.environ["HERDR_SOCKET_PATH"] = str(self.fake / "нет.sock")
        self.deliver("e1")
        event = self.event("e1")
        self.assertEqual(event["deferred_reason"], "herdr_socket_unreachable")
        self.assertEqual(self.legacy_prompts(), [])
        self.assertEqual(len(server.outbox), 1)


class StructuredTest(Base):
    """§12.4 п. 4: structured-путь, стабильный delivery_id, смысл delivered_at."""

    def test_enqueue_params_and_sticky_flag_written_before_rpc(self) -> None:
        observed: dict = {}

        def on_enqueue(request: dict) -> None:
            observed["file"] = ar.read_json(ar.event_path_for("e1"))
            observed["request"] = request

        server = self.start_server(on_enqueue=on_enqueue)
        self.make_event("e1")
        self.deliver("e1")
        self.assertIn("file", observed, "enqueue дошёл до сервера")
        on_disk = observed["file"]
        params = observed["request"]["params"]
        self.assertTrue(on_disk["structured_attempted"], "флаг на диске до RPC")
        self.assertEqual(on_disk["delivery_id"], params["delivery_id"])
        self.assertEqual(params["target"], "w1:p1")
        self.assertIs(params["queue"], True)
        self.assertEqual(params["text"], on_disk["delivery_body"])
        self.assertEqual(params["metadata"]["event_name"], "e1")
        self.assertEqual(params["metadata"]["source"], "duty")
        self.assertNotIn("force", params)
        event = self.event("e1")
        self.assertEqual(event["delivery_state"], "queued")
        self.assertIsNone(event.get("delivered_at"))
        self.assertEqual(self.legacy_prompts(), [])
        self.assertEqual(len(server.outbox), 1)

    def test_delivery_id_stable_across_processes(self) -> None:
        server = self.start_server()
        self.make_event("e1")
        self.make_event("e2")
        for _ in range(3):
            done = self.cli("deliver", "e1")
            self.assertEqual(done.returncode, 0, done.stderr)
        self.cli("deliver", "e2")
        file_id = self.event("e1")["delivery_id"]
        self.assertNotEqual(file_id, self.event("e2")["delivery_id"])
        seen = {
            request["params"]["delivery_id"]
            for request in server.requests
            if request["method"] in ("agent.prompt", "agent.prompt_status")
        }
        self.assertEqual(seen, {file_id, self.event("e2")["delivery_id"]})
        enqueues = [r for r in server.requests if r["method"] == "agent.prompt"]
        self.assertTrue(enqueues)
        for request in enqueues:
            self.assertEqual(request["params"]["delivery_id"], file_id if request["params"]["metadata"]["event_name"] == "e1" else self.event("e2")["delivery_id"])

    def test_status_mirror_and_no_reenqueue(self) -> None:
        server = self.start_server()
        self.make_event("e1")
        self.deliver("e1")
        delivery_id = self.event("e1")["delivery_id"]
        body = self.event("e1")["delivery_body"]
        enqueues = len([r for r in server.requests if r["method"] == "agent.prompt"])
        self.assertEqual(enqueues, 1)
        for status in ("inflight", "in_memory"):
            server.outbox[delivery_id]["status"] = status
            self.deliver("e1")
            event = self.event("e1")
            self.assertEqual(event["delivery_state"], status)
            self.assertIsNone(event.get("delivered_at"), "до persisted delivered_at пуст")
            self.assertTrue(event.get("queued_at"))
        self.assertEqual(
            len([r for r in server.requests if r["method"] == "agent.prompt"]),
            1,
            "при известном queued/inflight/in_memory лишнего enqueue нет",
        )
        self.assertEqual(self.event("e1")["delivery_body"], body, "текст не перезаписывается")

    def test_persisted_sets_delivered_at_and_quality(self) -> None:
        server = self.start_server()
        self.make_event("e1")
        self.deliver("e1")
        delivery_id = self.event("e1")["delivery_id"]
        server.outbox[delivery_id]["status"] = "persisted"
        self.deliver("e1")
        event = self.event("e1")
        self.assertEqual(event["delivery_state"], "persisted")
        self.assertTrue(event["persisted_at"])
        self.assertTrue(event["delivered_at"])
        self.assertEqual(event["delivery_quality"], "persisted_session_entry")
        self.assertTrue(ar.is_final(event))
        self.assertIsNone(event.get("acknowledged_at"))

    def test_idempotent_enqueue_returning_persisted(self) -> None:
        server = self.start_server()
        self.make_event("e1")
        delivery_id = self.event("e1")["delivery_id"]
        server.outbox[delivery_id] = {
            "status": "persisted",
            "body": self.event("e1")["delivery_body"],
            "body_hash": "h",
            "queue_seq": 1,
        }
        event = self.event("e1")
        event["structured_attempted"] = True
        ar.atomic_json(ar.event_path_for("e1"), event)
        self.deliver("e1")
        event = self.event("e1")
        self.assertEqual(event["delivery_state"], "persisted")
        self.assertTrue(event["delivered_at"])
        self.assertEqual(event["delivery_quality"], "persisted_session_entry")

    def test_ack_is_only_source_of_acknowledged_at(self) -> None:
        self.start_server()
        self.make_event("e1")
        self.deliver("e1")
        self.assertIsNone(self.event("e1").get("acknowledged_at"))
        done = self.cli("events", "--ack", "e1")
        self.assertEqual(done.returncode, 0, done.stderr)
        event = self.event("e1")
        self.assertTrue(event["acknowledged_at"])
        self.assertEqual(event["delivery_state"], "queued")
        self.assertTrue(event["delivery_id"])

    def test_outbox_full_keeps_pending_and_retries_structured(self) -> None:
        server = self.start_server(enqueue_error="prompt_outbox_full")
        self.make_event("e1")
        self.deliver("e1")
        event = self.event("e1")
        self.assertEqual(event["delivery_state"], "pending")
        self.assertEqual(event["deferred_reason"], "prompt_outbox_full")
        self.assertTrue(event["structured_attempted"])
        server.enqueue_error = None
        self.deliver("e1")
        self.assertEqual(self.event("e1")["delivery_state"], "queued")
        self.assertEqual(self.legacy_prompts(), [])

    def test_delivery_conflict_needs_manual(self) -> None:
        server = self.start_server()
        self.make_event("e1")
        event = self.event("e1")
        event["structured_attempted"] = True
        ar.atomic_json(ar.event_path_for("e1"), event)
        server.outbox[event["delivery_id"]] = {
            "status": "queued",
            "body": "чужое тело",
            "body_hash": "h",
            "queue_seq": 1,
        }
        self.deliver("e1")
        event = self.event("e1")
        self.assertEqual(event["delivery_state"], "needs_manual")
        self.assertEqual(self.legacy_prompts(), [])


class LegacyTest(Base):
    """§12.4 п. 5: исходы legacy-ветки и `is_final()`."""

    def setUp(self) -> None:
        super().setUp()
        self.start_server(prompt_status_supported=False, guard_supported=False)

    def test_success_is_final_and_never_resent(self) -> None:
        self.make_event("e1")
        self.deliver("e1")
        event = self.event("e1")
        self.assertEqual(event["delivery_state"], "submitted_unconfirmed")
        self.assertEqual(event["delivery_quality"], "pty_echo_unconfirmed")
        self.assertTrue(event["submitted_at"])
        self.assertTrue(event["delivered_at"])
        self.assertTrue(ar.is_final(event))
        self.assertEqual(len(self.legacy_prompts()), 1)
        self.deliver("e1", pending=True, parent="w1")
        ar.reconcile_and_drive_deliveries(parent_filter="w1")
        self.assertEqual(len(self.legacy_prompts()), 1, "повторов agent prompt нет")

    def test_legacy_text_is_single_line_and_short(self) -> None:
        self.make_event("e1", summary="сводка\nс переводом строки")
        self.deliver("e1")
        prompt = self.legacy_prompts()[0]
        text = prompt[3]
        self.assertNotIn("\n", text)
        self.assertLess(len(text), 900)
        self.assertIn(str(ar.event_path_for("e1")), text)
        self.assertIn("--ack e1", text)
        self.assertIn("--wait", prompt)
        self.assertIn("--until", prompt)

    def test_blocked_defers_without_ctrl_c(self) -> None:
        self.write("prompt_mode", "agent_blocked")
        self.make_event("e1")
        self.deliver("e1")
        event = self.event("e1")
        self.assertEqual(event["delivery_state"], "pending")
        self.assertIsNone(event.get("delivered_at"))
        self.assertEqual(event["deferred_reason"], "guard_or_blocked")
        self.assertNotIn("delivery_error", event)
        for call in self.calls():
            self.assertNotIn("ctrl+c", call)

    def test_input_guard_active_defers(self) -> None:
        self.write("prompt_mode", "input_guard_active")
        self.make_event("e1")
        self.deliver("e1")
        event = self.event("e1")
        self.assertEqual(event["delivery_state"], "pending")
        self.assertEqual(event["deferred_reason"], "guard_or_blocked")
        self.assertIsNone(event.get("delivered_at"))

    def test_active_guard_before_send_defers(self) -> None:
        server = self.server
        server.guard_supported = True
        server.guard = {"state": "suspended_dead_owner"}
        self.make_event("e1")
        self.deliver("e1")
        event = self.event("e1")
        self.assertEqual(event["delivery_state"], "pending")
        self.assertEqual(event["deferred_reason"], "guard_or_blocked")
        self.assertEqual(self.legacy_prompts(), [], "при активном guard байт не отправлено")

    def test_unknown_parent_defers(self) -> None:
        self.write("agent_get.json", '{"result":{"agent":{"agent_status":"unknown"}}}')
        self.make_event("e1")
        self.deliver("e1")
        event = self.event("e1")
        self.assertEqual(event["delivery_state"], "pending")
        self.assertEqual(event["deferred_reason"], "parent_unknown")
        self.assertEqual(self.legacy_prompts(), [])

    def test_prompt_lost_needs_manual_and_notifies_once(self) -> None:
        self.write("prompt_mode", "agent_prompt_lost")
        self.make_event("e1")
        self.deliver("e1")
        event = self.event("e1")
        self.assertEqual(event["delivery_state"], "needs_manual")
        self.assertIsNone(event.get("delivered_at"))
        self.assertIn(str(ar.event_path_for("e1")), event["delivery_error"])
        notifications = self.manual_notifications()
        self.assertEqual(len(notifications), 1, "уведомление оператору ровно одно")
        self.deliver("e1", pending=True, parent="w1")
        self.deliver("e1")
        ar.reconcile_and_drive_deliveries(parent_filter="w1")
        self.assertEqual(len(self.legacy_prompts()), 1, "текст никогда не пересылается автоматически")
        self.assertEqual(len(self.manual_notifications()), 1)

    def test_legacy_event_without_state_is_drivable(self) -> None:
        event = self.make_event("e1")
        event.pop("delivery_state", None)
        event.pop("delivery_id", None)
        event.pop("delivery_body", None)
        ar.atomic_json(ar.event_path_for("e1"), event)
        self.deliver("e1", pending=True, parent="w1")
        self.assertEqual(self.event("e1")["delivery_state"], "submitted_unconfirmed")


class LockTest(Base):
    """§12.4 п. 6: per-parent лок и владелец повтора."""

    def setUp(self) -> None:
        super().setUp()
        self.start_server(prompt_status_supported=False, guard_supported=False)

    def test_parallel_delivery_to_two_parents_overlaps(self) -> None:
        self.make_event("e1", parent="w1")
        self.make_event("e2", parent="w2")
        self.write("prompt_gate", "1")
        first = self.cli_popen("deliver", "e1")
        second = self.cli_popen("deliver", "e2")
        self.addCleanup(first.kill)
        self.addCleanup(second.kill)
        self.wait_for(lambda: len([m for m in self.markers() if m[0] == "enter"]) == 2, "оба процесса в критической секции")
        self.assertEqual([m for m in self.markers() if m[0] == "exit"], [], "никто ещё не вышел")
        self.remove("prompt_gate")
        self.assertEqual(first.wait(timeout=60), 0)
        self.assertEqual(second.wait(timeout=60), 0)
        self.assertEqual(self.event("e1")["delivery_state"], "submitted_unconfirmed")
        self.assertEqual(self.event("e2")["delivery_state"], "submitted_unconfirmed")

    def test_same_parent_deliveries_do_not_overlap(self) -> None:
        self.make_event("e1", parent="w1")
        self.make_event("e2", parent="w1")
        self.write("prompt_gate", "1")
        first = self.cli_popen("deliver", "e1")
        second = self.cli_popen("deliver", "e2")
        self.addCleanup(first.kill)
        self.addCleanup(second.kill)
        self.wait_for(lambda: len([m for m in self.markers() if m[0] == "enter"]) >= 1, "первый процесс вошёл")
        self.remove("prompt_gate")
        self.assertEqual(first.wait(timeout=60), 0)
        self.assertEqual(second.wait(timeout=60), 0)
        pattern = [marker[0] for marker in self.markers()]
        self.assertEqual(pattern, ["enter", "exit", "enter", "exit"], "критические секции не пересекаются")

    def test_no_global_lock_file(self) -> None:
        self.make_event("e1", parent="w1")
        self.deliver("e1")
        locks = sorted(path.name for path in ar.events_dir().glob("*.lock"))
        self.assertNotIn(".deliver.lock", locks)
        self.assertIn(".deliver-w1.lock", locks)
        source = SCRIPT.read_text(encoding="utf-8")
        self.assertNotIn('events_dir() / ".deliver.lock"', source)

    def test_pending_owner_delivers_after_children_finished(self) -> None:
        self.make_event("e1", parent="w1")
        self.assertEqual(self.event("e1")["delivery_state"], "pending")
        self.deliver(pending=True, parent="w1")
        event = self.event("e1")
        self.assertEqual(event["delivery_state"], "submitted_unconfirmed")
        self.assertEqual(len(self.legacy_prompts()), 1)

    def test_pending_owner_skips_busy_parent(self) -> None:
        self.make_event("e1", parent="w1")
        with ar.parent_lock("w1", blocking=True) as acquired:
            self.assertTrue(acquired)
            self.deliver(pending=True, parent="w1")
            self.assertEqual(self.event("e1")["delivery_state"], "pending")
            self.assertEqual(self.legacy_prompts(), [])
        self.deliver(pending=True, parent="w1")
        self.assertEqual(self.event("e1")["delivery_state"], "submitted_unconfirmed")

    def test_legacy_fifo_order(self) -> None:
        self.make_event("e1", parent="w1")
        second = self.event("e1")
        second["finished_at"] = "2030-01-01T00:00:00Z"
        ar.atomic_json(ar.event_path_for("e1"), second)
        self.make_event("e2", parent="w1")
        first = self.event("e2")
        first["finished_at"] = "2020-01-01T00:00:00Z"
        ar.atomic_json(ar.event_path_for("e2"), first)
        self.deliver(pending=True, parent="w1")
        prompts = self.legacy_prompts()
        self.assertEqual(len(prompts), 2)
        self.assertIn("--ack e2", prompts[0][3], "сначала более раннее событие")
        self.assertIn("--ack e1", prompts[1][3])


class LostResponseTest(Base):
    """§12.4 п. 7: потерянный ответ enqueue после фактического применения."""

    def test_lost_response_never_falls_back_to_legacy(self) -> None:
        server = self.start_server()
        self.make_event("e1")
        delivery_id = self.event("e1")["delivery_id"]
        body = self.event("e1")["delivery_body"]
        server.drop_response_ids.add(delivery_id)
        self.cli("deliver", "e1")
        event = self.event("e1")
        self.assertTrue(event["structured_attempted"])
        self.assertEqual(event["delivery_state"], "pending")
        self.assertEqual(event["deferred_reason"], "enqueue_timeout_or_disconnect")
        self.assertEqual(len(server.outbox), 1)

        # Повторы: обычный deliver, deliver --pending, consumer выключен.
        self.cli("deliver", "e1")
        self.cli("deliver", "--pending", "--parent", "w1")
        server.structured_consumer = False
        self.cli("deliver", "e1")
        # Probe недоступен — тоже без legacy.
        saved = os.environ["HERDR_SOCKET_PATH"]
        os.environ["HERDR_SOCKET_PATH"] = str(self.fake / "нет.sock")
        try:
            self.cli("deliver", "--pending", "--parent", "w1")
        finally:
            os.environ["HERDR_SOCKET_PATH"] = saved

        self.assertEqual(self.legacy_prompts(), [], "legacy не вызывается ни разу")
        self.assertEqual(len(server.outbox), 1, "запись outbox с этим delivery_id ровно одна")
        enqueues = [r for r in server.requests if r["method"] == "agent.prompt"]
        self.assertGreaterEqual(len(enqueues), 2, "повторяется идемпотентный structured enqueue")
        for request in enqueues:
            self.assertEqual(request["params"]["delivery_id"], delivery_id)
            self.assertEqual(request["params"]["text"], body)
        self.assertEqual(self.event("e1")["delivery_id"], delivery_id)
        self.assertEqual(self.event("e1")["delivery_body"], body)

    def test_invalid_request_after_attempted_needs_manual(self) -> None:
        server = self.start_server()
        self.make_event("e1")
        delivery_id = self.event("e1")["delivery_id"]
        server.drop_response_ids.add(delivery_id)
        self.cli("deliver", "e1")
        self.assertTrue(self.event("e1")["structured_attempted"])
        server.prompt_status_supported = False
        self.cli("deliver", "e1")
        event = self.event("e1")
        self.assertEqual(event["delivery_state"], "needs_manual")
        self.assertIn("structured outbox", event["delivery_error"])
        self.assertEqual(self.legacy_prompts(), [])
        self.assertTrue(event["delivery_body"], "текст сохранён")
        self.assertEqual(len(server.outbox), 1)

    def test_consumer_false_after_attempted_stays_structured(self) -> None:
        server = self.start_server()
        self.make_event("e1")
        delivery_id = self.event("e1")["delivery_id"]
        server.drop_response_ids.add(delivery_id)
        self.cli("deliver", "e1")
        server.structured_consumer = False
        self.cli("deliver", "--pending", "--parent", "w1")
        self.assertEqual(self.legacy_prompts(), [])
        self.assertEqual(len(server.outbox), 1)
        self.assertNotEqual(self.event("e1")["delivery_state"], "needs_manual")


class EventsAndListTest(Base):
    """§12.4 п. 7/8: короткая синхронизация в `events`/`list`."""

    def queued_event(self) -> str:
        self.make_event("e1")
        self.deliver("e1")
        return self.event("e1")["delivery_id"]

    def test_events_syncs_status_without_sending(self) -> None:
        server = self.start_server()
        delivery_id = self.queued_event()
        server.outbox[delivery_id]["status"] = "persisted"
        before = len(self.legacy_prompts())
        args = SimpleNamespace(ack=None, parent=None, all=True, json=True)
        self.assertEqual(ar.cmd_events(args), 0)
        event = self.event("e1")
        self.assertEqual(event["delivery_state"], "persisted")
        self.assertTrue(event["delivered_at"])
        self.assertEqual(len(self.legacy_prompts()), before, "отправок нет")
        self.assertEqual(server.methods().count("agent.prompt"), 1, "enqueue не повторяется")

    def test_events_does_not_block_on_slow_socket(self) -> None:
        server = self.start_server()
        delivery_id = self.queued_event()
        original = server.handle

        def slow(request: dict):
            if request.get("method") == "agent.prompt_status":
                server.hold.wait(30)
                return None
            return original(request)

        server.handle = slow
        started = time.monotonic()
        args = SimpleNamespace(ack=None, parent=None, all=True, json=True)
        self.assertEqual(ar.cmd_events(args), 0)
        self.assertLess(time.monotonic() - started, 5.0, "короткий срок синхронизации")
        self.assertEqual(self.event("e1")["delivery_state"], "queued", "показано последнее локальное состояние")

    def test_events_does_not_block_on_missing_socket(self) -> None:
        self.start_server()
        self.queued_event()
        os.environ["HERDR_SOCKET_PATH"] = str(self.fake / "нет.sock")
        before = len(self.legacy_prompts())
        args = SimpleNamespace(ack=None, parent=None, all=True, json=True)
        self.assertEqual(ar.cmd_events(args), 0)
        self.assertEqual(len(self.legacy_prompts()), before)

    def test_list_syncs_and_shows_pending_prompt(self) -> None:
        server = self.start_server()
        delivery_id = self.queued_event()
        server.outbox[delivery_id]["status"] = "persisted"
        record = ar.read_json(ar.agents_dir() / "e1.json")
        record["pending_prompt"] = "промпт"
        ar.atomic_json(ar.agents_dir() / "e1.json", record)
        args = SimpleNamespace(json=True)
        self.assertEqual(ar.cmd_list(args), 0)
        self.assertEqual(self.event("e1")["delivery_state"], "persisted")

    def test_events_line_keeps_old_columns_and_adds_state(self) -> None:
        self.start_server()
        self.make_event("e1")
        done = self.cli("events", "--all")
        self.assertEqual(done.returncode, 0, done.stderr)
        line = [item for item in done.stdout.splitlines() if "e1" in item][0]
        columns = line.split("\t")
        self.assertGreaterEqual(len(columns), 5)
        self.assertIn("succeeded", columns[1])
        self.assertEqual(columns[4], "pending")

    def test_ack_keeps_new_fields(self) -> None:
        self.start_server()
        self.make_event("e1")
        self.deliver("e1")
        before = self.event("e1")
        done = self.cli("events", "--ack", "e1")
        self.assertEqual(done.returncode, 0, done.stderr)
        after = self.event("e1")
        for field in ("delivery_id", "delivery_body", "structured_attempted", "delivery_state", "queued_at"):
            self.assertEqual(after.get(field), before.get(field), field)
        self.assertTrue(after["acknowledged_at"])


class EmitEventTest(Base):
    """§7.2: поля события и их сохранность при перезаписи."""

    def test_new_event_has_identity_before_spawn(self) -> None:
        self.start_server()
        record = {"name": "e1", "parent": "w1", "workspace": "w9", "model": "m", "role": "worker"}
        ar.emit_event(record, "succeeded", "сводка", "/tmp/report.md")
        event = self.event("e1")
        self.assertTrue(event["delivery_id"])
        self.assertEqual(event["delivery_state"], "pending")
        self.assertIsNone(event.get("delivered_at"))
        self.assertEqual(self.spawned and self.spawned[0][-2:], ["e1", "--sweep"])

    def test_rewrite_preserves_delivery_fields(self) -> None:
        self.start_server()
        record = {"name": "e1", "parent": "w1", "workspace": "w9", "model": "m", "role": "worker"}
        ar.emit_event(record, "succeeded", "сводка", "/tmp/report.md")
        event = self.event("e1")
        event.update(
            {
                "structured_attempted": True,
                "delivery_state": "needs_manual",
                "delivery_error": "боевая ошибка",
                "operator_notified_at": "2026-01-01T00:00:00Z",
            }
        )
        ar.atomic_json(ar.event_path_for("e1"), event)
        self.spawned.clear()
        ar.emit_event(record, "failed", "другая сводка", "/tmp/report2.md")
        after = self.event("e1")
        self.assertEqual(after["delivery_id"], event["delivery_id"], "второго delivery_id нет")
        self.assertTrue(after["structured_attempted"], "sticky-флаг не сбрасывается")
        self.assertEqual(after["delivery_state"], "needs_manual", "событие не оживляется")
        self.assertEqual(after["delivery_error"], "боевая ошибка")
        self.assertEqual(after["delivery_body"], event["delivery_body"], "тело не переписывается")
        self.assertEqual(self.spawned, [], "needs_manual не запускает доставщик")

    def test_canonical_body_is_deterministic(self) -> None:
        event = {
            "name": "e1",
            "status": "succeeded",
            "summary": "сводка",
            "report": "/tmp/report.md",
            "delivery_id": "d-1",
        }
        first = ar.canonical_body(event, ar.event_path_for("e1"))
        second = ar.canonical_body(dict(event), ar.event_path_for("e1"))
        self.assertEqual(first, second)
        self.assertIn("не ввод пользователя", first)
        self.assertIn("--ack e1", first)
        self.assertIn("d-1", first)

    def test_different_events_get_different_ids(self) -> None:
        self.start_server()
        self.make_event("e1")
        self.make_event("e2")
        self.assertNotEqual(self.event("e1")["delivery_id"], self.event("e2")["delivery_id"])


class ReviewFixesTest(Base):
    """Правки по независимому ревью: владелец повтора, FIFO, guard-состояния."""

    def start_agent(self, name: str = "kid", *, no_supervise: bool = False):
        self.write(
            "agent_list.json",
            json.dumps(
                {
                    "result": {
                        "agents": [
                            {"name": name, "workspace_id": "w9", "pane_id": "w9:p2", "agent": "pi", "interactive_ready": True}
                        ]
                    }
                }
            ),
        )
        task = self.root / "task.md"
        task.write_text("задача", encoding="utf-8")
        args = SimpleNamespace(
            name=name,
            model="m",
            thinking="low",
            task=str(task),
            report=None,
            role="worker",
            cwd=None,
            parent="w1",
            symbol="X",
            start_timeout_ms=1000,
            no_supervise=no_supervise,
        )
        return ar.cmd_start(args)

    def test_unset_socket_path_keeps_attempted_event_drivable(self) -> None:
        """B1: без HERDR_SOCKET_PATH событие со структурной доставкой не теряется."""
        server = self.start_server()
        self.make_event("e1")
        self.deliver("e1")
        self.assertEqual(self.event("e1")["delivery_state"], "queued")
        self.assertTrue(self.event("e1")["structured_attempted"])
        os.environ.pop("HERDR_SOCKET_PATH", None)
        self.deliver("e1")
        event = self.event("e1")
        self.assertEqual(event["delivery_state"], "pending")
        self.assertEqual(event["deferred_reason"], "herdr_socket_unreachable")
        self.assertTrue(ar.is_drivable(event), "событие остаётся в обходе владельца повтора")
        self.assertEqual(self.legacy_prompts(), [], "ни одного legacy-вызова")
        self.assertEqual(self.manual_notifications(), [], "ложного уведомления оператору нет")
        self.assertEqual(len(server.outbox), 1, "запись в outbox не тронута")

    def test_launch_blocked_spawns_supervise(self) -> None:
        """B2: у отложенного стартового промпта есть владелец повтора."""
        self.start_server(guard={"state": "active"})
        self.assertEqual(self.start_agent(no_supervise=False), 0)
        record = ar.read_json(ar.agents_dir() / "kid.json")
        self.assertEqual(record["status"], "launch_blocked")
        self.assertTrue(self.spawned, "сторож запущен")
        self.assertEqual(self.spawned[0][-2:], ["supervise", "kid"])

    def test_supervise_delivers_pending_prompt_without_nudge(self) -> None:
        """B2: сторож не подталкивает, пока стартовый промпт не доставлен."""
        server = self.start_server(guard={"state": "active"})
        self.start_agent(no_supervise=True)
        self.assertEqual(ar.read_json(ar.agents_dir() / "kid.json")["status"], "launch_blocked")
        proc = self.cli_popen("supervise", "kid", "--nudges", "1", "--quantum-ms", "200", "--nudge-timeout-ms", "500")

        def stop() -> None:
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=10)

        self.addCleanup(stop)
        self.wait_for(
            lambda: any("стартовый промпт ещё не доставлен" in line for line in self._supervise_log()),
            "сторож отметил неотправленный промпт",
        )
        self.assertEqual(self.legacy_prompts(), [], "подталкивание не отправлялось")
        server.guard = None
        self.wait_for(lambda: len(self.legacy_prompts()) == 1, "промпт доставлен одним agent prompt")
        prompt = self.legacy_prompts()[0]
        self.assertIn("Прочитай файл задачи целиком", prompt[3])
        self.assertNotIn(ar.NUDGE_TEXT, prompt[3], "вместо задачи не пришёл служебный nudge")
        self.wait_for(
            lambda: (ar.read_json(ar.agents_dir() / "kid.json") or {}).get("pending_prompt") is None,
            "pending_prompt очищен после отправки",
        )
        record = ar.read_json(ar.agents_dir() / "kid.json")
        self.assertEqual(record["status"], "working")

    def _supervise_log(self) -> list[str]:
        path = ar.agents_dir() / "kid.supervise.log"
        if not path.exists():
            return []
        return path.read_text(encoding="utf-8").splitlines()

    def test_sweep_delivers_in_fifo_order(self) -> None:
        """Z4: новое событие не обгоняет старые `pending` того же родителя."""
        self.start_server(prompt_status_supported=False, guard_supported=False)
        self.make_event("a1")
        self.make_event("b2")
        self.deliver("b2", sweep=True)
        prompts = self.legacy_prompts()
        self.assertEqual(len(prompts), 2)
        self.assertIn("--ack a1", prompts[0][3], "сначала более старое событие")
        self.assertIn("--ack b2", prompts[1][3], "затем новое")

    def test_nudge_deferred_on_cancelled_inflight(self) -> None:
        """Z3: отмена посылки гейтом — ожидание пользователя, а не сбой агента."""
        self.start_server()
        self.write("prompt_mode", "input_guard_cancelled_inflight")
        outcome, detail = ar.nudge_child("w1:p1", 1000)
        self.assertEqual(outcome, "deferred")
        self.assertIn("input_guard_cancelled_inflight", detail)

    def test_status_sync_skips_while_parent_lock_is_busy(self) -> None:
        """AD-37: синхронизация статуса в `events`/`list` не блокирует и не пишет."""
        server = self.start_server()
        self.make_event("e1")
        self.deliver("e1")
        self.assertEqual(self.event("e1")["delivery_state"], "queued")
        server.outbox[self.event("e1")["delivery_id"]]["status"] = "persisted"
        with ar.parent_lock("w1", blocking=True):
            started = time.monotonic()
            synced = ar.sync_event_status(self.event("e1"), ar.event_path_for("e1"))
            self.assertLess(time.monotonic() - started, 1.0, "без ожидания лока")
        self.assertEqual(synced["delivery_state"], "queued", "лок занят — показано локальное состояние")
        self.assertEqual(self.event("e1")["delivery_state"], "queued", "файл не переписан")
        ar.sync_event_status(self.event("e1"), ar.event_path_for("e1"))
        self.assertEqual(self.event("e1")["delivery_state"], "persisted", "после освобождения лока статус синхронизирован")

    def test_reconcile_survives_broken_herdr_call(self) -> None:
        """Z6: сбой одного события не прерывает обход владельца повтора."""
        self.start_server(prompt_status_supported=False, guard_supported=False)
        self.make_event("a1")
        self.make_event("b2")
        real = ar.parent_agent_pane
        calls = itertools.count()

        def flaky(parent):
            if next(calls) == 0:
                raise RuntimeError("herdr agent list сломан")
            return real(parent)

        ar.parent_agent_pane = flaky
        self.addCleanup(setattr, ar, "parent_agent_pane", real)
        self.deliver(pending=True, parent="w1")
        first = self.event("a1")
        self.assertIn("сломан", first.get("delivery_error", ""))
        self.assertEqual(self.event("b2")["delivery_state"], "submitted_unconfirmed", "второе событие доставлено")


class AckMirrorTest(Base):
    """D1: ack раньше синхронизации не замораживает `delivery_state`/`delivered_at`.

    Подтверждение модели (`acknowledged_at`) останавливает только управление
    доставкой (не пересылать, не откладывать, не «дожимать»), но не
    зеркалирование статуса записи outbox: `events --all`, `list` и `deliver
    <имя>` обязаны догнать сервер и после ack, а `events --ack` синхронизирует
    статус до записи `acknowledged_at`.
    """

    ACK_AT = "2026-12-31T13:35:00Z"

    def queued(self, name: str = "e1") -> str:
        self.make_event(name)
        self.deliver(name)
        return self.event(name)["delivery_id"]

    def ack_directly(self, name: str = "e1") -> None:
        """Файл таким, каким его оставляла дефектная версия: ack есть, статус не догнан."""
        event = self.event(name)
        event["acknowledged_at"] = self.ACK_AT
        ar.atomic_json(ar.event_path_for(name), event)

    def events_all(self) -> None:
        args = SimpleNamespace(ack=None, parent=None, all=True, json=True)
        self.assertEqual(ar.cmd_events(args), 0)

    def assert_persisted(self, name: str = "e1") -> None:
        event = self.event(name)
        self.assertEqual(event["delivery_state"], "persisted")
        self.assertTrue(event["delivered_at"], "delivered_at заполнен")
        self.assertTrue(event["persisted_at"], "persisted_at заполнен")
        self.assertEqual(event["delivery_quality"], "persisted_session_entry")
        self.assertNotIn("delivery_error", event)
        self.assertNotIn("deferred_reason", event)
        self.assertTrue(event["acknowledged_at"], "ack не потерян")

    # 1. ack до синхронизации -----------------------------------------------

    def test_ack_before_sync_is_caught_up_by_events_all(self) -> None:
        server = self.start_server()
        delivery_id = self.queued()
        server.outbox[delivery_id]["status"] = "persisted"
        self.ack_directly()
        self.assertEqual(self.event()["delivery_state"], "queued")
        self.assertIsNone(self.event()["delivered_at"])
        self.assertFalse(ar.is_settled(self.event()), "ack не считается достигнутым серверным статусом")
        self.events_all()
        self.assert_persisted()
        self.assertEqual(self.event()["acknowledged_at"], self.ACK_AT)
        self.assertEqual(server.methods().count("agent.prompt"), 1, "нового enqueue нет")
        self.assertEqual(self.legacy_prompts(), [])
        self.assertFalse(ar.is_drivable(self.event()), "управление доставкой остановлено")
        self.assertTrue(ar.is_final(self.event()), "для управления событие по-прежнему финально")
        self.assertTrue(ar.is_settled(self.event()), "серверный статус достигнут")

    def test_ack_before_sync_is_caught_up_by_list(self) -> None:
        server = self.start_server()
        delivery_id = self.queued()
        server.outbox[delivery_id]["status"] = "persisted"
        self.ack_directly()
        self.assertEqual(ar.cmd_list(SimpleNamespace(json=True)), 0)
        self.assert_persisted()
        self.assertEqual(server.methods().count("agent.prompt"), 1)

    def test_ack_before_sync_is_caught_up_by_manual_deliver(self) -> None:
        """`deliver <имя>` подтверждённого события только читает статус, ничего не шлёт."""
        server = self.start_server()
        delivery_id = self.queued()
        server.outbox[delivery_id]["status"] = "persisted"
        self.ack_directly()
        self.assertEqual(self.deliver("e1"), 0)
        self.assert_persisted()
        self.assertEqual(server.methods().count("agent.prompt"), 1, "enqueue не повторяется")
        self.assertEqual(self.legacy_prompts(), [])

    def test_ack_while_parent_lock_busy_is_written_without_waiting(self) -> None:
        """Лок занят доставщиком: ack записывается сразу (без синхронизации), догоняет `events --all`."""
        server = self.start_server()
        delivery_id = self.queued()
        server.outbox[delivery_id]["status"] = "persisted"
        with ar.parent_lock("w1", blocking=True):
            probes = server.methods().count("agent.prompt_status")
            done = self.cli("events", "--ack", "e1")
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual(server.methods().count("agent.prompt_status"), probes, "при занятом локе сокет не опрашивается")
        event = self.event()
        self.assertTrue(event["acknowledged_at"], "ack записан даже при занятом локе")
        self.assertEqual(event["delivery_state"], "queued", "синхронизация пропущена — лок был занят")
        self.events_all()
        self.assert_persisted()
        self.assertEqual(server.methods().count("agent.prompt"), 1)

    def test_ack_syncs_status_before_writing_acknowledged_at(self) -> None:
        server = self.start_server()
        delivery_id = self.queued()
        server.outbox[delivery_id]["status"] = "persisted"
        seen: list[dict | None] = []
        original = server.handle

        def spy(request: dict):
            if request.get("method") == "agent.prompt_status":
                seen.append(ar.read_json(ar.event_path_for("e1")))
            return original(request)

        server.handle = spy
        done = self.cli("events", "--ack", "e1")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout.strip(), "ack=e1", "формат вывода не меняется")
        self.assert_persisted()
        self.assertTrue(seen, "probe выполнен")
        self.assertNotIn("acknowledged_at", seen[0], "probe раньше записи ack")
        self.assertLessEqual(self.event()["delivered_at"], self.event()["acknowledged_at"], "delivered_at не позже ack")
        self.assertEqual(server.methods().count("agent.prompt"), 1)
        self.assertEqual(self.legacy_prompts(), [])

    def test_ack_mirrors_non_persisted_status_without_delivered_at(self) -> None:
        server = self.start_server()
        delivery_id = self.queued()
        server.outbox[delivery_id]["status"] = "inflight"
        done = self.cli("events", "--ack", "e1")
        self.assertEqual(done.returncode, 0, done.stderr)
        event = self.event()
        self.assertEqual(event["delivery_state"], "inflight")
        self.assertTrue(event["inflight_at"])
        self.assertIsNone(event.get("delivered_at"), "delivered_at только при persisted")
        self.assertTrue(event["acknowledged_at"])

    def test_ack_of_pending_attempted_event_mirrors_existing_entry(self) -> None:
        """Потерянный ответ enqueue + ack: запись в outbox есть — статус всё равно догоняется."""
        server = self.start_server()
        self.make_event("e1")
        delivery_id = self.event("e1")["delivery_id"]
        server.drop_response_ids.add(delivery_id)
        self.cli("deliver", "e1")
        self.assertEqual(self.event("e1")["delivery_state"], "pending")
        self.assertTrue(self.event("e1")["structured_attempted"])
        self.assertEqual(len(server.outbox), 1)
        server.outbox[delivery_id]["status"] = "persisted"
        done = self.cli("events", "--ack", "e1")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assert_persisted()
        self.assertEqual(server.methods().count("agent.prompt"), 1, "нового enqueue нет")

    # 2. ack после синхронизации --------------------------------------------

    def test_ack_after_sync_keeps_synced_fields(self) -> None:
        server = self.start_server()
        delivery_id = self.queued()
        server.outbox[delivery_id]["status"] = "persisted"
        self.events_all()
        before = self.event()
        self.assertEqual(before["delivery_state"], "persisted")
        probes = server.methods().count("agent.prompt_status")
        done = self.cli("events", "--ack", "e1")
        self.assertEqual(done.returncode, 0, done.stderr)
        after = self.event()
        for field in (
            "delivery_state",
            "delivered_at",
            "persisted_at",
            "queued_at",
            "delivery_quality",
            "delivery_id",
            "delivery_body",
        ):
            self.assertEqual(after[field], before[field], field)
        self.assertTrue(after["acknowledged_at"])
        self.assertEqual(server.methods().count("agent.prompt_status"), probes, "persisted повторно не опрашивается")
        self.assertEqual(server.methods().count("agent.prompt"), 1)

    # 3. после ack — ни дубля, ни «дожимания» ---------------------------------

    def test_acked_event_is_not_driven_by_deliver_or_pending(self) -> None:
        server = self.start_server()
        self.queued()
        self.ack_directly()
        enqueues = server.methods().count("agent.prompt")
        self.assertFalse(ar.is_drivable(self.event()))
        self.assertEqual(self.deliver("e1"), 0)
        self.assertEqual(self.deliver(pending=True, parent="w1"), 0)
        self.assertEqual(ar.reconcile_and_drive_deliveries(parent_filter="w1"), 0, "подтверждённое событие вне обхода владельца повтора")
        self.assertEqual(server.methods().count("agent.prompt"), enqueues, "enqueue не повторяется")
        self.assertEqual(self.legacy_prompts(), [], "legacy не вызывается")
        self.assertEqual(len(server.outbox), 1)
        self.assertEqual(self.event()["delivery_state"], "queued", "сервер всё ещё queued")
        self.assertTrue(self.event()["acknowledged_at"])

    def test_acked_event_keeps_management_finality(self) -> None:
        """defer_event/save_delivery_error/mark_needs_manual после ack файл не меняют."""
        self.start_server()
        self.queued()
        self.ack_directly()
        before = self.event()
        path = ar.event_path_for("e1")
        self.assertEqual(ar.defer_event(path, before, "причина", "ошибка"), 0)
        self.assertEqual(ar.save_delivery_error(path, before, "ошибка"), 0)
        self.assertEqual(ar.mark_needs_manual(path, before, "сообщение"), 0)
        self.assertEqual(self.event(), before, "файл не тронут")
        self.assertEqual(self.manual_notifications(), [], "ложной тревоги нет")

    # 5. остальные состояния и legacy-ветка ----------------------------------

    def test_persisted_with_ack_is_left_alone(self) -> None:
        server = self.start_server()
        delivery_id = self.queued()
        server.outbox[delivery_id]["status"] = "persisted"
        self.events_all()
        before = self.event()
        self.assertEqual(before["delivery_state"], "persisted")
        self.ack_directly()
        probes = server.methods().count("agent.prompt_status")
        self.events_all()
        self.assertEqual(ar.cmd_list(SimpleNamespace(json=True)), 0)
        self.assertEqual(self.deliver("e1"), 0)
        after = self.event()
        self.assertEqual(after, self.event())
        for field in ("delivery_state", "delivered_at", "persisted_at", "delivery_quality"):
            self.assertEqual(after[field], before[field], field)
        self.assertEqual(after["acknowledged_at"], self.ACK_AT)
        self.assertEqual(server.methods().count("agent.prompt_status"), probes, "persisted повторно не опрашивается")

    def test_legacy_event_with_ack_is_left_alone(self) -> None:
        server = self.start_server(prompt_status_supported=False, guard_supported=False)
        self.make_event("e1")
        self.deliver("e1")
        before = self.event()
        self.assertEqual(before["delivery_state"], "submitted_unconfirmed")
        done = self.cli("events", "--ack", "e1")
        self.assertEqual(done.returncode, 0, done.stderr)
        after = self.event()
        for field in ("delivery_state", "delivered_at", "submitted_at", "delivery_quality"):
            self.assertEqual(after[field], before[field], field)
        self.assertTrue(after["acknowledged_at"])
        socket_calls = len(server.requests)
        herdr_calls = len(self.calls())
        self.events_all()
        self.assertEqual(ar.cmd_list(SimpleNamespace(json=True)), 0)
        self.assertEqual(self.deliver("e1"), 0)
        self.assertEqual(self.deliver(pending=True, parent="w1"), 0)
        self.assertEqual(len(server.requests), socket_calls, "по legacy-событию сокет не опрашивается")
        self.assertEqual(len(self.calls()), herdr_calls, "herdr не вызывается")
        self.assertEqual(len(self.legacy_prompts()), 1, "повтора нет")
        self.assertEqual(self.event()["delivery_state"], "submitted_unconfirmed")

    def test_legacy_old_format_event_with_ack(self) -> None:
        """Старый файл без `delivery_state`: ack и `events --all` работают, ничего не отправляется."""
        self.start_server(prompt_status_supported=False, guard_supported=False)
        event = self.make_event("e1")
        for field in ("delivery_state", "delivery_id", "delivery_body"):
            event.pop(field, None)
        ar.atomic_json(ar.event_path_for("e1"), event)
        done = self.cli("events", "--ack", "e1")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue(self.event()["acknowledged_at"])
        self.events_all()
        self.assertEqual(self.deliver("e1"), 0)
        self.assertNotIn("delivery_state", self.event())
        self.assertEqual(self.legacy_prompts(), [], "подтверждённое событие не пересылается")

    def test_legacy_ack_during_send_still_records_outcome(self) -> None:
        """Ack пришёл, пока шла legacy-отправка: её исход всё равно записывается, ack не теряется."""
        self.start_server(prompt_status_supported=False, guard_supported=False)
        self.make_event("e1")
        self.write("prompt_gate", "1")
        proc = self.cli_popen("deliver", "e1")
        self.addCleanup(proc.kill)
        self.wait_for(lambda: any(m[0] == "enter" for m in self.markers()), "legacy-отправка началась")
        done = self.cli("events", "--ack", "e1")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue(self.event()["acknowledged_at"])
        self.remove("prompt_gate")
        self.assertEqual(proc.wait(timeout=60), 0)
        event = self.event()
        self.assertEqual(event["delivery_state"], "submitted_unconfirmed")
        self.assertTrue(event["delivered_at"])
        self.assertTrue(event["submitted_at"])
        self.assertEqual(event["delivery_quality"], "pty_echo_unconfirmed")
        self.assertTrue(event["acknowledged_at"], "ack не потерян")
        self.assertEqual(len(self.legacy_prompts()), 1)
        self.deliver("e1")
        self.deliver(pending=True, parent="w1")
        self.assertEqual(len(self.legacy_prompts()), 1, "повтора нет")

    # устойчивость самого ack -------------------------------------------------

    def test_ack_without_socket_writes_ack_without_herdr_calls(self) -> None:
        self.start_server()
        self.queued()
        os.environ.pop("HERDR_SOCKET_PATH", None)
        herdr_calls = len(self.calls())
        done = self.cli("events", "--ack", "e1")
        self.assertEqual(done.returncode, 0, done.stderr)
        event = self.event()
        self.assertTrue(event["acknowledged_at"])
        self.assertEqual(event["delivery_state"], "queued")
        self.assertEqual(len(self.calls()), herdr_calls, "herdr не вызывается")

    def test_ack_survives_unreachable_socket(self) -> None:
        self.start_server()
        self.queued()
        os.environ["HERDR_SOCKET_PATH"] = str(self.fake / "нет.sock")
        done = self.cli("events", "--ack", "e1")
        self.assertEqual(done.returncode, 0, done.stderr)
        event = self.event()
        self.assertTrue(event["acknowledged_at"])
        self.assertEqual(event["delivery_state"], "queued")

    def test_ack_of_missing_event_fails_as_before(self) -> None:
        self.start_server()
        done = self.cli("events", "--ack", "нет-такого")
        self.assertEqual(done.returncode, 1)
        self.assertIn("не найдено", done.stderr)


if __name__ == "__main__":
    unittest.main()
