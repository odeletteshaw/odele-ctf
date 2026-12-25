#!/bin/bash
cd "$(dirname "$0")" || exit 1
./restart_server.sh --start || { read -r -p "启动失败，按回车退出"; exit 1; }
