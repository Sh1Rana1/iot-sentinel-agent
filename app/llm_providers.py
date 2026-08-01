from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from openai import OpenAI

from app.config import Settings


@dataclass
class ProviderResult:
    state: dict[str, Any]
    tool_calls: list[dict[str, Any]]
    final_text: str | None = None


class OpenAIResponsesProvider:
    name = "openai"

    def __init__(
        self,
        settings: Settings,
        system_prompt: str,
        tools: list[dict[str, Any]],
        client: Any | None = None,
    ):
        self.settings = settings
        self.model = settings.openai_model
        self.system_prompt = system_prompt
        self.tools = tools
        self.client = client or OpenAI(api_key=settings.openai_api_key)

    def invoke(
        self,
        query: str,
        tool_outputs: list[dict[str, Any]],
        state: dict[str, Any],
    ) -> ProviderResult:
        response_id = state.get("response_id")
        if response_id:
            response = self.client.responses.create(
                model=self.model,
                previous_response_id=response_id,
                input=[
                    {
                        "type": "function_call_output",
                        "call_id": item["call_id"],
                        "output": item["output"],
                    }
                    for item in tool_outputs
                ],
                tools=self.tools,
                max_output_tokens=2600,
            )
        else:
            response = self.client.responses.create(
                model=self.model,
                instructions=self.system_prompt,
                input=query,
                tools=self.tools,
                reasoning={"effort": self.settings.openai_reasoning_effort},
                max_output_tokens=2600,
            )

        calls: list[dict[str, Any]] = []
        for item in response.output:
            if getattr(item, "type", None) != "function_call":
                continue
            calls.append(
                {
                    "call_id": item.call_id,
                    "name": item.name,
                    "arguments": parse_arguments(item.arguments),
                }
            )
        return ProviderResult(
            state={"response_id": response.id},
            tool_calls=calls,
            final_text=None if calls else response.output_text,
        )


class DeepSeekChatProvider:
    name = "deepseek"

    def __init__(
        self,
        settings: Settings,
        system_prompt: str,
        tools: list[dict[str, Any]],
        client: Any | None = None,
    ):
        self.settings = settings
        self.model = settings.deepseek_model
        self.system_prompt = system_prompt
        self.tools = to_chat_completion_tools(tools)
        self.client = client or OpenAI(
            api_key=settings.deepseek_api_key,
            base_url=settings.deepseek_base_url.rstrip("/"),
        )

    def invoke(
        self,
        query: str,
        tool_outputs: list[dict[str, Any]],
        state: dict[str, Any],
    ) -> ProviderResult:
        messages = [dict(item) for item in state.get("messages", [])]
        if not messages:
            messages = [
                {"role": "system", "content": self.system_prompt},
                {"role": "user", "content": query},
            ]
        messages.extend(
            {
                "role": "tool",
                "tool_call_id": item["call_id"],
                "content": item["output"],
            }
            for item in tool_outputs
        )

        thinking = "enabled" if self.settings.deepseek_thinking else "disabled"
        extra_body: dict[str, Any] = {"thinking": {"type": thinking}}
        if self.settings.deepseek_thinking:
            extra_body["reasoning_effort"] = self.settings.deepseek_reasoning_effort

        response = self.client.chat.completions.create(
            model=self.model,
            messages=messages,
            tools=self.tools,
            max_tokens=2600,
            extra_body=extra_body,
        )
        message = response.choices[0].message
        raw_calls = message.tool_calls or []
        serialized_calls = [
            {
                "id": call.id,
                "type": "function",
                "function": {
                    "name": call.function.name,
                    "arguments": call.function.arguments,
                },
            }
            for call in raw_calls
        ]
        assistant_message: dict[str, Any] = {
            "role": "assistant",
            "content": message.content or "",
        }
        if serialized_calls:
            assistant_message["tool_calls"] = serialized_calls

        reasoning_content = getattr(message, "reasoning_content", None)
        if reasoning_content is None and getattr(message, "model_extra", None):
            reasoning_content = message.model_extra.get("reasoning_content")
        if self.settings.deepseek_thinking and reasoning_content is not None:
            assistant_message["reasoning_content"] = reasoning_content
        messages.append(assistant_message)

        calls = [
            {
                "call_id": call.id,
                "name": call.function.name,
                "arguments": parse_arguments(call.function.arguments),
            }
            for call in raw_calls
        ]
        return ProviderResult(
            state={"messages": messages},
            tool_calls=calls,
            final_text=None if calls else (message.content or ""),
        )


def build_llm_provider(
    settings: Settings,
    system_prompt: str,
    tools: list[dict[str, Any]],
) -> OpenAIResponsesProvider | DeepSeekChatProvider | None:
    if not settings.llm_enabled:
        return None
    if settings.llm_provider == "deepseek":
        return DeepSeekChatProvider(settings, system_prompt, tools)
    return OpenAIResponsesProvider(settings, system_prompt, tools)


def to_chat_completion_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {
                "name": tool["name"],
                "description": tool["description"],
                "parameters": tool["parameters"],
            },
        }
        for tool in tools
    ]


def parse_arguments(value: str | dict[str, Any] | None) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    try:
        parsed = json.loads(value or "{}")
    except (TypeError, json.JSONDecodeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}
