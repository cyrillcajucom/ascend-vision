"""Says the due reminders from Ascend Hub's Desk aloud. Hub keeps them; Vision only reads which are due."""
from __future__ import annotations

import http.client
import json
import logging
import threading
import urllib.request
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path

LOG = logging.getLogger(__name__)
LATE = timedelta(minutes=5)


def reminder_line(text: str, at: datetime, now: datetime) -> str:
    when = ''
    if now - at > LATE:
        days = (now.date() - at.date()).days
        day = '' if days == 0 else f'{at:%A} ' if days < 7 else f'{at:%B} {at.day} '
        when = f' from {day}{at:%H:%M}'
    text = text.strip()
    return f'Reminder{when}: {text}{"" if text.endswith((".", "!", "?")) else "."}'


class DeskReminders:
    """Asks the Agent Room every few seconds which reminders are due and says each one once; stops on close()."""

    def __init__(self, room_data: Path, announce, available: Callable[[], bool], poll_seconds: float = 20.0,
                 clock: Callable[[], datetime] = datetime.now, timeout_seconds: float = 3.0):
        self.info = Path(room_data) / 'server.json'
        self.announce, self.available, self.poll_seconds = announce, available, poll_seconds
        self.clock, self.timeout_seconds = clock, timeout_seconds
        self._said: set[tuple[str, str]] = set()
        # The room is on this computer; a system proxy must never see its token.
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name='desk-reminders', daemon=True)

    def start(self) -> None:
        self._thread.start()

    def close(self) -> None:
        self._stop.set()
        self._thread.join(timeout=self.timeout_seconds + 1)

    def step(self) -> None:
        if not self.available():
            return
        due = self._due()
        if due is None:
            return
        self._said &= {(id, since) for id, since, _, _ in due}
        now = self.clock()
        for id, since, text, at in due:
            if (id, since) not in self._said:
                self._said.add((id, since))  # before speaking: a voice that fails must not repeat it all day
                self.announce(reminder_line(text, at, now), urgent=True)

    def _due(self) -> list[tuple[str, str, str, datetime]] | None:
        """The due reminders, or None when the room is closed or its answer makes no sense."""
        try:
            info = json.loads(self.info.read_text(encoding='utf-8'))  # the port and token change with each start
            request = urllib.request.Request(f'http://127.0.0.1:{int(info["port"])}/desk/due',
                                             headers={'authorization': f'Bearer {info["token"]}'})
            with self._opener.open(request, timeout=self.timeout_seconds) as response:
                items = json.loads(response.read().decode('utf-8'))['due']
            if not isinstance(items, list):
                return None
        except (OSError, ValueError, TypeError, LookupError, http.client.HTTPException) as exc:
            LOG.debug('Desk reminders not read (%s)', type(exc).__name__)  # the message could hold the token
            return None
        due = []
        for item in items:
            try:
                at = datetime.fromisoformat(item['at']).astimezone().replace(tzinfo=None)
                if all(isinstance(item[key], str) and item[key].strip() for key in ('id', 'dueSince', 'text')):
                    due.append((item['id'], item['dueSince'], item['text'], at))
            except (LookupError, TypeError, ValueError, OSError):
                continue
        return due

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.step()
            except Exception as exc:  # A speech failure must not end the watcher.
                LOG.warning('Desk reminder step failed (%s)', type(exc).__name__)
            self._stop.wait(self.poll_seconds)
