from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path, PurePosixPath
import re
import socket
import subprocess
from time import monotonic, sleep

import numpy as np

from .analysis import ModelUnavailable
from .domain import digest, encode, file_hash
from .model_proof import proof_response
from .retrieval import ContextLimit

LIMIT = 32 * 1024 * 1024
PACK_ROLES = {"server", "embed", "rerank", "generate", "ocr", "english"}
SPDX = {"MIT", "Apache-2.0", "BSD-3-Clause", "BSD-2-Clause", "LGPL-2.1-or-later", "Unicode-DFS-2016"}


@dataclass(frozen=True)
class ModelPack:
    manifest: Path
    members: dict
    files: dict
    identity: str
    context: int

    @classmethod
    def load(cls, manifest, *, verify=True):
        manifest = Path(manifest).resolve()
        entries = json.loads(manifest.read_text(encoding="utf-8"))
        if not isinstance(entries, dict):
            raise ValueError("The offline pack manifest must be a JSON object.")
        by_role = entries.get("roles", {})
        assets = entries.get("files", ())
        if entries.get("format") != 1 or not isinstance(by_role, dict) or not PACK_ROLES.issubset(by_role) or not isinstance(assets, list):
            raise ValueError("The offline pack manifest is incomplete.")
        identity = {}
        paths = {}
        for entry in assets:
            required = ("path", "sha256", "license", "version", "licenseFile")
            if not isinstance(entry, dict) or any(not isinstance(entry.get(field), str) or not entry[field] for field in required):
                raise ValueError("An offline pack file entry is incomplete.")
            name = entry["path"]
            relative = PurePosixPath(name)
            if relative.is_absolute() or ".." in relative.parts or relative.as_posix() != name or ":" in name or "\\" in name:
                raise ValueError("Offline pack paths must be canonical relative paths with forward slashes.")
            path = (manifest.parent / relative).resolve()
            if not path.is_relative_to(manifest.parent) or path == manifest.parent or name in paths:
                raise ValueError("An offline pack member has an unsafe or duplicate path.")
            checksum = entry["sha256"]
            if not re.fullmatch(r"[0-9a-f]{64}", checksum) or entry["license"] not in SPDX or not entry["version"]:
                raise ValueError("Each offline pack member needs a pinned digest, version and accepted license.")
            identity[name] = (entry["version"], checksum, entry["license"], entry["licenseFile"])
            if not path.is_file() or (verify and file_hash(path) != checksum):
                raise ValueError(f"Offline pack verification failed for {Path(name).name}.")
            paths[name] = path
        if any(not isinstance(member, str) or member not in paths for member in by_role.values()) or not set(by_role) <= PACK_ROLES:
            raise ValueError("An offline pack role refers to an unlisted file.")
        for name, (_, _, _, license_name) in identity.items():
            if license_name not in paths or not paths[license_name].is_file():
                raise ValueError(f"The pack is missing the license for {Path(name).name}.")
        actual = {path.resolve() for path in manifest.parent.rglob("*") if path.is_file()}
        if actual != set(paths.values()) | {manifest}:
            raise ValueError("The offline pack contains unlisted files. Use the sealed pack folder.")
        members = {role: paths[name] for role, name in by_role.items()}
        for role in ("generate", "embed", "rerank"):
            model = members[role]
            with model.open("rb") as stream:
                if stream.read(4) != b"GGUF":
                    raise ValueError(f"{role} must be a local GGUF model.")
        if members["english"].name != "eng.traineddata":
            raise ValueError("The English OCR model must be named eng.traineddata.")
        context = entries.get("context", 8192)
        if type(context) is not int or not 4096 <= context <= 32768:
            raise ValueError("The offline model context must be between 4,096 and 32,768 tokens.")
        return cls(manifest, members, paths, digest([identity, by_role, context]), context)


class LocalEndpoint:
    """HTTP transport fixed to IPv4 loopback, independent of proxy settings."""

    def __init__(self, port, timeout=55):
        if type(port) is not int or not 1024 <= port <= 65535:
            raise ValueError("Configure a loopback port between 1024 and 65535.")
        self.port = port
        self.timeout = timeout

    def request(self, path, data=None):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=self.timeout)
        try:
            if data is None:
                conn.request("GET", path)
            else:
                conn.request("POST", path, encode(data).encode("utf-8"),
                             {"Content-Type": "application/json", "Accept": "application/json"})
            response = conn.getresponse()
            raw = response.read(LIMIT + 1)
            if len(raw) > LIMIT:
                raise ModelUnavailable("The local model response exceeded its size limit.")
            if response.status != 200:
                message = raw[:4096].decode("utf-8", errors="replace").lower()
                if response.status in {400, 413} and ("context" in message or response.status == 413):
                    raise ContextLimit("The local model rejected the context size.")
                raise ModelUnavailable(f"The local inference process returned HTTP {response.status}.")
            return json.loads(raw)
        except (OSError, HTTPException, ValueError) as error:
            raise ModelUnavailable("The local inference process could not be reached or responded with invalid JSON.") from error
        finally:
            conn.close()


@dataclass
class LocalEmbedder:
    endpoint: LocalEndpoint
    identity: str

    def embed(self, texts, *, query):
        output = self.endpoint.request("/v1/embeddings", {"input": texts, "encoding_format": "float"})
        try:
            rows = sorted(output["data"], key=lambda row: row["index"])
            if [row["index"] for row in rows] != list(range(len(texts))):
                raise ValueError
            return np.asarray([row["embedding"] for row in rows], dtype=np.float32)
        except (KeyError, TypeError, ValueError) as error:
            raise ModelUnavailable("The local embedding model returned an invalid response.") from error


@dataclass
class LocalReranker:
    endpoint: LocalEndpoint
    identity: str

    def rank(self, query, documents):
        results = self.endpoint.request("/v1/rerank", {"query": query, "documents": documents, "top_n": len(documents)})
        try:
            data = results["results"]
            if {item["index"] for item in data} != set(range(len(documents))) or len(data) != len(documents):
                raise ValueError
            return [float(item["relevance_score"]) for item in sorted(data, key=lambda item: item["index"])]
        except (KeyError, TypeError, ValueError) as error:
            raise ModelUnavailable("The local reranker returned an invalid response.") from error


class LocalVerifier:
    def __init__(self, endpoint, identity, context=8192):
        self.endpoint = endpoint
        self.identity = identity + "/compact-proof-response-v2"
        self.context = context

    def propose(self, payload):
        return proof_response(payload, "proposer", "candidate", self._complete)

    def verify(self, payload):
        return proof_response(payload, "verifier", "verified", self._complete)

    def _complete(self, instruction, content, response_schema):
        return self.endpoint.request("/v1/chat/completions", {
            "messages": [{"role": "system", "content": instruction}, {"role": "user", "content": content}],
            "response_format": {"type": "json_schema", "json_schema": {
                "name": "proof_response", "strict": True, "schema": response_schema
            }},
            "temperature": 0.0, "seed": 123, "max_tokens": min(1600, self.context // 3), "stream": False,
        })


def _port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


@contextmanager
def engines(pack: ModelPack, *, threads=None, stop=lambda: False, verifier=None):
    spawned = []
    clients = {}
    resources = {"embed": ("--embeddings", "--pooling", "cls"),
                 "rerank": ("--reranking", "--pooling", "rank")}
    if verifier is None:
        resources["generate"] = ()
    environment = os.environ.copy()
    environment.pop("GROQ_API_KEY", None)
    cores = threads or max(1, min(10, (os.cpu_count() or 2) - 1))
    try:
        for role, flags in resources.items():
            if stop():
                from .analysis import RunStopped
                raise RunStopped("Analysis paused while loading models.")
            port = _port()
            command = [str(pack.members["server"]), "--model", str(pack.members[role]),
                       "--host", "127.0.0.1", "--port", str(port), "--ctx-size", str(pack.context),
                       "--threads", str(cores), "--parallel", "1", *flags]
            try:
                process = subprocess.Popen(command, cwd=pack.members["server"].parent, stdout=subprocess.DEVNULL,
                                           stderr=subprocess.DEVNULL, env=environment,
                                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except OSError as error:
                raise ModelUnavailable("The verified local inference executable could not start.") from error
            spawned.append(process)
            client = LocalEndpoint(port, timeout=1.5)
            deadline = monotonic() + 90
            while True:
                if stop():
                    from .analysis import RunStopped
                    raise RunStopped("Analysis paused while loading models.")
                if process.poll() is not None or monotonic() >= deadline:
                    raise ModelUnavailable(f"The local {role} process could not load its model.")
                try:
                    if client.request("/health").get("status") == "ok":
                        break
                except ModelUnavailable:
                    sleep(.25)
            clients[role] = LocalEndpoint(port, timeout=180 if role == "generate" else 55)
        if verifier is None:
            verifier = LocalVerifier(clients["generate"], pack.identity + "/generate", pack.context)
        yield (LocalEmbedder(clients["embed"], pack.identity + "/embed"),
               LocalReranker(clients["rerank"], pack.identity + "/rerank"),
               verifier)
    finally:
        for process in spawned:
            if process.poll() is None:
                process.terminate()
        for process in spawned:
            try:
                process.wait(timeout=4)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
