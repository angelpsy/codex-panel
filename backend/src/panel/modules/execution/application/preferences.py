"""Execution manual profile and its priority."""
from panel.modules.execution.domain.execution import ManualPreference, ProfileSelection
from panel.modules.execution.application.execution_ports import ManualPreferenceStore
from panel.modules.execution.application.storage import ManualProfileIntent


def change_mode(thread, selection: ProfileSelection, desktop, preferences: ManualPreferenceStore, lease, new_revision):
    with lease():
        if preferences.cancelling(thread):
            raise BlockingIOError('Дождитесь завершения отмены запроса')
        desktop.open_chat()
        intent = ManualProfileIntent(thread, new_revision(), selection)
        context = preferences.prepare_manual(intent)
        preferences.check_manual_effect(intent, context)
        desktop.restore_profile(selection)
        profile = selection.nominal_profile
        desktop.wait_profile(profile)
        preferences.confirm_manual(intent, ManualPreference(profile, intent.operation_id))
