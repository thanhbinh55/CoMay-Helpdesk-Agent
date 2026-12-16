import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator, FormatChecker
from pydantic import TypeAdapter, ValidationError

from gomay.contracts import agent, knowledge, quality, shop

DATA = Path("docs/team/contracts")
SCHEMA = json.loads((DATA / "schema.json").read_text(encoding="utf-8"))
INVALID = json.loads((DATA / "invalid.json").read_text(encoding="utf-8"))


def adapter(key):
    for module in (agent, knowledge, shop, quality):
        if hasattr(module, key):
            return TypeAdapter(getattr(module, key))
    pytest.fail(f"Missing contract {key}")


def test_examples_match_schema(examples):
    Draft202012Validator.check_schema(SCHEMA)
    Draft202012Validator(SCHEMA, format_checker=FormatChecker()).validate(examples)
    for key, value in examples.items():
        if key[0].isupper():
            assert adapter(key).validate_python(value).model_dump(mode="json") == value
    for pair in examples["tool_examples"]:
        call = adapter("ToolCall").validate_python(pair["call"])
        result = adapter("ToolResult").validate_python(pair["result"])
        assert (call.name, call.call_id) == (result.name, result.call_id)
    for result in examples["stock_scenarios"]:
        adapter("ToolResult").validate_python(result)
    adapter("WriteCall").validate_python(examples["exchange_example"])


@pytest.mark.parametrize("case", INVALID, ids=[v["issue"] for v in INVALID])
def test_reject_invalid_examples(case):
    key = case["type"]
    schema = {**SCHEMA, "$ref": f"#/$defs/{key}"}
    assert not Draft202012Validator(schema, format_checker=FormatChecker()).is_valid(case["value"])
    with pytest.raises(ValidationError):
        adapter(key).validate_python(case["value"])
