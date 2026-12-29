@echo off
rem Starts the local demo: backend on 127.0.0.1:8000, web page on 127.0.0.1:3000. Nothing is reachable from outside.
rem   start-demo.cmd        simulated models, no quota
rem   start-demo.cmd real   Gemini, needs GEMINI_API_KEY in .env
setlocal
cd /d "%~dp0"
if exist ".tools\node\node.exe" set "PATH=%~dp0.tools\node;%PATH%"
set NEXT_TELEMETRY_DISABLED=1
where node >nul 2>nul || (echo Node.js was not found. See "Local web page" in README.md. & pause & exit /b 1)
if not exist "web\node_modules" (echo Web packages are missing. See "Local web page" in README.md. & pause & exit /b 1)
set MOCK=--mock
if /i "%~1"=="real" set MOCK=
start "Resume Revision backend" cmd /k uv run resume-revision serve %MOCK%
cd web
if not exist ".next\BUILD_ID" call npm run build || (pause & exit /b 1)
start "" http://127.0.0.1:3000
call npm start
