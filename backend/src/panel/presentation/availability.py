"""Project command constraints using the same observations as the panel snapshot."""
from collections import defaultdict

from panel.entry.api import CommandAvailability, DesktopFreshness, PanelCapability, UnavailableReason


def command_availability(content, desktop, readiness):
    if desktop.freshness is DesktopFreshness.STALE:
        data_reason = UnavailableReason.STALE_DESKTOP_DATA
    elif desktop.freshness is DesktopFreshness.UNOBSERVED:
        data_reason = UnavailableReason.DESKTOP_DATA_UNAVAILABLE
    else:
        data_reason = None
    control_reason = data_reason or (None if readiness.ready else UnavailableReason.DESKTOP_CONTROLS_UNAVAILABLE)

    by_thread = defaultdict(list)
    for run in content.runs:
        by_thread[run.details.get('thread_id')].append(run)

    commands = []
    for chat in content.chats:
        thread = chat.metadata.id
        commands.extend(chat_availability(chat, by_thread[thread], control_reason,
                                          active=thread in content.active_execution_threads,
                                          cancelling=thread in content.cancelling_threads))
    for run in content.runs:
        thread = run.details.get('thread_id')
        if not run.details.get('omit_request_id') and thread:
            commands.extend(run_availability(run, data_reason, control_reason,
                                              cancelling=thread in content.cancelling_threads))
    return tuple(commands)


def cancellation_pending(run):
    operation = run.details.get('cancel_operation') or {}
    return operation.get('status') in ('requested', 'working')


def chat_availability(chat, runs, control_reason, *, active, cancelling):
    reason = UnavailableReason
    paused = reason.QUEUE_PAUSED if chat.paused else None
    waiting = any(run.status == 'waiting_for_chat' for run in runs)
    pending = reason.PENDING_REQUESTS if waiting else None
    empty = None if waiting else reason.NO_PENDING_REQUESTS
    cancellation = reason.CANCELLATION_IN_PROGRESS if cancelling or any(map(cancellation_pending, runs)) else None
    processing = reason.QUEUE_PROCESSING if active else None
    busy = reason.CHAT_BUSY if chat.busy else None
    release = (None if paused else reason.QUEUE_NOT_PAUSED) or processing or busy or pending or cancellation
    by_command = (
        (PanelCapability.OPEN_CHAT, None),
        (PanelCapability.SET_MODE, cancellation),
        (PanelCapability.PIN_CHAT, None),
        (PanelCapability.LAUNCH_ACTION, paused),
        (PanelCapability.RELEASE_PAUSE, release),
        (PanelCapability.RETRY_PENDING, paused or cancellation or empty),
        (PanelCapability.CLEAR_PENDING, cancellation or processing or empty),
    )
    return (CommandAvailability(command, chat.metadata.id, control_reason or local_reason)
            for command, local_reason in by_command)


def run_availability(run, data_reason, control_reason, *, cancelling):
    general_cancel = control_reason
    if cancelling or cancellation_pending(run):
        general_cancel = general_cancel or UnavailableReason.CANCELLATION_IN_PROGRESS

    def cancel_reason(kind):
        if general_cancel or run.details.get('cancel_kind') == kind:
            return general_cancel
        return run.cancellation_reason or UnavailableReason.NO_CANCELLATION_TARGET

    unknown = not run.details.get('terminal') and run.details.get('phase') == 'outcome_unknown'
    return (
        CommandAvailability(PanelCapability.DELETE_QUEUED, run.request_id, cancel_reason('delete')),
        CommandAvailability(PanelCapability.STOP_RUNNING, run.request_id, cancel_reason('stop')),
        CommandAvailability(PanelCapability.RECHECK_REQUEST, run.request_id,
                            data_reason or (None if unknown else UnavailableReason.NO_OUTCOME_TO_RECHECK)),
    )
