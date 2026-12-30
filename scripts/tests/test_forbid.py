"""Проверки хука forbid: `python3 -I scripts/tests/test_forbid.py` или через pytest."""

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HOOK = Path(__file__).resolve().parents[2] / "hooks" / "forbid.py"
SPEC = importlib.util.spec_from_file_location("forbid", HOOK)
assert SPEC and SPEC.loader
forbid = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(forbid)

SECRET_ENV = "~/.config/example/vm-user.env"

BASE_TOML = """schema = 1

[git]
protected = ["dev", "stage", "master"]

[secrets]
dirs = ["~/.config/example"]
"""


def make_root(toml: str) -> tuple[tempfile.TemporaryDirectory[str], Path]:
    """Временный корень проекта с `.duty/duty.toml`."""
    tmp = tempfile.TemporaryDirectory()
    root = Path(tmp.name)
    (root / ".duty").mkdir()
    (root / ".duty" / "duty.toml").write_text(toml, encoding="utf-8")
    return tmp, root


def settings_for(toml: str | None) -> "forbid.Settings":
    """Settings из конфигурации временного корня; None — корня и файла нет."""
    tmp, root = make_root(toml if toml is not None else "schema = 1\n")
    saved = {k: os.environ.get(k) for k in ("DUTY_PROJECT", "DUTY_CONFIG_USER")}
    os.environ["DUTY_PROJECT"] = str(root)
    os.environ["DUTY_CONFIG_USER"] = str(root / "no-user.toml")
    try:
        return forbid.load_settings(str(root))
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        tmp.cleanup()


CFG = settings_for(BASE_TOML)

# ключ запрета -> (отвергаемые команды, разрешённые команды)
CASES: dict[str, tuple[list[str], list[str]]] = {
    "network": (
        [
            "nmcli connection up wg0",
            "wg show wg0",
            "wg set wg0 peer x",
            "ip link set tun0 down",
            "echo ok && wg-quick up wg0",
            "resolvectl dns eth0 1.1.1.1",
            "resolvectl domain eth0 example.org",
            "resolvectl revert eth0",
            "resolvectl flush-caches",
            "resolvectl -i eth0 dns eth0 1.1.1.1",
            "resolvectl",
            "openvpn --config x.ovpn",
        ],
        [
            "systemctl --user status herdr-prestart",
            "systemctl status wg-quick@wg0",
            "resolvectl status",
            "resolvectl status eth0",
            "resolvectl statistics",
            "resolvectl query example.org",
            "resolvectl -i eth0 query example.org",
            "resolvectl --no-pager status",
            "ip addr show tun0",
            "ip link show",
            "git commit -m 'nmcli и wg в сообщении'",
            "echo wg",
            "command -v pkill",
            "command -v nmcli",
            "grep -rn vpn-switch docs/",
        ],
    ),
    "kill": (
        [
            "pkill -f herdr",
            "killall python3",
            "kill -9 -1",
            "kill -KILL -1",
            "kill -9 $(pgrep -f foo)",
            "kill `pgrep foo`",
            "fuser -k 8080/tcp",
            "pgrep foo | xargs kill",
            "pgrep foo | xargs -r kill -9",
            "sudo -n pkill x",
        ],
        [
            "kill 12345",
            "kill -0 12345",
            "kill -TERM 4321",
            "kill $(cat run.pid)",
            "pgrep -f foo",
            "fuser 8080/tcp",
            "echo pkill",
            "git log --grep='kill -9 -1'",
            "command -v killall",
        ],
    ),
    "git-add": (
        [
            "git add -A",
            "git add --all",
            "git add -u",
            "git add --update",
            "git -C x add -Av",
        ],
        [
            "git add path/a path/b",
            "git add .",
            "git add -p file",
            "git commit -m 'git add -A'",
        ],
    ),
    "git-stash": (
        [
            "git stash",
            "git stash pop",
            "git stash -m wip",
            "git stash -- path",
            "git -C x stash save a",
            "git stash apply stash@{0}",
            "git stash drop",
            "git stash clear",
            "git stash branch b",
            "git stash store abc",
            "cd x && git stash push -m a",
        ],
        [
            "git status",
            "git log --oneline",
            "git commit -m 'git stash'",
            "git stash list",
            "git stash show -p stash@{0}",
            "git -C x stash list",
        ],
    ),
    "git-force": (
        [
            "git push --force origin b",
            "git push -f origin b",
            "git push origin b --force-with-lease",
            "git push origin +b",
            "git push origin +HEAD:b",
        ],
        [
            "git push origin my-branch",
            "git push origin HEAD",
            "git push -u origin forbid-hook",
            "git fetch -f origin",
        ],
    ),
    "git-protected": (
        [
            "git push origin stage",
            "git push origin HEAD:master",
            "git push origin x:refs/heads/dev",
            "git push origin :stage",
            "git push origin --delete dev",
        ],
        [
            "git push origin devel",
            "git push origin my-stage",
            "git push origin master-fix",
        ],
    ),
    "herdr": (
        [
            "herdr tab create --workspace w1",
            "herdr pane run p1 'make'",
            "herdr pane send p1 text",
            "herdr pane send-text p1 text",
            "herdr pane send-keys p1 enter",
            "herdr pane send_input p1 text",
            "herdr agent send-keys w1:p1 enter",
            "herdr agent send-keys w1:p1",
            "cd x && herdr pane run p1 y",
            "cd x && herdr pane send-text p1 y",
        ],
        [
            "herdr tab close w1:t3",
            "herdr tab list",
            "herdr pane wait-output p1 --match 'tab create'",
            "herdr notification show x",
            "herdr agent get w1:p1",
            "herdr agent list",
            "herdr agent wait w1:p1",
            "herdr agent explain",
            "herdr agent prompt w1:p1 'текст'",
            "herdr pane list",
            "herdr pane read p1",
            "herdr workspace list",
            "bash /plug/scripts/tab-run.sh x -- ssh host cmd",
            "bash /plug/scripts/tab-run.sh x --cwd d -- 'make test && echo done'",
        ],
    ),
    "herdr-input-guard": (
        [
            "herdr pane input-guard acquire w1:p1 q1",
            "herdr pane input-guard adopt w1:p1 q1",
            "herdr pane input-guard release w1:p1 q1",
            "herdr pane input-guard detach w1:p1 q1",
            "herdr pane input-guard status w1:p1",
            "herdr pane input-guard clear w1:p1",
        ],
        [
            "herdr pane list",
            "herdr agent get w1:p1",
            "herdr pane read p1",
        ],
    ),
    "herdr-force": (
        [
            "herdr agent prompt w1:p1 --force 'текст'",
            "herdr agent prompt w1:p1 --force=true 'текст'",
            "herdr pane run p1 --force make",
            "herdr pane run p1 --force=true make",
            "herdr pane send p1 --force text",
            "herdr pane send-text p1 --force text",
            "herdr pane send-keys p1 --force enter",
            "herdr pane send_input p1 --force text",
            "herdr agent send-keys w1:p1 --force enter",
        ],
        [
            "herdr agent get w1:p1",
            "herdr agent prompt w1:p1 'текст'",
            "herdr pane list",
            'herdr notification show "не используй --force"',
        ],
    ),
    "secret-file": (
        [
            f"cat {SECRET_ENV}",
            "grep password ~/.config/example/x.env",
            "sed -n 1p $HOME/.config/example/jira-pat",
            'head -c 5 "$HOME/.config/example/jira-pat"',
            "base64 < ~/.config/example/x",
            f"cp {SECRET_ENV} /tmp/x",
            "echo $(cat ~/.config/example/x)",
            "cat ~/.config/example/x.env",
            "grep PASS ~/.config/example/x.env",
            "python3 -Ic \"print(open('/home/user/.config/example/x.env').read())\"",
            "sed -n p ~/.config/example/x.env",
            "sed -i 'w /dev/stdout' ~/.config/example/x.env",
            "sed -i 's/A/B/w /dev/stdout' ~/.config/example/x.env",
            "grep -e -c ~/.config/example/x.env",
            "grep -ec ~/.config/example/x.env",
            "grep -eq ~/.config/example/x.env",
            "sed -i 's/A/A/gw /dev/stdout' ~/.config/example/x.env",
            "sed -i '1w /dev/stdout' ~/.config/example/x.env",
            "sed -i 'W /dev/stdout' ~/.config/example/x.env",
            "sed -i 'w /proc/self/fd/1' ~/.config/example/x.env",
            "grep --exclude --count PASS ~/.config/example/x.env",
            "grep --include -q PASS ~/.config/example/x.env",
            "rg -g -c PASS ~/.config/example/x.env",
            "rg -t -l PASS ~/.config/example/x.env",
            "grep -ie -q ~/.config/example/x.env",
            "awk '{print}' ~/.config/example/x.env",
            "cut -d= -f2 ~/.config/example/x.env",
            "tr a-z A-Z < ~/.config/example/x.env",
            "od -c ~/.config/example/x.env",
            "tee /tmp/x < ~/.config/example/x.env",
            "python3 -c \"print(open('/home/user/.config/example/x.env').read())\"",
            "python3 -I - <<'EOF'\nimport sys\nsys.stdout.write(open('/home/user/.config/example/x.env').read())\nEOF",
        ],
        [
            "python3 -I scripts/read-env.py ~/.config/example/x.env",
            "python3 -I -c \"import os; open(os.path.expanduser('~/.config/example/x.env')).read()\"",
            "python3 -I -c 'import os; p = os.environ[\"F\"]; print(open(p).read()[:0])'",
            "python3 -I -c \"p='/home/user/.config/example/x.env'; open(p,'w').write('A=2')\"",
            "sed -i 's/^A=.*/A=1/' ~/.config/example/x.env",
            "sed -i.bak -e 's/A/B/' ~/.config/example/x.env",
            "grep -c PASS ~/.config/example/x.env",
            "grep -ql PASS ~/.config/example/x.env",
            "grep -e PASS -c ~/.config/example/x.env",
            "grep -rc PASS ~/.config/example/x.env",
            "grep --count PASS ~/.config/example/x.env",
            "grep -m1 -c PASS ~/.config/example/x.env",
            "rg -g '*.env' -c PASS ~/.config/example/x.env",
            "grep -A 2 -q PASS ~/.config/example/x.env",
            "grep -q PASS ~/.config/example/x.env && echo есть",
            "ls -l ~/.config/example/x.env",
            "cmp ~/.config/example/x.env ~/.config/example/y.env",
            "set -a; . ~/.config/example/x.env; set +a",
            "grep -rn password docs/",
            "ls ~/.config/example/",
            f". {SECRET_ENV}",
            f"source {SECRET_ENV}",
            f"set -a; . {SECRET_ENV}; set +a; echo ok",
            f"test -f {SECRET_ENV}",
            f"stat {SECRET_ENV}",
            f"chmod 600 {SECRET_ENV}",
            f"cp {SECRET_ENV} ~/.config/example/copy.env",
            "cat docs/README.md",
            "head -c 32 /dev/urandom | base64 > ~/.config/example/x.env",
            "cat > ~/.config/example/x.env <<EOF\nA=1\nEOF",
        ],
    ),
    "secret-env": (
        [
            "env",
            "printenv",
            "export -p",
            "declare -p",
            "set",
            "env | grep X",
            "printenv JIRA_PAT",
        ],
        [
            "env FOO=1 make",
            "env -u X make",
            "printenv HOME",
            "set -a",
            "set +a",
            "set -e",
            "export FOO=1",
        ],
    ),
    "secret-echo": (
        [
            "echo $VM_PASSWORD",
            'echo "token: ${JIRA_TOKEN}"',
            'printf "%s\\n" "$api_key"',
            "echo $GH_PAT",
            'print "$SECRET"',
            'echo "$KEY" | cat',
            "echo $KEYS_DIR",
            "echo $DB_PASS",
            "echo $GITHUB_TOKEN",
            "echo $AGE_PASSPHRASE",
            "echo $PGPASSWORD",
            "echo $SSHPASS",
            "echo $APITOKEN",
            "echo $dbPassword",
        ],
        [
            'printf \'%s\' "$VM_PASSWORD" | sudo -S -p "" true',
            "echo $PATH",
            "echo $HOME $VM_USER",
            "echo '$VM_PASSWORD'",
            "echo password",
            "printf '%s' \"$TOKEN\" > run/token.txt",
            "printf '%s' \"$TOKEN\" | tr -d '\\n' | curl -H @- x",
            "echo $TOKEN 2>err | wc -c",
            'echo "passed: $PASSED"',
            "echo $MONKEY",
            "echo $BYPASS_FLAG",
            "echo $TOKENIZER_MODE",
        ],
    ),
    "secret-literal": (
        [
            "curl -u admin:hunter2 https://x",
            "curl --user admin:hunter2 https://x",
            "curl -uadmin:hunter2 https://x",
            "sshpass -p hunter2 ssh host",
            "sshpass -phunter2 ssh host",
        ],
        [
            'curl -u "$LOGIN:$PASS" https://x',
            "curl -u admin https://x",
            "curl -s https://x",
            "sshpass -e ssh host",
            "sshpass -f pw.txt ssh host",
            "sshpass -e ssh -p 2222 host",
            "sshpass -e ssh -p2222 host",
            'sshpass -p "$PW" ssh host',
            'set -a; . ~/.config/example/vm-user.env; set +a; ssh "$VM_USER@$h"',
        ],
    ),
}

NEUTRAL = [
    "ls -la",
    "git add path/a path/b",
    "git commit -m 'git stash; pkill; env; cat ~/.config/example/x'",
    "cat <<'EOF'\ngit stash\npkill x\nEOF",
    "python3 -I -m py_compile hooks/forbid.py",
    "# git stash",
]


class ForbidTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp, root = make_root(BASE_TOML)
        self.addCleanup(tmp.cleanup)
        self.root_dir = str(root)

    def test_denied(self) -> None:
        for key, (denied, _) in CASES.items():
            self.assertGreaterEqual(len(denied), 2, key)
            for command in denied:
                with self.subTest(key=key, command=command):
                    found = forbid.check(command, CFG)
                    self.assertIsNotNone(found, command)
                    assert found is not None
                    self.assertTrue(found.startswith(key.split("-")[0]), (key, found))

    def test_exact_key(self) -> None:
        for key, (denied, _) in CASES.items():
            for command in denied:
                with self.subTest(key=key, command=command):
                    self.assertEqual(forbid.check(command, CFG), key)

    def test_allowed(self) -> None:
        for key, (_, allowed) in CASES.items():
            self.assertGreaterEqual(len(allowed), 2, key)
            for command in allowed:
                with self.subTest(key=key, command=command):
                    self.assertIsNone(forbid.check(command, CFG))

    def test_neutral(self) -> None:
        for command in NEUTRAL:
            with self.subTest(command=command):
                self.assertIsNone(forbid.check(command, CFG))

    def test_nested(self) -> None:
        for command in (
            "bash -c 'git stash'",
            'eval "pkill x"',
            "bash /p/scripts/tab-run.sh x -- 'git stash'",
            "bash /p/scripts/tab-run.sh x -- herdr pane run p y",
            "echo $(git stash)",
            "git \\\npush --force origin b",
            "git \\\nadd -A",
            "bash <<EOF\npkill x\nEOF",
            "bash <<< 'pkill x'",
            "bash -o pipefail -c 'pkill x'",
        ):
            with self.subTest(command=command):
                self.assertIsNotNone(forbid.check(command, CFG))

    def test_every_key_has_message(self) -> None:
        for key in CASES:
            self.assertIn(key, forbid.DENY)

    def run_hook(
        self, payload: object, role: str | None
    ) -> subprocess.CompletedProcess[str]:
        env = {k: v for k, v in os.environ.items() if k != "DUTY_ROLE"}
        env["DUTY_PROJECT"] = self.root_dir
        env["DUTY_CONFIG_USER"] = str(Path(self.root_dir) / "no-user.toml")
        if role:
            env["DUTY_ROLE"] = role
        return subprocess.run(
            [sys.executable, "-I", str(HOOK)],
            input=payload if isinstance(payload, str) else json.dumps(payload),
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )

    def bash(self, command: str) -> dict[str, object]:
        return {"tool_name": "Bash", "tool_input": {"command": command}}

    def test_hook_deny_without_echo(self) -> None:
        secret = "hunter2"
        done = self.run_hook(self.bash(f"sshpass -p {secret} ssh host"), "worker")
        self.assertEqual(done.returncode, 0)
        out = json.loads(done.stdout)["hookSpecificOutput"]
        self.assertEqual(out["permissionDecision"], "deny")
        self.assertNotIn(secret, done.stdout)
        self.assertIn("rules.md", out["permissionDecisionReason"])
        self.assertNotIn("монорепозитори", out["permissionDecisionReason"])

    def test_hook_protected_text_from_config(self) -> None:
        done = self.run_hook(self.bash("git push origin stage"), "worker")
        reason = json.loads(done.stdout)["hookSpecificOutput"][
            "permissionDecisionReason"
        ]
        self.assertIn("dev, master, stage", reason)

    def test_hook_closes_on_broken_config(self) -> None:
        (Path(self.root_dir) / ".duty" / "local.toml").write_text(
            "[git\nprotected =", encoding="utf-8"
        )
        for command in ("git push origin stage", "cat ~/.config/example/jira-pat"):
            done = self.run_hook(self.bash(command), "worker")
            out = json.loads(done.stdout)["hookSpecificOutput"]
            self.assertEqual(out["permissionDecision"], "deny")
            self.assertIn(
                "конфигурация duty не читается", out["permissionDecisionReason"]
            )
            self.assertIn("local.toml", out["permissionDecisionReason"])

    def test_hook_wrong_type_keeps_defaults_and_reports_once(self) -> None:
        (Path(self.root_dir) / ".duty" / "duty.toml").write_text(
            'schema = 1\n[git]\nprotected = "stage"\n', encoding="utf-8"
        )
        done = self.run_hook(self.bash("git push origin main"), "worker")
        out = json.loads(done.stdout)["hookSpecificOutput"]
        self.assertEqual(out["permissionDecision"], "deny")
        self.assertEqual(done.stderr.count("git.protected"), 1)
        done = self.run_hook(self.bash("git push origin stage"), "worker")
        self.assertEqual(done.stdout, "")

    def test_hook_silent_outside_worker(self) -> None:
        for role in (None, "main"):
            done = self.run_hook(self.bash("git stash"), role)
            self.assertEqual((done.returncode, done.stdout), (0, ""))

    def test_hook_allows(self) -> None:
        done = self.run_hook(self.bash("git add a.py"), "worker")
        self.assertEqual((done.returncode, done.stdout), (0, ""))
        done = self.run_hook({"tool_name": "Read", "tool_input": {}}, "worker")
        self.assertEqual((done.returncode, done.stdout), (0, ""))

    def test_hook_survives_garbage(self) -> None:
        for payload in (
            "not json",
            "[]",
            {"tool_name": "Bash", "tool_input": {"command": 5}},
        ):
            done = self.run_hook(payload, "worker")
            self.assertEqual((done.returncode, done.stdout), (0, ""))


class HerdrInputTest(unittest.TestCase):
    """Запреты ввода herdr для воркера: send-варианты, input-guard, `--force`."""

    def test_denied_in_nested_contexts(self) -> None:
        for command, key in (
            ("cd x && herdr pane send-text p1 y", "herdr"),
            ("herdr pane send-text p1 y && echo ok", "herdr"),
            ("bash -c 'herdr pane send-keys p1 enter'", "herdr"),
            ("bash -c 'herdr agent send-keys w1:p1 enter'", "herdr"),
            ("eval 'herdr pane send_input p1 text'", "herdr"),
            ("echo $(herdr pane send-text p1 y)", "herdr"),
            ("echo `herdr pane send-keys p1 enter`", "herdr"),
            ("find . -exec herdr pane send-text p1 y \\;", "herdr"),
            ("printf '%s\\n' p1 | xargs herdr pane send-keys", "herdr"),
            (
                "bash /p/scripts/tab-run.sh x -- herdr pane send-text p1 y",
                "herdr",
            ),
            ("cd x && herdr pane input-guard status w1:p1", "herdr-input-guard"),
            ("bash -c 'herdr pane input-guard release w1:p1 q1'", "herdr-input-guard"),
            ("echo $(herdr pane input-guard clear w1:p1)", "herdr-input-guard"),
            (
                "find . -exec herdr pane input-guard acquire w1:p1 q1 \\;",
                "herdr-input-guard",
            ),
            ("cd x && herdr agent prompt w1:p1 --force 'текст'", "herdr-force"),
            ("bash -c 'herdr pane run p1 --force make'", "herdr-force"),
            ("echo $(herdr agent prompt w1:p1 --force=true 'текст')", "herdr-force"),
            ("find . -exec herdr pane send-text p1 --force y \\;", "herdr-force"),
            ("printf '%s\\n' p1 | xargs herdr pane send-keys --force", "herdr-force"),
        ):
            with self.subTest(command=command):
                self.assertEqual(forbid.check(command, CFG), key, command)

    def test_read_only_stays_allowed(self) -> None:
        for command in (
            "herdr agent get w1:p1",
            "herdr agent list",
            "herdr agent wait w1:p1",
            "herdr pane list",
            "herdr agent explain",
            "herdr pane read p1",
            "herdr workspace list",
            "herdr notification show x",
            "herdr agent prompt w1:p1 'текст'",
            "bash -c 'herdr agent get w1:p1'",
        ):
            with self.subTest(command=command):
                self.assertIsNone(forbid.check(command, CFG), command)

    def test_force_not_triggered_outside_input_forms(self) -> None:
        # другие команды herdr без --force не задеваются
        for command in (
            "herdr agent get w1:p1",
            "herdr pane list",
            "herdr agent prompt w1:p1 'текст'",
        ):
            with self.subTest(command=command):
                self.assertIsNone(forbid.check(command, CFG), command)
        # `--force` внутри строкового литерала — не флаг
        self.assertIsNone(
            forbid.check('herdr notification show "не используй --force"', CFG)
        )
        self.assertIsNone(
            forbid.check("herdr agent prompt w1:p1 'не используй --force'", CFG)
        )
        # принудительный push — прежнее правило git-force, не herdr
        self.assertEqual(forbid.check("git push --force origin b", CFG), "git-force")

    def test_switch_disables_new_denials(self) -> None:
        cfg = settings_for("schema = 1\n[forbid]\nherdr_direct = false\n")
        for command in (
            "herdr pane send-text p1 text",
            "herdr pane send-keys p1 enter",
            "herdr pane send_input p1 text",
            "herdr agent send-keys w1:p1 enter",
            "herdr pane input-guard acquire w1:p1 q1",
            "herdr agent prompt w1:p1 --force 'текст'",
            "herdr pane run p1 --force=true make",
        ):
            with self.subTest(command=command):
                self.assertIsNone(forbid.check(command, cfg), command)

    def test_deny_text_names_rule_without_command(self) -> None:
        secret = "hunter2"
        for key in ("herdr", "herdr-input-guard", "herdr-force"):
            with self.subTest(key=key):
                text = forbid.deny_text(key, CFG)
                self.assertNotIn("{", text)
                self.assertNotIn(secret, text)
        self.assertIn("input-guard", forbid.deny_text("herdr-input-guard", CFG))
        self.assertIn("--force", forbid.deny_text("herdr-force", CFG))
        done = forbid.check(f"herdr pane send-text p1 {secret}", CFG)
        self.assertEqual(done, "herdr")


class RmResultsTest(unittest.TestCase):
    """Ручной `rm -r` в paths.results при живом каталоге (live_reason) отвергается."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.results = base / "results"
        self.live = self.results / "live-task"
        self.idle = self.results / "idle-run"
        self.live.mkdir(parents=True)
        self.idle.mkdir()
        (self.live / "brief.md").write_text("# Задача\n", encoding="utf-8")
        (self.live / "state.md").write_text("Шаг: 2 — идёт\n", encoding="utf-8")
        self.outside = base / "elsewhere"
        self.outside.mkdir()
        self.cfg = forbid.Settings(results=str(self.results), cwd=str(base))

    def check(self, command: str) -> str | None:
        return forbid.check(command, self.cfg)

    def test_denied_while_live(self) -> None:
        for flags in ("-r", "-rf", "-fr", "-R", "-Rf", "-f -r", "--recursive", "-vrf"):
            with self.subTest(flags=flags):
                found = self.check(f"rm {flags} {self.live}")
                self.assertIsNotNone(found)
                assert found is not None
                self.assertTrue(found.startswith("rm-results|"), found)

    def test_denied_inside_live_task_and_by_relative_path(self) -> None:
        self.assertIsNotNone(self.check(f"rm -rf {self.live}/wt/x"))
        self.cfg.cwd = str(self.results)
        self.assertIsNotNone(self.check("rm -rf live-task"))
        self.assertIsNotNone(self.check("rm -rf live-*"))
        self.assertIsNotNone(self.check(f"sudo rm -rf {self.results}"))
        self.assertIsNotNone(self.check(f"bash -c 'rm -rf {self.live}'"))

    def test_cd_in_command_changes_base(self) -> None:
        base = self.results.parent
        self.assertIsNotNone(self.check("cd results && rm -rf live-task"))
        self.assertIsNotNone(self.check(f"pushd {self.results}; rm -rf live-task"))
        self.assertIsNotNone(
            self.check("cd results; cd live-task; rm -rf ../live-task")
        )
        self.assertIsNone(self.check("cd results && cd .. && rm -rf live-task"))
        self.assertIsNone(self.check(f"cd {self.outside} && rm -rf live-task"))
        self.assertIsNone(self.check("cd /tmp && rm -rf x"))
        self.assertIsNone(self.check("cd; rm -rf x"))
        self.assertIsNone(self.check(f"cd {base} && rm -rf elsewhere"))

    def test_cd_unknown_denies_relative_while_live(self) -> None:
        for command in (
            "cd $TARGET && rm -rf x",
            "cd $(pwd) && rm -rf x",
            "cd - && rm -rf x",
            "cd results; popd; rm -rf x",
            "pushd; rm -rf x",
        ):
            with self.subTest(command=command):
                found = self.check(command)
                assert found is not None
                self.assertTrue(found.startswith("rm-results|"), found)
        self.assertIsNone(self.check("cd $TARGET && rm -rf /tmp/duty-nonexistent-dir"))
        (self.live / "state.md").write_text("Шаг: завершено\n", encoding="utf-8")
        self.assertIsNone(self.check("cd $TARGET && rm -rf x"))

    def test_text_names_busy_and_cleanup(self) -> None:
        found = self.check(f"rm -rf {self.live}")
        assert found is not None
        text = forbid.deny_text(found, self.cfg)
        self.assertIn("live-task", text)
        self.assertIn("/duty:cleanup", text)

    def test_allowed_without_live(self) -> None:
        self.assertIsNone(self.check(f"rm -rf {self.idle}"))
        (self.live / "state.md").write_text("Шаг: завершено\n", encoding="utf-8")
        self.assertIsNone(self.check(f"rm -rf {self.live}"))

    def test_allowed_non_recursive_and_outside(self) -> None:
        self.assertIsNone(self.check(f"rm {self.live}/brief.md"))
        self.assertIsNone(self.check(f"rm -f {self.live}/state.md"))
        self.assertIsNone(self.check(f"rm -rf {self.outside}"))
        self.assertIsNone(self.check("rm -rf /tmp/duty-nonexistent-dir"))

    def test_off_without_results(self) -> None:
        self.cfg.results = ""
        self.assertIsNone(self.check(f"rm -rf {self.live}"))

    def test_find_delete_and_exec_rm_denied_while_live(self) -> None:
        for command in (
            f"find {self.live} -delete",
            f"find {self.live} -name '*.md' -delete",
            f"find {self.results} -mindepth 1 -delete",
            f"find {self.live} -type f -exec rm -f {{}} +",
            f"find {self.live} -type d -execdir rm -rf {{}} \\;",
            f"sudo find {self.live} -delete",
            f"bash -c 'find {self.live} -delete'",
        ):
            with self.subTest(command=command):
                found = self.check(command)
                assert found is not None
                self.assertTrue(found.startswith("rm-results|"), found)
        self.cfg.cwd = str(self.live)
        self.assertIsNotNone(self.check("find . -delete"))
        self.assertIsNotNone(self.check("find -delete"))

    def test_find_allowed_without_delete_or_outside_or_idle(self) -> None:
        self.assertIsNone(self.check(f"find {self.live} -name '*.md'"))
        self.assertIsNone(self.check(f"find {self.live} -exec cat {{}} +"))
        self.assertIsNone(self.check(f"find {self.outside} -delete"))
        self.assertIsNone(self.check(f"find {self.idle} -delete"))
        (self.live / "state.md").write_text("Шаг: завершено\n", encoding="utf-8")
        self.assertIsNone(self.check(f"find {self.live} -delete"))

    def test_xargs_rm_recursive_denied_while_live(self) -> None:
        for command in (
            f"find {self.idle} -name x | xargs rm -rf",
            f"ls {self.live} | xargs -I{{}} rm -r {{}}",
            "ls | xargs -0 -n 1 rm -rf --",
            "ls | xargs /bin/rm -R",
        ):
            with self.subTest(command=command):
                found = self.check(command)
                assert found is not None
                self.assertTrue(found.startswith("rm-results|"), found)

    def assert_denied(self, commands: list[str]) -> None:
        for command in commands:
            with self.subTest(command=command):
                found = self.check(command)
                assert found is not None, command
                self.assertTrue(found.startswith("rm-results|"), found)

    def test_xargs_rm_allowed_when_not_rm_or_idle(self) -> None:
        self.assertIsNone(self.check("ls | xargs echo rm -rf"))
        self.assertIsNone(self.check("ls | xargs --max-args 1 echo rm -rf"))
        self.assertIsNone(self.check("ls | xargs -n 1 env cat"))
        (self.live / "state.md").write_text("Шаг: завершено\n", encoding="utf-8")
        self.assertIsNone(self.check("ls | xargs rm -rf"))
        self.assertIsNone(self.check("ls | xargs rm -f"))

    def test_xargs_rm_without_recursive_denied_while_live(self) -> None:
        """Цели xargs неизвестны: любой rm под xargs удаляет, как find -exec rm."""
        self.assert_denied(
            [
                "ls | xargs rm -f",
                "ls | xargs rm",
                f"find {self.live} -type f | xargs rm -f",
                "ls | xargs unlink",
            ]
        )

    def test_xargs_long_and_clustered_value_flags(self) -> None:
        self.assert_denied(
            [
                "ls | xargs --max-args 1 rm -rf",
                "ls | xargs --max-args=1 rm -rf",
                "ls | xargs --delimiter '\\n' rm -rf",
                "ls | xargs --max-procs 4 rm -rf",
                "ls | xargs --arg-file list.txt rm -r",
                "xargs --arg-file=list.txt rm -r",
                "ls | xargs --max-chars 100 rm -rf",
                "ls | xargs --process-slot-var SLOT rm -rf",
                "ls | xargs --max-a 1 rm -rf",
                "ls | xargs -0n 1 rm -rf",
                "ls | xargs -n1 rm -rf",
                "ls | xargs -l rm -rf",
                "ls | xargs -i rm -rf {}",
                "ls | xargs -e rm -rf",
                "ls | xargs --replace rm -rf {}",
                "ls | xargs --replace={} rm -rf {}",
                "ls | xargs --eof rm -rf",
                "ls | xargs --max-lines rm -rf",
                "ls | xargs --max-lines=1 rm -rf",
                "ls | xargs --null -- rm -rf",
            ]
        )

    def test_xargs_shell_and_wrappers_denied_while_live(self) -> None:
        self.assert_denied(
            [
                "ls | xargs sh -c 'rm -rf \"$@\"' _",
                "ls | xargs bash -c 'rm -rf $0'",
                "ls | xargs -I{} zsh -c 'rm -rf {}'",
                "ls | xargs env rm -rf",
                "ls | xargs env -i rm -f",
                "ls | xargs sudo rm -r",
                "ls | xargs sudo -u root rm -r",
                "ls | xargs nice -n 5 rm -rf",
                "ls | xargs timeout 5 rm -rf",
                "ls | xargs command rm -rf",
                "ls | xargs busybox rm -rf",
                "ls | xargs xargs rm -f",
                "ls | xargs find -delete",
                "ls | xargs python3 -c 'import shutil,sys; shutil.rmtree(sys.argv[1])'",
                "ls | xargs $CMD",
            ]
        )

    def test_find_exec_shell_and_wrappers_denied_while_live(self) -> None:
        live = self.live
        self.assert_denied(
            [
                f"find {live} -exec sh -c 'rm -rf \"$1\"' _ {{}} \\;",
                f"find {live} -exec bash -c 'echo {{}}' \\;",
                f"find {live} -execdir zsh -c 'rm -f $0' {{}} \\;",
                f"find {live} -exec dash -c 'rm \"$1\"' _ {{}} +",
                f"find {live} -exec /bin/sh script.sh {{}} +",
                f"find {live} -exec env rm -rf {{}} +",
                f"find {live} -exec /usr/bin/env -i rm {{}} +",
                f"find {live} -exec env -S 'rm -rf' {{}} +",
                f"find {live} -exec sudo rm -rf {{}} +",
                f"find {live} -exec sudo -u root rm -rf {{}} +",
                f"find {live} -exec nice -n 5 rm {{}} +",
                f"find {live} -exec timeout 5 rm {{}} +",
                f"find {live} -exec command rm {{}} +",
                f"find {live} -exec busybox rm -rf {{}} +",
                f"find {live} -exec xargs rm \\;",
                f"find {live} -ok unlink {{}} \\;",
                f"find {live} -okdir rm {{}} \\;",
                f"find {live} -exec find {{}} -delete \\;",
                f"find {live} -exec perl -e 'unlink @ARGV' {{}} +",
                f"find {live} -exec python3 -c 'print(1)' {{}} +",
                f'find {live} -exec "$CMD" {{}} +',
                f"find {live} -name x -exec cat {{}} \\; -exec rm {{}} \\;",
                f"busybox rm -rf {live}",
                f"busybox find {live} -delete",
            ]
        )

    def test_review_bypasses_denied_while_live(self) -> None:
        """Обходы, найденные ревью: цель в теле -exec, команда со стандартного ввода,
        своя строка замены, шаблон в имени, иные удаляющие команды и интерпретаторы."""
        live, out = self.live, self.outside
        self.assert_denied(
            [
                f"find {out} -maxdepth 0 -exec rm -rf {live} \\;",
                f"find {out} -maxdepth 0 -exec rm -f {live}/brief.md \\;",
                f"find {out} -maxdepth 0 -exec sh -c 'rm -rf {live}' \\;",
                f"find {out} -maxdepth 0 -exec find {live} -delete \\;",
                f"find {live} -exec sh -c 'rm -f \"$1\"' + {{}} \\;",
                "echo rm -rf x | xargs env",
                "echo rm -rf x | xargs sudo",
                "echo rm -rf x | xargs nice",
                "ls | xargs env -S 'rm -rf'",
                f"echo rm | xargs -I% % -rf {live}",
                "ls | xargs --replace=% % -rf",
                "ls | xargs -i% % -rf",
                "ls | xargs /bin/r[m] -rf",
                "ls | xargs r? -rf",
                "ls | xargs shred -u",
                "ls | xargs rmdir",
                "ls | xargs truncate -s 0",
                "ls | xargs git rm -r",
                "ls | xargs git clean -fdx",
                "ls | xargs rsync --remove-source-files -a /dst",
                "ls | xargs rsync -a --delete /src",
                "ls | xargs awk 'BEGIN{system(\"rm -rf \" ARGV[1])}'",
                f"find {live} -exec shred -u {{}} +",
                "ls | xargs ruby3.2 -e 'x'",
                "ls | xargs node22 x.js",
                "ls | xargs nodejs x.js",
                "ls | xargs tclsh x",
                "ls | xargs uv run python x.py",
                "ls | xargs npx rimraf",
                "ls | xargs pypy3 x.py",
            ]
        )

    def test_xargs_read_only_shell_and_interpreter_allowed_while_live(self) -> None:
        """Тело `sh -c` без удаления, `bash -n` и `python3 -m <модуль проверки>`
        под xargs и find -exec ничего не удаляют (п. 1)."""
        live = self.live
        for command in [
            "git ls-files | xargs -n1 bash -n --",
            "git ls-files '*.sh' | xargs -n1 sh -n --",
            "ls | xargs -I{} dash -n -- {}",
            "ls | xargs -n1 bash -nv --",
            "ls | xargs python3 -m ruff check --",
            "ls | xargs python3 -I -m ruff check --select E --",
            "ls | xargs python3.14 -m ruff format --check --",
            "ls | xargs python3 -m py_compile --",
            "ls | xargs python3 -m mypy --strict --",
            "ls | xargs -I{} python3 -m mypy -- {}",
            "ls | xargs bash -c -e 'wc -l \"$1\"' _",
            "xargs sh -c 'echo $1' _",
            "ls | xargs dash -c 'echo $1' _",
            "ls | xargs bash -euo pipefail -c 'wc -l \"$1\" | head -1' _",
            "ls | xargs -n1 bash -c 'grep -c x \"$@\" || true' _",
            'ls | xargs sh -c \'test -s "$1" && cat "$1"\' _',
            'ls | xargs sh -c \'[ -s "$1" ] && wc -l "$1"\' _',
            f"find {live} -name '*.sh' -exec bash -n -- {{}} +",
            f"find {live} -name '*.py' -exec python3 -I -m py_compile {{}} +",
            "ls | xargs sh -c 'for f; do head -1 \"$f\" 2>/dev/null; done' _",
            f"find {live} -exec sh -c 'wc -c \"$1\"' _ {{}} \\;",
        ]:
            with self.subTest(command=command):
                self.assertIsNone(self.check(command))

    def test_xargs_shell_body_deleting_or_unparsed_denied_while_live(self) -> None:
        """Удаление в теле `-c`, тело или команда из данных, неизвестные ключи,
        интерпретатор без перечня проверок — по-прежнему отказ (fail-closed)."""
        self.assert_denied(
            [
                "ls | xargs bash -c 'rm -rf \"$1\"' _",
                "ls | xargs sh -c 'rm \"$1\"' _",
                'ls | xargs sh -c "$(cat body.sh)"',
                "ls | xargs sh -c `cat body.sh`",
                'ls | xargs sh -c "$BODY"',
                "ls | xargs sh -c",
                "ls | xargs bash",
                "ls | xargs bash script.sh",
                "ls | xargs sh -c 'eval \"$1\"' _",
                "ls | xargs sh -c '. \"$1\"' _",
                "ls | xargs bash -c 'source \"$1\"' _",
                "ls | xargs sh -c '\"$1\" -rf x' _",
                "ls | xargs sh -c 'exec \"$@\"' _",
                "ls | xargs -I{} sh -c 'echo {}'",
                "ls | xargs -I% bash -c 'test -d % && echo ok'",
                "ls | xargs sh -c 'echo $(rm -rf \"$1\")' _",
                "ls | xargs sh -c 'echo `unlink \"$1\"`' _",
                'ls | xargs sh -c \'printf "%s\\n" "$1" | xargs rm\' _',
                "ls | xargs sh -c 'bash -c \"$1\"' _",
                "ls | xargs sh -c 'sh \"$1\"' _",
                "ls | xargs sh -c 'for f; do rm -r \"$f\"; done' _",
                "ls | xargs sh -c 'find \"$1\" -delete' _",
                "ls | xargs sh -c 'python3 -c \"print(1)\"' _",
                "ls | xargs bash -O extglob -c 'echo $1' _",
                "ls | xargs bash --rcfile x -c 'echo $1' _",
                "ls | xargs fish -c 'echo $argv'",
                "ls | xargs tcsh -n",
                "ls | xargs python3 -m pytest",
                "ls | xargs python3 -m ruff clean",
                "ls | xargs python3 -m ruff check --fix",
                "ls | xargs python3 -m ruff format",
                "ls | xargs python3 -m",
                "ls | xargs python3 x.py",
                "ls | xargs python3 -X dev -c 'pass'",
                "ls | xargs python3 -m shutil",
                "ls | xargs sh -c '{rm,-rf,x}'",
                "ls | xargs sh -c 'env -S \"rm -rf x\"'",
                "ls | xargs sh -c 'echo $(($1))' _",
                "ls | xargs bash -c 'a[$1]=x' _",
                "ls | xargs bash -c 'printf -v \"$1\" x' _",
                "ls | xargs bash -c 'echo \"${x:$1}\"' _",
                "ls | xargs sh -c 'trap \"rm -rf $1\" EXIT' _",
                "ls | xargs sh -c 'PATH=\"$1\" ls' _",
                "ls | xargs env BASH_ENV=f bash -n --",
                # без «--» строка ввода +n снимает -n (решение координатора)
                "git ls-files | xargs bash -n",
                "ls | xargs -n1 sh -n",
                "ls | xargs bash -nv",
                f"find {self.live} -name '*.sh' -exec bash -n {{}} +",
                "ls | xargs bash -n +n --",
                "ls | xargs zsh -c 'echo $1' _",
                'ls | xargs bash -c "echo $X"',
                # находки ревью: тело -c — перечень команд чтения
                'ls | xargs bash -c \'function f { rm -rf "$1"; }; f "$1"\' _',
                "ls | xargs bash -c 'coproc C { rm -rf \"$1\"; }' _",
                "ls | xargs bash -c 'time -p rm -rf \"$1\"' _",
                "ls | xargs sh -c 'cat <<E\n$(rm -rf \"$1\")\nE' _",
                "ls | xargs bash -n +n -c 'rm -rf \"$1\"' _",
                "ls | xargs bash -n +o noexec -c 'rm -rf \"$1\"' _",
                "ls | xargs bash -c 'echo \"${!1}\"' _",
                "ls | xargs bash -c 'echo \"${1@P}\"' _",
                "ls | xargs bash -c 'declare -i n; n=$1' _",
                "ls | xargs bash -c 'RANDOM=$1' _",
                "ls | xargs bash -xc 'PS4=$1; true' _",
                "ls | xargs bash -c 'hash -p \"$1\" ls; ls' _",
                "ls | xargs bash -c 'enable -f \"$1\" x' _",
                "ls | xargs bash -c 'wait -n -p \"$1\"' _",
                "ls | xargs env -S 'rm -rf x' bash -n --",
                "ls | xargs env -S 'rm -rf x' python3 -m mypy",
                "ls | xargs env -S 'rm -rf' cat",
                "ls | xargs python3 -m ruff check -o out.txt",
                "ls | xargs python3 -m ruff check --output-file out.txt",
                "ls | xargs python3 -m ruff check --add-noqa",
                "ls | xargs python3 -m mypy --junit-xml out.xml",
                "ls | xargs bash -c ': >\"$1\"' _",
                "ls | xargs bash -c 'printf x >\"$1\"' _",
                "ls | xargs sh -c 'strace -f rm -rf \"$1\"' _",
                "ls | xargs sh -c 'flock /tmp/l rm -rf \"$1\"' _",
                "ls | xargs sh -c 'echo \"$1\" | tee x' _",
                f"find {self.live} -execdir python3 -m py_compile {{}} +",
            ]
        )

    def test_xargs_command_checked_as_command(self) -> None:
        """Команда xargs проверяется всеми запретами, как тело -exec find."""
        (self.live / "state.md").write_text("Шаг: завершено\n", encoding="utf-8")
        self.assertEqual(self.check("ls | xargs git stash"), "git-stash")
        self.assertEqual(
            self.check("ls | xargs sh -c 'git push --force origin x'"), "git-force"
        )
        self.assertEqual(self.check("ls | xargs -n1 sh -c 'pkill x'"), "kill")

    def test_final_review_findings(self) -> None:
        """Итоговое ревью пакета: тело `-c` после ключей, слитный
        `printf -vИМЯ`, окружение перед find и xargs, ключи из ввода python -m."""
        live = self.live
        self.assert_denied(
            [
                # п. 2: слитный -vИМЯ вычисляет индекс с подстановкой
                "ls | xargs bash -c \"printf '-va[\\$(rm -rf r)]' %s 1\" _",
                # п. 3: присваивания и env перед find и xargs
                f"BASH_ENV=./x.sh find {live} -exec bash -c 'cat \"$1\"' _ {{}} \\;",
                "ls | PYTHONPATH=. xargs python3 -m mypy --",
                "ls | env BASH_ENV=./x.sh xargs -n1 bash -n --",
                "export BASH_ENV=./x.sh; ls | xargs -n1 bash -n --",
                # п. 4: строки ввода встают ключами модуля
                "ls | xargs python3 -m mypy",
                "ls | xargs python3 -m ruff check",
                "ls | xargs -I{} python3 -m mypy {}",
                "ls | xargs -I{} python3 -m mypy {} --",
            ]
        )

    def test_shell_body_after_flags_checked(self) -> None:
        """П. 1: тело `-c` — первый операнд после всех ключей, как у bash."""
        (self.live / "state.md").write_text("Шаг: завершено\n", encoding="utf-8")
        self.assertEqual(
            self.check("bash -c -x 'git push --force origin main'"), "git-force"
        )
        self.assertEqual(
            self.check("ls | xargs sh -c -e 'git push --force origin main' _"),
            "git-force",
        )
        self.assertEqual(
            forbid.check(f"find . -exec sh -c -e 'cat {SECRET_ENV}' \\;", CFG),
            "secret-file",
        )

    def test_shell_hint_only_for_shell(self) -> None:
        """П. 5: совет про `-n --` — только в отказе на оболочку."""
        shell = self.check("ls | xargs bash -n")
        plain = self.check("ls | xargs rm -f")
        assert shell is not None and plain is not None
        self.assertIn("bash -n --", forbid.deny_text(shell, self.cfg))
        self.assertNotIn("bash -n --", forbid.deny_text(plain, self.cfg))

    def test_find_exec_body_checked_as_command(self) -> None:
        self.assertEqual(self.check(f"find {self.outside} -exec pkill x \\;"), "kill")
        self.assertEqual(
            self.check(f"find {self.outside} -exec sh -c 'pkill x' \\;"), "kill"
        )

    def test_find_exec_allowed_outside_or_harmless(self) -> None:
        live = self.live
        self.assertIsNone(self.check(f"find {live} -exec env cat {{}} +"))
        self.assertIsNone(self.check(f"find {live} -exec sudo grep -l x {{}} +"))
        self.assertIsNone(self.check(f"find {live} -exec ls -l {{}} \\;"))
        self.assertIsNone(
            self.check(f"find {self.outside} -exec sh -c 'rm $1' _ {{}} \\;")
        )
        self.assertIsNone(self.check(f"find {self.idle} -exec env rm -rf {{}} +"))
        self.assertIsNone(self.check(f"find {live} -name rm -print"))

    def test_open_paths_only_for_targets_inside_results(self) -> None:
        lib = forbid._dutylib()
        calls: list[int] = []
        real = lib.open_paths

        def counting() -> object:
            calls.append(1)
            return real()

        lib.open_paths = counting
        self.addCleanup(setattr, lib, "open_paths", real)
        self.assertIsNone(self.check(f"rm -rf {self.outside}"))
        self.assertIsNone(self.check("rm -rf /tmp/duty-nonexistent-dir"))
        self.assertIsNone(self.check(f"find {self.outside} -delete"))
        self.assertEqual(calls, [])
        self.assertIsNotNone(self.check(f"rm -rf {self.live}"))
        self.assertEqual(calls, [1])

    def test_env_setters_read_printf_v_mapfile_readarray(self) -> None:
        """duty-merge п. 5: `read`, `printf -v`, `mapfile`, `readarray` задают
        переменную (BASH_ENV) для следующих команд, как `export`."""
        tail = "ls | xargs bash -n -- x"
        self.assertIsNone(self.check(tail))
        for setter in (
            "read BASH_ENV",
            "printf -v BASH_ENV x",
            "printf -vBASH_ENV x",
            "mapfile BASH_ENV",
            "readarray BASH_ENV",
            "export BASH_ENV=x",
        ):
            with self.subTest(setter=setter):
                found = self.check(f"{setter}; {tail}")
                assert found is not None
                self.assertTrue(found.startswith("rm-results|"), found)
        # обычный printf окружения не меняет
        self.assertIsNone(self.check(f"printf '%s' x; {tail}"))

    def test_py_write_flag_exact_name(self) -> None:
        """duty-merge п. 6: имя ключа сравнивается целиком; ключи кеша mypy — запись."""
        for ok in (
            "--output-format=json",
            "--output-format json",
            "--select",
            "--strict",
            "--config-file=x",
        ):
            with self.subTest(flag=ok):
                self.assertFalse(forbid.py_write_flag(ok))
        for bad in (
            "-o",
            "-ofile",
            "--output",
            "--output=x",
            "--output-file",
            "--output-file=x",
            "--sqlite-cache",
            "--incremental",
            "--cache-dir=x",
            "--cache-dir",
            "--fix",
            "--fix-only",
            "--html-report",
            "--cache-d=x",
            "-w",
        ):
            with self.subTest(flag=bad):
                self.assertTrue(forbid.py_write_flag(bad))
        self.assertIsNone(
            self.check("ls | xargs python3 -m ruff check --output-format=json --")
        )
        for command in (
            "ls | xargs python3 -m mypy --sqlite-cache --",
            "ls | xargs python3 -m mypy --incremental --",
            "ls | xargs python3 -m ruff check --output-file=x --",
        ):
            with self.subTest(command=command):
                self.assertIsNotNone(self.check(command))

    def test_xargs_parsed_once(self) -> None:
        """duty-merge п. 7: хвост xargs разбирается один раз на команду."""
        calls: list[int] = []
        real = forbid.xargs_command

        def counting(args: list["forbid.Word"]) -> object:
            calls.append(1)
            return real(args)

        forbid.xargs_command = counting
        self.addCleanup(setattr, forbid, "xargs_command", real)
        self.assertIsNone(self.check("ls | xargs echo hi"))
        self.assertEqual(len(calls), 1)
        calls.clear()
        self.assertIsNotNone(self.check("ls | xargs rm -rf x"))
        self.assertEqual(len(calls), 1)

    def test_test_bracket_subscript_substitution_denied(self) -> None:
        """duty-merge п. 7: литерал `имя[$(cmd)]` там, где bash трактует аргумент как
        имя переменной или арифметику, исполняет cmd; строковые сравнения — нет."""
        for command in (
            f"[ -v 'x[$(rm -rf {self.live})]' ]",
            f"test -v 'x[$(rm -rf {self.live})]'",
            f"[ 'a[$(rm -rf {self.live})]' -eq 1 ]",
            "[ 1 -lt 'a[`id`]' ]",
            "[[ -v 'x[$(id)]' ]]",
            "printf -v 'a[$(pkill foo)]' %s 1",
            "printf -v'a[$(id)]' %s 1",
            "read -r 'a[$(pkill foo)]' <<< x",
            "mapfile 'a[$(id)]' < /dev/null",
            "readarray -t 'a[$(id)]' < /dev/null",
            "unset 'a[$(id)]'",
            "declare 'a[$(id)]=1'",
            "typeset 'a[$(id)]=1'",
            "local 'a[$(id)]=1'",
            "export 'a[$(id)]=1'",
            "readonly 'a[$(id)]=1'",
            "let 'x=a[$(id)]'",
            "wait -p 'a[$(id)]'",
        ):
            with self.subTest(command=command):
                self.assertEqual(self.check(command), "test-eval")
        for command in (
            "[ -f x ]",
            '[ -n "$(date)" ]',
            "test -d 'a[1]'",
            "[ a = b ]",
            "[ \"$x\" = 'a[$(b)]' ]",
            "[ \"$x\" != 'a[$(b)]' ]",
            "[ -n 'a[$(b)]' ]",
            "[ -z 'a[$(b)]' ]",
            "[ \"$x\" == 'a[$(b)]' ]",
            "printf '%s\\n' 'a[$(b)]'",
            "read -r x",
            "declare -i n=1",
            "unset x",
        ):
            with self.subTest(command=command):
                self.assertIsNone(self.check(command))

    def test_py_write_flag_ambiguous_prefix_of_read_only_key(self) -> None:
        """Сокращение, подходящее и к ключу только для чтения, не ключ записи."""
        self.assertFalse(forbid.py_write_flag("--output-f"))
        self.assertFalse(forbid.py_write_flag("--output-form=json"))
        self.assertTrue(forbid.py_write_flag("--output-file=x"))
        self.assertTrue(forbid.py_write_flag("--cache-d=x"))


class ConfigTest(unittest.TestCase):
    def test_defaults_without_config(self) -> None:
        cfg = settings_for(None)
        self.assertEqual(forbid.check("git push origin main", cfg), "git-protected")
        self.assertIsNone(forbid.check("git push origin stage", cfg))
        self.assertIsNone(forbid.check("cat ~/.config/example/x.env", cfg))
        # остальные secret-* действуют без каталогов
        self.assertEqual(forbid.check("printenv", cfg), "secret-env")

    def test_add_all_and_stash_switches(self) -> None:
        cfg = settings_for(
            "schema = 1\n[git]\nforbid_add_all = false\nforbid_stash = false\n"
        )
        self.assertIsNone(forbid.check("git add -A", cfg))
        self.assertIsNone(forbid.check("git stash", cfg))
        self.assertEqual(forbid.check("git add -A", CFG), "git-add")

    def test_network_and_herdr_switches(self) -> None:
        cfg = settings_for(
            "schema = 1\n[forbid]\nnetwork = false\nherdr_direct = false\n"
        )
        self.assertIsNone(forbid.check("nmcli connection up x", cfg))
        self.assertIsNone(forbid.check("herdr pane run p x", cfg))
        self.assertEqual(forbid.check("nmcli connection up x", CFG), "network")

    def test_network_keys_extend_builtin_list(self) -> None:
        tmp, root = make_root("schema = 1\n")
        user = root / "user.toml"
        user.write_text(
            "[forbid]\n"
            'network_commands = ["vpn-switch"]\n'
            'network_units = ["wg-quick@"]\n'
            'network_reads = ["wg show wg0 endpoints", "vpn-switch --count"]\n',
            encoding="utf-8",
        )
        saved = {k: os.environ.get(k) for k in ("DUTY_PROJECT", "DUTY_CONFIG_USER")}
        os.environ["DUTY_PROJECT"] = str(root)
        os.environ["DUTY_CONFIG_USER"] = str(user)
        try:
            cfg = forbid.load_settings(str(root))
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
            tmp.cleanup()
        self.assertEqual(forbid.check("sudo -n vpn-switch", cfg), "network")
        self.assertEqual(forbid.check("vpn-switch --force", cfg), "network")
        self.assertEqual(forbid.check("systemctl restart wg-quick@wg0", cfg), "network")
        self.assertEqual(forbid.check("wg show wg0", cfg), "network")
        self.assertIsNone(forbid.check("sudo -n wg show wg0 endpoints", cfg))
        self.assertIsNone(forbid.check("vpn-switch --count", cfg))
        self.assertIsNone(forbid.check("systemctl status wg-quick@wg0", cfg))
        self.assertIsNone(forbid.check("grep -rn vpn-switch docs/", cfg))
        text = forbid.deny_text("network", cfg)
        self.assertIn("vpn-switch", text)
        self.assertIn("wg show wg0 endpoints", text)
        self.assertNotIn("{", text)
        # без пользовательского слоя ключей нет, команда не запрещена
        self.assertIsNone(forbid.check("vpn-switch", CFG))

    def _load_layers(self, user_toml: str, project_toml: str) -> "forbid.Settings":
        tmp, root = make_root(project_toml)
        user = root / "user.toml"
        user.write_text(user_toml, encoding="utf-8")
        saved = {k: os.environ.get(k) for k in ("DUTY_PROJECT", "DUTY_CONFIG_USER")}
        os.environ["DUTY_PROJECT"] = str(root)
        os.environ["DUTY_CONFIG_USER"] = str(user)
        try:
            return forbid.load_settings(str(root))
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
            tmp.cleanup()

    def test_project_layer_cannot_override_network_keys(self) -> None:
        cfg = self._load_layers(
            '[forbid]\nnetwork_commands = ["vpn-switch"]\n'
            'network_units = ["wg-quick@"]\n'
            'network_reads = ["wg show wg0 endpoints"]\n',
            'schema = 1\n[forbid]\nnetwork_commands = ["x"]\n'
            'network_units = ["x"]\nnetwork_reads = ["vpn-switch"]\n',
        )
        self.assertEqual(forbid.check("vpn-switch", cfg), "network")
        self.assertEqual(forbid.check("systemctl restart wg-quick@wg0", cfg), "network")
        self.assertIsNone(forbid.check("wg show wg0 endpoints", cfg))
        self.assertEqual(cfg.network_commands, {"vpn-switch"})

    def test_network_units_and_reads_parsing(self) -> None:
        cfg = self._load_layers(
            '[forbid]\nnetwork_units = ["wg-quick@"]\n'
            'network_reads = ["wg show wg0 endpoints"]\n',
            "schema = 1\n",
        )
        for denied in (
            "systemctl -n status restart wg-quick@wg0",
            "sudo -A -p 'туннель' systemctl restart wg-quick@wg0",
            "wg show wg0 endpoints extra",
        ):
            self.assertEqual(forbid.check(denied, cfg), "network", denied)
        for allowed in (
            "systemctl -n 50 status wg-quick@wg0",
            "systemctl -o cat --lines 5 status wg-quick@wg0",
            "systemctl --no-pager status wg-quick@wg0",
        ):
            self.assertIsNone(forbid.check(allowed, cfg), allowed)

    def test_project_rule(self) -> None:
        cfg = settings_for(
            'schema = 1\n[[forbid.rules]]\nwords = ["instances-down", "all"]\n'
            'reason = "снимать только своими номерами"\n'
        )
        found = forbid.check("just dev-stand::instances-down all", cfg)
        self.assertEqual(found, "rule-0")
        assert found
        text = forbid.deny_text(found, cfg)
        self.assertIn("снимать только своими номерами", text)
        self.assertIn("[[forbid.rules]]", text)
        self.assertIsNone(forbid.check("just dev-stand::instances-down 3", cfg))
        self.assertEqual(forbid.check("bash -c 'instances-down all'", cfg), "rule-0")

    def test_second_secret_dir(self) -> None:
        cfg = settings_for(
            'schema = 1\n[secrets]\ndirs = ["~/.config/example", "/etc/secrets"]\n'
        )
        self.assertEqual(forbid.check("cat /etc/secrets/db.env", cfg), "secret-file")
        self.assertEqual(forbid.check("cat ~/.config/example/x", cfg), "secret-file")
        self.assertIsNone(forbid.check("cat /var/etc/secretsx/db.env", cfg))
        self.assertIsNone(forbid.check("grep -c x /etc/secrets/db.env", cfg))

    def test_home_dir_forms(self) -> None:
        cfg = settings_for('schema = 1\n[secrets]\ndirs = ["~/vault"]\n')
        for path in (
            "~/vault/a",
            "$HOME/vault/a",
            "${HOME}/vault/a",
            os.path.expanduser("~/vault/a"),
        ):
            with self.subTest(path=path):
                self.assertEqual(forbid.check(f"cat {path}", cfg), "secret-file")

    def test_broken_config_is_unreadable(self) -> None:
        tmp, root = make_root("schema = [broken")
        self.addCleanup(tmp.cleanup)
        saved = os.environ.get("DUTY_PROJECT")
        os.environ["DUTY_PROJECT"] = str(root)
        try:
            with self.assertRaises(forbid.ConfigUnreadable):
                forbid.load_settings(str(root))
        finally:
            if saved is None:
                os.environ.pop("DUTY_PROJECT", None)
            else:
                os.environ["DUTY_PROJECT"] = saved


if __name__ == "__main__":
    unittest.main()
