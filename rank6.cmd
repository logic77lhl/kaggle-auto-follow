@echo off
rem Quick six-competition rank table (ASCII only, Windows cmd friendly)
chcp 65001 >nul
set PYTHONIOENCODING=utf-8
set HTTP_PROXY=
set HTTPS_PROXY=
set ALL_PROXY=
set NO_PROXY=*
"C:\Users\user\.venvs\kaggle\Scripts\python.exe" -u "%~dp0rank6.py" %*
