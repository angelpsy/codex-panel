"""Filesystem and CLI adapters for queue execution."""
import re
import subprocess
from panel.modules.execution.application.execution_ports import DeliveryEnvelope, DeliveryConfirmed, DeliveryRejected, DeliveryUncertain, PreparedProfile
from panel.adapters.outbound.desktop import BASELINE_UI, DEFAULT_EXECUTION
from panel.adapters.outbound.legacy_records import LegacyProfileCodec, PresetBinding

class CliDelivery:
    def __init__(self, cli): self.cli = cli
    @staticmethod
    def prepare(request_id, prompt):
        marker = '[CP:' + request_id + ']'
        return DeliveryEnvelope(
            marker + '\n' + prompt + '\n\n[Codex Panel request: ' + request_id + ']', marker,
        )

    def send(self, thread, envelope):
        try:
            result = subprocess.run([self.cli, 'queue', '--thread', thread, '--message', envelope.prompt],
                                    text=True, capture_output=True, timeout=20)
        except FileNotFoundError:
            return DeliveryRejected(FileNotFoundError('Codex queue CLI was not found'))
        except PermissionError:
            return DeliveryRejected(PermissionError('Codex queue CLI could not be started: permission denied'))
        except UnicodeError:
            return DeliveryUncertain(RuntimeError('Codex queue returned an unreadable acknowledgement'))
        except ValueError:
            return DeliveryRejected(OSError('Codex queue CLI arguments could not be passed to the process'))
        except subprocess.TimeoutExpired:
            return DeliveryUncertain(TimeoutError('Codex queue acknowledgement timed out'))
        except (OSError, subprocess.SubprocessError):
            return DeliveryUncertain(RuntimeError('Codex queue acknowledgement failed'))
        # CLI output is untrusted. It may echo the entire prompt as part of an error.
        match = re.search(r'Queued message ([0-9a-f-]+) for thread', result.stdout)
        if result.returncode:
            return DeliveryUncertain(RuntimeError(f'Codex queue exited with status {result.returncode}'))
        if not match:
            return DeliveryUncertain(RuntimeError('Codex queue acknowledgement could not be recognized'))
        return DeliveryConfirmed(match.group(1))

class DesktopControl:
    def __init__(self, client):
        self.client = client

    def default_selection(self):
        return LegacyProfileCodec.decode(DEFAULT_EXECUTION)

    def prepare_profile(self, selection):
        self.client.configure_execution(LegacyProfileCodec.encode(selection))
        return PreparedProfile(selection.profile, PresetBinding(dict(self.client.target_ui)))

    def open_chat(self): return self.client.open_chat()

    def apply_profile(self, prepared):
        self.client.target = prepared.profile.settings
        self.client.target_ui = dict(prepared.binding.values)
        return self.client.apply_review()

    def wait_profile(self, expected): return self.client.wait_settings(expected.settings)

    def restore_profile(self, selection):
        config = LegacyProfileCodec.encode(selection)
        return self.client.preset('restore', config['ui'] if config else BASELINE_UI)

    def resume_queue(self): return self.client.preset('resume_queue')
