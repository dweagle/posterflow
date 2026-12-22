"""A workflow's steps have one source: what a new workflow starts with, and the one reader of saved steps."""
import json

import pytest

from models.workflow import Workflow, get_workflow_config
from util.workflow_steps import new_workflow_steps, saved_steps

BASE = "/api/posterflow"

NEW_WORKFLOW = {
    "idarr": {"enabled": False, "stop_on_error": False, "scope_indices": [], "sync_after_run": False},
    "sync_drives": {"enabled": True, "stop_on_error": True, "posters": True, "artwork": False},
    "rename_assets": {"enabled": True, "stop_on_error": True},
    "detect_unmatched": {"enabled": True, "stop_on_error": True},
    "border_replacer": {"enabled": False, "stop_on_error": True},
    "asset_upload": {"enabled": False, "stop_on_error": False},
    "cleanup_assets": {"enabled": True, "delete_unknown": False},
}

# Steps as earlier releases saved them, and shapes no release wrote
SAVED_SHAPES = [
    NEW_WORKFLOW,
    {},
    {step: values for step, values in NEW_WORKFLOW.items() if step not in ("idarr", "cleanup_assets")},
    {"sync_drives": {"enabled": True, "stop_on_error": False}, "rename_assets": {"enabled": True, "stop_on_error": False}},
    {"rename_posters": {"enabled": True, "stop_on_error": False}, "rename_artwork": {"enabled": False, "stop_on_error": True}},
    {"idarr": {"enabled": True, "stop_on_error": True, "scope_indices": [2, 0], "sync_after_run": True}},
    {"sync_drives": {"enabled": True}, "cleanup_assets": {}, "detect_unmatched": "on", "asset_upload": None},
    {"overlays": {"enabled": True, "stop_on_error": True}},
]


def test_a_new_workflow_starts_with_these_steps():
    assert new_workflow_steps() == NEW_WORKFLOW
    new_workflow_steps()["idarr"]["scope_indices"].append(1)
    assert new_workflow_steps() == NEW_WORKFLOW


def test_a_step_the_workflow_does_not_name_is_off():
    steps = saved_steps({"rename_assets": {"enabled": True, "stop_on_error": False}})

    assert steps["rename_assets"] == {"enabled": True, "stop_on_error": False}
    assert {name: step for name, step in steps.items() if name != "rename_assets"} == {
        name: {**step, "enabled": False} for name, step in NEW_WORKFLOW.items() if name != "rename_assets"
    }


def test_a_value_a_named_step_leaves_out_is_a_new_workflows():
    steps = saved_steps({"sync_drives": {"enabled": True}, "cleanup_assets": {}, "idarr": {"enabled": True}})

    assert steps["sync_drives"] == {"enabled": True, "stop_on_error": True, "posters": True, "artwork": False}
    assert steps["cleanup_assets"] == {"enabled": False, "delete_unknown": False}
    assert steps["idarr"] == {"enabled": True, "stop_on_error": False, "scope_indices": [], "sync_after_run": False}


@pytest.mark.parametrize("saved", [None, [], "steps", 3])
def test_steps_that_cannot_be_read_are_a_new_workflows(saved):
    assert saved_steps(saved) == NEW_WORKFLOW


def test_only_the_steps_and_values_a_workflow_has_are_kept():
    steps = saved_steps({"overlays": {"enabled": True}, "rename_assets": {"enabled": True, "stop_on_error": True, "posters": True}})

    assert list(steps) == list(NEW_WORKFLOW)
    assert steps["rename_assets"] == {"enabled": True, "stop_on_error": True}


def test_the_two_earlier_rename_steps_are_read_as_the_one():
    assert saved_steps({"rename_posters": {"enabled": False, "stop_on_error": False}, "rename_artwork": {"enabled": True}})["rename_assets"] == {
        "enabled": True, "stop_on_error": False,
    }
    kept = {"rename_assets": {"enabled": False, "stop_on_error": True}, "rename_posters": {"enabled": True, "stop_on_error": True}}
    assert saved_steps(kept)["rename_assets"] == {"enabled": False, "stop_on_error": True}


@pytest.mark.parametrize("given, read", [([2, 0.0, 3.0], [2, 0, 3]), ([1, "2", None, [3]], [1]), ("12", []), (4, []), (None, [])])
def test_idarr_scopes_are_read_as_whole_numbers(given, read):
    assert saved_steps({"idarr": {"enabled": True, "scope_indices": given}})["idarr"]["scope_indices"] == read


@pytest.mark.parametrize("saved", SAVED_SHAPES)
def test_steps_already_read_read_the_same(saved):
    assert saved_steps(saved_steps(saved)) == saved_steps(saved)


def test_the_list_shows_each_workflow_with_the_steps_its_run_takes(client, test_db):
    for number, saved in enumerate(SAVED_SHAPES):
        test_db.add(Workflow(name=f"Shape {number}", config=json.dumps(saved), is_default=number == 0))
    test_db.add(Workflow(name="Unreadable", config="{not json", is_default=False))
    test_db.commit()

    listed = client.get(f"{BASE}/workflows").json()

    assert len(listed) == len(SAVED_SHAPES) + 1
    for workflow in listed:
        assert workflow["config"] == get_workflow_config(test_db, workflow["id"]), workflow["name"]
    assert listed[-1]["config"] == NEW_WORKFLOW


def test_a_workflow_made_with_a_name_alone_is_saved_with_a_new_workflows_steps(client, test_db):
    made = client.post(f"{BASE}/workflows", json={"name": "Nightly"}).json()

    assert made["config"] == NEW_WORKFLOW
    assert json.loads(test_db.query(Workflow).one().config) == NEW_WORKFLOW


def test_a_run_with_no_workflow_saved_takes_a_new_workflows_steps(test_db):
    assert get_workflow_config(test_db) == NEW_WORKFLOW
    assert get_workflow_config(test_db, 9999) == NEW_WORKFLOW
