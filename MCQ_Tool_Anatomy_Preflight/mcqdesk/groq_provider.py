"""Opt-in Groq transport for application proofs and the short-answer benchmark."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory
from time import sleep

from .analysis import ModelUnavailable
from .domain import digest, encode
from .model_proof import EXTERNAL_RULES, INSTRUCTIONS, VERIFY_CANDIDATE, proof_response
from .short_answer import INSTRUCTION, external_question, response_format

MODEL = "openai/gpt-oss-120b"
URL = "https://api.groq.com/openai/v1/chat/completions"
REASONING_EFFORT = "low"
MAX_COMPLETION_TOKENS = 1536


class GroqError(ModelUnavailable):
    def __init__(self, message, *, status=None):
        super().__init__(message)
        self.status = status


class GroqEndpoint:
    def __init__(self):
        self._key = os.environ.get("GROQ_API_KEY", "").strip()
        if not self._key or not re.fullmatch(r"[A-Za-z0-9._-]+", self._key):
            raise GroqError("Set a valid GROQ_API_KEY in the current environment.")
        self._curl = shutil.which("curl")
        if not self._curl:
            raise GroqError("Groq requires curl on PATH (curl.exe on Windows).")
        self.wait_seconds = 0.0
        self.rate_limits = {}

    def request(self, path, data):
        if path != "/v1/chat/completions":
            raise ValueError("The Groq benchmark only sends short-answer requests.")
        payload = external_question(json.loads(data["messages"][1]["content"]))
        body = {"model": MODEL, "messages": [{"role": "system", "content": INSTRUCTION},
                                           {"role": "user", "content": encode(payload)}],
                "response_format": response_format(len(payload["options"]), (row["id"] for row in payload["bookSpans"])),
                "temperature": 0, "seed": 123, "stream": False, "reasoning_effort": REASONING_EFFORT,
                "include_reasoning": False, "max_completion_tokens": MAX_COMPLETION_TOKENS}
        return self._complete(body, attempts=6)

    def complete_proof(self, instruction, content, proof_schema):
        return self._complete({
            "model": MODEL,
            "messages": [{"role": "system", "content": instruction}, {"role": "user", "content": content}],
            "response_format": {"type": "json_schema", "json_schema": {
                "name": "proof_response", "strict": True, "schema": proof_schema,
            }},
            "temperature": 0, "seed": 123, "stream": False, "reasoning_effort": REASONING_EFFORT,
            "include_reasoning": False, "max_completion_tokens": 4096,
        })

    def _complete(self, body, *, attempts=1):
        for attempt in range(attempts):
            status, headers, raw = self._post(body)
            try:
                result = json.loads(raw)
            except (UnicodeError, ValueError):
                result = {}
            self.rate_limits = {name: int(value) for name, value in headers.items()
                                if name in {"x-ratelimit-limit-requests", "x-ratelimit-limit-tokens"} and value.isdecimal()}
            if status == 200:
                if not isinstance(result, dict) or result.get("model") != MODEL or not result.get("choices"):
                    raise GroqError("Groq returned an unexpected model or completion format.", status=status)
                return result
            if status == 429 and attempt < attempts - 1:
                try:
                    wait = float(headers.get("retry-after", min(2 ** (attempt + 1), 30)))
                except ValueError:
                    wait = 15
                if 0 <= wait <= 65:
                    wait = max(0.25, wait)
                    print(f"Groq rate limit, waiting {wait:.1f}s", flush=True)
                    sleep(wait)
                    self.wait_seconds += wait
                    continue
            error = result.get("error") if isinstance(result, dict) else None
            code = str(error.get("code") or error.get("type") or "") if isinstance(error, dict) else ""
            code = f" ({code})" if re.fullmatch(r"[a-z][a-z0-9_]{0,47}", code) and not code.startswith("gsk_") else ""
            raise GroqError(f"Groq returned HTTP {status}{code}.", status=status)
        raise GroqError("Groq request attempts exhausted.")

    def _post(self, body):
        headers = f"Authorization: Bearer {self._key}\nContent-Type: application/json\nAccept: application/json\n".encode()
        environment = {key: value for key, value in os.environ.items() if key != "GROQ_API_KEY"}
        with TemporaryDirectory(prefix="mcq-groq-") as directory:
            data = Path(directory) / "request.json"
            response_headers = Path(directory) / "response.headers"
            data.write_text(encode(body), encoding="utf-8")
            try:
                process = subprocess.run([self._curl, "--disable", "--silent", "--show-error", "--proto", "=https",
                                          "--connect-timeout", "12", "--max-time", "95", "--max-filesize", "2097152",
                                          "--header", "@-", "--data-binary", "@" + str(data), "--dump-header",
                                          str(response_headers), "--write-out", "\n%{http_code}", URL],
                                         input=headers, env=environment, capture_output=True, timeout=100, check=False,
                                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except (OSError, subprocess.TimeoutExpired):
                raise GroqError("Unable to connect to the Groq completion endpoint.") from None
            raw, _, status = process.stdout.rpartition(b"\n")
            if process.returncode or not status.isdigit() or int(status) == 0:
                raise GroqError("The Groq HTTPS request did not return an HTTP response.")
            parsed = {}
            for line in response_headers.read_text(encoding="utf-8", errors="replace").splitlines():
                name, separator, value = line.partition(":")
                if separator:
                    parsed[name.casefold()] = value.strip()
            return int(status), parsed, raw


class GroqVerifier:
    identity = "Groq/" + MODEL + "/proof-" + digest([1, REASONING_EFFORT, INSTRUCTIONS, EXTERNAL_RULES, VERIFY_CANDIDATE])[:12]

    def __init__(self, endpoint=None):
        self.endpoint = GroqEndpoint() if endpoint is None else endpoint

    def propose(self, payload):
        return proof_response(payload, "proposer", "candidate", self.endpoint.complete_proof, external=True)

    def verify_candidate(self, payload, candidate):
        return proof_response(payload, "verifier", "verified", self.endpoint.complete_proof,
                              external=True, candidate=candidate)
