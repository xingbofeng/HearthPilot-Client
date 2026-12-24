@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

where node >nul 2>&1
if errorlevel 1 (
  echo [DEV] Node.js not found. Please install Node.js 22+ first.
  pause
  exit /b 1
)

if "%~1"=="" goto :default_launch
node scripts\dev-desktop.mjs %*
goto :done

:default_launch
net session >nul 2>&1
if errorlevel 1 (
  node scripts\dev-desktop.mjs --admin
) else (
  node scripts\dev-desktop.mjs
)

:done
set "EXIT_CODE=%errorlevel%"
if not "%EXIT_CODE%"=="0" (
  echo.
  echo [DEV] Exited with code %EXIT_CODE%.
  pause
  exit /b %EXIT_CODE%
)
