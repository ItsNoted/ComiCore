#!/bin/sh
if [ "$1" = l ]; then
  for last do :; done
  case "$last" in
    *.cbr|*.CBR) exec python3 /app/rar-read.py "$last" --list ;;
  esac
fi
exec /usr/bin/7z "$@"
