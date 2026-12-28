"""多场景预览复用正式布局，且失败批次不会发布。"""

import hashlib
import json
from pathlib import Path
import re
import shutil

from PIL import Image
import pytest

from smartui_mcp.page_variants import preview_layout_variants
from smartui_mcp.projects import ProjectError
from smartui_mcp.unity import UnityStore
from smartui_mcp.unity_builds import UnityBuildStore
from test_control_pages import control
from test_export_workflow import export_item
from test_page_layouts import (
    exported_project, image_node, label, project, project_bytes, project_font, save, text_node,
    typography_project, typography_spec,
)
from test_review_workflow import record_sample_run
from test_unity import button_definition, persistent_files
from test_unity_recipes import definition, slot


def _read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _scene(identifier, width=96, height=60, **changes):
    return {"id": identifier, "width": width, "height": height, "texts": {}, **changes}


def _assert_page_unchanged(store, saved):
    root = saved["project_root"]
    assert store.get_layout(root, "screen") == {key: saved[key] for key in ("project_root", "revision", "layout")}


def test_variants_reflow_real_text_and_safe_region_across_viewports(typography_project, label):
    store, context = typography_project
    caption = {**label, "width": "content", "text": "A", "wrap": False}
    icon = image_node("icon")
    elastic = image_node("elastic", width="fill")
    for child in (caption, icon, elastic):
        del child["x"], child["y"]
    groups = [
        {"id": "background", "kind": "group", "region": "canvas", "layout": {"direction": "overlay"},
         "children": [{"id": "art", "kind": "image", "asset_id": "button", "width": "fill", "height": "fill"}]},
        {"id": "action", "kind": "group", "region": "safe",
         "layout": {"direction": "row", "gap": 3, "align": "center"}, "children": [caption, icon, elastic]},
    ]
    base_safe = {"left": 4, "right": 5, "top": 3, "bottom": 2}
    new_safe = {"left": 11, "right": 7, "top": 6, "bottom": 4}
    saved = save(store, context, groups, width=96, height=60, safe_area=base_safe)
    root = saved["project_root"]
    before = project_bytes(saved)
    result = preview_layout_variants(store, root, saved["revision"], "screen", [
        _scene("short"), _scene("long", 132, 70, texts={"label": "AAA"}, safe_area=new_safe),
    ])
    assert result["project_revision"] == saved["revision"]
    assert result["layout_sha256"] == saved["layout"]["sha256"]
    assert Path(result["index"]).is_relative_to(Path(root) / ".smartui/previews/variants/screen")
    assert "scenes/long/overview.png" in Path(result["index"]).read_text(encoding="utf-8")
    short, long = result["scenes"]
    reports = [_read(scene["report"]) for scene in (short, long)]
    assert reports[0]["definition"]["safe_area"] == base_safe
    assert reports[1]["definition"]["safe_area"] == new_safe
    boxes = [{item["id"]: item["layout_box"] for item in report["renderer"]["nodes"]} for report in reports]
    assert boxes[1]["icon"][0] - boxes[0]["icon"][0] == 24 + new_safe["left"] - base_safe["left"]
    assert boxes[0]["art"] == [0, 0, 96, 60]
    assert boxes[1]["art"] == [0, 0, 132, 70]
    assert boxes[0]["elastic"][0] + boxes[0]["elastic"][2] == 96 - base_safe["right"]
    assert boxes[1]["elastic"][0] + boxes[1]["elastic"][2] == 132 - new_safe["right"]
    assert reports[0]["resources"] == reports[1]["resources"]
    assert len([key for key in reports[0]["resources"] if key.startswith("font-")]) == 1
    for scene, report in zip((short, long), reports, strict=True):
        assert report["project_revision"] == saved["revision"]
        assert report["layout_sha256"] == saved["layout"]["sha256"]
        with Image.open(scene["overview"]) as image:
            assert image.size == (scene["width"], scene["height"])
        assert hashlib.sha256(Path(scene["overview"]).read_bytes()).hexdigest() == report["files"]["overview"]["sha256"]
    assert project_bytes(saved) == before
    _assert_page_unchanged(store, saved)
    assert not store.context(root)["data"].get("page_builds", {})


def test_invalid_scene_preflights_before_rendering_and_render_failure_keeps_published_batch(typography_project, label):
    store, context = typography_project
    saved = save(store, context, [{**label, "text": "A", "width": 18, "wrap": False}])
    root, revision = saved["project_root"], saved["revision"]
    old = preview_layout_variants(store, root, revision, "screen", [_scene("published")])
    index_before = Path(old["index"]).read_bytes()
    report_before = Path(old["report"]).read_bytes()

    def failure(second, match, phase):
        with pytest.raises(ProjectError, match=match) as caught:
            preview_layout_variants(store, root, revision, "screen", [_scene("replacement"), second])
        diagnostic = Path(re.search(r"诊断目录：(.+)$", str(caught.value)).group(1))
        report = _read(diagnostic / "failure.json")
        assert report["phase"] == phase
        assert report["project_revision"] == revision
        assert Path(old["index"]).read_bytes() == index_before
        assert Path(old["report"]).read_bytes() == report_before
        _assert_page_unchanged(store, saved)
        return diagnostic

    preflight = failure(_scene("Replacement"), r"预检.*Replacement.*重复", "预检")
    assert not (preflight / "current").exists()
    preflight = failure(_scene("unknown-text", texts={"missing": "A"}), r"预检.*unknown-text.*texts.missing", "预检")
    assert not (preflight / "current").exists()
    rendering = failure(_scene("overflows", texts={"label": "AAAA"}), r"渲染.*overflows.*文字节点 label", "渲染")
    assert (rendering / "current/scenes/replacement/overview.png").is_file()


def _export_button_states(store, context, *, normal_mode="contain"):
    root = context["project_root"]
    component = context["data"]["components"]["sample"]
    sprite = {"x": 0, "y": 0, "width": 4, "height": 6, "basis": "状态列表每个图素占 4×6"}
    design = {"sprites": {"button": sprite, "button-pressed": {**sprite, "x": 4}}}
    context = store.define_component(root, context["revision"], "sample", component["name"],
                                     component["spec"] | {"design": design})
    context = record_sample_run(store, context, "state-sheet", (170, 20, 20, 255))
    run = context["data"]["components"]["sample"]["latest_run"]
    # 合成同一当前绘制产物中的两个状态，再通过正式导出登记。
    with Image.new("RGBA", (8, 6), (170, 20, 20, 255)) as source:
        source.paste((20, 130, 30, 255), (4, 0, 8, 6))
        source.save(run["preview"])
    drawn = store.record_run(root, context["revision"], "sample", {**run, "run_id": "two-states"})
    geometry = {"mode": "contain", "content_rect": {"x": 0, "y": 0, "width": 4, "height": 6}}
    normal = {**export_item(), "region": {"x": 0, "y": 0, "width": 4, "height": 6}, "geometry": geometry}
    pressed = {**normal, "asset_id": "button-pressed", "state": "pressed",
               "output_path": "smart-ui/exports/ui/button-pressed.png", "region": {**normal["region"], "x": 4}}
    normal["geometry"] = {**geometry, "mode": normal_mode}
    return store.export_assets(root, drawn["revision"], "sample", [normal, pressed])


def test_scene_renders_button_sprite_and_resized_instance_without_changing_page(project):
    store, context = project
    root = context["project_root"]
    exported = _export_button_states(store, context)
    public = definition(slots={"background": slot("image")}, states={"pressed": {"background": "button-pressed"}})
    public["layout"]["max_width"] = 60
    drawing = {"kind": "base", "width": 18, "height": 12,
               "nodes": [image_node("bg", x=0, y=0)],
               "unity_adaptation": {"bg": {"anchor_min": [0, 0], "anchor_max": [1, 1]}},
               "slots": {"background": {"node_id": "bg", "component": "image"}},
               "button": {"target_graphic": "bg", "states": {"pressed": "button-pressed"}}}
    UnityBuildStore(UnityStore(store)).define_recipe(root, None, "action", drawing, public)
    saved = save(store, exported, [control("buy", "action", x=0, y=0, width=18, height=12),
                                   control("sell", "action", x=0, y=30, width=18, height=12)])
    before = project_bytes(saved)
    result = preview_layout_variants(store, root, saved["revision"], "screen", [
        _scene("original", control_states={"buy": "normal"}),
        _scene("wider", control_sizes={"buy": {"width": 60, "height": 24}}, control_states={"buy": "pressed"}),
    ])
    first, second = result["scenes"]
    with Image.open(first["overview"]) as png:
        assert png.getpixel((9, 6))[:3] == (170, 20, 20)
    with Image.open(second["overview"]) as png:
        assert png.getpixel((30, 12))[:3] == (20, 130, 30)
        assert png.getpixel((9, 36))[:3] == (170, 20, 20)
    report = _read(second["report"])
    assert report["control_states"] == {"buy": "pressed"}
    assert report["renderer"]["nodes"][0]["layout_box"] == [0, 0, 60, 24]
    for overrides, match in [
        ({"control_sizes": {"buy": {"width": 61}}}, "公开布局范围"),
        ({"control_sizes": {"buy": {"width": True}}}, "control_sizes"),
        ({"control_sizes": {"buy": {"x": 1}}}, "control_sizes"),
        ({"control_states": {"buy": "disabled"}}, "未声明按钮状态"),
        ({"control_states": {"buy/bg": "pressed"}}, "control_states"),
    ]:
        with pytest.raises(ProjectError, match=match):
            preview_layout_variants(store, root, saved["revision"], "screen", [_scene("bad", **overrides)])
    assert project_bytes(saved) == before and _read(second["report"]) == report


def test_variants_compare_current_exported_states_and_select_locale_styles(typography_project, typography_spec, label):
    store, context = typography_project
    root = context["project_root"]
    exported = _export_button_states(store, context)
    style = typography_spec["styles"]["button-label"]
    locale_font = Path(style["font_path"]).with_name("locale.ttf")
    shutil.copyfile(style["font_path"], locale_font)
    typography_spec["size_scale"]["locale"] = 16
    typography_spec["styles"]["locale-label"] = {
        **style, "name": "本地化文字", "size_id": "locale", "font_path": str(locale_font),
    }
    updated = store.update_typography(root, exported["revision"], typography_spec)
    saved = save(store, updated, [image_node(), {**label, "x": 20, "y": 10, "width": 40, "text": "A"}])

    result = preview_layout_variants(store, root, saved["revision"], "screen", [
        _scene("normal"), _scene("pressed", images={"button-instance": "button-pressed"}),
        _scene("locale", texts={"label": "AA"}, text_styles={"label": "locale-label"}),
    ])
    normal_scene, pressed_scene, _ = result["scenes"]
    assert "scenes/pressed/overview.png" in Path(result["index"]).read_text(encoding="utf-8")
    normal_report, pressed_report, locale_report = [_read(scene["report"]) for scene in result["scenes"]]
    assert normal_report["definition"]["nodes"][0]["asset_id"] == "button"
    assert pressed_report["definition"]["nodes"][0]["asset_id"] == "button-pressed"
    assert normal_report["definition"]["nodes"][1] == pressed_report["definition"]["nodes"][1]
    for scene, expected in ((normal_scene, (170, 20, 20)), (pressed_scene, (20, 130, 30))):
        with Image.open(scene["overview"]) as image:
            assert image.convert("RGB").getpixel((10, 8)) == expected
    assert locale_report["definition"]["nodes"][1]["text_style_id"] == "locale-label"
    assert locale_report["renderer"]["nodes"][1]["font_size"] == 16
    assert ({key for key in normal_report["resources"] if key.startswith("font-")} !=
            {key for key in locale_report["resources"] if key.startswith("font-")})
    _assert_page_unchanged(store, saved)


@pytest.fixture
def control_page(typography_project, label):
    store, context = typography_project
    root = context["project_root"]
    exported = _export_button_states(store, context)
    definition = button_definition()
    definition["text_style_ids"] = ["button-label"]
    definition["slots"]["art"] = {"kind": "image", "component_type": "Image", "required": True, "description": "底图"}
    definition["parameters"]["skin"] = {"slot_id": "art", "property": "asset_id", "value_type": "asset_id",
                                         "required": False, "description": "按钮底图"}
    catalog = UnityStore(store)
    catalog.define_control(root, None, "button.primary", definition)
    UnityBuildStore(catalog).define_recipe(root, None, "button.primary", {
        "kind": "base", "width": 44, "height": 34, "button": None,
        "slots": {"label": {"node_id": "label", "component": "text"},
                  "art": {"node_id": "background", "component": "image"}},
        "nodes": [image_node("background", x=0, y=0, width=44, height=34),
                  {**label, "x": 0, "width": 44, "wrap": False}],
    })
    actions = {"id": "actions", "kind": "group", "x": 0, "y": 0, "width": 88, "height": 34,
               "layout": {"direction": "row"}, "children": [
                   control("buy", parameters={"caption": "A", "skin": "button"}),
                   control("cancel", parameters={"caption": "AA"}),
               ]}
    title = {**label, "id": "title", "y": 34, "height": 26, "text": "A"}
    return store, save(store, exported, [actions, title], width=96, height=60)


def test_variants_merge_public_parameters_per_instance_without_changing_the_page(control_page):
    store, saved = control_page
    root = saved["project_root"]
    before = persistent_files(Path(root))
    result = preview_layout_variants(store, root, saved["revision"], "screen", [
        {"id": "long", "width": 96, "height": 60, "control_parameters": {"buy": {"caption": "AAA"}}},
        _scene("pressed", texts={"title": "AA"}, control_parameters={"buy": {"skin": "button-pressed"}}),
    ])
    long, pressed = [_read(scene["report"]) for scene in result["scenes"]]
    assert long["control_dependencies"] == pressed["control_dependencies"]
    long_actions, long_title = long["definition"]["nodes"]
    pressed_actions, pressed_title = pressed["definition"]["nodes"]
    assert long_actions["children"][0]["parameters"] == {"caption": "AAA", "skin": "button"}
    assert pressed_actions["children"][0]["parameters"] == {"caption": "A", "skin": "button-pressed"}
    original_cancel = saved["layout"]["definition"]["nodes"][0]["children"][1]
    assert long_actions["children"][1] == pressed_actions["children"][1] == original_cancel
    assert (long_title["text"], pressed_title["text"]) == ("A", "AA")
    widths = [{node["id"]: node["content_box"][2] for node in report["renderer"]["nodes"] if node["kind"] == "text"}
              for report in (long, pressed)]
    assert widths[0]["buy/label"] - widths[1]["buy/label"] == 24
    assert widths[0]["cancel/label"] == widths[1]["cancel/label"]
    for scene, color in zip(result["scenes"], [(170, 20, 20), (20, 130, 30)], strict=True):
        with Image.open(scene["overview"]) as image:
            rgb = image.convert("RGB")
            assert rgb.getpixel((22, 2)) == color
            assert rgb.getpixel((66, 2)) == (170, 20, 20)
    assert persistent_files(Path(root)) == before
    _assert_page_unchanged(store, saved)


@pytest.mark.parametrize("override,match", [
    ({"control_parameters": []}, r"control_parameters.*控件实例 ID"),
    ({"control_parameters": {"title": {}}}, r"control_parameters.title.*控件实例"),
    ({"control_parameters": {"button.primary": {}}}, r"control_parameters.button.primary.*控件实例"),
    ({"control_parameters": {"buy": []}}, r"control_parameters.buy.*公开参数 ID"),
    ({"control_parameters": {"buy": {"label": "AA"}}}, r"控件实例 buy.*未公开参数 label"),
    ({"control_parameters": {"buy": {"caption": 123}}}, r"控件实例 buy.*参数 caption.*非空字符串"),
    ({"control_parameters": {"buy": {"skin": "missing"}}}, r"buy/background.*不存在的资产.*missing"),
    ({"texts": {"buy/label": "AA"}}, r"texts.buy/label.*文字节点"),
    ({"text_styles": {"buy/label": "button-label"}}, r"text_styles.buy/label.*文字节点"),
    ({"images": {"buy/background": "button-pressed"}}, r"images.buy/background.*图像节点"),
])
def test_variant_rejects_invalid_control_overrides_before_publication(control_page, override, match):
    store, saved = control_page
    root = saved["project_root"]
    with pytest.raises(ProjectError, match=rf"预检.*variants\[1\].*invalid.*{match}"):
        preview_layout_variants(store, root, saved["revision"], "screen", [
            _scene("valid"), _scene("invalid", **override),
        ])
    assert not (Path(root) / ".smartui/previews/variants/screen").exists()
    _assert_page_unchanged(store, saved)


def test_stale_control_image_override_keeps_the_last_published_scene(control_page):
    store, saved = control_page
    root = saved["project_root"]
    published = preview_layout_variants(store, root, saved["revision"], "screen", [_scene("published")])
    report = Path(published["report"])
    before = report.read_bytes()
    newer = record_sample_run(store, store.context(root), "newer", (20, 100, 180, 255))
    with pytest.raises(ProjectError, match="预检.*pressed.*button-pressed.*重新导出"):
        preview_layout_variants(store, root, newer["revision"], "screen", [
            _scene("pressed", control_parameters={key: {"skin": "button-pressed"} for key in ("buy", "cancel")}),
        ])
    assert report.read_bytes() == before
    assert Path(published["scenes"][0]["overview"]).is_file()


@pytest.mark.parametrize("override,match", [
    ({"images": {"missing-node": "button"}}, r"images.missing-node.*图像节点"),
    ({"images": {"label": "button"}}, r"images.label.*图像节点"),
    ({"images": {"button-instance": "missing-asset"}}, r"button-instance.*不存在的资产.*missing-asset"),
    ({"text_styles": {"button-instance": "button-label"}}, r"text_styles.button-instance.*文字节点"),
    ({"text_styles": {"label": "missing-role"}}, r"label.*不存在的文字样式.*missing-role"),
])
def test_variant_overrides_reject_unknown_or_wrong_type_nodes_and_bindings(typography_project, label, override, match):
    store, context = typography_project
    saved = save(store, context, [image_node(), label])
    root = saved["project_root"]
    with pytest.raises(ProjectError, match=rf"预检.*overrides.*{match}"):
        preview_layout_variants(store, root, saved["revision"], "screen", [_scene("overrides", **override)])
    assert not (Path(root) / ".smartui/previews/variants/screen").exists()


def test_variant_checks_effective_assets_and_rejects_a_stale_overridden_state(exported_project):
    store, context = exported_project
    root = context["project_root"]
    pressed = {**export_item(), "asset_id": "button-pressed", "state": "pressed",
               "output_path": "smart-ui/exports/ui/button-pressed.png"}
    store.export_assets(root, context["revision"], "sample", [pressed])
    newer = record_sample_run(store, store.context(root), "newer", (20, 100, 180, 255))
    updated = store.export_assets(root, newer["revision"], "sample", [export_item()])
    saved = save(store, updated, [image_node()])
    with pytest.raises(ProjectError, match="预检.*pressed.*button-pressed.*重新导出"):
        preview_layout_variants(store, root, saved["revision"], "screen", [
            _scene("normal"), _scene("pressed", images={"button-instance": "button-pressed"}),
        ])
    assert not (Path(root) / ".smartui/previews/variants/screen").exists()

    stale_base = save(store, saved, [image_node(asset_id="button-pressed")], layout_id="stale-base")
    with pytest.raises(ProjectError, match="预检.*inherited.*button-pressed.*重新导出"):
        preview_layout_variants(store, root, stale_base["revision"], "stale-base", [_scene("inherited")])
    result = preview_layout_variants(store, root, stale_base["revision"], "stale-base", [
        _scene("replaced", images={"button-instance": "button"}),
    ])
    assert Path(result["scenes"][0]["overview"]).is_file()
