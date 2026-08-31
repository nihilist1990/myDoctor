"""Streamlit 页面烟雾测试。

使用 Streamlit 官方 AppTest 在 Python 进程内加载页面，不启动浏览器。
所有测试使用临时 SQLite 数据库，并避免调用真实 LLM / Embedding 服务。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

import pytest
from streamlit.testing.v1 import AppTest


PROJECT_ROOT = Path(__file__).resolve().parents[1]


PAGE_FILES = sorted(
    path.relative_to(PROJECT_ROOT)
    for path in (PROJECT_ROOT / "pages").glob("*.py")
)

# 登录页在**已登录**态下会 st.switch_page("pages/1_首页.py") 把用户送走。
# AppTest 单文件加载时解析不到兄弟页面(它只认 main script 所在目录),
# 所以这个跳转会抛 StreamlitAPIException——是 AppTest 的限制,不是页面 bug。
# 登录页改用 anonymous_page_test_factory 单独测(见下方 test_login_page_*)。
LOGGED_IN_SWEEP_FILES = [p for p in PAGE_FILES if p.name != "0_登录.py"]


def _assert_no_exception(app: AppTest, page_name: str) -> None:
    """给 AppTest 的异常断言补充页面名，失败时更容易定位。"""
    assert len(app.exception) == 0, f"{page_name} 页面加载异常: {app.exception}"


def _find_widget(widgets: Any, label: str) -> Any:
    """按标签查找控件，避免测试依赖控件在页面中的固定序号。"""
    for widget in widgets:
        if getattr(widget, "label", None) == label:
            return widget
    available = [getattr(widget, "label", "") for widget in widgets]
    raise AssertionError(f"没有找到控件 {label!r}，当前控件: {available}")


def _all_text(elements: Any) -> list[str]:
    """提取一类 Streamlit 元素的可见文本。"""
    return [str(getattr(element, "value", "")) for element in elements]


@pytest.mark.parametrize("script_path", [Path("app.py"), *LOGGED_IN_SWEEP_FILES])
def test_every_streamlit_page_loads_without_exception(
    page_test_factory: Callable[[str | Path], AppTest],
    script_path: Path,
) -> None:
    """主入口和 pages 目录中的每个页面都应能独立加载。"""
    app = page_test_factory(script_path).run()

    _assert_no_exception(app, str(script_path))
    assert len(app.title) >= 1, f"{script_path} 缺少页面标题"


def test_main_app_shows_product_name_and_medical_warning(
    page_test_factory: Callable[[str | Path], AppTest],
) -> None:
    app = page_test_factory("app.py").run()

    _assert_no_exception(app, "app.py")
    assert app.title[0].value == "🩺 MyDoctor AI"
    assert len(app.warning) >= 1


def _select_tab(app: AppTest, label: str) -> None:
    """确认页面中存在指定标签的 st.tab。

    Streamlit 1.45 起,AppTest 里的 Tab 对象不再提供 ``select()``;
    而且所有 tab 内的控件在 ``app.run()`` 后都会被渲染并挂到
    ``app.<widget_type>`` 上,无需"激活" tab 即可交互。这里保留对 tab
    标签的断言,以免页面改名后测试"测了个寂寞"。
    """
    available = [getattr(t, "label", "") for t in getattr(app, "tabs", [])]
    assert label in available, f"没有找到标签页 {label!r},当前: {available}"


def test_profile_form_can_save_to_isolated_database(
    page_test_factory: Callable[[str | Path], AppTest],
    logged_in_user: dict,
) -> None:
    """填写档案并提交，验证 UI 提示和临时数据库中的实际结果。"""
    app = page_test_factory("pages/3_我的健康.py").run()
    _assert_no_exception(app, "我的健康")
    _select_tab(app, "📋 健康档案")

    _find_widget(app.text_input, "姓名/昵称").set_value("UI 测试用户")
    _find_widget(app.number_input, "年龄").set_value(30)
    _find_widget(app.selectbox, "性别").select("其他/不便透露")
    _find_widget(app.button, "保存档案").click()
    app.run()

    _assert_no_exception(app, "我的健康-保存")
    assert "健康档案已保存。" in _all_text(app.success)

    from services.profile_service import get_profile

    profile = get_profile(logged_in_user["id"])
    assert profile["name"] == "UI 测试用户"
    assert profile["age"] == 30
    assert profile["gender"] == "其他/不便透露"


def test_plan_generator_submits_comprehensive_task(
    page_test_factory: Callable[[str | Path], AppTest],
    monkeypatch: pytest.MonkeyPatch,
    logged_in_user: dict,
) -> None:
    """在统一'生成计划'页勾选领域并提交后,应创建 comprehensive 后台任务。

    页面 submit_task → 后台线程跑 plan_orchestrator → 待确认面板。
    测试把后台线程换成同步执行,并 patch 编排器为假结果,不调真实 LLM。
    """
    from services import plan_orchestrator, plan_task_service

    def fake_orchestrator_stream(*args, **kwargs):
        yield ("step_start", "enrich", 5, "收集线索")
        yield ("step_done", "enrich", 10, "完成", 0.0)
        yield ("domain_start", "fitness", 20, "健身...")
        yield (
            "domain_done",
            "fitness",
            25,
            "完成",
            {
                "ok": True,
                "plan_text": "## UI 自动化测试计划\n每周进行低强度训练。",
                "safety_notes": "如有疼痛请立即停止。",
                "plan_json": {"goal": "减脂", "days": []},
            },
        )
        yield (
            "done",
            {
                "ok": True,
                "results": {
                    "fitness": {
                        "ok": True,
                        "plan_text": "## UI 自动化测试计划\n每周进行低强度训练。",
                        "safety_notes": "如有疼痛请立即停止。",
                        "plan_json": {"goal": "减脂", "days": []},
                    }
                },
                "cross_links": [],
            },
        )

    monkeypatch.setattr(
        plan_orchestrator, "generate_plan_stream", fake_orchestrator_stream
    )

    def _synchronous_start(task_id: int) -> None:
        from storage.db import get_connection
        with get_connection() as conn:
            conn.execute(
                "UPDATE plan_tasks SET status='running', "
                "updated_at=CURRENT_TIMESTAMP WHERE id=?",
                (task_id,),
            )
        plan_task_service._running_task_ids.add(task_id)
        plan_task_service._run_worker_safe(task_id)

    monkeypatch.setattr(plan_task_service, "start_task", _synchronous_start)

    app = page_test_factory("pages/4_生成计划.py").run()
    _assert_no_exception(app, "生成计划")

    # 默认 rehab+diet 勾选,额外勾上健身;填场景后提交
    for cb in app.checkbox:
        if getattr(cb, "label", "") == "🏃 健身计划":
            cb.check()
    _find_widget(app.button, "🚀 生成计划").click()
    app.run()
    app.run()  # st.rerun 后再次执行,应渲染待确认面板

    _assert_no_exception(app, "生成计划-提交")

    task = plan_task_service.get_active_task(logged_in_user["id"], "comprehensive")
    assert task is not None and task["status"] == "succeeded"
    assert any("UI 自动化测试计划" in text for text in _all_text(app.markdown))
    button_labels = [getattr(b, "label", "") for b in app.button]
    assert any("确认保存" in label for label in button_labels), button_labels


def test_medical_record_form_rejects_empty_required_fields(
    page_test_factory: Callable[[str | Path], AppTest],
) -> None:
    """空表单应在页面内提示错误，而不是进入 AI 解析。"""
    app = page_test_factory("pages/3_我的健康.py").run()
    _assert_no_exception(app, "我的健康")
    _select_tab(app, "🗂️ 医疗记录")

    _find_widget(app.button, "解析并保存").click()
    app.run()

    _assert_no_exception(app, "医疗记录-空表单")
    assert "请填写标题。" in _all_text(app.error)


def test_data_deletion_requires_delete_confirmation(
    page_test_factory: Callable[[str | Path], AppTest],
) -> None:
    """危险删除按钮只在输入精确确认文本 DELETE 后才出现。"""
    app = page_test_factory("pages/8_数据管理.py").run()
    _assert_no_exception(app, "数据管理")

    button_labels = [button.label for button in app.button]
    assert "永久清空全部用户数据" not in button_labels

    confirmation = next(
        widget
        for widget in app.text_input
        if getattr(widget, "key", None) == "confirm_clear_all"
    )
    confirmation.set_value("DELETE")
    app.run()

    _assert_no_exception(app, "数据管理-删除确认")
    button_labels = [button.label for button in app.button]
    assert "永久清空全部用户数据" in button_labels


def test_rehab_page_renders_history_with_saved_plan(
    page_test_factory: Callable[[str | Path], AppTest],
    logged_in_user: dict,
) -> None:
    """预先写入一个带 weekly_schedule 的历史康复计划,验证历史区无 expander 嵌套。"""
    from services.rehab_service import save_plan

    save_plan(
        logged_in_user["id"],
        target_condition="右膝半月板修复术后",
        phase="subacute",
        plan_text="## 第 4 周方案\n每日执行低强度膝关节活动。",
        safety_notes="出现红色信号立即停止并就医。",
        plan_json={
            "weekly_schedule": [
                {
                    "day": "day_1",
                    "focus": "关节活动度",
                    "planned_exercises": [
                        {
                            "exercise_id": "knee-rom-01",
                            "name": "膝关节被动屈伸",
                            "sets_or_duration": "3 组 x 10 次",
                            "description": "缓慢屈伸,不超过舒适范围。",
                            "pain_threshold": "疼痛评分不超过 3/10",
                        }
                    ],
                    "monitoring": "关注肿胀与疼痛。",
                    "stop_conditions": ["剧痛", "关节交锁"],
                }
            ]
        },
    )

    app = page_test_factory("pages/5_我的计划.py").run()

    _assert_no_exception(app, "我的计划-历史")


def test_login_page_loads_for_anonymous_visitor(
    anonymous_page_test_factory: Callable[[str | Path], AppTest],
) -> None:
    """未登录访问登录页:正常渲染,不跳转、不报错。"""
    app = anonymous_page_test_factory("pages/0_登录.py").run()

    _assert_no_exception(app, "登录页-未登录")
    assert len(app.title) >= 1


def test_business_page_redirects_anonymous_visitor(
    anonymous_page_test_factory: Callable[[str | Path], AppTest],
) -> None:
    """未登录访问业务页:require_login 静默 switch_page 到登录页(Q14)。

    AppTest 解析不到兄弟页面,所以这里断言的是"确实尝试了跳转"——
    异常消息里点名登录页,就证明 require_login 拦住了未登录访问。
    反过来说,如果 guard 漏了,页面会继续跑到 st.session_state["user_id"]
    并抛 KeyError,消息里不会出现"0_登录"。
    """
    app = anonymous_page_test_factory("pages/1_首页.py").run()

    messages = " ".join(str(exc.message) for exc in app.exception)
    assert "0_登录" in messages, f"未登录访问首页没有触发跳转登录页: {messages}"
