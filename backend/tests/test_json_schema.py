import json

from backend.app.json_schema import strict_json_schema
from backend.app.schemas import ExtractedInvoice, MappingSpecPayload


def _objects(node):
    if isinstance(node, dict):
        if node.get("type") == "object" and "properties" in node:
            yield node
        for v in node.values():
            yield from _objects(v)
    elif isinstance(node, list):
        for v in node:
            yield from _objects(v)


def test_every_object_requires_all_properties_and_forbids_extras():
    for model in (ExtractedInvoice, MappingSpecPayload):
        schema = strict_json_schema(model)
        objects = list(_objects(schema))
        assert len(objects) >= 2  # root + nested line item / column mapping
        for obj in objects:
            assert obj["required"] == list(obj["properties"])
            assert obj["additionalProperties"] is False


def test_refs_are_inlined_and_defaults_dropped():
    text = json.dumps(strict_json_schema(ExtractedInvoice))
    assert "$ref" not in text and "$defs" not in text
    assert '"default"' not in text
    assert "line_items" in strict_json_schema(ExtractedInvoice)["required"]
