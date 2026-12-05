#!/bin/sh
set -eu
case "${1:-}" in
  review|restore|capture|resume_queue|test_delete_queue|test_stop_turn|delete_queue|stop_turn|ping) ;;
  *) printf '%s\n' 'Usage: codex-preset.sh review|restore|capture|resume_queue|test_delete_queue|test_stop_turn|delete_queue|stop_turn|ping [REQUEST_ID]' >&2; exit 2 ;;
esac
if [ "$#" -gt 2 ]; then exit 2; fi
request_id=${2:-manual}
case "$request_id" in
  ''|*[!a-zA-Z0-9-]*) printf '%s\n' 'Invalid request ID' >&2; exit 2 ;;
esac
if [ "${#request_id}" -gt 64 ]; then exit 2; fi
/usr/bin/open -g "hammerspoon://codex-panel-preset?preset=$1&requestId=$request_id"
printf '%s\n' 'Request sent; await Hammerspoon acknowledgement and settings verification.'
