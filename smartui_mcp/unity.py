"""维护 Unity 控件目录、文件登记及尚未执行导入的交付协议。"""

from copy import deepcopy
from dataclasses import dataclass, field
import json
import re

from . import unity_contract
from .layout import ProjectLayout
from .projects import ProjectError, ProjectStore, _identifier, _json, _sha, spec_sha256
from .unity_contract import (ControlDefinition, HandoffManifest, HandoffRequest, ManifestPrefab,
                             SlotSource, parse_model, validate_handoff)
from .unity_prefabs import inspect_prefab, verify_prefab


REGISTRY = "unity/registry.json"
DOCUMENT = "docs/unity-controls.md"


def catalog_revision(registry):
    """页面使用位置由布局派生，不改变控件、预制体和接入计划的版本。"""
    return spec_sha256({key: registry[key] for key in ("schema_version", "controls", "handoffs")})


@dataclass
class UnitySnapshot:
    """同一项目锁内读取的制作资料、公开目录和构建资料。"""
    layout: ProjectLayout
    source: dict
    source_revision: str
    construction: dict
    construction_revision: str | None
    registry: dict | None = None
    registry_revision: str | None = None
    definitions: dict = field(default_factory=dict)
    effective: dict = field(default_factory=dict)
    prefab_checks: dict = field(default_factory=dict)

    def set_definition(self, control_id, definition):
        """只解析本次输入，复用其它控件的声明，重新核对依赖和继承关系。"""
        public = parse_model(ControlDefinition, definition, f"控件 {control_id}")
        records = self.registry["controls"]
        previous = records.get(control_id)
        records[control_id] = {"definition": public, "prefab": previous["prefab"] if previous is not None else None}
        self.definitions = self.definitions | {control_id: public}
        self.effective = unity_contract.resolve_catalog(self.definitions, self.source)

    def uses(self, selected=None):
        from .control_library import control_uses

        return control_uses(self.source, self.registry, self.registry["controls"] if selected is None else selected)

    def versions(self):
        return {"source_revision": self.source_revision, "registry_revision": self.registry_revision,
                "construction_revision": self.construction_revision}


def _fields(value, expected, label):
    if not isinstance(value, dict) or set(value) != set(expected):
        raise ProjectError(f"{label} 必须恰好包含 {', '.join(sorted(expected))}")


def _model(model, value, label):
    return parse_model(model, value, label)


def _digest(value, label):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise ProjectError(f"{label} 必须是小写 SHA-256 摘要")


def _contract(definition):
    """说明文字不改变已经登记的控件接口。"""
    value = deepcopy(definition)
    for key in ("name", "description", "preview_asset_id"):
        value.pop(key)
    for collection in ("slots", "parameters"):
        for item in value[collection].values():
            item.pop("description")
    return spec_sha256(value)


def _asset_ids(definition):
    result = set(definition["asset_ids"])
    if definition["preview_asset_id"] is not None:
        result.add(definition["preview_asset_id"])
    for mapping in definition["states"].values():
        result.update(mapping.values())
    return result


def _closure(selected, controls):
    result = set()

    def visit(key):
        if key in result:
            return
        result.add(key)
        definition = controls[key]["definition"]
        if definition["base_control_id"] is not None:
            visit(definition["base_control_id"])
        for dependency in definition["dependencies"]:
            visit(dependency)

    for key in selected:
        visit(key)
    return sorted(result)


class UnityStore:
    """Unity 登记独立版本化，和项目制作资料共用同一把写锁。"""

    def __init__(self, projects=None):
        self.projects = projects if projects is not None else ProjectStore()

    def _read(self, root, *, require_catalog=True):
        from .unity_builds import read_construction
        from .unity_recipes import resolve_recipes

        layout = ProjectLayout(root)
        source, source_revision = self.projects._read_source(layout)
        construction, revision = read_construction(root, layout=layout)
        recipes = construction["recipes"]
        snapshot = UnitySnapshot(layout, source, source_revision, construction, revision)
        if require_catalog or recipes:
            self.load_catalog(snapshot)
        source["unity_controls"] = (resolve_recipes(snapshot.definitions, recipes, source, effective=snapshot.effective)
                                    if recipes else {})
        return snapshot

    def load_catalog(self, snapshot):
        """普通页面无制作定义时，只有变更已登记引用才需要读取公开目录。"""
        if snapshot.registry is not None:
            return
        if snapshot.layout.persistent(REGISTRY).exists():
            snapshot.registry = self._read_registry(snapshot.layout)
            records = snapshot.registry["controls"]
            snapshot.definitions = unity_contract.parse_definitions({key: item["definition"] for key, item in records.items()})
            snapshot.effective = unity_contract.resolve_catalog(snapshot.definitions, snapshot.source)
            snapshot.registry_revision = catalog_revision(snapshot.registry)
        else:
            snapshot.registry = {"schema_version": 1, "controls": {}, "handoffs": {}, "document_sha256": None}

    def _read_registry(self, layout):
        try:
            registry = json.loads(layout.persistent(REGISTRY).read_bytes())
            _fields(registry, {"schema_version", "controls", "handoffs", "document_sha256"}, REGISTRY)
            if type(registry["schema_version"]) is not int or registry["schema_version"] != 1:
                raise ProjectError(f"{REGISTRY} 只接受 schema_version=1")
            _digest(registry["document_sha256"], f"{REGISTRY}.document_sha256")
            for collection in ("controls", "handoffs"):
                if not isinstance(registry[collection], dict):
                    raise ProjectError(f"{REGISTRY}.{collection} 必须是对象")
            for key, record in registry["controls"].items():
                _fields(record, {"definition", "prefab"}, f"控件 {key}")
                if record["prefab"] is not None:
                    prefab = record["prefab"]
                    _fields(prefab, {"file", "contract_sha256", "slot_sources"}, f"控件 {key} 预制体登记")
                    _model(ManifestPrefab, prefab["file"], f"控件 {key} 预制体文件")
                    _digest(prefab["contract_sha256"], f"控件 {key} contract_sha256")
                    if not isinstance(prefab["slot_sources"], dict):
                        raise ProjectError(f"控件 {key} 的 slot_sources 必须是对象")
                    for slot, binding in prefab["slot_sources"].items():
                        _identifier(slot, f"控件 {key} 槽位")
                        _model(SlotSource, binding, f"控件 {key} 槽位 {slot}")
            seen = {}
            for key, record in registry["handoffs"].items():
                _identifier(key, "handoffs")
                self.projects._check_id_collision(seen, key, "handoffs")
                seen[key] = True
                _fields(record, {"request", "manifest", "page_signatures"}, f"接入计划 {key}")
                _model(HandoffRequest, record["request"], f"接入计划 {key}")
                _fields(record["manifest"], {"path", "sha256"}, f"接入计划 {key} 清单")
                expected = f"{layout.data_root}/unity/handoffs/{key}.json"
                if record["manifest"]["path"] != expected:
                    raise ProjectError(f"接入计划 {key} 清单路径必须为 {expected}")
                _digest(record["manifest"]["sha256"], f"接入计划 {key} 清单 sha256")
                signatures = record["page_signatures"]
                page_ids = {page["id"] for page in record["request"]["pages"]}
                if not isinstance(signatures, dict) or set(signatures) != page_ids:
                    raise ProjectError(f"接入计划 {key} 的 page_signatures 必须完整对应请求页面")
                for page_id, signature in signatures.items():
                    _fields(signature, {"direct_sha256", "dependency_sha256"}, f"接入计划 {key}/{page_id} 签名")
                    for field, value in signature.items():
                        _digest(value, f"接入计划 {key}/{page_id}/{field}")
            return registry
        except (OSError, ValueError, KeyError, TypeError) as error:
            raise ProjectError(f"无法读取 Unity 登记 {REGISTRY}：{error}") from error

    @staticmethod
    def _verify_handoff(path, project_id, handoff_id, record):
        relative = record["manifest"]["path"]
        try:
            payload = path.read_bytes()
            if _sha(payload) != record["manifest"]["sha256"]:
                raise ProjectError(f"接入清单摘要不一致：{relative}")
            manifest = _model(HandoffManifest, json.loads(payload), f"接入清单 {handoff_id}")
        except (OSError, ValueError) as error:
            raise ProjectError(f"无法读取接入清单 {relative}：{error}") from error
        signature_fields = ("direct_sha256", "dependency_sha256")
        signatures = {page["id"]: {field: page[field] for field in signature_fields}
                      for page in manifest["pages"]}
        request = {"schema_version": 1, "adapter_id": manifest["adapter_id"],
                   "adapter_version": manifest["adapter_version"], "pages": [
                       {field: value for field, value in page.items() if field not in signature_fields}
                       for page in manifest["pages"]]}
        if signatures != record["page_signatures"] or request != record["request"]:
            raise ProjectError(f"接入计划 {handoff_id} 的请求或页面签名与清单不一致")
        if manifest["handoff_id"] != handoff_id or manifest["project_id"] != project_id:
            raise ProjectError(f"接入清单 {handoff_id} 的项目或交付标识不一致")

    @staticmethod
    def _slot_sources(registry, effective, control_id, local):
        base_id = registry["controls"][control_id]["definition"]["base_control_id"]
        inherited = {}
        if base_id is not None:
            base = registry["controls"][base_id]["prefab"]
            if base is None:
                raise ProjectError(f"请先登记基础控件 {base_id} 的预制体")
            inherited = base["slot_sources"]
        return UnityStore.resolve_slot_sources(control_id, effective[control_id]["slots"], local, inherited)

    @staticmethod
    def resolve_slot_sources(control_id, slots, local, inherited):
        if not isinstance(local, dict) or set(local) - slots.keys():
            raise ProjectError(f"控件 {control_id} 的 slot_bindings 含未公开槽位")
        result = {}
        for slot in slots:
            if slot in local:
                result[slot] = {"control_id": control_id, "file_id": local[slot]}
            elif slot in inherited:
                result[slot] = deepcopy(inherited[slot])
            else:
                raise ProjectError(f"控件 {control_id} 的 slot_bindings 缺少本地公开槽位 {slot}")
        return result

    @staticmethod
    def _prefab_issues(snapshot, control_ids, *, written_controls=()):
        registry, effective = snapshot.registry, snapshot.effective
        # 执行后由回执复核刚写出的控件，不能把这次局部核对当作完整文件检查。
        checked = {} if written_controls else snapshot.prefab_checks

        def check(key):
            if key in checked:
                return checked[key]
            record = registry["controls"][key]
            prefab = record["prefab"]
            if prefab is None:
                checked[key] = {"code": "not_registered", "message": "尚未登记实际预制体文件"}
                return checked[key]
            try:
                if key not in written_controls:
                    verify_prefab(snapshot.layout.root, prefab["file"])
                if prefab["contract_sha256"] != _contract(effective[key]):
                    raise ProjectError("控件契约已改变，须核对预制体后重新登记")
                definition = record["definition"]
                dependencies = list(definition["dependencies"])
                if definition["base_control_id"] is not None:
                    dependencies.append(definition["base_control_id"])
                expected_sources = []
                for dependency in dependencies:
                    issue = check(dependency)
                    if issue:
                        raise ProjectError(f"依赖控件 {dependency} 未就绪：{issue['message']}")
                    target = registry["controls"][dependency]["prefab"]
                    expected_sources.append(target["file"]["guid"])
                if sorted(expected_sources) != prefab["file"]["source_guids"]:
                    raise ProjectError("基础或嵌套控件的 GUID 与登记的源预制体连接不一致")
                if prefab["slot_sources"] != UnityStore._slot_sources(registry, effective, key, prefab["file"]["slot_bindings"]):
                    raise ProjectError("继承槽位的对象身份已改变，须重新核对并登记")
                checked[key] = None
            except ProjectError as error:
                # 目录检查显式列出错误；交付入口会拒绝任何未就绪控件。
                checked[key] = {"code": "prefab_invalid", "message": str(error)}
            return checked[key]

        return {key: issue for key in control_ids if (issue := check(key))}

    def _control_entries(self, snapshot, uses):
        issues = self._prefab_issues(snapshot, uses)
        controls = {}
        for key, locations in uses.items():
            record = snapshot.registry["controls"][key]
            controls[key] = deepcopy(record) | {"effective_definition": snapshot.effective[key], "uses": locations,
                "file_status": "not_registered" if record["prefab"] is None else "invalid" if key in issues else "file_checked",
                "issue": issues.get(key), "unity_validation": "not_performed"}
        return controls

    def _context(self, root, snapshot, uses):
        registry, revision = snapshot.registry, snapshot.registry_revision
        controls = self._control_entries(snapshot, uses)
        return {"project_root": str(root), "revision": revision, "source_revision": snapshot.source_revision,
                "schema_version": 1, "configured": revision is not None, "controls": controls,
                "handoffs": deepcopy(registry["handoffs"]),
                "document": str(root / ProjectLayout.data_root / DOCUMENT) if revision is not None else None}

    def context(self, project_root):
        root = self.projects._root(project_root)
        with self.projects._lock(root):
            snapshot = self._read(root)
            return self._context(root, snapshot, snapshot.uses())

    def search_reusable(self, project_root, query, *, image_scope="public", width=None, height=None):
        from .control_library import matches_control, requested_size, search_library

        root = self.projects._root(project_root)
        size = requested_size(width, height)
        if image_scope not in ("public", "project"):
            raise ProjectError("image_scope 只接受 public 或 project")
        if not isinstance(query, str):
            raise ProjectError("query 必须是字符串")
        query = query.strip().casefold()
        with self.projects._lock(root):
            snapshot = self._read(root)
            selected = [key for key, item in snapshot.effective.items() if matches_control(query, key, item)]
            entries = self._control_entries(snapshot, snapshot.uses(selected))
            return snapshot.versions() | search_library(
                snapshot.source, entries, snapshot.construction["recipes"], query, image_scope, size)

    def inspect_control(self, project_root, control_id, *, parameters=None, width=None, height=None):
        from .control_library import inspect_instance, requested_size

        root = self.projects._root(project_root)
        _identifier(control_id, "control_id")
        size = requested_size(width, height)
        if parameters is not None and not isinstance(parameters, dict):
            raise ProjectError("parameters 必须是按公开参数 ID 组织的对象")
        with self.projects._lock(root):
            snapshot = self._read(root)
            if control_id not in snapshot.effective:
                raise ProjectError(f"控件不存在：{control_id}")
            entry = self._control_entries(snapshot, snapshot.uses([control_id]))[control_id]
            recipe = snapshot.construction["recipes"].get(control_id)
            return snapshot.versions() | inspect_instance(snapshot.source, control_id, entry, recipe, parameters or {}, size)

    def define_control(self, project_root, expected_revision, control_id, definition):
        from .unity_recipes import validate_control_update

        root = self.projects._root(project_root)
        _identifier(control_id, "control_id")
        with self.projects._lock(root):
            snapshot = self._read(root)
            self._revision(expected_revision, snapshot.registry_revision)
            self.projects._check_id_collision(snapshot.registry["controls"], control_id, "control_id")
            snapshot.set_definition(control_id, definition)
            validate_control_update(snapshot, control_id)
            return self._write(root, snapshot)

    def register_prefab(self, project_root, expected_revision, control_id, path, guid, slot_bindings):
        root = self.projects._root(project_root)
        with self.projects._lock(root):
            snapshot = self._read(root)
            self._revision(expected_revision, snapshot.registry_revision)
            registry, effective = snapshot.registry, snapshot.effective
            if control_id not in registry["controls"]:
                raise ProjectError(f"控件不存在：{control_id}")
            slot_sources = self._slot_sources(registry, effective, control_id, slot_bindings)
            record = registry["controls"][control_id]
            definition = record["definition"]
            dependencies = list(definition["dependencies"])
            if definition["base_control_id"] is not None:
                dependencies.append(definition["base_control_id"])
            issues = self._prefab_issues(snapshot, dependencies)
            source_guids = []
            for dependency in dependencies:
                if dependency in issues:
                    raise ProjectError(f"请先处理依赖控件 {dependency}：{issues[dependency]['message']}")
                prefab = registry["controls"][dependency]["prefab"]
                source_guids.append(prefab["file"]["guid"])
            file = inspect_prefab(root, path, guid, slot_bindings, source_guids)
            for other, item in registry["controls"].items():
                if other != control_id and item["prefab"] is not None and (
                        item["prefab"]["file"]["guid"] == file["guid"] or
                        item["prefab"]["file"]["path"].casefold() == file["path"].casefold()):
                    raise ProjectError(f"预制体 {path} 已由控件 {other} 登记；请引用已有控件")
            record["prefab"] = {"file": file, "slot_sources": slot_sources,
                                 "contract_sha256": _contract(effective[control_id])}
            snapshot.prefab_checks[control_id] = None
            return self._write(root, snapshot)

    @staticmethod
    def _revision(expected, current):
        if expected != current or (expected is not None and not isinstance(expected, str)):
            raise ProjectError("Unity 登记 revision 冲突，请重新读取控件目录；未启用时使用 null")

    @staticmethod
    def _check_registry_destination(layout):
        registry_path = layout.persistent(REGISTRY)
        document_path = layout.persistent(DOCUMENT)
        if not registry_path.exists() and document_path.exists():
            raise ProjectError(f"Unity 目录文档未登记，不能覆盖：{DOCUMENT}")
        return registry_path, document_path

    def layout_usage_artifacts(self, snapshot, previous):
        """只在已保存页面的控件引用发生变化时，随页面一起更新控件目录。"""
        from .page_layouts import iter_layout_nodes

        def references(definition):
            if definition is None:
                return []
            return [(node["control_id"], node["id"]) for node in iter_layout_nodes(definition["nodes"])
                    if node["kind"] == "control"]

        pages = snapshot.source["layouts"]
        if all(references(old) == references(pages[key]["definition"]) for key, old in previous.items()):
            return {}
        self.load_catalog(snapshot)
        if snapshot.registry_revision is None:
            return {}
        return self._registry_artifacts(snapshot, snapshot.uses())

    def _registry_artifacts(self, snapshot, usage):
        """生成相互对应的控件登记和说明文档，交给调用方统一发布。"""
        registry_path, document_path = self._check_registry_destination(snapshot.layout)
        registry = snapshot.registry
        document = self._render(registry, snapshot.effective, usage).encode("utf-8")
        registry["document_sha256"] = _sha(document)
        payload = (_json(registry) + "\n").encode("utf-8")
        return {document_path: document, registry_path: payload}

    def _write(self, root, snapshot, artifacts=None, *, include_catalog=True):
        files = dict(artifacts or {})
        usage = snapshot.uses()
        files.update(self._registry_artifacts(snapshot, usage))
        snapshot.registry_revision = catalog_revision(snapshot.registry)
        result = (self._context(root, snapshot, usage) if include_catalog else
                  {"project_root": str(root), "revision": snapshot.registry_revision,
                   "source_revision": snapshot.source_revision})
        self.projects._publish_batch(snapshot.layout, files)
        return result

    @staticmethod
    def _render(registry, effective, usage):
        lines = ["# Unity 基础控件目录与使用说明", "", "本文根据控件登记、接入计划和正式页面布局生成。历史由 Git 保存。", "",
                 "使用位置列出直接引用。页面引用嵌套控件时，可沿控件关系查到内部依赖。页面引用和接入计划均不表示预制体已生成。", "",
                 "预制体文件核对只覆盖文本对象标识、GUID、嵌套来源和摘要；Unity 导入、组件类型及运行效果尚未验证。", "",
                 "创建版式时选择已登记控件并保留预制体嵌套。必填参数始终传入，省略的可选参数继承控件默认值。", ""]
        for key in sorted(registry["controls"]):
            definition = effective[key]
            record = registry["controls"][key]
            lines += [f"## {definition['name']}（{key}）", "", definition["description"], "",
                      f"控件类型：`{definition['control_type']}`。", ""]
            prefab = record["prefab"]
            if prefab is None:
                lines += ["预制体：尚未登记实际文件。", ""]
            else:
                file = prefab["file"]
                # 文档链接由已登记相对路径生成；当前文件安全性由目录检查报告。
                lines += [f"预制体：[工程文件](<../../{file['path']}>)；GUID：`{file['guid']}`。", "",
                          f"登记时文件 SHA-256：`{file['sha256']}`。当前文件状态请调用控件目录检查。", "",
                          "登记接口：" + ("与当前契约一致。" if prefab["contract_sha256"] == _contract(definition)
                                         else "控件契约已变化，需要重新核对并登记。"), ""]
            if definition["base_control_id"] is not None:
                lines += [f"基础控件：`{definition['base_control_id']}`。本控件作为变体保留继承。", ""]
            if definition["dependencies"]:
                lines += ["嵌套控件：" + "、".join(f"`{value}`" for value in definition["dependencies"]) + "。", ""]
            for label, value in (("尺寸约定", definition["layout"]), ("公开槽位", definition["slots"]),
                                 ("允许的实例参数", definition["parameters"]), ("共用状态资产", definition["states"])):
                lines += [f"### {label}", "", "```json", _json(value), "```", ""]
            lines += ["### 制作来源", "", "```json", _json({field: definition[field] for field in
                       ("source_component_ids", "asset_ids", "text_style_ids", "preview_asset_id")}), "```", ""]
            lines += ["### 使用位置", ""]
            if not usage[key]:
                lines.append("尚无已登记使用位置。")
            for use in usage[key]:
                if use["kind"] == "control":
                    parent = use["control_id"]
                    relation = "继承" if effective[parent]["base_control_id"] == key else "嵌套"
                    lines.append(f"- 控件 `{parent}` {relation}此控件")
                else:
                    prefix = f"接入计划 `{use['handoff_id']}` 的页面" if use["kind"] == "handoff" else "正式页面"
                    lines.append(f"- {prefix} `{use['page_id']}` / 实例 `{use['instance_id']}`")
            lines.append("")
        return "\n".join(lines) + "\n"

    def _sources(self, root, source, assets, styles, components):
        from .image_assets import verify_image_record
        from .page_dependencies import asset_source_issues, component_needs_review
        from .typography import resolve_style, validate_font

        layout = ProjectLayout(root)
        image_issues = asset_source_issues(source, asset_ids=assets)
        images, typography, component_inputs = {}, {}, {}
        for key in sorted(assets):
            if key not in source["images"]:
                raise ProjectError(f"接入资产不存在：{key}")
            if key in image_issues:
                raise ProjectError(f"接入资产 {key} 来源过期：{image_issues[key]['action']}")
            record = source["images"][key]
            layout.require_persistent_input(record["path"], f"Unity 资产 {key}")
            verify_image_record(record)
            images[key] = {field: deepcopy(record[field]) for field in ("path", "sha256", "width", "height")}
            images[key]["path"] = layout.relative(record["path"])
            if "geometry" in record:
                images[key]["geometry"] = deepcopy(record["geometry"])
        fonts = {}
        for key in sorted(styles):
            style = resolve_style(source["typography"], key)
            validate_font(style["font_path"], style["font_sha256"], label=f"Unity 文字角色 {key}", cache=fonts)
            typography[key] = deepcopy(style)
            typography[key]["font_path"] = layout.relative(style["font_path"])
        for key in sorted(components):
            component = source["components"][key]
            if component_needs_review(source, component, spec_sha256(source["style"]["parameters"])):
                raise ProjectError(f"来源组件 {key} 尚未按当前输入制作，请先完成制作与导出")
            for field in ("document", "preview", "plan_path", "style_snapshot_path"):
                layout.require_persistent_input(component["latest_run"][field], f"Unity 来源组件 {key}/{field}")
            for field in ("document", "preview"):
                ProjectStore._run_artifact(component["latest_run"], field)
            self.projects._review_run(source, key)
            component_inputs[key] = {"spec_sha256": spec_sha256(component["spec"]),
                                    "run": deepcopy(component["latest_run"]["artifact_hashes"])}
        return {"assets": images, "text_styles": typography, "component_inputs": component_inputs}

    def prepare_handoff(self, project_root, expected_revision, handoff_id, request):
        root = self.projects._root(project_root)
        _identifier(handoff_id, "handoff_id")
        with self.projects._lock(root):
            snapshot = self._read(root)
            self._revision(expected_revision, snapshot.registry_revision)
            source, registry, effective = snapshot.source, snapshot.registry, snapshot.effective
            self.projects._check_id_collision(registry["handoffs"], handoff_id, "handoff_id")
            layout = snapshot.layout
            path = layout.persistent(f"unity/handoffs/{handoff_id}.json")
            relative = path.relative_to(root).as_posix()
            previous = registry["handoffs"].get(handoff_id)
            if previous is not None:
                self._verify_handoff(path, source["project_id"], handoff_id, previous)
            elif path.exists():
                raise ProjectError(f"未登记的接入清单已存在，不能覆盖：{relative}")
            request = validate_handoff(request, effective, source)
            selected = {node["control_id"] for page in request["pages"] for node in page["instances"]}
            closure = _closure(selected, registry["controls"])
            issues = self._prefab_issues(snapshot, closure)
            for key in closure:
                if key in issues:
                    raise ProjectError(f"无法准备接入，控件 {key}：{issues[key]['message']}")
            controls = {key: {"definition": deepcopy(effective[key]),
                              "prefab": deepcopy(registry["controls"][key]["prefab"]["file"]),
                              "slot_sources": deepcopy(registry["controls"][key]["prefab"]["slot_sources"])} for key in closure}
            pages, signatures, changes = [], {}, {}
            all_assets, all_styles, all_components = {}, {}, {}
            for page in request["pages"]:
                page_keys = _closure({node["control_id"] for node in page["instances"]}, registry["controls"])
                assets = {value for node in page["instances"] for parameter, value in node["parameters"].items()
                          if effective[node["control_id"]]["parameters"][parameter]["value_type"] == "asset_id"}
                styles, components = set(), set()
                for key in page_keys:
                    assets.update(_asset_ids(effective[key]))
                    styles.update(effective[key]["text_style_ids"])
                    components.update(effective[key]["source_component_ids"])
                try:
                    resources = self._sources(root, source, assets, styles, components)
                except (ValueError, OSError) as error:
                    raise ProjectError(f"页面 {page['id']} 的来源未就绪：{error}") from error
                all_assets.update(resources["assets"])
                all_styles.update(resources["text_styles"])
                all_components.update(resources["component_inputs"])
                direct = spec_sha256({"page": page, "adapter_id": request["adapter_id"],
                                      "adapter_version": request["adapter_version"], "prefabs": {
                    node["control_id"]: controls[node["control_id"]]["prefab"]["guid"] for node in page["instances"]}})
                dependency = spec_sha256({"controls": {key: {
                    "contract_sha256": _contract(effective[key]), "prefab": controls[key]["prefab"],
                    "slot_sources": controls[key]["slot_sources"]} for key in page_keys}, "sources": resources})
                signatures[page["id"]] = {"direct_sha256": direct, "dependency_sha256": dependency}
                old = previous["page_signatures"].get(page["id"]) if previous is not None else None
                changes[page["id"]] = ("new" if old is None else "inputs_changed" if old["direct_sha256"] != direct
                                       else "dependencies_changed" if old["dependency_sha256"] != dependency else "unchanged")
                pages.append(deepcopy(page) | signatures[page["id"]])
            manifest = {"schema_version": 1, "kind": "smartui_unity_handoff", "project_id": source["project_id"],
                        "handoff_id": handoff_id, "source_revision": snapshot.source_revision,
                        "adapter_id": request["adapter_id"], "adapter_version": request["adapter_version"],
                        "controls": controls, "assets": all_assets, "text_styles": all_styles,
                        "component_inputs": all_components, "pages": pages,
                        "unity_validation": "not_performed"}
            _model(HandoffManifest, manifest, f"交付清单 {handoff_id}")
            payload = (_json(manifest) + "\n").encode("utf-8")
            registry["handoffs"][handoff_id] = {"request": request, "manifest": {"path": relative, "sha256": _sha(payload)},
                                               "page_signatures": signatures}
            result = self._write(root, snapshot, {path: payload})
            result.update(handoff=manifest, handoff_path=str(path), page_changes=changes)
            return result
