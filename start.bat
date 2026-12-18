@echo off
cd /d "%~dp0"
if not exist "%~dp0server\app.py" (
  chcp 65001 >nul
  echo.
  echo Рядом с start.bat нет папки server.
  echo Распакуй архив ЦЕЛИКОМ: правый клик по zip, "Извлечь все", и запусти start.bat из распакованной папки.
  echo Не запускай start.bat прямо из окна архива.
  echo Сейчас start.bat лежит тут: %~dp0
  pause
  exit /b 1
)
cd /d "%~dp0server"
chcp 65001 >nul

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
