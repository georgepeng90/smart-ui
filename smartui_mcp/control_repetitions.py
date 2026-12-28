"""只读查找可提取为控件或由已有控件替换的固定尺寸分组。"""

from collections import Counter, OrderedDict, defaultdict
from dataclasses import dataclass, field
from threading import Lock

from .control_groups import _fixed_groups, match_sized_groups
from .layout_constraints import control_size_matches
from .projects import ProjectError, _identifier


_MATCHES = ("exact", "text", "asset")
_MAX_PROJECTS = 4


def _freeze(value):
    if isinstance(value, dict):
        return frozenset((key, _freeze(item)) for key, item in value.items())
    if isinstance(value, list):
        return tuple(map(_freeze, value))
    return value


@dataclass(slots=True)
class _Group:
    location: tuple
    keys: tuple
    paths: tuple
    values: tuple
    size: tuple
    combined: bool
    node: dict
    overlaps: tuple


def _page_groups(layout_id, definition):
    """按子节点顺序记录内部关系。分组自身的位置、适配和外部重叠仍由页面决定。"""
    groups = {}
    adaptation = definition.get("unity_adaptation", {})
    overlaps = defaultdict(list)
    for left, right in definition.get("checks", {}).get("allow_overlap", ()):
        overlaps[left].append(right)

    def visit(node):
        if node["kind"] != "group":
            fixed = {key: value for key, value in node.items()
                     if key not in ("id", "x", "y", "visual_offset", "text", "asset_id")}
            if node["kind"] == "control":
                return _freeze(fixed), (), 1, ()
            prop = "text" if node["kind"] == "text" else "asset_id"
            return _freeze(fixed), ((f"{node['id']}.{prop}", node[prop]),), 1, ()

        children, fields, leaves, internal = [], [], 0, []
        for child in node["children"]:
            structure, exposed, count, nested_pairs = visit(child)
            placement = (child.get("x"), child.get("y"), _freeze(child.get("visual_offset")))
            children.append((structure, placement, _freeze(adaptation.get(child["id"]))))
            fields.extend(exposed)
            internal.extend(nested_pairs)
            leaves += count
        pairs = frozenset()
        if overlaps:
            positions = {child["id"]: i for i, child in enumerate(node["children"])}
            # 页面已校验只允许同级节点重叠。签名使用顺序，控件比较使用该子树内的原节点 ID。
            local = [(left, right) for left in positions for right in overlaps.get(left, ())]
            pairs = frozenset(tuple(sorted((positions[left], positions[right]))) for left, right in local)
            internal.extend(local)
        size = node.get("width"), node.get("height")
        structure = (size, node.get("component_id"), _freeze(node["layout"]), tuple(children), pairs)
        if all(type(axis) is int for axis in size):
            paths = tuple(path for path, _ in fields)
            values = tuple(value for _, value in fields)
            images = tuple(value for path, value in fields if path.endswith(".asset_id"))
            keys = ((structure, values), (structure, images), structure)
            groups[node["id"]] = _Group((layout_id, node["id"]), keys, paths, values, size,
                                        leaves > 1, node, tuple(internal))
        return structure, fields, leaves, internal

    for root in definition["nodes"]:
        if root["kind"] == "group":
            visit(root)
    return groups


@dataclass(slots=True)
class _Bucket:
    members: dict = field(default_factory=dict)
    # 各种图素组合及文案组合的数量，用于区分新增差异和已有的更强匹配。
    variants: Counter = field(default_factory=Counter)


@dataclass(slots=True)
class _Candidate:
    level: int
    representative: _Group
    bucket: _Bucket
    controls: list
    focus_count: int = 1

    def rank(self):
        # 有可用控件时优先核对复用。图素不同的候选较弱，同页重复的图文组合优先于跨页样例。
        return (not self.controls, self.level == 2, self.focus_count < 2,
                -len(self.bucket.members), self.level, self.representative.location)


def _target(location):
    return {"layout_id": location[0], "node_id": location[1]}


class _ProjectIndex:
    def __init__(self):
        self.pages = {}
        self.buckets = tuple(defaultdict(_Bucket) for _ in _MATCHES)
        self.control_versions = {}
        self.fixed_controls = defaultdict(list)
        self.ranged_controls = {}
        self.size_candidates = {}
        self.matches = {}

    def _remove_page(self, layout_id, removed):
        _, groups = self.pages.pop(layout_id)
        for group in groups.values():
            self.size_candidates.pop(group.size, None)
            for level, key in enumerate(group.keys):
                bucket = self.buckets[level][key]
                del bucket.members[group.location]
                if not bucket.members:
                    del self.buckets[level][key]
                    if level == 0 and key in self.matches:
                        removed.add(key)
                elif level:
                    variant = group.keys[level - 1]
                    bucket.variants[variant] -= 1
                    if not bucket.variants[variant]:
                        del bucket.variants[variant]

    def refresh(self, state):
        layouts, controls = state["layouts"], state["unity_controls"]
        removed = set()
        for layout_id in self.pages.keys() - layouts.keys():
            self._remove_page(layout_id, removed)
        for layout_id, page in layouts.items():
            if layout_id in self.pages:
                if self.pages[layout_id][0] == page["sha256"]:
                    continue
                self._remove_page(layout_id, removed)
            groups = _page_groups(layout_id, page["definition"])
            self.pages[layout_id] = page["sha256"], groups
            for group in groups.values():
                for level, key in enumerate(group.keys):
                    bucket = self.buckets[level][key]
                    bucket.members[group.location] = group
                    if level:
                        bucket.variants[group.keys[level - 1]] += 1

        # 分组可能只是改名、移动或换页。所有变更页入库后再清除消失的匹配结果。
        for key in removed:
            if key not in self.buckets[0]:
                del self.matches[key]

        # 仅登记或修改控件可以不改变项目 revision。
        versions = {key: item["dependencies"][key] for key, item in controls.items()}
        if versions != self.control_versions:
            self.control_versions = versions
            self.matches.clear()
            self.fixed_controls.clear()
            self.ranged_controls.clear()
            self.size_candidates.clear()
            for key, item in sorted(controls.items()):
                layout = item["layout"]
                if layout["min_width"] == layout["max_width"] and layout["min_height"] == layout["max_height"]:
                    self.fixed_controls[item["width"], item["height"]].append(key)
                else:
                    self.ranged_controls[key] = layout

    def _controls_for_size(self, size):
        if not self.ranged_controls:
            return self.fixed_controls.get(size, ())
        # 同尺寸的分组可能有大量不同文案。按页面实际用到的尺寸筛选一次，再分别比较节点。
        if size not in self.size_candidates:
            eligible = [key for key, layout in self.ranged_controls.items() if control_size_matches(layout, *size)]
            eligible.extend(self.fixed_controls.get(size, ()))
            self.size_candidates[size] = sorted(eligible)
        return self.size_candidates[size]

    def _matching_controls(self, state, group):
        # 完全相同的分组只核对一次。不同图素和文案必须分别核对公开参数。
        candidates = self._controls_for_size(group.size)
        if not candidates:
            return []
        key = group.keys[0]
        if key not in self.matches:
            layout_id, node_id = group.location
            definition = state["layouts"][layout_id]["definition"]
            scope = {"unity_adaptation": definition.get("unity_adaptation", {}),
                     "checks": {"allow_overlap": group.overlaps}}
            groups = {node_id: group.node}
            matches = []
            for control_id in candidates:
                try:
                    match_sized_groups(scope, groups, control_id, state["unity_controls"][control_id])
                except ProjectError:
                    continue
                matches.append(control_id)
            self.matches[key] = matches
        return self.matches[key]

    def _select(self, state, layout_id, node_id):
        pages = [layout_id] if layout_id is not None else sorted(self.pages)
        selected = {}

        def include(level, group, controls, bucket):
            key = level, group.keys[level]
            if key not in selected:
                selected[key] = _Candidate(level, group, bucket, controls)
            else:
                candidate = selected[key]
                candidate.focus_count += 1
                if controls and not candidate.controls:
                    candidate.representative, candidate.controls = group, controls

        for page_id in pages:
            groups = self.pages[page_id][1]
            for key in ([node_id] if node_id is not None else sorted(groups)):
                group = groups[key]
                controls = self._matching_controls(state, group)
                repeated = False
                if group.combined:
                    for level, signature in enumerate(group.keys):
                        bucket = self.buckets[level][signature]
                        if len(bucket.members) > 1 and (not level or len(bucket.variants) > 1):
                            include(level, group, controls, bucket)
                            repeated = True
                # 单个图素或单个分组仅在已有可匹配控件时提示。
                if not repeated and controls:
                    include(0, group, controls, self.buckets[0][group.keys[0]])
        return sorted(selected.values(), key=_Candidate.rank)

    def _detail(self, state, candidate):
        level, representative, bucket = candidate.level, candidate.representative, candidate.bucket
        parameters, differences, targets = {}, [], []
        existing = defaultdict(list)
        for location, group in sorted(bucket.members.items()):
            target = _target(location)
            targets.append(target)
            for control_id in self._matching_controls(state, group):
                existing[control_id].append(target)
            if level:
                changed = {}
                for index, (default, value) in enumerate(zip(representative.values, group.values, strict=True), 1):
                    if value != default:
                        path = representative.paths[index - 1]
                        kind = "text" if path.endswith(".text") else "image"
                        name = f"{kind}_{index}"
                        parameters[name] = path
                        changed[name] = value
                if changed:
                    differences.append({**target, "parameters": changed})
        return {"match": _MATCHES[level], "representative": _target(representative.location),
                "count": len(targets), "targets": targets, "parameters": parameters, "differences": differences,
                "existing_controls": [{"control_id": key, "targets": value} for key, value in sorted(existing.items())]}

    def find(self, state, layout_id, node_id, limit, offset):
        selected = self._select(state, layout_id, node_id)
        return {"total": len(selected), "limit": limit, "offset": offset,
                "candidates": [self._detail(state, item) for item in selected[offset:offset + limit]]}

    def suggestions(self, state, layout_id):
        suggestions = {}
        for candidate in self._select(state, layout_id, None):
            location = candidate.representative.location
            if location not in suggestions:
                suggestions[location] = {"match": _MATCHES[candidate.level], "representative": _target(location),
                                         "count": len(candidate.bucket.members), "control_ids": candidate.controls[:3]}
                if len(suggestions) == 5:
                    break
        return list(suggestions.values())


class RepetitionIndex:
    """各项目只保留当前页面的索引。项目锁保护单个索引，跨项目只在取用缓存时加锁。"""

    def __init__(self):
        self._projects = OrderedDict()
        self._lock = Lock()

    def _current(self, root, state):
        with self._lock:
            if root not in self._projects:
                if len(self._projects) == _MAX_PROJECTS:
                    self._projects.popitem(last=False)
                self._projects[root] = _ProjectIndex()
            self._projects.move_to_end(root)
            index = self._projects[root]
        index.refresh(state)
        return index

    def find(self, root, state, layout_id, node_id, limit, offset):
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ProjectError("limit 必须是 1 至 100 的整数")
        if type(offset) is not int or offset < 0:
            raise ProjectError("offset 必须是非负整数")
        if layout_id is not None:
            _identifier(layout_id, "layout_id")
            if layout_id not in state["layouts"]:
                raise ProjectError(f"页面布局不存在：{layout_id}")
        if node_id is not None:
            if layout_id is None:
                raise ProjectError("指定 node_id 时必须同时指定 layout_id")
            _identifier(node_id, "node_id")
            _fixed_groups(state["layouts"][layout_id]["definition"], [node_id])
        return self._current(root, state).find(state, layout_id, node_id, limit, offset)

    def suggestions(self, root, state, layout_id):
        return self._current(root, state).suggestions(state, layout_id)

    def batch_suggestions(self, root, state, layout_ids):
        index = self._current(root, state)
        return {key: index.suggestions(state, key) for key in layout_ids}
