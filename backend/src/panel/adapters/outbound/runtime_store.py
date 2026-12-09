"""SQLite work selection and process locks adapted to scheduler IDs."""
from panel.adapters.outbound.recovery_files import available
from panel.modules.execution.domain.state import OUTCOME_UNKNOWN
from panel.runtime.ports import QueueWork, RecoveryCandidate, SavedWork


class WorkLeases:
    def __init__(self, data):
        self.data = data

    def scheduling(self, thread):
        return available(self.data / f'thread-{thread}.lock')

    def prepare_worker(self, request_id):
        (self.data / request_id).mkdir(exist_ok=True)

    def worker(self, request_id):
        return available(self.data / request_id / 'worker.lock')


class SQLiteWorkStore:
    def __init__(self, records):
        self.records = records

    def next_pending(self, thread):
        return next((QueueWork(key, thread) for key, state in self.records.pending(thread, for_execution=True)
                     if state['status'] != OUTCOME_UNKNOWN), None)

    def recovery_candidates(self):
        return [RecoveryCandidate(QueueWork(key, state['threadId']), state['status'] == OUTCOME_UNKNOWN)
                for key, state in self.records.pending(for_execution=True)]

    def unsent(self, request_id):
        return self.records.unsent(request_id)

    def session(self, thread):
        state = self.records.active_session(thread)
        if state is None:
            return None
        return SavedWork(QueueWork(state['anchor'], thread), state['not_before'])

    def due(self, now):
        return [thread for thread, _ in self.records.due_sessions(now)]

    def mark_attention(self, request_id, error):
        self.records.mark_unsent_attention(request_id, error)
