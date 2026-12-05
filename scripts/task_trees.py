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
  `KINDS`; без `created.jsonl` (задача прежней версии) запись пропускается;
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
  с `--apply` — уборка: `removed=<вид>\t<объект>\t<хеш>`,
  `kept=<вид>\t<объект>\t<причина>`, `report=<путь>` до удаления каталога,
  итог `accepted=<имя>`.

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
import shlex
import shutil
import subprocess
import sys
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


def scan(top: Path, fetch: bool = True, self_is_tree: bool = False) -> list[Tree]:
    """Внешние деревья под top с вложенными; класс внешнего учитывает вложенные.

    self_is_tree — top сам может быть деревом (worktree или клон задачи вне
    её каталога): тогда он классифицируется как обычное дерево, а не как
    «сам каталог — дерево git»."""
    top = top.resolve()
    paths = find_trees(top)
    fetched: dict[Path, bool] = {}  # общий каталог git -> fetch удался
    failed: set[Path] = set()
    for p in paths:
        common = _git(p, "rev-parse", "--git-common-dir").stdout.strip()
        if not fetch or not common:
            continue
        key = (p / common).resolve()
        if key not in fetched:
            has_origin = "origin" in _git(p, "remote").stdout.split()
            fetched[key] = not has_origin or (
                _git(p, "fetch", "--quiet", "--prune", "--no-tags", "origin").returncode
                == 0
            )
        if not fetched[key]:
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
}
PATH_FIELDS = ("path", "dir")
DOCKER_KINDS = ("container", "image", "compose")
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
    """`git fetch --prune` origin один раз на репозиторий за запуск."""
    if common not in _FETCHED:
        _FETCHED[common] = (
            _gd(common, "fetch", "--quiet", "--prune", "--no-tags", "origin").returncode
            == 0
        )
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
    """Пути — абсолютные; repo — общий каталог git; remote по умолчанию origin."""
    entry = {"kind": kind, **fields}
    for key in PATH_FIELDS:
        if key in entry:
            entry[key] = str(Path(entry[key]).expanduser().resolve())
    if "repo" in entry:
        repo = Path(entry["repo"]).expanduser().resolve()
        entry["repo"] = str(git_common(repo) or repo)
    if kind == "remote-branch":
        entry.setdefault("remote", "origin")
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
        fields[key] = value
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
                not isinstance(entry.get(k), str) or not entry.get(k)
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


def _docker(*args: str) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(
            ["docker", *args],
            capture_output=True,
            text=True,
            check=False,
            stdin=subprocess.DEVNULL,
        )
    except OSError:
        return None


def _no_such(r: subprocess.CompletedProcess[str]) -> bool:
    return "no such" in (r.stderr or "").lower()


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
    state, reason = task_state(task, root)
    if state != WAITING:
        plan.findings.append(("задача", task.name, f"{state}: {reason}"))
    entries, errors = read_ledger(task)
    for error in errors:
        plan.findings.append(("учёт", str(task / LEDGER), error))
    entries = entries or []

    # Деревья: под каталогом задачи и записанные вне его.
    trees: list[Tree] = list(scan(task))
    external: list[tuple[str, Path]] = []
    for e in entries:
        if e["kind"] in ("worktree", "clone", "dir"):
            path = Path(e["path"])
            if path == task or path.is_relative_to(task):
                continue
            if not path.exists():
                plan.gone.append((e["kind"], str(path)))
                continue
            external.append((e["kind"], path))
            found = scan(path, self_is_tree=True)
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
            if outer.branch:
                branch_set[(outer.common, outer.branch)] = None

    for e in entries:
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

    for e in entries:
        if e["kind"] != "remote-branch":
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

    docker_entries = [e for e in entries if e["kind"] in DOCKER_KINDS]
    if docker_entries and shutil.which("docker") is None:
        plan.findings.append(
            (
                "docker",
                "—",
                "docker не найден: записанные контейнеры и образы не проверены",
            )
        )
        docker_entries = []
    for e in docker_entries:
        if e["kind"] == "container":
            r = _docker("inspect", "--format", "{{.State.Running}}", e["name"])
            if r is not None and r.returncode != 0 and _no_such(r):
                plan.gone.append(("container", e["name"]))
            elif r is None or r.returncode != 0:
                plan.findings.append(
                    ("container", e["name"], "docker inspect не выполнен")
                )
            elif r.stdout.strip() == "true":
                plan.findings.append(("container", e["name"], "контейнер работает"))
            else:
                plan.items.append(("container", e["name"], {}))
        elif e["kind"] == "image":
            r = _docker("image", "inspect", "--format", "{{.Id}}", e["ref"])
            if r is not None and r.returncode != 0 and _no_such(r):
                plan.gone.append(("image", e["ref"]))
            elif r is None or r.returncode != 0:
                plan.findings.append(
                    ("image", e["ref"], "docker image inspect не выполнен")
                )
            else:
                plan.items.append(("image", e["ref"], {}))
        else:
            args = ["compose", "-p", e["project"]]
            r = _docker(*args, "ps", "-q")
            if r is None or r.returncode != 0:
                plan.findings.append(
                    ("compose", e["project"], "docker compose ps не выполнен")
                )
            elif r.stdout.strip():
                plan.findings.append(
                    ("compose", e["project"], "контейнеры проекта работают")
                )
            else:
                plan.items.append(("compose", e["project"], {"dir": e.get("dir", "")}))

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


def accept(task: Path, root: str | None, apply: bool) -> Iterator[str]:
    """Приёмка: строки вывода; последняя — accepted=, refused= или dry_run=."""
    plan = build_plan(task, root)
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
        "worktree",
        "branch",
        "remote-branch",
        "container",
        "compose",
        "image",
        "clone",
        "dir",
    )
    for wanted in order:
        for kind, obj, data in plan.items:
            if kind != wanted:
                continue
            why, mark = "", ""
            if kind == "worktree":
                args = (
                    ["worktree", "remove"]
                    + (["--force"] if data["nested"] else [])
                    + [obj]
                )
                r = _gd(data["common"], *args)
                why, mark = (
                    (r.stderr.strip()[:120] if r.returncode else ""),
                    data["head"],
                )
            elif kind == "branch":
                r = _gd(data["common"], "branch", "-D", data["branch"])
                why, mark = (
                    (r.stderr.strip()[:120] if r.returncode else ""),
                    data["sha"],
                )
            elif kind == "remote-branch":
                # Удаляется только проверенная вершина: ветвь, ушедшая вперёд
                # после проверки, остаётся (отказ git — kept=).
                r = _gd(
                    data["common"],
                    "push",
                    "--quiet",
                    f"--force-with-lease=refs/heads/{data['branch']}:{data['sha']}",
                    "origin",
                    "--delete",
                    data["branch"],
                )
                why, mark = (
                    (r.stderr.strip()[:120] if r.returncode else ""),
                    data["sha"],
                )
            elif kind in ("container", "image", "compose"):
                cmd = {
                    "container": ["rm", obj],
                    "image": ["rmi", obj],
                    "compose": ["compose", "-p", obj, "down"],
                }[kind]
                r2 = _docker(*cmd)
                why = (
                    "docker не запустился"
                    if r2 is None
                    else (r2.stderr.strip()[:120] if r2.returncode else "")
                )
            else:
                why = _rm_tree(data["path"], plan.subuid)
            if why:
                failed = True
                yield f"kept={kind}\t{obj}\t{why}"
            else:
                yield f"removed={kind}\t{obj}\t{mark}"
    for common in sorted(plan.repos):
        _gd(common, "worktree", "prune")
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
