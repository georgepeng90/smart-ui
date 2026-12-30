from copy import deepcopy

import pytest
from PIL import Image

from smartui_mcp.unity_inspection import _layout, _save
from smartui_mcp.unity_visual_audit import audit_ui


@pytest.fixture
def scene(tmp_path):
    (tmp_path / "Assets").mkdir()
    (tmp_path / "ProjectSettings").mkdir()
    (tmp_path / "ProjectSettings/ProjectVersion.txt").write_text("m_EditorVersion: 6000.3")
    root = {"id": "root", "path": ".", "rect": {"size": [10, 8]}}
    lower = {"id": "l", "parent": "root", "path": "Face", "layer": 5, "order": 0,
             "rect": {"size": [8, 6], "anchor_min": [0, 0], "anchor_max": [1, 1], "pivot": [.5, .5],
                      "anchored_position": [0, 0], "local_scale": [1, 1, 1], "local_rotation": [0, 0, 0, 1]},
             "image": {"type": "Sliced", "effective_enabled": True, "effective_sprite": None,
                       "color": [1, 1, 1, 1], "ppu_multiplier": 1, "fill_center": True, "material": None}}
    upper = deepcopy(lower)
    upper.update(id="u", order=1, path="Frame")
    upper["rect"]["size"] = [10, 8]
    upper["image"]["effective_sprite"] = {"path": "Assets/f.png", "guid": "ff", "rect": [0, 0, 3, 3],
                                          "texture_size": [3, 3], "border": [1] * 4, "ppu": 100}
    (tmp_path / "Assets/f.png.meta").write_text("guid: ff\n")
    Image.new("RGBA", (3, 3), "white").save(tmp_path / "Assets/f.png")
    snapshot = {"kind": "prefab", "nodes": [root, upper, lower], "request": {"root_path": "."}}

    def audit(**params):
        key, _ = _save(_layout(str(tmp_path)), snapshot)
        return audit_ui(str(tmp_path), key, **params)
    return snapshot, audit


def test_only_source_alpha_and_enabled_images_count(scene, tmp_path):
    snapshot, audit = scene
    root, upper, lower = snapshot["nodes"]
    pair, = audit()["pairs"]
    assert (pair["lower"], pair["upper"], pair["result"]) == ("Face", "Frame", "fully_covered")
    assert pair["nonzero_pixels"] == 48 and pair["remaining_pixels"] == 0
    assert pair["assumed_reference_ppu"]
    upper["image"]["fill_center"] = False
    assert audit()["pairs"][0]["remaining_pixels"] == 48
    upper["image"]["fill_center"] = True
    with Image.open(tmp_path / "Assets/f.png") as im:
        im.putpixel((1, 1), (255, 255, 255, 254))
        im.save(tmp_path / "Assets/f.png")
    assert audit()["pairs"][0]["result"] == "contributes"
    lower["image"]["effective_enabled"] = False
    assert audit()["pairs"] == []


def test_asymmetric_slice_uses_bottom_origin_and_canvas_scale(scene):
    snapshot, audit = scene
    root, upper, lower = snapshot["nodes"]
    root["canvas"] = {"enabled": True, "reference_ppu": 200}
    upper["image"]["fill_center"] = False
    upper["image"]["effective_sprite"]["border"] = [0, 1, 0, 0]
    lower["rect"].update(pivot=[0, 0], size=[10, 2])
    pair, = audit()["pairs"]
    assert pair["remaining_pixels"] == 0 and not pair["assumed_reference_ppu"]
    upper["image"]["ppu_multiplier"] = 2
    assert audit()["pairs"][0]["remaining_pixels"] == 10
    lower["rect"]["anchored_position"] = [0, 6]
    assert audit()["pairs"][0]["remaining_pixels"] == 20


def test_nonzero_pixels_only_and_source_order(scene, tmp_path):
    snapshot, audit = scene
    root, upper, lower = snapshot["nodes"]
    lower["rect"].update(size=[3, 3], pivot=[0, 0])
    lower["image"]["effective_sprite"] = deepcopy(upper["image"]["effective_sprite"])
    upper["image"]["effective_sprite"] = None
    with Image.open(tmp_path / "Assets/f.png") as im:
        im.putpixel((0, 2), (255, 255, 255, 0))
        im.save(tmp_path / "Assets/f.png")
    pair, = audit()["pairs"]
    assert pair["nonzero_pixels"] == 8 and pair["remaining_pixels"] == 0
    upper["order"] = -1
    assert audit()["pairs"] == []


def test_duplicate_and_translucent_images_are_distinct_from_full_coverage(scene):
    snapshot, audit = scene
    root, upper, lower = snapshot["nodes"]
    upper["image"]["color"][3] = .9
    assert audit()["pairs"] == []
    upper["rect"] = deepcopy(lower["rect"])
    lower["image"]["effective_sprite"] = deepcopy(upper["image"]["effective_sprite"])
    report = audit()
    assert report["same_sprite_and_bounds_count"] == 1
    assert report["result_counts"] == {"contributes": 1}
    lower["image"]["color"][3] = 0
    assert audit()["pairs"] == []


def test_renderer_alpha_order_and_clipping(scene):
    snapshot, audit = scene
    root, upper, lower = snapshot["nodes"]
    snapshot["kind"] = "instance"
    upper["image"].update(depth=8, effective_color=[1, 1, 1, 0])
    lower["image"]["depth"] = 9
    assert audit()["pairs"] == []
    upper["image"]["effective_color"][3] = 1
    assert audit()["pairs"][0]["reason"] == "renderer_order"
    upper["image"]["depth"] = 10
    root["canvas"] = {"enabled": True, "reference_ppu": 100, "render_mode": "ScreenSpaceOverlay"}
    assert audit()["pairs"][0]["reason"] == "missing_screen_corners"
    lower["rect"]["screen_corners"] = [[21, 1], [21, 7], [29, 7], [29, 1]]
    upper["rect"]["screen_corners"] = [[0, 0], [0, 8], [10, 8], [10, 0]]
    assert audit()["pairs"][0]["reason"] == "screen_projection"
    lower["rect"]["screen_corners"] = [[1, 1], [1, 7], [9, 7], [9, 1]]
    root["canvas"].update(render_mode="ScreenSpaceCamera", camera={"enabled": True, "culling_mask": 1})
    assert audit()["pairs"][0]["reason"] == "canvas_camera"
    root["canvas"]["camera"]["culling_mask"] = 32
    assert audit()["pairs"][0]["result"] == "fully_covered"
    upper["image"]["culled"] = True
    assert audit()["pairs"] == []


@pytest.mark.parametrize("target,field,value,reason", [
    (0, "mask", {"enabled": True}, "mask"),
    (0, "canvas_group", {"enabled": True, "alpha": .5}, "canvas_group_alpha"),
    (1, "image.material", {"id": "custom"}, "canvas_layer_or_material"),
    (1, "image.type", "Filled", "unsupported_image_type_or_aspect"),
    (1, "image.effective_sprite.guid", "other", "sprite_guid_changed"),
    (1, "image.effective_sprite.path", "Packages/f.png", "requires_project_png"),
    (2, "rect.local_scale", [2, 1, 1], "scale_or_rotation"),
    (2, "rect.anchored_position", [.25, 0], "fractional_geometry"),
])
def test_uncertain_coverage_is_not_a_defect(scene, target, field, value, reason):
    snapshot, audit = scene
    node = snapshot["nodes"][target]
    *parts, leaf = field.split(".")
    for key in parts:
        node = node[key]
    node[leaf] = value
    pair, = audit()["pairs"]
    assert pair["result"] == "unverified" and pair["reason"] == reason
    assert "remaining_pixels" not in pair


def test_pagination_sorts_covered_first_and_reports_all_counts(scene):
    snapshot, audit = scene
    root, upper, lower = snapshot["nodes"]
    third = deepcopy(upper)
    third.update(order=2, id="other", path="Outline")
    third["image"]["fill_center"] = False
    snapshot["nodes"].append(third)
    report = audit(limit=1)
    assert report["count"] == 3 and len(report["pairs"]) == 1
    assert report["pairs"][0]["result"] == "fully_covered"
    assert len(audit(offset=1)["pairs"]) == 2
    with pytest.raises(ValueError, match="offset"):
        audit(offset=-1)


def test_mesh_effect_prevents_coverage_claim_but_preserves_same_sprite_evidence(scene):
    snapshot, audit = scene
    root, upper, lower = snapshot["nodes"]
    lower["rect"] = deepcopy(upper["rect"])
    lower["image"]["effective_sprite"] = deepcopy(upper["image"]["effective_sprite"])
    lower["components"] = [{"type": "UnityEngine.UI.Outline", "enabled": True}]
    pair, = audit()["pairs"]
    assert pair["same_sprite_and_bounds"] and pair["reason"] == "mesh_effect"
    lower["components"][0]["enabled"] = False
    assert audit()["pairs"][0]["result"] == "fully_covered"
    upper["image"]["effective_sprite"] = lower["image"]["effective_sprite"] = None
    assert audit()["same_sprite_and_bounds_count"] == 0
