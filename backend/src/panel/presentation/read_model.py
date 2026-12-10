"""HTTP v3 projection from panel records and Desktop observations."""
import json
from dataclasses import asdict
import threading
import uuid

from panel.entry.api import (CatalogEntry, DependencyError, DesktopFreshness, DesktopSample, Mode,
                             PanelContent, Readiness, RunSummary, Snapshot, UnavailableReason)
from panel.presentation.availability import command_availability

from panel.modules.execution.domain.cancellation import CancellationBlock
from panel.modules.execution.domain.state import ATTENTION, MISSING_RECEIPT_ERROR, OUTCOME_UNKNOWN, TERMINAL as TERMINAL_RUNS, terminal_status

RECENT_FINISHED = 10


class PanelReadModel:
    def __init__(self, *, cache, check, modes, chats, actions, records, cancellation_view,
                 title, readiness, now, unavailable_error, recoverable_errors, logger, capture=None):
        self.capture = capture
        self.cache, self.check, self.modes = cache, check, modes
        self.chats, self.actions, self.records = chats, actions, records
        self.cancellation_view, self.title = cancellation_view, title
        self.readiness, self.now = readiness, now
        self.unavailable_error, self.recoverable_errors, self.logger = unavailable_error, recoverable_errors, logger

    def runs(self, local=None):
        if local is None and self.capture is not None:
            local = self.capture()
        view = self.cancellation_view if local is None else (
            lambda key: self.cancellation_view(key, records=local))
        return project_runs(self.records if local is None else local, view, self.title, self.unavailable_error,
                            self.recoverable_errors, self.logger)

    def content(self, modes):
        local = self.capture() if self.capture is not None else None
        chats = self.chats() if local is None else self.chats(local=local)
        actions = self.actions()
        runs = self.runs(local) if local is not None else self.runs()
        model = PanelContent(
            modes, tuple(chats), tuple(catalog_entries(actions)), tuple(runs),
            active_execution_threads=local.active_threads if local is not None else frozenset(),
            cancelling_threads=local.cancelling_threads if local is not None else frozenset(),
        )
        return model, local.revision if local is not None else None

    def snapshot(self):
        return self.cache.snapshot(check=self.check, modes=self.modes, content=self.content,
                                   actions=self.actions, readiness=self.readiness,
                                   now=self.now, unavailable_error=self.unavailable_error)


def visible_error(error):
    # Older versions persisted the CLI's stderr or the command in TimeoutExpired.
    if isinstance(error, str) and error != MISSING_RECEIPT_ERROR:
        if error.startswith('Queue delivery uncertain:') or (error.startswith('Command ') and '--message' in error):
            return 'Не удалось подтвердить доставку запроса в Desktop.'
    return error


def apply_delivery_view(state, journal):
    state.update(phase=journal['phase'], error=journal.get('error', state.get('error')),
                 executionTarget=journal.get('target'))
    status = terminal_status(state['status'], journal.get('phase'))
    if status in TERMINAL_RUNS:
        state.update(status=status, turnStatus=journal.get('turnStatus'))
        if status in ('completed_group', 'failed_group') and journal.get('restorationError'):
            state['error'] = journal['restorationError']
    elif state.get('desktopStatus') in ('queued', 'running'):
        status = 'desktop_queued' if state['desktopStatus'] == 'queued' else 'running'
        state.update(status=status, phase=status, error=None)
    elif journal['phase'] == OUTCOME_UNKNOWN:
        state.update(status=ATTENTION, error=None)


def apply_cancellation_view(state):
    operation = state.get('cancelOperation') or {}
    if operation.get('status') == 'deleted':
        state.update(status='cancelled', phase='cancelled', error=None)
    elif operation.get('status') == 'stopped':
        state.update(status='failed_group', phase='failed_group', turnStatus='interrupted', error=None)


def project_runs(records, cancellation_view, title, unavailable_error, recoverable_errors, logger):
    result = []
    finished = 0
    for key in records.keys():
        try:
            cancellation_reason = None
            state = records.request(key)
            execution = state.get('action', {}).get('execution')
            state['executionTarget'] = [execution['model'], execution['effort']] if execution and state.get('changeModel', True) else None
            journal = records.delivery(key)
            if journal is not None:
                apply_delivery_view(state, journal)
            cancellation = records.cancellation(key)
            if cancellation is not None:
                state['cancelOperation'] = cancellation
                apply_cancellation_view(state)
            if state['status'] in TERMINAL_RUNS:
                if finished >= RECENT_FINISHED:
                    continue
                finished += 1
            else:
                try:
                    state.update(cancellation_view(state['requestId']))
                    if state.get('cancelBlock') is CancellationBlock.MARKER_NOT_VISIBLE:
                        cancellation_reason = UnavailableReason.DELETE_MARKER_UNAVAILABLE
                    apply_cancellation_view(state)
                except recoverable_errors:
                    cancellation_reason = UnavailableReason.CANCEL_OBSERVATION_UNAVAILABLE
                    state['cancelUnavailable'] = 'Состояние отмены пока недоступно'
            if not state.get('chatTitle'):
                state['chatTitle'] = title(state['threadId'])
            if records.paused(state.get('threadId')):
                state['queuePaused'] = True
            fields = {
                'threadId': 'thread_id', 'actionId': 'action_id', 'phase': 'phase',
                'changeModel': 'change_model', 'error': 'error', 'executionTarget': 'execution_target', 'turnStatus': 'turn_status',
                'createdAt': 'created_at', 'cancelOperation': 'cancel_operation',
                'cancelKind': 'cancel_kind', 'cancelUnavailable': 'cancel_unavailable', 'queuePaused': 'queue_paused',
            }
            details = {name: state[key] for key, name in fields.items() if key in state}
            if 'error' in details:
                details['error'] = visible_error(details['error'])
            if 'requestId' not in state:
                details['omit_request_id'] = True
            details.update(action_label=state.get('action', {}).get('label', state.get('actionId')),
                           has_prompt=bool(state.get('prompt')), terminal=state['status'] in TERMINAL_RUNS)
            result.append(RunSummary(state.get('requestId', key), state['chatTitle'], state['status'], details,
                                     cancellation_reason))
        except unavailable_error:
            raise
        except (OSError, ValueError, KeyError):
            logger.exception('Cannot read request journal %s', key)
            result.append(RunSummary(key, 'Журнал запроса недоступен', ATTENTION,
                                     {'error': 'Не удалось прочитать журнал на Mac'}))
    return result


def catalog_entries(definitions):
    for definition in definitions:
        fields = ('id', 'label', 'prompt', 'model', 'effort', 'execution')
        yield CatalogEntry(*(definition[key] for key in fields),
                           {key: value for key, value in definition.items() if key not in fields})


class SnapshotCache:
    def __init__(self, notice=None, on_sample=None):
        self.notice = notice if notice is not None else lambda message: print(message, flush=True)
        self.on_sample = on_sample
        self.lock = threading.Lock()
        self.epoch = str(uuid.uuid4())
        self.revision = 0
        self.last_good = None
        self.last_database_error = None

    def snapshot(self, *, check, modes, content, actions, readiness, now, unavailable_error):
        with self.lock:
            self.revision += 1
            try:
                check()
                available_modes = tuple(Mode(*row) for row in modes())
                model, local_revision = content(available_modes)
                report = readiness()
                observed = Readiness(report['ready'], report.get('code', ''), report.get('message', ''),
                                     report.get('checkedAt'))
                observed_at = now()
                self.last_good = model, observed_at, local_revision
                if self.last_database_error:
                    self.notice('Codex databases available again')
                    self.last_database_error = None
                error = None
            except unavailable_error as unavailable:
                error = DependencyError(unavailable.database, unavailable.path, unavailable.cause)
                if error != self.last_database_error:
                    self.notice('Waiting for Codex data: ' + json.dumps(asdict(error), ensure_ascii=False))
                    self.last_database_error = error
                if self.last_good is None:
                    model = PanelContent(modes=tuple(Mode(*row) for row in modes()),
                                         actions=tuple(catalog_entries(actions())))
                    observed_at, local_revision = None, None
                else:
                    model, observed_at, local_revision = self.last_good
                observed = Readiness(False, 'codex_data_unavailable',
                                     'Панель работает · ждём данные Codex · повтор через 5 с')
            if error is None:
                sample = DesktopSample(DesktopFreshness.FRESH, checked_at=observed_at, observed_at=observed_at)
            else:
                freshness = DesktopFreshness.STALE if observed_at is not None else DesktopFreshness.UNOBSERVED
                sample = DesktopSample(freshness, checked_at=now(), observed_at=observed_at)
            if self.on_sample is not None:
                self.on_sample(sample)
            return Snapshot(self.epoch, self.revision, model, observed, desktop=sample,
                            local_revision=local_revision, dependency_error=error,
                            command_availability=command_availability(model, sample, observed))
