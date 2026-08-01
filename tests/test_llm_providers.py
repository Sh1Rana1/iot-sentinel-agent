from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from app.config import Settings
from app.llm_providers import (
    DeepSeekChatProvider,
    OpenAIResponsesProvider,
    to_chat_completion_tools,
)
from app.tools import TOOL_DEFINITIONS


class FakeCompletions:
    def __init__(self, responses: list[Any]):
        self.responses = responses
        self.requests: list[dict[str, Any]] = []

    def create(self, **kwargs: Any) -> Any:
        self.requests.append(kwargs)
        return self.responses.pop(0)


class FakeResponses:
    def __init__(self, responses: list[Any]):
        self.responses = responses
        self.requests: list[dict[str, Any]] = []

    def create(self, **kwargs: Any) -> Any:
        self.requests.append(kwargs)
        return self.responses.pop(0)


def tool_call_response() -> Any:
    function = SimpleNamespace(
        name="get_device_status",
        arguments='{"device_id":"device_002"}',
    )
    tool_call = SimpleNamespace(id="call_001", function=function)
    message = SimpleNamespace(
        content=None,
        tool_calls=[tool_call],
        reasoning_content="需要先读取实时状态",
        model_extra={},
    )
    return SimpleNamespace(choices=[SimpleNamespace(message=message)])


def final_response() -> Any:
    message = SimpleNamespace(
        content='{"device_id":"device_002","severity":"critical","summary":"风扇异常"}',
        tool_calls=None,
        reasoning_content="根据工具结果完成诊断",
        model_extra={},
    )
    return SimpleNamespace(choices=[SimpleNamespace(message=message)])


def test_deepseek_provider_keeps_tool_history_and_reasoning_content() -> None:
    settings = Settings(
        _env_file=None,
        llm_provider="deepseek",
        deepseek_api_key="test-key",
        deepseek_model="deepseek-v4-flash",
        deepseek_thinking=True,
    )
    completions = FakeCompletions([tool_call_response(), final_response()])
    client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    provider = DeepSeekChatProvider(
        settings,
        system_prompt="system prompt",
        tools=TOOL_DEFINITIONS,
        client=client,
    )

    first = provider.invoke("诊断 device_002", [], {})
    assert first.tool_calls == [
        {
            "call_id": "call_001",
            "name": "get_device_status",
            "arguments": {"device_id": "device_002"},
        }
    ]
    assert first.state["messages"][-1]["reasoning_content"] == "需要先读取实时状态"

    second = provider.invoke(
        "诊断 device_002",
        [
            {
                "call_id": "call_001",
                "name": "get_device_status",
                "output": '{"ok":true}',
            }
        ],
        first.state,
    )
    assert second.final_text is not None
    second_messages = completions.requests[1]["messages"]
    assert second_messages[-2] == {
        "role": "tool",
        "tool_call_id": "call_001",
        "content": '{"ok":true}',
    }
    assert completions.requests[0]["extra_body"]["thinking"]["type"] == "enabled"
    assert completions.requests[0]["model"] == "deepseek-v4-flash"


def test_tool_definitions_are_converted_for_chat_completions() -> None:
    tools = to_chat_completion_tools(TOOL_DEFINITIONS)
    assert tools[0]["type"] == "function"
    assert tools[0]["function"]["name"] == "list_devices"
    assert "name" not in tools[0]


def test_openai_provider_continues_with_response_id() -> None:
    call = SimpleNamespace(
        type="function_call",
        call_id="call_002",
        name="get_device_alerts",
        arguments='{"device_id":"device_002","limit":50}',
    )
    responses = FakeResponses(
        [
            SimpleNamespace(id="resp_001", output=[call], output_text=""),
            SimpleNamespace(id="resp_002", output=[], output_text='{"summary":"done"}'),
        ]
    )
    settings = Settings(
        _env_file=None,
        llm_provider="openai",
        openai_api_key="test-key",
        openai_model="test-model",
    )
    provider = OpenAIResponsesProvider(
        settings,
        system_prompt="system prompt",
        tools=TOOL_DEFINITIONS,
        client=SimpleNamespace(responses=responses),
    )

    first = provider.invoke("诊断 device_002", [], {})
    assert first.state == {"response_id": "resp_001"}
    assert first.tool_calls[0]["name"] == "get_device_alerts"

    second = provider.invoke(
        "诊断 device_002",
        [
            {
                "call_id": "call_002",
                "name": "get_device_alerts",
                "output": '{"ok":true}',
            }
        ],
        first.state,
    )
    assert second.final_text == '{"summary":"done"}'
    assert responses.requests[1]["previous_response_id"] == "resp_001"
    assert responses.requests[1]["input"][0]["type"] == "function_call_output"
