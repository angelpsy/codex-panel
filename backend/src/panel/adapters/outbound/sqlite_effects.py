"""Read and check generation fences in the caller's SQLite transaction."""
from panel.adapters.outbound.legacy_records import LegacyProfileCodec
from panel.modules.execution.application.storage import EffectContext, StaleExternalEffect


def effect_context(tx, thread):
    return EffectContext(
        generation=tx.effect_generation(thread),
        manual=LegacyProfileCodec.decode(tx.chat(thread, 'manual-mode')),
        paused=tx.chat(thread, 'paused') is not None,
        cancelling=tx.chat(thread, 'cancel') is not None,
    )


def require_current_effect(tx, thread, kind, expected):
    if not expected.permits(kind) or effect_context(tx, thread) != expected:
        raise StaleExternalEffect(kind)
