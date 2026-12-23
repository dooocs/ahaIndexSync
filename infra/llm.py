# infra/llm.py
# 两级 LLM 路由：L1 高吞吐粗筛（默认 deepseek-flash 非思考模式）+ L2 深度推理核验（默认 deepseek-reasoner 或配置的推理模型）

from __future__ import annotations

import json
import os
import re
import threading
import time
from urllib.parse import urlparse

from pipeline.config_loader import (
    DEEPSEEK_BASE_URL,
    DEFAULT_FAST_MODEL,
    DEFAULT_REASONING_MODEL,
    TRUSTED_LLM_BASE_URLS,
    PromptConfig,
)

# 单次 LLM 请求超时（秒）与 SDK 内部重试次数。openai SDK 默认 600s × 3 次，
# 上游不响应时单条 item 最多卡 30 分钟。
LLM_REQUEST_TIMEOUT_S = 60
LLM_REASONING_TIMEOUT_S = 90
LLM_SDK_MAX_RETRIES = 1

_REASONING_MODEL_PREFIXES = ("deepseek-reasoner", "o1", "o3", "o4", "qwq")
_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*(\{[\s\S]*\}|\[[\s\S]*\])\s*```", re.IGNORECASE)
_THINK_TAG_RE = re.compile(r"<think>[\s\S]*?</think>", re.IGNORECASE)


def _normalize_base_url(base_url: str) -> str:
    cleaned = (base_url or "").strip().rstrip("/")
    if cleaned.endswith("/v1"):
        cleaned = cleaned[:-3].rstrip("/")
    return cleaned


def is_trusted_llm_base_url(base_url: str) -> bool:
    parsed = urlparse((base_url or "").strip())
    if parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password:
        return False
    normalized = _normalize_base_url(base_url)
    allowed = set(TRUSTED_LLM_BASE_URLS)
    extra = _normalize_base_url(os.environ.get("AHA_EXTRA_LLM_BASE_URL", ""))
    if extra.startswith("https://"):
        allowed.add(extra)
    return normalized in allowed


def is_reasoning_model(model: str) -> bool:
    lowered = (model or "").strip().lower()
    return any(lowered == prefix or lowered.startswith(f"{prefix}-") for prefix in _REASONING_MODEL_PREFIXES)


def resolve_api_key_for_base_url(base_url: str, explicit_key: str = "") -> str:
    """按目标提供商域名隔离凭证，严禁把 DEEPSEEK_API_KEY 发送给非 DeepSeek 域名。"""
    normalized = _normalize_base_url(base_url)
    if normalized == DEEPSEEK_BASE_URL:
        return explicit_key or os.environ.get("DEEPSEEK_API_KEY", "")
    if normalized == "https://api.openai.com":
        return os.environ.get("OPENAI_API_KEY", "")
    if normalized == "https://openrouter.ai/api":
        return os.environ.get("OPENROUTER_API_KEY", "")
    if normalized == "https://dashscope.aliyuncs.com/compatible-mode":
        return os.environ.get("DASHSCOPE_API_KEY", "")
    if normalized == "https://generativelanguage.googleapis.com/v1beta/openai":
        return os.environ.get("GEMINI_API_KEY", "")
    extra_base = _normalize_base_url(os.environ.get("AHA_EXTRA_LLM_BASE_URL", ""))
    if extra_base and normalized == extra_base:
        return os.environ.get("AHA_EXTRA_LLM_API_KEY", "")
    return ""


def resolve_tier_endpoint(tier: str = "fast") -> tuple[str, str, str]:
    """返回 (model, base_url, api_key)。tier 取值 'fast' (L1) 或 'reasoning' (L2)。"""
    if tier == "reasoning":
        model = os.environ.get("AHA_REASONING_MODEL", DEFAULT_REASONING_MODEL).strip() or DEFAULT_REASONING_MODEL
        base_url = os.environ.get("AHA_REASONING_BASE_URL", DEEPSEEK_BASE_URL).strip() or DEEPSEEK_BASE_URL
        reasoning_key = os.environ.get("AHA_REASONING_API_KEY", "").strip()
        if reasoning_key and _normalize_base_url(base_url) == _normalize_base_url(
            os.environ.get("AHA_REASONING_BASE_URL", DEEPSEEK_BASE_URL)
        ):
            api_key = reasoning_key
        else:
            api_key = resolve_api_key_for_base_url(base_url)
        return model, base_url, api_key

    model = os.environ.get("AHA_FAST_MODEL", DEFAULT_FAST_MODEL).strip() or DEFAULT_FAST_MODEL
    base_url = os.environ.get("AHA_FAST_BASE_URL", DEEPSEEK_BASE_URL).strip() or DEEPSEEK_BASE_URL
    api_key = resolve_api_key_for_base_url(base_url, os.environ.get("AHA_FAST_API_KEY", "").strip())
    return model, base_url, api_key


def make_llm_client(base_url: str, api_key: str, timeout: float = LLM_REQUEST_TIMEOUT_S):
    if not is_trusted_llm_base_url(base_url):
        raise ValueError(f"Untrusted LLM model_base_url: {base_url!r}")
    from openai import OpenAI

    return OpenAI(base_url=base_url, api_key=api_key, timeout=timeout, max_retries=LLM_SDK_MAX_RETRIES)


def parse_json_payload(raw_content: str):
    """兼容推理模型输出的 <think> 标签或 Markdown 代码块包裹的 JSON。"""
    cleaned = _THINK_TAG_RE.sub("", raw_content or "").strip()
    if not cleaned:
        raise ValueError("LLM 返回空内容（疑似内容过滤或 thinking 输出为空）")
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        fenced = _JSON_FENCE_RE.search(cleaned)
        if fenced:
            return json.loads(fenced.group(1))
        first_brace = min((i for i in (cleaned.find("{"), cleaned.find("[")) if i != -1), default=-1)
        if first_brace != -1:
            last_obj = cleaned.rfind("}") if cleaned[first_brace] == "{" else cleaned.rfind("]")
            if last_obj > first_brace:
                return json.loads(cleaned[first_brace : last_obj + 1])
        raise


_MODEL_TEMP_OVERRIDE: dict[str, float] = {}
_MODEL_TEMP_LOCK = threading.Lock()

_TEMP_ALLOWED_RE = re.compile(r"only\s+([\d.]+)\s+is\s+allowed", re.IGNORECASE)


def _resolve_temperature(model: str, temperature: float) -> float | None:
    if is_reasoning_model(model):
        return None
    override = _MODEL_TEMP_OVERRIDE.get(model)
    if override is not None:
        return override
    return temperature


def _handle_invalid_temperature(model: str, temperature: float | None, err_str: str) -> float | None:
    """
    返回 None = 非温度问题；返回 float = 下次请求应使用的温度（同时写入全局 override）。
    优先从错误消息里解析 API 明确要求的温度值，
    找不到再兜底到 1.0（旧行为）。
    """
    if temperature is None or "invalid temperature" not in err_str.lower():
        return None

    with _MODEL_TEMP_LOCK:
        existing = _MODEL_TEMP_OVERRIDE.get(model)
        if existing is not None and existing != temperature:
            return existing

        m = _TEMP_ALLOWED_RE.search(err_str)
        if m:
            try:
                allowed = float(m.group(1))
                if allowed != temperature:
                    _MODEL_TEMP_OVERRIDE[model] = allowed
                    print(f"  ⚠️ 模型 {model} 不支持 temperature={temperature}，已按 API 提示全局回退到 {allowed}")
                    return allowed
            except ValueError:
                pass

        if temperature != 1.0:
            _MODEL_TEMP_OVERRIDE[model] = 1.0
            print(f"  ⚠️ 模型 {model} 不支持 temperature={temperature}，已全局回退到 1.0（API 未给出明确允许值）")
            return 1.0

    return None


def _model_extra_body(model: str) -> dict:
    """L1 结构化粗筛任务在 deepseek-flash 上关闭思考模式；L2 推理模型保留原生思考。"""
    if model == "deepseek-flash":
        return {"thinking": {"type": "disabled"}}
    return {}


def _build_completion_kwargs(
    *,
    messages: list[dict],
    model: str,
    temperature: float | None,
    extra_body: dict,
    use_json_response_format: bool = True,
    max_tokens: int | None = None,
) -> dict:
    kwargs: dict = {
        "messages": messages,
        "model": model,
    }
    if temperature is not None:
        kwargs["temperature"] = temperature
    if use_json_response_format and not is_reasoning_model(model):
        kwargs["response_format"] = {"type": "json_object"}
    if extra_body:
        kwargs["extra_body"] = extra_body
    if max_tokens is not None:
        kwargs["max_tokens"] = max_tokens
    return kwargs


def call_llm(
    prompt: str,
    config: PromptConfig,
    system_prompt: str = "You only output JSON.",
    api_key: str = "",
) -> dict | None:
    resolved_key = resolve_api_key_for_base_url(config.model_base_url, api_key)
    if not resolved_key:
        print("⚠️ LLM API key 未设置")
        return None

    timeout = LLM_REASONING_TIMEOUT_S if is_reasoning_model(config.model) else LLM_REQUEST_TIMEOUT_S
    client = make_llm_client(config.model_base_url, resolved_key, timeout=timeout)
    temperature = _resolve_temperature(config.model, config.temperature)
    extra_body = _model_extra_body(config.model)

    attempt = 0
    max_attempts = config.max_retries
    temp_fallback_left = 2

    while attempt < max_attempts:
        try:
            response = client.chat.completions.create(
                **_build_completion_kwargs(
                    messages=[
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": prompt},
                    ],
                    model=config.model,
                    temperature=temperature,
                    extra_body=extra_body,
                )
            )
            content = response.choices[0].message.content or ""
            result = parse_json_payload(content)
            if isinstance(result, dict):
                result["model"] = config.model
            time.sleep(config.request_interval)
            return result

        except Exception as e:
            err_str = str(e)

            fallback_temp = _handle_invalid_temperature(config.model, temperature, err_str)
            if fallback_temp is not None and temp_fallback_left > 0:
                temperature = fallback_temp
                temp_fallback_left -= 1
                continue

            is_rate_limit = "429" in err_str or "overloaded" in err_str
            if is_rate_limit and attempt < max_attempts - 1:
                wait = 2 ** (attempt + 2)
                print(f"  ⏳ 限流，{wait}s 后重试 ({attempt + 1}/{max_attempts})")
                time.sleep(wait)
                attempt += 1
                continue

            print(f"⚠️ LLM 调用失败: {e}")
            return None

    return None


def call_llm_raw(
    prompt: str,
    model: str,
    base_url: str,
    api_key: str,
    system_prompt: str = "You only output JSON.",
    temperature: float = 0.1,
    timeout: int = 30,
) -> dict | None:
    """不依赖 PromptConfig 的简化调用，用于 archive 或按需覆盖模型层级场景。"""
    resolved_key = resolve_api_key_for_base_url(base_url, api_key)
    if not resolved_key:
        return None

    effective_timeout = max(timeout, LLM_REASONING_TIMEOUT_S) if is_reasoning_model(model) else timeout
    client = make_llm_client(base_url, resolved_key, timeout=effective_timeout)
    resolved_temp = _resolve_temperature(model, temperature)
    extra_body = _model_extra_body(model)

    attempt = 0
    max_attempts = 2
    temp_fallback_left = 2

    while attempt < max_attempts:
        try:
            response = client.chat.completions.create(
                **_build_completion_kwargs(
                    messages=[
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": prompt},
                    ],
                    model=model,
                    temperature=resolved_temp,
                    extra_body=extra_body,
                )
            )
            content = response.choices[0].message.content or ""
            return parse_json_payload(content)
        except Exception as e:
            err_str = str(e)
            fallback_temp = _handle_invalid_temperature(model, resolved_temp, err_str)
            if fallback_temp is not None and temp_fallback_left > 0:
                resolved_temp = fallback_temp
                temp_fallback_left -= 1
                continue
            print(f"⚠️ LLM 调用失败: {e}")
            return None
        attempt += 1
    return None
