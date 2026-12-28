"""以公开范围约束实例尺寸，按实际分配的空间检查控件内部布局。"""

from copy import deepcopy

import pytest

from smartui_mcp.layout_constraints import Box, anchored_box
from smartui_mcp.page_layouts import resolve_definition, validate_definition
from smartui_mcp.projects import ProjectError
from smartui_mcp.unity import UnityStore
from smartui_mcp.unity_builds import UnityBuildStore
from smartui_mcp.unity_recipes import resolve_recipes
from test_control_pages import control, fixed_layout
from test_page_layouts import exported_project, image_node, project
from test_unity_recipes import definition


STRETCH = {"anchor_min": [0, 0], "anchor_max": [1, 1]}
CORNER = {"anchor_min": [1, 0], "anchor_max": [1, 0]}
CENTER = {"anchor_min": [0.5, 0.5], "anchor_max": [0.5, 0.5], "pivot": [1, 0]}
LIMITS = {"min_width": 21, "max_width": 60, "min_height": 12, "max_height": 32}


def _recipe(nodes, **fields):
    return {"kind": "base", "width": 40, "height": 20, "nodes": nodes, "button": None, "slots": {}, **fields}


def _art(key, width, height):
    return {"id": key, "kind": "image", "asset_id": "button", "width": width, "height": height}


def _state(exported_project, recipe, **fields):
    _, context = exported_project
    source = context["data"]
    controls = resolve_recipes({"tile": definition(**fields)}, {"tile": recipe}, source)
    return source | {"unity_controls": controls}


def _page(*nodes, width=160, height=48, **fields):
    return validate_definition(width, height, "#123456", list(nodes), **fields)


def _boxes(result):
    return {node["id"]: [node[field] for field in ("x", "y", "width", "height")] for node in result["nodes"]}


def _row(width, height):
    parent = {"id": "row", "kind": "group", "region": "canvas",
              "layout": {"direction": "row", "padding": 2, "gap": 4},
              "children": [_art("icon", 10, 8), control("item", "tile", width="fill", height="fill")]}
    return _page(parent, width=width + 18, height=height + 4)


def test_absolute_instances_resize_about_their_own_anchors_and_keep_fixed_margins(exported_project):
    recipe = _recipe([
        image_node("surface", x=1, y=1, width=34, height=14),
        image_node("center", x=15, y=5, width=6, height=6),
        image_node("corner", x=29, y=9, width=6, height=6),
        image_node("fixed", x=1, y=1, width=6, height=6),
    ], root_layout={"direction": "absolute", "padding": 2},
       unity_adaptation={"surface": STRETCH, "center": CENTER, "corner": CORNER})
    limits = {"min_width": 22, "max_width": None, "min_height": 14, "max_height": None}
    state = _state(exported_project, recipe, layout=limits)
    page = _page(control("normal", "tile", x=3, y=7, width=40, height=20),
                 control("wide", "tile", x=50, y=7, width=61, height=31),
                 control("small", "tile", x=121, y=7, width=22, height=14),
                 unity_adaptation={"wide": STRETCH, "small": CORNER})
    before = deepcopy((state["unity_controls"], page))
    result = resolve_definition(state, page, include_layout_tree=True)
    assert (state["unity_controls"], page) == before
    assert result["layout_tree"] == page["nodes"]
    assert _boxes(result) == {
        "normal/surface": [6, 10, 34, 14], "normal/center": [20, 14, 6, 6],
        "normal/corner": [34, 18, 6, 6], "normal/fixed": [6, 10, 6, 6],
        "wide/surface": [53, 10, 55, 25], "wide/center": [78, 20, 6, 6],
        "wide/corner": [102, 29, 6, 6], "wide/fixed": [53, 10, 6, 6],
        "small/surface": [124, 10, 16, 8], "small/center": [129, 11, 6, 6],
        "small/corner": [134, 12, 6, 6], "small/fixed": [124, 10, 6, 6],
    }
    assert result["nodes"][4]["patch_plan"]["image_size"] == [57, 27]


def test_anchor_conversion_keeps_fractional_edges_and_defaults_to_top_left():
    box = Box(8, 6, 20, 12)
    assert anchored_box(box, {"pivot": [0.5, 0.5]}, 13, -3) == box
    assert anchored_box(box, CENTER, 13, -3) == Box(14.5, 4.5, 20, 12)
    partial = {"anchor_min": [0.25, 0], "anchor_max": [0.75, 0.75]}
    assert anchored_box(box, partial, 10, 8) == Box(10.5, 8, 25, 18)


@pytest.mark.parametrize(("layout", "first", "second"), [
    ({"direction": "row", "gap": 3, "align": "center"}, [18, 14, 8, 8], [29, 4, 45, 28]),
    ({"direction": "column", "gap": 3, "align": "end"}, [66, 4, 8, 8], [18, 15, 56, 17]),
    ({"direction": "overlay", "align": "end", "justify": "center"}, [42, 24, 8, 8], [18, 4, 56, 28]),
])
def test_parent_fill_reflows_root_layout_without_applying_anchors_twice(exported_project, layout, first, second):
    recipe = _recipe([_art("start", 8, 8), _art("rest", "fill", "fill")], root_layout=layout | {"padding": 2},
                     unity_adaptation={"start": STRETCH, "rest": CORNER})
    state = _state(exported_project, recipe, layout=LIMITS)
    resolved = resolve_definition(state, _row(60, 32), include_layout_tree=True)
    assert _boxes(resolved) == {"icon": [2, 2, 10, 8], "item/start": first, "item/rest": second}
    assert resolved["layout_tree"][0]["children"][1] == control("item", "tile", x=16, y=2, width=60, height=32)


@pytest.mark.parametrize(("width", "height"), [(20, 20), (61, 20), (40, 11), (40, 33)])
def test_parent_fill_checks_final_width_and_height_against_public_limits(exported_project, width, height):
    state = _state(exported_project, _recipe([image_node()]), layout=LIMITS)
    with pytest.raises(ValueError, match=f"item.*{width}×{height}.*21～60.*12～32"):
        resolve_definition(state, _row(width, height))


def test_nested_variant_uses_its_own_design_size_after_multiple_group_resizes(exported_project):
    _, context = exported_project
    source = context["data"]
    limits = {"min_width": 10, "max_width": 27, "min_height": 10, "max_height": 24}
    definitions = {"fixed": definition(layout=fixed_layout(12, 10)),
                   "elastic": definition(base_control_id="fixed", layout=limits),
                   "card": definition(dependencies=["elastic"])}
    columns = [{"id": key, "kind": "group", "width": "fill", "height": "fill",
                "layout": {"direction": "absolute"},
                "children": [control(key + ".inner", "elastic", x=1, y=1, width=14, height=12)]}
               for key in ("left", "right")]
    row = {"id": "row", "kind": "group", "width": "fill", "height": "fill",
           "layout": {"direction": "row", "gap": 2}, "children": columns}
    frame = {"id": "frame", "kind": "group", "x": 2, "y": 2, "width": 36, "height": 16,
             "layout": {"direction": "overlay", "padding": 1}, "children": [row]}
    recipes = {
        "fixed": _recipe([image_node("mark", x=7, y=5, width=4, height=4)], width=12, height=10,
                         unity_adaptation={"mark": CORNER}),
        "elastic": {"kind": "variant", "overrides": []},
        "card": _recipe([frame], unity_adaptation={"frame": STRETCH, "left.inner": STRETCH, "right.inner": STRETCH}),
    }
    state = source | {"unity_controls": resolve_recipes(definitions, recipes, source)}
    card = control("outer", "card", x=0, y=0, width=65, height=31)
    result = resolve_definition(state, _page(card))
    boxes = {group["id"]: group["box"] for group in result["layout_groups"]}
    assert boxes["outer/left.inner"] == [4, 4, 27, 23]
    assert boxes["outer/right.inner"] == [35, 4, 26, 23]
    assert _boxes(result) == {"outer/left.inner/mark": [26, 22, 4, 4], "outer/right.inner/mark": [56, 22, 4, 4]}
    with pytest.raises(ValueError, match="outer/left.inner.*28×23.*10～27"):
        resolve_definition(state, _page(card | {"width": 67}))


@pytest.mark.parametrize(("width", "settings", "message"), [
    (21, STRETCH, "item/art.*-11×2.*宽高须为正.*21×16"),
    (32, STRETCH, "item/art.*0×2.*宽高须为正.*32×16"),
    (21, CORNER, "item/art.*8×6.*超出分组 item.*21×16"),
    (21, {}, "item/art.*8×6.*超出分组 item.*21×16"),
])
def test_shrinking_an_absolute_control_detects_impossible_content(exported_project, width, settings, message):
    image = image_node("art", x=2 if settings else 30, y=5, width=8, height=6)
    recipe = _recipe([image], unity_adaptation={"art": settings} if settings else {})
    state = _state(exported_project, recipe, layout=LIMITS)
    with pytest.raises(ValueError, match=message):
        resolve_definition(state, _row(width, 16))


def test_registration_checks_the_actual_nested_fill_size(exported_project):
    store, context = exported_project
    root = context["project_root"]
    builder = UnityBuildStore(UnityStore(store))
    recipe = _recipe([_art("fill", "fill", "fill")], root_layout={"direction": "overlay"})
    current = builder.define_recipe(root, None, "tile", recipe, definition=definition(layout=LIMITS))
    wrapper = _recipe([control("inside", "tile", width="fill", height="fill")],
                      root_layout={"direction": "column", "padding": 2}, width=64, height=36)
    options = {"definition": definition(dependencies=["tile"]), "expected_registry_revision": current["registry_revision"]}
    with pytest.raises(ProjectError, match="wrapper.*inside.*61×32.*21～60"):
        builder.define_recipe(root, current["revision"], "wrapper", wrapper | {"width": 65}, **options)
    builder.define_recipe(root, current["revision"], "wrapper", wrapper, **options)
