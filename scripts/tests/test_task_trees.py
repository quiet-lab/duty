"""Деревья git в каталоге задачи: классы `task_trees.py`, отказ и уборка `dispatch.sh close`, строки `/duty:cleanup`.

Фальшивые тесты оснастки: «origin» — голый репозиторий в каталоге теста,
каталог задачи — временный, сети и настоящих каталогов задач нет.
Запуск: `python3 -I scripts/tests/test_task_trees.py`.
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
TREES = SCRIPTS / "task_trees.py"
DISPATCH = SCRIPTS / "dispatch.sh"
CANDIDATES = SCRIPTS / "cleanup-candidates.py"
GIT_ENV = {
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@t",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@t",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_SYSTEM": "/dev/null",
}

# Двойник herdr для close: workspace w1 открыт до `workspace close`, агента
# по имени нет (статус «вышел»), вкладка одна — корневая.
FAKE_HERDR = r"""#!/usr/bin/env bash
case "$1 $2" in
    "workspace list") cat "$FAKE_DIR/ws.json" ;;
    "workspace close") echo '{"result":{"workspaces":[]}}' > "$FAKE_DIR/ws.json" ;;
    "agent get") exit 1 ;;
    "tab list") echo '{"result":{"tabs":[{"tab_id":"t1"}]}}' ;;
    *) exit 0 ;;
esac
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


class TreesBase(unittest.TestCase):
    """Репозиторий `repo` с origin, каталог результатов и задача `tsk`."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.origin = self.base / "origin.git"
        self.repo = self.base / "repo"
        git(self.base, "init", "--bare", "-b", "main", str(self.origin))
        git(self.base, "init", "-b", "main", str(self.repo))
        (self.repo / "a.txt").write_text("a\n", encoding="utf-8")
        git(self.repo, "add", "a.txt")
        git(self.repo, "commit", "-m", "base")
        git(self.repo, "remote", "add", "origin", str(self.origin))
        git(self.repo, "push", "-u", "origin", "main")
        self.results = self.base / "results"
        self.task = self.results / "tsk"
        self.task.mkdir(parents=True)
        self.env = {
            **{k: v for k, v in os.environ.items() if not k.startswith("DUTY_")},
            **GIT_ENV,
            "DUTY_CONFIG_USER": str(self.base / "no-user-config.toml"),
        }
        self.env.pop("CLAUDE_PROJECT_DIR", None)

    def commit(self, tree: Path, name: str, text: str) -> str:
        (tree / name).write_text(text, encoding="utf-8")
        git(tree, "add", name)
        git(tree, "commit", "-m", name)
        return git(tree, "rev-parse", "HEAD")

    def worktree(self, rel: str, branch: str) -> Path:
        path = self.task / rel
        git(self.repo, "worktree", "add", "-b", branch, str(path), "main")
        return path

    def rebased_in_origin(self, rel: str = "wt/feat") -> Path:
        """Ветвь задачи с коммитом, который вошёл в origin/main под другим хешем."""
        wt = self.worktree(rel, "feat")
        own = self.commit(wt, "f.txt", "feature\n")
        self.feat_head = own
        self.commit(self.repo, "other.txt", "other\n")  # main ушла вперёд
        git(self.repo, "cherry-pick", own)
        git(self.repo, "push", "origin", "main")
        self.assertNotEqual(git(self.repo, "rev-parse", "main"), own)
        return wt

    def unpushed(self, rel: str = "wt/uniq") -> Path:
        wt = self.worktree(rel, "uniq")
        self.commit(wt, "u.txt", "unique\n")
        return wt

    def snapshot(self) -> Path:
        snap = self.task / "runs" / "checks-inputs" / "repo"
        snap.mkdir(parents=True)
        git(snap, "init", "-b", "main")
        self.commit(snap, "s.txt", "snapshot\n")
        return snap

    def trees(
        self, *args: str, top: Path | None = None
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-I", str(TREES), *args, str(top or self.task)],
            capture_output=True,
            text=True,
            env=self.env,
            cwd=self.base,
            check=False,
        )

    def classes(self) -> dict[str, str]:
        """Путь дерева (от каталога задачи) -> класс по `list --json`."""
        r = self.trees("list", "--json")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        rows = json.loads(r.stdout)
        return {
            str(Path(row["path"]).relative_to(self.task)): row["class"] for row in rows
        }


class ClassesTest(TreesBase):
    def test_pushed_branch_is_in_origin(self) -> None:
        wt = self.worktree("wt/pushed", "pushed")
        self.commit(wt, "p.txt", "p\n")
        git(wt, "push", "-u", "origin", "pushed")
        self.assertEqual(self.classes(), {"wt/pushed": "in-origin"})

    def test_rebased_commit_is_in_origin_by_patch_id(self) -> None:
        self.rebased_in_origin()
        self.assertEqual(self.classes(), {"wt/feat": "in-origin"})

    def test_unique_commit_is_unpushed(self) -> None:
        self.unpushed()
        self.assertEqual(self.classes(), {"wt/uniq": "unpushed"})

    def test_rebased_plus_unique_commit_is_unpushed(self) -> None:
        wt = self.rebased_in_origin()
        self.commit(wt, "g.txt", "more\n")
        self.assertEqual(self.classes(), {"wt/feat": "unpushed"})

    def test_modified_file_is_dirty(self) -> None:
        wt = self.worktree("wt/dirty", "dirty")
        (wt / "a.txt").write_text("changed\n", encoding="utf-8")
        self.assertEqual(self.classes(), {"wt/dirty": "dirty"})

    def test_untracked_file_is_dirty(self) -> None:
        wt = self.worktree("wt/new", "new")
        (wt / "n.txt").write_text("n\n", encoding="utf-8")
        self.assertEqual(self.classes(), {"wt/new": "dirty"})

    def test_inputs_clone_without_origin_is_snapshot(self) -> None:
        self.snapshot()
        self.assertEqual(self.classes(), {"runs/checks-inputs/repo": "snapshot"})

    def test_clone_without_origin_elsewhere_is_unpushed(self) -> None:
        # Клон без origin вне снимка входов — сомнение, решается в пользу unpushed.
        probe = self.task / "probe"
        probe.mkdir()
        git(probe, "init", "-b", "main")
        self.commit(probe, "x.txt", "x\n")
        self.assertEqual(self.classes(), {"probe": "unpushed"})

    def test_clone_with_unique_side_branch_is_unpushed(self) -> None:
        # Удаление клона уносит все его ветви, а не только HEAD.
        clone = self.task / "clone"
        git(self.base, "clone", "-q", str(self.origin), str(clone))
        git(clone, "checkout", "-q", "-b", "side")
        self.commit(clone, "s.txt", "side\n")
        git(clone, "checkout", "-q", "main")
        self.assertEqual(self.classes(), {"clone": "unpushed"})

    def test_clean_clone_is_in_origin(self) -> None:
        clone = self.task / "clone"
        git(self.base, "clone", "-q", str(self.origin), str(clone))
        self.assertEqual(self.classes(), {"clone": "in-origin"})

    def test_unmerged_merge_commit_is_unpushed(self) -> None:
        wt = self.rebased_in_origin()
        git(wt, "merge", "--no-ff", "-m", "merge main", "main")
        self.assertEqual(self.classes(), {"wt/feat": "unpushed"})

    def test_table_lists_class_and_path(self) -> None:
        self.unpushed()
        r = self.trees("list")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("| unpushed |", r.stdout)
        self.assertIn(str(self.task / "wt" / "uniq"), r.stdout)


class RemoveTest(TreesBase):
    def test_remove_takes_in_origin_and_snapshot_keeps_unpushed(self) -> None:
        feat = self.rebased_in_origin()
        snap = self.snapshot()
        uniq = self.unpushed()
        dirty = self.worktree("wt/dirty", "dirty")
        (dirty / "a.txt").write_text("changed\n", encoding="utf-8")
        r = self.trees("remove")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse(feat.exists())
        self.assertFalse(snap.exists())
        self.assertTrue(uniq.exists())
        self.assertTrue(dirty.exists())
        self.assertIn(str(feat), r.stdout)
        self.assertIn(str(snap), r.stdout)
        self.assertNotIn(str(uniq), r.stdout)
        # Ветвь удалённого дерева уже в origin под другим хешем — снята;
        # ветвь уникальной работы осталась.
        branches = git(self.repo, "branch", "--format=%(refname:short)").split()
        self.assertNotIn("feat", branches)
        self.assertIn("uniq", branches)
        self.assertEqual(git(self.repo, "worktree", "prune", "--dry-run", "-v"), "")

    def test_remove_reports_branch_with_hash_and_failure(self) -> None:
        feat = self.rebased_in_origin()
        other = self.worktree("wt/other", "other")
        head = git(other, "rev-parse", "HEAD")
        lock = self.repo / ".git" / "refs" / "heads" / "other.lock"
        lock.write_text("", encoding="utf-8")
        r = self.trees("remove")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(f"branch_removed=feat\t{self.feat_head}", r.stdout)
        self.assertIn("branch_kept=other\tgit branch -D", r.stdout)
        self.assertFalse(feat.exists())
        lock.unlink()
        self.assertEqual(git(self.repo, "rev-parse", "other"), head)

    def test_unpushed_is_never_removed(self) -> None:
        uniq = self.unpushed()
        for _ in range(2):
            r = self.trees("remove")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue((uniq / "u.txt").exists())
        self.assertIn("uniq", git(self.repo, "branch", "--format=%(refname:short)"))

    def test_outer_with_unpushed_nested_is_kept(self) -> None:
        # Дерево в origin, внутри которого уникальная работа, не убирается.
        clone = self.task / "clone"
        git(self.base, "clone", "-q", str(self.origin), str(clone))
        inner = clone / "inner"
        inner.mkdir()
        git(inner, "init", "-b", "main")
        self.commit(inner, "i.txt", "i\n")
        (clone / ".git" / "info" / "exclude").write_text("inner/\n", encoding="utf-8")
        # inner/ игнорируется внешним клоном: dirty по игнорируемым файлам.
        self.assertIn(self.classes()["clone"], ("dirty", "unpushed"))
        r = self.trees("remove")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue((inner / "i.txt").exists())

    # Находки ревью: каждая — воспроизведение потери работы.

    def test_clone_with_linked_worktree_commit_is_kept(self) -> None:
        clone = self.task / "repo"
        git(self.base, "clone", "-q", str(self.origin), str(clone))
        wt = self.task / "wt"
        git(clone, "worktree", "add", "--detach", str(wt), "main")
        self.commit(wt, "w.txt", "w\n")
        self.assertEqual(self.classes()["repo"], "unpushed")
        self.trees("remove")
        self.assertEqual(git(wt, "log", "-1", "--format=%s"), "w.txt")

    def test_inputs_in_task_name_is_not_snapshot(self) -> None:
        task = self.results / "fix-inputs"
        work = task / "work"
        work.mkdir(parents=True)
        git(work, "init", "-b", "main")
        self.commit(work, "x.txt", "x\n")
        r = self.trees("list", "--json", top=task)
        self.assertEqual(json.loads(r.stdout)[0]["class"], "unpushed", r.stdout)
        self.trees("remove", top=task)
        self.assertTrue((work / "x.txt").exists())

    def test_stale_origin_ref_is_not_proof(self) -> None:
        # Ветвь удалена на сервере без слияния, местная ссылка origin/gone осталась.
        wt = self.worktree("wt/gone", "gone")
        self.commit(wt, "g.txt", "g\n")
        git(wt, "push", "-u", "origin", "gone")
        git(self.origin, "branch", "-D", "gone")
        self.trees("remove")
        self.assertTrue((wt / "g.txt").exists())

    def test_ignored_files_are_kept(self) -> None:
        clone = self.task / "clone"
        git(self.base, "clone", "-q", str(self.origin), str(clone))
        (clone / ".git" / "info" / "exclude").write_text(
            "*.local.md\nnode_modules/\n", encoding="utf-8"
        )
        (clone / "node_modules").mkdir()
        (clone / "node_modules" / "m.js").write_text("m\n", encoding="utf-8")
        self.assertEqual(self.classes()["clone"], "in-origin")
        (clone / "todo.local.md").write_text("notes\n", encoding="utf-8")
        self.assertEqual(self.classes()["clone"], "dirty")

    def test_task_dir_itself_is_never_removed(self) -> None:
        task = self.results / "t2"
        git(self.base, "clone", "-q", str(self.origin), str(task))
        (task / ".git" / "info" / "exclude").write_text("report.md\n", encoding="utf-8")
        (task / "report.md").write_text("итог\n", encoding="utf-8")
        self.trees("remove", top=task)
        self.assertTrue((task / "report.md").exists())


class CheckReportTest(TreesBase):
    def write_report(self, section: str) -> Path:
        report = self.task / "report.md"
        report.write_text(
            f"# Итог\n\n| a | b |\n\n{section}\n## Что не проверено\n\nНет.\n",
            encoding="utf-8",
        )
        return report

    def check(self) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                sys.executable,
                "-I",
                str(TREES),
                "check",
                str(self.task),
                "--report",
                str(self.task / "report.md"),
            ],
            capture_output=True,
            text=True,
            env=self.env,
            check=False,
        )

    def test_unaccounted_unpushed_is_refused(self) -> None:
        self.unpushed()
        self.write_report("## Деревья и ветви\n\nНет.\n")
        r = self.check()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("wt/uniq", r.stdout + r.stderr)

    def test_line_in_section_accounts_tree(self) -> None:
        self.unpushed()
        self.write_report(
            "## Деревья и ветви\n\n| `wt/uniq` | uniq | оставлено ради разбора |\n"
        )
        self.assertEqual(self.check().returncode, 0)

    def test_line_outside_section_does_not_count(self) -> None:
        self.unpushed()
        self.write_report(
            "Ветвь `wt/uniq` упомянута в тексте.\n\n## Деревья и ветви\n\nНет.\n"
        )
        self.assertEqual(self.check().returncode, 1)

    def test_similar_path_does_not_count(self) -> None:
        self.unpushed("wt/uniq-b")
        self.write_report("## Деревья и ветви\n\n| `wt/uniq` | — | слито |\n")
        self.assertEqual(self.check().returncode, 1)

    def test_branch_name_in_other_row_does_not_count(self) -> None:
        self.unpushed("integration")
        self.write_report(
            "## Деревья и ветви\n\n| Дерево | Ветвь | Класс | Решение |\n|---|---|---|---|\n"
            "| `wt/other` | `integration` | unpushed | слито |\n"
        )
        self.assertEqual(self.check().returncode, 1)

    def test_dot_slash_and_task_var_forms_count(self) -> None:
        self.unpushed()
        for cell in ("./wt/uniq", "$DUTY_TASK/wt/uniq", f"{self.task}/wt/uniq/"):
            self.write_report(
                f"## Деревья и ветви\n\n| `{cell}` | uniq | оставлено ради разбора |\n"
            )
            self.assertEqual(self.check().returncode, 0, cell)

    def test_in_origin_needs_no_line(self) -> None:
        self.rebased_in_origin()
        self.snapshot()
        self.write_report("")
        self.assertEqual(self.check().returncode, 0, self.check().stdout)


class CloseTest(TreesBase):
    def setUp(self) -> None:
        super().setUp()
        self.root = self.base / "proj"
        (self.root / ".git").mkdir(parents=True)
        bin_dir = self.base / "bin"
        bin_dir.mkdir()
        herdr = bin_dir / "herdr"
        herdr.write_text(FAKE_HERDR, encoding="utf-8")
        herdr.chmod(0o755)
        (self.base / "ws.json").write_text(
            json.dumps(
                {
                    "result": {
                        "workspaces": [
                            {"workspace_id": "w1", "label": "🦊 tsk · sonnet"}
                        ]
                    }
                }
            ),
            encoding="utf-8",
        )
        (self.task / "brief.md").write_text(
            "## Служебное\n\n- workspace: `w1`, метка\n", encoding="utf-8"
        )
        self.env.update(
            PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            HERDR_ENV="1",
            FAKE_DIR=str(self.base),
            DUTY_BUSY_DIR=str(self.base / "busy"),
            DUTY_SIGNALS_DIR=str(self.base / "signals"),
        )

    def report(self, section: str = "## Деревья и ветви\n\nНет.\n") -> None:
        (self.task / "report.md").write_text(f"# Итог\n\n{section}", encoding="utf-8")

    def close(self) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                "bash",
                str(DISPATCH),
                "close",
                "tsk",
                "--root",
                str(self.root),
                "--results",
                str(self.results),
            ],
            capture_output=True,
            text=True,
            env=self.env,
            check=False,
        )

    def test_close_refuses_unaccounted_unpushed_and_dirty(self) -> None:
        uniq = self.unpushed()
        dirty = self.worktree("wt/dirty", "dirty")
        (dirty / "a.txt").write_text("changed\n", encoding="utf-8")
        self.report()
        r = self.close()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("wt/uniq", r.stderr)
        self.assertIn("wt/dirty", r.stderr)
        self.assertNotIn("closed=", r.stdout)
        self.assertTrue(uniq.exists() and dirty.exists())
        self.assertIn("w1", (self.base / "ws.json").read_text(encoding="utf-8"))

    def test_close_removes_in_origin_and_snapshot(self) -> None:
        feat = self.rebased_in_origin()
        snap = self.snapshot()
        uniq = self.unpushed()
        self.report(
            "## Деревья и ветви\n\n| `wt/uniq` | uniq | оставлено ради разбора |\n"
        )
        r = self.close()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("closed=tsk", r.stdout)
        self.assertFalse(feat.exists())
        self.assertFalse(snap.exists())
        self.assertTrue((uniq / "u.txt").exists())
        self.assertIn(f"tree_removed={feat}", r.stdout)
        self.assertIn(f"tree_removed={snap}", r.stdout)
        self.assertIn(f"branch_removed=feat\t{self.feat_head}", r.stdout)

    def test_accept_checks_before_close(self) -> None:
        # Задержка действует, workspace открыт: приёмка отказывает до close.
        (self.task / "state.md").write_text("Шаг: завершено\n", encoding="utf-8")
        (self.task / "created.jsonl").write_text("", encoding="utf-8")
        (self.task / "hold.md").write_text(
            "причина: ждёт набора\nусловие: signal never-given\n", encoding="utf-8"
        )
        feat = self.rebased_in_origin()
        self.report()
        r = subprocess.run(
            [
                "bash",
                str(DISPATCH),
                "accept",
                "tsk",
                "--root",
                str(self.root),
                "--results",
                str(self.results),
            ],
            capture_output=True,
            text=True,
            env=self.env,
            check=False,
        )
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("finding=задача\ttsk\tзадержана", r.stdout)
        self.assertNotIn("closed=", r.stdout)
        self.assertNotIn("removed=", r.stdout)
        self.assertTrue(feat.exists())
        self.assertIn("w1", (self.base / "ws.json").read_text(encoding="utf-8"))
        self.assertFalse((self.base / "signals" / "task-done-tsk.json").exists())


class CleanupTest(TreesBase):
    def setUp(self) -> None:
        super().setUp()
        self.root = self.base / "proj" / "root"
        (self.root / ".duty").mkdir(parents=True)
        git(self.root, "init", "-b", "main")
        (self.root / ".duty" / "duty.toml").write_text(
            f'schema = 1\n[paths]\nresults = "{self.results}"\n', encoding="utf-8"
        )
        (self.task / "brief.md").write_text("# Задача\n", encoding="utf-8")
        (self.task / "report.md").write_text("# Итог\n", encoding="utf-8")
        (self.task / "state.md").write_text("Шаг: завершено\n", encoding="utf-8")

    def candidates(self) -> str:
        env = {
            **self.env,
            "HOME": str(self.base / "home"),
            "DUTY_PROJECT": str(self.root),
        }
        r = subprocess.run(
            [sys.executable, "-I", str(CANDIDATES), str(self.root)],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def row(self, out: str, path: Path) -> str:
        rows = [
            line
            for line in out.splitlines()
            if f"{path} " in line or f"{path} |" in line
        ]
        self.assertEqual(len(rows), 1, out)
        return rows[0]

    def test_rebased_tree_is_removal_without_user_decision(self) -> None:
        feat = self.rebased_in_origin()
        row = self.row(self.candidates(), feat)
        self.assertIn("| удалить", row)
        self.assertNotIn("решение пользователя", row)
        self.assertIn("worktree remove", row)

    def test_snapshot_is_removal(self) -> None:
        snap = self.snapshot()
        row = self.row(self.candidates(), snap)
        self.assertIn("| удалить", row)

    def test_unpushed_and_dirty_go_to_user(self) -> None:
        uniq = self.unpushed()
        dirty = self.worktree("wt/dirty", "dirty")
        (dirty / "a.txt").write_text("changed\n", encoding="utf-8")
        out = self.candidates()
        for path in (uniq, dirty):
            row = self.row(out, path)
            self.assertIn("решение пользователя", row)
            self.assertNotIn("worktree remove", row)
            self.assertNotIn("rm -rf", row)

    def test_fresh_submodule_worktree_of_running_task_is_not_removal(self) -> None:
        # Находка ревью: свежий worktree сабмодуля идущей задачи, HEAD на origin/main.
        sub = self.root / "sub"
        git(self.base, "clone", "-q", str(self.origin), str(sub))
        (self.root / ".gitmodules").write_text(
            '[submodule "sub"]\n\tpath = sub\n\tparent = main\n', encoding="utf-8"
        )
        wt = self.task / "wt"
        git(sub, "worktree", "add", "-b", "task", str(wt), "origin/main")
        git(sub, "branch", "--unset-upstream", "task")
        (self.task / "state.md").write_text("Шаг: 3 — правка\n", encoding="utf-8")
        row = self.row(self.candidates(), wt)
        self.assertNotIn("worktree remove", row)
        (self.task / "state.md").write_text("Шаг: завершено\n", encoding="utf-8")
        self.assertIn("worktree remove", self.row(self.candidates(), wt))

    def test_trees_of_running_task_are_not_listed(self) -> None:
        feat = self.rebased_in_origin()
        (self.task / "state.md").write_text("Шаг: 3 — серия\n", encoding="utf-8")
        self.assertNotIn(str(feat), self.candidates())


if __name__ == "__main__":
    unittest.main()
