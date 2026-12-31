# Design

Источник истины по архитектуре — §7, §6.1.3, §6.1.5, §10.2 и §12.4 итогового
проекта защиты TUI-диалога от внешнего ввода (файл `final.md` вне этого
репозитория). Здесь фиксируются решения, которые не помещаются в тела
требований (лимит 500 символов) и не являются наблюдаемым поведением сами по
себе.

## Context

`duty` доставляет события родителю через PTY панели. С новым Herdr внешний
пакет диалога закрывает панель input guard на время диалога (§6.1.1–6.1.2), а
`herdr` получает durable outbox (§6.1.5). У текущей доставки три дефекта:

1. Пара `pane send-text` + `send-keys enter` при активном guard попадает в
   диалог или отклоняется с `input_guard_active`, что текущий код трактует как
   сбой и эскалирует ребёнка в `failed` (§7.4).
2. Потерянный ответ на уже отправленный текст приводит к слепому повтору и
   дублю текста в редакторе Pi.
3. Автоматического владельца повтора нет: неудачная попытка оставляет событие с
   `delivery_error` навсегда, а глобальный `events/.deliver.lock` сериализует
   доставку разным родителям.

## Goals / Non-Goals

**Goals:**

- Сделать доставку наблюдаемо идемпотентной: один `delivery_id` на событие,
  детерминированное тело, повтор без дубля.
- Никогда не отправлять `agent.prompt` с `queue: true` вслепую: сначала
  read-only probe, затем sticky-флаг.
- Никогда не повторять текст при неоднозначном исходе — только `needs_manual`.
- Дать владельца повтора и per-parent lock, не блокируя супервизор и разные
  панели.
- Сохранить работу со старым Herdr 0.9.5 и старой integration v10.

**Non-Goals:**

- Не менять `dispatch.sh`, `tab-run.sh`, `wait-done.sh` и поведение Claude и
  shell-панелей (guard они не acquire'ят — §10.1).
- Не менять протокол Herdr, `PROTOCOL_VERSION` и wire-формат `ErrorBody`.
- Не добавлять автоматическое снятие guard: `--force` и
  `herdr pane input-guard release/clear` остаются только оператору.

## Decisions

### 1. Общий клиент `scripts/herdr_prompt.py` (прямой сокет, §7.1)

Клиент на стандартной библиотеке: одно соединение — один запрос — закрытие.
Формат строго по §6.1.3: `{"id","method","params"}\n`, чтение до первого `\n`,
сверка `id`, ветки `error` (`code`, `message`) против `result`. POSIX —
`AF_UNIX` из `HERDR_SOCKET_PATH`; Windows — именованный канал
`"\\\\.\\pipe\\" + name` через `open(path, "r+b", buffering=0)` и фоновый
daemon-reader с `queue.Queue`.

Прямой сокет выбран потому, что старый бинарь `herdr` падает в `argparse` на
неизвестных флагах `--delivery-id`/`--queue`, а старый сервер молча игнорирует
неизвестные поля `queue`/`delivery_id` и пишет raw в PTY.

Классификация отказов — только по строковому `error.code` (§6.1.3): `retry`
(`input_guard_active`, `agent_blocked`, `prompt_outbox_full`,
`pty_input_queue_full`), `ambiguous` (`input_guard_cancelled_inflight`,
`agent_prompt_lost`, `agent_prompt_failed`), `permanent` (`delivery_conflict` и
коды guard), `unsupported` (`invalid_request`), `hold`, `unknown`.

### 2. Обязательный read-only probe и sticky-флаг (§7.1, §7.3)

Перед каждым новым enqueue выполняется `agent.prompt_status {pane_id}`.
Structured-ветка выбирается только при `supported == true` И
`structured_consumer == true` И отсутствии `structured_attempted` в файле
события. Кэшировать `supported` через сетевые сбои нельзя.

Порядок записи (crash-safe): `delivery_id`, `delivery_body`,
`structured_attempted: true` и `delivery_state: "pending"` записываются в файл
события одной атомарной записью **до** первого RPC `agent.prompt` с
`queue: true`. Флаг никогда не сбрасывается.

Последствия:

- `invalid_request` на probe при не начатой структурной доставке → только
  legacy-ветка, `queue: true` не отправляется никогда.
- `structured_attempted == true` + `structured_consumer == false` или
  недоступный probe → legacy запрещён, повтор только идемпотентным structured
  enqueue с теми же `delivery_id` и `delivery_body`.
- `structured_attempted == true` + `invalid_request` (сервер откатили посреди
  доставки) → `needs_manual` с `delivery_error`; запись могла остаться в
  недоступном outbox прежнего сервера, пересылка дала бы дубль.
- Недоступный сокет на probe → `pending` с
  `deferred_reason = "herdr_socket_unreachable"`, ни структурного, ни слепого
  legacy-вызова.

### 3. Поля события и состояния (§7.2)

`emit_event` сохраняет при перезаписи: `delivery_id`, `delivery_body`,
`structured_attempted`, `delivery_state`, `queued_at`, `inflight_at`,
`persisted_at`, `submitted_at`, `delivered_at`, `acknowledged_at`,
`delivery_quality`, `deferred_reason`, `delivery_error`.

`delivery_state`: `pending` | `queued` | `inflight` | `in_memory` | `persisted` |
`submitted_unconfirmed` (только legacy) | `needs_manual`.

`delivered_at` для structured ставится только при `persisted` (вместе с
`persisted_at` и `delivery_quality = "persisted_session_entry"`), поэтому
существующий `is_final()` по `delivered_at` не считает событие финальным, пока
запись в outbox не подтверждена. `acknowledged_at` ставится только командой
`events --ack`. Для legacy-успеха ставятся `submitted_at`, `delivered_at`,
`delivery_quality = "pty_echo_unconfirmed"` и `delivery_state =
"submitted_unconfirmed"` — событие считается отправленным и автоматически не
пересылается.

`delivery_quality`, `deferred_reason` и `delivery_error` — только диагностика;
временная ошибка сети или guard не переводит событие в необратимое состояние.

Два понятия финальности (правка по дефекту D1 rollout-live2):

- `is_final` (`delivered_at` или `acknowledged_at`) — финальность **для
  управления доставкой**: событие не пересылается, не откладывается, не
  получает `delivery_error` и выпадает из обхода владельца повтора
  (`is_drivable`).
- `is_settled` (`delivered_at` или терминальное `delivery_state`:
  `persisted`/`submitted_unconfirmed`/`needs_manual`) — финальность **для
  зеркалирования статуса**: `apply_structured_status` останавливается только
  на нём. `acknowledged_at` зеркалирование не останавливает — тело события
  само просит модель немедленно выполнить `events --ack`, поэтому ack почти
  всегда обгонял бы синхронизацию владельца повтора, и файл навсегда
  оставался `queued`/`delivered_at: null` при серверном `persisted`.

`events --ack` под per-parent `LOCK_NB` сначала синхронизирует статус
(`mirror_outbox_status`), затем пишет `acknowledged_at`; при занятом локе ack
пишется без ожидания, а статус догоняется позже через `events --all`, `list`
и `deliver <имя>` (для подтверждённого события — только чтение
`agent.prompt_status`, без отправок).

### 4. Алгоритм доставки (§7.3)

`canonical_body` — чистая детерминированная функция сохранённых полей события
(`event_name`, суть сообщения, путь к файлу события, полный `delivery_id`), без
`time.now()`, `uuid` и `random` внутри текста; управляющие символы
нормализуются. В тексте есть пометка, что сообщение автоматическое. Для
structured тело может быть многострочным (до ~200 КБ на событие при лимите
Herdr 1 МиБ); для legacy тело компактируется в однострочный вид < 900 символов,
чтобы Pi не сворачивал его в плейсхолдер `[paste #N]`.

Structured-ветка:

1. `delivery_state == "persisted"` или есть `acknowledged_at` → выход.
2. Под per-parent локом читаем файл события; при отсутствии `delivery_id`
   присваиваем `uuid4`, сохраняем `delivery_body` атомарно **до** RPC. Если
   локально уже `queued`/`inflight` при `structured_attempted == true` —
   повторного enqueue нет, только синхронизация `agent.prompt_status
   {pane_id, delivery_id}`.
3. Перед самым RPC атомарно пишем `structured_attempted: true`, `delivery_id`,
   `delivery_body`, `delivery_state`; только после успешной записи отправляем
   `agent.prompt { target: parent_pane_id, text: delivery_body, queue: true,
   delivery_id, metadata: { event_name, source: "duty", task_id? } }`.
4. Ответ `queue_status` `queued`/`inflight`/`in_memory` → сохраняем
   `delivery_state`, `queued_at`, чистим `delivery_error`/`deferred_reason`.
   `persisted` → сразу `persisted`, `persisted_at`, `delivered_at`,
   `delivery_quality`. `prompt_outbox_full` или обрыв/таймаут до ответа →
   `pending` с `deferred_reason`, повтор только структурный.
   `delivery_conflict`, `input_guard_cancelled_inflight`, `agent_prompt_lost`,
   `agent_prompt_failed` → `needs_manual` без повторов.

Legacy-ветка:

1. Предварительная проверка `herdr agent get` и, если доступен,
   `pane.input_guard.status`. Активный guard (`state` в
   `active`/`suspended_dead_owner`), `agent_status == "blocked"` →
   `pending` с `deferred_reason = "guard_or_blocked"`; `unknown` → `pending` с
   `deferred_reason = "parent_unknown"`. Это не `delivery_error` и не
   `needs_manual`; `Ctrl+C` не отправляется.
2. Отправка одним вызовом
   `herdr agent prompt <pane> <text> --wait --until working --until done
   --until blocked --timeout 30`. Код ошибки читается из JSON в stderr
   (`print_response` Herdr CLI печатает `{"error":{"code",...}}` в stderr и
   возвращает 1), при невалидном JSON — подстроковый fallback
   `agent_blocked`/`input_guard_active`.
3. Успех → `submitted_unconfirmed` + `submitted_at` + `delivered_at` +
   `pty_echo_unconfirmed`. `agent_blocked`/`input_guard_active` → `pending`.
   `agent_prompt_lost`, `agent_prompt_failed`,
   `input_guard_cancelled_inflight` или неопределённый таймаут →
   `needs_manual` без повтора, полный текст остаётся в `events/<name>.json`,
   оператор уведомляется через `notification.show`.

### 5. Per-parent lock и владелец повтора (§7.2)

Lock-файл `events/.deliver-<parent_safe_key>.lock` во всех путях доставки:

- detached `deliver` и `deliver <name>` — блокирующий `flock(LOCK_EX)` внутри
  фонового процесса (не блокирует поток супервизора и других родителей);
- `supervise_loop`, проход владельца повтора и синхронизация статуса в
  `events`/`list` — только `LOCK_EX | LOCK_NB`, занято → немедленный выход
  (в `events`/`list` при занятом локе показывается последнее локальное
  состояние, файл не переписывается).

Глобальный `events/.deliver.lock` не используется. Сообщения разным родителям
идут параллельно; одному родителю в legacy-режиме — в порядке
`finished_at`/создания, в structured-режиме FIFO дополнительно гарантируется
`queue_seq` Herdr.

`reconcile_and_drive_deliveries(parent_filter=None)` обходит события с
`delivery_state` в `pending|queued|inflight|in_memory` (плюс старые события, у
которых поля `delivery_state` в JSON нет вообще, при `delivered_at is None`),
синхронизирует статус принятых записей через `agent.prompt_status` и двигает
`pending` под per-parent `LOCK_NB`. События `needs_manual` и
`submitted_unconfirmed` не пересылаются никогда.

Запускается: (1) в периодическом проходе `supervise_loop`; (2) в detached
worker после нового `emit_event` — помимо доставки нового события обходятся
остальные `pending` того же родителя; (3) командой
`agent-run.py deliver --pending [--parent <id>]` для оператора или внешнего
планировщика, когда супервизор уже завершён.

`events` и `list` только синхронизируют локальные поля короткими вызовами
(срок 1 с) под `LOCK_NB` и не запускают тяжёлых отправок.

### 6. `nudge_child`, `supervise_loop`, `cmd_start` (§7.4, §7.5)

`nudge_child` не ставит nudge в outbox (отложенный nudge после закрытия диалога
бесполезен). Перед отправкой проверяет `pane.input_guard.status` и `agent get`:
активный guard или `blocked` → «отложено: ребёнок ждёт пользователя» без
`problem`, без `supervise_escalate`, без байт в панель. Иначе — один
`herdr agent prompt`, ответы `input_guard_active`/`agent_blocked` трактуются как
отложенные без эскалации в `failed`.

`cmd_start` для свежей панели сохраняет прежнюю механику (`interactive_ready` →
`send-text` → экранная проверка, включая маркер `[paste #`). Если до `send-text`
панель `blocked` или guard активен, либо `send-text` вернул
`input_guard_active` — промпт сохраняется как `pending_prompt` со статусом
`launch_blocked`; `Ctrl+C` не отправляется и workspace не закрывается. Владелец
повтора доставляет `pending_prompt` одним `herdr agent prompt` после снятия
guard и `idle`, затем очищает поле.

### 7. `push-agent.sh`, `hooks/forbid.py` (§7.6)

`push-agent.sh` обрабатывает `input_guard_active` в той же ветке ожидания и
повтора, что и `agent_blocked`; `input_guard_cancelled_inflight`,
`agent_prompt_lost`, `agent_prompt_failed` — без повтора. `dispatch.sh` не
меняется.

`hooks/forbid.py` дополнительно запрещает воркерам `agent send-keys`, любые
подкоманды `herdr pane input-guard` и флаг `--force` (включая `--force=true`) в
`pane send-*`, `pane run`, `agent prompt`, `agent send-keys`. Read-only
`agent get`, `agent list`, `agent wait`, `pane list` остаются разрешёнными.

## Совместимость и частичное обновление (§10.2)

| Пакет | Herdr | Integration | Duty | Поведение |
|---|---|---|---|---|
| новый | новый | v11 | новый | Полный режим: guard + durable outbox, `persisted` подтверждается по JSONL. |
| новый | новый | v10 | новый | Probe даёт `supported == true`, `structured_consumer == false` → legacy-ветка; сообщения не застревают в outbox. |
| новый | новый | любая | старый | Guard блокирует raw `send-text`/`send-keys` кодом `input_guard_active`; диалог и ответ не повреждаются, автоповтора нет. |
| старый | новый | v11 | новый | Гейт не активен; `duty` при `blocked` ждёт и не шлёт raw в диалог. |
| новый | старый 0.9.5 | v10 или v11 | новый | `agent.prompt_status` → `invalid_request` → `queue: true` не отправляется, работает legacy-ветка с защитами `agent_blocked`, `launch_blocked` и nudge. |

`PROTOCOL_VERSION` остаётся 22; новые поля запросов опциональны, `ErrorBody`
не меняется, поэтому старый CLI и старые wire fixtures остаются валидными.

## Risks / Trade-offs

- Старый бинарь Herdr 0.9.5 имеет встроенный echo-retry и не знает маркер
  `[paste#` в нижнем регистре; это остаётся известным риском legacy-ветки и
  дополнительно снижается компактизацией тела до однострочного вида.
- `in_memory` не переживает рестарт Herdr и смену consumer — запись вернётся в
  `queued` и дойдёт без потери (семантика at-least-once на этом рубеже, дедуп
  D4 исключает дубли в живой сессии).
- `needs_manual` требует человека: автоматического выхода из этого состояния
  нет намеренно, чтобы исключить дубли текста в редакторе.
- Владелец повтора в legacy-режиме зависит от активности `duty` или внешнего
  периодического вызова `deliver --pending`; это документируется в README.

## Open Questions

- Точный формат `parent_safe_key` для имени lock-файла оставляется
  реализации: он должен быть детерминированным, безопасным для файловой
  системы и однозначно соответствовать родителю.
- Способ уведомления оператора о `needs_manual` (тост `notification.show` или
  запись в журнал) уточняется реализацией; требование фиксирует только факт
  уведомления.
