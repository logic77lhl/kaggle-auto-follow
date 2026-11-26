@echo off
rem Kaggle auto-follow: local scheduled task entry point (ASCII only!)
set PYTHONIOENCODING=utf-8
set FOLLOW_FAST=0
set HTTP_PROXY=
set HTTPS_PROXY=
set ALL_PROXY=
set NO_PROXY=*
cd /d "C:\Users\user\Documents\Default Project\kaggle-auto-follow"

"C:\Users\user\.venvs\kaggle\Scripts\python.exe" -u follow_all.py >> "follow_task.log" 2>&1

rem write state back to the repo so another machine / the cloud can resume
git add follow_state.json follow_log.txt >> "follow_task.log" 2>&1
git commit -m "chore: auto follow state" >> "follow_task.log" 2>&1
git push >> "follow_task.log" 2>&1
