"""通过实际控件和图像的解析结果核对 Unity 多尺寸显示。"""

import pytest

from smartui_mcp.page_layouts import validate_definition
from smartui_mcp.projects import ProjectError
from smartui_mcp.layout import ProjectLayout
from smartui_mcp.unity import UnitySnapshot
from smartui_mcp.unity_inputs import BuildInputs
from smartui_mcp.unity_recipes import resolve_recipes
from test_control_pages import control, fixed_layout
from test_page_layouts import exported_project, image_node, project
from test_page_variants import _export_button_states
from test_unity_recipes import definition, slot


def _base(width, child, low=0, high=1, **fields):
    return {"kind": "base", "width": width, "height": 20, "nodes": [child], "slots": {}, "button": None,
            "unity_adaptation": {child["id"]: {"anchor_min": [low, 1], "anchor_max": [high, 1]}}, **fields}


def _instance(key, width):
    return control(key, key, x=0, y=0, width=width, height=20)


def _check(context, catalog, recipes, width):
    state = context["data"]
    state["unity_controls"] = resolve_recipes(catalog, recipes, state)
    page = validate_definition(width, 20, "#000000", [_instance("top", width)])
    state["layouts"]["screen"] = {"definition": page}
    snapshot = UnitySnapshot(ProjectLayout(context["project_root"]), state, context["revision"], {"recipes": recipes}, None)
    return BuildInputs(snapshot).flat_nodes("screen")


def test_double_rounding_inside_unchanged_nested_prefab(exported_project):
    _, context = exported_project
    catalog = {"top": definition(dependencies=["mid"]), "mid": definition(dependencies=["child"]),
               "child": definition()}
    recipes = {"top": _base(160, _instance("mid", 140), 0.5, 0.5),
               "mid": _base(140, _instance("child", 101)),
               "child": _base(100, image_node("art", x=4, y=0), 0.5, 0.5)}
    assert _check(context, catalog, recipes, 162)[0]["width"] == 162
    with pytest.raises(ProjectError, match="top/mid/child/art.*锚点"):
        _check(context, catalog, recipes, 161)


def test_unrounded_nested_width_must_stay_within_public_limits(exported_project):
    _, context = exported_project
    catalog = {"top": definition(dependencies=["child"]), "child": definition(layout=fixed_layout(100, 20))}
    recipes = {"top": _base(140, _instance("child", 100), 0, 0.4),
               "child": _base(100, image_node("art", x=0, y=0))}
    with pytest.raises(ProjectError, match=r"top/child.*100\.4.*公开布局范围"):
        _check(context, catalog, recipes, 141)


def test_external_preview_cannot_certify_actual_prefab_stretch(exported_project):
    _, context = exported_project
    catalog = {"top": definition(dependencies=["child"]), "child": definition()}
    recipes = {"top": _base(140, _instance("child", 100)),
               "child": _base(100, image_node("art", x=0, y=0), kind="external")}
    with pytest.raises(ProjectError, match="外部控件 child.*top/child.*设计尺寸"):
        _check(context, catalog, recipes, 145)


def test_button_sprite_swap_preserves_the_actual_instance_rect(project):
    store, context = project
    _export_button_states(store, context, normal_mode="stretch")
    current = store.context(context["project_root"])
    catalog = {"top": definition(slots={"bg": slot("image")}, states={"pressed": {"bg": "button-pressed"}})}
    recipes = {"top": _base(16, image_node("art", x=0, y=0, width=12, height=18),
                            slots={"bg": {"node_id": "art", "component": "image"}},
                            button={"target_graphic": "art", "states": {"pressed": "button-pressed"}})}
    assert _check(current, catalog, recipes, 16)[0]["width"] == 16
    with pytest.raises(ProjectError, match="top/art.*pressed.*显示矩形"):
        _check(current, catalog, recipes, 32)


def test_sliced_center_cannot_collapse_within_rounding_tolerance(exported_project):
    _, context = exported_project
    art = {"id": "art", "kind": "image", "asset_id": "button", "width": 3, "height": 12}
    recipe = _base(5, art, 0.25, 0.75, root_layout={"direction": "overlay", "justify": "center"})
    # 设计完整宽度为 5，Unity 调整到 4 后左右固定边各占 2，浏览器仍保持 5。
    with pytest.raises(ProjectError, match="top/art.*切片"):
        _check(context, {"top": definition()}, {"top": recipe}, 3)
