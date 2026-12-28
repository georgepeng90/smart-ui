"""独立图像登记的几何、原始文件和正式页面依赖。"""

from copy import deepcopy
import hashlib
import json
from pathlib import Path

from PIL import Image
import pytest

from smartui_mcp.image_assets import prepare_image_record, register_image_file, verify_image_record
from smartui_mcp.layout import ProjectLayout
from smartui_mcp.projects import ProjectError, ProjectStore
from test_image_assets import PROVENANCE, source_image
from test_page_layouts import exported_project, image_node, save
from test_review_workflow import project


IMPORTED = {"kind": "imported", "description": "已有图像"}
SLICED = {"mode": "nine_slice", "content_rect": {"x": 1, "y": 1, "width": 6, "height": 4},
          "borders": {"left": 2, "top": 2, "right": 2, "bottom": 2}}
WHOLE = {"mode": "contain", "content_rect": {"x": 0, "y": 0, "width": 8, "height": 6}}


@pytest.mark.parametrize(("format", "suffix", "provenance", "geometry"), [
    ("PNG", "png", IMPORTED, SLICED),
    ("WEBP", "webp", PROVENANCE, {"mode": "contain", "content_rect": SLICED["content_rect"]}),
    ("JPEG", "jpg", PROVENANCE | {"kind": "edited"}, {"mode": "stretch", "content_rect": SLICED["content_rect"]}),
])
def test_prepare_is_read_only_and_matches_published_file(tmp_path, format, suffix, provenance, geometry):
    source = source_image(tmp_path, "RGB", (20, 30, 40), format)
    original = source.read_bytes()
    arguments = (str(tmp_path), ProjectLayout(tmp_path).paths, "panel", "面板", str(source), provenance)
    supplied = deepcopy(geometry)
    resolved, record = prepare_image_record(*arguments, geometry=supplied)
    assert resolved == source and list(tmp_path.iterdir()) == [source]
    assert Path(record["path"]) == tmp_path / f"smart-ui/sources/images/panel/image.{suffix}"
    assert record["sha256"] == hashlib.sha256(original).hexdigest()
    assert record["provenance"] == provenance
    supplied["content_rect"]["x"] = 0
    assert record["geometry"] == geometry
    assert register_image_file(*arguments, geometry=geometry) == record
    assert Path(record["path"]).read_bytes() == original


def test_preparation_and_reopening_verify_geometry_and_actual_format(tmp_path):
    source = source_image(tmp_path)
    arguments = (str(tmp_path), ProjectLayout(tmp_path).paths, "panel", "面板", str(source), IMPORTED)
    invalid = SLICED | {"borders": SLICED["borders"] | {"left": 0}}
    with pytest.raises(ValueError, match="geometry.borders"):
        register_image_file(*arguments, geometry=invalid)
    assert list(tmp_path.iterdir()) == [source]
    record = register_image_file(*arguments, geometry=SLICED)
    with pytest.raises(ValueError, match="geometry.borders"):
        verify_image_record(record | {"geometry": invalid})
    renamed = Path(record["path"]).with_suffix(".jpg")
    Path(record["path"]).rename(renamed)
    with pytest.raises(ValueError, match="实际格式"):
        verify_image_record(record | {"path": str(renamed)})


def test_replacement_keeps_geometry_until_explicitly_reset_and_rechecks_new_size(tmp_path):
    store = ProjectStore()
    root = str(tmp_path / "work")
    current = store.create(root, "demo", "样例")
    source = source_image(tmp_path)
    current = store.register_image(root, current["revision"], "panel", "面板", str(source), IMPORTED, geometry=SLICED)
    source_image(tmp_path, color=(1, 2, 3, 255))
    replaced = store.register_image(root, current["revision"], "panel", "新面板", str(source), PROVENANCE)
    record = ProjectStore().get_image(root, "panel")["image"]
    assert record["geometry"] == SLICED and record["provenance"] == PROVENANCE
    assert record["sha256"] != current["image"]["sha256"]
    with Image.new("RGBA", (5, 4), "red") as small:
        small.save(source, format="PNG")
    with pytest.raises(ValueError, match="geometry.content_rect"):
        store.register_image(root, replaced["revision"], "panel", "小面板", str(source), IMPORTED)
    assert store.get_image(root, "panel")["image"] == record
    whole = {"mode": "contain", "content_rect": {"x": 0, "y": 0, "width": 5, "height": 4}}
    reset = store.register_image(root, replaced["revision"], "panel", "小面板", str(source), IMPORTED, geometry=whole)
    assert reset["image"]["geometry"] == whole
    assert Path(reset["image"]["path"]).read_bytes() == source.read_bytes()


def test_geometry_cannot_replace_component_export(exported_project):
    store, current = exported_project
    root = current["project_root"]
    asset = current["data"]["images"]["button"]
    with pytest.raises(ProjectError, match="正式导出资产"):
        store.register_image(root, current["revision"], "button", "按钮", asset["path"], IMPORTED, geometry=WHOLE)
    assert store.get_image(root, "button")["image"] == asset


def test_same_bytes_with_new_geometry_only_invalidate_pages_using_that_asset(tmp_path):
    store = ProjectStore()
    root = str(tmp_path / "work")
    current = store.create(root, "demo", "样例")
    source = tmp_path / "panel.png"
    with Image.new("RGBA", (8, 6), "green") as panel:
        panel.paste("red", (0, 0, 2, 2))
        panel.paste("blue", (6, 4, 8, 6))
        panel.save(source)
    for key in ("panel", "other"):
        current = store.register_image(root, current["revision"], key, key, str(source), IMPORTED)
        current = save(store, current, [image_node(asset_id=key, x=6, y=5)], layout_id=key)
    current = store.rebuild_pages(root, current["revision"], ["panel", "other"])
    original = store.get_page_build(root, "panel")["page_build"]["nodes"][0]
    assert original["geometry"] == WHOLE
    same = store.register_image(root, current["revision"], "panel", "panel", str(source), IMPORTED, geometry=WHOLE)
    assert store.get_page_build(root, "panel")["is_current"]
    changed = store.register_image(root, same["revision"], "panel", "panel", str(source), IMPORTED, geometry=SLICED)
    assert changed["image"]["sha256"] == original["sha256"]
    pages = store.page_dependencies(root)["pages"]
    assert pages["panel"]["status"] == "stale" and pages["panel"]["stale_reasons"] == ["image_bindings_changed"]
    assert pages["other"]["status"] == "current"
    rebuilt = store.build_layout(root, changed["revision"], "panel", annotate=False)
    assert rebuilt["is_current"]
    files = rebuilt["page_build"]["files"]
    node, = json.loads(Path(files["inputs"]["path"]).read_bytes())["nodes"]
    assert node["geometry"] == SLICED and len(node["patch_plan"]["patches"]) == 9
    assert node["patch_plan"]["image_size"] == [20, 14] and node["patch_plan"]["content_offset"] == [-1, -1]
    with Image.open(files["overview"]["path"]) as result:
        rgb = result.convert("RGB")
        assert rgb.crop((5, 4, 7, 6)).getcolors() == [(4, (255, 0, 0))]
        assert rgb.crop((23, 16, 25, 18)).getcolors() == [(4, (0, 0, 255))]
        assert rgb.getpixel((7, 4)) == rgb.getpixel((22, 17)) == (0, 128, 0)
        assert rgb.getpixel((4, 4)) == rgb.getpixel((25, 17)) == (18, 52, 86)
