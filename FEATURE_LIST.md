# MyDoctor AI 功能清单

## 系统架构

```text
UI (Streamlit pages)
  ↓
Service (业务逻辑 + 上下文装配)
  ↓
Agent / Chain / Rule Engine (AI + 规则)
  ↓
LLM / Embedding / Chroma (模型 + 向量库)
  ↓
SQLite (持久化存储)
```

---

## 一、健康档案管理

### 功能 1: 档案录入与编辑

**文件**: [pages/3_我的健康.py](pages/3_我的健康.py) → [services/profile_service.py](services/profile_service.py) → [storage/db.py](storage/db.py)

**动作流程**:
1. 用户通过表单填写基础信息、医疗信息、健身信息、偏好
2. 点击"保存档案"按钮
3. `save_profile()` 将数据写入 SQLite `user_profiles` 表
4. `get_profile()` 读取该表返回给页面

**涉及数据表**: `user_profiles`（24 个字段，包含 name/age/gender/chronic_conditions/allergies/injuries 等）

---

## 二、医疗记录管理

### 功能 2: 医疗记录增删查

**文件**: [pages/3_我的健康.py](pages/3_我的健康.py) → [services/record_service.py](services/record_service.py) → [storage/db.py](storage/db.py)

**动作流程**:
1. 用户选择记录类型、填写标题、日期、粘贴原始文本
2. 点击"解析并保存"
3. `draft_summary()` 调用 LLM chain 生成结构化摘要
4. `create_record()` 写入 SQLite `medical_records` 表
5. 同步调用 `_try_index_record()` 写入 `medical_records_chunks` 向量库
6. 用户可列表查看、按类型筛选、删除

**涉及数据表**: `medical_records`（含 record_type/title/ai_summary/risk_level/urgent_warning 等字段）

### 功能 3: AI 医疗记录解析

**文件**: [agents/chains/medical_summary_chain.py](agents/chains/medical_summary_chain.py) → [agents/schemas.py](agents/schemas.py) → `MedicalSummary` schema

**动作流程**:
1. `run_medical_summary()` 接收原始文本 + 记录类型 + 标题
2. `prompt | llm.with_structured_output(MedicalSummary)` 生成结构化摘要
3. 返回 `MedicalSummary` 含 summary/key_findings/abnormal_indicators/risk_level/urgent_warning

**输出字段**: summary, key_findings, abnormal_indicators(指标名/数值/状态), risk_level(low/medium/high), urgent_warning, should_consult_doctor

---

## 三、AI 助手

### 功能 4: AI 对话

**文件**: [pages/2_AI助手.py](pages/2_AI助手.py) → [agents/health_agent.py](agents/health_agent.py) → [agents/health_agent_react.py](agents/health_agent_react.py) → [agents/llm.py](agents/llm.py)

**动作流程**:
1. 用户输入问题
2. `answer_stream()` 根据 `AGENT_MODE` 路由到 react 或 conductor
3. React Agent 接收用户消息 + 历史 messages（checkpointer）
4. Agent 判断是否需要调用工具，调用对应工具获取数据
5. Agent 基于工具结果生成最终回答
6. 流式输出 token 给 UI

**涉及工具**: READONLY_TOOLS + KNOWLEDGE_TOOLS + WRITE_PROPOSAL_TOOLS + PLAN_TOOLS + REHAB_FEEDBACK_TOOLS

### 功能 5: 多轮对话记忆

**文件**: [agents/health_agent_react.py](agents/health_agent_react.py) → `MemorySaver` checkpointer

**动作流程**:
1. 每个会话分配 `thread_id`（UUID）
2. LangGraph 的 `MemorySaver` 按 `thread_id` 存储历史 messages
3. 每次 `agent.invoke()` 自动加载历史、追加新消息
4. 超过 20 条消息时自动截断（保留最近 16 条）
5. 用户点击"新对话"时清空 checkpointer + 生成新 thread_id

### 功能 6: 流式输出

**文件**: [agents/health_agent_react.py](agents/health_agent_react.py) → `run_agent_stream()` → [pages/2_AI助手.py](pages/2_AI助手.py) 打字机渲染

**动作流程**:
1. `agent.stream(stream_mode="messages")` 逐 token 产出 `AIMessageChunk`
2. `_extract_chunk_text()` 提取文本内容
3. 页面用 `st.empty().markdown()` 逐步替换占位符
4. 流结束后去掉光标 `▌`

### 功能 7: 意图分类 + 紧急分流 (Conductor 模式)

**文件**: [agents/health_agent_conductor.py](agents/health_agent_conductor.py) → [agents/schemas.py](agents/schemas.py) → `Intent` schema

**动作流程**:
1. `classify_intent_node` 用 `llm.with_structured_output(Intent)` 分类
2. 分类结果: urgent / qa / record_mgmt / unsupported
3. urgent → 固定急救模板（不调 LLM）
4. unsupported → 礼貌拒绝模板
5. qa / record_mgmt → 走 React Agent

### 功能 8: 主动关怀

**文件**: [services/proactive_care_service.py](services/proactive_care_service.py) → [pages/2_AI助手.py](pages/2_AI助手.py)

**动作流程**:
1. AI 助手页面加载时调用 `collect_care_signals()`
2. 收集: 康复反馈趋势、紧急医疗记录、待确认提议
3. 根据严重度生成 `greeting_hint`
4. 页面顶部展示关怀卡片 + 一键询问按钮

---

## 四、Agent 工具系统

### 功能 9: 用户档案查询工具

**文件**: [agents/tools/readonly_tools.py](agents/tools/readonly_tools.py) → `get_user_profile_tool`

**动作流程**:
1. Agent 调用 `get_user_profile_tool()`
2. 内部调用 `profile_service.get_profile()`
3. 返回 JSON 字符串（含所有非空字段）

**Docstring**: 获取当前用户健康档案

### 功能 10: 医疗记录检索工具

**文件**: [agents/tools/readonly_tools.py](agents/tools/readonly_tools.py) → 3 个工具

**工具列表**:
- `list_recent_medical_records_tool(limit)` → 按日期倒序列出最近 N 条
- `search_medical_records_tool(keyword)` → 在 title/ai_summary/risk_notes 中模糊搜索
- `get_medical_record_detail_tool(record_id)` → 获取单条完整内容

### 功能 11: 权威知识库检索工具

**文件**: [agents/tools/knowledge_tools.py](agents/tools/knowledge_tools.py) → 2 个工具

**工具列表**:
- `search_knowledge_base_tool(query, k, domain)` → 语义检索（支持 domain=nutrition/rehab）
- `query_food_nutrition_tool(food_name)` → 精确查询食物营养成分表

**底层**: [agents/retrieval/knowledge_indexer.py](agents/retrieval/knowledge_indexer.py) → `search_knowledge()` → Chroma `medical_knowledge_chunks` collection

### 功能 12: 写入提议工具

**文件**: [agents/tools/write_proposal_tools.py](agents/tools/write_proposal_tools.py) → `propose_profile_update_tool`

**动作流程**:
1. Agent 调用 `propose_profile_update_tool(field, proposed_value, reason)`
2. 调用 `proposal_service.create_profile_proposal()` 写入 `pending_proposals` 表
3. 返回 `{"ok": True, "proposal_id": ...}` 不直接写档案
4. UI 顶部展示待确认卡片，用户点击"保存"或"忽略"后才落库

### 功能 13: 饮食计划工具

**文件**: [agents/tools/plan_tools.py](agents/tools/plan_tools.py) → 2 个工具

**工具列表**:
- `propose_diet_focus_tool(focus_area)` → 短建议（header + top3 推荐/避免）
- `generate_diet_plan_tool(user_intent)` → 完整 DietPlan 结构化方案

**底层**: [services/diet_service.py](services/diet_service.py) → [agents/chains/diet_plan_chain.py](agents/chains/diet_plan_chain.py)

### 功能 14: 康复计划工具

**文件**: [agents/tools/plan_tools.py](agents/tools/plan_tools.py) → 2 个工具

**工具列表**:
- `propose_rehab_focus_tool(scenario_description, user_intent)` → 短建议
- `generate_rehab_plan_tool(scenario_description, user_intent)` → 完整 RehabPlan

**底层**: [services/rehab_service.py](services/rehab_service.py) → [rehab_rule_engine.py](services/rehab_rule_engine.py) + [rehab_plan_chain.py](agents/chains/rehab_plan_chain.py)

### 功能 15: 康复反馈趋势查询工具

**文件**: [agents/tools/rehab_feedback_tools.py](agents/tools/rehab_feedback_tools.py) → 3 个工具

**工具列表**:
- `list_recent_rehab_plans_tool(limit)` → 最近 N 份计划
- `get_rehab_plan_feedback_summary_tool(plan_id)` → 计划级反馈汇总
- `list_rehab_plan_feedback_tool(plan_id, limit)` → 最近反馈明细

**底层**: [services/rehab_feedback_service.py](services/rehab_feedback_service.py)

---

## 五、AI 对话模式

### 功能 16: React 模式（默认）

**文件**: [agents/health_agent_react.py](agents/health_agent_react.py)

**配置**: `AGENT_MODE=react`

**流程**: 用户消息 → LangGraph React Agent → 思考 → 调工具 → 观察结果 → 继续思考 → 最终回答

**工具集**: 只读工具 + 知识库工具 + 提议工具 + 计划工具 + 反馈工具（共 15+ 个工具）

### 功能 17: Conductor 模式

**文件**: [agents/health_agent_conductor.py](agents/health_agent_conductor.py)

**配置**: `AGENT_MODE=conductor`

**流程**: 用户消息 → Intent 分类 → 紧急/不支持用硬编码模板 → 其余走 React Agent

**额外步骤**: 每轮多一次 LLM 调用（结构化意图分类）

---

## 六、健身计划

### 功能 18: 健身计划生成与保存

**文件**: [pages/4_生成计划.py](pages/4_生成计划.py) → [services/fitness_service.py](services/fitness_service.py) → [agents/chains/fitness_plan_chain.py](agents/chains/fitness_plan_chain.py)

**动作流程**:
1. 用户选择目标、每周天数、时长、器械、限制
2. `generate_plan()` 调用 `run_fitness_plan()` → LLM 生成 `FitnessPlan`
3. `render_plan_to_markdown()` 渲染为 Markdown
4. 用户可保存到 `fitness_plans` 表

**schema**: `FitnessPlan` → goal / weekly_summary / days(TrainingDay) / safety_notes / avoided_exercises

---

## 七、饮食计划

### 功能 19: 饮食计划生成与保存

**文件**: [pages/4_生成计划.py](pages/4_生成计划.py) → [services/diet_service.py](services/diet_service.py) → [agents/chains/diet_plan_chain.py](agents/chains/diet_plan_chain.py)

**动作流程**:
1. 页面加载时自动展示档案依据快照（慢性病/过敏/用药/偏好等）
2. 用户可选填"额外诉求"
3. `build_diet_context()` 组装上下文（含档案字段 + 医疗记录摘要 + 知识库检索结果）
4. `run_diet_plan()` → LLM 生成 `DietPlan`
5. 高风险禁忌（severity=high）红色高亮
6. 用户可保存到 `diet_plans` 表

**知识增强**:
- `_build_knowledge_context()` 检索 `domain=nutrition` 知识库
- `evidence_basis` 强制标注依据来源

### 功能 20: 饮食计划进度条

**文件**: [services/diet_service.py](services/diet_service.py) → `generate_plan_stream()` 每步 yield 进度

**显示步骤**:
1. 装配上下文(读档案/记录)
2. 权威知识库检索
3. AI 生成饮食计划

---

## 八、康复计划

### 功能 21: 康复计划生成与保存

**文件**: [pages/4_生成计划.py](pages/4_生成计划.py) → [services/rehab_service.py](services/rehab_service.py) → [agents/chains/rehab_plan_chain.py](agents/chains/rehab_plan_chain.py)

**完整流程**:
1. `detect_rehab_evidence()` — 从档案/医疗记录/临时场景检测康复依据
2. `extract_rehab_case()` — LLM 结构化抽取 condition/weeks/red_flags
3. 如有红色信号 → 硬拦截，不生成动作
4. `_build_rehab_knowledge_context()` — 检索 `domain=rehab` 知识库
5. `build_rule_engine_context()` — 规则引擎匹配 protocol + phase + 筛选候选动作
6. `run_rehab_plan()` → LLM 从候选动作中选择并生成 RehabPlan
7. 渲染 Markdown + 红色信号高亮 + 候选动作展开区

### 功能 22: 康复进度条

**文件**: [services/rehab_service.py](services/rehab_service.py) → `generate_plan_stream()` 5 步

**显示步骤**:
1. 检测康复依据 (8%)
2. AI 抽取康复场景 (30%)
3. 权威知识库检索 (55%)
4. 规则引擎筛选候选动作 (70%)
5. AI 生成结构化康复计划 (95%)

### 功能 23: 康复规则引擎

**文件**: [services/rehab_rule_engine.py](services/rehab_rule_engine.py) → [services/rehab_protocol_service.py](services/rehab_protocol_service.py)

**动作流程**:
1. `infer_condition_from_text()` — 从场景文本提取 condition
2. `infer_phase_from_text()` — 从文本识别时间 → 计算 phase
3. `get_protocol()` — 从 protocol_library.json 匹配 protocol
4. `get_phase()` — 获取该 phase 的 allowed/forbidden tags
5. `filter_exercises_for_phase()` — 从 exercise_library.json 按 tag 过滤候选动作
6. `format_rule_engine_context_for_llm()` — 格式化给 LLM

**协议库**: 7 个 condition（meniscus_repair / meniscus_partial_meniscectomy / acl_reconstruction / rotator_cuff_repair / ankle_sprain / low_back_pain / lumbar_disc_herniation）

**动作库**: 35 个动作，覆盖 knee/shoulder/ankle/lumbar/hip/cardio

### 功能 24: 康复计划执行反馈

**文件**: [services/rehab_feedback_service.py](services/rehab_feedback_service.py) → [ui/rehab_feedback_panel.py](ui/rehab_feedback_panel.py) → [pages/5_我的计划.py](pages/5_我的计划.py)

**动作流程**:
1. 用户对每个动作录入反馈（完成/疼痛评分/肿胀/难度/备注）
2. `add_feedback()` 写入 `rehab_plan_feedback` 表
3. `evaluate_feedback()` 规则判断 info/warn/danger
4. `summarize_plan_feedback()` 按计划汇总
5. `analyze_plan_feedback()` 按天聚合趋势分析

**趋势规则**:
- 最近 1 天 danger → 建议暂停
- 连续 2 天 danger → 暂停 + 建议就医
- 连续 2-3 天 warn → 建议退阶
- 最近 3 天 info → 建议评估进阶

### 功能 25: 反馈趋势可视化

**文件**: [pages/5_我的计划.py](pages/5_我的计划.py) → [ui/rehab_feedback_panel.py](ui/rehab_feedback_panel.py) → `st.line_chart`

**动作流程**:
1. 收集所有反馈中的疼痛评分和时间戳
2. 构建 `pandas.DataFrame`
3. 用 `st.line_chart()` 渲染趋势图
4. 同时显示肿胀标记

### 功能 26: 反馈顾问面板

**文件**: [pages/5_我的计划.py](pages/5_我的计划.py) → [ui/rehab_feedback_panel.py](ui/rehab_feedback_panel.py) → `analyze_plan_feedback()`

**动作流程**:
1. 在反馈历史区展示趋势分析结果
2. 根据 recommend_action 显示对应按钮
3. stop → "生成新计划"
4. regress → "生成退阶版"（自动追加退阶指令）
5. progress → 提示由物理治疗师评估

---

## 九、体态调整

### 功能 27: 体态调整方案生成与保存

**文件**: [pages/4_生成计划.py](pages/4_生成计划.py) → [services/posture_service.py](services/posture_service.py) → [agents/chains/posture_plan_chain.py](agents/chains/posture_plan_chain.py)

**动作流程**:
1. 用户选择体态问题（头前引/含胸驼背）+ 训练强度（gentle/standard/challenge）
2. `generate_plan()` 调用 `build_rule_engine_context()` 匹配 protocol + 筛选候选动作
3. `run_posture_plan()` → LLM 生成 `PosturePlan`
4. 渲染红色信号 + 日常习惯建议

**协议库**: 2 个 condition（forward_head_posture / rounded_shoulder_kyphosis）
**动作库**: 10 个动作，覆盖颈椎/胸椎/肩胛

---

## 十、RAG 向量检索系统

### 功能 28: 医疗记录向量索引

**文件**: [agents/retrieval/medical_record_indexer.py](agents/retrieval/medical_record_indexer.py) → [agents/retrieval/vector_store.py](agents/retrieval/vector_store.py)

**动作流程**:
1. 创建/更新医疗记录时自动调用 `index_record()`
2. 拼接 title + record_type + ai_summary + risk_notes + original_text
3. `RecursiveCharacterTextSplitter` 按段落切分（500 字符/100 重叠）
4. 写入 Chroma `medical_records_chunks` collection
5. 删除记录时同步清理向量

### 功能 29: 权威知识库索引

**文件**: [agents/retrieval/knowledge_indexer.py](agents/retrieval/knowledge_indexer.py) → [agents/retrieval/vector_store.py](agents/retrieval/vector_store.py)

**数据源**:
- `food_composition_sample.csv`（193 条食物成分数据）
- `nutrition/*.md`（膳食指南摘要）
- `rehab/*.md`（康复安全原则摘要）

**动作流程**:
1. CSV 每行 → 结构化自然语言文本
2. Markdown → 解析 frontmatter → 按二级标题切分
3. 写入 Chroma `medical_knowledge_chunks` collection
4. metadata 含 domain/source/source_authority/condition/body_part

### 功能 30: 语义检索

**文件**: [agents/retrieval/vector_store.py](agents/retrieval/vector_store.py) → `similarity_search()` / `knowledge_similarity_search_with_score()`

**动作流程**:
1. 用户查询 → embedding 模型（本地 bge 或方舟）→ 向量
2. Chroma 余弦相似度搜索
3. 返回 `Document(page_content, metadata)` + 相似度分数

---

## 十一、数据管理

### 功能 31: 数据导出与删除

**文件**: [pages/8_数据管理.py](pages/8_数据管理.py) → [services/data_management_service.py](services/data_management_service.py)

**动作流程**:
1. `get_data_overview()` 统计各表数据量
2. `export_as_json_bytes()` 导出所有数据为 JSON 下载
3. 分区删除: 档案/医疗记录/计划/提议历史/全部
4. 删除医疗记录时同步清理向量索引
5. 每个删除操作需输入 `DELETE` 确认

### 功能 32: AI 提议历史

**文件**: [pages/6_提议历史.py](pages/6_提议历史.py) → [services/proposal_service.py](services/proposal_service.py)

**动作流程**:
1. 按状态筛选（全部/pending/accepted/rejected）
2. 展示当前值 vs 提议值 + 创建时间/处理时间
3. pending → 可保存/忽略
4. accepted/rejected → 可还原为 pending

---

## 十二、配置与基础设施

### 功能 33: LLM Provider 工厂

**文件**: [agents/llm.py](agents/llm.py) → `get_chat_model()`

**支持 provider**: ark（火山方舟,默认）/ deepseek / ollama

**功能**: 单例工厂,延迟 import,切换 provider 只需改 `.env` 的 `LLM_PROVIDER`

### 功能 34: Embedding 工厂

**文件**: [agents/retrieval/embeddings.py](agents/retrieval/embeddings.py) → `get_embeddings()`

**支持 provider**: local（默认 bge-small-zh-v1.5）/ ark（方舟文本 embedding）

**解耦**: embedding provider 独立于 LLM provider

### 功能 35: 配置管理

**文件**: [config/settings.py](config/settings.py)

**读取**: `python-dotenv` 从 `.env` 加载

**配置项**: LLM_PROVIDER / AGENT_MODE / EMBEDDING_PROVIDER / ARK_API_KEY / 各类 timeout 和 model 参数

### 功能 36: 数据库初始化

**文件**: [storage/db.py](storage/db.py)

**表**: user_profiles / medical_records / fitness_plans / diet_plans / rehab_plans / posture_plans / pending_proposals / rehab_plan_feedback

**迁移**: `_ensure_columns()` 幂等添加新列，不破坏已有数据

---

## 十三、数据文件

### 37. 康复协议库

**文件**: [data/knowledge_sources/rehab/protocol_library.json](data/knowledge_sources/rehab/protocol_library.json)

**内容**: 7 个 condition, 每个含 2-4 个 phase, 每个 phase 含 allowed/forbidden tags

### 38. 康复动作库

**文件**: [data/knowledge_sources/rehab/exercise_library.json](data/knowledge_sources/rehab/exercise_library.json)

**内容**: 35 个动作, 每个含 exercise_tags/risk_tags/allowed_phases/instructions/dosage/pain_threshold

### 39. 体态协议库

**文件**: [data/knowledge_sources/posture/protocol_library.json](data/knowledge_sources/posture/protocol_library.json)

**内容**: 2 个 condition, 每个含 3 个 training_level(gentle/standard/challenge)

### 40. 体态动作库

**文件**: [data/knowledge_sources/posture/exercise_library.json](data/knowledge_sources/posture/exercise_library.json)

**内容**: 10 个动作, 覆盖颈椎/胸椎/肩胛

### 41. 食物成分表

**文件**: [data/knowledge_sources/food_composition_sample.csv](data/knowledge_sources/food_composition_sample.csv)

**内容**: 193 条食物, 每条含能量/蛋白质/脂肪/碳水/膳食纤维/钠/备注

### 42. 营养知识包

**文件**: [data/knowledge_sources/nutrition/](data/knowledge_sources/nutrition/)

**内容**: 中国居民膳食指南摘要 + WHO 健康饮食原则摘要

### 43. 康复知识包

**文件**: [data/knowledge_sources/rehab/*.md](data/knowledge_sources/rehab/)

**内容**: 康复安全原则 + 半月板术后 protocol 摘要 + 下腰痛康复原则摘要

---

## 十四、跨领域编排系统

### 功能 44: Context Enrichment（跨领域线索收集）

**文件**: [services/context_enrichment.py](services/context_enrichment.py)

**动作流程**:
1. 生成计划前，`enrich_context()` 遍历档案、医疗记录、已有计划
2. 检测康复线索（injuries/surgery_history/contraindications/医疗记录）
3. 检测健身线索（fitness_goal/injuries/已有计划）
4. 检测饮食线索（allergies/chronic_conditions/medications/preferences）
5. 检测体态线索（lifestyle_notes/injuries 中的颈肩关键词）
6. 所有线索汇总为 `summary`，注入到 LLM prompt 的 user_intent 中

**设计要点**:
- 不涉及 LLM，纯数据收集
- 不依赖任何外部 API
- 生成单计划时也会收集跨领域线索

### 功能 45: Plan Orchestrator（编排器）

**文件**: [services/plan_orchestrator.py](services/plan_orchestrator.py)

**动作流程**:
1. 接收 `selected_domains`（用户勾选的计划类型）
2. `_determine_execution_order()` 按依赖关系排序：
   - rehab（最优先，无依赖）
   - diet（依赖 rehab findings）
   - fitness（依赖 rehab + diet findings）
   - posture（无依赖）
3. 每个 domain 依次执行：
   - 读取前序 domain 的 `findings`
   - 将 `extra_context` 通过 `user_intent` 注入
   - 调用对应 Service 的 `generate_plan()`
   - 提取 findings 供后续 domain 使用
4. 全部完成后 `_build_cross_links()` 生成跨领域关联提示
5. 支持 `generate_plan_stream()` 流式进度事件

**跨领域数据传递示例**:
```text
Rehab Agent 输出 findings：
  → "康复阶段: subacute，目标: 抗炎/控制体重"

Diet Agent 读取 findings：
  → 自动生成抗炎饮食、低脂高蛋白方案

Fitness Agent 读取 findings：
  → 自动规避深屈膝/跑跳动作
```

### 功能 46: 综合计划页面

**文件**: [pages/4_生成计划.py](pages/4_生成计划.py) → [services/plan_orchestrator.py](services/plan_orchestrator.py) + [services/plan_task_service.py](services/plan_task_service.py)

**动作流程**:
1. 用户勾选要创建的计划类型（康复/饮食/健身/体态）
2. 输入一次场景描述
3. 点击"生成综合计划"
4. Context Enrichment 先收集跨领域线索
5. Plan Orchestrator 按依赖顺序执行各 Specialist Agent
6. 流式进度条展示每一步
7. 综合展示所有结果 + 跨领域关联提示 + 线索详情

**UI 布局**:
```text
进度条 + 状态列表
  ↓
🔗 跨领域关联（例如：康复→饮食 抗炎需求）
  ↓
🩹 康复计划
🥗 饮食计划
🏃 健身计划（可选）
🧘 体态调整（可选）
  ↓
🧠 跨领域上下文（调试用）
```

### 功能 47: 体态照片评估（VLM ⇄ LLM 多轮人机研判）

**文件**: [pages/3_我的健康.py](pages/3_我的健康.py)（"体态评估"tab）→ [ui/posture_assessment_widget.py](ui/posture_assessment_widget.py) → [services/posture_assessment_service.py](services/posture_assessment_service.py) → [agents/chains/posture_assessment_chain.py](agents/chains/posture_assessment_chain.py)

**隐私与权力边界**:
- 原图不落盘、不进 DB;Pillow 内存删 EXIF（含 GPS）+ 长边 1024 + JPEG85 后才出网（[services/image_preprocess.py](services/image_preprocess.py)）。
- 首次使用两道同意闸:照片传第三方视觉模型 + 衣着与准确性声明。
- AI 只摆嫌疑/证据,**用户手动勾选确认**后才落库;AI 不确诊。
- 视觉模型（`ARK_VISION_MODEL`）与文本模型独立;未配置时该 tab 安静禁用。

**多轮人机回环状态机**:
```text
三张预处理图
  → VLM 客观描述（只记录可见事实、衣着状态、客观体征,不诊断）
  → LLM 结合档案+病史+问答研判,三选一:
      ask_user   向用户提一个澄清问题（惯用手/外伤/疼痛…,不硬编码表单）
      vlm_focus  让 VLM 带具体问题再看一次同批图（≤2 次）
      draft      出评估草案
  → 硬护栏:总轮次 ≤6、复查 ≤2、到顶强制保守草案
  → 红灯（VLM 客观体征 OR LLM 研判）立即终止,不推荐训练、不预填强度
  → 用户勾选确认 → 落 posture_assessments（结构化结论 + transcript,无图）
```

**左右不对称建模**:与体态 condition（闭集 5 个,新增"高低肩"）平级的 `asymmetry_findings`,
按 `likely_cause` 五分类确定性路由:
- `normal_handedness` 不注入训练指令;
- `training_imbalance` → 健身单侧加量弱侧（[fitness_rule_engine.derive_asymmetry_guidance](services/fitness_rule_engine.py)）;
- `post_surgical_or_injury` → 谨慎加载、协调康复;
- `medical_concern` → 红灯就医;
- `indeterminate`（衣着遮挡）→ 不作依据。衣着 loose/covered 时后端强制降级,不靠模型自觉。

**计划接入**: `enrich_context()` 读最近一条已确认评估注入;体态生成预填确认的 condition;健身单侧指令进 prompt;transcript 作灵活上下文。Agent 可通过只读工具 `get_latest_posture_assessment_tool` 引用结论。数据管理页支持导出/删除该分区。