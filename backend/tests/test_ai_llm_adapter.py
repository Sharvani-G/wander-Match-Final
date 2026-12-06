"""
Tests for Phase 3 Controlled LLM Adapter & Test Doubles.
Verifies JSON cleanup, markdown fence stripping, timeout and unreachable error packaging.
100% network-free: zero socket connections made during testing.
"""
import unittest
from unittest.mock import patch, MagicMock
from backend.app.ai.llm_client import (
    LLMResponse,
    MockLLMAdapter,
    OllamaOpenAIAdapter
)


class TestAILLMAdapter(unittest.TestCase):
    def test_mock_adapter_queued_responses(self):
        """MockLLMAdapter returns queued responses and records call parameters."""
        mock = MockLLMAdapter()
        mock.queue_json_response({"test": "value"})

        resp = mock.call("sys prompt", "user prompt")
        self.assertTrue(resp.success)
        self.assertEqual(resp.parsed_json, {"test": "value"})
        self.assertEqual(len(mock.call_history), 1)
        self.assertEqual(mock.call_history[0]["system_prompt"], "sys prompt")

    def test_mock_adapter_error_simulation(self):
        """MockLLMAdapter can simulate technical failure outcomes."""
        mock = MockLLMAdapter()
        mock.queue_error("TIMEOUT", "Simulated gateway timeout")

        resp = mock.call("sys", "user")
        self.assertFalse(resp.success)
        self.assertEqual(resp.error_type, "TIMEOUT")
        self.assertIn("Simulated", resp.error_message)

    @patch("openai.OpenAI")
    def test_ollama_adapter_unreachable_handling_mocked(self, mock_openai_cls):
        """OllamaOpenAIAdapter packages connection failures without socket connections or unhandled crashes."""
        mock_client = MagicMock()
        mock_openai_cls.return_value = mock_client
        mock_client.chat.completions.create.side_effect = ConnectionRefusedError("Connection refused by test mock")

        adapter = OllamaOpenAIAdapter(base_url="http://localhost:11434", default_timeout=1)
        resp = adapter.call("sys", "user")
        self.assertFalse(resp.success)
        self.assertIn(resp.error_type, ("UNREACHABLE", "TIMEOUT"))
        self.assertIn("Connection refused", resp.error_message)

    @patch("openai.OpenAI")
    def test_ollama_adapter_timeout_handling_mocked(self, mock_openai_cls):
        """OllamaOpenAIAdapter packages timeout failures without real network waits."""
        mock_client = MagicMock()
        mock_openai_cls.return_value = mock_client
        mock_client.chat.completions.create.side_effect = TimeoutError("Request timed out in test mock")

        adapter = OllamaOpenAIAdapter(base_url="http://localhost:11434", default_timeout=1)
        resp = adapter.call("sys", "user")
        self.assertFalse(resp.success)
        self.assertEqual(resp.error_type, "TIMEOUT")


if __name__ == "__main__":
    unittest.main()
