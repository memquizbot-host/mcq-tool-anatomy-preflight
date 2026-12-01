from __future__ import annotations

from dataclasses import asdict, dataclass
from enum import StrEnum
from hashlib import sha256
import json
from pathlib import Path
from typing import Any


def encode(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value: Any) -> str:
    return sha256(encode(value).encode("utf-8")).hexdigest()


def file_hash(path: Path) -> str:
    with path.open("rb") as stream:
        from hashlib import file_digest
        return file_digest(stream, "sha256").hexdigest()


class Status(StrEnum):
    DIRECT = "supported_direct"
    INFERRED = "supported_inferred"
    UNSUPPORTED = "unsupported"
    REVIEW = "review"
    PENDING = "pending"
    OVERRIDE = "manual_override"

    @property
    def label(self):
        return {Status.UNSUPPORTED: "Insufficient support", Status.PENDING: "Pending"}.get(self, self.value)


class Reason(StrEnum):
    QUEUED = "QUEUED"
    PAUSED = "PAUSED"
    TIME_BUDGET = "TIME_BUDGET"
    WORKER_ERROR = "WORKER_ERROR"
    MODEL_UNAVAILABLE = "MODEL_UNAVAILABLE"
    CONTEXT_LIMIT = "CONTEXT_LIMIT"
    PARSE_AMBIGUOUS = "PARSE_AMBIGUOUS"
    IMAGE_DEPENDENT = "IMAGE_DEPENDENT"
    COMPOUND_INVALID = "COMPOUND_INVALID"
    INVALID_PROOF = "INVALID_PROOF"
    CONFLICT = "CONFLICT"
    NONE_PARTIAL = "NONE_PARTIAL"
    ALL_PARTIAL = "ALL_PARTIAL"
    NO_SUPPORT = "NO_SUPPORT"
    SEARCH_INCOMPLETE = "SEARCH_INCOMPLETE"
    OCR_AMBIGUOUS = "OCR_AMBIGUOUS"
    UNCLASSIFIED = "UNCLASSIFIED"
    NUMERIC_AMBIGUOUS = "NUMERIC_AMBIGUOUS"
    RANKING_UNPROVEN = "RANKING_UNPROVEN"
    SCOPE_UNPROVEN = "SCOPE_UNPROVEN"
    MANUAL = "MANUAL"
    RECONFIRM = "RECONFIRM"


@dataclass(frozen=True, order=True)
class Position:
    page: int
    line_rank: int

    def __post_init__(self):
        if min(self.page, self.line_rank) < 1:
            raise ValueError("Physical page and reading line must be positive.")

    def wire(self):
        return {"page": self.page, "lineRank": self.line_rank}

    @classmethod
    def load(cls, row):
        return cls(row["page"], row["line_rank"]) if row else None


@dataclass(frozen=True)
class Source:
    sha256: str
    name: str
    size: int
    kind: str
    path: str

    def wire(self):
        return asdict(self)
