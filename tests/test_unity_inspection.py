import copy
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from smartui_mcp.unity_cli import UnityCliClient, UnityCliError
from smartui_mcp.unity_inspection import compare_snapshots, compare_ui, inspect_ui


@pytest.fixture()
def project(tmp_path):
    (tmp_path / "Assets").mkdir()
    (tmp_path / "ProjectSettings").mkdir()
    (tmp_path / "ProjectSettings/ProjectVersion.txt").write_text("m_EditorVersion: 6000.3")
    (tmp_path / "Assets/Panel.prefab").write_text("original")
    return str(tmp_path)


def sample():
    return {"kind": "prefab", "ancestors": [], "nodes": [
        {"id": "p:4", "path": ".", "order": 0, "active_self": True, "active_chain": True,
         "components": [{"type": "Widget", "references": [
             {"property": "_frame", "target": {"id": "p:8", "node_id": "p:5", "path": "Frame", "type": "Image"}}
         ]}]},
        {"id": "p:5", "path": "Frame", "order": 0, "active_self": True, "active_chain": True,
         "components": [{"type": "Image", "enabled": False}],
         "image": {"enabled": False, "effective_enabled": False, "color": [1, 1, 1, 1],
                   "type": "Sliced", "raycast_target": False}}
    ]}


def test_snapshot_stays_local_and_image_activation_is_not_inferred_from_game_object(project):
    frame = sample()
    with patch.object(UnityCliClient, "inspect_ui", return_value={"prefab": frame, "is_playing": False}) as call:
        before = inspect_ui(project, prefab_path="Assets/Panel.prefab", limit=1)
        assert call.call_args.args[1] == {"prefab_path": "Assets/Panel.prefab", "root_path": "."}
        assert before["node_count"] == 2 and len(before["nodes"]) == 1
        assert Path(before["snapshot_path"]).is_relative_to(Path(project) / ".smartui/temp")
        frame["nodes"][1]["image"].update(enabled=True, effective_enabled=True)
        frame["nodes"][1]["components"][0]["enabled"] = True
        after = inspect_ui(project, prefab_path="Assets/Panel.prefab")
    report = compare_ui(project, before["snapshot_id"], after["snapshot_id"])
    assert report["review_counts"]["image_enabled"] == 1
    assert not any(row["field"] == "active_self" for row in report["changes"])
    assert not (Path(project) / "smart-ui").exists()
    assert (Path(project) / "Assets/Panel.prefab").read_text() == "original"
    Path(after["snapshot_path"]).write_text("{}")
    with pytest.raises(ValueError, match="被修改"):
        compare_ui(project, before["snapshot_id"], after["snapshot_id"])


def test_same_prefab_renamed_node_binding_and_missing_script():
    a = sample()
    b = copy.deepcopy(a)
    b["nodes"][1]["path"] = "Renamed"
    b["nodes"][1]["image"]["raycast_target"] = True
    b["nodes"][0]["components"][0]["references"][0]["missing"] = True
    b["nodes"][0]["components"].append({"missing": True})
    match, changes = compare_snapshots(a, b)
    assert match == "id"
    assert {row["review"] for row in changes} == {
        "hierarchy_changed", "binding_changed", "component_changed", "raycast_enabled"}


def test_instance_binding_keeps_path_ignores_session_ids_and_includes_ancestors():
    a = sample()
    a["ancestors"] = [{"id": "p:1", "path": "/Group", "components": [], "canvas_group": {"alpha": 1}}]
    b = copy.deepcopy(a)
    b["kind"] = "instance"
    b["ancestors"][0]["canvas_group"]["alpha"] = 0
    b["nodes"][0]["components"][0]["references"][0]["target"].update(id="session:3", node_id="session:6")
    match, changes = compare_snapshots(a, b)
    assert match == "path"
    assert [c["field"] for c in changes] == ["canvas_group.alpha"]
    b["nodes"].append(b["nodes"][1])
    with pytest.raises(ValueError, match="唯一定位"):
        compare_snapshots(a, b)


def test_reject_paths_outside_project(project):
    with pytest.raises(ValueError):
        inspect_ui(project, prefab_path="Assets/../private.prefab")
    with pytest.raises(ValueError):
        inspect_ui(project, hierarchy_path="Widget")
    with pytest.raises(ValueError):
        compare_ui(project, "../../elsewhere", "a" * 64)


@pytest.mark.parametrize("result_only", [True, False])
def test_cli_passes_only_fixed_script_and_preserves_nested_json(project, result_only):
    request = {"hierarchy_path": '/Canvas/文字 "A"'}
    cli = UnityCliClient()
    receipt = {"is_playing": True, "instance": sample()}
    execution = {"result": receipt}
    with patch.object(cli, "_inspect", return_value=({}, result_only)), patch.object(cli, "_run") as run:
        run.return_value = execution if result_only else {"data": {"result": execution}}
        assert cli.inspect_ui(project, request) == receipt
        args = run.call_args.args
        assert Path(args[args.index("--file") + 1]).name == "InspectUGUI.cs"
        assert json.loads(json.loads(args[args.index("--args") + 1])[0]) == request
        run.return_value = {"data": {}}
        with pytest.raises(UnityCliError, match="缺少 Unity") as exc:
            cli.inspect_ui(project, request)
        assert not exc.value.indeterminate


def test_prefab_parent_change_and_component_replacement_survive_equal_paths():
    a = sample()
    a["nodes"][1].update(parent="p:30")
    a["nodes"][1]["components"][0]["id"] = "p:8"
    b = copy.deepcopy(a)
    b["nodes"][1].update(parent="p:31")
    b["nodes"][1]["components"][0]["id"] = "p:9"
    _, changes = compare_snapshots(a, b)
    assert {c["review"] for c in changes} == {"hierarchy_changed", "component_changed"}


def test_moving_bound_target_preserves_binding():
    a = sample()
    b = copy.deepcopy(a)
    b["nodes"][1]["path"] = "Moved"
    b["nodes"][0]["components"][0]["references"][0]["target"]["path"] = "Moved"
    _, changes = compare_snapshots(a, b)
    assert [c["field"] for c in changes] == ["path"]
