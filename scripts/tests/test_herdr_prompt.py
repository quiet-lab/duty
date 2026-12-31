"""Проверки клиента сокета Herdr: `python3 -I scripts/tests/test_herdr_prompt.py`.

Сервер — mock Herdr на временном Unix-сокете (стандартная библиотека): одно
соединение — один запрос — один ответ, как в §6.1.3 `final.md`.
"""

import importlib.util
import json
import os
import py_compile
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path

MODULE = Path(__file__).resolve().parents[1] / "herdr_prompt.py"
SPEC = importlib.util.spec_from_file_location("herdr_prompt", MODULE)
assert SPEC and SPEC.loader
hp = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(hp)


class MockHerdr:
    """Сокет-сервер: `handler(request) -> dict | None`; `None` — закрыть без ответа."""

    def __init__(self, handler):
        self.handler = handler
        self.requests: list[dict] = []
        self.connections = 0
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "herdr.sock")
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.bind(self.path)
        self.sock.listen(8)
        self.sock.settimeout(0.2)
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self) -> None:
        while not self.stop.is_set():
            try:
                conn, _ = self.sock.accept()
            except (TimeoutError, socket.timeout):
                continue
            except OSError:
                return
            with conn:
                self.connections += 1
                conn.settimeout(2)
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
                self.requests.append(request)
                try:
                    response = self.handler(request)
                except Exception as error:  # noqa: BLE001 — mock
                    response = {"id": request.get("id"), "error": {"code": "mock_failure", "message": str(error)}}
                if response is None:
                    continue  # обрыв без ответа
                try:
                    conn.sendall(json.dumps(response).encode("utf-8") + b"\n")
                except OSError:
                    continue  # клиент уже закрыл соединение (таймаут)

    def close(self) -> None:
        self.stop.set()
        try:
            self.sock.close()
        except OSError:
            pass
        self.thread.join(timeout=2)
        self.tmp.cleanup()


def result(request: dict, payload: dict) -> dict:
    return {"id": request["id"], "result": payload}


def error(request: dict, code: str, message: str = "m") -> dict:
    return {"id": request["id"], "error": {"code": code, "message": message}}


class TransportTest(unittest.TestCase):
    def test_result_and_request_shape(self) -> None:
        server = MockHerdr(lambda r: result(r, {"supported": True, "state_version": 7}))
        self.addCleanup(server.close)
        got = hp.call("agent.prompt_status", {"pane_id": "w1:p1"}, path=server.path)
        self.assertEqual(got, {"supported": True, "state_version": 7})
        self.assertEqual(len(server.requests), 1)
        request = server.requests[0]
        self.assertEqual(set(request), {"id", "method", "params"})
        self.assertEqual(request["method"], "agent.prompt_status")
        self.assertEqual(request["params"], {"pane_id": "w1:p1"})
        self.assertIsInstance(request["id"], str)
        self.assertEqual(server.connections, 1, "одно соединение — один запрос")

    def test_error_body_has_code_and_message(self) -> None:
        server = MockHerdr(lambda r: error(r, "prompt_outbox_full", "очередь полна"))
        self.addCleanup(server.close)
        with self.assertRaises(hp.HerdrRpcError) as ctx:
            hp.call("agent.prompt", {"target": "w1:p1"}, path=server.path)
        self.assertEqual(ctx.exception.code, "prompt_outbox_full")
        self.assertEqual(ctx.exception.message, "очередь полна")
        self.assertEqual(ctx.exception.kind, "retry")

    def test_id_mismatch_is_transport_error(self) -> None:
        server = MockHerdr(lambda r: {"id": "чужой", "result": {}})
        self.addCleanup(server.close)
        with self.assertRaises(hp.HerdrTransportError):
            hp.call("agent.prompt_status", {}, path=server.path)

    def test_not_json_is_transport_error(self) -> None:
        server = MockHerdr(lambda r: {"id": r["id"], "result": "нет"})  # result не объект
        self.addCleanup(server.close)
        with self.assertRaises(hp.HerdrTransportError):
            hp.call("agent.prompt_status", {}, path=server.path)

    def test_no_response_is_transport_error(self) -> None:
        server = MockHerdr(lambda r: None)
        self.addCleanup(server.close)
        with self.assertRaises(hp.HerdrTransportError):
            hp.call("agent.prompt", {"target": "w1:p1", "queue": True}, path=server.path, timeout_s=1.0)

    def test_timeout_without_answer(self) -> None:
        released = threading.Event()

        def handler(request):
            released.wait(5)
            return result(request, {})

        server = MockHerdr(handler)
        self.addCleanup(server.close)
        started = time.monotonic()
        with self.assertRaises(hp.HerdrTransportError):
            hp.call("agent.prompt_status", {}, path=server.path, timeout_s=0.3)
        self.assertLess(time.monotonic() - started, 3.0)
        released.set()

    def test_missing_socket_is_transport_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(hp.HerdrTransportError):
                hp.call("agent.prompt_status", {}, path=os.path.join(tmp, "нет.sock"), timeout_s=1.0)

    def test_unset_socket_path_is_transport_error(self) -> None:
        saved = os.environ.pop("HERDR_SOCKET_PATH", None)
        try:
            with self.assertRaises(hp.HerdrTransportError):
                hp.call("agent.prompt_status", {})
        finally:
            if saved is not None:
                os.environ["HERDR_SOCKET_PATH"] = saved


class MethodsTest(unittest.TestCase):
    def test_prompt_status_probe_params(self) -> None:
        server = MockHerdr(
            lambda r: result(
                r,
                {
                    "supported": True,
                    "state_version": 3,
                    "structured_consumer": True,
                    "counts": {"queued": 0, "inflight": 0, "in_memory": 0},
                },
            )
        )
        self.addCleanup(server.close)
        got = hp.prompt_status("w1:p1", path=server.path)
        self.assertTrue(got["structured_consumer"])
        self.assertEqual(server.requests[0]["params"], {"pane_id": "w1:p1"})
        with_delivery = hp.prompt_status("w1:p1", "d-1", path=server.path)
        self.assertTrue(with_delivery["supported"])
        self.assertEqual(server.requests[1]["params"], {"pane_id": "w1:p1", "delivery_id": "d-1"})

    def test_probe_without_params(self) -> None:
        server = MockHerdr(lambda r: result(r, {"supported": True, "structured_consumer": False}))
        self.addCleanup(server.close)
        hp.prompt_status(path=server.path)
        self.assertEqual(server.requests[0]["params"], {})

    def test_enqueue_params(self) -> None:
        server = MockHerdr(
            lambda r: result(r, {"delivery_id": r["params"]["delivery_id"], "queue_status": "queued", "queue_seq": 1})
        )
        self.addCleanup(server.close)
        got = hp.prompt_enqueue(
            "w1:p1",
            "текст",
            "d-1",
            {"event_name": "e1", "source": "duty", "task_id": "t"},
            path=server.path,
        )
        self.assertEqual(got["queue_status"], "queued")
        params = server.requests[0]["params"]
        self.assertEqual(params["target"], "w1:p1")
        self.assertEqual(params["text"], "текст")
        self.assertIs(params["queue"], True)
        self.assertEqual(params["delivery_id"], "d-1")
        self.assertEqual(params["metadata"], {"event_name": "e1", "source": "duty", "task_id": "t"})
        self.assertNotIn("force", params)

    def test_consumer_next_ack_nack_wait(self) -> None:
        server = MockHerdr(lambda r: result(r, {"ok": True, "state_version": 1, "item": None}))
        self.addCleanup(server.close)
        hp.prompt_consumer_register(
            "w1:p1", "c1", 42, "s1", session_file="/tmp/s.jsonl", previous_session_file="/tmp/p.jsonl", path=server.path
        )
        hp.prompt_next("w1:p1", "c1", "s1", path=server.path)
        hp.prompt_ack("w1:p1", "d-1", "hash", "s1", "entry-1", session_file="/tmp/s.jsonl", path=server.path)
        hp.prompt_nack("w1:p1", "d-1", "c1", "busy", path=server.path)
        hp.prompt_wait("w1:p1", 5, 300, path=server.path)
        methods = [request["method"] for request in server.requests]
        self.assertEqual(
            methods,
            [
                "agent.prompt_consumer_register",
                "agent.prompt_next",
                "agent.prompt_ack",
                "agent.prompt_nack",
                "agent.prompt_wait",
            ],
        )
        self.assertEqual(server.requests[0]["params"]["pid"], 42)
        self.assertEqual(server.requests[2]["params"]["persisted"], True)
        self.assertEqual(server.requests[3]["params"]["release_reservation"], True)
        self.assertEqual(server.requests[4]["params"], {"pane_id": "w1:p1", "after_version": 5, "timeout_ms": 300})

    def test_prompt_wait_clamps_timeout(self) -> None:
        server = MockHerdr(lambda r: result(r, {"changed": False, "state_version": 1, "guard_active": False}))
        self.addCleanup(server.close)
        hp.prompt_wait("w1:p1", 1, 999000, path=server.path)
        self.assertEqual(server.requests[0]["params"]["timeout_ms"], 30000)


class GuardTest(unittest.TestCase):
    def test_guard_status_none_on_old_server(self) -> None:
        server = MockHerdr(lambda r: error(r, "invalid_request", "unknown method"))
        self.addCleanup(server.close)
        self.assertIsNone(hp.guard_status("w1:p1", path=server.path))

    def test_guard_status_transport_error_propagates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(hp.HerdrTransportError):
                hp.guard_status("w1:p1", path=os.path.join(tmp, "нет.sock"), timeout_s=1.0)

    def test_guard_active_states(self) -> None:
        self.assertFalse(hp.guard_active(None))
        self.assertFalse(hp.guard_active({"supported": True, "guard": None}))
        self.assertFalse(hp.guard_active({"supported": False, "guard": {"state": "active"}}))
        self.assertTrue(hp.guard_active({"supported": True, "guard": {"state": "active"}}))
        self.assertTrue(hp.guard_active({"supported": True, "guard": {"state": "suspended_dead_owner"}}))
        self.assertFalse(hp.guard_active({"supported": True, "guard": {"state": "released"}}))


class ClassifyTest(unittest.TestCase):
    def test_known_codes(self) -> None:
        cases = {
            "invalid_request": "unsupported",
            "input_guard_active": "retry",
            "agent_blocked": "retry",
            "prompt_outbox_full": "retry",
            "pty_input_queue_full": "retry",
            "input_guard_owner_alive": "hold",
            "input_guard_cancelled_inflight": "ambiguous",
            "agent_prompt_lost": "ambiguous",
            "agent_prompt_failed": "ambiguous",
            "delivery_conflict": "permanent",
            "input_guard_conflict": "permanent",
            "что-то-новое": "unknown",
            None: "unknown",
        }
        for code, kind in cases.items():
            with self.subTest(code=code):
                self.assertEqual(hp.classify(code), kind)

    def test_ambiguous_and_permanent_never_retry(self) -> None:
        for code in hp.AMBIGUOUS_CODES | hp.PERMANENT_CODES:
            self.assertNotEqual(hp.classify(code), "retry")


class CliErrorTest(unittest.TestCase):
    def test_json_error_code(self) -> None:
        code, message = hp.cli_error_code('{"id":"1","error":{"code":"input_guard_active","message":"gate"}}')
        self.assertEqual((code, message), ("input_guard_active", "gate"))

    def test_json_error_in_last_line(self) -> None:
        code, _ = hp.cli_error_code('шум\n{"id":"1","error":{"code":"agent_blocked","message":"m"}}')
        self.assertEqual(code, "agent_blocked")

    def test_substring_fallback(self) -> None:
        code, message = hp.cli_error_code("herdr: agent_prompt_lost (echo timeout)")
        self.assertEqual(code, "agent_prompt_lost")
        self.assertIn("agent_prompt_lost", message)

    def test_cancelled_inflight_wins_over_active(self) -> None:
        code, _ = hp.cli_error_code("input_guard_active and input_guard_cancelled_inflight")
        self.assertEqual(code, "input_guard_cancelled_inflight")

    def test_unknown_text(self) -> None:
        code, message = hp.cli_error_code("совсем непонятно")
        self.assertIsNone(code)
        self.assertEqual(message, "совсем непонятно")


class WindowsPipePathTest(unittest.TestCase):
    """§12.4 п. 8: чистая функция пути канала и компилируемость модуля."""

    def test_prefix_is_nine_chars(self) -> None:
        self.assertEqual(len(hp.PIPE_PREFIX), 9)
        self.assertEqual([ord(ch) for ch in hp.PIPE_PREFIX], [92, 92, 46, 92, 112, 105, 112, 101, 92])
        self.assertEqual(hp.PIPE_PREFIX, "\\\\.\\pipe" + "\\")

    def test_path_equals_prefix_plus_name(self) -> None:
        name = "herdr"
        path = hp.pipe_path(name)
        self.assertEqual(path, "\\\\.\\pipe\\" + name)
        self.assertEqual(path, "\\\\.\\pipe" + "\\" + name)
        self.assertTrue(path.endswith("\\" + name))
        self.assertNotIn("\\\\" + name, path, "перед именем ровно один бэкслеш")

    def test_already_prefixed_is_kept(self) -> None:
        self.assertEqual(hp.pipe_path("\\\\.\\pipe\\herdr"), "\\\\.\\pipe\\herdr")

    def test_endpoint_uses_pipe_on_nt(self) -> None:
        saved_name = os.name
        try:
            os.name = "nt"  # type: ignore[assignment]
            self.assertEqual(hp.endpoint("herdr"), "\\\\.\\pipe\\herdr")
            os.name = "posix"  # type: ignore[assignment]
            self.assertEqual(hp.endpoint("/tmp/herdr.sock"), "/tmp/herdr.sock")
        finally:
            os.name = saved_name  # type: ignore[assignment]

    def test_module_compiles(self) -> None:
        # Сырая строка с бэкслешем перед закрывающей кавычкой дала бы SyntaxError.
        with tempfile.TemporaryDirectory() as tmp:
            py_compile.compile(str(MODULE), cfile=os.path.join(tmp, "herdr_prompt.pyc"), doraise=True)


class MainTest(unittest.TestCase):
    def test_call_cli_ok(self) -> None:
        server = MockHerdr(lambda r: result(r, {"supported": True}))
        self.addCleanup(server.close)
        code = hp.main(["call", "agent.prompt_status", '{"pane_id":"w1:p1"}', "--path", server.path])
        self.assertEqual(code, 0)

    def test_call_cli_rpc_error(self) -> None:
        server = MockHerdr(lambda r: error(r, "invalid_request"))
        self.addCleanup(server.close)
        self.assertEqual(hp.main(["call", "agent.prompt_status", "{}", "--path", server.path]), 3)

    def test_call_cli_transport_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            code = hp.main(["call", "agent.prompt_status", "{}", "--path", os.path.join(tmp, "нет.sock")])
        self.assertEqual(code, 4)

    def test_call_cli_usage(self) -> None:
        self.assertEqual(hp.main([]), 2)


if __name__ == "__main__":
    unittest.main()
