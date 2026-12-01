from functools import lru_cache
import json
from pathlib import Path

from jsonschema import Draft202012Validator

ASSETS = Path(__file__).resolve().parent / "assets"


def asset(name):
    return (ASSETS / name).read_text(encoding="utf-8")


@lru_cache(maxsize=None)
def schema(name):
    return json.loads(asset(f"{name}.schema.json"))


@lru_cache(maxsize=None)
def validator(name):
    return Draft202012Validator(schema(name))
