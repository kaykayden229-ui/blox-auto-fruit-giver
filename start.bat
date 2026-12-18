@echo off
chcp 65001 >nul
cd /d "%~dp0server"

where py >nul 2>nul && (set PY=py -3) || (set PY=python)

if not exist ".venv\Scripts\python.exe" (
  echo Первый запуск: создаю окружение Python...
  %PY% -m venv .venv || (echo Не найден Python 3.11+. Установи с python.org и отметь "Add to PATH". & pause & exit /b 1)
)

echo Проверяю зависимости...
".venv\Scripts\python.exe" -m pip install -q --disable-pip-version-check -r requirements.txt || (echo Не удалось установить зависимости. & pause & exit /b 1)

start "" http://127.0.0.1:8000
echo Сервер автовыдачи запущен. Панель: http://127.0.0.1:8000
echo Не закрывай это окно, пока нужна автовыдача.
".venv\Scripts\python.exe" app.py
pause
