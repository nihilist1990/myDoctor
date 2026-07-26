# MyDoctor 文档中心

本目录汇总 MyDoctor 项目的规划与设计文档。

---

## v2 移动化重构文档

v2 是基于当前 v1(Streamlit 原型)之上规划的**移动优先重构版本**,与 v1 平行演
进,不覆盖 v1 代码。

推荐阅读顺序:

| # | 文档 | 用途 |
|---|---|---|
| 1 | [MIGRATION_OVERVIEW.md](MIGRATION_OVERVIEW.md) | **立项书**:背景、目标、v1/v2 关系、五大设计原则、关键决策 |
| 2 | [ARCHITECTURE.md](ARCHITECTURE.md) | **架构图集**:系统总览、分层职责、知识分层、AI 对话链路(WebSocket + 混合工具调用)、工具调用模式对比、E2EE 备份链路、部署拓扑、v1↔v2 对比 |
| 3 | [TECH_STACK.md](TECH_STACK.md) | **技术栈**:客户端、服务端、加密、开发工具的完整选型清单 |
| 4 | [ROADMAP.md](ROADMAP.md) | **路线图**:6 个 Phase 的里程碑、周级任务、退出标准、风险 |
| 5 | [PRIVACY_MODEL.md](PRIVACY_MODEL.md) | **隐私红线**:数据分类矩阵、隐私边界、E2EE 备份规范、威胁模型 |

---

## 项目版本策略

| 版本 | 状态 | 定位 |
|---|---|---|
| **v1** (当前项目) | 持续迭代 | 需求实验田,快速验证新想法 |
| **v2** (待启动) | 规划完成 | 面向真实使用的移动产品形态 |

v1 与 v2 **不共享代码**,共享"业务概念快照"(schema、prompt、协议库)作为设计源。

---

## 文档维护约定

- 任何影响到 [PRIVACY_MODEL.md](PRIVACY_MODEL.md) 承诺的变更,**必须**在此文档同
  步更新并留下决策记录
- 每个 Phase 结束时,在 [ROADMAP.md](ROADMAP.md) 的"里程碑回顾表"中填写实际工期
- 架构变更走 [ARCHITECTURE.md](ARCHITECTURE.md);技术选型变更走 [TECH_STACK.md](TECH_STACK.md);
  两者若冲突,以 [MIGRATION_OVERVIEW.md](MIGRATION_OVERVIEW.md) 的原则为准
