"""向量库封装(Chroma,支持嵌入式 / 独立服务两种部署模式)。

设计重点
--------
1. 单一职责:只负责"向量存取",不关心数据来自哪里、切分逻辑是什么。
   领域逻辑(医疗记录如何索引)放在 medical_record_indexer.py。
2. 两种部署模式(由 ``.env`` 的 ``CHROMA_MODE`` 切换,代码零改动):
   - ``local``(默认):嵌入式 PersistentClient,直接打开本地 ``data/chroma``
     目录,和 SQLite 同一种"零部署"风格,单进程独占。
   - ``server``:连独立运行的 chroma 服务(``chroma run``,scripts/
     start_chroma_server.bat),支持多个写入方(Streamlit + 数据采集后台)
     并发访问同一份数据。服务端**不负责算 embedding**,各客户端自己
     调 embedding 服务算好向量再写入——所以所有写入方必须用同一个
     embedding 模型(当前 bge-m3,1024 维),否则同库语义不一致。
3. 每用户一个 collection:``u{uid}_medical_records``(Q16 决策)。
4. 缓存:client/store 按"连接标识"(local 模式带 CHROMA_DIR,
   server 模式带 host:port)+ uid 缓存——key 里带连接标识,
   测试 monkeypatch ``CHROMA_DIR`` 或切 server 后不会拿到旧实例。

两条访问路径(关键设计)
------------------------
- **写入 / 语义检索**:走 LangChain ``Chroma`` 包装,必须有 embedding 模型;
  未配置时由调用方用 ``is_embedding_available()`` 守卫并安静降级。
- **删除 / 重置(管理操作)**:走 chromadb **原生 client**
  (local=PersistentClient / server=HttpClient),
  ``collection.delete(where=...)`` / ``delete_collection`` 按 id/元数据操作,
  **完全不需要 embedding**。这样即使用户当初配着 key 建了索引、后来清空了
  API key,删除医疗记录时向量仍然能被清干净——隐私场景下删除路径绝不能
  依赖一个可能被关掉的开关(见 CLAUDE.md "数据删除要同步清理向量库")。

多用户约定(防漏)
------------------
- 所有针对用户医疗记录 collection 的 helper 都必须传 ``user_id: int``。
  签名上不给默认值,漏传直接 TypeError(fail loud)。
- 公共知识库(``medical_knowledge_chunks``)不隔离,不需要 user_id——
  它装的是食物成分表、临床指南等公共数据。

Java 开发者注意
---------------
- Chroma 在这里类似一个本地 Elasticsearch:文档 + metadata + 相似度检索。
- local/server 两种模式的关系,有点像 SQLite(嵌入式,打开文件)
  vs MySQL(独立服务,发 HTTP)——SQLite 自己也提供同一套 API。
- ``Document(page_content, metadata)`` 是 LangChain 通用的"文档"抽象,
  类似 Spring Data 里 Generic Entity + 一个 String body。
- 原生 client 与 LangChain 包装的关系,有点像 JDBC 连接 与 JPA Repository:
  管理操作(删表)直接走底层更稳,业务读写走上层抽象。
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Any

import chromadb
from chromadb.config import Settings as ChromaSettings

from config.settings import (
    get_chroma_host,
    get_chroma_mode,
    get_chroma_port,
    get_chroma_token,
)

logger = logging.getLogger(__name__)

# 本地 Chroma 持久化目录,和 SQLite 同级,统一放在 data/ 下。
# 仅 CHROMA_MODE=local 时使用;server 模式数据目录由 `chroma run --path` 持有。
# 注意:约定与 storage.db.DB_PATH 一样,每次用时读模块属性,
# 测试通过 monkeypatch.setattr(vector_store, "CHROMA_DIR", tmp) 隔离。
CHROMA_DIR = Path("data/chroma")

# 权威知识库 collection:食物成分表、指南、药品说明书等(不隔离,公共)
MEDICAL_KNOWLEDGE_COLLECTION = "medical_knowledge_chunks"


class EmbeddingIdentityMismatchError(RuntimeError):
    """collection 盖章的 embedding 身份与当前配置不一致。

    换 embedding 模型/维度后,继续往旧 collection 写会让同库向量语义
    不一致(检索结果错乱)。这是 fail-loud 的硬拦截,错误信息必须带:
    collection 名、盖章身份、当前身份,以及处置方向(重建 collection
    或切回原模型),不能让调用方对着裸 DimensionMismatch 猜。
    """


def _medical_records_collection_name(user_id: int) -> str:
    """按用户 id 生成 collection 名。

    命名格式:``u{uid}_medical_records``
    Chroma collection 名必须 3~63 字符 + 只允许字母数字下划线连字符 +
    以字母/数字开头,格式满足。
    """
    if not isinstance(user_id, int):
        raise TypeError(
            f"user_id 必须是 int,收到 {type(user_id).__name__}={user_id!r}"
        )
    return f"u{user_id}_medical_records"


# ============================================================
# chromadb 原生 client:删除/重置路径专用(不需要 embedding)
# ============================================================

# 按"连接标识"缓存原生 client:
#   local  -> "local:{CHROMA_DIR}",server -> "http://{host}:{port}"
# key 里带连接信息,保证 monkeypatch CHROMA_DIR / 切换模式后隔离。
_RAW_CLIENTS: dict[str, Any] = {}
# client / store 构造不是原子的,后台任务线程与 UI 线程可能并发首次访问。
# 必须用 RLock(可重入),不能用 Lock:get_*_store() 持锁后会调
# _build_chroma() -> _get_raw_client(),冷 client 时后者在同一线程内再次
# 申请这把锁——普通 Lock 会自死锁(冷启动第一次 add_chunks 实测永久挂起)。
_CLIENT_LOCK = threading.RLock()

def _telemetry_settings() -> ChromaSettings:
    """每次新建一份关闭遥测的 Settings(医疗健康数据,不发产品使用统计)。

    必须逐实例新建、不能共享模块级单例:chromadb 构造 HttpClient 时会
    **就地改写**传入的 Settings(把 chroma_api_impl 钉成 fastapi.FastAPI、
    写死 chroma_server_host/port)。若 local/server 两种 client 复用同一个
    Settings 对象,先建过 HttpClient 后,PersistentClient 也会被这个被污染
    的 api_impl 带去走 HTTP,连一个已经关闭的随机端口(实测跨测试污染)。
    """
    return ChromaSettings(anonymized_telemetry=False)


def _connection_key() -> str:
    """当前配置对应的连接标识,也是所有缓存 key 的前缀。"""
    if get_chroma_mode() == "server":
        return f"http://{get_chroma_host()}:{get_chroma_port()}"
    return f"local:{CHROMA_DIR}"


def _get_raw_client() -> Any:
    """返回 chromadb 原生 client(按连接标识缓存)。

    CHROMA_MODE=local  -> PersistentClient(进程内直接打开数据目录)
    CHROMA_MODE=server -> HttpClient(连独立 chroma 服务)
    两种 client 的删/改 API 完全一致,上层无感知。
    """
    key = _connection_key()
    client = _RAW_CLIENTS.get(key)
    if client is None:
        with _CLIENT_LOCK:  # double-checked locking,避免并发首次构造
            client = _RAW_CLIENTS.get(key)
            if client is None:
                if get_chroma_mode() == "server":
                    headers = (
                        {"Authorization": f"Bearer {get_chroma_token()}"}
                        if get_chroma_token()
                        else None
                    )
                    client = chromadb.HttpClient(
                        host=get_chroma_host(),
                        port=get_chroma_port(),
                        headers=headers,
                        settings=_telemetry_settings(),
                    )
                else:
                    CHROMA_DIR.mkdir(parents=True, exist_ok=True)
                    client = chromadb.PersistentClient(
                        path=str(CHROMA_DIR),
                        settings=_telemetry_settings(),
                    )
                _RAW_CLIENTS[key] = client
    return client


def _get_raw_collection(collection_name: str) -> Any | None:
    """按名取原生 collection;不存在返回 None(等于"没有向量可删")。"""
    try:
        return _get_raw_client().get_collection(collection_name)
    except chromadb.errors.NotFoundError:
        return None


def _drop_collection_if_exists(collection_name: str) -> None:
    """物理删除 collection;不存在视为成功(删除天然幂等)。"""
    try:
        _get_raw_client().delete_collection(collection_name)
    except chromadb.errors.NotFoundError:
        pass


# ============================================================
# LangChain store:写入/语义检索路径(需要 embedding)
# ============================================================

def _build_chroma(collection_name: str) -> Any:
    """构造 LangChain Chroma store(需要 embedding 已配置)。

    两种模式都通过 ``client=`` 传入本模块缓存的原生 client,让"删除路径"
    与"读写路径"共享同一个 System:
    - 若传 persist_directory,LangChain 会自己另 new 一个默认 settings 的
      PersistentClient,与我们带 anonymized_telemetry=False 的 client 在同一
      目录撞车(chromadb 按目录缓存 System,settings 不一致直接 ValueError);
    - server 模式本来就不该由客户端碰数据目录(归 `chroma run` 进程管)。
    """
    from langchain_chroma import Chroma

    from retrieval.embeddings import get_embeddings

    return Chroma(
        collection_name=collection_name,
        embedding_function=get_embeddings(),
        client=_get_raw_client(),
    )


# (连接标识, collection 名) -> store 实例。key 带连接标识与 collection 名,
# 测试换目录/切模式后不撞缓存,用户 collection 与公共知识库也走同一套缓存。
_STORES: dict[tuple[str, str], Any] = {}


def _get_store(collection_name: str) -> Any:
    """按 collection 名返回 LangChain Chroma store(按连接+collection 缓存)。"""
    key = (_connection_key(), collection_name)
    store = _STORES.get(key)
    if store is None:
        with _CLIENT_LOCK:
            store = _STORES.get(key)
            if store is None:
                store = _build_chroma(collection_name)
                _STORES[key] = store
    return store


def get_medical_records_store(user_id: int) -> Any:
    """返回指定用户的医疗记录 Chroma vector store(按连接+collection 缓存)。"""
    return _get_store(_medical_records_collection_name(user_id))


def get_medical_knowledge_store() -> Any:
    """返回权威医学知识库的 Chroma vector store(公共,不隔离)。"""
    return _get_store(MEDICAL_KNOWLEDGE_COLLECTION)


def _invalidate_store_cache(collection_name: str) -> None:
    """清掉指定 collection 的 store 缓存(drop/盖章后调用,防止拿到失效句柄)。"""
    _STORES.pop((_connection_key(), collection_name), None)


def _invalidate_medical_records_cache(user_id: int) -> None:
    """清掉指定用户的 store 缓存(reset/drop 后调用)。"""
    _invalidate_store_cache(_medical_records_collection_name(user_id))


def _invalidate_knowledge_cache() -> None:
    _invalidate_store_cache(MEDICAL_KNOWLEDGE_COLLECTION)


# ============================================================
# Embedding 身份校验:所有写入的唯一前置闸门
# ============================================================

# collection metadata 里的三个盖章键(值类型:str/str/int)
_STAMP_KEYS = ("emb_provider", "emb_model", "emb_dim")


def _stamp_meta(identity) -> dict[str, str | int]:
    """身份卡 → collection metadata 盖章片段。"""
    return {
        "emb_provider": identity.provider,
        "emb_model": identity.model,
        "emb_dim": identity.dimension,
    }


def _format_identity(identity) -> str:
    return f"{identity.provider}/{identity.model}/{identity.dimension}维"


def _raise_mismatch(collection_name: str, *, stamped: str, current: str) -> None:
    raise EmbeddingIdentityMismatchError(
        f"collection '{collection_name}' 的 embedding 身份与当前配置不一致:\n"
        f"  库内盖章: {stamped}\n"
        f"  当前配置: {current}\n"
        f"同库混用不同 embedding 会让检索语义错乱。处置二选一:\n"
        f"  1) .env 切回盖章所用 embedding 配置; \n"
        f"  2) 确认旧数据可弃后重建该 collection(用户库走 reset_collection,\n"
        f"     知识库按命名空间删除),再用新配置写入。"
    )


def _ensure_collection_identity(collection_name: str) -> None:
    """写入前确保 collection 存在且 embedding 身份与当前配置一致。

    四种分支:
    1. collection 不存在 → 带盖章创建(首写即定型,空库无法事后探测维度);
    2. 已盖章 → 身份全等放行,否则抛 :class:`EmbeddingIdentityMismatchError`;
    3. 老库未盖章且有向量 → 探测存量维度:一致则补盖章放行,不一致抛错;
    4. 老库未盖章且为空 → 直接补盖章。

    任何 create / modify 之后失效 LangChain store 缓存,防止持有旧句柄。
    """
    from retrieval.embeddings import get_embedding_identity

    identity = get_embedding_identity()
    collection = _get_raw_collection(collection_name)

    if collection is None:
        _get_raw_client().create_collection(
            collection_name, metadata=_stamp_meta(identity)
        )
        _invalidate_store_cache(collection_name)
        logger.info(
            "collection created with embedding stamp: %s (%s)",
            collection_name, _format_identity(identity),
        )
        return

    meta = collection.metadata or {}
    stamped = {k: meta.get(k) for k in _STAMP_KEYS}
    current_tuple = (identity.provider, identity.model, identity.dimension)

    if all(stamped[k] is not None for k in _STAMP_KEYS):
        if (
            tuple(stamped[k] for k in _STAMP_KEYS) != current_tuple
        ):
            stamped_text = (
                f"{stamped['emb_provider']}/{stamped['emb_model']}/"
                f"{stamped['emb_dim']}维"
            )
            _raise_mismatch(
                collection_name,
                stamped=stamped_text,
                current=_format_identity(identity),
            )
        return

    # 老库未盖章:用存量向量的真实维度判定能否安全写入
    data = collection.get(include=["embeddings"], limit=1)
    existing_embeddings = data.get("embeddings") if data else None
    existing_dim = (
        len(existing_embeddings[0])
        if existing_embeddings is not None and len(existing_embeddings)
        else None
    )
    if existing_dim is not None and existing_dim != identity.dimension:
        _raise_mismatch(
            collection_name,
            stamped=f"未盖章老库,存量向量 {existing_dim}维",
            current=_format_identity(identity),
        )

    # ⚠️ modify() 是整份替换(语义像 HTTP PUT 而非 PATCH):先合并旧
    # metadata 再传,只传三个戳键会抹掉 collection 的其它元数据。
    collection.modify(metadata={**meta, **_stamp_meta(identity)})
    _invalidate_store_cache(collection_name)
    logger.info(
        "legacy collection backfilled embedding stamp: %s (%s)",
        collection_name, _format_identity(identity),
    )


def _write_chunks(
    collection_name: str,
    texts: list[str],
    metadatas: list[dict[str, Any]],
    ids: list[str],
) -> None:
    """统一写入内核:身份校验 → add_texts。所有 add_* 路径收口到这里。"""
    if not texts:
        return
    _ensure_collection_identity(collection_name)
    _get_store(collection_name).add_texts(
        texts=texts, metadatas=metadatas, ids=ids
    )


# ============================================================
# 用户医疗记录:写入 / 检索(需要 embedding)
# ============================================================

def add_chunks(
    user_id: int,
    texts: list[str],
    metadatas: list[dict[str, Any]],
    ids: list[str],
) -> None:
    """把一批文本片段写入指定用户的向量库。

    ids 必须显式提供,这样后续可以按 id 精确删除/更新,而不是猜。
    走统一内核:写入前完成 embedding 身份校验/盖章。
    """
    _write_chunks(
        _medical_records_collection_name(user_id),
        texts, metadatas, ids,
    )


def similarity_search_with_score(
    user_id: int, query: str, k: int = 4
) -> list[tuple[Any, float]]:
    """在指定用户的 collection 里做带相似度分数的检索。

    Chroma 默认返回的是距离(越小越相似),不同距离度量需要换算才能解读,
    这里直接透传,UI/工具按需展示。
    """
    store = get_medical_records_store(user_id)
    return store.similarity_search_with_score(query=query, k=k)


# ============================================================
# 用户医疗记录:删除 / 重置(原生 client,不需要 embedding)
# ============================================================

def delete_by_record_id(user_id: int, record_id: int) -> None:
    """删除某条 record_id 对应的所有 chunk(在该用户的 collection 里)。

    走 chromadb 原生 client 按 where 元数据删除,**不依赖 embedding 配置**。
    collection 尚不存在(从未建过索引)时静默 no-op。
    删除失败直接抛出,由 service 层决定记录日志还是提示用户——
    隐私场景不允许静默成功。
    """
    collection = _get_raw_collection(_medical_records_collection_name(user_id))
    if collection is None:
        logger.info(
            "vector delete skipped: collection not found for user=%d record=%s",
            user_id, record_id,
        )
        return
    collection.delete(where={"record_id": int(record_id)})
    logger.info("vectors deleted: user=%d record=%s", user_id, record_id)


def reset_collection(user_id: int) -> None:
    """物理删除指定用户的医疗记录 collection,用于"重建索引"/"清空数据"。

    不需要 embedding。删完后失效 LangChain store 缓存,
    下次写入时 get_or_create 会重建空 collection。
    """
    _drop_collection_if_exists(_medical_records_collection_name(user_id))
    _invalidate_medical_records_cache(user_id)
    logger.info("medical_records collection dropped: user=%d", user_id)


# ============================================================
# 权威知识库 collection 的增删查(公共,不需要 user_id)
# ============================================================

def add_knowledge_chunks(
    texts: list[str],
    metadatas: list[dict[str, Any]],
    ids: list[str],
) -> None:
    """把权威知识 chunk 写入 medical_knowledge_chunks collection。

    走统一内核:写入前完成 embedding 身份校验/盖章。
    """
    _write_chunks(MEDICAL_KNOWLEDGE_COLLECTION, texts, metadatas, ids)


def knowledge_similarity_search_with_score(
    query: str, k: int = 4
) -> list[tuple[Any, float]]:
    """在权威知识库中做语义检索(公共知识库,不需要 user_id)。"""
    store = get_medical_knowledge_store()
    return store.similarity_search_with_score(query=query, k=k)


def reset_knowledge_collection() -> None:
    """物理清空权威知识库 collection(公共,不需要 embedding)。"""
    _drop_collection_if_exists(MEDICAL_KNOWLEDGE_COLLECTION)
    _invalidate_knowledge_cache()
    logger.info("knowledge collection dropped")


def delete_knowledge_by_item_id(item_id: str) -> int:
    """删除知识采集后台某个 curation 条目的全部 chunk(按 metadata 删)。

    与用户记录删除路径同理:走 chromadb **原生 client**,不依赖 embedding
    ——条目被拒绝/撤回时,即使 embedding 服务不可用也必须删得掉
    (CLAUDE.md "数据删除不依赖 embedding" 硬约定)。collection 尚不存在或
    本来没有该条目的向量时返回 0(天然幂等);删除失败直接抛出。
    """
    collection = _get_raw_collection(MEDICAL_KNOWLEDGE_COLLECTION)
    if collection is None:
        return 0
    existing = collection.get(where={"item_id": item_id}, include=[])
    ids = existing.get("ids", []) if existing else []
    if not ids:
        return 0
    collection.delete(ids=ids)
    logger.info("knowledge vectors deleted: item_id=%s count=%d", item_id, len(ids))
    return len(ids)


def delete_knowledge_by_id_prefixes(prefixes: tuple[str, ...]) -> int:
    """删除 id 命中任一前缀的全部 chunk(内置知识命名空间替换用)。

    Chroma where 没有 "id starts-with" 条件,所以走"原生 client 枚举全量
    id(limit/offset 分批)→ Python 侧过滤前缀 → 批量 delete"。不需要
    embedding。这是 :func:`reset_knowledge_collection`(整库 drop)的安全
    替代:重建内置知识时不会误删 ``cur-*`` 采集向量。
    """
    collection = _get_raw_collection(MEDICAL_KNOWLEDGE_COLLECTION)
    if collection is None:
        return 0

    batch = 1000
    offset = 0
    matched: list[str] = []
    while True:
        data = collection.get(include=[], limit=batch, offset=offset)
        ids = data.get("ids", []) if data else []
        if not ids:
            break
        matched.extend(i for i in ids if i.startswith(prefixes))
        offset += len(ids)
        if len(ids) < batch:
            break

    if not matched:
        return 0
    # 删除同样分批,避免单批过大
    for start in range(0, len(matched), batch):
        collection.delete(ids=matched[start:start + batch])
    logger.info(
        "knowledge vectors deleted by prefixes %s: count=%d", prefixes, len(matched)
    )
    return len(matched)


def list_knowledge_curated_item_ids() -> set[str]:
    """枚举知识 collection 中所有"采集后台条目"的 item_id(去重)。

    只有采集后台写入的 chunk 带 ``item_id`` metadata;内置 CSV/Markdown
    知识(food-/md- 前缀)不带,不会被误收进孤儿回收集合。走原生 client,
    不需要 embedding。
    """
    collection = _get_raw_collection(MEDICAL_KNOWLEDGE_COLLECTION)
    if collection is None:
        return set()
    data = collection.get(include=["metadatas"])
    metadatas = data.get("metadatas", []) if data else []
    return {
        m.get("item_id")
        for m in metadatas
        if isinstance(m, dict) and m.get("item_id")
    }
