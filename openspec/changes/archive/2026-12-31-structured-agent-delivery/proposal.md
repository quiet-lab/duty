# Proposal

## Why

Сейчас `duty` доставляет события родителю через PTY: `pane send-text` плюс `send-keys enter` или `herdr agent prompt`. С новым Herdr, где внешний пакет диалога закрывает панель input guard на время диалога, такая отправка либо отклоняется, либо попадает в диалог, а потерянный ответ на уже отправленный текст приводит к слепому повтору и дублю в редакторе. Автоматического владельца повтора нет: одна неудачная попытка оставляет событие с `delivery_error` навсегда.

## What Changes

- Добавить общий клиент сокета Herdr `scripts/herdr_prompt.py` и встроить его в `agent-run.py` и `push-agent.sh`.
- Ввести обязательный read-only probe `agent.prompt_status` перед каждым новым enqueue и sticky-флаг `structured_attempted`, запрещающий откат на legacy после начала структурной доставки.
- Хранить в файле события `delivery_id`, детерминированный `delivery_body`, `delivery_state`, времена доставки и диагностические поля.
- Заменить глобальный `events/.deliver.lock` на per-parent lock и добавить владельца повтора `reconcile_and_drive_deliveries`.
- Сделать `agent_blocked` и `input_guard_active` ожиданием, а не сбоем: `nudge_child`, `supervise_loop`, `cmd_start` и `push-agent.sh` не шлют `Ctrl+C`, не закрывают workspace и не эскалируют в `failed`.
- Расширить `hooks/forbid.py`: воркерам запрещены `agent send-keys`, `herdr pane input-guard …` и флаг `--force`.
- Сохранить совместимость со старым Herdr 0.9.5 и старой integration v10 через legacy-ветку.

## Capabilities

### New Capabilities

- `agent-delivery`: наблюдаемый контракт доставки событий `duty` между агентами — выбор structured или legacy ветки, идемпотентность, состояния доставки, блокировки, владелец повтора и запреты для воркеров.

### Modified Capabilities

Нет: спецификаций этой возможности в репозитории ещё нет.

## Impact

- Новые и изменённые файлы: `scripts/herdr_prompt.py`, `scripts/agent-run.py`, `scripts/push-agent.sh`, `hooks/forbid.py`, `README.md`, `agents/*.md`.
- Формат `events/<name>.json` расширяется новыми полями; старые события без `delivery_state` продолжают обрабатываться владельцем повтора.
- Внешние системы: сокет Herdr (`agent.prompt_status`, `agent.prompt` с `queue: true`) и CLI `herdr agent prompt`; при старом Herdr поведение деградирует до legacy-ветки.
- Тесты `duty` получают локальный mock Herdr на Unix-сокете; производственные сценарии `tab-run.sh` и `wait-done.sh` не меняются.
