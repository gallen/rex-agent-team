"""Run from the skill directory with python3 -B scripts/test_team.py; no live Rex required."""
from datetime import datetime, timezone
import json
import time
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from team import (launch, local_socket, main, read_reply, reply, run_leader,
                  saved_id, session_file, setup, team, worker)


user = {'role': 'user', 'content': [{'text': '[test] hello'}]}
pi = [{'type': 'message', 'message': user},
      {'type': 'message', 'message': {'role': 'assistant', 'stopReason': 'stop', 'content': [
          {'type': 'text', 'text': 'OK'}]}}]
codex = [{'type': 'response_item', 'payload': user},
         {'type': 'event_msg', 'payload': {'type': 'task_complete', 'last_agent_message': 'OK'}}]

for app, rows in [('pi', pi), ('codex', codex)]:
    assert reply(rows, app, '[test]') == 'OK'
    assert reply(rows, app, '[different]') is None
    assert reply(rows[:1], app, '[test]') is None
    try:
        reply(rows + rows, app, '[test]')
    except SystemExit as error:
        assert 'Concurrent' in str(error)
    else:
        raise AssertionError('Accepted ambiguous reply')


def rejected(fn, *args):
    try:
        fn(*args)
    except SystemExit as exc:
        assert exc.code != 0
    else:
        raise AssertionError('Expected rejection')


here = dict(block_id='leader', session_id='session', window_id='window')
with patch('team.shutil.which', return_value=None), patch('team.rex') as rex:
    rejected(team)
    rex.assert_not_called()
with patch('team.shutil.which', return_value='/bin/rex'), patch.dict(os.environ, REX_BLOCK=''):
    rejected(team)
with patch('team.shutil.which', return_value='/bin/rex'), patch('team.rex', return_value=here), \
        patch.dict(os.environ, REX_BLOCK='leader', REX_TEAM_WORKER='1'):
    rejected(team)

with TemporaryDirectory() as tmp, patch.dict(os.environ, HOME=tmp), patch('builtins.print'):
    setup()
    setup()
    link = Path(tmp) / '.local/bin/rex-team'
    assert link.is_symlink() and link.resolve() == Path(__file__).with_name('team.py').resolve()
    link.unlink()
    link.write_text('existing')
    rejected(setup)
    assert link.read_text() == 'existing'

    socket = Path(tmp).resolve() / 'Application Support/rex.sock'
    with patch.object(Path, 'is_socket', return_value=True):
        assert local_socket({'endpoint': socket.as_uri().replace('file:', 'unix:')}) == socket
        rejected(local_socket, {'endpoint': 'https://example.invalid/socket'})
    state = Path(tmp).resolve() / '.local/state/rex-agent-team'
    with patch('team.context', return_value=here), patch('team.local_socket', return_value=socket), \
            patch('team.shutil.which', side_effect=lambda app: '/bin/' + app), \
            patch('team.sys.platform', 'darwin'), patch('team.sys.stdin.isatty', return_value=True), \
            patch('team.registry', return_value=state), patch('team.os.execv') as launch_command:
        with patch('builtins.input', return_value=''):
            rejected(run_leader, 'codex')
        launch_command.assert_not_called()
        assert not state.exists()
        with patch('builtins.input', return_value='yes'):
            run_leader('codex')
        command = launch_command.call_args.args[1]
        assert command[:2] == ['/bin/codex', '--no-daemon']
        assert any(x.endswith('.extends=":read-only"') for x in command)
        assert any(x.endswith(f'.network.unix_sockets={{"{socket}"="allow"}}') for x in command)
        assert any(x.endswith(f'.filesystem={{"{state}"="write"}}') for x in command)
        assert any(x.endswith('.network.domains={}') for x in command)
        assert not any('dangerous' in x for x in command)
        run_leader('pi')
        launch_command.assert_called_with('/bin/pi', ['/bin/pi'])

member = dict(block='worker', app='pi', window='window', pid=42)
panes = {'worker': 'window'}
agent = dict(app='pi', owner={'pid': 42}, state='working')
with patch('team.status', return_value=agent):
    rejected(worker, here, member, {'worker': 'other'})
    rejected(worker, here, dict(member, pid=43), panes)
    rejected(worker, here, dict(member, app='codex'), panes)

with TemporaryDirectory() as tmp, patch('team.team', return_value=(here, Path(tmp))), \
        patch('team.rex', return_value={'blocks': [{'block_id': 'worker', 'window_id': 'window'}]}), \
        patch('team.status', return_value=agent), patch('team.message') as send, patch('team.sp.run') as run:
    (Path(tmp) / 'dev.json').write_text(json.dumps(member))
    for command in (['ask', 'outsider', 'hi'], ['send', 'dev', 'hi'], ['close', 'dev']):
        with patch.object(sys, 'argv', ['team.py', *command]):
            rejected(main)
    send.assert_not_called()
    run.assert_not_called()
    agent['state'] = 'done'
    file = Path(tmp) / 'dev.json'
    with patch.object(sys, 'argv', ['team.py', 'close', 'dev']), patch('team.session_file'):
        main()
    run.assert_called_once_with(['rex', 'block', 'close', '-s', 'session', 'worker'], check=True)
    assert file.exists()
    for action in ('resume', 'remove'):
        with patch.object(sys, 'argv', ['team.py', action, 'dev']), patch('team.sp.check_output', return_value='worker\n'):
            rejected(main)
    with patch.object(sys, 'argv', ['team.py', 'remove', 'dev']), patch('team.sp.check_output', return_value=''):
        main()
    assert not file.exists()

sid = '01a29462-c501-73e0-96ce-c86b418e4461'
with TemporaryDirectory() as tmp, patch('team.shutil.which', return_value='/bin/agent'), \
        patch('team.rex', return_value={'block_ids': ['new']}) as split, \
        patch('team.call', return_value={'child': {'pid': 99}}):
    file = Path(tmp) / 'dev.json'
    rejected(launch, here, 'dev', file, member.copy())
    split.assert_not_called()
    for app, flag in [('pi', '--session'), ('codex', 'resume')]:
        prompt = 'Review "café".\nDo not edit.'
        file.unlink(missing_ok=True)
        with patch('team.team', return_value=(here, Path(tmp))), \
                patch.object(sys, 'argv', ['team.py', 'start', 'dev', '--agent', app, '--prompt', prompt]):
            split.return_value = {'blocks': [], 'block_ids': ['new']}
            with patch('builtins.print') as output:
                main()
        startup = split.call_args.args[-2:]
        option, value = startup
        if app == 'pi':
            assert option == '--append-system-prompt'
            assert Path(value) == file.with_suffix('.prompt')
            value = Path(value).read_text(encoding='utf-8')
        else:
            assert option == '-c' and value.startswith('developer_instructions=')
            value = json.loads(value.split('=', 1)[1])
        assert 'You are dev.' in value and value.endswith(prompt)
        output.assert_called_with(f'Leader prompt for dev:\n{value}')
        assert json.loads(file.read_text())['prompt'] == prompt
        with patch('team.team', return_value=(here, Path(tmp))), \
                patch.object(sys, 'argv', ['team.py', 'send', 'dev', 'Check this']), \
                patch('team.status', return_value=dict(app=app, owner={'pid': 99}, state='idle')), \
                patch('team.session_file', return_value=file), patch('team.submit') as submit:
            split.return_value['blocks'] = [dict(block_id='new', window_id='window')]
            main()
            tag = json.loads(file.read_text())['request']['tag']
            assert submit.call_args.args[-1] == tag + ' Check this'

        log = Path(tmp) / f'old-{sid}.jsonl'
        header = dict(id=sid, cwd=tmp)
        log.write_text(json.dumps(header if app == 'pi' else {'payload': header}) + '\n')
        old = json.loads(file.read_text())
        old['request'] = {'file': log.name, 'tag': 'original'}
        assert saved_id(old) == sid
        with patch('team.find_log', return_value=log):
            launch(here, 'dev', file, old)
        assert split.call_args.args[-2:] == (flag, sid)
        assert split.call_args.args[-4:-2] == startup
        restored = json.loads(file.read_text())
        assert restored['pid'] == 99 and restored['block'] == 'new'
        assert restored['sid'] == sid and restored['request']['tag'] == 'original'


# Simulate missing OSC 7577 for both a live reply and a manually closed pane.
for app in ('pi', 'codex'):
    with TemporaryDirectory() as tmp, patch.dict(os.environ, HOME=tmp, CODEX_HOME=tmp + '/.codex'), \
            patch('team.call', return_value={'records': []}) as call:
        file = Path(tmp) / 'teams/leader/dev.json'
        file.parent.mkdir(parents=True)
        tag = '[Team leader 012345abcdef]'
        sent = time.time()
        request = dict(tag=tag, offset=0, sent_at=sent)
        original = dict(member, app=app, cwd=tmp, request=request)
        file.write_text(json.dumps(original))
        target = ['-b', 'worker']
        current = dict(agent, app=app, state='done')

        def fixture(identity, cwd=tmp, role='user', stamp=sent):
            meta = dict(id=identity, cwd=cwd)
            timestamp = datetime.fromtimestamp(stamp, timezone.utc).isoformat()
            msg = dict(role=role, content=[dict(type='input_text' if app == 'codex' else 'text',
                                                 text=tag + ' hello')])
            if app == 'pi':
                path = Path(tmp) / f'.pi/agent/sessions/project/date_{identity}.jsonl'
                rows = [dict(type='session', **meta), dict(type='message', message=msg, timestamp=timestamp), pi[-1]]
            else:
                path = Path(tmp) / f'.codex/sessions/2026/12/20/rollout-date-{identity}.jsonl'
                rows = [dict(type='session_meta', payload=meta),
                        dict(type='response_item', payload=msg, timestamp=timestamp), codex[-1]]
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(''.join(json.dumps(row) + '\n' for row in rows))
            return path

        fixture(sid, cwd='/another-project')
        rejected(session_file, target, current, file, original.copy())
        fixture(sid, role='assistant')
        rejected(session_file, target, current, file, original.copy())
        fixture(sid, stamp=sent - 600)
        rejected(session_file, target, current, file, original.copy())
        path = fixture(sid)
        other = '01a29462-c501-73e0-96ce-c86b418e4462'
        duplicate = fixture(other)
        rejected(session_file, target, current, file, original.copy())
        duplicate.unlink()
        claimed = file.parent / 'other.json'
        claimed.write_text(json.dumps({'sid': sid}))
        rejected(session_file, target, current, file, original.copy())
        claimed.unlink()
        with patch('builtins.print') as output:
            read_reply(target, current, file, original.copy())
            output.assert_called_with('OK')
        cached = json.loads(file.read_text())
        assert cached['sid'] == sid
        with patch('team.recover_id') as scan:
            assert session_file(target, current, file, cached) == path
            scan.assert_not_called()
        marker = '--session' if app == 'pi' else 'resume'
        call.return_value = {'records': [dict(chosen=True, program=app, owner=current['owner'],
                                              command=[app, marker, other])]}
        rejected(session_file, target, current, file, cached)
        legacy = dict(original, request=dict(tag=tag, offset=0))
        file.write_text(json.dumps(legacy))
        with patch('team.shutil.which', return_value='/bin/agent'), \
                patch('team.rex', return_value={'block_ids': ['new']}) as split, patch('builtins.print'):
            call.return_value = {'child': {'pid': 99}}
            launch(here, 'dev', file, legacy)
            assert split.call_args.args[-2:] == (marker, sid)
            assert json.loads(file.read_text())['sid'] == sid
