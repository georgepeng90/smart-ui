"""正式构建与只读检查共用的静态交付条件。"""

from .page_layouts import image_geometry, iter_layout_nodes
from .projects import spec_sha256
from .typography import style_digest, visible_effects
from .unity import _closure
from .unity_recipes import recipe_resource_ids


def _issue(code, message, **details):
    return {"code": code, "message": message, **details}


def _single_line(node, text):
    # TMP 禁用自动换行和富文本后，无分行符的文案天然满足单行上限。
    return (not node["wrap"] and node["max_lines"] == 1
            and not any(value in text for value in ("\r", "\n", "\u0085", "\u2028", "\u2029")))


def layout_issues(nodes):
    seen = set()
    for node in nodes:
        key = node["id"]
        if key.casefold() == "root":
            yield _issue("reserved_node", f"Unity 节点 {key} 使用了保留 ID root（不区分大小写）", node_id=key)
        if key.casefold() in seen:
            yield _issue("duplicate_node", f"Unity 节点 ID {key} 重复（不区分大小写）", node_id=key)
        seen.add(key.casefold())
        if node.get("layout", {}).get("align") == "baseline":
            yield _issue("baseline", f"Unity 静态构建暂不支持分组 {key} 的基线排列", node_id=key)
        if node.get("overflow") in ("shrink", "clip"):
            yield _issue("overflow", f"Unity 静态构建暂不支持节点 {key} 的 overflow={node['overflow']}", node_id=key)
        if "max_lines" in node and not _single_line(node, node["text"]):
            yield _issue("max_lines", f"节点 {key} 的 max_lines 只支持不换行的单行文字且上限为 1", node_id=key)


def _image_override_issues(images, node, replacement_id, owner):
    # 与 Editor 的 RequireMatchingImageOverride 一致，实例和变体只覆盖 Sprite 引用。
    original_id = node["asset_id"]
    if original_id == replacement_id or original_id not in images or replacement_id not in images:
        return
    original, replacement = images[original_id], images[replacement_id]
    before = {"width": original["width"], "height": original["height"], **image_geometry(original)}
    after = {"width": replacement["width"], "height": replacement["height"], **image_geometry(replacement)}
    changed = [key for key in ("width", "height", "mode", "content_rect", "borders")
               if before.get(key) != after.get(key)]
    if changed:
        yield _issue("sprite_override_geometry",
                     f"{owner} 的节点 {node['id']} 使用 {replacement_id} 替换 {original_id} 时，"
                     f"{'、'.join(changed)} 不一致，请使用原图尺寸、缩放方式、内容区域和切片边距均一致的图像",
                     node_id=node["id"], asset_id=replacement_id, original_asset_id=original_id,
                     differences=changed)


def override_issues(item, overrides, owner, images):
    """嵌套实例和变体只覆盖属性，Editor 不会据此重新排列同级节点。"""
    if not overrides:
        return
    nodes = {node["id"]: node for node in iter_layout_nodes(item["nodes"])}
    for change in overrides:
        key, field, value = change["node_id"], change["property"], change["value"]
        node = nodes[key]
        if field == "asset_id":
            if images is not None:
                yield from _image_override_issues(images, node, value, owner)
            continue
        if node["width"] == "content" and node[field] != value:
            yield _issue("content_reflow", f"{owner} 覆盖了内容定宽节点 {key} 的 {field}，"
                         "Unity 静态预制体无法随文字重排，请为可变文案设置固定宽度或 fill", node_id=key)
        if "max_lines" in node and field == "text" and not _single_line(node, value):
            yield _issue("max_lines", f"{owner} 对单行文字 {key} 的覆盖不符合 max_lines 约束", node_id=key)


def instance_issues(source, recipes, node):
    item = source["unity_controls"][node["control_id"]]
    changes = []
    for key, value in node["parameters"].items():
        parameter = item["parameters"][key]
        slot = item["slots"][parameter["slot_id"]]
        changes.append({"node_id": slot["node_id"], "property": parameter["property"], "value": value})
    owner = f"控件实例 {node['id']}（{node['control_id']}）"
    # 外部预制体只有预览定义，原图以 Editor 读到的实际引用为准。
    images = None if recipes[node["control_id"]]["kind"] == "external" else source["images"]
    for issue in override_issues(item, changes, owner, images):
        yield {**issue, "instance_id": node["id"]}


def binding_issues(effective, instances, page_id, bindings):
    for instance, node in instances.items():
        for slot, definition in effective[node["control_id"]]["slots"].items():
            if (definition["kind"] in ("content", "event", "data") and definition["required"]
                    and slot not in bindings.get(instance, {})):
                yield _issue("binding_missing", f"页面 {page_id}/{instance}/{slot} 缺少必需业务绑定",
                             page_id=page_id, instance_id=instance, slot_id=slot)


def font_issues(inputs, config, key, style):
    mapping = config["fonts"].get(key) if config else None
    if not mapping:
        yield _issue("font_mapping", f"Unity 字体映射缺少文字角色 {key}", text_style_id=key)
    effects = visible_effects(style)
    if effects:
        signature = None
        if mapping:
            material = inputs.file_hash(mapping["material_path"])
            font = inputs.file_hash(mapping["font_asset_path"])
            if font and material:
                signature = spec_sha256({
                    "style": style_digest(inputs.snapshot.source["typography"], key),
                    "font": font, "font_guid": mapping["font_asset_guid"],
                    "material": material, "material_guid": mapping["material_guid"],
                })
        if not signature or mapping.get("effects_sha256") != signature:
            yield _issue("font_effects", f"Unity 文字角色 {key} 的描边或投影需要核对 TMP 材质后登记效果摘要",
                         text_style_id=key, effects=effects, expected_effects_sha256=signature)
    elif mapping and "effects_sha256" in mapping:
        yield _issue("font_effects", f"Unity 文字角色 {key} 已无描边或投影，请核对材质并清除旧的效果摘要",
                     text_style_id=key, effects=[])


def sprite_issues(key, asset):
    if not asset["path"].lower().endswith(".png"):
        yield _issue("sprite_format", f"Unity Sprite {key} 需要 PNG 源文件，请提供并登记对应的 PNG", asset_id=key)
    if max(asset["width"], asset["height"]) > 16384:
        yield _issue("sprite_size", f"Unity Sprite {key} 的宽或高超过 16384 像素", asset_id=key)


def pending_issues(layout, request, recipes, *, checked=None):
    """与 Editor 同步检查所选页面、控件和 Sprite 的未完成写入标记。"""
    if checked is None:
        checked = {}
    paths = {("page", item["id"]) for item in request["targets"] if item["kind"] == "page"}
    paths.update((recipes[key]["kind"], key) for key in request["controls"] if recipes[key]["kind"] != "external")
    paths.update(("sprites", key) for key in request["assets"])
    for kind, key in sorted(paths):
        if (kind, key) not in checked:
            path = layout.persistent(f"unity/import-state/{kind}/{key}.json.pending")
            checked[kind, key] = path if path.exists() else None
        path = checked[kind, key]
        if path is not None:
            yield _issue("pending_write", f"Unity 资源 {kind}/{key} 有未完成的写入，请先核对原始记录：{path}",
                         kind=kind, id=key)


def collect_issues(builder, inputs, control_ids, page_ids):
    """正式请求被拒绝后，汇总同一目标其余可独立查明的问题。"""
    snapshot = inputs.snapshot
    source, registry, construction = snapshot.source, snapshot.registry, snapshot.construction
    issues, assets, styles = [], set(), set()
    config = construction["config"]
    if config is None:
        issues.append(_issue("config_missing", "请先配置 Unity fonts；无文字控件可使用空字体映射"))
    if not snapshot.layout.is_unity:
        issues.append(_issue("unity_project", "Unity 构建需要在含 Assets 和 ProjectSettings 的 Unity 工程内创建项目"))
    selected = set(control_ids)
    effective = snapshot.effective
    controls = source["unity_controls"]

    def inspect(layout, owner, button=None, *, generated=True):
        nodes = list(iter_layout_nodes(layout["nodes"]))
        if generated:
            issues.extend(issue | owner for issue in layout_issues(nodes))
            if layout.get("root_layout", {}).get("align") == "baseline":
                issues.append(_issue("baseline", "Unity 静态构建暂不支持基线排列", **owner))
        instances = {}
        for node in nodes:
            if node["kind"] != "control":
                continue
            key = node["control_id"]
            if "page_id" in owner and key not in effective:
                issues.append(_issue("control_missing", f"页面 {owner['page_id']}/{node['id']} 引用的控件不存在：{key}",
                                     control_id=key, instance_id=node["id"], **owner))
                continue
            instances[node["id"]] = node
            selected.add(key)
            item = controls.get(key)
            if item and generated and node["parameters"].keys() <= item["parameters"].keys():
                issues.extend(issue | owner for issue in instance_issues(source, construction["recipes"], node))
        available = (node for node in nodes if node["kind"] != "control"
                     or (node["control_id"] in controls
                         and node["parameters"].keys() <= controls[node["control_id"]]["parameters"].keys()))
        images, fonts = recipe_resource_ids(available, [], button, controls)
        assets.update(images)
        styles.update(fonts)
        return instances

    for page_id in page_ids:
        instances = inspect(source["layouts"][page_id]["definition"], {"page_id": page_id})
        bindings = construction["bindings"].get(page_id, {})
        issues.extend(binding_issues(effective, instances, page_id, bindings))
    ordered = _closure(selected, registry["controls"])
    dependencies = [key for key in ordered if key not in control_ids]
    for key, issue in builder.unity._prefab_issues(snapshot, dependencies).items():
        issues.append(_issue(issue["code"], f"请先构建或核对依赖控件 {key}：{issue['message']}", control_id=key))
    for key in ordered:
        if key not in controls:
            issues.append(_issue("missing_recipe", f"引用控件 {key} 缺少制作或外部预览定义", control_id=key))
            continue
        item, recipe = controls[key], construction["recipes"][key]
        inspect(item, {"control_id": key}, item["button"], generated=recipe["kind"] != "external")
        if recipe["kind"] == "variant":
            original = controls[effective[key]["base_control_id"]]
            issues.extend(issue | {"control_id": key} for issue in
                          override_issues(original, recipe["overrides"], f"变体 {key}", source["images"]))

    for key in sorted(assets - source["images"].keys()):
        issues.append(_issue("asset_missing", f"接入资产不存在：{key}", asset_id=key))
    for key in sorted(assets & source["images"].keys()):
        issues.extend(sprite_issues(key, source["images"][key]))
    for key, problems in inputs.asset_issues(assets & source["images"].keys()).items():
        if problems["source_issue"]:
            action = problems["source_issue"]["action"]
            issues.append(_issue("source_stale", f"接入资产 {key} 来源过期：{action}", asset_id=key))
        if problems["file_issue"]:
            issues.append(_issue("asset_file", f"接入资产 {key}：{problems['file_issue']}", asset_id=key))
    for key in sorted(styles):
        style = (source["typography"] or {}).get("styles", {}).get(key)
        if style is None:
            issues.append(_issue("style_missing", f"文字角色不存在：{key}", text_style_id=key))
        else:
            issues.extend(font_issues(inputs, config, key, style))
    return issues
