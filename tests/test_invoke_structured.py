"""agents.llm.invoke_structured 的单元测试。

覆盖点:
- 正常返回时透传结果
- 返回 None 时抛 StructuredOutputEmptyError
- 底层异常(超时/鉴权失败)原样抛出,不被吞掉
"""

from __future__ import annotations

import pytest

from agents.llm import StructuredOutputEmptyError, invoke_structured


class _FakeChain:
    """最小的 chain stub,只需要能被 chain.invoke(context) 调用。"""

    def __init__(self, return_value=None, *, raise_exc: Exception | None = None) -> None:
        self._return_value = return_value
        self._raise_exc = raise_exc
        self.calls: list = []

    def invoke(self, context):
        self.calls.append(context)
        if self._raise_exc is not None:
            raise self._raise_exc
        return self._return_value


class TestInvokeStructured:
    def test_passes_through_valid_result(self) -> None:
        chain = _FakeChain(return_value={"category": "qa"})
        result = invoke_structured(chain, {"input": "hi"}, output_name="意图分类")
        assert result == {"category": "qa"}
        assert chain.calls == [{"input": "hi"}]

    def test_raises_when_structured_output_is_none(self) -> None:
        chain = _FakeChain(return_value=None)
        with pytest.raises(StructuredOutputEmptyError) as exc_info:
            invoke_structured(chain, {"input": "hi"}, output_name="康复计划")
        # 错误消息应包含 output_name,便于用户定位是哪一类生成失败
        assert "康复计划" in str(exc_info.value)

    def test_propagates_underlying_exception(self) -> None:
        chain = _FakeChain(raise_exc=TimeoutError("read timeout"))
        with pytest.raises(TimeoutError):
            invoke_structured(chain, {}, output_name="医疗摘要")

    def test_structured_output_empty_error_is_runtime_error(self) -> None:
        """StructuredOutputEmptyError 是 RuntimeError 子类,方便旧代码 except RuntimeError。"""
        assert issubclass(StructuredOutputEmptyError, RuntimeError)
