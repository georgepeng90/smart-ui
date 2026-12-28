"""页面分组的局部定位、排列和对齐。"""

from dataclasses import dataclass
from math import floor


@dataclass(frozen=True)
class Box:
    x: float
    y: float
    width: float
    height: float

    def contains(self, other):
        return (self.x <= other.x and self.y <= other.y
                and other.x + other.width <= self.x + self.width
                and other.y + other.height <= self.y + self.height)

    def values(self):
        return [self.x, self.y, self.width, self.height]


def control_size_matches(layout, width, height):
    """检查控件实际宽高是否为正，且位于公开定义的闭区间内。"""
    for axis, value in (("width", width), ("height", height)):
        maximum = layout[f"max_{axis}"]
        if value <= 0 or value < layout[f"min_{axis}"] or (maximum is not None and value > maximum):
            return False
    return True


def control_size_range(layout):
    """将控件的固定尺寸或各轴可用范围格式化为像素。"""
    def describe(axis):
        low, high = layout[f"min_{axis}"], layout[f"max_{axis}"]
        if high is None:
            return f"至少 {low:g}"
        return f"{low:g}" if low == high else f"{low:g}～{high:g}"

    width, height = describe("width"), describe("height")
    if layout["min_width"] == layout["max_width"] and layout["min_height"] == layout["max_height"]:
        return f"{width}×{height} 像素"
    return f"宽 {width} 像素，高 {height} 像素"


def anchored_box(box, settings, delta_width, delta_height):
    """按 Unity 锚点和父级尺寸增量换算左上角矩形，保留小数像素。"""
    low = settings.get("anchor_min", (0, 1))
    high = settings.get("anchor_max", (0, 1))
    return Box(box.x + delta_width * low[0], box.y + delta_height * (1 - high[1]),
               box.width + delta_width * (high[0] - low[0]), box.height + delta_height * (high[1] - low[1]))


def _pixel_box(box):
    # 四条边分别取最近的整像素，半像素向右或向下取整。
    x, y = floor(box.x + 0.5), floor(box.y + 0.5)
    return Box(x, y, floor(box.x + box.width + 0.5) - x, floor(box.y + box.height + 0.5) - y)


def validate_group_layout(layout, label):
    if not isinstance(layout, dict):
        raise ValueError(f"{label}.layout 必须是对象")
    direction = layout.get("direction")
    if direction not in ("absolute", "row", "column", "overlay"):
        raise ValueError(f"{label}.layout.direction 必须是 absolute、row、column 或 overlay")
    allowed = {"direction", "padding"}
    if direction != "absolute":
        allowed |= {"align", "justify"}
    if direction in ("row", "column"):
        allowed.add("gap")
    extra = layout.keys() - allowed
    if extra:
        raise ValueError(f"{label}.layout 有不适用于 {direction} 的字段：{sorted(extra, key=str)}")
    align = ("start", "center", "end", "baseline") if direction == "row" else ("start", "center", "end")
    justify = ("start", "center", "end", "space-between") if direction in ("row", "column") else ("start", "center", "end")
    if layout.get("align", "start") not in align:
        raise ValueError(f"{label}.layout.align 必须是 {'、'.join(align)}")
    if layout.get("justify", "start") not in justify:
        raise ValueError(f"{label}.layout.justify 必须是 {'、'.join(justify)}")
    padding = layout.get("padding", 0)
    if isinstance(padding, dict):
        validate_insets(padding, f"{label}.layout.padding")
    else:
        _nonnegative(padding, f"{label}.layout.padding")
    _nonnegative(layout.get("gap", 0), f"{label}.layout.gap")
    return direction


def validate_insets(insets, field):
    if not isinstance(insets, dict) or insets.keys() != {"top", "right", "bottom", "left"}:
        raise ValueError(f"{field} 必须完整包含 top、right、bottom、left")
    for side, value in insets.items():
        _nonnegative(value, f"{field}.{side}")


def _nonnegative(value, field):
    if type(value) is not int or value < 0:
        raise ValueError(f"{field} 必须是非负整数像素")


def _inner_box(node, box):
    padding = node["layout"].get("padding", 0)
    top, right, bottom, left = (
        [padding[side] for side in ("top", "right", "bottom", "left")]
        if isinstance(padding, dict) else [padding] * 4
    )
    inner = Box(box.x + left, box.y + top, box.width - left - right, box.height - top - bottom)
    if min(inner.width, inner.height) < 1:
        raise ValueError(f"分组 {node['id']} 的尺寸为 {box.width}×{box.height}，padding 未留下可用内容区域"
                         f"（剩余 {inner.width}×{inner.height}，宽高须为正）")
    return inner


def _root_box(definition, node):
    region = node.get("region")
    if region == "canvas":
        return Box(0, 0, definition["width"], definition["height"])
    if region == "safe":
        insets = definition["safe_area"]
        return Box(insets["left"], insets["top"], definition["width"] - insets["left"] - insets["right"],
                   definition["height"] - insets["top"] - insets["bottom"])
    return Box(node["x"], node["y"], node["width"], node["height"])


def _aligned_start(free_space, alignment):
    if alignment == "center":
        return free_space // 2
    return free_space if alignment == "end" else 0


def _centered_start(node, axis, free_space, alignment):
    offset = node.get("visual_offset", {}).get(axis, 0)
    if offset and alignment != "center":
        raise ValueError(f"节点 {node['id']}.visual_offset.{axis} 仅适用于居中对齐的轴")
    return _aligned_start(free_space, alignment) - offset


def _size(value, available):
    return available if value == "fill" else value


def _share(pixels, slots, index):
    whole, remainder = divmod(pixels, slots)
    return whole + (index < remainder)


def _flow_boxes(node, inner, delta):
    layout, children = node["layout"], node["children"]
    horizontal = layout["direction"] == "row"
    main_delta, cross_delta = delta if horizontal else reversed(delta)
    main, cross = ("width", "height") if horizontal else ("height", "width")
    main_axis, cross_axis = ("x", "y") if horizontal else ("y", "x")
    available, cross_space = getattr(inner, main), getattr(inner, cross)
    gap = layout.get("gap", 0)
    align, justify = layout.get("align", "start"), layout.get("justify", "start")
    fill_count = sum(child[main] == "fill" for child in children)
    fixed = sum(child[main] for child in children if child[main] != "fill")
    gap_count = len(children) - 1
    free = available - fixed - gap * gap_count
    if free < fill_count:
        raise ValueError(f"分组 {node['id']} 的 {main} 无法容纳子节点尺寸及 gap"
                         f"（可用 {available} 像素，至少需要 {fixed + gap * gap_count + fill_count} 像素）")
    cursor = _aligned_start(0 if fill_count else free, justify)
    fills_used = 0
    for index, child in enumerate(children):
        main_size, main_change = child[main], 0
        if main_size == "fill":
            main_size = _share(free, fill_count, fills_used)
            if main_delta and child["kind"] == "group":
                # 多个 fill 分配余数时，各自得到的增量可能不同。
                main_change = main_size - _share(free - main_delta, fill_count, fills_used)
            fills_used += 1
        cross_size = _size(child[cross], cross_space)
        cross_change = cross_delta if child[cross] == "fill" else 0
        cross_start = _centered_start(child, cross_axis, cross_space - cross_size, align)
        if child.get("visual_offset", {}).get(main_axis, 0):
            raise ValueError(f"节点 {child['id']}.visual_offset.{main_axis} 不适用于排列轴")
        if horizontal:
            yield child, Box(inner.x + cursor, inner.y + cross_start, main_size, cross_size), (main_change, cross_change)
        else:
            yield child, Box(inner.x + cross_start, inner.y + cursor, cross_size, main_size), (cross_change, main_change)
        cursor += main_size + gap
        if not fill_count and justify == "space-between" and index < gap_count:
            cursor += _share(free, gap_count, index)


def _group_boxes(node, inner, delta, adaptation):
    layout = node["layout"]
    if layout["direction"] in ("row", "column"):
        yield from _flow_boxes(node, inner, delta)
        return
    for child in node["children"]:
        if layout["direction"] == "absolute":
            box = Box(inner.x + child["x"], inner.y + child["y"], child["width"], child["height"])
            if delta != (0, 0) and child["id"] in adaptation:
                box = _pixel_box(anchored_box(box, adaptation[child["id"]], *delta))
            change = (box.width - child["width"], box.height - child["height"])
        else:
            width, height = _size(child["width"], inner.width), _size(child["height"], inner.height)
            x = _centered_start(child, "x", inner.width - width, layout.get("justify", "start"))
            y = _centered_start(child, "y", inner.height - height, layout.get("align", "start"))
            box = Box(inner.x + x, inner.y + y, width, height)
            change = (delta[0] if child["width"] == "fill" else 0, delta[1] if child["height"] == "fill" else 0)
        yield child, box, change


def arrange_definition(definition, *, control_sizes=None, defer_content_width=False):
    """按绘制顺序排版。控件登记时可先按文字宽度下限检查静态尺寸。"""
    placed, groups, baseline_groups = [], [], []
    control_sizes = control_sizes or {}
    adaptation = definition.get("unity_adaptation", {})

    def place(node, box, delta=(0, 0)):
        control = control_sizes.get(node["id"])
        if control is not None:
            if not control_size_matches(control["layout"], box.width, box.height):
                raise ValueError(f"控件实例 {node['id']} 的布局尺寸 {box.width}×{box.height} "
                                 f"超出公开布局范围（{control_size_range(control['layout'])}）")
            # 嵌套控件以自身设计尺寸为基准，普通分组则沿用上一级排版分给它的增量。
            delta = (box.width - control["width"], box.height - control["height"])
        if node["kind"] != "group":
            leaf = {key: value for key, value in node.items() if key != "visual_offset"}
            placed.append(dict(leaf, x=box.x, y=box.y, width=box.width, height=box.height))
            return
        inner = _inner_box(node, box)
        child_ids = [child["id"] for child in node["children"]]
        layout = node["layout"]
        group = {"id": node["id"], "direction": layout["direction"], "box": box.values(),
                 "content_box": inner.values(), "node_ids": child_ids}
        if layout["direction"] != "absolute":
            group.update(align=layout.get("align", "start"), justify=layout.get("justify", "start"))
        if layout["direction"] in ("row", "column"):
            group["gap"] = layout.get("gap", 0)
        if "component_id" in node:
            group["component_id"] = node["component_id"]
        if "region" in node:
            group["region"] = node["region"]
        groups.append(group)
        if node["layout"].get("align") == "baseline":
            baseline_groups.append({"id": node["id"], "y": inner.y, "height": inner.height,
                                    "node_ids": child_ids})
        pending_row = False
        if defer_content_width and any(child["width"] == "content" for child in node["children"]):
            # 文字实测宽度至少为 1。按此下限仍放不下的固定内容和间距可立即报错。
            pending_row = layout["direction"] == "row"
            node = dict(node, children=[dict(child, width=1) if child["width"] == "content" else child
                                        for child in node["children"]])
        for child, child_box, change in _group_boxes(node, inner, delta, adaptation):
            if min(child_box.width, child_box.height) < 1 and child["id"] not in control_sizes:
                raise ValueError(f"节点 {child['id']} 按锚点调整后的尺寸 {child_box.width}×{child_box.height} 无效，"
                                 f"宽高须为正且不得超出分组 {node['id']} 的内容区域 {inner.width}×{inner.height}")
            if not inner.contains(child_box):
                raise ValueError(f"节点 {child['id']} 的布局内容区域 {child_box.width}×{child_box.height}"
                                 f"（{child_box.x}, {child_box.y}）超出分组 {node['id']} 的内边距边界"
                                 f" {inner.width}×{inner.height}（{inner.x}, {inner.y}）")
            if pending_row and child["width"] == "fill":
                # 同一行剩余宽度取决于实测结果，先不据此核对控件尺寸或子树。
                continue
            place(child, child_box, change)

    for node in definition["nodes"]:
        place(node, _root_box(definition, node))
    return placed, groups, baseline_groups
