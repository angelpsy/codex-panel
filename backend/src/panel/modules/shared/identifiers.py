import uuid
from panel.modules.shared.errors import InvalidRequest

def request_uuid(body, key):
    value = body.get(key)
    if not isinstance(value, str):
        raise InvalidRequest(f'Некорректное поле {key}')
    try:
        return str(uuid.UUID(value))
    except ValueError as error:
        raise InvalidRequest(f'Некорректное поле {key}') from error
