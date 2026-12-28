"""从页面分组提取基础控件，按树的顺序核对实例能否保留原布局。"""

from copy import deepcopy

from .page_layouts import iter_layout_nodes
from .projects import ProjectError, _identifier
from .unity_contract import ControlDefinition, parse_model
from .unity_recipes import control_group, parse_recipe, recipe_resource_ids


def _fixed_groups(layout, node_ids):
    groups = dict.fromkeys(node_ids)
    for node in iter_layout_nodes(layout["nodes"]):
        if node["id"] in groups:
            groups[node["id"]] = node
    for key, group in groups.items():
        _check_group(key, group)
    return groups


def _check_group(node_id, group):
    if group is None:
        raise ProjectError(f"页面中找不到节点 {node_id}")
    if group["kind"] != "group":
        raise ProjectError(f"节点 {node_id}.kind 必须是 group")
    if "region" in group:
        raise ProjectError(f"节点 {node_id}.region 由页面决定，控件根需要固定尺寸")
    for axis in ("width", "height"):
        if type(group.get(axis)) is not int or group[axis] <= 0:
            raise ProjectError(f"节点 {node_id}.{axis} 必须是固定的正整数尺寸")


def _internal_pairs(layout, owners):
    pairs = {}
    for left, right in layout.get("checks", {}).get("allow_overlap", ()):
        owner = owners.get(left)
        if owner != owners.get(right):
            raise ProjectError(f"节点 {left} 与 {right} 的 checks.allow_overlap 跨越控件边界")
        if owner is not None:
            pairs.setdefault(owner, []).append((left, right))
    return pairs


def _expose_parameters(parameters, nodes, definition, recipe):
    if not isinstance(parameters, dict):
        raise ProjectError("parameters 必须按公开参数名指定内部节点属性")
    targets = {}
    for key, path in parameters.items():
        _identifier(key, "公开参数名")
        if not isinstance(path, str):
            raise ProjectError(f"参数 {key} 必须指定“节点 ID.text”或“节点 ID.asset_id”")
        node_id, _, field = path.rpartition(".")
        if not node_id or field not in ("text", "asset_id"):
            raise ProjectError(f"参数 {key} 的目标 {path!r} 必须是“节点 ID.text”或“节点 ID.asset_id”")
        if node_id not in nodes:
            raise ProjectError(f"参数 {key} 引用的节点 {node_id} 不在分组内部")
        node = nodes[node_id]
        kind = "text" if field == "text" else "image"
        if node["kind"] != kind:
            raise ProjectError(f"参数 {key} 的目标 {path} 需要 {kind} 节点")
        if path in targets:
            raise ProjectError(f"参数 {key} 与 {targets[path]} 重复指定节点属性 {path}")
        targets[path] = key
        definition["slots"][key] = {"kind": kind, "component_type": kind, "required": True, "description": ""}
        definition["parameters"][key] = {
            "slot_id": key, "property": field, "value_type": "string" if field == "text" else "asset_id",
            "required": False, "description": "",
        }
        recipe["slots"][key] = {"node_id": node["id"], "component": kind}


def extract_group(layout, node_id, control_id, parameters, *, name=None, description="", controls=None, size_range=None):
    """保留内部节点的原值作为默认值，只有显式指定的文字和图像可由实例覆盖。"""
    _identifier(control_id, "控件 ID")
    group = _fixed_groups(layout, [node_id])[node_id]
    children = group["children"]
    nodes = {node["id"]: node for node in iter_layout_nodes(children)}
    if "root" in nodes:
        # 制作定义使用 root 表示控件自身。仍按页面原 ID 查找参数、适配与重叠关系。
        children = deepcopy(children)
        nodes = {node["id"]: node for node in iter_layout_nodes(children)}
        suffix = 1
        while f"root.{suffix}" in nodes:
            suffix += 1
        nodes["root"]["id"] = f"root.{suffix}"

    dependencies = set()
    components = set()
    for node in (group, *nodes.values()):
        if "component_id" in node:
            components.add(node["component_id"])
        if node["kind"] == "control":
            nested_id = node["control_id"]
            if controls is None or nested_id not in controls:
                raise ProjectError(f"节点 {node['id']} 的嵌套控件 {nested_id} 缺少制作定义")
            dependencies.add(nested_id)
    # 嵌套实例提供的图像参数也是本控件的直接来源，按公开的参数类型识别。
    assets, styles = recipe_resource_ids(nodes.values(), [], None, controls)
    definition = {
        "name": control_id if name is None else name, "description": description, "control_type": "group",
        "base_control_id": None, "dependencies": sorted(dependencies),
        "source_component_ids": sorted(components), "asset_ids": sorted(assets),
        "text_style_ids": sorted(styles), "preview_asset_id": None,
        "layout": {f"{limit}_{axis}": group[axis] for limit in ("min", "max") for axis in ("width", "height")},
        "slots": {}, "parameters": {}, "states": {},
    }
    if size_range is not None:
        if not isinstance(size_range, dict):
            raise ProjectError("size_range 必须是按宽高上下限组织的对象")
        definition["layout"].update(size_range)
    recipe = {
        "kind": "base", "width": group["width"], "height": group["height"], "root_layout": group["layout"],
        "nodes": children, "slots": {}, "button": None,
    }
    if "component_id" in group:
        recipe["component_id"] = group["component_id"]
    adaptation = {nodes[key]["id"]: value for key, value in layout.get("unity_adaptation", {}).items() if key in nodes}
    if adaptation:
        recipe["unity_adaptation"] = adaptation
    pairs = _internal_pairs(layout, dict.fromkeys(nodes, node_id))
    if node_id in pairs:
        recipe["allow_overlap"] = [[nodes[left]["id"], nodes[right]["id"]] for left, right in pairs[node_id]]
    _expose_parameters(parameters, nodes, definition, recipe)
    return parse_model(ControlDefinition, definition, f"控件 {control_id}"), parse_recipe(recipe)


def _compare_fields(actual, expected, path, control_id):
    if actual == expected:
        return
    for field in sorted(actual.keys() | expected.keys()):
        label = f"{path}.{field}"
        if field not in actual or field not in expected:
            raise ProjectError(f"{label} 与控件 {control_id} 的字段声明不一致")
        left, right = actual[field], expected[field]
        if isinstance(left, dict) and isinstance(right, dict):
            _compare_fields(left, right, label, control_id)
        elif left != right:
            raise ProjectError(f"{label} 为 {left!r}，与控件 {control_id} 的 {right!r} 不一致")


def _match_tree(layout, group, control_id, item, targets):
    parameters, mapping = {}, {}

    def compare(node, target):
        source_id, target_id = node["id"], target["id"]
        label = f"节点 {source_id}"
        if node["kind"] != target["kind"]:
            raise ProjectError(f"{label}.kind 与控件 {control_id} 同一位置的节点 {target_id} 不一致")
        fields = {key: value for key, value in node.items() if key not in ("id", "children")}
        expected = {key: value for key, value in target.items() if key not in ("id", "children")}
        if node is group:
            for key in ("x", "y", "visual_offset"):
                fields.pop(key, None)
        else:
            mapping[source_id] = target_id
            _compare_fields(layout.get("unity_adaptation", {}).get(source_id, {}),
                            item.get("unity_adaptation", {}).get(target_id, {}),
                            f"{label}.unity_adaptation", control_id)
            if target_id in targets:
                key, parameter = targets[target_id]
                field = parameter["property"]
                value = fields.pop(field)
                if value != expected.pop(field) or parameter["required"]:
                    parameters[key] = value
        _compare_fields(fields, expected, label, control_id)
        children, targets_in_order = node.get("children", ()), target.get("children", ())
        if len(children) != len(targets_in_order):
            raise ProjectError(f"{label}.children 的节点数量与控件 {control_id} 不一致")
        for child, child_target in zip(children, targets_in_order, strict=True):
            compare(child, child_target)

    root = dict(control_group(item, "root"), width=item["width"], height=item["height"], children=item["nodes"])
    compare(group, root)
    placement = {key: group[key] for key in ("id", "x", "y", "width", "height") if key in group}
    if "visual_offset" in group:
        placement["visual_offset"] = dict(group["visual_offset"])
    return dict(placement, kind="control", control_id=control_id, parameters=parameters), mapping


def _match_groups(layout, groups, control_id, item):
    _identifier(control_id, "控件 ID")
    targets = {}
    for key, parameter in item["parameters"].items():
        slot = item["slots"][parameter["slot_id"]]
        targets[slot["node_id"]] = (key, parameter)
    matches = {key: _match_tree(layout, group, control_id, item, targets) for key, group in groups.items()}

    # 按原页面节点归属一次拆分重叠规则，节点对的顺序不影响语义。
    owners = {key: node_id for node_id, (_, mapping) in matches.items() for key in mapping}
    pairs = _internal_pairs(layout, owners)
    for node_id, (instance, mapping) in matches.items():
        # 未指定根布局和重叠规则时，预览会跳过所有直接子节点间的重叠检查。
        if "root_layout" not in item and "allow_overlap" not in item and len(item["nodes"]) > 1:
            raise ProjectError(f"节点 {node_id} 的 checks.allow_overlap 无法保留，控件 {control_id} 会跳过同级重叠检查")
        if node_id in pairs or item.get("allow_overlap"):
            inverse = {target: key for key, target in mapping.items()}
            actual = {tuple(sorted(pair)) for pair in pairs.get(node_id, ())}
            expected = {tuple(sorted((inverse[left], inverse[right]))) for left, right in item.get("allow_overlap", ())}
            if actual != expected:
                left, right = min(actual ^ expected)
                raise ProjectError(f"节点 {left} 与 {right} 的 checks.allow_overlap 与控件 {control_id} 不一致")
        matches[node_id] = instance, {key: f"{node_id}/{target}" for key, target in mapping.items()}
    return matches, owners


def match_group(layout, node_id, control_id, item, *, group=None):
    """只读比较单个候选。已有固定尺寸分组索引时，直接传入对应节点。"""
    groups = _fixed_groups(layout, [node_id]) if group is None else {node_id: group}
    matches, _ = _match_groups(layout, groups, control_id, item)
    return matches[node_id]


def replace_groups(layout, node_ids, control_id, item):
    """同一页内一次替换多个互不包含的分组，保留外部排列、适配和重叠规则。"""
    result = deepcopy(layout)
    groups = _fixed_groups(result, node_ids)
    matches, owners = _match_groups(result, groups, control_id, item)
    for node_id, group in groups.items():
        group.clear()
        group.update(matches[node_id][0])
    if "unity_adaptation" in result:
        for key in owners:
            result["unity_adaptation"].pop(key, None)
    checks = result.get("checks", {})
    if "allow_overlap" in checks:
        checks["allow_overlap"] = [pair for pair in checks["allow_overlap"] if pair[0] not in owners]
    return result, matches


def replace_group(layout, node_id, control_id, item):
    """用控件实例替换单个分组，返回新页面、实例及内部节点映射。"""
    result, matches = replace_groups(layout, [node_id], control_id, item)
    return result, *matches[node_id]
