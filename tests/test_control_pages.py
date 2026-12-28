"""验证控件实例的静态布局、预览与依赖记录。"""

from copy import deepcopy
import json
from pathlib import Path

import pytest

from smartui_mcp.page_builds import build_page, verify_build
from smartui_mcp.page_dependencies import matches_unity_controls, page_source_issues
from smartui_mcp.page_layouts import resolve_definition, validate_definition
from smartui_mcp.page_variants import preview_layout_variants
from smartui_mcp.projects import ProjectError, spec_sha256
from smartui_mcp.unity import UnityStore
from smartui_mcp.unity_builds import UnityBuildStore
from test_component_usage import usage
from test_compositions import text_node
from test_page_layouts import exported_project, image_node, label, project_font, save, typography_project, typography_spec
from test_review_workflow import project
from test_unity import button_definition
from test_unity_recipes import definition as control_definition


def control(instance_id, control_id="button.primary", **fields):
    return {"id": instance_id, "kind": "control", "control_id": control_id,
            "width": 44, "height": 34, "parameters": {}, **fields}


def fixed_layout(width, height):
    return {"min_width": width, "max_width": width, "min_height": height, "max_height": height}


@pytest.fixture
def control_state(typography_project, label):
    _, context = typography_project
    state = context["data"]
    state["unity_controls"] = {
        "button.primary": {
            "width": 44, "height": 34, "layout": fixed_layout(44, 34), "button": None,
            "nodes": [
                image_node("background", x=0, y=0, width=44, height=34),
                {**label, "x": 0, "y": 2, "width": 44, "wrap": False, "text": "A"},
            ],
            "slots": {"title": {"node_id": "label", "component": "text"}},
            "parameters": {"caption": {"slot_id": "title", "property": "text", "value_type": "string",
                                       "required": False, "description": "按钮标题"}},
            "dependencies": {"button.primary": "1" * 64},
        }
    }
    return context["project_root"], state


def test_same_control_has_separate_preview_text_and_keeps_static_instance_tree(control_state):
    _, state = control_state
    nodes = [{"id": "actions", "kind": "group", "x": 4, "y": 3, "width": 94, "height": 38,
              "layout": {"direction": "row", "padding": 2, "gap": 2},
              "children": [control("accept", parameters={"caption": "A A"}), control("cancel", width="fill")]}]
    definition = validate_definition(110, 48, "#123456", nodes)
    before = deepcopy(definition)
    resolved = resolve_definition(state, definition, include_layout_tree=True)
    assert definition == before
    assert [(node["id"], node["x"], node["y"]) for node in resolved["nodes"]] == [
        ("accept/background", 6, 5), ("accept/label", 6, 7),
        ("cancel/background", 52, 5), ("cancel/label", 52, 7),
    ]
    assert [node["text"] for node in resolved["nodes"] if node["kind"] == "text"] == ["A A", "A"]
    actions = resolved["layout_tree"][0]
    assert actions["children"] == [
        control("accept", x=6, y=5, parameters={"caption": "A A"}),
        control("cancel", x=52, y=5),
    ]
    assert "control_dependencies" in resolved


def test_nested_control_uses_instance_namespace_and_transitive_snapshot_dependencies(control_state):
    root, state = control_state
    dependencies = {"button.primary": "1" * 64, "card.actions": "2" * 64}
    state["unity_controls"]["card.actions"] = {
        "layout": fixed_layout(48, 38), "button": None,
        "width": 48, "height": 38, "nodes": [control("button", x=2, y=2, parameters={"caption": "A A"})],
        "slots": {}, "parameters": {}, "dependencies": dependencies,
    }
    nodes = [control("card", "card.actions", x=2, y=2, width=48, height=38)]
    definition = validate_definition(64, 48, "#123456", nodes)
    build = build_page(root, "screen", spec_sha256(definition), resolve_definition(state, definition))
    verify_build(build)
    assert build["control_dependencies"] == dependencies
    assert [node["id"] for node in build["nodes"]] == ["card/button/background", "card/button/label"]
    assert build["renderer"]["warnings"] == [
        {"type": "content_overlap", "group_id": "card/button",
         "nodes": [{"id": "card/button/background", "kind": "image"},
                   {"id": "card/button/label", "kind": "text"}]}
    ]
    inputs = json.loads(Path(build["files"]["inputs"]["path"]).read_text(encoding="utf-8"))
    assert inputs["control_dependencies"] == dependencies
    assert matches_unity_controls(state, build)
    state["unity_controls"]["button.primary"]["dependencies"]["button.primary"] = "3" * 64
    assert not matches_unity_controls(state, build)
    verify_build(build)


def test_canvas_child_fills_only_its_control_and_overlap_rules_stay_local(control_state):
    root, state = control_state
    state["unity_controls"]["button.primary"].update(
        root_layout={"direction": "absolute"}, allow_overlap=[["background", "label"]])
    state["unity_controls"]["card"] = {
        "layout": fixed_layout(48, 38), "button": None,
        "width": 48, "height": 38, "slots": {}, "parameters": {}, "dependencies": {"card": "2" * 64},
        "nodes": [{"id": "surface", "kind": "group", "region": "canvas",
                   "layout": {"direction": "absolute"}, "children": [control("button", x=2, y=2)]}],
    }
    nodes = [control(key, "card", x=x, y=3, width=48, height=38) for key, x in (("a", 2), ("b", 48))]
    checks = {"allow_overlap": [["a", "b"]], "visual_alignment_tolerance": 3}
    definition = validate_definition(100, 48, "#123456", nodes, checks=checks)
    before = deepcopy(state["unity_controls"])
    resolved = resolve_definition(state, definition)
    assert state["unity_controls"] == before
    assert definition["checks"] == checks
    groups = {group["id"]: group for group in resolved["layout_groups"]}
    assert groups["a/surface"]["box"] == [2, 3, 48, 38]
    assert groups["b/surface"]["box"] == [48, 3, 48, 38]
    assert resolved["checks"] == {"visual_alignment_tolerance": 3, "allow_overlap": [
        ["a", "b"], ["a/button/background", "a/button/label"], ["b/button/background", "b/button/label"]]}
    build = build_page(root, "cards", spec_sha256(definition), resolved)
    assert build["renderer"]["warnings"] == []


@pytest.mark.parametrize("layout", [
    {"direction": "row", "align": "center", "justify": "space-between", "gap": 3, "padding": 2},
    {"direction": "column", "align": "end", "justify": "center", "gap": 2, "padding": 2},
    {"direction": "overlay", "align": "center", "justify": "end", "padding": 2},
    {"direction": "absolute", "padding": 2},
])
def test_control_preserves_group_arrangement_and_instance_placement(control_state, layout):
    _, state = control_state
    children = [{"id": key, "kind": "image", "asset_id": "button", "width": 12, "height": 10}
                for key in ("one", "two")]
    if layout["direction"] == "absolute":
        children[0].update(x=0, y=0)
        children[1].update(x=14, y=12)
    else:
        children[1]["width"] = "fill"
    state["unity_controls"]["pair"] = {
        "layout": fixed_layout(44, 34), "button": None,
        "width": 44, "height": 34, "root_layout": layout, "nodes": children,
        "slots": {}, "parameters": {}, "dependencies": {"pair": "a" * 64},
    }
    placement = {"width": 44, "height": 34, "visual_offset": {"x": 0, "y": 1}}
    outer = {"id": "outer", "kind": "group", "x": 2, "y": 2, "width": 56, "height": 42,
             "layout": {"direction": "row", "align": "center", "justify": "end"}}
    group = {"id": "pair", "kind": "group", **placement, "layout": layout, "children": children}
    instance = control("pair", "pair", **placement)

    def resolve(child):
        definition = validate_definition(64, 48, "#123456", [outer | {"children": [child]}])
        return resolve_definition(state, definition, include_layout_tree=True)

    original, expanded = resolve(group), resolve(instance)
    assert expanded["layout_groups"][1] == original["layout_groups"][1] | {"node_ids": ["pair/one", "pair/two"]}
    assert expanded["nodes"] == [node | {"id": f"pair/{node['id']}"} for node in original["nodes"]]
    assert expanded["layout_tree"][0]["children"] == [control("pair", "pair", x=14, y=5)]


def test_page_snapshot_inherits_root_usage_and_scopes_nested_adaptations(exported_project, usage):
    store, context = exported_project
    root = context["project_root"]
    spec = context["data"]["components"]["sample"]["spec"]
    context = store.define_component(root, context["revision"], "shared", "通用边距", spec | {"usage": usage})
    builder = UnityBuildStore(UnityStore(store))
    icon_settings = {"pivot": [0.5, 1], "annotate": True}
    nested_settings = {"anchor_min": [0, 1], "anchor_max": [1, 1]}
    button = {"kind": "base", "width": 44, "height": 34, "button": None, "slots": {},
              "root_layout": {"direction": "row", "align": "center", "gap": 2}, "component_id": "shared",
              "nodes": [{"kind": "image", "id": "icon", "asset_id": "button", "width": 8, "height": 12},
                        {"kind": "image", "id": "end", "asset_id": "button", "width": "fill", "height": 12}],
              "unity_adaptation": {"icon": icon_settings}}
    current = builder.define_recipe(root, None, "button", button, definition=control_definition())
    current = builder.define_recipe(root, current["revision"], "alt", {"kind": "variant", "overrides": []},
                                    definition=control_definition(base_control_id="button"),
                                    expected_registry_revision=current["registry_revision"])
    wrapper = {"kind": "base", "width": 48, "height": 38, "button": None, "slots": {},
               "root_layout": {"direction": "column", "padding": 2}, "nodes": [control("inner", "alt")],
               "unity_adaptation": {"inner": nested_settings}}
    builder.define_recipe(root, current["revision"], "wrapper", wrapper,
                          definition=control_definition(dependencies=["alt"]),
                          expected_registry_revision=current["registry_revision"])
    instances = [control(key, "wrapper", x=x, y=1, width=48, height=38) for key, x in (("first", 2), ("second", 54))]
    page_settings = {"first": {"pivot": [0, 0]}}
    saved = save(store, context, instances, width=108, unity_adaptation=page_settings)
    built = store.build_layout(root, saved["revision"], "screen")
    snapshot = built["page_build"]
    verify_build(snapshot)
    assert snapshot["unity_adaptation"] == {
        **page_settings, "first/inner": nested_settings, "second/inner": nested_settings,
        "first/inner/icon": icon_settings, "second/inner/icon": icon_settings,
    }
    assert [(node["id"], node["x"], node["y"], node["width"]) for node in snapshot["nodes"]] == [
        ("first/inner/icon", 9, 13, 8), ("first/inner/end", 19, 13, 20),
        ("second/inner/icon", 61, 13, 8), ("second/inner/end", 71, 13, 20),
    ]
    assert snapshot["component_usage"]["first/inner"]["padding"] == usage["padding"]
    assert store.page_dependencies(root)["components"]["shared"]["uses"] == [
        {"layout_id": "screen", "node_id": "first/inner"}, {"layout_id": "screen", "node_id": "second/inner"}]
    assert store.get_layout(root, "screen")["layout"]["definition"]["unity_adaptation"] == page_settings
    usage["padding"]["left"] += 1
    store.define_component(root, built["revision"], "shared", "通用边距", spec | {"usage": usage})
    assert store.page_dependencies(root)["pages"]["screen"]["stale_reasons"] == ["component_usage_changed"]


def test_control_images_participate_in_current_export_checks(control_state):
    _, state = control_state
    issue = {"asset_id": "button", "reason": "export_run_changed"}
    assert page_source_issues(state, [control("accept", x=0, y=0)], {"button": issue}) == [issue]


def test_fixed_control_honors_its_size_range_and_keeps_business_bindings_separate(control_state):
    _, state = control_state
    with pytest.raises(ValueError, match="accept.*bindings"):
        validate_definition(64, 48, "#123456", [control("accept", x=0, y=0, bindings={})])
    definition = validate_definition(64, 48, "#123456", [control("accept", x=0, y=0, width=40)])
    with pytest.raises(ValueError, match="accept.*40×34.*44×34"):
        resolve_definition(state, definition)
    definition = validate_definition(64, 48, "#123456", [control("accept", x=0, y=0, parameters={"unused": "A"})])
    with pytest.raises(ValueError, match="accept.*unused"):
        resolve_definition(state, definition)


@pytest.fixture
def page_with_button(typography_project, label):
    store, context = typography_project
    root = context["project_root"]
    definition = button_definition()
    definition["text_style_ids"] = ["button-label"]
    definition["parameters"]["caption"]["required"] = False
    unity = UnityStore(store)
    unity.define_control(root, None, "button.primary", definition)
    builder = UnityBuildStore(unity)
    caption = {**label, "x": 0, "y": 2, "width": 44, "wrap": False, "text": "A"}
    recipe = {"kind": "base", "width": 44, "height": 34, "button": None,
              "slots": {"label": {"node_id": "label", "component": "text"}},
              "nodes": [image_node("background", x=0, y=0, width=44, height=34), caption]}
    construction = builder.define_recipe(root, None, "button.primary", recipe)

    saved = save(store, context, [control("accept", x=2, y=2)])
    return store, saved, builder, construction, recipe


def test_change_button_size_then_adjust_its_page_without_removing_the_instance(page_with_button):
    store, saved, builder, construction, recipe = page_with_button
    root = saved["project_root"]
    built = store.build_layout(root, saved["revision"], "screen")
    registry = builder.unity.context(root)
    definition = registry["controls"]["button.primary"]["definition"] | {"layout": fixed_layout(46, 34)}
    builder.define_recipe(root, construction["revision"], "button.primary", recipe | {"width": 46},
                          definition=definition, expected_registry_revision=registry["revision"])
    assert store.page_dependencies(root)["pages"]["screen"]["stale_reasons"] == ["unity_controls_changed"]
    with pytest.raises(ValueError, match="accept.*44×34.*46×34"):
        store.build_layout(root, built["revision"], "screen")
    with pytest.raises(ValueError, match="accept.*44×34.*46×34"):
        save(store, built, [control("accept", x=2, y=2)])
    updated = save(store, built, [control("accept", x=2, y=2, width=46)])
    assert store.build_layout(root, updated["revision"], "screen")["is_current"]


def test_rebuild_reuses_the_instance_size_when_the_new_design_still_allows_it(page_with_button):
    store, saved, builder, construction, recipe = page_with_button
    root = saved["project_root"]
    built = store.build_layout(root, saved["revision"], "screen")
    verify_build(built["page_build"])
    recipe.update(width=50, unity_adaptation={
        "background": {"anchor_min": [0, 0], "anchor_max": [1, 1]},
        "label": {"anchor_min": [0.5, 0.5], "anchor_max": [0.5, 0.5]},
    })
    recipe["nodes"][0].update(width=50)
    recipe["nodes"][1].update(x=3)
    builder.define_recipe(root, construction["revision"], "button.primary", recipe)
    assert not store.get_page_build(root, "screen")["is_current"]
    rebuilt = store.build_layout(root, built["revision"], "screen")
    assert rebuilt["is_current"]
    assert store.get_layout(root, "screen")["layout"] == saved["layout"]
    assert rebuilt["page_build"]["control_dependencies"] != built["page_build"]["control_dependencies"]
    verify_build(rebuilt["page_build"])
    assert rebuilt["page_build"]["files"]["overview"]["sha256"] == built["page_build"]["files"]["overview"]["sha256"]
    for build in (built, rebuilt):
        assert [(node["x"], node["width"]) for node in build["page_build"]["nodes"]] == [(2, 44), (2, 44)]


def test_registration_rejects_invalid_geometry_and_usage_without_loading_files(page_with_button, project_font, usage):
    store, saved, builder, construction, recipe = page_with_button
    root = saved["project_root"]
    spec = store.context(root)["data"]["components"]["sample"]["spec"]
    store.define_component(root, saved["revision"], "shared", "通用边距", spec | {"usage": usage})
    project_font.unlink()
    background, caption = recipe["nodes"]
    text = {key: value for key, value in caption.items() if key not in ("x", "y")}
    row = {"id": "row", "kind": "group", "x": 0, "y": 0, "width": 44, "height": 34,
           "layout": {"direction": "row"}, "children": [text | {"width": "content"}]}
    oversized = {"kind": "image", "id": "wide", "asset_id": "button", "width": 44, "height": 12}
    recipe.update(root_layout={"direction": "absolute"}, nodes=[background, row])
    for fields, reason in [
        ({"nodes": [background | {"x": 999}, row]}, "background.*超出分组"),
        ({"nodes": [background, row | {"children": [*row["children"], oversized]}]}, "row.*无法容纳"),
        ({"root_layout": {"direction": "absolute", "padding": 100}}, "padding.*可用内容区域"),
        ({"component_id": "missing"}, "组件不存在.*missing"),
        ({"component_id": "sample"}, "sample.*未声明 spec.usage"),
        ({"component_id": "shared", "root_layout": {"direction": "absolute", "padding": 1}},
         "共享使用规范"),
    ]:
        with pytest.raises(ProjectError, match=f"button.primary.*{reason}"):
            builder.define_recipe(root, construction["revision"], "button.primary", recipe | fields)
    saved = builder.define_recipe(root, construction["revision"], "button.primary", recipe)
    assert saved["construction"]["recipes"]["button.primary"] == recipe
    # 实测前同一行的 fill 宽度未定，不能把剩余宽度上限当作嵌套控件的最终尺寸。
    wrapper = {"kind": "base", "width": 60, "height": 34, "button": None, "slots": {},
               "root_layout": {"direction": "row"},
               "nodes": [*row["children"], control("inner", width="fill")]}
    builder.define_recipe(root, saved["revision"], "wrapper", wrapper,
                          definition=control_definition(dependencies=["button.primary"]),
                          expected_registry_revision=builder.context(root)["registry_revision"])


def test_definition_change_checks_instance_parameters_without_loading_page_fonts(page_with_button, project_font):
    store, saved, builder, construction, recipe = page_with_button
    root = saved["project_root"]
    unity = builder.unity
    project_font.unlink()
    registered = unity.define_control(root, unity.context(root)["revision"], "another", button_definition())
    builder.define_recipe(root, construction["revision"], "button.primary", recipe | {"width": 46})
    with pytest.raises(ProjectError, match="screen.*accept.*caption"):
        unity.define_control(root, registered["revision"], "button.primary", button_definition())
    assert store.context(root)["revision"] == saved["revision"]


def test_project_uses_current_recipe_without_changing_saved_page_or_snapshot(page_with_button):
    store, saved, builder, construction, recipe = page_with_button
    root = saved["project_root"]
    built = store.build_layout(root, saved["revision"], "screen")
    assert built["is_current"] and built["matches_unity_controls"]
    layout = Path(root) / "smart-ui/layouts/screen.json"
    layout_bytes = layout.read_bytes()
    index = json.loads((Path(root) / "smart-ui/project.json").read_bytes())
    assert "unity_controls" not in index
    dependencies = store.page_dependencies(root)
    assert dependencies["unity_controls"]["button.primary"]["uses"] == [{"layout_id": "screen", "node_id": "accept"}]
    assert dependencies["text_styles"]["button-label"] == [{"layout_id": "screen", "node_id": "accept/label"}]
    assert dependencies["assets"]["button"]["uses"] == [{"layout_id": "screen", "node_id": "accept/background"}]

    recipe["nodes"][1]["text"] = "A A"
    builder.define_recipe(root, construction["revision"], "button.primary", recipe)
    stale = store.get_page_build(root, "screen")
    assert stale["revision"] == built["revision"]
    assert stale["matches_layout"] and not stale["matches_unity_controls"] and not stale["is_current"]
    assert stale["page_build"] == built["page_build"]
    assert layout.read_bytes() == layout_bytes
    assert store.page_dependencies(root)["pages"]["screen"]["stale_reasons"] == ["unity_controls_changed"]
    rebuilt = store.build_layout(root, stale["revision"], "screen")
    assert rebuilt["is_current"]
    assert rebuilt["page_build"]["nodes"][1]["text"] == "A A"
    preview = preview_layout_variants(store, root, rebuilt["revision"], "screen", [
        {"id": "wide", "width": 80, "height": 48, "texts": {}},
    ])
    report = json.loads(Path(preview["scenes"][0]["report"]).read_bytes())
    assert report["control_dependencies"] == rebuilt["page_build"]["control_dependencies"]
    assert report["definition"]["nodes"] == saved["layout"]["definition"]["nodes"]
