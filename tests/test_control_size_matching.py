"""验证控件复用按页面分组实际尺寸匹配，仍受内部排版与替换等价性约束。"""

from pathlib import Path

import pytest

from smartui_mcp import control_repetitions
from smartui_mcp.control_editing import ControlEditor
from smartui_mcp.control_groups import extract_group, replace_group
from smartui_mcp.control_repetitions import RepetitionIndex
from smartui_mcp.page_layouts import validate_definition
from smartui_mcp.projects import ProjectError
from smartui_mcp.unity import UnityStore
from smartui_mcp.unity_builds import UnityBuildStore
from smartui_mcp.unity_inputs import BuildInputs
from smartui_mcp.unity_recipes import resolve_recipes
from test_control_editing import _group, _versions
from test_control_repetitions import _find, _pair, _state, _target
from test_page_layouts import exported_project, save
from test_review_workflow import project
from test_unity import persistent_files
from test_unity_builds import FakeCli


def test_find_and_replace_stretched_row_at_page_width(exported_project):
    store, context = exported_project
    root = context["project_root"]
    editor = ControlEditor(UnityBuildStore(UnityStore(store), FakeCli()))
    anchor = {"anchor_min": [0, 1], "anchor_max": [1, 1]}

    def row(key, width):
        return {"id": key, "kind": "group", "width": width, "height": 12, "x": 4, "y": 2,
                "layout": {"direction": "row"}, "children": [
                    {"id": f"{key}.art", "kind": "image", "asset_id": "button", "width": "fill", "height": 12}]}

    save(store, context, [row("sample", 80)], width=160, unity_adaptation={"sample.art": anchor})
    editor.extract(**_versions(editor, root), **_target("sample", "screen"), control_id="bar",
                   parameters={}, size_range={"min_width": 64, "max_width": 144}, operation="apply")
    saved = save(store, store.context(root), [row("wide", 120)], width=160, layout_id="first",
                 unity_adaptation={"wide.art": anchor, "wide": {"pivot": [0, 1]}})
    assert saved["reuse_suggestions"] == [
        {"match": "exact", "representative": _target("wide"), "count": 1, "control_ids": ["bar"]}]
    candidate, = store.find_repetitions(root, "first", "wide")["candidates"]
    known, = candidate["existing_controls"]
    assert known == {"control_id": "bar", "targets": [_target("wide")]}
    plan = editor.replace(**_versions(editor, root), **known)
    changed = editor.replace(**_versions(editor, root), **known, operation="apply")
    assert plan["replacements"] == changed["replacements"]
    page = store.get_layout(root, "first")["layout"]["definition"]
    assert page["nodes"] == [{"id": "wide", "kind": "control", "control_id": "bar", "width": 120,
                              "height": 12, "x": 4, "y": 2, "parameters": {}}]
    assert page["unity_adaptation"] == {"wide": {"pivot": [0, 1]}}
    with store._lock(Path(root)):
        inputs = BuildInputs(editor.builder.unity._read(Path(root)))
        assert inputs.flat_nodes("first")[0]["width"] == 120


def test_resized_absolute_child_must_still_pass_equivalence_before_writing(exported_project):
    store, context = exported_project
    root = context["project_root"]
    editor = ControlEditor(UnityBuildStore(UnityStore(store), FakeCli()))
    anchor = {"anchor_min": [0, 1], "anchor_max": [1, 1]}
    save(store, context, [_group("a"), _group("b", 22) | {"width": 28}],
         unity_adaptation={"a.art": anchor, "b.art": anchor})
    editor.extract(**_versions(editor, root), **_target("a", "screen"), control_id="tile", parameters={},
                   size_range={"max_width": 32}, operation="apply")
    before = persistent_files(Path(root))
    for operation in ("plan", "apply"):
        with pytest.raises(ProjectError, match="替换前后解析出的 nodes 不一致"):
            editor.replace(**_versions(editor, root), control_id="tile", targets=[_target("b", "screen")],
                           operation=operation)
    assert persistent_files(Path(root)) == before


def _controls(bounds):
    page = validate_definition(160, 48, "#000000", [_pair("sample", width=80)])
    sources = {"images": {"button": {}}, "typography": {"styles": {"button-label": {}}}, "components": {}}
    definitions, recipes = {}, {}
    for key, size_range in bounds.items():
        definitions[key], recipes[key] = extract_group(
            page, "sample", key, {"caption": "sample.label.text", "image": "sample.art.asset_id"}, size_range=size_range)
    return resolve_recipes(definitions, recipes, sources)


@pytest.mark.parametrize(("width", "height", "valid"), [
    (64, 30, True), (144, 240, True), (63, 30, False), (145, 30, False), (80, 29, False),
])
def test_search_and_replacement_honor_both_axes_and_exposed_values(width, height, valid):
    group = _pair("target", text="B", image="alt", width=width) | {"height": height}
    page = validate_definition(160, 256, "#000000", [group])
    state = _state(first=page)
    state["unity_controls"] = _controls({"bar": {"min_width": 64, "max_width": 144, "max_height": None}})
    item = state["unity_controls"]["bar"]
    candidates = _find(RepetitionIndex(), state)
    if valid:
        assert candidates[0]["existing_controls"] == [{"control_id": "bar", "targets": [_target("target")]}]
        _, instance, _ = replace_group(page, "target", "bar", item)
        assert instance["parameters"] == {"caption": "B", "image": "alt"}
        assert (instance["width"], instance["height"]) == (width, height)
    else:
        assert not candidates
        with pytest.raises(ProjectError, match="target.*公开布局范围"):
            replace_group(page, "target", "bar", item)


@pytest.mark.parametrize(("change", "message"), [
    (lambda page: page["nodes"][0]["children"][0].update(width=24), "target.art.width"),
    (lambda page: page.update(unity_adaptation={"target.art": {"anchor_max": [1, 1], "anchor_min": [0, 1]}}),
     "target.art.unity_adaptation"),
    (lambda page: page.update(checks={"allow_overlap": [["target.art", "target.label"]]}), "allow_overlap"),
])
def test_resizing_does_not_relax_child_constraints(change, message):
    page = validate_definition(160, 48, "#000000", [_pair("target", width=120)])
    change(page)
    page = validate_definition(**page)
    state = _state(first=page)
    state["unity_controls"] = _controls({"bar": {"max_width": 144}})
    assert not _find(RepetitionIndex(), state)
    with pytest.raises(ProjectError, match=message):
        replace_group(page, "target", "bar", state["unity_controls"]["bar"])


def test_only_eligible_sizes_reach_tree_matching_and_range_updates_clear_cached_results(monkeypatch):
    nodes = [_pair(f"g{i}", text=str(i), width=120) for i in range(30)]
    state = _state(first=validate_definition(160, 48, "#000000", nodes))
    index = RepetitionIndex()
    match, calls = control_repetitions.match_sized_groups, []
    size_matches, sizes = control_repetitions.control_size_matches, []

    def record_size(layout, width, height):
        sizes.append((width, height))
        return size_matches(layout, width, height)

    def record(scope, groups, control_id, item):
        calls.append(control_id)
        return match(scope, groups, control_id, item)

    monkeypatch.setattr(control_repetitions, "match_sized_groups", record)
    monkeypatch.setattr(control_repetitions, "control_size_matches", record_size)
    for maximum, expected in ((144, ["bar"]), (119, []), (None, ["bar"])):
        state["unity_controls"] = _controls({"fixed": {}, "narrow": {"max_width": 110}, "bar": {"max_width": maximum}})
        candidate, = _find(index, state)
        assert [item["control_id"] for item in candidate["existing_controls"]] == expected
        assert sizes == [(120, 30)] * 2
        assert calls == expected * len(nodes)
        calls.clear()
        sizes.clear()
        assert _find(index, state) == [candidate] and not calls and not sizes
