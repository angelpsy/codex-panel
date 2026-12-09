"""Read-only adapter for SQLite schemas owned by Codex Desktop."""
from contextlib import closing
import json
import sqlite3

DB_TABLES = {
    'state_5.sqlite': 'threads',
    'thread_history_1.sqlite': 'thread_turns',
    'queue_1.sqlite': 'queued_items',
}
from panel.modules.execution.domain.execution import TURN_FINISHED


def query(home, database, sql, args=(), *, timeout=3, mappings=False):
    uri = (home / database).as_uri() + '?mode=ro'
    with closing(sqlite3.connect(uri, uri=True, timeout=timeout)) as connection:
        if mappings:
            connection.row_factory = sqlite3.Row
        rows = connection.execute(sql, args).fetchall()
        return [dict(row) for row in rows] if mappings else rows


def active_turn(query, thread_id):
    return query(
        'thread_history_1.sqlite',
        "select turn_id from (select turn_id,status from thread_turns where thread_id=? "
        "order by rollout_ordinal desc limit 1) where status='inProgress'",
        (thread_id,),
    )


def queued_items(query, thread_id, queue_id=None):
    sql, args = 'select id from queued_items where thread_id=?', (thread_id,)
    if queue_id is not None:
        sql += ' and id=?'
        args += (queue_id,)
    return query('queue_1.sqlite', sql, args)


def matching_turns(query, thread_id, prompt, after):
    rows = query(
        'thread_history_1.sqlite',
        'select turn_id,item_json from thread_items where thread_id=? and rollout_ordinal>?',
        (thread_id, after),
    )
    matches = set()
    for row in rows:
        turn_id, raw = row if not isinstance(row, dict) else (row['turn_id'], row['item_json'])
        item = json.loads(raw)
        if item.get('type') == 'userMessage' and any(
            part.get('type') == 'text' and part.get('text') == prompt
            for part in item.get('content', [])
        ):
            matches.add(turn_id)
    return matches


def turn_status_rows(query, thread_id, turn_id):
    return query('thread_history_1.sqlite',
                 'select status from thread_turns where thread_id=? and turn_id=?',
                 (thread_id, turn_id))
