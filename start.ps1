# One-click launcher. Run from the project root:
#   .\start.ps1 analyze 600519     Run a full analysis (default: Kweichow Moutai)
#   .\start.ps1 screen             Market-wide pattern screen (KHunter strategies)
#   .\start.ps1 screen 2026-06-30  Same, as of a past date (no lookahead)
#   .\start.ps1 dashboard          Open the web dashboard (http://localhost:8501)
#   .\start.ps1 watch              Realtime watcher (dry-run, prints only)
#   .\start.ps1 aiwatch            Independent AI T cockpit + real-time shadow engine (port 8765)
#   .\start.ps1 ttrade             Intraday T-trading engine (paper account, market hours)
#   .\start.ps1 tscan              Single intraday T scan (test, prints VWAP deviation)
#   .\start.ps1 backfill 10        LLM-driven paper backfill (costs DeepSeek tokens)
#   .\start.ps1                    Show usage
#
# (English messages only, to avoid PowerShell 5.1 GBK/UTF-8 encoding issues.)

param(
    [string]$mode = "help",
    [string]$code = "600519"
)

# The two env vars you would otherwise set by hand -- handled for you.
$env:PYTHONUTF8 = "1"                 # Chinese output not garbled
$env:PYTHONPATH = $PSScriptRoot       # so Python finds the quant_orchestrator package

switch ($mode) {
    "analyze" {
        Write-Host "=== Full multi-agent analysis: $code ===" -ForegroundColor Cyan
        py -3.12 -m quant_orchestrator.pipeline $code
    }
    "screen" {
        # $code doubles as an optional as-of date here; its default is a stock code,
        # which is not a date -- treat anything non-date as "use latest data".
        if ($code -match '^\d{4}-\d{2}-\d{2}$') {
            Write-Host "=== Market-wide screen as of $code ===" -ForegroundColor Cyan
            py -3.12 -m quant_orchestrator.screener.scan --as-of $code
        } else {
            Write-Host "=== Market-wide screen (latest data) ===" -ForegroundColor Cyan
            py -3.12 -m quant_orchestrator.screener.scan
        }
    }
    "strategies" {
        py -3.12 -m quant_orchestrator.screener.scan --list
    }
    "dashboard" {
        Write-Host "=== Dashboard at http://localhost:8501  (Ctrl+C to stop) ===" -ForegroundColor Cyan
        py -3.12 -m streamlit run quant_orchestrator/app.py
    }
    "watch" {
        Write-Host "=== Realtime watcher, dry-run  (Ctrl+C to stop) ===" -ForegroundColor Cyan
        py -3.12 -m quant_orchestrator.realtime.watcher
    }
    "aiwatch" {
        Write-Host "=== AI T cockpit at http://127.0.0.1:8765 (Ctrl+C to stop) ===" -ForegroundColor Cyan
        py -3.12 -m quant_orchestrator.watch serve
    }
    "ttrade" {
        Write-Host "=== Intraday T engine (paper), 5s loop  (Ctrl+C to stop) ===" -ForegroundColor Cyan
        py -3.12 -m quant_orchestrator.paper.intraday
    }
    "tscan" {
        Write-Host "=== Single intraday T scan ===" -ForegroundColor Cyan
        py -3.12 -m quant_orchestrator.paper.intraday --once
    }
    "backfill" {
        Write-Host "=== LLM paper backfill, $code days (costs DeepSeek tokens, resumable) ===" -ForegroundColor Cyan
        py -3.12 -m quant_orchestrator.paper.backfill_llm --days $code --no-reset
    }
    default {
        Write-Host ""
        Write-Host "Usage:" -ForegroundColor Yellow
        Write-Host "  .\start.ps1 analyze 600519    # run one full analysis (any 6-digit code)"
        Write-Host "  .\start.ps1 screen            # market-wide pattern screen (5000 stocks)"
        Write-Host "  .\start.ps1 screen 2026-06-30 # same, as of a past date"
        Write-Host "  .\start.ps1 strategies        # list the 16 screening strategies"
        Write-Host "  .\start.ps1 dashboard         # web dashboard"
        Write-Host "  .\start.ps1 watch             # realtime watcher"
        Write-Host "  .\start.ps1 aiwatch           # AI T cockpit + shadow engine (port 8765)"
        Write-Host "  .\start.ps1 ttrade            # intraday T engine (paper, market hours)"
        Write-Host "  .\start.ps1 tscan             # single T scan (VWAP deviation status)"
        Write-Host "  .\start.ps1 backfill 10       # LLM paper backfill N days (DeepSeek tokens)"
        Write-Host ""
        Write-Host "Env vars (PYTHONUTF8, PYTHONPATH) are set automatically by this script." -ForegroundColor DarkGray
    }
}
