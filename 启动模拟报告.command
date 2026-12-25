#!/bin/bash
set -eu
cd "$(dirname "$0")"
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
url=http://127.0.0.1:18763/reports
is_demo() {
  curl --noproxy 127.0.0.1 --max-time 2 -fsS "$url" 2>/dev/null | grep -q 'data-report-demo="true"'
}
if is_demo; then
  open "$url"
  exit 0
fi
echo "正在构建本机模拟报告控制台…"
ui="$PWD/frontend/node_modules/.cache/report-demo"
(cd frontend && npm run build -- --outDir "$ui")
echo "仅本机模拟，关闭此终端将停止服务并清空本次数据。"
echo "$url"
(
  for i in {1..30}; do
    if is_demo; then open "$url"; break; fi
    sleep 0.5
  done
) &
exec .venv/bin/python -m scripts.memory_report_demo --ui "$ui"
