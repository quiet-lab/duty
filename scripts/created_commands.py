"""Разбор команды Bash на созданное: worktree, клоны, ветви, контейнеры, образы.
" 2>/dev/null; exec python3 -I "$0" "$@" # файл, переданный оболочке (bash файл.py), запускается python3

Лучшая попытка по `shlex` (цепочки `&&`, `;`, `|`, `cd`, `git -C`): ошибка
разбора или неизвестная форма даёт пропуск, а не сбой. Результат — список
записей для `dutylib.record_created` (пути абсолютные, поля — как в
`created.jsonl`: `kind` и поля вида). Вызывается хуком `task-guard.py post-tool`.
"""

import os
import re
import shlex
import shutil
import subprocess
from pathlib import Path

SEPARATORS = {"&&", "||", ";", "|", "&", ";;", "|&"}
SKIP_WORDS = {"command", "time", "exec", "nohup", "sudo", "env"}
GIT_VALUE_OPTS = {"-C", "-c", "--git-dir", "--work-tree", "--namespace"}
BRANCH_NONCREATE = {
    "-d",
    "-D",
    "--delete",
    "-m",
    "-M",
    "--move",
    "-c",
    "-C",
    "--copy",
    "-l",
    "--list",
    "-a",
    "--all",
    "-r",
    "--remotes",
    "-v",
    "-vv",
    "--verbose",
    "--show-current",
    "--contains",
    "--no-contains",
    "--merged",
    "--no-merged",
    "-u",
    "--set-upstream-to",
    "--unset-upstream",
    "--edit-description",
    "--points-at",
}
CLONE_VALUE_OPTS = {
    "-b",
    "--branch",
    "--depth",
    "-o",
    "--origin",
    "--reference",
    "-c",
    "--config",
    "--separate-git-dir",
    "--template",
    "-j",
    "--jobs",
    "--filter",
    "--server-option",
    "-u",
    "--upload-pack",
    "--shallow-since",
    "--shallow-exclude",
    "--reference-if-able",
    "--bundle-uri",
    "--ref-format",
}
WORKTREE_VALUE_OPTS = {"-b", "-B", "--reason"}
PUSH_VALUE_OPTS = {"--repo", "-o", "--push-option", "--receive-pack", "--exec"}
PUSH_NOCREATE = {"-d", "--delete", "--all", "--mirror", "--tags", "--prune"}
COMPOSE_CREATING = {"up", "run", "create", "start"}
REDIRECT = re.compile(r"^[<>&]+$")


def segments(line: str) -> list[list[str]]:
    """Простые команды строки: разбиение по разделителям, без переадресаций."""
    lex = shlex.shlex(line, posix=True, punctuation_chars=True)
    lex.whitespace_split = True
    out: list[list[str]] = [[]]
    skip = False
    for token in lex:
        if skip:
            skip = False
            continue
        if token in SEPARATORS:
            out.append([])
        elif token in ("(", ")", "{", "}"):
            continue
        elif REDIRECT.match(token) and re.search(r"[<>]", token):
            if out[-1] and out[-1][-1] in ("1", "2"):
                out[-1].pop()
            skip = True
        else:
            out[-1].append(token)
    return [s for s in out if s]


def _git(cwd: Path, *args: str) -> str:
    try:
        run = subprocess.run(
            ["git", "-C", str(cwd), *args],
            capture_output=True,
            text=True,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return run.stdout.strip() if run.returncode == 0 else ""


def common_dir(cwd: Path) -> str | None:
    out = _git(cwd, "rev-parse", "--git-common-dir")
    if not out:
        return None
    return str((cwd / out).resolve())


def split_options(args: list[str], value_opts: set[str]) -> tuple[list[str], list[str]]:
    """Позиционные аргументы и опции (опции со значением забирают следующий)."""
    positional: list[str] = []
    options: list[str] = []
    it = iter(args)
    for arg in it:
        if arg == "--":
            positional.extend(it)
            break
        if arg.startswith("-") and arg != "-":
            options.append(arg)
            if arg in value_opts:
                options.append(next(it, ""))
        else:
            positional.append(arg)
    return positional, options


def option_value(options: list[str], names: tuple[str, ...]) -> list[str]:
    found = []
    for i, opt in enumerate(options):
        for name in names:
            if opt == name and i + 1 < len(options):
                found.append(options[i + 1])
            elif opt.startswith(name + "=") and name.startswith("--"):
                found.append(opt.split("=", 1)[1])
    return found


def parse_git(args: list[str], cwd: Path, output: str = "") -> list[dict]:
    while args:
        if args[0] in ("-C",) and len(args) > 1:
            cwd = (cwd / os.path.expanduser(args[1])).resolve()
            args = args[2:]
        elif args[0] in GIT_VALUE_OPTS and len(args) > 1:
            args = args[2:]
        elif args[0].startswith("-"):
            args = args[1:]
        else:
            break
    if not args:
        return []
    sub, rest = args[0], args[1:]
    entries: list[dict] = []
    if sub == "worktree" and rest[:1] == ["add"]:
        pos, opts = split_options(rest[1:], WORKTREE_VALUE_OPTS)
        if not pos:
            return []
        path = (cwd / os.path.expanduser(pos[0])).resolve()
        repo = common_dir(path)
        if repo is None:
            return []
        branch = (option_value(opts, ("-b", "-B")) or [""])[0]
        if not branch:
            branch = _git(path, "symbolic-ref", "--short", "-q", "HEAD")
        entry = {"kind": "worktree", "path": str(path), "repo": repo}
        if branch:
            entry["branch"] = branch
        entries.append(entry)
    elif sub == "clone":
        pos, _ = split_options(rest, CLONE_VALUE_OPTS)
        if not pos:
            return []
        name = (
            pos[1]
            if len(pos) > 1
            else re.sub(r"(\.git)?/*$", "", pos[0])
            .rsplit("/", 1)[-1]
            .rsplit(":", 1)[-1]
        )
        path = (cwd / os.path.expanduser(name)).resolve()
        if path.exists():
            entries.append({"kind": "clone", "path": str(path)})
    elif sub in ("checkout", "switch"):
        flags = (
            ("-b", "-B", "--orphan")
            if sub == "checkout"
            else ("-c", "-C", "--create", "--force-create")
        )
        pos, opts = split_options(rest, set(flags))
        for branch in option_value(opts, flags):
            repo = common_dir(cwd)
            if repo and branch:
                entries.append({"kind": "branch", "repo": repo, "branch": branch})
    elif sub == "branch":
        pos, opts = split_options(rest, {"--sort", "--format", "--column"})
        if pos and not any(o.split("=")[0] in BRANCH_NONCREATE for o in opts):
            repo = common_dir(cwd)
            if repo:
                entries.append({"kind": "branch", "repo": repo, "branch": pos[0]})
    elif sub == "push":
        pos, opts = split_options(rest, PUSH_VALUE_OPTS)
        # Ветвь-копия записывается только для origin и только если вывод push
        # показывает её создание (`* [new branch] x -> x`): push в уже
        # существующую ветвь (целевую, чужую) созданным не считается.
        if pos[:1] != ["origin"] or len(pos) < 2:
            return []
        if any(o.split("=")[0] in PUSH_NOCREATE for o in opts):
            return []
        repo = common_dir(cwd)
        if not repo:
            return []
        for spec in pos[1:]:
            spec = spec.lstrip("+")
            if spec.startswith(":"):
                continue
            dst = spec.split(":")[-1]
            if dst == "HEAD":
                dst = _git(cwd, "symbolic-ref", "--short", "-q", "HEAD")
            dst = dst.removeprefix("refs/heads/")
            new = re.search(
                rf"\[new branch\]\s+\S+\s+->\s+{re.escape(dst)}\s*$",
                output,
                re.MULTILINE,
            )
            if dst and new:
                entries.append(
                    {
                        "kind": "remote-branch",
                        "repo": repo,
                        "branch": dst,
                        "remote": pos[0],
                    }
                )
    return entries


def parse_compose(rest: list[str], cwd: Path) -> list[dict]:
    projects: list[str] = []
    directory = cwd
    sub = None
    i = 0
    while i < len(rest):
        tok = rest[i]
        if tok in ("-p", "--project-name") and i + 1 < len(rest):
            projects.append(rest[i + 1])
            i += 2
        elif tok.startswith("--project-name="):
            projects.append(tok.split("=", 1)[1])
            i += 1
        elif tok == "--project-directory" and i + 1 < len(rest):
            directory = (cwd / rest[i + 1]).resolve()
            i += 2
        elif tok.startswith("--project-directory="):
            directory = (cwd / tok.split("=", 1)[1]).resolve()
            i += 1
        elif tok in ("-f", "--file", "--env-file", "--profile", "--parallel", "--ansi"):
            i += 2
        elif tok.startswith("-"):
            i += 1
        else:
            sub = tok
            break
    if projects and sub in COMPOSE_CREATING:
        return [{"kind": "compose", "project": projects[0], "dir": str(directory)}]
    return []


DOCKER_RUN_VALUE_OPTS = {
    "--name",
    "-e",
    "--env",
    "--env-file",
    "--label",
    "-l",
    "--label-file",
    "-p",
    "--publish",
    "-v",
    "--volume",
    "--mount",
    "--network",
    "--net",
    "--user",
    "-u",
    "--workdir",
    "-w",
    "--entrypoint",
    "--restart",
    "--memory",
    "-m",
    "--cpus",
    "--platform",
    "--hostname",
    "-h",
    "--add-host",
    "--device",
    "--cap-add",
    "--cap-drop",
    "--pid",
    "--ipc",
    "--uts",
    "--log-driver",
    "--log-opt",
    "--stop-signal",
    "--stop-timeout",
    "--health-cmd",
    "--health-interval",
    "--health-retries",
    "--health-start-period",
    "--health-timeout",
    "--gpus",
    "--shm-size",
    "--ulimit",
    "--tmpfs",
    "--volume-driver",
    "--cidfile",
    "--pull",
    "--runtime",
    "--security-opt",
    "--storage-opt",
    "--sysctl",
    "--cgroup-parent",
    "--group-add",
    "--dns",
    "--dns-search",
    "--dns-opt",
}
DOCKER_BUILD_VALUE_OPTS = {
    "-t",
    "--tag",
    "-f",
    "--file",
    "--label",
    "-l",
    "--build-arg",
    "--target",
    "--platform",
    "--network",
    "--cache-from",
    "--cache-to",
    "--output",
    "-o",
    "--progress",
    "--secret",
    "--ssh",
    "--iidfile",
    "--metadata-file",
    "--builder",
    "--add-host",
    "--ulimit",
    "--memory",
    "-m",
    "--cpus",
    "--cpu-shares",
    "--shm-size",
}
DOCKER_NETWORK_VALUE_OPTS = {
    "--aux-address",
    "--driver",
    "-d",
    "--gateway",
    "--ip-range",
    "--ipam-driver",
    "--ipam-opt",
    "--label",
    "--opt",
    "-o",
    "--scope",
    "--subnet",
    "--config-from",
    "--dns",
}
DOCKER_BUILDKIT_VALUE_OPTS = {
    "--name",
    "--driver",
    "--driver-opt",
    "--config",
    "--platform",
    "--append",
}


def scan_docker_args(
    rest: list[str], value_opts: set[str]
) -> tuple[list[str], list[str], dict[str, str]]:
    """Позиционные аргументы, опции и метки `--label k=v` одной команды docker."""
    positional: list[str] = []
    options: list[str] = []
    labels: dict[str, str] = {}
    i = 0
    while i < len(rest):
        arg = rest[i]
        if arg == "--":
            positional.extend(rest[i + 1 :])
            break
        if arg.startswith("-") and arg != "-":
            if arg in value_opts and i + 1 < len(rest):
                options.append(arg)
                options.append(rest[i + 1])
                if arg in ("--label", "-l"):
                    key, sep, value = rest[i + 1].partition("=")
                    if sep and key:
                        labels[key] = value
                i += 2
                continue
            if arg.startswith(("--label=", "-l=")):
                key, sep, value = arg.split("=", 1)[1].partition("=")
                if sep and key:
                    labels[key] = value
            elif arg.startswith("--") and "=" in arg:
                name, value = arg.split("=", 1)
                options.append(arg)
                if name in ("--label",):
                    key, sep, val = value.partition("=")
                    if sep and key:
                        labels[key] = val
            else:
                options.append(arg)
            i += 1
            continue
        positional.append(arg)
        i += 1
    return positional, options, labels


def parse_docker_build(rest: list[str]) -> list[dict]:
    _, options, labels = scan_docker_args(rest, DOCKER_BUILD_VALUE_OPTS)
    entries = []
    for ref in option_value(options, ("-t", "--tag")):
        entry = {"kind": "image", "ref": ref}
        if labels:
            entry["labels"] = labels
        entries.append(entry)
    return entries


def parse_docker(args: list[str], cwd: Path, compose_tool: bool = False) -> list[dict]:
    if compose_tool:
        return parse_compose(args, cwd)
    words = list(args)
    while words and words[0].startswith("-"):
        value = words[0] in (
            "-H",
            "--host",
            "-c",
            "--context",
            "--config",
            "-l",
            "--log-level",
        )
        words = words[2 if value else 1 :]
    if words[:1] in (["container"], ["image"]):
        words = words[1:]
    if not words:
        return []
    if words[:1] == ["volume"]:
        sub, rest = (words[1] if len(words) > 1 else ""), words[2:]
        if sub == "create":
            pos, _, labels = scan_docker_args(
                rest, {"--name", "--driver", "-d", "--label", "-l", "--opt", "-o"}
            )
            # Имя — значение --name или позиционный аргумент.
            name = ""
            for i, tok in enumerate(rest):
                if tok == "--name" and i + 1 < len(rest):
                    name = rest[i + 1]
                    break
                if tok.startswith("--name="):
                    name = tok.split("=", 1)[1]
                    break
            if not name and pos:
                name = pos[0]
            if not name:
                return []
            entry = {"kind": "volume", "name": name}
            if labels:
                entry["labels"] = labels
            return [entry]
        return []
    if words[:1] == ["network"]:
        sub, rest = (words[1] if len(words) > 1 else ""), words[2:]
        if sub == "create":
            pos, _, labels = scan_docker_args(rest, DOCKER_NETWORK_VALUE_OPTS)
            if not pos:
                return []
            entry = {"kind": "network", "name": pos[-1]}
            if labels:
                entry["labels"] = labels
            return [entry]
        return []
    if words[:1] == ["buildx"]:
        sub, rest = (words[1] if len(words) > 1 else ""), words[2:]
        if sub == "create":
            pos, options, labels = scan_docker_args(rest, DOCKER_BUILDKIT_VALUE_OPTS)
            names = option_value(options, ("--name",))
            name = names[0] if names else (pos[-1] if pos else "")
            if not name:
                return []
            entry = {"kind": "buildkit", "name": name}
            if labels:
                entry["labels"] = labels
            return [entry]
        if sub in ("build", "bake"):
            return parse_docker_build(rest)
        return []
    sub, rest = words[0], words[1:]
    if sub in ("run", "create"):
        pos, options, labels = scan_docker_args(rest, DOCKER_RUN_VALUE_OPTS)
        names = option_value(options, ("--name",))
        if not names:
            return []
        entry = {"kind": "container", "name": names[0]}
        if labels:
            entry["labels"] = labels
        return [entry]
    if sub == "build":
        return parse_docker_build(rest)
    if sub == "tag" and len(rest) >= 2:
        return [{"kind": "image", "ref": rest[1]}]
    if sub == "compose":
        return parse_compose(rest, cwd)
    return []


def enrich_entry(entry: dict) -> dict:
    """Дополняет запись Docker-ресурса immutable ID образа, если docker доступен."""
    if entry.get("kind") != "image" or entry.get("id") or not entry.get("ref"):
        return entry
    if shutil.which("docker") is None:
        return entry
    try:
        r = subprocess.run(
            [
                "docker",
                "image",
                "inspect",
                "--format",
                '{{.Id}}|{{index .Config.Labels "duty.task"}}',
                str(entry["ref"]),
            ],
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        return entry
    if r.returncode != 0:
        return entry
    parts = r.stdout.strip().split("|", 1)
    image_id = parts[0].strip()
    if image_id.startswith("sha256:"):
        entry = {**entry, "id": image_id}
    if len(parts) == 2 and parts[1] not in ("", "<no value>"):
        entry = {**entry, "task_label": parts[1]}
    return entry


def parse_command(command: str, cwd: str | Path, output: str = "") -> list[dict]:
    """Записи о созданном по успешной команде Bash (пусто, если не распознано).

    `output` — вывод команды (stdout и stderr): по нему push признаётся созданием ветви.
    """
    base = Path(cwd).resolve()
    entries: list[dict] = []
    for line in command.splitlines():
        try:
            parsed = segments(line)
        except ValueError:
            continue
        cur = base
        for seg in parsed:
            while seg and (re.match(r"^\w+=", seg[0]) or seg[0] in SKIP_WORDS):
                seg = seg[1:]
            if not seg:
                continue
            try:
                if seg[0] == "cd" and len(seg) > 1:
                    cur = (cur / os.path.expanduser(seg[1])).resolve()
                elif seg[0] == "git":
                    entries += parse_git(seg[1:], cur, output)
                elif seg[0] == "docker":
                    entries += parse_docker(seg[1:], cur)
                elif seg[0] == "docker-compose":
                    entries += parse_docker(seg[1:], cur, compose_tool=True)
            except (OSError, ValueError, IndexError):
                continue
    return entries
