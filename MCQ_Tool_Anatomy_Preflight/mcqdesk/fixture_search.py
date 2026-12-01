"""Small deterministic encoder for original synthetic demonstrations and tests."""
from hashlib import blake2b

import numpy as np

from .retrieval import words

ALIASES = {"stop": "cease", "discontinue": "cease", "disables": "cease", "off": "cease",
           "alimentation": "feed", "feeding": "feed", "apparatus": "unit", "shuts": "cease",
           "markers": "marker", "authorized": "approved", "allowed": "approved", "closed": "exclusive"}


class FixtureEncoder:
    identity = "synthetic-concept-search/1"

    def embed(self, texts, *, query):
        matrix = np.zeros((len(texts), 512), dtype=np.float32)
        for index, text in enumerate(texts):
            for word in words(text):
                key = ALIASES.get(word, word).encode("utf-8")
                column = int.from_bytes(blake2b(key, digest_size=2).digest(), "little") % matrix.shape[1]
                matrix[index, column] += 1
        return matrix


class FixtureReranker:
    identity = "synthetic-reranker/1"

    def rank(self, query, documents):
        encoder = FixtureEncoder()
        matrix = encoder.embed([query, *documents], query=True)
        numerator = matrix[1:] @ matrix[0]
        divisor = np.linalg.norm(matrix[1:], axis=1) * np.linalg.norm(matrix[0])
        return (numerator / np.maximum(divisor, 1e-8)).tolist()
