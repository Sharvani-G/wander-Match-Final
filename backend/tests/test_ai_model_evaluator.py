"""
Tests for AI Model Evaluator (backend/app/ai/model_evaluator.py).
Tests probe handling, offline Ollama detection, and clean reporting.
100% network-free: zero socket connections made during testing.
"""
import unittest
import urllib.error
from unittest.mock import patch, MagicMock

from backend.app.ai.model_evaluator import ModelEvaluator


class TestAIModelEvaluator(unittest.TestCase):

    def setUp(self):
        self.evaluator = ModelEvaluator(base_url="http://localhost:11434")

    @patch("urllib.request.urlopen")
    def test_probe_local_ollama_online(self, mock_urlopen):
        mock_response = MagicMock()
        mock_response.status = 200
        mock_response.read.return_value = b'{"models": [{"name": "phi4-mini:latest"}, {"name": "llama3.2:latest"}]}'
        mock_urlopen.return_value.__enter__.return_value = mock_response

        status = self.evaluator.probe_local_ollama()
        self.assertTrue(status["available"])
        self.assertIn("phi4-mini:latest", status["installed_models"])

    @patch("urllib.request.urlopen")
    def test_probe_local_ollama_offline_handles_cleanly(self, mock_urlopen):
        """Simulates offline Ollama via URLError without making any real socket connections."""
        mock_urlopen.side_effect = urllib.error.URLError("Connection refused by test double")

        offline_evaluator = ModelEvaluator(base_url="http://localhost:11434")
        status = offline_evaluator.probe_local_ollama(timeout=0.1)
        self.assertFalse(status["available"])
        self.assertEqual(len(status["installed_models"]), 0)
        self.assertIn("Connection refused", status["error"])

    @patch.object(ModelEvaluator, "probe_local_ollama")
    def test_evaluate_model_offline_reports_blocked(self, mock_probe):
        """When probe indicates offline Ollama, evaluate_model returns BLOCKED status without live inference."""
        mock_probe.return_value = {
            "available": False,
            "base_url": "http://localhost:11434",
            "installed_models": [],
            "error": "Simulated offline daemon"
        }
        offline_evaluator = ModelEvaluator(base_url="http://localhost:11434")
        report = offline_evaluator.evaluate_model(model_name="phi4-mini")
        self.assertEqual(report["status"], "BLOCKED")
        self.assertIn("unavailable", report["reason"])


if __name__ == "__main__":
    unittest.main()
