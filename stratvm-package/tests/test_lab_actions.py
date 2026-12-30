import json

import pytest
from helpers import INVENTORY
from stratvm.errors import StratvmError
from stratvm.host.actions import (
    ACTIONS_SCHEMA_URL,
    actions_schema,
    actions_text,
    merge_lab_actions,
    release_names,
    render_actions,
    render_procedures,
)
from stratvm.host.tasks import lab_actions_text, render_tasks, write_tasks
from stratvm.inventory import load_inventory
from stratvm.profile import init_lab

BASE = render_actions(INVENTORY)
PATH = "vm/komodo/actions.json"


def error(extra):
    with pytest.raises(StratvmError) as caught:
        merge_lab_actions(BASE, extra)
    return str(caught.value)


def write_lab_actions(root, payload):
    path = root / "vm" / "komodo" / "actions.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload) + "\n")
    return path


def home_status():
    return {
        "actions": [
            {
                "name": "home-status",
                "script": "run",
                "arguments": {"server": "lab-admin", "command": "true"},
            }
        ],
        "procedures": [
            {
                "name": "home-status",
                "stages": [
                    {
                        "name": "run",
                        "enabled": True,
                        "executions": [
                            {
                                "enabled": True,
                                "execution": {
                                    "type": "RunAction",
                                    "params": {"action": "home-status"},
                                },
                            }
                        ],
                    }
                ],
            }
        ],
    }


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


def test_inventory_without_a_core_vm_renders_no_actions(tmp_path):
    path = init_lab(tmp_path, platform="darwin")
    inventory = load_inventory(path)

    rendered = render_actions(inventory)

    assert rendered == {"scripts": {}, "actions": [], "procedures": []}
    assert render_procedures(inventory) == []
    assert release_names(inventory) == ()


def test_core_inventory_without_a_registry_still_renders_apply_procedures(tmp_path):
    path = init_lab(tmp_path, platform="darwin", core=True)
    inventory = load_inventory(path)

    rendered = render_actions(inventory)
    names = {row["name"] for row in rendered["procedures"]}

    assert "stratvm-apply-dev" in names
    assert "stratvm-apply-all" in names
    assert "stratvm-backup-registry" not in names


def test_actions_schema_points_at_the_lab_actions_file():
    document = actions_schema()

    assert document["$id"] == ACTIONS_SCHEMA_URL
    assert "actions" in document["properties"]


def test_tasks_without_a_core_vm_include_every_guest(tmp_path):
    path = init_lab(tmp_path, platform="darwin")
    inventory = load_inventory(path)

    labels = [task["label"] for task in render_tasks(inventory)["tasks"]]

    assert "Create VM dev" in labels
    assert "View VMs" in labels


def test_tasks_check_covers_both_files(lab_root):
    inventory = load_inventory(lab_root / "vm" / "inventory.toml")
    write_tasks(lab_root, inventory)

    write_tasks(lab_root, inventory, check=True)
    (lab_root / "vm" / "guest" / "komodo" / "actions.json").write_text("{}\n")

    with pytest.raises(StratvmError, match="actions.json"):
        write_tasks(lab_root, inventory, check=True)


def test_lab_actions_merge_and_keep_generated_bytes(lab_root):
    inventory = load_inventory(lab_root / "vm" / "inventory.toml")
    write_tasks(lab_root, inventory)
    generated = lab_root / "vm" / "guest" / "komodo" / "actions.json"
    assert generated.read_text() == actions_text(inventory)
    write_lab_actions(lab_root, home_status())

    write_tasks(lab_root, inventory)

    payload = json.loads(generated.read_text())
    names = {row["name"] for row in payload["actions"]}
    assert "home-status" in names
    assert "stratvm-pull-images-admin" in names
    assert payload["scripts"]["run"]
    assert generated.read_text() == lab_actions_text(lab_root, inventory)


@pytest.mark.parametrize(
    ("payload", "match"),
    [
        (
            {
                "actions": [
                    {
                        "name": "stratvm-custom",
                        "script": "run",
                        "arguments": {"server": "lab-admin", "command": "true"},
                    }
                ]
            },
            "reserved",
        ),
        (
            {
                "actions": [
                    {
                        "name": "stratvm-pull-images-admin",
                        "script": "run",
                        "arguments": {"server": "lab-admin", "command": "true"},
                    }
                ]
            },
            "reserved",
        ),
        (
            {
                "actions": [
                    {
                        "name": "home-status",
                        "script": "run",
                        "arguments": {"server": "lab-admin", "command": "true"},
                    },
                    {
                        "name": "home-status",
                        "script": "run",
                        "arguments": {"server": "lab-admin", "command": "true"},
                    },
                ]
            },
            "repeats",
        ),
    ],
    ids=["reserved-prefix", "reserved-generated", "duplicate-action"],
)
def test_lab_actions_reject_reserved_and_duplicate_names(lab_root, payload, match):
    inventory = load_inventory(lab_root / "vm" / "inventory.toml")
    write_lab_actions(lab_root, payload)

    with pytest.raises(StratvmError, match=match):
        write_tasks(lab_root, inventory)


def test_lab_actions_reject_invalid_json(lab_root):
    inventory = load_inventory(lab_root / "vm" / "inventory.toml")
    path = lab_root / "vm" / "komodo" / "actions.json"
    path.parent.mkdir(parents=True)
    path.write_text("{")

    with pytest.raises(StratvmError, match="Could not read"):
        write_tasks(lab_root, inventory)
