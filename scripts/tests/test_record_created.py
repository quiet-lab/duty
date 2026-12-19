"""Учёт созданного: `dutylib.record_created` и `task-guard.py post-tool` для Bash.

`python3 -I scripts/tests/test_record_created.py` или pytest.
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[2]
HOOK = PLUGIN / "hooks" / "task-guard.py"
sys.path.insert(0, str(PLUGIN / "scripts"))

import dutylib


def run(*args: str, cwd: Path) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


class Base(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.task = self.root / "task"
        self.task.mkdir()
        (self.task / "created.jsonl").write_text("", encoding="utf-8")
        self.repo = self.root / "repo"
        self.repo.mkdir()
        run("init", "-q", "-b", "main", cwd=self.repo)
        run(
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "commit",
            "-q",
            "--allow-empty",
            "-m",
            "init",
            cwd=self.repo,
        )
        self.common = str((self.repo / ".git").resolve())

    def rows(self) -> list[dict]:
        text = (self.task / "created.jsonl").read_text(encoding="utf-8")
        return [json.loads(line) for line in text.splitlines()]


class RecordCreated(Base):
    def test_append_and_dedupe(self) -> None:
        entry = {"kind": "container", "name": "c1", "by": "record"}
        self.assertTrue(dutylib.record_created(self.task, entry))
        self.assertFalse(dutylib.record_created(self.task, {**entry, "by": "hook"}))
        self.assertFalse(dutylib.record_created(self.task, {**entry, "at_ms": 5}))
        rows = self.rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["by"], "record")
        self.assertIn("at_ms", rows[0])
        self.assertTrue(
            dutylib.record_created(self.task, {"kind": "container", "name": "c2"})
        )

    def test_paths_resolved(self) -> None:
        dutylib.record_created(
            self.task, {"kind": "clone", "path": str(self.root / "a" / ".." / "b")}
        )
        self.assertEqual(self.rows()[0]["path"], str(self.root / "b"))

    def test_no_file_no_record(self) -> None:
        other = self.root / "old"
        other.mkdir()
        self.assertFalse(
            dutylib.record_created(other, {"kind": "container", "name": "x"})
        )
        self.assertFalse((other / "created.jsonl").exists())


class Hook(Base):
    def post(
        self,
        command: str,
        cwd: Path | None = None,
        response: object = None,
        task: Path | None = None,
    ) -> subprocess.CompletedProcess:
        env = {k: v for k, v in os.environ.items() if not k.startswith("DUTY_")}
        env.update(DUTY_ROLE="worker", DUTY_TASK=str(task or self.task))
        data = {
            "tool_name": "Bash",
            "tool_input": {"command": command},
            "tool_response": {"stdout": "", "stderr": "", "interrupted": False}
            if response is None
            else response,
            "cwd": str(cwd or self.repo),
        }
        return subprocess.run(
            [sys.executable, "-I", str(HOOK), "post-tool"],
            input=json.dumps(data),
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    def kinds(self) -> list[tuple]:
        skip = {"at_ms", "by"}
        return [
            tuple(sorted((k, v) for k, v in r.items() if k not in skip))
            for r in self.rows()
        ]

    def test_worktree_add(self) -> None:
        wt = self.root / "wt1"
        run("worktree", "add", "-q", "-b", "feat", str(wt), cwd=self.repo)
        proc = self.post(f"git worktree add -b feat {wt}")
        self.assertEqual((proc.returncode, proc.stdout, proc.stderr), (0, "", ""))
        row = self.rows()[0]
        self.assertEqual(row["kind"], "worktree")
        self.assertEqual(row["path"], str(wt))
        self.assertEqual(row["repo"], self.common)
        self.assertEqual(row["branch"], "feat")
        self.assertEqual(row["by"], "hook")

    def test_worktree_relative_with_cd_and_chain(self) -> None:
        run("worktree", "add", "-q", "--detach", str(self.root / "wt2"), cwd=self.repo)
        self.post(
            "cd repo && git worktree add ../wt2 HEAD 2>&1 | tail -1", cwd=self.root
        )
        row = self.rows()[0]
        self.assertEqual(row["path"], str(self.root / "wt2"))
        self.assertNotIn("branch", row)

    def test_clone(self) -> None:
        run("clone", "-q", str(self.repo), "cl", cwd=self.root)
        self.post(f"git clone {self.repo} cl", cwd=self.root)
        self.assertEqual(
            self.rows()[0],
            {**self.rows()[0], "kind": "clone", "path": str(self.root / "cl")},
        )

    def test_branches(self) -> None:
        self.post("git checkout -b a1 && git switch -c a2; git branch a3 main")
        self.post("git -C repo checkout -B a4", cwd=self.root)
        got = [r["branch"] for r in self.rows() if r["kind"] == "branch"]
        self.assertEqual(got, ["a1", "a2", "a3", "a4"])
        self.assertTrue(all(r["repo"] == self.common for r in self.rows()))

    def test_branch_non_creating(self) -> None:
        for cmd in (
            "git branch -d x",
            "git branch -D x",
            "git branch -m x y",
            "git branch --list",
            "git branch -a",
            "git branch -r",
            "git branch",
            "git branch --show-current",
        ):
            self.post(cmd)
        self.assertEqual(self.rows(), [])

    def test_push(self) -> None:
        def new(*names: str) -> dict:
            text = "".join(f" * [new branch]      {n} -> {n}\n" for n in names)
            return {"stdout": "", "stderr": text, "interrupted": False}

        self.post("git push -u origin feat", response=new("feat"))
        self.post("git push origin a:b 2>&1", response=new("b"))
        run("checkout", "-q", "-b", "cur", cwd=self.repo)
        self.post("git push -u origin HEAD", response=new("cur"))
        self.post("git push --delete origin gone")
        self.post("git push origin :gone2")
        self.assertEqual(
            [(r["kind"], r["branch"], r["remote"]) for r in self.rows()],
            [
                ("remote-branch", "feat", "origin"),
                ("remote-branch", "b", "origin"),
                ("remote-branch", "cur", "origin"),
            ],
        )

    def test_push_not_new_not_recorded(self) -> None:
        old = {"stdout": "", "stderr": "   abc..def  main -> main\n"}
        self.post("git push origin main", response=old)
        self.post("git push origin main")
        self.post(
            "git push upstream feat",
            response={"stderr": " * [new branch]      feat -> feat\n"},
        )
        self.assertEqual(self.rows(), [])

    def test_unwritable_record_does_not_fail_hook(self) -> None:
        (self.task / "created.jsonl").chmod(0o400)
        proc = self.post("docker run --name c1 alpine")
        self.assertEqual((proc.returncode, proc.stdout, proc.stderr), (0, "", ""))

    def test_docker(self) -> None:
        self.post("docker run -d --name c1 alpine sleep 1")
        self.post("docker create --name=c2 alpine")
        self.post("docker build -t reg/app:1 -t reg/app:latest .")
        self.post("docker tag reg/app:1 reg/other:2")
        self.post("docker compose -p proj -f x.yml up -d")
        self.post("docker run --rm alpine true")
        self.post("docker compose -p proj down")
        self.assertEqual(
            [
                (r["kind"], r.get("name") or r.get("ref") or r.get("project"))
                for r in self.rows()
            ],
            [
                ("container", "c1"),
                ("container", "c2"),
                ("image", "reg/app:1"),
                ("image", "reg/app:latest"),
                ("image", "reg/other:2"),
                ("compose", "proj"),
            ],
        )
        self.assertEqual(self.rows()[-1]["dir"], str(self.repo))

    def test_docker_buildx_build(self) -> None:
        self.post("docker buildx build -t reg/app:1 .")
        self.post("docker buildx build --tag reg/app:2 --label duty.task=tsk .")
        self.assertEqual(
            [(r["kind"], r.get("ref"), r.get("labels")) for r in self.rows()],
            [
                ("image", "reg/app:1", None),
                ("image", "reg/app:2", {"duty.task": "tsk"}),
            ],
        )

    def test_duplicate_not_written(self) -> None:
        self.post("docker run --name c1 alpine")
        self.post("docker run --name c1 alpine")
        self.assertEqual(len(self.rows()), 1)

    def test_no_file_no_record(self) -> None:
        old = self.root / "old"
        old.mkdir()
        proc = self.post("docker run --name c1 alpine", task=old)
        self.assertEqual((proc.returncode, proc.stderr), (0, ""))
        self.assertEqual(list(old.iterdir()), [])

    def test_failed_command_not_recorded(self) -> None:
        self.post("docker run --name c1 alpine", response={"interrupted": True})
        self.post("docker run --name c2 alpine", response={"exit_code": 1})
        self.assertEqual(self.rows(), [])

    def test_garbage_command(self) -> None:
        for cmd in (
            "git push 'unterminated",
            "docker run --name",
            "git worktree add",
            "git clone",
            "git",
            "docker",
            "&& ;; ||",
            "git -C",
            "cd",
            "echo 'a\nb",
            "\x00\xff",
        ):
            proc = self.post(cmd)
            self.assertEqual(
                (proc.returncode, proc.stdout, proc.stderr), (0, "", ""), cmd
            )
        self.assertEqual(self.rows(), [])


if __name__ == "__main__":
    unittest.main()
