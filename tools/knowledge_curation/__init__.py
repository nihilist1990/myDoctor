"""知识采集与人工审批后台(独立 CLI 雏形)。

管线(向量化后置,本期只做前 5 段)::

    URL / 本地文件 ──▶ fetcher(直连 HTTP / Playwright 占位 / 手工 import)
                   ──▶ raw 原件落盘(不入 git)
                   ──▶ 规则打标识(sha256/类型/大小/HTML 标题预览)
                   ──▶ staging/items.jsonl 待审批队列
                   ──▶ 人工 CLI 批准时补领域/分级/许可/署名/摘要
                   ──▶ approved 条目留在文件中(index_status=not_indexed)

未来第 6 段(向量化)只消费 :func:`tools.knowledge_curation.store.iter_indexable_items`,
本包**不 import** chromadb / embedding / 主应用任何模块。

运行方式(在项目根目录)::

    python -m tools.knowledge_curation fetch https://www.who.int/...
    python -m tools.knowledge_curation import ./local.pdf --origin https://...
    python -m tools.knowledge_curation pending
    python -m tools.knowledge_curation approve <item_id>
"""

__version__ = "0.1.0"
