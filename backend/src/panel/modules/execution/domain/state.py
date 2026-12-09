"""Request state rules independent of persistence and transports."""
TERMINAL = frozenset({'completed', 'failed_restored', 'cancelled', 'completed_group', 'failed_group'})
WAITING = 'waiting_for_chat'
ATTENTION = 'needs_attention'
OUTCOME_UNKNOWN = 'outcome_unknown'
ACTIVE_CANCEL = ('requested', 'working')
MISSING_RECEIPT_ERROR = 'Queue delivery uncertain: worker stopped before saving the receipt'


def terminal_status(status, delivery_phase):
    return delivery_phase if delivery_phase in TERMINAL else status
