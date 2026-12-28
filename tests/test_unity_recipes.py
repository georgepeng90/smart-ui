"""检验控件制作定义、覆盖和预览参数的纯数据约定。"""

from copy import deepcopy

import pytest

from smartui_mcp import unity_recipes
from smartui_mcp.control_groups import extract_group
from smartui_mcp.page_layouts import expand_preview_controls
from smartui_mcp.projects import ProjectError
from smartui_mcp.unity_recipes import control_preview, parse_recipe, resolve_recipes


def definition(**changes):
    return {
        "name": "控件", "description": "", "control_type": "button",
        "base_control_id": None, "dependencies": [], "source_component_ids": [],
        "asset_ids": [], "text_style_ids": [], "preview_asset_id": None,
        "layout": {"min_width": 1, "min_height": 1, "max_width": None, "max_height": None},
        "slots": {}, "parameters": {}, "states": {},
        **changes,
    }


def slot(kind):
    return {"kind": kind, "component_type": kind, "required": True, "description": ""}


def node(kind, identifier, **fields):
    return {"kind": kind, "id": identifier, "x": 0, "y": 0, "width": 100, "height": 20, **fields}


def recipe(*nodes, slots=None, button=None, kind="base"):
    return {"kind": kind, "width": 100, "height": 20, "nodes": list(nodes),
            "slots": slots or {}, "button": button}


@pytest.fixture
def button_inputs():
    state = {"typography": {"styles": {"label": {}}}, "images": {"bg": {}, "pressed": {}, "alt": {}},
             "components": {}}
    definitions = {
        "button": definition(
            slots={"title": slot("text"), "background": slot("image"), "click": slot("event")},
            parameters={
                "caption": {"slot_id": "title", "property": "text", "value_type": "string",
                            "required": True, "description": ""},
            },
            states={"pressed": {"background": "pressed"}},
        ),
        "alt": definition(base_control_id="button"),
        "wrapper": definition(dependencies=["alt"]),
        "unbuilt": definition(),
    }
    recipes = {
        "button": recipe(
            node("image", "bg", asset_id="bg"),
            node("text", "title", text="默认", text_style_id="label", align="center", wrap=False, overflow="error"),
            slots={
                "title": {"node_id": "title", "component": "text"},
                "background": {"node_id": "bg", "component": "image"},
                "click": {"node_id": "root", "component": "button"},
            },
            button={"target_graphic": "bg", "states": {"pressed": "pressed"}},
        ),
        "alt": {"kind": "variant", "overrides": [{"node_id": "bg", "property": "asset_id", "value": "alt"}]},
        "wrapper": recipe(node("control", "inner", control_id="alt", parameters={"caption": "嵌套"})),
    }
    return definitions, recipes, state


def test_resolves_nested_variant_and_applies_preview_parameters(button_inputs):
    definitions, recipes, state = button_inputs
    before = deepcopy(recipes)
    resolved = resolve_recipes(definitions, recipes, state)
    assert set(resolved) == {"button", "alt", "wrapper"}
    assert resolved["button"]["nodes"][0]["asset_id"] == "bg"
    preview = control_preview(resolved, "alt", {"caption": "实例"})
    assert (preview["width"], preview["height"]) == (100, 20)
    assert preview["nodes"][0]["asset_id"] == "alt"
    assert preview["nodes"][1]["text"] == "实例"
    assert set(preview["dependencies"]) == {"button", "alt"}
    assert set(resolved["wrapper"]["dependencies"]) == {"wrapper", "alt", "button"}
    assert control_preview(resolved, "wrapper", {})["nodes"][0]["kind"] == "control"
    assert resolved["alt"]["nodes"][1]["text"] == "默认"
    assert recipes == before


def test_variant_exposes_its_own_size_limits_and_tracks_only_relevant_changes(button_inputs):
    definitions, recipes, state = button_inputs
    fixed = {"min_width": 100, "max_width": 100, "min_height": 20, "max_height": 20}
    limits = {"min_width": 60, "max_width": None, "min_height": 10, "max_height": 28}
    definitions["button"]["layout"] = fixed
    definitions["alt"]["layout"] = limits
    resolved = resolve_recipes(definitions, recipes, state)
    assert resolved["button"]["layout"] == fixed
    assert resolved["alt"]["layout"] == limits
    preview = control_preview(resolved, "alt", {"caption": "实例"})
    assert preview["layout"] == limits
    preview["layout"]["min_width"] = 1
    assert resolved["alt"]["layout"]["min_width"] == 60
    limits["max_width"] = 200
    updated = resolve_recipes(definitions, recipes, state)
    assert updated["button"] == resolved["button"]
    assert updated["wrapper"]["dependencies"]["alt"] != resolved["wrapper"]["dependencies"]["alt"]


def test_preview_button_state_preserves_the_effective_normal_asset_and_is_local(button_inputs):
    definitions, recipes, state = button_inputs
    definitions["button"]["parameters"]["graphic"] = {
        "slot_id": "background", "property": "asset_id", "value_type": "asset_id",
        "required": False, "description": "",
    }
    controls = resolve_recipes(definitions, recipes, state)
    before = deepcopy(controls)
    params = {"caption": "实例"}
    assert control_preview(controls, "alt", params, button_state="normal")["nodes"][0]["asset_id"] == "alt"
    params["graphic"] = "bg"
    normal = control_preview(controls, "alt", params, button_state="normal")
    pressed = control_preview(controls, "alt", params, button_state="pressed")
    assert normal["nodes"][0]["asset_id"] == "bg"
    assert pressed["nodes"][0]["asset_id"] == "pressed"
    assert pressed["nodes"][1]["text"] == "实例"
    assert controls == before
    with pytest.raises(ProjectError, match="alt.*未声明.*disabled"):
        control_preview(controls, "alt", params, button_state="disabled")
    with pytest.raises(ProjectError, match="wrapper.*不是按钮.*normal"):
        control_preview(controls, "wrapper", {}, button_state="normal")


def test_variant_inherits_root_layout_and_adaptation_through_nested_dependencies(button_inputs):
    definitions, recipes, state = button_inputs
    button = recipes["button"]
    for child in button["nodes"]:
        del child["x"], child["y"]
        child["width"] = "fill"
    button["root_layout"] = {"direction": "overlay", "align": "center"}
    button["unity_adaptation"] = {"title": {"pivot": [0, 1]}}
    resolved = resolve_recipes(definitions, recipes, state)
    preview = control_preview(resolved, "alt", {"caption": "实例"})
    assert preview["root_layout"] == button["root_layout"]
    assert preview["unity_adaptation"] == button["unity_adaptation"]
    assert preview["nodes"][0]["asset_id"] == "alt"
    assert preview["nodes"][1]["text"] == "实例"
    preview["root_layout"]["align"] = "end"
    preview["unity_adaptation"]["title"]["pivot"][0] = 1
    assert resolved["alt"]["root_layout"] == button["root_layout"]
    assert resolved["alt"]["unity_adaptation"] == button["unity_adaptation"]
    for field in ("root_layout", "unity_adaptation"):
        changed = deepcopy(recipes)
        changed["button"][field] = preview[field]
        dependencies = resolve_recipes(definitions, changed, state)["wrapper"]["dependencies"]
        for key in ("button", "alt"):
            assert dependencies[key] != resolved["wrapper"]["dependencies"][key]


@pytest.mark.parametrize(("fields", "reason"), [
    ({"root_layout": {"direction": "row"}}, "多余.*x.*y"),
    ({"root_layout": {"direction": "absolute", "gap": 2}}, "absolute.*gap"),
    ({"component_id": ""}, "component_id"),
    ({"unity_adaptation": {"root": {"pivot": [1, 0]}}}, "root.*实例"),
    ({"unity_adaptation": {"missing": {"pivot": [1, 0]}}}, "现有布局节点"),
    ({"unity_adaptation": {"bg": {"anchor_min": [1, 0]}}}, "同时声明"),
    ({"unity_adaptation": {"title": {"pivot": [0, 2]}}}, "pivot"),
    ({"allow_overlap": [["bg", "missing"]]}, "allow_overlap.*现存节点"),
    ({"allow_overlap": [["bg", "title"], ["title", "bg"]]}, "allow_overlap.*重复节点对"),
])
def test_recipe_checks_root_children_and_local_adaptation(button_inputs, fields, reason):
    _, recipes, _ = button_inputs
    with pytest.raises(ProjectError, match=reason):
        parse_recipe(recipes["button"] | fields)


def test_variant_inherits_only_declared_overlap_pairs_and_invalidates_nested_preview(button_inputs):
    definitions, recipes, state = button_inputs
    recipes["button"]["root_layout"] = {"direction": "absolute"}
    before = resolve_recipes(definitions, recipes, state)
    recipes["button"]["allow_overlap"] = [["bg", "title"]]
    after = resolve_recipes(definitions, recipes, state)
    assert control_preview(after, "alt", {"caption": "标题"})["allow_overlap"] == [["bg", "title"]]
    assert after["wrapper"]["dependencies"] != before["wrapper"]["dependencies"]


def test_preserves_explicit_equal_variant_intent_in_semantic_digest(button_inputs):
    definitions, recipes, state = button_inputs
    recipes["alt"]["overrides"][0]["value"] = "bg"
    explicit = resolve_recipes(definitions, recipes, state)["alt"]
    recipes["alt"]["overrides"] = []
    inherited = resolve_recipes(definitions, recipes, state)["alt"]
    assert explicit["nodes"] == inherited["nodes"]
    assert explicit["dependencies"]["alt"] != inherited["dependencies"]["alt"]


def test_composite_variant_inherits_nested_dependencies_without_new_source_links(button_inputs):
    definitions, recipes, state = button_inputs
    definitions["wrapper-alt"] = definition(base_control_id="wrapper")
    recipes["wrapper-alt"] = {"kind": "variant", "overrides": []}
    resolved = resolve_recipes(definitions, recipes, state)
    assert resolved["wrapper-alt"]["nodes"] == resolved["wrapper"]["nodes"]
    assert set(resolved["wrapper-alt"]["dependencies"]) == {"wrapper-alt", "wrapper", "alt", "button"}

    definitions["wrapper-alt"]["dependencies"] = ["alt"]
    with pytest.raises(ProjectError, match="wrapper-alt.*dependencies 必须为空"):
        resolve_recipes(definitions, recipes, state)


def test_generated_variant_rejects_external_preview_as_an_editable_source(button_inputs):
    definitions, recipes, state = button_inputs
    recipes["button"]["kind"] = "external"
    with pytest.raises(ProjectError, match="alt.*只能继承工具生成.*button"):
        resolve_recipes(definitions, recipes, state)


@pytest.mark.parametrize("parameters, reason", [
    ({}, "缺少必需参数"), ({"extra": "不支持"}, "未公开参数"),
    ({"caption": 5}, "非空字符串"), ({"caption": ""}, "非空字符串"),
    ({"caption": "A\tB"}, "控制字符"),
])
def test_rejects_invalid_instance_parameters(button_inputs, parameters, reason):
    with pytest.raises(ProjectError, match=reason):
        control_preview(resolve_recipes(*button_inputs), "button", parameters)


@pytest.mark.parametrize("mutate, reason", [
    (lambda definitions, recipes: recipes["button"]["slots"].pop("title"), "制作槽位"),
    (lambda definitions, recipes: recipes["button"]["nodes"][0].update(asset_id="unknown"), "未登记的图像"),
    (lambda definitions, recipes: recipes["button"]["nodes"][1].update(text_style_id="unknown"), "未登记的文字样式"),
    (lambda definitions, recipes: recipes["button"]["button"]["states"].clear(), "公开状态一致"),
    (lambda definitions, recipes: recipes["alt"]["overrides"][0].update(node_id="title"), "无法覆盖节点"),
    (lambda definitions, recipes: definitions["wrapper"].update(dependencies=[]), "dependencies 不一致"),
    (lambda definitions, recipes: definitions["alt"]["layout"].update(max_width=99), "超出公开布局范围"),
    (lambda definitions, recipes: recipes.pop("button"), "缺少制作定义"),
])
def test_rejects_inconsistent_recipe_catalog(button_inputs, mutate, reason):
    definitions, recipes, state = button_inputs
    mutate(definitions, recipes)
    with pytest.raises(ProjectError, match=reason):
        resolve_recipes(definitions, recipes, state)


def test_external_preview_does_not_imply_actual_prefab_dependencies(button_inputs):
    definitions, recipes, state = button_inputs
    recipes["wrapper"]["kind"] = "external"
    definitions["wrapper"]["dependencies"] = ["unbuilt"]
    resolved = resolve_recipes(definitions, recipes, state)
    assert set(resolved["wrapper"]["dependencies"]) == {"wrapper", "alt", "button"}
    recipes["wrapper"]["nodes"][0]["control_id"] = "wrapper"
    with pytest.raises(ProjectError, match="形成循环"):
        resolve_recipes(definitions, recipes, state)


def test_parse_recipe_rejects_unknown_fields_reserved_id_and_duplicate_overrides(button_inputs):
    _, recipes, _ = button_inputs
    with pytest.raises(ProjectError, match="恰好包含"):
        parse_recipe({**recipes["button"], "layout": {}})
    with pytest.raises(ProjectError, match="保留的 root"):
        parse_recipe(recipe(node("image", "root", asset_id="bg")))
    overrides = recipes["alt"]["overrides"]
    with pytest.raises(ProjectError, match="重复声明"):
        parse_recipe({"kind": "variant", "overrides": overrides * 2})


def test_instances_reuse_static_validation_and_keep_independent_nodes(button_inputs, monkeypatch):
    checks = []
    validate = unity_recipes.validate_definition

    def record(**layout):
        checks.append(layout["nodes"][0]["id"])
        return validate(**layout)

    monkeypatch.setattr(unity_recipes, "validate_definition", record)
    controls = resolve_recipes(*button_inputs)
    assert sorted(checks) == ["bg", "bg", "inner"]
    before = deepcopy(controls)
    with monkeypatch.context() as check:
        check.setattr(unity_recipes, "_node_index", lambda nodes: pytest.fail("无覆盖的实例不需要节点索引"))
        first = control_preview(controls, "wrapper", {})
        second = control_preview(controls, "wrapper", {})
    first["nodes"][0]["parameters"]["caption"] = "修改"
    assert second["nodes"][0]["parameters"]["caption"] == "嵌套"
    nodes = [node("control", f"copy{i}", control_id="alt", parameters={"caption": str(i)}) for i in range(20)]
    expanded = expand_preview_controls({"unity_controls": controls}, nodes)
    assert [group["children"][1]["text"] for group in expanded.nodes] == [str(i) for i in range(20)]
    assert controls == before
    assert len(checks) == 3


@pytest.mark.parametrize(("layout", "width", "reason"), [
    ({"direction": "row", "align": "baseline"}, 100, "基线分组"),
    ({"direction": "row"}, "content", "content"),
])
@pytest.mark.parametrize("at_root", [True, False])
def test_multiline_overrides_check_the_immediate_group(button_inputs, layout, width, reason, at_root):
    definitions, recipes, state = button_inputs
    button = recipes["button"]
    title = button["nodes"][1]
    del title["x"], title["y"]
    title["width"] = width
    if at_root:
        button["root_layout"] = layout
        button["nodes"] = [title]
        button["button"] = None
        button["slots"] = {"title": button["slots"]["title"]}
        definitions["button"].update(slots={"title": slot("text")}, states={})
        recipes["alt"]["overrides"] = []
    else:
        button["nodes"][1] = node("group", "row", layout=layout, children=[title])
    state["unity_controls"] = resolve_recipes(definitions, recipes, state)
    instance = node("control", "copy", control_id="alt", parameters={"caption": "A\nB"})
    with pytest.raises(ValueError, match=f"copy.*alt.*caption.*title.*{reason}.*单行"):
        expand_preview_controls(state, [instance])

    recipes["wrapper"]["nodes"][0]["parameters"]["caption"] = "A\nB"
    with pytest.raises(ProjectError, match=f"wrapper.*inner.*alt.*caption.*title.*{reason}"):
        resolve_recipes(definitions, recipes, state)

    recipes["wrapper"]["nodes"][0]["parameters"]["caption"] = "嵌套"
    recipes["alt"]["overrides"].append({"node_id": "title", "property": "text", "value": "A\nB"})
    with pytest.raises(ProjectError, match=f"title.*{reason}.*单行"):
        resolve_recipes(definitions, recipes, state)


def test_fixed_width_text_outside_baseline_accepts_explicit_line_breaks(button_inputs):
    controls = resolve_recipes(*button_inputs)
    preview = control_preview(controls, "button", {"caption": "A\nB"})
    assert preview["nodes"][1]["text"] == "A\nB"


def test_nested_image_override_checks_format_and_registration(button_inputs):
    definitions, recipes, state = button_inputs
    definitions["button"]["parameters"]["graphic"] = {
        "slot_id": "background", "property": "asset_id", "value_type": "asset_id", "required": False, "description": "",
    }
    controls = resolve_recipes(definitions, recipes, state)
    for invalid in (42, "bad/id"):
        with pytest.raises(ProjectError, match="button.*graphic.*标识"):
            control_preview(controls, "button", {"caption": "A", "graphic": invalid})
    recipes["wrapper"]["nodes"][0]["parameters"]["graphic"] = "missing"
    with pytest.raises(ProjectError, match="wrapper.*inner.*bg.*未登记的图像 missing"):
        resolve_recipes(definitions, recipes, state)


def test_reuse_effective_catalog_when_resolving_recipes(button_inputs, monkeypatch):
    definitions, recipes, state = button_inputs
    expected = resolve_recipes(definitions, recipes, state)
    effective = unity_recipes.validate_catalog(definitions, state)
    monkeypatch.setattr(unity_recipes, "validate_catalog", lambda *_: pytest.fail("不应重复校验已解析的目录"))
    assert resolve_recipes({}, {}, state, effective={}) == {}
    assert resolve_recipes(definitions, recipes, state, effective=effective) == expected


def test_extraction_resolves_only_new_control_with_existing_nested_dependencies(button_inputs, monkeypatch):
    definitions, recipes, state = button_inputs
    state["unity_controls"] = resolve_recipes(definitions, recipes, state)
    before = deepcopy(state["unity_controls"])
    child = node("control", "content", control_id="wrapper", parameters={})
    layout = {"nodes": [node("group", "card", layout={"direction": "absolute"}, children=[child])]}
    definitions["new"], recipes["new"] = extract_group(layout, "card", "new", {}, controls=state["unity_controls"])
    effective = unity_recipes.validate_catalog(definitions, state)
    expected = resolve_recipes(definitions, recipes, state)["new"]
    monkeypatch.setattr(unity_recipes, "validate_catalog", lambda *_: pytest.fail("目录已校验"))
    monkeypatch.setattr(unity_recipes, "parse_recipe", lambda *_: pytest.fail("制作定义已校验"))
    monkeypatch.setattr(unity_recipes, "control_preview", lambda *_: pytest.fail("不需生成嵌套控件预览"))
    actual = unity_recipes.resolve_extracted_control("new", recipes["new"], effective, state)
    assert actual == expected
    assert set(actual["dependencies"]) == {"new", "wrapper", "alt", "button"}
    actual["nodes"][0]["parameters"]["extra"] = "test"
    assert recipes["new"]["nodes"][0]["parameters"] == {}
    assert state["unity_controls"] == before
