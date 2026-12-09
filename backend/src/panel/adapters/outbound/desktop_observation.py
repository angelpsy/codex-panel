"""Read-only evidence from the queue and history owned by Codex Desktop."""
from pathlib import Path
import sqlite3
import time
from typing import Optional

from panel.modules.execution.application.execution_ports import HistoryMatch, RemovalCheckpoint, TurnObservation
from panel.modules.execution.domain.execution import TURN_FINISHED
from panel.modules.shared.profile import ExecutionProfile
from panel.adapters.outbound.desktop import profile_settings
from panel.adapters.outbound.codex_data import active_turn, matching_turns, queued_items, turn_status_rows


class DesktopObservations:
    def __init__(self, query):
        self.query = query

    @staticmethod
    def column(row, name, index=0):
        return row[name] if isinstance(row, dict) else row[index]

    def profile(self, thread):
        return ExecutionProfile(*profile_settings(self.query, thread))

    def queued(self, thread, queue_id=None):
        return frozenset(self.column(row, 'id') for row in queued_items(self.query, thread, queue_id))

    def history_checkpoint(self, thread):
        row, = self.query('thread_history_1.sqlite',
                          'select coalesce(max(rollout_ordinal),-1) as ordinal from thread_items where thread_id=?',
                          (thread,))
        return self.column(row, 'ordinal')

    def match_history(self, thread, prompt, after):
        return HistoryMatch(frozenset(matching_turns(self.query, thread, prompt, after)))

    def observe_status(self, thread, turn):
        rows = turn_status_rows(self.query, thread, turn)
        status = self.column(rows[0], 'status') if rows else None
        return TurnObservation(turn, status, time.monotonic())

    def active(self, thread):
        return tuple(self.column(row, 'turn_id') for row in active_turn(self.query, thread))

    def removal_checkpoint(self, thread, queue_id, after) -> Optional[RemovalCheckpoint]:
        """Identify a caught-up, idle observation with this native queue item absent."""
        try:
            queue = self.query('queue_1.sqlite', """
                SELECT revision FROM queued_thread_revisions
                WHERE thread_id=? AND NOT EXISTS (
                    SELECT 1 FROM queued_items WHERE thread_id=? AND id=?
                )
            """, (thread, thread, queue_id))
            if len(queue) != 1 or (isinstance(queue[0], dict) and 'revision' not in queue[0]):
                return None

            history = self.query('thread_history_1.sqlite', """
                SELECT next_rollout_byte_offset AS offset, next_rollout_ordinal AS ordinal,
                       (SELECT status FROM thread_turns WHERE thread_id=?
                          ORDER BY rollout_ordinal DESC LIMIT 1) AS latest_status
                FROM thread_history_projection_state
                WHERE thread_id=? AND NOT EXISTS (
                    SELECT 1 FROM thread_realtime_items WHERE thread_id=?
                    AND rollout_ordinal >= next_rollout_ordinal
                )
            """, (thread, thread, thread))
            if len(history) != 1 or (isinstance(history[0], dict) and 'ordinal' not in history[0]):
                return None
            cursor = history[0]
            offset = self.column(cursor, 'offset')
            ordinal = self.column(cursor, 'ordinal', 1)
            status = self.column(cursor, 'latest_status', 2)
            if (status is not None and status not in TURN_FINISHED) or ordinal <= after:
                return None

            rollout = self.query('state_5.sqlite', 'SELECT rollout_path FROM threads WHERE id=?', (thread,))
            if len(rollout) != 1:
                return None
            rollout_path = self.column(rollout[0], 'rollout_path')
            if not rollout_path:
                return None
            path = Path(rollout_path)
            if not path.is_absolute():
                return None
            stat = path.stat()
            if stat.st_size != offset:
                return None
            return (self.column(queue[0], 'revision'), ordinal, stat.st_dev, stat.st_ino,
                    stat.st_size, stat.st_mtime_ns)
        except (OSError, sqlite3.OperationalError):
            return None
