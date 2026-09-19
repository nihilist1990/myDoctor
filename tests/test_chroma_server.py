"""CHROMA_MODE=server 端到端冒烟测试。

真的起一个 ``chroma run`` 子进程(临时数据目录 + 随机端口),通过
vector_store 的 HttpClient 路径验证:
  add_chunks(LangChain 包装) -> similarity_search -> delete_by_record_id(原生 client)

不触达任何真实 embedding:打桩成 FakeEmbeddings。
子进程方案在个别 Windows 环境可能起不来(端口/杀软/无 chroma.exe),
起不来就 skip 并留手工验证清单,不硬判失败。
"""

from __future__ import annotations

import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _chroma_exe() -> Path:
    """优先用 venv 里的 chroma(与客户端严格同版本),没有则 skip。"""
    exe = Path(sys.executable).parent / ("chroma.exe" if sys.platform == "win32" else "chroma")
    return exe


@pytest.fixture(scope="module")
def chroma_server(tmp_path_factory: pytest.TempPathFactory):
    """启动一次性 chroma run 子进程,返回 (host, port)。"""
    exe = _chroma_exe()
    if not exe.exists():
        pytest.skip(f"未找到 chroma CLI: {exe}")

    root = tmp_path_factory.mktemp("chroma-server")
    data_dir = root / "data"
    data_dir.mkdir()
    host, port = "127.0.0.1", _free_port()

    import os

    env = os.environ.copy()
    env["ANONYMIZED_TELEMETRY"] = "False"
    env["CHROMA_ANONYMIZED_TELEMETRY"] = "False"

    # 服务日志必须落文件,不能用 stdout=PIPE:chroma 每次写入都打多行日志,
    # PIPE 缓冲(~64KB)在无人读取时会写满,服务端阻塞在写日志上、
    # 客户端等 HTTP 响应,形成死锁(冷服务首次 add 实测永久挂起)。
    log_file = (root / "server.log").open("wb")
    proc = subprocess.Popen(
        [
            str(exe), "run",
            "--path", str(data_dir),
            "--host", host,
            "--port", str(port),
        ],
        stdout=log_file,
        stderr=subprocess.STDOUT,
        env=env,
    )

    import chromadb

    client = None
    deadline = time.time() + 60
    last_error: Exception | None = None
    while time.time() < deadline:
        if proc.poll() is not None:
            log_file.close()
            tail = _read_tail(log_file.name)
            pytest.skip(f"chroma server 进程提前退出:\n{tail}")
        try:
            # 用与 vector_store 相同的 settings,避免 chromadb 按 host 缓存
            # System 时因 settings 不一致报 "already exists ... different settings"
            from agents.retrieval.vector_store import _telemetry_settings

            client = chromadb.HttpClient(
                host=host, port=port, settings=_telemetry_settings()
            )
            client.heartbeat()
            break
        except Exception as exc:  # 启动中,继续等
            last_error = exc
            time.sleep(0.5)
    else:
        _terminate(proc)
        log_file.close()
        pytest.skip(f"chroma server 60s 内未就绪: {last_error}")

    yield host, port

    _terminate(proc)
    log_file.close()


def _read_tail(path: str, max_bytes: int = 1500) -> str:
    """读日志文件末尾(进程提前退出时用于 skip 说明)。"""
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - max_bytes))
            return f.read().decode("utf-8", errors="replace")
    except OSError:
        return "(日志不可读)"


def _terminate(proc: subprocess.Popen) -> None:
    """终止服务进程;Windows 上 chroma.exe 是 launcher,连子进程一起 /T 掉。"""
    if proc.poll() is not None:
        return
    if sys.platform == "win32":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
    else:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


@pytest.fixture
def server_mode(monkeypatch: pytest.MonkeyPatch, chroma_server):
    """把 vector_store 切到 server 模式 + embedding 打桩。"""
    from langchain_core.embeddings import FakeEmbeddings

    from agents.retrieval import embeddings, vector_store

    host, port = chroma_server
    monkeypatch.setattr(vector_store, "get_chroma_mode", lambda: "server")
    monkeypatch.setattr(vector_store, "get_chroma_host", lambda: host)
    monkeypatch.setattr(vector_store, "get_chroma_port", lambda: port)
    monkeypatch.setattr(vector_store, "get_chroma_token", lambda: "")
    monkeypatch.setattr(
        embeddings, "get_embeddings", lambda: FakeEmbeddings(size=64)
    )
    assert vector_store._connection_key() == f"http://{host}:{port}"
    return vector_store


class TestServerMode:
    def test_add_search_delete_over_http(self, server_mode):
        """HttpClient 路径:写入 -> 检索 -> 按 record_id 删除(删除不需要 embedding)。"""
        vs = server_mode
        uid = 31415

        vs.add_chunks(
            user_id=uid,
            texts=["高血压患者每日限盐五克", "糖尿病饮食控制碳水摄入"],
            metadatas=[
                {"record_id": 901, "user_id": uid},
                {"record_id": 902, "user_id": uid},
            ],
            ids=["rec-901-c0", "rec-902-c0"],
        )

        # 走 HTTP 的语义检索能取到这两条
        hits = vs.similarity_search_with_score(uid, query="限盐", k=2)
        assert len(hits) == 2

        # 删除走原生 HttpClient,不碰 embedding
        vs.delete_by_record_id(uid, 901)
        raw = vs._get_raw_client().get_collection(
            vs._medical_records_collection_name(uid)
        )
        remaining = raw.get()["ids"]
        assert remaining == ["rec-902-c0"]

    def test_reset_collection_over_http(self, server_mode):
        """server 模式下物理 drop collection 也走 HTTP。"""
        vs = server_mode
        uid = 2718

        vs.add_chunks(
            user_id=uid,
            texts=["康复动作注意事项"],
            metadatas=[{"record_id": 1, "user_id": uid}],
            ids=["rec-1-c0"],
        )
        name = vs._medical_records_collection_name(uid)
        assert name in [c.name for c in vs._get_raw_client().list_collections()]

        vs.reset_collection(uid)
        assert name not in [c.name for c in vs._get_raw_client().list_collections()]
