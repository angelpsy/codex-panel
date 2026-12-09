"""Local configuration shared by the live Desktop smoke tests."""
from uuid import UUID


def test_chat_id(root):
    config = root / '.local' / 'test-chat-id'
    try:
        value = config.read_text(encoding='utf-8').strip()
    except FileNotFoundError:
        raise RuntimeError('Set .local/test-chat-id to the UUID of a dedicated test chat') from None
    try:
        parsed = UUID(value)
    except ValueError:
        raise RuntimeError('Expected one chat UUID in .local/test-chat-id') from None
    if parsed.int == 0 or str(parsed) != value.lower():
        raise RuntimeError('Expected one chat UUID in .local/test-chat-id')
    return str(parsed)
