# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project

MyDoctor AI — Streamlit Web 原型 v0.6, 一个用于学习 LangChain / LangGraph 的**个人医疗记录 + 健身/饮食/康复/体态计划** AI Agent。定位为**中国内地个人健康管理辅助工具**,不替代医生诊断,处理长期敏感个人健康数据,写代码时优先考虑隐私、可删除、审计边界。

用户是 **Java 开发者**在通过本项目学习 Python/LangChain。生成或解释 Python 代码时,对不同于 Java 常规习惯(缩进、装饰器、`with` 上下文管理器、生成器 `yield`、`|` 运算符重载、延迟 import、`with_structured_output` 等)加简短的“Java 开发者注意”式说明。

## 常用命令

```bash
# 启动 Streamlit 应用(会自动创建 data/mydoctor.db)
streamlit run app.py

# 安装依赖
pip install -r requirements.txt

# 全部测试(单元 + UI 烟雾,~106 项)
python -m pytest tests/ -v

# 只跑 Streamlit 页面烟雾测试(基于 streamlit.testing.v1.AppTest, 使用临时 DB, 不调 LLM)
python -m pytest tests/test_ui_smoke.py -v

# 只跑某个测试文件 / 单个用例
python -m pytest tests/test_rehab_generation.py -v
python -m pytest tests/test_rehab_generation.py::test_xxx -v
```

配置在 `.env`(参考 `.env.example`)。默认 provider 是**火山方舟 (Ark)**,`ARK_MODEL` 填的是 inference endpoint id(形如 `ep-xxxxx`),不是模型名。未配置 API key 时 UI 仍能运行,LLM 相关功能会安静降级到占位逻辑。

## 分层架构

```text
UI Page (pages/*.py, Streamlit)     只关心用户交互 + 展示
   ↓
Service (services/*)                业务接口稳定,聚合多个 chain + DB + 规则引擎
   ↓
Agent / Chain (agents/chains/*)     LangChain 结构化输出 + LangGraph 工作流
   ↓
LLM (agents/llm.py)                 Provider 工厂(单例, @lru_cache),.env 切换 ark/deepseek/ollama
```

关键约定:

- **切换 provider / 模型**:只改 `.env`,代码零改动。所有 chain 通过 `agents/llm.py::get_chat_model()` 拿模型,通过 `retrieval/embeddings.py::get_embeddings()` 拿 embedding(embedding provider 独立于 LLM provider)。视觉模型(VLM)同理走 `agents/llm.py::get_vision_model()`,独立的 `.env` 项 `ARK_VISION_MODEL`(视觉 endpoint id),用 `config/settings.py::is_vision_available()` 判断。
- **结构化输出**:一律走 `agents/llm.py::invoke_structured(chain, ctx, output_name=...)`。LangChain 的 `with_structured_output` 在解析失败时返回 `None`,`invoke_structured` 会把它转成 `StructuredOutputEmptyError`,由 service 层 fallback 到占位方案。**不要直接 `chain.invoke(...).model_dump()`**。
- **LLM 调用要走 `LogContext`**:`services/log_service.py` 提供的 `with` 上下文管理器,写入 `operation_logs` 表(耗时 / 状态 / 输入输出),供“操作日志”页面审计。新增 LLM 调用点必须补上。
- **UI 数据库路径可被 monkeypatch**:测试通过 `monkeypatch.setattr(storage.db, "DB_PATH", tmp_path/...)` 隔离数据库,同时把 `is_embedding_available` 打成 `False`。所以 service 层里不要缓存 `DB_PATH`,每次读 `db.DB_PATH`。
- **计划生成是 generator + `yield`**:`services/{fitness,diet,rehab,posture}_service.py::generate_plan_stream()` 逐步 yield 进度事件,由 `ui/progress.py` 统一渲染成 `st.status + st.progress`。新增计划领域时保持这个约定,不要改成 callback。
- **写档案要走提议流**:Agent 工具**不能**直接改用户档案。用 `agents/tools/write_proposal_tools.py::propose_profile_update_tool` 写入 `pending_proposals` 表,由用户在 UI 上确认后才落库。这条边界由白名单(`proposal_service`)强制。
- **红色信号 = 硬拦截**:康复 / 体态 / 饮食计划遇到 red_flag / 高风险禁忌时,`service` 层直接返回警告而**不调用 LLM 生成动作**。改动这些 service 时不要绕过。
- **数据删除要同步清理向量库(不依赖 embedding)**:**写**向量(embedding 计算)可以被 `is_embedding_available()` 守卫;但**删**向量(按 id/元数据删除、drop collection)走 chromadb 原生 client,完全不需要 embedding。删除路径**绝不允许**套 `is_embedding_available()` 守卫——否则"先配 key 建索引、后清 key 删数据"会让敏感病历永久残留。删除失败要上抛给 service 层记日志(不得静默 `pass`),因为用户已经看到"删除成功"。封装见 `retrieval/vector_store.py`(原生 client 按 `(CHROMA_DIR)` 缓存,测试 monkeypatch CHROMA_DIR 即可隔离)。
- **向量能力统一收口在顶层 `retrieval/`**(横向基础设施,与 services/ storage/ 并列,不属于 agents/):三条写入路径——用户医疗记录、内置知识 reindex、采集工具——都走 `retrieval/vector_store.py::_write_chunks`(先 embedding 身份校验/盖章,再写入),新增写入点只许调内核,不另写 add_texts。
  - **身份盖章**:collection metadata 记录 `emb_provider/emb_model/emb_dim`(首写即定型,空 collection 无法事后探测维度;维度用 embed_query 探针实测,不写死模型映射);身份取自 `retrieval/embeddings.py::get_embedding_identity()`。
  - 换模型/维度后再写会抛 `EmbeddingIdentityMismatchError`(错误信息含双方身份与处置提示),**不得静默混写**——同维度不同模型也算不一致。
  - 内置 reindex 只删 `food-`/`md-` 命名空间(`delete_knowledge_by_id_prefixes`),**不再整库 drop**,`cur-*` 采集向量不受影响;采集条目 reject/reopen 后向量立即删除,`reap` CLI 子命令走纯原生 client 回收(embedding 不可用也能跑)。

## Agent 模式(AGENT_MODE)

`agents/health_agent.py` 是入口,按环境变量 `AGENT_MODE` 路由:

- `react`(默认) → `health_agent_react.py`,LangGraph prebuilt React Agent + `MemorySaver` checkpointer + 15+ 工具(readonly / knowledge / write_proposal / plan / rehab_feedback)。多轮记忆按 `thread_id` 存,超过 20 条自动截断保留最近 16 条。
- `conductor` → `health_agent_conductor.py`,自定义 StateGraph:先用 `Intent` schema 分类(urgent / qa / record_mgmt / unsupported),`urgent` / `unsupported` 走硬编码模板不调 LLM,其余转 React Agent。安全边界更强,每轮多一次 LLM 调用。

新增工具时统一放到 `agents/tools/*`,并在对应 tools list 里注册(`READONLY_TOOLS` / `KNOWLEDGE_TOOLS` / `WRITE_PROPOSAL_TOOLS` / `PLAN_TOOLS` / `REHAB_FEEDBACK_TOOLS`)。

## 跨领域编排(综合计划)

`pages/4_生成计划.py`(统一计划入口,合并了原健身/饮食/康复/体态/综合五个生成页)→ `services/plan_orchestrator.py` + `services/context_enrichment.py`,后台任务经 `services/plan_task_service.py` + `ui/plan_task_panel.py` 异步执行。

- `enrich_context()`:纯数据(不调 LLM),从档案 / 医疗记录 / 已有计划中扫描康复、健身、饮食、体态线索,汇总注入到后续 prompt 的 `user_intent`。
- `plan_orchestrator._determine_execution_order()`:按依赖排序 → `rehab → diet → fitness`,`posture` 独立。前序 domain 的 `findings` 通过 `extra_context` 传给下一个 domain(比如 rehab 输出“抗炎/subacute” → diet 自动生成抗炎饮食 → fitness 自动规避跑跳)。
- 单计划页面(饮食/康复/健身/体态)也会调 `enrich_context()`,不只综合计划用。

## RAG 与规则引擎

- 向量库:`data/chroma/`。Collection 分两类:**每用户一个** `u{uid}_medical_records`(用户病历,物理隔离;老的全用户共享名 `medical_records_chunks` 仅迁移脚本使用)和**全局共享** `medical_knowledge_chunks`(权威知识:食物成分 CSV + nutrition/rehab/posture Markdown)。
- 索引器:`retrieval/medical_record_indexer.py`(用户记录,写入/删除时同步)、`retrieval/knowledge_indexer.py`(权威知识,`reindex_all_knowledge()` 重建,目前无 UI/启动入口——全新部署知识库为空属预期,知识采集管线见 `docs/knowledge-ingestion-plan.md`)。
- **Chunk 策略集中在 `retrieval/chunking.py`(唯一事实来源)**,按 metadata 的 `chunk_type` 注册策略,**不要在 indexer 里手写切分**:
  - `medical_record`(病历自由文本):`RecursiveCharacterTextSplitter` 500 字符 / 100 重叠,中文标点分隔符;
  - `markdown_section`(知识 Markdown):先按 `## ` 保小节结构,超长再递归兜底,后续片段携带标题;
  - `structured_food_row`(食物 CSV 一行 = 一组被数字绑定的完整语义):**原子不切**;
  - 新增知识源类型 → 在 `SPECS` 注册表加一条 `ChunkSpec`(只改这一个文件),特殊结构才新增 split 函数。
- **两条访问路径**:`add_chunks` / 语义检索走 LangChain 包装(需 embedding,守卫降级);`delete_by_record_id` / `reset_collection` / `reset_knowledge_collection` 走 chromadb 原生 client(无需 embedding,见前面"数据删除"硬约定)。
- **两种部署模式(`CHROMA_MODE`,切配置不改代码)**:`local`(默认)= 嵌入式 PersistentClient 打开 `data/chroma`,单进程独占;`server` = HttpClient 连独立服务(`scripts/start_chroma_server.bat` → `chroma run --path data/chroma --host 127.0.0.1 --port 8000`),供 Streamlit 与数据采集后台等多个写入方并发。client/store 缓存 key 是"连接标识 + uid",改动连接构造时注意。三条硬约束:① local/server 严禁同时打开同一数据目录;② server 不算 embedding,各写入方必须用**同一个 embedding 模型**(bge-m3,1024 维),否则同库向量语义不一致;③ 1.5.9 的 server 无鉴权,只绑 127.0.0.1,不要暴露局域网。浏览集合用 `.venv/Scripts/chroma.exe browse <collection> --path data/chroma`(server 在跑时用 `--local --host localhost`)。
- 康复 / 体态**规则引擎**是硬编码 + 规则(不是 LLM):
  - `services/rehab_rule_engine.py` + `data/knowledge_sources/rehab/protocol_library.json`(7 个 condition) + `exercise_library.json`(35 个动作,带 `exercise_tags` / `risk_tags` / `allowed_phases`)。流程:文本 → condition + phase → 拉取 allowed/forbidden tags → 从动作库过滤候选 → 交给 LLM 从候选中选。**LLM 不能凭空生成动作**,只能从候选里挑。
  - `services/posture_rule_engine.py` + `data/knowledge_sources/posture/*.json` 同理,含 3 档训练强度(gentle/standard/challenge)。
- 反馈闭环:`services/rehab_feedback_service.py::analyze_plan_feedback()` 是纯规则(最近 1 天 danger → 暂停;连续 2 天 danger → 就医;连续 2-3 天 warn → 退阶;最近 3 天 info → 进阶),不调 LLM。

## 存储

- 单文件 SQLite:`data/mydoctor.db`,启动时 `storage/db.py::init_db()` 幂等建表,`_ensure_columns()` 幂等加列。**不要写破坏性 migration**,加字段直接扩 `_ensure_columns()`。
- 主表:`users` / `user_profiles`(24 字段) / `medical_records` / `fitness_plans` / `diet_plans` / `rehab_plans` / `posture_plans` / `pending_proposals` / `rehab_plan_feedback` / `plan_tasks` / `operation_logs`。业务表均带 `user_id` 外键做租户隔离。
- 数据管理页面(`pages/8_数据管理.py`)提供分区导出 JSON + 分区删除(需输入 `DELETE` 确认),对应个保法“可携带 / 可删除”要求,新增数据表时记得在这里补分区。

## v2 / 移动化

`docs/` 下有 v2(Flutter + FastAPI)移动化重构规划,与 v1 平行演进,当前 CLAUDE.md 描述的是 **v1 Streamlit 原型**。改动如果要向 v2 演进,先查 `docs/`。

## 医疗安全边界(硬约定)

- 出现胸痛 / 呼吸困难 / 意识障碍 / 大量出血等紧急表述时,UI 和 Agent 都走 `agents/prompts.py::MEDICAL_SAFETY_DISCLAIMER` + 急救模板,**不走 LLM 生成建议**。
- 慢性病 / 孕期 / 哺乳期 / 儿童 / 老年场景,prompt 要求 LLM 输出“建议就医”。
- 康复计划必须硬要求“需专业物理治疗师现场评估”,自我训练风险自负。
- 新增 chain 时看看 `agents/prompts.py`,尽量复用已有 disclaimer 片段,不要各自写各自的免责话术。
