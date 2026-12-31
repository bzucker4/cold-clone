#!/usr/bin/env python3
"""Cold Clone: follow a repo's README from a fresh clone, the way a stranger would.

Subcommands:
  plan   clone the repo into a temp folder, list the README's commands, run static checks
  run    run the chosen steps in that clean clone, stopping at the first failure
  badge  print a README badge for a run that passed on a committed version
  clean  delete the temp folder

Python standard library only. macOS, Linux and WSL.
This isolates HOME and environment variables. It is NOT a security sandbox.
"""
import argparse
import json
import os
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import date
from pathlib import Path

PROJECT_URL = "https://github.com/bzucker4/cold-clone"
MARKER = ".cold-clone-workdir"
SHELL_LANGS = {"bash", "sh", "shell", "zsh", "console", "shell-session", "shellsession", "terminal"}
KNOWN_TOOLS = set(
    "npm npx yarn pnpm bun bunx node deno python python3 pip pip3 pipx uv uvx poetry pytest git cd cp mv "
    "mkdir make cmake cargo go gem bundle rails rake composer php java mvn gradle ./gradlew docker "
    "docker-compose curl wget brew sudo apt apt-get export source cat touch echo chmod dotnet swift "
    "flutter dart mix just claude gh".split()
)
# Tools a stranger may well not have, so the README should name them in prose.
WORTH_NAMING = {
    "pnpm": "pnpm", "yarn": "yarn", "bun": "bun", "deno": "deno", "poetry": "poetry", "uv": "uv",
    "docker": "docker", "docker-compose": "docker", "cargo": "rust|cargo", "go": r"\bgo\b|golang",
    "make": "make", "cmake": "cmake", "just": r"\bjust\b", "ffmpeg": "ffmpeg", "java": "java|jdk",
    "mvn": "maven|mvn", "gradle": "gradle", "ruby": "ruby", "bundle": "bundler|ruby",
    "composer": "composer", "dotnet": r"\.net|dotnet", "flutter": "flutter", "gh": r"github cli|\bgh\b",
}
# Commands this script never runs. They reach outside the temp folder.
MANUAL = [
    (r"(^|[\s;&|(])(sudo|doas|su)\s", "needs admin rights"),
    (r"\b(curl|wget)\b[^;&]*\|\s*(sudo\s+)?(ba|z|da)?sh\b", "pipes a download into a shell"),
    (r"(ba|z)?sh\s+(-c\s+)?[\"']?[<$]\(\s*(curl|wget)", "pipes a download into a shell"),
    (r"\b(brew|apt|apt-get|dnf|yum|pacman|apk|snap|choco|winget|scoop)\s+(-\S+\s+)*(install|add|update|upgrade|-S)",
     "changes system packages"),
    (r"\brm\s+(-\S+\s+)+[\"']?(/|~|\$HOME|\$\{HOME|\.\.)", "deletes outside the clone"),
    (r"\bgit\s+push\b|\bgh\s+(release|repo|pr|issue|api)\b", "writes to a remote"),
    (r"\b(npm|pnpm|yarn|cargo|poetry|uv|gem)\s+(publish|push)\b|\btwine\s+upload\b", "publishes a package"),
    (r"\b(terraform|tofu|pulumi|cdk|sst|serverless|kubectl|helm|aws|gcloud|az|doctl)\s", "touches cloud resources"),
    (r"\b(vercel|netlify|wrangler|firebase|fly|flyctl|railway|heroku|supabase)\b", "touches a hosted account"),
    (r"\bdocker(-compose)?\s", "uses Docker, which leaves images and containers on the machine"),
    (r"\b(dd|mkfs\S*|shutdown|reboot|systemctl|launchctl|crontab)\s", "changes the system"),
    (r">>?\s*[\"']?(/etc|/usr)", "writes outside the clone"),
    (r"\b(npm|pnpm|yarn|docker|gh|huggingface-cli|hf)\s+(auth\s+)?login\b", "needs a personal login"),
    (r"^\s*claude\b", "starts Claude Code"),
]
SERVER = re.compile(
    r"\b(npm|pnpm|yarn|bun)\s+(run\s+)?(dev|start|serve|watch|preview)\b|\b(next|astro|nuxt)\s+(dev|start|preview)\b"
    r"|\bvite\b(?!\s+build)|\bflask\b.*\brun\b|\buvicorn\b|\bgunicorn\b|\bhttp\.server\b|\brunserver\b"
    r"|\bstreamlit\s+run\b|\brails\s+s(erver)?\b|\bmkdocs\s+serve\b|\bhugo\s+server\b|\bjekyll\s+serve\b"
    r"|\bnodemon\b|\bphp\s+-S\b|\bcargo\s+watch\b"
)
PLACEHOLDER = re.compile(
    r"(?<!<)<[A-Za-z](?:[\w./ -]*\w)?>|\bpath/to/|\bYOUR[_-][A-Z_]+\b|\byour[-_](api|project|app|token|key|name|org)\b"
    r"|\s\[[a-z][\w -]*\](\s|$)|(^|\s)\.\.\.(\s|$)"
)
CLONE = re.compile(
    r"(?:git|gh\s+repo)\s+clone\s+(?:--?[\w-]+(?:[= ]\d+)?\s+)*[\"']?(?P<url>[^\s\"';&|]+)[\"']?"
    r"(?:[ \t]+(?P<dir>[\w./-]+))?"
)
ENV_KEEP = ("PATH", "LANG", "TERM", "USER", "LOGNAME", "SHELL", "JAVA_HOME", "GOROOT", "ANDROID_HOME",
            "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "no_proxy",
            "SSL_CERT_FILE", "SSL_CERT_DIR", "NODE_EXTRA_CA_CERTS", "REQUESTS_CA_BUNDLE", "PIP_CERT",
            "CURL_CA_BUNDLE", "GIT_SSL_CAINFO")
# Version managers find their toolchains through HOME, which we replace.
TOOLCHAINS = {"RUSTUP_HOME": ".rustup", "PYENV_ROOT": ".pyenv", "VOLTA_HOME": ".volta", "ASDF_DATA_DIR": ".asdf"}


class ColdCloneError(Exception):
    pass


def git(*args, cwd=None, data=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") or k == "GIT_SSL_CAINFO"}
    env["GIT_TERMINAL_PROMPT"] = "0"
    p = subprocess.run(["git", *args], cwd=cwd, env=env, input=data, capture_output=True)
    if p.returncode:
        raise ColdCloneError(f"git {args[0]} failed: {p.stderr.decode(errors='replace').strip()}")
    return p.stdout


def git_text(*args, cwd=None):
    return git(*args, cwd=cwd).decode(errors="replace").strip()


# ---------- README parsing ----------

HEREDOC = re.compile(r"(?<!<)<<(-?)\s*(?:\"([^\"]+)\"|'([^']+)'|\\?([A-Za-z_]\w*))")


def heredoc_unfinished(text):
    waiting = []
    for line in text.split("\n"):
        if waiting:
            word, tabs = waiting[0]
            if (line.lstrip("\t") if tabs else line) == word:
                waiting.pop(0)
            continue
        for m in HEREDOC.finditer(line):
            waiting.append((m.group(2) or m.group(3) or m.group(4), m.group(1) == "-"))
    return bool(waiting)


def bash_state(text):
    """'ok', 'open' (needs more lines) or 'bad'."""
    p = subprocess.run(["bash", "-n"], input=text + "\n", capture_output=True, text=True, errors="replace")
    if "here-document" in p.stderr:
        return "open"
    if p.returncode == 0:
        # Older bash (the 3.2 that ships with macOS) says nothing about an unfinished here-document.
        return "open" if text.rstrip().endswith("\\") or heredoc_unfinished(text) else "ok"
    return "open" if re.search(r"unexpected (end of file|EOF)", p.stderr) else "bad"


def split_commands(lines):
    """lines: [(line_number, text)] -> [(line_number, command, valid)]"""
    out, i = [], 0
    while i < len(lines):
        no, text = lines[i]
        if not text.strip() or text.strip().startswith("#"):
            i += 1
            continue
        buf, j = text, i
        state = bash_state(buf)
        while state == "open" and j + 1 < len(lines):
            j += 1
            buf += "\n" + lines[j][1]
            state = bash_state(buf)
        if state == "ok":
            out.append((no, buf.strip(), True))
            i = j + 1
        else:
            out.append((no, text.strip(), False))
            i += 1
    return out


def parse_readme(text):
    """-> (commands, prose). Each command: line, section, command, valid."""
    commands, prose, section, fence = [], [], "", None
    block = []
    for no, raw in enumerate(text.splitlines(), 1):
        m = re.match(r"^(\s*(?:>\s?)*)(`{3,}|~{3,})\s*([\w+-]*)", raw)
        if fence is None and m:
            fence = (m.group(2)[0], len(m.group(2)), m.group(3).lower(), len(m.group(1)))
            block = []
        elif fence is not None and m and m.group(2)[0] == fence[0] and len(m.group(2)) >= fence[1] and not m.group(3):
            commands += block_commands(fence[2], block, section)
            fence = None
        elif fence is not None:
            lead = raw[:fence[3]]
            block.append((no, raw[fence[3]:] if not lead.strip(" >") else raw))
        else:
            h = re.match(r"^#{1,6}\s+(.*?)\s*#*$", raw)
            if h:
                section = h.group(1)
            prose.append((no, raw))
    return commands, prose


def block_commands(lang, block, section):
    if lang and lang not in SHELL_LANGS:
        return []
    prompted = [(n, re.sub(r"^\s*[$%]\s+", "", t)) for n, t in block if re.match(r"^\s*[$%]\s+\S", t)]
    if prompted:
        lines = prompted  # the other lines are sample output
    elif lang:
        lines = block
    else:
        firsts = [t.split()[0] for _, t in block if t.strip() and not t.strip().startswith("#")]
        if not firsts or firsts[0] not in KNOWN_TOOLS:
            return []
        lines = block
    return [{"line": n, "section": section, "command": c, "valid": v} for n, c, v in split_commands(lines)]


# ---------- classification ----------

def repo_name(url):
    return re.sub(r"\.git$", "", url.rstrip("/")).rsplit("/", 1)[-1].rsplit(":", 1)[-1]


def repo_owner(url):
    m = re.search(r"(?:[:/]|^)([^/:]+)/[^/]+$", re.sub(r"\.git$", "", url.rstrip("/")))
    return m.group(1) if m else ""


def classify(cmd, valid, name):
    m = CLONE.search(cmd)
    if m and repo_name(m.group("url")).lower() == name.lower():
        return "clone", "the clean clone stands in for this"
    if cmd.lstrip().startswith("/") and not cmd.lstrip().startswith(("/bin", "/usr")):
        return "manual", "not a shell command"
    if PLACEHOLDER.search(cmd):
        return "manual", "has a placeholder to fill in"
    if not valid:
        return "manual", "not valid shell"
    for pattern, why in MANUAL:
        if re.search(pattern, cmd, re.M):
            return "manual", why
    if SERVER.search(cmd):
        return "server", "long-running: checked that it starts, then stopped"
    return "run", ""


# ---------- static checks ----------

def exists_exact(root, rel):
    """Like (root / rel).exists(), but a name with the wrong capitalization does not count.

    The default macOS and Windows filesystems find Scripts/Go.sh when the repo has scripts/go.sh.
    Linux does not, and neither does GitHub, so a stranger on those would not find it either.
    """
    if os.path.isabs(rel):
        return Path(rel).exists()
    here = Path(root)
    for part in Path(rel).parts:
        if part == ".":
            continue
        if part == "..":
            here = here.parent
            continue
        try:
            if part not in os.listdir(here):
                return False
        except OSError:
            return False
        here = here / part
    return True


def static_checks(steps, prose, readme_rel, repo, source, origin):
    problems = []

    def add(level, line, message):
        problems.append({"level": level, "line": line, "message": message})

    tracked = git_text("ls-files", "--cached", "--others", cwd=repo).splitlines()
    scripts, has_pkg = set(), False
    for f in tracked:
        if f.rsplit("/", 1)[-1] == "package.json":
            try:
                pkg = json.loads((repo / f).read_text(encoding="utf-8"))
                scripts |= set(pkg.get("scripts") or {})
                has_pkg = True
            except (ValueError, OSError, AttributeError):
                add("broken", None, f"{f} is not valid JSON")
    locks = {mgr for mgr, names in {
        "npm": ("package-lock.json", "npm-shrinkwrap.json"), "pnpm": ("pnpm-lock.yaml",),
        "yarn": ("yarn.lock",), "bun": ("bun.lock", "bun.lockb")}.items()
        if any((repo / n).exists() for n in names)}
    prose_text = "\n".join(t for _, t in prose).lower()
    created, named = set(), set()

    def missing(path):
        path = re.sub(r"^\./", "", path)
        if exists_exact(repo, path) or any(t == path or t.endswith("/" + path) or ("/" + path + "/") in ("/" + t)
                                         for t in tracked):
            return None
        if path in created or any(path.startswith(c.rstrip("/") + "/") for c in created):
            return None
        spelled = {t.lower(): t for t in tracked}.get(path.lower())
        if spelled:
            return f"`{path}` is spelled `{spelled}` in the repo, and capitalization matters on Linux"
        if source and (source / path).exists():
            return f"`{path}` exists on your machine but is not in the commit, so a stranger will not have it"
        return f"`{path}` does not exist in the repo"

    for s in steps:
        cmd, line = s["command"], s["line"]
        if s["kind"] == "clone":
            url = CLONE.search(cmd).group("url")
            if origin and repo_owner(url) and repo_owner(url).lower() != repo_owner(origin).lower():
                add("broken", line, f"the clone address points at `{repo_owner(url)}`, "
                                    f"but the repo belongs to `{repo_owner(origin)}`")
            continue
        for m in re.finditer(r"\b(?:npm|pnpm|yarn|bun)\s+run\s+([\w:.-]+)", cmd):
            if has_pkg and m.group(1) not in scripts:
                add("broken", line, f"no package.json defines a `{m.group(1)}` script")
        m = re.search(r"\b(npm|pnpm|yarn|bun)\s+(?:install|i|ci)\s*(?:$|[&;])", cmd)
        if m and locks and m.group(1) not in locks:
            add("warning", line, f"README uses {m.group(1)} but the lockfile is for {'/'.join(sorted(locks))}")
        if s["why"] == "has a placeholder to fill in" or not s["valid"]:
            continue
        for m in re.finditer(r"\b(?:cp|mv)\s+(?:-\w+\s+)*\S+\s+([\w./-]+)|\b(?:mkdir|touch)\s+(?:-\w+\s+)*([\w./-]+)"
                             r"|>\s*([\w./-]+)|-m\s+venv\s+([\w./-]+)"
                             r"|(?:--out(?:put)?(?:-?file)?|-o)(?:\s+|=)([\w./-]+)", cmd):
            created.add(re.sub(r"^\./", "", next(g for g in m.groups() if g)))
        refs = re.findall(r"(?:^|[\s;&|])(\./[\w./-]*\w)", cmd)
        refs += re.findall(r"\b(?:python3?|node|bash|sh|source|ruby|php)\s+([\w./-]+\.\w+)", cmd)
        refs += re.findall(r"\s-r\s+([\w./-]+\.txt)", cmd)
        refs += re.findall(r"\b(?:cp|mv)\s+(?:-\w+\s+)*([\w./-]+)\s", cmd)
        for ref in dict.fromkeys(refs):
            first = ref.lstrip("./").split("/")[0]
            if ref in (".", "..") or ref.startswith(("..", "/")) or first in (
                    "node_modules", "dist", "build", "target", "venv", "env", "bin", "out"):
                continue
            why = missing(ref)
            if why:
                add("broken", line, why)
        for part in re.split(r"&&|\|\||[;|\n]", cmd):
            tool = (part.split() or [""])[0]
            if tool in WORTH_NAMING and tool not in named and not re.search(WORTH_NAMING[tool], prose_text):
                named.add(tool)
                add("warning", line, f"`{tool}` is needed but the README text never says to install it")

    base = (repo / readme_rel).parent
    for no, text in prose:
        for link in re.findall(r"\]\(\s*<?([^)\s>]+)", text) + re.findall(r"(?:src|href)=[\"']([^\"']+)", text):
            if re.match(r"^([a-z][a-z0-9+.-]*:|#|//|\{)", link, re.I):
                continue
            path = urllib.request.unquote(re.split(r"[?#]", link)[0])
            target = (repo / path.lstrip("/")) if path.startswith("/") else (base / path)
            if path and not path.startswith("../../") and not exists_exact(repo, os.path.relpath(target, repo)):
                add("warning", no, f"link to `{link}` goes nowhere in the repo")
    return problems


# ---------- plan ----------

def find_readme(repo, wanted):
    if wanted:
        if not (repo / wanted).is_file():
            raise ColdCloneError(f"{wanted} is not in the clean clone")
        return wanted
    for folder in (".", ".github", "docs"):
        if (repo / folder).is_dir():
            for f in sorted((repo / folder).iterdir()):
                if re.match(r"^readme(\.(md|markdown|mdx))?$", f.name, re.I):
                    return str(f.relative_to(repo))
    raise ColdCloneError("no README found in the clean clone")


def copy_changes(source, repo):
    """Bring uncommitted work into the clone. Returns the untracked files copied."""
    diff = git("diff", "HEAD", "--binary", cwd=source)
    if diff.strip():
        git("apply", "--whitespace=nowarn", "-", cwd=repo, data=diff)
    extra = [f for f in git("ls-files", "-o", "--exclude-standard", "-z", cwd=source).decode().split("\0") if f]
    for f in extra:
        (repo / f).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source / f, repo / f, follow_symlinks=False)
    return extra


def cmd_plan(a):
    is_url = bool(re.match(r"^(https?://|git@|ssh://)", a.repo))
    source, origin, uncommitted = None, "", 0
    if is_url:
        if a.with_changes:
            raise ColdCloneError("--with-changes only works on a local folder")
        origin = a.repo
    else:
        if not Path(a.repo).is_dir():
            raise ColdCloneError(f"{a.repo} is not a folder or a git address")
        source = Path(git_text("rev-parse", "--show-toplevel", cwd=a.repo))
        try:
            origin = git_text("remote", "get-url", "origin", cwd=source)
        except ColdCloneError:
            pass
        uncommitted = len(git_text("status", "--porcelain", cwd=source).splitlines())
    name = repo_name(origin) if origin else source.name
    if not re.fullmatch(r"[\w.-]+", name) or name in (".", ".."):
        raise ColdCloneError(f"unexpected repo name: {name}")

    work = Path(tempfile.mkdtemp(prefix="cold-clone-")).resolve()
    (work / MARKER).touch()
    try:
        for d in ("home", "state", "src"):
            (work / d).mkdir()
        repo = work / "src" / name
        if is_url:
            git("clone", "--quiet", "--depth", "1", "--", a.repo, str(repo))
        else:
            git("clone", "--quiet", "--no-hardlinks", "--", str(source), str(repo))
            if origin:
                git("remote", "set-url", "origin", origin, cwd=repo)
        extra = copy_changes(source, repo) if a.with_changes else []
        readme = find_readme(repo, a.readme)
        commands, prose = parse_readme((repo / readme).read_text(encoding="utf-8", errors="replace"))
        steps = []
        for i, c in enumerate(commands, 1):
            kind, why = classify(c["command"], c["valid"], name)
            steps.append({"id": i, "kind": kind, "why": why, **c})
        plan = {
            "workdir": str(work), "repo": name, "readme": readme,
            "commit": git_text("rev-parse", "--short", "HEAD", cwd=repo),
            "tested": "your uncommitted changes" if a.with_changes else "the last commit",
            "uncommitted_files": uncommitted, "untracked_files_included": extra,
            "steps": steps,
            "problems": static_checks(steps, prose, readme, repo, source, origin),
        }
        (work / "plan.json").write_text(json.dumps(plan, indent=2))
    except BaseException:
        remove_tree(work)
        raise
    print(json.dumps(plan, indent=2) if a.json else plan_text(plan))


def plan_text(p):
    out = [f"Repo: {p['repo']} @ {p['commit']} ({p['tested']})", f"README: {p['readme']}", f"Workdir: {p['workdir']}"]
    if p["tested"] == "the last commit" and p["uncommitted_files"]:
        out.append(f"Note: {p['uncommitted_files']} uncommitted file(s) are not in this test. "
                   "Use --with-changes to include them.")
    if p["untracked_files_included"]:
        out.append("Included but not yet in git: " + ", ".join(p["untracked_files_included"]))
    out += ["", "Steps:"]
    for s in p["steps"]:
        why = f"  ({s['why']})" if s["why"] else ""
        out.append(f"  {s['id']:>2}. [{s['kind']}] line {s['line']}, {s['section'] or 'top'}: "
                   + s["command"].replace("\n", "\n        ") + why)
    if not p["steps"]:
        out.append("  none found. The README has no shell commands to follow.")
    out += ["", "Problems visible without running anything:"]
    out += problem_lines(p["problems"]) or ["  none"]
    return "\n".join(out)


def problem_lines(problems, bullet="  - "):
    return [f"{bullet}{x['level']}: " + (f"line {x['line']}: " if x["line"] else "") + x["message"] for x in problems]


# ---------- run ----------

WRAPPER = r"""
__cc_state="$1"; __cc_cmd="$2"
[ -f "$__cc_state/env" ] && . "$__cc_state/env"
cd "$(cat "$__cc_state/cwd")" || exit 1
trap '__cc_rc=$?; export -p > "$__cc_state/env"; pwd > "$__cc_state/cwd"; exit $__cc_rc' EXIT
. "$__cc_cmd"
"""


def clean_env(work, steps):
    home = work / "home"
    env = {k: os.environ[k] for k in ENV_KEEP if k in os.environ}
    env.update({k: v for k, v in os.environ.items() if k.startswith("LC_")})
    real = Path.home()
    for var, folder in TOOLCHAINS.items():
        if os.environ.get(var):
            env[var] = os.environ[var]
        elif (real / folder).is_dir():
            env[var] = str(real / folder)
    tmp = work / "tmp"
    tmp.mkdir(exist_ok=True)
    env.update(HOME=str(home), TMPDIR=str(tmp), NPM_CONFIG_PREFIX=str(home / ".npm-global"),
               GEM_HOME=str(home / ".gem"), GIT_TERMINAL_PROMPT="0")
    paths = [str(home / ".npm-global/bin"), str(home / ".local/bin"), str(home / ".cargo/bin"),
             str(home / "go/bin"), str(home / ".gem/bin")]
    text = "\n".join(s["command"] for s in steps)
    if re.search(r"\b(pip3?|python3?|pytest|make)\b", text) and shutil.which("python3"):
        # An empty Python, so packages already on this machine cannot hide a missing install step.
        venv = home / "python"
        p = subprocess.run(["python3", "-m", "venv", str(venv)], capture_output=True)
        if p.returncode == 0:
            paths.insert(0, str(venv / "bin"))
        else:
            raise ColdCloneError("could not create a clean Python environment (is python3-venv installed?)")
    env["PATH"] = os.pathsep.join(paths + [env.get("PATH", os.defpath)])
    return env


def stand_in_for_clone(cmd, repo):
    """Replace the README's own `git clone` with the clone we already made."""
    def swap(m):
        target = m.group("dir")
        if target == ".":
            return f"cd {shlex.quote(str(repo))}"
        if target and target.rstrip("/") != repo.name:
            return f"ln -s {shlex.quote(str(repo))} {shlex.quote(target.rstrip('/'))}"
        return ":"
    return CLONE.sub(swap, cmd, count=1)


def alive(proc):
    return proc.poll() is None


def probe(url):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        return opener.open(url, timeout=3).status
    except urllib.error.HTTPError as e:
        return e.code
    except (OSError, ValueError):
        return None


def local_address(log):
    """The first local web address the command printed, and what it answers with -> (url, code) or (None, None)."""
    text = re.sub(r"\x1b\[[0-9;]*m", "", log.read_text(errors="replace"))
    m = re.search(r"https?://(?:localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1?\])(?::\d+)?[^\s\"'`)]*", text)
    if not m:
        return None, None
    url = re.sub(r"0\.0\.0\.0|\[::\]", "127.0.0.1", m.group(0)).rstrip(".,")
    return url, probe(url)


def watch_server(proc, log, wait):
    """-> (status, detail)"""
    end, code, url = time.time() + wait, None, None
    while time.time() < end:
        if not alive(proc):
            if proc.returncode:
                return "failed", f"exited with code {proc.returncode}"
            return "passed", "finished on its own"
        found, answer = local_address(log)
        if found:
            url, code = found, answer
            if code and code < 500:
                return "passed", f"{url} answered with {code}"
        time.sleep(0.5)
    if code:
        return "failed", f"{url} answered with {code}"
    if url:
        return "failed", f"printed {url} but nothing answered there within {wait} seconds"
    return "passed", f"still running after {wait} seconds, no web address printed"


def wait_for_step(proc, log, timeout):
    """Wait for an ordinary step. A command that never exits but is serving a page is a server, not a hang."""
    end = time.time() + timeout
    while time.time() < end:
        try:
            code = proc.wait(1)
            return ("passed", "") if code == 0 else ("failed", f"exited with code {code}")
        except subprocess.TimeoutExpired:
            url, code = local_address(log)
            if code and code < 500:
                return "passed", f"{url} answered with {code} (it keeps running, so it is a server)"
    stop_group(proc)
    return "failed", f"still running after {timeout} seconds"


def stop_group(proc):
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(proc.pid, sig)
        except (ProcessLookupError, PermissionError):
            return
        end = time.time() + 3
        while time.time() < end and alive(proc):
            time.sleep(0.1)
        time.sleep(0.2)


def open_workdir(path):
    work = Path(path).resolve()
    if not (work / MARKER).is_file() or not work.name.startswith("cold-clone-"):
        raise ColdCloneError(f"{path} is not a Cold Clone work folder")
    return work


def cmd_run(a):
    work = open_workdir(a.workdir)
    if (work / "result.json").exists() or (work / "started").exists():
        raise ColdCloneError("this clone was already used, so it is no longer clean. Run plan again.")
    plan = json.loads((work / "plan.json").read_text())
    by_id = {s["id"]: s for s in plan["steps"]}
    try:
        ids = sorted({int(x) for x in a.steps.split(",") if x.strip()})
    except ValueError:
        raise ColdCloneError("--steps takes step numbers, for example 1,2,4")
    unknown = [i for i in ids if i not in by_id]
    if unknown or not ids:
        raise ColdCloneError(f"no such step: {unknown}" if unknown else "pick at least one step")
    chosen = [by_id[i] for i in ids]
    refused = [s for s in chosen if s["kind"] == "manual"]
    if refused:
        raise ColdCloneError("these steps are manual and are never run: "
                             + "; ".join(f"{s['id']} ({s['why']})" for s in refused))
    repo, state = work / "src" / plan["repo"], work / "state"
    has_clone = any(s["kind"] == "clone" for s in chosen)
    start = work / "src" if has_clone else repo
    if a.empty_project:
        if has_clone:
            raise ColdCloneError("--empty-project is for steps that do not clone the repo")
        start = work / "src" / "my-project"
        start.mkdir()
    (state / "cwd").write_text(str(start))
    (work / "started").touch()
    env = clean_env(work, chosen)
    results, procs, stopped = [], [], False
    try:
        for s in chosen:
            if stopped:
                results.append({**s, "status": "not reached", "detail": "", "seconds": 0, "output": ""})
                continue
            cmd = stand_in_for_clone(s["command"], repo) if s["kind"] == "clone" else s["command"]
            cmd_file, log = state / f"{s['id']}.sh", state / f"{s['id']}.log"
            cmd_file.write_text(cmd + "\n")
            began = time.time()
            with log.open("wb") as fh:
                proc = subprocess.Popen(["bash", "-c", WRAPPER, "cold-clone", str(state), str(cmd_file)],
                                        env=env, stdin=subprocess.DEVNULL, stdout=fh, stderr=subprocess.STDOUT,
                                        start_new_session=True)
            procs.append(proc)
            if s["kind"] == "server":
                status, detail = watch_server(proc, log, a.server_wait)
            else:
                status, detail = wait_for_step(proc, log, a.timeout)
            text = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", log.read_text(errors="replace"))
            text = text.replace(str(work / "src"), "").replace(str(work / "home"), "~")
            results.append({**s, "status": status, "detail": detail, "seconds": round(time.time() - began, 1),
                            "output": "\n".join(text.splitlines()[-40:])[-6000:]})
            stopped = status == "failed"
    finally:
        for proc in procs:
            stop_group(proc)
    failed = next((r for r in results if r["status"] == "failed"), None)
    ran = [r for r in results if r["kind"] != "clone"]
    result = {
        **{k: plan[k] for k in ("repo", "readme", "commit", "tested", "problems")},
        "date": date.today().isoformat(),
        "started_in": "an empty project" if a.empty_project else "a clean clone",
        "verdict": "breaks" if failed else ("works" if ran else "nothing run"),
        "results": results,
        "left_out": [s for s in plan["steps"] if s["id"] not in ids],
    }
    (work / "result.json").write_text(json.dumps(result, indent=2))
    report = report_md(result)
    if a.md:
        Path(a.md).write_text(report + "\n", encoding="utf-8")
    print(json.dumps(result, indent=2) if a.json else report)
    return 1 if failed else 0


def report_md(r):
    passed = sum(x["status"] == "passed" for x in r["results"])
    total = len(r["results"])
    failed = next((x for x in r["results"] if x["status"] == "failed"), None)
    if failed:
        head = f"**A stranger gets stuck at README line {failed['line']}**, after {passed} of {total} steps."
    elif r["verdict"] == "works":
        head = f"**The README works from {r['started_in']}.** {passed} of {total} tested steps passed."
    else:
        head = "**Nothing was run.**"
    if r["left_out"]:
        head += f" {len(r['left_out'])} step(s) were not tested."
    out = [f"# Cold Clone: {r['repo']}", "", head, "",
           f"`{r['readme']}` at `{r['commit']}` ({r['tested']}), {r['date']}", "",
           "| Line | Command | Result | Time |", "|---|---|---|---|"]
    for x in r["results"]:
        cmd = x["command"].splitlines()[0].replace("|", "\\|") + (" ..." if "\n" in x["command"] else "")
        res = x["status"] + (f": {x['detail']}" if x["detail"] else "")
        out.append(f"| {x['line']} | `{cmd}` | {res} | {x['seconds']}s |")
    if failed:
        longest = max([2] + [len(m) for m in re.findall(r"`+", failed["output"])])
        fence = "`" * (longest + 1)
        out += ["", f"## What broke at line {failed['line']}", "", fence + "text",
                failed["output"] or "(no output)", fence]
    if r["problems"]:
        out += ["", "## Problems visible without running", ""] + problem_lines(r["problems"], "- ")
    if r["left_out"]:
        out += ["", "## Not tested", ""]
        out += [f"- line {s['line']}: `{s['command'].splitlines()[0]}` ({s['why'] or 'not selected'})"
                for s in r["left_out"]]
    return "\n".join(out)


# ---------- badge and clean ----------

def cmd_badge(a):
    work = open_workdir(a.workdir)
    if not (work / "result.json").exists():
        raise ColdCloneError("run the README first")
    r = json.loads((work / "result.json").read_text())
    if r["verdict"] != "works":
        raise ColdCloneError("no badge: the README did not work from a clean clone")
    if r["tested"] != "the last commit":
        raise ColdCloneError("no badge: this run used uncommitted changes. Commit, then test again.")
    day = r["date"].replace("-", "--")
    print(f"[![README tested from {r['started_in']} on {r['date']}]"
          f"(https://img.shields.io/badge/cold_clone-tested_{day}-2ea44f)]({PROJECT_URL})")


def remove_tree(work):
    def retry(func, path, _):
        # Go's module cache is read-only.
        os.chmod(os.path.dirname(path), stat.S_IRWXU)
        if not os.path.islink(path):
            os.chmod(path, stat.S_IRWXU)
        func(path)
    shutil.rmtree(work, onerror=retry)


def cmd_clean(a):
    work = open_workdir(a.workdir)
    remove_tree(work)
    print(f"Deleted {work}")


def main(argv=None):
    p = argparse.ArgumentParser(prog="coldclone.py", description=__doc__.split("\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("plan")
    s.add_argument("repo", nargs="?", default=".", help="local folder or git address")
    s.add_argument("--readme", help="a different file to follow, relative to the repo root")
    s.add_argument("--with-changes", action="store_true", help="include uncommitted changes")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_plan)
    s = sub.add_parser("run")
    s.add_argument("workdir")
    s.add_argument("--steps", required=True, help="step numbers, for example 1,2,4")
    s.add_argument("--empty-project", action="store_true",
                   help="start in an empty folder, for a library installed into the user's own project")
    s.add_argument("--timeout", type=int, default=300, help="seconds allowed per step")
    s.add_argument("--server-wait", type=int, default=30, help="seconds allowed for a server to answer")
    s.add_argument("--md", help="also save the report to this file")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_run)
    for name, func in (("badge", cmd_badge), ("clean", cmd_clean)):
        s = sub.add_parser(name)
        s.add_argument("workdir")
        s.set_defaults(func=func)
    a = p.parse_args(argv)
    if os.name == "nt":
        print("error: Cold Clone needs macOS, Linux or WSL", file=sys.stderr)
        return 2
    try:
        return a.func(a) or 0
    except ColdCloneError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
