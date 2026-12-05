"""Проверки `branches.py merged`: запуск `python3 -I scripts/tests/test_branches_merged.py`."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "branches.py"
GIT_ENV = {
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@t",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@t",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_SYSTEM": "/dev/null",
}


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


def commit(repo: Path, name: str) -> None:
    (repo / name).write_text(name, encoding="utf-8")
    git(repo, "add", name)
    git(repo, "commit", "-m", name)


class MergedTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = self.base / "proj" / "root"
        self.origin = self.base / "origin.git"
        self.sub = self.root / "sub"
        self.sub.mkdir(parents=True)
        git(self.base, "init", "--bare", "-b", "main", str(self.origin))
        git(self.sub, "init", "-b", "main")
        commit(self.sub, "base")
        git(self.sub, "remote", "add", "origin", str(self.origin))
        git(self.sub, "push", "origin", "main")
        git(self.root, "init", "-b", "main")
        (self.root / ".duty").mkdir()
        (self.root / ".duty" / "duty.toml").write_text(
            'schema = 1\n[git]\nprotected = ["main", "prot"]\nkeep_prefixes = ["keep/"]\n',
            encoding="utf-8",
        )
        (self.root / ".gitmodules").write_text(
            '[submodule "sub"]\n\tpath = sub\n\tparent = main\n', encoding="utf-8"
        )
        s = self.sub
        # Ветви от base до того, как main уйдёт вперёд.
        git(s, "branch", "anc")
        git(s, "branch", "prot")
        git(s, "branch", "keep/anc")
        git(s, "branch", "wtb")
        git(s, "worktree", "add", str(self.base / "wt"), "wtb")
        for b in ("rebased", "own", "m1", "m2"):
            git(s, "checkout", "-b", b, "main")
            commit(s, f"f-{b}")
            if b.startswith("m"):
                git(s, "push", "origin", b)
        git(s, "checkout", "main")
        commit(s, "extra")
        git(s, "cherry-pick", "rebased")  # те же патчи, другой хеш
        git(s, "merge", "--no-ff", "-m", "merge m1", "m1")
        git(s, "push", "origin", "main")

    def run_merged(self, *args: str) -> str:
        env = {
            **os.environ,
            "HOME": str(self.base / "home"),
            "DUTY_PROJECT": str(self.root),
            "DUTY_CONFIG_USER": str(self.base / "no-user-config.toml"),
            **GIT_ENV,
        }
        r = subprocess.run(
            [sys.executable, "-I", str(SCRIPT), "merged", *args],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r.stdout

    def branches(self) -> set[str]:
        return set(git(self.sub, "branch", "--format=%(refname:short)").split())

    def test_dry_run_deletes_nothing(self) -> None:
        before = self.branches()
        out = self.run_merged("sub", "main", "--root", str(self.root))
        self.assertEqual(before, self.branches())
        self.assertIn("anc", out)
        self.assertNotIn("branch_removed=", out)

    def test_apply_removes_ancestor_and_patch_equal_only(self) -> None:
        out = self.run_merged("sub", "main", "--apply", "--root", str(self.root))
        left = self.branches()
        self.assertNotIn("anc", left)
        self.assertNotIn("rebased", left)
        self.assertIn("own", left)
        self.assertIn("wtb", left)
        self.assertIn("prot", left)
        self.assertIn("keep/anc", left)
        self.assertIn("main", left)
        self.assertIn("m2", left)
        self.assertIn("branch_removed=anc\t", out)
        self.assertIn("branch_removed=rebased\t", out)
        self.assertIn("патчи", out)
        self.assertIn("предок", out)

    def test_removed_line_restores_branch(self) -> None:
        out = self.run_merged("sub", "main", "--apply", "--root", str(self.root))
        line = next(
            x for x in out.splitlines() if x.startswith("branch_removed=rebased")
        )
        sha = line.split("\t")[1]
        git(self.sub, "branch", "restored", sha)
        self.assertIn("restored", self.branches())

    def test_manifest_branches_removed_in_origin_when_merged(self) -> None:
        lst = self.base / "manifest.tsv"
        lst.write_text("sub\tm1\nsub\tm2\n", encoding="utf-8")
        out = self.run_merged(
            "sub", "main", "--apply", "--branches", str(lst), "--root", str(self.root)
        )
        remote = set(git(self.sub, "ls-remote", "--heads", "origin").split())
        self.assertNotIn("refs/heads/m1", remote)
        self.assertIn("refs/heads/m2", remote)
        self.assertNotIn("m1", self.branches())
        self.assertIn("m2", self.branches())
        self.assertIn("branch_removed=m1\t", out)
        self.assertIn("branch_removed_origin=m1\t", out)
        self.assertIn("branch_kept=m2\t", out)

    def test_manifest_fresh_commit_on_server_stops_deletion(self) -> None:
        # Другой клон дописал коммит в m1 после местной выборки: ветвь не слита.
        other = self.base / "other"
        git(self.base, "clone", "-q", str(self.origin), str(other))
        git(other, "checkout", "m1")
        commit(other, "fresh")
        git(other, "push", "origin", "m1")
        lst = self.base / "manifest.tsv"
        lst.write_text("sub\tm1\n", encoding="utf-8")
        out = self.run_merged(
            "sub", "main", "--apply", "--branches", str(lst), "--root", str(self.root)
        )
        self.assertIn("refs/heads/m1", git(self.sub, "ls-remote", "--heads", "origin"))
        self.assertIn("branch_kept=m1\t", out)

    def test_manifest_dry_run_keeps_origin(self) -> None:
        lst = self.base / "manifest.tsv"
        lst.write_text("sub\tm1\n", encoding="utf-8")
        self.run_merged("sub", "main", "--branches", str(lst), "--root", str(self.root))
        self.assertIn("refs/heads/m1", git(self.sub, "ls-remote", "--heads", "origin"))
        self.assertIn("m1", self.branches())


if __name__ == "__main__":
    unittest.main()
