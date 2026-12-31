# Tasks

## 1. Клиент сокета Herdr

- [x] 1.1 Реализовать `scripts/herdr_prompt.py`: транспорт POSIX `AF_UNIX` и Windows named pipe, формат §6.1.3, сверка `id`, ветки `error` против `result`; покрыть unit-тестами пути канала и разбора ответа.
- [x] 1.2 Добавить методы outbox `agent.prompt_status`, `agent.prompt` с `queue: true`, `agent.prompt_consumer_register`, `prompt_next`, `prompt_ack`, `prompt_nack`, `prompt_wait` и read-only `pane.input_guard.status`.
- [x] 1.3 Реализовать классификацию отказов только по строковому `error.code` (`retry`, `ambiguous`, `permanent`, `unsupported`, `hold`, `unknown`) и разбор кода ошибки CLI из JSON в stderr с подстроковым fallback.

## 2. Поля события и обязательный probe

- [x] 2.1 Расширить `emit_event` полями `delivery_id`, `delivery_body`, `structured_attempted`, `delivery_state`, временами доставки и диагностическими полями; сохранять их при перезаписи файла.
- [x] 2.2 Реализовать обязательный read-only probe `agent.prompt_status` перед каждым новым enqueue и выбор ветки только при `supported == true` и `structured_consumer == true`.
- [x] 2.3 Реализовать sticky-флаг `structured_attempted`: атомарная запись до первого RPC `queue: true`, запрет отката на legacy и переход в `needs_manual` при `invalid_request` после начала структурной доставки.
- [x] 2.4 Реализовать детерминированный `canonical_body` и запись `delivery_body` в файл события до RPC; покрыть тестом побайтовой стабильности тела.

## 3. Алгоритм доставки

- [x] 3.1 Реализовать structured-ветку: идемпотентный enqueue по `(pane_id, delivery_id)`, синхронизация `entry.status`, `persisted` с `delivered_at` и `delivery_quality`, `prompt_outbox_full` и обрывы сокета как `pending`.
- [x] 3.2 Реализовать legacy-ветку: предварительная проверка `agent get` и `pane.input_guard.status`, один вызов `herdr agent prompt` с `--wait --until … --timeout 30`, успех как `submitted_unconfirmed` с `pty_echo_unconfirmed`.
- [x] 3.3 Реализовать переход в `needs_manual` для `agent_prompt_lost`, `agent_prompt_failed`, `input_guard_cancelled_inflight`, `delivery_conflict` и неопределённого таймаута raw-отправки с сохранением полного текста и уведомлением оператора.
- [x] 3.4 Сделать `delivered_at` выставляемым только при `persisted`, а `acknowledged_at` — только командой `events --ack`; проверить совместимость с `is_final()`.
- [x] 3.5 Устранить дефект D1 (rollout-live2): разделить финальность для управления доставкой (`is_final`: после ack не пересылать, не откладывать, не «дожимать») и зеркалирование статуса (`is_settled`: ack не замораживает `delivery_state`/`delivered_at`); `events --ack` синхронизирует статус до записи `acknowledged_at`; догоняющее зеркалирование в `events --all`/`list`/`deliver <имя>` для подтверждённых structured-событий; legacy-исход записи при ack во время отправки.

## 4. Per-parent lock и владелец повтора

- [x] 4.1 Заменить глобальный `events/.deliver.lock` на `events/.deliver-<parent_safe_key>.lock` во всех путях доставки.
- [x] 4.2 Сделать detached `deliver` и `deliver <name>` блокирующими (`LOCK_EX`), а `supervise_loop`, `events` и `list` — неблокирующими (`LOCK_EX | LOCK_NB`) с немедленным выходом при занятом локе.
- [x] 4.3 Реализовать `reconcile_and_drive_deliveries`: обход `pending|queued|inflight|in_memory` и старых событий без поля `delivery_state` при пустом `delivered_at`, запрет пересылки `needs_manual` и `submitted_unconfirmed`.
- [x] 4.4 Подключить владельца повтора в `supervise_loop`, в detached worker после нового события и в команду `agent-run.py deliver --pending [--parent <id>]`.
- [x] 4.5 Сделать `events` и `list` синхронизирующими статус только короткими вызовами со сроком 1 с без тяжёлых отправок.

## 5. Ожидание диалога вместо сбоя

- [x] 5.1 Исправить `nudge_child`: предварительная проверка guard и `agent get`, один `herdr agent prompt` вместо пары `send-text` и `send-keys enter`, `input_guard_active` и `agent_blocked` как отложенные без эскалации в `failed`, nudge не ставится в outbox.
- [x] 5.2 Исправить `supervise_loop`: отложенный nudge не считается неудачей, `Ctrl+C` не отправляется и workspace ребёнка не закрывается.
- [x] 5.3 Исправить `cmd_start`: при `blocked`, активном guard или `input_guard_active` на `send-text` сохранять `pending_prompt` со статусом `launch_blocked` без `Ctrl+C` и без закрытия workspace.
- [x] 5.4 Реализовать доставку `pending_prompt` владельцем повтора одним вызовом `herdr agent prompt` после снятия guard и `idle` с последующей очисткой поля.

## 6. Сценарии, запреты и документация

- [x] 6.1 Обновить `push-agent.sh`: `input_guard_active` в ветке ожидания и повтора как `agent_blocked`, без повтора при `input_guard_cancelled_inflight`, `agent_prompt_lost` и `agent_prompt_failed`.
- [x] 6.2 Расширить `hooks/forbid.py`: запретить воркерам `agent send-keys`, любые подкоманды `herdr pane input-guard` и флаг `--force` в `pane send-*`, `pane run`, `agent prompt`, `agent send-keys`, сохранив разрешённые read-only команды.
- [x] 6.3 Обновить `README.md` и `agents/*.md`: правила доставки, смысл `delivery_state`, `delivered_at` и `acknowledged_at`, ожидание вместо сбоя, операторские `input-guard` и `deliver --pending`.

## 7. Тесты

- [x] 7.1 Добавить mock Herdr на локальном Unix-сокете и тесты клиента: probe, запрет `queue: true` после `invalid_request`, недоступный сокет как `pending` с `herdr_socket_unreachable`.
- [x] 7.2 Добавить тесты structured-пути: стабильность `delivery_id` между повторами и перезапусками, идемпотентность потерянного ответа enqueue, `delivered_at` только при `persisted`.
- [x] 7.3 Добавить тесты legacy-пути и `is_final()`: успех как `submitted_unconfirmed`, `agent_blocked` и `input_guard_active` как `pending`, неоднозначный исход как `needs_manual` без повтора.
- [x] 7.4 Добавить тесты per-parent lock и владельца повтора: параллельность разных родителей, непересечение критических секций одного родителя, отсутствие глобального `.deliver.lock`, `deliver --pending` после завершения супервизора.
- [x] 7.5 Добавить тесты `forbid.py`, `nudge_child`, `cmd_start` и `push-agent.sh` на новые запреты и на отсутствие `Ctrl+C`, закрытия workspace и эскалации в `failed`.

## 8. Проверка

- [x] 8.1 Прогнать `openspec validate structured-agent-delivery --strict`, затронутые тесты `duty` и проверку длин тел требований; зафиксировать результат без изменения поведения `tab-run.sh` и `wait-done.sh`.
- [x] 8.2 После правки D1: тесты ack до/после синхронизации, отсутствия дублей и «дожимания», терминальных состояний и legacy-ветки (`AckMirrorTest`); полный sweep `scripts/tests/test_*.py` в изоляции и `openspec validate --strict` зелёные.
