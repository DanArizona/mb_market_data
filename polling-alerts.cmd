@echo off
setlocal EnableExtensions DisableDelayedExpansion
python -u -B "%~dp0probes\control_polling_alerts.py" %*
exit /b %errorlevel%
