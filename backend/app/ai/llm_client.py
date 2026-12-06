"""
Controlled LLM Adapter for Local SLM / Ollama Inference.
Implements bounded timeouts, explicit model identification, JSON cleanup, and typed technical error handling.
Includes deterministic test doubles for 100% offline portable testing.
"""
import os
import json
import time
from typing import Dict, Any, Optional, Protocol
from dataclasses import dataclass

@dataclass
class LLMResponse:
    success: bool
    content: Optional[str] = None
    parsed_json: Optional[Dict[str, Any]] = None
    error_type: Optional[str] = None  # "UNREACHABLE", "TIMEOUT", "EMPTY_RESPONSE", "MALFORMED_JSON", "SCHEMA_ERROR"
    error_message: Optional[str] = None
    latency_ms: Optional[float] = None

class ILLMClient(Protocol):
    def call(
        self,
        system_prompt: str,
        user_message: str,
        expect_json: bool = True,
        timeout_seconds: Optional[int] = None
    ) -> LLMResponse:
        ...

class OllamaOpenAIAdapter:
    """
    OpenAI-compatible client targeted at local Ollama instance (or ngrok tunnel).
    Never contacts external cloud providers silently.
    """
    def __init__(
        self,
        base_url: Optional[str] = None,
        model_name: Optional[str] = None,
        default_timeout: int = 8
    ):
        self.base_url = (
            base_url
            or os.getenv("OLLAMA_BASE_URL")
            or os.getenv("NGROK_LLM_URL")
            or "http://localhost:11434"
        ).rstrip("/")
        self.model_name = model_name or os.getenv("OLLAMA_MODEL", "phi4-mini")
        self.default_timeout = default_timeout
        self._client = None

    def _get_client(self):
        if self._client is None:
            from openai import OpenAI
            self._client = OpenAI(
                base_url=f"{self.base_url}/v1",
                api_key="ollama"  # Required by OpenAI SDK but ignored by Ollama
            )
        return self._client

    def call(
        self,
        system_prompt: str,
        user_message: str,
        expect_json: bool = True,
        timeout_seconds: Optional[int] = None
    ) -> LLMResponse:
        timeout = timeout_seconds or self.default_timeout
        start_time = time.perf_counter()

        try:
            client = self._get_client()
            kwargs = {
                "model": self.model_name,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_message}
                ],
                "timeout": timeout
            }
            if expect_json:
                kwargs["response_format"] = {"type": "json_object"}

            resp = client.chat.completions.create(**kwargs)
            duration_ms = (time.perf_counter() - start_time) * 1000

            if not resp.choices or not resp.choices[0].message:
                return LLMResponse(
                    success=False,
                    error_type="EMPTY_RESPONSE",
                    error_message="Model returned empty choices array",
                    latency_ms=duration_ms
                )

            raw_text = resp.choices[0].message.content or ""
            if not raw_text.strip():
                return LLMResponse(
                    success=False,
                    error_type="EMPTY_RESPONSE",
                    error_message="Model returned whitespace or empty content",
                    latency_ms=duration_ms
                )

            if not expect_json:
                return LLMResponse(
                    success=True,
                    content=raw_text,
                    latency_ms=duration_ms
                )

            # Clean potential markdown wrapping
            cleaned = raw_text.strip()
            if cleaned.startswith("```"):
                lines = cleaned.splitlines()
                if lines[0].startswith("```"):
                    lines = lines[1:]
                if lines and lines[-1].startswith("```"):
                    lines = lines[:-1]
                cleaned = "\n".join(lines).strip()

            try:
                parsed = json.loads(cleaned)
                if not isinstance(parsed, dict):
                    return LLMResponse(
                        success=False,
                        content=raw_text,
                        error_type="MALFORMED_JSON",
                        error_message="JSON root is not a dictionary object",
                        latency_ms=duration_ms
                    )
                return LLMResponse(
                    success=True,
                    content=raw_text,
                    parsed_json=parsed,
                    latency_ms=duration_ms
                )
            except json.JSONDecodeError as jde:
                return LLMResponse(
                    success=False,
                    content=raw_text,
                    error_type="MALFORMED_JSON",
                    error_message=f"Failed to parse JSON response: {str(jde)}",
                    latency_ms=duration_ms
                )

        except TimeoutError as te:
            return LLMResponse(
                success=False,
                error_type="TIMEOUT",
                error_message=f"LLM request timed out after {timeout}s: {str(te)}",
                latency_ms=(time.perf_counter() - start_time) * 1000
            )
        except Exception as e:
            err_str = str(e).lower()
            err_type = "TIMEOUT" if "timeout" in err_str else "UNREACHABLE"
            return LLMResponse(
                success=False,
                error_type=err_type,
                error_message=f"LLM call failed: {type(e).__name__}: {str(e)}",
                latency_ms=(time.perf_counter() - start_time) * 1000
            )

class MockLLMAdapter:
    """
    Deterministic Mock Adapter for offline tests.
    Supports queued responses, error simulation, and recorded call inspection.
    """
    def __init__(self):
        self.queued_responses: list[LLMResponse] = []
        self.call_history: list[dict] = []
        self.default_response = LLMResponse(
            success=True,
            content="{}",
            parsed_json={}
        )

    def queue_json_response(self, data: dict, latency_ms: float = 10.0):
        self.queued_responses.append(LLMResponse(
            success=True,
            content=json.dumps(data),
            parsed_json=data,
            latency_ms=latency_ms
        ))

    def queue_error(self, error_type: str, error_message: str):
        self.queued_responses.append(LLMResponse(
            success=False,
            error_type=error_type,
            error_message=error_message,
            latency_ms=5.0
        ))

    def call(
        self,
        system_prompt: str,
        user_message: str,
        expect_json: bool = True,
        timeout_seconds: Optional[int] = None
    ) -> LLMResponse:
        self.call_history.append({
            "system_prompt": system_prompt,
            "user_message": user_message,
            "expect_json": expect_json,
            "timeout_seconds": timeout_seconds
        })
        if self.queued_responses:
            return self.queued_responses.pop(0)
        return self.default_response

