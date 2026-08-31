"""计划生成任务面板:页面顶部拦截 + 轮询进度 + 待确认。

用法(在计划页面顶部、表单之前)::

    from ui.plan_task_panel import render_task_panel

    if render_task_panel(user_id, "comprehensive", "🎯 计划"):
        st.stop()  # 有进行中/待确认任务,不显示表单

返回 True 表示已渲染任务面板(页面应停止继续渲染表单);
返回 False 表示无活跃任务,页面正常显示生成表单。

三种状态:
- pending/running:轮询进度条,用 st.fragment(run_every) 自动刷新。
- succeeded(待确认):展示结果 + 确认/放弃按钮。
- failed:展示错误 + 放弃(重新生成)按钮。
"""

from __future__ import annotations

import streamlit as st

from services.plan_task_service import (
    confirm_task,
    discard_task,
    get_active_task,
    get_task,
    sweep_stale_tasks,
)

_POLL_INTERVAL_SEC = 2


# 每个 Streamlit server 进程只清理一次僵尸任务(用户可能直接打开某个计划页,
# 不经过首页 app.py,所以放在这个所有计划页都会 import 的模块里)。
@st.cache_resource
def _sweep_on_startup() -> int:
    return sweep_stale_tasks(timeout_minutes=30)


_sweep_on_startup()


def render_task_panel(user_id: int, plan_type: str, label: str) -> bool:
    """若该 plan_type 有活跃任务则渲染面板并返回 True。"""
    task = get_active_task(user_id, plan_type)
    if task is None:
        return False

    status = task["status"]
    st.divider()

    if status in ("pending", "running"):
        _render_running(task, plan_type, label)
        return True

    if status == "succeeded":
        _render_pending_confirmation(user_id, task, label)
        return True

    if status == "failed":
        _render_failed(user_id, task)
        return True

    return False


# ============================================================
# 进行中:轮询进度
# ============================================================

def _render_running(task: dict, plan_type: str, label: str) -> None:
    st.markdown(f"## ⏳ {label}正在生成")
    st.caption("任务在后台执行,你可以离开本页面,稍后回来查看结果。")

    pct = int(task.get("progress_pct") or 0)
    message = task.get("progress_message") or "准备中..."
    st.progress(min(max(pct, 0), 100))
    st.write(f"**{message}**")

    # 用 fragment 定时轮询;任务终结(succeeded/failed)时整页 rerun 切换面板。
    @st.fragment(run_every=_POLL_INTERVAL_SEC)
    def _poll() -> None:
        latest = get_task(task["id"], task["user_id"])
        if latest is None:
            st.rerun(scope="app")
            return
        if latest["status"] in ("succeeded", "failed", "confirmed", "discarded"):
            st.rerun(scope="app")

    _poll()


# ============================================================
# 待确认
# ============================================================

def _render_pending_confirmation(user_id: int, task: dict, label: str) -> None:
    result = task.get("result") or {}
    items = result.get("items") or []
    cross_links = result.get("cross_links") or []
    failures = result.get("failures") or []

    st.markdown(f"## ✅ {label}已生成,请确认")
    st.info("确认后才会保存到你的计划列表;放弃则本次结果不保存。")

    if failures:
        st.warning(
            "以下领域生成失败,未包含在本次结果中:"
            + "; ".join(f"{f['domain']}({f['reason']})" for f in failures)
        )

    if cross_links:
        st.success("**🔗 跨领域关联**")
        for link in cross_links:
            st.markdown(f"- **{link['domains']}**: {link['message']}")

    for item in items:
        with st.container(border=True):
            st.markdown(f"### {item.get('label','')}: {item.get('title','')}")
            plan_text = item.get("plan_text")
            if plan_text:
                st.markdown(plan_text)
            safety = item.get("safety_notes")
            if safety:
                st.warning(safety)
            plan_json = item.get("plan_json")
            if plan_json:
                with st.expander("查看结构化数据 (JSON)"):
                    st.json(plan_json)

    col1, col2 = st.columns(2)
    with col1:
        if st.button("✅ 确认保存", type="primary", key=f"confirm_{task['id']}"):
            try:
                confirm_task(user_id, task["id"])
                st.success("已保存到你的计划列表。")
                st.rerun()
            except Exception as exc:  # noqa: BLE001
                st.error(f"保存失败: {exc}")
    with col2:
        if st.button("🗑️ 放弃", key=f"discard_{task['id']}"):
            discard_task(user_id, task["id"])
            st.rerun()


# ============================================================
# 失败
# ============================================================

def _render_failed(user_id: int, task: dict) -> None:
    st.markdown("## ❌ 生成失败")
    error = task.get("error_message") or "未知错误"
    st.error(error)
    st.caption("放弃后可重新填写表单再次生成。")
    if st.button("🗑️ 放弃并重新生成", key=f"discard_failed_{task['id']}"):
        discard_task(user_id, task["id"])
        st.rerun()
