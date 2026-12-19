@echo off
chcp 65001 >nul
setlocal EnableExtensions

rem ============================================================================
rem  subfix-all.bat - запускает subfix.py для КАЖДОЙ папки верхнего уровня,
rem  лежащей в текущей папке (той, откуда запущен батник).
rem
rem  * путь к subfix.py берётся рядом с самим батником (%~dp0), поэтому батник
rem    можно положить куда угодно и запускать из любой папки;
rem  * файлы, лежащие прямо в текущей папке, батник не обрабатывает - только
rem    содержимое папок;
rem  * все аргументы командной строки передаются в subfix.py как есть.
rem
rem  Примеры:
rem    subfix-all.bat                        - обработать все папки в текущей
rem    subfix-all.bat --dry-run --verbose    - только показать, что будет сделано
rem    subfix-all.bat --backup --report-json report.json
rem
rem  EXTRAS - аргументы, которые добавляются к каждому запуску subfix.py.
rem  По умолчанию внутри каждой папки видео ищутся рекурсивно (--recurse).
rem ============================================================================

set "EXTRAS=--recurse"
set "TOOL=%~dp0subfix.py"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "RC=0"

if not exist "%TOOL%" (
    echo Не найден subfix.py рядом с батником: "%TOOL%"
    set "RC=2"
    goto :done
)

set "PY="
where py >nul 2>nul && set "PY=py"
if not defined PY (
    where python >nul 2>nul && set "PY=python"
)
if not defined PY (
    echo Не найден Python: установите его или добавьте в PATH.
    set "RC=2"
    goto :done
)

set "FOUND="
for /d %%D in (*) do (
    set "FOUND=1"
    echo.
    echo ===== %%~nxD =====
    %PY% "%TOOL%" "%%D" %EXTRAS% %*
    if errorlevel 1 set "RC=1"
)

if not defined FOUND (
    echo В текущей папке "%CD%" нет подпапок - обрабатывать нечего.
    set "RC=2"
)

:done
rem При запуске двойным щелчком (без аргументов, из проводника) не закрываем
rem окно сразу, чтобы можно было прочитать итог.
if "%~1"=="" (
    echo "%cmdcmdline%" | find /i "%~nx0" >nul && pause
)
exit /b %RC%
