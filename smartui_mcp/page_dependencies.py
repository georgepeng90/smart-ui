"""从当前记录查询页面引用，并识别尚未更新的组件导出。"""

from .component_usage import check_component_states
from .page_layouts import iter_layout_nodes, iter_page_preview_nodes
from .projects import ProjectError, plan_inputs_sha256, spec_sha256, style_sha256
from .production_design import asset_design_issue, design_issue, export_design, check_export_region


def component_needs_review(state, component, parameters_sha256):
    return (design_issue(state, component["spec"].get("design")) is not None or
            drawing_inputs_changed(state, component, parameters_sha256))


def drawing_inputs_changed(state, component, parameters_sha256):
    """判断已核对的计划能否沿用。外部布局依据按实际使用的图素另行检查。"""
    latest = component["latest_run"]
    if latest is None:
        return True
    program = state["programs"][component["spec"]["program_id"]]
    parameters_match = (latest["parameters_sha256"] == parameters_sha256 if "parameters_sha256" in latest
                        else latest["style_sha256"] == style_sha256(state["style"]))
    if (parameters_match and latest["spec_sha256"] == spec_sha256(component["spec"]) and
            latest["program_id"] == program["id"] and latest["program_sha256"] == program["sha256"]):
        return False
    return component.get("equivalent_inputs_sha256") != plan_inputs_sha256(state, component, parameters_sha256)


def asset_source_issues(state, *, asset_ids=None):
    """检查当前图像记录的导出来源，不依赖原始产物继续存在。"""
    parameters = spec_sha256(state["style"]["parameters"])
    issues = {}
    review = {}
    images = state["images"]
    selected = images.keys() if asset_ids is None else images.keys() & asset_ids
    for asset_id in selected:
        asset = images[asset_id]
        provenance = asset["provenance"]
        if provenance["kind"] != "component_export":
            continue
        source = provenance["source"]
        component_id = source["component_id"]
        component = state["components"].get(component_id)
        latest = component["latest_run"] if component is not None else None
        if latest and component_id not in review:
            review[component_id] = drawing_inputs_changed(state, component, parameters)
        latest_run_id = latest["run_id"] if latest is not None else None
        export_run_id = source["run"]["run_id"]
        design_problem = asset_design_issue(state, asset)
        if design_problem:
            reason = "production_design_unverified"
            action = design_problem
        elif latest is None or latest["status"] not in ("drawn", "verified"):
            reason = "component_has_no_successful_run"
            action = "先绘制组件，再重新导出资产"
        elif review[component_id]:
            reason = "component_inputs_changed"
            action = "调用 project_draw_component 核对当前计划。计划变化时重新绘制，再重新导出资产"
        elif latest["artifact_hashes"]["preview"] != source["preview"]["sha256"]:
            reason = "export_run_changed"
            action = "组件预览已变化，从当前产物重新导出资产"
        else:
            # 新运行可能只改了图层名称。即使预览相同，也要核对实际裁区和收短前的主体。
            try:
                design = export_design(component["spec"]["design"], asset_id)
                if design != provenance["design"]:
                    problem = design_issue(state, design, exported=True)
                    if problem:
                        raise ValueError(problem)
                    content = provenance.get("source_geometry", asset["geometry"])["content_rect"]
                    check_export_region(design, provenance["region"], content, asset_id)
            except ValueError as error:
                reason = "export_design_changed"
                action = f"{error}。请核对该资产的规格并重新导出"
            else:
                continue
        issues[asset_id] = {"asset_id": asset_id, "component_id": component_id, "reason": reason,
                            "action": action, "export_run_id": export_run_id, "latest_run_id": latest_run_id}
    return issues


def page_source_issues(state, nodes, asset_issues):
    return _preview_source_issues(state, iter_page_preview_nodes(state, nodes), asset_issues)


def _preview_source_issues(state, nodes, asset_issues):
    asset_ids = dict.fromkeys(node["asset_id"] for node in nodes if node["kind"] == "image")
    return [asset_issues[asset_id] if asset_id in asset_issues else
            {"asset_id": asset_id, "reason": "asset_missing", "action": "登记或导出该资产"}
            for asset_id in asset_ids if asset_id in asset_issues or asset_id not in state["images"]]


def matches_component_usage(state, record, asset_issues):
    """比较分组采用的规格和构建时记录的正式导出状态。"""
    groups = record.get("component_usage")
    if not groups:
        return True
    usages, digests = {}, {}
    for key in {item["component_id"] for item in groups.values()}:
        component = state["components"].get(key)
        if component is None or "usage" not in component["spec"]:
            return False
        usages[key] = component["spec"]["usage"]
        digests[key] = spec_sha256(usages[key])
    if any(digests[item["component_id"]] != item["usage_sha256"] for item in groups.values()):
        return False
    states = check_component_states(state, usages, asset_issues)
    return all(states[item["component_id"]] == item["states"] for item in groups.values())


def matches_unity_controls(state, record):
    """仅比较这份快照用到的控件定义，忽略登记产物的变化。"""
    controls = state.get("unity_controls", {})
    return all(control_id in controls and controls[control_id]["dependencies"][control_id] == digest
               for control_id, digest in record.get("control_dependencies", {}).items())


def require_current_page_sources(state, page, asset_issues, *, preview_nodes=None):
    if preview_nodes is None:
        preview_nodes = iter_page_preview_nodes(state, page["definition"]["nodes"])
    issues = _preview_source_issues(state, preview_nodes, asset_issues)
    if issues:
        def describe(issue):
            asset = issue["asset_id"]
            if "component_id" in issue:
                asset += f"（组件 {issue['component_id']}）"
            return f"{asset}：{issue['action']}"

        detail = "；".join(map(describe, issues))
        raise ProjectError(f"页面 {page['id']} 的资产来源未就绪：{detail}")


def page_dependencies(context):
    """报告从组件和文字样式到当前布局节点的引用关系。"""
    state = context["data"]
    asset_issues = asset_source_issues(state)
    components = {
        key: {"asset_ids": [], "uses": [], "needs_review": component["needs_review"], "style_review": component["style_review"],
              "latest_run_id": component["latest_run"]["run_id"] if component["latest_run"] is not None else None}
        for key, component in state["components"].items()
    }
    assets = {}
    for key, asset in state["images"].items():
        provenance = asset["provenance"]
        component_id = provenance["source"]["component_id"] if provenance["kind"] == "component_export" else None
        if component_id in components:
            components[component_id]["asset_ids"].append(key)
        assets[key] = {"component_id": component_id, "uses": [], "source_issue": asset_issues.get(key)}
    controls = {control_id: {"uses": []} for control_id in state.get("unity_controls", {})}
    pages = {}
    for key, page in state["layouts"].items():
        nodes = page["definition"]["nodes"]
        preview_nodes = list(iter_page_preview_nodes(state, nodes))
        for node in iter_layout_nodes(nodes):
            if node["kind"] == "control":
                controls[node["control_id"]]["uses"].append({"layout_id": key, "node_id": node["id"]})
        for node in preview_nodes:
            location = {"layout_id": key, "node_id": node["id"]}
            if node["kind"] == "image" and node["asset_id"] in assets:
                assets[node["asset_id"]]["uses"].append(location)
            elif node["kind"] == "group" and node.get("component_id") in components:
                components[node["component_id"]]["uses"].append(location)
        source_issues = _preview_source_issues(state, preview_nodes, asset_issues)
        build_status = state["page_status"].get(key)
        reasons = []
        if build_status is None:
            reasons.append("not_built")
        else:
            for field, reason in (("matches_layout", "layout_changed"), ("matches_images", "image_bindings_changed"),
                                  ("matches_typography", "text_styles_changed"),
                                  ("matches_component_usage", "component_usage_changed"),
                                  ("matches_unity_controls", "unity_controls_changed")):
                if not build_status[field]:
                    reasons.append(reason)
        if source_issues:
            reasons.append("sources_stale")
        pages[key] = {"status": "not_built" if build_status is None else "stale" if reasons else "current",
                      "stale_reasons": reasons, "source_issues": source_issues}
    return {"project_root": context["project_root"], "revision": context["revision"], "components": components,
            "assets": assets, "text_styles": state["typography_usage"], "unity_controls": controls, "pages": pages}
