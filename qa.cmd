@echo off
REM ===================================================================
REM  Quant Agent 快捷入口（cmd 批处理，不受 PowerShell 执行策略限制）
REM
REM  用法（在任意目录、任意终端都能跑）：
REM     qa ttrade      盘中做T引擎（常驻，Ctrl+C 停）
REM     qa scan        扫一轮就退出，看行情/偏离/可卖股数
REM     qa dash        Streamlit 看板
REM     qa report      当日模拟盘小结
REM     qa test        跑测试套件
REM
REM  存在的理由：每次手敲 cd + 三个环境变量太容易漏，漏了就报
REM  ModuleNotFoundError 或者日志静默丢失。
REM ===================================================================
setlocal
cd /d "%~dp0"

set PYTHONUTF8=1
set PYTHONPATH=%~dp0
REM 独占日志：不设的话 INFO 级日志会和 qlib 的 loguru 抢 stderr 而丢行
if not exist "data" mkdir "data"
set QO_LOG_FILE=%~dp0data\qa.qo.log

if "%~1"=="" goto :usage
if /i "%~1"=="ttrade" goto :ttrade
if /i "%~1"=="scan"   goto :scan
if /i "%~1"=="dash"   goto :dash
if /i "%~1"=="report" goto :report
if /i "%~1"=="test"   goto :test
goto :usage

:ttrade
py -3.12 -m quant_orchestrator.paper.intraday --interval 5 %2 %3 %4
goto :eof

:scan
py -3.12 -m quant_orchestrator.paper.intraday --once
goto :eof

:dash
py -3.12 -m streamlit run quant_orchestrator/app.py
goto :eof

:report
py -3.12 -m quant_orchestrator.paper.session_report %2 %3
goto :eof

:test
py -3.12 -m pytest tests -q
goto :eof

:usage
echo.
echo   qa ttrade    盘中做T引擎（常驻）
echo   qa scan      扫一轮，看行情/偏离/可卖股数
echo   qa dash      Streamlit 看板
echo   qa report    当日模拟盘小结
echo   qa test      跑测试套件
echo.
echo   日志: %QO_LOG_FILE%
