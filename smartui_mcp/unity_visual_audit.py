"""对一次界面检查中的同级 Image 做局部坐标和源图 Alpha 分析。"""

from collections import Counter, defaultdict
from functools import lru_cache
from math import ceil, floor, isclose
import re

from PIL import Image

from .projects import ProjectStore
from .unity_inspection import _layout, _page, read_snapshot


class Unverified(Exception):
    """缺乏可靠的采样或排序依据。"""


def _bounds(rect, parent_size):
    # 使用共同父节点左下角作为原点。拉伸锚点的参考位置由子节点 pivot 决定。
    origin = tuple(span * (a + (b - a) * pivot) + offset - size * pivot
                   for span, a, b, pivot, offset, size in zip(
                       parent_size, rect["anchor_min"], rect["anchor_max"], rect["pivot"],
                       rect["anchored_position"], rect["size"]))
    return (*origin, *rect["size"])


def _axis(length, source, near, far, scale):
    # 与九宫格的三段网格对应。两侧放不下时，按同一比例缩小两条边。
    if min(near, far) < 0 or near + far > source or scale <= 0:
        raise Unverified("invalid_border")
    if near + far:
        scale = min(scale, length / (near + far))
    left, right = near * scale, far * scale
    for i in range(length):
        pos = i + .5
        if pos < left:
            texel = pos / scale
        elif pos >= length - right:
            texel = source - (length - pos) / scale
        else:
            texel = near + (pos - left) * (source - near - far) / (length - left - right)
        center = max(0., min(source - 1., round(texel - .5, 8)))
        yield floor(center), ceil(center), left <= pos < length - right


def _source(layout, sprite, sliced):
    path = sprite.get("path", "")
    if not path.startswith("Assets/") or not path.lower().endswith(".png") or not sprite.get("guid"):
        raise Unverified("requires_project_png")
    try:
        meta = layout.resolve(path + ".meta").read_text(encoding="utf-8-sig")
        if not re.search(r"^guid:\s*" + re.escape(sprite["guid"]) + r"\s*$", meta, re.M):
            raise Unverified("sprite_guid_changed")
        if re.search(r"^\s*(?:filterMode: 0|alphaUsage: [02]|enableMipMap: 1)\s*$", meta, re.M):
            raise Unverified("texture_import_settings")
        if not sliced and re.search(r"^\s*spriteMeshType: 1\s*$", meta, re.M):
            raise Unverified("tight_sprite_mesh")
        with Image.open(layout.resolve(path)) as im:
            if im.format != "PNG" or im.size[0] * im.size[1] > 4194304:
                raise Unverified("unsupported_texture")
            if sprite["rect"] != [0, 0, *im.size] or sprite["texture_size"] != list(im.size):
                raise Unverified("requires_full_size_sprite")
            return im.convert("RGBA").getchannel("A")
    except (OSError, Image.DecompressionBombError) as exc:
        raise Unverified("unreadable_sprite") from exc


def _sample(layout, node, width, height, reference_ppu, upper):
    image = node["image"]
    sprite = image["effective_sprite"]
    if not sprite:
        return [(1 << width) - 1] * height
    sliced = image["type"] == "Sliced" and any(sprite["border"])
    if image["type"] not in ("Sliced", "Simple") or (not sliced and image["preserve_aspect"]):
        raise Unverified("unsupported_image_type_or_aspect")
    alpha = _source(layout, sprite, sliced)
    left, bottom, right, top = sprite["border"] if sliced else (0, 0, 0, 0)
    scale = reference_ppu / (sprite["ppu"] * image["ppu_multiplier"]) if sliced else 1
    xs = list(_axis(width, alpha.width, left, right, scale))
    pixels = alpha.load()
    skip_center = sliced and not image["fill_center"]
    # 双线性采样时，底图任一参与点非零即有贡献，上图所有参与点全不透明才遮住底图。
    rows = []
    for y0, y1, mid_y in _axis(height, alpha.height, bottom, top, scale):
        y0, y1 = alpha.height - 1 - y0, alpha.height - 1 - y1
        bits = bytearray(b"0" * width)
        for x, (x0, x1, mid_x) in enumerate(xs):
            if skip_center and mid_x and mid_y:
                continue
            values = (pixels[x0, y0], pixels[x1, y0], pixels[x0, y1], pixels[x1, y1])
            hit = min(values) == 255 if upper else max(values) > 0
            if hit:
                bits[x] = ord("1")
        rows.append(int(bits[::-1], 2))
    return rows


def _context(node, index, instance):
    reference_ppu = None
    host = None
    layer = node["layer"]
    while node:
        if any(node.get(k, {}).get("enabled") for k in ("mask", "rect_mask")):
            raise Unverified("mask")
        group = node.get("canvas_group", {})
        if group.get("enabled") and group["alpha"] != 1:
            raise Unverified("canvas_group_alpha")
        canvas = node.get("canvas")
        if canvas and not canvas["enabled"]:
            raise Unverified("disabled_canvas")
        if canvas:
            host = canvas
            if reference_ppu is None:
                reference_ppu = canvas["reference_ppu"]
        node = index.get(node.get("parent"))
    if instance:
        if not host or host["render_mode"] == "WorldSpace":
            raise Unverified("missing_or_world_canvas")
        if host["render_mode"] == "ScreenSpaceCamera":
            camera = host.get("camera")
            if not camera or not camera["enabled"] or not camera["culling_mask"] & (1 << layer):
                raise Unverified("canvas_camera")
    return reference_ppu


def _projection(lower, upper, a, b):
    # 只在两层具有相同、轴对齐的屏幕投影时使用局部坐标的覆盖关系。
    back = lower["rect"].get("screen_corners")
    front = upper["rect"].get("screen_corners")
    if not back or not front:
        raise Unverified("missing_screen_corners")
    x, y = front[0]
    sx = (front[2][0] - x) / b[2]
    sy = (front[2][1] - y) / b[3]
    if min(sx, sy) <= 0:
        raise Unverified("screen_projection")
    for corners, rect in ((back, a), (front, b)):
        for (u, v), (i, j) in zip(corners, ((0, 0), (0, 1), (1, 1), (1, 0))):
            if (abs(x + sx * (rect[0] - b[0] + i * rect[2]) - u) > .01 or
                    abs(y + sy * (rect[1] - b[1] + j * rect[3]) - v) > .01):
                raise Unverified("screen_projection")


def _compare(lower, upper, a, b, index, sample, instance):
    for node in (lower, upper):
        rect, image = node["rect"], node["image"]
        for component in node.get("components", []):
            if component.get("enabled") and component["type"] in ("UnityEngine.UI.Shadow", "UnityEngine.UI.Outline"):
                raise Unverified("mesh_effect")
        if rect["local_scale"] != [1, 1, 1] or rect["local_rotation"] != [0, 0, 0, 1]:
            raise Unverified("scale_or_rotation")
        if node.get("canvas") or image["material"] or node["layer"] != lower["layer"]:
            raise Unverified("canvas_layer_or_material")
    if instance and not 0 <= lower["image"].get("depth", -1) < upper["image"].get("depth", -1):
        raise Unverified("renderer_order")
    reference = _context(lower, index, instance)
    _context(upper, index, instance)
    if instance:
        _projection(lower, upper, a, b)
    values = (*a[2:], *b[2:], a[0] - b[0], a[1] - b[1])
    if any(not isclose(v, round(v), abs_tol=.0001) for v in values):
        raise Unverified("fractional_geometry")
    w, h, tw, th, dx, dy = map(round, values)
    back = sample(lower["id"], w, h, reference or 100, False)
    front = sample(upper["id"], tw, th, reference or 100, True)
    total = sum(line.bit_count() for line in back)
    covered = sum((line & (front[y + dy] >> dx)).bit_count() for y, line in enumerate(back))
    return {"nonzero_pixels": total, "remaining_pixels": total - covered,
            "reference_ppu": reference or 100, "assumed_reference_ppu": reference is None}


def _alpha(image):
    return image.get("effective_color", image["color"])[3]


def audit_layers(layout, snapshot):
    index = {n["id"]: n for n in [*snapshot.get("ancestors", []), *snapshot["nodes"]]}
    groups = defaultdict(list)
    excluded = Counter()
    findings = []
    instance = snapshot["kind"] == "instance"
    for node in snapshot["nodes"]:
        image = node.get("image")
        if not image:
            continue
        if not image["effective_enabled"] or image.get("culled") or _alpha(image) <= 0:
            excluded["inactive_disabled_or_transparent"] += 1
            continue
        parent = index.get(node.get("parent"), {})
        if "rect" not in parent or "rect" not in node or min(node["rect"]["size"]) <= 0:
            excluded["no_sibling_geometry"] += 1
            continue
        groups[node["parent"]].append((node, _bounds(node["rect"], parent["rect"]["size"])))

    remaining_budget = 8000000

    @lru_cache(maxsize=32)
    def sample(identity, width, height, reference, upper):
        nonlocal remaining_budget
        if min(width, height) <= 0 or max(width, height) > 8192 or width * height > remaining_budget:
            raise Unverified("sampling_budget")
        remaining_budget -= width * height
        return _sample(layout, index[identity], width, height, reference, upper)

    if sum(len(group) * (len(group) - 1) // 2 for group in groups.values()) > 250000:
        raise ValueError("同级图像过多，请缩小检查的 root_path")
    for siblings in groups.values():
        siblings.sort(key=lambda row: row[0]["order"])
        for i, (lower, a) in enumerate(siblings):
            for j in range(i + 1, len(siblings)):
                upper, b = siblings[j]
                if any(a[k] < b[k] - .0001 or a[k] + a[k + 2] > b[k] + b[k + 2] + .0001 for k in (0, 1)):
                    continue
                row = {"lower": lower["path"], "upper": upper["path"],
                       "lower_id": lower["id"], "upper_id": upper["id"]}
                bottom, top = lower["image"], upper["image"]
                duplicate = (a == b and bottom["effective_sprite"] is not None
                             and bottom["effective_sprite"] == top["effective_sprite"])
                row["same_sprite_and_bounds"] = duplicate
                if _alpha(top) < 1 and not top["material"] and not duplicate:
                    excluded["translucent_upper"] += 1
                    continue
                if len(findings) >= 2000:
                    raise ValueError("同级图像候选超过 2000 对，请缩小检查的 root_path")
                try:
                    evidence = _compare(lower, upper, a, b, index, sample, instance)
                    row.update(evidence)
                    if _alpha(top) < 1:
                        row["remaining_pixels"] = row["nonzero_pixels"]
                    if not row["nonzero_pixels"]:
                        row["result"] = "transparent_source"
                    elif not row["remaining_pixels"]:
                        row["result"] = "fully_covered"
                    else:
                        row["result"] = "contributes"
                except Unverified as exc:
                    row.update(result="unverified", reason=str(exc))
                findings.append(row)
    findings.sort(key=lambda row: (row["result"] != "fully_covered", not row["same_sprite_and_bounds"],
                                   row["result"] != "unverified"))
    return dict(excluded), findings


def audit_ui(project_root, snapshot_id, offset=0, limit=50):
    _page(offset, limit)
    layout = _layout(project_root)
    with ProjectStore._lock(layout.root):
        snapshot = read_snapshot(layout, snapshot_id)
    excluded, pairs = audit_layers(layout, snapshot)
    return {"snapshot_id": snapshot_id, "request": snapshot["request"], "kind": snapshot["kind"],
            "model": "sibling_rects_current_png_bilinear_local_units", "excluded": excluded,
            "result_counts": dict(Counter(row["result"] for row in pairs)),
            "same_sprite_and_bounds_count": sum(row["same_sprite_and_bounds"] for row in pairs),
            "offset": offset, "count": len(pairs), "pairs": pairs[offset:offset + limit]}
