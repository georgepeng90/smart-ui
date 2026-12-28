"""核对分组提取的来源、参数、内部约束与替换后的实例。"""

from copy import deepcopy

import pytest

from smartui_mcp.control_groups import extract_group, replace_group, replace_groups
from smartui_mcp.layout_constraints import arrange_definition
from smartui_mcp.page_layouts import expand_preview_controls, iter_layout_nodes, validate_definition
from smartui_mcp.projects import ProjectError
from smartui_mcp.unity_recipes import resolve_recipes


def _page(key="sample", *, title="标题", asset="circle", x=4):
    background = {"id": f"{key}.bg", "kind": "image", "asset_id": "panel", "x": 0, "y": 0, "width": 84, "height": 32}
    row = {
        "id": f"{key}.row", "kind": "group", "component_id": "inset", "x": 2, "y": 2, "width": 80, "height": 28,
        "layout": {"direction": "row", "align": "center", "gap": 2, "padding": 1},
        "children": [
            {"id": f"{key}.art", "kind": "image", "asset_id": asset, "width": 12, "height": 12,
             "visual_offset": {"x": 0, "y": 1}},
            {"id": f"{key}.label", "kind": "text", "text_style_id": "caption", "text": title, "width": "fill",
             "height": 20, "align": "center", "wrap": False, "overflow": "shrink", "min_font_size": 10, "max_lines": 1},
            {"id": f"{key}.end", "kind": "control", "control_id": "mark", "width": 10, "height": 10,
             "parameters": {"graphic": "square", "title": "not-an-asset"}},
        ],
    }
    group = {"id": key, "kind": "group", "x": x, "y": 6, "width": 84, "height": 32,
             "layout": {"direction": "absolute"}, "component_id": "frame", "children": [background, row]}
    sibling = {"id": "other", "kind": "image", "asset_id": "other", "width": 16, "height": 16, "x": 4, "y": 6}
    return validate_definition(
        180, 48, "#101010", [group, sibling],
        checks={"allow_overlap": [[key, "other"], [row["id"], background["id"]]], "min_font_size": 9},
        unity_adaptation={
            key: {"pivot": [0, 1]}, "other": {"annotate": True}, row["id"]: {"pivot": [0.5, 0.5], "annotate": False},
            f"{key}.label": {"anchor_min": [0, 1], "anchor_max": [1, 1]},
        },
    )


def _extract(page):
    return extract_group(page, "sample", "entry", {"caption": "sample.label.text", "icon": "sample.art.asset_id"},
                         name="图文条目", description="可更换图像和标题", controls=_resolve())


def _resolve(definition=None, recipe=None):
    mark = {"id": "mark", "kind": "group", "x": 0, "y": 0, "width": 10, "height": 10,
            "layout": {"direction": "absolute"}, "children": [
                {"id": "image", "kind": "image", "width": 10, "height": 10, "x": 0, "y": 0, "asset_id": "circle"},
                {"id": "text", "kind": "text", "x": 0, "y": 0, "width": 10, "height": 10, "text": "标",
                 "text_style_id": "caption", "align": "left", "wrap": False, "overflow": "clip"}]}
    base, content = extract_group({"nodes": [mark]}, "mark", "mark", {"graphic": "image.asset_id", "title": "text.text"})
    state = {"images": dict.fromkeys(["panel", "circle", "square"]), "typography": {"styles": {"caption": {}}},
             "components": {"frame": {}, "inset": {}}}
    if definition is None:
        return resolve_recipes({"mark": base}, {"mark": content}, state)
    return resolve_recipes({"mark": base, "entry": definition}, {"mark": content, "entry": recipe}, state)


def test_extract_preserves_direct_sources_and_only_explicitly_exposes_values():
    page = _page()
    before = deepcopy(page)
    definition, recipe = _extract(page)
    assert definition["name"] == "图文条目" and definition["description"] == "可更换图像和标题"
    assert definition["source_component_ids"] == ["frame", "inset"]
    assert definition["asset_ids"] == ["circle", "panel", "square"]
    assert definition["text_style_ids"] == ["caption"]
    assert definition["dependencies"] == ["mark"]
    assert definition["layout"] == {"min_width": 84, "max_width": 84, "min_height": 32, "max_height": 32}
    assert definition["states"] == {} and recipe["button"] is None
    assert definition["parameters"].keys() == definition["slots"].keys() == {"caption", "icon"}
    assert recipe["slots"] == {"caption": {"node_id": "sample.label", "component": "text"},
                               "icon": {"node_id": "sample.art", "component": "image"}}
    assert recipe["root_layout"] == {"direction": "absolute"} and recipe["component_id"] == "frame"
    assert recipe["allow_overlap"] == [["sample.row", "sample.bg"]]
    assert recipe["unity_adaptation"].keys() == {"sample.row", "sample.label"}
    assert recipe["nodes"] == page["nodes"][0]["children"]
    item = _resolve(definition, recipe)["entry"]
    assert replace_group(page, "sample", "entry", item)[1]["parameters"] == {}
    recipe["nodes"][0]["asset_id"] = "changed"
    recipe["unity_adaptation"]["sample.row"]["pivot"][0] = 1
    assert page == before


def test_replace_other_group_preserves_order_local_coordinates_and_nested_instances():
    controls = _resolve(*_extract(_page()))
    page = _page("second", title="新标题", asset="square", x=72)
    page["checks"]["allow_overlap"][1].reverse()
    before = deepcopy((page, controls))
    result, instance, mapping = replace_group(page, "second", "entry", controls["entry"])
    assert instance == {"kind": "control", "id": "second", "control_id": "entry", "x": 72, "y": 6,
                        "width": 84, "height": 32, "parameters": {"caption": "新标题", "icon": "square"}}
    assert mapping == {f"second.{key}": f"second/sample.{key}" for key in ("row", "art", "bg", "label", "end")}
    assert result["nodes"] == [instance, page["nodes"][1]]
    assert result["checks"] == {"allow_overlap": [["second", "other"]], "min_font_size": 9}
    assert result["unity_adaptation"] == {"second": {"pivot": [0, 1]}, "other": {"annotate": True}}
    assert validate_definition(**result) == result
    state = {"unity_controls": controls}
    expanded = expand_preview_controls(state, result["nodes"])
    assert expanded.allow_overlap == [["second/sample.row", "second/sample.bg"]]
    assert expanded.unity_adaptation == {mapping[key]: value for key, value in page["unity_adaptation"].items()
                                         if key in mapping}

    def placed(definition):
        preview = expand_preview_controls(state, definition["nodes"])
        return arrange_definition(definition | {"nodes": preview.nodes}, control_sizes=preview.control_sizes)[0]

    expected = placed(page)
    for node in expected:
        base, slash, suffix = node["id"].partition("/")
        node["id"] = mapping.get(base, base) + slash + suffix
    assert placed(result) == expected
    result["nodes"][1]["x"] = 0
    assert (page, controls) == before


def test_preserves_flow_placement_and_required_values_even_when_defaults_are_equal():
    definition, recipe = _extract(_page())
    param = definition["parameters"]["caption"]
    param.update(required=True, slot_id="title")
    definition["slots"]["title"] = definition["slots"].pop("caption")
    recipe["slots"]["title"] = recipe["slots"].pop("caption")
    item = _resolve(definition, recipe)["entry"]
    page = _page()
    group, other = page["nodes"]
    del group["x"], group["y"]
    group["visual_offset"] = {"x": 0, "y": -1}
    outer = {"kind": "group", "id": "outer", "region": "canvas", "layout": {"direction": "row", "align": "center"},
             "children": [group]}
    page["nodes"] = [outer, other]
    page["checks"]["allow_overlap"][0] = ["outer", "other"]
    result, instance, _ = replace_group(validate_definition(**page), "sample", "entry", item)
    assert instance["parameters"] == {"caption": "标题"}
    assert instance["visual_offset"] == group["visual_offset"] and not instance.keys() & {"x", "y"}
    assert result["nodes"][0] == outer | {"children": [instance]}
    assert validate_definition(**result) == result


@pytest.mark.parametrize(("node_id", "field", "value"), [
    ("sample", "width", 96), ("sample", "component_id", "different"), ("sample", "layout", {"direction": "row"}),
    ("sample.bg", "asset_id", "square"), ("sample.row", "x", 3), ("sample.row", "component_id", "different"),
    ("sample.row", "layout.gap", 3), ("sample.art", "visual_offset.y", 0),
    ("sample.label", "text_style_id", "different"), ("sample.label", "align", "left"),
    ("sample.label", "min_font_size", 8), ("sample.label", "max_lines", 2),
    ("sample.end", "control_id", "another"), ("sample.end", "parameters.graphic", "circle"),
])
def test_matching_reports_unexposed_changes_at_the_original_node(node_id, field, value):
    item = _resolve(*_extract(_page()))["entry"]
    page = _page()
    node = next(node for node in iter_layout_nodes(page["nodes"]) if node["id"] == node_id)
    key, _, child = field.partition(".")
    if child:
        node[key][child] = value
    else:
        node[key] = value
    with pytest.raises(ProjectError, match=f"{node_id}.*{field}"):
        replace_group(page, "sample", "entry", item)


def test_matching_rejects_reordering_lost_children_adaptation_and_overlap_changes():
    item = _resolve(*_extract(_page()))["entry"]
    page = _page()
    row = page["nodes"][0]["children"][1]
    row["children"].reverse()
    with pytest.raises(ProjectError, match="sample.end"):
        replace_group(page, "sample", "entry", item)
    row["children"].pop()
    with pytest.raises(ProjectError, match="sample.row.children"):
        replace_group(page, "sample", "entry", item)
    for key, field, value in (("row", "annotate", True), ("row", "pivot", [1, 1]), ("label", "anchor_max", [0, 1])):
        page = _page()
        page["unity_adaptation"][f"sample.{key}"][field] = value
        with pytest.raises(ProjectError, match=f"sample.{key}.unity_adaptation.{field}"):
            replace_group(page, "sample", "entry", item)
    page = _page()
    page["checks"]["allow_overlap"].pop()
    with pytest.raises(ProjectError, match="sample.bg.*sample.row.*allow_overlap"):
        replace_group(page, "sample", "entry", item)


@pytest.mark.parametrize(("parameters", "message"), [
    ({"value": "sample.art.text"}, "sample.art.text.*text"),
    ({"value": "sample.label.text_style_id"}, "text_style_id"),
    ({"value": "sample.bg"}, "sample.bg"),
    ({"value": "other.asset_id"}, "other.*分组内部"),
    ({"first": "sample.label.text", "second": "sample.label.text"}, "second.*first.*重复"),
    ({"bad key": "sample.label.text"}, "公开参数名"), ({"value": None}, "value"), ([], "parameters"),
])
def test_rejects_invalid_parameter_paths_and_duplicate_targets(parameters, message):
    with pytest.raises(ProjectError, match=message):
        extract_group(_page(), "sample", "entry", parameters, controls=_resolve())


def test_preserves_references_when_a_child_uses_the_reserved_root_id():
    page = _page()
    group = page["nodes"][0]
    group["children"][0]["id"] = "root"
    group["children"][1]["children"][0]["id"] = "root.1"
    page["checks"]["allow_overlap"][1][1] = "root"
    page["unity_adaptation"]["root"] = {"annotate": False}
    definition, recipe = extract_group(page, "sample", "entry", {"bg": "root.asset_id"}, controls=_resolve())
    assert recipe["slots"]["bg"]["node_id"] == "root.2"
    assert recipe["unity_adaptation"]["root.2"] == {"annotate": False}
    assert recipe["allow_overlap"] == [["sample.row", "root.2"]]
    assert replace_group(page, "sample", "entry", _resolve(definition, recipe)["entry"])[2]["root"] == "sample/root.2"
    assert group["children"][0]["id"] == "root"


def test_rejects_unknown_or_non_fixed_groups_and_cross_boundary_rules():
    page = _page()
    for key, reason in (("missing", "missing"), ("other", "other.kind")):
        with pytest.raises(ProjectError, match=reason):
            extract_group(page, key, "entry", {})
    for field, value in (("width", "fill"), ("height", "fill"), ("region", "canvas")):
        page = _page()
        page["nodes"][0][field] = value
        with pytest.raises(ProjectError, match=f"sample.{field}"):
            extract_group(page, "sample", "entry", {})
    page = _page()
    with pytest.raises(ProjectError, match="sample.end.*mark.*制作定义"):
        extract_group(page, "sample", "entry", {})
    page["checks"]["allow_overlap"] = [["other", "sample.bg"]]
    with pytest.raises(ProjectError, match="other.*sample.bg.*allow_overlap"):
        extract_group(page, "sample", "entry", {}, controls=_resolve())


def test_default_root_matches_absolute_and_requires_the_same_overlap_rules():
    definition, recipe = _extract(_page())
    del recipe["root_layout"], recipe["allow_overlap"]
    item = _resolve(definition, recipe)["entry"]
    page = _page()
    with pytest.raises(ProjectError, match="sample.bg.*sample.row.*allow_overlap"):
        replace_group(page, "sample", "entry", item)
    page["checks"]["allow_overlap"].pop()
    assert replace_group(page, "sample", "entry", item)[1]["parameters"] == {}
    page["nodes"][0]["layout"]["direction"] = "overlay"
    for child in page["nodes"][0]["children"]:
        del child["x"], child["y"]
    page = validate_definition(**page)
    with pytest.raises(ProjectError, match="sample.layout.direction"):
        replace_group(page, "sample", "entry", item)


def test_batch_replaces_selected_groups_together_and_keeps_page_level_rules():
    page = _page("left")
    other = _page("right", title="更长的文字", asset="square", x=92)
    page["nodes"].append(other["nodes"][0])
    page["unity_adaptation"].update(other["unity_adaptation"])
    page["checks"]["allow_overlap"].extend([["left", "right"], ["right.bg", "right.row"]])
    page = validate_definition(**page)
    before = deepcopy(page)
    item = _resolve(*_extract(_page()))["entry"]
    result, matches = replace_groups(page, ["right", "left"], "entry", item)
    sequential, left, left_map = replace_group(page, "left", "entry", item)
    sequential, right, right_map = replace_group(sequential, "right", "entry", item)
    assert result == sequential
    assert matches == {"left": (left, left_map), "right": (right, right_map)}
    assert right["parameters"] == {"caption": "更长的文字", "icon": "square"}
    assert result["checks"]["allow_overlap"] == [["left", "other"], ["left", "right"]]
    assert result["unity_adaptation"].keys() == {"left", "right", "other"}
    assert page == before
    page["nodes"][-1]["width"] = 85
    with pytest.raises(ProjectError, match="right.width"):
        replace_groups(page, ["left", "right"], "entry", item)
    assert page["nodes"][0]["kind"] == "group"


def test_fixed_row_preserves_content_and_fill_sizes_and_only_allows_declared_text_changes():
    group = {
        "kind": "group", "id": "line", "width": 104, "height": 40, "x": 0, "y": 0,
        "layout": {"direction": "row", "padding": 4, "align": "center", "gap": 3, "justify": "end"},
        "children": [
            {"id": "start", "kind": "image", "width": "fill", "height": 12, "asset_id": "circle"},
            {"id": "end", "kind": "text", "width": "content", "height": 16, "align": "left", "overflow": "error",
             "text": "短", "text_style_id": "caption", "wrap": False},
        ],
    }
    page = validate_definition(104, 40, "#123456", [group])
    fixed = _resolve(*extract_group(page, "line", "entry", {}))["entry"]
    definition, recipe = extract_group(page, "line", "entry", {"value": "end.text"})
    assert recipe["root_layout"] == group["layout"]
    assert recipe["nodes"] == group["children"]
    assert definition["name"] == "entry" and definition["dependencies"] == []
    page["nodes"][0]["children"][1]["text"] = "多几个字"
    with pytest.raises(ProjectError, match="end.text"):
        replace_group(page, "line", "entry", fixed)
    controls = _resolve(definition, recipe)
    result, instance, _ = replace_group(page, "line", "entry", controls["entry"])
    assert instance["parameters"] == {"value": "多几个字"}
    expanded = expand_preview_controls({"unity_controls": controls}, result["nodes"]).nodes[0]
    assert expanded["layout"] == group["layout"]
    assert [node["width"] for node in expanded["children"]] == ["fill", "content"]
    assert expanded["children"][1]["text"] == "多几个字"
