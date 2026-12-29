"""保存项目事实，并从同一份状态生成风格和组件文档。"""

from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import re
import shutil
from tempfile import mkdtemp
from threading import Lock, local
from weakref import WeakValueDictionary
from uuid import uuid4

from PIL import Image

from .layout import SCHEMA_MIGRATION_BACKUPS, UNITY_OUTPUT_ROOT, ProjectLayout, map_state_paths, require_storage_name


class ProjectError(RuntimeError):
    """项目内容、版本或磁盘状态不符合约定。"""


_project_queues = WeakValueDictionary()
_queue_guard = Lock()
_thread_state = local()


@contextmanager
def _project_lock(root):
    """Queue callers in this process. The OS releases the cross-process lock on exit."""
    path = root / ".smartui/project.lock"
    held = _thread_state.__dict__.setdefault("held", set())
    if path in held:
        raise ProjectError(f"项目正在被其他操作使用，不能嵌套写入 {path}")
    with _queue_guard:
        queue = _project_queues.setdefault(path, Lock())
    with queue:
        try:
            ProjectLayout(root)._check_managed_path(path)
            path.parent.mkdir(parents=True, exist_ok=True)
            stream = path.open("a+b")
        except (OSError, ValueError) as error:
            raise ProjectError(f"无法打开项目锁 {path}，{error}") from error
        with stream:
            try:
                if os.name == "nt":
                    import msvcrt
                    # Leave any existing diagnostics readable. Only the OS lock determines ownership.
                    stream.seek(4096)
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as error:
                raise ProjectError(f"项目正在被其他操作使用，无法获取系统文件锁 {path}，{error}") from error
            held.add(path)
            try:
                yield
            finally:
                held.remove(path)


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, indent=2)


def spec_sha256(spec: dict) -> str:
    """计算组件规格的稳定摘要，供绘制流程标记实际使用的规格。"""
    payload = json.dumps(spec, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def style_sha256(style: dict) -> str:
    """核对制作时保存的完整风格依据。"""
    try:
        inputs = {field: style[field] for field in ("rules", "parameters", "reference_ids")}
    except KeyError as error:
        raise ProjectError(f"风格缺少绘制依据字段：{error.args[0]}") from error
    return spec_sha256(inputs)


def _guidance_sha256(style):
    return spec_sha256({"rules": style["rules"], "reference_ids": style["reference_ids"]})


def _capture_style_inputs(run, style):
    run["parameters_sha256"] = spec_sha256(style["parameters"])
    run["guidance_sha256"] = _guidance_sha256(style)


def _current_preview(component, needs_review):
    if needs_review:
        return None
    run = component["latest_run"]
    return run["run_id"], run["artifact_hashes"].get("preview")


def _component_reviews(state):
    from .page_dependencies import component_needs_review

    parameters = spec_sha256(state["style"]["parameters"])
    guidance = _guidance_sha256(state["style"])
    for key, component in state["components"].items():
        latest = component["latest_run"]
        style_review = bool(latest and (
            latest["guidance_sha256"] != guidance if "guidance_sha256" in latest
            else latest["style_sha256"] != style_sha256(state["style"])))
        yield key, component, component_needs_review(state, component, parameters), style_review


def _comparison_is_current(state, comparison, preview):
    reference, artifact = comparison["reference"], comparison["artifact"]
    current = state["references"].get(reference["id"])
    return bool(current and current["sha256"] == reference["sha256"]
                and preview == (artifact["run_id"], artifact["sha256"]))


def plan_inputs_sha256(state, component, parameters_sha256):
    """把一次等价计划核验限定到该次运行和本次实际绘制输入。"""
    spec = component["spec"]
    return spec_sha256({"run_id": component["latest_run"]["run_id"], "spec": spec,
                        "parameters_sha256": parameters_sha256,
                        "program_sha256": state["programs"][spec["program_id"]]["sha256"]})


def _sha(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _identifier(value, field):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", value) or value in (".", ".."):
        raise ProjectError(f"{field} 必须是以字母或数字开头、仅包含字母、数字、点、下划线和连字符的标识")


def _text(value, field):
    if not isinstance(value, str) or not value.strip():
        raise ProjectError(f"{field} 必须是非空字符串")


def _validate_ui_settings(settings):
    if not isinstance(settings, dict) or settings.keys() - {"reference_size", "scroll"}:
        raise ProjectError("ui_settings 仅支持 reference_size 和 scroll")
    if "reference_size" in settings:
        size = settings["reference_size"]
        if (not isinstance(size, dict) or size.keys() != {"width", "height"}
                or any(type(value) is not int or value <= 0 for value in size.values())):
            raise ProjectError("reference_size 必须包含正整数 width 和 height")
    if "scroll" in settings:
        scroll = settings["scroll"]
        if (not isinstance(scroll, dict) or scroll.keys() != {"movement", "drag_short_content"}
                or scroll["movement"] not in ("Elastic", "Clamped")
                or type(scroll["drag_short_content"]) is not bool):
            raise ProjectError("scroll 必须包含 Elastic 或 Clamped movement 和布尔值 drag_short_content")


class ProjectStore:
    def __init__(self):
        from .control_repetitions import RepetitionIndex

        self._repetitions = RepetitionIndex()

    def create(self, project_root: str, project_id: str, name: str) -> dict:
        root = self._root(project_root)
        _identifier(project_id, "project_id")
        _text(name, "name")
        root.mkdir(parents=True, exist_ok=True)
        with self._lock(root):
            try:
                layout = ProjectLayout(root)
                for key in layout.paths:
                    layout.directory(key)
                managed = (layout.project_file, layout.persistent("typography.json"), *layout.documents.values())
            except (OSError, ValueError) as error:
                raise ProjectError(str(error)) from error
            for path in managed:
                if path.exists():
                    raise ProjectError(f"创建项目不能覆盖已有文件：{path}")
            state = {
                "schema_version": 5, "project_id": project_id, "name": name, "paths": layout.paths,
                "references": {}, "programs": {},
                "style": { "description": "", "rules": [], "parameters": {},
                          "reference_ids": [], "user_confirmation": None},
                "components": {}, "comparisons": {}, "feedback": {}, "visual_checks": {},
                "images": {}, "compositions": {}, "typography": None,
            }
            layout.ensure_gitignore()
            return self._write(root, state)

    def context(self, project_root: str) -> dict:
        root = self._root(project_root)
        with self._lock(root):
            state, revision = self._read(root)
            return self._context(root, state, revision)

    def ui_context(self, project_root, query="", *, limit=20, offset=0):
        """读取页面制作所需的规范和索引，不展开整库的预览、依赖和构建记录。"""
        if type(limit) is not int or not 1 <= limit <= 100 or type(offset) is not int or offset < 0:
            raise ProjectError("limit 必须为 1 到 100 的整数，offset 必须为非负整数")
        root = self._root(project_root)
        with self._lock(root):
            state, revision = self._read(root)
        query = query.strip().casefold()
        totals = {}

        def select(kind, entries, fields):
            keys = [key for key, entry in entries.items()
                    if not query or query in " ".join((key, entry["name"], entry.get("usage", ""))).casefold()]
            totals[kind] = len(keys)
            return {key: fields(entries[key]) for key in sorted(keys)[offset:offset + limit]}

        from .design_sources import layout_summary
        pages = select("layouts", state["layouts"], layout_summary)
        components = select("components", state["components"], lambda entry: {
            "name": entry["name"], "usage": entry["spec"].get("usage")})
        typography = state["typography"]
        styles = select("text_styles", typography["styles"] if typography else {}, lambda entry: {
            "name": entry["name"], "usage": entry["usage"], "font_size": typography["size_scale"][entry["size_id"]],
            "line_height": entry["line_height"], "fill": entry["fill"]})
        return {"project_root": str(root), "data_root": ProjectLayout.data_root, "revision": revision,
                "project_id": state["project_id"], "name": state["name"], "ui_settings": state.get("ui_settings"),
                "style": state["style"], "layouts": pages, "components": components, "text_styles": styles,
                "matched": totals, "limit": limit, "offset": offset}

    def update_ui_settings(self, project_root: str, expected_revision: str, settings: dict) -> dict:
        _validate_ui_settings(settings)

        def change(state):
            state["ui_settings"] = deepcopy(settings)

        return self._update(project_root, expected_revision, change)

    def set_public_images(self, project_root, expected_revision, asset_ids):
        def change(state):
            if len(asset_ids) != len(set(asset_ids)) or set(asset_ids) - state["images"].keys():
                raise ProjectError("公共图素必须使用无重复的已登记资产 ID")
            state["public_image_ids"] = sorted(asset_ids)

        return self._update(project_root, expected_revision, change)

    def import_reference(self, project_root, expected_revision, reference_id, source_path):
        from .references import stage_reference

        root = self._root(project_root)
        with self._lock(root):
            state, revision = self._read(root)
            self._revision(root, expected_revision, revision)
            self._check_id_collision(state["references"], reference_id, "reference_id")
            if reference_id in state["references"]:
                raise ProjectError(f"参考标识已存在：{reference_id}")
            with stage_reference(project_root, reference_id, source_path, allow_identical=True) as (ref, staged):
                archived = Path(ref["source"])
                state["references"][reference_id] = ref

                def check_archive():
                    if archived.exists() and _sha(archived.read_bytes()) != ref["sha256"]:
                        raise ProjectError(f"参考图已被修改，不能覆盖：{archived}")

                return self._write(root, state, {archived: staged.read_bytes()}, before_publish=check_archive)

    def add_reference(self, project_root: str, expected_revision: str, reference: dict) -> dict:
        def change(state):
            if not isinstance(reference, dict):
                raise ProjectError("reference 必须是 JSON 对象")
            reference_id = reference.get("id")
            _identifier(reference_id, "reference.id")
            self._check_id_collision(state["references"], reference_id, "reference_id")
            if reference_id in state["references"]:
                raise ProjectError(f"参考标识已存在：{reference_id}")
            state["references"][reference_id] = deepcopy(reference)
        return self._update(project_root, expected_revision, change)

    def save_program(self, project_root, expected_revision, program_id, name, description, source):
        """更新唯一的当前程序；Git 负责保存历史。"""
        from .programs import validate_source
        _identifier(program_id, "program_id")
        _text(name, "name")
        if not isinstance(description, str):
            raise ProjectError("description 必须是字符串")
        try:
            validate_source(source)
        except ValueError as error:
            raise ProjectError(f"程序 {program_id} 源码无效：{error}") from error
        root = self._root(project_root)
        with self._lock(root):
            state, revision = self._read(root)
            self._revision(root, expected_revision, revision)
            self._check_id_collision(state["programs"], program_id, "program_id")
            layout = ProjectLayout(root, state["paths"])
            relative = f"{layout.paths['programs']}/{program_id}.py"
            path = self._program_path(layout, relative)
            payload = source.encode("utf-8")
            if path.exists():
                if program_id not in state["programs"]:
                    raise ProjectError(f"未登记的程序文件已存在，不能覆盖：{path}")
                current = path.read_bytes()
                if current != payload and _sha(current) != state["programs"][program_id]["sha256"]:
                    raise ProjectError(f"程序源码已被手动修改，摘要不一致：{relative}。请先核对，再传入与磁盘一致的源码")
            state["programs"][program_id] = {"id": program_id, "name": name, "description": description,
                                            "sha256": _sha(payload), "source_path": relative}
            return self._write(root, state, {path: payload})

    def get_program(self, project_root: str, program_id: str) -> dict:
        _identifier(program_id, "program_id")
        root = self._root(project_root)
        with self._lock(root):
            state, _ = self._read(root)
            if program_id not in state["programs"]:
                raise ProjectError(f"程序不存在：{program_id}")
            return self._load_program(ProjectLayout(root), state["programs"][program_id])

    def _load_program(self, layout, program):
        relative = program["source_path"]
        try:
            payload = self._program_path(layout, relative).read_bytes()
            if _sha(payload) != program["sha256"]:
                raise ProjectError(f"程序源码已被手动修改，摘要不一致：{relative}")
            return {**program, "source": payload.decode("utf-8")}
        except (OSError, UnicodeError) as error:
            raise ProjectError(f"无法读取程序源码：{relative}；{error}") from error

    def drawing_inputs(self, project_root, component_id, expected_revision):
        from .production_design import current_design

        root = self._root(project_root)
        with self._lock(root):
            state, revision = self._read(root)
            if expected_revision is not None:
                self._revision(root, expected_revision, revision)
            if component_id not in state["components"]:
                raise ProjectError("尚未定义组件：" + component_id)
            current_design(state, component_id)
            spec = state["components"][component_id]["spec"]
            program = self._load_program(ProjectLayout(root), state["programs"][spec["program_id"]])
            return {"project_root": str(root), "revision": revision, "data": state}, program

    def update_style(self, project_root: str, expected_revision: str, description: str,
                     rules: list[dict], parameters: dict, reference_ids: list[str]) -> dict:
        def change(state):
            if not isinstance(description, str):
                raise ProjectError("description 必须是字符串")
            if not isinstance(rules, list) or any(not isinstance(rule, dict) for rule in rules):
                raise ProjectError("rules 必须是 JSON 对象列表")
            if not isinstance(parameters, dict):
                raise ProjectError("parameters 必须是 JSON 对象")
            self._references(state, reference_ids, "style.reference_ids")
            self._rule_references(state, rules)
            style = state["style"]
            # 对只有完整风格摘要的产物，趁原风格仍可核对时拆分绘制参数和视觉依据。
            previous = style_sha256(style)
            for component in state["components"].values():
                run = component["latest_run"]
                if run and run["style_sha256"] == previous and "parameters_sha256" not in run:
                    _capture_style_inputs(run, style)
            style.update(description=description, rules=deepcopy(rules), parameters=deepcopy(parameters),
                         reference_ids=deepcopy(reference_ids), user_confirmation=None)
        return self._update(project_root, expected_revision, change)

    def repair_typography(self, project_root, expected_revision=None):
        """只接受已通过完整引用校验的磁盘规范。第二次调用须匹配首次预览的项目版本。"""
        from .page_layouts import iter_layout_nodes, iter_page_preview_nodes
        from .typography import resolve_style, validate_font, validate_typography
        from .unity import UnityStore

        root = self._root(project_root)
        with self._lock(root):
            snapshot = UnityStore(self)._read(root, review_typography=True)
            state = snapshot.source
            layout = snapshot.layout
            index = json.loads(layout.project_file.read_bytes())
            if not state["typography"]:
                raise ProjectError("项目尚未登记文字规范")
            current = validate_typography(state["typography"], root, state["references"])
            for key, page in state["layouts"].items():
                for node in iter_page_preview_nodes(state, page["definition"]["nodes"]):
                    if node["kind"] == "text":
                        style = resolve_style(current, node["text_style_id"])
                        validate_font(style["font_path"], style["font_sha256"], text=node["text"], label=key)
            used = set()
            for recipe in state["unity_controls"].values():
                used.update(n["text_style_id"] for n in iter_layout_nodes(recipe["nodes"]) if n["kind"] == "text")
            for record in snapshot.registry["controls"].values():
                used.update(record["definition"]["text_style_ids"])
            if missing := used - current["styles"].keys():
                raise ProjectError(f"Unity 控件缺少文字样式 {sorted(missing)}")
            path = layout.persistent("typography.json")
            digest = spec_sha256(json.loads(path.read_bytes()))
            if digest != spec_sha256(map_state_paths(state, layout.relative)["typography"]):
                raise ProjectError("核对期间文字规范已变化，请重新检查")
            report = {"recorded_sha256": index["typography_sha256"], "actual_sha256": digest,
                      "styles": sorted(current["styles"]), "revision": snapshot.source_revision, "repaired": False}
            if expected_revision is None or digest == index["typography_sha256"]:
                return report
            self._revision(root, expected_revision, snapshot.source_revision)

            def unchanged():
                if (spec_sha256(json.loads(path.read_bytes())) != digest or
                        json.loads(layout.project_file.read_bytes()) != index):
                    raise ProjectError("核对期间项目已变化，请重新检查")

            for name, file in layout.documents.items():
                if not file.is_file() or _sha(file.read_bytes()) != state["document_hashes"][name]:
                    raise ProjectError(f"受管文档已变化，先核对 {file}")
            state["typography"] = current
            updated = self._write(root, state, before_publish=unchanged)
            return {**report, "revision": updated["revision"], "repaired": True}

    def update_typography(self, project_root: str, expected_revision: str, typography: dict) -> dict:
        """保存当前文字规范，拒绝悬空引用；只使使用变化样式的页面构建过期。"""
        from .page_layouts import iter_layout_nodes, iter_page_preview_nodes
        from .typography import resolve_style, validate_font, validate_typography
        from .unity import UnityStore

        root = self._root(project_root)
        with self._lock(root):
            unity = UnityStore(self)
            snapshot = unity._read(root, require_catalog=False)
            state = snapshot.source
            self._revision(root, expected_revision, snapshot.source_revision)
            current = validate_typography(typography, root, state["references"])
            for layout_id, page in state["layouts"].items():
                for node in iter_page_preview_nodes(state, page["definition"]["nodes"]):
                    if node["kind"] != "text":
                        continue
                    style_id = node["text_style_id"]
                    if style_id not in current["styles"]:
                        raise ProjectError(f"不能移除文字样式 {style_id}：页面 {layout_id} 的节点 {node['id']} 仍在引用")
                    style = resolve_style(current, style_id)
                    validate_font(style["font_path"], style["font_sha256"], text=node["text"],
                                  label=f"页面 {layout_id} 节点 {node['id']} 的文字样式 {style_id}")
            previous = state["typography"]
            removed = previous["styles"].keys() - current["styles"].keys() if previous is not None else set()
            if removed:
                for control_id, recipe in state["unity_controls"].items():
                    for node in iter_layout_nodes(recipe["nodes"]):
                        if node["kind"] == "text" and node["text_style_id"] in removed:
                            raise ProjectError(f"不能移除文字样式 {node['text_style_id']}："
                                               f"Unity 控件 {control_id} 的节点 {node['id']} 仍在引用")
                unity.load_catalog(snapshot)
                for control_id, record in sorted(snapshot.registry["controls"].items()):
                    for style_id in record["definition"]["text_style_ids"]:
                        if style_id in removed:
                            raise ProjectError(f"不能移除文字样式 {style_id}：Unity 控件 {control_id} 仍在引用")
            state["typography"] = current
            return self._write(root, state)

    def define_component(self, project_root: str, expected_revision: str,
                         component_id: str, name: str, spec: dict) -> dict:
        from .component_usage import validate_usage
        from .production_design import bind_design

        _identifier(component_id, "component_id")
        _text(name, "name")
        if not isinstance(spec, dict):
            raise ProjectError("spec 必须是 JSON 对象")
        if "usage" in spec:
            try:
                validate_usage(spec["usage"])
            except ValueError as error:
                raise ProjectError(f"组件 {component_id}：{error}") from error
        def change(state):
            self._component_program(state, spec)
            self._check_id_collision(state["components"], component_id, "component_id")
            saved_spec = deepcopy(spec)
            if "design" in spec:
                try:
                    saved_spec["design"] = bind_design(spec["design"], state)
                except ValueError as error:
                    raise ProjectError(f"组件 {component_id}：{error}") from error
            component = state["components"].setdefault(component_id, {"latest_run": None})
            component.update(name=name, spec=saved_spec,
                             user_confirmation=None)
        return self._update(project_root, expected_revision, change)

    def record_run(self, project_root: str, expected_revision: str, component_id: str, run: dict) -> dict:
        return self._update(project_root, expected_revision,
                            lambda state: self._record_run(state, component_id, run))

    def _record_run(self, state, component_id, run, document_artifact=None):
        from .production_design import check_artwork_size, current_design

        if component_id not in state["components"]:
            raise ProjectError(f"组件不存在：{component_id}")
        if not isinstance(run, dict):
            raise ProjectError("run 必须是 JSON 对象")
        record = deepcopy(run)
        _identifier(record.get("run_id"), "run.run_id")
        component = state["components"][component_id]
        status = record.get("status")
        if status not in ("drawn", "verified"):
            raise ProjectError("持久组件记录只接受 drawn 或 verified 成功产物")
        if record.get("style_sha256") != style_sha256(state["style"]):
            raise ProjectError("run.style_sha256 必须等于当前风格摘要")
        if record.get("spec_sha256") != spec_sha256(component["spec"]):
            raise ProjectError("run.spec_sha256 与当前组件规格不一致")
        program = self._component_program(state, component["spec"])
        backend = record.get("backend")
        if not isinstance(backend, dict) or backend.get("name") != "photocraft":
            raise ProjectError("成功运行必须记录 PhotoCraft backend")
        _text(backend.get("version"), "run.backend.version")
        if not isinstance(backend.get("sha256"), str) or not re.fullmatch(r"[0-9a-f]{64}", backend["sha256"]):
            raise ProjectError("run.backend.sha256 必须是实际可执行文件的 SHA-256")
        if not isinstance(backend.get("cli_path"), str) or not Path(backend["cli_path"]).is_absolute():
            raise ProjectError("run.backend.cli_path 必须是实际 CLI 的绝对路径")
        for field, expected in (("program_id", program["id"]),
                                ("program_sha256", program["sha256"])):
            if record.get(field) != expected:
                raise ProjectError(f"run.{field} 与当前组件使用的程序不一致")
        if status == "verified":
            verification = record.get("verification")
            checks = ("reopened", "stable_node_ids", "stable_pixels", "stable_properties")
            if not isinstance(verification, dict) or any(verification.get(key) is not True for key in checks):
                raise ProjectError("verified 记录必须提供 verification 对象，且重新打开及稳定性检查均为 true")
            inspection = record.get("inspection")
            if not isinstance(inspection, dict) or any(
                not isinstance(inspection.get(key), dict) or not inspection[key]
                for key in ("before", "reopened")
            ):
                raise ProjectError("verified 记录必须包含 inspection.before 和 inspection.reopened 的实际检查数据")
        record["artifact_hashes"] = {}
        for field, suffix in (("document", ".pcraft"), ("preview", ".png"),
                              ("style_snapshot_path", ".json"), ("plan_path", ".json")):
            path_value = record.get(field)
            _text(path_value, f"run.{field}")
            path = Path(document_artifact if field == "document" and document_artifact is not None else path_value)
            if not path.is_absolute() or not path.is_file():
                raise ProjectError(f"run.{field} 必须是现存文件的绝对路径：{path_value}")
            if suffix and path.suffix.lower() != suffix:
                raise ProjectError(f"run.{field} 文件必须使用 {suffix} 扩展名：{path}")
            payload = path.read_bytes()
            if field == "preview":
                try:
                    design = current_design(state, component_id)
                    with Image.open(BytesIO(payload), formats=["PNG"]) as png:
                        check_artwork_size(design, png.size, component_id)
                        png.verify()
                except (ValueError, OSError, SyntaxError) as error:
                    raise ProjectError(f"组件 {component_id} 无法登记预览 {path}：{error}") from error
            record["artifact_hashes"][field] = _sha(payload)
        record["user_confirmation"] = None
        _capture_style_inputs(record, state["style"])
        component["latest_run"] = record
        component.pop("equivalent_inputs_sha256", None)
        component["user_confirmation"] = None

    def _reuse_run(self, project_root, expected_revision, component_id):
        """核对已比较的计划和原产物仍未变化，仅登记等价输入，不改写制作证据。"""
        from .page_dependencies import component_needs_review

        root = self._root(project_root)
        with self._lock(root):
            state, revision = self._read(root)
            self._revision(root, expected_revision, revision)
            component, run, _, snapshot = self._review_run(state, component_id)
            self._load_program(ProjectLayout(root), self._component_program(state, component["spec"]))
            self._run_artifact(run, "document")
            self._run_artifact(run, "preview")
            parameters = spec_sha256(state["style"]["parameters"])
            if component_needs_review(state, component, parameters):
                _capture_style_inputs(run, snapshot["style"])
                component["equivalent_inputs_sha256"] = plan_inputs_sha256(state, component, parameters)
                revision = self._write(root, state, revision_only=True)["revision"]
            return revision

    def publish_run(self, project_root, expected_revision, component_id, run):
        """在项目锁内校验候选并覆盖当前源文件和配套制作数据。"""
        _identifier(component_id, "component_id")
        root = self._root(project_root)
        with self._lock(root):
            state, revision = self._read(root)
            self._revision(root, expected_revision, revision)
            component = state["components"][component_id]
            layout = ProjectLayout(root, state["paths"])
            self._load_program(layout, self._component_program(state, component["spec"]))
            document = layout.persistent(f"sources/{component_id}.pcraft")
            if Path(run["document"]) != document:
                raise ProjectError("运行源文件路径与组件路径不同")
            latest = component["latest_run"]
            if latest:
                if not document.is_file() or _sha(document.read_bytes()) != latest["artifact_hashes"]["document"]:
                    raise ProjectError("制作期间源文件被外部修改；原源文件未覆盖")
            elif document.exists():
                raise ProjectError(f"未登记源文件已存在：{document}")
            candidate = Path(run["source_snapshot_path"])
            if run["status"] != "verified":
                raise ProjectError("只有通过保存重开核验的产物才能发布")
            self._record_run(state, component_id, run, document_artifact=candidate)
            current = component["latest_run"]
            destinations = {"document": document,
                "preview": layout.persistent(f"previews/components/{component_id}.png"),
                "plan_path": layout.persistent(f"components/{component_id}/plan.json"),
                "style_snapshot_path": layout.persistent(f"components/{component_id}/inputs.json")}
            artifacts = {}
            for field, destination in destinations.items():
                source = candidate if field == "document" else Path(run[field])
                payload = source.read_bytes()
                if _sha(payload) != current["artifact_hashes"][field]:
                    raise ProjectError(f"候选产物在发布前发生变化：{source}")
                artifacts[destination] = payload
                current[field] = str(destination)
            for field in ("operations_path", "program_snapshot_path", "source_snapshot_path"):
                current.pop(field, None)
            current["backend"].pop("cli_path")
            return self._write(root, state, artifacts)

    def compare_component(self, project_root: str, expected_revision: str, component_id: str,
                          reference_id: str, reference_region: list[int] | None = None,
                          reference_coordinate_size: list[int] | None = None,
                          artifact_region: list[int] | None = None, reference_scale: float = 1.0,
                          artifact_scale: float = 1.0) -> dict:
        from .comparisons import build_comparison, source_crop_key

        root = self._root(project_root)
        for value, field in ((component_id, "component_id"), (reference_id, "reference_id")):
            _identifier(value, field)
        with self._lock(root):
            state, revision = self._read(root)
            self._revision(root, expected_revision, revision)
            _, run, plan, _ = self._review_run(state, component_id)
            if reference_id not in state["references"]:
                raise ProjectError(f"未登记参考：{reference_id}")
            nodes, rules = plan["nodes"], state["style"]["rules"]

            def select_id(reference, artifact):
                reference_crop = source_crop_key(reference)
                artifact_crop = source_crop_key(artifact)
                for comparison_id, saved in state["comparisons"].items():
                    if (saved["component_id"] == component_id and saved["reference"]["id"] == reference_id
                            and source_crop_key(saved["reference"]) == reference_crop
                            and source_crop_key(saved["artifact"]) == artifact_crop):
                        return comparison_id
                return "comparison-" + spec_sha256([component_id, reference_id, reference_crop, artifact_crop])

            def commit(record):
                record.update(component_id=component_id,
                              created_at=datetime.now(timezone.utc).isoformat(),
                              project_revision=revision,
                              run={key: run[key] for key in ("run_id", "status", "style_sha256", "spec_sha256",
                                                            "program_id", "program_sha256")},
                              node_keys=[node["key"] for node in nodes],
                              rule_ids=[rule["id"] for rule in rules if isinstance(rule.get("id"), str)])
                comparison_id = record["id"]
                state["comparisons"][comparison_id] = record
                return comparison_id, self._write(root, state)

            comparison_id, updated = build_comparison(str(root), select_id, state["references"][reference_id], run,
                                                      reference_region=reference_region,
                                                      reference_coordinate_size=reference_coordinate_size,
                                                      artifact_region=artifact_region, reference_scale=reference_scale,
                                                      artifact_scale=artifact_scale, paths=state["paths"], commit=commit)
            return self._comparison_result(updated, comparison_id)

    def create_visual_check(self, project_root: str, expected_revision: str, check_id: str, items: list[dict],
                            background: str, columns: int = 3, grayscale: bool = True) -> dict:
        """用当前成功产物保存检查图。"""
        from .visual_checks import MAX_ITEMS, build_visual_check

        root = self._root(project_root)
        if not isinstance(items, list) or not 1 <= len(items) <= MAX_ITEMS:
            raise ProjectError(f"items 必须包含 1 到 {MAX_ITEMS} 项")
        _identifier(check_id, "check_id")
        with self._lock(root):
            state, revision = self._read(root)
            self._revision(root, expected_revision, revision)
            self._check_id_collision(state["visual_checks"], check_id, "check_id")
            resolved, specs = [], []
            for index, item in enumerate(items):
                required = {"component_id", "label"}
                if (not isinstance(item, dict) or not required <= item.keys()
                        or item.keys() - (required | {"region", "scale"})):
                    raise ProjectError(f"items[{index}] 必须包含 component_id、label；仅可附加 region、scale")
                _identifier(item["component_id"], f"items[{index}].component_id")
                _text(item["label"], f"items[{index}].label")
                _, run, _, snapshot = self._review_run(state, item["component_id"])
                resolved.append({"component_id": item["component_id"], "run": run, "label": item["label"],
                                 "region": item.get("region"), "scale": item.get("scale", 1.0)})
                specs.append(snapshot["spec"])
            def commit(record):
                for entry, spec in zip(record["items"], specs, strict=True):
                    entry["spec"] = spec
                record.update(created_at=datetime.now(timezone.utc).isoformat(), project_revision=revision)
                state["visual_checks"][check_id] = record
                return self._write(root, state)

            updated = build_visual_check(str(root), check_id, resolved, background=background,
                                         columns=columns, grayscale=grayscale, paths=state["paths"], commit=commit)
            return self._visual_check_result(updated, check_id)

    def get_visual_check(self, project_root: str, check_id: str) -> dict:
        _identifier(check_id, "check_id")
        context = self.context(project_root)
        result = self._visual_check_result(context, check_id)
        # 校验当前检查图。
        for item in result["visual_check"]["images"].values():
            path = Path(item["path"])
            if not path.is_absolute():
                raise ProjectError(f"视觉检查图片必须是绝对路径：{path}")
            try:
                payload = path.read_bytes()
            except OSError as error:
                raise ProjectError(f"无法读取视觉检查图片：{path}；{error}") from error
            if _sha(payload) != item["sha256"]:
                raise ProjectError(f"视觉检查图片 SHA-256 不符：{path}")
        return result

    @staticmethod
    def _visual_check_result(context, check_id):
        record = context["data"].get("visual_checks", {}).get(check_id)
        if record is None:
            raise ProjectError(f"视觉检查记录不存在：{check_id}")
        return {"project_root": context["project_root"], "revision": context["revision"], "visual_check": record}

    def register_image(self, project_root, expected_revision, asset_id, name, source_path, provenance, geometry=None):
        from .image_assets import register_image_file, verify_image_record
        root = self._root(project_root)
        _identifier(asset_id, "asset_id")
        _text(name, "name")
        with self._lock(root):
            state, revision = self._read(root)
            self._revision(root, expected_revision, revision)
            self._check_id_collision(state["images"], asset_id, "asset_id")
            previous = state["images"].get(asset_id)
            if previous:
                verify_image_record(previous)
                if previous["provenance"]["kind"] == "component_export":
                    raise ProjectError("正式导出资产应通过导出工具更新")
                if geometry is None:
                    geometry = previous.get("geometry")
            def commit(record):
                state["images"][asset_id] = record
                return self._write(root, state)

            context = register_image_file(str(root), state["paths"], asset_id, name, source_path, provenance,
                                          geometry=geometry, commit=commit)
            return {"project_root": str(root), "revision": context["revision"], "image": context["data"]["images"][asset_id]}



    def export_assets(self, project_root, expected_revision, component_id, exports):
        from .exports import prepare_exports, publish_exports
        _identifier(component_id, "component_id")
        root = self._root(project_root)
        with self._lock(root):
            state, revision = self._read(root)
            self._revision(root, expected_revision, revision)
            component, _, _, _ = self._review_run(state, component_id)
            layout = ProjectLayout(root)
            self._load_program(layout, self._component_program(state, component["spec"]))
            sprite_directory = f"{UNITY_OUTPUT_ROOT}/Sprites"
            external_paths = set()
            if layout.is_unity:
                from .unity_builds import read_construction
                construction, _ = read_construction(root)
                config = construction["config"] or {}
                sprite_directory = f"{config.get('output_root', UNITY_OUTPUT_ROOT)}/Sprites"
                external_paths = {item["path"].casefold() for item in config.get("external_sprites", {}).values()}
            plan = prepare_exports(str(root), state["paths"], state, component_id, exports,
                                   sprite_directory=sprite_directory)
            for item in plan["items"]:
                if item["write_output"] and item["output_path"].casefold() in external_paths:
                    raise ProjectError(f"导出不能覆盖只读 Sprite：{item['output_path']}")
            direct_sprites = {item["asset_id"] for item in plan["items"] if item["write_output"]
                              and item["output_path"] == f"{sprite_directory}/{item['asset_id']}.png"}
            if direct_sprites:
                from .unity_builds import UnityBuildStore
                UnityBuildStore()._ensure_idle(root, asset_ids=direct_sprites)
            asset_ids = set(state["images"])
            for item in plan["items"]:
                asset_id = item["asset_id"]
                self._check_id_collision(asset_ids, asset_id, "asset_id")
                asset_ids.add(asset_id)
            def commit(record):
                record.update(created_at=datetime.now(timezone.utc).isoformat())
                for item in record["items"]:
                    state["images"][item["asset_id"]] = deepcopy(item["record"])
                state.setdefault("exports", {})[component_id] = record
                return self._write(root, state)

            context = publish_exports(plan, commit=commit)
            return {"project_root": str(root), "revision": context["revision"], "export": context["data"]["exports"][component_id]}

    def get_export(self, project_root: str, export_id: str) -> dict:
        """校验当前导出清单和资产。"""
        from .image_assets import verify_image_record

        _identifier(export_id, "export_id")
        context = self.context(project_root)
        record = context["data"].get("exports", {}).get(export_id)
        if record is None:
            raise ProjectError(f"导出记录不存在：{export_id}")
        manifest = record["manifest"]
        path = Path(manifest["path"])
        if _sha(path.read_bytes()) != manifest["sha256"]:
            raise ProjectError(f"导出清单 SHA-256 不符：{path}")
        for item in record["items"]:
            verify_image_record(item["record"])
        return {"project_root": context["project_root"], "revision": context["revision"], "export": record}

    def get_image(self, project_root, asset_id):
        from .image_assets import verify_image_record
        _identifier(asset_id, "asset_id")
        context = self.context(project_root)
        record = context["data"]["images"].get(asset_id)
        if record is None:
            raise ProjectError(f"图像资产不存在：{asset_id}")
        verify_image_record(record)
        return {"project_root": context["project_root"], "revision": context["revision"], "asset_id": asset_id, "image": record}

    def create_composition(self, project_root: str, expected_revision: str, composition_id: str, width: int,
                           height: int, background: str, nodes: list[dict]) -> dict:
        """以当前资产和明确坐标更新组合预览。"""
        from .compositions import build_composition
        from .image_assets import verify_image_record
        from .visual_checks import RUN_FIELDS

        root = self._root(project_root)
        if not isinstance(nodes, list) or not 1 <= len(nodes) <= 64:
            raise ProjectError("nodes 必须包含 1 到 64 项")
        _identifier(composition_id, "composition_id")
        with self._lock(root):
            state, revision = self._read(root)
            self._revision(root, expected_revision, revision)
            layout = ProjectLayout(root, state["paths"])
            self._check_id_collision(state["compositions"], composition_id, "composition_id")
            resolved = []
            for index, node in enumerate(nodes):
                if not isinstance(node, dict):
                    raise ProjectError(f"nodes[{index}] 必须是对象")
                kind = node.get("kind")
                common = {"id", "kind", "x", "y"}
                if kind == "component":
                    required = common | {"component_id", "width", "height"}
                    optional = {"region"}
                elif kind == "image":
                    required = common | {"asset_id", "width", "height"}
                    optional = {"region"}
                elif kind == "text":
                    required = common | {"text", "font_path", "font_size", "color"}
                    optional = {"stroke_width", "stroke_color"}
                else:
                    raise ProjectError(f"nodes[{index}].kind 必须是 component、image 或 text")
                if not required <= node.keys() or node.keys() - (required | optional):
                    raise ProjectError(f"nodes[{index}] 字段不符合 {kind} 节点要求")
                entry = dict(node)
                if kind == "component":
                    _identifier(node["component_id"], f"nodes[{index}].component_id")
                    _, run, _, snapshot = self._review_run(state, node["component_id"])
                    missing = set(RUN_FIELDS) - run.keys()
                    if missing:
                        raise ProjectError(f"组件运行 {node['component_id']} 缺少字段：{', '.join(sorted(missing))}")
                    self._run_artifact(run, "preview")
                    entry.update(source=run["preview"], sha256=run["artifact_hashes"]["preview"],
                                 run={key: run[key] for key in RUN_FIELDS}, spec=snapshot["spec"])
                elif kind == "image":
                    _identifier(node["asset_id"], f"nodes[{index}].asset_id")
                    record = state["images"].get(node["asset_id"])
                    if record is None:
                        raise ProjectError(f"nodes[{index}] 引用不存在的图像资产：{node['asset_id']}")
                    verify_image_record(record)
                    entry.update(source=record["path"], sha256=record["sha256"])
                else:
                    layout.require_persistent_input(node["font_path"], f"nodes[{index}].font_path")
                if kind in ("component", "image"):
                    entry.setdefault("region", None)
                resolved.append(entry)
            def commit(record):
                record.update(created_at=datetime.now(timezone.utc).isoformat(), project_revision=revision)
                state.setdefault("compositions", {})[composition_id] = record
                return self._write(root, state)

            updated = build_composition(str(root), composition_id, width, height, background, resolved,
                                        paths=state["paths"], commit=commit)
            return self._composition_result(updated, composition_id)

    def save_layout(self, project_root, expected_revision, layout_id, name, width, height, background, nodes,
                    safe_area=None, checks=None, unity_adaptation=None):
        from .page_layouts import validate_definition, resolve_definition
        from .unity import UnityStore

        _identifier(layout_id, "layout_id")
        _text(name, "name")
        root = self._root(project_root)
        with self._lock(root):
            unity = UnityStore(self)
            snapshot = unity._read(root, require_catalog=False)
            state = snapshot.source
            self._revision(root, expected_revision, snapshot.source_revision)
            self._check_id_collision(state["layouts"], layout_id, "layout_id")
            definition = validate_definition(width, height, background, nodes, safe_area=safe_area,
                                             checks=checks, unity_adaptation=unity_adaptation)
            resolve_definition(state, definition)
            digest = spec_sha256(definition)
            page = {"id": layout_id, "name": name, "definition": definition, "sha256": digest}
            previous = state["layouts"].get(layout_id)
            if previous and "source" in previous:
                page["source"] = previous["source"]
            state["layouts"][layout_id] = page
            artifacts = unity.layout_usage_artifacts(snapshot, {layout_id: previous["definition"] if previous else None})
            suggestions = self._repetitions.suggestions(root, state, layout_id)
            result = self._write(root, state, artifacts, revision_only=True)
            return {"project_root": str(root), **result, "layout": deepcopy(page), "reuse_suggestions": suggestions}

    def find_repetitions(self, project_root, layout_id=None, node_id=None, *, limit=20, offset=0):
        root = self._root(project_root)
        with self._lock(root):
            state, revision = self._read(root)
            result = self._repetitions.find(root, state, layout_id, node_id, limit, offset)
            return {"project_root": str(root), "revision": revision, **result}

    def get_layout(self, project_root, layout_id):
        _identifier(layout_id, "layout_id")
        return self._layout_result(self.context(project_root), layout_id)

    def build_layout(self, project_root, expected_revision, layout_id, *, annotate=True, annotation_device=None):
        from .browser_preview import PreviewSession
        from .page_builds import prepare_page
        from .page_dependencies import asset_source_issues, require_current_page_sources

        _identifier(layout_id, "layout_id")
        root = self._root(project_root)
        with self._lock(root), PreviewSession() as preview:
            state, revision = self._read(root)
            self._revision(root, expected_revision, revision)
            page = state["layouts"].get(layout_id)
            if page is None:
                raise ProjectError(f"页面布局不存在：{layout_id}")
            require_current_page_sources(state, page, asset_source_issues(state))
            resolved = prepare_page(state, page["definition"], preview, annotate=annotate,
                                    annotation_device=annotation_device)
            context = self._build_layout_locked(root, state, page, resolved, preview)
            return self._page_build_result(context, layout_id)

    def _build_layout_locked(self, root, state, page, resolved, preview, *, revision_only=False):
        from .page_builds import build_page

        layout_id = page["id"]

        def commit(record):
            record.update(created_at=datetime.now(timezone.utc).isoformat())
            state.setdefault("page_builds", {})[layout_id] = record
            return self._write(root, state, revision_only=revision_only)

        return build_page(root, layout_id, page["sha256"], resolved, preview=preview, commit=commit)

    def page_dependencies(self, project_root):
        from .page_dependencies import page_dependencies

        return page_dependencies(self.context(project_root))

    def rebuild_pages(self, project_root, expected_revision, layout_ids):
        from .browser_preview import PreviewSession
        from .page_builds import prepare_page
        from .page_dependencies import asset_source_issues, require_current_page_sources

        if not isinstance(layout_ids, list) or not layout_ids:
            raise ProjectError("layout_ids 必须是非空的页面布局 ID 列表")
        for layout_id in layout_ids:
            _identifier(layout_id, "layout_ids 中的 ID")
        if len(set(layout_ids)) != len(layout_ids):
            raise ProjectError("layout_ids 不能包含重复的页面布局 ID")

        root = self._root(project_root)
        with self._lock(root), PreviewSession() as preview:
            state, revision = self._read(root)
            self._revision(root, expected_revision, revision)
            missing = [layout_id for layout_id in layout_ids if layout_id not in state["layouts"]]
            if missing:
                raise ProjectError(f"页面布局不存在：{', '.join(missing)}")
            asset_issues = asset_source_issues(state)
            prepared = {}
            for layout_id in layout_ids:
                page = state["layouts"][layout_id]
                require_current_page_sources(state, page, asset_issues)
                try:
                    previous = state.get("page_builds", {}).get(layout_id)
                    annotate = previous is None or "annotated" in previous["files"]
                    device = previous.get("annotation_device") if previous is not None else None
                    prepared[layout_id] = prepare_page(state, page["definition"], preview, annotate=annotate,
                                                       annotation_device=device)
                except (ValueError, OSError) as error:
                    raise ProjectError(f"页面 {layout_id} 的构建输入未通过预检：{error}") from error

            completed = []
            for layout_id in layout_ids:
                try:
                    result = self._build_layout_locked(root, state, state["layouts"][layout_id],
                                                       prepared.pop(layout_id), preview, revision_only=True)
                except (ValueError, OSError, RuntimeError) as error:
                    raise ProjectError(f"重建页面 {layout_id} 失败；已完成 layout_ids：{completed}；"
                                       f"当前 revision：{revision}；{error}") from error
                completed.append(layout_id)
                revision = result["revision"]
            return {"project_root": str(root), "revision": revision, "completed_layout_ids": completed}

    def get_page_build(self, project_root: str, build_id: str, *, for_unity_comparison=False) -> dict:
        """读取构建快照。基础分辨率下的 Unity 对照额外核对当前布局和交付图像。"""
        from .page_builds import verify_build

        _identifier(build_id, "build_id")
        context = self.context(project_root)
        record = context["data"].get("page_builds", {}).get(build_id)
        if record is None:
            raise ProjectError(f"页面构建不存在：{build_id}")
        verify_build(record)
        result = self._page_build_result(context, build_id)
        if for_unity_comparison:
            from .image_assets import verify_image_record
            from .typography import resolve_style, validate_font

            size = result["reference_size_check"]
            if size["status"] != "match":
                reference = size["reference"]
                expected = f"{reference['width']}×{reference['height']}" if reference else "未设置"
                raise ProjectError(f"页面 {build_id} 的基础分辨率对照要求 ui_settings.reference_size "
                                   f"与正式画布一致，项目设置为 {expected}，实际画布为 {record['width']}×{record['height']}")
            if not result["is_current"]:
                differences = [key for key in ("matches_layout", "matches_images", "matches_sources",
                                               "matches_typography", "matches_component_usage", "matches_unity_controls")
                               if not result[key]]
                raise ProjectError(f"页面 {build_id} 的快照已过期，请按当前输入重新构建。差异 {differences}，"
                                   f"资产来源 {result['source_issues']}")
            for asset_id in {node["asset_id"] for node in record["nodes"] if node["kind"] == "image"}:
                verify_image_record(context["data"]["images"][asset_id])
            for style_id in {node["text_style_id"] for node in record["nodes"] if node["kind"] == "text"}:
                style = resolve_style(context["data"]["typography"], style_id)
                validate_font(style["font_path"], style["font_sha256"], label=f"Unity 对照文字角色 {style_id}")
        return result

    @staticmethod
    def _page_build_result(context, build_id):
        from .page_layouts import reference_size_check

        state = context["data"]
        record = state.get("page_builds", {}).get(build_id)
        if record is None:
            raise ProjectError(f"页面构建不存在：{build_id}")
        return {"project_root": context["project_root"], "revision": context["revision"], "page_build": deepcopy(record),
                "reference_size_check": reference_size_check(state, record),
                **state["page_status"][build_id]}

    @staticmethod
    def _page_status(state, record, asset_issues):
        from .page_dependencies import matches_component_usage, matches_unity_controls, page_source_issues
        from .page_layouts import image_geometry
        from .typography import style_digest

        def matches_image(node):
            image = state["images"].get(node["asset_id"])
            return (image is not None and image["sha256"] == node["sha256"]
                    and image_geometry(image) == node["geometry"])

        typography = state["typography"]
        def matches_text(node):
            return (typography is not None and node["text_style_id"] in typography["styles"] and
                    style_digest(typography, node["text_style_id"]) == node["text_style_sha256"])

        images = all(matches_image(node) for node in record["nodes"] if node["kind"] == "image")
        text = all(matches_text(node) for node in record["nodes"] if node["kind"] == "text")
        matches_layout = state["layouts"][record["layout_id"]]["sha256"] == record["layout_sha256"]
        issues = page_source_issues(state, record["nodes"], asset_issues)
        usage = matches_component_usage(state, record, asset_issues)
        controls = matches_unity_controls(state, record)
        return {"matches_layout": matches_layout, "matches_images": images, "matches_typography": text,
                "matches_bindings": images and text, "matches_sources": not issues, "source_issues": issues,
                "matches_component_usage": usage, "matches_unity_controls": controls,
                "is_current": matches_layout and images and text and not issues and usage and controls}

    @staticmethod
    def _layout_result(context, layout_id):
        page = context["data"].get("layouts", {}).get(layout_id)
        if page is None:
            raise ProjectError(f"页面布局不存在：{layout_id}")
        return {"project_root": context["project_root"], "revision": context["revision"], "layout": deepcopy(page)}

    def get_composition(self, project_root: str, composition_id: str) -> dict:
        _identifier(composition_id, "composition_id")
        result = self._composition_result(self.context(project_root), composition_id)
        # 校验当前组合图及其输入。
        record = result["composition"]
        for item in [*record["images"].values(), *record["fonts"].values()]:
            path = Path(item["path"])
            try:
                payload = path.read_bytes()
            except OSError as error:
                raise ProjectError(f"无法读取组合快照：{path}；{error}") from error
            if _sha(payload) != item["sha256"]:
                raise ProjectError(f"组合快照 SHA-256 不符：{path}")
        return result

    @staticmethod
    def _composition_result(context, composition_id):
        record = context["data"].get("compositions", {}).get(composition_id)
        if record is None:
            raise ProjectError(f"组合预览不存在：{composition_id}")
        return {"project_root": context["project_root"], "revision": context["revision"], "composition": record,
                "preview_scope": "裁图等比组合，仅用于观察和局部对照。切片与 Unity 尺寸请用正式页面构建核对。"}

    def _review_run(self, state, component_id):
        component = state["components"].get(component_id)
        if component is None:
            raise ProjectError(f"组件不存在：{component_id}")
        run = component["latest_run"]
        if run is None or run["status"] not in ("drawn", "verified"):
            raise ProjectError(f"组件必须有已保存的当前成功产物：{component_id}")
        try:
            plan = json.loads(self._run_artifact(run, "plan_path"))
            snapshot = json.loads(self._run_artifact(run, "style_snapshot_path"))
        except (ValueError, UnicodeError) as error:
            raise ProjectError(f"运行计划或风格快照不是有效 JSON：{component_id}；{error}") from error
        if (not isinstance(snapshot, dict) or not isinstance(snapshot.get("style"), dict)
                or snapshot.get("component_id") != component_id
                or style_sha256(snapshot["style"]) != run["style_sha256"]
                or spec_sha256(snapshot.get("spec")) != run["spec_sha256"]):
            raise ProjectError(f"运行风格快照与记录的风格摘要或组件规格不一致：{component_id}")
        nodes = plan.get("nodes") if isinstance(plan, dict) else None
        rules = snapshot["style"].get("rules")
        if (not isinstance(nodes, list) or any(not isinstance(node, dict) or not isinstance(node.get("key"), str) for node in nodes)
                or not isinstance(rules, list) or any(not isinstance(rule, dict) for rule in rules)):
            raise ProjectError(f"运行快照缺少有效的节点或风格规则：{component_id}")
        return component, run, plan, snapshot

    def get_comparison(self, project_root: str, comparison_id: str) -> dict:
        _identifier(comparison_id, "comparison_id")
        context = self.context(project_root)
        self._check_comparison_images(context["data"], comparison_id)
        return self._comparison_result(context, comparison_id)

    def record_feedback(self, project_root: str, expected_revision: str, comparison_id: str,
                        observation: str, suggested_change: str, target_nodes: list[str] | None = None,
                        rule_ids: list[str] | None = None, source: str = "model") -> dict:
        from .feedback import add_feedback

        feedback_id = uuid4().hex
        def change(state):
            self._require_current_comparison(state, comparison_id)
            add_feedback(state, feedback_id, comparison_id, observation, suggested_change,
                         [] if target_nodes is None else target_nodes, [] if rule_ids is None else rule_ids, source)
        context = self._update(project_root, expected_revision, change)
        return {"project_root": context["project_root"], "revision": context["revision"],
                "feedback": context["data"]["feedback"][feedback_id]}

    def update_feedback(self, project_root: str, expected_revision: str, feedback_id: str,
                        status: str, comment: str, comparison_id: str, source: str = "model") -> dict:
        from .feedback import update_feedback

        def change(state):
            self._require_current_comparison(state, comparison_id)
            update_feedback(state, feedback_id, status, comment, comparison_id, source)
        context = self._update(project_root, expected_revision, change)
        return {"project_root": context["project_root"], "revision": context["revision"],
                "feedback": context["data"]["feedback"][feedback_id]}

    def _require_current_comparison(self, state, comparison_id):
        from .page_dependencies import component_needs_review
        from .references import _sha256

        comparison = self._check_comparison_images(state, comparison_id)
        component = state["components"][comparison["component_id"]]
        needs_review = component_needs_review(state, component, spec_sha256(state["style"]["parameters"]))
        if not _comparison_is_current(state, comparison, _current_preview(component, needs_review)):
            raise ProjectError("对照已不匹配当前组件或参考，请重新对照后记录反馈")
        self._run_artifact(component["latest_run"], "preview")
        reference = state["references"][comparison["reference"]["id"]]
        source = Path(reference["source"])
        try:
            digest = _sha256(source)
        except OSError as error:
            raise ProjectError(f"无法读取当前参考图：{source}；{error}") from error
        if digest != reference["sha256"]:
            raise ProjectError(f"当前参考图 SHA-256 不符：{source}")

    @staticmethod
    def _run_artifact(run, field):
        path_value = run.get(field)
        if not isinstance(path_value, str) or not isinstance(run.get("artifact_hashes"), dict) or field not in run["artifact_hashes"]:
            raise ProjectError(f"运行记录 {run['run_id']} 缺少 {field} 路径或摘要")
        path = Path(path_value)
        if not path.is_absolute():
            raise ProjectError(f"运行记录 {field} 必须是绝对路径：{path}")
        try:
            payload = path.read_bytes()
        except OSError as error:
            raise ProjectError(f"无法读取运行记录 {field}：{path}；{error}") from error
        if _sha(payload) != run["artifact_hashes"][field]:
            raise ProjectError(f"运行记录 {field} 的 SHA-256 不符：{path}")
        return payload

    @staticmethod
    def _check_comparison_images(state, comparison_id):
        _identifier(comparison_id, "comparison_id")
        record = state.get("comparisons", {}).get(comparison_id)
        if record is None:
            raise ProjectError(f"对照记录不存在：{comparison_id}")
        for item in record["images"].values():
            path = Path(item["path"])
            if not path.is_absolute():
                raise ProjectError(f"对照图片必须是绝对路径：{path}")
            try:
                payload = path.read_bytes()
            except OSError as error:
                raise ProjectError(f"无法读取对照图片：{path}；{error}") from error
            if _sha(payload) != item["sha256"]:
                raise ProjectError(f"对照图片 SHA-256 不符：{path}")
        return record

    @staticmethod
    def _comparison_result(context, comparison_id):
        data = context["data"]
        feedback = {key: value for key, value in data.get("feedback", {}).items()
                    if value["comparison_id"] == comparison_id}
        return {"project_root": context["project_root"], "revision": context["revision"],
                "comparison": data["comparisons"][comparison_id], "feedback": feedback}

    @staticmethod
    def _root(project_root):
        if not isinstance(project_root, str) or not project_root.strip() or not Path(project_root).is_absolute():
            raise ProjectError("project_root 必须是绝对路径")
        return Path(project_root).resolve()

    _lock = staticmethod(_project_lock)

    def _read(self, root):
        from .unity import UnityStore

        snapshot = UnityStore(self)._read(root, require_catalog=False)
        return snapshot.source, snapshot.source_revision

    def _read_source(self, layout, *, review_typography=False):
        root = layout.root
        try:
            state = json.loads(layout.project_file.read_bytes())
            if not isinstance(state, dict) or state.get("schema_version") != 5:
                raise ProjectError(f"项目状态必须是 schema_version=5 的对象：{layout.project_file}；已有项目请先显式转换文字规范与页面样式引用")
            if state["paths"] != layout.paths:
                raise ProjectError("项目目录必须使用制作资料的固定结构")
            if "ui_settings" in state:
                _validate_ui_settings(state["ui_settings"])
            for collection, directory in self._collections().items():
                records = {}
                for key, relative in state[collection].items():
                    _identifier(key, collection)
                    self._check_id_collision(records, key, collection)
                    expected = layout.persistent_relative(f"{directory}/{key}.json")
                    if relative != expected:
                        raise ProjectError(f"{collection}.{key} 路径必须为 {expected}")
                    records[key] = json.loads(layout.resolve(relative).read_bytes())
                state[collection] = records
            if "public_image_ids" in state:
                public_ids = state["public_image_ids"]
                if (not isinstance(public_ids, list) or any(not isinstance(key, str) for key in public_ids)
                        or len(public_ids) != len(set(public_ids)) or set(public_ids) - state["images"].keys()):
                    raise ProjectError("公共图素必须使用无重复的已登记资产 ID")
            typography_path = layout.persistent("typography.json")
            if state["typography"] is not None:
                expected = typography_path.relative_to(root).as_posix()
                if state["typography"] != expected:
                    raise ProjectError(f"typography 路径必须为 {expected}")
                state["typography"] = json.loads(typography_path.read_bytes())
            expected_typography_sha = spec_sha256(state["typography"]) if state["typography"] is not None else None
            if state["typography_sha256"] != expected_typography_sha and not review_typography:
                raise ProjectError(f"文字规范摘要不一致：{typography_path}；请使用 project_repair_typography 核对磁盘规范")
            if set(state["document_hashes"]) != set(layout.documents):
                raise ProjectError("项目索引中的受管文档登记不完整")
            self._references(state, state["style"]["reference_ids"], "style.reference_ids")
            self._rule_references(state, state["style"]["rules"])
            self._validate_programs(layout, state["programs"])
            from .component_usage import validate_usage
            for component_id, component in state["components"].items():
                self._component_program(state, component["spec"])
                if "usage" in component["spec"]:
                    try:
                        validate_usage(component["spec"]["usage"])
                    except ValueError as error:
                        raise ProjectError(f"组件 {component_id}：{error}") from error
            from .design_sources import validate_source
            for key, page in state["layouts"].items():
                if "source" in page:
                    validate_source(page)
                if page["sha256"] != spec_sha256(page["definition"]):
                    raise ProjectError(f"页面布局定义摘要不一致：{key}")
            resolved = map_state_paths(state, layout.resolve)
            if resolved["typography"] is not None:
                from .typography import validate_typography
                validate_typography(resolved["typography"], root, resolved["references"], verify_fonts=False)
            from .page_layouts import iter_layout_nodes, validate_definition
            for key, page in resolved["layouts"].items():
                validate_definition(**page["definition"])
                for node in iter_layout_nodes(page["definition"]["nodes"]):
                    if node["kind"] == "text" and (resolved["typography"] is None or
                            node["text_style_id"] not in resolved["typography"]["styles"]):
                        raise ProjectError(f"页面 {key} 节点 {node['id']} 引用不存在的文字样式：{node['text_style_id']}")
            from .page_builds import validate_build_record
            for record in resolved.get("page_builds", {}).values():
                validate_build_record(record)
            return resolved, spec_sha256(state)
        except (OSError, ValueError, KeyError, TypeError) as error:
            raise ProjectError(f"无法读取项目状态：{root}；{error}") from error

    def _update(self, project_root, expected_revision, change):
        root = self._root(project_root)
        with self._lock(root):
            state, revision = self._read(root)
            self._revision(root, expected_revision, revision)
            change(state)
            return self._write(root, state)

    @staticmethod
    def _revision(root, expected_revision, revision):
        if not isinstance(expected_revision, str) or expected_revision != revision:
            raise ProjectError(f"项目 revision 冲突，请重新读取上下文：{root}")

    @staticmethod
    def _program_path(layout, relative):
        try:
            path = layout.resolve(relative)
            directory = layout.directory("programs")
            if Path(relative).is_absolute() or not path.is_relative_to(directory):
                raise ProjectError(f"程序源码路径必须位于项目 programs 目录：{relative}")
            return path
        except ValueError as error:
            raise ProjectError(str(error)) from error

    def _validate_programs(self, layout, programs):
        for key, program in programs.items():
            _identifier(key, "program_id")
            expected = f"{layout.paths['programs']}/{key}.py"
            if program.get("id") != key or program.get("source_path") != expected:
                raise ProjectError(f"程序路径或标识不一致：{key}")
            if not isinstance(program.get("sha256"), str) or not re.fullmatch(r"[0-9a-f]{64}", program["sha256"]):
                raise ProjectError(f"程序源码摘要无效：{expected}")

    @staticmethod
    def _component_program(state, spec):
        program_id = spec.get("program_id")
        _identifier(program_id, "spec.program_id")
        if program_id not in state["programs"]:
            raise ProjectError(f"spec.program_id 引用了不存在的程序：{program_id}")
        return state["programs"][program_id]

    @staticmethod
    def _references(state, references, field):
        if not isinstance(references, list) or any(not isinstance(item, str) for item in references):
            raise ProjectError(f"{field} 必须是参考标识的字符串列表")
        for reference_id in references:
            if reference_id not in state["references"]:
                raise ProjectError(f"{field} 引用了不存在的参考：{reference_id}")

    def _rule_references(self, state, rules):
        def visit(value):
            if isinstance(value, dict):
                for field, child in value.items():
                    if field in ("reference_ids", "evidence_reference_ids"):
                        self._references(state, child, f"rules.{field}")
                    elif field == "reference_id":
                        self._references(state, [child], "rules.reference_id")
                    else:
                        visit(child)
            elif isinstance(value, list):
                for child in value:
                    visit(child)
        visit(rules)

    @staticmethod
    def _context(root, state, revision):
        from .page_dependencies import asset_source_issues
        from .page_layouts import iter_page_preview_nodes

        data = deepcopy(state)
        previews = {}
        for component_id, component, needs_review, style_review in _component_reviews(data):
            component["needs_review"] = needs_review
            component["style_review"] = style_review
            previews[component_id] = _current_preview(component, needs_review)
            component["open_feedback_count"] = 0
        for comparison in data.get("comparisons", {}).values():
            comparison["is_current"] = _comparison_is_current(data, comparison, previews[comparison["component_id"]])
        for check in data.get("visual_checks", {}).values():
            for item in check["items"]:
                item["is_current"] = previews[item["component_id"]] == (item["run"]["run_id"], item["sha256"])
            check["is_current"] = all(item["is_current"] for item in check["items"])
        for feedback in data.get("feedback", {}).values():
            comparison = data["comparisons"][feedback["comparison_id"]]
            if feedback["status"] == "open":
                data["components"][comparison["component_id"]]["open_feedback_count"] += 1
            reference = comparison["reference"]
            feedback["applies_to_current_run"] = (
                comparison["is_current"] and feedback["reviewed_artifact_sha256"] == comparison["artifact"]["sha256"]
                and feedback["reference_sha256"] == reference["sha256"]
                and feedback["reference_region_source_xywh"] == reference["region_source_xywh"])
        for composition in data.get("compositions", {}).values():
            for node in composition["nodes"]:
                if node["kind"] == "image":
                    asset = data["images"][node["asset_id"]]
                    node["is_current"] = node["sha256"] == asset["sha256"]
                elif node["kind"] == "component":
                    node["is_current"] = previews[node["component_id"]] == (node["run"]["run_id"], node["sha256"])
            composition["is_current"] = all(node["is_current"] for node in composition["nodes"] if node["kind"] != "text")
        usage = {key: [] for key in data["typography"]["styles"]} if data["typography"] is not None else {}
        for layout_id, page in data.get("layouts", {}).items():
            for node in iter_page_preview_nodes(data, page["definition"]["nodes"]):
                if node["kind"] == "text":
                    usage[node["text_style_id"]].append({"layout_id": layout_id, "node_id": node["id"]})
        data["typography_usage"] = usage
        asset_issues = asset_source_issues(state)
        data["page_status"] = {key: ProjectStore._page_status(state, record, asset_issues)
                               for key, record in data.get("page_builds", {}).items()}
        return {"project_root": str(root), "revision": revision, "data": data}

    def _render_for_root(self, root, state):
        layout = ProjectLayout(root, state["paths"])
        linked = {key: state[key] for key in ("references", "components", "programs", "typography")}
        display = map_state_paths(linked, layout.document_link)
        for program in display["programs"].values():
            program["source_path"] = layout.document_link(program["source_path"])
        return self._render({**state, **display})

    def _render(self, state):
        from .typography import render_typography

        style = state["style"]
        lines = [f"# {state['name']}：当前风格规范", "", style["description"] or "尚未填写风格说明。", "",
                 "## 共用参数", "", "```json", _json(style["parameters"]), "```", "", "## 风格规则", ""]
        for rule in style["rules"]:
            lines.extend([f"### {rule.get('id', '规则')}", "", self._describe(rule), ""])
        lines.extend(["## 参考", ""])
        for key, reference in state["references"].items():
            lines.extend([f"- {key}：{self._link('原图', reference['source'])}"])
        lines.extend(["", "本文由当前项目状态生成；技术检查不表示用户美术确认。", ""])
        components = [f"# {state['name']}：当前组件与资产", "", "历史由 Git 管理。本文由工具生成。", ""]
        for key, component, needs_review, style_review in _component_reviews(state):
            components.extend([f"## {component['name']}（{key}）", "",
                "需要复查：" + ("是" if needs_review else "否") + "。用户美术确认按项目记录处理。" +
                ("风格规则或参考有变化，可复查外观。" if style_review else ""), "",
                "```json", _json(component["spec"]), "```", ""])
            if component["latest_run"]:
                run = component["latest_run"]
                components.extend([self._link("可编辑源文件", run["document"]), "", self._link("当前预览", run["preview"]), ""])
        for key, program in state["programs"].items():
            components.extend([f"- 程序 {key}：{self._link(program['name'], program['source_path'])}"])
        for feedback in state.get("feedback", {}).values():
            components.extend(["", f"- 偏差 {feedback['id']}（{feedback['status']}）：{feedback['observation']}；{feedback['suggested_change']}"])
        return {"style.md": ("\n".join(lines) + "\n").encode("utf-8"),
                "components.md": ("\n".join(components) + "\n").encode("utf-8"),
                "typography.md": render_typography(state["name"], state["typography"])}

    @staticmethod
    def _cell(value):
        return str(value).replace("|", "\\|").replace("\r\n", "<br>").replace("\n", "<br>")

    @staticmethod
    def _link(label, path):
        return f"[{label}](<{Path(path).as_posix()}>)"

    @classmethod
    def _describe(cls, value):
        labels = {"reference_id": "参考标识", "reference_ids": "参考标识", "description": "说明",
                  "note": "说明", "notes": "说明", "reason": "依据", "patch_id": "取样区域",
                  "color": "颜色", "hex": "色值", "source": "来源", "confidence": "可信度"}
        if isinstance(value, dict):
            return "；".join(f"{labels.get(key, key)}：{cls._describe(child)}" for key, child in value.items())
        if isinstance(value, list):
            return "；".join(cls._describe(child) for child in value)
        return str(value)

    @staticmethod
    def _check_id_collision(records, identifier, field):
        if field in ("asset_id", "layout_id"):
            try:
                require_storage_name(identifier, field)
            except ValueError as error:
                raise ProjectError(str(error)) from error
        for existing in records:
            if existing != identifier and existing.casefold() == identifier.casefold():
                raise ProjectError(f"{field} {identifier} 与已有标识 {existing} 仅大小写不同")

    def _write(self, root, state, artifacts=None, *, before_publish=None, revision_only=False):
        layout = ProjectLayout(root, state["paths"])
        persistent = {key: value for key, value in state.items() if key != "unity_controls"}
        try:
            _json(persistent)
        except (ValueError, TypeError) as error:
            raise ProjectError(f"项目包含无法写入的 JSON 数据：{error}") from error
        stored = map_state_paths(persistent, layout.relative)
        stored["typography_sha256"] = spec_sha256(stored["typography"]) if stored["typography"] is not None else None
        documents = self._render_for_root(root, state)
        stored["document_hashes"] = {name: _sha(payload) for name, payload in documents.items()}
        index = stored.copy()
        files = dict(artifacts or {})
        if stored["typography"] is not None:
            path = layout.persistent("typography.json")
            index["typography"] = path.relative_to(root).as_posix()
            files[path] = (_json(stored["typography"]) + "\n").encode("utf-8")
        attributes = layout.persistent(".gitattributes")
        existing = attributes.read_bytes() if attributes.is_file() else b""
        if existing.rstrip().splitlines()[-1:] != [b"* -text"]:
            separator = b"" if not existing or existing.endswith(b"\n") else b"\n"
            rule = "# 保留 SmartUI 校验摘要所使用的文件字节\n* -text\n".encode("utf-8")
            files[attributes] = existing + separator + rule
        for collection, directory in self._collections().items():
            index[collection] = {}
            for key, record in stored.get(collection, {}).items():
                path = layout.persistent(f"{directory}/{key}.json")
                index[collection][key] = path.relative_to(root).as_posix()
                files[path] = (_json(record) + "\n").encode("utf-8")
            stored.setdefault(collection, {})
        for name, payload in documents.items():
            files[layout.documents[name]] = payload
        files[layout.project_file] = (_json(index) + "\n").encode("utf-8")
        revision = spec_sha256(stored)
        if revision_only:
            result = {"revision": revision}
        else:
            resolved = map_state_paths(stored, layout.resolve)
            resolved["unity_controls"] = state.get("unity_controls", {})
            result = self._context(root, resolved, revision)
        self._publish_batch(layout, files, before_publish=before_publish)
        return result

    @staticmethod
    def _collections():
        return {"components": "components", "layouts": "layouts", "images": "sources/images", "programs": "programs"}

    @staticmethod
    def _publish_batch(layout, files, *, before_publish=None):
        """先校验并备齐整批文件，发布失败后恢复已替换的文件。"""
        root = layout.root
        persistent = root / layout.data_root
        migration_backups = root / SCHEMA_MIGRATION_BACKUPS
        pending = {}
        try:
            for destination, content in files.items():
                layout._check_managed_path(destination)
                if not any(directory in destination.parents for directory in (persistent, migration_backups)):
                    raise ProjectError(f"项目发布路径必须位于 {layout.data_root}/ 或 {SCHEMA_MIGRATION_BACKUPS}/：{destination}")
                if destination.exists() and not destination.is_file():
                    raise ProjectError(f"项目发布路径已存在但不是文件：{destination}")
                for parent in destination.parents:
                    if parent == root:
                        break
                    if parent.exists() and not parent.is_dir():
                        raise ProjectError(f"项目发布目录被文件占用：{parent}")
                if not destination.is_file() or destination.read_bytes() != content:
                    pending[destination] = content
            if not pending:
                return
            recovery = root / ".smartui/recovery"
            layout._check_managed_path(recovery)
            recovery.mkdir(parents=True, exist_ok=True)
            transaction = Path(mkdtemp(prefix="publish-", dir=recovery))
            keep_backup = False
            try:
                staged = {}
                for index, (destination, content) in enumerate(pending.items()):
                    prepared = Path(transaction) / f"{index}.new"
                    backup = None
                    if destination.is_file():
                        backup = Path(transaction) / f"{index}.old"
                        shutil.copyfile(destination, backup)
                    with prepared.open("xb") as stream:
                        stream.write(content)
                        stream.flush()
                        os.fsync(stream.fileno())
                    staged[destination] = (prepared, backup)

                # 外部编辑器不使用项目锁。临时文件全部就绪后，核对本次交付允许替换的目标。
                if before_publish is not None:
                    before_publish()
                manifest = {destination.relative_to(root).as_posix(): backup.name if backup else None
                            for destination, (_, backup) in staged.items()}
                (transaction / "restore.json").write_text(_json(manifest), encoding="utf-8")
                published = []
                directories = []
                try:
                    for destination, (prepared, _) in staged.items():
                        missing = []
                        parent = destination.parent
                        while not parent.exists():
                            missing.append(parent)
                            parent = parent.parent
                        for directory in reversed(missing):
                            directory.mkdir()
                            directories.append(directory)
                        os.replace(prepared, destination)
                        published.append(destination)
                except OSError as error:
                    failures = []
                    for target in reversed(published):
                        _, backup = staged[target]
                        try:
                            if backup is None:
                                target.unlink()
                            else:
                                # Keep every original available if another file cannot be restored.
                                restore = backup.with_suffix(".restore")
                                shutil.copyfile(backup, restore)
                                os.replace(restore, target)
                        except OSError as recovery_error:
                            failures.append(f"{target}：{recovery_error}")
                    for directory in reversed(directories):
                        try:
                            directory.rmdir()
                        except OSError as recovery_error:
                            failures.append(f"{directory}：{recovery_error}")
                    if failures:
                        keep_backup = True
                        details = "；".join(failures)
                        raise ProjectError(f"项目文件写入失败：{destination}；{error}。恢复失败：{details}。保留备份和恢复清单：{transaction}") from error
                    raise ProjectError(f"项目文件写入失败：{destination}；{error}。已恢复先前状态") from error
            finally:
                if not keep_backup:
                    shutil.rmtree(transaction)
        except (OSError, ValueError) as error:
            raise ProjectError(f"项目文件写入失败：{error}") from error
