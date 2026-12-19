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
call :pipinstall -r requirements.txt || (echo Не удалось установить зависимости: нет доступа к PyPI и зеркалам. Проверь интернет или включи VPN. & pause & exit /b 1)

rem Проверяем, что библиотека Playerok действительно загружается
".venv\Scripts\python.exe" -c "import playerokapi.account" 2>nul || (
  echo Библиотека PlayerokAPI не загрузилась, доустанавливаю...
  call :pipinstall tqdm -r requirements.txt
  ".venv\Scripts\python.exe" -c "import playerokapi.account" || echo Playerok не заработает: пришли текст ошибки выше. FunPay и панель работают.
)

start "" http://127.0.0.1:8000
echo Сервер автовыдачи запущен. Панель: http://127.0.0.1:8000
echo Не закрывай это окно, пока нужна автовыдача.
".venv\Scripts\python.exe" app.py
pause
exit /b 0

rem ---- pip: сначала обычный PyPI, если не отвечает - зеркала ----
:pipinstall
set PIPOPT=-q --disable-pip-version-check --timeout 30 --retries 2
".venv\Scripts\python.exe" -m pip install %PIPOPT% %* && exit /b 0
echo PyPI не отвечает, пробую зеркало Aliyun...
".venv\Scripts\python.exe" -m pip install %PIPOPT% -i https://mirrors.aliyun.com/pypi/simple/ %* && exit /b 0
echo Пробую зеркало Tsinghua...
".venv\Scripts\python.exe" -m pip install %PIPOPT% -i https://pypi.tuna.tsinghua.edu.cn/simple %* && exit /b 0
echo Пробую зеркало USTC...
".venv\Scripts\python.exe" -m pip install %PIPOPT% -i https://mirrors.ustc.edu.cn/pypi/simple %* && exit /b 0
exit /b 1
