# MyDoctor v2 · 架构图集

本文件用一系列图表说明 v2 的架构。所有图使用 Mermaid 语法,可在支持 Mermaid 的
Markdown 渲染器(GitHub、VSCode 插件、Typora 等)中直接查看。

---

## 1. 系统总览

三层结构:**移动客户端 / AI 服务层 / 外部依赖**。核心特征是"用户数据只在客户端,
服务端只处理公共知识与无状态推理"。

```mermaid
flowchart TB
    subgraph Client["📱 Flutter 移动客户端"]
        UI["UI 页面<br/>(档案 / 记录 / 助手 / 计划)"]
        LocalDB[("端上 SQLite<br/>用户全部结构化数据")]
        LocalVec[("端上向量库<br/>医疗记录 embedding")]
        BackupMod["加密备份模块<br/>Argon2id + XChaCha20"]
    end

    subgraph Server["☁️ FastAPI + LangGraph 服务端"]
        API["REST / SSE API"]
        LG["LangGraph Agent<br/>(无状态,请求内存活)"]
        KnowDB[("pgvector<br/>公共知识库")]
        BlobStore[("加密 blob 存储<br/>OSS · 服务器读不懂")]
    end

    subgraph External["🌐 外部服务"]
        LLM["方舟 LLM API"]
        EMB["方舟 Embedding API"]
    end

    UI --> LocalDB
    UI --> LocalVec
    UI <-->|"WebSocket 双向<br/>token 流 + 工具回调"| API
    UI -.加密 blob.-> BackupMod
    BackupMod -.密文.-> BlobStore

    API --> LG
    LG --> KnowDB
    LG --> LLM
    API --> EMB

    style LocalDB fill:#e6ffe6
    style LocalVec fill:#e6ffe6
    style BlobStore fill:#ffe6e6
    style KnowDB fill:#e6f0ff
```

**颜色约定**:
- 🟢 绿色 = 用户明文数据(仅存端上)
- 🔴 红色 = 加密密文(服务器可存,但读不到内容)
- 🔵 蓝色 = 公共数据(无隐私风险)

---

## 2. 分层职责

```mermaid
flowchart TB
    subgraph L1["表现层 (Flutter)"]
        P1["页面 / 组件"]
        P2["Riverpod 状态管理"]
    end

    subgraph L2["端上服务层 (Dart)"]
        S1["profile_service"]
        S2["records_service"]
        S3["plans_service"]
        S4["local_rag_service"]
        S5["backup_service"]
        S6["api_client (HTTP/SSE)"]
    end

    subgraph L3["端上数据层"]
        D1[(drift/SQLite)]
        D2[(sqlite-vec 向量)]
        D3["secure_storage<br/>密钥/助记词元数据"]
    end

    subgraph L4["服务端 API 层 (FastAPI)"]
        R1["/chat/stream"]
        R2["/plan/*"]
        R3["/medical/summarize"]
        R4["/knowledge/*"]
        R5["/embed"]
        R6["/backup/*"]
    end

    subgraph L5["服务端 Agent 层 (LangGraph)"]
        A1["React Agent"]
        A2["Conductor Agent"]
        A3["Rule Engine (康复/体态)"]
        A4["Chains (医疗解析 / 计划生成)"]
    end

    subgraph L6["服务端资源层"]
        RS1[(pgvector)]
        RS2[(元数据 Postgres)]
        RS3[(OSS · 加密 blob)]
    end

    P1 --> P2
    P2 --> S1 & S2 & S3 & S4 & S5
    S1 & S2 & S3 --> D1
    S4 --> D2
    S5 --> D3
    S1 & S2 & S3 & S4 & S5 --> S6

    S6 -->|HTTPS| R1 & R2 & R3 & R4 & R5 & R6
    R1 --> A1 & A2
    R2 --> A3 & A4
    R3 --> A4
    R4 --> RS1
    R6 --> RS2 & RS3
```

---

## 3. 知识分层模型

明确"哪些数据放哪儿",这是本次重构最核心的边界。

```mermaid
flowchart LR
    subgraph Cloud["☁️ 云端 pgvector"]
        K1["🥗 nutrition<br/>食物成分 · 膳食指南"]
        K2["🦵 rehab<br/>康复协议 · 安全原则"]
        K3["🧘 posture<br/>体态协议"]
    end

    subgraph Device["📱 端上 sqlite-vec"]
        U1["📋 medical_records_v<br/>用户医疗记录 embedding"]
        U2["📚 user_custom_kb_v<br/>用户自定义资料<br/>(Phase 6+)"]
    end

    subgraph Meta["📎 metadata: ownership"]
        M1["ownership = 'public'"]
        M2["ownership = 'user'"]
    end

    K1 -.打标.-> M1
    K2 -.打标.-> M1
    K3 -.打标.-> M1
    U1 -.打标.-> M2
    U2 -.打标.-> M2

    style Cloud fill:#e6f0ff
    style Device fill:#e6ffe6
```

**打标规则**:所有 chunk 的 metadata 必须携带 `ownership` 字段,取值 `public` 或
`user`。这使得未来任何一份公共知识若需要下沉端上,可以按此字段一次性识别与迁移。

---

## 4. AI 对话核心链路(WebSocket + 混合工具调用)

用户在 AI 助手页问一个问题,完整数据流如下。整个对话生命周期走**一条
WebSocket 长连接**,承载:LLM token 流 + 工具调用请求 + 端上工具结果回传。

上行首帧只带**极少的预装配上下文**(仅小体量的必备字段,如档案摘要 + 最近 K
条对话)。所有可能触发 RAG / 明细查询的用户数据,都由 LLM 在思考过程中**按需
反向请求端上执行**,响应结果回传后 LangGraph 通过 `interrupt()` / `resume`
继续推理。

```mermaid
sequenceDiagram
    autonumber
    actor U as 用户
    participant App as Flutter App
    participant LocalDB as 端上 SQLite / 向量库
    participant WS as WebSocket<br/>(/chat/ws)
    participant LG as LangGraph Agent
    participant Cloud as pgvector 公共知识
    participant LLM as 方舟 LLM

    U->>App: 输入问题<br/>「我上次血糖多少?」

    Note over App,WS: 首帧上行(仅预装配小体量上下文)
    App->>LocalDB: 读档案摘要 + 最近 K 条对话
    LocalDB-->>App: profile_summary + thread_state
    App->>WS: {type: "user_msg",<br/>  query, profile_summary,<br/>  thread_state}
    WS->>LG: invoke agent

    Note over LG,LLM: 第 1 轮:LLM 思考,决定调用端上工具
    LG->>LLM: 请求推理
    LLM-->>LG: tool_call: search_medical_records_tool("血糖")

    LG->>WS: interrupt: {type: "tool_call",<br/>  tool: "search_medical_records_tool",<br/>  args: {keyword: "血糖"}}
    WS->>App: 事件转发
    App->>LocalDB: 端上执行搜索
    LocalDB-->>App: 命中记录列表
    App->>WS: {type: "tool_result",<br/>  tool_call_id, result}
    WS->>LG: resume

    Note over LG,LLM: 第 2 轮:LLM 决定看某条详情
    LG->>LLM: 继续推理
    LLM-->>LG: tool_call: get_medical_record_detail_tool(id=42)
    LG->>WS: interrupt: {type: "tool_call", ...}
    WS->>App: 事件转发
    App->>LocalDB: 取记录详情
    LocalDB-->>App: 完整内容
    App->>WS: {type: "tool_result", ...}
    WS->>LG: resume

    Note over LG,Cloud: 第 3 轮:公共知识,服务端本地执行
    LG->>Cloud: search_knowledge_base_tool<br/>(不回调 App)
    Cloud-->>LG: 公共知识片段

    Note over LG,LLM: 最终回答:token 流
    LG->>LLM: 生成回答(流式)
    LLM-->>LG: token 流
    LG->>WS: {type: "token", delta}
    WS->>App: token 逐个到达
    App-->>U: 打字机渲染

    LG->>WS: {type: "done"}
    WS->>App: 结束标记
```

**关键点**:
- **一条 WebSocket 双向承载全部通信**:上行首帧 + 工具结果;下行 token 流 +
  工具请求。避免了单向 SSE 需要额外反向 HTTP 通道的复杂度
- 用户医疗记录明文**只在 LLM 明确请求时**才上行,且只上行**LLM 请求的那条**
- 公共知识工具在服务端本地执行,**不触发回调**
- `thread_state` 由 App 维护,每次开启新对话时上行
- 服务端 LangGraph 用 `interrupt()` 挂起、等 `tool_result` 回来 `resume`;
  整个流程仍是**请求生命周期内无状态**,连接关闭即销毁

**LangGraph interrupt 复用**:v1 已经用 `interrupt()` 做"提议确认(HITL)",
v2 只是把这套机制从"暂停等用户"扩展到"暂停等 App 端提供数据",概念一致。

---

## 5. Agent 工具调用改造模型

v1 里 Agent 工具直接读本地 SQLite。v2 里服务端没有用户 DB,工具需要按性质分类,
采用**混合模式**:高频、必用、体量小的读走"预装配";动态检索/明细走"WebSocket
回调";公共知识和纯计算走"服务端本地"。

```mermaid
flowchart TB
    subgraph WriteUser["✍️ WRITE_USER 工具"]
        W1["propose_profile_update_tool"]
    end

    subgraph ReadUserPreload["👁️ READ_USER · 预装配"]
        R1["get_user_profile_tool<br/>(几乎每次必用,体量小)"]
    end

    subgraph ReadUserCallback["🔁 READ_USER · WebSocket 回调"]
        R2["list_recent_medical_records_tool"]
        R3["search_medical_records_tool"]
        R4["get_medical_record_detail_tool"]
        R5["list_rehab_plan_feedback_tool"]
        R6["get_rehab_plan_feedback_summary_tool"]
        R7["list_recent_rehab_plans_tool"]
    end

    subgraph ReadPublic["🌐 READ_PUBLIC · 服务端本地"]
        P1["search_knowledge_base_tool"]
        P2["query_food_nutrition_tool"]
    end

    subgraph Compute["🧮 COMPUTE · 服务端本地"]
        C1["generate_diet_plan_tool"]
        C2["generate_rehab_plan_tool"]
        C3["generate_fitness_plan_tool"]
        C4["propose_diet_focus_tool"]
        C5["propose_rehab_focus_tool"]
    end

    ReadUserPreload -->|"首帧随请求上行"| M1["Server: 从请求上下文直接取"]
    ReadUserCallback -->|"LLM 决定调用时<br/>interrupt → App"| M2["Server: 通过 WebSocket 反向请求 App;<br/>App 端上执行后回传结果;<br/>LangGraph resume 继续推理"]
    ReadPublic -->|"服务端本地执行"| M3["Server: 查询 pgvector"]
    WriteUser -->|"返回 proposal 结构<br/>不实际写入"| M4["Server: 生成 proposal JSON;<br/>App 端落地到 pending_proposals"]
    Compute -->|"纯计算,不依赖持久层"| M5["Server: 直接执行 chain / rule engine"]
```

**分类判据**(选预装配 vs 回调 时的决策规则):

| 判据 | 用预装配 | 用回调 |
|---|---|---|
| 调用概率 | 几乎每次都要用 | 只在特定场景需要 |
| 数据体量 | 小(单条 profile 摘要级) | 大(记录列表、明细全文) |
| 参数动态性 | 无参数或固定参数 | 关键词、ID 由 LLM 动态生成 |
| 例子 | `get_user_profile_tool` | `search_medical_records_tool("血糖")` |

**改造原则**:
> 高频小数据读 → App 预装配随首帧上传;
> 动态检索/明细读 → WebSocket 反向回调,LLM 主动请求触发;
> 公共知识读 → 服务端本地执行;
> 写用户数据 → 返回 proposal 结构给 App 端落库;
> 纯计算 → 服务端本地执行。

**隐私收益**:除 `get_user_profile_tool` 的摘要字段外,**其它用户明文数据只在
LLM 明确请求时才离开设备**,最小化数据传输。

---

## 6. 工具调用模式对比(补充说明)

三种可行的工具调用模式,v2 采用**混合模式**。

```mermaid
flowchart TB
    subgraph ModeA["模式 A · 预装配 Pre-load"]
        MA1["App 首帧上行全套用户数据"]
        MA2["Server 工具直接从上下文取"]
        MA3["优点: 单次往返,延迟低"]
        MA4["缺点: 传了 LLM 用不到的数据;<br/>动态检索时可能 miss"]
    end

    subgraph ModeB["模式 B · WebSocket 回调 (纯 React)"]
        MB1["App 首帧只带极少上下文"]
        MB2["LLM 决定调工具时 interrupt"]
        MB3["Server 通过 WS 反向请求 App"]
        MB4["App 端上执行,回传结果"]
        MB5["Server resume 继续推理"]
        MB6["优点: 数据按需拉取,隐私最强"]
        MB7["缺点: 多次 RTT 增加延迟"]
    end

    subgraph ModeC["模式 C · 混合 (v2 采用)"]
        MC1["高频小数据 → 预装配"]
        MC2["动态检索/明细 → WebSocket 回调"]
        MC3["公共知识 → 服务端本地"]
        MC4["纯计算 → 服务端本地"]
        MC5["优点: 隐私 + 延迟 + 复杂度均衡"]
    end

    style ModeC fill:#e6ffe6
```

**为什么选混合模式**:

| 维度 | 纯预装配 (A) | 纯回调 (B) | 混合 (C) ✅ |
|---|---|---|---|
| 首帧包体 | 大 | 极小 | 小 |
| 平均 RTT 数 | 1 | 3~5 | 1~2 |
| 数据最小化 | ❌ | ✅ | ✅(90% 场景) |
| 保留 React 动态性 | ❌ | ✅ | ✅ |
| 客户端实现复杂度 | 低 | 高 | 中 |

**混合模式的典型对话开销**:
- 简单问答(仅需 profile):**1 次 RTT** + token 流
- 复杂问答(需检索 + 看明细):**3 次 RTT** + token 流
- 计划生成(纯服务端):**1 次 RTT** + JSON 响应

---

## 7. 端到端加密备份链路

Phase 4 的核心机制。用户开启云备份后的完整流程。

```mermaid
sequenceDiagram
    autonumber
    actor U as 用户
    participant App as Flutter App
    participant Vault as 端上密钥库<br/>(secure_storage)
    participant API as FastAPI /backup/*
    participant OSS as OSS 对象存储

    Note over U,OSS: 首次开启云备份

    U->>App: 设置加密密码 P
    App->>App: 生成 24 词恢复助记词
    App->>U: 展示助记词,要求抄写
    U->>App: 确认已抄写
    App->>App: K = Argon2id(P, salt)
    App->>Vault: 存 salt (不存 P, 不存 K)

    Note over U,OSS: 每日自动备份

    App->>App: 打包 SQLite dump + 向量库 + 附件
    App->>App: 加密 ciphertext = XChaCha20-Poly1305(K, plaintext)
    App->>API: POST /backup/upload<br/>(ciphertext, salt, nonce, size)
    API->>OSS: PutObject(ciphertext)
    API->>API: 记录元数据<br/>(user_id, blob_id, size, ts)
    API-->>App: {ok, blob_id}

    Note over U,OSS: 新设备恢复

    U->>App: 新设备登录 (手机号验证码)
    U->>App: 输入加密密码 P<br/>(或输入 24 词助记词)
    App->>API: GET /backup/latest
    API->>OSS: GetObject
    OSS-->>API: ciphertext
    API-->>App: {ciphertext, salt, nonce}
    App->>App: K = Argon2id(P, salt)
    App->>App: plaintext = decrypt(K, ciphertext)
    App->>App: 恢复 SQLite + 向量库
    App-->>U: ✅ 数据已恢复
```

**服务端全程只经手不透明 blob**,不参与加解密,不掌握密钥。

---

## 8. LangGraph 会话状态模型

v1 的 checkpointer 在服务端进程内存;v2 反转为**客户端持有会话状态**。

```mermaid
flowchart LR
    subgraph AppSide["📱 App 端"]
        Thread[("thread_state 表<br/>{thread_id, messages[], ts}")]
        UI["AI 助手页面"]
    end

    subgraph ServerSide["☁️ 服务端"]
        LG["LangGraph<br/>MemorySaver<br/>(请求内)"]
    end

    UI -->|每次请求上行:<br/>最近 K 条 messages| ServerSide
    ServerSide -->|响应:<br/>新增 messages| UI
    UI -.本地追加.-> Thread

    style Thread fill:#e6ffe6
    style LG fill:#fff5e6
```

**关键设计**:
- `thread_id` 由 App 生成并持久化
- App 保留全部会话历史,但每次请求只上行**最近 K 条**(默认 20)控制包体
- 服务端仅在请求生命周期内使用 `MemorySaver`,请求结束即销毁
- 超长对话截断策略在 App 端执行(不再依赖服务端)

---

## 9. 部署拓扑(初期本地部署)

Phase 1~4 均在本地开发机运行,不涉及公网部署。

```mermaid
flowchart TB
    subgraph Dev["💻 开发机 (Windows)"]
        subgraph Docker["🐳 Docker Compose"]
            FA["FastAPI 容器<br/>:8000"]
            PG[("Postgres + pgvector 容器<br/>:5432")]
            MINIO[("MinIO 容器 (模拟 OSS)<br/>:9000")]
        end
        Phone["📱 Flutter App<br/>(真机或模拟器)"]
    end

    subgraph Cloud["☁️ 外部"]
        Ark["方舟 LLM/Embedding API"]
    end

    Phone -->|局域网 HTTP<br/>http://电脑IP:8000| FA
    FA --> PG
    FA --> MINIO
    FA -->|HTTPS| Ark

    style Docker fill:#e6f0ff
```

**要点**:
- 后端一键 `docker compose up` 启动
- MinIO 兼容 S3 协议,未来上云替换为阿里云 OSS / 腾讯云 COS 时代码不动
- 真机连接需要电脑防火墙放行 8000 端口
- 未来公网上线时:FastAPI 前加 Nginx + TLS + 域名,MinIO 替换为云 OSS,其他不变

---

## 10. 与 v1 的架构对比

方便一眼看出重构了什么、保留了什么。

```mermaid
flowchart LR
    subgraph V1["v1 (Streamlit 原型)"]
        V1UI["Streamlit Pages"]
        V1SVC["services/"]
        V1AG["agents/ chains + tools"]
        V1DB[("本地 SQLite<br/>+ Chroma")]

        V1UI --> V1SVC --> V1AG --> V1DB
    end

    subgraph V2["v2 (Flutter + FastAPI)"]
        V2UI["Flutter UI"]
        V2CS["端上 services"]
        V2CD[("端上 SQLite<br/>+ sqlite-vec")]
        V2API["FastAPI"]
        V2AG["agents/ chains + tools<br/>(改造后)"]
        V2KDB[("pgvector<br/>公共知识")]
        V2BAK[("OSS 加密 blob")]

        V2UI --> V2CS
        V2CS --> V2CD
        V2CS -->|HTTP/SSE| V2API
        V2API --> V2AG
        V2AG --> V2KDB
        V2CS -.加密.-> V2BAK
    end

    V1 -.迁移或复用.-> V2
```

**保留**:
- `agents/chains/*` 的 prompt 与 schema
- `agents/tools/*` 的工具定义(改造读写方式)
- `services/rehab_rule_engine.py` 的规则引擎逻辑
- 康复/体态协议库、动作库、食物成分表等数据文件

**替换**:
- Streamlit UI → Flutter
- 本地 SQLite → 端上 SQLite + 服务端元数据 Postgres
- Chroma → 端上 sqlite-vec + 云端 pgvector
- 直接读 DB 的工具 → 从请求参数读取
- MemorySaver → 客户端持久化 thread_state

**新增**:
- FastAPI 层
- 端到端加密备份链路
- 用户账号系统(轻量,只做登录 + 备份归属)
- 端上向量索引 + `/embed` 接口
