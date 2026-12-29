"""验证 Unity 请求调度、签名与结果核对，使用替身和合成预制体文件。"""

import json
import os
import shutil
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from PIL import Image
import pytest

from smartui_mcp import unity, unity_builds, unity_contract, unity_recipes
from smartui_mcp.delivery import check_delivery
from smartui_mcp.projects import ProjectError, ProjectStore, _sha
from smartui_mcp.layout import ProjectLayout
from smartui_mcp.unity import DOCUMENT, REGISTRY, UnityStore
from smartui_mcp.unity_builds import CONSTRUCTION, UnityBuildStore
from smartui_mcp.unity_cli import UnityCliError
from test_component_usage import usage
from test_compositions import text_node
from test_control_pages import control
from test_page_layouts import image_node, label, project_font, save, typography_project, typography_spec
from test_review_workflow import project as drawing_project, record_sample_run
from test_export_workflow import export_item
from test_unity import BUTTON_GUID, BUTTON_PATH, write_prefab
from test_unity_recipes import definition, slot


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "对照项目"
    (root / "Assets").mkdir(parents=True)
    (root / "ProjectSettings").mkdir()
    (root / "ProjectSettings/ProjectVersion.txt").write_text("m_EditorVersion: 6000.3.20f1\n", encoding="utf-8")
    return drawing_project.__wrapped__(tmp_path)


@pytest.fixture
def exported_project(project):
    store, context = project
    root = context["project_root"]
    item = export_item() | {"output_path": "Assets/UI/Art/button.png"}
    store.export_assets(root, context["revision"], "sample", [item])
    return store, store.context(root)


def define_image(builder, root, control_id, *, event=False, parameter=False):
    metadata = definition(slots={"background": slot("image")})
    targets = {"background": {"node_id": "bg", "component": "image"}}
    if event:
        metadata["slots"]["click"] = slot("event")
        targets["click"] = {"node_id": "root", "component": "button"}
    if parameter:
        metadata["parameters"]["art"] = {"slot_id": "background", "property": "asset_id",
                                         "value_type": "asset_id", "required": False, "description": ""}
    unity = builder.unity
    unity.define_control(root, unity.context(root)["revision"], control_id, metadata)
    return builder.define_recipe(root, builder.context(root)["revision"], control_id, {
        "kind": "base", "width": 18, "height": 12,
        "nodes": [image_node("bg", x=0, y=0)], "slots": targets,
        "button": {"target_graphic": "bg", "states": {}} if event else None,
    })


def button_state_edit(builder, root):
    define_image(builder, root, "button", event=True)
    context = builder.context(root)
    public = builder.unity.context(root)["controls"]["button"]["definition"]
    public["states"] = {"pressed": {"background": "button"}}
    recipe = context["construction"]["recipes"]["button"]
    recipe["button"]["states"] = {"pressed": "button"}
    return context, public, recipe


def test_new_control_and_its_recipe_each_parse_once(exported_project):
    store, context = exported_project
    root = context["project_root"]
    builder = UnityBuildStore(UnityStore(store))
    recipe = {"kind": "base", "width": 18, "height": 12, "nodes": [image_node("bg", x=0, y=0)],
              "slots": {}, "button": None}
    model = unity_contract.ControlDefinition
    with (patch.object(model, "model_validate", wraps=model.model_validate) as public,
          patch.object(unity_recipes, "parse_recipe", wraps=unity_recipes.parse_recipe) as drawing):
        saved = builder.define_recipe(root, None, "tile", recipe, definition())
        public.assert_called_once()
        drawing.assert_called_once()
    assert saved["construction"]["recipes"]["tile"] == recipe
    with (patch.object(model, "model_validate", wraps=model.model_validate) as public,
          patch.object(unity_recipes, "parse_recipe", wraps=unity_recipes.parse_recipe) as drawing):
        builder.unity.define_control(root, saved["registry_revision"], "other", definition())
        assert public.call_count == 2
        drawing.assert_called_once()


def test_update_reuses_unaffected_controls_and_rechecks_inherited_nodes(exported_project):
    store, context = exported_project
    root = context["project_root"]
    builder = UnityBuildStore(UnityStore(store))
    recipe = {"kind": "base", "width": 18, "height": 12, "nodes": [image_node("bg", x=0, y=0)],
              "slots": {}, "button": None}
    current = builder.define_recipe(root, None, "tile", recipe, definition())
    variant = {"kind": "variant", "overrides": [{"node_id": "bg", "property": "asset_id", "value": "button"}]}
    current = builder.define_recipe(root, current["revision"], "alt", variant,
                                    definition(base_control_id="tile"), current["registry_revision"])
    with patch.object(unity_recipes, "_check_interface", wraps=unity_recipes._check_interface) as checked:
        current = builder.define_recipe(root, current["revision"], "other", recipe,
                                        definition(), current["registry_revision"])
        assert sorted(call.args[0] for call in checked.call_args_list) == ["alt", "other", "tile"]
    renamed = recipe | {"nodes": [image_node("renamed", x=0, y=0)]}
    with pytest.raises(ProjectError, match="变体 alt 无法覆盖节点 bg"):
        builder.define_recipe(root, current["revision"], "tile", renamed)
    assert builder.context(root)["revision"] == current["revision"]


def test_resized_page_passes_public_limits_and_preserves_the_design_rect(builder_project):
    root, store, builder, cli = builder_project
    public = definition(layout={"min_width": 18, "max_width": 56, "min_height": 12, "max_height": 40})
    drawing = {"kind": "base", "width": 18, "height": 12, "nodes": [image_node("bg", x=0, y=0)],
               "slots": {}, "button": None,
               "unity_adaptation": {"bg": {"anchor_min": [0, 0], "anchor_max": [1, 1]}}}
    builder.define_recipe(root, builder.context(root)["revision"], "panel", drawing, public)
    save(store, store.context(root), [control("tile", "panel", x=2, y=3, width=56, height=40)])
    base = prepare(builder, root, ["panel"])
    cli.callback = lambda _, path: write_result(path, prepared_result(path, ["created"]))
    assert builder.execute(root, base["request_id"])["status"] == "completed"
    request = prepare(builder, root, [], ["screen"], "plan")["request"]
    assert request["schema_version"] == 4
    assert request["controls"]["panel"]["layout"] == public["layout"]
    assert base["request"]["targets"][0]["nodes"][0]["width"] == 18
    assert request["targets"][0]["nodes"][0]["width"] == 56
    assert len(cli.calls) == 1


def test_resized_flow_needs_matching_static_anchors_before_preparing_a_request(builder_project):
    root, store, builder, cli = builder_project
    drawing = {"kind": "base", "width": 18, "height": 12, "root_layout": {"direction": "row"},
               "nodes": [{"kind": "image", "asset_id": "button", "id": "bg", "width": "fill", "height": 12}],
               "slots": {}, "button": None}
    builder.define_recipe(root, builder.context(root)["revision"], "panel", drawing, definition())
    save(store, store.context(root), [control("tile", "panel", x=0, y=0, width=50, height=12)])
    with pytest.raises(ProjectError, match="tile/bg.*锚点"):
        prepare(builder, root, [], ["screen"])
    assert not cli.calls and not (Path(root) / "smart-ui/unity/operations").exists()
    drawing["unity_adaptation"] = {"bg": {"anchor_min": [0, 1], "anchor_max": [1, 1]}}
    builder.define_recipe(root, builder.context(root)["revision"], "panel", drawing)
    base = prepare(builder, root, ["panel"])
    cli.callback = lambda _, path: write_result(path, prepared_result(path, ["created"]))
    assert builder.execute(root, base["request_id"])["status"] == "completed"
    assert prepare(builder, root, [], ["screen"])["status"] == "prepared"


def test_nested_controls_reject_accumulated_rounding_drift(builder_project):
    root, store, builder, _ = builder_project
    group = {"kind": "group", "id": "inner", "x": 0, "y": 0, "width": 20, "height": 12,
             "layout": {"direction": "absolute"}, "children": [image_node("bg", x=0, y=0)]}
    drawing = {"kind": "base", "width": 24, "height": 12, "nodes": [group], "button": None, "slots": {},
               "unity_adaptation": {"inner": {"anchor_min": [0.5, 1], "anchor_max": [1, 1]},
                                    "bg": {"anchor_min": [0.5, 1], "anchor_max": [0.5, 1]}}}
    builder.define_recipe(root, builder.context(root)["revision"], "panel", drawing, definition())
    # 父级左边向右移动 1.5，宽度增加 1.5。内层再移动 0.75，逐级取整会得到 3。
    save(store, store.context(root), [control("tile", "panel", x=0, y=0, width=27, height=12)])
    with pytest.raises(ProjectError, match="tile/bg.*锚点"):
        prepare(builder, root, [], ["screen"])


class FakeCli:
    def __init__(self):
        self.calls = []
        self.callback = None

    def execute(self, root, request_path):
        self.calls.append(request_path)
        if self.callback is not None:
            self.callback(root, request_path)


@pytest.fixture
def builder_project(exported_project):
    store, context = exported_project
    root = context["project_root"]
    cli = FakeCli()
    builder = UnityBuildStore(UnityStore(store), cli)
    builder.configure(root, None, {"fonts": {}})
    return root, store, builder, cli


@contextmanager
def catalog_validations():
    with patch.object(unity_contract, "resolve_catalog", wraps=unity_contract.resolve_catalog) as validate:
        yield validate


@contextmanager
def expect_single_catalog_read(root, *additional_files):
    layout = ProjectLayout(root)
    reads = {layout.persistent(name): 0 for name in (REGISTRY, CONSTRUCTION)}
    reads.update(dict.fromkeys(additional_files, 0))
    read_bytes = Path.read_bytes

    def read(path):
        if path in reads:
            reads[path] += 1
        return read_bytes(path)

    with patch.object(Path, "read_bytes", read), catalog_validations() as validate:
        yield
    assert all(count == 1 for count in reads.values()), reads
    validate.assert_called_once()


def prepare(builder, root, control_ids, page_ids=(), operation="apply"):
    return builder.prepare(root, builder.context(root)["revision"], list(control_ids), list(page_ids), operation)


def prepared_result(request_path, statuses, *, overall="success", write_files=True):
    request_bytes = request_path.read_bytes()
    request = json.loads(request_bytes)
    root = request_path.parents[len(Path(request["data_root"]).parts) + 3]
    targets = []
    for target, status in zip(request["targets"], statuses, strict=True):
        item = {key: target[key] for key in ("kind", "id", "path")}
        item.update(status=status, instances={})
        if status in ("created", "updated", "verified", "unchanged"):
            output = root / target["path"]
            if write_files:
                output.parent.mkdir(parents=True, exist_ok=True)
                write_prefab(root, target["path"], BUTTON_GUID)
                baseline = root / request["data_root"] / "unity/import-state" / target["kind"] / (target["id"] + ".json")
                baseline.parent.mkdir(parents=True, exist_ok=True)
                baseline.write_text(json.dumps({
                    "project_id": request["project_id"], "path": target["path"], "guid": BUTTON_GUID,
                    "direct_sha256": target["direct_sha256"],
                }), encoding="utf-8")
            item.update(guid=BUTTON_GUID, sha256=_sha(output.read_bytes()),
                        meta_sha256=_sha(output.with_suffix(".prefab.meta").read_bytes()),
                        slot_bindings={key: 700 for key in target["slots"]}, source_guids=[])
        targets.append(item)
    return {"schema_version": 4, "request_id": request["request_id"], "request_sha256": _sha(request_bytes),
            "status": overall, "targets": targets, "error": "模拟失败" if overall == "failed" else None}


def write_result(request_path, result):
    request_path.with_name("result.json").write_text(json.dumps(result), encoding="utf-8")


def test_build_keeps_authoring_records_outside_assets_and_reopens_without_local_cache(tmp_path):
    root = tmp_path / "game"
    (root / "Assets").mkdir(parents=True)
    (root / "ProjectSettings").mkdir()
    (root / "ProjectSettings/ProjectVersion.txt").write_text("m_EditorVersion: 6000.3.20f1\n")
    store = ProjectStore()
    context = store.create(str(root), "fixture", "制作资料与 Unity 资源分离")
    image = tmp_path / "button.png"
    Image.new("RGBA", (18, 12), "blue").save(image)
    store.register_image(str(root), context["revision"], "button", "按钮", str(image),
                         {"kind": "imported", "description": "合成输入"})
    cli = FakeCli()
    builder = UnityBuildStore(UnityStore(store), cli)
    builder.configure(str(root), None, {"fonts": {}})
    define_image(builder, str(root), "button")
    prepared = prepare(builder, str(root), ["button"])
    assert prepared["request"]["data_root"] == "smart-ui"
    assert prepared["request"]["project_file"] == "smart-ui/project.json"
    assert prepared["request"]["targets"][0]["path"] == "Assets/SmartUI/Controls/button.prefab"
    assert prepared["request"]["assets"]["button"]["path"].startswith("smart-ui/")
    assert prepared["request"]["assets"]["button"]["output_path"] == "Assets/SmartUI/Sprites/button.png"
    assert Path(prepared["request_path"]).is_relative_to(root / "smart-ui/unity/operations")
    cli.callback = lambda _, path: write_result(path, prepared_result(path, ["created"]))
    result = builder.execute(str(root), prepared["request_id"])
    assert result["status"] == "completed"
    cache = root / ".smartui"
    assert cache.resolve().parent == root.resolve()
    shutil.rmtree(cache)
    reopened = UnityBuildStore(UnityStore(ProjectStore()), cli)
    assert reopened.context(str(root))["data_root"] == "smart-ui"
    assert reopened.reconcile(str(root), prepared["request_id"]) == result
    assert (root / "smart-ui/unity/import-state/base/button.json").is_file()
    assert (root / "smart-ui/unity/construction.json").is_file()
    assert not (root / "Assets/SmartUI/unity").exists()
    assert not (root / "Packages").exists()


def test_build_reuses_registered_export_at_its_sprite_path(project):
    store, context = project
    root = context["project_root"]
    path = "Assets/SmartUI/Sprites/button.png"
    with pytest.raises(ValueError, match="输出路径必须为"):
        store.export_assets(root, context["revision"], "sample", [export_item() | {"output_path": path.replace("button", "other")}])
    export = store.export_assets(root, context["revision"], "sample", [export_item() | {"output_path": path}])
    builder = UnityBuildStore(UnityStore(store), FakeCli())
    builder.configure(root, None, {"fonts": {}})
    define_image(builder, root, "button")
    asset = prepare(builder, root, ["button"], operation="plan")["request"]["assets"]["button"]
    assert asset["path"] == asset["output_path"] == path
    assert asset["expected"] == {"sha256": export["export"]["items"][0]["record"]["sha256"], "meta_sha256": None}
    (Path(root) / path).write_bytes(b"external modification")
    with pytest.raises(ValueError, match="SHA-256"):
        prepare(builder, root, ["button"], operation="plan")


def test_build_copies_source_from_a_nested_sprite_directory(project):
    store, context = project
    root = context["project_root"]
    path = "Assets/SmartUI/Sprites/Backgrounds/key.png"
    store.export_assets(root, context["revision"], "sample", [export_item() | {"output_path": path}])
    builder = UnityBuildStore(UnityStore(store), FakeCli())
    builder.configure(root, None, {"fonts": {}})
    define_image(builder, root, "button")
    asset = prepare(builder, root, ["button"], operation="plan")["request"]["assets"]["button"]
    assert asset["path"] == path
    assert asset["output_path"] == "Assets/SmartUI/Sprites/button.png"


def test_custom_directory_reuses_one_export_and_reserves_configured_external_paths(project):
    store, context = project
    root = context["project_root"]
    builder = UnityBuildStore(UnityStore(store))
    path = "Assets/Theme/Sprites/button.png"
    config = {"fonts": {}, "output_root": "Assets/Theme"}
    external = {"path": path, "guid": "a" * 32}
    builder.configure(root, None, config | {"external_sprites": {"other": external}})
    with pytest.raises(ProjectError, match="只读 Sprite"):
        store.export_assets(root, context["revision"], "sample", [export_item() | {"output_path": path}])
    assert not (Path(root) / path).exists()
    builder.configure(root, builder.context(root)["revision"], config)
    store.export_assets(root, context["revision"], "sample", [export_item() | {"output_path": path}])
    define_image(builder, root, "button")
    request = prepare(builder, root, ["button"], operation="plan")["request"]
    assert request["assets"]["button"]["path"] == request["assets"]["button"]["output_path"] == path
    builder.configure(root, builder.context(root)["revision"], config | {"external_sprites": {"other": external}})
    with pytest.raises(ProjectError, match="同一路径"):
        prepare(builder, root, ["button"], operation="plan")
    with pytest.raises(ProjectError, match="同一路径"):
        builder.configure(root, builder.context(root)["revision"], config | {"external_sprites": {
            "other": external, "button": external | {"path": path.replace("Theme", "THEME")}}})


@pytest.mark.parametrize("payload", [[], {"schema_version": 4.0}, {"schema_version": 3}])
def test_operation_rejects_invalid_request_shape_and_schema(builder_project, payload):
    root, _, builder, _ = builder_project
    define_image(builder, root, "button")
    prepared = prepare(builder, root, ["button"])
    Path(prepared["request_path"]).write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ProjectError, match="JSON 对象|schema_version"):
        builder.execute(root, prepared["request_id"])


def test_updates_public_button_states_and_recipe_together(builder_project):
    root, _, builder, _ = builder_project
    context, public, recipe = button_state_edit(builder, root)
    with pytest.raises(ProjectError, match="公开状态一致"):
        builder.define_recipe(root, context["revision"], "button", recipe)
    with pytest.raises(ProjectError, match="公开状态一致"):
        builder.unity.define_control(root, context["registry_revision"], "button", public)

    with catalog_validations() as validate:
        updated = builder.define_recipe(root, context["revision"], "button", recipe,
                                        definition=public, expected_registry_revision=context["registry_revision"])
    assert [call.args[0]["button"]["states"] for call in validate.call_args_list] == [{}, public["states"]]
    current = builder.context(root)
    assert updated["revision"] == current["revision"] != context["revision"]
    assert updated["registry_revision"] == current["registry_revision"] != context["registry_revision"]
    assert current["controls"]["button"]["button"]["states"] == {"pressed": "button"}
    assert builder.unity.context(root)["controls"]["button"]["definition"]["states"] == public["states"]


def test_combined_recipe_revision_conflicts_and_publication_failure_leave_both_records_intact(builder_project, monkeypatch):
    root, _, builder, _ = builder_project
    context, public, recipe = button_state_edit(builder, root)
    paths = [ProjectLayout(root).persistent(relative) for relative in (REGISTRY, CONSTRUCTION, DOCUMENT)]
    original = [path.read_bytes() for path in paths]
    with pytest.raises(ProjectError, match="Unity 登记 revision 冲突"):
        builder.define_recipe(root, context["revision"], "button", recipe, definition=public,
                              expected_registry_revision="stale")
    with pytest.raises(ProjectError, match="Unity 构建资料 revision 冲突"):
        builder.define_recipe(root, "stale", "button", recipe, definition=public,
                              expected_registry_revision=context["registry_revision"])
    with pytest.raises(ProjectError, match="仅同时提供公开控件 definition"):
        builder.define_recipe(root, context["revision"], "button", recipe,
                              expected_registry_revision=context["registry_revision"])

    replace = os.replace

    def fail_registry(source, destination):
        if destination == paths[0]:
            assert paths[1].read_bytes() != original[1]
            raise OSError("模拟联合编辑发布失败")
        return replace(source, destination)

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", fail_registry)
        with pytest.raises(ProjectError, match="模拟联合编辑发布失败"):
            builder.define_recipe(root, context["revision"], "button", recipe, definition=public,
                                  expected_registry_revision=context["registry_revision"])
    assert [path.read_bytes() for path in paths] == original


def test_applies_and_registers_verified_control_once(builder_project):
    root, _, builder, cli = builder_project
    define_image(builder, root, "button")
    prepared = prepare(builder, root, ["button"])

    def apply(_, path):
        validate.assert_called_once()
        write_result(path, prepared_result(path, ["created"]))

    cli.callback = apply
    with catalog_validations() as validate:
        result = builder.execute(root, prepared["request_id"])
    assert validate.call_count == 2
    assert result["status"] == "completed"
    record = builder.unity.context(root)["controls"]["button"]
    assert record["file_status"] == "file_checked"
    assert record["prefab"]["file"]["guid"] == BUTTON_GUID
    assert builder.reconcile(root, prepared["request_id"]) == result
    with pytest.raises(ProjectError, match="不可重复执行"):
        builder.execute(root, prepared["request_id"])
    assert len(cli.calls) == 1
    write_result(Path(prepared["request_path"]), {})
    with pytest.raises(ProjectError, match="摘要已改变"):
        builder.reconcile(root, prepared["request_id"])


def test_registration_publish_failure_can_reconcile_same_result(builder_project, monkeypatch):
    root, _, builder, cli = builder_project
    define_image(builder, root, "button")
    prepared = prepare(builder, root, ["button"])
    cli.callback = lambda _, path: write_result(path, prepared_result(path, ["created"]))
    replace = os.replace

    def fail_registration(source, destination):
        if destination == ProjectLayout(root).persistent(REGISTRY):
            raise OSError("模拟登记文件发布失败")
        return replace(source, destination)

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", fail_registration)
        with pytest.raises(ProjectError, match="模拟登记文件发布失败"):
            builder.execute(root, prepared["request_id"])
    operation = json.loads(Path(prepared["request_path"]).with_name("operation.json").read_bytes())
    assert operation["status"] == "reconcile_required"
    assert operation["result_sha256"] is None
    assert builder.unity.context(root)["controls"]["button"]["file_status"] == "not_registered"
    assert builder.reconcile(root, prepared["request_id"])["status"] == "completed"
    assert builder.unity.context(root)["controls"]["button"]["file_status"] == "file_checked"
    assert len(cli.calls) == 1


def test_timeout_blocks_new_request_and_reconciles_original_result(builder_project):
    root, _, builder, cli = builder_project
    define_image(builder, root, "button")
    prepared = prepare(builder, root, ["button"])

    def timeout(_, path):
        raise UnityCliError("模拟等待超时", indeterminate=True)

    cli.callback = timeout
    result = builder.execute(root, prepared["request_id"])
    assert result["status"] == "indeterminate"
    assert builder.reconcile(root, prepared["request_id"])["status"] == "indeterminate"
    with pytest.raises(ProjectError, match="尚未核对"):
        prepare(builder, root, ["button"])
    path = Path(prepared["request_path"])
    write_result(path, prepared_result(path, ["created"]))
    assert builder.reconcile(root, prepared["request_id"])["status"] == "completed"
    assert len(cli.calls) == 1


@pytest.mark.parametrize("change", ["result", "related_source", "related_recipe", "unrelated_source"])
def test_reconcile_checks_receipt_and_related_inputs_when_project_changes(builder_project, tmp_path, change):
    root, store, builder, cli = builder_project
    define_image(builder, root, "button")
    if change == "related_source":
        source = tmp_path / "alternate.png"
        provenance = {"kind": "imported", "description": "测试构建期间更新图像"}

        def replace_image(color):
            Image.new("RGB", (18, 12), color).save(source)
            store.register_image(root, store.context(root)["revision"], "alternate", "替换图像", str(source), provenance)

        replace_image("red")
        context = builder.context(root)
        recipe = context["construction"]["recipes"]["button"]
        recipe["nodes"][0]["asset_id"] = "alternate"
        builder.define_recipe(root, context["revision"], "button", recipe)
    prepared = prepare(builder, root, ["button"])

    def apply(_, path):
        result = prepared_result(path, ["created"])
        if change == "result":
            result["request_sha256"] = "0" * 64
        elif change == "related_source":
            replace_image("blue")
        elif change == "related_recipe":
            context = builder.context(root)
            recipe = context["construction"]["recipes"]["button"]
            recipe["nodes"][0].update(x=1, width=17)
            builder.define_recipe(root, context["revision"], "button", recipe)
        else:
            save(store, store.context(root), [image_node()])
        write_result(path, result)

    cli.callback = apply
    if change == "unrelated_source":
        result = builder.execute(root, prepared["request_id"])
        assert result["status"] == "completed"
        assert builder.unity.context(root)["controls"]["button"]["file_status"] == "file_checked"
        assert builder.reconcile(root, prepared["request_id"]) == result
        assert prepare(builder, root, ["button"])["status"] == "prepared"
        return

    reason = "身份或摘要不符" if change == "result" else "制作输入已改变"
    with pytest.raises(ProjectError, match=reason):
        builder.execute(root, prepared["request_id"])
    assert builder.context(root)["operations"][0]["status"] == "reconcile_required"
    assert builder.unity.context(root)["controls"]["button"]["file_status"] == "not_registered"
    with pytest.raises(ProjectError, match="尚未核对"):
        prepare(builder, root, ["button"])


@pytest.mark.parametrize("stage", ["before", "during"])
def test_unrelated_edits_do_not_block_dispatch_or_registration(builder_project, stage):
    root, store, builder, cli = builder_project
    define_image(builder, root, "button", parameter=True)
    define_image(builder, root, "other")
    prepared = prepare(builder, root, ["button"])

    def edit_unrelated_inputs():
        save(store, store.context(root), [image_node()])
        state = builder.context(root)
        recipe = state["construction"]["recipes"]["other"]
        recipe["nodes"][0].update(x=1, width=17)
        public = builder.unity.context(root)["controls"]["other"]["definition"]
        public["description"] = "独立的另一个控件"
        builder.define_recipe(root, state["revision"], "other", recipe, public, state["registry_revision"])
        catalog = builder.unity.context(root)
        button = catalog["controls"]["button"]["definition"]
        button["parameters"]["art"]["description"] = "按钮底图"
        builder.unity.define_control(root, catalog["revision"], "button", button)

    def apply(_, path):
        write_result(path, prepared_result(path, ["created"]))
        if stage == "during":
            edit_unrelated_inputs()

    if stage == "before":
        edit_unrelated_inputs()
    cli.callback = apply
    result = builder.execute(root, prepared["request_id"])
    assert result["status"] == "completed"
    assert builder.reconcile(root, prepared["request_id"]) == result
    catalog = builder.unity.context(root)["controls"]
    assert catalog["button"]["file_status"] == "file_checked"
    assert catalog["other"]["definition"]["description"] == "独立的另一个控件"
    assert catalog["button"]["definition"]["parameters"]["art"]["description"] == "按钮底图"
    assert builder.context(root)["controls"]["other"]["nodes"][0]["width"] == 17
    assert prepare(builder, root, ["other"], operation="plan")["status"] == "prepared"
    assert len(cli.calls) == 1


def test_stale_target_is_rejected_before_dispatch(builder_project):
    root, store, builder, cli = builder_project
    define_image(builder, root, "button")
    prepared = prepare(builder, root, ["button"], operation="plan")
    state = builder.context(root)
    recipe = state["construction"]["recipes"]["button"]
    recipe["nodes"][0].update(x=1, width=17)
    builder.define_recipe(root, state["revision"], "button", recipe)
    with pytest.raises(ProjectError, match="过期请求"):
        builder.execute(root, prepared["request_id"])
    assert cli.calls == []


def test_reconcile_checks_the_selected_page_bindings_and_can_resume(builder_project):
    root, store, builder, cli = builder_project
    define_image(builder, root, "button", event=True)
    cli.callback = lambda _, path: write_result(path, prepared_result(path, ["created"]))
    builder.execute(root, prepare(builder, root, ["button"])["request_id"])
    save(store, store.context(root), [control("start", "button", x=2, y=2, width=18, height=12)])

    def bind(key):
        builder.set_bindings(root, builder.context(root)["revision"], "screen", {"start": {"click": key}})

    bind("menu.start")
    prepared = prepare(builder, root, [], ["screen"], "plan")

    def plan(_, path):
        write_result(path, prepared_result(path, ["create"]))
        bind("menu.back")

    cli.callback = plan
    with pytest.raises(ProjectError, match="绑定"):
        builder.execute(root, prepared["request_id"])
    # The stale plan can still be reconciled, but did not touch the project.
    assert prepare(builder, root, ["button"])["status"] == "prepared"
    bind("menu.start")
    assert builder.reconcile(root, prepared["request_id"])["status"] == "completed"
    assert len(cli.calls) == 2


def test_completed_request_details_are_only_read_for_that_request(builder_project):
    root, _, builder, cli = builder_project
    define_image(builder, root, "button")
    completed = prepare(builder, root, ["button"], operation="plan")
    cli.callback = lambda _, path: write_result(path, prepared_result(path, ["create"]))
    assert builder.execute(root, completed["request_id"])["status"] == "completed"
    Path(completed["request_path"]).unlink()
    assert builder.context(root)["operations"][0]["status"] == "completed"
    assert prepare(builder, root, ["button"])["status"] == "prepared"
    with pytest.raises(ProjectError, match=completed["request_id"]):
        builder.reconcile(root, completed["request_id"])


@pytest.mark.parametrize("missing_details", [False, True])
def test_pending_request_blocks_build_and_reexport_of_its_sprite(project, missing_details):
    store, context = project
    root = context["project_root"]
    item = export_item() | {"output_path": "Assets/SmartUI/Sprites/button.png"}
    store.export_assets(root, context["revision"], "sample", [item])
    cli = FakeCli()
    builder = UnityBuildStore(UnityStore(store), cli)
    builder.configure(root, None, {"fonts": {}})
    define_image(builder, root, "button")
    request = prepare(builder, root, ["button"])
    assert builder.execute(root, request["request_id"])["status"] == "indeterminate"
    if missing_details:
        Path(request["request_path"]).unlink()
    with pytest.raises(ProjectError, match="尚未核对"):
        prepare(builder, root, ["button"])
    store.export_assets(root, store.context(root)["revision"], "sample", [item])
    updated = record_sample_run(store, store.context(root), "redrawn", "blue")
    with pytest.raises(ProjectError, match=request["request_id"]):
        store.export_assets(root, updated["revision"], "sample", [item])
    assert len(cli.calls) == 1


def test_invalid_operation_status_cannot_be_treated_as_completed(builder_project):
    root, _, builder, _ = builder_project
    define_image(builder, root, "button")
    request = prepare(builder, root, ["button"])
    path = Path(request["request_path"]).with_name("operation.json")
    record = json.loads(path.read_bytes())
    path.write_text(json.dumps(record | {"status": "unknown"}), encoding="utf-8")
    with pytest.raises(ProjectError, match=request["request_id"]):
        builder.prepare(root, record["construction_revision"], ["button"], [])


def test_catalog_preview_is_not_a_build_input_unless_used_by_a_node(builder_project, tmp_path):
    root, store, builder, _ = builder_project
    define_image(builder, root, "button")
    source = tmp_path / "preview.png"
    Image.new("RGB", (18, 12), "red").save(source)
    store.register_image(root, store.context(root)["revision"], "catalog-preview", "展示图", str(source),
                         {"kind": "imported", "description": "独立目录预览"})
    before = prepare(builder, root, ["button"], operation="plan")["request"]
    catalog = builder.unity.context(root)
    public = catalog["controls"]["button"]["definition"] | {"preview_asset_id": "catalog-preview"}
    builder.unity.define_control(root, catalog["revision"], "button", public)
    after = prepare(builder, root, ["button"], operation="plan")["request"]
    assert before["targets"] == after["targets"]
    assert set(after["assets"]) == {"button"}
    image = Path(store.context(root)["data"]["images"]["catalog-preview"]["path"])
    image.unlink()
    assert prepare(builder, root, ["button"])["status"] == "prepared"
    state = builder.context(root)
    recipe = state["construction"]["recipes"]["button"]
    recipe["nodes"][0]["asset_id"] = "catalog-preview"
    builder.define_recipe(root, state["revision"], "button", recipe)
    with pytest.raises(ValueError, match="catalog-preview"):
        prepare(builder, root, ["button"])


def test_prepare_checks_only_used_exports_and_reads_component_snapshots_once(builder_project, monkeypatch):
    from smartui_mcp import page_dependencies

    root, store, builder, _ = builder_project
    context = store.context(root)
    item = export_item() | {"asset_id": "poster", "state": "preview", "output_path": "Assets/UI/Art/poster.png"}
    store.export_assets(root, context["revision"], "sample", [item])
    define_image(builder, root, "button")
    catalog = builder.unity.context(root)
    definition = catalog["controls"]["button"]["definition"] | {
        "source_component_ids": ["sample"], "preview_asset_id": "poster",
    }
    builder.unity.define_control(root, catalog["revision"], "button", definition)
    run = context["data"]["components"]["sample"]["latest_run"]
    reads = {Path(run[field]): 0 for field in ("plan_path", "style_snapshot_path")}
    checked = []
    read_bytes, design_issue = Path.read_bytes, page_dependencies.asset_design_issue

    def read(path):
        if path in reads:
            reads[path] += 1
        return read_bytes(path)

    def check(state, asset):
        checked.append(asset["output_path"])
        return design_issue(state, asset)

    monkeypatch.setattr(Path, "read_bytes", read)
    monkeypatch.setattr(page_dependencies, "asset_design_issue", check)
    request = prepare(builder, root, ["button"], operation="plan")["request"]
    assert set(request["assets"]) == {"button"}
    assert checked == ["Assets/UI/Art/button.png"]
    assert all(count == 1 for count in reads.values())


def test_only_target_dependencies_are_checked_when_planning_and_registering(builder_project, monkeypatch):
    root, store, builder, cli = builder_project
    for key, guid in (("button", BUTTON_GUID), ("other", "b" * 32)):
        define_image(builder, root, key)
        path = f"Assets/SmartUI/Controls/{key}.prefab"
        (Path(root) / path).parent.mkdir(parents=True, exist_ok=True)
        write_prefab(Path(root), path, guid)
        builder.unity.register_prefab(root, builder.unity.context(root)["revision"], key, path, guid,
                                      {"background": 700})
    checked = []
    verify = unity.verify_prefab

    def track(directory, record):
        checked.append(record["path"])
        return verify(directory, record)

    monkeypatch.setattr(unity, "verify_prefab", track)
    request = prepare(builder, root, ["button"])
    cli.callback = lambda _, path: write_result(path, prepared_result(path, ["updated"]))
    assert builder.execute(root, request["request_id"])["status"] == "completed"
    assert not any(name.endswith("/other.prefab") for name in checked)
    save(store, store.context(root), [control("start", "button", x=2, y=2, width=18, height=12)])
    checked.clear()
    prefab = Path(root) / request["request"]["targets"][0]["path"]
    reads = {prefab: 0, prefab.with_suffix(".prefab.meta"): 0,
             ProjectLayout(root).persistent("unity/import-state/base/button.json"): 0}
    read_bytes = Path.read_bytes

    def read(path):
        if path in reads:
            reads[path] += 1
        return read_bytes(path)

    # 登记和基线各读一次，不能再为未选中的依赖计算目标文件预期状态。
    with patch.object(Path, "read_bytes", read):
        plan = prepare(builder, root, [], ["screen"], "plan")["request"]
    assert [(item["kind"], item["id"]) for item in plan["targets"]] == [("page", "screen")]
    assert all(count == 1 for count in reads.values()), reads
    assert checked == ["Assets/SmartUI/Controls/button.prefab"]
    builder.unity.context(root)
    assert any(name.endswith("/other.prefab") for name in checked)


def test_shared_control_is_signed_once_but_pages_still_require_its_current_baseline(builder_project):
    root, store, builder, cli = builder_project
    define_image(builder, root, "button")
    built = prepare(builder, root, ["button"])
    cli.callback = lambda _, path: write_result(path, prepared_result(path, ["created"]))
    assert builder.execute(root, built["request_id"])["status"] == "completed"
    pages = ["button", "screen"]
    for key in pages:
        save(store, store.context(root), [control("start", "button", x=2, y=2, width=18, height=12)], layout_id=key)

    with patch.object(unity_builds, "_direct_sha256", wraps=unity_builds._direct_sha256) as sign:
        report = check_delivery(builder, root, ["button"], pages)
    assert [(call.args[0]["kind"], call.args[0]["id"]) for call in sign.call_args_list] == [
        ("base", "button"), ("page", "button"), ("page", "screen")]
    assert all(report["pages"][key]["unity_status"] == "ready_to_plan" for key in pages)

    # 同名控件本身可以重新构建，但每个依赖它的页面都必须单独报告基线不一致。
    baseline = ProjectLayout(root).persistent("unity/import-state/base/button.json")
    data = json.loads(baseline.read_bytes()) | {"guid": "d" * 32}
    baseline.write_text(json.dumps(data), encoding="utf-8")
    report = check_delivery(builder, root, ["button"], pages)
    assert report["controls"]["button"]["unity_status"] == "ready_to_plan"
    for page in report["pages"].values():
        assert page["unity_status"] == "blocked"
        assert any("构建基线不一致" in issue["message"] for issue in page["unity_issues"])


@pytest.mark.parametrize(("tamper_middle", "edit_project"), [(False, True), (True, True), (True, False)])
def test_reconcile_checks_unselected_dependency_after_selected_ancestor_is_written(
        builder_project, tamper_middle, edit_project):
    root, store, builder, cli = builder_project
    define_image(builder, root, "button")
    variants = {"middle": ("b" * 32, BUTTON_GUID), "outer": ("c" * 32, "b" * 32)}
    for control_id, base_id in (("middle", "button"), ("outer", "middle")):
        context = builder.context(root)
        builder.define_recipe(root, context["revision"], control_id, {"kind": "variant", "overrides": []},
                              definition=definition(base_control_id=base_id),
                              expected_registry_revision=context["registry_revision"])

    def write_targets(path, statuses):
        result = prepared_result(path, statuses)
        for item in result["targets"]:
            guid, base_guid = variants.get(item["id"], (BUTTON_GUID, None))
            write_prefab(Path(root), item["path"], guid, name=item["status"], nested_guid=base_guid)
            output = Path(root) / item["path"]
            item.update(guid=guid, sha256=_sha(output.read_bytes()),
                        meta_sha256=_sha(output.with_suffix(".prefab.meta").read_bytes()))
            if base_guid is not None:
                item.update(slot_bindings={}, source_guids=[base_guid])
                baseline = ProjectLayout(root).persistent("unity/import-state/variant") / (item["id"] + ".json")
                baseline.write_text(json.dumps(json.loads(baseline.read_bytes()) | {"guid": guid}), encoding="utf-8")
        write_result(path, result)

    middle = prepare(builder, root, ["button", "middle"])
    cli.callback = lambda _, path: write_targets(path, ["created", "created"])
    assert builder.execute(root, middle["request_id"])["status"] == "completed"
    repeat = prepare(builder, root, ["button", "middle"], operation="plan")
    for first, second in zip(middle["request"]["targets"], repeat["request"]["targets"], strict=True):
        assert first["direct_sha256"] == second["direct_sha256"]
        assert first["dependency_sha256"] == second["dependency_sha256"]

    context = builder.context(root)
    recipe = context["construction"]["recipes"]["button"]
    recipe["nodes"][0].update(x=1, width=17)
    builder.define_recipe(root, context["revision"], "button", recipe)

    def apply(_, path):
        write_targets(path, ["updated", "created"])
        if tamper_middle:
            middle_path = middle["request"]["targets"][1]["path"]
            write_prefab(Path(root), middle_path, variants["middle"][0], name="Unrelated edit", nested_guid=BUTTON_GUID)
        if edit_project:
            save(store, store.context(root), [image_node()])

    cli.callback = apply
    batch = prepare(builder, root, ["button", "outer"])
    if tamper_middle:
        with pytest.raises(ProjectError, match="middle.*sha256"):
            builder.execute(root, batch["request_id"])
        return

    assert builder.execute(root, batch["request_id"])["status"] == "completed"
    assert all(item["file_status"] == "file_checked" for item in builder.unity.context(root)["controls"].values())


def test_partial_result_registers_only_successful_targets_and_is_idempotent(builder_project):
    root, _, builder, cli = builder_project
    define_image(builder, root, "button")
    define_image(builder, root, "other")
    prepared = prepare(builder, root, ["button", "other"])
    cli.callback = lambda _, path: write_result(path, prepared_result(path, ["created", "failed"], overall="failed"))
    result = builder.execute(root, prepared["request_id"])
    assert result["status"] == "failed"
    controls = builder.unity.context(root)["controls"]
    assert controls["button"]["file_status"] == "file_checked"
    assert controls["other"]["file_status"] == "not_registered"
    assert builder.reconcile(root, prepared["request_id"]) == result


def test_duplicate_guid_in_build_results_prevents_registration(builder_project):
    root, _, builder, cli = builder_project
    define_image(builder, root, "button")
    define_image(builder, root, "other")
    prepared = prepare(builder, root, ["button", "other"])
    cli.callback = lambda _, path: write_result(path, prepared_result(path, ["created", "created"]))
    with pytest.raises(ProjectError, match="路径或 GUID 已由控件 button 登记"):
        builder.execute(root, prepared["request_id"])
    assert builder.context(root)["operations"][0]["status"] == "reconcile_required"
    assert all(item["file_status"] == "not_registered" for item in builder.unity.context(root)["controls"].values())


def test_control_and_page_requests_must_be_prepared_separately(builder_project):
    root, _, builder, cli = builder_project
    with pytest.raises(ProjectError, match="分开准备控件和页面"):
        prepare(builder, root, ["button"], ["screen"])
    assert cli.calls == []
    assert builder.context(root)["operations"] == []


@pytest.mark.parametrize("identifiers, reason", [
    (["Root"], "保留 ID root"),
    (["Layer", "layer"], "layer 重复"),
])
def test_prepare_rejects_node_ids_reserved_or_duplicated_in_unity(builder_project, identifiers, reason):
    root, store, builder, cli = builder_project
    save(store, store.context(root), [image_node(identifier, x=2 + index * 18, y=2)
                                      for index, identifier in enumerate(identifiers)])

    with pytest.raises(ProjectError, match=reason):
        prepare(builder, root, [], ["screen"], "plan")

    assert cli.calls == []
    assert builder.context(root)["operations"] == []


def test_required_business_binding_checked_before_page_request(builder_project):
    root, store, builder, cli = builder_project
    define_image(builder, root, "button", event=True)
    save(store, store.context(root), [control("start", "button", x=2, y=2, width=18, height=12)])
    with pytest.raises(ProjectError, match="screen/start/click 缺少必需业务绑定"):
        prepare(builder, root, [], ["screen"], "plan")
    revision = builder.context(root)["revision"]
    with catalog_validations() as validate:
        bindings = builder.set_bindings(root, revision, "screen", {"start": {"click": "menu.start"}})
    validate.assert_called_once()
    assert bindings["construction"]["bindings"]["screen"]["start"]["click"] == "menu.start"
    assert cli.calls == []


def test_target_dependency_signature_does_not_include_an_unrelated_target(builder_project):
    root, _, builder, _ = builder_project
    define_image(builder, root, "button")
    define_image(builder, root, "other")
    alone = prepare(builder, root, ["button"], operation="plan")["request"]["targets"][0]
    combined = prepare(builder, root, ["button", "other"], operation="plan")["request"]["targets"][0]
    assert combined == alone


def test_external_prefab_needs_no_build_baseline_and_only_affects_its_own_page(builder_project):
    root, store, builder, _ = builder_project
    drawing = {"kind": "external", "width": 18, "height": 12, "nodes": [image_node("bg", x=0, y=0)],
               "slots": {}, "button": None}
    saved = builder.define_recipe(root, builder.context(root)["revision"], "button", drawing, definition())
    write_prefab(Path(root), BUTTON_PATH, BUTTON_GUID)
    builder.unity.register_prefab(root, saved["registry_revision"], "button", BUTTON_PATH, BUTTON_GUID, {})
    save(store, store.context(root), [control("start", "button", x=2, y=2, width=18, height=12)])
    save(store, store.context(root), [image_node()], layout_id="plain")

    alone = prepare(builder, root, [], ["plain"], "plan")["request"]
    both = prepare(builder, root, [], ["screen", "plain"], "plan")["request"]
    assert alone["controls"] == {}
    assert both["controls"]["button"]["path"] == BUTTON_PATH
    assert [(target["kind"], target["id"]) for target in both["targets"]] == [("page", "screen"), ("page", "plain")]
    assert both["targets"][1] == alone["targets"][0]


def test_explicit_asset_parameter_is_collected_and_pixel_change_only_affects_dependency(builder_project, tmp_path):
    root, store, builder, cli = builder_project
    define_image(builder, root, "button", parameter=True)
    cli.callback = lambda _, path: write_result(path, prepared_result(path, ["created"]))
    prepared = prepare(builder, root, ["button"])
    assert builder.execute(root, prepared["request_id"])["status"] == "completed"

    source = tmp_path / "alternate.png"
    provenance = {"kind": "imported", "description": "测试替换图像"}

    def replace_image(color):
        original = store.get_image(root, "button")["image"]
        with Image.new("RGB", (original["width"], original["height"]), color) as image:
            image.save(source)
        store.register_image(root, store.context(root)["revision"], "alternate", "替换图像", str(source),
                             provenance, geometry=original["geometry"])

    replace_image("red")
    save(store, store.context(root), [
        control("start", "button", x=2, y=2, width=18, height=12, parameters={"art": "alternate"}),
    ])
    first = prepare(builder, root, [], ["screen"], "plan")["request"]
    assert "alternate" in first["assets"]
    assert first["controls"]["button"]["sha256"]
    assert first["controls"]["button"]["meta_sha256"]
    replace_image("blue")
    second = prepare(builder, root, [], ["screen"], "plan")["request"]
    assert first["assets"]["alternate"]["sha256"] != second["assets"]["alternate"]["sha256"]
    assert first["targets"][0]["direct_sha256"] == second["targets"][0]["direct_sha256"]
    assert first["targets"][0]["dependency_sha256"] != second["targets"][0]["dependency_sha256"]


def test_control_build_uses_root_padding_and_local_adaptation_without_extra_parent(builder_project, usage):
    root, store, builder, _ = builder_project
    context = store.context(root)
    spec = context["data"]["components"]["sample"]["spec"]
    shared = store.define_component(root, context["revision"], "shared", "布局约定", spec | {"usage": usage})
    settings = {"anchor_min": [0, 0], "anchor_max": [1, 1], "pivot": [0.25, 1]}
    recipe = {"kind": "base", "width": 44, "height": 34, "button": None, "slots": {},
              "root_layout": {"direction": "row", "align": "center", "gap": 2}, "component_id": "shared",
              "nodes": [{"kind": "image", "id": "icon", "asset_id": "button", "width": 8, "height": 12},
                        {"kind": "group", "id": "frame", "layout": {"direction": "absolute"},
                         "width": "fill", "height": "fill", "children": [image_node("bg", x=1, y=2)]}],
              "unity_adaptation": {"icon": settings | {"annotate": True}, "bg": {"pivot": [0, 0]}}}
    current = builder.define_recipe(root, builder.context(root)["revision"], "button", recipe, definition=definition())
    current = builder.define_recipe(root, current["revision"], "alt", {"kind": "variant", "overrides": []},
                                    definition=definition(base_control_id="button"),
                                    expected_registry_revision=current["registry_revision"])
    wrapper = {"kind": "base", "width": 48, "height": 38, "button": None, "slots": {},
               "root_layout": {"direction": "overlay", "padding": 2}, "nodes": [control("inner", "alt")],
               "unity_adaptation": {"inner": {"pivot": [1, 1]}}}
    current = builder.define_recipe(root, current["revision"], "wrapper", wrapper,
                                    definition=definition(dependencies=["alt"]),
                                    expected_registry_revision=current["registry_revision"])

    def targets():
        return prepare(builder, root, ["button", "alt", "wrapper"], operation="plan")["request"]["targets"]

    before = targets()
    base, variant, parent = before
    assert base["nodes"] == [
        image_node("icon", x=5, y=10, width=8, parent_id=None, **settings),
        {"id": "frame", "kind": "group", "parent_id": None, "x": 15, "y": 4, "width": 20, "height": 24},
        image_node("bg", x=1, y=2, parent_id="frame", pivot=[0, 0]),
    ]
    assert variant["nodes"] == [] and variant["base_control_id"] == "button"
    assert parent["nodes"] == [control("inner", "alt", x=2, y=2, parent_id=None, pivot=[1, 1])]

    usage["pivot"]["x"] = 0.75
    store.define_component(root, shared["revision"], "shared", "布局约定", spec | {"usage": usage})
    changed_usage = targets()
    for first, second in zip(before, changed_usage, strict=True):
        assert first["direct_sha256"] == second["direct_sha256"]
        assert first["dependency_sha256"] != second["dependency_sha256"]
    recipe["unity_adaptation"]["icon"]["pivot"] = [0.5, 0.5]
    builder.define_recipe(root, current["revision"], "button", recipe)
    changed_adaptation = targets()
    for old, new in zip(changed_usage, changed_adaptation, strict=True):
        assert (old["direct_sha256"] != new["direct_sha256"]) == (old["id"] == "button")
        assert old["dependency_sha256"] != new["dependency_sha256"]


def test_generated_dependency_must_apply_current_recipe_before_page_prepare(builder_project):
    root, store, builder, cli = builder_project
    define_image(builder, root, "button")
    cli.callback = lambda _, path: write_result(path, prepared_result(path, ["created"]))
    control_build = prepare(builder, root, ["button"])
    assert builder.execute(root, control_build["request_id"])["status"] == "completed"
    adaptation = {"anchor_min": [0, 0], "anchor_max": [1, 1], "pivot": [0.5, 0.5]}
    save(store, store.context(root), [control("start", "button", x=2, y=2, width=18, height=12)],
         unity_adaptation={"start": adaptation})
    store.update_ui_settings(root, store.context(root)["revision"], {"reference_size": {"width": 64, "height": 48}})
    revision = builder.context(root)["revision"]
    with expect_single_catalog_read(root):
        planned = builder.prepare(root, revision, [], ["screen"], "plan")
    assert planned["reference_size_checks"]["screen"]["status"] == "match"
    page_before = planned["request"]["targets"][0]
    assert page_before["path"] == "Assets/SmartUI/Pages/screen.prefab"
    assert page_before["background"] == store.context(root)["data"]["layouts"]["screen"]["definition"]["background"]
    assert {key: page_before["nodes"][0][key] for key in adaptation} == adaptation

    construction = builder.context(root)
    recipe = construction["construction"]["recipes"]["button"]
    recipe["nodes"][0].update(x=1, width=17)
    with catalog_validations() as validate:
        builder.define_recipe(root, construction["revision"], "button", recipe)
    validate.assert_called_once()
    with pytest.raises(ProjectError, match="请先构建依赖控件 button.*构建基线不一致"):
        prepare(builder, root, [], ["screen"], "plan")

    cli.callback = lambda _, path: write_result(path, prepared_result(path, ["updated"]))
    control_update = prepare(builder, root, ["button"])
    assert builder.execute(root, control_update["request_id"])["status"] == "completed"
    page_after = prepare(builder, root, [], ["screen"], "plan")["request"]["targets"][0]
    assert page_before["direct_sha256"] == page_after["direct_sha256"]
    assert page_before["dependency_sha256"] != page_after["dependency_sha256"]


@pytest.mark.parametrize(("problem", "reason"), [
    ("missing_slot", "实例 confirm 槽位与请求不一致"),
    ("shared_scope", "与另一实例 confirm 共用容器 fileID"),
    ("missing_scope", "缺失的对象 fileID 999"),
    ("zero_scope", "非零有符号 64 位整数"),
    ("wrong_source", "来源 GUID、fileID 或控件 ID 与登记不一致"),
    (None, None),
])
def test_page_result_validates_each_nested_instance_scope(builder_project, problem, reason):
    root, store, builder, cli = builder_project
    define_image(builder, root, "button")
    built = prepare(builder, root, ["button"])
    cli.callback = lambda _, path: write_result(path, prepared_result(path, ["created"]))
    assert builder.execute(root, built["request_id"])["status"] == "completed"
    save(store, store.context(root), [
        control("confirm", "button", x=2, y=2, width=18, height=12),
        control("cancel", "button", x=24, y=2, width=18, height=12),
    ])
    prepared = prepare(builder, root, [], ["screen"])

    def create_page(_, request_path):
        request_bytes = request_path.read_bytes()
        request = json.loads(request_bytes)
        target = request["targets"][0]
        output = Path(root) / target["path"]
        output.parent.mkdir(parents=True)
        page_guid = "b" * 32
        write_prefab(Path(root), target["path"], page_guid, nested_guid=BUTTON_GUID)
        with output.open("a", encoding="utf-8") as stream:
            for file_id in (701, 702):
                stream.write(f"--- !u!224 &{file_id}\nRectTransform:\n  m_GameObject: {{fileID: 0}}\n")
        source = {"control_id": "button", "guid": BUTTON_GUID, "file_id": 700}
        instances = {
            "confirm": {"background": {**source, "scope_file_id": 701}},
            "cancel": {"background": {**source, "scope_file_id": 702}},
        }
        if problem == "missing_slot":
            instances["confirm"].clear()
        elif problem in ("shared_scope", "missing_scope", "zero_scope"):
            instances["cancel"]["background"]["scope_file_id"] = {"shared_scope": 701, "missing_scope": 999, "zero_scope": 0}[problem]
        elif problem == "wrong_source":
            instances["cancel"]["background"]["file_id"] = 702
        write_result(request_path, {
            "schema_version": 4, "request_id": request["request_id"], "request_sha256": _sha(request_bytes),
            "status": "success", "targets": [{
                "kind": "page", "id": target["id"], "path": target["path"], "status": "created",
                "guid": page_guid, "sha256": _sha(output.read_bytes()),
                "meta_sha256": _sha(output.with_suffix(".prefab.meta").read_bytes()),
                "slot_bindings": {}, "source_guids": [BUTTON_GUID], "instances": instances,
            }],
        })

    cli.callback = create_page
    if reason is None:
        result = builder.execute(root, prepared["request_id"])
        assert result["status"] == "completed"
        assert result["result"]["targets"][0]["slot_bindings"] == {}
    else:
        with pytest.raises(ProjectError, match=reason):
            builder.execute(root, prepared["request_id"])
        statuses = {item["request_id"]: item["status"] for item in builder.context(root)["operations"]}
        assert statuses[prepared["request_id"]] == "reconcile_required"


@pytest.fixture
def measured_caption(typography_project, label):
    store, context = typography_project
    root = context["project_root"]
    builder = UnityBuildStore(UnityStore(store), FakeCli())
    configured = builder.configure(root, None, {"fonts": {}})
    del label["x"], label["y"]
    caption = {"slot_id": "title", "property": "text", "value_type": "string", "required": False, "description": ""}
    recipe = {"kind": "base", "width": 96, "height": 34, "button": None, "root_layout": {"direction": "row"},
              "nodes": [label | {"width": "content", "wrap": False, "text": "A"},
                        {"id": "bar", "kind": "image", "width": "fill", "height": 12, "asset_id": "button"}],
              "slots": {"title": {"node_id": "label", "component": "text"}}}
    builder.define_recipe(root, configured["revision"], "action", recipe,
                          definition(slots={"title": slot("text")}, parameters={"caption": caption}))
    return root, store, builder


def test_static_page_rejects_overrides_that_need_a_new_content_measurement(measured_caption):
    root, store, builder = measured_caption
    node = control("buy", "action", x=2, y=2, width=96, parameters={"caption": "AAA"})
    page = save(store, store.context(root), [node], width=100)
    with pytest.raises(ProjectError, match="buy.*label.*text.*重排"):
        prepare(builder, root, [], ["screen"], "plan")
    save(store, page, [node | {"parameters": {"caption": "A"}}], width=100)
    with pytest.raises(ProjectError, match="请先构建或核对依赖控件 action"):
        prepare(builder, root, [], ["screen"], "plan")


@pytest.mark.parametrize("reverse", [False, True])
def test_variant_checks_text_and_style_overrides_independently(measured_caption, reverse):
    root, _, builder = measured_caption
    changes = [{"node_id": "label", "property": "text", "value": "AAA"},
               {"node_id": "label", "property": "text_style_id", "value": "button-label"}]
    if reverse:
        changes.reverse()
    builder.define_recipe(root, builder.context(root)["revision"], "long", {"kind": "variant", "overrides": changes},
                          definition(base_control_id="action"), builder.unity.context(root)["revision"])
    with pytest.raises(ProjectError, match="变体 long.*label.*text.*重排"):
        prepare(builder, root, ["action", "long"], operation="plan")


@pytest.mark.parametrize("path", ["Assets", "../Assets/UI", "Assets/../other", "Assets//Other", "Assets/C:/art",
                                  "Assets/Art.", "Assets/Art ", "Packages/New", "Assets\\Other"])
def test_invalid_output_root_cannot_replace_build_configuration(exported_project, path):
    store, context = exported_project
    builder = UnityBuildStore(UnityStore(store))
    with pytest.raises((ValueError, ProjectError), match="output_root"):
        builder.configure(context["project_root"], None, {"fonts": {}, "output_root": path})
    assert builder.context(context["project_root"])["revision"] is None


def test_custom_root_and_read_only_sprite_share_one_file_and_recheck_identity(exported_project):
    store, context = exported_project
    root = context["project_root"]
    builder = UnityBuildStore(UnityStore(store))
    sprite = "Assets/UI/Art/button.png"
    meta = Path(root) / (sprite + ".meta")
    meta.write_text("guid: " + "a" * 32, encoding="utf-8")
    cfg = {"fonts": {}, "output_root": "Assets/Theme", "external_sprites": {
        "button": {"path": sprite, "guid": "a" * 32}}}
    builder.configure(root, None, cfg)
    define_image(builder, root, "button")
    save(store, context, [image_node(tint={"color": "#AABBCC", "opacity": 0.6})])
    control_request = prepare(builder, root, ["button"], [], "plan")["request"]
    prepared = prepare(builder, root, [], ["screen"], "plan")
    request = prepared["request"]
    assert request["output_root"] == "Assets/Theme"
    assert control_request["targets"][0]["path"] == "Assets/Theme/Controls/button.prefab"
    assert request["targets"][0]["path"] == "Assets/Theme/Pages/screen.prefab"
    assert request["targets"][-1]["nodes"][0]["tint"] == {"color": "#AABBCC", "opacity": 0.6}
    file = request["assets"]["button"]
    assert file["external_path"] == sprite and file["output_path"] is None
    assert file["external_guid"] == "a" * 32 and file["external_meta_sha256"] == _sha(meta.read_bytes())
    meta.write_text("guid: " + "b" * 32, encoding="utf-8")
    with pytest.raises(ProjectError, match="GUID"):
        builder.execute(root, prepared["request_id"])
    other = Path(root) / "Assets/Other.png"
    other.write_bytes(b"changed")
    cfg["external_sprites"]["button"]["path"] = "Assets/Other.png"
    builder.configure(root, builder.context(root)["revision"], cfg)
    with pytest.raises(ProjectError, match="原图"):
        prepare(builder, root, ["button"])
    assert not (Path(root) / "Assets/Theme").exists()


@pytest.mark.parametrize("effect,settings", [("stroke", {"width": 2}),
                                             ("shadow", {"offset_x": 0, "offset_y": 1, "blur": 1})])
def test_text_effects_require_confirmation_for_current_style_and_material(
        exported_project, typography_spec, label, effect, settings):
    store, context = exported_project
    root = context["project_root"]
    typography_spec["styles"]["button-label"][effect] = dict(settings, color="#102030", opacity=1)
    context = store.update_typography(root, context["revision"], typography_spec)
    save(store, context, [label | {"text": "A", "wrap": False}])
    mapping = {"font_asset_path": "Assets/Fonts/font.asset", "font_asset_guid": "f" * 32,
               "material_path": "Assets/Fonts/text.mat", "material_guid": "a" * 32}
    for key in ("material", "font_asset"):
        path = Path(root) / mapping[key + "_path"]
        path.write_bytes(b"sample")
        Path(str(path) + ".meta").write_text("guid: " + mapping[key + "_guid"], encoding="utf-8")
    config = {"fonts": {"button-label": mapping}}
    builder = UnityBuildStore(UnityStore(store))
    builder.configure(root, None, config)
    def confirm():
        issues = check_delivery(builder, root, [], ["screen"])["pages"]["screen"]["unity_issues"]
        issue = next(i for i in issues if i["code"] == "font_effects")
        assert issue["effects"] == [effect]
        mapping["effects_sha256"] = issue["expected_effects_sha256"]
        builder.configure(root, builder.context(root)["revision"], config)
    confirm()
    request = prepare(builder, root, [], ["screen"], "plan")["request"]
    assert request["fonts"]["button-label"]["effects"] == [effect]
    (Path(root) / mapping["material_path"]).write_bytes(b"modified")
    with pytest.raises(ProjectError, match="材质"):
        prepare(builder, root, [], ["screen"], "plan")
    confirm()
    typography_spec["size_scale"]["standard"] += 1
    store.update_typography(root, store.context(root)["revision"], typography_spec)
    with pytest.raises(ProjectError, match="材质"):
        prepare(builder, root, [], ["screen"], "plan")


def test_font_asset_bytes_affect_control_direct_signature_without_rewriting_page(typography_project, label):
    store, context = typography_project
    root = context["project_root"]
    cli = FakeCli()
    builder = UnityBuildStore(UnityStore(store), cli)
    font_path, material_path = "Assets/Fonts/TMP.asset", "Assets/Fonts/TMP.mat"
    for path, guid in ((font_path, "f" * 32), (material_path, "a" * 32)):
        (Path(root) / path).write_bytes(b"synthetic")
        (Path(root) / (path + ".meta")).write_text(f"guid: {guid}\n", encoding="utf-8")
    builder.configure(root, None, {"fonts": {"button-label": {
        "font_asset_path": font_path, "font_asset_guid": "f" * 32,
        "material_path": material_path, "material_guid": "a" * 32,
    }}})
    builder.unity.define_control(root, None, "button", definition(slots={"label": slot("text")}))
    builder.define_recipe(root, builder.context(root)["revision"], "button", {
        "kind": "base", "width": 44, "height": 34, "button": None,
        "nodes": [{**label, "x": 0, "width": 44, "wrap": False, "text": "A"}],
        "slots": {"label": {"node_id": "label", "component": "text"}},
    })
    first = prepare(builder, root, ["button"])
    cli.callback = lambda _, path: write_result(path, prepared_result(path, ["created"]))
    assert builder.execute(root, first["request_id"])["status"] == "completed"
    save(store, store.context(root), [control("start", "button", x=2, y=2)])
    page_before = prepare(builder, root, [], ["screen"], "plan")["request"]["targets"][0]

    (Path(root) / font_path).write_bytes(b"new synthetic metrics")
    second = prepare(builder, root, ["button"])
    assert first["request"]["targets"][0]["direct_sha256"] != second["request"]["targets"][0]["direct_sha256"]
    with pytest.raises(ProjectError, match="请先构建依赖控件 button"):
        prepare(builder, root, [], ["screen"], "plan")
    cli.callback = lambda _, path: write_result(path, prepared_result(path, ["updated"]))
    assert builder.execute(root, second["request_id"])["status"] == "completed"
    page_after = prepare(builder, root, [], ["screen"], "plan")["request"]["targets"][0]
    assert page_before["direct_sha256"] == page_after["direct_sha256"]
    assert page_before["dependency_sha256"] != page_after["dependency_sha256"]


@pytest.mark.parametrize("operation", ["plan", "verify"])
def test_readonly_timeout_never_blocks_another_build(builder_project, operation):
    root, _, builder, cli = builder_project
    define_image(builder, root, "button")
    prepared = prepare(builder, root, ["button"], operation=operation)

    def timeout(_, path):
        raise UnityCliError("timeout", indeterminate=True)

    cli.callback = timeout
    assert builder.execute(root, prepared["request_id"])["status"] == "failed"
    assert prepare(builder, root, ["button"])["status"] == "prepared"


def test_close_interrupted_apply_checks_files_baselines_and_pending_without_replay(builder_project):
    root, _, builder, cli = builder_project
    define_image(builder, root, "button")
    prepared = prepare(builder, root, ["button"])
    key = prepared["request_id"]
    assert builder.execute(root, key)["status"] == "indeterminate"
    assert not builder.recover(root, key)["closed"]
    target = prepared["request"]["targets"][0]
    baseline = Path(root) / f"smart-ui/unity/import-state/{target['kind']}/{target['id']}.json"
    for path in (Path(root) / target["path"], Path(root) / (target["path"] + ".meta"),
                 baseline, Path(str(baseline) + ".pending")):
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(b"partial")
        assert builder.recover(root, key)["differences"][0]["path"] == path.relative_to(root).as_posix()
        with pytest.raises(ProjectError, match="不能关闭"):
            builder.recover(root, key, confirm_stopped=True)
        path.unlink()
    assert builder.recover(root, key, confirm_stopped=True)["closed"]
    assert Path(prepared["request_path"]).with_name("apply.claim").exists()
    assert builder.reconcile(root, key)["status"] == "failed"
    assert prepare(builder, root, ["button"])["status"] == "prepared"
    assert len(cli.calls) == 1


def test_failed_unwritten_apply_records_only_receipt_without_rechecking_changed_inputs(builder_project, monkeypatch):
    root, _, builder, cli = builder_project
    define_image(builder, root, "button")
    prepared = prepare(builder, root, ["button"])
    check = builder._current_inputs

    def before_only(*args, executed):
        assert not executed, "A completely rolled-back build has nothing to register"
        return check(*args, executed=False)

    monkeypatch.setattr(builder, "_current_inputs", before_only)
    cli.callback = lambda _, path: write_result(path, prepared_result(path, ["failed"], overall="failed"))
    assert builder.execute(root, prepared["request_id"])["status"] == "failed"
    assert prepare(builder, root, ["button"])["status"] == "prepared"


def test_failed_receipt_cannot_hide_leftover_changes(builder_project):
    root, _, builder, cli = builder_project
    define_image(builder, root, "button")
    prepared = prepare(builder, root, ["button"])

    def failed(_, path):
        target = Path(root) / prepared["request"]["targets"][0]["path"]
        target.parent.mkdir(exist_ok=True, parents=True)
        target.write_bytes(b"not restored")
        write_result(path, prepared_result(path, ["rolled_back"], overall="failed"))

    cli.callback = failed
    with pytest.raises(ProjectError, match="产物与请求前不一致"):
        builder.execute(root, prepared["request_id"])
    with pytest.raises(ProjectError, match="不能关闭"):
        builder.recover(root, prepared["request_id"], confirm_stopped=True)
