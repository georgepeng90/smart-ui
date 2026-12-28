"""核对浏览器重排后的实际图文矩形能否由嵌套 Prefab 的静态锚点得到。"""

from .layout_constraints import Box, anchored_box, control_size_matches, control_size_range
from .page_layouts import image_geometry, iter_layout_nodes, resolve_definition
from .projects import ProjectError
from .slicing import image_patches
from .unity_recipes import recipe_layout


def _image_box(node, patches):
    dx, dy = patches["content_offset"]
    return Box(node["x"] + dx, node["y"] + dy, *patches["image_size"])


def _rectangles(resolved):
    boxes = {group["id"]: Box(*group["box"]) for group in resolved.get("layout_groups", ())}
    for node in resolved["nodes"]:
        if node["kind"] == "image":
            # Unity 的 Image 按完整图像定位，内容框可能有留白或向外延伸。
            rect = _image_box(node, node["patch_plan"])
        else:
            rect = Box(node["x"], node["y"], node["width"], node["height"])
        boxes[node["id"]] = rect
    return boxes


def _same_edges(expected, actual):
    # 浏览器排版逐边取整，Unity 的 RectTransform 保留小数。
    dx, dy = expected.x - actual.x, expected.y - actual.y
    return max(abs(dx), abs(dy), abs(dx + expected.width - actual.width),
               abs(dy + expected.height - actual.height)) <= 0.500001


def _check_sliced_size(label, record, expected):
    geometry = image_geometry(record)
    if "borders" not in geometry:
        return
    content = geometry["content_rect"]
    size = (record["width"], record["height"])
    # 将 Unity 完整矩形扣除固定外扩，按与预览相同的切片条件检查实际内容尺寸。
    target = (round(expected.width - size[0] + content["width"], 6),
              round(expected.height - size[1] + content["height"], 6))
    try:
        image_patches(geometry, size, target)
    except ValueError as error:
        raise ProjectError(f"{label} 按 Unity 锚点伸缩后的切片尺寸不可用：{error}") from error


def _check_button_states(images, node, button, expected):
    # SpriteSwap 只更换图像，所有状态沿用正常状态下 Image 的矩形和切片类型。
    for name, asset_id in button["states"].items():
        label = f"按钮 {node['id']} 的 {name} 状态图 {asset_id}"
        record = images.get(asset_id)
        if record is None:
            raise ProjectError(f"{label} 未登记")
        _check_sliced_size(label, record, expected)
        geometry = image_geometry(record)
        try:
            patches = image_patches(geometry, (record["width"], record["height"]), (node["width"], node["height"]))
        except ValueError as error:
            raise ProjectError(f"{label} 不支持当前尺寸：{error}") from error
        if (geometry.get("borders") != node["geometry"].get("borders")
                or not _same_edges(expected, _image_box(node, patches))):
            raise ProjectError(f"{label} 的显示矩形或切片与正常状态不一致，Unity 切换状态时无法调整布局")


def check_static_sizes(state, recipes, resolved, *, preview=None):
    """只为改过尺寸的控件解析一次设计尺寸，并按各实例的实际父级逐层核对。"""
    controls = state["unity_controls"]
    references = {}
    actual = images_by_id = None

    def check(key, prefix, box):
        nonlocal actual, images_by_id
        item = controls[key]
        # 控件的尺寸范围约束实际 RectTransform，不能借用浏览器绘制的半像素容差。
        width, height = round(box.width, 6), round(box.height, 6)
        if not control_size_matches(item["layout"], width, height):
            raise ProjectError(f"控件 {key} 的实例 {prefix} 按 Unity 锚点计算后的尺寸 {width:g}×{height:g} "
                               f"超出公开布局范围（{control_size_range(item['layout'])}）")
        resized = (width, height) != (item["width"], item["height"])
        if not resized and (actual is None or actual[prefix] == box):
            return
        if recipes[key]["kind"] == "external":
            if not resized:
                return
            raise ProjectError(f"外部控件 {key} 的实例 {prefix} 只支持设计尺寸 "
                               f"{item['width']}×{item['height']}，无法从预览定义验证已有预制体的内部锚点")
        if actual is None:
            actual = _rectangles(resolved)
            images_by_id = {node["id"]: node for node in resolved["nodes"] if node["kind"] == "image"}
        if key not in references:
            design = resolve_definition(state, recipe_layout(item), preview=preview)
            references[key] = _rectangles(design)
        original = references[key]

        def visit(nodes, before, after):
            for node in nodes:
                node_id = node["id"]
                path = f"{prefix}/{node_id}"
                child, target = original[node_id], actual[path]
                settings = item.get("unity_adaptation", {}).get(node_id, {})
                expected = anchored_box(
                    Box(after.x + child.x - before.x, after.y + child.y - before.y, child.width, child.height),
                    settings, after.width - before.width, after.height - before.height)
                if min(expected.width, expected.height) <= 0 or not _same_edges(expected, target):
                    raise ProjectError(f"控件 {key} 的实例 {prefix} 调整为 {box.width}×{box.height} 后，"
                                       f"节点 {path} 的 Unity 静态锚点无法复现页面重排，"
                                       "请调整控件内部锚点、图像缩放方式或实例尺寸")
                if node["kind"] == "image":
                    image = images_by_id[path]
                    _check_sliced_size(path, state["images"][image["asset_id"]], expected)
                    if item["button"] and item["button"]["target_graphic"] == node_id:
                        _check_button_states(state["images"], image, item["button"], expected)
                # Unity 按浮点矩形逐层计算，不能用浏览器取整后的结果替代父级。
                if node["kind"] == "group":
                    visit(node["children"], child, expected)
                elif node["kind"] == "control":
                    check(node["control_id"], path, expected)

        visit(item["nodes"], Box(0, 0, item["width"], item["height"]), box)

    for instance in iter_layout_nodes(resolved["layout_tree"]):
        if instance["kind"] == "control":
            check(instance["control_id"], instance["id"],
                  Box(instance["x"], instance["y"], instance["width"], instance["height"]))
