"""按公开目录查询控件和图素，仅对选中的控件实例执行页面试排。"""

from .browser_preview import PreviewSession, measure_page
from .image_assets import verify_image_once
from .layout_constraints import control_size_matches, control_size_range
from .page_dependencies import asset_source_issues
from .page_layouts import (image_geometry, iter_layout_nodes, iter_page_preview_nodes,
                           resolve_definition, validate_definition)
from .projects import ProjectError
from .slicing import image_patches
from .unity import _asset_ids
from .unity_recipes import recipe_resource_ids


def requested_size(width, height):
    if width is None and height is None:
        return None
    if any(type(value) is not int or value < 1 for value in (width, height)):
        raise ProjectError("width 和 height 必须同时提供正整数，或同时省略以使用控件设计尺寸")
    return {"width": width, "height": height}


def control_uses(source, registry, selected):
    """一次遍历收集直接使用位置，保留控件、交付计划和正式页面的各自身份。"""
    uses = {key: [] for key in selected}
    if not uses:
        return uses
    for parent, record in sorted(registry["controls"].items()):
        definition = record["definition"]
        for key in {definition["base_control_id"], *definition["dependencies"]}:
            if key in uses:
                uses[key].append({"kind": "control", "control_id": parent})
    for handoff_id, handoff in sorted(registry["handoffs"].items()):
        for page in handoff["request"]["pages"]:
            for node in page["instances"]:
                if node["control_id"] in uses:
                    uses[node["control_id"]].append({"kind": "handoff", "handoff_id": handoff_id,
                                                     "page_id": page["id"], "instance_id": node["id"]})
    for page_id, page in sorted(source["layouts"].items()):
        for node in iter_layout_nodes(page["definition"]["nodes"]):
            if node["kind"] == "control" and node["control_id"] in uses:
                uses[node["control_id"]].append({"kind": "layout", "page_id": page_id, "instance_id": node["id"]})
    return uses


def matches_control(query, key, definition):
    if not query:
        return True
    fields = [key, definition["name"], definition["description"], definition["control_type"],
              *definition["states"], *definition["source_component_ids"], *definition["asset_ids"]]
    for collection in ("parameters", "slots"):
        for name, item in definition[collection].items():
            fields.append(name)
            fields.extend(value for value in item.values() if isinstance(value, str))
    return query in " ".join(fields).casefold()


def _source_component(image):
    provenance = image["provenance"]
    return provenance["source"]["component_id"] if provenance["kind"] == "component_export" else None


def _dependencies(source, key, definition, parameters):
    controls = source["unity_controls"]
    assets = _asset_ids(definition)
    for name, value in parameters.items():
        field = definition["parameters"].get(name)
        if field and field["value_type"] == "asset_id" and isinstance(value, str) and value in source["images"]:
            assets.add(value)
    components = set(definition["source_component_ids"])
    styles = set(definition["text_style_ids"])
    dependencies = set(definition["dependencies"])
    if definition["base_control_id"] is not None:
        dependencies.add(definition["base_control_id"])
    if key in controls:
        dependencies.update(controls[key]["dependencies"])
        dependencies.remove(key)
        # 变体节点已经应用覆盖，只继续追踪实际嵌套的制作内容。
        pending, visited = [key], set()
        while pending:
            current = pending.pop()
            if current in visited:
                continue
            visited.add(current)
            item = controls[current]
            nodes = list(iter_layout_nodes(item["nodes"]))
            images, text = recipe_resource_ids(nodes, [], item["button"], controls)
            assets.update(images)
            styles.update(text)
            if "component_id" in item:
                components.add(item["component_id"])
            for node in nodes:
                if "component_id" in node:
                    components.add(node["component_id"])
                if node["kind"] == "control":
                    pending.append(node["control_id"])
    for asset_id in assets:
        component_id = _source_component(source["images"][asset_id])
        if component_id is not None:
            components.add(component_id)
    return {"control_ids": sorted(dependencies), "asset_ids": sorted(assets),
            "text_style_ids": sorted(styles), "component_ids": sorted(components)}


def _describe(source, key, entry, recipe, size, parameters):
    definition = entry["effective_definition"]
    preview = source["images"].get(definition["preview_asset_id"])
    item = source["unity_controls"].get(key)
    design_size, defaults = None, {}
    if item is not None:
        design_size = {axis: item[axis] for axis in ("width", "height")}
        if item["parameters"]:
            nodes = {node["id"]: node for node in iter_layout_nodes(item["nodes"])}
            for name, parameter in item["parameters"].items():
                target = item["slots"][parameter["slot_id"]]["node_id"]
                defaults[name] = nodes[target][parameter["property"]]
    return {**entry, "preview_path": preview["path"] if preview else None,
            "recipe_status": "resolved" if item is not None else "missing",
            "recipe_kind": recipe["kind"] if recipe is not None else None,
            "design_size": design_size,
            "size_match": control_size_matches(item["layout"], **size) if size and item else None,
            "required_parameters": sorted(name for name, field in definition["parameters"].items() if field["required"]),
            "parameter_defaults": defaults, "dependencies": _dependencies(source, key, definition, parameters),
            "preview_status": "not_checked"}


def _asset_issues(source, asset_ids, *, image_checks=None, sources=None):
    """按资产 ID 汇总文件和来源问题，复用试排已完成的文件核对。"""
    issues = {}
    if not asset_ids:
        return issues
    if sources is None:
        sources = asset_source_issues(source, asset_ids=asset_ids)
    if image_checks is None:
        image_checks = {}
    for key in sorted(asset_ids):
        file_issue = None
        try:
            verify_image_once(key, source["images"][key], image_checks)
        except ValueError as error:
            file_issue = str(error)
        if file_issue or key in sources:
            issues[key] = {"file_issue": file_issue, "source_issue": sources.get(key)}
    return issues


def _image_fit(image, geometry, size):
    """用正式排版的切片规则检查目标内容框，不推断控件用途或可用状态。"""
    if not size:
        return None
    try:
        patches = image_patches(geometry, (image["width"], image["height"]), (size["width"], size["height"]))
    except ValueError as error:
        return {"fits": False, "target": size, "reason": str(error)}
    return {"fits": True, "target": size, "image_size": patches["image_size"],
            "content_offset": patches["content_offset"]}


def search_library(source, entries, recipes, query, image_scope, size, external_sprites):
    controls = {key: _describe(source, key, entry, recipes.get(key), size, {}) for key, entry in entries.items()}
    public = source.get("public_image_ids", ())
    public_ids = set(public)
    images = {}
    candidates = public if image_scope == "public" else source["images"]
    for key in candidates:
        image = source["images"][key]
        provenance = image["provenance"]
        purpose = image.get("purpose") or provenance.get("description", "")
        if query != image["sha256"] and query not in f"{key} {image['name']} {purpose}".casefold():
            continue
        geometry = image_geometry(image)
        images[key] = {"name": image["name"], "purpose": purpose, "preview_path": image["path"],
                       "width": image["width"], "height": image["height"], "geometry": geometry,
                       "sha256": image["sha256"], "geometry_fit": _image_fit(image, geometry, size),
                       "external_sprite": external_sprites.get(key),
                       "provenance": provenance, "is_public": key in public_ids, "component_id": _source_component(image),
                       "uses": [], "source_issue": None, "file_issue": None}
    if images:
        for page_id, page in source["layouts"].items():
            for node in iter_page_preview_nodes(source, page["definition"]["nodes"]):
                if node["kind"] == "image" and node["asset_id"] in images:
                    images[node["asset_id"]]["uses"].append({"layout_id": page_id, "node_id": node["id"]})
    assets = set(images)
    for entry in controls.values():
        assets.update(entry["dependencies"]["asset_ids"])
    issues = _asset_issues(source, assets)
    for key, issue in issues.items():
        if key in images:
            images[key].update(issue)
    for entry in controls.values():
        entry["asset_issues"] = {key: issues[key] for key in entry["dependencies"]["asset_ids"] if key in issues}
    return {"image_scope": image_scope, "images": images, "controls": controls}


def inspect_instance(source, key, entry, recipe, parameters, size):
    result = _describe(source, key, entry, recipe, size, parameters)
    item = source["unity_controls"].get(key)
    missing = [name for name in result["required_parameters"] if name not in parameters]
    blockers = []
    instance = None
    if item is None:
        blockers.append({"code": "missing_recipe", "message": f"控件 {key} 仅有公开登记，请先保存制作定义"})
    elif result["size_match"] is False:
        blockers.append({"code": "size_mismatch",
                         "message": f"请求尺寸 {size['width']}×{size['height']} 超出控件 {key} 的公开尺寸范围"
                                    f"（{control_size_range(item['layout'])}）"})
    if missing:
        blockers.append({"code": "missing_parameters", "message": f"请显式提供必填参数：{'、'.join(missing)}"})

    image_checks, displayed, measurements = {}, set(), None
    if not blockers:
        dimensions = size or result["design_size"]
        instance = {"id": "instance", "kind": "control", "control_id": key, "x": 0, "y": 0,
                    **dimensions, "parameters": parameters.copy()}
        try:
            layout = validate_definition(**dimensions, background="#000000", nodes=[instance])
            with PreviewSession() as preview:
                resolved = resolve_definition(source, layout, preview=preview, image_checks=image_checks)
                displayed = {node["asset_id"] for node in resolved["nodes"] if node["kind"] == "image"}
                if any(node["kind"] == "text" for node in resolved["nodes"]):
                    measurements = measure_page(resolved, preview=preview)
        except (OSError, ValueError, RuntimeError) as error:
            blockers.append({"code": "layout_invalid", "message": f"控件 {key} 试排失败：{error}"})
    issues = _asset_issues(source, result["dependencies"]["asset_ids"], image_checks=image_checks)
    for asset_id in sorted(displayed & issues.keys()):
        issue = issues[asset_id]["source_issue"]
        blockers.append({"code": "source_stale", "asset_id": asset_id,
                         "message": f"资产 {asset_id} 来源未就绪：{issue['action']}"})
    return {**result, "control_id": key, "recipe": recipe, "resolved_recipe": item, "asset_issues": issues,
            "missing_parameters": missing, "instance": None if blockers else instance,
            "blockers": blockers, "measurements": measurements,
            "preview_status": "blocked" if blockers else "ready"}
