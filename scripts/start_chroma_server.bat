@echo off
REM ============================================================
REM MyDoctor - Chroma standalone server launcher
REM
REM 数据文件仍是 data\chroma(与 CHROMA_MODE=local 嵌入式是同一份目录),
REM 两种模式二选一,严禁同时打开同一路径(SQLite 不支持多写者)。
REM
REM 用法:
REM   1. 双击本脚本(或命令行执行)
REM   2. 在 .env 设 CHROMA_MODE=server,重启 Streamlit
REM
REM 注意:chromadb 1.5.9 的 `chroma run` 不支持 --auth 参数,
REM 当前安全边界是只绑定 127.0.0.1。不要在没有 token 鉴权前
REM 改成 0.0.0.0 / 暴露到局域网。
REM ============================================================
setlocal
cd /d "%~dp0.."

REM 必须用 venv 内的 chroma,保证服务端与 Python 客户端是同一个
REM chromadb 版本(1.5.9),版本不一致可能打不开同一个数据目录。
set "CHROMA_BIN=.venv\Scripts\chroma.exe"
if not exist "%CHROMA_BIN%" (
    echo [WARN] .venv\Scripts\chroma.exe not found, falling back to PATH chroma
    echo        Make sure the client and server use the SAME chromadb version.
    set "CHROMA_BIN=chroma"
)

REM 关闭遥测:医疗健康数据,不向 Chroma 官方发任何产品使用统计(双保险)
set "ANONYMIZED_TELEMETRY=False"
set "CHROMA_ANONYMIZED_TELEMETRY=False"

echo Starting Chroma server at http://127.0.0.1:8000  (persist dir: data\chroma)
echo Press Ctrl+C to stop.
"%CHROMA_BIN%" run --path data/chroma --host 127.0.0.1 --port 8000
