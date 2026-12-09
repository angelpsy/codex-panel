"""Desktop navigation and model preset bindings for panel commands."""
import subprocess
import uuid

from panel.adapters.outbound.queue import DesktopControl
from panel.adapters.outbound.legacy_records import LegacyProfileCodec
from panel.modules.execution.application.execution import change_mode
from panel.runtime.ports import UIActivity


MODE_VALUES = {
    'extra': ('gpt-6-astra', 'high', 'GPT-6 Astra', 'High', 3),
    'medium': ('gpt-6-astra', 'medium', 'GPT-6 Astra', 'Medium', 2),
    'light': ('gpt-6.2-sol', 'medium', 'GPT-6.2 Sol', 'Medium', 2),
}

MODE_DISPLAY = {
    'extra': ('◆', 'Extra · Astra / High'),
    'medium': ('◐', 'Средний · Astra / Medium'),
    'light': ('ϟ', 'Light · Sol 6.2 / Medium'),
}



def switch_profile(ui, desktop, preferences, thread, mode):
    model, effort, label, effort_label, level = MODE_VALUES[mode]
    execution = dict(model=model, effort=effort,
                     ui=dict(model=label, effort=effort_label, level=level))
    lease = lambda: ui.acquire(wait=False, activity=UIActivity('set_mode', thread))
    change_mode(thread, LegacyProfileCodec.decode(execution), DesktopControl(desktop), preferences, lease,
                lambda: str(uuid.uuid4()))


def open_chat(ui, thread):
    command = ['/usr/bin/open', 'codex://threads/' + thread]
    with ui.acquire(wait=False, activity=UIActivity('open_chat', thread)):
        subprocess.run(command, check=True, timeout=10)
