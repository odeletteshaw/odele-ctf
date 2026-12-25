#!/bin/bash
# 默认重启后端，--start 复用已有后端。前端由 Vite 热更新。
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
  fail "服务未就绪，请查看 $3"
}

[ -x .venv/bin/python ] || fail "缺少 .venv/bin/python"
command -v node >/dev/null || fail "请先安装 Node.js"
[ -x frontend/node_modules/.bin/vite ] || fail "请先运行 npm --prefix frontend install"

front=$(listener 5173)
if [ -n "$front" ]; then
  in_dir "$front" "$PWD/frontend" && fetch "$url/" | grep -q '<title>Odele</title>' ||
    fail "5173 端口已被占用，无法确认是本项目的前端"
fi
back=$(listener 8765)
if [ -n "$back" ]; then
  in_dir "$back" "$PWD" && ps -p "$back" -o command= | grep -Eq ' -m backend[.]app$' ||
    fail "8765 端口已被其他服务占用"
  if [ "${1:-}" != --start ]; then
    kill "$back"
    for _ in {1..40}; do
      kill -0 "$back" 2>/dev/null || break
      sleep 0.25
    done
    kill -0 "$back" 2>/dev/null && fail "旧后端尚未退出，请稍后重试"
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
fetch "$url/api/status" >/dev/null || fail "前端无法连接后端，请查看 /tmp/odele-frontend.log"
echo "Web 控制台已就绪 $url"
if [ "$(uname)" = Darwin ]; then
  open "$url" || echo "请手动打开 $url"
fi
