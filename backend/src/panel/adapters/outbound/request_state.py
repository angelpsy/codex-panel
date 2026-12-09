"""Archived JSON journal reads and diagnostic report writes."""
import json
import uuid

def read(path):
    return json.loads(path.read_text(encoding='utf-8'))

def write(path, value):
    temporary = path.with_name(f'{path.name}.{uuid.uuid4()}.tmp')
    try:
        temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)

def delivery_path(path):
    return path.with_name('ui-cycle.json')
