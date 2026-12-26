"""A small JSON Schema subset for tool arguments.

The same dicts are sent to the model as each tool's `parameters`, so it sees exactly what the gate enforces. Stricter
than JSON Schema on purpose: an object never accepts properties it does not declare (extra arguments are how a target
gets swapped), a bool is not an integer, and NaN/inf are not numbers. check_schema() refuses any keyword validate()
does not enforce, so a schema can never promise more than is checked."""
from __future__ import annotations

import math
import re


class SchemaError(ValueError):
    pass


TYPES = {"object": dict, "array": list, "string": str, "boolean": bool, "integer": int, "number": (int, float)}
KEYWORDS = {"type", "description", "enum", "maxLength", "pattern", "minimum", "maximum", "maxItems", "items",
            "properties", "required"}


def check_schema(schema: dict, path: str = "schema") -> None:
    if not isinstance(schema, dict):
        raise ValueError(f"{path}: not a dict")
    if schema.get("type") not in TYPES:
        raise ValueError(f"{path}: needs a type in {sorted(TYPES)}")
    if extra := set(schema) - KEYWORDS:
        raise ValueError(f"{path}: unsupported keywords {sorted(extra)}")
    if schema["type"] == "array":
        if "items" not in schema:
            raise ValueError(f"{path}: an array needs items")
        check_schema(schema["items"], f"{path}.items")
    for key, sub in schema.get("properties", {}).items():
        check_schema(sub, f"{path}.{key}")
    if "pattern" in schema:
        re.compile(schema["pattern"])
        # some servers check the same pattern as a JavaScript RegExp: Python-only syntax breaks the
        # tool there
        if re.search(r"\(\?[aiLmsux-]|\(\?P[<=>]|\\[AZ]", schema["pattern"]):
            raise ValueError(f"{path}: pattern uses Python-only regex syntax (inline flags, (?P, \\A, \\Z)")


def validate(schema: dict, value, path: str = "args"):
    t = schema["type"]
    if not isinstance(value, TYPES[t]) or (t in ("integer", "number") and isinstance(value, bool)):
        raise SchemaError(f"{path}: expected {'an ' if t[0] in 'aeiou' else 'a '}{t}")
    if isinstance(value, float) and not math.isfinite(value):
        raise SchemaError(f"{path}: must be a finite number")
    if "enum" in schema and not any(type(value) is type(e) and value == e for e in schema["enum"]):
        raise SchemaError(f"{path}: must be one of {schema['enum']}")
    if isinstance(value, str):
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            raise SchemaError(f"{path}: longer than {schema['maxLength']} characters")
        if "pattern" in schema and not re.fullmatch(schema["pattern"], value):
            raise SchemaError(f"{path}: does not match pattern {schema['pattern']}")
    if t in ("integer", "number"):
        if "minimum" in schema and value < schema["minimum"]:
            raise SchemaError(f"{path}: below minimum {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            raise SchemaError(f"{path}: above maximum {schema['maximum']}")
    if t == "array":
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            raise SchemaError(f"{path}: more than {schema['maxItems']} items")
        for i, item in enumerate(value):
            validate(schema["items"], item, f"{path}[{i}]")
    if t == "object":
        props = schema.get("properties", {})
        for key in schema.get("required", []):
            if key not in value:
                raise SchemaError(f"{path}: missing required '{key}'")
        for key, v in value.items():
            if key not in props:
                raise SchemaError(f"{path}: unexpected argument '{key}'")
            validate(props[key], v, f"{path}.{key}")
    return value
