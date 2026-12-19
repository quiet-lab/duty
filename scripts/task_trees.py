"""Деревья git в каталоге задачи: перечень с классами, уборка, сверка с отчётом.
" 2>/dev/null; exec python3 -I "$0" "$@" # файл, переданный оболочке (bash файл.py), запускается python3

Один источник логики для «Завершения» исполнителя (agents/worker.md),
`dispatch.sh close` и `/duty:cleanup`. Дерево — каталог с `.git` (каталог
или файл) под указанным путём, сам путь тоже; `node_modules` не обходится.

Классы (порядок проверки; сомнение решается в пользу `unpushed`):

- `dirty` — есть правки (`git status --porcelain` не пуст, в том числе
  неотслеживаемые файлы), игнорируемые файлы вне кэшей (`CACHES`) или git
  не ответил;
- `snapshot` — клон без единого remote в `runs/*-inputs/` каталога
  (снимок входов прогона оснастки);
- `unpushed` — есть коммиты вне ссылок `origin` (`git rev-list <ссылки>
  --not --remotes=origin`), у которых нет эквивалента по patch-id среди
  коммитов origin (как `git cherry`); слияние вне origin (в том числе stash),
  пустой коммит, отсутствие remote `origin`, несработавший `git fetch`,
  связанные worktree у клона и сам переданный каталог как дерево — тоже
  `unpushed`;
- `in-origin` — всё остальное: HEAD содержится в ветви origin либо все
  коммиты вне origin эквивалентны по patch-id.

Ссылки origin перед классами обновляются: `git fetch --prune --no-tags
origin` один раз на репозиторий (ветвь, удалённая на сервере без слияния,
не считается доказательством). Проверяемые ссылки: у worktree — только HEAD
(ветви остаются в основном репозитории), у клона — все ссылки (`--all`):
удаление каталога уносит их. Дерево с вложенным деревом класса `dirty` или
`unpushed` получает этот класс: убрать внешнее — потерять вложенное.

Команды:

- `list <каталог> [--json]` — таблица «Класс | Дерево | Вид | Ветвь |
  Подробности | Команда»;
- `remove <каталог> [--root <проект>]` — удаляет деревья `in-origin`
  и `snapshot` (worktree — `git worktree remove`, затем его ветвь, если она
  не из `git.protected`, `git.working`, `git.keep_prefixes`; клон и снимок —
  каталогом), печатает `tree_removed=<путь>\t<класс>`; дерево с процессом
  внутри (`/proc/<pid>/cwd`) не трогает: `tree_kept=<путь>\tпроцесс в дереве`;
- `check <каталог> --report <report.md>` — код 1 и перечень деревьев
  `unpushed` и `dirty`, которых нет в первой ячейке строк таблицы раздела
  «Деревья и ветви» отчёта (путь абсолютный, от каталога, с `./`
  или `$DUTY_TASK/`; форма — reference/report.md);
- `record <каталог> <kind> key=value…` — строка учёта созданного
  `created.jsonl` (`dutylib.record_created`, `by=record`); виды и поля —
  `KINDS` (worktree, clone, branch, remote-branch, container, image, compose,
  dir, process, pr, volume, network, database, snapshot, buildkit, builder);
  у процесса недостающие `pgid`/`start_time`/`start_ticks` берутся из
  `/proc`, у образа `id` — из `docker image inspect`; без `created.jsonl`
  (задача прежней версии) запись пропускается;
- `hold <каталог> [--root]` — проверка задержки `hold.md`: строки
  `причина:` и `условие:` (`pr <репозиторий>#<номер>`, `merged <репозиторий>
  <ветвь или хеш> <цель>`, `branch-gone <репозиторий> <ветвь>`, `signal <имя>`,
  проектное `<вид>` из `.duty/hold.d/<вид>`); выполненное условие дописывает
  `снята: <условие>`; код 1 — задержка действует;
- `pending [--json] [--results <каталог>] [--root]` — задачи «задержана»
  и «ждёт приёмки» (идущие и переданные не перечисляются); код 1 — есть
  «ждёт приёмки»;
- `accept <каталог> [--apply] [--root]` — перечень созданного (учёт и деревья
  под каталогом), все проверки до первого удаления (`finding=`, итог
  `refused=`, код 1), без `--apply` — только перечень (`plan=`, `dry_run=`);
  до плана — `git fetch --prune --no-tags origin` по всем репозиториям
  (сбой — отказ); проверки: dirty/unpushed независимо от отчёта, открытый PR,
  неслитая ветвь, активные cwd/fd/mount/ссылка, чужие и неучтённые
  процессы и Docker-ресурсы с меткой `duty.task`, переставленный тег образа,
  неизвестный владелец; классификация `class=task-owned`,
  `published/release-owned`, `shared-stand-owned`, `nuitka-cache`
  (передача — `owner`+`digest`+ссылка); stand-owned результаты, homes и
  каталоги экземпляров не удаляются, но блокируют активный invocation,
  живой надзиратель/подписка/ссылка и `ready.json` в ожидании release
  (терминальный `current.json.state=finished` + корневой `done=0` сохраняется);
  с `--apply` — точечная уборка по ID без `git worktree prune` и глобальных
  Docker prune, worktree — `git worktree remove`, среди task-owned остаётся
  только кеш Nuitka: `removed=<вид>\t<объект>\t<хеш>`,
  `kept=<вид>\t<объект>\t<причина>`, `report=<путь>` до удаления каталога,
  `control=...`, итог `accepted=<имя>`.

Цель ветвей для `git cherry` — родитель по «Раскладке» README
(`git.parent_key` в `.gitmodules`, `git.default_parent`), иначе
`origin/HEAD`; цели нет в origin — отказ. Файлы под uid из `/etc/subuid`
удаляются `rootlesskit rm -rf`, под иным чужим uid — отказ.

Без ожиданий и таймеров; сеть — `git fetch`, `git ls-remote`, `git push
--delete` origin (только слитые ветви-копии) и Bitbucket для условия `pr`.
"""

import argparse
import importlib.util
import json
import os
import re
import select
import shlex
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType

HERE = Path(__file__).resolve().parent
CLASSES = ("dirty", "unpushed", "snapshot", "in-origin")
REMOVABLE = ("in-origin", "snapshot")
SECTION = "Деревья и ветви"
# Игнорируемые каталоги и файлы, которые восстанавливаются сборкой: не работа.
CACHES = {
    "node_modules",
    "__pycache__",
    ".mypy_cache",
    ".ruff_cache",
    ".pytest_cache",
    "target",
    "dist",
    "build",
    ".venv",
    "venv",
    ".cache",
    ".next",
    "test-results",
    "playwright-report",
    "coverage",
    ".tox",
}


_MODULES: dict[str, ModuleType] = {}


def _load(name: str) -> ModuleType:
    """Модули плагина импортируются по пути: под `python3 -I` каталог сценария не в sys.path.

    Один экземпляр модуля на процесс: классы (`dutylib.ProcIndex`) сравниваются
    между вызовами."""
    if name in _MODULES:
        return _MODULES[name]
    spec = importlib.util.spec_from_file_location(name, HERE / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    _MODULES[name] = module
    return module


def _git(
    tree: Path, *args: str, stdin: str | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-c", "core.quotepath=false", "-c", "log.showSignature=false", *args],
        cwd=tree,
        input=stdin,
        capture_output=True,
        text=True,
        check=False,
    )


@dataclass
class Tree:
    path: Path
    kind: str = "клон"  # «worktree» или «клон»
    common: Path | None = None  # общий каталог git (у worktree — основного репозитория)
    branch: str = ""
    cls: str = "unpushed"
    detail: str = ""
    # Строка внутри list[...]: dataclass не ищет модуль в sys.modules (загрузка по пути).
    nested: list["Tree"] = field(default_factory=list)

    def as_dict(self) -> dict[str, str]:
        return {
            "path": str(self.path),
            "kind": self.kind,
            "branch": self.branch,
            "class": self.cls,
            "detail": self.detail,
        }


def is_bare(path: Path) -> bool:
    """Голый или зеркальный репозиторий: HEAD, objects и refs без `.git`."""
    return (
        (path / "HEAD").is_file()
        and (path / "objects").is_dir()
        and (path / "refs").is_dir()
        and not (path / ".git").exists()
    )


def find_trees(top: Path) -> list[Path]:
    """Каталоги с `.git` и голые репозитории под top (и сам top), без обхода
    `.git`, `node_modules` и самих голых репозиториев."""
    found: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(top):
        if ".git" in dirnames or ".git" in filenames or is_bare(Path(dirpath)):
            found.append(Path(dirpath))
        if is_bare(Path(dirpath)):
            dirnames[:] = []
            continue
        dirnames[:] = sorted(d for d in dirnames if d not in (".git", "node_modules"))
    return found


def local_origin(tree: Path) -> Path | None:
    """Путь origin, если его адрес — местный путь (а не сервер); иначе None."""
    url = _git(tree, "remote", "get-url", "origin").stdout.strip()
    if not url:
        return None
    if "://" in url:
        if not url.startswith("file://"):
            return None
        url = url.removeprefix("file://")
    elif re.match(r"^[^/:]+:", url):
        return None  # host:путь — адрес ssh
    path = Path(url).expanduser()
    return (path if path.is_absolute() else tree / path).resolve()


def _patch_ids(tree: Path, *revs: str) -> dict[str, str] | None:
    """commit -> patch-id для коммитов без слияний из revs; None — git не ответил."""
    log = _git(
        tree,
        "log",
        "-p",
        "--no-merges",
        "--no-color",
        "--no-ext-diff",
        "--pretty=medium",
        *revs,
    )
    if log.returncode != 0:
        return None
    if not log.stdout:
        return {}
    ids = _git(tree, "patch-id", "--stable", stdin=log.stdout)
    if ids.returncode != 0:
        return None
    out: dict[str, str] = {}
    for line in ids.stdout.splitlines():
        pid, _, commit = line.partition(" ")
        out[commit] = pid
    return out


def _outside_origin(tree: Path, refs: list[str]) -> tuple[str, str]:
    """Класс и подробности по коммитам refs вне origin."""
    unique = _git(tree, "rev-list", *refs, "--not", "--remotes=origin")
    if unique.returncode != 0:
        return "unpushed", "git rev-list не выполнен"
    commits = unique.stdout.split()
    if not commits:
        return "in-origin", "все коммиты в ветвях origin"
    merges = _git(tree, "rev-list", "--merges", *refs, "--not", "--remotes=origin")
    if merges.returncode != 0 or merges.stdout.strip():
        return "unpushed", f"вне origin {len(commits)} коммитов, среди них слияние"
    own = _patch_ids(tree, *refs, "--not", "--remotes=origin")
    # Копия в origin не старше своего коммита: коммиты origin раньше самого
    # старого своего не сравниваются. Промах здесь даёт unpushed, не удаление.
    stamps = _git(tree, "log", "--format=%ct", *refs, "--not", "--remotes=origin")
    since = min((int(x) for x in stamps.stdout.split()), default=0)
    theirs = _patch_ids(tree, f"--since=@{since}", "--remotes=origin", "--not", *refs)
    if own is None or theirs is None:
        return "unpushed", f"вне origin {len(commits)} коммитов, patch-id не получен"
    known = set(theirs.values())
    # Коммит без patch-id (пустой) эквивалента не имеет.
    alone = [c for c in commits if own.get(c) not in known]
    if alone:
        return (
            "unpushed",
            f"вне origin {len(alone)} из {len(commits)} коммитов без эквивалента",
        )
    return "in-origin", f"{len(commits)} коммитов в origin под другим хешем (patch-id)"


def _ignored_work(status: str) -> list[str]:
    """Игнорируемые пути (`!!`) вне кэшей `CACHES`."""
    found = []
    for line in status.splitlines():
        if line.startswith("!! "):
            rel = line[3:].strip().strip('"')
            parts = Path(rel).parts
            if not any(p in CACHES or p.endswith((".pyc", ".pyo")) for p in parts):
                found.append(rel)
    return found


def classify(path: Path, top: Path | None = None, fetch_failed: bool = False) -> Tree:
    """Класс одного дерева без учёта вложенных; top — каталог задачи."""
    tree = Tree(path=path)
    if is_bare(path):
        tree.kind, tree.cls, tree.detail = "голый", "unpushed", "голый репозиторий"
        tree.common = path.resolve()
        return tree
    dirs = _git(path, "rev-parse", "--absolute-git-dir", "--git-common-dir")
    status = _git(path, "status", "--porcelain", "--ignored")
    if dirs.returncode != 0 or status.returncode != 0:
        tree.cls, tree.detail = (
            "dirty",
            "git не ответил: " + (dirs.stderr or status.stderr).strip()[:120],
        )
        return tree
    git_dir_s, common_s = dirs.stdout.splitlines()[:2]
    git_dir = Path(git_dir_s)
    common = Path(common_s) if Path(common_s).is_absolute() else (path / common_s)
    tree.common = common.resolve()
    tree.kind = "worktree" if git_dir.resolve() != tree.common else "клон"
    tree.branch = _git(
        path, "symbolic-ref", "--quiet", "--short", "HEAD"
    ).stdout.strip()
    changes = [x for x in status.stdout.splitlines() if not x.startswith("!! ")]
    if changes:
        tree.cls, tree.detail = "dirty", f"правок: {len(changes)}"
        return tree
    ignored = _ignored_work(status.stdout)
    if ignored:
        tree.cls, tree.detail = "dirty", "игнорируемые файлы: " + ", ".join(ignored[:3])
        return tree
    if top is not None and path == top:
        tree.cls, tree.detail = "unpushed", "сам каталог — дерево git"
        return tree
    if tree.kind == "клон":
        listed = _git(path, "worktree", "list", "--porcelain").stdout
        linked = sum(1 for x in listed.splitlines() if x.startswith("worktree ")) - 1
        if linked > 0:
            tree.cls, tree.detail = "unpushed", f"связанных worktree: {linked}"
            return tree
    remotes = _git(path, "remote").stdout.split()
    if not remotes:
        rel = path.relative_to(top).parts if top and path.is_relative_to(top) else ()
        inputs = len(rel) >= 3 and rel[0] == "runs" and rel[1].endswith("-inputs")
        if tree.kind == "клон" and inputs:
            tree.cls, tree.detail = "snapshot", "клон без remote в снимке входов"
        else:
            tree.cls, tree.detail = "unpushed", "нет remote origin"
        return tree
    if "origin" not in remotes:
        tree.cls, tree.detail = "unpushed", "нет remote origin"
        return tree
    if fetch_failed:
        tree.cls, tree.detail = "unpushed", "git fetch origin не выполнен"
        return tree
    if not _git(path, "rev-parse", "--verify", "--quiet", "HEAD").stdout.strip():
        tree.cls, tree.detail = "unpushed", "HEAD без коммита"
        return tree
    refs = ["HEAD"] if tree.kind == "worktree" else ["--all"]
    tree.cls, tree.detail = _outside_origin(path, refs)
    return tree


def tree_common(path: Path) -> Path | None:
    """Общий каталог git дерева или голого репозитория; None — не git."""
    if is_bare(path):
        return path.resolve()
    out = _git(path, "rev-parse", "--git-common-dir").stdout.strip()
    if not out:
        return None
    common = Path(out)
    return (common if common.is_absolute() else path / common).resolve()


def scan(
    top: Path,
    fetch: bool = True,
    self_is_tree: bool = False,
    fetched: dict[Path, bool] | None = None,
) -> list[Tree]:
    """Внешние деревья под top с вложенными; класс внешнего учитывает вложенные.

    self_is_tree — top сам может быть деревом (worktree или клон задачи вне
    её каталога): тогда он классифицируется как обычное дерево, а не как
    «сам каталог — дерево git». fetched — уже выполненные fetch по общим
    каталогам git (общий проход до классификации)."""
    top = top.resolve()
    paths = find_trees(top)
    fetched_map: dict[Path, bool] = {} if fetched is None else dict(fetched)
    failed: set[Path] = set()
    for p in paths:
        common = tree_common(p)
        if not fetch or common is None:
            continue
        key = common
        if key not in fetched_map:
            has_origin = "origin" in _gd(key, "remote").stdout.split()
            fetched_map[key] = not has_origin or (
                _gd(
                    key, "fetch", "--quiet", "--prune", "--no-tags", "origin"
                ).returncode
                == 0
            )
        if not fetched_map[key]:
            failed.add(p)
    trees = [
        classify(p, None if self_is_tree and p == top else top, p in failed)
        for p in paths
    ]
    for t in trees:
        # origin — местный путь внутри убираемого каталога или пропавший:
        # копии на сервере нет, удаление дерева унесёт работу.
        origin = local_origin(t.path) if t.cls == "in-origin" else None
        if origin is not None and (origin.is_relative_to(top) or not origin.exists()):
            t.cls = "unpushed"
            t.detail = (
                f"origin — местный путь {origin} внутри убираемого каталога или его нет"
            )
    outer: list[Tree] = []
    for t in trees:
        parent = next(
            (o for o in reversed(outer) if t.path.is_relative_to(o.path)), None
        )
        if parent is None:
            outer.append(t)
        else:
            parent.nested.append(t)
    for o in outer:
        for n in o.nested:
            if n.cls in ("dirty", "unpushed") and CLASSES.index(n.cls) < CLASSES.index(
                o.cls
            ):
                o.cls = n.cls
                o.detail = f"внутри {n.path.relative_to(o.path)}: {n.cls}, {n.detail}"
    return outer


def keep_branches(root: str | None) -> tuple[set[str], tuple[str, ...]]:
    """Ветви, которые уборка не удаляет: git.protected, git.working, git.keep_prefixes."""
    try:
        cfg = _load("duty_config").load(root=root)
    except Exception:  # noqa: BLE001 — без конфигурации ветви не удаляются вовсе
        return set(), ("",)
    names = set(cfg.get("git.protected", [])) | set(cfg.get("git.working", []))
    return names, tuple(cfg.get("git.keep_prefixes", []))


def removal_cmd(
    tree: Tree, keep: tuple[set[str], tuple[str, ...]] = (set(), ())
) -> str:
    """Команда удаления дерева класса in-origin или snapshot; иначе пустая строка."""
    if tree.cls not in REMOVABLE:
        return ""
    path = shlex.quote(str(tree.path))
    if tree.kind != "worktree" or tree.common is None:
        return f"rm -rf -- {path}"
    git_dir = f"git --git-dir {shlex.quote(str(tree.common))}"
    force = " --force" if tree.nested else ""  # с подмодулями git требует --force
    cmd = f"{git_dir} worktree remove{force} {path}"
    names, prefixes = keep
    if (
        tree.branch
        and tree.branch not in names
        and not (prefixes and tree.branch.startswith(prefixes))
    ):
        cmd += f" && {git_dir} branch -D {shlex.quote(tree.branch)}"
    return cmd


def remove(top: Path, root: str | None) -> Iterator[str]:
    """Удаляет деревья in-origin и snapshot под top; строка вывода сразу после действия."""
    dutylib = _load("dutylib")
    cwds = dutylib.cwd_index()
    keep = keep_branches(root)
    for tree in scan(top):
        if tree.cls not in REMOVABLE:
            continue
        if dutylib.cwd_users(tree.path, cwds):
            yield f"tree_kept={tree.path}\tпроцесс в дереве"
            continue
        if tree.kind == "worktree" and tree.common is not None:
            head = _git(tree.path, "rev-parse", "HEAD").stdout.strip()
            args = ["--git-dir", str(tree.common), "worktree", "remove"]
            if tree.nested:
                args.append("--force")
            r = _git(top, *args, str(tree.path))
            if r.returncode != 0:
                yield f"tree_kept={tree.path}\tgit worktree remove: {r.stderr.strip()[:120]}"
                continue
            cmd = removal_cmd(tree, keep)
            if " branch -D " in cmd:
                b = _git(
                    top, "--git-dir", str(tree.common), "branch", "-D", tree.branch
                )
                if b.returncode == 0:
                    yield f"branch_removed={tree.branch}\t{head}"
                else:
                    yield f"branch_kept={tree.branch}\tgit branch -D: {b.stderr.strip()[:120]}"
        else:
            try:
                shutil.rmtree(tree.path)
            except OSError as error:
                yield f"tree_kept={tree.path}\tудаление прервано: {error}"
                continue
        yield f"tree_removed={tree.path}\t{tree.cls}"


def report_section(text: str) -> str:
    """Текст раздела «Деревья и ветви» отчёта (заголовок любого уровня); нет — пусто."""
    lines = text.splitlines()
    for i, line in enumerate(lines):
        m = re.match(r"^(#+)\s+(.*?)\s*$", line)
        if m and m.group(2) == SECTION:
            level = len(m.group(1))
            body = []
            for rest in lines[i + 1 :]:
                h = re.match(r"^(#+)\s", rest)
                if h and len(h.group(1)) <= level:
                    break
                body.append(rest)
            return "\n".join(body)
    return ""


def unaccounted(top: Path, report: str) -> list[Tree]:
    """Деревья unpushed и dirty, о которых нет строки в разделе «Деревья и ветви»."""
    top = top.resolve()
    named = set()
    for line in report_section(report).splitlines():
        if not line.lstrip().startswith("|"):
            continue
        cell = line.strip().strip("|").split("|")[0].strip().strip("`").strip()
        for prefix in ("$DUTY_TASK/", "${DUTY_TASK}/"):
            cell = cell.removeprefix(prefix)
        if cell and not set(cell) <= set("-: "):
            named.add((top / cell).resolve())  # абсолютный cell заменяет top
    return [t for t in scan(top) if t.cls not in REMOVABLE and t.path not in named]


# Учёт созданного, задержка, состояния задач и приёмка (README, «Приёмка»).

LEDGER = "created.jsonl"
HOLD = "hold.md"
# Вид записи учёта -> обязательные поля.
KINDS: dict[str, tuple[str, ...]] = {
    "worktree": ("path", "repo"),
    "clone": ("path",),
    "branch": ("repo", "branch"),
    "remote-branch": ("repo", "branch"),
    "container": ("name",),
    "image": ("ref",),
    "compose": ("project",),
    "dir": ("path",),
    "process": ("pid", "pgid", "start_time", "start_ticks", "run_id"),
    "pr": ("repo", "number"),
    "volume": ("name",),
    "network": ("name",),
    "database": ("server", "name", "proof"),
    "snapshot": ("server", "name", "proof"),
    "buildkit": ("name",),
    "builder": ("name",),
}
FIELD_ALIASES = {
    "start-time": "start_time",
    "start-ticks": "start_ticks",
    "run-id": "run_id",
    "start_time_ticks": "start_ticks",
}
PATH_FIELDS = ("path", "dir")
DOCKER_KINDS = (
    "container",
    "image",
    "compose",
    "volume",
    "network",
    "buildkit",
    "builder",
)
# Встроенные условия снятия задержки -> число аргументов.
HOLD_KINDS = {"pr": 1, "merged": 3, "branch-gone": 2, "signal": 1}
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
WAITING = "ждёт приёмки"
HELD = "задержана"
RUNNING = "идёт"
HANDED = "передана"
_HANDOFF_STEP = re.compile(
    r"^(?:\*\*)?Шаг(?:\*\*)?:(?:\*\*)?\s*(?:\d+\s*[—–-]\s*)?передача",
    re.MULTILINE | re.IGNORECASE,
)
_FETCHED: dict[Path, bool] = {}
_FETCH_ERROR: dict[Path, str] = {}
_PARENTS: dict[str | None, dict[Path, str]] = {}


def _gd(common: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """git с общим каталогом репозитория (ветви, ссылки origin)."""
    return _git(common, "--git-dir", str(common), *args)


def git_common(path: Path) -> Path | None:
    """Общий каталог git дерева или репозитория; None — не репозиторий."""
    if not path.is_dir():
        return None
    r = _git(path, "rev-parse", "--git-common-dir")
    if r.returncode != 0 or not r.stdout.strip():
        return None
    common = Path(r.stdout.strip())
    return (common if common.is_absolute() else path / common).resolve()


def fetch_once(common: Path) -> bool:
    """`git fetch --prune --no-tags origin` один раз на репозиторий за запуск."""
    if common not in _FETCHED:
        remote = _gd(common, "remote").stdout.split()
        if "origin" not in remote:
            _FETCHED[common] = True
        else:
            r = _gd(common, "fetch", "--quiet", "--prune", "--no-tags", "origin")
            _FETCHED[common] = r.returncode == 0
            if r.returncode != 0:
                _FETCH_ERROR[common] = (
                    (r.stderr or r.stdout).strip().splitlines()[0:1] or [""]
                )[0][:160]
    return _FETCHED[common]


def _has_ref(common: Path, ref: str) -> bool:
    return _gd(common, "rev-parse", "--verify", "--quiet", ref).returncode == 0


def project_parents(root: str | None) -> dict[Path, str]:
    """Общий каталог git репозитория проекта -> родитель по «Раскладке» README
    (`git.parent_key` в `.gitmodules`, иначе `branch`, иначе `git.default_parent`)."""
    if root not in _PARENTS:
        found: dict[Path, str] = {}
        if root:
            try:
                branches = _load("branches")
                cfg = branches.dutylib.config(root)
                for _name, path, parent in branches.repos(Path(root), cfg):
                    common = git_common(Path(path))
                    if common is not None and parent:
                        found.setdefault(common, parent)
            except Exception:  # noqa: BLE001 — без конфигурации остаётся origin/HEAD
                found = {}
        _PARENTS[root] = found
    return _PARENTS[root]


def target_of(common: Path, root: str | None) -> str | None:
    """Цель ветвей репозитория: родитель по «Раскладке», иначе origin/HEAD;
    ветви нет в origin — следующий кандидат; ни одного — None (отказ)."""
    candidates = []
    parent = project_parents(root).get(common)
    if parent:
        candidates.append(parent)
    head = _gd(
        common, "symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD"
    ).stdout.strip()
    if head.startswith("origin/"):
        candidates.append(head.removeprefix("origin/"))
    for name in candidates:
        if _has_ref(common, f"refs/remotes/origin/{name}"):
            return name
    return None


def unmatched_commits(
    common: Path, ref: str, target: str | None, cwd: Path | None = None
) -> str:
    """Пусто — коммиты ref в ветвях origin или совпадают с целью по патчам
    (`git cherry`); иначе причина отказа. cwd — дерево (для HEAD worktree)."""

    def run(*args: str) -> subprocess.CompletedProcess[str]:
        return _git(cwd, *args) if cwd is not None else _gd(common, *args)

    r = run("rev-list", ref, "--not", "--remotes=origin")
    if r.returncode != 0:
        return f"git rev-list {ref} не выполнен"
    commits = r.stdout.split()
    if not commits:
        return ""
    if target is None:
        return f"{len(commits)} коммитов вне origin, цель не определена (git.default_parent, origin/HEAD)"
    merges = run("rev-list", "--merges", ref, "--not", "--remotes=origin")
    if merges.returncode != 0 or merges.stdout.strip():
        return f"{len(commits)} коммитов вне origin, среди них слияние"
    cherry = run("cherry", f"refs/remotes/origin/{target}", ref)
    if cherry.returncode != 0:
        return "git cherry не выполнен"
    plus = {x[2:].strip() for x in cherry.stdout.splitlines() if x.startswith("+ ")}
    alone = [c for c in commits if c in plus]
    if alone:
        return f"{len(alone)} из {len(commits)} коммитов вне origin без эквивалента в origin/{target} (git cherry)"
    return ""


def merged_into(common: Path, tip: str, target_ref: str) -> bool:
    """Вершина — предок цели или все её коммиты совпадают с целью по патчам."""
    if _gd(common, "merge-base", "--is-ancestor", tip, target_ref).returncode == 0:
        return True
    commits = _gd(common, "rev-list", tip, "--not", target_ref)
    merges = _gd(common, "rev-list", "--merges", tip, "--not", target_ref)
    if commits.returncode != 0 or merges.returncode != 0 or merges.stdout.strip():
        return False
    cherry = _gd(common, "cherry", target_ref, tip)
    if cherry.returncode != 0:
        return False
    return not any(x.startswith("+ ") for x in cherry.stdout.splitlines())


# --- учёт ---


def normalize_entry(kind: str, fields: dict[str, str]) -> dict[str, str]:
    """Пути — абсолютные; repo — общий каталог git; remote по умолчанию origin;
    синонимы полей процесса и числовые идентификаторы — строками."""
    aliased = {FIELD_ALIASES.get(k, k): v for k, v in fields.items()}
    entry: dict[str, str] = {"kind": kind, **aliased}
    for key in PATH_FIELDS:
        if key in entry:
            entry[key] = str(Path(entry[key]).expanduser().resolve())
    if "repo" in entry:
        repo = Path(entry["repo"]).expanduser().resolve()
        entry["repo"] = str(git_common(repo) or repo)
    if kind == "remote-branch":
        entry.setdefault("remote", "origin")
    for key in ("pid", "pgid", "start_time", "start_ticks", "number"):
        if key in entry and not isinstance(entry[key], str):
            entry[key] = str(entry[key])
    return entry


def record(task: Path, kind: str, pairs: list[str]) -> int:
    """`record <каталог> <kind> key=value…`: запись через dutylib.record_created."""
    if kind not in KINDS:
        print(
            f"task_trees.py: вид {kind!r} неизвестен: {', '.join(KINDS)}",
            file=sys.stderr,
        )
        return 2
    fields: dict[str, str] = {}
    for pair in pairs:
        key, sep, value = pair.partition("=")
        if not sep or not key:
            print(f"task_trees.py: ожидается key=value: {pair!r}", file=sys.stderr)
            return 2
        fields[FIELD_ALIASES.get(key, key)] = value
    dutylib = _load("dutylib")
    if kind == "process":
        ident = (
            dutylib.proc_identity(fields.get("pid", "")) if fields.get("pid") else None
        )
        if ident is not None:
            for key, value in ident.items():
                fields.setdefault(key, value)
        fields.setdefault("pgid", "")
        fields.setdefault("start_time", "")
        fields.setdefault("start_ticks", "")
    if kind == "image" and not fields.get("id") and fields.get("ref"):
        # Immutable ID записывается при создании, пока тег указывает на образ.
        state_i, info_i = _inspect_image(fields["ref"])
        if state_i == "ok" and isinstance(info_i, dict):
            fields["id"] = info_i["id"]
    missing = [k for k in KINDS[kind] if not fields.get(k)]
    if missing:
        print(f"task_trees.py: {kind}: нет полей {', '.join(missing)}", file=sys.stderr)
        return 2
    if not (task / LEDGER).is_file():
        print(
            f"task_trees.py: учёт не ведётся (нет {task / LEDGER}): запись пропущена",
            file=sys.stderr,
        )
        return 0
    write = getattr(_load("dutylib"), "record_created", None)
    if write is None:
        print(
            "task_trees.py: в dutylib.py нет record_created: учёт этой версией плагина не пишется",
            file=sys.stderr,
        )
        return 2
    entry = normalize_entry(kind, fields)
    entry["by"] = "record"
    wrote = write(task, entry)
    print(
        ("recorded=" if wrote else "duplicate=") + json.dumps(entry, ensure_ascii=False)
    )
    return 0


def read_ledger(task: Path) -> tuple[list[dict] | None, list[str]]:
    """Записи учёта и ошибки разбора; None — учёта нет (задача прежней версии)."""
    path = task / LEDGER
    if not path.is_file():
        return None, []
    entries: list[dict] = []
    errors: list[str] = []
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        return [], [f"{LEDGER} не прочитан: {error}"]
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            errors.append(f"{LEDGER}: строка {n} не разобрана")
            continue
        if (
            not isinstance(entry, dict)
            or entry.get("kind") not in KINDS
            or any(
                not isinstance(entry.get(k), (str, int))
                or isinstance(entry.get(k), bool)
                or not str(entry.get(k))
                for k in KINDS[entry["kind"]]
            )
        ):
            errors.append(f"{LEDGER}: строка {n}: неизвестный вид или нет полей")
            continue
        entries.append(entry)
    return entries, errors


# --- задержка ---


@dataclass
class Hold:
    active: bool
    reason: str


def parse_hold(text: str) -> tuple[str, list[str], list[str]]:
    """Причина, условия и строки «снята:» файла hold.md."""
    reason, conditions, lifted = "", [], []
    for raw in text.splitlines():
        line = raw.strip().removeprefix("- ").strip()
        m = re.match(r"^(причина|условие|снята)\s*:\s*(.*?)\s*$", line)
        if not m:
            continue
        key, value = m.groups()
        if key == "причина":
            reason = reason or value
        elif key == "условие" and value:
            conditions.append(value)
        elif key == "снята" and value:
            lifted.append(value)
    return reason, conditions, lifted


def _hook(root: str | None, kind: str) -> Path | None:
    """Проектное условие `.duty/hold.d/<вид>` (исполняемый файл)."""
    if not root or not NAME_RE.match(kind):
        return None
    path = Path(root) / ".duty" / "hold.d" / kind
    return path if path.is_file() and os.access(path, os.X_OK) else None


def _repo_dir(name: str, root: str | None) -> Path | None:
    path = Path(name).expanduser()
    if not path.is_absolute():
        if not root:
            return None
        path = Path(root) / path
    return path if git_common(path) is not None else None


def _pr_state(spec: str, root: str | None) -> tuple[bool, str]:
    m = re.fullmatch(r"(.+)#(\d+)", spec)
    if not m:
        return False, "ожидается <репозиторий>#<номер>"
    repo, number = m.groups()
    branches = _load("branches")
    gates = branches.gates
    try:
        url = gates.config(root).get("bitbucket.url", "")
    except Exception as error:  # noqa: BLE001 — сбой конфигурации оставляет задержку
        return False, f"конфигурация не прочитана: {error}"
    if not isinstance(url, str) or not url.strip():
        return False, "не проверяется: нет раздела [bitbucket]"
    repo_dir = _repo_dir(repo, root)
    slug = branches.bb_slug(repo_dir) if repo_dir is not None else None
    if slug is None and re.fullmatch(r"[A-Za-z0-9_~-]+/[A-Za-z0-9._-]+", repo):
        key, _, name = repo.partition("/")
        slug = (key.upper(), name)
    if slug is None:
        return False, f"репозиторий {repo} не найден"
    try:
        data = gates.bb(
            f"/rest/api/1.0/projects/{slug[0]}/repos/{slug[1]}/pull-requests/{number}"
        )
    except gates.NotConfigured:
        return False, "не проверяется: нет раздела [bitbucket]"
    except Exception as error:  # noqa: BLE001 — сбой проверки оставляет задержку
        return False, f"Bitbucket: {error}"
    state = str(data.get("state", ""))
    return state in ("MERGED", "DECLINED"), f"pull request {state or '?'}"


def check_condition(condition: str, root: str | None) -> tuple[bool, str]:
    """Выполнено ли условие снятия; второе — пояснение для перечня."""
    try:
        parts = shlex.split(condition)
    except ValueError:
        return False, "не разобрано"
    kind, args = parts[0], parts[1:]
    if kind == "signal":
        if not NAME_RE.match(args[0]):
            return False, "недопустимое имя сигнала"
        try:
            sig_dir = _load("dutylib").config_path("paths.signals", root)
        except SystemExit as error:
            return False, str(error)
        return (sig_dir / f"{args[0]}.json").is_file(), "сигнала нет"
    if kind == "pr":
        return _pr_state(args[0], root)
    repo = _repo_dir(args[0], root) if kind in ("merged", "branch-gone") else None
    if kind in ("merged", "branch-gone"):
        common = git_common(repo) if repo is not None else None
        if common is None:
            return False, f"репозиторий {args[0]} не найден"
        if kind == "branch-gone":
            r = _gd(common, "ls-remote", "--heads", "origin", f"refs/heads/{args[1]}")
            if r.returncode != 0:
                return False, "git ls-remote не выполнен"
            return not r.stdout.strip(), "ветвь в origin есть"
        if not fetch_once(common):
            return False, "git fetch origin не выполнен"
        target_ref = f"refs/remotes/origin/{args[2]}"
        if not _has_ref(common, target_ref):
            return False, f"цели origin/{args[2]} нет"
        for ref in (f"refs/remotes/origin/{args[1]}", f"refs/heads/{args[1]}", args[1]):
            if _has_ref(common, ref + "^{commit}"):
                return merged_into(common, ref, target_ref), "не слита в цель"
        return False, f"{args[1]} не найдена"
    hook = _hook(root, kind)
    if hook is None:
        return False, "условие неизвестно"
    r = subprocess.run(
        [str(hook), *args],
        cwd=root,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )
    return r.returncode == 0, (
        r.stdout.strip() or r.stderr.strip() or f"код {r.returncode}"
    )[:120]


def recognized(condition: str, root: str | None) -> bool:
    try:
        parts = shlex.split(condition)
    except ValueError:
        return False
    if not parts:
        return False
    if parts[0] in HOLD_KINDS:
        return len(parts) - 1 == HOLD_KINDS[parts[0]]
    return _hook(root, parts[0]) is not None


def check_hold(task: Path, root: str | None) -> Hold | None:
    """Задержка задачи; None — файла нет. Выполненное условие дописывает
    «снята: <условие>», и задержка больше не действует."""
    path = task / HOLD
    if not path.is_file():
        return None
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        return Hold(False, f"{HOLD} недействителен: не прочитан ({error})")
    reason, conditions, lifted = parse_hold(text)
    if lifted:
        return Hold(False, f"задержка снята: {lifted[0]}")
    known = [c for c in conditions if recognized(c, root)]
    unknown = [c for c in conditions if c not in known]
    if not reason:
        return Hold(False, f"{HOLD} недействителен: нет строки «причина:»")
    if not known:
        return Hold(
            False,
            f"{HOLD} недействителен: нет распознанного условия"
            + (f" ({'; '.join(unknown)})" if unknown else ""),
        )
    notes = []
    for condition in known:
        met, note = check_condition(condition, root)
        if met:
            with path.open("a", encoding="utf-8") as f:
                f.write(
                    ("" if text.endswith("\n") or not text else "\n")
                    + f"снята: {condition}\n"
                )
            return Hold(False, f"задержка снята: {condition}")
        notes.append(f"{condition} — {note}")
    if unknown:
        notes.append("не распознано: " + "; ".join(unknown))
    return Hold(True, f"{reason}; ждёт: " + "; ".join(notes))


# --- состояния ---


def task_state(task: Path, root: str | None, opened=None) -> tuple[str, str]:
    """Состояние каталога задачи: идёт, передана, задержана, ждёт приёмки."""
    dutylib = _load("dutylib")
    try:
        brief = (task / "brief.md").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        brief = ""
    try:
        state = (task / "state.md").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        state = ""
    if re.search(r"^#+ +Передача", brief, re.MULTILINE) or _HANDOFF_STEP.search(state):
        return HANDED, "передача"
    live = dutylib.live_reason(task, dutylib.open_paths() if opened is None else opened)
    if live:
        return RUNNING, live
    report = task / "report.md"
    if not report.is_file() or report.stat().st_size == 0:
        return RUNNING, "нет report.md"
    hold = check_hold(task, root)
    if hold is not None and hold.active:
        return HELD, hold.reason
    return WAITING, hold.reason if hold is not None else ""


def pending(results: Path, root: str | None) -> list[dict[str, str]]:
    """Задачи «задержана» и «ждёт приёмки» в каталоге результатов."""
    opened = _load("dutylib").open_paths()
    rows = []
    for task in sorted(p for p in results.iterdir() if (p / "brief.md").is_file()):
        state, reason = task_state(task, root, opened)
        if state not in (HELD, WAITING):
            continue
        rows.append(
            {
                "task": task.name,
                "state": state,
                "ledger": LEDGER if (task / LEDGER).is_file() else "по содержимому",
                "reason": reason,
                "dir": str(task),
            }
        )
    return rows


def pending_table(rows: list[dict[str, str]]) -> str:
    out = ["| задача | состояние | учёт | причина |", "|---|---|---|---|"]
    for r in rows:
        reason = (r["reason"] or "—").replace("|", "/")
        out.append(f"| {r['task']} | {r['state']} | {r['ledger']} | {reason} |")
    return "\n".join(out)


# --- приёмка ---


@dataclass
class Plan:
    items: list[tuple[str, str, dict]] = field(default_factory=list)
    findings: list[tuple[str, str, str]] = field(default_factory=list)
    kept: list[tuple[str, str, str]] = field(default_factory=list)
    gone: list[tuple[str, str]] = field(default_factory=list)
    subuid: list[Path] = field(default_factory=list)
    repos: set[Path] = field(default_factory=set)
    classes: list[tuple[str, str, str]] = field(default_factory=list)

    def add_kept(self, kind: str, obj: str, why: str) -> None:
        row = (kind, obj, why)
        if row not in self.kept:
            self.kept.append(row)


DOCKER_TIMEOUT_S = 10
PSQL_TIMEOUT_S = 10
TERMINAL_RUN_STATES = {
    "finished",
    "done",
    "completed",
    "failed",
    "cancelled",
    "canceled",
    "aborted",
    "released",
    "closed",
    "declined",
}
TERMINAL_INVOCATION_STATES = TERMINAL_RUN_STATES
WAITING_RELEASE_STATES = {
    "waiting",
    "waiting-release",
    "waiting_release",
    "awaiting-release",
    "awaiting_release",
    "release",
    "pending",
    "pending-release",
    "pending_release",
}
NO_OWNER = {
    "",
    "unknown",
    "?",
    "неизвестно",
    "none",
    "null",
    "unconfirmed",
    "не подтверждён",
    "не подтверждено",
}
STAND_OWNERS = {"stand", "shared-stand", "shared-stand-owned", "stand-owned", "стенд"}
LINK_KEYS = (
    "link",
    "url",
    "uri",
    "ref",
    "release",
    "record",
    "published_ref",
    "source_ref",
)


def _docker(
    *args: str, cwd: Path | None = None
) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(
            ["docker", *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            check=False,
            stdin=subprocess.DEVNULL,
            timeout=DOCKER_TIMEOUT_S,
        )
    except (OSError, subprocess.SubprocessError):
        return None


def _no_such(r: subprocess.CompletedProcess[str]) -> bool:
    text = ((r.stderr or "") + "\n" + (r.stdout or "")).lower()
    return "no such" in text or "not found" in text or "does not exist" in text


def _yes_no(value: str) -> bool:
    return value.strip().lower() in ("true", "1", "yes", "running")


def _docker_err(r: subprocess.CompletedProcess[str] | None, what: str) -> str:
    if r is None:
        return f"{what}: docker не запустился"
    detail = (r.stderr or r.stdout or "").strip().splitlines()
    return f"{what}: {detail[0][:160] if detail else f'код {r.returncode}'}"


def _entry_obj(entry: dict) -> str:
    kind = entry.get("kind", "")
    if "path" in entry:
        return str(entry["path"])
    if "dir" in entry:
        return str(entry["dir"])
    if "repo" in entry and "branch" in entry:
        return f"{entry['repo']}:{entry['branch']}"
    if "repo" in entry and "number" in entry:
        return f"{entry['repo']}#{entry['number']}"
    if "name" in entry and kind in ("database", "snapshot"):
        return f"{entry.get('server', '')}/{entry['name']}"
    if kind == "process":
        return f"pid={entry.get('pid', '')} run_id={entry.get('run_id', '')}"
    for key in ("name", "ref", "project", "branch"):
        if entry.get(key):
            return str(entry[key])
    return "—"


def _entry_paths(entry: dict) -> list[Path]:
    paths: list[Path] = []
    for key in PATH_FIELDS:
        if isinstance(entry.get(key), str) and entry[key]:
            paths.append(Path(entry[key]).expanduser().resolve())
    return paths


def _labs_root(task: Path, results: Path) -> Path:
    """Корень `.labs` (в тестах — родитель results): от него stand и cache."""
    if results.name == "results":
        return results.parent
    if task.parent.parent.name == ".labs":
        return task.parent.parent
    return results.parent


def _stand_root(task: Path, results: Path) -> Path:
    return (_labs_root(task, results) / "stand").resolve()


def _nuitka_root(task: Path, results: Path) -> Path:
    return (_labs_root(task, results) / "cache" / "nuitka").resolve()


def _is_under(path: Path, root: Path) -> bool:
    return path == root or path.is_relative_to(root)


def _owner_class(entry: dict, task: Path) -> tuple[str | None, str]:
    """Класс владения записью: task-owned, published/release-owned,
    shared-stand-owned; None — передача не подтверждена."""
    raw = entry.get("owner")
    if raw is None:
        raw = entry.get("new_owner", entry.get("transferred_to"))
    marks = [
        k
        for k in ("published", "release", "transfer", "class")
        if entry.get(k) not in (None, "", False)
    ]
    if raw is None:
        if marks:
            return None, "передача без имени владельца"
        return "task-owned", ""
    owner = str(raw).strip()
    if owner.lower() in NO_OWNER:
        return None, "имя владельца не подтверждено"
    if owner == task.name or owner.lower() in ("task", "task-owned", "задача"):
        return "task-owned", ""
    digest = str(
        entry.get("digest") or entry.get("sha256") or entry.get("image_digest") or ""
    ).strip()
    link = ""
    for key in LINK_KEYS:
        value = entry.get(key)
        if isinstance(value, (str, int)) and str(value).strip():
            link = str(value).strip()
            break
    if not digest:
        return None, f"владелец {owner}: нет digest"
    if not link:
        return None, f"владелец {owner}: нет ссылки"
    if owner.lower() in STAND_OWNERS:
        return "shared-stand-owned", ""
    return "published/release-owned", ""


def _protected_path(
    path: Path,
    task: Path,
    results: Path,
    labs: Path,
    root: str | None,
) -> str:
    p = path.resolve()
    if p == Path(p.anchor) or p == Path.home().resolve():
        return "корень файловой системы или домашний каталог"
    if root:
        try:
            if p == Path(root).resolve():
                return "корень проекта"
        except OSError:
            pass
    if p == results or p == labs:
        return "корень результатов или .labs"
    if p.is_relative_to(results) and p != task and not p.is_relative_to(task):
        return "путь другой задачи или вне своего каталога результатов"
    return ""


# --- fetch до плана ---


def _repo_common(path: Path) -> Path | None:
    p = path.expanduser().resolve()
    if not p.exists():
        return None
    if (
        p.is_dir()
        and (p / "HEAD").is_file()
        and (p / "objects").is_dir()
        and not (p / ".git").exists()
    ):
        return p
    return tree_common(p)


def _prefetch_before_plan(task: Path, entries: list[dict]) -> dict[Path, bool]:
    """`git fetch --prune --no-tags origin` для всех репозиториев до классификации."""
    _FETCHED.clear()
    _FETCH_ERROR.clear()
    commons: set[Path] = set()
    for p in find_trees(task):
        common = tree_common(p)
        if common is not None:
            commons.add(common)
    for e in entries:
        if e.get("kind") in ("worktree", "clone", "dir"):
            for path in _entry_paths(e):
                if path.exists():
                    for p in find_trees(path):
                        common = tree_common(p)
                        if common is not None:
                            commons.add(common)
        repo = e.get("repo")
        if isinstance(repo, str) and repo:
            common = _repo_common(Path(repo))
            if common is not None:
                commons.add(common)
    fetched: dict[Path, bool] = {}
    for common in sorted(commons):
        remote = _gd(common, "remote").stdout.split()
        if "origin" not in remote:
            ok, msg = True, ""
        else:
            r = _gd(common, "fetch", "--quiet", "--prune", "--no-tags", "origin")
            ok = r.returncode == 0
            lines = (r.stderr or r.stdout).strip().splitlines()
            msg = lines[0][:160] if lines else f"код {r.returncode}"
        _FETCHED[common] = ok
        if not ok:
            _FETCH_ERROR[common] = msg
        fetched[common] = ok
    return fetched


# --- Docker ---


def _docker_label_scan(plan: Plan, task: Path, entries: list[dict]) -> None:
    """Сверяет фактические Docker-ресурсы с меткой задачи с учётом."""
    if shutil.which("docker") is None:
        return
    label = f"duty.task={task.name}"
    calls = [
        (
            "container",
            ["ps", "-a", "--filter", f"label={label}", "--format", "{{.Names}}"],
        ),
        (
            "image",
            [
                "image",
                "ls",
                "--no-trunc",
                "--filter",
                f"label={label}",
                "--format",
                "{{.ID}}|{{.Repository}}:{{.Tag}}",
            ],
        ),
        (
            "volume",
            ["volume", "ls", "--filter", f"label={label}", "--format", "{{.Name}}"],
        ),
        (
            "network",
            [
                "network",
                "ls",
                "--filter",
                f"label={label}",
                "--format",
                "{{.ID}}|{{.Name}}",
            ],
        ),
    ]
    recorded: dict[str, set[str]] = {
        k: set() for k in ("container", "image", "volume", "network")
    }
    compose_projects = set()
    for e in entries:
        kind = e.get("kind")
        if kind == "container":
            recorded["container"].add(str(e.get("name", "")))
        elif kind == "compose":
            compose_projects.add(str(e.get("project", "")))
        elif kind == "image":
            if e.get("id"):
                recorded["image"].add(str(e["id"]).lower())
            if e.get("ref"):
                recorded["image"].add(str(e["ref"]))
        elif kind == "volume":
            recorded["volume"].add(str(e.get("name", "")))
        elif kind == "network":
            recorded["network"].add(str(e.get("name", "")))
    for project in sorted(compose_projects):
        if not project:
            continue
        r = _docker(
            "ps",
            "-a",
            "--filter",
            f"label=com.docker.compose.project={project}",
            "--format",
            "{{.Names}}",
        )
        if r is not None and r.returncode == 0:
            recorded["container"].update(
                line.strip() for line in r.stdout.splitlines() if line.strip()
            )
    for kind, args in calls:
        r = _docker(*args)
        if r is None or r.returncode != 0:
            plan.findings.append(
                ("docker", kind, _docker_err(r, f"сверка метки {label} ({kind})"))
            )
            continue
        for line in r.stdout.splitlines():
            line = line.strip()
            if not line:
                continue
            if kind == "container":
                if line not in recorded["container"]:
                    plan.findings.append(
                        (
                            "ресурс",
                            f"container {line}",
                            "не учтён в created.jsonl (метка задачи)",
                        )
                    )
            elif kind == "image":
                image_id, _, ref = line.partition("|")
                image_id = image_id.strip().lower()
                ref = ref.strip()
                known_ids = recorded["image"]
                if not (
                    ref in known_ids
                    or any(
                        i.startswith("sha256:")
                        and (
                            image_id == i
                            or image_id.startswith(i.removeprefix("sha256:"))
                        )
                        for i in known_ids
                        if i.startswith("sha256:")
                    )
                    or any(
                        i.startswith(image_id) or image_id.startswith(i)
                        for i in known_ids
                        if i.startswith("sha256:")
                    )
                ):
                    plan.findings.append(
                        (
                            "ресурс",
                            f"image {ref or image_id}",
                            "не учтён в created.jsonl (метка задачи)",
                        )
                    )
            elif kind == "volume":
                if line not in recorded["volume"]:
                    plan.findings.append(
                        (
                            "ресурс",
                            f"volume {line}",
                            "не учтён в created.jsonl (метка задачи)",
                        )
                    )
            elif kind == "network":
                net_id, _, name = line.partition("|")
                if (
                    name not in recorded["network"]
                    and net_id not in recorded["network"]
                ):
                    plan.findings.append(
                        (
                            "ресурс",
                            f"network {name or net_id}",
                            "не учтён в created.jsonl (метка задачи)",
                        )
                    )


def _inspect_container(name: str) -> tuple[str, dict | str]:
    r = _docker(
        "inspect",
        "--format",
        '{{.Id}}|{{.State.Running}}|{{index .Config.Labels "duty.task"}}',
        name,
    )
    if r is None:
        return "error", "docker inspect не выполнен"
    if r.returncode != 0:
        return (
            ("gone", "") if _no_such(r) else ("error", _docker_err(r, "docker inspect"))
        )
    parts = r.stdout.strip().split("|", 2)
    if len(parts) < 3:
        return "error", "docker inspect вернул неразобранный ответ"
    return "ok", {
        "id": parts[0].strip(),
        "running": _yes_no(parts[1]),
        "label": parts[2].strip(),
    }


def _inspect_image(ref: str) -> tuple[str, dict | str]:
    r = _docker(
        "image",
        "inspect",
        "--format",
        '{{.Id}}|{{index .Config.Labels "duty.task"}}',
        ref,
    )
    if r is None:
        return "error", "docker image inspect не выполнен"
    if r.returncode != 0:
        return (
            ("gone", "")
            if _no_such(r)
            else ("error", _docker_err(r, "docker image inspect"))
        )
    parts = r.stdout.strip().split("|", 1)
    if not parts[0].strip():
        return "error", "docker image inspect вернул пустой ID"
    label = parts[1].strip() if len(parts) > 1 else ""
    return "ok", {"id": parts[0].strip(), "label": label}


def _inspect_volume(name: str) -> tuple[str, dict | str]:
    r = _docker(
        "volume", "inspect", "--format", '{{.Name}}|{{index .Labels "duty.task"}}', name
    )
    if r is None:
        return "error", "docker volume inspect не выполнен"
    if r.returncode != 0:
        return (
            ("gone", "")
            if _no_such(r)
            else ("error", _docker_err(r, "docker volume inspect"))
        )
    parts = r.stdout.strip().split("|", 1)
    label = parts[1].strip() if len(parts) > 1 else ""
    return "ok", {
        "id": parts[0].strip() or name,
        "name": parts[0].strip() or name,
        "label": label,
    }


def _inspect_network(name: str) -> tuple[str, dict | str]:
    r = _docker(
        "network",
        "inspect",
        "--format",
        '{{.Id}}|{{.Name}}|{{index .Labels "duty.task"}}',
        name,
    )
    if r is None:
        return "error", "docker network inspect не выполнен"
    if r.returncode != 0:
        return (
            ("gone", "")
            if _no_such(r)
            else ("error", _docker_err(r, "docker network inspect"))
        )
    parts = r.stdout.strip().split("|", 2)
    if len(parts) < 3:
        return "error", "docker network inspect вернул неразобранный ответ"
    return "ok", {
        "id": parts[0].strip() or name,
        "name": parts[1].strip() or name,
        "label": parts[2].strip(),
    }


def _inspect_buildkit(name: str) -> tuple[str, dict | str]:
    r = _docker("buildx", "inspect", name)
    if r is None:
        return "error", "docker buildx inspect не выполнен"
    if r.returncode != 0:
        return (
            ("gone", "")
            if _no_such(r)
            else ("error", _docker_err(r, "docker buildx inspect"))
        )
    return "ok", {"name": name}


def _compose_containers(project: str) -> tuple[str, list[str] | str]:
    r = _docker(
        "ps",
        "-a",
        "--filter",
        f"label=com.docker.compose.project={project}",
        "--format",
        "{{.Names}}",
    )
    if r is None:
        return "error", "docker ps для compose не выполнен"
    if r.returncode != 0:
        return "error", _docker_err(r, "docker ps для compose")
    return "ok", [x.strip() for x in r.stdout.splitlines() if x.strip()]


def _label_ok(plan: Plan, kind: str, obj: str, label: str, task: Path) -> bool:
    want = task.name
    got = (label or "").strip()
    if got in ("", "<no value>"):
        plan.findings.append(
            (
                "метка",
                f"{kind} {obj}",
                "нет метки задачи duty.task (Docker-ресурс не подтверждает владельца)",
            )
        )
        return False
    if got != want:
        plan.findings.append(
            ("метка", f"{kind} {obj}", f"метка задачи {got!r} не совпадает с {want!r}")
        )
        return False
    return True


# --- PostgreSQL: временные базы и снимки ---


def _psql(server: str, sql: str) -> tuple[bool, str]:
    if shutil.which("psql") is None:
        return False, "psql не найден"
    try:
        r = subprocess.run(
            [
                "psql",
                "-X",
                "-q",
                "-At",
                "-v",
                "ON_ERROR_STOP=1",
                "-d",
                server,
                "-c",
                sql,
            ],
            capture_output=True,
            text=True,
            check=False,
            stdin=subprocess.DEVNULL,
            timeout=PSQL_TIMEOUT_S,
        )
    except (OSError, subprocess.SubprocessError) as error:
        return False, str(error)
    if r.returncode != 0:
        detail = (r.stderr or r.stdout).strip().splitlines()
        return False, detail[0][:160] if detail else f"код {r.returncode}"
    return True, r.stdout.strip()


def _sql_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _sql_ident(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def _db_state(server: str, name: str) -> tuple[str, str]:
    """Состояние объекта базы/снимка на сервере: present/absent/error."""
    sql = (
        "SELECT 'present|' || coalesce(shobj_description(oid, 'pg_database'), '') "
        f"FROM pg_database WHERE datname = {_sql_literal(name)}"
    )
    ok, out = _psql(server, sql)
    if not ok:
        return "error", out
    line = out.splitlines()[0].strip() if out.splitlines() else ""
    if not line:
        return "absent", ""
    if line.startswith("present|"):
        return "present", line.removeprefix("present|")
    return "error", f"неожиданный ответ сервера: {line[:120]}"


def _db_drop(server: str, name: str) -> tuple[bool, str]:
    ok, out = _psql(server, f"DROP DATABASE IF EXISTS {_sql_ident(name)}")
    return ok, "" if ok else out


# --- Процессы ---


def _proc_entry_state(entry: dict) -> tuple[str, str]:
    """Сверка учтённого процесса: ok (жив и совпал), gone, mismatch."""
    dutylib = _load("dutylib")
    pid = str(entry.get("pid", ""))
    if not pid.isdigit():
        return "mismatch", "некорректный PID в учёте"
    current = dutylib.proc_identity(pid)
    if current is None:
        return "gone", ""
    for key in ("pid", "pgid", "start_time", "start_ticks"):
        if str(entry.get(key, "")) != current[key]:
            return "mismatch", f"идентичность не совпала ({key})"
    run_id = str(entry.get("run_id", ""))
    if not dutylib.proc_run_id_matches(pid, run_id):
        return "mismatch", "run_id процесса не совпал"
    return "ok", ""


def _run_finished(task: Path, run_id: str, stand_root: Path) -> tuple[bool, str]:
    runs = task / "runs"
    if runs.is_dir():
        for d in sorted(runs.iterdir()):
            if not d.is_dir():
                continue
            if not (d.name == run_id or run_id in d.name):
                continue
            if (d / "done").is_file():
                return True, ""
            return False, f"run {d.name} без done"
    stand_results = stand_root / "results"
    if stand_results.is_dir():
        for d in sorted(stand_results.iterdir()):
            if not d.is_dir():
                continue
            docs = _root_json_docs(d)
            if d.name != run_id and run_id not in json.dumps(docs, ensure_ascii=False):
                continue
            if _terminal_ready(d, docs):
                return True, ""
            return False, f"стендовый run {d.name} не завершён"
    return True, ""


def _stop_process(entry: dict) -> tuple[str, str]:
    """Останавливает проверенный процесс: повторная сверка идентичности до
    сигнала, ожидание события выхода, SIGKILL только после повторной сверки."""
    state, why = _proc_entry_state(entry)
    if state == "gone":
        return "gone", ""
    if state != "ok":
        return "mismatch", why
    pid = int(entry["pid"])
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return "gone", ""
    except OSError as error:
        return "error", str(error)
    pidfd = None
    try:
        if hasattr(os, "pidfd_open"):
            pidfd = os.pidfd_open(pid)
            ready, _, _ = select.select([pidfd], [], [], 5)
        else:  # pragma: no cover - Linux с Python 3.11+ имеет pidfd_open
            time.sleep(0.05)
            ready = [1] if not _load("dutylib").proc_alive(pid) else []
    except (OSError, ValueError):
        ready = []
    finally:
        if pidfd is not None:
            try:
                os.close(pidfd)
            except OSError:
                pass
    state, why = _proc_entry_state(entry)
    if state == "gone":
        return "ok", ""
    if state == "mismatch":
        return "mismatch", f"после SIGTERM: {why}"
    if not ready:
        # Процесс не завершился за сторож 5 с: повторная сверка и SIGKILL.
        state, why = _proc_entry_state(entry)
        if state == "gone":
            return "ok", ""
        if state != "ok":
            return "mismatch", f"перед SIGKILL: {why}"
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            return "ok", ""
        except OSError as error:
            return "error", str(error)
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            if not _load("dutylib").proc_alive(pid):
                return "ok", ""
            time.sleep(0.02)
        return "error", "процесс не завершился после SIGKILL"
    return "ok", ""


# --- Stand-owned ресурсы ---


def _json_load(path: Path) -> object | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None


def _root_json_docs(directory: Path) -> dict[str, object]:
    docs: dict[str, object] = {}
    if not directory.is_dir():
        return docs
    for p in sorted(directory.glob("*.json")):
        value = _json_load(p)
        if value is not None:
            docs[p.name] = value
    return docs


def _walk_json(value: object):
    if isinstance(value, dict):
        yield value
        for key, child in value.items():
            yield from _walk_json({key: child})
    elif isinstance(value, list):
        for child in value:
            yield from _walk_json(child)


def _meta_contains_task(docs: dict[str, object], task: Path, label: str = "") -> bool:
    if label and label == task.name:
        return True
    task_s = str(task.resolve())

    def scan(value: object, key: str = "") -> bool:
        if isinstance(value, dict):
            return any(scan(v, str(k)) for k, v in value.items())
        if isinstance(value, list):
            return any(scan(v, key) for v in value)
        if not isinstance(value, str):
            return False
        kl = key.lower()
        if kl in (
            "task",
            "task_name",
            "task_dir",
            "task_path",
            "owner_task",
            "holder",
        ) or kl.endswith("_task"):
            v = value.strip()
            if v == task.name or v == task_s:
                return True
            if v.startswith("/"):
                try:
                    if Path(v).resolve() == task.resolve():
                        return True
                except OSError:
                    pass
        return False

    return scan(docs, label)


def _terminal_ready(directory: Path, docs: dict[str, object]) -> bool:
    cur = docs.get("current.json")
    state = ""
    if isinstance(cur, dict):
        state = str(cur.get("state", "")).strip().lower()
    done = directory / "done"
    done_text = ""
    if done.is_file():
        try:
            done_text = done.read_text(encoding="utf-8").strip()
        except OSError:
            done_text = ""
    return state == "finished" and done_text == "0"


def _ready_waiting(ready: object) -> bool:
    if ready is None:
        return True
    if not isinstance(ready, dict):
        return True
    for key in ("state", "status", "phase"):
        value = str(ready.get(key, "")).strip().lower()
        if not value:
            continue
        if value in WAITING_RELEASE_STATES:
            return True
        if (
            (
                "release" in value
                and any(part in value for part in ("wait", "await", "pending"))
            )
            or value in ("waiting", "pending")
            or value.startswith("waiting")
        ):
            return True
    if ready.get("released") is False or ready.get("release_called") is False:
        return True
    return str(ready.get("waiting", "")).strip().lower() == "release"


def _attempts_active(
    directory: Path, docs: dict[str, object], terminal_ready: bool
) -> tuple[bool, str]:
    if terminal_ready:
        return False, ""
    attempts = directory / "attempts"
    if not attempts.is_dir():
        return False, ""
    for attempt in sorted(attempts.iterdir()):
        if not attempt.is_dir():
            continue
        if (attempt / "done").is_file():
            continue
        adocs = _root_json_docs(attempt)
        terminal = False
        for doc in adocs.values():
            if isinstance(doc, dict):
                state = str(doc.get("state", doc.get("status", ""))).strip().lower()
                if state in TERMINAL_RUN_STATES:
                    terminal = True
                    break
        if not terminal:
            return True, f"активный attempt {attempt.name}"
    return False, ""


def _invocation_active(
    directory: Path, docs: dict[str, object], terminal_ready: bool
) -> tuple[bool, str]:
    inv = docs.get("invocation.json")
    if inv is not None:
        state = ""
        if isinstance(inv, dict):
            for key in ("state", "status", "phase"):
                if inv.get(key) not in (None, ""):
                    state = str(inv[key]).strip().lower()
                    break
        if state:
            if state not in TERMINAL_INVOCATION_STATES:
                return True, f"invocation в состоянии {state}"
        elif not terminal_ready:
            return True, "invocation без терминального состояния"
    cur = docs.get("current.json")
    if isinstance(cur, dict):
        state = str(cur.get("state", "")).strip().lower()
        if state and state not in TERMINAL_RUN_STATES:
            return True, f"current.json.state={state}"
    active, why = _attempts_active(directory, docs, terminal_ready)
    if active:
        return True, why
    return False, ""


def _json_live_pids(directory: Path, docs: dict[str, object]) -> list[tuple[int, str]]:
    """PID надзирателей/подписок, записанных в метаданных stand-результата."""
    dutylib = _load("dutylib")
    found: list[tuple[int, str]] = []
    watcher_parts = (
        "supervisor",
        "watcher",
        "waiter",
        "subscription",
        "watch",
        "wait",
    )

    def visit(value: object, parent: str, file_name: str) -> None:
        if isinstance(value, dict):
            for key, child in value.items():
                kl = str(key).lower()
                ctx = (parent + " " + kl + " " + file_name).lower()
                is_pid = kl == "pid" or kl.endswith(("_pid", "-pid"))
                if is_pid and isinstance(child, (str, int)) and str(child).isdigit():
                    pid = int(child)
                    if any(
                        part in ctx for part in watcher_parts
                    ) or file_name.lower().startswith(
                        ("supervisor", "watcher", "waiter", "subscription")
                    ):
                        ticks = value.get("start_ticks")
                        if ticks is None:
                            ticks = value.get(f"{kl}_start_ticks")
                        start = value.get("start_time")
                        ident = dutylib.proc_identity(pid)
                        if ident is None:
                            continue
                        if ticks is not None and str(ticks) != ident["start_ticks"]:
                            continue
                        if start is not None and str(start) != ident["start_time"]:
                            continue
                        if pid != os.getpid():
                            found.append((pid, file_name))
                visit(child, str(key), file_name)
        elif isinstance(value, list):
            for item in value:
                visit(item, parent, file_name)

    for name, doc in docs.items():
        visit(doc, "", name)
    return found


def _ledger_stand_entries(
    plan: Plan,
    task: Path,
    entries: list[dict],
    classes: list[str | None],
    stand_root: Path,
) -> list[tuple[str, str, Path, dict[str, object]]]:
    """Записи учёта, ведущие в общий стенд: shared-stand-owned, не удаляются."""
    assets: list[tuple[str, str, Path, dict[str, object]]] = []
    for idx, e in enumerate(entries):
        if classes[idx] not in ("task-owned", None):
            continue
        for path in _entry_paths(e):
            if path == stand_root or path.is_relative_to(stand_root):
                classes[idx] = "shared-stand-owned"
                plan.classes.append(("shared-stand-owned", e["kind"], _entry_obj(e)))
                plan.add_kept(
                    "shared-stand-owned",
                    f"{e['kind']} {_entry_obj(e)}",
                    "общее состояние стенда: удаляет владелец стенда",
                )
                assets.append(("stand-entry", e["kind"], path, _root_json_docs(path)))
    return assets


def _stand_checks(
    plan: Plan,
    task: Path,
    results: Path,
    stand_root: Path,
    entries: list[dict],
    classes: list[str | None],
) -> list[tuple[str, str, Path, dict[str, object]]]:
    """Проверяет stand-owned результаты, каталоги экземпляров и homes задачи.

    Возвращает объекты стенда для проверки живых ссылок; не добавляет их в
    удаление. Терминальный ready не блокирует, ожидание release и живой
    invocation/надзиратель блокируют."""
    assets = _ledger_stand_entries(plan, task, entries, classes, stand_root)
    if not stand_root.is_dir():
        return assets
    ledger_paths: list[Path] = []
    for e in entries:
        ledger_paths.extend(_entry_paths(e))
    relevant_labels: set[str] = set()
    results_dir = stand_root / "results"
    if results_dir.is_dir():
        for d in sorted(results_dir.iterdir()):
            if not d.is_dir():
                continue
            docs = _root_json_docs(d)
            referenced = any(p == d or p.is_relative_to(d) for p in ledger_paths)
            if not (
                d.name == task.name
                or referenced
                or _meta_contains_task(docs, task, d.name)
            ):
                continue
            relevant_labels.add(d.name)
            plan.classes.append(("shared-stand-owned", "stand-result", str(d)))
            plan.add_kept(
                "stand-owned",
                str(d),
                "результат invocation/attempts стенда: владелец надзиратель/стенд",
            )
            ready_path = d / "ready.json"
            ready_exists = ready_path.is_file()
            terminal_ready = _terminal_ready(d, docs)
            if ready_exists and (
                _ready_waiting(docs.get("ready.json")) or not terminal_ready
            ):
                plan.findings.append(
                    (
                        "stand",
                        str(d),
                        "ready.json в ожидании release (нет терминальных current.json.state=finished и done=0)",
                    )
                )
            active, why = _invocation_active(d, docs, terminal_ready)
            if active:
                plan.findings.append(("stand", str(d), why))
            for pid, where in _json_live_pids(d, docs):
                plan.findings.append(
                    (
                        "stand",
                        str(d),
                        f"живой надзиратель/подписка pid {pid} ({where})",
                    )
                )
            assets.append(("stand-result", d.name, d, docs))
    homes = stand_root / "homes"
    if homes.is_dir():
        for d in sorted(homes.iterdir()):
            if not d.is_dir():
                continue
            referenced = any(p == d or p.is_relative_to(d) for p in ledger_paths)
            if not (referenced or d.name in relevant_labels or d.name == task.name):
                continue
            relevant_labels.add(d.name)
            plan.classes.append(("shared-stand-owned", "stand-home", str(d)))
            plan.add_kept(
                "stand-owned",
                str(d),
                "каталог экземпляра/метки стенда: удаляет владелец после остановки",
            )
            docs = _root_json_docs(d)
            assets.append(("stand-home", d.name, d, docs))
            for pid, where in _json_live_pids(d, docs):
                plan.findings.append(
                    ("stand", str(d), f"живой надзиратель/подписка pid {pid} ({where})")
                )
    registry = stand_root / "registry"
    if registry.is_dir():
        for f in sorted(registry.glob("*.json")):
            doc = _json_load(f)
            if not isinstance(doc, dict):
                continue
            relevant = (
                f.stem in relevant_labels
                or f.stem == task.name
                or _meta_contains_task({"registry": doc}, task)
                or any(
                    str(doc.get(k, "")) in relevant_labels
                    for k in ("label", "name", "holder")
                )
            )
            if not relevant:
                continue
            for pid, where in _json_live_pids(f.parent, {f.name: doc}):
                plan.findings.append(
                    ("stand", str(f), f"живой надзиратель/подписка pid {pid} ({where})")
                )
            for key in ("dir", "path", "home"):
                value = doc.get(key)
                if not isinstance(value, str) or not value.strip():
                    continue
                p = Path(value).expanduser().resolve()
                if not (p == stand_root or p.is_relative_to(stand_root)):
                    continue
                plan.classes.append(("shared-stand-owned", "stand-instance", str(p)))
                plan.add_kept(
                    "stand-owned",
                    str(p),
                    "каталог экземпляра стенда: удаляет владелец после остановки",
                )
                assets.append(("stand-instance", f.stem, p, {f.name: doc}))
    return assets


# --- Активные ссылки, cwd, fd, mounts ---


def _active_symlinks(targets: list[Path], roots: list[Path]) -> list[tuple[Path, Path]]:
    found: list[tuple[Path, Path]] = []
    skip = {
        ".git",
        "node_modules",
        "cache",
        "src",
        "pt",
        "pipeline",
        "studio",
        "db-snapshots",
        "public",
        "work",
    }
    seen: set[Path] = set()
    for target in targets:
        parent = target.parent
        if not parent.is_dir():
            continue
        try:
            entries = list(parent.iterdir())
        except OSError:
            continue
        for p in entries:
            if not p.is_symlink():
                continue
            try:
                resolved = p.resolve(strict=False)
            except OSError:
                continue
            if (
                (resolved == target or resolved.is_relative_to(target))
                and p != target
                and not p.is_relative_to(target)
            ):
                found.append((p, target))
    for root in roots:
        if not root.is_dir():
            continue
        root = root.resolve()
        if root in seen:
            continue
        seen.add(root)
        if any(root == t or root.is_relative_to(t) for t in targets):
            continue
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            d = Path(dirpath)
            if any(d == t or d.is_relative_to(t) for t in targets):
                dirnames[:] = []
                continue
            for name in [*dirnames, *filenames]:
                p = d / name
                if not p.is_symlink():
                    continue
                try:
                    resolved = p.resolve(strict=False)
                except OSError:
                    continue
                for target in targets:
                    if resolved == target or resolved.is_relative_to(target):
                        if not (p == target or p.is_relative_to(target)):
                            found.append((p, target))
                        break
            dirnames[:] = [
                x for x in dirnames if x not in skip and not (d / x).is_symlink()
            ]
    return found


def _ancestor_pids() -> set[int]:
    """PID сценария и его предков: их cmdline не считается чужим процессом."""
    found: set[int] = set()
    pid = os.getpid()
    while pid > 1 and pid not in found:
        found.add(pid)
        try:
            stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
            fields = stat[stat.rfind(")") + 2 :].split()
            pid = int(fields[1])
        except (OSError, ValueError, IndexError):
            break
    return found


def _cmdline_users(targets: list[Path]) -> list[tuple[int, Path]]:
    """Процессы, в аргументах которых встречается путь ресурса (надзиратель/ожидание)."""
    found: list[tuple[int, Path]] = []
    skip = _ancestor_pids()
    wanted = [(str(t), t) for t in targets]
    if not wanted:
        return found
    for p in Path("/proc").iterdir():
        if not p.name.isdigit():
            continue
        pid = int(p.name)
        if pid in skip:
            continue
        try:
            argv = p.joinpath("cmdline").read_bytes().split(b"\0")
        except OSError:
            continue
        args = [a.decode(errors="replace") for a in argv if a]
        for text, target in wanted:
            for arg in args:
                if arg == text or arg.startswith(text + "/"):
                    found.append((pid, target))
                    break
    return found


def _active_checks(
    plan: Plan,
    task: Path,
    results: Path,
    stand_root: Path,
    removable: list[Path],
    stand_assets: list[tuple[str, str, Path, dict[str, object]]],
    allowed_pids: set[int],
) -> None:
    dutylib = _load("dutylib")
    users = dutylib.proc_users()
    try:
        mounts = dutylib.container_mounts()
    except dutylib.DockerUnknown as error:
        mounts = []
        plan.findings.append(("docker", "mounts", str(error)))
    removable_resolved = [
        p.resolve() for p in removable if p.exists() or p.is_symlink()
    ]
    stand_paths = [p.resolve() for _, _, p, _ in stand_assets if p.exists()]
    for target in removable_resolved:
        for pid, path in users:
            if path == target or path.is_relative_to(target):
                if pid in allowed_pids:
                    continue
                plan.findings.append(
                    (
                        "процесс",
                        str(pid),
                        f"активный cwd/fd {path} (не учтён как остаток завершённого run)",
                    )
                )
        for mount in mounts:
            if mount == target or mount.is_relative_to(target):
                plan.findings.append(
                    (
                        "mount",
                        str(mount),
                        f"контейнер монтирует удаляемый путь {target}",
                    )
                )
    for target in stand_paths:
        for pid, path in users:
            if path == target or path.is_relative_to(target):
                plan.findings.append(
                    ("stand", str(target), f"живая ссылка/процесс pid {pid} ({path})")
                )
        for mount in mounts:
            if mount == target or mount.is_relative_to(target):
                plan.findings.append(
                    ("stand", str(target), f"контейнер монтирует {mount}")
                )
    for pid, target in _cmdline_users(removable_resolved + stand_paths):
        if pid in allowed_pids and target in removable_resolved:
            continue
        if target in stand_paths:
            plan.findings.append(
                ("stand", str(target), f"живой надзиратель/подписка/процесс pid {pid}")
            )
        else:
            plan.findings.append(
                (
                    "процесс",
                    str(pid),
                    f"процесс с аргументом {target} (не учтён как остаток завершённого run)",
                )
            )
    scan_roots = [results]
    for sub in ("results", "homes", "registry", "state", "signals"):
        p = stand_root / sub
        if p.is_dir():
            scan_roots.append(p)
    targets = removable_resolved + stand_paths
    if targets:
        for link, target in _active_symlinks(targets, scan_roots):
            if any(target == p for p in stand_paths) or target in removable_resolved:
                plan.findings.append(
                    ("ссылка", str(link), f"активная ссылка на {target}")
                )


def _foreign(plan: Plan, top: Path) -> None:
    """Файлы под чужим uid: uid из /etc/subuid — rootlesskit, иной — отказ."""
    dutylib = _load("dutylib")
    subuids = dutylib.subuid_range()
    me = os.getuid()

    def visit(path: Path) -> bool:
        """True — обходить глубже."""
        try:
            uid = path.lstat().st_uid
        except OSError:
            return False
        if uid == me:
            return True
        if uid in subuids:
            plan.subuid.append(path)
            return False
        plan.findings.append(
            (
                "файл",
                str(path),
                f"владелец uid {uid}: не убрать без sudo (не из /etc/subuid)",
            )
        )
        return False

    if not visit(top):
        return
    for dirpath, dirnames, filenames in os.walk(top):
        keep = []
        for d in dirnames:
            if visit(Path(dirpath) / d) and not (Path(dirpath) / d).is_symlink():
                keep.append(d)
        dirnames[:] = keep
        for f in filenames:
            visit(Path(dirpath) / f)


def build_plan(task: Path, root: str | None) -> Plan:
    """Перечень и проверки приёмки; ничего не меняет (кроме fetch и строки «снята:»)."""
    plan = Plan()
    dutylib = _load("dutylib")
    names, prefixes = keep_branches(root)
    results = task.resolve().parent
    labs = _labs_root(task.resolve(), results)
    stand_root = _stand_root(task.resolve(), results)
    nuitka_root = _nuitka_root(task.resolve(), results)
    state, reason = task_state(task, root)
    if state != WAITING:
        plan.findings.append(("задача", task.name, f"{state}: {reason}"))
    entries, errors = read_ledger(task)
    for error in errors:
        plan.findings.append(("учёт", str(task / LEDGER), error))
    entries = entries or []

    # 1. fetch всех репозиториев до классификации и плана.
    fetched = _prefetch_before_plan(task.resolve(), entries)
    for common, ok in sorted(fetched.items()):
        if not ok:
            plan.findings.append(
                (
                    "fetch",
                    str(common),
                    f"git fetch --prune --no-tags origin не выполнен: {_FETCH_ERROR.get(common, '')}".rstrip(
                        ": "
                    ),
                )
            )
            _FETCHED[common] = False

    # 2. Классификация записей учёта: владелец, передача, защищённые пути.
    classes: list[str | None] = [None] * len(entries)
    for idx, e in enumerate(entries):
        kind = e["kind"]
        obj = _entry_obj(e)
        cls, why = _owner_class(e, task)
        paths = _entry_paths(e)
        if cls is None:
            plan.findings.append(("владелец", f"{kind} {obj}", why))
            classes[idx] = "refused"
            continue
        if (
            paths
            and stand_root.is_dir()
            and any(p == stand_root or p.is_relative_to(stand_root) for p in paths)
            and cls in ("task-owned", "published/release-owned")
        ):
            cls = "shared-stand-owned"
        if (
            cls == "task-owned"
            and paths
            and any(_is_under(p, nuitka_root) for p in paths)
        ):
            cls = "nuitka-cache"
        if cls == "task-owned":
            for p in paths:
                bad = _protected_path(p, task.resolve(), results, labs, root)
                if bad:
                    plan.findings.append(("путь", f"{kind} {obj}", bad))
                    cls = "refused"
                    break
        classes[idx] = cls
        plan.classes.append((cls, kind, obj))
        if cls == "published/release-owned":
            owner = str(e.get("owner", ""))
            plan.add_kept(
                "published/release-owned",
                f"{kind} {obj}",
                f"владелец {owner}, digest {e.get('digest', '')}, ссылка {next((str(e[k]) for k in LINK_KEYS if e.get(k)), '')}",
            )
        elif cls == "shared-stand-owned":
            plan.add_kept(
                "shared-stand-owned",
                f"{kind} {obj}",
                "общее состояние стенда: удаляет владелец стенда",
            )
        elif cls == "nuitka-cache":
            plan.add_kept(
                "nuitka",
                obj,
                "кеш Nuitka сохраняется после приёмки",
            )

    # 3. Деревья под каталогом задачи и записанные вне его.
    trees: list[Tree] = list(scan(task, fetched=fetched))
    external: list[tuple[str, Path]] = []
    removable: list[Path] = [task.resolve()]
    for idx, e in enumerate(entries):
        if classes[idx] != "task-owned":
            continue
        if e["kind"] in ("worktree", "clone", "dir"):
            path = Path(e["path"]).resolve()
            if path == task.resolve() or path.is_relative_to(task.resolve()):
                continue
            if not path.exists():
                plan.gone.append((e["kind"], str(path)))
                continue
            external.append((e["kind"], path))
            removable.append(path)
            found = scan(path, self_is_tree=True, fetched=fetched)
            if (not found or found[0].path != path) and e["kind"] != "dir":
                plan.findings.append((e["kind"], str(path), "не дерево git"))
            trees += found
            as_clone = e["kind"] == "worktree" and found and found[0].kind == "клон"
            if e["kind"] in ("clone", "dir") or as_clone:
                kind = "dir" if e["kind"] == "dir" else "clone"
                plan.items.append((kind, str(path), {"path": path}))
    cwds = dutylib.cwd_index()
    worktree_paths: set[Path] = set()
    branch_set: dict[tuple[Path, str], None] = {}
    seen: set[Path] = set()
    for outer in trees:
        if outer.path in seen:
            continue
        seen.add(outer.path)
        if outer.cls not in REMOVABLE:
            plan.findings.append(
                (outer.kind, str(outer.path), f"{outer.cls}: {outer.detail}")
            )
            continue
        if not outer.path.is_relative_to(task) and dutylib.cwd_users(outer.path, cwds):
            plan.findings.append((outer.kind, str(outer.path), "процесс в дереве"))
        for t in [outer, *outer.nested]:
            if t.cls == "snapshot" or t.common is None:
                continue
            plan.repos.add(t.common)
            target = target_of(t.common, root)
            refs = ["HEAD"]
            if t.kind == "клон":
                heads = _git(
                    t.path, "for-each-ref", "--format=%(refname)", "refs/heads"
                )
                refs += heads.stdout.split()
            for ref in refs:
                why = unmatched_commits(t.common, ref, target, cwd=t.path)
                if why:
                    plan.findings.append((t.kind, f"{t.path} {ref}", why))
        if outer.kind == "worktree" and outer.common is not None:
            worktree_paths.add(outer.path)
            head = _git(outer.path, "rev-parse", "HEAD").stdout.strip()
            plan.items.append(
                (
                    "worktree",
                    str(outer.path),
                    {
                        "common": outer.common,
                        "nested": bool(outer.nested),
                        "head": head,
                    },
                )
            )
            removable.append(outer.path)
            if outer.branch:
                branch_set[(outer.common, outer.branch)] = None

    for idx, e in enumerate(entries):
        if classes[idx] != "task-owned":
            continue
        if e["kind"] == "branch":
            branch_set[(Path(e["repo"]), e["branch"])] = None
    for common, branch in branch_set:
        obj = f"{common}:{branch}"
        plan.repos.add(common)
        if branch in names or (prefixes and branch.startswith(prefixes)):
            plan.kept.append(
                (
                    "branch",
                    obj,
                    "защищённая или сохраняемая ветвь (git.protected, git.working, git.keep_prefixes)",
                )
            )
            continue
        sha = _gd(
            common, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"
        ).stdout.strip()
        if not sha:
            plan.gone.append(("branch", obj))
            continue
        if not fetch_once(common):
            plan.findings.append(("branch", obj, "git fetch origin не выполнен"))
        why = unmatched_commits(common, f"refs/heads/{branch}", target_of(common, root))
        if why:
            plan.findings.append(("branch", obj, why))
        listed = _gd(common, "worktree", "list", "--porcelain").stdout
        where: Path | None = None
        for line in listed.splitlines():
            if line.startswith("worktree "):
                where = Path(line[9:])
            elif line == f"branch refs/heads/{branch}" and where is not None:
                rp = where.resolve()
                if rp not in worktree_paths and not rp.is_relative_to(task):
                    plan.findings.append(
                        (
                            "branch",
                            obj,
                            f"выписана в worktree {where} вне перечня задачи",
                        )
                    )
        plan.items.append(
            ("branch", obj, {"common": common, "branch": branch, "sha": sha})
        )

    # 4. Удалённые ветви-копии и PR.
    for idx, e in enumerate(entries):
        if classes[idx] in ("refused", "published/release-owned", "nuitka-cache"):
            continue
        if e["kind"] == "pr":
            spec = f"{e['repo']}#{e['number']}"
            merged, note = _pr_state(spec, root)
            if not merged:
                plan.findings.append(
                    (
                        "pr",
                        spec,
                        f"pull request не подтверждён как закрытый/слитый: {note}",
                    )
                )
            else:
                plan.add_kept("pr", spec, f"закрыт/слит: {note}")
            continue
        if e["kind"] != "remote-branch":
            continue
        if classes[idx] != "task-owned":
            continue
        common, branch = Path(e["repo"]), e["branch"]
        obj = f"{common}:{branch}"
        if e.get("remote", "origin") != "origin":
            plan.kept.append(("remote-branch", obj, f"remote {e['remote']}: не origin"))
            continue
        if branch in names or (prefixes and branch.startswith(prefixes)):
            plan.kept.append(("remote-branch", obj, "защищённая или сохраняемая ветвь"))
            continue
        if git_common(common) is None:
            plan.findings.append(("remote-branch", obj, "репозиторий не найден"))
            continue
        if not fetch_once(common):
            plan.findings.append(("remote-branch", obj, "git fetch origin не выполнен"))
            continue
        sha = _gd(
            common, "rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{branch}"
        ).stdout.strip()
        if not sha:
            plan.gone.append(("remote-branch", obj))
            continue
        target = target_of(common, root)
        if target is None:
            plan.findings.append(
                ("remote-branch", obj, "цель не определена: слияние не проверено")
            )
        elif branch == target or branch in project_parents(root).values():
            plan.kept.append(("remote-branch", obj, "цель слияния: не удаляется"))
        elif merged_into(common, sha, f"refs/remotes/origin/{target}"):
            plan.items.append(
                ("remote-branch", obj, {"common": common, "branch": branch, "sha": sha})
            )
        else:
            plan.findings.append(
                (
                    "remote-branch",
                    obj,
                    (
                        f"не слита в origin/{target}: слить или задержать "
                        f"(hold.md: «условие: merged {common} {branch} {target}»)"
                    ),
                )
            )

    # 5. Процессы: только учтённый остаток завершённого run.
    allowed_pids: set[int] = set()
    for idx, e in enumerate(entries):
        if e["kind"] != "process" or classes[idx] == "refused":
            continue
        if classes[idx] != "task-owned":
            continue
        pid = str(e.get("pid", ""))
        state_p, why_p = _proc_entry_state(e)
        if state_p == "gone":
            plan.gone.append(("process", f"pid={pid}"))
            continue
        if state_p != "ok":
            plan.findings.append(
                (
                    "процесс",
                    f"pid={pid}",
                    f"{why_p}: PID переиспользован или процесс чужой/неучтённый",
                )
            )
            continue
        finished, why_run = _run_finished(
            task.resolve(), str(e.get("run_id", "")), stand_root
        )
        if not finished:
            plan.findings.append(
                (
                    "процесс",
                    f"pid={pid}",
                    f"процесс ещё работает над незавершённым run: {why_run}",
                )
            )
            continue
        allowed_pids.add(int(pid))
        plan.items.append(("process", str(pid), {"entry": e}))

    # 6. Docker: фактические метки, записи и снятие по точным ID.
    _docker_label_scan(plan, task, entries)
    docker_entries = [
        e
        for idx, e in enumerate(entries)
        if e["kind"] in DOCKER_KINDS and classes[idx] != "refused"
    ]
    if docker_entries and shutil.which("docker") is None:
        plan.findings.append(
            (
                "docker",
                "—",
                "docker не найден: записанные контейнеры и образы не проверены",
            )
        )
        docker_entries = []
    for idx, e in enumerate(entries):
        if e not in docker_entries:
            continue
        cls = classes[idx]
        kind = e["kind"]
        obj = _entry_obj(e)
        if kind == "container":
            state_d, info = _inspect_container(e["name"])
            if state_d == "gone":
                if cls == "task-owned":
                    plan.gone.append(("container", e["name"]))
                continue
            if state_d == "error":
                if cls == "task-owned":
                    plan.findings.append(("container", e["name"], str(info)))
                continue
            assert isinstance(info, dict)
            if cls != "task-owned":
                continue
            if not _label_ok(plan, "container", e["name"], info["label"], task):
                continue
            if info["running"]:
                plan.findings.append(("container", e["name"], "контейнер работает"))
                continue
            plan.items.append(("container", e["name"], {"id": info["id"]}))
        elif kind == "image":
            state_d, info = _inspect_image(e["ref"])
            if state_d == "error":
                if cls == "task-owned":
                    plan.findings.append(("image", e["ref"], str(info)))
                continue
            if state_d == "gone":
                recorded_id = str(e.get("id", "")).strip()
                if recorded_id:
                    st2, info2 = _inspect_image(recorded_id)
                    if st2 == "ok" and cls == "task-owned":
                        assert isinstance(info2, dict)
                        if not _label_ok(plan, "image", e["ref"], info2["label"], task):
                            continue
                        plan.items.append(
                            ("image", e["ref"], {"id": info2["id"], "ref": e["ref"]})
                        )
                    elif st2 == "error" and cls == "task-owned":
                        plan.findings.append(("image", e["ref"], str(info2)))
                    elif st2 == "gone" and cls == "task-owned":
                        plan.gone.append(("image", e["ref"]))
                elif cls == "task-owned":
                    plan.gone.append(("image", e["ref"]))
                continue
            assert isinstance(info, dict)
            recorded_id = str(e.get("id", "")).strip()
            if cls != "task-owned":
                # Переставленный тег опубликованного/переданного объекта — отказ.
                if recorded_id and info["id"] != recorded_id:
                    plan.findings.append(
                        (
                            "image",
                            e["ref"],
                            f"тег указывает на {info['id']}, а в учёте {recorded_id}",
                        )
                    )
                continue
            if not _label_ok(plan, "image", e["ref"], info["label"], task):
                continue
            if recorded_id and info["id"] != recorded_id:
                plan.findings.append(
                    (
                        "image",
                        e["ref"],
                        f"тег переставлен на другой образ: {info['id']} вместо {recorded_id}",
                    )
                )
                continue
            if not recorded_id:
                plan.findings.append(
                    (
                        "image",
                        e["ref"],
                        "нет immutable ID образа в учёте: удаление по тегу запрещено",
                    )
                )
                continue
            plan.items.append(("image", e["ref"], {"id": recorded_id, "ref": e["ref"]}))
        elif kind == "compose":
            if cls != "task-owned":
                continue
            st, names = _compose_containers(e["project"])
            if st == "error":
                plan.findings.append(("compose", e["project"], str(names)))
                continue
            assert isinstance(names, list)
            for name in names:
                state_c, info = _inspect_container(name)
                if state_c == "error":
                    plan.findings.append(("compose", e["project"], str(info)))
                    break
                if state_c == "ok":
                    assert isinstance(info, dict)
                    if not _label_ok(plan, "container", name, info["label"], task):
                        break
                    if info["running"]:
                        plan.findings.append(
                            ("compose", e["project"], f"контейнер {name} работает")
                        )
                        break
            else:
                r = _docker("compose", "-p", e["project"], "ps", "-q")
                if r is None or r.returncode != 0:
                    plan.findings.append(
                        ("compose", e["project"], _docker_err(r, "docker compose ps"))
                    )
                elif r.stdout.strip():
                    plan.findings.append(
                        ("compose", e["project"], "контейнеры проекта работают")
                    )
                else:
                    plan.items.append(
                        (
                            "compose",
                            e["project"],
                            {"project": e["project"], "dir": e.get("dir", "")},
                        )
                    )
        elif kind == "volume":
            state_v, info = _inspect_volume(e["name"])
            if state_v == "gone":
                if cls == "task-owned":
                    plan.gone.append(("volume", e["name"]))
                continue
            if state_v == "error":
                if cls == "task-owned":
                    plan.findings.append(("volume", e["name"], str(info)))
                continue
            assert isinstance(info, dict)
            if cls != "task-owned":
                continue
            if not _label_ok(plan, "volume", e["name"], info["label"], task):
                continue
            plan.items.append(("volume", e["name"], {"name": info["name"]}))
        elif kind == "network":
            state_n, info = _inspect_network(e["name"])
            if state_n == "gone":
                if cls == "task-owned":
                    plan.gone.append(("network", e["name"]))
                continue
            if state_n == "error":
                if cls == "task-owned":
                    plan.findings.append(("network", e["name"], str(info)))
                continue
            assert isinstance(info, dict)
            if cls != "task-owned":
                continue
            if not _label_ok(plan, "network", e["name"], info["label"], task):
                continue
            plan.items.append(
                ("network", e["name"], {"id": info["id"], "name": info["name"]})
            )
        elif kind in ("buildkit", "builder"):
            if cls != "task-owned":
                continue
            state_b, info = _inspect_buildkit(e["name"])
            if state_b == "gone":
                plan.gone.append((kind, e["name"]))
                continue
            if state_b == "error":
                plan.findings.append((kind, e["name"], str(info)))
                continue
            plan.items.append((kind, e["name"], {"name": e["name"]}))

    # 7. Временные базы и снимки: сервер, имя, доказательство владения.
    for idx, e in enumerate(entries):
        if e["kind"] not in ("database", "snapshot") or classes[idx] == "refused":
            continue
        if classes[idx] != "task-owned":
            continue
        kind, server, name, proof = (
            e["kind"],
            str(e["server"]),
            str(e["name"]),
            str(e["proof"]),
        )
        obj = f"{server}/{name}"
        st, detail = _db_state(server, name)
        if st == "error":
            plan.findings.append((kind, obj, f"сервер не проверен: {detail}"))
            continue
        if st == "absent":
            plan.gone.append((kind, obj))
            continue
        if detail != proof:
            plan.findings.append(
                (
                    kind,
                    obj,
                    f"доказательство владения не совпало: {detail!r} != {proof!r}",
                )
            )
            continue
        plan.items.append((kind, obj, {"server": server, "name": name, "proof": proof}))

    # 8. Stand-owned результаты, homes, экземпляры; активные ссылки.
    stand_assets = _stand_checks(
        plan, task.resolve(), results, stand_root, entries, classes
    )
    for kind, label_name, path, docs in stand_assets:
        for pid, where in _json_live_pids(path, docs):
            plan.findings.append(
                ("stand", str(path), f"живой надзиратель/подписка pid {pid} ({where})")
            )
    _active_checks(
        plan, task.resolve(), results, stand_root, removable, stand_assets, allowed_pids
    )

    for kind, path in [("dir", task), *external]:
        if kind != "worktree":
            _foreign(plan, path)
    if plan.subuid and shutil.which("rootlesskit") is None:
        plan.findings.append(
            (
                "файл",
                str(plan.subuid[0]),
                "файлы под uid из /etc/subuid, rootlesskit не найден",
            )
        )
    return plan


def _rm_tree(path: Path, subuid: list[Path]) -> str:
    """Удаляет каталог: файлы под uid из /etc/subuid — `rootlesskit rm -rf`; пусто — успех."""
    for p in subuid:
        if p == path or p.is_relative_to(path):
            r = subprocess.run(
                ["rootlesskit", "rm", "-rf", "--", str(p)],
                capture_output=True,
                text=True,
                check=False,
                stdin=subprocess.DEVNULL,
            )
            if r.returncode != 0 or os.path.lexists(p):
                return f"rootlesskit rm -rf {p}: {r.stderr.strip()[:120]}"
    try:
        if os.path.lexists(path):
            shutil.rmtree(path)
    except OSError as error:
        return f"удаление прервано: {error}"
    return ""


def _apply_item(
    kind: str, obj: str, data: dict, plan: Plan, task: Path
) -> tuple[bool, str, str]:
    """Удаляет один проверенный ресурс по точному ID; (успех, метка, причина)."""
    if kind == "process":
        state_p, why = _stop_process(data["entry"])
        mark = str(data["entry"].get("run_id", ""))
        if state_p in ("ok", "gone"):
            return True, mark, ""
        return False, mark, why
    if kind == "worktree":
        path = Path(obj)
        if path.exists():
            status = _git(path, "status", "--porcelain")
            if status.returncode != 0 or any(
                line and not line.startswith("!! ")
                for line in status.stdout.splitlines()
            ):
                return False, data["head"], "дерево изменилось после проверки (dirty)"
        args = ["worktree", "remove"] + (["--force"] if data["nested"] else []) + [obj]
        r = _gd(data["common"], *args)
        if r.returncode != 0:
            return False, data["head"], r.stderr.strip()[:120]
        return True, data["head"], ""
    if kind == "branch":
        current = _gd(
            data["common"],
            "rev-parse",
            "--verify",
            "--quiet",
            f"refs/heads/{data['branch']}",
        ).stdout.strip()
        if current and current != data["sha"]:
            return False, data["sha"], "ветвь ушла вперёд после проверки"
        r = _gd(data["common"], "branch", "-D", data["branch"])
        if r.returncode != 0:
            return False, data["sha"], r.stderr.strip()[:120]
        return True, data["sha"], ""
    if kind == "remote-branch":
        r = _gd(
            data["common"],
            "push",
            "--quiet",
            f"--force-with-lease=refs/heads/{data['branch']}:{data['sha']}",
            "origin",
            "--delete",
            data["branch"],
        )
        if r.returncode != 0:
            return False, data["sha"], r.stderr.strip()[:120]
        return True, data["sha"], ""
    if kind == "container":
        state_d, info = _inspect_container(obj)
        if state_d == "gone":
            return True, data.get("id", ""), ""
        if state_d == "error":
            return False, data.get("id", ""), str(info)
        assert isinstance(info, dict)
        if info["running"]:
            return False, info["id"], "контейнер работает"
        if data.get("id") and info["id"] != data["id"]:
            return False, info["id"], "контейнер заменён после проверки"
        r = _docker("rm", info["id"])
        if r is None or r.returncode != 0:
            return False, info["id"], _docker_err(r, "docker rm")
        return True, info["id"], ""
    if kind == "compose":
        r = _docker("compose", "-p", data["project"], "down")
        if r is None or r.returncode != 0:
            return False, "", _docker_err(r, "docker compose down")
        return True, "", ""
    if kind == "volume":
        state_v, info = _inspect_volume(obj)
        if state_v == "gone":
            return True, obj, ""
        if state_v == "error":
            return False, obj, str(info)
        assert isinstance(info, dict)
        r = _docker("volume", "rm", info["name"])
        if r is None or r.returncode != 0:
            return False, info["name"], _docker_err(r, "docker volume rm")
        return True, info["name"], ""
    if kind == "network":
        state_n, info = _inspect_network(obj)
        if state_n == "gone":
            return True, data.get("id", obj), ""
        if state_n == "error":
            return False, data.get("id", obj), str(info)
        assert isinstance(info, dict)
        r = _docker("network", "rm", info["id"])
        if r is None or r.returncode != 0:
            return False, info["id"], _docker_err(r, "docker network rm")
        return True, info["id"], ""
    if kind in ("buildkit", "builder"):
        r = _docker("buildx", "rm", obj)
        if r is not None and _no_such(r):
            return True, obj, ""
        if r is None or r.returncode != 0:
            return False, obj, _docker_err(r, "docker buildx rm")
        return True, obj, ""
    if kind in ("database", "snapshot"):
        st, detail = _db_state(data["server"], data["name"])
        if st == "absent":
            return True, data["name"], ""
        if st == "error":
            return False, data["name"], f"сервер не проверен: {detail}"
        if detail != data["proof"]:
            return False, data["name"], "доказательство владения изменилось"
        ok, why = _db_drop(data["server"], data["name"])
        if not ok:
            return False, data["name"], why
        return True, data["name"], ""
    if kind == "image":
        ref = data["ref"]
        recorded_id = data["id"]
        state_i, info = _inspect_image(ref)
        if state_i == "ok":
            assert isinstance(info, dict)
            if info["id"] != recorded_id:
                return False, recorded_id, f"тег переставлен на {info['id']}"
        elif state_i == "error":
            return False, recorded_id, str(info)
        # Удаляется записанный immutable ID, а не тег.
        state_by_id, info_by_id = _inspect_image(recorded_id)
        if state_by_id == "gone":
            return True, recorded_id, ""
        if state_by_id == "error":
            return False, recorded_id, str(info_by_id)
        r = _docker("image", "rm", recorded_id)
        if r is None or r.returncode != 0:
            return False, recorded_id, _docker_err(r, "docker image rm")
        return True, recorded_id, ""
    why = _rm_tree(data["path"], plan.subuid)
    if why:
        return False, "", why
    return True, "", ""


def accept(task: Path, root: str | None, apply: bool) -> Iterator[str]:
    """Приёмка: строки вывода; последняя — accepted=, refused= или dry_run=."""
    plan = build_plan(task, root)
    for cls, kind, obj in plan.classes:
        yield f"class={cls}\t{kind}\t{obj}"
    for kind, obj in plan.gone:
        yield f"gone={kind}\t{obj}"
    for kind, obj, why in plan.kept:
        yield f"kept={kind}\t{obj}\t{why}"
    if plan.findings:
        for kind, obj, why in plan.findings:
            yield f"finding={kind}\t{obj}\t{why}"
        yield f"refused={task.name}"
        return
    if not apply:
        for kind, obj, data in plan.items:
            yield f"plan={kind}\t{obj}"
        yield f"plan=dir\t{task}"
        yield f"dry_run={task.name}\tудаление — с apply"
        return

    failed = False
    order = (
        "process",
        "container",
        "compose",
        "volume",
        "network",
        "buildkit",
        "builder",
        "database",
        "snapshot",
        "image",
        "remote-branch",
        "worktree",
        "branch",
        "clone",
        "dir",
    )
    stop = False
    for wanted in order:
        if stop:
            break
        for kind, obj, data in plan.items:
            if kind != wanted:
                continue
            ok, mark, why = _apply_item(kind, obj, data, plan, task)
            if ok:
                yield f"removed={kind}\t{obj}\t{mark}"
            else:
                failed = True
                yield f"kept={kind}\t{obj}\t{why}"
                stop = True
                break
    if failed:
        yield f"kept=dir\t{task}\tуборка не завершена: каталог задачи с учётом оставлен"
        yield f"refused={task.name}"
        return
    report = task / "report.md"
    yield f"report={report}"
    why = _rm_tree(task, plan.subuid)
    if why:
        yield f"kept=dir\t{task}\t{why}"
        yield f"refused={task.name}"
        return
    yield f"removed=dir\t{task}\t"
    # Контрольный перечень: из task-owned остался только кеш Nuitka,
    # переданные и стендовые объекты имеют владельца и не удалены.
    allowed_kept = {
        "nuitka",
        "published/release-owned",
        "shared-stand-owned",
        "stand-owned",
        "branch",
        "remote-branch",
        "pr",
    }
    leftover = [
        f"{kind} {obj}" for kind, obj, _why in plan.kept if kind not in allowed_kept
    ]
    if leftover or task.exists():
        for item in leftover:
            yield f"kept=task-owned\t{item}\tостаток после уборки"
        yield f"refused={task.name}"
        return
    has_nuitka = any(kind == "nuitka" for kind, _o, _w in plan.kept)
    if not has_nuitka:
        nuitka = _nuitka_root(task, task.parent)
        if nuitka.is_dir():
            yield f"kept=nuitka\t{nuitka}\tкеш Nuitka сохраняется после приёмки"
    yield "control=task-owned-remainder\tnone"
    yield f"accepted={task.name}"


def table(trees: list[Tree], keep: tuple[set[str], tuple[str, ...]]) -> str:
    out = [
        "| Класс | Дерево | Вид | Ветвь | Подробности | Команда |",
        "|---|---|---|---|---|---|",
    ]
    for t in trees:
        cmd = removal_cmd(t, keep)
        out.append(
            f"| {t.cls} | {t.path} | {t.kind} | {t.branch or '—'} | {t.detail} | {('`' + cmd + '`') if cmd else ''} |"
        )
    return "\n".join(out)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="task_trees.py", description=__doc__.partition("\n")[0]
    )
    sub = parser.add_subparsers(dest="command", required=True)
    p_list = sub.add_parser("list")
    p_list.add_argument("top")
    p_list.add_argument("--json", action="store_true")
    p_list.add_argument("--root")
    p_remove = sub.add_parser("remove")
    p_remove.add_argument("top")
    p_remove.add_argument("--root")
    p_check = sub.add_parser("check")
    p_check.add_argument("top")
    p_check.add_argument("--report", required=True)
    p_record = sub.add_parser("record")
    p_record.add_argument("top")
    p_record.add_argument("kind")
    p_record.add_argument("fields", nargs="*")
    p_hold = sub.add_parser("hold")
    p_hold.add_argument("top")
    p_hold.add_argument("--root")
    p_pending = sub.add_parser("pending")
    p_pending.add_argument("--json", action="store_true")
    p_pending.add_argument("--results")
    p_pending.add_argument("--root")
    p_accept = sub.add_parser("accept")
    p_accept.add_argument("top")
    p_accept.add_argument("--apply", action="store_true")
    p_accept.add_argument("--root")
    args = parser.parse_args(argv)
    if args.command == "pending":
        if args.results:
            results = Path(args.results)
        else:
            try:
                results = _load("dutylib").config_path("paths.results", args.root)
            except SystemExit as error:
                print(f"task_trees.py: {error}", file=sys.stderr)
                return 2
        if not results.is_dir():
            print(
                f"task_trees.py: каталога результатов нет: {results}", file=sys.stderr
            )
            return 2
        rows = pending(results.resolve(), args.root)
        if args.json:
            print(json.dumps(rows, ensure_ascii=False))
        elif rows:
            print(pending_table(rows))
        else:
            print("непринятых и задержанных задач нет")
        return 1 if any(r["state"] == WAITING for r in rows) else 0
    top = Path(args.top)
    if not top.is_dir():
        print(f"task_trees.py: каталога нет: {top}", file=sys.stderr)
        return 2
    top = top.resolve()
    if args.command == "record":
        return record(top, args.kind, args.fields)
    if args.command == "hold":
        hold = check_hold(top, args.root)
        if hold is None:
            print(f"задержки нет: {top / HOLD}")
            return 0
        print(("действует: " if hold.active else "не действует: ") + hold.reason)
        return 1 if hold.active else 0
    if args.command == "accept":
        if not (top / "brief.md").is_file():
            print(
                f"task_trees.py: не каталог задачи (нет brief.md): {top}",
                file=sys.stderr,
            )
            return 2
        code = 1
        for line in accept(top, args.root, args.apply):
            print(line, flush=True)
            if line.startswith(("accepted=", "dry_run=")):
                code = 0
        return code
    if args.command == "list":
        trees = scan(top)
        if args.json:
            print(json.dumps([t.as_dict() for t in trees], ensure_ascii=False))
        else:
            print(table(trees, keep_branches(args.root)))
        return 0
    if args.command == "remove":
        for line in remove(top, args.root):
            print(line, flush=True)
        return 0
    try:
        report = Path(args.report).read_text(encoding="utf-8")
    except OSError as error:
        print(f"task_trees.py: отчёт не прочитан: {error}", file=sys.stderr)
        return 2
    missing = unaccounted(top, report)
    for t in missing:
        print(f"{t.path}\t{t.cls}\t{t.detail}")
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
