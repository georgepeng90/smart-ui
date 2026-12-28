"""在同一项目版本上预检设计交稿，一次发布全部页面和独立图像。"""

from contextlib import ExitStack
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory

from .browser_preview import PreviewSession, measure_page
from .design_sources import imported_layout, same_import
from .exports import _check_existing, _check_parents
from .image_assets import prepare_image_record, verify_image_record
from .layout import ProjectLayout
from .page_dependencies import asset_source_issues, require_current_page_sources
from .page_layouts import (image_geometry, iter_layout_nodes, iter_page_preview_nodes, resolve_definition,
                           validate_definition)
from .production_design import require_preserved_design_bases
from .projects import ProjectError, _identifier, _sha, _text, spec_sha256
from .references import _temporary_directory
from .unity import layout_usage_artifacts
from .unity_builds import read_construction


def _check_batch(store, state, collection, items, replace_ids):
    existing = state[collection]
    field = "layout_id" if collection == "layouts" else "asset_id"
    option = "replace_layout_ids" if collection == "layouts" else "replace_image_ids"
    known = set(existing)
    directory = store._collections()[collection]
    additions = []
    for key in items:
        _identifier(key, field)
        store._check_id_collision(known, key, field)
        known.add(key)
        if key not in existing:
            additions.append(f"{directory}/{key}.json")
            if collection == "images":
                additions.append(f"{directory}/{key}")
    if collection == "images" and additions:
        # 图像目录和记录文件共用父目录，例如 a.json 不能同时作为目录和 a 的记录文件。
        names = {key.casefold() for key in known}
        for key in known:
            if f"{key}.json".casefold() in names:
                raise ProjectError(f"asset_id {key}.json 的图像目录与记录文件路径冲突")
    if replace_ids is None:
        return set(), additions
    if not isinstance(replace_ids, list):
        raise ProjectError(f"{option} 必须是 ID 列表")
    selected = set()
    for key in replace_ids:
        _identifier(key, option)
        if key in selected or key not in items or key not in existing:
            raise ProjectError(f"{option} 只能列出本批次已有且不重复的 ID：{key}")
        selected.add(key)
    return selected, additions


def _check_destinations(project, additions, existing):
    try:
        for relative in additions:
            path = project.persistent(relative)
            _check_parents(project, path)
            _check_existing(path, None, "导入目标")
        for key, record in existing.items():
            path = Path(record["path"])
            project._check_managed_path(path)
            _check_existing(path, record["sha256"], f"图像 {key} 的受管文件")
    except (OSError, ValueError) as error:
        raise ProjectError(str(error)) from error


def _fields(item, required, optional):
    if not isinstance(item, dict) or not required <= item.keys() <= required | optional:
        raise ProjectError(f"必须提供 {sorted(required)}，可另填 {sorted(optional)}")


def _status(key, previous, candidate, replace_ids, option):
    if previous is None:
        return "create"
    if previous is candidate or spec_sha256(previous) == spec_sha256(candidate):
        return "unchanged"
    if key not in replace_ids:
        raise ProjectError(f"已有内容发生变化，请在 {option} 中显式指定 {key}")
    return "replace"


def _prepare_images(project, state, images, replace_ids):
    result, sources, geometry_changes = {}, {}, set()
    for key, item in images.items():
        try:
            _fields(item, {"name", "source_path", "provenance"}, {"geometry"})
            previous = state["images"].get(key)
            geometry = item.get("geometry")
            if previous is not None:
                if previous["provenance"]["kind"] == "component_export":
                    raise ProjectError("正式导出资产请通过 project_export_assets 更新")
                verify_image_record(previous)
                if geometry is None:
                    geometry = previous.get("geometry")
            source, record = prepare_image_record(str(project.root), state["paths"], key, item["name"],
                                                   item["source_path"], item["provenance"], geometry=geometry)
            if previous is not None and Path(previous["path"]) != Path(record["path"]):
                raise ProjectError("批量导入不能更换已有图片的格式或受管路径，请使用新的 asset_id")
            status = _status(key, previous, record, replace_ids, "replace_image_ids")
            if previous is None or previous["sha256"] != record["sha256"]:
                sources[key] = source
            if previous is not None and (image_geometry(previous) != image_geometry(record)
                                         or any(previous[axis] != record[axis] for axis in ("width", "height"))):
                geometry_changes.add(key)
            state["images"][key] = record
            result[key] = {"status": status, **{field: record[field] for field in ("sha256", "width", "height")}}
        except (OSError, ValueError, ProjectError) as error:
            raise ProjectError(f"图像 {key} 导入失败：{error}") from error
    return result, sources, geometry_changes


def _prepare_layouts(state, layouts, replace_ids):
    result, replaced, changed = {}, {}, set()
    for key, item in layouts.items():
        try:
            _fields(item, {"name", "width", "height", "background", "nodes"},
                    {"safe_area", "checks", "unity_adaptation", "source"})
            _text(item["name"], "name")
            definition = validate_definition(**{k: v for k, v in item.items() if k not in ("name", "source")})
            page = imported_layout({"id": key, "name": item["name"], "definition": definition,
                                    "sha256": spec_sha256(definition)}, item.get("source"))
            previous = state["layouts"].get(key)
            if same_import(previous, page):
                page = previous
            elif previous is not None and "source" in previous and "source" not in page:
                if previous["name"] != page["name"] or previous["sha256"] != page["sha256"]:
                    raise ProjectError("替换已有来源的页面必须提供 source，本地编辑请使用 project_save_layout")
                page = previous
            status = _status(key, previous, page, replace_ids, "replace_layout_ids")
            if previous is None or previous["sha256"] != page["sha256"]:
                changed.add(key)
                if previous is not None:
                    replaced[key] = previous["definition"]
            state["layouts"][key] = page
            result[key] = {"status": status, "sha256": page["sha256"]}
        except (ValueError, ProjectError) as error:
            raise ProjectError(f"页面 {key} 导入失败：{error}") from error
    return result, replaced, changed


def _check_references(project, state, replaced):
    construction = None
    changes = []
    for key, before in replaced.items():
        after = state["layouts"][key]["definition"]
        current = {node["id"]: node for node in iter_layout_nodes(after["nodes"])}
        canvas_changed = any(before[axis] != after[axis] for axis in ("width", "height"))
        invalidated = set()
        for node in iter_layout_nodes(before["nodes"]):
            node_id = node["id"]
            new = current.get(node_id)
            if node["kind"] == "control" and (new is None or node["control_id"] != new.get("control_id")):
                if construction is None:
                    construction, _ = read_construction(project.root, layout=project)
                if node_id in construction["bindings"].get(key, {}):
                    raise ProjectError(f"页面 {key} 的实例 {node_id} 仍有业务绑定，请先通过 project_set_unity_bindings 调整")
            if canvas_changed or new is None or any(node.get(k) != new.get(k) for k in ("kind", "width", "height")):
                invalidated.add(node_id)
        if invalidated:
            changes.append({"layout_id": key, "node_map": invalidated})
    if changes:
        require_preserved_design_bases(state, changes)


def _preview_inputs(root, state, sources, stack):
    # 交稿文件可以没有规范后缀，页面校验要求后缀与解码格式一致。正式记录始终指向受管文件。
    if not sources:
        return state
    temporary = None
    inputs = state["images"].copy()
    for key, source in sources.items():
        record = inputs[key]
        suffix = Path(record["path"]).suffix
        if source.suffix.lower() != suffix:
            if temporary is None:
                temporary = stack.enter_context(TemporaryDirectory(dir=_temporary_directory(root)))
            source = copyfile(source, Path(temporary) / f"{key}{suffix}")
        inputs[key] = {**record, "path": str(source)}
    return {**state, "images": inputs}


def _preflight(store, root, state, layouts, sources, geometry_changes, affected):
    issues = asset_source_issues(state)
    changed_images = sources.keys() | geometry_changes
    verified_images = set()
    with PreviewSession() as preview, ExitStack() as stack:
        preview_state = _preview_inputs(root, state, sources, stack)
        for key in layouts:
            page = state["layouts"][key]
            try:
                resolved = resolve_definition(preview_state, page["definition"], preview=preview,
                                              verified_images=verified_images)
                require_current_page_sources(state, page, issues, preview_nodes=resolved["nodes"])
                if any(node["kind"] == "text" for node in resolved["nodes"]):
                    measure_page(resolved, preview=preview)
            except (OSError, ValueError, RuntimeError) as error:
                raise ProjectError(f"页面 {key} 未通过导入预检：{error}") from error
            if any(node.get("asset_id") in changed_images for node in resolved["nodes"]):
                affected.add(key)
        if changed_images:
            for key in sorted(state["layouts"].keys() - layouts.keys()):
                definition = state["layouts"][key]["definition"]
                nodes = iter_page_preview_nodes(state, definition["nodes"])
                used = {node["asset_id"] for node in nodes if node.get("asset_id") in changed_images}
                if not used:
                    continue
                affected.add(key)
                # 共用图像的切片可能适合本批页面，却无法在其他页面的小尺寸实例上显示。
                if used & geometry_changes:
                    try:
                        resolve_definition(preview_state, definition, preview=preview, verified_images=verified_images)
                    except (OSError, ValueError, RuntimeError) as error:
                        raise ProjectError(f"页面 {key} 无法使用更新后的图像几何：{error}") from error
    suggestions = store._repetitions.batch_suggestions(root, state, layouts.keys())
    for key, result in layouts.items():
        result["reuse_suggestions"] = suggestions[key]
    builds = state.get("page_builds", {})
    return sorted(key for key in affected & builds.keys()
                  if not store._page_status(state, builds[key], issues)["is_current"])


def _artifacts(state, sources):
    files = {}
    for key, source in sources.items():
        record = state["images"][key]
        try:
            payload = source.read_bytes()
        except OSError as error:
            raise ProjectError(f"发布图像 {key} 时无法读取源文件：{source}，{error}") from error
        if _sha(payload) != record["sha256"]:
            raise ProjectError(f"图像 {key} 的源文件在预检后发生变化，SHA-256 不一致：{source}")
        files[Path(record["path"])] = payload
    return files


def import_design(store, project_root, expected_revision, layouts, images=None, *, operation="plan",
                  replace_layout_ids=None, replace_image_ids=None, expected_plan_sha256=None):
    """预检整批页面，显式 apply 时一次发布，未改变的记录沿用当前版本。"""
    if operation not in ("plan", "apply"):
        raise ProjectError("operation 只接受 plan 或 apply")
    if not isinstance(layouts, dict) or not layouts:
        raise ProjectError("layouts 必须是按 layout_id 组织的非空对象")
    if images is None:
        images = {}
    if not isinstance(images, dict):
        raise ProjectError("images 必须是按 asset_id 组织的对象")
    root = store._root(project_root)
    project = ProjectLayout(root)
    if not project.project_file.is_file():
        raise ProjectError(f"找不到 SmartUI 项目文件：{root}")
    with store._lock(root):
        state, revision = store._read(root)
        store._revision(root, expected_revision, revision)
        replace_pages, new_pages = _check_batch(store, state, "layouts", layouts, replace_layout_ids)
        replace_images, new_images = _check_batch(store, state, "images", images, replace_image_ids)
        additions = new_pages + new_images
        _check_destinations(project, additions, {})
        existing = {key: state["images"][key] for key in images.keys() & state["images"].keys()}
        image_results, sources, geometry_changes = _prepare_images(project, state, images, replace_images)
        layout_results, replaced, affected = _prepare_layouts(state, layouts, replace_pages)
        if replaced:
            _check_references(project, state, replaced)
        stale = _preflight(store, root, state, layout_results, sources, geometry_changes, affected)
        # 本地文件内容独立于项目版本。将本批输入和读取到的原件摘要一并交给调用方核对。
        plan_sha256 = spec_sha256({"revision": revision, "layouts": layouts, "images": images,
                                   "image_results": image_results, "affected": sorted(affected), "stale": stale})
        if operation == "apply" and (images or expected_plan_sha256 is not None):
            if expected_plan_sha256 is None:
                raise ProjectError("批量保存本地图像需要将预演返回的 plan_sha256 传给 expected_plan_sha256")
            if expected_plan_sha256 != plan_sha256:
                raise ProjectError("预演后本批输入、图像内容或影响范围发生变化，请重新预演并核对 plan_sha256")
        if operation == "apply" and any(item["status"] != "unchanged"
                                        for group in (layout_results, image_results) for item in group.values()):
            artifacts = _artifacts(state, sources)
            previous = replaced | {key: None for key, item in layout_results.items() if item["status"] == "create"}
            artifacts.update(layout_usage_artifacts(store, root, state, previous))
            revision = store._write(
                root, state, artifacts=artifacts, revision_only=True,
                before_publish=lambda: _check_destinations(project, additions, existing))["revision"]
        return {"operation": operation, "revision": revision, "plan_sha256": plan_sha256,
                "layouts": layout_results, "images": image_results,
                "affected_layout_ids": sorted(affected), "stale_layout_ids": stale}
