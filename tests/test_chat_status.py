import sqlite3
import unittest
from unittest.mock import patch

from test_panel import panel
from test_ui_cycle import cycle


class ChatStatusTests(unittest.TestCase):
    def check_status(self, turns, queued=False, busy=False):
        with sqlite3.connect(':memory:') as db:
            db.executescript('''
                create table threads(id text, name text, model text, reasoning_effort text,
                                     archived integer, source text, thread_source text);
                create table thread_turns(thread_id text, turn_id text, status text, rollout_ordinal integer);
                create table queued_items(id text, thread_id text);
                create table thread_items(thread_id text, item_json text);
                insert into threads values('chat','Chat','gpt-6-astra','medium',0,'vscode','user');
            ''')
            # An unrelated active chat must not affect this chat's status.
            db.execute("insert into thread_turns values('other','other','inProgress',999)")
            for ordinal, status in turns:
                db.execute('insert into thread_turns values(?,?,?,?)', ('chat',str(ordinal),status,ordinal))
            if queued:
                db.execute("insert into queued_items values('queued','chat')")

            def tuples(database, sql, args=()):
                return db.execute(sql,args).fetchall()

            def mappings(database, sql, args=()):
                cursor=db.execute(sql,args)
                return [dict(zip([d[0] for d in cursor.description],row)) for row in cursor]

            with patch.object(panel,'query',side_effect=mappings), \
                 patch.object(cycle,'query',side_effect=tuples), patch.object(cycle,'THREAD','chat'):
                self.assertEqual(panel.chat('chat')['status'], 'busy' if busy else 'idle')
                self.assertEqual(panel.removed_queue_request({'threadId':'chat','prompt':'absent'}),not busy)
                if busy:
                    with self.assertRaises(RuntimeError):
                        cycle.require_idle()
                else:
                    cycle.require_idle()

    def test_newer_terminal_turn_supersedes_old_inprogress(self):
        for status in ('completed','failed','interrupted'):
            with self.subTest(status=status):
                self.check_status([(20,status),(10,'inProgress')])

    def test_latest_running_turn_remains_busy(self):
        self.check_status([(10,'inProgress'),(20,'completed'),(30,'inProgress')],busy=True)

    def test_queue_still_blocks_after_finished_turn(self):
        self.check_status([(10,'inProgress'),(20,'completed')],queued=True,busy=True)

    def test_empty_history_is_idle(self):
        self.check_status([])

    def test_latest_inprogress_does_not_expire_by_age(self):
        self.check_status([(1,'inProgress')],busy=True)
