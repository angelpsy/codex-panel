#!/usr/bin/env python3
"""Fake Desktop and queue CLI for the process-level SQLite rehearsal."""
from pathlib import Path
import json
import os
import sqlite3
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'backend/src'))

from panel.adapters.outbound.desktop import DesktopClient


class FakeDesktop(DesktopClient):
    def open_chat(self):
        pass

    def preset(self, name, values=None):
        trace = self.home / 'ui-effects'
        with trace.open('a') as stream:
            stream.write(name + '\n')
        if name in ('stop_turn', 'delete_queue'):
            if name == 'stop_turn':
                from panel.adapters.outbound.sqlite_store import SQLiteStore
                args = values['guardArgs']
                with SQLiteStore(args[args.index('--sqlite') + 1]).snapshot() as tx:
                    if tx.chat(self.thread_id, 'paused') is None:
                        raise RuntimeError('Stop reached the bridge before the pause committed')
            result = subprocess.run(
                [sys.executable, '-B', str(ROOT / 'src/cancellation.py'), '--guard',
                 *values['guardArgs'], 'marker'], capture_output=True, text=True, timeout=5,
            )
            if result.returncode or result.stdout.strip() != 'OK':
                raise RuntimeError('Guard did not accept the fixture target')
            if name == 'delete_queue':
                with sqlite3.connect(self.home / 'queue_1.sqlite') as conn:
                    conn.execute('DELETE FROM queued_items WHERE id=?', ('queued',))
            else:
                with sqlite3.connect(self.home / 'thread_history_1.sqlite') as conn:
                    conn.execute("UPDATE thread_turns SET status='interrupted' WHERE turn_id='running'")
            return
        if name == 'review':
            selected = ('gpt-6-astra', 'xhigh')
        elif values['effort'] == 'Medium':
            selected = ('gpt-6-astra', 'medium')
        else:
            selected = self.target
        with sqlite3.connect(self.home / 'state_5.sqlite') as conn:
            conn.execute('UPDATE threads SET model=?,reasoning_effort=? WHERE id=?',
                         (*selected, self.thread_id))


def fake_queue(home, thread, prompt):
    with sqlite3.connect(home / 'thread_history_1.sqlite') as db:
        ordinal = db.execute('SELECT COALESCE(MAX(rollout_ordinal),0)+1 FROM thread_items').fetchone()[0]
        db.execute('INSERT INTO thread_items VALUES (?,?,?,?)', (thread, 'fixture-turn',
            json.dumps({'type': 'userMessage', 'content': [{'type': 'text', 'text': prompt}]}), ordinal))
        db.execute('INSERT INTO thread_turns VALUES (?,?,?,?)', (thread, 'fixture-turn', 'completed', ordinal))
    print('Queued message aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa for thread ' + thread)


def main():
    args = sys.argv[1:]
    if args[0] == '--fake-queue':
        fake_queue(Path(args[1]), args[4], args[6])
        return
    if args[0] == '--crash-runtime':
        from dataclasses import replace
        from panel.modules.execution.application.submit import SubmitAction
        from panel.bootstrap.container import build_application
        from panel.bootstrap.settings import Settings
        from panel.bootstrap import container, local_services

        crash, root, data, home, cli, database, thread, request = args[1:]
        container.DesktopClient = FakeDesktop
        if crash == 'after-send':
            from panel.adapters.outbound.queue import CliDelivery
            original_send = CliDelivery.send

            def send_and_exit(self, thread, envelope):
                original_send(self, thread, envelope)
                os._exit(71)

            CliDelivery.send = send_and_exit
        elif crash == 'after-receipt':
            from panel.adapters.outbound.sqlite_runtime import SQLiteStepStore
            original_commit = SQLiteStepStore.commit

            def commit_and_exit(self, session, **updates):
                result = original_commit(self, session, **updates)
                if any(item.phase == 'desktop_queued' for item in (updates.get('deliveries') or {}).values()):
                    os._exit(72)
                return result

            SQLiteStepStore.commit = commit_and_exit
        settings = replace(Settings.local(), root=Path(root), data=Path(data), codex_home=Path(home),
                           cli=cli, database=Path(database))
        app = build_application(settings)
        app.credentials.value = 'fixture'
        context = app.access.identify('fixture')
        app.api.execute(context, SubmitAction(request, thread, 'review-quality'))
        while app.runtime.executor_busy(thread):
            time.sleep(.01)
        app.runtime.join()
        raise SystemExit('Fixture did not reach the crash point')
    raise SystemExit('Expected fixture-only subprocess command')


if __name__ == '__main__':
    main()
