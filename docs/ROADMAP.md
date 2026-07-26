# MyDoctor v2 · 路线图

本文件把整个重构分成 **6 个 Phase**,每个 Phase 是一个可交付的里程碑。以周为单
位,按单人业余时间(周投入 15~20 小时)估算,总周期约 6~7 个月。若切换为全职,
可压缩到 3 个月左右。

---

## Phase 总览

| Phase | 名称 | 业余工期 | 累计 | 交付形态 |
|---|---|---|---|---|
| 0 | 立项与规范固化 | 1 周 | 1 周 | 文档定稿、v2 仓库骨架 |
| 1 | 服务端骨架 + 无状态 AI API | 3 周 | 4 周 | Postman 能测通全部 API |
| 2 | 公共知识云端化 + 数据契约 | 2 周 | 6 周 | pgvector 索引完成,契约冻结 |
| 3 | Flutter 客户端 MVP | 8 周 | 14 周 | 4 个核心页面可用 |
| 4 | E2EE 加密云备份 | 4 周 | 18 周 | 换机迁移演练通过 |
| 5 | 剩余页面 + 抛光 | 6 周 | 24 周 | 内测发布 |
| 6 | 未来优化(可选) | — | — | 扫码直传、用户自定义 KB 等 |

---

## Phase 0:立项与规范固化(1 周)

**目标**:把设计原则、架构决策、技术选型全部落成文档,建立 v2 仓库骨架。

### 交付物

| 类别 | 内容 |
|---|---|
| 文档 | MIGRATION_OVERVIEW.md / ARCHITECTURE.md / TECH_STACK.md / ROADMAP.md / PRIVACY_MODEL.md |
| 仓库 | 新建 `myDoctor-mobile-v2/` 空仓库,含 README + 目录规划 |
| 契约 | 拟定 API 契约初版(OpenAPI schema 草稿) |
| 数据 | 从 v1 抽离"业务概念快照":Pydantic schemas、prompt、协议库,作为 v1↔v2 共享的设计源 |

### 退出标准

- 所有文档 review 通过,决策记录冻结
- v2 空仓建立,目录结构合理
- v1 与 v2 的分工边界明确,团队(或未来的自己)看文档能立刻理解

### 与 v1 的关系

- v1 继续正常迭代需求,不受影响
- v2 仓库独立,不引用 v1 代码

---

## Phase 1:服务端骨架 + 无状态 AI API(3 周)

**目标**:把 v1 的 `services/` + `agents/` 能力封装成一套 HTTP/SSE API,不涉及移动端。

### Week 1:FastAPI 骨架 + 公共 API

- 搭 FastAPI 项目结构:`routers/ schemas/ services/ agents/`
- 集成 LangChain / LangGraph,与 v1 保持一致
- 实现 `/health` 健康检查
- 实现 `/knowledge/search` `/knowledge/nutrition/{name}`(v1 逻辑几乎平移)
- 实现 `/embed`(批量文本 → 向量)
- **Docker Compose** 起 Postgres + MinIO + FastAPI 三个服务

### Week 2:计划生成与医疗解析 API

- `/plan/fitness` `/plan/diet` `/plan/rehab` `/plan/posture`
- `/medical/summarize`
- `/rehab/analyze-feedback`
- 输入契约:请求携带 `profile + records_ctx + rules_ctx`
- 输出契约:标准 Pydantic schema JSON

### Week 3:AI 对话流式 API

- `/chat/stream`(SSE)
- 请求参数:`query + profile + records_ctx + thread_state + rules_ctx`
- 服务端 LangGraph 使用 `MemorySaver`(请求生命周期内)
- 工具集改造:所有 `READ_USER` 工具改成从请求上下文读取
- `WRITE_USER` 工具(如 `propose_profile_update_tool`)改成返回 proposal 结构

### 交付物

- 一套跑得起来的 FastAPI 服务
- OpenAPI schema 完整
- Postman/Bruno collection 覆盖全部 API
- pytest 覆盖每个路由的 happy path

### 退出标准

- `docker compose up` 一键启动全部服务
- 所有 API 能被 Postman 调通
- SSE 流式对话在 Postman 里能看到 token 逐个到达
- 服务端进程重启后**不残留任何用户数据**(因为根本没落地)

---

## Phase 2:公共知识云端化 + 数据契约冻结(2 周)

**目标**:把公共知识库迁到 pgvector,并冻结端上数据模型。

### Week 1:pgvector 迁移

- 编写从 v1 Chroma 导出 → pgvector 导入的一次性脚本
- 重跑食物成分表、康复协议、体态协议、膳食指南的索引
- `/knowledge/search` 切到 pgvector
- **命中率验证**:随机 30 条查询,和 v1 Chroma 结果对比 top-5 一致率 ≥ 80%
- 所有 chunk metadata 打上 `ownership: "public"` 标签

### Week 2:数据契约冻结

- 拟定端上 SQLite schema v1:
  - `user_profiles`(和 v1 兼容,extras 字段留扩展)
  - `medical_records`
  - `fitness_plans / diet_plans / rehab_plans / posture_plans`
  - `rehab_plan_feedback`
  - `pending_proposals`
  - `conversation_threads / conversation_messages`
- 拟定端上向量库 schema:
  - `medical_records_v`(chunk_id, record_id, content, embedding, metadata)
- 契约文档化,标记"冻结,后续变更需走 migration"

### 交付物

- pgvector 索引完整,`ownership` 打标完成
- `docs/DATA_CONTRACT.md`:端上表结构与向量库 schema
- 迁移脚本入库,可复现

### 退出标准

- pgvector 索引查询效果与 v1 Chroma 基本一致
- 端上数据模型 v1 冻结,后续 4 个 Phase 不能随意改结构

---

## Phase 3:Flutter 客户端 MVP(8 周)

**目标**:Flutter App 跑起 4 个核心页面,完整链路打通。

### Week 1~2:项目基础 + 我的档案

- Flutter 项目脚手架:go_router + Riverpod + drift + dio
- 端上 SQLite 建表,drift 生成代码
- 「我的档案」页面:表单 + 保存 + 加载
- 端上无网络场景验证(飞行模式仍能读写档案)

### Week 3~4:医疗记录

- 「医疗记录」页面:列表、筛选、增删
- 新建记录时:调 `/medical/summarize` → 落地 SQLite
- 同时调 `/embed` → 存 sqlite-vec 向量库
- 删除记录时:同步清理向量索引

### Week 5~6:AI 助手(核心)

- 「AI 助手」页面:消息气泡、SSE 流式渲染、打字机效果
- 端上 RAG 装配:
  1. 用 `/embed` 拿查询向量
  2. 在 `medical_records_v` 端上检索 top-K
  3. 组装 `records_ctx` 上传给 `/chat/stream`
- 端上 `conversation_messages` 表持久化会话
- `thread_state` 截断策略(最近 20 条上行)
- 主动关怀卡片:端上计算反馈趋势并显示

### Week 7~8:康复计划

- 「康复计划」页面:场景描述、生成、动作展示
- 调 `/plan/rehab`,返回 `RehabPlan` JSON
- 反馈录入页面:每个动作 checkin
- 反馈趋势可视化:`fl_chart` 折线图
- 反馈顾问建议:调 `/rehab/analyze-feedback`

### 交付物

- 一个可安装到自己手机上的 Flutter App
- 4 个核心页面完整可用
- 端上向量索引工作正常
- 完整链路测试:装 App → 建档 → 加病例 → AI 问诊 → 生成康复计划 → 反馈 → 趋势

### 退出标准

- 关键流程无阻断错误
- 断网场景表现符合预期(读写档案不受影响,AI 对话失败降级)
- App 首启动到主页 < 3 秒(冷启动)

---

## Phase 4:E2EE 加密云备份(4 周)

**目标**:方案 3 落地,换机迁移演练通过。

### Week 1:服务端账号 + 备份 API

- 用户注册/登录(短信验证码 mock)
- JWT 签发与校验
- `/backup/upload`(multipart:blob + metadata)
- `/backup/latest` `/backup/list` `/backup/{id}`
- MinIO 对接
- 存储配额策略(用户 100MB / 保留最近 7 个版本)

### Week 2:客户端加密模块

- `crypto_service.dart`:Argon2id 密钥派生 + XChaCha20-Poly1305
- 24 词 BIP39 助记词生成
- 设置加密密码流程 + 助记词展示与确认
- 单元测试:加解密往返、错误密码检测

### Week 3:客户端备份 / 恢复流程

- 打包端上数据:SQLite dump + sqlite-vec dump + 附件
- 加密后上传
- 每日自动备份 + 手动触发
- 新设备恢复流程:登录 → 输密码 → 拉密文 → 解密 → 恢复
- 助记词恢复路径(密码丢失时的兜底)

### Week 4:换机演练与抛光

- 端到端演练:设备 A 备份 → 卸载 → 设备 B 装 App → 恢复
- 数据完整性校验(记录数、向量数、附件哈希对比)
- 备份进度 UI(大文件上传时的反馈)
- 隐私文案打磨(用户能看懂 E2EE 的含义)

### 交付物

- 备份/恢复流程稳定可用
- 隐私文案 review 通过
- 换机迁移文档(用户视角的操作手册)

### 退出标准

- 换机演练成功,数据完全一致
- 服务端 blob 用 hex dump 验证是**不可读密文**
- 助记词恢复路径验证通过

---

## Phase 5:剩余页面 + 抛光(6 周)

**目标**:补齐剩余功能,准备内测。

### Week 1~2:剩余计划页

- 「健身计划」页面
- 「饮食计划」页面(含进度条效果)
- 「体态调整」页面

### Week 3:管理页

- 「提议历史」页面
- 「数据管理」页面(导出 JSON、清空、备份状态)

### Week 4:推送(可选)

- 「主动关怀」推送
- FCM(海外)或 极光推送(国内)
- 推送内容**不含 PII**,只发触发信号
- 用户点击后 App 端计算具体内容

### Week 5:上架准备

- 隐私政策与医疗免责声明
- 应用商店合规材料
- App 图标、启动图、截图
- 备案(国内应用商店必需)

### Week 6:内测与修复

- 邀请 3~5 位内测用户
- 收集反馈、修 bug
- 性能优化(启动速度、内存占用)

### 交付物

- 准备上架的 v2.0 版本
- 应用商店合规材料齐全

### 退出标准

- 内测用户能完成关键流程无阻断
- 应用商店审核材料齐全

---

## Phase 6:未来优化(不进 v2 首发)

以下能力作为 **v2 发布后**的优化方向,不在首发范围:

- **扫码直传迁移**:局域网设备间数据传输,免云备份路径
- **用户自定义 KB**:用户上传 PDF/文档作为端上 RAG 补充
- **多语言支持**:i18n
- **家人档案**:同一 App 内切换多个"用户身份"
- **健康数据集成**:接入 Apple Health / 华为运动健康 API
- **端上小模型**:未来若手机算力允许,加入端上意图分类小模型减少 API 调用
- **专业版**:面向物理治疗师的多用户查看视图

---

## 依赖关系图

```mermaid
gantt
    title MyDoctor v2 路线图
    dateFormat  YYYY-MM-DD
    axisFormat  W%V
    section 规划
    Phase 0 立项           :p0, 2026-07-22, 7d
    section 服务端
    Phase 1 API 骨架       :p1, after p0, 21d
    Phase 2 知识云端化     :p2, after p1, 14d
    section 客户端
    Phase 3 Flutter MVP    :p3, after p2, 56d
    section 备份
    Phase 4 E2EE 备份      :p4, after p3, 28d
    section 抛光
    Phase 5 剩余页面       :p5, after p4, 42d
```

---

## 风险与缓解

| 风险 | 影响 | 缓解措施 |
|---|---|---|
| Flutter 学习曲线 | Phase 3 延期 | 提前 1~2 周做 Flutter 教程,先做 hello world 掌握基础 |
| sqlite-vec 集成问题 | 端上 RAG 受阻 | 备选 ObjectBox;或退化为"每次 RAG 都上传候选记录到服务端临时排序" |
| 方舟 API 变更 | 全链路影响 | v1 已有 provider 抽象层,可切 DeepSeek |
| 密码丢失导致数据永久丢失 | 用户流失 | 强制助记词抄写 + UI 反复警告 + 助记词恢复路径 |
| 服务端部署上云复杂 | Phase 5 延期 | Phase 1~4 全程本地 Docker,上云放到 Phase 5 末尾 |

---

## 里程碑回顾表

每个 Phase 结束时,用这张表做回顾,避免烂尾:

| Phase | 完成日期 | 计划工期 | 实际工期 | 主要偏差 | 下一 Phase 调整 |
|---|---|---|---|---|---|
| 0 | | 1 周 | | | |
| 1 | | 3 周 | | | |
| 2 | | 2 周 | | | |
| 3 | | 8 周 | | | |
| 4 | | 4 周 | | | |
| 5 | | 6 周 | | | |
