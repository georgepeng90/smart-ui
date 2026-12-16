"""验证原生制作、局部修改范围和失败时保留已发布源文件。"""

import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest
from PIL import Image

from smartui_mcp.client import PhotoCraftCapabilityError, PhotoCraftClient
from smartui_mcp.photocraft import apply_plan, editable_parts, read_document
from smartui_mcp.pipeline import draw_component, plan_component
from smartui_mcp.projects import ProjectError, ProjectStore
from test_component_usage import usage


PROGRAM = '''
def build(parameters, spec, component_id):
    return {"schema_version": 1, "width": spec["width"], "height": spec["height"], "nodes": [
        {"key": "assembly", "name": spec.get("assembly_name", "组件分组"), "kind": "group", "parent": "root",
         "properties": {"opacity": spec.get("group_opacity", 1)}},
        {"key": "ink", "name": spec.get("ink_name", "主体"), "kind": "shape", "parent": "assembly", "shape": {
            "kind": "roundedRect", "rect": [5, 5, 80, 50], "radii": spec.get("radius", 5),
            "fill": parameters["color"]}},
        {"key": "detail", "name": spec.get("detail_name", "细节"), "kind": "shape", "parent": "assembly",
         "properties": {"visible": spec.get("detail_visible", True)}, "shape": {
            "kind": "ellipse", "rect": [12, 12, 10, 10], "fill": spec.get("detail_color", "#abcdef")}}
    ]}
'''

EDITABLE_PROGRAM = '''
def build(parameters, spec, component_id):
    gradient = {"gradient": {"stops": [[0, "#123456"], [1, "#789abc"]]}}
    return {"schema_version": 1, "width": 96, "height": 64, "nodes": [
        {"key": "assembly", "name": "组件分组", "kind": "group", "parent": "root"},
        {"key": "outline", "name": "只有描边", "kind": "shape", "parent": "assembly", "shape": {
            "kind": "ellipse", "rect": [68, 21, 24, 24], "fill": None,
            "stroke": {"width": 2, "color": gradient}}},
        {"key": "ink", "name": "主体", "kind": "shape", "parent": "assembly", "shape": {
            "kind": "roundedRect", "rect": [5, 5, 45, 45], "radii": spec.get("radius", 5),
            "fill": gradient, "stroke": {"width": 2, "color": "#112233"}}, "effects": [
                {"kind": "dropShadow", "params": {"size": 2}},
                {"kind": "innerGlow", "params": {}},
                {"kind": "dropShadow", "params": {"size": 5}}]}
    ]}
'''


class UnusedClient:
    def session(self, root, trace):
        raise AssertionError("参数和文件校验必须发生在启动 PhotoCraft 之前")


class MissingClient:
    def session(self, root, trace):
        raise FileNotFoundError("未安装 PhotoCraft CLI")


@pytest.fixture
def project(tmp_path, request):
    store = ProjectStore()
    context = store.create(str(tmp_path / "project"), "demo", "通用绘制项目")
    context = store.update_ui_settings(context["project_root"], context["revision"],
                                       {"reference_size": {"width": 400, "height": 160}})
    context = store.save_program(context["project_root"], context["revision"], "drawing", "组件程序", "", PROGRAM)
    context = store.update_style(context["project_root"], context["revision"], "项目参数", [], {"color": "#123456"}, [])
    context = store.define_component(context["project_root"], context["revision"], "sample", "示例组件",
                                     {"program_id": "drawing", "width": 96, "height": 64,
                                      "design": {"width": 96, "height": 64, "basis": "示例按钮的默认设计尺寸"}})
    return store, context


def record_source(store, context):
    client = PhotoCraftClient()
    try:
        client.status()
    except FileNotFoundError:
        pytest.skip("原生制作回归需要安装 PhotoCraft CLI")
    result = draw_component(context["project_root"], context["revision"], "sample", client=client, store=store)
    assert all(result["verification"].values())
    return store.context(context["project_root"])


def change_spec(store, context, changes):
    component = context["data"]["components"]["sample"]
    return store.define_component(context["project_root"], context["revision"], "sample", component["name"],
                                  component["spec"] | changes)


def assert_preflight_rejected(store, context, reason, layers=None):
    with pytest.raises((ValueError, ProjectError), match=reason):
        draw_component(context["project_root"], context["revision"], "sample", layers, client=UnusedClient(), store=store)
    assert store.context(context["project_root"]) == context


def test_resolving_component_feedback_requires_changes_inside_the_reviewed_crop(project, tmp_path):
    from smartui_mcp.references import register_reference

    store, context = project
    root = context["project_root"]
    reference = tmp_path / "corner.png"
    Image.new("RGBA", (96, 64), "blue").save(reference)
    context = store.add_reference(root, context["revision"], register_reference(root, "guide", str(reference)))
    context = record_source(store, context)
    crop = [5, 5, 6, 6]

    def compare(context, scale):
        return store.compare_component(root, context["revision"], "sample", "guide",
                                       reference_region=crop, artifact_region=crop, artifact_scale=scale)

    first = compare(context, 1)
    comparison = first["comparison"]
    feedback = store.record_feedback(root, first["revision"], comparison["id"], "左上圆角偏小", "增大半径", ["ink"])
    feedback_id = feedback["feedback"]["id"]
    context = change_spec(store, store.context(root), {"detail_color": "#ffffff"})
    result = draw_component(root, context["revision"], "sample", ["detail"], store=store)
    outside = compare(result, 2)
    other = outside["comparison"]
    assert other["id"] == comparison["id"]
    assert other["artifact"]["sha256"] != comparison["artifact"]["sha256"]
    assert other["images"]["artifact"]["sha256"] == comparison["images"]["artifact"]["sha256"]
    with pytest.raises(ProjectError, match="产物区域"):
        store.update_feedback(root, outside["revision"], feedback_id, "resolved", "只修改了其他位置", other["id"])
    assert store.context(root)["revision"] == outside["revision"]

    context = change_spec(store, store.context(root), {"radius": 14})
    result = draw_component(root, context["revision"], "sample", ["ink"], store=store)
    inside = compare(result, 2)
    assert inside["comparison"]["images"]["artifact"]["sha256"] != comparison["images"]["artifact"]["sha256"]
    pending = store.update_feedback(root, inside["revision"], feedback_id, "open", "已调整圆角，等待复查", other["id"])
    resolved = store.update_feedback(root, pending["revision"], feedback_id, "resolved", "已复查左上角", other["id"])
    assert resolved["feedback"]["applies_to_current_run"]
    assert store.context(root)["data"]["components"]["sample"]["open_feedback_count"] == 0


def test_plan_has_no_backend_or_asset_side_effects(project):
    store, context = project
    result = plan_component(context["project_root"], "sample", store=store)
    assert result["revision"] == context["revision"]
    assert result["program_sha256"] == context["data"]["programs"]["drawing"]["sha256"]
    assert [node["key"] for node in result["plan"]["nodes"]] == ["assembly", "ink", "detail"]
    assert not list(Path(context["project_root"]).rglob("*.pcraft"))
    assert store.context(context["project_root"]) == context


@pytest.mark.parametrize("source,reason", [
    ("def build(a, b, c):\n    raise ValueError('项目参数矛盾')", "项目参数矛盾"),
    ("def build(a, b, c):\n    return {'schema_version': 1, 'width': 0, 'height': 1, 'nodes': []}", "width"),
])
def test_invalid_program_refuses_before_backend(project, source, reason):
    store, context = project
    context = store.save_program(context["project_root"], context["revision"], "drawing", "待检程序", "", source)
    assert_preflight_rejected(store, context, reason)


def test_missing_required_project_parameter_refuses_before_backend(project):
    store, context = project
    context = store.update_style(context["project_root"], context["revision"], "缺少颜色", [], {}, [])
    assert_preflight_rejected(store, context, "color")


def test_tampered_program_refuses_before_backend(project):
    store, context = project
    path = Path(context["project_root"]) / context["data"]["programs"]["drawing"]["source_path"]
    path.write_text(PROGRAM + "\n# 未登记修改", encoding="utf-8")
    with pytest.raises(ProjectError, match="程序源码已被手动修改"):
        draw_component(context["project_root"], context["revision"], "sample", client=UnusedClient(), store=store)


def test_missing_backend_records_failure_with_reproducible_inputs(project):
    store, context = project
    with pytest.raises(RuntimeError, match="制作失败，已保留本机诊断.*未安装"):
        draw_component(context["project_root"], context["revision"], "sample", client=MissingClient(), store=store)
    updated = store.context(context["project_root"])
    component = updated["data"]["components"]["sample"]
    assert updated["revision"] == context["revision"]
    assert component["latest_run"] is None
    assert component["needs_review"]
    diagnostic = Path(context["project_root"]) / ".smartui/diagnostics/sample"
    assert (diagnostic / "program.py").read_bytes() == PROGRAM.encode("utf-8")
    assert json.loads((diagnostic / "plan.json").read_text(encoding="utf-8"))["width"] == 96
    assert "未安装" in json.loads((diagnostic / "result.json").read_text(encoding="utf-8"))["error"]
    with pytest.raises(RuntimeError):
        draw_component(context["project_root"], context["revision"], "sample", client=MissingClient(), store=store)
    assert len(list(diagnostic.parent.iterdir())) == 1


def test_failed_draw_preserves_each_operation_as_it_finishes(project):
    store, context = project
    root = Path(context["project_root"])
    entries = [{"request": {"id": 1}, "response": {"ok": True, "result": "第一层"}},
               {"request": {"id": 2}, "error": "执行失败\n请检查输入"}]

    class FailedClient:
        def session(self, directory, trace):
            log = directory / "operations.jsonl"
            for i, entry in enumerate(entries):
                trace(entry)
                assert [json.loads(line) for line in log.read_bytes().splitlines()] == entries[:i + 1]
            raise RuntimeError("模拟中断")

    with pytest.raises(RuntimeError, match="模拟中断"):
        draw_component(str(root), context["revision"], "sample", client=FailedClient(), store=store)
    folder = root / ".smartui/diagnostics/sample"
    record = json.loads((folder / "result.json").read_bytes())
    log = Path(record["operations_path"])
    assert log == folder / "operations.jsonl"
    assert [json.loads(line) for line in log.read_bytes().splitlines()] == entries
    assert store.context(str(root))["revision"] == context["revision"]


def test_real_creation_keeps_only_current_artifact(project):
    store, context = project
    updated = record_source(store, context)
    run = updated["data"]["components"]["sample"]["latest_run"]
    root = Path(context["project_root"])
    assert Path(run["document"]) == root / "smart-ui/sources/sample.pcraft"
    assert "source_snapshot_path" not in run
    assert "operations_path" not in run
    cli = PhotoCraftClient().cli_path
    version = subprocess.check_output([str(cli), "--version"], encoding="utf-8", timeout=60).strip()
    with cli.open("rb") as executable:
        digest = hashlib.file_digest(executable, "sha256").hexdigest()
    assert run["backend"] == {"name": "photocraft", "version": version,
                              "sha256": digest, "missing_capabilities": []}
    assert set(run["layer_ids"]) == {"assembly", "ink", "detail"}
    assert not list((root / ".smartui/temp").iterdir())


def test_missing_capability_preserves_cli_identity_in_diagnostic(project):
    store, context = project
    backend = {"version": "photocraft-cli 0.20.2", "cli_path": str(Path(context["project_root"]) / "cli.exe"),
               "sha256": "0" * 64, "missing_capabilities": ["method:doc.save"]}

    class IncompatibleClient:
        def session(self, root, trace):
            raise PhotoCraftCapabilityError("PhotoCraft 缺少必需能力：method:doc.save", backend=backend)

    with pytest.raises(RuntimeError, match="缺少必需能力：method:doc.save"):
        draw_component(context["project_root"], context["revision"], "sample", client=IncompatibleClient(), store=store)
    root = Path(context["project_root"])
    result = json.loads((root / ".smartui/diagnostics/sample/result.json").read_text(encoding="utf-8"))
    assert result["backend"] == {"name": "photocraft", **backend}
    assert store.context(context["project_root"]) == context


def test_local_update_after_project_move_preserves_ids_and_other_nodes(project):
    store, context = project
    context = record_source(store, context)
    old = context["data"]["components"]["sample"]["latest_run"]
    original = Path(context["project_root"])
    moved = original.with_name("moved-project")
    original.rename(moved)
    shutil.rmtree(moved / ".smartui")
    context = change_spec(store, store.context(str(moved)), {"radius": 10})
    result = draw_component(str(moved), context["revision"], "sample", ["ink"], store=store)
    assert result["verification"]["unchanged_other_nodes"]
    assert result["verification"]["target_content_changed"]
    latest = store.context(str(moved))["data"]["components"]["sample"]["latest_run"]
    assert latest["layer_ids"] == old["layer_ids"]
    assert Path(latest["plan_path"]).is_relative_to(moved)


def _export_item(asset_id, width=96, x=0):
    rect = {"x": 0, "y": 0, "width": width, "height": 64}
    return {"asset_id": asset_id, "name": asset_id, "output_path": f"smart-ui/exports/{asset_id}.png",
            "region": rect | {"x": x}, "state": "normal", "purpose": "样片",
            "geometry": {"mode": "contain", "content_rect": rect}}


def test_same_plan_reuses_verified_artifacts_and_export_until_real_change(project, usage):
    store, context = project
    root = context["project_root"]
    context = record_source(store, context)
    old = context["data"]["components"]["sample"]["latest_run"]
    item = _export_item("button")
    exported = store.export_assets(root, context["revision"], "sample", [item])
    files = [Path(old[key]) for key in old["artifact_hashes"]] + [
        Path(root) / item["output_path"], Path(exported["export"]["manifest"]["path"])]
    original = [(path.read_bytes(), path.stat().st_mtime_ns) for path in files]
    page = store.save_layout(root, exported["revision"], "menu", "菜单", 400, 160, "#ffffff", [
        {"kind": "image", "asset_id": "button", "id": "action", "width": 96, "height": 64, "x": 0, "y": 0}])
    built = store.build_layout(root, page["revision"], "menu")

    def check_reuse(updated):
        assert not store.get_page_build(root, "menu")["is_current"]
        with pytest.raises(ValueError, match="核对计划"):
            store.export_assets(root, updated["revision"], "sample", [item])
        result = draw_component(root, updated["revision"], "sample", client=UnusedClient(), store=store)
        assert result["reused"] and result["run_id"] == old["run_id"]
        current = store.context(root)
        assert result["revision"] == current["revision"]
        assert current["data"]["components"]["sample"]["latest_run"] == old
        assert store.get_page_build(root, "menu")["is_current"]
        assert store.page_dependencies(root)["assets"]["button"]["source_issue"] is None
        assert [(path.read_bytes(), path.stat().st_mtime_ns) for path in files] == original
        return current

    updated = store.update_style(root, built["revision"], "", [], {"color": "#123456", "icon_radius": 7}, [])
    current = check_reuse(updated)
    current = check_reuse(change_spec(store, current, {"usage": usage}))
    current = check_reuse(store.save_program(root, current["revision"], "drawing", "组件程序", "", PROGRAM + "\n# 说明\n"))
    again = draw_component(root, current["revision"], "sample", ["ink"], client=UnusedClient(), store=store)
    assert again["reused"] and again["revision"] == current["revision"]
    changed = change_spec(store, current, {"radius": 9})
    assert changed["data"]["components"]["sample"]["needs_review"]
    result = draw_component(root, changed["revision"], "sample", ["ink"], store=store)
    assert not result["reused"] and result["run_id"] != old["run_id"]
    assert store.page_dependencies(root)["assets"]["button"]["source_issue"]["reason"] == "export_run_changed"
    assert "equivalent_inputs_sha256" not in store.context(root)["data"]["components"]["sample"]
    store.export_assets(root, result["revision"], "sample", [item])
    assert store.page_dependencies(root)["assets"]["button"]["source_issue"] is None


@pytest.mark.parametrize("field", ["preview", "style_snapshot_path"])
def test_reuse_rejects_modified_artifacts(project, field):
    store, context = project
    context = change_spec(store, record_source(store, context), {"note": "仅作说明"})
    old = context["data"]["components"]["sample"]["latest_run"]
    Path(old[field]).write_bytes(b"changed")
    assert_preflight_rejected(store, context, f"{field}.*SHA-256")


def test_missing_preview_can_be_regenerated_without_changing_the_plan(project):
    store, context = project
    context = record_source(store, context)
    old = context["data"]["components"]["sample"]["latest_run"]
    preview = Path(old["preview"])
    original = preview.read_bytes()
    preview.unlink()
    result = draw_component(context["project_root"], context["revision"], "sample", store=store)
    assert not result["reused"] and result["run_id"] != old["run_id"]
    assert preview.read_bytes() == original


@pytest.mark.parametrize("change", ["revision", "program"])
def test_same_plan_rechecks_inputs_before_accepting_reuse(project, monkeypatch, change):
    from smartui_mcp import pipeline

    store, context = project
    context = change_spec(store, record_source(store, context), {"note": "仅作说明"})
    root = context["project_root"]
    run_program = pipeline.run_program

    def concurrent_change(*args):
        plan = run_program(*args)
        if change == "revision":
            change_spec(store, context, {"radius": 8})
        else:
            (Path(root) / "smart-ui/programs/drawing.py").write_bytes(b"# changed")
        return plan

    monkeypatch.setattr(pipeline, "run_program", concurrent_change)
    with pytest.raises(ProjectError, match="revision" if change == "revision" else "drawing.py"):
        draw_component(root, context["revision"], "sample", store=store, client=UnusedClient())
    assert store.context(root)["data"]["components"]["sample"]["needs_review"]


def test_atlas_layout_change_only_blocks_the_sprite_using_that_layout(project, tmp_path):
    store, context = project
    root = context["project_root"]
    image = tmp_path / "placeholder.png"
    Image.new("RGB", (32, 64)).save(image)
    context = store.register_image(root, context["revision"], "placeholder", "占位图", str(image),
                                   {"kind": "imported", "description": "用于设计尺寸"})
    node = {"id": "size", "kind": "image", "asset_id": "placeholder", "x": 0, "y": 0, "width": 32, "height": 64}
    basis = {"layout_id": "basis", "node_id": "size"}
    sprite = {"x": 0, "y": 0, "width": 32, "height": 64, "basis": basis}
    sprites = {"left": sprite, "right": sprite | {"x": 64, "basis": "独立控件规格"}}
    store.save_layout(root, context["revision"], "basis", "基准", 400, 160, "#ffffff", [node])
    context = change_spec(store, store.context(root), {"design": {"sprites": sprites}})
    context = record_source(store, context)
    left, right = _export_item("left", 32), _export_item("right", 32, 64)
    exported = store.export_assets(root, context["revision"], "sample", [left, right])
    saved = store.save_layout(root, exported["revision"], "menu", "菜单", 400, 160, "#ffffff", [
        {"kind": "image", "asset_id": "right", "id": "icon", "width": 32, "height": 64, "x": 0, "y": 0}])
    built = store.build_layout(root, saved["revision"], "menu")
    changed = store.save_layout(root, built["revision"], "basis", "基准", 400, 160, "#ffffff",
                                [node | {"width": 34}])
    query = store.page_dependencies(root)
    assert query["components"]["sample"]["needs_review"]
    assert "34×64" in query["assets"]["left"]["source_issue"]["action"]
    assert query["assets"]["right"]["source_issue"] is None
    assert query["pages"]["menu"]["status"] == "current"
    with pytest.raises(ValueError, match="34×64"):
        plan_component(root, "sample", store=store)
    with pytest.raises(ValueError, match="34×64"):
        store.export_assets(root, changed["revision"], "sample", [left, right])
    store.export_assets(root, changed["revision"], "sample", [right])


def test_same_plan_requires_reexport_only_for_changed_atlas_regions(project):
    store, context = project
    root = context["project_root"]
    sprite = {"x": 0, "y": 0, "width": 32, "height": 64, "basis": "同一图集的两个状态"}
    sprites = {"left": sprite, "right": sprite | {"x": 64}}
    context = change_spec(store, context, {"design": {"sprites": sprites}})
    context = record_source(store, context)
    store.export_assets(root, context["revision"], "sample", [_export_item("left", 32), _export_item("right", 32, 64)])
    changed = {"left": sprite | {"x": 1}, "right": sprites["right"]}
    updated = change_spec(store, store.context(root), {"design": {"sprites": changed}})
    result = draw_component(root, updated["revision"], "sample", store=store, client=UnusedClient())
    assert result["reused"]
    assets = store.page_dependencies(root)["assets"]
    assert assets["left"]["source_issue"]["reason"] == "export_design_changed"
    assert assets["right"]["source_issue"] is None
    store.export_assets(root, result["revision"], "sample", [_export_item("left", 32, 1)])
    assert all(not asset["source_issue"] for asset in store.page_dependencies(root)["assets"].values())


def test_duplicate_layer_names_use_keys_for_local_edits_and_keep_export_current(project):
    store, context = project
    root = context["project_root"]
    context = record_source(store, change_spec(store, context, {"ink_name": "底色", "detail_name": "底色"}))
    old = context["data"]["components"]["sample"]["latest_run"]
    item = _export_item("button")
    exported = store.export_assets(root, context["revision"], "sample", [item])
    saved = store.save_layout(root, exported["revision"], "menu", "菜单", 400, 160, "#ffffff", [
        {"kind": "image", "asset_id": "button", "id": "action", "width": 96, "height": 64, "x": 0, "y": 0}])
    store.build_layout(root, saved["revision"], "menu")
    original = store.context(root)["data"]["images"]["button"]
    changed = change_spec(store, store.context(root), {"detail_name": "细节"})
    result = draw_component(root, changed["revision"], "sample", ["detail"], store=store)
    current = store.context(root)["data"]
    new = current["components"]["sample"]["latest_run"]
    assert new["run_id"] != old["run_id"] and new["layer_ids"] == old["layer_ids"]
    assert new["artifact_hashes"]["preview"] == old["artifact_hashes"]["preview"]
    names = {n["id"]: n["name"] for n in read_document(new["document"])["nodes"]}
    assert names[new["layer_ids"]["ink"]] == "底色"
    assert names[new["layer_ids"]["detail"]] == "细节"
    assert current["images"]["button"] == original
    assert store.get_page_build(root, "menu")["is_current"]
    assert store.build_layout(root, result["revision"], "menu")["is_current"]


@pytest.mark.parametrize("key, layers", [
    ("ink", None),
    ("ink", ["ink"]),
    ("assembly", ["assembly"]),
], ids=["full-shape", "local-shape", "local-group"])
def test_update_can_rename_layer_without_changing_its_identity(project, key, layers):
    store, context = project
    context = record_source(store, context)
    old = context["data"]["components"]["sample"]["latest_run"]
    before = read_document(old["document"])
    with Image.open(old["preview"]) as image:
        old_pixels = image.convert("RGBA").tobytes()

    new_name = "新图层名称"
    context = change_spec(store, context, {f"{key}_name": new_name})
    root = context["project_root"]
    result = draw_component(root, context["revision"], "sample", layers, store=store)

    latest = store.context(root)["data"]["components"]["sample"]["latest_run"]
    assert latest["layer_ids"] == old["layer_ids"]
    native_id = latest["layer_ids"][key]
    assert type(native_id) is int
    after = read_document(latest["document"])
    expected_layers = []
    for node in before["nodes"]:
        expected_layers.append(node["manifest"] | {"name": new_name} if node["id"] == native_id else node["manifest"])
    assert [node["manifest"] for node in after["nodes"]] == expected_layers
    assert after["document_state"] == before["document_state"]
    with Image.open(latest["preview"]) as image:
        assert image.convert("RGBA").tobytes() == old_pixels
    assert all(result["verification"].values())


@pytest.mark.parametrize("layers", [None, ["ink"]])
def test_external_source_change_refuses_before_backend(project, layers):
    store, context = project
    context = record_source(store, context)
    source = Path(context["data"]["components"]["sample"]["latest_run"]["document"])
    source.write_bytes(b"external edit")
    assert_preflight_rejected(store, context, "源文件已在工具外修改", layers)
    assert source.read_bytes() == b"external edit"


@pytest.mark.parametrize("layers", [[], ["missing"], ["ink", "ink"], "ink", [None]])
def test_invalid_local_keys_refuse_before_backend(project, layers):
    assert_preflight_rejected(*project, "layers 必须", layers)


def test_local_edit_requires_successful_source(project):
    assert_preflight_rejected(*project, "尚无源文件", ["ink"])


@pytest.mark.parametrize("changes", [
    {"detail_color": "#111111"},
    {"detail_visible": False},
    {"detail_name": "新细节"},
    {"group_opacity": .5},
])
def test_local_edit_cannot_change_unselected_nodes(project, changes):
    store, context = project
    context = change_spec(store, record_source(store, context), changes)
    assert_preflight_rejected(store, context, "改变了未选择的节点", ["ink"])


@pytest.mark.parametrize("changes", [{"width": 120}, {"height": 72}])
def test_update_cannot_change_canvas(project, changes):
    store, context = project
    old_design = context["data"]["components"]["sample"]["spec"]["design"]
    context = change_spec(store, record_source(store, context), {**changes, "design": old_design | changes})
    assert_preflight_rejected(store, context, "不能改变画布或图层结构", ["ink"])


@pytest.mark.parametrize("change", [
    'plan["nodes"][1]["key"] = "body"',
    'plan["nodes"][1] = {"key": "ink", "name": "主体", "kind": "group", "parent": "assembly"}',
    'plan["nodes"][1]["parent"] = "root"',
    'plan["nodes"][1:] = reversed(plan["nodes"][1:])',
], ids=["key", "kind", "parent", "order"])
def test_update_cannot_change_structure(project, change):
    store, context = project
    context = record_source(store, context)
    source = PROGRAM.replace("    return {", "    plan = {", 1) + f"    {change}\n    return plan\n"
    context = store.save_program(context["project_root"], context["revision"], "drawing", "修改图层结构", "", source)
    assert_preflight_rejected(store, context, "不能改变画布或图层结构")


def test_tampered_plan_refuses_before_backend(project):
    store, context = project
    context = record_source(store, context)
    Path(context["data"]["components"]["sample"]["latest_run"]["plan_path"]).write_text("{}", encoding="utf-8")
    assert_preflight_rejected(store, context, "当前产物的绘制计划已被修改", ["ink"])


def test_failed_update_preserves_source_and_latest_success(project):
    store, context = project
    context = record_source(store, context)
    old = context["data"]["components"]["sample"]["latest_run"]
    source = Path(old["document"]).read_bytes()
    context = change_spec(store, context, {"radius": 9})
    with pytest.raises(RuntimeError, match="未安装"):
        draw_component(context["project_root"], context["revision"], "sample", ["ink"], client=MissingClient(), store=store)
    updated = store.context(context["project_root"])["data"]["components"]["sample"]
    assert updated["latest_run"] == old
    assert Path(old["document"]).read_bytes() == source
    assert "runs" not in updated


@pytest.fixture
def editable_source(project):
    store, context = project
    context = store.save_program(context["project_root"], context["revision"], "drawing", "组件程序", "", EDITABLE_PROGRAM)
    return store, record_source(store, context)


def test_published_editable_parts_match_plan(editable_source):
    _, context = editable_source
    published = context["data"]["components"]["sample"]["latest_run"]
    nodes = {node["id"]: node for node in read_document(published["document"])["nodes"]}
    parts = {key: editable_parts(nodes[native_id]) for key, native_id in published["layer_ids"].items()}
    assert parts["assembly"] == {"effects": [], "effects_enabled": True}
    assert parts["outline"] == {"fill": None, "stroke": "Gradient", "effects": [], "effects_enabled": True}
    assert parts["ink"] == {"fill": "Gradient", "stroke": "Solid",
                             "effects": ["DropShadow", "InnerGlow", "DropShadow"], "effects_enabled": True}


@pytest.mark.parametrize("command, params, reason", [
    ("shape.edit", {"fill": None}, "ink 的可编辑填充"),
    ("shape.edit", {"fill": "#123456"}, "ink 的可编辑填充"),
    ("shape.edit", {"stroke": None}, "ink 的可编辑描边"),
    ("shape.edit", {"stroke": {"color": {"gradient": {"stops": [[0, "#000000"], [1, "#FFFFFF"]]}}}}, "ink 的可编辑描边"),
    ("layer.layerStyle.replace", {"effects": []}, "ink 的可编辑效果类型或顺序"),
    ("layer.layerStyle.replace", {"effects": [{"kind": name} for name in ("innerGlow", "dropShadow", "dropShadow")]},
     "ink 的可编辑效果类型或顺序"),
    ("layer.setEffectsVisible", {"visible": False}, "ink 的可编辑效果.*未启用"),
])
def test_native_editable_part_mismatch_blocks_publication(editable_source, monkeypatch, command, params, reason):
    store, context = editable_source
    old = context["data"]["components"]["sample"]["latest_run"]
    source = Path(old["document"]).read_bytes()
    context = change_spec(store, context, {"radius": 9})

    def apply_with_wrong_native_result(session, *args, **kwargs):
        ids = apply_plan(session, *args, **kwargs)
        session.call("engine.execute", {"command": command, "params": {"layer": ids["ink"], **params}})
        return ids

    monkeypatch.setattr("smartui_mcp.pipeline.apply_plan", apply_with_wrong_native_result)
    with pytest.raises(RuntimeError, match=reason):
        draw_component(context["project_root"], context["revision"], "sample", ["ink"], store=store)
    assert store.context(context["project_root"]) == context
    assert Path(old["document"]).read_bytes() == source
