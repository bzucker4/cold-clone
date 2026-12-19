# Cold Clone

Check a trusted local project's setup guide with Claude Code. Ask “Test this README from a clean clone. Show me the plan first.”

Review the proposed steps and network access. With your approval and an isolated environment, Claude follows the guide until the first failure, then reports the line, error and suggested fix. Ask it to verify the correction in a second clone. Without isolated execution, you'll get a static review with untested steps marked.

This directory edition uses Claude Code's built-in tools. It includes no Python runner, automatic badge or hosted service. It requires Git and a local checkout for execution. A fresh clone does not protect your computer from untrusted code.

[Privacy](https://github.com/bzucker4/cold-clone/blob/main/directory/PRIVACY.md) · [Support](https://github.com/bzucker4/cold-clone/issues)
