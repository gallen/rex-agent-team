# Rex Agent Team

Coordinate interactive Pi and Codex workers from a leader in Rex. Each worker stays visible in its own pane in the same window. The leader assigns roles, sends tasks, and relays questions between workers. Both packages use the same [skill](plugins/rex-agent-team/skills/rex-agent-team/SKILL.md).

## Requirements

- A local [Rex](https://www.superlogical.com/rex) terminal with the `rex` CLI on PATH, Python 3.9+ on a Unix-like system, and Git for installation.
- Interactive `pi` or `codex` on PATH, signed in for each agent you use. Workers must report OSC 7501 status and store their session logs locally. If OSC 7577 resume metadata is unavailable, the helper can recover a missing session ID from a unique tagged user message in the same project within two minutes of submission.
- Run the leader **inside Rex** from your project directory. The helper needs access to Rex, the local session logs and `~/.local/state/rex-agent-team/`. Installation does not install Rex or grant permissions.

## Install

Choose the package for your **leader**. You don't need to install the skill in each worker.

### Pi

```sh
pi install git:github.com/gallen/rex-agent-team
```

Start Pi or run `/reload`, then invoke `/skill:rex-agent-team` with your request.

### Codex

```sh
codex plugin marketplace add gallen/rex-agent-team
codex plugin add rex-agent-team@rex-agent-team
```

Start a new Codex session and select `rex-agent-team` in the skills picker. The first name in `plugin@marketplace` is the plugin, the second is its marketplace.

## Example request

> Use rex-agent-team. Start a Pi worker named developer and a Codex worker named reviewer. Ask developer to propose a fix for the failing test. Ask reviewer to check the proposal for edge cases. Relay feedback and summarize their conclusions. Don't edit files yet.

Only the original leader can address its registered workers through the helper. Workers share the project directory, not isolated copies. Avoid concurrent edits to the same files. Keep secrets out of prompts: role instructions are displayed, saved locally and may appear in process arguments. Team membership is not a security sandbox.

`ask` waits for a Rex status event and reads the tagged reply from the agent's JSONL log, not the terminal screen. `send` returns without waiting. Busy workers reject messages. A timeout does not cancel work. Leave panes open or explicitly request `close`, then `resume` from the same leader. `remove` forgets a closed worker without deleting its logs.

## Update

```sh
# Pi
pi update git:github.com/gallen/rex-agent-team

# Codex
codex plugin marketplace upgrade rex-agent-team
```

Reload Pi or start a fresh Codex session to pick up new instructions. Finish active teams first: a new leader process does not adopt old workers.

## Uninstall

```sh
# Pi
pi remove git:github.com/gallen/rex-agent-team

# Codex
codex plugin remove rex-agent-team@rex-agent-team
codex plugin marketplace remove rex-agent-team
```

These commands don't delete the helper's team records or your agents' conversations.

## Local development

From the repository root, run the tests without installing the skill:

```sh
python3 -B plugins/rex-agent-team/skills/rex-agent-team/scripts/test_team.py
```

To try the checkout instead of a remote source, choose one installation method:

```sh
# Pi: load for one invocation
pi -e "$PWD"

# Codex: register this local marketplace and install its plugin
codex plugin marketplace add "$PWD"
codex plugin add rex-agent-team@rex-agent-team
```

For releases, keep `package.json` and `plugins/rex-agent-team/.codex-plugin/plugin.json` at the same version, update [CHANGELOG.md](CHANGELOG.md), and push the repository including `.agents/` and `.codex-plugin/`. No npm publishing step is needed.
