#!/bin/bash
# By default restart the backend; --start reuses an existing backend. The frontend is hot-reloaded by Vite.
set -e
cd "$(dirname "$0")"
export PATH="$PATH:/usr/local/bin:/opt/homebrew/bin"
url=http://127.0.0.1:5173
api=http://127.0.0.1:8765/api/status

fail() { echo "$*" >&2; exit 1; }
listener() { lsof -nP -iTCP:"$1" -sTCP:LISTEN -t 2>/dev/null || true; }
in_dir() { lsof -a -p "$1" -d cwd -Fn | grep -Fxq "n$2"; }
fetch() { curl --noproxy '*' -fs --max-time 2 "$1"; }
wait_ready() {
  for _ in {1..60}; do
    if fetch "$1" >/dev/null; then return; fi
    kill -0 "$2" 2>/dev/null || break
    sleep 0.25
  done
  fail "Service not ready, see $3"
}

[ -x .venv/bin/python ] || fail "Missing .venv/bin/python"
command -v node >/dev/null || fail "Please install Node.js first"
[ -x frontend/node_modules/.bin/vite ] || fail "Please run npm --prefix frontend install first"

front=$(listener 5173)
if [ -n "$front" ]; then
  in_dir "$front" "$PWD/frontend" && fetch "$url/" | grep -q '<title>Odele</title>' ||
    fail "Port 5173 is in use and does not appear to be this project's frontend"
fi
back=$(listener 8765)
if [ -n "$back" ]; then
  in_dir "$back" "$PWD" && ps -p "$back" -o command= | grep -Eq ' -m backend[.]app$' ||
    fail "Port 8765 is already in use by another service"
  if [ "${1:-}" != --start ]; then
    kill "$back"
    for _ in {1..40}; do
      kill -0 "$back" 2>/dev/null || break
      sleep 0.25
    done
    kill -0 "$back" 2>/dev/null && fail "Old backend has not exited yet, please try again later"
    back=
  fi
fi
if [ -z "$back" ]; then
  nohup .venv/bin/python -m backend.app </dev/null >/tmp/odele-server.log 2>&1 &
  back=$!
fi
wait_ready "$api" "$back" /tmp/odele-server.log
if [ -z "$front" ]; then
  (cd frontend && exec nohup ./node_modules/.bin/vite --host 127.0.0.1 --strictPort) </dev/null >/tmp/odele-frontend.log 2>&1 &
  front=$!
fi
wait_ready "$url/" "$front" /tmp/odele-frontend.log
fetch "$url/api/status" >/dev/null || fail "Frontend cannot reach backend, see /tmp/odele-frontend.log"
echo "Web console ready at $url"
if [ "$(uname)" = Darwin ]; then
  open "$url" || echo "Please open $url manually"
fi
