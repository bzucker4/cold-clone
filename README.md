# Cold Clone

**Does your README work for someone who isn't you?**

Your install steps pass on your machine because your machine already has everything: the uncommitted script, the global package, the `.env` you made last year. Cold Clone is a Claude Code plugin that clones your repo fresh, runs your own README, and shows you the line where a stranger gets stuck. Then Claude can fix it and prove the fix on a second clean clone.

````text
# Cold Clone: demo

**A stranger gets stuck at README line 8**, after 2 of 4 steps.

`README.md` at `bafb192` (the last commit), 2026-12-18

| Line | Command | Result | Time |
|---|---|---|---|
| 6 | `git clone https://github.com/acme/demo.git` | passed | 0.0s |
| 7 | `cd demo` | passed | 0.0s |
| 8 | `bash scripts/setup.sh` | failed: exited with code 127 | 0.0s |
| 9 | `npm run dev` | not reached | 0s |

## What broke at line 8

```text
bash: scripts/setup.sh: No such file or directory
```

## Problems visible without running

- broken: line 8: `scripts/setup.sh` exists on your machine but is not in the commit, so a stranger will not have it
````

## Install

In Claude Code:

```
/plugin marketplace add bzucker4/cold-clone
/plugin install cold-clone@atlas-creative-cold-clone
```

Needs Python 3.9 or later, git and bash, on macOS, Linux or WSL.

## Use

Inside your repo:

```
/cold-clone:cold-clone
```

Or just ask: "does my README work from a fresh clone?" You can also give it a git address.

## What it catches

- Files you forgot to commit, or that `.gitignore` hides
- Steps that only work because of a package or variable on your machine
- A missing `cd`, or a clone address that still says `yourusername`
- `npm run` scripts that no longer exist, and npm steps in a pnpm repo
- Dev servers that print an address and never answer
- Tools the README needs but never mentions, and dead relative links

## What it does on your computer

You see the exact commands and approve them before anything runs. They run in a temporary clone with an empty home folder, a fresh Python environment and your environment variables hidden, so API keys in your shell are not passed along.

Some commands are never run, only listed: `sudo`, `curl | sh`, system package installs, Docker, publishing, pushing, logins and cloud deploys.

**This is not a security sandbox.** Approved commands are real commands with network access. Testing a repo you don't trust? Use a container or VM.

No telemetry. See [PRIVACY.md](PRIVACY.md).

## Badge

After a passing run on a committed version, ask for the badge:

[![README tested from a clean clone](https://img.shields.io/badge/cold_clone-tested-2ea44f)](https://github.com/bzucker4/cold-clone)

It carries the date of the run.

## Limits

- It tests your computer's operating system only. A pass on macOS says nothing about Windows.
- System tools already on your machine (Node, Go, Docker) are still visible. The plugin warns when the README never mentions one it needs.
- It checks that commands succeed, not that your app does the right thing.

Want this in CI, without Claude? [FreshClone](https://github.com/ergishasani/freshclone) runs marked README blocks in Docker.

## Develop

```bash
git clone https://github.com/bzucker4/cold-clone.git
cd cold-clone
pip install pytest
pytest
```

## Support the work

Cold Clone is free and MIT licensed. If it caught something before your users did, you can [sponsor on GitHub](https://github.com/sponsors/bzucker4) or [buy me a coffee](https://buymeacoffee.com/atlascreative). A star helps other maintainers find it.

Also by Atlas Creative:

- [Agent Audit](https://github.com/bzucker4/agent-audit): security check for Claude plugins, skills and MCP servers
- [Seller Ops](https://github.com/bzucker4/seller-ops): listings, sales summaries and launch kits for digital product sellers
- [Asked Twice](https://github.com/bzucker4/asked-twice): find the questions people keep opening issues about
- [Spare Key](https://github.com/bzucker4/spare-key): write down how your project gets released, so you're not the only one who can
- [Starter kits and templates](https://atlascreative0.gumroad.com)
