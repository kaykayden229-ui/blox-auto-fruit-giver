#!/usr/bin/env sh
# Запуск сервера автовыдачи на Linux/macOS/VPS
set -e
cd "$(dirname "$0")/server"
[ -x .venv/bin/python ] || python3 -m venv .venv
.venv/bin/python -m pip install -q --disable-pip-version-check -r requirements.txt
exec .venv/bin/python app.py
