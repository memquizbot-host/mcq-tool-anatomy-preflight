import json
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from mcqdesk.groq_provider import GroqEndpoint, GroqError, GroqVerifier, MODEL, URL
from mcqdesk.short_answer import INSTRUCTION
from tools.compare_grounded_answers import answer


class GroqProviderTests(unittest.TestCase):
    def test_full_proof_only_sends_question_passages_and_provisional_citations(self):
        private = "PRIVATE_REFERENCE_CANARY"
        payload = {
            "questionId": private, "referenceAnswer": private, "bankKey": private, "case": "The door is closed.",
            "stem": "What is the panel colour?", "options": ["Blue", "Violet"],
            "premises": {"p1": "The door is closed.", "p2": private, private: "The door is closed."},
            "bookSpans": [{"id": "canonical-source-span", "text": "The panel is violet.", "page": 25, "line": 2,
                           "quality": "high", "localSource": private}],
            "contextWindows": [{"text": "Panel | Violet", "spanIds": ["canonical-source-span"], "workbook": private}],
        }
        turns = []

        def transport(body):
            self.assertEqual(body["model"], MODEL)
            self.assertNotIn(private, json.dumps(body))
            self.assertNotIn("canonical-source-span", json.dumps(body))
            self.assertTrue(body["response_format"]["json_schema"]["strict"])
            content = json.loads(body["messages"][1]["content"])
            proposed = content.pop("proposedProof", None)
            turns.append(proposed)
            self.assertEqual(content, {"stem": "The door is closed.\n\nWhat is the panel colour?",
                "options": ["Blue", "Violet"], "premises": {"p1": "The door is closed."},
                "bookSpans": [{"id": "S1", "text": "The panel is violet."}],
                "contextWindows": [{"text": "Panel | Violet", "spanIds": ["S1"]}]})
            result = {"questionId": "item", "outcome": "verified" if proposed else "candidate", "polarity": "positive",
                      "selectedOptionIndex": 1, "necessarySpanIds": ["S1"], "missingClaims": [], "rationale": "",
                      "steps": [], "optionJudgments": [{"optionIndex": 0, "judgment": "unknown", "spanIds": [], "rationale": ""},
                               {"optionIndex": 1, "judgment": "supported", "spanIds": ["S1"], "rationale": ""}]}
            return 200, {}, json.dumps({"model": MODEL, "choices": [{"finish_reason": "stop", "message": {
                "content": json.dumps(result)}}]}).encode()

        with patch.dict(os.environ, {"GROQ_API_KEY": "gsk_test_only"}), patch("mcqdesk.groq_provider.shutil.which", return_value="curl"), \
                patch.object(GroqEndpoint, "_post", side_effect=transport):
            verifier = GroqVerifier()
            proposal = verifier.propose(payload)
            result = verifier.verify_candidate(payload, (proposal["selectedOptionIndex"], proposal["necessarySpanIds"]))
        self.assertEqual(turns, [None, {"optionIndex": 1, "spanIds": ["S1"]}])
        self.assertEqual((result["questionId"], result["necessarySpanIds"]), (private, ["canonical-source-span"]))

    def test_external_request_drops_reference_and_source_metadata(self):
        canary = "PRIVATE_REFERENCE_CANARY"
        key = "gsk_synthetic_test_credential"

        def transport(command, **kwargs):
            self.assertEqual(command[-1], URL)
            self.assertNotIn(key, " ".join(command))
            self.assertNotIn("GROQ_API_KEY", kwargs["env"])
            self.assertIn(f"Authorization: Bearer {key}\n".encode(), kwargs["input"])
            body_path = Path(command[command.index("--data-binary") + 1][1:])
            body_text = body_path.read_text(encoding="utf-8")
            self.assertNotIn(canary, body_text)
            self.assertNotIn(key, body_text)
            body = json.loads(body_text)
            self.assertEqual(body["model"], MODEL)
            self.assertEqual(body["messages"][0]["content"], INSTRUCTION)
            self.assertEqual(json.loads(body["messages"][1]["content"]), {
                "stem": "A practice case.\n\nWhich colour is listed?",
                "options": ["A. Blue", "B. Violet"],
                "bookSpans": [{"id": "S1", "text": "The panel is violet."}],
                "contextWindows": [{"text": "Panel | Violet", "spanIds": ["S1"]}],
            })
            headers = Path(command[command.index("--dump-header") + 1])
            headers.write_text("HTTP/2 200\nx-ratelimit-limit-tokens: 8000\n", encoding="utf-8")
            response = {"model": MODEL, "choices": [{"finish_reason": "stop", "message": {
                "content": json.dumps({"answer": "B", "citations": ["S1"]})}}]}
            return SimpleNamespace(returncode=0, stdout=json.dumps(response).encode() + b"\n200")

        with patch.dict(os.environ, {"GROQ_API_KEY": key}), patch("mcqdesk.groq_provider.shutil.which", return_value="curl"), \
                patch("mcqdesk.groq_provider.subprocess.run", side_effect=transport):
            endpoint = GroqEndpoint()
            result = answer(endpoint, {"stem": "Which colour is listed?", "case": "A practice case.",
                "options": ["Blue", "Violet"], "answer_key": canary, "questionId": canary, "reviewer": canary,
                "bookSpans": [{"id": "S1", "text": "The panel is violet.", "page": 25, "proof": canary}],
                "contextWindows": [{"text": "Panel | Violet", "spanIds": ["S1"], "local_source": canary}]},
                {"S1": {"id": "source-span", "page": 25}})
        self.assertEqual((result["choice"], result["pages"], result["citations"]), (1, [25], ["source-span"]))

    def test_quota_wait_and_hard_authentication_failure(self):
        key = "gsk_synthetic_test_credential"
        payload = {"stem": "Which colour?", "options": ["Blue", "Violet"], "bookSpans": [{"id": "S1", "text": "Violet."}]}
        request = {"messages": [{}, {"content": json.dumps(payload)}]}
        success = json.dumps({"model": MODEL, "choices": [{}]}).encode()
        with patch.dict(os.environ, {"GROQ_API_KEY": key}), patch("mcqdesk.groq_provider.shutil.which", return_value="curl"):
            endpoint = GroqEndpoint()
        with patch.object(endpoint, "_post", side_effect=[(429, {"retry-after": "1.5"}, b""), (200, {}, success)]) as post, \
                patch("mcqdesk.groq_provider.sleep") as sleep, patch("builtins.print"):
            endpoint.request("/v1/chat/completions", request)
            self.assertEqual(post.call_count, 2)
            sleep.assert_called_once_with(1.5)
            self.assertEqual(endpoint.wait_seconds, 1.5)
        failure = json.dumps({"error": {"message": key, "type": "invalid_api_key"}}).encode()
        with patch.object(endpoint, "_post", return_value=(401, {}, failure)) as post:
            with self.assertRaises(GroqError) as error:
                endpoint.request("/v1/chat/completions", request)
            self.assertNotIn(key, str(error.exception))
            self.assertEqual(error.exception.status, 401)
            post.assert_called_once()


if __name__ == "__main__":
    unittest.main()
