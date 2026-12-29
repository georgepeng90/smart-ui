"""从制作定义生成 Unity CLI 请求，核对执行产物并维护当前登记。"""

from copy import deepcopy
from dataclasses import dataclass
from graphlib import TopologicalSorter
import json
import re
from uuid import uuid4

from .delivery_checks import binding_issues, font_issues, override_issues, pending_issues, sprite_issues
from .layout import ProjectLayout, UNITY_OUTPUT_ROOT
from .projects import ProjectError, _identifier, _json, _sha, spec_sha256
from .typography import effect_insets, visible_effects
from .unity import UnityStore, _closure, _contract, _fields
from .unity_cli import UnityCliClient, UnityCliError
from .unity_inputs import BuildInputs, require_clear
from .unity_prefabs import _is_file_id, inspect_prefab, verify_prefab
from .unity_recipes import recipe_layout, recipe_resource_ids


CONSTRUCTION = "unity/construction.json"
OPERATIONS = "unity/operations"
BUILD_SCHEMA_VERSION = 4
_RESULT_TARGET_STATES = {
    "plan": {"create", "update", "verify", "keep", "conflict", "skipped"},
    "apply": {"created", "updated", "verified", "unchanged", "failed", "skipped", "rolled_back", "recovery_required"},
    "verify": {"verified", "failed", "skipped"},
}


def _file_digest(path):
    if not path.exists():
        return None
    return _sha(path.read_bytes())


def _output_differences(layout, request, record):
    differences = []

    def compare(path, expected):
        actual = _file_digest(path)
        if actual != expected:
            differences.append({"path": layout.relative(path), "expected": expected, "actual": actual})

    def check(path, kind, key, expected, baseline):
        compare(layout.resolve(path), expected["sha256"])
        compare(layout.resolve(path + ".meta"), expected["meta_sha256"])
        state = f"unity/import-state/{kind}/{key}.json"
        compare(layout.persistent(state), baseline)
        compare(layout.persistent(state + ".pending"), None)

    for target in request["targets"]:
        expected = target["expected"]
        check(target["path"], target["kind"], target["id"],
              {"sha256": expected["prefab_sha256"], "meta_sha256": expected["meta_sha256"]},
              expected["baseline_sha256"])
    for key, asset in request["assets"].items():
        if asset.get("output_path"):
            check(asset["output_path"], "sprites", key, asset["expected"],
                  record.get("sprite_baselines", {}).get(key))
    return differences


def check_localization(keys, source, generated, placeholders):
    """比对同一 locale 下实际使用的文案键。"""
    unique = sorted(set(keys))
    return {
        "missing_source": [key for key in unique if key not in source],
        "missing_generated": [key for key in unique if key not in generated],
        "different": {key: {"source": source[key], "generated": generated[key]}
                      for key in unique if key in source and key in generated and source[key] != generated[key]},
        "placeholders": [key for key in unique if key in placeholders],
    }


def _bytes(value):
    return (_json(value) + "\n").encode("utf-8")


def _path(value, label, *, suffix=None):
    normalized = ProjectLayout._relative_directory(value, label)
    if normalized != value or not normalized.startswith("Assets/") or (suffix and not value.endswith(suffix)):
        raise ProjectError(f"{label} 必须是 Assets/ 下使用 / 的规范相对路径" + (f"，后缀为 {suffix}" if suffix else ""))
    return value


def _config(value):
    if not isinstance(value, dict) or "fonts" not in value or value.keys() - {"fonts", "output_root", "external_sprites"}:
        raise ProjectError("Unity 构建配置必须包含 fonts，可指定 output_root 和 external_sprites")
    if "output_root" in value:
        root = _path(value["output_root"], "Unity output_root")
        if any(part.strip() != part or part.endswith(".") or re.search(r'[<>:"|?*\x00-\x1f]', part)
               for part in root.split("/")):
            raise ProjectError("Unity output_root 包含非法目录名")
    sprites = value.get("external_sprites", {})
    if not isinstance(sprites, dict):
        raise ProjectError("Unity external_sprites 必须按图素 ID 提供已有 Sprite")
    paths = {}
    for key, sprite in sprites.items():
        _identifier(key, "Unity 外部图素")
        _fields(sprite, {"path", "guid"}, f"Unity 外部图素 {key}")
        path = _path(sprite["path"], f"Unity 外部图素 {key}.path", suffix=".png").casefold()
        if path in paths:
            raise ProjectError(f"Unity 外部图素 {key} 与 {paths[path]} 指向同一路径，请复用同一图素 ID")
        paths[path] = key
        if not isinstance(sprite["guid"], str) or not re.fullmatch(r"[0-9a-f]{32}", sprite["guid"]):
            raise ProjectError(f"Unity 外部图素 {key}.guid 必须是 32 位小写 GUID")
    if not isinstance(value["fonts"], dict):
        raise ProjectError("Unity fonts 必须是按文字角色 ID 组织的对象")
    for key, font in value["fonts"].items():
        _identifier(key, "Unity 字体角色")
        fields = {"font_asset_path", "font_asset_guid", "material_path", "material_guid"}
        if isinstance(font, dict) and "effects_sha256" in font:
            fields.add("effects_sha256")
            if not isinstance(font["effects_sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", font["effects_sha256"]):
                raise ProjectError(f"Unity 字体 {key}.effects_sha256 必须是 64 位小写 SHA-256")
        _fields(font, fields, f"Unity 字体 {key}")
        for prefix in ("font_asset", "material"):
            _path(font[prefix + "_path"], f"Unity 字体 {key}.{prefix}_path")
            if not isinstance(font[prefix + "_guid"], str) or not re.fullmatch(r"[0-9a-f]{32}", font[prefix + "_guid"]):
                raise ProjectError(f"Unity 字体 {key}.{prefix}_guid 必须是 32 位小写 GUID")
    return deepcopy(value)


def read_construction(root, *, layout=None):
    """只读取构建资料，不递归打开 ProjectStore 或控件目录。"""
    layout = layout if layout is not None else ProjectLayout(root)
    path = layout.persistent(CONSTRUCTION)
    if not path.exists():
        return {"schema_version": 1, "config": None, "recipes": {}, "bindings": {}}, None
    try:
        value = json.loads(path.read_bytes())
        _fields(value, {"schema_version", "config", "recipes", "bindings"}, CONSTRUCTION)
        if type(value["schema_version"]) is not int or value["schema_version"] != 1:
            raise ProjectError(f"{CONSTRUCTION} 只接受 schema_version=1")
        if value["config"] is not None:
            _config(value["config"])
        for field in ("recipes", "bindings"):
            if not isinstance(value[field], dict):
                raise ProjectError(f"{CONSTRUCTION}.{field} 必须是对象")
            for key in value[field]:
                _identifier(key, field)
        return value, spec_sha256(value)
    except (OSError, ValueError, TypeError) as error:
        raise ProjectError(f"无法读取 {CONSTRUCTION}：{error}") from error


def _inspect_result_prefab(root, request, registry, target, item, sources):
    path = item["path"]
    local = item["slot_bindings"]
    if not isinstance(local, dict):
        raise ProjectError(f"Unity 产物 {path} 的 slot_bindings 必须是对象")
    bindings = dict(local)
    expected = {node["id"]: node["control_id"] for node in target["nodes"] if node["kind"] == "control"}
    instances = item["instances"]
    if not isinstance(instances, dict) or instances.keys() != expected.keys():
        raise ProjectError(f"Unity 产物 {path} 的嵌套实例 ID 与请求不一致")
    scope_owners = {}
    index = 0
    for instance_id, slots in instances.items():
        control_id = expected[instance_id]
        if not isinstance(slots, dict) or slots.keys() != request["controls"][control_id]["slots"].keys():
            raise ProjectError(f"Unity 产物 {path} 的实例 {instance_id} 槽位与请求不一致")
        if not slots:
            continue
        registered = registry["controls"][control_id]["prefab"]["slot_sources"]
        scope = None
        for slot_id, entry in slots.items():
            label = f"Unity 产物 {path} 的实例 {instance_id}/{slot_id}"
            _fields(entry, {"scope_file_id", "control_id", "guid", "file_id"}, label)
            for field in ("scope_file_id", "file_id"):
                if not _is_file_id(entry[field]) or entry[field] == 0:
                    raise ProjectError(f"{label} 的 {field} 必须是非零有符号 64 位整数")
            source = registered[slot_id]
            source_file = registry["controls"][source["control_id"]]["prefab"]["file"]
            if (entry["control_id"], entry["guid"], entry["file_id"]) != (
                source["control_id"], source_file["guid"], source["file_id"],
            ):
                raise ProjectError(f"{label} 的来源 GUID、fileID 或控件 ID 与登记不一致")
            if scope is not None and scope != entry["scope_file_id"]:
                raise ProjectError(f"{label} 的实例容器 fileID 与该实例的其他槽位不一致")
            scope = entry["scope_file_id"]
        owner = scope_owners.setdefault(scope, instance_id)
        if owner != instance_id:
            raise ProjectError(f"Unity 产物 {path} 的实例 {instance_id} 与另一实例 {owner} 共用容器 fileID {scope}")
        key = f"instance-scope-{index}"
        while key in bindings:
            index += 1
            key = f"instance-scope-{index}"
        bindings[key] = scope
        index += 1
    file = inspect_prefab(root, path, item["guid"], bindings, sources)
    file["slot_bindings"] = dict(local)
    return file


@dataclass
class _ControlPlan:
    """同一快照中的控件输入。构建目标和依赖共用直接摘要，外部控件只提供引用。"""
    reference: dict
    dependency_input: dict
    resources: tuple[set, set]
    direct_input: dict | None = None
    direct_resources: tuple[set, set] | None = None
    direct_sha256: str | None = None


def _control_plan(inputs, key):
    from .component_usage import get_usage
    from .page_layouts import iter_layout_nodes

    snapshot = inputs.snapshot
    source = snapshot.source
    resolved, definition = source["unity_controls"], snapshot.effective[key]
    item, recipe = resolved[key], snapshot.construction["recipes"][key]
    kind = recipe["kind"]
    prefab = snapshot.registry["controls"][key]["prefab"]
    output = f"{snapshot.construction['config'].get('output_root', UNITY_OUTPUT_ROOT)}/Controls/{key}.prefab"
    if prefab:
        if kind != "external" and prefab["file"]["path"] != output:
            raise ProjectError(f"控件 {key} 已登记其他路径，请使用 external 定义引用已有预制体")
        output = prefab["file"]["path"]
    reference = {"path": output, "guid": prefab["file"]["guid"] if prefab else None,
                 "sha256": prefab["file"]["sha256"] if prefab else None,
                 "meta_sha256": prefab["file"]["meta_sha256"] if prefab else None,
                 "width": item["width"], "height": item["height"], "layout": item["layout"],
                 "slots": item["slots"], "parameters": item["parameters"],
                 "slot_sources": prefab["slot_sources"] if prefab else {}}
    nodes = list(iter_layout_nodes(recipe_layout(item)["nodes"]))
    dependency_input = {
        "definition": _contract(definition), "recipe": item["dependencies"], "path": output,
        "component_usage": {node["component_id"]: get_usage(source, node["component_id"])
                            for node in nodes if node["kind"] == "group" and "component_id" in node},
        # 生成控件的文件身份另行核对，首次登记不会改变制作输入。
        "external_prefab": prefab if kind == "external" else None,
    }
    resources = recipe_resource_ids(nodes, [], item["button"], resolved)
    if kind == "external":
        return _ControlPlan(reference, dependency_input, resources)

    base = definition["base_control_id"]
    overrides = recipe.get("overrides", [])
    if kind == "variant":
        require_clear(override_issues(resolved[base], overrides, f"变体 {key}", source["images"]))
        # 变体只写覆盖项，继承的图文仍属于依赖输入。
        direct_resources = recipe_resource_ids([], overrides, None, resolved)
        nodes = []
    else:
        nodes = inputs.flat_nodes(key, control=True)
        direct_resources = resources
    direct = {"id": key, "kind": kind, "path": output, "width": item["width"], "height": item["height"],
              "base_control_id": base, "nodes": nodes, "overrides": overrides, "slots": item["slots"],
              "button": recipe.get("button")}
    return _ControlPlan(reference, dependency_input, resources, direct, direct_resources)


def _direct_sha256(target, resource_ids, assets, fonts, controls):
    # 资源的生成前摘要不是设计输入，不能让首次创建后的第二次请求误判为修改。
    asset_ids, style_ids = resource_ids
    images = {key: {field: assets[key][field] for field in (
                  "output_path", "width", "height", "geometry", "external_path", "external_guid") if field in assets[key]}
              for key in asset_ids}
    nested = {node["control_id"] for node in target["nodes"] if node["kind"] == "control"}
    if target["kind"] == "variant":
        target = {key: value for key, value in target.items() if key not in ("slots", "width", "height")}
    return spec_sha256({"target": target, "assets": images,
        "fonts": {key: {field: value for field, value in fonts[key].items()
                        if not field.endswith("_sha256") or field == "font_asset_sha256"} for key in style_ids},
        "nested_identity": {key: controls[key]["path"] for key in nested}})


def _check_dependency(inputs, key, plan):
    snapshot = inputs.snapshot
    kind = plan.direct_input["kind"]
    try:
        baseline = inputs.baseline(kind, key)
    except (OSError, ValueError) as error:
        path = snapshot.layout.persistent(f"unity/import-state/{kind}/{key}.json")
        raise ProjectError(f"请先构建依赖控件 {key}，无法读取当前构建基线：{path}") from error
    if (not isinstance(baseline, dict) or baseline.get("project_id") != snapshot.source["project_id"]
            or baseline.get("path") != plan.reference["path"] or baseline.get("guid") != plan.reference["guid"]
            or baseline.get("direct_sha256") != plan.direct_sha256):
        raise ProjectError(f"请先构建依赖控件 {key}，当前制作输入与构建基线不一致")
    inputs.checked_dependencies.add(key)


class UnityBuildStore:
    def __init__(self, unity=None, cli=None):
        self.unity = unity if unity is not None else UnityStore()
        self.projects = self.unity.projects
        self.cli = cli if cli is not None else UnityCliClient()

    @staticmethod
    def _revision(expected, revision):
        if expected != revision or (expected is not None and not isinstance(expected, str)):
            raise ProjectError("Unity 构建资料 revision 冲突，请重新读取；首次使用 null")

    def _save(self, snapshot):
        layout, construction = snapshot.layout, snapshot.construction
        self.projects._publish_batch(layout, {layout.persistent(CONSTRUCTION): _bytes(construction)})
        return {"revision": spec_sha256(construction), "construction": deepcopy(construction)}

    def context(self, project_root):
        root = self.projects._root(project_root)
        with self.projects._lock(root):
            snapshot = self.unity._read(root)
            operations = []
            layout = snapshot.layout
            for path in sorted(layout.persistent(OPERATIONS).glob("*/operation.json")):
                operation = self._operation_record(layout, path.parent.name)
                operations.append({key: operation[key] for key in ("request_id", "status", "operation", "error")})
            return {"revision": snapshot.construction_revision, "source_revision": snapshot.source_revision,
                    "registry_revision": snapshot.registry_revision, "construction": snapshot.construction,
                    "data_root": layout.data_root, "controls": snapshot.source["unity_controls"], "operations": operations,
                    "validation": "editor_execution_required"}

    def configure(self, project_root, expected_revision, config):
        root = self.projects._root(project_root)
        config = _config(config)
        with self.projects._lock(root):
            snapshot = self.unity._read(root)
            self._revision(expected_revision, snapshot.construction_revision)
            snapshot.construction["config"] = config
            return self._save(snapshot)

    def define_recipe(self, project_root, expected_revision, control_id, recipe,
                      definition=None, expected_registry_revision=None):
        from .unity_recipes import parse_recipe, validate_control_update
        root = self.projects._root(project_root)
        _identifier(control_id, "control_id")
        recipe = parse_recipe(recipe)
        if definition is None and expected_registry_revision is not None:
            raise ProjectError("仅同时提供公开控件 definition 时才可指定 expected_registry_revision")
        with self.projects._lock(root):
            snapshot = self.unity._read(root)
            self._revision(expected_revision, snapshot.construction_revision)
            construction = snapshot.construction
            controls = snapshot.registry["controls"]
            if definition is not None:
                self.unity._revision(expected_registry_revision, snapshot.registry_revision)
                self.projects._check_id_collision(controls, control_id, "control_id")
                snapshot.set_definition(control_id, definition)
            elif control_id not in controls:
                raise ProjectError(f"请先定义公开控件：{control_id}")
            construction["recipes"][control_id] = recipe
            validate_control_update(snapshot, control_id)
            if definition is not None:
                registered = self.unity._write(root, snapshot,
                                               {snapshot.layout.persistent(CONSTRUCTION): _bytes(construction)},
                                               include_catalog=False)
                return {"revision": spec_sha256(construction), "construction": deepcopy(construction),
                        "registry_revision": registered["revision"]}
            return self._save(snapshot)

    def set_bindings(self, project_root, expected_revision, page_id, bindings):
        root = self.projects._root(project_root)
        _identifier(page_id, "page_id")
        with self.projects._lock(root):
            snapshot = self.unity._read(root)
            self._revision(expected_revision, snapshot.construction_revision)
            self._bindings(snapshot, page_id, bindings)
            snapshot.construction["bindings"][page_id] = bindings
            return self._save(snapshot)

    @staticmethod
    def _bindings(snapshot, page_id, bindings, *, require_complete=False):
        from .page_layouts import iter_layout_nodes
        source, effective = snapshot.source, snapshot.effective
        if page_id not in source["layouts"]:
            raise ProjectError(f"正式页面不存在：{page_id}")
        if not isinstance(bindings, dict):
            raise ProjectError("页面 bindings 必须是按实例 ID 组织的对象")
        instances = {node["id"]: node for node in iter_layout_nodes(source["layouts"][page_id]["definition"]["nodes"])
                     if node["kind"] == "control"}
        for instance, node in instances.items():
            if node["control_id"] not in effective:
                raise ProjectError(f"页面 {page_id}/{instance} 引用的控件不存在：{node['control_id']}")
        if bindings.keys() - instances.keys():
            raise ProjectError(f"页面 {page_id} bindings 引用了不存在的控件实例")
        for instance, values in bindings.items():
            slots = effective[instances[instance]["control_id"]]["slots"]
            if not isinstance(values, dict) or values.keys() - slots.keys():
                raise ProjectError(f"页面 {page_id}/{instance} bindings 引用了不存在的公开槽位")
            for slot, value in values.items():
                if slots[slot]["kind"] not in ("content", "event", "data") or not isinstance(value, str) or not value.strip():
                    raise ProjectError(f"页面 {page_id}/{instance}/{slot} 必须是业务槽位的非空绑定键")
        if require_complete:
            require_clear(binding_issues(effective, instances, page_id, bindings))

    def prepare(self, project_root, expected_revision, control_ids, page_ids, operation="plan", adopt_matching=False):
        from .page_layouts import reference_size_check

        root = self.projects._root(project_root)
        if operation not in ("plan", "apply", "verify"):
            raise ProjectError("operation 必须是 plan、apply 或 verify")
        if adopt_matching and operation != "apply":
            raise ProjectError("adopt_matching 仅适用于 apply")
        for values, label in ((control_ids, "control_ids"), (page_ids, "page_ids")):
            if not isinstance(values, list) or not all(isinstance(item, str) for item in values) or len(set(values)) != len(values):
                raise ProjectError(f"{label} 必须是无重复 ID 的列表")
            for value in values:
                _identifier(value, label)
        if not control_ids and not page_ids:
            raise ProjectError("至少选择一个控件或正式页面")
        if control_ids and page_ids:
            raise ProjectError("请分开准备控件和页面请求，先构建并登记控件，再准备页面")
        with self.projects._lock(root):
            snapshot = self.unity._read(root)
            self._revision(expected_revision, snapshot.construction_revision)
            construction = snapshot.construction
            self._ensure_idle(root)
            request_id = uuid4().hex
            request = self._request(BuildInputs(snapshot), control_ids, page_ids, operation, request_id)
            if adopt_matching:
                request["adopt_matching"] = True
            layout = snapshot.layout
            require_clear(pending_issues(layout, request, construction["recipes"]))
            request_path = layout.persistent_relative(f"{OPERATIONS}/{request_id}/request.json")
            record = {"schema_version": 1, "request_id": request_id, "operation": operation, "status": "prepared",
                      "request_sha256": _sha(_bytes(request)), "source_revision": snapshot.source_revision,
                      "registry_revision": snapshot.registry_revision, "construction_revision": snapshot.construction_revision,
                      "bindings": {key: deepcopy(construction["bindings"].get(key, {})) for key in page_ids},
                      "error": None, "result_sha256": None}
            record["sprite_baselines"] = {
                key: _file_digest(layout.persistent(f"unity/import-state/sprites/{key}.json"))
                for key, asset in request["assets"].items() if asset.get("output_path")
            }
            self.projects._publish_batch(layout, {
                root / request_path: _bytes(request), layout.persistent(f"{OPERATIONS}/{request_id}/operation.json"): _bytes(record)})
            size_checks = {target["id"]: reference_size_check(snapshot.source, target)
                           for target in request["targets"] if target["kind"] == "page"}
            return {"request_id": request_id, "request_path": str(root / request_path), "request": request,
                    "reference_size_checks": size_checks,
                    "status": "prepared", "unity_execution": "not_performed"}

    def _request(self, inputs, control_ids, page_ids, operation, request_id, *, written_controls=()):
        snapshot = inputs.snapshot
        source, registry, construction = snapshot.source, snapshot.registry, snapshot.construction
        config = construction["config"]
        if config is None:
            raise ProjectError("请先配置 Unity fonts；无文字控件可使用空字体映射")
        layout = snapshot.layout
        if not layout.is_unity:
            raise ProjectError("Unity 构建需要在含 Assets 和 ProjectSettings 的 Unity 工程内创建项目")
        effective = snapshot.effective
        recipes, resolved = construction["recipes"], source["unity_controls"]
        for key in control_ids:
            if key not in recipes:
                raise ProjectError(f"控件 {key} 尚无制作定义")
            if recipes[key]["kind"] == "external":
                raise ProjectError(f"外部控件 {key} 只登记和引用，不由构建器改写")
        page_nodes, selected = {}, set(control_ids)
        for page_id in page_ids:
            self._bindings(snapshot, page_id, construction["bindings"].get(page_id, {}), require_complete=True)
            page_nodes[page_id] = inputs.flat_nodes(page_id)
            selected.update(node["control_id"] for node in page_nodes[page_id] if node["kind"] == "control")
        graph = {}

        def visit(key):
            if key in graph:
                return
            if key not in recipes:
                raise ProjectError(f"引用控件 {key} 缺少制作或外部预览定义")
            definition = registry["controls"][key]["definition"]
            dependencies = list(definition["dependencies"])
            if definition["base_control_id"] is not None:
                dependencies.append(definition["base_control_id"])
            graph[key] = dependencies
            for dependency in dependencies:
                visit(dependency)

        for key in sorted(selected):
            visit(key)
        ordered = list(TopologicalSorter(graph).static_order())
        # 目标由本次请求写入。其余控件必须先登记，生成的控件还必须与构建基线一致。
        requested = set(control_ids)
        dependencies = [key for key in ordered if key not in requested and key not in inputs.checked_dependencies]
        issues = self.unity._prefab_issues(snapshot, dependencies, written_controls=written_controls)
        for key in dependencies:
            if key in issues:
                raise ProjectError(f"请先构建或核对依赖控件 {key}：{issues[key]['message']}")

        plans = inputs.control_plans
        controls, targets = {}, []
        extra_assets, extra_styles = set(), set()
        for key in ordered:
            if key not in plans:
                plans[key] = _control_plan(inputs, key)
            plan = plans[key]
            controls[key] = plan.reference
            extra_assets.update(plan.resources[0])
            extra_styles.update(plan.resources[1])
        page_resources = {}
        for key, nodes in page_nodes.items():
            assets, styles = recipe_resource_ids(nodes, [], None, resolved)
            page_resources[key] = assets, styles
            extra_assets.update(assets)
            extra_styles.update(styles)
        # 构建只收集实际节点、状态和覆盖使用的图文，目录展示图仅在引用时导入。
        components = {component for key in ordered for component in effective[key]["source_component_ids"]}
        resources = inputs.sources(self.unity, extra_assets, extra_styles, components)
        assets, fonts, font_inputs = resources["assets"], {}, {}
        output_root = config.get("output_root", UNITY_OUTPUT_ROOT)
        sprite_directory = f"{output_root}/Sprites"
        external = config.get("external_sprites", {})
        paths = {item["path"].casefold(): key for key, item in external.items()}
        for key, asset in assets.items():
            require_clear(sprite_issues(key, asset))
            asset.setdefault("geometry", None)
            mapping = external.get(key)
            path = mapping["path"] if mapping else f"{sprite_directory}/{key}.png"
            if path.casefold() in paths and paths[path.casefold()] != key:
                raise ProjectError(f"Unity 图素 {key} 与 {paths[path.casefold()]} 指向同一路径，请复用同一图素 ID")
            paths[path.casefold()] = key
            if mapping:
                if inputs.file_hash(path) != asset["sha256"]:
                    raise ProjectError(f"外部 Sprite {key} 与登记原图的内容不一致：{path}")
                if not inputs.file_hash(path + ".meta") or not re.search(
                        r"(?m)^guid: " + mapping["guid"] + r"\s*$", inputs.asset_meta(path + ".meta")):
                    raise ProjectError(f"外部 Sprite {key} 的 GUID 不符：{path}")
                asset.update(output_path=None, external_path=path, external_guid=mapping["guid"],
                             external_meta_sha256=inputs.file_hash(path + ".meta"))
                continue
            asset["output_path"] = path
            if asset["path"].rpartition("/")[0].casefold() == sprite_directory.casefold():
                record = source["images"][key]
                if (asset["path"] != asset["output_path"] or record.get("output_path") != asset["path"]
                        or record["provenance"]["kind"] != "component_export"):
                    raise ProjectError(f"Unity 构建目录只复用同一资产正式导出的 PNG：{asset['path']}")
            asset["expected"] = {"sha256": inputs.file_hash(asset["output_path"]),
                                 "meta_sha256": inputs.file_hash(asset["output_path"] + ".meta")}
        for key, style in resources["text_styles"].items():
            require_clear(font_issues(inputs, config, key, style))
            fonts[key] = deepcopy(config["fonts"][key]) | {
                field: deepcopy(style[field]) for field in ("font_size", "line_height", "letter_spacing", "fill")}
            if fonts[key].pop("effects_sha256", None):
                fonts[key].update(effects=visible_effects(style), effect_insets=effect_insets(style))
            font_inputs[key] = {"source_sha256": style["font_sha256"]}
            for prefix in ("font_asset", "material"):
                path = fonts[key][prefix + "_path"]
                digest = inputs.file_hash(path)
                if digest is None:
                    raise ProjectError(f"Unity 文字角色 {key} 的资源不存在：{path}")
                font_inputs[key][prefix] = digest
                try:
                    text = inputs.asset_meta(path + ".meta")
                except (OSError, UnicodeError) as error:
                    raise ProjectError(f"Unity 文字角色 {key} 无法读取资源 .meta：{path}") from error
                if not re.search(r"(?m)^guid: " + fonts[key][prefix + "_guid"] + r"\s*$", text):
                    raise ProjectError(f"Unity 文字角色 {key} 的资源 GUID 不符：{path}")
                fonts[key][prefix + "_sha256"] = digest
                fonts[key][prefix + "_meta_sha256"] = inputs.file_hash(path + ".meta")
        for key in ordered:
            plan = plans[key]
            if plan.direct_input is None:
                continue
            if plan.direct_sha256 is None:
                plan.direct_sha256 = _direct_sha256(plan.direct_input, plan.direct_resources, assets, fonts, controls)
            if key in requested:
                targets.append(plan.direct_input | {"direct_sha256": plan.direct_sha256})
            elif key not in inputs.checked_dependencies:
                _check_dependency(inputs, key, plan)
        for key, nodes in page_nodes.items():
            definition = source["layouts"][key]["definition"]
            page = {"id": key, "kind": "page", "path": f"{output_root}/Pages/{key}.prefab",
                    "width": definition["width"], "height": definition["height"], "base_control_id": None,
                    "background": definition["background"], "nodes": nodes, "overrides": [], "slots": {}, "button": None}
            page["direct_sha256"] = _direct_sha256(page, page_resources[key], assets, fonts, controls)
            targets.append(page)

        for target in targets:
            kind, key = target["kind"], target["id"]
            if len(targets) == 1:
                scoped_controls = ordered
            elif kind == "page":
                nested = {node["control_id"] for node in target["nodes"] if node["kind"] == "control"}
                scoped_controls = _closure(nested, registry["controls"])
            else:
                scoped_controls = _closure([key], registry["controls"])
            dependency_assets, dependency_styles = set(), set()
            if kind == "page":
                dependency_assets.update(page_resources[key][0])
                dependency_styles.update(page_resources[key][1])
            source_components = set()
            for control_id in scoped_controls:
                image_ids, text_ids = plans[control_id].resources
                dependency_assets.update(image_ids)
                dependency_styles.update(text_ids)
                source_components.update(effective[control_id]["source_component_ids"])
            target["dependency_sha256"] = spec_sha256({"controls": {control_id: plans[control_id].dependency_input
                                                                  for control_id in scoped_controls},
                "assets": {asset_id: {k: v for k, v in assets[asset_id].items() if k != "expected"}
                           for asset_id in dependency_assets},
                "fonts": {style_id: {"mapping": fonts[style_id], "sources": font_inputs[style_id]} for style_id in dependency_styles},
                "components": {component_id: resources["component_inputs"][component_id] for component_id in source_components}})
            target["expected"] = inputs.expected_files(kind, key, target["path"])
        return {"schema_version": BUILD_SCHEMA_VERSION, "request_id": request_id, "operation": operation,
                "project_id": source["project_id"], "output_root": output_root,
                "data_root": layout.data_root, "project_file": layout.relative(layout.project_file),
                "result_path": layout.persistent_relative(f"{OPERATIONS}/{request_id}/result.json"), "targets": targets,
                "assets": assets, "fonts": fonts, "controls": controls}

    @staticmethod
    def _operation_record(layout, request_id):
        if not isinstance(request_id, str) or not re.fullmatch(r"[0-9a-f]{32}", request_id):
            raise ProjectError("request_id 必须是准备请求时返回的 32 位标识")
        try:
            record = json.loads(layout.persistent(f"{OPERATIONS}/{request_id}/operation.json").read_bytes())
            if (not isinstance(record, dict) or type(record.get("schema_version")) is not int
                    or record["schema_version"] != 1 or record["request_id"] != request_id
                    or record["operation"] not in _RESULT_TARGET_STATES or "error" not in record
                    or record["status"] not in ("prepared", "running", "indeterminate", "reconcile_required",
                                                "completed", "failed")):
                raise ProjectError(f"Unity 执行记录身份或状态无效：{request_id}")
            return record
        except (OSError, ValueError, KeyError, TypeError) as error:
            raise ProjectError(f"无法读取 Unity 执行记录 {request_id}：{error}") from error

    @staticmethod
    def _request_file(layout, record):
        request_id = record["request_id"]
        try:
            data = layout.persistent(f"{OPERATIONS}/{request_id}/request.json").read_bytes()
            request = json.loads(data)
            if not isinstance(request, dict):
                raise ProjectError("Unity 请求必须是 JSON 对象")
            if type(request.get("schema_version")) is not int or request["schema_version"] != BUILD_SCHEMA_VERSION:
                guidance = ("请使用发起本次执行的工具版本核对原回执，不要重放构建"
                            if record["status"] != "prepared" else "请按当前资料重新准备请求")
                raise ProjectError(f"Unity 请求 {request_id} 的 schema_version 不匹配，"
                                   f"当前要求 {BUILD_SCHEMA_VERSION}，{guidance}")
            if (request.get("data_root") != layout.data_root
                    or request.get("project_file") != layout.relative(layout.project_file)
                    or request.get("result_path") != layout.persistent_relative(f"{OPERATIONS}/{request_id}/result.json")):
                raise ProjectError("Unity 请求的项目数据路径不一致")
            if (request["request_id"] != request_id or request["operation"] != record["operation"]
                    or _sha(data) != record["request_sha256"]):
                raise ProjectError(f"执行请求身份或摘要不一致：{request_id}")
            return request
        except (OSError, ValueError, KeyError, TypeError) as error:
            raise ProjectError(f"无法读取 Unity 请求 {request_id}：{error}") from error

    def _operation(self, root, request_id):
        layout = ProjectLayout(root)
        record = self._operation_record(layout, request_id)
        return layout.persistent(f"{OPERATIONS}/{request_id}"), record, self._request_file(layout, record)

    def _ensure_idle(self, root, except_id=None, *, asset_ids=None):
        layout = ProjectLayout(root)
        for path in layout.persistent(OPERATIONS).glob("*/operation.json"):
            if path.parent.name == except_id:
                continue
            record = self._operation_record(layout, path.parent.name)
            if record["operation"] in ("plan", "verify"):
                continue
            if record["status"] not in ("running", "indeterminate", "reconcile_required"):
                continue
            if asset_ids is not None and not asset_ids.intersection(self._request_file(layout, record)["assets"]):
                continue
            raise ProjectError(f"Unity 请求 {record['request_id']} 尚未核对，必须先 reconcile，不能重放构建")

    def _current_inputs(self, root, record, request, *, executed):
        """资料发生变化时只复核请求范围。执行后再由回执核对本次写出的文件。"""
        snapshot = self.unity._read(root)
        control_ids = [target["id"] for target in request["targets"] if target["kind"] != "page"]
        if (snapshot.source_revision, snapshot.registry_revision, snapshot.construction_revision) == (
                record["source_revision"], record["registry_revision"], record["construction_revision"]):
            # 修改工程里的外部依赖不会改变 SmartUI 资料版本。
            inputs = BuildInputs(snapshot)
            for key, asset in request["assets"].items():
                path = asset.get("external_path")
                if path and (inputs.file_hash(path) != asset["sha256"]
                             or inputs.file_hash(path + ".meta") != asset["external_meta_sha256"]):
                    raise ProjectError(f"外部 Sprite {key} 的原图、GUID 或导入设置已变化：{path}")
            for key, font in request["fonts"].items():
                if font.get("effects"):
                    for prefix in ("font_asset", "material"):
                        path = font[prefix + "_path"]
                        if (inputs.file_hash(path) != font[prefix + "_sha256"]
                                or inputs.file_hash(path + ".meta") != font[prefix + "_meta_sha256"]):
                            raise ProjectError(f"文字角色 {key} 的字体或材质已经变化，请重新核对效果：{path}")
            if executed:
                for key in request["controls"].keys() - set(control_ids):
                    verify_prefab(root, snapshot.registry["controls"][key]["prefab"]["file"])
            return snapshot

        page_ids = [target["id"] for target in request["targets"] if target["kind"] == "page"]
        if record["bindings"] != {key: snapshot.construction["bindings"].get(key, {}) for key in page_ids}:
            raise ProjectError("Unity 请求所选页面的业务绑定已改变")
        current = self._request(BuildInputs(snapshot), control_ids, page_ids,
                                request["operation"], request["request_id"],
                                written_controls=set(control_ids) if executed else ())
        if not executed:
            if request.get("adopt_matching"):
                current["adopt_matching"] = True
            if current != request:
                raise ProjectError("Unity 目标、依赖或预期文件状态已改变，不得使用过期请求")
        else:
            fields = ("kind", "id", "path", "direct_sha256", "dependency_sha256")
            if (current["project_id"] != request["project_id"] or current["controls"] != request["controls"]
                    or any(before[field] != after[field]
                           for before, after in zip(request["targets"], current["targets"], strict=True)
                           for field in fields)):
                raise ProjectError("Unity 执行期间目标或依赖的制作输入已改变")
        return snapshot

    def execute(self, project_root, request_id):
        root = self.projects._root(project_root)
        with self.projects._lock(root):
            directory, record, request = self._operation(root, request_id)
            if record["status"] != "prepared":
                raise ProjectError(f"请求 {request_id} 状态为 {record['status']}，只能查询和 reconcile，不可重复执行")
            self._ensure_idle(root, request_id)
            self._current_inputs(root, record, request, executed=False)
            record["status"] = "running"
            self.projects._publish_batch(ProjectLayout(root), {directory / "operation.json": _bytes(record)})
        # Unity 执行时释放项目写锁，登记前再核对所选目标及依赖。
        status, message = "indeterminate", "Unity CLI 已结束，同一次请求尚无结果文件"
        try:
            self.cli.execute(root, directory / "request.json")
        except UnityCliError as error:
            status, message = ("indeterminate" if error.indeterminate else "failed"), str(error)
        result_path = directory / "result.json"
        if not result_path.is_file():
            if request["operation"] in ("plan", "verify"):
                status = "failed"
            with self.projects._lock(root):
                layout = ProjectLayout(root)
                record = self._operation_record(layout, request_id)
                if record["status"] == "running" and not result_path.is_file():
                    record.update(status=status, error=message)
                    self.projects._publish_batch(layout, {directory / "operation.json": _bytes(record)})
                    return {"request_id": request_id, "status": status, "error": message}
        return self.reconcile(project_root, request_id)

    @staticmethod
    def _recorded_result(path, record):
        if not path.is_file() or _sha(data := path.read_bytes()) != record["result_sha256"]:
            raise ProjectError(f"已核对的 Unity 结果文件缺失或摘要已改变：{path}")
        return json.loads(data)

    def recover(self, project_root, request_id, *, confirm_stopped=False):
        """只关闭已经停止且没有遗留写入的请求，不修改 Unity 资源或伪造回执。"""
        root = self.projects._root(project_root)
        with self.projects._lock(root):
            layout = ProjectLayout(root)
            directory, record, request = self._operation(root, request_id)
            if record["status"] not in ("running", "indeterminate", "reconcile_required"):
                raise ProjectError("仅允许核对未完成的 Unity 请求")
            result = directory / "result.json"
            differences = _output_differences(layout, request, record)
            report = {"request_id": request_id, "status": record["status"], "differences": differences,
                      "has_result": result.is_file(), "closed": False}
            if confirm_stopped is not True:
                return report
            if differences:
                raise ProjectError("目标、基线或 .pending 与请求前不一致，请先核对恢复，不能关闭请求")
            if result.exists() and record["status"] != "reconcile_required":
                raise ProjectError("已有执行回执，请先使用 project_reconcile_unity_build")
            # The Editor claims this file exclusively before applying. A delayed dispatch
            # cannot create the same file after recovery has cancelled the request.
            gate = layout.persistent(f"{OPERATIONS}/{request_id}/apply.claim")
            try:
                try:
                    claim = gate.open("xb")
                except FileExistsError:
                    claim = gate.open("r+b")
                with claim:
                    if _output_differences(layout, request, record) or result.is_file() != report["has_result"]:
                        raise ProjectError("请求现场已变化，请重新核对")
                    record.update(status="failed", closed=True, error="已确认执行停止，文件与请求前一致，关闭此次请求")
                    self.projects._publish_batch(layout, {directory / "operation.json": _bytes(record)})
            except OSError as error:
                raise ProjectError(f"无法确认 Unity 请求已停止：{error}") from error
            return {**report, "closed": True, "status": "failed"}

    def reconcile(self, project_root, request_id):
        root = self.projects._root(project_root)
        with self.projects._lock(root):
            directory, record, request = self._operation(root, request_id)
            if record["status"] == "prepared":
                raise ProjectError("尚未执行的请求不能 reconcile")
            if record.get("closed"):
                return {"request_id": request_id, "status": "failed", "error": record["error"]}
            path = ProjectLayout(root).persistent(f"{OPERATIONS}/{request_id}/result.json")
            if record["result_sha256"] is not None:
                return {"request_id": request_id, "status": record["status"], "result": self._recorded_result(path, record),
                        "bindings": record["bindings"], "runtime_validation": "not_performed"}
            if not path.is_file():
                return {"request_id": request_id, "status": record["status"], "error": "同一次请求尚无完整结果；不能据此重复执行"}
            try:
                data = path.read_bytes()
                result = json.loads(data)
                if (not isinstance(result, dict) or type(result.get("schema_version")) is not int
                        or result["schema_version"] != BUILD_SCHEMA_VERSION or result.get("request_id") != request_id
                        or result.get("request_sha256") != record["request_sha256"]):
                    raise ProjectError("Unity 结果与本次请求的身份或摘要不符")
                if result.get("status") not in ("success", "failed") or not isinstance(result.get("targets"), list):
                    raise ProjectError("Unity 结果状态或目标列表无效")
                if result.get("recovery_required") or any(
                    isinstance(item, dict) and item.get("status") == "recovery_required" for item in result["targets"]
                ):
                    raise ProjectError(f"Unity 未能完整恢复资源，请检查备份 {result.get('recovery_path')}")
                expected = {(item["kind"], item["id"]): item for item in request["targets"]}
                seen = set()
                for item in result["targets"]:
                    key = (item["kind"], item["id"])
                    if key not in expected or key in seen or item["path"] != expected[key]["path"]:
                        raise ProjectError("Unity 结果的目标或路径与请求不符")
                    if item["status"] not in _RESULT_TARGET_STATES[request["operation"]] or (
                        result["status"] == "success" and item["status"] in ("failed", "conflict", "skipped", "rolled_back", "recovery_required")
                    ):
                        raise ProjectError(f"Unity 结果的目标状态无效：{key} {item['status']}")
                    seen.add(key)
                if seen != expected.keys():
                    raise ProjectError("Unity 结果缺少请求目标，不能认定执行完成")

                # A rejected or fully restored batch publishes only its receipt. It need not
                # register a Prefab against inputs that may have changed while Unity ran.
                outputs = [item for item in result["targets"]
                           if item["status"] in ("created", "updated", "verified", "unchanged")]
                if result["status"] == "failed" and not outputs:
                    if request["operation"] == "apply" and _output_differences(ProjectLayout(root), request, record):
                        raise ProjectError("Unity 失败后产物与请求前不一致，请核对实际文件和恢复记录")
                    snapshot = None
                else:
                    snapshot = self._current_inputs(root, record, request, executed=True)
                    registry, effective = snapshot.registry, snapshot.effective
                for item in outputs:
                    target = expected[item["kind"], item["id"]]
                    if target["kind"] == "page":
                        sources = sorted({request["controls"][node["control_id"]]["guid"]
                                          for node in target["nodes"] if node["kind"] == "control"})
                    else:
                        definition = registry["controls"][item["id"]]["definition"]
                        dependencies = list(definition["dependencies"])
                        if definition["base_control_id"]:
                            dependencies.append(definition["base_control_id"])
                        sources = sorted({registry["controls"][key]["prefab"]["file"]["guid"] for key in dependencies})
                    file = _inspect_result_prefab(root, request, registry, target, item, sources)
                    if any(file[field] != item[field] for field in ("sha256", "meta_sha256", "source_guids")):
                        raise ProjectError(f"Unity 产物与回执不一致：{item['path']}")
                    if target["kind"] != "page":
                        key = item["id"]
                        previous = registry["controls"][key]["prefab"]
                        if previous is not None and previous["file"]["guid"] != file["guid"]:
                            raise ProjectError(f"Unity 产物的已登记 GUID 发生变化：{item['path']}")
                        for other, control in registry["controls"].items():
                            existing = control["prefab"]
                            if other != key and existing is not None and (
                                existing["file"]["guid"] == file["guid"]
                                or existing["file"]["path"].casefold() == file["path"].casefold()
                            ):
                                raise ProjectError(f"Unity 产物 {item['path']} 的路径或 GUID 已由控件 {other} 登记")
                        slot_sources = self.unity._slot_sources(registry, effective, key, file["slot_bindings"])
                        registry["controls"][key]["prefab"] = {"file": file, "slot_sources": slot_sources,
                            "contract_sha256": _contract(effective[key])}
                record.update(status="completed" if result["status"] == "success" else "failed",
                              result_sha256=_sha(data), error=result.get("error"))
                artifacts = {directory / "operation.json": _bytes(record)}
                if snapshot is not None and request["operation"] != "plan":
                    self.unity._write(root, snapshot, artifacts, include_catalog=False)
                else:
                    self.projects._publish_batch(ProjectLayout(root), artifacts)
                return {"request_id": request_id, "status": record["status"], "result": result,
                        "bindings": record["bindings"], "runtime_validation": "not_performed"}
            except (ProjectError, ValueError, OSError, KeyError, TypeError) as error:
                record.update(status="reconcile_required", result_sha256=None, error=str(error))
                self.projects._publish_batch(ProjectLayout(root), {directory / "operation.json": _bytes(record)})
                raise ProjectError(f"Unity 已执行但结果尚未完成核对：{request_id}；{error}") from error
