# agent-delivery Specification

## Purpose

Доставка событий `duty` между агентами перестаёт зависеть от состояния PTY панели родителя: при поддержке outbox Herdr сообщение кладётся в durable очередь с идентификатором доставки и доставляется самим Herdr, а при старом Herdr или отсутствующем consumer используется безопасная legacy-отправка с проверкой диалога и без слепых повторов.

## Requirements

### Requirement: Выбор ветки доставки по read-only probe
Перед каждым новым enqueue доставщик SHALL выполнить read-only probe `agent.prompt_status` по сокету Herdr. Structured-ветка SHALL выбираться только при `supported == true` И `structured_consumer == true` в ответе. При `invalid_request` на probe и не начатой структурной доставке SHALL использоваться только legacy-ветка, а `agent.prompt` с `queue: true` SHALL NOT отправляться.

#### Scenario: AD-01 Structured-ветка при поддержке outbox
- **GIVEN** сокет Herdr доступен, а `agent.prompt_status` возвращает `supported == true` и `structured_consumer == true`
- **WHEN** доставщик начинает новый enqueue события без `structured_attempted`
- **THEN** выполняется structured enqueue `agent.prompt` с `queue: true`, `target` равным панели родителя и `delivery_id` этого события

#### Scenario: AD-02 Старый Herdr отвечает invalid_request
- **GIVEN** `agent.prompt_status` возвращает ошибку `invalid_request`, а `structured_attempted` в файле события отсутствует или равен `false`
- **WHEN** доставщик пытается доставить событие
- **THEN** выбирается legacy-ветка и ни один вызов `agent.prompt` с `queue: true` не отправляется

#### Scenario: AD-03 Outbox поддержан, но consumer не зарегистрирован
- **GIVEN** `agent.prompt_status` возвращает `supported == true` и `structured_consumer == false`, а `structured_attempted` не выставлен
- **WHEN** доставщик начинает новый enqueue
- **THEN** выбирается legacy-ветка и запись в outbox не создаётся

#### Scenario: AD-04 Probe выполняется перед каждым новым enqueue
- **GIVEN** предыдущий probe события вернул `supported == true`
- **WHEN** доставщик выполняет новый enqueue после паузы или перезапуска процесса
- **THEN** он снова вызывает `agent.prompt_status` и не использует кэшированный результат

### Requirement: Sticky-флаг structured_attempted
До отправки первого RPC `agent.prompt` с `queue: true` доставщик SHALL атомарно записать в файл события `structured_attempted: true` и SHALL NOT сбрасывать его ни при каких последующих ошибках, таймаутах или перезапусках. После этой записи переход на legacy-ветку SHALL NOT выполняться: при `structured_consumer == false`, недоступном probe или `invalid_request` событие SHALL переходить в `needs_manual`.

#### Scenario: AD-05 Флаг записан до первого RPC
- **GIVEN** probe разрешил structured-ветку
- **WHEN** доставщик готовит первый `agent.prompt` с `queue: true`
- **THEN** файл события уже содержит `structured_attempted: true` и `delivery_id` до отправки запроса

#### Scenario: AD-06 Запрет legacy после начала структурной доставки
- **GIVEN** в файле события стоит `structured_attempted: true`
- **WHEN** probe возвращает `structured_consumer == false` или сокет недоступен
- **THEN** legacy-отправка не выполняется, а повтор идёт только структурным идемпотентным enqueue с тем же `delivery_id`

#### Scenario: AD-07 Откат сервера после начала структурной доставки
- **GIVEN** в файле события стоит `structured_attempted: true`
- **WHEN** `agent.prompt_status` начинает отвечать `invalid_request`
- **THEN** событие переходит в `needs_manual` с `delivery_error`, а legacy-отправка не выполняется

#### Scenario: AD-08 Флаг никогда не сбрасывается
- **GIVEN** структурная доставка события уже начата
- **WHEN** попытки завершаются таймаутом, ошибкой сокета или процесс `agent-run.py` перезапускается
- **THEN** файл события по-прежнему содержит `structured_attempted: true`

### Requirement: Стабильный delivery_id и детерминированный delivery_body
`delivery_id` SHALL генерироваться один раз при первом формировании доставки и SHALL сохраняться при всех последующих перезаписях файла события; разные события SHALL иметь разные `delivery_id`. Тело `delivery_body` SHALL быть детерминированной функцией сохранённых полей события и SHALL записываться в файл до RPC. Повторный enqueue SHALL быть идемпотентным по `(pane_id, delivery_id)` и SHALL NOT создавать вторую запись в outbox.

#### Scenario: AD-09 Стабильность delivery_id между повторами
- **GIVEN** событие получило `delivery_id` при первом формировании доставки
- **WHEN** доставка повторяется, в том числе после перезапуска процесса `agent-run.py`
- **THEN** каждый вызов `agent.prompt` с `queue: true` передаёт тот же `delivery_id`, а у другого события он другой

#### Scenario: AD-10 Детерминированное тело сообщения
- **GIVEN** файл события содержит сохранённые поля доставки
- **WHEN** доставщик строит тело сообщения
- **THEN** `delivery_body` побайтово совпадает с ранее сохранённым и не зависит от текущего времени, случайных значений или счётчиков

#### Scenario: AD-11 Идемпотентность повторного enqueue
- **GIVEN** первый enqueue был фактически принят сервером, но ответ на него потерян
- **WHEN** доставщик повторяет enqueue с теми же `delivery_id` и `delivery_body`
- **THEN** сервер возвращает статус существующей записи и в outbox остаётся ровно одна запись с этим `delivery_id`

### Requirement: Состояния доставки и диагностические поля
Файл события SHALL хранить `delivery_state` из набора `pending`, `queued`, `inflight`, `in_memory`, `persisted`, `submitted_unconfirmed` (только legacy) и `needs_manual`. Поля `delivery_quality`, `deferred_reason` и `delivery_error` SHALL быть только диагностическими и SHALL NOT переводить событие в необратимое состояние при временном отказе сети или guard.

#### Scenario: AD-12 Отражение статуса записи Herdr
- **GIVEN** `agent.prompt_status` сообщает `entry.status` равным `queued`, `inflight` или `in_memory`
- **WHEN** доставщик синхронизирует событие
- **THEN** `delivery_state` отражает этот статус, а `delivered_at` остаётся пустым

#### Scenario: AD-13 Подтверждение персиста
- **GIVEN** `agent.prompt_status` сообщает `entry.status == "persisted"` или идемпотентный enqueue вернул `queue_status == "persisted"`
- **WHEN** доставщик синхронизирует событие
- **THEN** атомарно выставляются `delivery_state = "persisted"`, `persisted_at`, `delivered_at` и `delivery_quality = "persisted_session_entry"`

#### Scenario: AD-14 Временный отказ не делает событие потерянным
- **GIVEN** доставка отложена из-за guard или недоступности сокета
- **WHEN** доставщик записывает результат попытки
- **THEN** событие остаётся `pending` с `deferred_reason`, а `delivery_error` содержит только диагностический текст последней ошибки

### Requirement: Смысл delivered_at и acknowledged_at
Для structured-доставки `delivered_at` SHALL выставляться только в момент подтверждения `persisted`; пока запись в outbox имеет статус `queued`, `inflight` или `in_memory`, `delivered_at` SHALL оставаться пустым. `acknowledged_at` SHALL выставляться только командой `agent-run.py events --ack <имя>`. Событие в состоянии `pending` SHALL всегда иметь пустой `delivered_at`.

#### Scenario: AD-15 delivered_at только при persisted
- **GIVEN** structured-запись принята в outbox, но ещё не подтверждена на диске сессии
- **WHEN** доставщик или владелец повтора обходят событие
- **THEN** `delivered_at` пуст, событие не считается финальным и текст не пересылается заново

#### Scenario: AD-16 acknowledged_at только явной командой
- **GIVEN** событие доставлено и `delivered_at` выставлен
- **WHEN** модель не вызывала `events --ack`
- **THEN** `acknowledged_at` остаётся пустым, а после вызова `events --ack <имя>` он выставляется

#### Scenario: AD-17 Legacy-успех считается отправленным
- **GIVEN** legacy-отправка завершилась успехом
- **WHEN** доставщик сохраняет результат
- **THEN** выставляются `submitted_at`, `delivered_at`, `delivery_state = "submitted_unconfirmed"` и `delivery_quality = "pty_echo_unconfirmed"`, а автоматический повтор текста не выполняется

### Requirement: Временные отказы структурной доставки
При `prompt_outbox_full`, таймауте или обрыве сокета до получения ответа событие SHALL оставаться в `delivery_state = "pending"` с `deferred_reason`. Повтор SHALL выполняться только структурным путём с теми же `delivery_id` и `delivery_body`. При недоступном сокете на probe событие SHALL оставаться `pending` с `deferred_reason = "herdr_socket_unreachable"` без слепой legacy-отправки.

#### Scenario: AD-18 Переполнение outbox
- **GIVEN** сервер отвечает ошибкой `prompt_outbox_full`
- **WHEN** доставщик обрабатывает ответ
- **THEN** событие остаётся `pending` с `deferred_reason = "prompt_outbox_full"`, а `delivered_at` пуст

#### Scenario: AD-19 Потерянный ответ enqueue
- **GIVEN** сокет оборвался или истёк срок ожидания ответа на `agent.prompt` с `queue: true`
- **WHEN** доставщик обрабатывает попытку
- **THEN** событие остаётся `pending`, а следующая попытка повторяет только структурный enqueue с теми же `delivery_id` и `delivery_body`

#### Scenario: AD-20 Недоступный сокет на probe
- **GIVEN** сокет Herdr недоступен: таймаут, отказ соединения или отсутствие файла
- **WHEN** доставщик выполняет probe перед enqueue
- **THEN** событие остаётся `pending` с `deferred_reason = "herdr_socket_unreachable"` и ни структурный, ни legacy-вызов не выполняется

### Requirement: Неоднозначный исход доставки
При `agent_prompt_lost`, `agent_prompt_failed`, `input_guard_cancelled_inflight`, `delivery_conflict` или неопределённом таймауте raw-отправки событие SHALL переходить в `delivery_state = "needs_manual"` без автоматического повтора. Полный текст сообщения SHALL оставаться в файле события, а оператор SHALL получать уведомление с путём к нему.

#### Scenario: AD-21 Неоднозначный ответ legacy-отправки
- **GIVEN** `herdr agent prompt` вернул `agent_prompt_lost` или `agent_prompt_failed`
- **WHEN** доставщик обрабатывает ответ
- **THEN** событие переходит в `needs_manual`, текст не пересылается автоматически и остаётся в файле события

#### Scenario: AD-22 Отмена уже начатой посылки гейтом
- **GIVEN** сервер вернул `input_guard_cancelled_inflight`
- **WHEN** доставщик обрабатывает ответ
- **THEN** событие переходит в `needs_manual` без повтора, а оператор уведомляется

#### Scenario: AD-23 Конфликт тела и неопределённый таймаут
- **GIVEN** сервер вернул `delivery_conflict` или raw-отправка завершилась таймаутом с неопределённым исходом
- **WHEN** доставщик обрабатывает попытку
- **THEN** событие переходит в `needs_manual`, `delivered_at` остаётся пустым и автоматический повтор не планируется

### Requirement: Предварительная проверка legacy-ветки
Перед legacy-отправкой доставщик SHALL проверить состояние панели через `herdr agent get` и, если метод доступен, `pane.input_guard.status`. При активном guard, `agent_status == "blocked"` или `agent_status == "unknown"` событие SHALL оставаться `pending` с `deferred_reason`; это SHALL NOT быть `delivery_error` или `needs_manual`, и `Ctrl+C` SHALL NOT отправляться.

#### Scenario: AD-24 Активный guard до отправки
- **GIVEN** `pane.input_guard.status` показывает активный guard
- **WHEN** доставщик готовит legacy-отправку
- **THEN** байты в панель не пишутся, а событие остаётся `pending` с `deferred_reason = "guard_or_blocked"`

#### Scenario: AD-25 Агент на диалоге
- **GIVEN** `herdr agent get` показывает `agent_status == "blocked"`
- **WHEN** доставщик готовит legacy-отправку
- **THEN** событие остаётся `pending` с `deferred_reason = "guard_or_blocked"`, а `Ctrl+C` не отправляется

#### Scenario: AD-26 Неопределённое состояние агента
- **GIVEN** `herdr agent get` показывает `agent_status == "unknown"`
- **WHEN** доставщик готовит legacy-отправку
- **THEN** событие остаётся `pending` с `deferred_reason = "parent_unknown"` до следующей попытки владельца повтора

### Requirement: Legacy-отправка одним вызовом
Legacy-отправка SHALL выполняться одним вызовом `herdr agent prompt <pane> <text> --wait --until working --until done --until blocked --timeout 30`, а не парой `pane send-text` и `send-keys enter`. Код ошибки SHALL читаться из JSON в stderr с подстроковым fallback. Полное тело сообщения SHALL оставаться в файле события.

#### Scenario: AD-27 Успешная legacy-отправка
- **GIVEN** предварительная проверка панели прошла
- **WHEN** доставщик отправляет сообщение
- **THEN** выполняется один вызов `herdr agent prompt` с указанными флагами и событие получает `submitted_unconfirmed` с `pty_echo_unconfirmed`

#### Scenario: AD-28 Отказ до записи байта
- **GIVEN** legacy-отправка отклонена кодом `agent_blocked` или `input_guard_active`
- **WHEN** доставщик обрабатывает ответ
- **THEN** событие возвращается в `pending` с `deferred_reason = "guard_or_blocked"`, `delivered_at` пуст, а `Ctrl+C` не отправляется

#### Scenario: AD-29 Разбор кода ошибки
- **GIVEN** `herdr agent prompt` завершился с ошибкой
- **WHEN** доставщик определяет её код
- **THEN** код читается из JSON в stderr, а при невалидном JSON используется подстроковый поиск `agent_blocked` и `input_guard_active`

### Requirement: Ожидание диалога не является сбоем
`agent_blocked` и `input_guard_active` SHALL трактоваться как ожидание пользовательского диалога, а не сбой агента. `nudge_child` и `supervise_loop` SHALL NOT отправлять `Ctrl+C`, закрывать workspace или эскалировать ребёнка в `failed`. `nudge_child` SHALL NOT ставить nudge в outbox.

#### Scenario: AD-30 Подталкивание при активном guard
- **GIVEN** у ребёнка активен guard или `agent_status == "blocked"`
- **WHEN** `nudge_child` решает отправить nudge
- **THEN** байты не отправляются, попытка считается отложенной, статус ребёнка не меняется на `failed` и эскалация не вызывается

#### Scenario: AD-31 Подталкивание зависшего ребёнка
- **GIVEN** ребёнок в `idle` без активного guard и без диалога
- **WHEN** `nudge_child` отправляет nudge
- **THEN** используется один вызов `herdr agent prompt`, а ответы `input_guard_active` и `agent_blocked` обрабатываются как отложенные без ошибки

#### Scenario: AD-32 Цикл супервизора при отложенном nudge
- **GIVEN** супервизор обрабатывает отложенный nudge
- **WHEN** `supervise_loop` продолжает работу
- **THEN** он не считает попытку неудачей, не отправляет `Ctrl+C` и не закрывает workspace ребёнка

### Requirement: Отложенный стартовый промпт
Если при старте панель заблокирована диалогом или `send-text` вернул `input_guard_active`, `cmd_start` SHALL сохранить промпт в записи агента как `pending_prompt` со статусом `launch_blocked` и SHALL NOT отправлять `Ctrl+C` или закрывать workspace. Владелец повтора SHALL доставить `pending_prompt` одним вызовом `herdr agent prompt` после снятия guard и `idle`, затем очистить поле.

#### Scenario: AD-33 Старт при заблокированной панели
- **GIVEN** `agent get` показывает `blocked` или активен guard
- **WHEN** `cmd_start` готовит отправку стартового промпта
- **THEN** промпт сохраняется как `pending_prompt` со статусом `launch_blocked`, а `Ctrl+C` и закрытие workspace не выполняются

#### Scenario: AD-34 Ошибка input_guard_active на send-text
- **GIVEN** `send-text` вернул `input_guard_active`
- **WHEN** `cmd_start` обрабатывает ошибку
- **THEN** текст промпта целиком сохраняется в `pending_prompt`, workspace не закрывается и `Ctrl+C` не отправляется

#### Scenario: AD-35 Доставка отложенного промпта
- **GIVEN** у агента есть `pending_prompt`, guard снят и агент в `idle`
- **WHEN** владелец повтора выполняет проход
- **THEN** промпт отправляется одним вызовом `herdr agent prompt` и `pending_prompt` очищается

### Requirement: Per-parent lock доставки
Все пути доставки одного родителя SHALL использовать lock-файл `events/.deliver-<parent_safe_key>.lock`. Detached `deliver` и `deliver <name>` SHALL брать блокирующий `flock(LOCK_EX)`. `supervise_loop`, `events` и `list` SHALL использовать только `flock(LOCK_EX | LOCK_NB)` и выходить при занятом локе. Глобальный `events/.deliver.lock` SHALL NOT использоваться.

#### Scenario: AD-36 Блокирующий лок фонового доставщика
- **GIVEN** другой процесс уже доставляет события этому родителю
- **WHEN** запускается detached `deliver` или `deliver <name>`
- **THEN** процесс ожидает освобождения per-parent лока и входит в критическую секцию только после него

#### Scenario: AD-37 Неблокирующий обход
- **GIVEN** per-parent лок занят другим процессом
- **WHEN** `supervise_loop`, `events` или `list` выполняют reconcile
- **THEN** они немедленно выходят без ожидания и не блокируют поток супервизора или ответ команды

#### Scenario: AD-38 Разные родители доставляются параллельно
- **GIVEN** есть события для двух разных родителей
- **WHEN** доставка запускается одновременно для обоих
- **THEN** критические секции не пересекаются по времени и ни один процесс не создаёт общий `events/.deliver.lock`

### Requirement: Владелец повтора доставки
`reconcile_and_drive_deliveries` SHALL обходить события с `delivery_state` в `pending`, `queued`, `inflight`, `in_memory`, а также старые события без поля `delivery_state` при пустом `delivered_at`. Он SHALL синхронизировать статус через `agent.prompt_status {pane_id, delivery_id}` и SHALL NOT пересылать события `needs_manual` и `submitted_unconfirmed`.

#### Scenario: AD-39 Обход отложенных событий
- **GIVEN** у родителя есть события в `pending`, `queued`, `inflight` или `in_memory`
- **WHEN** выполняется проход владельца повтора
- **THEN** для каждого синхронизируется статус через `agent.prompt_status`, а события `pending` двигаются дальше по выбранной ветке

#### Scenario: AD-40 Запрет автоматической пересылки
- **GIVEN** событие имеет `delivery_state` равный `needs_manual` или `submitted_unconfirmed`
- **WHEN** выполняется проход владельца повтора
- **THEN** событие не пересылается и остаётся видимым оператору в `events` и `list`

#### Scenario: AD-41 Старое событие без поля состояния
- **GIVEN** файл события не содержит поля `delivery_state`, а `delivered_at` пуст
- **WHEN** выполняется проход владельца повтора
- **THEN** событие считается отложенным и обрабатывается как `pending`

#### Scenario: AD-42 Запуск владельца повтора
- **GIVEN** супервизор родителя завершён и новых событий нет
- **WHEN** оператор или планировщик вызывает `agent-run.py deliver --pending`
- **THEN** отложенные события подхватываются и доставляются; тот же проход выполняется в `supervise_loop` и в detached worker после нового события

### Requirement: Синхронизация статуса в events и list
Команды `events` и `list` SHALL только синхронизировать локальные поля из `agent.prompt_status` короткими сокетными вызовами со сроком 1 с и SHALL NOT запускать отправку сообщений. При недоступном сокете они SHALL показывать последнее сохранённое локальное состояние без ошибки. Синхронизация SHALL выполняться и для событий с `acknowledged_at`, пока `delivery_state` автоматический; подтверждение SHALL NOT останавливать зеркалирование статуса и SHALL NOT делать такое событие drivable.

#### Scenario: AD-43 Короткая синхронизация статуса
- **GIVEN** у события есть `delivery_id`
- **WHEN** вызывается `events` или `list`
- **THEN** статус синхронизируется вызовом `agent.prompt_status` со сроком 1 с и тяжёлых отправок не выполняется

#### Scenario: AD-44 Недоступный сокет при отображении
- **GIVEN** сокет Herdr недоступен
- **WHEN** вызывается `events` или `list`
- **THEN** команда показывает последнее локальное состояние и не блокируется

#### Scenario: AD-50 Догоняющее зеркалирование после подтверждения
- **GIVEN** событие имеет `acknowledged_at`, а `delivery_state` равен `queued`, `inflight`, `in_memory` или `pending` при начатой структурной доставке
- **WHEN** сервер сообщает `entry.status == "persisted"`, и вызывается `events --all`, `list` или `deliver <имя>`
- **THEN** файл события получает `delivery_state = "persisted"`, `persisted_at`, `delivered_at` и `delivery_quality = "persisted_session_entry"`, `acknowledged_at` сохраняется, новая отправка не выполняется, а событие не становится drivable

#### Scenario: AD-51 Подтверждение после синхронизации статуса
- **GIVEN** у события начата структурная доставка в автоматическом состоянии
- **WHEN** вызывается `events --ack <имя>` и per-parent лок свободен
- **THEN** статус записи синхронизируется до записи `acknowledged_at`; при занятом локе `acknowledged_at` записывается без ожидания, а статус догоняется позже командами `events --all`, `list`, `deliver <имя>`

#### Scenario: AD-52 Терминальные состояния после подтверждения не меняются
- **GIVEN** подтверждённое событие находится в `persisted`, `submitted_unconfirmed` или `needs_manual`, либо не имеет поля `delivery_state`
- **WHEN** вызывается `events --all`, `list`, `events --ack` или `deliver <имя>`
- **THEN** поля доставки не меняются, сервер не опрашивается по этому событию и отправок не выполняется

### Requirement: Запреты для воркеров
Хук `hooks/forbid.py` SHALL запрещать воркерам `agent send-keys`, любые подкоманды `herdr pane input-guard` и флаг `--force` в `pane send-*`, `pane run`, `agent prompt` и `agent send-keys`. Read-only команды `agent get`, `agent list`, `agent wait` и `pane list` SHALL оставаться разрешёнными. `--force` и `input-guard release`/`clear` SHALL оставаться доступными только оператору.

#### Scenario: AD-45 Запрет записи и guard-команд
- **GIVEN** команда выполняется в агентском контексте
- **WHEN** воркер вызывает `agent send-keys` или любую подкоманду `herdr pane input-guard`
- **THEN** хук блокирует вызов

#### Scenario: AD-46 Запрет флага force
- **GIVEN** команда выполняется в агентском контексте
- **WHEN** воркер передаёт `--force` или `--force=true` в `pane send-*`, `pane run`, `agent prompt` или `agent send-keys`
- **THEN** хук блокирует вызов

#### Scenario: AD-47 Разрешённые read-only команды
- **GIVEN** команда выполняется в агентском контексте
- **WHEN** воркер вызывает `agent get`, `agent list`, `agent wait` или `pane list`
- **THEN** хук пропускает вызов

### Requirement: Поведение push-agent.sh
`push-agent.sh` SHALL обрабатывать `input_guard_active` так же, как `agent_blocked`: ожидать снятия guard и `idle` и повторять отправку. При `input_guard_cancelled_inflight`, `agent_prompt_lost` и `agent_prompt_failed` скрипт SHALL NOT повторять отправку и SHALL зафиксировать неоднозначный исход.

#### Scenario: AD-48 Ожидание при активном guard
- **GIVEN** `herdr agent prompt` вернул `input_guard_active`
- **WHEN** `push-agent.sh` обрабатывает ответ
- **THEN** он ждёт снятия guard и `idle` и повторяет отправку в той же ветке, что и для `agent_blocked`

#### Scenario: AD-49 Неоднозначный исход без повтора
- **GIVEN** `herdr agent prompt` вернул `input_guard_cancelled_inflight`, `agent_prompt_lost` или `agent_prompt_failed`
- **WHEN** `push-agent.sh` обрабатывает ответ
- **THEN** повторная отправка не выполняется, а исход фиксируется в `push.log`
