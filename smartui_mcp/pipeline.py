"""执行 PhotoCraft 计划，核验候选源文件后发布组件产物。"""

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import shutil
from time import perf_counter
from uuid import uuid4

from PIL import Image

from .client import PhotoCraftCapabilityError, PhotoCraftClient
from .layout import ProjectLayout
from .photocraft import NativeDocumentError, apply_plan, editable_parts, read_document
from .projects import ProjectStore, spec_sha256, style_sha256
from .programs import run_program
from .production_design import check_artwork_size


def _write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2) + "\n", encoding="utf-8")


def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _prepare(project_root, component_id, store, expected_revision=None):
    context, program = store.drawing_inputs(project_root, component_id, expected_revision)
    spec = context["data"]["components"][component_id]["spec"]
    plan = run_program(program["source"], context["data"]["style"]["parameters"], spec, component_id)
    check_artwork_size(spec["design"], (plan["width"], plan["height"]), component_id)
    return context, program, plan


def plan_component(project_root, component_id, *, store=None):
    """执行项目 Python 程序并检查计划，不启动绘图进程。"""
    context, program, plan = _prepare(project_root, component_id, store or ProjectStore())
    return {"project_root": context["project_root"], "revision": context["revision"],
            "component_id": component_id, "program_id": program["id"],
            "program_sha256": program["sha256"], "plan": plan}


def _structure(plan):
    return [(node["key"], node["kind"], node["parent"]) for node in plan["nodes"]]


def _check_update(plan, previous, layers):
    if [plan["width"], plan["height"]] != [previous["width"], previous["height"]] or _structure(plan) != _structure(previous):
        raise ValueError("更新不能改变画布或图层结构；请使用新组件标识制作尺寸或结构变体")
    if layers is not None:
        selected = set(layers)
        others = lambda value: [node for node in value["nodes"] if node["key"] not in selected]
        if others(plan) != others(previous):
            raise ValueError("新计划还改变了未选择的节点；请选择所有受影响节点或完整绘制")


def _node_map(inspection):
    return {node["id"]: node for node in inspection["nodes"]}


def _check_identity(inspection, plan, layer_ids):
    nodes = _node_map(inspection)
    if set(layer_ids) != {node["key"] for node in plan["nodes"]} or set(layer_ids.values()) != set(nodes):
        raise ValueError("源文件图层 ID 与组件记录或计划不一致")
    for node in plan["nodes"]:
        actual = nodes[layer_ids[node["key"]]]
        parent = "root" if node["parent"] == "root" else layer_ids[node["parent"]]
        if actual["name"] != node["name"] or actual["kind"] != node["kind"] or actual["parent"] != parent:
            raise ValueError("源文件节点名称、类型或父子关系与计划不一致：" + node["key"])
    return nodes


def _check_editable_parts(nodes, plan, layer_ids):
    def paint_kind(paint):
        if paint is None:
            return None
        return "Gradient" if isinstance(paint, dict) else "Solid"

    for node in plan["nodes"]:
        key = node["key"]
        actual = editable_parts(nodes[layer_ids[key]])
        # PhotoCraft 原生枚举名称与命令参数中的类型名仅首字母大小写不同。
        effects = [effect["kind"][0].upper() + effect["kind"][1:] for effect in node["effects"]]
        if effects != actual["effects"]:
            raise NativeDocumentError(f"节点 {key} 的可编辑效果类型或顺序与计划不一致，预期 {effects}，实际 {actual['effects']}")
        if effects and not actual["effects_enabled"]:
            raise NativeDocumentError(f"节点 {key} 的可编辑效果在原生源文件中未启用")
        if node["kind"] != "shape":
            continue
        shape = node["shape"]
        stroke = shape["stroke"]
        for field, label, paint in (("fill", "填充", shape["fill"]), ("stroke", "描边", None if stroke is None else stroke["color"])):
            expected = paint_kind(paint)
            if actual[field] != expected:
                raise NativeDocumentError(f"节点 {key} 的可编辑{label}与计划不一致，预期 {expected or '无'}，实际 {actual[field] or '无'}")


def _summary(inspection):
    return {"width": inspection["width"], "height": inspection["height"],
            "manifest_sha256": inspection["manifest_sha256"],
            "document_state": inspection["document_state"],
            "nodes": [{key: node[key] for key in ("id", "name", "kind", "parent", "sha256")}
                      for node in inspection["nodes"]]}


def _pixels(path):
    with Image.open(path) as image:
        image.load()
        return image.size, image.convert("RGBA").tobytes()


def draw_component(project_root, expected_revision, component_id, layers=None, *, client=None, store=None):
    """制作候选文件，校验原生模型与 PNG 后发布；制作检查失败不覆盖原源文件。"""
    store = store or ProjectStore()
    context, program, plan = _prepare(project_root, component_id, store, expected_revision)
    data = context["data"]
    component, style = data["components"][component_id], data["style"]
    keys = {node["key"] for node in plan["nodes"]}
    if layers is not None and (not isinstance(layers, list) or not layers or
                              any(not isinstance(key, str) or key not in keys for key in layers) or
                              len(set(layers)) != len(layers)):
        raise ValueError("layers 必须是计划中不重复的节点 key 非空列表；省略表示完整绘制")
    latest = component["latest_run"]
    if layers is not None and latest is None:
        raise ValueError("组件尚无源文件，不能进行局部修改")
    root = Path(context["project_root"])
    sources = ProjectLayout(root, data["paths"]).directory("sources")
    document = sources / (component_id + ".pcraft")
    if latest and Path(latest["document"]).resolve() != document:
        raise ValueError("已登记源文件路径与组件 PhotoCraft 路径不同；请使用新组件标识制作")
    before = None
    if latest:
        if not document.is_file():
            raise ValueError("组件源文件缺失：" + str(document))
        if _sha(document) != latest["artifact_hashes"]["document"]:
            raise ValueError("源文件已在工具外修改，不能按旧记录覆盖：" + str(document))
        plan_bytes = Path(latest["plan_path"]).read_bytes()
        if hashlib.sha256(plan_bytes).hexdigest() != latest["artifact_hashes"]["plan_path"]:
            raise ValueError("当前产物的绘制计划已被修改，不能据此更新组件")
        previous_plan = json.loads(plan_bytes)
        _check_update(plan, previous_plan, layers)
        if (latest["status"] == "verified" and spec_sha256(plan) == spec_sha256(previous_plan)
                and Path(latest["preview"]).is_file() and Path(latest["style_snapshot_path"]).is_file()):
            revision = store._reuse_run(project_root, expected_revision, component_id)
            return {"project_root": str(root), "revision": revision, "component_id": component_id,
                    "reused": True, "run_id": latest["run_id"], "document": str(document),
                    "preview": latest["preview"], "program_id": program["id"], "program_sha256": program["sha256"]}
        before = read_document(document)
        old_nodes = _check_identity(before, previous_plan, latest["layer_ids"])
    elif document.exists():
        raise ValueError("目标源文件已存在但没有对应成功记录，不能覆盖：" + str(document))

    sources.mkdir(parents=True, exist_ok=True)
    run_id = uuid4().hex
    run_dir = root / ".smartui" / "temp" / run_id
    run_dir.mkdir(parents=True)
    snapshot, operations_path = run_dir / "style-snapshot.json", run_dir / "operations.jsonl"
    program_path, plan_path = run_dir / "program.py", run_dir / "plan.json"
    output, reopened_path = run_dir / "output" / document.name, run_dir / "reopened" / document.name
    output.parent.mkdir()
    reopened_path.parent.mkdir()
    before_preview, preview = run_dir / "before-reopen.png", run_dir / "preview.png"
    program_path.write_bytes(program["source"].encode("utf-8"))
    _write(plan_path, plan)
    _write(snapshot, {"style": style, "component_id": component_id, "spec": component["spec"]})
    record = {"run_id": run_id, "started_at": datetime.now(timezone.utc).isoformat(),
              "style_sha256": style_sha256(style), "spec_sha256": spec_sha256(component["spec"]),
              "document": str(document), "operations_path": str(operations_path),
              "style_snapshot_path": str(snapshot), "edit_layers": layers,
              "program_id": program["id"],
              "program_sha256": program["sha256"], "program_snapshot_path": str(program_path),
              "plan_path": str(plan_path)}

    def trace(entry):
        operations.write(json.dumps(entry, ensure_ascii=False, allow_nan=False) + "\n")

    def relative(path):
        return path.relative_to(run_dir).as_posix()

    started = perf_counter()
    try:
        client = client or PhotoCraftClient()
        with (operations_path.open("x", encoding="utf-8", newline="\n", buffering=1) as operations,
              client.session(run_dir, trace=trace) as session):
            record["backend"] = {"name": "photocraft", **session.backend}
            ids = None
            if latest:
                source = run_dir / "input.pcraft"
                shutil.copyfile(document, source)
                session.call("doc.open", {"path": relative(source)})
                ids = latest["layer_ids"]
            layer_ids = apply_plan(session, plan, layer_ids=ids, selected=layers)
            record["layer_ids"] = layer_ids
            session.call("doc.render", {"path": relative(before_preview), "maxSide": 0})
            session.call("doc.save", {"path": relative(output)})
            saved = read_document(output)
            saved_nodes = _check_identity(saved, plan, layer_ids)
            _check_editable_parts(saved_nodes, plan, layer_ids)
            if layers is not None:
                selected_ids = {layer_ids[key] for key in layers}
                if any(old_nodes[key]["sha256"] != saved_nodes[key]["sha256"]
                       for key in old_nodes if key not in selected_ids):
                    raise RuntimeError("局部修改影响了非目标节点；候选文件已保留，原源文件未覆盖")
                if before["document_state"] != saved["document_state"]:
                    raise RuntimeError("局部修改改变了文档级状态；候选文件已保留，原源文件未覆盖")
            session.call("doc.close")
            session.call("doc.open", {"path": relative(output)})
            session.call("doc.render", {"path": relative(preview), "maxSide": 0})
            session.call("doc.save", {"path": relative(reopened_path)})
            reopened = read_document(reopened_path)
        design = component["spec"]["design"]
        for inspection in (saved, reopened):
            check_artwork_size(design, (inspection["width"], inspection["height"]), component_id)
        reopened_nodes = _node_map(reopened)
        verification = {"reopened": True,
                        "stable_node_ids": list(saved_nodes) == list(reopened_nodes),
                        "stable_pixels": _pixels(before_preview) == _pixels(preview),
                        "stable_properties": saved["document_state"] == reopened["document_state"] and
                        {key: node["sha256"] for key, node in saved_nodes.items()} ==
                        {key: node["sha256"] for key, node in reopened_nodes.items()}}
        if layers is not None:
            verification["unchanged_other_nodes"] = True
            verification["target_content_changed"] = any(
                old_nodes[layer_ids[key]]["sha256"] != saved_nodes[layer_ids[key]]["sha256"] for key in layers)
        if not all(verification[key] for key in ("reopened", "stable_node_ids", "stable_pixels", "stable_properties")):
            raise RuntimeError("源文件保存重开检查失败；候选产物已保留，原源文件未覆盖")
        record.update(status="verified", preview=str(preview), source_snapshot_path=str(output),
                      verification=verification, inspection={"before": _summary(saved), "reopened": _summary(reopened)},
                      drawing_elapsed_ms=(perf_counter() - started) * 1000, user_confirmation=None)
    except Exception as error:
        if isinstance(error, PhotoCraftCapabilityError):
            record["backend"] = {"name": "photocraft", **error.backend}
        record.update(status="failed", error=str(error))
        run_dir = _keep_diagnostic(root, component_id, run_dir, record)
        raise RuntimeError(f"制作失败，已保留本机诊断：{error}；现场记录：{run_dir}") from error
    try:
        updated = store.publish_run(project_root, expected_revision, component_id, record)
    except Exception as error:
        record.update(status="failed", error=str(error))
        run_dir = _keep_diagnostic(root, component_id, run_dir, record)
        raise RuntimeError(f"候选产物已生成，但发布或项目登记失败：{error}；结果文件：{run_dir / 'result.json'}") from error
    current = updated["data"]["components"][component_id]["latest_run"]
    shutil.rmtree(run_dir)
    return {"project_root": str(root), "revision": updated["revision"], "component_id": component_id,
            "reused": False, "run_id": run_id, "document": str(document), "preview": current["preview"],
            "style_sha256": current["style_sha256"], "verification": verification, "backend": record["backend"],
            "program_id": program["id"], "program_sha256": program["sha256"],
            "drawing_elapsed_ms": record["drawing_elapsed_ms"]}


def _keep_diagnostic(root, component_id, temporary, record):
    """每个组件只保留最近失败现场，成功产物不依赖此目录。"""
    destination = root / ".smartui/diagnostics" / component_id
    runtime = (root / ".smartui").resolve()
    for path in (temporary, destination):
        ProjectLayout(root)._check_managed_path(path)
        if not path.resolve().is_relative_to(runtime) or path.resolve() == runtime:
            raise ValueError(f"诊断路径越界：{path}")
    for field in ("operations_path", "program_snapshot_path", "plan_path", "style_snapshot_path",
                  "source_snapshot_path", "preview"):
        if field in record:
            record[field] = str(destination / Path(record[field]).relative_to(temporary))
    _write(temporary / "result.json", record)
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        shutil.rmtree(destination)
    shutil.move(str(temporary), str(destination))
    return destination
