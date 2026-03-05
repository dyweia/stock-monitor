@echo off
chcp 65001 >nul 2>&1
title 个人股票基金持仓监控

:: 切换到脚本所在目录
cd /d "%~dp0"

:: 清理端口 13590 上的残留进程
for /f "tokens=5" %%a in ('netstat -aon ^| findstr ":13590.*LISTENING" 2^>nul') do (
    if not "%%a"=="0" (
        taskkill /PID %%a /F >nul 2>&1
    )
)

:: 清理 Python 缓存
if exist __pycache__ rd /s /q __pycache__ >nul 2>&1

:: 启动服务
python app.py

:: 如果异常退出，暂停查看错误
if %errorlevel% neq 0 (
    echo.
    echo 程序异常退出，按任意键关闭...
    pause >nul
)
