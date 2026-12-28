#!/bin/bash
cd "$(dirname "$0")" || exit 1
./restart_server.sh --start || { read -r -p "Startup failed, press Enter to exit"; exit 1; }
