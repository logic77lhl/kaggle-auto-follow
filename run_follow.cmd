@echo off
rem Kaggle auto-follow: local scheduled task entry point (ASCII only!)
set PYTHONIOENCODING=utf-8
set FOLLOW_FAST=0
set HTTP_PROXY=
set HTTPS_PROXY=
set ALL_PROXY=
set NO_PROXY=*
cd /d "C:\Users\user\Documents\Default Project\kaggle-auto-follow"

rem pull cloud-written state first so we don't re-try kernels GitHub already handled
git pull --rebase --autostash >> "follow_task.log" 2>&1

"C:\Users\user\.venvs\kaggle\Scripts\python.exe" -u follow_all.py >> "follow_task.log" 2>&1

rem write state back to the repo so another machine / the cloud can resume
git add follow_state.json follow_log.txt >> "follow_task.log" 2>&1
git commit -m "chore: auto follow state" >> "follow_task.log" 2>&1
git push >> "follow_task.log" 2>&1
