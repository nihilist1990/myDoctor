"""pytest 共享 fixture。

所有测试基于 FEATURE_LIST.md 中的功能描述，不依赖代码实现细节。
"""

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
def page_test_factory(
    isolated_ui_environment: Path,
) -> Callable[[str | Path], AppTest]:
    """返回使用统一超时时间创建 AppTest 的工厂函数。"""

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