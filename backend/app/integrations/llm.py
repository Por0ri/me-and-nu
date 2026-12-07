"""OpenAI Responses API 호출. 에이전트와 같은 키(LLM_KEY)와 모델을 쓴다."""

import json
import time

import httpx

from app.core.config import settings

CHAT_MODEL = "gpt-6-luna"
RESPONSES_URL = "https://api.openai.com/v1/responses"
# 답 하나의 출력(생각 토큰 포함) 상한. 시험 답 86개 중 가장 긴 게 812 토큰.
# "길게 써 줘" 같은 주입으로 비용이 커지지 않게 막는다. 넘으면 JSON 이 끊겨 답 실패로 끝난다.
MAX_OUTPUT_TOKENS = 2000


class LlmUnavailable(Exception):
    """키가 없거나 호출이 실패해 답을 만들지 못함."""


def _output_text(payload: dict) -> str:
    for item in payload.get("output", []):
        for part in item.get("content") or []:
            if part.get("type") == "output_text":
                return part.get("text", "")
    return payload.get("output_text") or ""


def _number(data, *path: str) -> int:
    """사용량 숫자 하나. 모양이 다르면 0 으로 둔다 (사용량 때문에 답이 실패하지 않게)."""
    for key in path:
        data = data.get(key) if isinstance(data, dict) else None
    return data if isinstance(data, int) and data >= 0 else 0


def _usage(payload, seconds: float) -> dict:
    """OpenAI 가 응답에 같이 보내는 사용량. 금액은 볼 때 가격을 곱해 센다 (정책 문서 6장)."""
    model = payload.get("model") if isinstance(payload, dict) else None
    return {
        "model": model if isinstance(model, str) else CHAT_MODEL,
        "input": _number(payload, "usage", "input_tokens"),  # 캐시된 토큰 포함
        "cached": _number(payload, "usage", "input_tokens_details", "cached_tokens"),
        "output": _number(payload, "usage", "output_tokens"),  # 생각 토큰 포함
        "reasoning": _number(payload, "usage", "output_tokens_details", "reasoning_tokens"),
        "seconds": round(seconds, 2),
    }


async def ask_json(
    instructions: str, prompt: str, *, timeout: float = 25.0, spent: list[dict] | None = None
) -> dict:
    """JSON 한 덩어리로 답하라고 시키고, 파싱한 dict를 돌려준다.

    spent 를 주면 이번 호출의 사용량을 넣는다. 답이 깨져 실패해도 비용은 나갔으니 답을 읽기 전에 넣는다.
    """
    if not settings.llm_key:
        raise LlmUnavailable("LLM_KEY is not configured")
    started = time.perf_counter()
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.post(
                RESPONSES_URL,
                headers={"Authorization": f"Bearer {settings.llm_key}"},
                json={
                    "model": CHAT_MODEL,
                    "instructions": instructions,
                    # json_object 형식은 입력에도 'json'이라는 단어가 있어야 한다.
                    "input": f"{prompt}\n\n(답은 JSON 하나로만)",
                    "text": {"format": {"type": "json_object"}},
                    "max_output_tokens": MAX_OUTPUT_TOKENS,
                    # OpenAI는 기본으로 응답을 저장해 둔다. 대화는 우리 DB에서도 자정에 비우므로 저장하지 않게 한다.
                    # 이전 응답을 이어 쓰는 기능(previous_response_id)은 쓰지 않아서 영향이 없다.
                    "store": False,
                },
            )
    except httpx.HTTPError as exc:
        raise LlmUnavailable(str(exc)) from exc
    if response.is_error:
        raise LlmUnavailable(f"HTTP {response.status_code}: {response.text[:300]}")
    payload = response.json()
    if spent is not None:
        spent.append(_usage(payload, time.perf_counter() - started))
    text = _output_text(payload).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise LlmUnavailable("LLM did not return JSON") from exc
