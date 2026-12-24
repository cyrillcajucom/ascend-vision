import json
import logging
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from integrations.agent_room import room_data_folder
from integrations.desk_reminders import DeskReminders

TOKEN = 'a-made-up-token'
NOW = datetime(2026, 12, 23, 16, 1)  # a Wednesday, local time


def stamp(when):
    return when.astimezone(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def due(text='submit the log', at=NOW - timedelta(minutes=1), id='r1', noticed=None):
    """noticed: when the room saw that it was due, later than its time when the PC was off."""
    return {'id': id, 'text': text, 'at': stamp(at), 'dueSince': stamp(noticed or at)}


class Room:
    """A made-up Agent Room that answers GET /desk/due."""

    def __init__(self, folder: Path):
        self.folder, self.due, self.raw, self.asked = folder, [], None, []
        room = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                room.asked.append(self.path)
                allowed = self.headers.get('authorization') == f'Bearer {TOKEN}' and self.path == '/desk/due'
                body = (room.raw if room.raw is not None else json.dumps({'due': room.due}).encode()) if allowed else b'{}'
                self.send_response(200 if allowed else 401)
                self.send_header('content-length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True).start()
        self.info()

    def info(self, **changes):
        info = {'port': self.server.server_address[1], 'token': TOKEN, 'pid': 1, **changes}
        (self.folder / 'server.json').write_text(json.dumps(info), encoding='utf-8')

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def room(tmp_path):
    made = Room(tmp_path)
    yield made
    made.close()


def speaker(folder, here=lambda: True, now=lambda: NOW):
    said = []
    reminders = DeskReminders(folder, lambda line, urgent=False: said.append((line, urgent)), here, clock=now)
    return reminders, said


def test_a_due_reminder_is_said_once_and_gets_past_focus(room, tmp_path):
    reminders, said = speaker(tmp_path)
    room.due = [due()]
    reminders.step()
    reminders.step()
    assert said == [('Reminder: submit the log.', True)]


@pytest.mark.parametrize('at, line', [
    (NOW - timedelta(minutes=5), 'Reminder: submit the log.'),
    (NOW - timedelta(minutes=6), 'Reminder from 15:55: submit the log.'),
    (NOW - timedelta(days=2, minutes=1), 'Reminder from Monday 16:00: submit the log.'),
    (NOW - timedelta(days=9, minutes=1), 'Reminder from December 14 16:00: submit the log.'),
])
def test_a_late_one_says_when_it_was_due(room, tmp_path, at, line):
    reminders, said = speaker(tmp_path)
    room.due = [due(at=at, noticed=NOW)]
    reminders.step()
    assert said == [(line, True)]


def test_the_text_keeps_its_own_ending(room, tmp_path):
    reminders, said = speaker(tmp_path)
    room.due = [due('submit the log.', id='a'), due('is the log in?', id='b')]
    reminders.step()
    assert [line for line, _ in said] == ['Reminder: submit the log.', 'Reminder: is the log in?']


def test_nothing_is_said_while_the_owner_is_away(room, tmp_path):
    here = [False]
    reminders, said = speaker(tmp_path, here=lambda: here[0])
    room.due = [due(), due('call the printer', id='r2')]
    reminders.step()
    assert said == []
    room.due = room.due[:1]  # the other one was marked done on the phone
    here[0] = True
    reminders.step()
    assert [line for line, _ in said] == ['Reminder: submit the log.']


def test_a_repeating_one_is_said_again_when_it_is_due_again(room, tmp_path):
    now = [NOW]
    reminders, said = speaker(tmp_path, now=lambda: now[0])
    room.due = [due()]
    reminders.step()
    now[0] += timedelta(days=1)
    room.due = [due(at=now[0])]
    reminders.step()
    assert [line for line, _ in said] == ['Reminder: submit the log.'] * 2


def test_an_outage_does_not_make_it_say_things_twice(room, tmp_path):
    reminders, said = speaker(tmp_path)
    room.due = [due()]
    reminders.step()
    room.raw = b'not json'
    reminders.step()
    room.raw = None
    reminders.step()
    assert len(said) == 1


def test_the_port_and_token_are_read_again_every_time(room, tmp_path):
    reminders, said = speaker(tmp_path)
    room.due = [due()]
    room.info(token='an-old-one')
    reminders.step()
    assert said == [] and room.asked == ['/desk/due']
    room.info()
    reminders.step()
    assert len(said) == 1


@pytest.mark.parametrize('answer', [
    b'', b'[]', b'{"due": 3}', b'{"due": [3, {}, {"id": "r1", "text": 5, "at": "x", "dueSince": "x"}]}', b'\xff\xfe',
    b'{"due": [{"id": "r1", "text": "submit the log", "at": "yesterday", "dueSince": "x"}]}',
])
def test_a_broken_answer_stays_silent(room, tmp_path, answer):
    reminders, said = speaker(tmp_path)
    room.raw = answer
    reminders.step()
    assert said == []


def test_one_broken_reminder_does_not_hide_the_others(room, tmp_path):
    reminders, said = speaker(tmp_path)
    room.due = [{'id': 'r0', 'text': None, 'at': None, 'dueSince': None}, due()]
    reminders.step()
    assert len(said) == 1


@pytest.mark.parametrize('content', [None, '', '[]', '{}', '{"port": "x", "token": "t"}', '{"port": 1, "token": 5}'])
def test_no_room_or_a_broken_server_file_stays_silent(tmp_path, content):
    if content is not None:
        (tmp_path / 'server.json').write_text(content, encoding='utf-8')
    reminders, said = speaker(tmp_path)
    reminders.step()
    assert said == []


def test_a_closed_room_stays_silent(room, tmp_path):
    reminders, said = speaker(tmp_path)
    room.close()
    reminders.step()
    assert said == []


@pytest.mark.parametrize('token', [TOKEN, 'made-up\nsecret'])
def test_the_token_never_reaches_the_log(room, tmp_path, caplog, token):
    room.info(token=token)
    room.raw = b'not json'
    reminders, _ = speaker(tmp_path)
    reminders.poll_seconds = 0.01
    with caplog.at_level(logging.DEBUG):
        reminders.start()
        threading.Event().wait(0.2)
        reminders.close()
    assert 'made-up' not in caplog.text


def test_a_failing_voice_does_not_end_the_watcher(room, tmp_path):
    said = threading.Event()

    def announce(line, urgent=False):
        if 'first' in line:
            raise RuntimeError('no speaker')
        said.set()
    reminders = DeskReminders(tmp_path, announce, lambda: True, poll_seconds=0.01, clock=lambda: NOW)
    room.due = [due('first')]
    reminders.start()
    try:
        threading.Event().wait(0.1)
        room.due = [due('second', id='r2')]
        assert said.wait(5)
    finally:
        reminders.close()


def test_where_the_room_keeps_its_data():
    git = lambda *_: 'D:/code/ascend-vision/.git\n'  # noqa: E731
    assert room_data_folder('', git) == Path('D:/code/ascend_hub/.sites-runtime/agent-room')
    assert room_data_folder('E:/hub/agent-room', git) == Path('E:/hub/agent-room')
    assert room_data_folder('', lambda *_: None) is None
