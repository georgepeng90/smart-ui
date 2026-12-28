"""在同一项目版本上提取控件，预演或一次发布指定页面的替换。"""

from .browser_preview import PreviewSession
from .control_groups import extract_group, replace_groups
from .layout import ProjectLayout
from .page_dependencies import asset_source_issues, require_current_page_sources
from .page_layouts import iter_layout_nodes, resolve_definition, validate_definition
from .production_design import require_preserved_design_bases
from .projects import ProjectError, _identifier, spec_sha256
from .unity import _fields
from .unity_builds import CONSTRUCTION, _bytes
from .unity_contract import _BINDABLE_SLOTS
from .unity_recipes import validate_control_update


def _group_targets(targets):
    if not isinstance(targets, list) or not targets:
        raise ProjectError("targets 必须是非空的页面分组列表")
    pages = {}
    for index, target in enumerate(targets):
        _fields(target, {"layout_id", "node_id"}, f"targets[{index}]")
        layout_id, node_id = target["layout_id"], target["node_id"]
        _identifier(layout_id, "layout_id")
        _identifier(node_id, "node_id")
        selected = pages.setdefault(layout_id, {})
        if node_id in selected:
            raise ProjectError(f"重复选择页面分组 {layout_id}/{node_id}")
        selected[node_id] = index
    return pages


def _check_selection(page, selected, bindings, effective):
    layout_id = page["id"]
    nodes = {node["id"]: node for node in iter_layout_nodes(page["definition"]["nodes"])}
    for node_id in selected:
        group = nodes.get(node_id)
        if group is None or group["kind"] != "group":
            raise ProjectError(f"页面 {layout_id} 的 {node_id} 必须是现有分组")
        if node_id in bindings:
            raise ProjectError(f"页面 {layout_id} 的分组 {node_id} 仍有旧实例的业务绑定，请先清理")
        for child in iter_layout_nodes(group["children"]):
            if child["id"] in selected:
                raise ProjectError(f"页面 {layout_id} 不能同时选择祖先分组 {node_id} 和子节点 {child['id']}")
            if child["kind"] != "control":
                continue
            if child["id"] in bindings:
                raise ProjectError(f"替换 {layout_id}/{node_id} 会移除嵌套实例 {child['id']} 的业务绑定")
            # 页面只能绑定直接声明的实例，移入控件后将无法再填写这些必需槽位。
            for slot_id, slot in effective[child["control_id"]]["slots"].items():
                if slot["kind"] in _BINDABLE_SLOTS and slot["required"]:
                    raise ProjectError(f"替换 {layout_id}/{node_id} 会隐藏实例 {child['id']} "
                                       f"（控件 {child['control_id']}）的必填业务槽位 {slot_id}")


def _normalize(resolved, node_map):
    """只改写解析结果中的节点引用。文案、资产 ID 和其他业务值保留原样。"""
    def mapped(node_id):
        parent, separator, local = node_id.partition("/")
        return node_map.get(parent, parent) + separator + local

    for field in ("nodes", "layout_groups", "baseline_groups"):
        for node in resolved.get(field, ()):
            node["id"] = mapped(node["id"])
            if "node_ids" in node:
                node["node_ids"] = [mapped(key) for key in node["node_ids"]]
    for field in ("component_usage", "unity_adaptation"):
        resolved[field] = {mapped(key): value for key, value in resolved.get(field, {}).items()}
    checks = resolved.setdefault("checks", {})
    checks["allow_overlap"] = sorted(sorted(mapped(key) for key in pair) for pair in checks.get("allow_overlap", ()))


def _check_equivalence(layout_id, before, after, selected, node_map, item):
    _normalize(before, node_map)
    _normalize(after, {})
    before.setdefault("control_dependencies", {}).update(item["dependencies"])
    # 无显式根布局的控件默认跳过内部重叠检查。只有一个子节点时没有同级重叠。
    if "root_layout" not in item and "allow_overlap" not in item and len(item["nodes"]) == 1:
        for group in before["layout_groups"]:
            if group["id"] in selected and group["direction"] == "absolute":
                group["direction"] = "overlay"
    for field in sorted(before.keys() | after.keys()):
        if before.get(field) != after.get(field):
            raise ProjectError(f"页面 {layout_id} 替换前后解析出的 {field} 不一致")


class ControlEditor:
    def __init__(self, builder):
        self.builder = builder
        self.projects = builder.projects

    def extract(self, project_root, expected_revision, expected_registry_revision, expected_construction_revision,
                layout_id, node_id, control_id, parameters, *, name=None, description="", replace_source=True,
                operation="plan", size_range=None):
        if type(replace_source) is not bool:
            raise ProjectError("replace_source 必须是布尔值")
        return self._edit(project_root, expected_revision, expected_registry_revision, expected_construction_revision,
                          control_id, [{"layout_id": layout_id, "node_id": node_id}], operation,
                          extraction={"parameters": parameters, "name": name, "description": description,
                                      "size_range": size_range},
                          replace_source=replace_source)

    def replace(self, project_root, expected_revision, expected_registry_revision, expected_construction_revision,
                control_id, targets, *, operation="plan"):
        return self._edit(project_root, expected_revision, expected_registry_revision, expected_construction_revision,
                          control_id, targets, operation)

    def _edit(self, project_root, expected_revision, expected_registry_revision, expected_construction_revision,
              control_id, targets, operation, *, extraction=None, replace_source=True):
        if operation not in ("plan", "apply"):
            raise ProjectError("operation 只接受 plan 或 apply")
        _identifier(control_id, "control_id")
        pages = _group_targets(targets)
        root = self.projects._root(project_root)
        with self.projects._lock(root), PreviewSession() as preview:
            source, revision, registry, registry_revision, construction, construction_revision = self.builder._read(root)
            self.projects._revision(root, expected_revision, revision)
            self.builder.unity._revision(expected_registry_revision, registry_revision)
            self.builder._revision(expected_construction_revision, construction_revision)
            if extraction is not None:
                self.projects._check_id_collision(registry["controls"], control_id, "control_id")
                if control_id in registry["controls"]:
                    raise ProjectError(f"控件 {control_id} 已存在，提取不能覆盖已有控件")
            elif control_id not in source["unity_controls"]:
                raise ProjectError(f"控件 {control_id} 缺少制作定义")

            artifacts, result = {}, {}
            replacements = [None] * len(targets) if replace_source else []
            issues = asset_source_issues(source)
            effective = self.builder.unity._effective(registry, source) if replace_source else {}
            for layout_id, selected in pages.items():
                page = source["layouts"].get(layout_id)
                if page is None:
                    raise ProjectError(f"页面布局不存在：{layout_id}")
                try:
                    require_current_page_sources(source, page, issues)
                    if replace_source:
                        _check_selection(page, selected, construction["bindings"].get(layout_id, {}), effective)
                    before = resolve_definition(source, page["definition"], preview=preview)
                    if extraction is not None:
                        definition, recipe = extract_group(page["definition"], targets[0]["node_id"],
                                                           control_id, controls=source["unity_controls"], **extraction)
                        registry["controls"][control_id] = {"definition": definition, "prefab": None}
                        construction["recipes"][control_id] = recipe
                        validate_control_update(source, registry, construction["recipes"], control_id)
                        layout = ProjectLayout(root)
                        artifacts = self.builder.unity._registry_artifacts(layout, source, registry)
                        artifacts[layout.persistent(CONSTRUCTION)] = _bytes(construction)
                        result.update(definition=definition, recipe=recipe)
                    if replace_source:
                        self._replace_page(source, page, selected, control_id, replacements, before, preview)
                except (OSError, ValueError, ProjectError) as error:
                    raise ProjectError(f"页面 {layout_id} 的控件编辑失败：{error}") from error

            if replacements:
                require_preserved_design_bases(source, replacements)
            if operation == "apply":
                revision = self.projects._write(root, source, artifacts)["revision"]
                if extraction is not None:
                    registry_revision = spec_sha256(registry)
                    construction_revision = spec_sha256(construction)
            return {**result, "operation": operation, "revision": revision, "registry_revision": registry_revision,
                    "construction_revision": construction_revision, "control_id": control_id,
                    "replacements": replacements}

    @staticmethod
    def _replace_page(source, page, selected, control_id, replacements, before, preview):
        item = source["unity_controls"][control_id]
        definition, changes = replace_groups(page["definition"], selected, control_id, item)
        node_map = {}
        for node_id, index in selected.items():
            instance, mapping = changes[node_id]
            node_map.update(mapping)
            replacements[index] = {"layout_id": page["id"], "node_id": node_id,
                                   "instance": instance, "node_map": mapping}
        definition = validate_definition(**definition)
        after = resolve_definition(source, definition, preview=preview)
        _check_equivalence(page["id"], before, after, selected, node_map, item)
        page.update(definition=definition, sha256=spec_sha256(definition))
