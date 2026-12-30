"""Regenerate the JSON Schemas at the repo root from the declared fields.

Usage: make schema
"""

import json
from pathlib import Path

from stratvm.host.actions import actions_schema
from stratvm.inventory import inventory_schema

ROOT = Path(__file__).resolve().parents[1]
SCHEMAS = {"inventory.schema.json": inventory_schema, "actions.schema.json": actions_schema}


def render(name):
    return json.dumps(SCHEMAS[name](), indent=2) + "\n"


if __name__ == "__main__":
    for name in SCHEMAS:
        (ROOT / name).write_text(render(name))
