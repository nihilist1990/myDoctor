"""浏览器任务清单管线 —— 把 Agent 移出浏览器操作回路。

两阶段(详见 docs 与 skill knowledge-curation):

  Phase 1  discover 任务 → 沙箱内执行器 cdp-run.ps1 一次跑完
           "搜索 → 候选通知页 → PDF 附件" → 候选矩阵 + download 模板
  Agent 一轮文本确认,勾 selected
  Phase 2  勾选后的模板 → 批量 blob 下载 → 可直接 --import-after-download
           登记 browser 通道条目(强制 origin)→ pending 审批照旧

本模块纯标准库;与外部世界的唯一进程边界是 :func:`_run_ps`
(调 C:\\cua-sandbox\\host 下已验证的 ps1),测试 monkeypatch 它即可全离线。

红线(与既有约定一致):宿主进程不直连目标站点,只经 WinRM 进沙箱;
blocked 不重试;下载间隔 ≥2s;browser 通道必须可溯源。
"""

from __future__ import annotations

import json
import os
import re
import secrets
import subprocess
import time
from pathlib import Path
from urllib.parse import urlparse

from tools.knowledge_curation import curation
from tools.knowledge_curation.models import CHANNEL_BROWSER

# 8 个合法 op(与 cdp-run.ps1 主调度 switch 闭集一致)
OPS = (
    "launch", "navigate", "wait", "eval", "extract",
    "kaipuyun_search", "download", "discover",
)

# Windows 保留设备名(不分大小写;CON.pdf 也算)
_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}
# 与执行器 Safe-DownloadName 白名单一致;但管线是**拒绝**而不是静默改名
_NAME_ALLOWED = set(
    "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
    "._-()（）"
)


# ============================================================
# 环境配置(每次读环境变量,不缓存;测试 monkeypatch 立即生效)
# ============================================================

def data_dir() -> Path:
    return Path(os.getenv("KNOWLEDGE_CUA_DATA_DIR", r"C:\cua-sandbox-data"))


def supply_dir() -> Path:
    return Path(os.getenv("KNOWLEDGE_CUA_SUPPLY_DIR", r"C:\cua-sandbox"))


def default_timeout() -> int:
    try:
        return int(os.getenv("KNOWLEDGE_CUA_TIMEOUT_SEC", "900"))
    except ValueError:
        return 900


# ============================================================
# 纯函数:任务加载 / 校验
# ============================================================

def new_run_id() -> str:
    """YYYYmmdd-HHMMSS-4hex(与 host Invoke-CdpRun.ps1 自动生成形状一致)。"""
    return time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(2)


def load_task(path: str | Path) -> dict:
    """读任务清单(utf-8-sig:允许带 BOM)。解析错误抛 ValueError。"""
    text = Path(path).read_text(encoding="utf-8-sig")
    try:
        task = json.loads(text)
    except json.JSONDecodeError as e:
        raise ValueError(f"任务 JSON 解析失败:{e}") from e
    if not isinstance(task, dict):
        raise ValueError("任务根节点必须是 JSON 对象")
    return task


def _is_http_url(u: object) -> bool:
    if not isinstance(u, str) or not u.strip():
        return False
    try:
        p = urlparse(u.strip())
    except ValueError:
        return False
    return p.scheme in ("http", "https") and bool(p.netloc)


def validate_name(name: object) -> str | None:
    """文件名校验;合法返回 None,非法返回一句中文原因。

    比执行器更严格:执行器会把非法字符替成 ``_``(兜底第三方清单),
    管线直接拒绝,避免 Agent 拿到意料之外的文件名。
    """
    if not isinstance(name, str) or not name:
        return "文件名缺失"
    if name != name.strip() or name.endswith("."):
        return "文件名首尾不允许空白,末尾不允许点"
    if "/" in name or "\\" in name or ".." in name:
        return "文件名不允许路径分隔符或 .."
    if any(ord(c) < 32 for c in name):
        return "文件名含控制字符"
    stem = name.split(".", 1)[0].upper()
    if stem in _RESERVED:
        return f"文件名命中 Windows 保留设备名:{stem}"
    bad = [c for c in name if not (
        c.isalnum() or c in _NAME_ALLOWED or "一" <= c <= "鿿"
    )]
    if bad:
        return f"文件名含不允许的字符:{''.join(sorted(set(bad)))[:10]}"
    return None


def _selected_download_items(step: dict) -> list[dict]:
    """取一个 download 步里真正会尝试的 items(与 Step-Download 语义一致)。"""
    items = step.get("items")
    if items is None:
        return [step]
    out = []
    for it in items:
        if "selected" in it and not it["selected"]:
            continue
        out.append(it)
    return out


def _validate_download(step: dict, idx: int,
                       errors: list[str], import_after: bool,
                       origin_map: dict | None) -> None:
    items = step.get("items")
    if items is not None:
        if not isinstance(items, list) or not items:
            errors.append(f"step {idx} download.items 必须是非空数组")
            return
        if any("selected" in it for it in items):
            chosen = [it for it in items if it.get("selected")]
            if not chosen:
                errors.append(f"step {idx} download:items 带 selected 但没有 true 项(nothing_selected)")
                return

    for j, it in enumerate(_selected_download_items(step)):
        if not _is_http_url(it.get("url")):
            errors.append(f"step {idx} item {j}:url 缺失或不是 http(s)")
        bad_name = validate_name(it.get("name"))
        if bad_name:
            errors.append(f"step {idx} item {j}:{bad_name}")
        via = it.get("via") or ("blob" if it.get("page") else "direct")
        if via not in ("blob", "direct"):
            errors.append(f"step {idx} item {j}:via 只能是 blob/direct")
        if via == "blob" and not _is_http_url(it.get("page")):
            errors.append(f"step {idx} item {j}:blob 下载必须给同源 page URL")
        if import_after:
            origin = resolve_item_origin(it, step, {}, origin_map or {})
            if not origin:
                errors.append(
                    f"step {idx} item {j}:--import-after-download 需要 origin"
                    "(item.page/origin、步/顶层 origin 或 --origin-map 均未提供)"
                )


def _validate_discover(step: dict, idx: int,
                       errors: list[str], warnings: list[str]) -> None:
    searches = step.get("searches")
    if not isinstance(searches, list) or not searches:
        errors.append(f"step {idx} discover.searches 必须是非空数组")
    else:
        for k, s in enumerate(searches):
            if not isinstance(s, dict) or not s.get("kw"):
                errors.append(f"step {idx} searches.{k}.kw 缺失")

    for p in step.get("candidate_patterns", []):
        if not isinstance(p, str):
            errors.append(f"step {idx} candidate_patterns 必须是字符串数组")
            continue
        try:
            re.compile(p)
        except re.error as e:
            errors.append(f"step {idx} candidate_patterns 正则非法 {p!r}:{e}")

    for key in ("max_per_keyword", "max_candidates"):
        v = step.get(key)
        if v is not None and (not isinstance(v, int) or v <= 0):
            errors.append(f"step {idx} {key} 必须是正整数")

    delay = step.get("page_delay_ms", 2200)
    if not isinstance(delay, int) or delay < 0:
        errors.append(f"step {idx} page_delay_ms 必须是非负整数")
    elif delay < 2000:
        warnings.append(f"step {idx} page_delay_ms={delay} 低于 2000,执行器会钳制到 2000")

    jitter = step.get("jitter_ratio", 0.2)
    if not isinstance(jitter, (int, float)) or not 0 <= jitter <= 1:
        errors.append(f"step {idx} jitter_ratio 必须是 0~1 的数")


def validate_task(task: dict, *, import_after_download: bool = False,
                  origin_map: dict | None = None) -> tuple[list[str], list[str]]:
    """校验任务清单;返回 (errors, warnings)。errors 非空即拒绝执行。"""
    errors: list[str] = []
    warnings: list[str] = []

    if task.get("schema_version") != 1:
        errors.append("schema_version 必须是 1")
    steps = task.get("steps")
    if not isinstance(steps, list) or not steps:
        errors.append("steps 必须是非空数组")
        return errors, warnings

    for idx, step in enumerate(steps):
        if not isinstance(step, dict):
            errors.append(f"step {idx} 必须是对象")
            continue
        op = step.get("op")
        if op not in OPS:
            errors.append(f"step {idx}:未知 op {op!r}(合法:{'/'.join(OPS)})")
            continue

        if op == "navigate" and not _is_http_url(step.get("url")):
            errors.append(f"step {idx} navigate.url 缺失或不是 http(s)")
        elif op == "wait":
            ms = step.get("ms")
            selector = step.get("selector")
            if ms is None and not selector:
                errors.append(f"step {idx} wait 至少给 ms 或 selector")
            if ms is not None and (not isinstance(ms, int) or ms < 0):
                errors.append(f"step {idx} wait.ms 必须是非负整数")
            if selector is not None and not isinstance(selector, str):
                errors.append(f"step {idx} wait.selector 必须是字符串")
        elif op == "eval" and not step.get("expr"):
            errors.append(f"step {idx} eval.expr 缺失")
        elif op == "extract":
            if step.get("what") not in ("links", "attachments", "text"):
                errors.append(f"step {idx} extract.what 必须是 links/attachments/text")
        elif op == "kaipuyun_search" and not step.get("kw"):
            errors.append(f"step {idx} kaipuyun_search.kw 缺失")
        elif op == "download":
            _validate_download(step, idx, errors, import_after_download, origin_map)
        elif op == "discover":
            _validate_discover(step, idx, errors, warnings)

    return errors, warnings


# ============================================================
# 纯函数:origin 解析 / download 模板 / 结果摘要
# ============================================================

def resolve_item_origin(item: dict, step: dict, task: dict,
                        origin_map: dict | None = None) -> str:
    """按 项 → 步 → 顶层 → origin_map 的顺序解析下载项出处 URL。

    browser 通道强制可审计(ingest_file 也会再验一次)。
    """
    for candidate in (item.get("origin"), step.get("origin"), task.get("origin")):
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
    # blob 项的 page(同源通知页)本身就是合法出处
    if _is_http_url(item.get("page")):
        return item["page"].strip()
    for key in (item.get("url"), item.get("name")):
        v = (origin_map or {}).get(key) if key else None
        if isinstance(v, str) and v.strip():
            return v.strip()
    return ""


def build_download_template(task: dict, discover_data: dict) -> dict:
    """从 discover 结果生成二阶段 download 模板(全部 selected:false)。

    附件跨候选页按 url 去重;page 回填为通知页 URL,via 默认 blob。
    Agent 勾选后把 selected 改 true 即可二跑。
    """
    seen: set[str] = set()
    items: list[dict] = []
    for c in discover_data.get("candidates", []):
        for a in c.get("attachments", []):
            url = a.get("url", "")
            if url in seen:
                continue
            seen.add(url)
            items.append({
                "selected": False,
                "url": url,
                "name": a.get("name", ""),
                "page": a.get("page_url") or c.get("page_url", ""),
                "via": "blob",
            })

    template = {
        "schema_version": 1,
        "task": f"{task.get('task', 'discover')}-download",
        "steps": [
            {"op": "launch"},
            {"op": "download", "items": items},
        ],
    }
    if task.get("source_id"):
        template["source_id"] = task["source_id"]
    return template


def summarize_result(env: dict) -> dict:
    """从信封抽最便宜的摘要(给 CLI 打印 + 决定退出码)。"""
    failed_steps = []
    discover = None
    download = None
    for s in env.get("steps", []):
        if not s.get("ok") and s.get("op") != "download":
            failed_steps.append({"index": s.get("index"), "op": s.get("op"),
                                 "error": (s.get("error") or {}).get("code")})
        if s.get("op") == "discover" and s.get("ok"):
            discover = s.get("data")
        if s.get("op") == "download":
            download = s.get("data") or {}
    return {
        "ok": bool(env.get("ok")),
        "counts": env.get("counts"),
        "failed_steps": failed_steps,
        "discover": discover,
        "download": download,
        "screenshots": [s.get("screenshot") for s in env.get("steps", [])
                        if s.get("screenshot")],
    }


# ============================================================
# 进程边界:ps1 调用 + 沙箱生命周期
# ============================================================

def _run_ps(argv: list[str], timeout: int) -> tuple[int, str, str]:
    """执行 powershell / 原生命令的唯一口子(测试 monkeypatch 此函数)。"""
    try:
        p = subprocess.run(argv, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired as e:
        raise RuntimeError(f"命令超时({timeout}s):{argv[0]}") from e
    out = p.stdout.decode("utf-8", errors="replace").strip()
    err = p.stderr.decode("utf-8", errors="replace").strip()
    return p.returncode, out, err


def _ps1(script: Path, args: list[str] | None = None,
         timeout: int = 180) -> tuple[int, str, str]:
    return _run_ps(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
         "-File", str(script), *(args or [])],
        timeout=timeout,
    )


def sandbox_state() -> str:
    """'ready' | 'running'(进程在但 bootstrap 未完成) | 'stopped'。"""
    _, out, _ = _run_ps(["tasklist", "/FI", "IMAGENAME eq WindowsSandbox.exe"], 30)
    alive = "WindowsSandbox.exe" in out
    if not alive:
        return "stopped"
    if (data_dir() / "ready.txt").exists():
        return "ready"
    return "running"


def start_sandbox(wait_timeout: int = 300) -> None:
    host_dir = supply_dir() / "host"
    rc, out, err = _ps1(host_dir / "Start-CuaSandbox.ps1")
    if rc != 0:
        raise RuntimeError(f"Start-CuaSandbox 失败:{err or out}")
    rc, out, err = _ps1(
        host_dir / "Wait-CuaSandbox.ps1",
        ["-TimeoutSec", str(wait_timeout)],
        timeout=wait_timeout + 30,
    )
    if rc != 0:
        raise RuntimeError(f"Wait-CuaSandbox 失败:{err or out}")


def stop_sandbox() -> str:
    """优雅关机(无弹窗);返回 graceful | forced | already-stopped。"""
    rc, out, err = _ps1(supply_dir() / "host" / "Stop-CuaSandbox.ps1", timeout=90)
    if rc != 0:
        raise RuntimeError(f"Stop-CuaSandbox 失败:{err or out}")
    return out.splitlines()[-1].strip() if out else "unknown"


def invoke_cdp_run(task_guest_path: Path, run_id: str,
                   timeout: int) -> tuple[int, str, str]:
    """调 Invoke-CdpRun.ps1;rc=3 表示硬超时(沙箱保留)。"""
    return _ps1(
        supply_dir() / "host" / "Invoke-CdpRun.ps1",
        ["-TaskPath", str(task_guest_path), "-RunId", run_id,
         "-TimeoutSec", str(timeout)],
        timeout=timeout + 60,
    )


# ============================================================
# 下载件登记(browser 通道)
# ============================================================

def import_downloads(task: dict, env: dict, *, actor: str,
                     origin_map: dict | None = None) -> dict:
    """把信封中成功下载的文件登记进采集队列;项级隔离,不抛异常。

    返回 {imported, duplicate, too_large, error, items:[...]}。
    """
    report = {"imported": 0, "duplicate": 0, "too_large": 0, "error": 0,
              "items": []}

    # 清单里的 download 步(按出现顺序与信封中的 download 步一一对应)
    manifest_steps = [s for s in task.get("steps", []) if s.get("op") == "download"]

    di = -1
    for s in env.get("steps", []):
        if s.get("op") != "download":
            continue
        di += 1
        manifest_step = manifest_steps[di] if di < len(manifest_steps) else {}
        manifest_items = manifest_step.get("items")
        if manifest_items is None:
            manifest_items = [manifest_step]

        data_items = (s.get("data") or {}).get("items", [])
        for rec in data_items:
            if not rec.get("ok"):
                continue
            name = rec.get("name", "")
            path = data_dir() / "downloads" / name
            # 同名匹配回清单项(信封不回 url;按顺序对不齐时退回按名找)
            manifest_item = next(
                (it for it in manifest_items if it.get("name") == name), {},
            )
            origin = resolve_item_origin(manifest_item, manifest_step, task,
                                        origin_map)
            result = curation.ingest_file(
                path, actor=actor, origin_url=origin,
                source_id=task.get("source_id"), channel=CHANNEL_BROWSER,
            )
            status = result.get("status", "error")
            if result.get("ok"):
                report["imported"] += 1
                item_id = result["item"]["item_id"]
                report["items"].append({"name": name, "item_id": item_id})
            else:
                report[status if status in ("duplicate", "too_large") else "error"] += 1
                report["items"].append({"name": name, "status": status,
                                        "message": result.get("message", "")})
    return report


# ============================================================
# 顶层编排
# ============================================================

def _stage_task(task: dict, run_id: str) -> Path:
    """把任务落到 DataDir\\tasks 下(执行器只接受 DataDir 内文件),返回宿主路径。"""
    tasks_dir = data_dir() / "tasks"
    tasks_dir.mkdir(parents=True, exist_ok=True)
    path = tasks_dir / f"{run_id}.json"
    path.write_text(json.dumps(task, ensure_ascii=False, indent=2),
                    encoding="utf-8")
    return path


def run_browser_task(task_path: str | Path, *, actor: str,
                     start: bool = False, stop: bool = False,
                     keep: bool = False,
                     import_after_download: bool = False,
                     origin_map: dict | None = None,
                     clean_profile: bool = False,
                     timeout: int | None = None,
                     dry_run: bool = False) -> int:
    """执行一个浏览器任务;返回退出码 0 全绿 / 1 用法·沙箱·传输 / 2 有失败。"""
    try:
        task = load_task(task_path)
    except (OSError, ValueError) as e:
        print(f"❌ {e}")
        return 1

    errors, warnings = validate_task(
        task, import_after_download=import_after_download, origin_map=origin_map,
    )
    for w in warnings:
        print(f"⚠️  {w}")
    if errors:
        print("❌ 任务校验失败:")
        for e in errors:
            print(f"  - {e}")
        return 1

    if dry_run:
        print("→ dry-run:任务合法,不启动/不执行任何外部命令。任务内容:")
        print(json.dumps(task, ensure_ascii=False, indent=2)[:3000])
        return 0

    if timeout is None:
        timeout = default_timeout()

    # --clean-profile:注入执行器 launch 步参数(只改暂存副本)
    if clean_profile:
        task.setdefault("defaults", {})
        task["defaults"]["clean_profile"] = True

    started_here = False
    state = sandbox_state()
    if state == "stopped":
        if not start:
            print("❌ 沙箱未运行。需要自动启动请加 --start(或先手动启动沙箱)。")
            return 1
        print("→ 启动沙箱…")
        start_sandbox()
        started_here = True
    elif state == "running":
        print("⌛ 沙箱进程在但 bootstrap 未完成,请稍等 ready 后重跑。")
        return 1

    run_id = new_run_id()
    staged = _stage_task(task, run_id)
    print(f"→ run_id={run_id} 开始执行(超时 {timeout}s)…")

    try:
        rc, out, err = invoke_cdp_run(staged, run_id, timeout)
    except Exception as e:  # 传输/本地故障:不停沙箱,提示排障
        print(f"❌ 调用执行器失败(沙箱保留):{e}")
        return 1

    result_path = data_dir() / "results" / f"{run_id}.json"
    partial_path = data_dir() / "results" / f"{run_id}.partial.json"

    if rc == 3:
        print(f"⏱️  硬超时,沙箱保留。partial:{partial_path}")
        return 1
    if rc != 0:
        print(f"❌ 执行器异常(exit {rc},沙箱保留):{err or out}")
        return 1

    try:
        env = json.loads(result_path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as e:
        print(f"❌ 结果信封读取失败(沙箱保留):{e}")
        return 1

    summary = summarize_result(env)
    print(f"→ 信封 ok={summary['ok']} counts={json.dumps(summary['counts'], ensure_ascii=False)}")
    for fs in summary["failed_steps"]:
        print(f"  ✗ step {fs['index']} {fs['op']}:{fs['error']}")
    for shot in summary["screenshots"]:
        print(f"  📸 失败截图:{data_dir() / shot}")

    template_path: Path | None = None
    if summary["discover"]:
        disc = summary["discover"]
        matrix_c = disc.get("counts", {})
        print(
            f"→ 候选矩阵:{matrix_c.get('links', 0)} 候选 / "
            f"{matrix_c.get('pages', 0)} 页成功 / {matrix_c.get('attachments', 0)} 附件"
        )
        for c in disc.get("candidates", []):
            marks = "/".join(c.get("matched_keywords", []))
            print(f"  [{'✓' if c.get('ok') else '✗'}] {c.get('title','(无标题)')[:50]}")
            print(f"      {c.get('page_url','')[:90]}  ({marks})")
            for a in c.get("attachments", []):
                print(f"      📎 {a.get('name')}")
        for pe in disc.get("page_errors", []):
            print(f"  ⚠️  页面失败:{pe.get('page_url','')[:70]} "
                  f"{pe.get('error',{}).get('code')}")

        template = build_download_template(task, disc)
        if template["steps"][1]["items"]:
            template_path = staged.with_name(f"{run_id}.download-template.json")
            template_path.write_text(
                json.dumps(template, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            print(f"→ 下载模板(勾选 selected 后二跑):{template_path}")
        else:
            print("ℹ️  未发现任何附件,无需生成下载模板。")

    if summary["download"]:
        dl = summary["download"]
        print(f"→ 下载:尝试 {dl.get('attempted',0)} / 成功 {dl.get('succeeded',0)}"
              f" / 失败 {dl.get('failed',0)} / 跳过 {dl.get('skipped',0)}")
        for it in dl.get("items", []):
            if it.get("ok"):
                print(f"  ✓ {it.get('name')} ({it.get('bytes')}B)")
            else:
                print(f"  ✗ {it.get('name')}:{(it.get('error') or {}).get('code')}")

    import_report = None
    if import_after_download:
        import_report = import_downloads(
            task, env, actor=actor, origin_map=origin_map,
        )
        print(
            f"→ 登记:入队 {import_report['imported']} / 重复 {import_report['duplicate']}"
            f" / 超限 {import_report['too_large']} / 失败 {import_report['error']}"
        )
        for it in import_report["items"]:
            if it.get("item_id"):
                print(f"  ✓ {it['name']} → {it['item_id']} (pending)")
            else:
                print(f"  ✗ {it['name']}:{it.get('status')} {it.get('message','')[:80]}")

    # 生命周期:本次 --start 起的默认关掉(--keep 保留);--stop 即使复用也关
    should_stop = stop or (started_here and not keep)
    if should_stop and sandbox_state() != "stopped":
        try:
            mode = stop_sandbox()
            print(f"→ 沙箱已关闭({mode})")
        except Exception as e:
            print(f"⚠️  沙箱关闭失败,请手动处理:{e}")

    # 与 cmd_fetch/cmd_import 约定一致:重复/超限/入库失败都算非全绿(退出码 2)
    import_ok = (
        import_report is None
        or all(import_report[k] == 0
               for k in ("duplicate", "too_large", "error"))
    )
    everything_ok = summary["ok"] and not summary["failed_steps"] and import_ok
    return 0 if everything_ok else 2
