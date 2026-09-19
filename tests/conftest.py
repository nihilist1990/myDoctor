"""pytest 共享 fixture。

所有测试基于 FEATURE_LIST.md 中的功能描述，不依赖代码实现细节。
"""

import os

# 测试绝不向 LangSmith 上报 trace。必须在 import 任何 langchain 模块之前设置:
# .env 里 LANGCHAIN_TRACING_V2=true 时,弱网/被墙下 trace 后台上报会把整条
# LangChain 调用链挂死(chroma HttpClient 冒烟测试实测 add_texts 永久挂起)。
# config.settings 的 load_dotenv() 默认不覆盖已存在的 env,这里硬写不会被反压。
os.environ["LANGCHAIN_TRACING_V2"] = "false"
os.environ["LANGCHAIN_DISABLED"] = "true"

import json
from pathlib import Path
from typing import Callable

import pytest
from streamlit.testing.v1 import AppTest


PROJECT_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def isolated_ui_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """为每个 Streamlit UI 测试创建独立数据库并关闭外部检索。"""
    from config import settings
    from services import diet_service
    from storage import db

    test_db_path = tmp_path / "mydoctor-ui-test.db"
    monkeypatch.setattr(db, "DB_PATH", test_db_path)
    monkeypatch.setattr(settings, "is_embedding_available", lambda: False)
    monkeypatch.setattr(diet_service, "is_embedding_available", lambda: False)
    db.init_db()
    return test_db_path


@pytest.fixture
def logged_in_user(isolated_ui_environment: Path) -> dict:
    """在隔离数据库里注册一个真实用户,返回 ``{"id", "username"}``(Q20-A)。

    走真实的 ``auth_service.register``,不 mock:
    - 业务表都有 ``FOREIGN KEY(user_id) REFERENCES users(id)``,uid 必须真存在;
    - 顺带覆盖到 ``_ensure_profile_row``,保证 ``user_profiles`` 有对应行。
    """
    from services import auth_service

    return auth_service.register("alice", "Test1234")


@pytest.fixture
def page_test_factory(
    isolated_ui_environment: Path,
    logged_in_user: dict,
) -> Callable[[str | Path], AppTest]:
    """返回创建**已登录态** AppTest 的工厂函数(Q20-A)。

    构造 AppTest 后立刻写入 ``session_state``,这样页面顶部的
    ``auth_service.require_login()`` 会直接放行,不触发 ``switch_page``。

    不走"环境变量绕过 require_login"那条路:避免"测试模式"分支被误开到生产。
    需要测未登录行为的用例请用 ``anonymous_page_test_factory``。
    """

    def _build(relative_path: str | Path) -> AppTest:
        script_path = PROJECT_ROOT / relative_path
        app = AppTest.from_file(script_path, default_timeout=30)
        app.session_state["user_id"] = logged_in_user["id"]
        app.session_state["username"] = logged_in_user["username"]
        return app

    return _build


@pytest.fixture
def anonymous_page_test_factory(
    isolated_ui_environment: Path,
) -> Callable[[str | Path], AppTest]:
    """未登录态的 AppTest 工厂,用于测 ``require_login`` 的跳转行为。"""

    def _build(relative_path: str | Path) -> AppTest:
        script_path = PROJECT_ROOT / relative_path
        return AppTest.from_file(script_path, default_timeout=30)

    return _build


@pytest.fixture
def rehab_protocols() -> list[dict]:
    path = Path("data/knowledge_sources/rehab/protocol_library.json")
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture
def rehab_exercises() -> list[dict]:
    path = Path("data/knowledge_sources/rehab/exercise_library.json")
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture
def posture_protocols() -> list[dict]:
    path = Path("data/knowledge_sources/posture/protocol_library.json")
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture
def posture_exercises() -> list[dict]:
    path = Path("data/knowledge_sources/posture/exercise_library.json")
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture
def food_csv() -> list[dict]:
    import csv

    path = Path("data/knowledge_sources/food_composition_sample.csv")
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))