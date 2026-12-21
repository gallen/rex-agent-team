#!/usr/bin/env python3
"""Manage named Pi and Codex workers in the current Rex window."""
import argparse
from datetime import datetime
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess as sp
import sys
from tempfile import TemporaryDirectory
import time
from urllib.parse import unquote, urlsplit
import uuid


def rex(*args):
    return json.loads(sp.check_output(['rex', *args], text=True))


def call(target, method):
    return rex('block', 'call', *target, method)


def status(target):
    records = call(target, 'program_status').get('records') or []
    agents = [r for r in records if r.get('app') in ('pi', 'codex')]
    if len(agents) != 1:
        return None
    record = agents[0]
    foreground = call(target, 'process').get('foreground') or {}
    if foreground.get('pid') and foreground['pid'] == record['owner']['pid']:
        return record


def logs(app, sid='*'):
    if app == 'pi':
        root = Path.home() / '.pi/agent/sessions'
        pattern = f'*/*_{sid}.jsonl'
    else:
        root = Path(os.getenv('CODEX_HOME', Path.home() / '.codex')) / 'sessions'
        pattern = f'*/*/*/rollout-*-{sid}.jsonl'
    return root.resolve(), root.glob(pattern)


def find_log(app, sid):
    root, paths = logs(app, str(uuid.UUID(sid)))
    files = list(paths)
    if len(files) == 1 and files[0].resolve().is_relative_to(root):
        return files[0]


def saved_id(member):
    # Older teams only stored the log basename with the last request.
    name = member.get('request', {}).get('file')
    return member.get('sid') or (str(uuid.UUID(Path(name).stem[-36:])) if name else None)


def tagged(msg, tag):
    return msg.get('role') == 'user' and any(
        part.get('type', 'text') in ('text', 'input_text') and part.get('text', '').startswith(tag + ' ')
        for part in msg.get('content', []) if isinstance(part, dict))


def recover_id(file, member):
    app, request = member['app'], member['request']
    tag = request['tag']
    if not re.fullmatch(r'\[Team leader [0-9a-f]{12}\]', tag):
        raise SystemExit('Invalid request tag. Cannot safely identify the conversation.')
    # Older registries were saved immediately after submitting the tagged prompt.
    sent = request.get('sent_at') or file.stat().st_mtime
    root, paths = logs(app)
    needle = tag.encode()
    project = Path(member['cwd']).resolve()
    matches = []
    for path in paths:
        try:
            if path.stat().st_mtime < sent - 5 or not path.resolve().is_relative_to(root):
                continue
            with path.open('rb') as log:
                header = json.loads(log.readline())
                if header['type'] != ('session' if app == 'pi' else 'session_meta'):
                    continue
                meta = header if app == 'pi' else header['payload']
                sid = str(uuid.UUID(meta['id']))
                if path.stem[-36:] != sid or Path(meta['cwd']).resolve() != project:
                    continue
                for line in log:
                    if needle not in line:
                        continue
                    row = json.loads(line)
                    if row['type'] != ('message' if app == 'pi' else 'response_item'):
                        continue
                    msg = row['message' if app == 'pi' else 'payload']
                    if not tagged(msg, tag):
                        continue
                    stamp = datetime.fromisoformat(row['timestamp'].replace('Z', '+00:00'))
                    if abs(stamp.timestamp() - sent) <= 120:
                        matches.append(sid)
                        break
        except (FileNotFoundError, KeyError, TypeError, ValueError, AttributeError):
            # Unrelated logs can be incomplete while another agent is writing.
            continue
    if len(matches) > 1:
        raise SystemExit('Multiple conversations match the request tag. Refusing to guess.')
    return matches[0] if matches else None


def session_file(target, agent, file, member, optional=False):
    app = member['app']
    sid = saved_id(member)
    reason = 'No usable OSC 7577 resume record'
    records = call(target, 'program_resume_records').get('records') if target else []
    for record in records or []:
        if not record.get('chosen') or record.get('program') != app:
            continue
        if record.get('owner') != agent['owner']:
            reason = 'OSC 7577 process owner mismatch'
            continue
        cmd = record.get('command') or []
        marker = '--session' if app == 'pi' else 'resume'
        if marker not in cmd[:-1]:
            continue
        try:
            reported = str(uuid.UUID(cmd[cmd.index(marker) + 1]))
        except (ValueError, AttributeError, TypeError):
            continue
        if sid and sid != reported:
            raise SystemExit('Worker switched conversations. Refusing to use another session.')
        sid = reported

    fallback = not sid and 'request' in member and (not optional or agent['state'] == 'done')
    if fallback:
        sid = recover_id(file, member)
        if not sid:
            reason += '; no matching tagged user message for this project and request time'
    if not sid:
        if optional:
            return None
        raise SystemExit(reason + '. No session ID available.')
    path = find_log(app, sid)
    if not path:
        # A fresh agent can advertise an ID before writing its first turn.
        if optional and not saved_id(member) and not fallback:
            return None
        raise SystemExit('Session ID known but local log is missing or ambiguous. Check session storage.')
    if not member.get('sid'):
        if not saved_id(member):
            for other in file.parent.parent.glob('*/*.json'):
                if other != file and saved_id(json.loads(other.read_text())) == sid:
                    raise SystemExit('Conversation already assigned to another worker.')
        member['sid'] = sid
        save(file, member)
        if fallback:
            print(reason + '; recovered via request tag.', file=sys.stderr)
    return path


def reply(rows, app, tag):
    matched = False
    answer = None
    for row in rows:
        if app == 'codex' and row['type'] == 'event_msg':
            event = row['payload']
            if event['type'] == 'task_complete' and matched:
                answer = event.get('last_agent_message')
            continue
        if row['type'] != ('message' if app == 'pi' else 'response_item'):
            continue
        msg = row['message' if app == 'pi' else 'payload']
        if msg.get('role') == 'user':
            if matched:
                raise SystemExit('Concurrent prompt detected; cannot attribute the reply safely.')
            matched = tagged(msg, tag)
        if (matched and app == 'pi' and msg.get('role') == 'assistant'
                and msg.get('stopReason') == 'stop'):
            answer = ''.join(c['text'] for c in msg['content'] if c['type'] == 'text')
    return answer


def read_reply(target, agent, file, member):
    request = member['request']
    path = session_file(target, agent, file, member)
    with path.open('rb') as log:
        log.seek(request['offset'])
        answer = reply(map(json.loads, log), agent['app'], request['tag'])
    if not answer:
        raise SystemExit('No matching completed answer. Check status before retrying.')
    print(answer)


def submit(target, agent, text):
    if not text.strip() or any(not c.isprintable() for c in text):
        raise SystemExit('Use a nonempty single-line prompt without control characters.')
    atomic = '--submit' in sp.check_output(['rex', 'send', '--help'], text=True)
    if status(target) != agent:
        raise SystemExit('Worker status changed. Nothing sent.')
    if atomic:
        sp.run(['rex', 'send', *target, '--submit', text], check=True)
    else:
        sp.run(['rex', 'send', *target, text], check=True)
        # Older Rex lacks atomic submit. Codex treats immediate Enter as pasted text.
        time.sleep(0.5)
        sp.run(['rex', 'send-key', *target, 'enter'], check=True)


def save(file, member):
    temp = file.with_suffix('.tmp')
    temp.write_text(json.dumps(member))
    temp.replace(file)


def message(target, agent, args, file, member):
    path = session_file(target, agent, file, member, optional=True)
    tag = f'[Team leader {uuid.uuid4().hex[:12]}]'
    text = f'{tag} {args.message}'
    events = None
    try:
        if args.action == 'ask':
            events = sp.Popen(['rex', 'events', *target[:2], '--json'], stdout=sp.PIPE,
                              stderr=sp.DEVNULL, text=True)
            signal.alarm(args.timeout)
        request = dict(tag=tag, offset=path.stat().st_size if path else 0, sent_at=time.time())
        submit(target, agent, text)
        member['request'] = request
        save(file, member)
        if not events:
            return
        for line in events.stdout:
            event = json.loads(line)['payload'].get('event', {}).get('payload', {})
            if event.get('block_id') != target[-1] or event.get('name') != 'program_status_changed':
                continue
            record = event['payload'].get('record') or {}
            if record.get('owner') != agent['owner'] or record.get('app') != agent['app']:
                continue
            if record['state'] in ('failed', 'blocked'):
                raise SystemExit('Peer ' + record['state'] + '; inspect its terminal.')
            if record['state'] == 'done':
                return read_reply(target, agent, file, member)
        raise SystemExit('Rex event stream closed before completion. Check rex events -s ' + target[1])
    finally:
        signal.alarm(0)
        if events:
            events.terminate()
            events.wait()


def registry():
    return Path.home() / '.local/state/rex-agent-team'


def context():
    if os.getenv('REX_TEAM_WORKER') or os.getenv('REX_CHAT_WORKER'):
        raise SystemExit('Run from the original leader pane, not a worker.')
    hint = 'From a Rex shell, run rex-team codex for a Codex leader, or rex-team pi for Pi.'
    if not shutil.which('rex'):
        raise SystemExit('Rex CLI missing from this shell’s PATH. Check https://www.superlogical.com/rex. ' + hint)
    if not os.getenv('REX_BLOCK'):
        raise SystemExit('This shell lacks REX_BLOCK. A shared Codex daemon may lose pane context. ' + hint)
    try:
        here = rex('--autostart=false', 'whoami', '--json')
    except sp.CalledProcessError:
        raise SystemExit('Cannot reach the Rex server. Check the socket permissions and server. ' + hint)
    if here.get('block_id') != os.environ['REX_BLOCK']:
        raise SystemExit('Rex reported a different pane. ' + hint)
    return here


def local_socket(here):
    url = urlsplit(here['endpoint'])
    path = Path(unquote(url.path))
    if url.scheme != 'unix' or url.netloc or not path.is_absolute() or not path.is_socket():
        raise SystemExit('Expected a local Rex Unix socket. Refusing to grant access.')
    return path.resolve()


def team():
    here = context()
    leader = here['block_id']
    owner = status(['-s', here['session_id'], '-b', leader])
    if not owner:
        raise SystemExit('Run from a foreground Pi or Codex leader in Rex.')
    # Keep the allowlist outside the working tree and scope it to this agent process.
    key = f"{uuid.UUID(leader.split(':')[1])}-{owner['owner']['pid']}"
    folder = registry() / key
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    return here, folder


def doctor():
    print('Python:', sys.version.split()[0])
    for app in ('rex', 'pi', 'codex'):
        print(f'{app}:', shutil.which(app) or 'not found on PATH')
    here = context()
    print('Rex pane:', here['block_id'])
    print('Rex socket:', local_socket(here))
    target = ['-s', here['session_id'], '-b', here['block_id']]
    call(target, 'program_status')
    call(target, 'program_resume_records')
    print('Rex status and resume queries: available')
    registry().mkdir(mode=0o700, parents=True, exist_ok=True)
    with TemporaryDirectory(dir=registry()):
        print('Team registry writable:', registry())
    if not any(shutil.which(app) for app in ('pi', 'codex')):
        raise SystemExit('Install Pi or Codex before starting a team.')


def setup():
    link = Path.home() / '.local/bin/rex-team'
    script = Path(__file__).resolve()
    if not os.access(script, os.X_OK):
        raise SystemExit(f'{script} is not executable. Use python3 {script} directly.')
    link.parent.mkdir(parents=True, exist_ok=True)
    if not (link.is_symlink() and link.resolve() == script):
        if link.exists() or link.is_symlink():
            raise SystemExit(f'Refusing to overwrite {link}.')
        link.symlink_to(script)
    print(f'Launcher: {link} -> {script}')
    if shutil.which('rex-team') != str(link):
        print(f'Use {link} directly or put {link.parent} first on PATH.')


def codex_options(socket, state):
    # Use a per-launch profile so existing named profiles cannot add grants.
    profile = 'rex-team-' + uuid.uuid4().hex
    prefix = f'permissions.{profile}'
    return ['--no-daemon', '-c', f'default_permissions="{profile}"',
            '-c', f'{prefix}.extends=":read-only"',
            '-c', f'{prefix}.filesystem={{{json.dumps(str(state), ensure_ascii=False)}="write"}}',
            '-c', f'{prefix}.network.enabled=true',
            '-c', f'{prefix}.network.domains={{}}',
            '-c', f'{prefix}.network.unix_sockets={{{json.dumps(str(socket), ensure_ascii=False)}="allow"}}']


def run_leader(app):
    here = context()
    executable = shutil.which(app)
    if not executable:
        raise SystemExit(f'{app} not found on PATH.')
    command = [executable]
    if app == 'codex':
        if sys.platform != 'darwin':
            raise SystemExit('The Codex socket permission launcher currently supports macOS only.')
        socket = local_socket(here)
        state = registry()
        if state.resolve() != state:
            raise SystemExit('Refusing to grant writes to a redirected team registry.')
        if not sys.stdin.isatty():
            raise SystemExit('Start rex-team codex from an interactive Rex shell to review permissions.')
        print(f'Codex leader: {executable} --no-daemon\n'
              f'Allow writes to: {state}\nAllow Rex socket: {socket}\n'
              'The project is read-only for direct shell commands, but Rex can run commands '
              'in other panes outside this sandbox. Only continue for trusted tasks.')
        if input('Grant these permissions for this launch? [y/N] ').strip().lower() not in ('y', 'yes'):
            raise SystemExit('Cancelled. Codex was not started.')
        state.mkdir(mode=0o700, parents=True, exist_ok=True)
        command.extend(codex_options(socket, state))
    os.execv(executable, command)


def launch(here, name, file, member):
    app = member['app']
    executable = shutil.which(app)
    if not executable:
        raise SystemExit(f'{app} not found on PATH.')
    instructions = (f'You are {name}. Wait for tasks from the team leader. Report back in your reply. '
                    'Route questions through the leader. Do not contact other workers or start teams.')
    if member.get('prompt'):
        instructions += '\n' + member['prompt']
    if app == 'pi':
        # OSC 7577 rejects newlines and oversized arguments in Pi's resume command.
        prompt_file = file.with_suffix('.prompt')
        command = [executable, '--append-system-prompt', str(prompt_file)]
    else:
        command = [executable, '-c', 'developer_instructions=' + json.dumps(instructions, ensure_ascii=False)]
    if 'block' in member:
        path = session_file(None, None, file, member)
        sid = saved_id(member)
        with path.open('rb') as log:
            header = json.loads(log.readline())
        meta = header if app == 'pi' else header['payload']
        if meta.get('id') != sid:
            raise SystemExit('Saved session ID does not match its log.')
        member.setdefault('cwd', meta['cwd'])
        member['sid'] = sid
        command.extend(['--session', sid] if app == 'pi' else ['resume', sid])
    if not Path(member['cwd']).is_dir():
        raise SystemExit('Original working directory no longer exists.')
    if app == 'pi':
        prompt_file.write_text(instructions, encoding='utf-8')
    split = rex('split', '-s', here['session_id'], '-b', here['block_id'],
                '--split=right', '--focus=false', '--label', name, '-c', member['cwd'],
                '--env', 'REX_TEAM_WORKER=1', '--json', '--', *command)
    block, = split['block_ids']
    process = call(['-s', here['session_id'], '-b', block], 'process')
    member.update(block=block, pid=process['child']['pid'])
    save(file, member)
    print(name, app, block)
    print(f'Leader prompt for {name}:\n{instructions}')


def closed_status(member):
    if saved_id(member):
        return 'closed'
    return 'closed (try resume by request tag)' if member.get('request') else 'closed (no saved session)'


def worker(here, member, panes):
    block = member['block']
    if block not in panes:
        raise SystemExit(closed_status(member))
    if block == here['block_id'] or member['window'] != here['window_id'] or panes[block] != here['window_id']:
        raise SystemExit('Worker outside the original window.')
    target = ['-s', here['session_id'], '-b', block]
    agent = status(target)
    if not agent or agent['app'] != member['app'] or agent['owner']['pid'] != member['pid']:
        raise SystemExit('Worker not ready or foreground app changed. Check its pane.')
    return target, agent


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action', required=True)
    sub.add_parser('doctor', help='Check this shell’s Rex access and registry permissions')
    sub.add_parser('setup', help='Link rex-team in ~/.local/bin without changing shell settings')
    sub.add_parser('pi', help='Launch a Pi leader in this pane')
    sub.add_parser('codex', help='Launch a Codex leader with temporary Rex permissions (macOS)')
    sub.add_parser('launch', help='Launch a leader').add_argument('agent', choices=['pi', 'codex'])
    sub.add_parser('list')
    for action in ('start', 'status', 'read', 'send', 'ask', 'close', 'resume', 'remove'):
        cmd = sub.add_parser(action)
        cmd.add_argument('name')
        if action == 'start':
            cmd.add_argument('--agent', choices=['pi', 'codex'], required=True)
            cmd.add_argument('--prompt', default='', help='Persistent role and responsibilities for this worker')
        if action in ('ask', 'send'):
            cmd.add_argument('message')
        if action == 'ask':
            cmd.add_argument('--timeout', type=int, default=120)
    args = parser.parse_args()
    if args.action == 'setup':
        return setup()
    if args.action == 'doctor':
        return doctor()
    if args.action in ('pi', 'codex', 'launch'):
        return run_leader(args.agent if args.action == 'launch' else args.action)
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}', getattr(args, 'name', 'list')):
        parser.error('Use a simple agent name, not a session or block ID.')
    if hasattr(args, 'message') and not args.message.strip():
        parser.error('Message cannot be empty.')
    if getattr(args, 'timeout', 1) <= 0:
        parser.error('Timeout must be positive.')
    here, folder = team()
    panes = {b['block_id']: b['window_id'] for b in
             rex('block', 'ls', '-s', here['session_id'], '--json')['blocks']}
    if args.action == 'list':
        for file in sorted(folder.glob('*.json')):
            member = json.loads(file.read_text())
            try:
                _, agent = worker(here, member, panes)
                state = agent['state']
            except SystemExit as error:
                state = str(error)
            print(file.stem, member['app'], member['block'], state, sep='\t')
        return

    file = folder / (args.name + '.json')
    # Serialize submissions per worker, not across the team.
    with file.with_suffix('.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit('Worker busy.')
        if args.action == 'start':
            if file.exists():
                raise SystemExit('Name already registered. Use resume or remove.')
            member = dict(app=args.agent, window=here['window_id'], cwd=os.getcwd(), prompt=args.prompt)
            return launch(here, args.name, file, member)
        if not file.exists():
            raise SystemExit('Not a member of this team.')
        member = json.loads(file.read_text())
        if args.action in ('resume', 'remove'):
            if member['window'] != here['window_id']:
                raise SystemExit('Run from the original window.')
            # A moved pane keeps its ID, even across Rex sessions.
            live = sp.check_output(['rex', 'block', 'ls', '-A', '-q', '--short=false'], text=True)
            if member['block'] in live.splitlines():
                raise SystemExit('Worker pane still exists. Close it first.')
            if args.action == 'remove':
                file.with_suffix('.prompt').unlink(missing_ok=True)
                file.unlink()
                return
            return launch(here, args.name, file, member)
        if args.action == 'status' and member['block'] not in panes:
            print(member['app'], closed_status(member))
            return
        target, agent = worker(here, member, panes)
        if args.action == 'status':
            session_file(target, agent, file, member, optional=True)
            print(agent['app'], agent['state'], agent['updated_at'])
            return
        if agent['state'] not in ('idle', 'done'):
            raise SystemExit('Worker busy or blocked: ' + agent['state'])
        if args.action == 'close':
            session_file(target, agent, file, member)
            sp.run(['rex', 'block', 'close', '-s', here['session_id'], member['block']], check=True)
        elif args.action == 'read':
            if 'request' not in member:
                raise SystemExit('No message from this leader yet.')
            read_reply(target, agent, file, member)
        else:
            message(target, agent, args, file, member)


if __name__ == '__main__':
    if sys.version_info < (3, 9):
        sys.exit('Rex Agent Team requires Python 3.9 or newer.')
    signal.signal(signal.SIGALRM, lambda *_: sys.exit('Timed out. Check peer status before retrying.'))
    try:
        main()
    except PermissionError as error:
        sys.exit(f'{error}. Check filesystem permissions; for a Codex leader, run rex-team codex in Rex.')
    except (OSError, ValueError, sp.CalledProcessError) as error:
        sys.exit(str(error))
