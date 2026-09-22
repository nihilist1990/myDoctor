"""文档切分策略的唯一事实来源(single source of truth)。

为什么要集中
--------------
切分参数散落在各 indexer 里时(食物 CSV 不切、Markdown 手写滑窗、
医疗记录 500/100),改一次切分参数要动多个文件(Shotgun Surgery),
而且 CLAUDE.md 要求"统一走 RecursiveCharacterTextSplitter"落不了地。

现在所有 indexer 都调这里:具体策略按文档的 **metadata 特征(``chunk_type``)**
选择,而不是到处手写切分逻辑:

=====================================================
chunk_type                    策略        参数(目标)
=====================================================
``medical_record``      自由文本递归切分    500 字符 / 100 重叠,中文标点优先
``markdown_section``    先按 ``##`` 结构切   500 字符递归兜底 + 标题携带
``guideline_section``   指南 PDF 纯文本     500/100,走自由文本递归(PDF 没有
                                          可靠的 ``##`` 结构,不做标题预切)
``structured_food_row`` 结构化行,**原子不切** ——
=====================================================

结构化行为什么不切:一行食物成分 = 一个被数字绑定的完整语义单元
(能量/蛋白/脂肪/纤维/钠必须在同一个 chunk 里),切碎了检索命中后
拿到的是半行数字,反而降低召回质量。

新增知识源类型时该怎么办
------------------------
1. 定一个新的 ``chunk_type`` 字符串(同时写入对应 indexer 的 metadata);
2. 在 :data:`SPECS` 里注册一条 :class:`ChunkSpec`;
3. 如果它只是参数不同(如更大的窗口),直接用通用递归切分器即可;
   如果有特殊结构(像 Markdown 要保小节完整),参照 Markdown 处理写一个
   "结构预切 + 递归兜底"函数,放在本模块,不要在 indexer 里另起炉灶。

Java 开发者注意
---------------
- 这相当于一个 ``ChunkStrategyRegistry``(策略注册表):key 是 metadata 里的
  ``chunk_type``(起到 enum 的作用),value 是策略规格。
- ``@lru_cache`` 让构造好的切分器实例复用(类似 Spring singleton),
  因为 RecursiveCharacterTextSplitter 无状态、可安全共享。
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache


@dataclass(frozen=True)
class ChunkSpec:
    """一类文档的切分规格(不可变值对象,类似 Java record)。"""

    chunk_type: str
    chunk_size: int
    chunk_overlap: int
    # atomic=True:该类型一个逻辑单元就是一个 chunk,不做任何切分
    atomic: bool = False


# 中文友好分隔符:段落 > 换行 > 句末标点 > 空格 > 逐字符("")兜底
_CN_SEPARATORS: tuple[str, ...] = (
    "\n\n",
    "\n",
    "。",
    "!",
    "?",
    ";",
    ";",
    "!",
    "?",
    ",",
    " ",
    "",
)

MEDICAL_RECORD_SPEC = ChunkSpec(
    chunk_type="medical_record",
    chunk_size=500,
    chunk_overlap=100,
)

MARKDOWN_SECTION_SPEC = ChunkSpec(
    chunk_type="markdown_section",
    chunk_size=500,
    chunk_overlap=100,
)

# 政府指南 PDF(如卫健委食养指南)经 pdfplumber 提取后是无可靠标题结构的
# 纯文本,直接走自由文本递归切分;参数与 markdown_section 一致。
GUIDELINE_SECTION_SPEC = ChunkSpec(
    chunk_type="guideline_section",
    chunk_size=500,
    chunk_overlap=100,
)

# 一行食物 = 一个原子语义单元(见模块 docstring)
FOOD_ROW_SPEC = ChunkSpec(
    chunk_type="structured_food_row",
    chunk_size=0,
    chunk_overlap=0,
    atomic=True,
)

# chunk_type -> 规格 的注册表。新增类型在这里注册。
SPECS: dict[str, ChunkSpec] = {
    spec.chunk_type: spec
    for spec in (
        MEDICAL_RECORD_SPEC,
        MARKDOWN_SECTION_SPEC,
        GUIDELINE_SECTION_SPEC,
        FOOD_ROW_SPEC,
    )
}


@lru_cache(maxsize=None)
def _get_splitter(chunk_size: int, chunk_overlap: int):
    """按参数缓存递归切分器(延迟 import,与项目其他重依赖一致)。"""
    from langchain_text_splitters import RecursiveCharacterTextSplitter

    return RecursiveCharacterTextSplitter(
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
        # 默认 separators 是 ["\n\n", "\n", " ", ""],中文里 "" 逐字符兜底很重要,
        # 额外加中文标点让切点更自然
        separators=list(_CN_SEPARATORS),
    )


def split_prose(text: str, spec: ChunkSpec = MEDICAL_RECORD_SPEC) -> list[str]:
    """自由文本切分(医疗记录 / Markdown 超长小节兜底都走这里)。"""
    if not text or not text.strip():
        return []
    return _get_splitter(spec.chunk_size, spec.chunk_overlap).split_text(text)


def split_atomic(text: str) -> list[str]:
    """结构化单元:不切,空文本返回空列表(保持与其他策略一致的空值约定)。"""
    if not text or not text.strip():
        return []
    return [text]


def _split_markdown_into_sections(body: str) -> list[str]:
    """按二级标题(## )把 Markdown 正文切成小节,标题行留在各小节开头。

    一级标题(#)和标题前的引言并入第一节,不丢内容。
    """
    sections: list[str] = []
    current: list[str] = []
    for line in body.splitlines():
        if line.startswith("## ") and current:
            sections.append("\n".join(current).strip())
            current = [line]
        else:
            current.append(line)
    if current:
        sections.append("\n".join(current).strip())
    return [s for s in sections if s]


def split_markdown(body: str, spec: ChunkSpec = MARKDOWN_SECTION_SPEC) -> list[str]:
    """Markdown 知识包:先保 ``##`` 小节完整,超长小节再递归切分。

    递归切出来的后续片段会重新带上本小节的 ``##`` 标题,避免命中片段
    丢失"这属于哪一节"的上下文。
    """
    chunks: list[str] = []
    for section in _split_markdown_into_sections(body):
        if len(section) <= spec.chunk_size:
            chunks.append(section)
            continue

        lines = section.splitlines()
        header = next((ln for ln in lines if ln.startswith("## ")), None)
        pieces = split_prose(section, spec)
        for i, piece in enumerate(pieces):
            # 第一片保留原文(含标题);后续片补上标题上下文
            if header and i > 0 and not piece.startswith(header):
                piece = f"{header}\n{piece}"
            chunks.append(piece)
    return chunks
