#!/usr/bin/env python3
"""Проверка упоминаний сведений рабочего проекта в публичном репозитории.
" 2>/dev/null; exec python3 -I "$0" "$@" # файл, переданный оболочке (bash файл.py), запускается python3

Шаблоны лежат в местном файле вне репозитория: путь из `DUTY_PUBLIC_PATTERNS`,
иначе `~/.config/duty/public-patterns.txt`. Строка файла — регулярное выражение
Python (без учёта регистра); пустые строки и строки с `#` в начале пропускаются.
Ошибка в выражении — код 2 и номер строки файла. Файла нет — сообщение
в stderr и код 0: проверка пропущена.

Режимы (запуск `python3 -I scripts/public_check.py <режим>`):

- `tree [--rev REV]` — файлы дерева: отслеживаемые файлы рабочего каталога
  или дерево коммита; имена путей тоже проверяются, двоичные файлы пропускаются;
- `message ФАЙЛ` — сообщение коммита (хук commit-msg): строки комментариев
  (`core.commentChar`, по умолчанию `#`) пропускаются, ниже строки-ножниц
  (`git commit -v`) не читается;
- `staged` — имена добавленных файлов и добавленные строки `git diff --cached`
  (хук pre-commit);
- `range СПЕЦИФИКАЦИЯ...` — сообщения, авторы, коммиттеры, имена добавленных
  файлов и добавленные строки коммитов диапазона (хук pre-push); аргументы
  передаются в `git rev-list` (`от..до` или `до --not --remotes=ИМЯ`);
- `tag ТЕГ...` — заголовок и сообщение аннотированного тега;
- `refs [--only-names] [--name ИМЯ]...` — имена местных ветвей и тегов
  (без `--only-names`) и переданные имена.

Находка печатается местом (файл:строка, коммит, имя ссылки) и номером шаблона
в файле шаблонов; текст шаблона и совпавший фрагмент не выводятся.
Код возврата: 1 при находках, 0 без них, 2 при ошибке настройки.
Внешних зависимостей нет (Python 3.11+).
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

DEFAULT_PATTERNS = "~/.config/duty/public-patterns.txt"


def patterns_path() -> Path:
    return Path(os.environ.get("DUTY_PUBLIC_PATTERNS") or DEFAULT_PATTERNS).expanduser()


def load_patterns(path: Path) -> list[tuple[int, re.Pattern[str]]]:
    """Шаблоны файла с номерами строк; ошибка выражения — SystemExit(2)."""
    result: list[tuple[int, re.Pattern[str]]] = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            result.append((number, re.compile(line, re.IGNORECASE)))
        except re.error:
            # Текст выражения не печатается: только номер строки.
            print(f"{path}:{number}: ошибка в регулярном выражении", file=sys.stderr)
            raise SystemExit(2) from None
    return result


class Checker:
    def __init__(self, patterns: list[tuple[int, re.Pattern[str]]]) -> None:
        self.patterns = patterns
        self.found = 0

    def check(self, place: str, text: str) -> None:
        """Печатает место и номера шаблонов, совпавших с текстом."""
        numbers = [n for n, rx in self.patterns if rx.search(text)]
        if numbers:
            self.found += 1
            print(f"{place}: шаблон {', '.join(map(str, numbers))}")

    def check_lines(self, label: str, text: str, first: int = 1) -> None:
        for offset, line in enumerate(text.splitlines()):
            self.check(f"{label}:{first + offset}", line)


def git(*args: str, cwd: str | None = None, data: bytes | None = None) -> bytes:
    r = subprocess.run(
        ["git", *args], cwd=cwd, input=data, capture_output=True, check=False
    )
    if r.returncode != 0:
        print(
            f"git {args[0]}: {r.stderr.decode(errors='replace').strip()}",
            file=sys.stderr,
        )
        raise SystemExit(2)
    return r.stdout


def toplevel() -> str:
    return git("rev-parse", "--show-toplevel").decode().strip()


def decode(data: bytes) -> str:
    return data.decode("utf-8", errors="replace")


def check_tree(c: Checker, rev: str | None) -> None:
    top = toplevel()
    if rev is None:
        for raw in git("ls-files", "-z", cwd=top).split(b"\0"):
            if not raw:
                continue
            name = decode(raw)
            c.check(name, name)
            path = Path(top) / name
            if not path.is_file():
                continue
            data = path.read_bytes()
            if b"\0" not in data:
                c.check_lines(name, decode(data))
        return
    entries: list[tuple[str, str]] = []
    for raw in git("ls-tree", "-r", "-z", rev, cwd=top).split(b"\0"):
        if not raw:
            continue
        meta, _, name = decode(raw).partition("\t")
        _, kind, sha = meta.split()
        if kind == "blob":
            entries.append((sha, name))
    for _, name in entries:
        c.check(name, name)
    out = git(
        "cat-file",
        "--batch",
        cwd=top,
        data="".join(f"{s}\n" for s, _ in entries).encode(),
    )
    pos = 0
    for sha, name in entries:
        end = out.index(b"\n", pos)
        size = int(out[pos:end].split()[2])
        body = out[end + 1 : end + 1 + size]
        pos = end + 1 + size + 1
        if b"\0" not in body:
            c.check_lines(name, decode(body))


COMMENT_CANDIDATES = "#;@!$%^&|:"
SCISSORS = " ------------------------ >8 ------------------------"


def comment_chars() -> tuple[str, ...]:
    """Символы комментария сообщения: `core.commentString`/`core.commentChar`.

    Значение `auto` git выбирает при создании файла сообщения по его содержимому;
    по файлу выбор не восстановить, поэтому строки комментариев не пропускаются
    (проверяются целиком), а строка-ножницы узнаётся по любому из кандидатов git.
    """
    for key in ("core.commentString", "core.commentChar"):
        r = subprocess.run(
            ["git", "config", "--get", key], capture_output=True, check=False
        )
        value = decode(r.stdout).rstrip("\n")
        if r.returncode == 0 and value:
            return () if value == "auto" else (value,)
    return ("#",)


def check_message(c: Checker, path: str) -> None:
    text = Path(path).read_text(encoding="utf-8", errors="replace")
    chars = comment_chars()
    scissors = {ch + SCISSORS for ch in chars or tuple(COMMENT_CANDIDATES)}
    # Разделение по `\n`, как в файле: другие разделители строк не в счёт.
    for number, line in enumerate(text.split("\n"), 1):
        if line.rstrip() in scissors:
            break  # ниже ножниц git commit -v кладёт diff, он не входит в сообщение
        if chars and line.startswith(chars):
            continue
        c.check(f"сообщение:{number}", line)


HUNK = re.compile(r"^@@ -\S+ \+(\d+)")
DIFF_ARGS = ("-U0", "--no-color", "--no-ext-diff", "--src-prefix=a/", "--dst-prefix=b/")


def check_diff(c: Checker, diff: str, prefix: str = "") -> None:
    """Добавленные строки унифицированного diff (-U0).

    Заголовки (`+++ b/файл`) разбираются только вне блока изменений: внутри блока
    любая строка с `+` — содержимое, даже если выглядит как заголовок.
    """
    name = ""
    number = 0
    in_hunk = False
    for line in diff.split("\n"):
        if line.startswith("diff "):
            in_hunk = False
        elif m := HUNK.match(line):
            in_hunk = True
            number = int(m.group(1))
        elif in_hunk:
            if line.startswith("+"):
                c.check(f"{prefix}{name}:{number}", line[1:])
                number += 1
        elif line.startswith("+++ "):
            name = line[4:].removeprefix("b/")


def check_added_names(c: Checker, raw: bytes, prefix: str = "") -> None:
    """Имена добавленных (в том числе переименованных и пустых) файлов."""
    for item in raw.split(b"\0"):
        if item:
            name = decode(item)
            c.check(f"{prefix}{name}", name)


# Только добавления; без поиска переименований переименованный файл — добавление
# под новым именем, а удаление файла с прежним именем проходит.
NAME_ARGS = ("--name-only", "-z", "--no-renames", "--diff-filter=A")


def check_staged(c: Checker) -> None:
    check_added_names(c, git("diff", "--cached", *NAME_ARGS, "--no-ext-diff"))
    check_diff(c, decode(git("diff", "--cached", *DIFF_ARGS)))


def check_range(c: Checker, spec: list[str]) -> None:
    for commit in decode(git("rev-list", *spec)).split():
        short = commit[:10]
        head = decode(
            git("show", "-s", "--format=%an%x00%ae%x00%cn%x00%ce%x00%B", commit)
        )
        author, email, committer, committer_email, message = head.split("\0", 4)
        c.check(f"коммит {short}: автор", author)
        c.check(f"коммит {short}: адрес", email)
        c.check(f"коммит {short}: коммиттер", committer)
        c.check(f"коммит {short}: адрес коммиттера", committer_email)
        for number, line in enumerate(message.split("\n"), 1):
            c.check(f"коммит {short}: сообщение:{number}", line)
        names = git("diff-tree", "-r", "--root", "--no-commit-id", *NAME_ARGS, commit)
        check_added_names(c, names, prefix=f"коммит {short}: ")
        diff = decode(git("show", "--format=", *DIFF_ARGS, commit))
        check_diff(c, diff, prefix=f"коммит {short}: ")


def check_tag(c: Checker, tags: list[str]) -> None:
    """Аннотированные теги: заголовок (в том числе имя и адрес автора тега) и сообщение."""
    for tag in tags:
        text = decode(git("cat-file", "tag", tag))
        for number, line in enumerate(text.split("\n"), 1):
            c.check(f"тег {tag[:10]}:{number}", line)


def check_refs(c: Checker, names: list[str], only_names: bool = False) -> None:
    refs = ""
    if not only_names:
        refs = decode(
            git("for-each-ref", "--format=%(refname:short)", "refs/heads", "refs/tags")
        )
    for name in refs.splitlines() + names:
        c.check(f"ссылка {name}", name)


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(
        description="Проверка упоминаний сведений рабочего проекта"
    )
    sub = ap.add_subparsers(dest="mode", required=True)
    p_tree = sub.add_parser("tree")
    p_tree.add_argument("--rev")
    sub.add_parser("message").add_argument("file")
    sub.add_parser("staged")
    sub.add_parser("range").add_argument("spec", nargs=argparse.REMAINDER)
    sub.add_parser("tag").add_argument("tags", nargs="+")
    p_refs = sub.add_parser("refs")
    p_refs.add_argument("--name", action="append", default=[])
    p_refs.add_argument("--only-names", action="store_true")
    args = ap.parse_args(argv)

    path = patterns_path()
    if not path.is_file():
        print(f"шаблонов нет: {path}, проверка пропущена", file=sys.stderr)
        return 0
    c = Checker(load_patterns(path))
    if args.mode == "tree":
        check_tree(c, args.rev)
    elif args.mode == "message":
        check_message(c, args.file)
    elif args.mode == "staged":
        check_staged(c)
    elif args.mode == "range":
        check_range(c, args.spec)
    elif args.mode == "tag":
        check_tag(c, args.tags)
    else:
        check_refs(c, args.name, args.only_names)
    if c.found:
        print(f"{c.found} находок", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
