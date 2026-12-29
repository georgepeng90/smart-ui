"""一次 Unity 交付或规划共用的布局、制作资源和文件核对结果。"""

from copy import deepcopy
import json

from .control_library import _asset_issues
from .delivery_checks import instance_issues, layout_issues
from .image_assets import verify_image_once
from .page_dependencies import asset_source_issues, component_needs_review
from .page_layouts import iter_layout_nodes, resolve_definition
from .projects import ProjectError, _sha, spec_sha256
from .typography import resolve_style, validate_font
from .unity_geometry import check_static_sizes, layout_rectangles
from .unity_recipes import recipe_layout


def require_clear(issues):
    issue = next(issues, None)
    if issue:
        raise ProjectError(issue["message"])


class BuildInputs:
    """只在当前项目锁和当前快照内使用，不跨越 Unity 执行。"""

    def __init__(self, snapshot, preview=None):
        self.snapshot = snapshot
        self.preview = preview
        self.control_plans = {}
        self.checked_dependencies = set()
        self._designs = {}
        self._design_boxes = {}
        self._layout_errors = {}
        self._page_id = None
        self._image_checks = {}
        self._source_checks = {}
        self._fonts = preview.fonts if preview is not None else {}
        self._images = {}
        self._styles = {}
        self._components = {}
        self._hashes = {}
        self._metadata = {}

    def resolve(self, key, *, control=False):
        """控件可被多页共用。页面只保留当前目标，供正式计划和紧随其后的试排使用。"""
        if control and key in self._designs:
            return self._designs[key]
        if not control and key == self._page_id:
            return self._page
        if (control, key) in self._layout_errors:
            raise ProjectError(self._layout_errors[control, key])
        source = self.snapshot.source
        layout = recipe_layout(source["unity_controls"][key]) if control else source["layouts"][key]["definition"]
        try:
            page = resolve_definition(source, layout, preview=self.preview, include_layout_tree=True,
                                      image_checks=self._image_checks)
        except (OSError, ValueError, RuntimeError) as error:
            # 正式计划与预览需要各自报告排版错误。仅保存原因，避免异常对象持有整棵布局树。
            self._layout_errors[control, key] = str(error)
            raise
        if control:
            self._designs[key] = page
        else:
            self._page_id, self._page = key, page
        return page

    def _design_rectangles(self, key):
        if key not in self._design_boxes:
            self._design_boxes[key] = layout_rectangles(self.resolve(key, control=True))
        return self._design_boxes[key]

    def check_sizes(self, page):
        check_static_sizes(self.snapshot.source, self.snapshot.construction["recipes"], page, self._design_rectangles)

    def flat_nodes(self, key, *, control=False):
        state = self.snapshot.source
        recipes = self.snapshot.construction["recipes"]
        definition = state["unity_controls"][key] if control else state["layouts"][key]["definition"]
        require_clear(layout_issues(iter_layout_nodes(definition["nodes"])))
        resolved = self.resolve(key, control=control)
        if resolved.get("baseline_groups"):
            raise ProjectError("Unity 静态构建暂不支持基线排列")
        self.check_sizes(resolved)
        result = []
        adaptation = resolved.get("unity_adaptation", {})

        def visit(nodes, parent=None, x=0, y=0):
            for node in nodes:
                if node["kind"] == "control" and node["parameters"]:
                    require_clear(instance_issues(state, recipes, node))
                item = {field: deepcopy(node[field]) for field in (
                    "id", "kind", "width", "height", "asset_id", "text", "text_style_id", "align", "wrap", "overflow",
                    "control_id", "parameters", "tint") if field in node}
                item.update(parent_id=parent, x=node["x"] - x, y=node["y"] - y)
                if node["kind"] == "text":
                    item["vertical_align"] = node.get("vertical_align", "top")
                for field in ("anchor_min", "anchor_max", "pivot"):
                    if field in adaptation.get(node["id"], {}):
                        item[field] = adaptation[node["id"]][field]
                result.append(item)
                if node["kind"] == "group":
                    visit(node["children"], node["id"], node["x"], node["y"])

        tree = resolved["layout_tree"]
        # 排版时的 root 就是预制体本身，直接子节点相对它定位。
        visit(tree[0]["children"] if control and tree[0]["id"] == "root" else tree)
        return result

    def source_issues(self, asset_ids):
        pending = asset_ids - self._source_checks.keys()
        if pending:
            issues = asset_source_issues(self.snapshot.source, asset_ids=pending)
            self._source_checks.update((key, issues.get(key)) for key in pending)
        return {key: self._source_checks[key] for key in asset_ids if self._source_checks[key]}

    def asset_issues(self, asset_ids):
        return _asset_issues(self.snapshot.source, asset_ids, image_checks=self._image_checks,
                             sources=self.source_issues(asset_ids))

    def sources(self, unity, assets, styles, components):
        """每次只返回当前目标使用的资源，允许规划时添加各自的输出路径和文件摘要。"""
        source, layout = self.snapshot.source, self.snapshot.layout
        pending = assets - self._images.keys()
        issues = self.source_issues(pending)
        for key in sorted(pending):
            if key not in source["images"]:
                raise ProjectError(f"接入资产不存在：{key}")
            if key in issues:
                raise ProjectError(f"接入资产 {key} 来源过期：{issues[key]['action']}")
            record = source["images"][key]
            layout.require_persistent_input(record["path"], f"Unity 资产 {key}")
            verify_image_once(key, record, self._image_checks)
            image = {field: record[field] for field in ("sha256", "width", "height")}
            image["path"] = layout.relative(record["path"])
            if "geometry" in record:
                image["geometry"] = deepcopy(record["geometry"])
            self._images[key] = image
        for key in sorted(styles - self._styles.keys()):
            style = resolve_style(source["typography"], key)
            validate_font(style["font_path"], style["font_sha256"], label=f"Unity 文字角色 {key}", cache=self._fonts)
            self._styles[key] = deepcopy(style) | {"font_path": layout.relative(style["font_path"])}
        for key in sorted(components - self._components.keys()):
            component = source["components"][key]
            if component_needs_review(source, component, spec_sha256(source["style"]["parameters"])):
                raise ProjectError(f"来源组件 {key} 尚未按当前输入制作，请先完成制作与导出")
            for field in ("document", "preview", "plan_path", "style_snapshot_path"):
                layout.require_persistent_input(component["latest_run"][field], f"Unity 来源组件 {key}/{field}")
            for field in ("document", "preview"):
                unity.projects._run_artifact(component["latest_run"], field)
            unity.projects._review_run(source, key)
            self._components[key] = {"spec_sha256": spec_sha256(component["spec"]),
                                     "run": deepcopy(component["latest_run"]["artifact_hashes"])}
        return {"assets": {key: self._images[key].copy() for key in sorted(assets)},
                "text_styles": {key: self._styles[key] for key in sorted(styles)},
                "component_inputs": {key: self._components[key] for key in sorted(components)}}

    def file_hash(self, path):
        if path not in self._hashes:
            file = self.snapshot.layout.resolve(path)
            self._hashes[path] = _sha(file.read_bytes()) if file.is_file() else None
        return self._hashes[path]

    def asset_meta(self, path):
        if path not in self._metadata:
            data = self.snapshot.layout.resolve(path).read_bytes()
            self._metadata[path] = data.decode("utf-8")
            self._hashes[path] = _sha(data)
        return self._metadata[path]

    def _baseline_data(self, kind, key):
        path = self.snapshot.layout.persistent(f"unity/import-state/{kind}/{key}.json")
        if path not in self._metadata:
            self._metadata[path] = path.read_bytes() if path.is_file() else None
        return self._metadata[path]

    def baseline(self, kind, key):
        data = self._baseline_data(kind, key)
        if data is None:
            raise FileNotFoundError(f"缺少构建基线 {kind}/{key}")
        return json.loads(data)

    def expected_files(self, kind, key, path):
        # 只有完整核对通过的依赖可以直接用登记摘要。目标可能尚未生成，或需要重建。
        checked = self.snapshot.prefab_checks
        if kind != "page" and key in checked and checked[key] is None:
            record = self.snapshot.registry["controls"][key]["prefab"]["file"]
            prefab_hash, meta_hash = record["sha256"], record["meta_sha256"]
        else:
            prefab_hash, meta_hash = self.file_hash(path), self.file_hash(path + ".meta")
        if kind == "page":
            baseline_hash = self.file_hash(self.snapshot.layout.persistent_relative(f"unity/import-state/page/{key}.json"))
        else:
            data = self._baseline_data(kind, key)
            baseline_hash = _sha(data) if data is not None else None
        return {"prefab_sha256": prefab_hash, "meta_sha256": meta_hash, "baseline_sha256": baseline_hash}
