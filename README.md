# MyDoctor AI

一个用于学习 LangChain/LangGraph 的个人医疗记录与健身计划 AI Agent 项目。

当前版本是 **Streamlit Web 原型 v0.2**,已经接入 LangChain 三个基础 chain:

- AI 助手对话
- 医疗记录解析
- 健身计划生成

默认 LLM provider 为 **DeepSeek**;若未配置 API key,应用会自动回退到本地占位逻辑,UI 仍可使用。

## 功能

- 首页健康概览
- 我的健康档案
- 医疗记录增删查
- 医疗记录 AI 解析(LangChain chain)
- 健身计划 AI 生成(LangChain chain)
- AI 助手对话(LangChain chain,带档案上下文)
- 隐私与医疗免责声明

## 技术栈

- Python
- Streamlit
- SQLite
- LangChain + 火山方舟 ARK(默认 provider,走 OpenAI 兼容协议)
- 可选切换 DeepSeek 官方、Ollama 本地模型

后续计划:

- ✅ Pydantic 结构化输出
- ✅ Agent + Tool(让 AI 主动检索档案和记录)
- ✅ 多轮对话记忆(LangGraph checkpointer)
- ✅ 用户确认式长期记忆(提议-确认机制)
- ✅ 流式输出(打字机效果)
- ✅ RAG 向量检索(Chroma + 火山方舟/本地 BGE embedding)
- ✅ LangGraph 自定义工作流(意图分类 → 紧急/不支持硬编码 → react 兜底)
- 提议历史与审计页面
- 数据导出与删除(中国内地个保法合规)

## 项目结构

```text
myDoctor/
├── app.py                          Streamlit 入口
├── pages/                          多页面 UI
├── services/                       业务服务层(UI 与 chain 之间的接口)
├── storage/                        SQLite 存储层
├── config/
│   └── settings.py                 .env 配置读取
├── agents/
│   ├── llm.py                      LLM provider 工厂(单例 + 可切换)
│   ├── prompts.py                  所有 prompt 集中管理
│   ├── health_agent.py             AI 助手对外入口(带 fallback)
│   └── chains/
│       ├── chat_chain.py           AI 对话 chain
│       ├── medical_summary_chain.py 医疗记录解析 chain
│       └── fitness_plan_chain.py   健身计划生成 chain
├── data/                           本地 SQLite 数据库
├── .env.example                    环境变量示例
└── requirements.txt
```

## 设计分层

```text
UI Page (Streamlit)
   ↓
Service (services/*)             业务接口稳定,不依赖 LangChain
   ↓
Agent / Chain (agents/chains/*)   可以替换为 Agent / LangGraph
   ↓
LLM (agents/llm.py)               可切换 DeepSeek / Ollama / ...
```

切换 chain 实现或 provider,不需要改 UI 页面。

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

```text
LLM_PROVIDER=ark
ARK_API_KEY=your-ark-api-key
ARK_MODEL=ep-your-endpoint-id
```

> `ARK_MODEL` 填的是你在火山方舟控制台创建的 **inference endpoint id**(形如 `ep-20260604234923-6nzw8`),不是模型名称。控制台地址:https://console.volcengine.com/ark

可选环境变量:

| 变量 | 说明 | 默认值 |
|---|---|---|
| AGENT_MODE | `react` / `conductor`(自定义状态图,带意图分类) | `react` |
| LLM_PROVIDER | `ark` / `deepseek` / `ollama` | `ark` |
| ARK_BASE_URL | 火山方舟 API 地址 | `https://ark.cn-beijing.volces.com/api/v3` |
| EMBEDDING_PROVIDER | `ark` / `local` | `ark` |
| ARK_EMBEDDING_MODEL | 方舟 embedding endpoint id(provider=ark 时启用) | 空(禁用 RAG) |
| LOCAL_EMBEDDING_MODEL | 本地 embedding 的 HF 模型名 | `BAAI/bge-small-zh-v1.5` |
| DEEPSEEK_API_KEY | DeepSeek 官方 key(切换 provider 后启用) | — |
| DEEPSEEK_BASE_URL | DeepSeek API 地址 | `https://api.deepseek.com` |
| DEEPSEEK_MODEL | DeepSeek 模型 ID | `deepseek-chat` |
| OLLAMA_BASE_URL | Ollama 本地服务地址 | `http://localhost:11434` |
| OLLAMA_MODEL | Ollama 模型 | `deepseek-r1:7b` |

> 火山方舟、DeepSeek、智谱、通义、Moonshot 等绝大多数国内大模型平台都兼容 OpenAI 协议,
> 因此本项目通过 `ChatOpenAI(base_url=...)` 即可统一接入。
> 切换 provider 只改 `.env`,代码不动。

## 运行

```bash
streamlit run app.py
```

## 数据库

本地数据保存在:

```text
data/mydoctor.db
```

该数据库会在应用启动时自动创建。

## 医疗免责声明

本项目仅用于学习和个人健康信息管理原型,不替代医生诊断、治疗或处方。如果出现胸痛、呼吸困难、意识障碍、大量出血等紧急情况,请立即拨打急救电话或就近就医。

## Java 开发者注意

本项目和 Java/Spring Boot 项目的主要差异:

1. **`requirements.txt`** 类似 Maven/Gradle 的依赖声明,但更轻量,不区分编译/运行期。
2. **缩进表示代码块**,不使用 `{}`。
3. **`storage/db.py`** 直接使用 `sqlite3`,类似 JDBC,但没有连接池、事务模板。
4. **`services/`** 用函数代替 Service 类,Python 原型阶段很常见。
5. **`config/settings.py` + `python-dotenv`** 类似 Spring Boot 的 `application.properties` + `@Value`。
6. **`agents/llm.py` + `@lru_cache`** 类似 Spring 里的 `@Bean` + 单例。
7. **LangChain 的 `|` 管道操作符** 不是 Java 的位运算,而是 LangChain 用 Python 运算符重载实现的链式调用,
   类似 Java `Function.andThen(...).andThen(...)` 或 Stream `.map().map()`。
8. **`ChatPromptTemplate.from_messages([...])`** 类似手动构造一个 system + user 的消息列表后填模板。
9. **延迟 import** (在函数内部 `import`) 用于避免可选依赖缺失时直接报错。
