#!/bin/sh
# Enqueue text in an existing chat. Does not change its model or resume elsewhere.
set -eu
if [ "$#" -ne 2 ] || [ -z "$1" ] || [ -z "$2" ]; then
  printf '%s\n' 'Usage: codex-queue.sh THREAD_UUID PROMPT' >&2
  exit 2
fi
if ! codex_cli=$(command -v codex); then
  codex_cli='/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex'
fi
if [ ! -x "$codex_cli" ]; then
  printf '%s\n' 'Codex CLI not found.' >&2
  exit 1
fi
exec "$codex_cli" queue --thread "$1" --message "$2"
