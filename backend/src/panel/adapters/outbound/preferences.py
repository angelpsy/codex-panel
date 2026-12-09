"""Persistent chat preferences; callers serialize read/modify/write."""
from panel.modules.execution.application.storage import EffectContext, EffectKind, ManualProfileIntent, StaleExternalEffect, StorageConflict
from panel.modules.execution.domain.execution import ManualPreference
from panel.adapters.outbound.legacy_records import LegacyProfileCodec
from panel.adapters.outbound.sqlite_effects import effect_context, require_current_effect


class PreferencesStore:
    def __init__(self, pinned, query, ordinary, database):
        self.database = database
        self.pinned, self.query, self.ordinary = pinned, query, ordinary
    def existing(self, ids):
        placeholders = ','.join('?' for _ in ids)
        rows = self.query('state_5.sqlite', 'select id from threads where '+self.ordinary+
                          ' and id in ('+placeholders+')', ids)
        return {row['id'] for row in rows}
    def save_pins(self, ids):
        with self.database.transaction() as tx:
            tx.save_metadata('pins', ids)

    def cancelling(self, thread):
        with self.database.snapshot() as tx:
            return tx.chat(thread, 'cancel') is not None

    def prepare_manual(self, intent: ManualProfileIntent):
        thread = intent.thread
        prepared = {'operationId': intent.operation_id, 'selection': LegacyProfileCodec.encode(intent.selection)}
        with self.database.transaction() as tx:
            if tx.chat(thread, 'cancel') is not None:
                raise BlockingIOError('Дождитесь завершения отмены запроса')
            prepared['expectedRevision'] = (tx.chat(thread, 'manual-mode') or {}).get('revision')
            tx.save_chat(thread, 'manual-intent', prepared)
            return effect_context(tx, thread)

    def check_manual_effect(self, intent: ManualProfileIntent, context: EffectContext):
        with self.database.snapshot() as tx:
            require_current_effect(tx, intent.thread, EffectKind.MANUAL_PROFILE, context)
            prepared = tx.chat(intent.thread, 'manual-intent')
            if not prepared or prepared['operationId'] != intent.operation_id:
                raise StaleExternalEffect(EffectKind.MANUAL_PROFILE)

    def confirm_manual(self, intent: ManualProfileIntent, preference: ManualPreference):
        thread = intent.thread
        value = dict(LegacyProfileCodec.encode(intent.selection), model=preference.profile.model,
                     effort=preference.profile.effort, revision=preference.revision)
        with self.database.transaction() as tx:
            prepared = tx.chat(thread, 'manual-intent')
            if not prepared or prepared['operationId'] != intent.operation_id:
                raise StorageConflict('Ручной режим уже изменился')
            tx.confirm_manual(thread, prepared['expectedRevision'], value)
            tx.remove_chat(thread, 'manual-intent')
