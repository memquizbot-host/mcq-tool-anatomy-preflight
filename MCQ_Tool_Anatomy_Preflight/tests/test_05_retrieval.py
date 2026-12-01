from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest

from mcqdesk.analysis import AnalysisEngine, ModelUnavailable
from mcqdesk.bank import parse_banks
from mcqdesk.book import Book, Page, Span, extract_book
from mcqdesk.domain import Position, Status, encode, file_hash
from mcqdesk.fixture_provider import FixtureProvider
from mcqdesk.fixture_search import FixtureEncoder, FixtureReranker
from mcqdesk.local_models import LocalEmbedder, LocalEndpoint, LocalReranker, LocalVerifier, ModelPack
from mcqdesk.ocr import Tesseract
from mcqdesk.proof import Coverage, Evidence
from mcqdesk.retrieval import DenseIndex, Selection, query_variants, words
from mcqdesk.store import Project
from test_03_bank import FIXTURES, GOLD
from test_04_proof import bank_question


class RetrievalTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.book = extract_book(FIXTURES / "synthetic_book.pdf", ocr=Tesseract())
        cls.evidence = Evidence(cls.book)
        cls.bank = parse_banks([FIXTURES / "split_bank.pdf", FIXTURES / "split_bank.txt"])[1]

    def test_dense_no_overlap_retains_semantics_T05(self):
        source = "Discontinue alimentation."
        sentence = "Stop feeding."
        self.assertFalse(words(source) & words(sentence))
        question = bank_question("Which instruction applies?", [sentence, "Begin watering."])
        spans = tuple(Span(f"line-{n}", Position(1, n), (.1, n / 50, .5, (n + .8) / 50), text)
                      for n, text in enumerate(["A map depicts the region.", "Cold temperatures damage packaging.",
                                                "Green lines surround the frame.", source, "The canal is filled on Friday."], 1))
        book = Book("b" * 64, (Page(1, 100, 100, 0, (0, 0, 100, 100), None, spans),), (), (), (), "test", "off")
        index = DenseIndex(Evidence(book), FixtureEncoder(), lexical=False)
        result = index.choose(question)
        self.assertIn("line-4", result.span_ids)

        class AbsentModel:
            identity = "unavailable-test"
            def propose(self, payload):
                raise ModelUnavailable("Absent")
            def verify(self, payload):
                raise AssertionError("A stopped proposer must not silently verify.")

        decision, _ = AnalysisEngine(index, AbsentModel()).analyze(question)
        self.assertEqual(decision.status, Status.PENDING)
        self.assertIsNone(decision.selected)

    def test_dense_fixture_end_to_end_reused_cache_T12_T19(self):
        with TemporaryDirectory() as directory:
            project = Project(Path(directory), create=True)
            index_path = project.root / "index"
            index = DenseIndex(self.evidence, FixtureEncoder(), reranker=FixtureReranker(), index_folder=index_path)
            model = FixtureProvider(self.book.sha256)
            engine = AnalysisEngine(index, model, project=project)
            self.assertFalse(index.reused)
            results = {}
            for question in self.bank.questions:
                result, stats = engine.analyze(question)
                results[question.representative.original_number] = result
                self.assertFalse(stats.cached)
                self.assertNotIn(GOLD["answerCanary"], encode(query_variants(question, wide=True)))
                self.assertNotIn(GOLD["answerCanary"], encode(result.wire()))
            self.assertEqual(sum(item.selected is not None for item in results.values()), 8)
            self.assertEqual(results["23"].status, Status.UNSUPPORTED)
            self.assertNotIn(GOLD["answerCanary"].encode(), project.db.read_bytes())
            loaded = DenseIndex(self.evidence, FixtureEncoder(), reranker=FixtureReranker(), index_folder=index_path)
            self.assertTrue(loaded.reused)
            outcome, stats = AnalysisEngine(loaded, model, project=project).analyze(self.bank.questions[0])
            self.assertTrue(stats.cached)
            self.assertEqual(outcome, results["101"])

    def test_widened_recovery_is_distinct_from_initial_retrieval(self):
        question = next(q for q in self.bank.questions if q.representative.original_number == "25")
        calls = []
        evidence = self.evidence
        first = tuple(s.id for s in self.book.spans if "triangles" in s.text)
        second = tuple(s.id for s in self.book.spans if "copper latch" in s.text)

        class ThinIndex:
            identity = "thin-then-widened"
            def choose(self, item, *, wide, prior, budget):
                calls.append(wide)
                return Selection(second if wide else first, (), Coverage(wide, False, 1))
        thin = ThinIndex()
        thin.evidence = evidence
        result, stats = AnalysisEngine(thin, FixtureProvider(self.book.sha256)).analyze(question)
        self.assertEqual(calls, [False, True])
        self.assertTrue(stats.recovered)
        self.assertEqual(question.options[result.selected].text, "Copper latch")

    def test_local_api_payload_contract_and_no_answer_transmission_T12(self):
        captured = []
        model = FixtureProvider(self.book.sha256)

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_POST(self):
                obj = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                captured.append((self.path, obj))
                if self.path == "/v1/chat/completions":
                    message = json.loads(obj["messages"][1]["content"])
                    assessor = model.verify if "Independent proof verifier" in obj["messages"][0]["content"] else model.propose
                    result = {"choices": [{"message": {"content": encode(assessor(message))}}]}
                elif self.path == "/v1/embeddings":
                    rows = FixtureEncoder().embed(obj["input"], query=True)
                    result = {"data": [{"index": i, "embedding": row.tolist()} for i, row in enumerate(rows)]}
                else:
                    result = {"results": [{"index": i, "relevance_score": score}
                                          for i, score in enumerate(FixtureReranker().rank(obj["query"], obj["documents"]))]}
                wire = encode(result).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(wire)

        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                endpoint = LocalEndpoint(server.server_address[1])
                with TemporaryDirectory() as directory:
                    legacy = Path(directory) / "legacy.json"
                    legacy.write_text(json.dumps({"questions": [{
                        "question": "Which registry marker is listed in the closed registry?",
                        "options": ["Amber", "Silver"], "questionNumber": "2",
                        "correctAnswerText": GOLD["answerCanary"], "explanation": GOLD["answerCanary"]
                    }]}), encoding="utf-8")
                    bank = parse_banks([FIXTURES / "split_bank.pdf", legacy])[1]
                self.assertEqual(len(bank.questions[0].occurrences), 2)
                index = DenseIndex(self.evidence, LocalEmbedder(endpoint, "http-test"),
                                   reranker=LocalReranker(endpoint, "http-test"))
                outcome, _ = AnalysisEngine(index, LocalVerifier(endpoint, "http-test")).analyze(bank.questions[0])
                self.assertEqual(outcome.status, Status.DIRECT)
                self.assertGreaterEqual(sum(path.endswith("/completions") for path, _ in captured), 2)
                self.assertNotIn(GOLD["answerCanary"], encode(captured))
                self.assertTrue(all("tools" not in data for _, data in captured))
                for path, data in captured:
                    if path == "/v1/chat/completions":
                        bounded = data["response_format"]["json_schema"]["schema"]
                        judgments = bounded["properties"]["optionJudgments"]
                        self.assertEqual(judgments["minItems"], len(bank.questions[0].options))
                        self.assertEqual(judgments["maxItems"], len(bank.questions[0].options))
                        self.assertEqual(bounded["$defs"]["optionJudgment"]["properties"]["rationale"], {"const": ""})
                        request = json.loads(data["messages"][1]["content"])
                        allowed_aliases = [span["id"] for span in request["bookSpans"]]
                        self.assertEqual(allowed_aliases, [f"S{i}" for i in range(1, len(allowed_aliases) + 1)])
                        self.assertEqual(bounded["properties"]["necessarySpanIds"]["items"]["enum"], allowed_aliases)
            finally:
                server.shutdown()
                thread.join(timeout=3)

    def test_offline_pack_integrity_and_invalid_hash(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            manifest = root / "pack.json"
            roles = {"server": "llama-server.exe", "ocr": "tesseract.exe", "embed": "embed.gguf",
                     "rerank": "rerank.gguf", "generate": "generate.gguf", "english": "eng.traineddata"}
            files = []
            for name in (*roles.values(), "LICENSE"):
                (root / name).write_bytes(b"GGUF" if name.endswith(".gguf") else b"original test bytes")
                files.append({"path": name, "version": "test/1", "license": "MIT", "licenseFile": "LICENSE",
                              "sha256": file_hash(root / name)})
            manifest.write_text(encode({"format": 1, "roles": roles, "files": files}), encoding="utf-8")
            self.assertEqual(len(ModelPack.load(manifest).members), 6)
            (root / roles["english"]).write_bytes(b"modified")
            with self.assertRaisesRegex(ValueError, "verification failed"):
                ModelPack.load(manifest)
