"""Serialization of public v3 responses from internal application results."""
from dataclasses import asdict

from panel.entry.api import Admission, Cancellation, QueueClear, QueueRetry, Reconciliation


def chat_v3(chat):
    return {'id': chat.metadata.id, 'title': chat.title, 'model': chat.metadata.model,
            'reasoning_effort': chat.metadata.reasoning, 'status': 'busy' if chat.busy else 'idle',
            'pinned': chat.pinned, 'queuePaused': chat.paused}


RUN_FIELDS = {
    'thread_id': 'threadId', 'action_id': 'actionId', 'phase': 'phase',
    'error': 'error', 'execution_target': 'executionTarget', 'turn_status': 'turnStatus',
    'created_at': 'createdAt', 'cancel_operation': 'cancelOperation', 'cancel_kind': 'cancelKind',
    'cancel_unavailable': 'cancelUnavailable', 'queue_paused': 'queuePaused',
    'change_model': 'changeModel', 'has_prompt': 'hasPrompt', 'terminal': 'terminal',
}


def run_v3(run):
    result = {'status': run.status, 'chatTitle': run.chat_title}
    if not run.details.get('omit_request_id'):
        result['requestId'] = run.request_id
    for name, key in RUN_FIELDS.items():
        if name in run.details:
            result[key] = run.details[name]
    if 'action_label' in run.details:
        result['action'] = {'label': run.details['action_label']}
    return result


def action_v3(action):
    return dict(action.extensions, id=action.action_id, label=action.label, prompt=action.prompt_name,
                model=action.model, effort=action.reasoning, execution=action.binding)


def snapshot_v3(snapshot):
    content = snapshot.content
    report = snapshot.readiness
    readiness = {'ready': report.ready, 'code': report.code, 'message': report.message}
    if report.observed_at is not None:
        readiness['checkedAt'] = report.observed_at
    result = {'apiVersion': 3, 'connected': True, 'dataReady': snapshot.dependency_error is None,
              'lastUpdatedAt': snapshot.observed_at, 'readiness': readiness,
              'modes': [(mode.key, mode.icon, mode.label, mode.model, mode.reasoning) for mode in content.modes],
              'chats': [chat_v3(chat) for chat in content.chats],
              'actions': [action_v3(action) for action in content.actions],
              'runs': [run_v3(run) for run in content.runs]}
    if snapshot.dependency_error is not None:
        result.update(dataError=asdict(snapshot.dependency_error), retryAfterSeconds=5)
    return result


def cancellation_v3(operation):
    expected = operation.expected
    result = {'requestId': operation.request_id, 'threadId': operation.thread,
              'operationId': operation.operation_id, 'kind': operation.kind,
              'status': operation.status, 'createdAt': operation.created_at}
    if expected is not None:
        target = {'kind': expected.kind}
        for name, value in (('queueId', expected.queue_id), ('turnId', expected.turn_id),
                            ('turnStatus', expected.turn_status)):
            if value is not None:
                target[name] = value
        result['expected'] = target
    if operation.ui_title is not None:
        result['uiTitle'] = operation.ui_title
    if operation.expires_at is not None:
        result['expiresAt'] = operation.expires_at
    if operation.finished_at is not None:
        result['finishedAt'] = operation.finished_at
    if operation.error is not None or operation.finished_at is not None:
        result['error'] = operation.error
    return result


def command_v3(result):
    if isinstance(result, Admission):
        return (202 if result.created else 200), {'requestId': result.request_id}
    if isinstance(result, Cancellation):
        return 202, {'requestId': result.request_id, 'operation': cancellation_v3(result.operation)}
    if isinstance(result, Reconciliation):
        return 200, {'outcome': result.outcome}
    if isinstance(result, QueueRetry):
        return 200, {'started': result.started,
                     'message': '' if result.started else 'Нет доступных запросов для отправки'}
    if isinstance(result, QueueClear):
        return 200, {'cancelled': result.count}
    return 200, {'ok': True}
