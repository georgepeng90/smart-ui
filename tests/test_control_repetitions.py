"""验证可复用分组的匹配范围、替换输入及跨页索引失效。"""

from copy import deepcopy
from pathlib import Path

import pytest

from smartui_mcp import control_repetitions
from smartui_mcp.control_editing import ControlEditor
from smartui_mcp.control_groups import extract_group
from smartui_mcp.control_repetitions import RepetitionIndex
from smartui_mcp.page_layouts import validate_definition
from smartui_mcp.projects import ProjectError, ProjectStore, spec_sha256
from smartui_mcp.unity import UnityStore
from smartui_mcp.unity_builds import UnityBuildStore
from smartui_mcp.unity_recipes import resolve_recipes
from test_compositions import text_node
from test_control_editing import _group, _versions
from test_control_groups import _page
from test_page_layouts import exported_project, image_node, project_font, save, typography_project, typography_spec
from test_review_workflow import project
from test_unity import persistent_files
from test_unity_builds import FakeCli


def _pair(key, text="A", image="button", x=0, width=48):
    return {"kind": "group", "id": key, "x": x, "y": 0, "width": width, "height": 30,
            "layout": {"direction": "absolute"}, "children": [
                image_node(f"{key}.art", x=0, y=0, asset_id=image),
                {"id": f"{key}.label", "kind": "text", "text": text, "text_style_id": "button-label",
                 "x": 0, "y": 0, "width": 48, "height": 30, "align": "center", "wrap": False, "overflow": "clip"},
            ]}


def _target(key, page="first"):
    return {"layout_id": page, "node_id": key}


def _record(definition):
    return {"definition": definition, "sha256": spec_sha256(definition)}


def _state(**pages):
    return {"layouts": {key: _record(value) for key, value in pages.items()}, "unity_controls": {}}


def _find(index, state, page=None, node=None):
    return index.find("root", state, page, node, 20, 0)["candidates"]


def test_find_preserves_stronger_subsets_and_supplies_real_edit_inputs(typography_project):
    store, context = typography_project
    root = context["project_root"]
    image = context["data"]["images"]["button"]
    current = store.register_image(root, context["revision"], "alt", "其他图像", image["path"],
                                   {"kind": "imported", "description": "另一图像"})
    first = save(store, current, [_pair("a"), _pair("b", x=4)], layout_id="first",
                 checks={"allow_overlap": [["a", "b"]]}, unity_adaptation={"a": {"pivot": [1, 1]}})
    assert first["reuse_suggestions"] == [
        {"match": "exact", "representative": _target("a"), "count": 2, "control_ids": []}]
    second = save(store, first, [_pair("c", "AA"), _pair("d", "A", "alt")], layout_id="second")
    assert [item["match"] for item in second["reuse_suggestions"]] == ["text"]
    files = persistent_files(Path(root))
    result = store.find_repetitions(root)
    assert result == ProjectStore().find_repetitions(root)
    assert result["project_root"] == root and result["revision"] == second["revision"]
    assert (result["total"], result["limit"], result["offset"]) == (3, 20, 0)
    text, exact, asset = result["candidates"]
    assert [(item["match"], item["count"]) for item in result["candidates"]] == [
        ("text", 3), ("exact", 2), ("asset", 4)]
    assert exact["targets"] == [_target("a"), _target("b")]
    assert not exact["parameters"] and not exact["differences"]
    assert list(text["parameters"].values()) == ["a.label.text"]
    assert set(asset["parameters"].values()) == {"a.art.asset_id", "a.label.text"}
    assert asset["targets"] == [*exact["targets"], _target("c", "second"), _target("d", "second")]
    assert asset["differences"] == [
        {**_target("c", "second"), "parameters": {"text_2": "AA"}},
        {**_target("d", "second"), "parameters": {"image_1": "alt"}},
    ]
    assert store.find_repetitions(root, limit=1, offset=1)["candidates"] == [exact]
    assert store.find_repetitions(root, offset=3)["candidates"] == []
    assert store.find_repetitions(root, "second")["total"] == 2
    focused, = store.find_repetitions(root, "second", "d")["candidates"]
    assert focused["representative"] == _target("d", "second")
    assert focused["targets"] == asset["targets"]
    assert set(focused["parameters"].values()) == {"d.art.asset_id", "d.label.text"}
    assert "reuse_suggestions" not in store.get_layout(root, "first")["layout"]
    assert persistent_files(Path(root)) == files

    editor = ControlEditor(UnityBuildStore(UnityStore(store), FakeCli()))
    created = editor.extract(**_versions(editor, root), **text["representative"], parameters=text["parameters"],
                             control_id="caption", replace_source=False, operation="apply")
    assert created["revision"] == second["revision"]
    known, = store.find_repetitions(root)["candidates"][2]["existing_controls"]
    assert known == {"control_id": "caption", "targets": text["targets"]}
    plan = editor.replace(**_versions(editor, root), **known)
    assert plan["replacements"][2]["instance"]["parameters"] == {"text_2": "AA"}
    editor.extract(**_versions(editor, root), **focused["representative"], parameters=focused["parameters"],
                   control_id="full", replace_source=False, operation="apply")
    result = store.find_repetitions(root)["candidates"][2]
    assert result["existing_controls"] == [known, {"control_id": "full", "targets": asset["targets"]}]
    replaced = editor.replace(**_versions(editor, root), **result["existing_controls"][1], operation="apply")
    assert len(replaced["replacements"]) == 4
    assert store.find_repetitions(root)["total"] == 0


def test_single_image_requires_a_matching_control_and_suggestions_are_limited(exported_project):
    store, context = exported_project
    root = context["project_root"]
    first = save(store, context, [_group("a"), _group("b", 21)])
    assert not first["reuse_suggestions"]
    assert store.find_repetitions(root)["total"] == 0
    editor = ControlEditor(UnityBuildStore(UnityStore(store), FakeCli()))
    for i in range(4):
        editor.extract(**_versions(editor, root), layout_id="screen", node_id="a", control_id=f"tile{i}",
                       parameters={}, replace_source=False, operation="apply")
    saved = save(store, first, [_group("one")])
    assert saved["reuse_suggestions"] == [{"match": "exact", "representative": _target("one", "screen"),
                                          "count": 1, "control_ids": ["tile0", "tile1", "tile2"]}]
    candidate, = store.find_repetitions(root)["candidates"]
    assert candidate["targets"] == [_target("one", "screen")]
    assert len(candidate["existing_controls"]) == 4


@pytest.mark.parametrize("change", [
    lambda group, row, page: group.update(width=85),
    lambda group, row, page: group.update(component_id="another"),
    lambda group, row, page: row.update(x=3),
    lambda group, row, page: row["layout"].update(gap=3),
    lambda group, row, page: row["children"].reverse(),
    lambda group, row, page: row["children"][0]["visual_offset"].update(y=2),
    lambda group, row, page: row["children"][1].update(text_style_id="another"),
    lambda group, row, page: row["children"][1].update(align="left"),
    lambda group, row, page: row["children"][2]["parameters"].update(title="another"),
    lambda group, row, page: page["checks"]["allow_overlap"].pop(),
    lambda group, row, page: page["unity_adaptation"]["b.row"].update(annotate=True),
])
def test_internal_changes_are_not_exposable_parameters(change):
    first, second = _page("a"), _page("b", x=60)
    second["checks"]["allow_overlap"][1].reverse()
    second["unity_adaptation"].pop("b")
    index = RepetitionIndex()
    candidate, = _find(index, _state(first=first, second=second), "first", "a")
    assert candidate["match"] == "exact"
    group = second["nodes"][0]
    change(group, group["children"][1], second)
    assert _find(index, _state(first=first, second=validate_definition(**second)), "first", "a") == []


def test_fixed_groups_in_a_flow_ignore_outer_offsets_and_skip_variable_size_ancestors():
    first = _pair("a")
    second = _pair("b")
    del second["x"], second["y"]
    second["visual_offset"] = {"x": 1, "y": -2}
    flexible = {"id": "flexible", "kind": "group", "width": "fill", "height": "fill",
                "layout": {"direction": "overlay", "align": "center", "justify": "center"}, "children": [second]}
    outer = {"id": "outer", "kind": "group", "region": "canvas", "layout": {"direction": "row"},
             "children": [flexible]}
    state = _state(first=validate_definition(64, 48, "#000000", [first]),
                   second=validate_definition(64, 48, "#000000", [outer]))
    candidate, = _find(RepetitionIndex(), state)
    assert candidate["targets"] == [_target("a"), _target("b", "second")]


@pytest.mark.parametrize(("arguments", "message"), [
    ({"limit": False}, "limit"), ({"limit": 0}, "limit"), ({"limit": 101}, "limit"),
    ({"offset": -1}, "offset"), ({"offset": True}, "offset"), ({"node_id": "a"}, "layout_id"),
    ({"layout_id": "other"}, "other"), ({"layout_id": "screen", "node_id": "missing"}, "missing"),
    ({"layout_id": "screen", "node_id": "a.art"}, "kind"),
])
def test_invalid_focus_and_page_ranges(arguments, message):
    state = _state(screen=validate_definition(64, 48, "#000000", [_pair("a")]))
    with pytest.raises(ProjectError, match=message):
        RepetitionIndex().find("root", state, arguments.get("layout_id"), arguments.get("node_id"),
                               arguments.get("limit", 20), arguments.get("offset", 0))


def test_refresh_only_indexes_changed_pages_and_discards_old_project_data(monkeypatch):
    nodes = [_pair(f"group{i}", width=48 + i % 10) for i in range(120)]
    definition = validate_definition(64, 48, "#000000", nodes)
    state = _state(**{f"page{i}": definition for i in range(50)})
    scanned = []
    original = control_repetitions._page_groups

    def record(layout_id, definition):
        scanned.append(layout_id)
        return original(layout_id, definition)

    monkeypatch.setattr(control_repetitions, "_page_groups", record)
    index = RepetitionIndex()
    suggestions = index.suggestions("root", state, "page0")
    assert len(suggestions) == 5 and all(item["count"] == 600 for item in suggestions)
    assert len(scanned) == 50
    scanned.clear()
    assert index.suggestions("root", state, "page0") == suggestions
    assert not scanned
    del state["layouts"]["page1"]
    state["layouts"]["page0"] = _record(validate_definition(64, 48, "#000000", [_pair("new")]))
    assert index.suggestions("root", state, "page0")[0]["count"] == 577
    assert scanned == ["page0"]
    assert len(_find(index, state)) == 10
    assert index.suggestions("other", _state(page0=definition), "page0")[0]["count"] == 12
    for i in range(control_repetitions._MAX_PROJECTS):
        assert not index.suggestions(f"other{i}", _state(page0=state["layouts"]["page0"]["definition"]), "page0")
    assert len(index._projects) == control_repetitions._MAX_PROJECTS and "root" not in index._projects
    scanned.clear()
    assert index.suggestions("root", state, "page0")[0]["count"] == 577
    assert len(scanned) == 49


def test_control_only_changes_refresh_matches_without_reindexing_pages(monkeypatch):
    page = validate_definition(64, 48, "#000000", [_pair("a")])
    state = _state(first=page)
    sources = {"images": {"button": {}}, "typography": {"styles": {"button-label": {}}}, "components": {}}
    definition, recipe = extract_group(page, "a", "tile", {})
    index = RepetitionIndex()
    assert not _find(index, state)
    monkeypatch.setattr(control_repetitions, "_page_groups", lambda *_: pytest.fail("不应重新索引页面"))
    for text, count in (("A", 1), ("AA", 0), ("A", 1)):
        changed = deepcopy(recipe)
        changed["nodes"][1]["text"] = text
        state["unity_controls"] = resolve_recipes({"tile": definition}, {"tile": changed}, sources)
        assert len(_find(index, state)) == count
    state["unity_controls"] = {}
    assert not _find(index, state)


def test_suggestions_prioritize_registered_controls_then_local_combinations_and_deduplicate():
    repeated = [_pair(f"cross{i}", width=49 + i) for i in range(6)]
    known = _pair("known", width=55)
    focus = validate_definition(64, 48, "#000000", [*repeated, known,
                                _pair("a"), _pair("b"), _pair("c", "AA"), _pair("d", image="alt")])
    other = validate_definition(64, 48, "#000000", repeated)
    state = _state(focus=focus, **{f"other{i}": other for i in range(10)})
    sources = {"images": {"button": {}}, "typography": {"styles": {"button-label": {}}}, "components": {}}
    definition, recipe = extract_group(focus, "known", "tile", {})
    state["unity_controls"] = resolve_recipes({"tile": definition}, {"tile": recipe}, sources)
    index = RepetitionIndex()
    suggestions = index.suggestions("root", state, "focus")
    assert suggestions[:2] == [
        {"match": "exact", "representative": _target("known", "focus"), "count": 1, "control_ids": ["tile"]},
        {"match": "text", "representative": _target("a", "focus"), "count": 3, "control_ids": []},
    ]
    assert len({hint["representative"]["node_id"] for hint in suggestions}) == 5
    assert [hint["count"] for hint in suggestions[2:]] == [11, 11, 11]
    candidates = _find(index, state, "focus")
    assert len(candidates) == 10 and candidates[-1]["match"] == "asset"
    assert [item["match"] for item in candidates if item["representative"]["node_id"] == "a"] == [
        "text", "exact", "asset"]

    definition, recipe = extract_group(focus, "c", "label", {})
    state["unity_controls"] = resolve_recipes({"label": definition}, {"label": recipe}, sources)
    assert index.suggestions("root", state, "focus")[0] == {
        "match": "text", "representative": _target("c", "focus"), "count": 3, "control_ids": ["label"]}


def test_one_changed_group_preserves_other_matches_and_does_not_rescan_nodes(monkeypatch):
    from smartui_mcp import control_groups

    nodes = [_pair(f"g{i}", text=f"L{i}") for i in range(160)]
    pairs = [[f"g{i}.art", f"g{i}.label"] for i in range(160)]
    page = validate_definition(64, 48, "#000000", nodes, checks={"allow_overlap": pairs})
    state = _state(first=page)
    definitions, recipes = {}, {}
    for i in range(40):
        control_id = f"tile{i}"
        parameters = {"caption": "g0.label.text"} if i == 0 else {}
        definitions[control_id], recipes[control_id] = extract_group(page, f"g{i}", control_id, parameters)
    sources = {"images": {"button": {}}, "typography": {"styles": {"button-label": {}}}, "components": {}}
    state["unity_controls"] = resolve_recipes(definitions, recipes, sources)
    index = RepetitionIndex()
    calls = []
    match = control_repetitions.match_sized_groups

    def record(scope, groups, control_id, item):
        (node_id, group), = groups.items()
        assert group["id"] == node_id
        assert scope["checks"]["allow_overlap"] == ((f"{node_id}.art", f"{node_id}.label"),)
        calls.append(node_id)
        return match(scope, groups, control_id, item)

    monkeypatch.setattr(control_groups, "iter_layout_nodes", lambda *_: pytest.fail("匹配不应重新查找节点"))
    monkeypatch.setattr(control_repetitions, "match_sized_groups", record)
    original = index.suggestions("root", state, "first")
    assert len(calls) == 160 * 40
    calls.clear()
    assert index.suggestions("root", state, "first") == original
    assert not calls
    changed = deepcopy(page)
    changed["nodes"][1]["children"][1]["text"] = "new"
    state["layouts"]["first"] = _record(changed)
    index.suggestions("root", state, "first")
    assert calls == ["g1"] * 40
    calls.clear()
    candidate, = _find(index, state)
    known = {item["control_id"]: item["targets"] for item in candidate["existing_controls"]}
    assert "tile1" not in known and len(known["tile0"]) == 160 and not calls
    state["layouts"]["first"] = _record(page)
    candidate, = _find(index, state)
    assert calls == ["g1"] * 40
    known = {item["control_id"]: item["targets"] for item in candidate["existing_controls"]}
    assert known["tile1"] == [_target("g1")]


def test_moving_and_renaming_groups_preserves_matches_until_nested_overlap_changes(monkeypatch):
    def layout(key):
        group = {"id": key, "kind": "group", "x": 0, "y": 0, "width": 52, "height": 32,
                 "layout": {"direction": "absolute"}, "children": [
                     _pair(f"{key}.row"), image_node(f"{key}.extra")]}
        return validate_definition(64, 48, "#000000", [group, image_node("outside")],
                                   checks={"allow_overlap": [[key, "outside"], [f"{key}.row", f"{key}.extra"],
                                                             [f"{key}.row.art", f"{key}.row.label"]]},
                                   unity_adaptation={f"{key}.row.art": {"pivot": [1, 0]}})

    page = layout("a")
    definition, recipe = extract_group(page, "a", "entry", {"label": "a.row.label.text"})
    sources = {"images": {"button": {}}, "typography": {"styles": {"button-label": {}}}, "components": {}}
    state = _state(first=page)
    state["unity_controls"] = resolve_recipes({"entry": definition}, {"entry": recipe}, sources)
    index = RepetitionIndex()
    calls = []
    match = control_repetitions.match_sized_groups

    def record(scope, groups, control_id, item):
        node_id, = groups
        calls.append((node_id, scope["checks"]["allow_overlap"]))
        return match(scope, groups, control_id, item)

    monkeypatch.setattr(control_repetitions, "match_sized_groups", record)
    first = _find(index, state, "first", "a")
    assert first[0]["existing_controls"] == [{"control_id": "entry", "targets": [_target("a")]}]
    assert calls == [("a", (("a.row.art", "a.row.label"), ("a.row", "a.extra")))]
    calls.clear()
    moved = layout("b")
    moved["checks"]["allow_overlap"].pop(0)
    moved["checks"]["allow_overlap"][1].reverse()
    state["layouts"] = {"other": _record(moved)}
    second = _find(index, state, "other", "b")
    assert second[0]["existing_controls"] == [{"control_id": "entry", "targets": [_target("b", "other")]}]
    assert not calls
    moved["checks"]["allow_overlap"].pop()
    state["layouts"]["other"] = _record(moved)
    assert _find(index, state, "other", "b") == []
    assert calls == [("b", (("b.row", "b.extra"),))]
