"""Фальшивый полный цикл учёта и приёмки ресурсов: `task_trees.py accept`.

Сети, Docker и PostgreSQL не настоящие: в PATH лежат двойники docker и psql
с JSON-состоянием в каталоге теста. Проверяются виды created.jsonl, fetch до
плана, отказы, классификация владельцев, точные ID, stand-owned ready.json,
процессы и сохранение только кеша Nuitka.
Запуск: `python3 -I scripts/tests/test_accept_cycle.py`.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import ModuleType
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]
TREES = SCRIPTS / "task_trees.py"
HOOK = SCRIPTS.parent / "hooks" / "task-guard.py"
GIT_ENV = {
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@t",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@t",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_SYSTEM": "/dev/null",
}

FAKE_DOCKER = r"""#!/usr/bin/env python3
import json, os, sys
from pathlib import Path

state_path = Path(os.environ["FAKE_DOCKER_STATE"])
state = json.loads(state_path.read_text()) if state_path.exists() else {}
state.setdefault("containers", {})
state.setdefault("images", {})
state.setdefault("volumes", {})
state.setdefault("networks", {})
state.setdefault("builders", {})
log = os.environ.get("FAKE_DOCKER_LOG")
if log:
    with open(log, "a", encoding="utf-8") as f:
        f.write(json.dumps(sys.argv[1:], ensure_ascii=False) + "\n")

def save():
    state_path.write_text(json.dumps(state, ensure_ascii=False))

def fail(message):
    print(f"Error response from daemon: {message}", file=sys.stderr)
    sys.exit(1)

def container_by(ref):
    for name, c in state["containers"].items():
        if name == ref or c.get("Id") == ref:
            return name, c
    return None, None

def image_by(ref):
    if ref in state["images"]:
        return ref, state["images"][ref]
    for r, img in state["images"].items():
        if img.get("Id") == ref:
            return r, img
    return None, None

def label_of(c):
    return c.get("Labels", {}).get("duty.task", "<no value>")

args = sys.argv[1:]
if not args:
    sys.exit(2)

# глобальные опции docker
while args and args[0].startswith("-"):
    if args[0] in ("-H", "--host", "-c", "--context", "--config", "-l", "--log-level"):
        args = args[2:]
    else:
        args = args[1:]
if not args:
    sys.exit(2)
cmd, rest = args[0], args[1:]

if cmd == "ps":
    if "-q" in rest:
        ids = [c["Id"] for c in state["containers"].values() if c.get("Running")]
        print("\n".join(ids))
        sys.exit(0)
    filt = ""
    fmt = ""
    for i, a in enumerate(rest):
        if a == "--filter" and i + 1 < len(rest):
            filt = rest[i + 1]
        if a == "--format" and i + 1 < len(rest):
            fmt = rest[i + 1]
    key, _, want = filt.removeprefix("label=").partition("=")
    names = []
    for name, c in sorted(state["containers"].items()):
        if key and c.get("Labels", {}).get(key) == want:
            names.append(name)
    if "{{.Names}}" in fmt:
        print("\n".join(names))
    else:
        print("\n".join(names))
    sys.exit(0)

if cmd == "inspect":
    fmt = ""
    refs = []
    i = 0
    while i < len(rest):
        if rest[i] == "--format":
            fmt = rest[i + 1]
            i += 2
        elif rest[i].startswith("-"):
            i += 1
        else:
            refs.append(rest[i])
            i += 1
    if ".Mounts" in fmt:
        for ref in refs:
            name, c = container_by(ref)
            if c is None:
                fail(f"No such object: {ref}")
            for m in c.get("Mounts", []):
                print(m)
        sys.exit(0)
    for ref in refs:
        name, c = container_by(ref)
        if c is None:
            fail(f"No such object: {ref}")
        print(f"{c['Id']}|{'true' if c.get('Running') else 'false'}|{label_of(c)}")
    sys.exit(0)

if cmd == "rm":
    if not rest:
        sys.exit(2)
    name, c = container_by(rest[-1])
    if c is None:
        fail(f"No such container: {rest[-1]}")
    del state["containers"][name]
    save()
    print(rest[-1])
    sys.exit(0)

if cmd == "image":
    sub, rest = (rest[0] if rest else ""), rest[1:]
    if sub == "ls":
        fmt = ""
        filt = ""
        for i, a in enumerate(rest):
            if a == "--format" and i + 1 < len(rest):
                fmt = rest[i + 1]
            if a == "--filter" and i + 1 < len(rest):
                filt = rest[i + 1]
        key, _, want = filt.removeprefix("label=").partition("=")
        for ref, img in sorted(state["images"].items()):
            if key and img.get("Labels", {}).get(key) != want:
                continue
            print(f"{img['Id']}|{ref}")
        sys.exit(0)
    if sub == "inspect":
        fmt = ""
        refs = []
        i = 0
        while i < len(rest):
            if rest[i] == "--format":
                fmt = rest[i + 1]
                i += 2
            elif rest[i].startswith("-"):
                i += 1
            else:
                refs.append(rest[i])
                i += 1
        for ref in refs:
            _, img = image_by(ref)
            if img is None:
                fail(f"No such image: {ref}")
            print(f"{img['Id']}|{img.get('Labels', {}).get('duty.task', '<no value>')}")
        sys.exit(0)
    if sub == "rm":
        if not rest:
            sys.exit(2)
        _, img = image_by(rest[-1])
        if img is None:
            fail(f"No such image: {rest[-1]}")
        image_id = img["Id"]
        for ref in [r for r, i in state["images"].items() if i.get("Id") == image_id]:
            del state["images"][ref]
        save()
        print(f"Deleted: {image_id}")
        sys.exit(0)
    sys.exit(2)

if cmd == "volume":
    sub, rest = (rest[0] if rest else ""), rest[1:]
    if sub == "ls":
        fmt = ""
        filt = ""
        for i, a in enumerate(rest):
            if a == "--format" and i + 1 < len(rest):
                fmt = rest[i + 1]
            if a == "--filter" and i + 1 < len(rest):
                filt = rest[i + 1]
        key, _, want = filt.removeprefix("label=").partition("=")
        for name, v in sorted(state["volumes"].items()):
            if key and v.get("Labels", {}).get(key) != want:
                continue
            print(name)
        sys.exit(0)
    if sub == "inspect":
        name = rest[-1]
        v = state["volumes"].get(name)
        if v is None:
            fail(f"No such volume: {name}")
        print(f"{name}|{v.get('Labels', {}).get('duty.task', '<no value>')}")
        sys.exit(0)
    if sub == "rm":
        name = rest[-1]
        if name not in state["volumes"]:
            fail(f"No such volume: {name}")
        del state["volumes"][name]
        save()
        print(name)
        sys.exit(0)
    sys.exit(2)

if cmd == "network":
    sub, rest = (rest[0] if rest else ""), rest[1:]
    if sub == "ls":
        fmt = ""
        filt = ""
        for i, a in enumerate(rest):
            if a == "--format" and i + 1 < len(rest):
                fmt = rest[i + 1]
            if a == "--filter" and i + 1 < len(rest):
                filt = rest[i + 1]
        key, _, want = filt.removeprefix("label=").partition("=")
        for name, n in sorted(state["networks"].items()):
            if key and n.get("Labels", {}).get(key) != want:
                continue
            print(f"{n['Id']}|{name}")
        sys.exit(0)
    if sub == "inspect":
        name = rest[-1]
        n = state["networks"].get(name)
        if n is None:
            fail(f"No such network: {name}")
        print(f"{n['Id']}|{name}|{n.get('Labels', {}).get('duty.task', '<no value>')}")
        sys.exit(0)
    if sub == "rm":
        ref = rest[-1]
        found = None
        for name, n in state["networks"].items():
            if name == ref or n["Id"] == ref:
                found = name
                break
        if found is None:
            fail(f"No such network: {ref}")
        del state["networks"][found]
        save()
        print(ref)
        sys.exit(0)
    sys.exit(2)

if cmd == "buildx":
    sub, rest = (rest[0] if rest else ""), rest[1:]
    if sub == "inspect":
        name = rest[-1]
        if name not in state["builders"]:
            fail(f"No such builder: {name}")
        print(f"Name: {name}")
        sys.exit(0)
    if sub == "rm":
        name = rest[-1]
        if name not in state["builders"]:
            fail(f"No such builder: {name}")
        del state["builders"][name]
        save()
        print(name)
        sys.exit(0)
    sys.exit(2)

if cmd == "compose":
    project = ""
    pos = []
    i = 0
    while i < len(rest):
        if rest[i] in ("-p", "--project-name") and i + 1 < len(rest):
            project = rest[i + 1]
            i += 2
        elif rest[i].startswith("-"):
            i += 1
        else:
            pos.append(rest[i])
            i += 1
    sub = pos[0] if pos else ""
    if sub == "ps":
        if "-q" in rest:
            ids = [
                c["Id"]
                for c in state["containers"].values()
                if c.get("Labels", {}).get("com.docker.compose.project") == project
                and c.get("Running")
            ]
            print("\n".join(ids))
        else:
            names = [
                name
                for name, c in sorted(state["containers"].items())
                if c.get("Labels", {}).get("com.docker.compose.project") == project
            ]
            print("\n".join(names))
        sys.exit(0)
    if sub == "down":
        for name in [
            n
            for n, c in state["containers"].items()
            if c.get("Labels", {}).get("com.docker.compose.project") == project
        ]:
            del state["containers"][name]
        save()
        sys.exit(0)
    sys.exit(2)

sys.exit(2)
"""

FAKE_PSQL = r"""#!/usr/bin/env python3
import json, os, re, sys
from pathlib import Path

state_path = Path(os.environ["FAKE_PSQL_STATE"])
state = json.loads(state_path.read_text()) if state_path.exists() else {}
state.setdefault("servers", {})
log = os.environ.get("FAKE_PSQL_LOG")
if log:
    with open(log, "a", encoding="utf-8") as f:
        f.write(json.dumps(sys.argv[1:], ensure_ascii=False) + "\n")

args = sys.argv[1:]
server = ""
sql = ""
i = 0
while i < len(args):
    if args[i] == "-d" and i + 1 < len(args):
        server = args[i + 1]
        i += 2
    elif args[i] == "-c" and i + 1 < len(args):
        sql = args[i + 1]
        i += 2
    else:
        i += 1

def save():
    state_path.write_text(json.dumps(state, ensure_ascii=False))

select = re.search(r"WHERE datname = '((?:[^']|'')*)'", sql)
if "FROM pg_database" in sql and select:
    name = select.group(1).replace("''", "'")
    comment = state["servers"].get(server, {}).get(name)
    if comment is not None:
        print(f"present|{comment}")
    sys.exit(0)

drop = re.search(r'DROP DATABASE IF EXISTS "((?:[^"]|"")*)"', sql)
if drop:
    name = drop.group(1).replace('""', '"')
    state["servers"].get(server, {}).pop(name, None)
    save()
    print("DROP DATABASE")
    sys.exit(0)

print("unexpected sql", file=sys.stderr)
sys.exit(1)
"""


def git(cwd: Path, *args: str) -> str:
    r = subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        env={**os.environ, **GIT_ENV},
        check=False,
    )
    if r.returncode != 0:
        raise AssertionError(f"git {args}: {r.stderr}")
    return r.stdout.strip()


def load_trees() -> ModuleType:
    spec = importlib.util.spec_from_file_location("task_trees_cycle_t", TREES)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class CycleBase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.origin = self.base / "origin.git"
        self.repo = self.base / "repo"
        git(self.base, "init", "--bare", "-b", "main", str(self.origin))
        git(self.base, "init", "-b", "main", str(self.repo))
        self.commit(self.repo, "a.txt", "a\n")
        git(self.repo, "remote", "add", "origin", str(self.origin))
        git(self.repo, "push", "-u", "origin", "main")
        git(self.repo, "remote", "set-head", "origin", "main")
        self.common = (self.repo / ".git").resolve()
        self.root = self.base / "proj"
        (self.root / ".git").mkdir(parents=True)
        self.results = self.base / "results"
        self.task = self.make_task("tsk")
        self.bin = self.base / "bin"
        self.bin.mkdir()
        self.fake_docker = self.base / "fake-docker.json"
        self.fake_psql = self.base / "fake-psql.json"
        self.fake_docker.write_text("{}", encoding="utf-8")
        self.fake_psql.write_text("{}", encoding="utf-8")
        for name, text in (("docker", FAKE_DOCKER), ("psql", FAKE_PSQL)):
            path = self.bin / name
            path.write_text(text, encoding="utf-8")
            path.chmod(0o755)
        self.docker_log = self.base / "docker.log"
        self.psql_log = self.base / "psql.log"
        self.env = {
            **{k: v for k, v in os.environ.items() if not k.startswith("DUTY_")},
            **GIT_ENV,
            "PATH": f"{self.bin}{os.pathsep}{os.environ.get('PATH', '')}",
            "DUTY_CONFIG_USER": str(self.base / "no-user-config.toml"),
            "DUTY_SIGNALS_DIR": str(self.base / "signals"),
            "DUTY_RESULTS_DIR": str(self.results),
            "FAKE_DOCKER_STATE": str(self.fake_docker),
            "FAKE_DOCKER_LOG": str(self.docker_log),
            "FAKE_PSQL_STATE": str(self.fake_psql),
            "FAKE_PSQL_LOG": str(self.psql_log),
        }
        self.env.pop("CLAUDE_PROJECT_DIR", None)
        self.env.pop("DUTY_STAND_DIR", None)
        self.procs: list[subprocess.Popen] = []
        self.addCleanup(self.reap)

    def reap(self) -> None:
        for p in self.procs:
            if p.poll() is None:
                p.kill()
            p.wait()
            for f in (p.stdout, p.stderr, p.stdin):
                if f:
                    f.close()

    def commit(self, tree: Path, name: str, text: str) -> str:
        (tree / name).write_text(text, encoding="utf-8")
        git(tree, "add", name)
        git(tree, "commit", "-m", name)
        return git(tree, "rev-parse", "HEAD")

    def make_task(self, name: str = "tsk", step: str = "завершено") -> Path:
        task = self.results / name
        task.mkdir(parents=True)
        (task / "brief.md").write_text(f"# Задача {name}\n", encoding="utf-8")
        (task / "state.md").write_text(f"Шаг: {step}\n", encoding="utf-8")
        (task / "report.md").write_text("# Итог\n\nСделано.\n", encoding="utf-8")
        (task / "created.jsonl").write_text("", encoding="utf-8")
        return task

    def ledger(self, task: Path | None = None, **entry: object) -> None:
        path = (task or self.task) / "created.jsonl"
        with path.open("a", encoding="utf-8") as f:
            f.write(
                json.dumps({"by": "record", "at_ms": 1, **entry}, ensure_ascii=False)
                + "\n"
            )

    def docker_state(self) -> dict:
        return json.loads(self.fake_docker.read_text(encoding="utf-8"))

    def save_docker(self, state: dict) -> None:
        self.fake_docker.write_text(
            json.dumps(state, ensure_ascii=False), encoding="utf-8"
        )

    def add_container(
        self,
        name: str,
        cid: str,
        *,
        running: bool = False,
        labels: dict[str, str] | None = None,
        mounts: list[str] | None = None,
    ) -> None:
        state = self.docker_state()
        state.setdefault("containers", {})[name] = {
            "Id": cid,
            "Running": running,
            "Labels": labels or {},
            "Mounts": mounts or [],
        }
        self.save_docker(state)

    def add_image(
        self, ref: str, image_id: str, labels: dict[str, str] | None = None
    ) -> None:
        state = self.docker_state()
        state.setdefault("images", {})[ref] = {
            "Id": image_id,
            "Labels": labels or {},
        }
        self.save_docker(state)

    def add_volume(self, name: str, labels: dict[str, str] | None = None) -> None:
        state = self.docker_state()
        state.setdefault("volumes", {})[name] = {"Name": name, "Labels": labels or {}}
        self.save_docker(state)

    def add_network(
        self, name: str, nid: str, labels: dict[str, str] | None = None
    ) -> None:
        state = self.docker_state()
        state.setdefault("networks", {})[name] = {
            "Id": nid,
            "Name": name,
            "Labels": labels or {},
        }
        self.save_docker(state)

    def add_builder(self, name: str) -> None:
        state = self.docker_state()
        state.setdefault("builders", {})[name] = True
        self.save_docker(state)

    def set_db(self, server: str, name: str, comment: str) -> None:
        state = json.loads(self.fake_psql.read_text(encoding="utf-8"))
        state.setdefault("servers", {}).setdefault(server, {})[name] = comment
        self.fake_psql.write_text(
            json.dumps(state, ensure_ascii=False), encoding="utf-8"
        )

    def spawn(
        self,
        args: list[str],
        *,
        cwd: Path | None = None,
        run_id: str | None = None,
    ) -> subprocess.Popen:
        env = {**os.environ, **(GIT_ENV if False else {})}
        env = {k: v for k, v in os.environ.items() if not k.startswith("DUTY_")}
        if run_id:
            env["DUTY_RUN_ID"] = run_id
        p = subprocess.Popen(
            args,
            cwd=cwd or self.base,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.procs.append(p)
        return p

    def run_trees(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-I", str(TREES), *args],
            capture_output=True,
            text=True,
            env=self.env,
            cwd=self.base,
            check=False,
        )

    def accept(
        self, task: Path | None = None, apply: bool = True, root: Path | None = None
    ) -> subprocess.CompletedProcess[str]:
        args = ["accept", str(task or self.task), "--root", str(root or self.root)]
        if apply:
            args.append("--apply")
        return self.run_trees(*args)


class LedgerAndParserTest(CycleBase):
    def test_extended_kinds_and_process_identity(self) -> None:
        proc = self.spawn(
            [sys.executable, "-c", "import time; time.sleep(30)"], run_id="run-1"
        )
        self.add_image("reg/app:1", "sha256:img1", {"duty.task": "tsk"})
        self.add_builder("bk1")
        for args in (
            ["record", str(self.task), "process", f"pid={proc.pid}", "run_id=run-1"],
            ["record", str(self.task), "pr", f"repo={self.repo}", "number=7"],
            ["record", str(self.task), "volume", "name=vol1"],
            ["record", str(self.task), "network", "name=net1"],
            [
                "record",
                str(self.task),
                "database",
                "server=pg://fake",
                "name=db1",
                "proof=tsk-db",
            ],
            [
                "record",
                str(self.task),
                "snapshot",
                "server=pg://fake",
                "name=snap1",
                "proof=tsk-snap",
            ],
            ["record", str(self.task), "buildkit", "name=bk1"],
            ["record", str(self.task), "builder", "name=bk2"],
            ["record", str(self.task), "image", "ref=reg/app:1"],
        ):
            r = self.run_trees(*args)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        rows = [
            json.loads(line)
            for line in (self.task / "created.jsonl")
            .read_text(encoding="utf-8")
            .splitlines()
        ]
        kinds = [r["kind"] for r in rows]
        self.assertEqual(
            kinds,
            [
                "process",
                "pr",
                "volume",
                "network",
                "database",
                "snapshot",
                "buildkit",
                "builder",
                "image",
            ],
        )
        process = rows[0]
        for key in ("pid", "pgid", "start_time", "start_ticks", "run_id"):
            self.assertTrue(process.get(key), process)
        self.assertEqual(process["run_id"], "run-1")
        self.assertEqual(rows[-1]["id"], "sha256:img1")
        # Повтор не дописывается.
        self.run_trees("record", str(self.task), "volume", "name=vol1")
        self.assertEqual(
            len((self.task / "created.jsonl").read_text(encoding="utf-8").splitlines()),
            len(rows),
        )

    def test_hook_records_new_docker_kinds_and_labels(self) -> None:
        data = {
            "tool_name": "Bash",
            "tool_input": {
                "command": (
                    "docker volume create --label duty.task=tsk vol1; "
                    "docker network create --label duty.task=tsk net1; "
                    "docker buildx create --name bk1; "
                    "docker build -t reg/app:1 --label duty.task=tsk ."
                )
            },
            "tool_response": {"stdout": "", "stderr": "", "interrupted": False},
            "cwd": str(self.repo),
        }
        self.add_image("reg/app:1", "sha256:img1", {"duty.task": "tsk"})
        env = {**self.env, "DUTY_ROLE": "worker", "DUTY_TASK": str(self.task)}
        r = subprocess.run(
            [sys.executable, "-I", str(HOOK), "post-tool"],
            input=json.dumps(data),
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        rows = [
            json.loads(line)
            for line in (self.task / "created.jsonl")
            .read_text(encoding="utf-8")
            .splitlines()
        ]
        got = [(row["kind"], row.get("name") or row.get("ref")) for row in rows]
        self.assertIn(("volume", "vol1"), got)
        self.assertIn(("network", "net1"), got)
        self.assertIn(("buildkit", "bk1"), got)
        self.assertIn(("image", "reg/app:1"), got)
        volume = next(row for row in rows if row["kind"] == "volume")
        self.assertEqual(volume.get("labels", {}).get("duty.task"), "tsk")
        image = next(row for row in rows if row["kind"] == "image")
        self.assertEqual(image.get("id"), "sha256:img1")


class AcceptPreconditionsTest(CycleBase):
    def outside_worktree(self, branch: str) -> Path:
        path = self.base / "wt" / branch
        git(self.repo, "worktree", "add", "-b", branch, str(path), "main")
        self.ledger(
            kind="worktree",
            path=str(path),
            repo=str(self.common),
            branch=branch,
        )
        return path

    def test_fetch_failure_refused(self) -> None:
        wt = self.outside_worktree("feat")
        git(self.repo, "remote", "set-url", "origin", str(self.base / "missing.git"))
        r = self.accept()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("finding=fetch", r.stdout)
        self.assertIn("refused=tsk", r.stdout)
        self.assertNotIn("removed=", r.stdout)
        self.assertTrue(wt.is_dir())

    def test_dirty_and_unpushed_regardless_of_report(self) -> None:
        wt = self.outside_worktree("feat")
        report = self.task / "report.md"
        report.write_text(
            "# Итог\n\n## Деревья и ветви\n\n"
            f"| `{wt}` | feat | dirty | оставлено ради разбора |\n",
            encoding="utf-8",
        )
        (wt / "a.txt").write_text("changed\n", encoding="utf-8")
        r = self.accept()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn(f"finding=worktree\t{wt}\tdirty", r.stdout)
        self.assertTrue(wt.is_dir())
        (wt / "a.txt").write_text("a\n", encoding="utf-8")
        self.commit(wt, "f.txt", "feature\n")
        r = self.accept()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn(f"finding=worktree\t{wt}", r.stdout)
        self.assertTrue((wt / "f.txt").is_file())

    def test_stale_origin_ref_refused(self) -> None:
        wt = self.outside_worktree("gone")
        self.commit(wt, "g.txt", "g\n")
        git(wt, "push", "-u", "origin", "gone")
        git(self.origin, "branch", "-D", "gone")
        r = self.accept()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("finding=worktree", r.stdout)
        self.assertIn("refused=tsk", r.stdout)
        self.assertTrue(wt.is_dir())

    def test_open_pr_refused_and_merged_allowed(self) -> None:
        self.ledger(kind="pr", repo=str(self.repo), number="12")
        module = load_trees()
        with mock.patch.dict(os.environ, self.env, clear=True):
            with mock.patch.object(
                module, "_pr_state", side_effect=lambda spec, root: (False, "OPEN")
            ):
                lines = list(module.accept(self.task, str(self.root), False))
            self.assertIn("finding=pr", "\n".join(lines))
            self.assertIn("refused=tsk", "\n".join(lines))
            with mock.patch.object(
                module, "_pr_state", side_effect=lambda spec, root: (True, "MERGED")
            ):
                lines = list(module.accept(self.task, str(self.root), True))
            out = "\n".join(lines)
            self.assertIn("kept=pr", out)
            self.assertIn("accepted=tsk", out)

    def test_unmerged_remote_branch_refused(self) -> None:
        wt = self.outside_worktree("feat")
        self.commit(wt, "f.txt", "feature\n")
        git(wt, "push", "origin", "feat")
        self.ledger(
            kind="remote-branch", repo=str(self.common), branch="feat", remote="origin"
        )
        r = self.accept()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("finding=remote-branch", r.stdout)
        self.assertIn("refused=tsk", r.stdout)
        self.assertTrue(wt.is_dir())

    def test_active_cwd_fd_mount_and_symlink_refused(self) -> None:
        external = self.base / "external"
        external.mkdir()
        (external / "f.txt").write_text("x\n", encoding="utf-8")
        self.ledger(kind="dir", path=str(external))
        # Активный cwd процесса.
        p = self.spawn(["sleep", "30"], cwd=external)
        r = self.accept()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn(f"finding=процесс\t{p.pid}", r.stdout)
        self.assertTrue(external.is_dir())
        p.kill()
        p.wait()
        # Открытый файл процесса теста.
        handle = (external / "f.txt").open("r", encoding="utf-8")
        try:
            r = self.accept()
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertIn("finding=процесс", r.stdout)
        finally:
            handle.close()
        # Символическая ссылка из results на удаляемый каталог.
        link = self.results / "link-to-external"
        link.symlink_to(external)
        try:
            r = self.accept()
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertIn("finding=ссылка", r.stdout)
        finally:
            link.unlink()
        # Контейнер с mount (без метки задачи, чтобы проверялась именно ссылка mount).
        self.add_container("mount-holder", "mid", running=True, mounts=[str(external)])
        r = self.accept()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("finding=mount", r.stdout)
        self.assertTrue(external.is_dir())

    def test_unknown_owner_and_unaccounted_label(self) -> None:
        external = self.base / "cand"
        external.mkdir()
        (external / "x").write_text("x\n", encoding="utf-8")
        self.ledger(kind="dir", path=str(external), owner="release")
        r = self.accept()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("finding=владелец", r.stdout)
        self.assertTrue(external.is_dir())
        # Подтверждённая передача: не удаляется.
        (self.task / "created.jsonl").write_text("", encoding="utf-8")
        self.ledger(
            kind="dir",
            path=str(external),
            owner="release",
            digest="sha256:abcd",
            link="https://release/record/1",
        )
        r = self.accept()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("kept=published/release-owned", r.stdout)
        self.assertTrue(external.is_dir())
        self.assertIn("accepted=tsk", r.stdout)

    def test_unrecorded_label_and_missing_label_refused(self) -> None:
        self.add_volume("extra", {"duty.task": "tsk"})
        r = self.accept()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("не учтён в created.jsonl", r.stdout)
        self.assertIn("finding=ресурс", r.stdout)
        # Убрали неучтённый, записали контейнер без метки.
        self.save_docker({})
        self.add_container("c1", "cid1", labels={})
        self.ledger(kind="container", name="c1")
        r = self.accept()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("finding=метка", r.stdout)
        self.assertIn("refused=tsk", r.stdout)

    def test_database_proof_mismatch_and_docker_error_refused(self) -> None:
        self.set_db("pg://fake", "db1", "other-owner")
        self.ledger(kind="database", server="pg://fake", name="db1", proof="proof-tsk")
        r = self.accept()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("finding=database", r.stdout)
        self.assertIn("доказательство владения не совпало", r.stdout)
        self.assertTrue(self.task.is_dir())
        # Ошибка docker (демон/команда) — отказ, а не неизвестный успех.
        (self.task / "created.jsonl").write_text("", encoding="utf-8")
        bad = self.base / "bad-bin"
        bad.mkdir()
        docker = bad / "docker"
        docker.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        docker.chmod(0o755)
        env = {**self.env, "PATH": f"{bad}{os.pathsep}{self.env['PATH']}"}
        r = subprocess.run(
            [
                sys.executable,
                "-I",
                str(TREES),
                "accept",
                str(self.task),
                "--root",
                str(self.root),
            ],
            capture_output=True,
            text=True,
            env=env,
            cwd=self.base,
            check=False,
        )
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("finding=docker", r.stdout)
        self.assertIn("refused=tsk", r.stdout)

    def test_retagged_image_refused_and_match_removed(self) -> None:
        self.add_image("reg/app:1", "sha256:old", {"duty.task": "tsk"})
        self.ledger(kind="image", ref="reg/app:1", id="sha256:old")
        self.add_image("reg/app:1", "sha256:new", {"duty.task": "tsk"})
        r = self.accept()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("finding=image", r.stdout)
        self.assertIn("тег переставлен", r.stdout)
        self.assertIn("reg/app:1", self.docker_state()["images"])
        # Вернули записанный ID — удаляется по ID.
        self.add_image("reg/app:1", "sha256:old", {"duty.task": "tsk"})
        r = self.accept()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("removed=image\treg/app:1\tsha256:old", r.stdout)
        self.assertNotIn("reg/app:1", self.docker_state()["images"])

    def test_other_task_and_stand_paths_refused_or_kept(self) -> None:
        other = self.results / "other"
        other.mkdir()
        (other / "f").write_text("x\n", encoding="utf-8")
        self.ledger(kind="dir", path=str(other))
        r = self.accept()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("finding=путь", r.stdout)
        self.assertTrue((other / "f").is_file())
        # Путь внутри stand классифицируется shared-stand-owned и не удаляется.
        (self.task / "created.jsonl").write_text("", encoding="utf-8")
        stand_state = self.base / "stand" / "state" / "x"
        stand_state.mkdir(parents=True)
        (stand_state / "f").write_text("x\n", encoding="utf-8")
        self.ledger(kind="dir", path=str(stand_state))
        r = self.accept()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("shared-stand-owned", r.stdout)
        self.assertTrue((stand_state / "f").is_file())


class ProcessAcceptTest(CycleBase):
    def test_recorded_residual_finished_run_stopped(self) -> None:
        p = self.spawn(
            [sys.executable, "-c", "import time; time.sleep(30)"], run_id="r1"
        )
        self.ledger(
            kind="process",
            pid=str(p.pid),
            pgid=str(os.getpgid(p.pid)),
            start_time="",
            start_ticks="",
            run_id="r1",
        )
        # Заполним идентичность через record (перезапись с пустыми полями не проходит),
        # поэтому создадим заново корректную запись.
        (self.task / "created.jsonl").write_text("", encoding="utf-8")
        r = self.run_trees(
            "record", str(self.task), "process", f"pid={p.pid}", "run_id=r1"
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        runs = self.task / "runs" / "r1"
        runs.mkdir(parents=True)
        (runs / "done").write_text("0\n", encoding="utf-8")
        r = self.accept()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(f"removed=process\t{p.pid}", r.stdout)
        self.assertIsNotNone(p.poll(), r.stdout)
        self.assertIn("accepted=tsk", r.stdout)

    def test_unfinished_run_and_unaccounted_process_refused(self) -> None:
        p = self.spawn(
            [sys.executable, "-c", "import time; time.sleep(30)"], run_id="r2"
        )
        self.run_trees("record", str(self.task), "process", f"pid={p.pid}", "run_id=r2")
        (self.task / "runs" / "r2").mkdir(parents=True)
        r = self.accept()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("finding=процесс", r.stdout)
        self.assertIn("незавершённым run", r.stdout)
        self.assertIsNone(p.poll())
        # Завершённый run без записи процесса: процесс с cwd в удаляемом каталоге.
        (self.task / "created.jsonl").write_text("", encoding="utf-8")
        external = self.base / "ext"
        external.mkdir()
        self.ledger(kind="dir", path=str(external))
        q = self.spawn(["sleep", "30"], cwd=external)
        r = self.accept()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn(f"finding=процесс\t{q.pid}", r.stdout)
        self.assertIsNone(q.poll())

    def test_reused_pid_no_signal_and_identity_rechecked(self) -> None:
        p = self.spawn(
            [sys.executable, "-c", "import time; time.sleep(30)"], run_id="r3"
        )
        self.run_trees("record", str(self.task), "process", f"pid={p.pid}", "run_id=r3")
        runs = self.task / "runs" / "r3"
        runs.mkdir(parents=True)
        (runs / "done").write_text("0\n", encoding="utf-8")
        # Подменили стартовые тики в учёте — PID переиспользован.
        path = self.task / "created.jsonl"
        row = json.loads(path.read_text(encoding="utf-8").strip())
        row["start_ticks"] = str(int(row["start_ticks"]) + 1)
        path.write_text(json.dumps(row) + "\n", encoding="utf-8")
        r = self.accept()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("finding=процесс", r.stdout)
        self.assertIsNone(p.poll())
        # Идентичность повторяется перед сигналом: меняем запись плана после dry plan.
        path.write_text(
            json.dumps({**row, "start_ticks": str(int(row["start_ticks"]) - 1)}) + "\n",
            encoding="utf-8",
        )
        module = load_trees()
        original = module.build_plan

        def changed(task: Path, root: str | None):
            plan = original(task, root)
            for kind, _obj, data in plan.items:
                if kind == "process":
                    data["entry"] = {**data["entry"], "start_ticks": "999999999"}
            return plan

        with (
            mock.patch.dict(os.environ, self.env, clear=True),
            mock.patch.object(module, "build_plan", side_effect=changed),
        ):
            lines = list(module.accept(self.task, str(self.root), True))
        out = "\n".join(lines)
        self.assertIn("kept=process", out)
        self.assertIn("refused=tsk", out)
        self.assertIsNone(p.poll())
        self.assertIn("start_ticks", out)


class ClassificationAndFullCycleTest(CycleBase):
    def test_nuitka_only_task_owned_remains(self) -> None:
        external = self.base / "ext"
        external.mkdir()
        (external / "f").write_text("x\n", encoding="utf-8")
        self.ledger(kind="dir", path=str(external))
        nuitka = self.base / "cache" / "nuitka" / "runs" / "r1" / "site"
        nuitka.mkdir(parents=True)
        (nuitka / "cache.bin").write_text("cache\n", encoding="utf-8")
        self.ledger(kind="dir", path=str(nuitka))
        r = self.accept()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("kept=nuitka", r.stdout)
        self.assertIn("control=task-owned-remainder\tnone", r.stdout)
        self.assertIn("accepted=tsk", r.stdout)
        self.assertFalse(external.exists())
        self.assertFalse(self.task.exists())
        self.assertTrue((nuitka / "cache.bin").is_file())

    def test_worktree_removed_without_global_prune(self) -> None:
        wt = self.base / "wt" / "feat"
        git(self.repo, "worktree", "add", "-b", "feat", str(wt), "main")
        self.commit(wt, "f.txt", "feature\n")
        git(wt, "push", "origin", "feat")
        git(self.repo, "merge", "--ff-only", "feat")
        git(self.repo, "push", "origin", "main")
        self.ledger(kind="worktree", path=str(wt), repo=str(self.common), branch="feat")
        foreign = self.base / "wt" / "foreign"
        git(self.repo, "worktree", "add", "--detach", str(foreign), "main")
        # Удаляем каталог чужой записи worktree: prune её бы убрал.
        import shutil

        shutil.rmtree(foreign)
        r = self.accept()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse(wt.exists())
        self.assertIn(str(foreign), git(self.repo, "worktree", "list", "--porcelain"))
        self.assertIn(
            "feat", git(self.origin, "branch", "--format=%(refname:short)").split()
        )

    def test_full_cycle_resources_owners_and_foreign(self) -> None:
        # Внешний каталог, Nuitka, Docker-ресурсы, база, снимок.
        external = self.base / "ext"
        external.mkdir()
        (external / "f").write_text("x\n", encoding="utf-8")
        self.ledger(kind="dir", path=str(external))
        nuitka = self.base / "cache" / "nuitka" / "runs" / "run" / "site"
        nuitka.mkdir(parents=True)
        (nuitka / "c").write_text("cache\n", encoding="utf-8")
        self.ledger(kind="dir", path=str(nuitka))

        self.add_container("c1", "cid1", running=False, labels={"duty.task": "tsk"})
        self.ledger(kind="container", name="c1")
        self.add_image("reg/local:1", "sha256:local", {"duty.task": "tsk"})
        self.ledger(kind="image", ref="reg/local:1", id="sha256:local")
        self.add_container(
            "comp-svc-1",
            "cid2",
            running=False,
            labels={"duty.task": "tsk", "com.docker.compose.project": "compproj"},
        )
        self.ledger(kind="compose", project="compproj")
        self.add_volume("vol1", {"duty.task": "tsk"})
        self.ledger(kind="volume", name="vol1")
        self.add_network("net1", "nid1", {"duty.task": "tsk"})
        self.ledger(kind="network", name="net1")
        self.add_builder("bk1")
        self.ledger(kind="buildkit", name="bk1")
        self.set_db("pg://fake", "db1", "proof-db")
        self.ledger(
            kind="database",
            server="pg://fake",
            name="db1",
            proof="proof-db",
        )
        self.set_db("pg://fake", "snap1", "proof-snap")
        self.ledger(
            kind="snapshot",
            server="pg://fake",
            name="snap1",
            proof="proof-snap",
        )

        # Слитая ветвь и её копия в origin.
        wt = self.base / "wt" / "feat"
        git(self.repo, "worktree", "add", "-b", "feat", str(wt), "main")
        self.commit(wt, "f.txt", "feature\n")
        git(wt, "push", "origin", "feat")
        git(self.repo, "merge", "--ff-only", "feat")
        git(self.repo, "push", "origin", "main")
        self.ledger(kind="worktree", path=str(wt), repo=str(self.common), branch="feat")
        self.ledger(
            kind="remote-branch", repo=str(self.common), branch="feat", remote="origin"
        )

        # Переданные published/release-owned объекты.
        self.add_image("registry/site-test:1", "sha256:test1", {"duty.task": "tsk"})
        self.ledger(
            kind="image",
            ref="registry/site-test:1",
            id="sha256:test1",
            owner="registry",
            digest="sha256:pubtest",
            link="https://registry/site-test@sha256:pubtest",
        )
        self.add_image("registry/site-binary:1", "sha256:bin1", {"duty.task": "tsk"})
        self.ledger(
            kind="image",
            ref="registry/site-binary:1",
            id="sha256:bin1",
            owner="release",
            digest="sha256:pubbin",
            link="release/record/42",
        )
        self.ledger(
            kind="snapshot",
            server="artifact-server",
            name="site-artifact",
            proof="release",
            owner="release",
            digest="sha256:pubindex",
            link="record/artifact/1",
        )
        self.add_image("registry/site-referrer:1", "sha256:ref1", {"duty.task": "tsk"})
        self.ledger(
            kind="image",
            ref="registry/site-referrer:1",
            id="sha256:ref1",
            owner="release",
            digest="sha256:pubref",
            link="oci://referrer/1",
        )
        # Чужой ресурс без метки нашей задачи.
        self.add_container(
            "foreign", "fid", running=True, labels={"duty.task": "other"}
        )
        self.add_volume("foreign-vol", {"duty.task": "other"})

        r = self.accept()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        out = r.stdout
        for expected in (
            "removed=container\tc1\tcid1",
            "removed=image\treg/local:1\tsha256:local",
            "removed=compose\tcompproj",
            "removed=volume\tvol1\tvol1",
            "removed=network\tnet1\tnid1",
            "removed=buildkit\tbk1",
            "removed=database\tpg://fake/db1",
            "removed=snapshot\tpg://fake/snap1",
            "removed=worktree",
            "removed=remote-branch",
            "kept=published/release-owned",
            "kept=nuitka",
            "control=task-owned-remainder\tnone",
            "accepted=tsk",
        ):
            self.assertIn(expected, out)
        self.assertFalse(self.task.exists())
        self.assertFalse(external.exists())
        self.assertTrue((nuitka / "c").is_file())
        state = self.docker_state()
        self.assertIn("foreign", state["containers"])
        self.assertIn("foreign-vol", state["volumes"])
        self.assertNotIn("c1", state["containers"])
        self.assertNotIn("reg/local:1", state["images"])
        self.assertIn("registry/site-test:1", state["images"])
        self.assertIn("registry/site-binary:1", state["images"])
        self.assertIn("registry/site-referrer:1", state["images"])
        self.assertNotIn("vol1", state["volumes"])
        self.assertNotIn("net1", state["networks"])
        self.assertNotIn("bk1", state["builders"])
        psql_state = json.loads(self.fake_psql.read_text(encoding="utf-8"))
        self.assertNotIn("db1", psql_state["servers"]["pg://fake"])
        self.assertNotIn("snap1", psql_state["servers"]["pg://fake"])
        self.assertNotIn(
            "feat", git(self.repo, "branch", "--format=%(refname:short)").split()
        )
        self.assertFalse(wt.exists())


class StandOwnedReadyTest(CycleBase):
    def make_result(self, label: str, docs: dict[str, str], done: str | None) -> Path:
        d = self.base / "stand" / "results" / label
        d.mkdir(parents=True, exist_ok=True)
        for name, text in docs.items():
            (d / name).write_text(text, encoding="utf-8")
        if done is not None:
            (d / "done").write_text(done, encoding="utf-8")
        return d

    def test_terminal_ready_does_not_block_and_is_preserved(self) -> None:
        d = self.make_result(
            "tsk-run",
            {
                "invocation.json": json.dumps({"task": "tsk", "state": "finished"}),
                "current.json": json.dumps({"state": "finished"}),
                "ready.json": json.dumps({"state": "ready"}),
            },
            "0\n",
        )
        home = self.base / "stand" / "homes" / "tsk-run"
        home.mkdir(parents=True)
        (home / "f").write_text("x\n", encoding="utf-8")
        r = self.accept()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("kept=stand-owned", r.stdout)
        self.assertIn("shared-stand-owned", r.stdout)
        self.assertTrue(d.is_dir())
        self.assertTrue((d / "ready.json").is_file())
        self.assertTrue((d / "done").is_file())
        self.assertTrue((home / "f").is_file())
        self.assertFalse(self.task.exists())

    def test_ready_waiting_release_blocks(self) -> None:
        d = self.make_result(
            "tsk-run",
            {
                "invocation.json": json.dumps({"task": "tsk", "state": "finished"}),
                "current.json": json.dumps({"state": "running"}),
                "ready.json": json.dumps({"state": "waiting-release"}),
            },
            None,
        )
        r = self.accept()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("finding=stand", r.stdout)
        self.assertIn("ready.json в ожидании release", r.stdout)
        self.assertIn("refused=tsk", r.stdout)
        self.assertTrue(d.is_dir())
        self.assertTrue(self.task.is_dir())

    def test_active_invocation_and_live_supervisor_block(self) -> None:
        d = self.make_result(
            "tsk-run",
            {
                "invocation.json": json.dumps({"task": "tsk", "state": "running"}),
                "current.json": json.dumps({"state": "finished"}),
                "ready.json": json.dumps({"state": "ready"}),
            },
            "0",
        )
        r = self.accept()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("finding=stand", r.stdout)
        self.assertIn("invocation", r.stdout)
        # Терминальный ready + живой supervisor.
        (d / "invocation.json").write_text(
            json.dumps({"task": "tsk", "state": "finished"}), encoding="utf-8"
        )
        sup = self.spawn(["sleep", "30"])
        (d / "supervisor.json").write_text(
            json.dumps({"supervisor_pid": sup.pid}), encoding="utf-8"
        )
        r = self.accept()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("живой надзиратель/подписка", r.stdout)
        sup.kill()
        sup.wait()
        # Живая ссылка/процесс в homes блокирует, после остановки каталог остаётся.
        (d / "supervisor.json").unlink()
        home = self.base / "stand" / "homes" / "tsk-run"
        home.mkdir(parents=True)
        p = self.spawn(["sleep", "30"], cwd=home)
        r = self.accept()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("живая ссылка/процесс", r.stdout)
        p.kill()
        p.wait()
        r = self.accept()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(home.is_dir())


if __name__ == "__main__":
    unittest.main()
