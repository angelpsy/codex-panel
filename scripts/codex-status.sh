#!/bin/sh
set -eu

if ! codex_cli=$(command -v codex); then
  codex_cli='/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex'
  if [ ! -x "$codex_cli" ]; then
    printf '%s\n' 'Codex CLI не найден в PATH и в стандартной установке ChatGPT.app.' >&2
    exit 1
  fi
fi

"$codex_cli" --version
if daemon_status=$("$codex_cli" app-server daemon version 2>&1); then
  printf '%s\n' "$daemon_status"
else
  status=$?
  case "$daemon_status" in
    *'failed to connect to '*app-server-control.sock*'No such file or directory (os error 2)'*)
      printf '%s\n' 'Фоновый App Server недоступен через стандартный сокет: сокет отсутствует.'
      ;;
    *)
      printf '%s\n' "$daemon_status" >&2
      exit "$status"
      ;;
  esac
fi
