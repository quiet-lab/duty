#!/usr/bin/env bash
# Сообщение агенту задачи в его панель herdr: простаивающая сессия просыпается,
# работающая получает строку в очередь.
#
#   push-agent.sh <каталог задачи> <строка> [--no-wait]
#
# Имя агента и панель берутся из служебного блока brief.md в момент отправки
# (последний блок: продолжение --resume дописывает новый), поэтому строка
# находит агента и после перезапуска. herdr agent prompt отвечает
# agent_not_found на панели без агента и в оболочку ничего не набирает.
# Агент ждёт ответа на диалог (agent_blocked) или панель закрыта защитой
# диалога (input_guard_active — отказ гейта до записи байта в PTY, строка не
# набрана) — отправка повторяется после смены состояния по событию
# herdr agent wait; с --no-wait (хуки, которым нельзя ждать) повтора нет.
# Неоднозначный исход (input_guard_cancelled_inflight — посылка отменена на
# середине, agent_prompt_lost, agent_prompt_failed) повтора не получает:
# часть текста могла остаться в редакторе, досылка дала бы дубль.
# Ожидание herdr agent wait срока не имеет: его
# конец — смена состояния агента либо закрытие вкладки, из которой идёт
# отправка: tab-run.sh игнорирует SIGHUP, а ожидание запускается с SIGHUP
# по умолчанию (env --default-signal) и кончается вместе с вкладкой.
# Коды: 0 — строка принята, 3 — некому или не принято (tab-run.sh показывает
# уведомление herdr), 2 — ошибка вызова. Записки с блоком нет — не задача duty,
# код 0 без отправки.

set -uo pipefail

die() { printf 'push-agent.sh: %s\n' "$*" >&2; exit 2; }

# SIGHUP по умолчанию только для ожидания: остальная отправка закрытием
# вкладки не обрывается. env без --default-signal (coreutils до 8.31) —
# ожидание как есть.
default_hup=()
env --default-signal=HUP true 2> /dev/null && default_hup=(env --default-signal=HUP)

[ $# -ge 2 ] || die 'вызов: push-agent.sh <каталог задачи> <строка> [--no-wait]'
task=$1 text=$2
wait_blocked=1
[ "${3:-}" = --no-wait ] && wait_blocked=0
# Строка уходит как одно сообщение: перевод строки отправил бы её по частям.
text=${text//$'\n'/ }

brief=$task/brief.md
service_value() { # начало строки блока -> значение в первых обратных кавычках
    grep -F -- "- $1: \`" "$brief" 2> /dev/null | tail -n 1 | sed -E 's/^[^`]*`([^`]*)`.*/\1/'
}
name=$(service_value 'агент herdr и сессия Claude')
pane=$(service_value 'панель агента')
[ -n "$name$pane" ] || { printf 'нет служебного блока в %s: отправки нет\n' "$brief"; exit 0; }

target=
for candidate in "$name" "$pane"; do
    if [ -n "$candidate" ] && herdr agent get "$candidate" > /dev/null 2>&1; then
        target=$candidate
        break
    fi
done
[ -n "$target" ] || { printf 'агента %s и панели %s нет: строка не отправлена: %s\n' "$name" "$pane" "$text"; exit 3; }

# Предел попыток — на случай агента, снова и снова встающего на диалог, и
# панели, которая всё не снимает защиту диалога.
why_now=
why_always=
for _ in 1 2 3 4 5 6 7 8; do
    if out=$(herdr agent prompt "$target" "$text" 2>&1); then
        printf 'отправлено %s: %s\n' "$target" "$text"
        exit 0
    fi
    # Порядок важен: input_guard_cancelled_inflight содержит подстроку
    # input_guard_ и не должен попасть в ветку повтора.
    case $out in
        *input_guard_cancelled_inflight*)
            # Неоднозначный исход: посылка уже принята и отменена на середине,
            # часть текста могла остаться в редакторе. Ни ожидания, ни повтора.
            printf 'отправка агенту %s прервана на середине (input_guard_cancelled_inflight), часть текста могла остаться в редакторе, повтора нет: %s\n' "$target" "$text"
            exit 3
            ;;
        *input_guard_active*)
            # Отказ гейта до записи байта в PTY: строка не набрана целиком,
            # повтор допустим — но только после снятия защиты.
            why_now='под защитой диалога (ввод не принят)'
            why_always='недоступен: панель всё время под защитой диалога'
            ;;
        *agent_blocked*)
            why_now='ждёт ответа на диалог'
            why_always='всё время на диалоге'
            ;;
        *agent_prompt_lost* | *agent_prompt_failed*)
            # Исход неоднозначен: посылка могла уйти — повтора нет.
            printf 'herdr agent prompt %s: %s\n' "$target" "$out"
            exit 3
            ;;
        *) printf 'herdr agent prompt %s: %s\n' "$target" "$out"; exit 3 ;;
    esac
    [ "$wait_blocked" = 1 ] || { printf 'агент %s %s, строка не отправлена: %s\n' "$target" "$why_now" "$text"; exit 3; }
    ${default_hup[@]+"${default_hup[@]}"} herdr agent wait "$target" --until idle --until working --until "done" > /dev/null 2>&1 \
        || { printf 'ожидание агента %s оборвалось: %s\n' "$target" "$text"; exit 3; }
done
printf 'агент %s %s, строка не отправлена: %s\n' "$target" "$why_always" "$text"
exit 3
