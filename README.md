# MyDoctor AI

一个用于学习 LangChain / LangGraph 的个人医疗记录与健身计划 AI Agent 项目。

当前版本是 **Streamlit Web 原型 v0.6**,涵盖医疗记录、健身/饮食/康复/体态计划、AI 助手对话、跨领域综合计划、操作日志与数据管理。

默认 LLM provider 是 **火山方舟 (Ark)**,走 OpenAI 兼容协议;未配置 API key 时应用会自动回退到本地占位逻辑,UI 仍可使用。

## 功能

按左侧导航顺序:

- **首页** — 健康档案完成度、医疗记录数、健身计划数概览
- **AI 助手** — LangGraph React Agent 对话,带工具调用、多轮记忆、用户确认式档案更新提议
- **医疗记录** — 记录 CRUD + AI 结构化解析(风险等级、异常指标、紧急信号)+ 向量索引
- **健身计划** — 表单式生成 + 结构化输出 + 进度条 + 历史
- **我的档案** — 24 个字段的完整健康档案表单
- **隐私与免责声明** — 医疗边界与数据存储说明
- **提议历史** — AI 提议的档案更新审计入口(接受 / 忽略 / 还原)
- **饮食计划** — 权威知识库检索 + 结构化生成 + 高风险禁忌高亮 + 进度条
- **康复计划** — 依据检测 + 规则引擎 + protocol 库 + 每日反馈 + 进阶/退阶顾问 + 进度条
- **数据管理** — 本地数据 JSON 导出 / 分区删除(需输入 `DELETE` 确认)
- **体态调整** — 头前引 / 圆肩驼背等 protocol + 3 档训练强度 + 进度条
- **操作日志** — 所有 LLM 调用与关键操作审计
- **综合计划** — 一次输入生成多个领域计划,Agent 之间交换发现,给出跨领域关联提示

## 技术栈

- Python 3.10+
- Streamlit
- SQLite
- LangChain + LangGraph
- 火山方舟 Ark(默认,OpenAI 兼容协议),可选 DeepSeek / Ollama
- Chroma 向量库(RAG)
- 本地 embedding:BAAI/bge-small-zh-v1.5(默认)或方舟文本 embedding
- Pydantic 结构化输出
- pytest(106 项自动化测试,含 UI 烟雾测试)

## 里程碑

- ✅ Pydantic 结构化输出
- ✅ Agent + Tool(15+ 工具:档案 / 记录 / 知识库 / 计划生成 / 提议)
- ✅ 多轮对话记忆(LangGraph MemorySaver)
- ✅ 用户确认式长期记忆(提议 → 确认 → 写入档案)
- ✅ 流式输出(打字机效果)
- ✅ RAG 向量检索(Chroma + 火山方舟 / 本地 BGE embedding)
- ✅ LangGraph 自定义工作流(意图分类 → 紧急/不支持硬编码 → react 兜底)
- ✅ 康复 protocol 库 + 规则引擎 + 反馈闭环
- ✅ 体态 protocol 库 + 训练分级
- ✅ 计划生成统一进度条(assemble → knowledge → generate)
- ✅ 跨领域计划编排(Context Enrichment + Plan Orchestrator)
- ✅ 操作日志与审计
- ✅ 数据导出与删除(中国内地个保法合规入口)
- ✅ Streamlit UI 烟雾测试(20 项 AppTest 覆盖所有页面)

## 项目结构

```text
myDoctor/
├── app.py                              Streamlit 入口
├── pages/                              13 个页面(首页、AI 助手、医疗记录、
│                                       健身/饮食/康复/体态/综合计划、我的档案、
│                                       提议历史、数据管理、操作日志、隐私声明)
├── services/                           业务服务层
│   ├── profile_service.py              档案 CRUD
│   ├── record_service.py               医疗记录 CRUD + AI 解析
│   ├── fitness_service.py              健身计划(带 stream 进度)
│   ├── diet_service.py                 饮食计划(带 stream + 知识库)
│   ├── rehab_service.py                康复计划(带 stream + 规则引擎)
│   ├── posture_service.py              体态计划(带 stream + 训练分级)
│   ├── rehab_rule_engine.py            标签式动作筛选
│   ├── rehab_protocol_service.py       伤病 → phase 推断
│   ├── rehab_feedback_service.py       反馈评估 + 趋势分析
│   ├── proposal_service.py             AI 档案更新提议(带白名单)
│   ├── context_enrichment.py           跨领域线索收集
│   ├── plan_orchestrator.py            多计划依赖排序 + 数据流
│   ├── data_management_service.py      导出 / 删除 / 向量库清理
│   └── log_service.py                  操作日志(LogContext 上下文管理器)
├── storage/
│   └── db.py                           SQLite + 幂等迁移
├── config/
│   └── settings.py                     .env 配置读取(@lru_cache 单例)
├── agents/
│   ├── llm.py                          LLM 工厂 + invoke_structured() 辅助函数
│   ├── prompts.py                      所有 prompt 集中管理
│   ├── schemas.py                      所有 Pydantic schema
│   ├── health_agent.py                 AI 助手入口(react / conductor 路由)
│   ├── health_agent_react.py           LangGraph prebuilt React Agent
│   ├── health_agent_conductor.py       自定义 StateGraph(带意图分类)
│   ├── chains/                         6 个结构化输出 chain
│   ├── tools/                          Agent 工具(读 / 搜 / 生成 / 提议)
│   └── retrieval/                      Chroma 向量库封装 + 索引器
├── data/
│   ├── mydoctor.db                     用户 SQLite 数据
│   ├── chroma/                         向量库文件
│   └── knowledge_sources/              知识库源文件(食物 CSV + 康复 / 营养 Markdown)
├── ui/
│   └── progress.py                     通用进度条渲染器(st.status + st.progress)
├── tests/                              106 项 pytest(单元 + UI 烟雾)
├── .env.example
└── requirements.txt
```

## 设计分层

```text
UI Page (Streamlit)                  只关心用户交互 + 展示
   ↓
Service (services/*)                 业务接口稳定,聚合多个 chain + DB
   ↓
Agent / Chain (agents/chains/*)      LangChain 结构化输出 + LangGraph 工作流
   ↓
LLM (agents/llm.py)                  Provider 工厂,单例可切换
```

设计约定:

- **切换 provider / 模型**:只改 `.env`,代码零改动
- **切换 chain 实现**:只改 `services/` 里的 chain 调用,UI 不动
- **UI 结构化输出失败**:统一走 `invoke_structured()` 抛 `StructuredOutputEmptyError`,service 层 fallback 到占位方案
- **LLM 调用**:一律通过 `LogContext` 记录耗时 / 状态 / 输入输出到操作日志

## 安装

```bash
pip install -r requirements.txt
```

## 配置

复制 `.env.example` 为 `.env` 并填写 API key:

```bash
cp .env.example .env
```

最少需要配置(默认 provider:火山方舟):

```env
LLM_PROVIDER=ark
ARK_API_KEY=your-ark-api-key
ARK_MODEL=ep-your-endpoint-id
```

> `ARK_MODEL` 填的是你在火山方舟控制台创建的 **inference endpoint id**(形如 `ep-20260604234923-6nzw8`),不是模型名称。控制台:https://console.volcengine.com/ark

### Ark 调优:选对模型 + 匹配的 timeout / max_tokens

方舟同一家族有 lite / flash / pro / max 档位,还分**普通模型**和**推理模型**:

| 类型 | 代表模型 | 特点 | 推荐 `.env` |
|---|---|---|---|
| 普通模型 | `doubao-1.5-pro`、`doubao-lite` | 流式输出,响应快,适合大结构化 JSON | `ARK_TIMEOUT=120`,`ARK_MAX_TOKENS=8192` |
| 推理模型 | `deepseek-v4-flash`、`deepseek-r1` | 服务端先"思考"再回答,深度推理强但慢,且思考会占用 max_tokens 预算 | `ARK_TIMEOUT=300`,`ARK_MAX_TOKENS=16384` |

对本项目这种"按 schema 填大 JSON"的场景,**首选普通模型**(默认 `doubao-1.5-pro`),用推理模型容易触发 token 截断导致结构化输出为空。

### 常用环境变量

| 变量 | 说明 | 默认值 |
|---|---|---|
| `AGENT_MODE` | `react` / `conductor`(意图分类 + 硬编码兜底) | `react` |
| `LLM_PROVIDER` | `ark` / `deepseek` / `ollama` | `ark` |
| `ARK_BASE_URL` | 火山方舟 API 地址 | `https://ark.cn-beijing.volces.com/api/v3` |
| `ARK_TIMEOUT` | 单次请求超时秒数 | `180` |
| `ARK_MAX_TOKENS` | 单次输出 token 上限 | `8192` |
| `EMBEDDING_PROVIDER` | `ark` / `local` / `none` | `local` |
| `ARK_EMBEDDING_MODEL` | 方舟 embedding endpoint id(provider=ark 时必填) | — |
| `LOCAL_EMBEDDING_MODEL` | 本地 embedding HF 模型名 | `BAAI/bge-small-zh-v1.5` |
| `DEEPSEEK_API_KEY` | DeepSeek 官方 key(切换 provider 后启用) | — |
| `DEEPSEEK_BASE_URL` | DeepSeek API 地址 | `https://api.deepseek.com` |
| `DEEPSEEK_MODEL` | DeepSeek 模型 ID | `deepseek-chat` |
| `OLLAMA_BASE_URL` | Ollama 本地服务地址 | `http://localhost:11434` |
| `OLLAMA_MODEL` | Ollama 模型 | `deepseek-r1:7b` |

> 火山方舟、DeepSeek、智谱、通义、Moonshot 等国内大模型平台大都兼容 OpenAI 协议,本项目通过 `ChatOpenAI(base_url=...)` 即可统一接入。

## 运行

```bash
streamlit run app.py
```

首次启动会在 `data/mydoctor.db` 创建 SQLite 数据库,包含档案、医疗记录、各类计划、AI 提议、操作日志等表。

## 测试

```bash
# 全部测试(单元 + UI 烟雾)
python -m pytest tests/ -v

# 只跑页面烟雾测试
python -m pytest tests/test_ui_smoke.py -v
```

UI 烟雾测试基于 Streamlit 官方 `streamlit.testing.v1.AppTest`,不启动浏览器、不调用真实 LLM,使用临时 SQLite 数据库,秒级完成。

## 数据库

本地数据保存在 `data/mydoctor.db`。启动时自动创建,幂等迁移,不需要手动执行 SQL。

如果需要备份或清空,请使用**数据管理**页面的导出 / 删除功能(会同步清理向量库,避免隐私残留)。

## 医疗免责声明

本项目仅用于学习和个人健康信息管理原型,**不替代医生诊断、治疗或处方**。如果出现胸痛、呼吸困难、意识障碍、大量出血等紧急情况,请立即拨打急救电话或就近就医。

慢性病、孕期 / 哺乳期、儿童、老年场景请遵医嘱。康复计划需要专业物理治疗师现场评估,自我训练风险自负。

## Java 开发者注意

本项目和 Java / Spring Boot 项目的主要差异:

1. **`requirements.txt`** 类似 Maven / Gradle 的依赖声明,但更轻量,不区分编译 / 运行期。
2. **缩进表示代码块**,不使用 `{}`。
3. **`storage/db.py`** 直接使用 `sqlite3`,类似 JDBC,但没有连接池、事务模板。
4. **`services/`** 用函数代替 Service 类,Python 原型阶段很常见。
5. **`config/settings.py` + `python-dotenv`** 类似 Spring Boot 的 `application.properties` + `@Value`。
6. **`agents/llm.py` + `@lru_cache`** 类似 Spring 里的 `@Bean` + 单例。
7. **LangChain 的 `|` 管道操作符** 不是位运算,是运算符重载,类似 Java `Function.andThen(...)` 或 Stream `.map().map()`。
8. **`ChatPromptTemplate.from_messages([...])`** 类似手动构造 system + user 消息列表后填模板。
9. **延迟 import**(在函数内部 `import`) 用于避免可选依赖缺失时启动直接失败。
10. **Generator + `yield`** 是 Python 的流式返回,类似 Java `Stream` / `Flux`,本项目的计划生成进度条就是通过 generator 一步步 yield 事件实现的。
11. **`with` 语句** 是资源管理块,类似 Java `try-with-resources`,自动在退出时关闭 / 提交。本项目的 `LogContext` 就是自定义 `with` 上下文。
12. **`with_structured_output(Schema)`** 类似 Spring 的 `@ResponseBody` + Jackson 反序列化,LangChain 会把 Pydantic schema 转成 JSON Schema 发给模型,拿到的直接是类型安全的 Python 对象。
