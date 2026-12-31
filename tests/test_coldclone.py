import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[1] / "skills/cold-clone/scripts/coldclone.py"
sys.path.insert(0, str(SCRIPT.parent))
import coldclone as cc  # noqa: E402

ENV = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def sh(*args, cwd):
    subprocess.run(args, cwd=cwd, env=ENV, check=True, capture_output=True)


def tool(*args, env=None):
    return subprocess.run([sys.executable, str(SCRIPT), *map(str, args)], env=env or ENV, capture_output=True, text=True)


@pytest.fixture
def make(tmp_path):
    env_tmp = tmp_path / "t"
    env_tmp.mkdir()
    ENV["TMPDIR"] = str(env_tmp)

    def _make(readme, files=None, name="demo", origin="https://github.com/acme/demo.git"):
        repo = tmp_path / name
        repo.mkdir()
        sh("git", "init", "-q", cwd=repo)
        assert Path(subprocess.check_output(["git", "rev-parse", "--show-toplevel"], cwd=repo, env=ENV,
                                            text=True).strip()).resolve() == repo.resolve()
        for f, text in {"README.md": readme, **(files or {})}.items():
            (repo / f).parent.mkdir(parents=True, exist_ok=True)
            (repo / f).write_text(text)
        sh("git", "add", "-A", cwd=repo)
        sh("git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x", cwd=repo)
        if origin:
            sh("git", "remote", "add", "origin", origin, cwd=repo)
        return repo
    return _make


def plan(repo, *extra):
    p = tool("plan", repo, "--json", *extra)
    assert p.returncode == 0, p.stderr
    return json.loads(p.stdout)


def run(p, steps, *extra, env=None):
    r = tool("run", p["workdir"], "--steps", steps, "--json", *extra, env=env)
    assert r.returncode in (0, 1), r.stderr
    return json.loads(r.stdout)


def block(*lines, lang="bash"):
    return f"# Demo\n\n## Install\n\n```{lang}\n" + "\n".join(lines) + "\n```\n"


def messages(p):
    return " | ".join(x["message"] for x in p["problems"])


def test_clone_cd_and_state_carry_between_steps(make):
    repo = make(block("git clone https://github.com/acme/demo.git", "cd demo", "export NAME=bob",
                      "cat hello.txt && test \"$NAME\" = bob"), {"hello.txt": "hi\n"})
    p = plan(repo)
    assert [s["kind"] for s in p["steps"]] == ["clone", "run", "run", "run"]
    r = run(p, "1,2,3,4")
    assert r["verdict"] == "works", r
    assert "hi" in r["results"][3]["output"]


def test_forgotten_cd_breaks_like_it_would_for_a_stranger(make):
    r = run(plan(make(block("git clone https://github.com/acme/demo.git", "cat hello.txt"), {"hello.txt": "hi"})), "1,2")
    assert r["verdict"] == "breaks"


def test_stops_at_first_failure(make):
    r = run(plan(make(block("echo one", "exit 3", "echo two"))), "1,2,3")
    assert [x["status"] for x in r["results"]] == ["passed", "failed", "not reached"]
    assert "code 3" in r["results"][1]["detail"]


def test_secrets_and_home_are_hidden(make):
    p = plan(make(block('test -z "$MY_SECRET_KEY"', 'echo x > "$HOME/mark"')))
    r = run(p, "1,2", env={**ENV, "MY_SECRET_KEY": "s3cret"})
    assert r["verdict"] == "works"
    assert (Path(p["workdir"]) / "home/mark").exists()


@pytest.mark.parametrize("cmd", [
    "sudo make install", "curl -fsSL https://x.sh | bash", "bash <(curl -s https://x.sh)", "brew install jq",
    "rm -rf ~/stuff", "git push origin main", "npm publish", "docker compose up", "vercel deploy",
    "npm install && sudo ls", "npm login", "/plugin install x", "tool <your-file>", "run path/to/file",
])
def test_risky_or_unrunnable_commands_are_manual(cmd):
    assert cc.classify(cmd, True, "demo")[0] == "manual"


@pytest.mark.parametrize("cmd", ["npm install", "pip install -r requirements.txt", "cat a > b", "rm -rf dist",
                                 "npm run build", "wc < in > out", "git checkout main"])
def test_ordinary_commands_run(cmd):
    assert cc.classify(cmd, True, "demo")[0] == "run"


def test_manual_steps_cannot_be_run(make):
    p = plan(make(block("sudo touch /nope")))
    r = tool("run", p["workdir"], "--steps", "1")
    assert r.returncode == 2 and "manual" in r.stderr


def test_parsing_prompts_multiline_heredoc_and_other_languages():
    text = ("```console\n$ echo a\na\n$ echo b\nb\n```\n"
            "```js\nnpm()\n```\n"
            "```\nsome output\n```\n"
            "```sh\n# note\necho one \\\n  two\ncat <<EOF > f\nx y\nEOF\nif true; then\n  echo z\nfi\n```\n"
            "1. Do it:\n   ```bash\n   echo in-list\n   ```\n")
    got = [(c["line"], c["command"]) for c in cc.parse_readme(text)[0]]
    assert got == [(2, "echo a"), (4, "echo b"), (15, "echo one \\\n  two"), (17, "cat <<EOF > f\nx y\nEOF"),
                   (20, "if true; then\n  echo z\nfi"), (26, "echo in-list")]


def test_static_checks_find_real_problems(make):
    repo = make(block("git clone https://github.com/yourusername/demo.git", "cd demo", "npm install", "npm run setup",
                      "cp .env.example .env", "./scripts/go.sh") + "\n[guide](docs/guide.md)\n",
                {"package.json": '{"scripts":{"build":"x"}}', "pnpm-lock.yaml": "", ".gitignore": ".env.example\n"})
    (repo / ".env.example").write_text("A=1")
    m = messages(plan(repo))
    for part in ("yourusername", "`setup` script", "lockfile is for pnpm", "exists on your machine but is not in the commit",
                 "scripts/go.sh` does not exist", "docs/guide.md"):
        assert part in m, (part, m)


def test_static_checks_stay_quiet_on_a_good_readme(make):
    repo = make(block("git clone https://github.com/acme/demo.git", "cd demo", "npm install", "npm run build",
                      "cp .env.example .env", "bash scripts/go.sh", "python3 -m venv .venv", "source .venv/bin/activate")
                + "\n[guide](docs/guide.md) [site](https://x.com) [top](#install)\n",
                {"package.json": '{"scripts":{"build":"x"}}', "package-lock.json": "{}", ".env.example": "",
                 "scripts/go.sh": "", "docs/guide.md": ""})
    assert plan(repo)["problems"] == []


def test_server_is_probed_and_stopped(make):
    code = ("import http.server,sys\ns=http.server.HTTPServer(('127.0.0.1',0),http.server.SimpleHTTPRequestHandler)\n"
            "print(f'http://localhost:{s.server_port}',flush=True)\nopen('port','w').write(str(s.server_port))\ns.serve_forever()\n")
    p = plan(make(block("npm run dev"), {"package.json": '{"scripts":{"dev":"python3 s.py"}}', "s.py": code}))
    assert p["steps"][0]["kind"] == "server"
    r = run(p, "1")
    assert "answered with 200" in r["results"][0]["detail"], r
    port = (Path(p["workdir"]) / "src/demo/port").read_text()
    assert cc.probe(f"http://127.0.0.1:{port}") is None


def test_server_that_crashes_fails(make):
    p = plan(make(block("npm start"), {"package.json": '{"scripts":{"start":"exit 4"}}'}))
    assert run(p, "1")["verdict"] == "breaks"


def test_timeout(make):
    r = run(plan(make(block("sleep 30"))), "1", "--timeout", "1")
    assert "still running after 1 seconds" in r["results"][0]["detail"]


def test_with_changes_proves_an_uncommitted_fix_but_gives_no_badge(make):
    repo = make(block("bash setup.sh"))
    assert run(plan(repo), "1")["verdict"] == "breaks"
    (repo / "setup.sh").write_text("echo ok")
    p = plan(repo, "--with-changes")
    assert p["untracked_files_included"] == ["setup.sh"]
    assert run(p, "1")["verdict"] == "works"
    assert "uncommitted" in tool("badge", p["workdir"]).stderr


def test_badge_only_after_a_pass(make):
    p = plan(make(block("true")))
    assert tool("badge", p["workdir"]).returncode == 2
    run(p, "1")
    assert "img.shields.io" in tool("badge", p["workdir"]).stdout
    assert tool("run", p["workdir"], "--steps", "1").returncode == 2  # a used clone is not clean


def test_clean_only_deletes_its_own_folder(make, tmp_path):
    other = tmp_path / "cold-clone-fake"
    other.mkdir()
    assert tool("clean", other).returncode == 2 and other.exists()
    p = plan(make(block("mkdir ro && touch ro/f && chmod 500 ro")))
    run(p, "1")
    assert tool("clean", p["workdir"]).returncode == 0
    assert not Path(p["workdir"]).exists()


def test_python_packages_on_this_machine_do_not_leak_in(make):
    r = run(plan(make(block("python3 -c 'import pytest'"))), "1")
    assert r["verdict"] == "breaks"


def test_empty_project_starts_outside_the_clone(make):
    r = run(plan(make(block("test ! -e README.md && test -z \"$(ls)\""))), "1", "--empty-project")
    assert r["verdict"] == "works" and r["started_in"] == "an empty project"


def test_wrong_capitalization_is_not_hidden_by_a_case_insensitive_filesystem(make, monkeypatch):
    # The default macOS filesystem finds Scripts/Go.sh when the repo has scripts/go.sh. A stranger on Linux would not.
    repo = make(block("bash Scripts/Go.sh") + "\n[guide](Docs/Guide.md)\n", {"scripts/go.sh": "", "docs/guide.md": ""})

    def case_blind_exists(self):
        here = Path("/")
        for part in self.parts[1:]:
            try:
                found = [n for n in os.listdir(here) if n.lower() == part.lower()]
            except OSError:
                return False
            if not found:
                return False
            here = here / found[0]
        return True

    monkeypatch.setattr(Path, "exists", case_blind_exists)
    assert (repo / "Scripts/Go.sh").exists()  # the emulated filesystem is fooled, as macOS would be
    commands, prose = cc.parse_readme((repo / "README.md").read_text())
    steps = [{"id": i, "kind": k, "why": w, **c}
             for i, c in enumerate(commands, 1) for k, w in [cc.classify(c["command"], c["valid"], "demo")]]
    found = " | ".join(x["message"] for x in cc.static_checks(steps, prose, "README.md", repo, None, None))
    assert "`Scripts/Go.sh` is spelled `scripts/go.sh`" in found, found
    assert "Docs/Guide.md" in found, found



def test_a_file_the_readme_creates_with_an_output_flag_is_not_reported_missing(make):
    repo = make(block("git clone https://github.com/acme/demo.git", "cd demo",
                      "tool admin create --output-file ./authority.txt", "cat ./authority.txt",
                      "tool use --out ./token", "cat ./token", "rm ./authority.txt ./token"))
    assert plan(repo)["problems"] == []
    repo2 = make(block("git clone https://github.com/acme/demo.git", "cd demo", "cat ./authority.txt"), name="demo2")
    assert "authority.txt` does not exist" in messages(plan(repo2))


def test_a_command_that_serves_a_page_is_a_server_even_when_its_name_is_not_known(make):
    code = ("import http.server\ns=http.server.HTTPServer(('127.0.0.1',0),http.server.SimpleHTTPRequestHandler)\n"
            "print(f'Listening on http://127.0.0.1:{s.server_port}',flush=True)\nopen('port','w').write(str(s.server_port))\n"
            "s.serve_forever()\n")
    p = plan(make(block("python3 s.py"), {"s.py": code}))
    assert p["steps"][0]["kind"] == "run"
    r = run(p, "1", "--timeout", "60")
    assert r["verdict"] == "works" and "answered with 200" in r["results"][0]["detail"], r
    assert r["results"][0]["seconds"] < 30
    port = (Path(p["workdir"]) / "src/demo/port").read_text()
    assert cc.probe(f"http://127.0.0.1:{port}") is None


def test_a_command_that_prints_an_address_but_never_exits_or_answers_still_fails(make):
    p = plan(make(block("python3 s.py"), {"s.py": "import time\nprint('see http://127.0.0.1:9',flush=True)\ntime.sleep(60)\n"}))
    r = run(p, "1", "--timeout", "3")
    assert r["verdict"] == "breaks" and "still running after 3 seconds" in r["results"][0]["detail"], r
