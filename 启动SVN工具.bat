@echo off
chcp 65001 >nul
title SVN 提交记录分析工具
echo 正在启动服务，浏览器将自动打开...
cd /d "%~dp0"
python -X utf8 server.py
pause
