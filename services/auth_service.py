"""认证服务。

多用户 v1 的认证核心:注册 / 登录 / 登出 / 改密 / require_login。

设计约束(与 `docs/v1-multiuser-implementation-plan.md` 一致)
----------------------------------------------------------
1. **admin 只是普通用户**:全库禁用 `if user_id == 1` / `if username == "admin"`。
   顶部常量 ``ADMIN_IS_JUST_A_USER = True`` 用于 grep 自检。
2. **用户名/密码错误合并提示**:登录失败一律 "用户名或密码错误"(Q14),
   避免用户名枚举。
3. **未认证事件不进 user_id 字段**:``login_fail`` 的 user_id 为 NULL,
   ``attempted_username`` 只进 ``input_json``(memory 防漏约定 5)。
4. **``_log_auth_event`` extra 白名单**:只允许
   ``{attempted_username, failure_reason, source}``(Q17.3)。
5. **密码算法**:argon2id(OWASP 2024 推荐),``PasswordHasher`` 默认参数即可。

对外 API(其它模块只应该用这里导出的):
- ``USERNAME_RE``:用户名正则
- ``validate_password_strength(password)``
- ``hash_password`` / ``verify_password``
- ``register(username, password) -> {"id", "username"}``
- ``login(username, password) -> {"id", "username"}``
- ``logout()``
- ``require_login()``:Streamlit 页面顶部守卫,未登录静默 switch_page
- ``current_user() -> {"id", "username"} | None``
- ``change_password(user_id, old_pw, new_pw)``
"""

from __future__ import annotations

import logging
import re
import sqlite3
from typing import Any

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError

from services import log_service
from services.profile_service import _ensure_profile_row
from storage.db import get_connection

logger = logging.getLogger(__name__)


# ============================================================
# 硬规则常量:grep "ADMIN_IS_JUST_A_USER" 可以快速审计
# 全库禁止 if user_id == 1 / if username == "admin"
# ============================================================
ADMIN_IS_JUST_A_USER = True

# 用户名:中文/英文/数字/下划线,2-20 字符,区分大小写(E12)
USERNAME_RE = re.compile(r"^[\w一-龥]{2,20}$")

# operation_logs.input_json 里允许的 auth 事件字段白名单(Q17.3)
_AUTH_EXTRA_WHITELIST = frozenset({"attempted_username", "failure_reason", "source"})

# 通用错误消息:登录失败合并,防用户名枚举(Q14)
_LOGIN_GENERIC_ERROR = "用户名或密码错误"

# session_state key
_SESSION_USER_ID = "user_id"
_SESSION_USERNAME = "username"

# argon2id 密码哈希器,默认参数符合 OWASP 2024 推荐
_hasher = PasswordHasher()


# ============================================================
# 密码 / 用户名 校验
# ============================================================


def validate_password_strength(password: str) -> None:
    """校验密码强度,不合规抛 ``ValueError`` 并附带原因(Q18.4)。

    规则:
    - 长度 >= 8
    - 至少包含 1 个字母 + 1 个数字(不允许纯数字或纯字母)
    """
    if not isinstance(password, str) or len(password) < 8:
        raise ValueError("密码长度至少 8 位")
    has_alpha = any(c.isalpha() for c in password)
    has_digit = any(c.isdigit() for c in password)
    if not has_alpha:
        raise ValueError("密码不能全是数字,至少包含 1 个字母")
    if not has_digit:
        raise ValueError("密码不能全是字母,至少包含 1 个数字")


def _validate_username(username: str) -> None:
    if not isinstance(username, str) or not USERNAME_RE.match(username):
        raise ValueError("用户名需 2-20 位,支持中文/英文/数字/下划线")


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except VerifyMismatchError:
        return False
    except Exception as exc:  # noqa: BLE001
        # hash 损坏 / 算法参数变化等,视作校验失败(fail-close)
        logger.debug("verify_password unexpected error: %s", exc)
        return False


# ============================================================
# 注册 / 登录 / 登出 / 改密
# ============================================================


def register(username: str, password: str) -> dict[str, Any]:
    """注册新用户,返回 ``{"id", "username"}``。

    冲突时抛 ``ValueError("用户名已被占用")``(Q14 明确要求区分,注册页可以显示)。
    """
    _validate_username(username)
    validate_password_strength(password)
    password_hash = hash_password(password)

    try:
        with get_connection() as conn:
            cursor = conn.execute(
                "INSERT INTO users (username, password_hash) VALUES (?, ?)",
                (username, password_hash),
            )
            new_id = int(cursor.lastrowid)
    except sqlite3.IntegrityError as exc:
        # UNIQUE(username) 冲突
        _log_auth_event(
            "register_fail",
            user_id=None,
            extra={"attempted_username": username, "failure_reason": "username_taken"},
        )
        raise ValueError("用户名已被占用") from exc

    _ensure_profile_row(new_id)
    _log_auth_event("register_success", user_id=new_id)
    return {"id": new_id, "username": username}


def login(username: str, password: str) -> dict[str, Any]:
    """登录,返回 ``{"id", "username"}``。

    用户名不存在或密码错误一律抛 ``ValueError("用户名或密码错误")``(Q14)。
    失败时写 ``login_fail`` 日志(user_id=NULL,attempted_username 进 input_json)。
    """
    if not isinstance(username, str) or not username:
        _log_auth_event(
            "login_fail",
            user_id=None,
            extra={"attempted_username": username or "", "failure_reason": "empty_username"},
        )
        raise ValueError(_LOGIN_GENERIC_ERROR)

    with get_connection() as conn:
        row = conn.execute(
            "SELECT id, username, password_hash FROM users WHERE username = ?",
            (username,),
        ).fetchone()

    if row is None:
        _log_auth_event(
            "login_fail",
            user_id=None,
            extra={"attempted_username": username, "failure_reason": "user_not_found"},
        )
        raise ValueError(_LOGIN_GENERIC_ERROR)

    if not verify_password(row["password_hash"], password):
        _log_auth_event(
            "login_fail",
            user_id=None,
            extra={"attempted_username": username, "failure_reason": "wrong_password"},
        )
        raise ValueError(_LOGIN_GENERIC_ERROR)

    user_id = int(row["id"])
    _log_auth_event("login_success", user_id=user_id)
    _set_session(user_id, row["username"])
    return {"id": user_id, "username": row["username"]}


def logout() -> None:
    """清空整个 session_state 并写 logout 日志。

    必须整表清空而不是只删身份 key:AI 助手等页面会在 session_state 里存
    ``chat_thread_id`` / ``chat_messages``,而 Agent 的 checkpointer 是进程级
    全局单例(按 thread_id 索引)。若只删 user_id/username,同一浏览器会话内
    用户 A 登出、用户 B 登录后会复用 A 的 chat_thread_id,从而在 Agent 记忆层
    发生跨用户泄漏。整表清空后,下个用户必然拿到全新的 thread_id。
    """
    user = current_user()
    if user:
        _log_auth_event("logout", user_id=user["id"])
    _clear_session()


def change_password(user_id: int, old_password: str, new_password: str) -> None:
    """改密。

    - 校验旧密码(错 → ``ValueError("原密码不正确")``)
    - 校验新密码强度
    - 新密码不得与旧密码相同(Q18.5)
    - 写 ``password_change`` 日志
    """
    with get_connection() as conn:
        row = conn.execute(
            "SELECT password_hash FROM users WHERE id = ?", (user_id,)
        ).fetchone()
    if row is None:
        raise ValueError("用户不存在")

    if not verify_password(row["password_hash"], old_password):
        _log_auth_event(
            "password_change_fail",
            user_id=user_id,
            extra={"failure_reason": "wrong_old_password"},
        )
        raise ValueError("原密码不正确")

    validate_password_strength(new_password)

    if verify_password(row["password_hash"], new_password):
        raise ValueError("新密码不能与原密码相同")

    new_hash = hash_password(new_password)
    with get_connection() as conn:
        conn.execute(
            "UPDATE users SET password_hash = ? WHERE id = ?", (new_hash, user_id)
        )
    _log_auth_event("password_change", user_id=user_id)


# ============================================================
# Streamlit session 集成
# ============================================================


def current_user() -> dict[str, Any] | None:
    """从 session_state 读取当前登录用户;未登录返回 None。

    读 session_state 的动作放在函数里而不是模块级,方便非 Streamlit 环境
    (纯 pytest / CLI 迁移脚本)按需 mock 或跳过。
    """
    try:
        import streamlit as st
    except ImportError:
        return None

    user_id = st.session_state.get(_SESSION_USER_ID)
    username = st.session_state.get(_SESSION_USERNAME)
    if user_id is None or username is None:
        return None
    return {"id": int(user_id), "username": str(username)}


def require_login() -> None:
    """页面顶部守卫:未登录静默 ``st.switch_page("pages/0_登录.py")``(Q14)。

    "静默"指不显示 error 提示,直接跳,不打扰使用体验;登录页会给出反馈。
    """
    if current_user() is not None:
        return
    try:
        import streamlit as st
    except ImportError:
        # 非 Streamlit 环境(如 pytest 直接 import)——抛异常,让 caller 知道
        raise RuntimeError("require_login called outside Streamlit runtime")
    st.switch_page("pages/0_登录.py")


def _set_session(user_id: int, username: str) -> None:
    try:
        import streamlit as st
    except ImportError:
        return
    st.session_state[_SESSION_USER_ID] = int(user_id)
    st.session_state[_SESSION_USERNAME] = str(username)


def _clear_session() -> None:
    """清空 Streamlit session_state(整表,不只是身份 key)。

    见 ``logout()`` 的说明:必须连带清掉 chat_thread_id 等业务状态,
    防止下一个登录用户复用前一个用户的会话/Agent 记忆。
    """
    try:
        import streamlit as st
    except ImportError:
        return
    st.session_state.clear()


# ============================================================
# 日志辅助
# ============================================================


def _log_auth_event(
    action: str,
    user_id: int | None = None,
    extra: dict[str, Any] | None = None,
) -> None:
    """写一条 ``log_type='auth'`` 日志。

    ``extra`` 会被白名单过滤,只保留 ``attempted_username``/``failure_reason``/``source``
    (Q17.3)。这防止无意间把密码之类的敏感字段带进日志。
    """
    filtered: dict[str, Any] = {}
    if extra:
        for key, value in extra.items():
            if key in _AUTH_EXTRA_WHITELIST:
                filtered[key] = value

    log_service.log(
        log_type="auth",
        source="auth_service",
        summary=action,
        input_json=filtered or None,
        user_id=user_id,
    )
