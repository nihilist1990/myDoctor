# 知识采集与人工审批后台(独立 CLI 雏形)

权威知识进入本地库之前的**采集箱**。与主 Streamlit 应用零业务耦合:
不 import `services/`、`pages/`;采集/审批阶段纯标准库,只有第 6 段 `index`
延迟 import `retrieval`(embedding/Chroma)与可选依赖 `pdfplumber`。

```
URL / 本地文件
   │  fetch(直连 HTTP,遵守 robots+限速)   import --channel manual|browser(下载后登记)
   ▼
raw 原件落盘(不入 git)
   │  自动打标识:sha256 / content-type / 大小 / 抓取时间 / 抓取人 / channel
   │  HTML 规则抽标题+正文预览;PDF 审批阶段不抽文本(人工打开原件审阅)
   ▼
staging/items.jsonl 待审批队列
   │  approve:人工补 摘要/领域/权威分级(A/B/C)/许可/署名
   ▼
approved 条目留在文件中(index_status=not_indexed/stale)
   │  index(第 6 段):pdfplumber 抽文本 → chunking.py 切分 → embedding → Chroma
   ▼
medical_knowledge_chunks(id 前缀 cur-,稳定可重建;按 item_id 可撤回)
```

**向量化(第 6 段)已落地**:`index` 子命令消费 `store.iter_indexable_items()`
(已批准且 `not_indexed/stale` 的条目),先删后写(稳定 id `cur-<item_id>-<序号>`),
单条失败隔离不拖垮整批,末尾按 item_id 做孤儿回收。embedding 与 Chroma 全部走
`retrieval/` 既有工厂(CHROMA_MODE/bge-m3 与主应用同一套配置)。
**删除路径走 chromadb 原生 client,不依赖 embedding**(见下"撤回")。

## 使用

在**项目根目录**执行:

```bash
# 直连抓取(403/412 会提示改走人工通道,不会产生队列条目)
python -m tools.knowledge_curation fetch https://www.who.int/news-room/fact-sheets/detail/healthy-diet

# 反爬站点(如卫健委):任务清单批处理,两阶段
python -m tools.knowledge_curation browser <discover.json> --start   # 候选矩阵 + 下载模板
#   在 *.download-template.json 勾 selected:true
python -m tools.knowledge_curation browser <template.json> --import-after-download
#   批量 blob 下载 + 登记 browser 通道条目(进入 pending);raw 落 raw/browser/

# 人工浏览器下载(手工通道)
python -m tools.knowledge_curation import ~/Downloads/食养指南.pdf \
    --channel manual --origin https://www.nhc.gov.cn/.../abc.shtml

# fetch --browser 只打印两阶段操作指引(进程内不跑浏览器;卫健委 412,非浏览器一律挡)
python -m tools.knowledge_curation fetch <url> --browser

python -m tools.knowledge_curation pending      # 待审批列表
python -m tools.knowledge_curation show <id>    # JSON 详情 + raw 绝对路径
python -m tools.knowledge_curation approve <id> # 交互式审批(回车接受默认值)
python -m tools.knowledge_curation reject <id> --reason "非权威来源"
python -m tools.knowledge_curation reopen <id>  # 误批/误拒后还原(已索引的会置 stale)
python -m tools.knowledge_curation sources      # 已注册源 + 默认值记忆

# 第 6 段:已批准条目向量化入 medical_knowledge_chunks(需 embedding + chroma)
python -m tools.knowledge_curation index --dry-run          # 只算 chunk 数,不连库
python -m tools.knowledge_curation index                    # 写入(not_indexed/stale)
python -m tools.knowledge_curation index --source nhc_gov_cn --limit 5
```

### CUA 沙箱浏览器通道(卫健委这类 412 站点)

一次性 Windows Sandbox 里的**真实 Edge**过 WAF;Agent 写任务清单 JSON,
沙箱内执行器一次跑完(launch/navigate/wait/eval/extract/kaipuyun_search/
download/discover 八个 op)回结构化信封,**默认零截图**,失败截图只回路径。
"搜索 → 通知页 → PDF 附件"压成两阶段 2 次调用:

- Phase 1 `discover` 任务 → 候选矩阵 + `*.download-template.json`(附件全部
  selected:false;医疗权威资料不做关键词自动选定);
- 人工勾选 → Phase 2 批量 blob 下载(同源页 `fetch→blob→<a download>`,
  坏链项级隔离),`--import-after-download` 直接登记 browser 通道条目。
- 生命周期:`--start/--stop/--keep`;硬超时沙箱保留;`--clean-profile`
  清交换目录里残留 WAF cookie 的 Edge profile。

历史坑链(无前台窗口导致 SendInput 全失败、WMI 启动进程被会话回收、
未签名 uia worker 拿不到 UIAccess、PDF 内联查看器不算下载、href 含字面换行等)
见 `docs/knowledge-ingestion-plan.md` §2.5 与执行器源码注释。

`approve` 也支持全 flag 非交互:`--yes --summary ... --domain nutrition --tier B
--license government_public_cite --attribution "..." [--chunk-type guideline_section]`。

## 合规规则(审批时强校验)

- **A 开放数据**:许可选公共领域/CC 类,署名必填;
- **B 政府公开**:必须保留出处链接(手工通道用 `--origin` 补),署名必填;
- **C 版权出版物**:只允许 `import` 手工摘录通道,许可固定
  `copyright_manual_excerpt`,仅本地学习、不分发;
- 直连通道自动遵守 robots.txt(403=全站禁爬),同域请求默认间隔 ≥2s,
  下载上限 20MiB,超限立即断流不入队;不重试 403/412。

## 数据布局

```
data/knowledge_sources/
  raw/<http|manual|browser>/<YYYY>/<MM>/<item_id>__<文件名>
  staging/items.jsonl             # 所有条目的最新态(每行一条 JSON)
  staging/sources.manifest.json   # 源注册表 + 审批默认值记忆 + 撤回标记(预留)
```

原始件和 staging 均已在根 `.gitignore` 精确忽略(B 级政府 PDF 等不上传不分发);
现有 `food_composition_sample.csv` 与 `nutrition|rehab|posture/*.md` 不受影响。

## 撤回与删除(不依赖 embedding)

- `reject <id>` / 撤回批准只改审批态;向量的删除由 `index` 末尾的**孤儿回收**完成:
  枚举库里带 `item_id` 的采集 chunk(`list_knowledge_curated_item_ids()`,原生 client),
  凡不属于任何 approved 条目的 item_id 整组删除。
- 删除走 `vector_store.delete_knowledge_by_item_id()`(chromadb 原生 client 按 metadata
  删),**绝不套 `is_embedding_available()` 守卫**——"先配 key 建索引、后清 key 删数据"
  也必须删得净;删除失败上抛不静默。内置知识(`food-`/`md-` 前缀,不带 item_id)不受影响。
- 重新入库幂等:同一条目 `index` 先按 item_id 删光旧 chunk 再写,稳定 id 可重复重建;
  `reopen` 已索引条目再批准会置 `stale`,下次 `index` 重建。

## 依赖

- 采集/审批/检索队列:纯标准库。
- `index` 的 PDF 文本提取:`pdfplumber`(已在 `requirements.txt`,镜像无 1.x 时钉 `>=0.11.0`,
  所用 `pages[].extract_text()` API 稳定)。**扫描件抽不出文本会显式报 ExtractionEmptyError,
  不自动 OCR、不当成功**;HTML/txt/md/csv 不需要它。
- embedding/Chroma:复用主应用 `retrieval/` 与 `.env`(bge-m3 / CHROMA_MODE)。

## 配置(环境变量,均有默认值;会尝试读项目根 .env)

| 变量 | 默认 | 说明 |
|---|---|---|
| `KNOWLEDGE_CURATION_ROOT` | `data/knowledge_sources` | 数据根目录(测试 monkeypatch 用) |
| `KNOWLEDGE_FETCH_TIMEOUT` | `30` | 抓取超时秒 |
| `KNOWLEDGE_FETCH_MAX_BYTES` | `20971520` | 单文件大小上限 |
| `KNOWLEDGE_FETCH_MIN_INTERVAL` | `2` | 同域名请求最小间隔秒 |
| `KNOWLEDGE_FETCH_USER_AGENT` | `MyDoctorKnowledgeBot/0.1 (...)` | 可辨识 UA,不伪装浏览器 |
| `KNOWLEDGE_CUA_DATA_DIR` | `C:\cua-sandbox-data` | browser 子命令的宿主交换目录 |
| `KNOWLEDGE_CUA_SUPPLY_DIR` | `C:\cua-sandbox` | 沙箱供给区(host ps1 + cdp-run.ps1) |
| `KNOWLEDGE_CUA_TIMEOUT_SEC` | `900` | browser 任务硬超时秒数 |

## 测试

```bash
python -m pytest tools/knowledge_curation/tests -v
```

全部离线:HTTP 用本地 `http.server` 线程夹具,不访问外网。

## 已知边界(雏形)

- JSONL 整体重写 + 进程内线程锁;**跨进程并发不保护**(原子 replace 保证不写坏,
  极端情况下后写覆盖先写),未来采集后台独立进程时加锁文件。
- PDF 在审批阶段仍只看原件(不抽文本);文本提取发生在 `index`,且不做 OCR,
  扫描件显式失败留给人工。
- 无权限系统:谁在本机运行谁负责;审批人取系统登录用户名(`--actor` 可覆盖)。
- 浏览器通道不含进程内浏览器:`fetch --browser` 只给 CUA 沙箱操作指引,真正的
  Edge 自动化在一次性 Windows Sandbox 里经 CDP 完成(见 docs §2.5),不是 Playwright。
