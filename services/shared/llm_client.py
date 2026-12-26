"""统一 OpenAI 兼容 LLM 异步调用器（自动加载 .env，支持主备切换与本地降级）。"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]
_ENV_FILE = ROOT / ".env"
if _ENV_FILE.exists():
    load_dotenv(_ENV_FILE, override=False)


@dataclass(frozen=True)
class ModelEndpoint:
    name: str
    base_url: str
    api_key: str
    model: str
    timeout: float = 35.0


@dataclass(frozen=True)
class LLMResult:
    content: str
    model_name: str
    input_tokens: int
    output_tokens: int


def _llm_disabled() -> bool:
    return os.getenv("DISABLE_LLM_FOR_TEST", "").lower() in ("1", "true", "yes")


def get_general_endpoints() -> list[ModelEndpoint]:
    if _llm_disabled():
        return []
    endpoints: list[ModelEndpoint] = []

    oa_key = os.getenv("OPENAI_API_KEY", "").strip()
    oa_base = os.getenv("OPENAI_BASE_URL", "").strip()
    oa_model = os.getenv("OPENAI_MODEL", "").strip()
    if oa_key and oa_base and oa_model:
        endpoints.append(
            ModelEndpoint(
                name="openai-compat",
                base_url=oa_base,
                api_key=oa_key,
                model=oa_model,
                timeout=45.0,
            )
        )

    ds_key = os.getenv("DEEPSEEK_API_KEY", "").strip()
    if ds_key:
        endpoints.append(
            ModelEndpoint(
                name="deepseek-primary",
                base_url=os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com"),
                api_key=ds_key,
                model=os.getenv("DEEPSEEK_MODEL", "deepseek-chat"),
                timeout=25.0,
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
                timeout=25.0,
            )
        )
    return endpoints


def get_sql_endpoints() -> list[ModelEndpoint]:
    if _llm_disabled():
        return []
    endpoints: list[ModelEndpoint] = []
    if os.getenv("USE_LOCAL_VLLM", "false").lower() in ("1", "true", "yes"):
        endpoints.append(
            ModelEndpoint(
                name="audiobook-sql-vllm",
                base_url=os.getenv("LOCAL_VLLM_BASE_URL", "http://127.0.0.1:8008/v1"),
                api_key=os.getenv("LOCAL_VLLM_API_KEY", "EMPTY"),
                model=os.getenv("LOCAL_VLLM_SQL_MODEL", "audiobook-sql"),
                timeout=25.0,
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
    """按优先级依次调用端点；若网关不支持 response_format 则自动降级重试一次。"""
    if not endpoints:
        return None
    async with httpx.AsyncClient() as client:
        for ep in endpoints:
            attempts = [True, False] if json_mode else [False]
            for use_rf in attempts:
                body: dict[str, Any] = {
                    "model": ep.model,
                    "messages": messages,
                    "temperature": temperature,
                }
                if use_rf:
                    body["response_format"] = {"type": "json_object"}
                try:
                    resp = await client.post(
                        f"{ep.base_url.rstrip('/')}/chat/completions",
                        headers={"Authorization": f"Bearer {ep.api_key}"},
                        json=body,
                        timeout=ep.timeout,
                    )
                    if use_rf and resp.status_code in (400, 422):
                        continue
                    resp.raise_for_status()
                    data = resp.json()
                    content = data["choices"][0]["message"]["content"]
                    if not isinstance(content, str) or not content.strip():
                        break
                    usage = data.get("usage") or {}
                    return LLMResult(
                        content=content,
                        model_name=f"{ep.name}:{ep.model}",
                        input_tokens=int(usage.get("prompt_tokens", 0)),
                        output_tokens=int(usage.get("completion_tokens", 0)),
                    )
                except Exception:
                    break
    return None
