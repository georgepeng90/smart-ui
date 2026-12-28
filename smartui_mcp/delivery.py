"""在同一份项目资料上分别检查静态试排与 Unity 构建条件。"""

from .browser_preview import PreviewSession, measure_page
from .delivery_checks import collect_issues, pending_issues
from .layout import ProjectLayout
from .page_dependencies import asset_source_issues
from .page_layouts import iter_layout_nodes, resolve_definition
from .projects import ProjectError, _identifier
from .unity import _closure
from .unity_geometry import check_static_sizes
from .unity_recipes import recipe_layout


def _preview_issues(source, layout, preview, recipes, target):
    issues = []
    try:
        # 正式计划可能已被配置或业务绑定提前拦截，利用本次试排继续核对实例的几何。
        skipped = any(item["code"] in {"config_missing", "unity_project", "binding_missing"}
                      for item in target["unity_issues"])
        page = resolve_definition(source, layout, preview=preview, include_layout_tree=skipped)
        if skipped:
            try:
                check_static_sizes(source, recipes, page, preview=preview)
            except (OSError, ValueError, RuntimeError) as error:
                target["unity_issues"].append({"code": "static_geometry", "message": str(error)})
        assets = {node["asset_id"] for node in page["nodes"] if node["kind"] == "image"}
        for key, issue in sorted(asset_source_issues(source, asset_ids=assets).items()):
            issues.append({"code": "source_stale", "asset_id": key, "component_id": issue["component_id"],
                           "message": f"资产 {key} 来源未就绪：{issue['action']}"})
        if any(node["kind"] == "text" for node in page["nodes"]):
            measure_page(page, preview=preview)
    except (OSError, ValueError, RuntimeError) as error:
        issues.append({"code": "layout_invalid", "message": str(error)})
    return issues


def _plan_issues(builder, root, source, registry, construction, control_ids, page_ids, idle_issue, plans):
    issues = [idle_issue] if idle_issue else []
    try:
        # 只在内存里走正式计划的校验路径，不分配实际请求或发布记录。
        plan = builder._request(root, source, registry, construction, control_ids, page_ids, "plan", "0" * 32)
        issues.extend(pending_issues(ProjectLayout(root), plan, construction["recipes"]))
        if plans is not None and not issues:
            target = plan["targets"][0]
            plans[target["kind"], target["id"]] = plan
    except (OSError, ValueError, RuntimeError) as error:
        try:
            issues.extend(collect_issues(builder, root, source, registry, construction, control_ids, page_ids))
        except (OSError, ValueError, RuntimeError) as diagnostic:
            issues.append({"code": "unity_check_failed", "message": str(diagnostic)})
        # 不同控件的同名节点可能触发同一条规则。只去掉正式计划已报告的重复消息。
        if not any(issue["message"] == str(error) for issue in issues):
            issues.append({"code": "plan_blocked", "message": str(error)})
    return issues


def _missing(code, message, dependencies):
    issue = {"code": code, "message": message}
    return {"preview_status": "blocked", "unity_status": "blocked", "preview_issues": [issue],
            "unity_issues": [issue], "dependency_control_ids": dependencies}


def _matches_verification(plan, target, output, request, record, bindings):
    if plan is None or output is None or plan["project_id"] != request["project_id"]:
        return False
    if target != plan["targets"][0] or output["path"] != target["path"]:
        return False
    expected = target["expected"]
    if output["sha256"] != expected["prefab_sha256"] or output["meta_sha256"] != expected["meta_sha256"]:
        return False
    if target["kind"] == "page" and record["bindings"][target["id"]] != bindings.get(target["id"], {}):
        return False
    # 同一回执可能包含多个目标。只核对本目标当前使用的图像、字体和嵌套控件。
    return all(request[group].get(name) == value for group in ("assets", "fonts", "controls")
               for name, value in plan[group].items())


def _check_verifications(builder, root, requests, plans, bindings, controls, pages):
    """仅核对调用方选中的复验回执，避免浏览全部历史执行数据。"""
    if not requests:
        return []
    issues = []
    for request_id in requests:
        try:
            _, record, request = builder._operation(root, request_id)
            if record["operation"] != "verify" or record["status"] != "completed":
                raise ProjectError("需要已完成并登记结果的 verify 请求")
            result = builder._recorded_result(ProjectLayout(root).resolve(request["result_path"]), record)
            if (result["status"] != "success" or result["request_sha256"] != record["request_sha256"]
                    or result["request_id"] != request_id or result["schema_version"] != request["schema_version"]):
                raise ProjectError("Unity 复验回执与请求不一致")
            checked = {(item["kind"], item["id"]): item for item in result["targets"] if item["status"] == "verified"}
            # 复验会更新已登记控件的文件摘要。比对本次核实的实物，未参与复验的依赖仍按原登记核对。
            # 原请求按依赖顺序排列，变体继承该次复验的基础控件，不能套用之后变更的公开槽位。
            for target in request["targets"]:
                kind, key = target["kind"], target["id"]
                if kind == "page":
                    continue
                original = request["controls"][key]
                output = checked[kind, key]
                base = target["base_control_id"]
                inherited = request["controls"][base]["slot_sources"] if base else {}
                original.update({name: output[name] for name in ("guid", "sha256", "meta_sha256")})
                original["slot_sources"] = builder.unity.resolve_slot_sources(
                    key, original["slots"], output["slot_bindings"], inherited)
            relevant = False
            for target in request["targets"]:
                kind, key = target["kind"], target["id"]
                report = (pages if kind == "page" else controls).get(key)
                if report is None:
                    continue
                relevant = True
                plan = plans.get((kind, key))
                output = checked.get((kind, key))
                if _matches_verification(plan, target, output, request, record, bindings):
                    report.setdefault("matched_verify_request_ids", []).append(request_id)
                else:
                    issues.append({"request_id": request_id, "kind": kind, "id": key,
                                   "message": "当前目标、构建条件或文件与该次复验不匹配"})
            if not relevant:
                issues.append({"request_id": request_id, "message": "此次复验未包含所选目标"})
        except (OSError, ProjectError, ValueError, KeyError, TypeError) as error:
            issues.append({"request_id": request_id, "message": str(error)})
    return issues


def check_delivery(builder, project_root, control_ids, page_ids, *, verify_request_ids=None):
    """逐一检查所选控件和页面，不生成浏览器快照或 Unity 操作记录。"""
    root = builder.projects._root(project_root)
    if verify_request_ids is None:
        verify_request_ids = []
    for values, label in ((control_ids, "control_ids"), (page_ids, "page_ids"), (verify_request_ids, "verify_request_ids")):
        if not isinstance(values, list) or not all(isinstance(key, str) for key in values) or len(set(values)) != len(values):
            raise ProjectError(f"{label} 必须是无重复 ID 的列表")
        for key in values:
            _identifier(key, label)
    if not control_ids and not page_ids:
        raise ProjectError("至少选择一个控件或正式页面")
    if not ProjectLayout(root).project_file.is_file():
        raise ProjectError(f"找不到 SmartUI 项目文件：{root}")

    with builder.projects._lock(root):
        source, source_revision, registry, registry_revision, construction, revision = builder._read(root)
        catalog, recipes = registry["controls"], construction["recipes"]
        controls, pages, previews = {}, {}, []
        plans = {} if verify_request_ids else None
        idle_issue = None
        try:
            builder._ensure_idle(root)
        except (OSError, ValueError, ProjectError) as error:
            idle_issue = {"code": "unity_operation_pending", "message": str(error)}

        references = {key for key in control_ids if key in catalog and (
            recipes.get(key, {}).get("kind") == "external" or key not in recipes and catalog[key]["prefab"] is not None)}
        if references:
            effective = builder.unity._effective(registry, source)
            file_issues = builder.unity._prefab_issues(root, registry, effective, _closure(references, catalog))

        for key in control_ids:
            if key not in catalog:
                controls[key] = _missing("control_missing", f"控件不存在：{key}", []) | {"recipe_kind": None}
                continue
            kind = recipes.get(key, {}).get("kind")
            dependencies = [item for item in _closure([key], catalog) if item != key]
            if kind is None:
                result = _missing("missing_recipe", f"控件 {key} 尚无制作定义", dependencies)
            else:
                result = {"dependency_control_ids": dependencies}
                previews.append((result, recipe_layout(source["unity_controls"][key])))
            controls[key] = result
            result["recipe_kind"] = kind
            if key in references:
                issues = [file_issues[item] | {"control_id": item} for item in [key, *dependencies] if item in file_issues]
                status = "external_reference" if kind == "external" else "registered_only"
                result.update(unity_status="blocked" if issues else status, unity_issues=issues)
            elif kind is not None:
                issues = _plan_issues(builder, root, source, registry, construction, [key], [], idle_issue, plans)
                result.update(unity_status="blocked" if issues else "ready_to_plan", unity_issues=issues)

        for key in page_ids:
            if key not in source["layouts"]:
                pages[key] = _missing("page_missing", f"正式页面不存在：{key}", [])
                continue
            layout = source["layouts"][key]["definition"]
            direct = {node["control_id"] for node in iter_layout_nodes(layout["nodes"]) if node["kind"] == "control"}
            issues = _plan_issues(builder, root, source, registry, construction, [], [key], idle_issue, plans)
            dependencies = sorted(direct.union(_closure(direct & catalog.keys(), catalog)))
            pages[key] = {"dependency_control_ids": dependencies,
                          "unity_status": "blocked" if issues else "ready_to_plan", "unity_issues": issues}
            previews.append((pages[key], layout))

        # 正式计划会按需单独测量内容宽度。等它完成后再打开共享浏览器，避免嵌套 Playwright 会话。
        with PreviewSession() as preview:
            for result, layout in previews:
                issues = _preview_issues(source, layout, preview, recipes, result)
                result.update(preview_status="blocked" if issues else "ready", preview_issues=issues)
        verification_issues = _check_verifications(builder, root, verify_request_ids, plans, construction["bindings"],
                                                   controls, pages)
        return {"revision": revision, "source_revision": source_revision, "registry_revision": registry_revision,
                "controls": controls, "pages": pages, "unity_execution": "not_performed",
                "runtime_validation": "not_performed", "verification_issues": verification_issues}
