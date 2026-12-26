"""统一 OpenAI 兼容 LLM 异步调用器（支持主备切换与本地无 Key 自动降级）。"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any

import httpx


@dataclass(frozen=True)
class ModelEndpoint:
    name: str
    base_url: str
    api_key: str
    model: str
    timeout: float = 25.0


@dataclass(frozen=True)
class LLMResult:
    content: str
    model_name: str
    input_tokens: int
    output_tokens: int


def get_general_endpoints() -> list[ModelEndpoint]:
    endpoints: list[ModelEndpoint] = []
    ds_key = os.getenv("DEEPSEEK_API_KEY", "").strip()
    if ds_key:
        endpoints.append(
            ModelEndpoint(
                name="deepseek-primary",
                base_url=os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com"),
                api_key=ds_key,
                model=os.getenv("DEEPSEEK_MODEL", "deepseek-chat"),
                timeout=20.0,
            )
        )
    qwen_key = os.getenv("DASHSCOPE_API_KEY", "").strip()
    if qwen_key:
        endpoints.append(
            ModelEndpoint(
                name="qwen-fallback",
                base_url=os.getenv("DASHSCOPE_BASE_URL", "https://dashscope.aliyuncs.com/compatible-mode/v1"),
                api_key=qwen_key,
                model=os.getenv("DASHSCOPE_MODEL", "qwen-plus"),
                timeout=20.0,
            )
        )
    return endpoints


def get_sql_endpoints() -> list[ModelEndpoint]:
    endpoints: list[ModelEndpoint] = []
    if os.getenv("USE_LOCAL_VLLM", "false").lower() in ("1", "true", "yes"):
        endpoints.append(
            ModelEndpoint(
                name="audiobook-sql-vllm",
                base_url=os.getenv("LOCAL_VLLM_BASE_URL", "http://127.0.0.1:8008/v1"),
                api_key=os.getenv("LOCAL_VLLM_API_KEY", "EMPTY"),
                model=os.getenv("LOCAL_VLLM_SQL_MODEL", "audiobook-sql"),
                timeout=20.0,
            )
        )
    endpoints.extend(get_general_endpoints())
    return endpoints


async def chat_completion_with_fallback(
    messages: list[dict[str, str]],
    endpoints: list[ModelEndpoint],
    temperature: float = 0.1,
    json_mode: bool = False,
) -> LLMResult | None:
    """按优先级依次调用端点；未配置任何 Key 或全部失败时返回 None，交由本地确定性引擎处理。"""
    if not endpoints:
        return None
    async with httpx.AsyncClient() as client:
        for ep in endpoints:
            body: dict[str, Any] = {
                "model": ep.model,
                "messages": messages,
                "temperature": temperature,
            }
            if json_mode:
                body["response_format"] = {"type": "json_object"}
            try:
                resp = await client.post(
                    f"{ep.base_url.rstrip('/')}/chat/completions",
                    headers={"Authorization": f"Bearer {ep.api_key}"},
                    json=body,
                    timeout=ep.timeout,
                )
                resp.raise_for_status()
                data = resp.json()
                choice = data["choices"][0]["message"]["content"]
                usage = data.get("usage") or {}
                return LLMResult(
                    content=choice,
                    model_name=f"{ep.name}:{ep.model}",
                    input_tokens=int(usage.get("prompt_tokens", 0)),
                    output_tokens=int(usage.get("completion_tokens", 0)),
                )
            except Exception:
                continue
    return None
