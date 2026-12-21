# Rex Agent Team

Coordinate interactive Pi and Codex workers from a leader in Rex. Each worker stays visible in its own pane in the same window. The leader assigns roles, sends tasks, and relays questions between workers. Both packages use the same [skill](plugins/rex-agent-team/skills/rex-agent-team/SKILL.md).

## Architecture

The **leader coordinates; workers do the project work**. For example, the leader could ask the architect for a site plan, pass it to the designer and builder, then route the reviewer's findings back to the builder. Workers ask questions in their replies. The leader decides what to relay and reports the results to you.

```mermaid
flowchart TB
    User[You] <-->|Goals and results| Leader
    subgraph Window[One Rex window]
        Leader[Leader pane: Pi or Codex]
        Pi[Pi worker pane]
        Codex[Codex worker pane]
    end
    Leader -->|Run command| Helper[team.py]
    Helper -->|Return matched reply| Leader
    Helper <-->|Worker identities and request tags| Registry[(Local team registry)]
    Helper -->|Split panes and send prompts| Rex[Rex CLI and server]
    Rex -->|Terminal input| Pi
    Rex -->|Terminal input| Codex
    Pi -->|OSC 7501 and 7577| Rex
    Codex -->|OSC 7501 and 7577| Rex
    Rex -->|Status events and resume metadata| Helper
    Pi -->|Save conversation| Logs[(Local JSONL session logs)]
    Codex -->|Save conversation| Logs
    Logs -->|Tagged response text| Helper
```

### How a task reaches a worker and comes back

1. **Start a worker.** The leader runs [`team.py`](plugins/rex-agent-team/skills/rex-agent-team/scripts/team.py) with `start`, a name, an agent type and a role. The helper opens a Rex split in the project directory and records the worker's pane and process IDs under `~/.local/state/rex-agent-team/`. Only the original leader can address that team through the helper.
2. **Send a task.** `ask` checks the worker's identity and availability, subscribes to Rex events, then sends a uniquely tagged prompt. It records the current log position when available. `send` submits without waiting; use `status` and `read` later. Busy workers reject messages rather than queueing them.
3. **Wait for completion.** The worker emits [OSC 7501](https://www.superlogical.com/rex/docs/build/program-status.md), a terminal escape sequence that reports states such as `working`, `blocked` and `done`. Rex forwards status changes to the helper. A timeout stops the wait, not the worker. Check `status` and `read` before resending.
4. **Read the answer.** Status events tell the helper *when* to read, not *what* the worker said. The helper locates the conversation using its saved ID or [OSC 7577](https://www.superlogical.com/rex/docs/build/program-resume.md) resume metadata. If neither is available, it looks for a unique tagged user message matching the project and submission time. It reads the matching Pi assistant text or Codex `task_complete` result from JSONL, without polling or scraping terminal output.

Workers stay open after finishing. `close` preserves a worker's registration; `resume` restores its role and saved conversation in a new pane without replaying the last task. `remove` forgets a closed worker without deleting its conversation logs.

**Shared workspace:** Workers use the same project directory, not isolated copies. Avoid concurrent edits to the same files. Keep secrets out of prompts: role instructions are displayed, saved locally and may appear in process arguments. Team membership is not a security sandbox.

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

## Launch and diagnose

From a trusted checkout, optionally link the launcher once. This doesn't install the skill, edit your shell profile or change Codex settings.

```sh
python3 plugins/rex-agent-team/skills/rex-agent-team/scripts/team.py setup
```

From your project directory in an interactive Rex shell, choose one leader:

```sh
rex-team doctor
rex-team codex  # macOS, asks for permission each time
rex-team pi     # ordinary Pi launch
```

If `~/.local/bin` isn't on PATH, use `~/.local/bin/rex-team`. Without setup, replace `rex-team` with `python3 /absolute/path/to/scripts/team.py`. The link follows the checkout, so keep it at a stable path rather than linking a versioned plugin cache. Remove just the link with `unlink ~/.local/bin/rex-team`.

Codex's shared daemon may run commands without the Rex pane's environment. The Codex launcher uses `--no-daemon` with a temporary read-only profile, adds write access to the team registry, and allows the current Rex Unix socket with no external domains on the network allowlist. It prints both paths before asking. **Rex socket access lets an agent run commands in other panes outside this sandbox.** Use only for trusted work. Workers launch normally without these leader options.

Run `doctor` from the failing agent's command shell as well as the parent terminal if their environments differ. It checks executable paths, pane identity, socket connectivity, status and resume queries, and registry writes. It does not start workers, verify logins, or grant permissions. If the shell lacks access, restart from a Rex shell using the launcher rather than setting a guessed block ID.

## Example request

> Use rex-agent-team to build a website about New York City history. Start four agents: `architect`, `ui-designer`, `builder`, and `reviewer`.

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
