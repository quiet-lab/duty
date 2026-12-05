"""Проверки `public_check.py` и хуков `.githooks/`: `python3 -I scripts/tests/test_public_check.py`."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "public_check.py"
HOOKS = ROOT / ".githooks"
# Номера шаблонов — номера строк файла: DEMO-[0-9]+ — 3, acme-corp — 4.
PATTERNS = "# вымышленные шаблоны\n\nDEMO-[0-9]+\nacme-corp\n"
DEMO, ACME = 3, 4
GIT_ENV = {
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@t",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@t",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_SYSTEM": "/dev/null",
}


def run(
    cwd: Path,
    *argv: str,
    patterns: Path | None,
    check: bool = True,
    env_extra: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, **GIT_ENV, **(env_extra or {})}
    if patterns is not None:
        env["DUTY_PUBLIC_PATTERNS"] = str(patterns)
    r = subprocess.run(
        argv, cwd=cwd, capture_output=True, text=True, env=env, check=False
    )
    if check and r.returncode != 0:
        raise AssertionError(f"{argv}: {r.stderr}")
    return r


def git(cwd: Path, *args: str) -> str:
    return run(cwd, "git", *args, patterns=None).stdout.strip()


class PublicCheckTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.repo = self.base / "repo"
        self.repo.mkdir()
        self.patterns = self.base / "patterns.txt"
        self.patterns.write_text(PATTERNS, encoding="utf-8")
        git(self.repo, "init", "-b", "main")
        git(self.repo, "config", "core.hooksPath", str(HOOKS))

    def check(self, *args: str) -> subprocess.CompletedProcess[str]:
        return run(
            self.repo,
            sys.executable,
            "-I",
            str(SCRIPT),
            *args,
            patterns=self.patterns,
            check=False,
        )

    def commit(self, name: str, text: str, message: str = "m") -> None:
        (self.repo / name).write_text(text, encoding="utf-8")
        git(self.repo, "add", name)
        git(self.repo, "-c", "core.hooksPath=/dev/null", "commit", "-m", message)

    def assert_clean(self, r: subprocess.CompletedProcess[str]) -> None:
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def assert_found(
        self, r: subprocess.CompletedProcess[str], place: str, number: int
    ) -> None:
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn(place, r.stdout)
        self.assertIn(f"шаблон {number}", r.stdout)
        for secret in ("DEMO-1", "acme-corp", "[0-9]"):
            self.assertNotIn(secret, r.stdout.replace(place, "") + r.stderr)

    def test_no_patterns_file(self) -> None:
        self.patterns.unlink()
        r = self.check("tree")
        self.assertEqual(r.returncode, 0)
        self.assertIn("шаблонов нет", r.stderr)

    def test_bad_pattern(self) -> None:
        self.patterns.write_text("ok\n(\n", encoding="utf-8")
        r = self.check("tree")
        self.assertEqual(r.returncode, 2)
        self.assertIn(":2:", r.stderr)

    def test_tree_worktree_and_rev(self) -> None:
        self.commit("a.txt", "чисто\n")
        self.assert_clean(self.check("tree"))
        (self.repo / "b.txt").write_text(
            "первая\nвтора ACME-Corp тут\n", encoding="utf-8"
        )
        (self.repo / "bin.dat").write_bytes(b"DEMO-5\0")
        git(self.repo, "add", "b.txt", "bin.dat")
        self.assert_found(self.check("tree"), "b.txt:2", ACME)
        git(self.repo, "-c", "core.hooksPath=/dev/null", "commit", "-m", "x")
        self.assert_found(self.check("tree", "--rev", "HEAD"), "b.txt:2", ACME)
        self.assert_clean(self.check("tree", "--rev", "HEAD~1"))

    def test_tree_path_name(self) -> None:
        self.commit("DEMO-7.txt", "x\n")
        self.assert_found(self.check("tree"), "DEMO-7.txt", DEMO)

    def test_message(self) -> None:
        msg = self.base / "msg"
        msg.write_text("тема\n# DEMO-1 в комментарии\n\nтело\n", encoding="utf-8")
        self.assert_clean(self.check("message", str(msg)))
        msg.write_text("тема\n\nисправлено DEMO-1\n", encoding="utf-8")
        self.assert_found(self.check("message", str(msg)), "сообщение:3", DEMO)

    def test_staged(self) -> None:
        self.commit("a.txt", "чисто\n")
        (self.repo / "a.txt").write_text("чисто\nacme-corp\n", encoding="utf-8")
        self.assert_clean(self.check("staged"))
        git(self.repo, "add", "a.txt")
        self.assert_found(self.check("staged"), "a.txt:2", ACME)

    def test_range(self) -> None:
        self.commit("a.txt", "чисто\n")
        base = git(self.repo, "rev-parse", "HEAD")
        self.commit("b.txt", "DEMO-9\n", "тема")
        self.assert_found(self.check("range", f"{base}..HEAD"), "b.txt:1", DEMO)
        self.assert_clean(self.check("range", f"{base}..{base}"))
        git(self.repo, "config", "user.name", "x")
        self.commit("c.txt", "чисто\n", "ещё DEMO-3")
        r = self.check("range", f"{base}..HEAD")
        self.assertIn("сообщение:1", r.stdout)

    def test_range_author(self) -> None:
        self.commit("a.txt", "x\n")
        base = git(self.repo, "rev-parse", "HEAD")
        (self.repo / "b.txt").write_text("y\n", encoding="utf-8")
        git(self.repo, "add", "b.txt")
        git(
            self.repo,
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "user.name=acme-corp dev",
            "-c",
            "user.email=d@d",
            "commit",
            "--author=acme-corp dev <d@d>",
            "-m",
            "m",
        )
        self.assert_found(self.check("range", f"{base}..HEAD"), "автор", ACME)

    def test_refs(self) -> None:
        self.commit("a.txt", "x\n")
        self.assert_clean(self.check("refs"))
        git(self.repo, "branch", "feature-demo-12")
        self.assert_found(self.check("refs"), "ссылка feature-demo-12", DEMO)
        git(self.repo, "branch", "-D", "feature-demo-12")
        git(self.repo, "tag", "acme-corp-v1")
        self.assert_found(self.check("refs"), "ссылка acme-corp-v1", ACME)
        git(self.repo, "tag", "-d", "acme-corp-v1")
        self.assert_found(self.check("refs", "--name", "DEMO-4"), "ссылка DEMO-4", DEMO)

    def test_hook_commit_msg_rejects(self) -> None:
        (self.repo / "a.txt").write_text("x\n", encoding="utf-8")
        git(self.repo, "add", "a.txt")
        r = run(
            self.repo,
            "git",
            "commit",
            "-m",
            "DEMO-1 исправлено",
            patterns=self.patterns,
            check=False,
        )
        self.assertNotEqual(r.returncode, 0)
        r = run(
            self.repo,
            "git",
            "commit",
            "-m",
            "чисто",
            patterns=self.patterns,
            check=False,
        )
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_hook_pre_commit_rejects(self) -> None:
        (self.repo / "a.txt").write_text("acme-corp\n", encoding="utf-8")
        git(self.repo, "add", "a.txt")
        r = run(
            self.repo,
            "git",
            "commit",
            "-m",
            "чисто",
            patterns=self.patterns,
            check=False,
        )
        self.assertNotEqual(r.returncode, 0)
        self.assertNotIn("acme-corp", r.stdout.replace("a.txt:1", ""))

    def test_hook_pre_push_rejects(self) -> None:
        origin = self.base / "origin.git"
        git(self.base, "init", "--bare", "-b", "main", str(origin))
        git(self.repo, "remote", "add", "origin", str(origin))
        self.commit("a.txt", "чисто\n")
        r = run(
            self.repo,
            "git",
            "push",
            "origin",
            "main",
            patterns=self.patterns,
            check=False,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.commit("b.txt", "DEMO-2\n")
        r = run(
            self.repo,
            "git",
            "push",
            "origin",
            "main",
            patterns=self.patterns,
            check=False,
        )
        self.assertNotEqual(r.returncode, 0)
        r = run(
            self.repo,
            "git",
            "push",
            "origin",
            ":nothing",
            patterns=self.patterns,
            check=False,
        )
        self.assertNotIn("шаблон", r.stdout)

    def test_diff_plus_plus_content(self) -> None:
        """Добавленная строка `++ X` (в diff `+++ X`) — содержимое, а не заголовок файла."""
        self.commit("a.txt", "чисто\n")
        base = git(self.repo, "rev-parse", "HEAD")
        (self.repo / "a.txt").write_text("чисто\n++ acme-corp\n", encoding="utf-8")
        git(self.repo, "add", "a.txt")
        self.assert_found(self.check("staged"), "a.txt:2", ACME)
        git(self.repo, "-c", "core.hooksPath=/dev/null", "commit", "-m", "m")
        self.assert_found(self.check("range", f"{base}..HEAD"), "a.txt:2", ACME)

    def test_diff_form_feed_in_line(self) -> None:
        """Символ разрыва страницы внутри добавленной строки не прячет остаток строки."""
        self.commit("a.txt", "чисто\n")
        (self.repo / "a.txt").write_text("чисто\nок\x0cacme-corp\n", encoding="utf-8")
        git(self.repo, "add", "a.txt")
        self.assert_found(self.check("staged"), "a.txt:2", ACME)

    def test_staged_file_names(self) -> None:
        (self.repo / "DEMO-1.txt").write_text("", encoding="utf-8")
        git(self.repo, "add", "DEMO-1.txt")
        self.assert_found(self.check("staged"), "DEMO-1.txt", DEMO)
        git(self.repo, "reset", "-q")
        (self.repo / "DEMO-1.txt").unlink()
        self.commit("x.txt", "содержимое\n")
        git(self.repo, "mv", "x.txt", "acme-corp.txt")
        self.assert_found(self.check("staged"), "acme-corp.txt", ACME)

    def test_staged_delete_leaked_name_passes(self) -> None:
        self.commit("DEMO-2.txt", "x\n")
        git(self.repo, "rm", "-q", "DEMO-2.txt")
        self.assert_clean(self.check("staged"))

    def test_range_file_names(self) -> None:
        self.commit("a.txt", "чисто\n")
        base = git(self.repo, "rev-parse", "HEAD")
        self.commit("DEMO-3.txt", "")
        self.assert_found(self.check("range", f"{base}..HEAD"), "DEMO-3.txt", DEMO)
        mid = git(self.repo, "rev-parse", "HEAD")
        git(self.repo, "mv", "a.txt", "acme-corp.txt")
        git(self.repo, "-c", "core.hooksPath=/dev/null", "commit", "-m", "m")
        self.assert_found(self.check("range", f"{mid}..HEAD"), "acme-corp.txt", ACME)

    def test_range_committer(self) -> None:
        self.commit("a.txt", "x\n")
        base = git(self.repo, "rev-parse", "HEAD")
        (self.repo / "b.txt").write_text("y\n", encoding="utf-8")
        git(self.repo, "add", "b.txt")
        run(
            self.repo,
            "git",
            "-c",
            "core.hooksPath=/dev/null",
            "commit",
            "-m",
            "m",
            patterns=None,
            env_extra={"GIT_COMMITTER_NAME": "acme-corp dev"},
        )
        self.assert_found(self.check("range", f"{base}..HEAD"), "коммиттер", ACME)
        git(self.repo, "reset", "-q", "--hard", base)
        (self.repo / "b.txt").write_text("y\n", encoding="utf-8")
        git(self.repo, "add", "b.txt")
        run(
            self.repo,
            "git",
            "-c",
            "core.hooksPath=/dev/null",
            "commit",
            "-m",
            "m",
            patterns=None,
            env_extra={"GIT_COMMITTER_EMAIL": "DEMO-4@t"},
        )
        self.assert_found(self.check("range", f"{base}..HEAD"), "коммиттер", DEMO)

    def test_tag_message(self) -> None:
        self.commit("a.txt", "x\n")
        git(self.repo, "tag", "-a", "v1", "-m", "чисто")
        self.assert_clean(self.check("tag", "v1"))
        git(self.repo, "tag", "-a", "v2", "-m", "про DEMO-5")
        self.assert_found(self.check("tag", "v2"), "тег", DEMO)

    def test_hook_pre_push_tag_message(self) -> None:
        origin = self.base / "origin.git"
        git(self.base, "init", "--bare", "-b", "main", str(origin))
        git(self.repo, "remote", "add", "origin", str(origin))
        self.commit("a.txt", "чисто\n")
        git(self.repo, "tag", "-a", "v9", "-m", "про acme-corp")
        r = run(
            self.repo,
            "git",
            "push",
            "origin",
            "v9",
            patterns=self.patterns,
            check=False,
        )
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("шаблон", r.stdout)

    def test_message_scissors_and_comment_char(self) -> None:
        msg = self.base / "msg"
        scissors = "# ------------------------ >8 ------------------------"
        msg.write_text(
            f"тема\n\n{scissors}\ndiff --git a/x b/x\n+DEMO-1\n", encoding="utf-8"
        )
        self.assert_clean(self.check("message", str(msg)))
        msg.write_text(f"тема\n\nтело DEMO-1\n{scissors}\n+чисто\n", encoding="utf-8")
        self.assert_found(self.check("message", str(msg)), "сообщение:3", DEMO)
        git(self.repo, "config", "core.commentChar", ";")
        msg.write_text(
            "тема\n; DEMO-1 в комментарии\n# DEMO-2 тело\n"
            "; ------------------------ >8 ------------------------\nDEMO-3\n",
            encoding="utf-8",
        )
        r = self.check("message", str(msg))
        self.assert_found(r, "сообщение:3", DEMO)
        self.assertNotIn("сообщение:2", r.stdout)
        self.assertNotIn("сообщение:5", r.stdout)

    def test_message_comment_char_auto(self) -> None:
        git(self.repo, "config", "core.commentChar", "auto")
        msg = self.base / "msg"
        scissors = "; ------------------------ >8 ------------------------"
        msg.write_text(f"тема\n\n{scissors}\nDEMO-3\n", encoding="utf-8")
        self.assert_clean(self.check("message", str(msg)))
        msg.write_text("тема\n\n# DEMO-1\n", encoding="utf-8")
        self.assert_found(self.check("message", str(msg)), "сообщение:3", DEMO)

    def test_refs_only_names(self) -> None:
        self.commit("a.txt", "x\n")
        git(self.repo, "branch", "feature-demo-12")
        self.assert_clean(self.check("refs", "--only-names", "--name", "чисто"))
        self.assert_found(
            self.check("refs", "--only-names", "--name", "DEMO-4"),
            "ссылка DEMO-4",
            DEMO,
        )

    def test_hook_pre_push_ignores_other_local_refs(self) -> None:
        origin = self.base / "origin.git"
        git(self.base, "init", "--bare", "-b", "main", str(origin))
        git(self.repo, "remote", "add", "origin", str(origin))
        self.commit("a.txt", "чисто\n")
        git(self.repo, "branch", "feature-demo-12")
        r = run(
            self.repo,
            "git",
            "push",
            "origin",
            "main",
            patterns=self.patterns,
            check=False,
        )
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        r = run(
            self.repo,
            "git",
            "push",
            "origin",
            "main:feature-demo-13",
            patterns=self.patterns,
            check=False,
        )
        self.assertNotEqual(r.returncode, 0)

    def test_hook_pre_push_new_ref_other_remote(self) -> None:
        """Коммит, уже отправленный в другой удалённый, не считается отправленным в этот."""
        for name in ("origin", "other"):
            bare = self.base / f"{name}.git"
            git(self.base, "init", "--bare", "-b", "main", str(bare))
            git(self.repo, "remote", "add", name, str(bare))
        self.commit("a.txt", "чисто\n")
        self.commit("b.txt", "DEMO-2\n")
        r = run(
            self.repo,
            "git",
            "-c",
            "core.hooksPath=/dev/null",
            "push",
            "other",
            "main",
            patterns=None,
            check=False,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        r = run(
            self.repo,
            "git",
            "push",
            "origin",
            "main",
            patterns=self.patterns,
            check=False,
        )
        self.assertNotEqual(r.returncode, 0)
        # Запуск по адресу, а не по имени удалённого: адрес сопоставляется с именем.
        r = run(
            self.repo,
            "git",
            "push",
            str(self.base / "origin.git"),
            "main",
            patterns=self.patterns,
            check=False,
        )
        self.assertNotEqual(r.returncode, 0)
        # Неизвестный адрес: проверяется вся история.
        stranger = self.base / "stranger.git"
        git(self.base, "init", "--bare", "-b", "main", str(stranger))
        r = run(
            self.repo,
            "git",
            "push",
            str(stranger),
            "main",
            patterns=self.patterns,
            check=False,
        )
        self.assertNotEqual(r.returncode, 0)


class RepositoryTest(unittest.TestCase):
    """Сам репозиторий плагина без сведений рабочего проекта (нужен файл шаблонов станции)."""

    def setUp(self) -> None:
        path = Path(
            os.environ.get("DUTY_PUBLIC_PATTERNS")
            or "~/.config/duty/public-patterns.txt"
        )
        if not path.expanduser().is_file():
            self.skipTest("файла шаблонов нет")

    def test_tree_and_head_message(self) -> None:
        r = run(
            ROOT, sys.executable, "-I", str(SCRIPT), "tree", patterns=None, check=False
        )
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        text = git(ROOT, "log", "-1", "--format=%B")
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", delete=False) as f:
            f.write(text)
        msg = Path(f.name)
        self.addCleanup(msg.unlink)
        r = run(
            ROOT,
            sys.executable,
            "-I",
            str(SCRIPT),
            "message",
            str(msg),
            patterns=None,
            check=False,
        )
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
