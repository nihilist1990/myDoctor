# MyDoctor v2 · 技术栈选型

本文件记录 v2 各层的技术选型及理由。选型标准:**通用性 > 前沿性**,**成熟度 > 新颖度**,
**与现有生态衔接 > 从零起步**。

---

## 1. 移动客户端

### 1.1 UI 框架

| 项 | 选型 | 版本 | 备注 |
|---|---|---|---|
| 框架 | **Flutter** | 3.x 稳定版 | iOS/Android 一套代码 |
| 语言 | **Dart** | 3.x | |
| 最低支持 | iOS 13+ / Android 8.0+ | | 覆盖 95% 以上主流机型 |

**为何选 Flutter(而非 Kotlin 单端 / RN / PWA)**:
- 双端一套代码,单人可维护
- UI 精美度接近原生
- 与 Python 后端解耦最干净(不共享代码,只共享接口)
- 未来若要出桌面端(Windows/macOS)可直接扩展

### 1.2 状态管理与路由

| 项 | 选型 | 理由 |
|---|---|---|
| 状态管理 | **Riverpod 2.x** | 类型安全、无 Widget 树依赖、便于测试 |
| 路由 | **go_router** | 声明式、支持深链、官方推荐 |
| 依赖注入 | Riverpod 自带 | 不引入额外库 |

### 1.3 端上数据层

| 项 | 选型 | 理由 |
|---|---|---|
| SQLite ORM | **drift** | 类型安全的 SQL、迁移工具完善、Dart 社区标杆 |
| 向量存储 | **sqlite-vec** | 轻量 SQLite 扩展、和 drift 同库、零额外依赖 |
| 安全存储 | **flutter_secure_storage** | 存加密 salt / 助记词元数据 / 会话 token |
| 文件加密 | **cryptography** (Dart) | 提供 Argon2id + XChaCha20-Poly1305 |

**备选**(如遇 sqlite-vec 集成问题):ObjectBox 自带向量索引,但会引入独立数据库。

### 1.4 网络与流式

| 项 | 选型 | 理由 |
|---|---|---|
| HTTP 客户端 | **dio** | 拦截器、超时、重试机制完善,用于非对话类 REST 调用 |
| WebSocket | **web_socket_channel** | Dart 官方维护,支持自动重连封装,承载 AI 对话全部通信 |
| JSON 解析 | **json_serializable** + **freezed** | 类型安全 + 不可变 model |

**WebSocket 承载的消息类型**(客户端 ↔ 服务端双向 JSON 帧):

| 方向 | type | 用途 |
|---|---|---|
| C→S | `user_msg` | 用户提问 + 预装配上下文(profile 摘要、thread_state) |
| S→C | `tool_call` | LangGraph 反向请求端上工具(interrupt 触发) |
| C→S | `tool_result` | 端上工具执行结果回传(resume 触发) |
| S→C | `token` | LLM 输出 token(增量) |
| S→C | `done` | 一轮对话结束 |
| S→C | `error` | 错误 |
| C→S | `cancel` | 用户中断当前生成 |

**为何选 WebSocket 而非 SSE + 反向 HTTP**:
- 单条长连接双向承载所有消息,协议一致
- 工具回调不需要额外 HTTP endpoint 和状态管理
- 与 LangGraph 的 `interrupt() / resume` 语义天然对齐
- 代价:重连、心跳、断线状态需要客户端封装(`web_socket_channel` 之上再加一层薄封装即可)

### 1.5 其他常用

| 项 | 选型 | 用途 |
|---|---|---|
| **intl** | 官方 | 日期时间格式化、i18n |
| **fl_chart** | 社区 | 康复反馈趋势折线图 |
| **markdown** | 官方 | AI 回答、计划详情的 Markdown 渲染 |
| **bip39** (Dart) | 社区 | 24 词恢复助记词 |
| **archive** | 官方 | 打包 SQLite dump + 附件 |

---

## 2. 服务端

### 2.1 Web 框架

| 项 | 选型 | 版本 | 理由 |
|---|---|---|---|
| 框架 | **FastAPI** | 0.115+ | 与现有 Python + LangChain 生态无缝、WebSocket + SSE 双支持、Pydantic 天然对接 |
| ASGI 服务器 | **uvicorn** | 最新稳定 | FastAPI 官方推荐 |
| Python | 3.11+ | | 与 v1 保持一致 |

**为何不选 Java Spring Boot**:切断 LangChain 生态、需要 Java ↔ Python 双向 RPC、
运维复杂度翻倍,得不偿失。

### 2.2 Agent 与 AI

延续 v1 的选型,不做替换:

| 项 | 版本 | 备注 |
|---|---|---|
| **LangChain** | 0.3.x | |
| **LangGraph** | 0.2.x | 主 Agent 编排框架 |
| **langchain-openai** | 0.2.x | 方舟走 OpenAI 兼容协议 |
| **langchain-text-splitters** | 0.3.x | 分块 |
| **pydantic** | 2.x | 结构化输出 schema |

### 2.3 向量库

| 项 | 选型 | 理由 |
|---|---|---|
| **pgvector** | Postgres 16 扩展 | 服务端多用户友好、SQL 亲和、备份成熟 |
| ~~Chroma~~ | ❌ 弃用 | 单机导向、生产环境不稳、和主 DB 分离 |

**pgvector vs Chroma 差异**:pgvector 需要写少量 SQL(或用 `langchain-postgres`
适配层),但换来"和业务元数据同库、事务一致、备份统一"的巨大好处。

### 2.4 数据库

| 项 | 选型 | 用途 |
|---|---|---|
| **Postgres 16** | | 元数据 + pgvector 一体化 |
| **SQLAlchemy 2.x** + **Alembic** | | ORM + 迁移 |
| **asyncpg** | | 异步驱动 |

**服务端存的表(全部无用户 PII)**:
- `users`(user_id, 手机号哈希, 创建时间)
- `backup_meta`(user_id, blob_id, size, ciphertext_sha256, ts)
- `knowledge_chunks`(pgvector 向量表)

### 2.5 对象存储

| 阶段 | 选型 | 理由 |
|---|---|---|
| 本地开发 | **MinIO** | S3 兼容,Docker 一键起 |
| 上线阶段 | 阿里云 OSS 或腾讯云 COS | S3 兼容,国内合规 |

### 2.6 认证

| 项 | 选型 | 理由 |
|---|---|---|
| 登录方式 | 手机号/邮箱 + 短信验证码 | 不用密码,和加密密码解耦 |
| Session | **JWT** (HS256) | 无状态、易扩展 |
| 短信服务 | 阿里云 SMS / 腾讯云 SMS | 本地阶段用 mock |

### 2.7 依赖管理与部署

| 项 | 选型 | 用途 |
|---|---|---|
| 依赖 | **uv** 或 `pip + requirements.txt` | 与 v1 保持一致 |
| 容器化 | **Docker + Docker Compose** | 本地一键起 |
| 日志 | **loguru** | 简洁,不打印 PII |
| 监控(未来) | Prometheus + Grafana | Phase 5 之后 |

---

## 3. 数据传输格式

| 场景 | 格式 | 备注 |
|---|---|---|
| AI 对话 | **WebSocket** (JSON 帧) | 双向:token 流 + 工具回调 + 用户中断 |
| 一般 REST | JSON | Pydantic model |
| 备份 blob | 二进制 (multipart) | ciphertext + metadata JSON |
| 附件(未来) | 二进制 (multipart) | 医疗报告图片 |

---

## 4. 加密相关

| 项 | 算法 / 参数 | 用途 |
|---|---|---|
| 密钥派生 | **Argon2id** (m=64MB, t=3, p=4) | 用户密码 → 加密密钥 |
| 对称加密 | **XChaCha20-Poly1305** | 备份内容加密 |
| 消息鉴权 | AEAD 自带 | 检测密文篡改 |
| 恢复助记词 | **BIP39** 24 词 | 密码丢失兜底 |
| 传输加密 | TLS 1.3 | 上线阶段 |

**为何选 XChaCha20-Poly1305 而非 AES-256-GCM**:
- nonce 空间大(192 位),不用担心 nonce 重用
- 移动端软件实现比 AES 快(手机 AES 硬件加速不一定可用)
- libsodium / Dart cryptography 库都是首选

---

## 5. 开发工具链

| 项 | 选型 |
|---|---|
| IDE(移动) | Android Studio + Flutter 插件,或 VS Code + Flutter |
| IDE(后端) | VS Code + Python 插件 |
| API 调试 | Bruno 或 Postman |
| 数据库客户端 | DBeaver / TablePlus |
| 版本控制 | Git |
| CI(未来) | GitHub Actions,Phase 5 之后再上 |

---

## 6. 技术栈全景一览

```
📱 Flutter App
   ├── UI: Flutter + Dart + Material 3
   ├── State: Riverpod
   ├── Nav: go_router
   ├── DB: drift (SQLite)
   ├── Vec: sqlite-vec
   ├── Secure: flutter_secure_storage
   ├── Crypto: cryptography (Argon2id + XChaCha20)
   ├── HTTP: dio (REST) + web_socket_channel (AI 对话)
   └── Charts: fl_chart

☁️ FastAPI Server
   ├── Web: FastAPI + uvicorn
   ├── Agent: LangGraph + LangChain 0.3
   ├── DB: Postgres 16 + pgvector + SQLAlchemy 2 + Alembic
   ├── ORM Async: asyncpg
   ├── Storage: MinIO (dev) / 阿里云 OSS (prod)
   ├── Auth: 短信/邮箱验证码 + JWT
   ├── Log: loguru
   └── Deploy: Docker Compose

🌐 外部
   ├── LLM: 火山方舟 (OpenAI 兼容)
   ├── Embedding: 火山方舟 embedding
   └── SMS (prod): 阿里云短信 或 腾讯云短信
```

---

## 7. 与 v1 依赖对比

| 依赖 | v1 使用? | v2 使用? | 备注 |
|---|---|---|---|
| streamlit | ✅ | ❌ | 被 Flutter 替代 |
| sqlite3 (stdlib) | ✅ | 部分 | 服务端不用,端上通过 drift |
| langchain / langgraph | ✅ | ✅ | 完全保留 |
| langchain-chroma | ✅ | ❌ | 被 pgvector 替代 |
| langchain-huggingface | ✅ | ❌ | 不再做本地 embedding |
| sentence-transformers | ✅ | ❌ | 同上 |
| torchvision | ✅ | ❌ | 同上 |
| langchain-openai | ✅ | ✅ | 保留 |
| pydantic | ✅ | ✅ | 保留 |
| fastapi | ❌ | ✅ | 新增 |
| uvicorn | ❌ | ✅ | 新增 |
| sqlalchemy / alembic / asyncpg | ❌ | ✅ | 新增 |
| langchain-postgres | ❌ | ✅ | 新增(pgvector 适配) |
| minio-py 或 boto3 | ❌ | ✅ | 新增(备份 blob) |
| loguru | ❌ | ✅ | 新增 |

服务端体积明显变轻——不再依赖 huggingface / torch / torchvision。
