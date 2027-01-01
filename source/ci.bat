@echo off
chcp 65001 >nul
python -m compileall -q agent tests || exit /b 1
python -m pytest -q || exit /b 1
echo CI OK
