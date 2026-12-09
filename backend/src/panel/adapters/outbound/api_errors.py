"""Translate host failures before they reach the panel entry points."""
from contextlib import contextmanager
import subprocess

from panel.entry.api import ApiProblem, Reason
from panel.adapters.outbound.desktop import DesktopError
from panel.modules.shared.errors import ChatNotFound, InvalidRequest, RequestNotFound


@contextmanager
def read_errors(data_unavailable):
    try:
        yield
    except (FileNotFoundError, ChatNotFound, RequestNotFound) as error:
        raise ApiProblem(Reason.RECORD_NOT_FOUND, 'Запрос не найден') from error
    except InvalidRequest as error:
        raise ApiProblem(Reason.INVALID_REQUEST, str(error)) from error
    except data_unavailable as error:
        raise ApiProblem(Reason.DATA_UNAVAILABLE, str(error)) from error


@contextmanager
def write_errors(data_unavailable, logger):
    try:
        yield
    except data_unavailable as error:
        raise ApiProblem(Reason.DATA_UNAVAILABLE, str(error)) from error
    except (BlockingIOError, DesktopError) as error:
        message = str(error) or 'Desktop занят другой операцией'
        raise ApiProblem(Reason.CONFLICT, message) from error
    except (TimeoutError, subprocess.TimeoutExpired) as error:
        raise ApiProblem(Reason.TIMEOUT, str(error)) from error
    except subprocess.CalledProcessError as error:
        logger.warning('Desktop command failed with exit %s', error.returncode)
        raise ApiProblem(Reason.DESKTOP_COMMAND_FAILED, 'Не удалось выполнить команду Desktop') from error
