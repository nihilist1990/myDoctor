"""通用 UI 进度渲染器。

三个页面(康复/体态/饮食)的计划生成流程都提供了 generate_plan_stream() generator,
产出统一格式的事件:
- ("step_start", key, pct, message)
- ("step_done",  key, pct, message, duration_sec)
- ("step_error", key, pct, message, reason)
- ("done",       result_dict)

本模块把它们渲染成 Streamlit 的 st.status + st.progress 组合,
用户可以看到每一步的实时状态和耗时,不再是一个盲目转圈的 spinner。
"""

from __future__ import annotations

import json
from typing import Any, Iterable

import streamlit as st


def render_plan_progress(
    events: Iterable[tuple],
    running_label: str = "AI 正在生成计划...",
    completed_label: str = "生成完成",
) -> dict[str, Any]:
    """消费 generate_plan_stream() 事件流,同时渲染进度条与步骤列表。

    参数
    ----
    events: 一个 iterable,每个元素是 (event_type, ...) 元组,
            对应 service 层的 generator 输出。
    running_label: st.status 顶部在运行阶段展示的标题。
    completed_label: 全部完成时展示的标题。

    返回
    ----
    最终 done 事件的 payload dict。若流未产出 done,返回 {"ok": False,
    "reason": "生成流程未返回结果"}。

    设计取舍
    ----
    - 使用 st.progress 显式展示"已完成的百分比";
    - 步骤明细走 st.status 的 write(),折叠式,不打扰主页面;
    - 不做假进度动画:LLM 生成步在实际返回前进度会停在该步开始时的百分比。
    """
    progress_bar = st.progress(0)
    final: dict[str, Any] | None = None
    had_error = False

    with st.status(running_label, expanded=True) as status:
        for event in events:
            if not event:
                continue
            etype = event[0]
            if etype == "step_start":
                _, _key, pct, message = event
                progress_bar.progress(int(pct))
                status.write(f"⏳ {message}...")
            elif etype == "step_done":
                _, _key, pct, message, duration = event
                progress_bar.progress(int(pct))
                status.write(f"✅ {message} · 耗时 {duration:.1f}s")
            elif etype == "step_error":
                _, _key, pct, message, reason = event
                progress_bar.progress(int(pct))
                status.write(f"❌ {message}:{reason}")
                had_error = True
            elif etype == "done":
                final = event[1] if len(event) > 1 else {}

        if had_error:
            status.update(label="生成中断", state="error")
        else:
            progress_bar.progress(100)
            status.update(label=completed_label, state="complete", expanded=False)

    return final or {"ok": False, "reason": "生成流程未返回结果"}


def render_recent_logs(log_type: str, limit: int = 5) -> None:
    """在页面底部展示最近的操作日志展开区。

    参数:
    - log_type: 筛选的日志类型，例如 plan_rehab_generate
    - limit: 显示条数

    多用户约定:从 ``st.session_state["user_id"]`` 拿当前 uid,只显示
    本人相关的日志(与 12_操作日志.py 一致的 Q11 规则)。
    未登录状态直接跳过渲染。
    """
    from services.log_service import list_logs

    user_id = st.session_state.get("user_id")
    if user_id is None:
        return

    logs = list_logs(int(user_id), limit=limit, log_type=log_type)
    if not logs:
        return

    with st.expander(f"📋 最近操作记录 ({len(logs)} 条)"):
        st.caption("最近的操作日志，详细记录请查看“操作日志”页面。")
        for log_entry in logs:
            log_id = log_entry["id"]
            status = log_entry.get("status", "")
            summary = log_entry.get("summary", "")
            duration_ms = log_entry.get("duration_ms")
            created_at = log_entry.get("created_at", "")

            status_emoji = {"success": "✅", "failed": "❌", "running": "⏳"}.get(status, "❓")
            duration_str = f"⏱ {duration_ms/1000:.1f}s" if duration_ms else ""

            st.markdown(
                f"**#{log_id}** {status_emoji} {summary} · "
                f"{duration_str} · {created_at}"
            )

            if log_entry.get("error_message"):
                st.error(log_entry["error_message"])

            if log_entry.get("input_json") or log_entry.get("output_json"):
                show_detail = st.checkbox("显示详情", key=f"log_detail_{log_type}_{log_id}")
                if show_detail:
                    if log_entry.get("input_json"):
                        st.markdown("**输入**")
                        try:
                            st.json(json.loads(log_entry["input_json"]))
                        except (json.JSONDecodeError, TypeError):
                            st.code(log_entry["input_json"])
                    if log_entry.get("output_json"):
                        st.markdown("**输出**")
                        try:
                            st.json(json.loads(log_entry["output_json"]))
                        except (json.JSONDecodeError, TypeError):
                            st.code(log_entry["output_json"])
            st.divider()
