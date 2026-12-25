@echo off
setlocal
cd /d "%~dp0"
title PDFShrink - crear el .exe

rem  Uso:  doble clic              = crea la CARPETA builds\PDFShrink\  (lo recomendado)
rem        build_exe.bat unarchivo = crea un solo builds\PDFShrink.exe

echo.
echo  ============================================
echo   PDFShrink: crear PDFShrink.exe (Windows)
echo  ============================================
echo.

rem --- 1) Buscar Python. El lanzador "py" es lo mas fiable en Windows. ---
set "PY="
py -3 --version >nul 2>nul
if not errorlevel 1 set "PY=py -3"
if not defined PY (
    python --version >nul 2>nul
    if not errorlevel 1 set "PY=python"
)
if not defined PY (
    echo  No encontre Python. Instalalo desde https://www.python.org/downloads/
    echo  y marca la casilla "Add python.exe to PATH". Luego vuelve a abrir este archivo.
    goto :fin
)

rem --- 2) Por defecto crea una CARPETA (abre rapido y los antivirus se quejan menos).
rem        "build_exe.bat unarchivo" crea un solo PDFShrink.exe (mas facil de compartir, pero abre mas lento) ---
set "PDFSHRINK_ONEFILE="
if /i "%~1"=="unarchivo" set "PDFSHRINK_ONEFILE=1"

rem --- 3) Entorno virtual propio (no toca tu Python ni tus otros proyectos) ---
set "OUT=%CD%\builds"
set "WORK=%CD%\build"
if not exist ".venv-exe\Scripts\python.exe" (
    echo  Creando el entorno de empaquetado...
    %PY% -m venv .venv-exe
    if errorlevel 1 goto :error
)
set "VPY=.venv-exe\Scripts\python.exe"

echo  Instalando dependencias (la primera vez tarda unos minutos)...
"%VPY%" -m pip install --upgrade pip --quiet
"%VPY%" -m pip install -e ".[exe]" --quiet
if errorlevel 1 goto :error

echo  Empaquetando (puede tardar uno o dos minutos)...
"%VPY%" -m PyInstaller --noconfirm --clean --distpath "%OUT%" --workpath "%WORK%" empaquetado\pdfshrink.spec
if errorlevel 1 goto :error

echo.
if defined PDFSHRINK_ONEFILE goto :listo_archivo
echo  Creando el ZIP portable...
powershell -NoProfile -Command "Compress-Archive -Path '%OUT%\PDFShrink\*' -DestinationPath '%OUT%\PDFShrink-portable.zip' -Force"
if errorlevel 1 goto :error
echo  LISTO. Tu programa esta en:  %OUT%\PDFShrink\PDFShrink.exe
echo  ZIP portable:  %OUT%\PDFShrink-portable.zip
goto :listo
:listo_archivo
echo  LISTO. Tu programa esta en:  %OUT%\PDFShrink.exe
:listo
echo  Haz doble clic en PDFShrink.exe para abrir la interfaz en una ventana de escritorio.
start "" explorer "%OUT%"
goto :fin

:error
echo.
echo  Algo fallo. Revisa los mensajes de arriba (el ultimo suele decir por que).

:fin
echo.
pause
endlocal
