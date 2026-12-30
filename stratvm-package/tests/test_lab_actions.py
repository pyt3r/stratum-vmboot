from pathlib import Path

import pytest
from stratvm.errors import StratvmError
from stratvm.host.actions import ACTIONS_SCHEMA_URL, merge_lab_actions, render_actions
from stratvm.inventory import load_inventory

BASE = render_actions(load_inventory(Path(__file__).parent / "fixtures" / "inventory.toml"))
PATH = "vm/komodo/actions.json"


def error(extra):
    with pytest.raises(StratvmError) as caught:
        merge_lab_actions(BASE, extra)
    return str(caught.value)


def test_empty_file_adds_nothing():
    assert merge_lab_actions(BASE, {}) == BASE
    assert merge_lab_actions(BASE, {"$schema": ACTIONS_SCHEMA_URL}) == BASE


def test_rows_pass_through_as_written():
    action = {"script": "hello", "name": "greet", "arguments": {"count": 2}}
    procedure = {"name": "greet", "stages": [{"name": "one", "executions": []}]}
    extra = {"scripts": {"hello": "console.log(1)"}, "actions": [action], "procedures": [procedure]}
    merged = merge_lab_actions(BASE, extra)
    assert merged["scripts"]["hello"] == "console.log(1)"
    assert list(merged["actions"][-1]) == ["script", "name", "arguments"]
    assert merged["procedures"][-1] == procedure


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        ([], "The file must be an object."),
        ({"action": []}, "Unknown key action. Did you mean actions?"),
        ({"actions": {}}, "actions must be a list."),
        ({"scripts": {"a": 1}}, "scripts must map names to strings."),
        ({"actions": ["a"]}, "actions[0] must be an object."),
        ({"actions": [{"script": "run"}]}, "actions[0].name is required."),
        ({"actions": [{"name": "", "script": "run"}]}, "actions[0].name is empty."),
        (
            {"actions": [{"name": "a", "script": "run", "args": {}}]},
            "Unknown key actions[0].args.",
        ),
        (
            {"actions": [{"name": "a", "script": "run", "arguments": []}]},
            "actions[0].arguments must be an object.",
        ),
        ({"procedures": [{"name": "p", "stages": ["s"]}]}, "must be a list of objects."),
    ],
)
def test_shape_errors(extra, message):
    text = error(extra)
    assert text.startswith(f"{PATH}: ") and message in text


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        ({"scripts": {"run": "x"}}, "cannot replace the generated run script."),
        ({"scripts": {"a": ""}}, "scripts must be non-empty names and bodies."),
        ({"actions": [{"name": "a", "script": "nope"}]}, "action a names an unknown script."),
        ({"procedures": [{"name": "stratvm-p"}]}, "cannot use the reserved name stratvm-p."),
        ({"procedures": [{"name": "p"}, {"name": "p"}]}, "repeats the procedure name p."),
    ],
)
def test_rule_errors(extra, message):
    assert error(extra) == f"{PATH} {message}"


def test_every_problem_is_reported():
    text = error({"actions": [{}], "extra": 1})
    assert text.startswith(f"{PATH} has 3 problems:")
    text = error({"scripts": {"run": "x"}, "procedures": [{"name": "stratvm-p"}]})
    assert text.startswith(f"{PATH} has 2 problems:")
