"""验证正式页面、控件登记和制作定义在同一次编辑中保持一致。"""

import json
import os
from pathlib import Path
from unittest.mock import Mock

import pytest

from smartui_mcp import control_editing, image_assets, page_layouts
from smartui_mcp.control_editing import ControlEditor
from smartui_mcp.layout import ProjectLayout
from smartui_mcp.page_layouts import resolve_definition
from smartui_mcp.projects import ProjectError, _sha, spec_sha256
from smartui_mcp.unity import DOCUMENT, REGISTRY, UnityStore
from smartui_mcp.unity_builds import CONSTRUCTION, UnityBuildStore
from test_compositions import text_node
from test_page_layouts import exported_project, image_node, label, project_font, save, typography_project, typography_spec
from test_review_workflow import project, record_sample_run
from test_unity import persistent_files
from test_unity_builds import FakeCli, define_image, expect_single_catalog_read
from test_unity_recipes import definition, slot


def _group(key, x=1, asset="button"):
    return {"id": key, "kind": "group", "x": x, "y": 1, "width": 18, "height": 12,
            "layout": {"direction": "absolute"},
            "children": [image_node(f"{key}.art", x=0, y=0, asset_id=asset)]}


def _target(key, page="screen"):
    return {"layout_id": page, "node_id": key}


def _versions(editor, root):
    current = editor.builder.context(root)
    return {"project_root": root, "expected_revision": current["source_revision"],
            "expected_registry_revision": current["registry_revision"],
            "expected_construction_revision": current["revision"]}


def _extract(editor, root, **changes):
    fields = {**_versions(editor, root), **_target("first"), "control_id": "tile",
              "parameters": {"image": "first.art.asset_id"}, **changes}
    return editor.extract(**fields)


@pytest.fixture
def screen(exported_project):
    store, context = exported_project
    saved = save(store, context, [_group("first"), _group("second", 21)],
                 checks={"allow_overlap": [["first", "second"]]},
                 unity_adaptation={"first": {"pivot": [0, 1]}, "first.art": {"annotate": False},
                                   "second.art": {"annotate": False}})
    return ControlEditor(UnityBuildStore(UnityStore(store), FakeCli())), saved["project_root"]


def test_plan_does_not_publish_and_apply_reopens_with_one_consistent_batch(screen, monkeypatch):
    editor, root = screen
    original = persistent_files(Path(root))
    versions = _versions(editor, root)
    published = []
    publish = editor.projects._publish_batch

    def record(layout, files, **options):
        assert (layout.root / ".smartui/project.lock").is_file()
        published.append(set(files))
        publish(layout, files, **options)

    monkeypatch.setattr(editor.projects, "_publish_batch", record)
    options = {"name": "图像组", "description": "可替换图像"}
    plan = _extract(editor, root, **options)
    assert plan["operation"] == "plan" and not published
    assert plan["revision"] == versions["expected_revision"]
    assert plan["registry_revision"] is plan["construction_revision"] is None
    assert persistent_files(Path(root)) == original
    created = _extract(editor, root, **options, operation="apply")
    layout = ProjectLayout(root)
    assert len(published) == 1
    assert {layout.persistent(path) for path in (DOCUMENT, REGISTRY, CONSTRUCTION, "layouts/screen.json")} <= published[0]
    assert not editor.builder.cli.calls
    reopened = ControlEditor(UnityBuildStore())
    assert _versions(reopened, root) == {
        "project_root": root, "expected_revision": created["revision"],
        "expected_registry_revision": created["registry_revision"],
        "expected_construction_revision": created["construction_revision"],
    }
    assert created["revision"] != plan["revision"]
    registry = json.loads(layout.persistent(REGISTRY).read_bytes())
    assert registry["document_sha256"] == _sha(layout.persistent(DOCUMENT).read_bytes())
    assert "正式页面 `screen` / 实例 `first`" in layout.persistent(DOCUMENT).read_text(encoding="utf-8")
    assert registry["controls"]["tile"]["definition"] == created["definition"] == plan["definition"]
    assert created["definition"]["name"] == options["name"]
    assert created["definition"]["description"] == options["description"]
    assert reopened.builder.context(root)["construction"]["recipes"]["tile"] == created["recipe"] == plan["recipe"]
    page = reopened.projects.get_layout(root, "screen")["layout"]
    instance, untouched = page["definition"]["nodes"]
    assert created["replacements"] == plan["replacements"] == [
        {**_target("first"), "instance": instance, "node_map": {"first.art": "first/first.art"}}]
    assert instance["control_id"] == "tile" and instance["parameters"] == {}
    assert page["sha256"] == spec_sha256(page["definition"])
    assert page["definition"]["checks"]["allow_overlap"] == [["first", "second"]]
    assert page["definition"]["unity_adaptation"] == {"first": {"pivot": [0, 1]}, "second.art": {"annotate": False}}
    assert untouched == _group("second", 21)


@pytest.mark.parametrize("mode", ["extract", "extract_existing", "replace", "create_only"])
def test_publication_failure_restores_all_catalog_and_page_files(screen, monkeypatch, mode):
    editor, root = screen
    if mode == "extract_existing":
        define_image(editor.builder, root, "previous")
    if mode == "replace":
        _extract(editor, root, replace_source=False, operation="apply")
    layout = ProjectLayout(root)
    original = persistent_files(Path(root))
    versions = _versions(editor, root)
    replace = os.replace

    failed_file = CONSTRUCTION if mode == "create_only" else "layouts/screen.json"

    def fail_publication(source, destination):
        if destination == layout.persistent(failed_file):
            for relative in (REGISTRY, DOCUMENT):
                path = layout.persistent(relative)
                assert path.read_bytes() != original.get(path.relative_to(layout.root))
            raise OSError("模拟发布失败")
        replace(source, destination)

    monkeypatch.setattr(os, "replace", fail_publication)
    with pytest.raises(ProjectError, match="模拟发布失败.*已恢复"):
        if mode == "replace":
            editor.replace(**versions, control_id="tile", targets=[_target("first")], operation="apply")
        else:
            _extract(editor, root, replace_source=mode != "create_only", operation="apply")
    assert persistent_files(Path(root)) == original
    assert _versions(ControlEditor(UnityBuildStore()), root) == versions


def test_save_control_alone_then_replace_only_selected_groups_across_pages(screen, monkeypatch):
    editor, root = screen
    store = editor.projects
    current = store.context(root)
    image = current["data"]["images"]["button"]
    registered = store.register_image(root, current["revision"], "alt", "替换图像", image["path"],
                                      {"kind": "imported", "description": "备用图像"})
    current = save(store, registered, [_group("left", asset="alt"), _group("right", 21)],
                   layout_id="other", unity_adaptation={"left.art": {"annotate": False}})
    current = save(store, current, [_group("first")], layout_id="untouched")
    files = persistent_files(Path(root))
    publish = Mock(wraps=store._publish_batch)
    monkeypatch.setattr(store, "_publish_batch", publish)
    _extract(editor, root, replace_source=False)
    assert not publish.called and persistent_files(Path(root)) == files
    created = _extract(editor, root, replace_source=False, operation="apply")
    layout = ProjectLayout(root)
    publish.assert_called_once()
    assert set(publish.call_args.args[1]) == {layout.persistent(path) for path in (REGISTRY, DOCUMENT, CONSTRUCTION)}
    assert created["revision"] == current["revision"] and created["replacements"] == []
    snapshot = persistent_files(Path(root))
    assert {key: snapshot[key] for key in files} == files
    versions = _versions(editor, root)
    for target_id, reason in (("tile", "已存在"), ("Tile", "仅大小写不同")):
        with pytest.raises(ProjectError, match=reason):
            _extract(editor, root, control_id=target_id, operation="apply")

    targets = [_target("second"), _target("left", "other"), _target("first")]
    resolve = Mock(wraps=control_editing.resolve_definition)
    verify = Mock(wraps=image_assets.verify_image_record)
    expand = Mock(wraps=page_layouts.expand_preview_controls)
    monkeypatch.setattr(control_editing, "resolve_definition", resolve)
    monkeypatch.setattr(image_assets, "verify_image_record", verify)
    monkeypatch.setattr(page_layouts, "expand_preview_controls", expand)
    with expect_single_catalog_read(root):
        plan = editor.replace(**versions, control_id="tile", targets=targets)
    assert resolve.call_count == expand.call_count == 4
    assert len({call.kwargs["preview"] for call in resolve.call_args_list}) == 1
    assert sorted(call.args[0]["id"] for call in verify.call_args_list) == ["alt", "button"]
    assert persistent_files(Path(root)) == snapshot
    verify.reset_mock()
    saved = editor.replace(**versions, control_id="tile", targets=targets, operation="apply")
    assert publish.call_count == 2 and expand.call_count == 8
    assert sorted(call.args[0]["id"] for call in verify.call_args_list) == ["alt", "button"]
    assert saved["replacements"] == plan["replacements"]
    assert [entry["node_id"] for entry in saved["replacements"]] == ["second", "left", "first"]
    assert saved["replacements"][1]["instance"]["parameters"] == {"image": "alt"}
    assert saved["replacements"][1]["node_map"] == {"left.art": "left/first.art"}
    assert saved["registry_revision"] == created["registry_revision"]
    assert saved["construction_revision"] == created["construction_revision"]
    assert saved["revision"] != created["revision"]
    after = persistent_files(Path(root))
    assert {key.name for key in after if after[key] != snapshot[key]} == {
        "screen.json", "other.json", "unity-controls.md", "registry.json"}
    document = layout.persistent(DOCUMENT).read_bytes()
    usage = document.decode()
    for target in targets:
        assert f"正式页面 `{target['layout_id']}` / 实例 `{target['node_id']}`" in usage
    assert "untouched" not in usage
    registry = layout.persistent(REGISTRY)
    original = json.loads(snapshot[registry.relative_to(layout.root)])
    assert json.loads(registry.read_bytes()) == {**original, "document_sha256": _sha(document)}
    assert _versions(editor, root) == {**versions, "expected_revision": saved["revision"]}
    page = store.get_layout(root, "other")["layout"]["definition"]
    assert page["nodes"][1] == _group("right", 21)
    assert store.get_layout(root, "untouched")["layout"]["definition"]["nodes"] == [_group("first")]


def test_incompatible_or_partial_batch_cannot_modify_any_page(screen):
    editor, root = screen
    store = editor.projects
    updated = save(store, store.context(root), [_group("wrong") | {"width": 21}], layout_id="another")
    parent = _group("parent") | {"children": [_group("child", 0) | {"y": 0}]}
    save(store, updated, [parent], layout_id="nested")
    _extract(editor, root, replace_source=False, operation="apply")
    snapshot = persistent_files(Path(root))
    versions = _versions(editor, root)
    for targets, reason in (
        ([], "非空"),
        ([_target("first"), _target("first")], "重复"),
        ([_target("child", "nested"), _target("parent", "nested")], "祖先.*parent.*child"),
        ([_target("first"), _target("wrong", "another")], "another.*wrong.*width"),
        ([_target("first"), _target("absent")], "absent"),
        ([_target("first.art")], "分组"),
        ([_target("first", "missing")], "missing"),
        ([_target("first") | {"other": 1}], "targets"),
    ):
        with pytest.raises(ProjectError, match=reason):
            editor.replace(**versions, control_id="tile", targets=targets, operation="apply")
    with pytest.raises(ProjectError, match="plan.*apply"):
        editor.replace(**versions, control_id="tile", targets=[_target("first")], operation="verify")
    with pytest.raises(ProjectError, match="缺少制作定义"):
        editor.replace(**versions, control_id="unknown", targets=[_target("first")])
    assert persistent_files(Path(root)) == snapshot


def test_previews_and_writes_require_the_same_three_versions_and_project_lock(screen):
    editor, root = screen
    _extract(editor, root, replace_source=False, operation="apply")
    snapshot = persistent_files(Path(root))
    versions = _versions(editor, root)
    for field, message in (("expected_revision", "项目"), ("expected_registry_revision", "登记"),
                           ("expected_construction_revision", "构建资料")):
        stale = versions | {field: "stale"}
        with pytest.raises(ProjectError, match=message + " revision 冲突"):
            editor.extract(**stale, **_target("first"), control_id="new", parameters={})
        with pytest.raises(ProjectError, match=message + " revision 冲突"):
            editor.replace(**stale, control_id="tile", targets=[_target("first")], operation="apply")
    with editor.projects._lock(Path(root)), pytest.raises(ProjectError, match="正在被其他操作使用"):
        editor.replace(**versions, control_id="tile", targets=[_target("first")])
    assert persistent_files(Path(root)) == snapshot


def test_stale_page_assets_reject_extraction_and_replacement(screen):
    editor, root = screen
    _extract(editor, root, replace_source=False, operation="apply")
    store = editor.projects
    record_sample_run(store, store.context(root), "updated", (0, 80, 255, 255))
    snapshot = persistent_files(Path(root))
    for replace_source in (True, False):
        with pytest.raises(ProjectError, match="资产来源未就绪.*button"):
            _extract(editor, root, control_id="another", replace_source=replace_source, operation="apply")
    with pytest.raises(ProjectError, match="资产来源未就绪.*button"):
        editor.replace(**_versions(editor, root), control_id="tile", targets=[_target("first")])
    assert persistent_files(Path(root)) == snapshot


def test_unregistered_document_blocks_creation_without_overwriting_any_files(screen):
    editor, root = screen
    ProjectLayout(root).persistent(DOCUMENT).write_text("未登记的说明", encoding="utf-8")
    snapshot = persistent_files(Path(root))
    for operation in ("plan", "apply"):
        with pytest.raises(ProjectError, match="目录文档未登记"):
            _extract(editor, root, replace_source=False, operation=operation)
    assert persistent_files(Path(root)) == snapshot


def test_plan_checks_inputs_without_rendering_catalog_or_collecting_uses(screen, monkeypatch):
    editor, root = screen
    _extract(editor, root, replace_source=False, operation="apply")

    def unexpected(*args):
        pytest.fail("预演无需收集整份控件目录的使用位置或生成发布文件")

    monkeypatch.setattr(editor.builder.unity, "_registry_artifacts", unexpected)
    _extract(editor, root, control_id="other", replace_source=False)
    _extract(editor, root, control_id="other")
    editor.replace(**_versions(editor, root), control_id="tile", targets=[_target("first")])


def test_create_alone_checks_the_selected_text_style_and_font_only(typography_project, label, project_font):
    store, context = typography_project
    editor = ControlEditor(UnityBuildStore(UnityStore(store), FakeCli()))
    root = context["project_root"]
    title = _group("title") | {"width": 56, "height": 33, "y": 14, "children": [label]}
    save(store, context, [_group("first"), title])
    project_font.write_bytes(b"changed")
    before = persistent_files(Path(root))
    for operation in ("plan", "apply"):
        with pytest.raises(ProjectError, match="文字节点 label.*button-label.*SHA-256"):
            _extract(editor, root, node_id="title", parameters={}, replace_source=False, operation=operation)
        with pytest.raises(ProjectError, match="文字节点 label.*button-label"):
            _extract(editor, root, operation=operation)
    assert persistent_files(Path(root)) == before
    saved = _extract(editor, root, replace_source=False, operation="apply")
    assert saved["definition"]["text_style_ids"] == []


def _nested_page(editor, root, control_id, *, parameters=None):
    store = editor.projects
    instance = {"id": "inner", "kind": "control", "control_id": control_id, "parameters": parameters or {},
                "x": 0, "y": 0, "width": 18, "height": 12}
    child = _group("child", 0) | {"y": 0, "children": [instance]}
    return save(store, store.context(root), [_group("first") | {"children": [child]},
                                             instance | {"id": "outside", "x": 40, "parameters": {}}])


def test_create_alone_checks_the_actual_nested_image_instead_of_an_unused_default(screen, monkeypatch):
    editor, root = screen
    store = editor.projects
    current = store.context(root)
    alt = store.register_image(root, current["revision"], "alt", "替换图像",
                               current["data"]["images"]["button"]["path"],
                               {"kind": "imported", "description": "备用图像"})
    define_image(editor.builder, root, "image", parameter=True)
    _nested_page(editor, root, "image", parameters={"art": "alt"})
    record_sample_run(store, store.context(root), "updated", (0, 80, 255, 255))
    with pytest.raises(ProjectError, match="资产来源未就绪.*button"):
        _extract(editor, root, parameters={}, operation="apply")
    selected = []
    check = control_editing.asset_source_issues

    def record(source, *, asset_ids):
        selected.append(asset_ids)
        return check(source, asset_ids=asset_ids)

    monkeypatch.setattr(control_editing, "asset_source_issues", record)
    before = persistent_files(Path(root))
    for operation in ("plan", "apply"):
        saved = _extract(editor, root, parameters={}, replace_source=False, operation=operation)
        assert saved["definition"]["asset_ids"] == ["alt"]
        assert saved["definition"]["dependencies"] == ["image"]
    assert selected == [{"alt"}, {"alt"}]
    page = ProjectLayout(root).persistent("layouts/screen.json")
    assert page.read_bytes() == before[page.relative_to(root)]
    Path(alt["image"]["path"]).write_bytes(b"changed")
    snapshot = persistent_files(Path(root))
    with pytest.raises(ProjectError, match="图像资产校验失败.*alt.*SHA-256"):
        _extract(editor, root, control_id="other", parameters={}, replace_source=False, operation="apply")
    assert persistent_files(Path(root)) == snapshot


def test_create_alone_validates_nested_layout_against_the_current_size_range(screen):
    editor, root = screen
    builder = editor.builder
    define_image(builder, root, "image")
    instance = {"id": "inner", "kind": "control", "control_id": "image", "parameters": {},
                "x": 0, "y": 0, "width": 21, "height": 12}
    store = editor.projects
    save(store, store.context(root), [_group("first") | {"width": 21, "children": [instance]}])
    catalog = builder.unity.context(root)
    definition = catalog["controls"]["image"]["definition"]
    definition["layout"]["max_width"] = 18
    builder.unity.define_control(root, catalog["revision"], "image", definition)
    before = persistent_files(Path(root))
    with pytest.raises(ProjectError, match="控件实例 inner.*超出公开布局范围"):
        _extract(editor, root, parameters={}, replace_source=False, operation="apply")
    assert persistent_files(Path(root)) == before


def test_create_alone_checks_nested_assets_used_only_by_an_external_preview(screen):
    editor, root = screen
    builder = editor.builder
    define_image(builder, root, "image")
    preview = {"kind": "external", "width": 18, "height": 12, "button": None, "slots": {},
               "nodes": [{"id": "art", "kind": "control", "control_id": "image", "parameters": {},
                          "x": 0, "y": 0, "width": 18, "height": 12}]}
    current = builder.context(root)
    builder.define_recipe(root, current["revision"], "wrapper", preview, definition=definition(),
                          expected_registry_revision=current["registry_revision"])
    _nested_page(editor, root, "wrapper")
    plan = _extract(editor, root, parameters={}, replace_source=False)
    assert plan["definition"]["dependencies"] == ["wrapper"]
    assert plan["definition"]["asset_ids"] == []
    record_sample_run(editor.projects, editor.projects.context(root), "updated", (0, 80, 255, 255))
    before = persistent_files(Path(root))
    with pytest.raises(ProjectError, match="资产来源未就绪.*button"):
        _extract(editor, root, parameters={}, replace_source=False, operation="apply")
    assert persistent_files(Path(root)) == before


def test_stale_nested_parameter_identifies_the_affected_instance_without_blocking_a_sibling(screen):
    editor, root = screen
    builder = editor.builder
    define_image(builder, root, "image")
    registry = ProjectLayout(root).persistent(REGISTRY)
    previous = registry.read_bytes()
    define_image(builder, root, "image", parameter=True)
    saved = _nested_page(editor, root, "image", parameters={"art": "button"})
    save(editor.projects, saved, [*saved["layout"]["definition"]["nodes"], _group("second", 21)])
    # 模拟版本管理合入较早的公开目录，页面仍提供该目录未公开的参数。
    registry.write_bytes(previous)
    before = persistent_files(Path(root))
    with pytest.raises(ProjectError, match="节点 inner.*控件 image.*未公开参数 art"):
        _extract(editor, root, parameters={}, replace_source=False, operation="apply")
    assert persistent_files(Path(root)) == before
    created = _extract(editor, root, node_id="second", parameters={}, replace_source=False, operation="apply")
    assert created["definition"]["dependencies"] == []


@pytest.mark.parametrize("kind", ["event", "content", "data"])
def test_nested_instance_cannot_lose_a_required_inherited_business_slot(screen, kind):
    editor, root = screen
    builder = editor.builder
    if kind == "event":
        define_image(builder, root, "base", event=True)
        slot_id = "click"
    else:
        slot_id = "entry"
        recipe = {"kind": "base", "width": 18, "height": 12, "button": None,
                  "slots": {slot_id: {"node_id": "root", "component": "rect"}},
                  "nodes": [image_node("art", x=0, y=0)]}
        builder.define_recipe(root, None, "base", recipe, definition=definition(slots={slot_id: slot(kind)}))
    current = builder.context(root)
    builder.define_recipe(root, current["revision"], "derived", {"kind": "variant", "overrides": []},
                          definition=definition(base_control_id="base"),
                          expected_registry_revision=current["registry_revision"])
    _nested_page(editor, root, "derived")
    before = persistent_files(Path(root))
    with pytest.raises(ProjectError, match=f"inner.*derived.*必填业务槽位 {slot_id}"):
        _extract(editor, root, parameters={}, operation="apply")
    assert persistent_files(Path(root)) == before


def test_nested_business_binding_blocks_replacement_but_saving_only_the_control_keeps_bindings(screen):
    editor, root = screen
    builder = editor.builder
    define_image(builder, root, "image", event=True)
    catalog = builder.unity.context(root)
    metadata = catalog["controls"]["image"]["definition"]
    metadata["slots"]["click"]["required"] = False
    builder.unity.define_control(root, catalog["revision"], "image", metadata)
    _nested_page(editor, root, "image")
    bindings = {"inner": {"click": "select"}, "outside": {"click": "close"}}
    builder.set_bindings(root, builder.context(root)["revision"], "screen", bindings)
    created = _extract(editor, root, parameters={}, replace_source=False, operation="apply")
    assert created["definition"]["dependencies"] == ["image"]
    before = persistent_files(Path(root))
    with pytest.raises(ProjectError, match="inner.*业务绑定"):
        editor.replace(**_versions(editor, root), targets=[_target("first")], control_id="tile", operation="apply")
    assert persistent_files(Path(root)) == before
    assert builder.context(root)["construction"]["bindings"]["screen"] == bindings
    del bindings["inner"]
    builder.set_bindings(root, created["construction_revision"], "screen", bindings)
    editor.replace(**_versions(editor, root), targets=[_target("first")], control_id="tile", operation="apply")
    assert builder.context(root)["construction"]["bindings"]["screen"] == bindings
    state = editor.projects.context(root)["data"]
    resolved = resolve_definition(state, state["layouts"]["screen"]["definition"])
    assert [node["id"] for node in resolved["nodes"]] == ["first/inner/bg", "outside/bg"]
    assert set(resolved["control_dependencies"]) == {"tile", "image"}


def test_nested_image_override_is_recorded_as_a_direct_source(screen):
    editor, root = screen
    current = editor.projects.context(root)
    editor.projects.register_image(root, current["revision"], "alt", "替换图像",
                                   current["data"]["images"]["button"]["path"],
                                   {"kind": "imported", "description": "备用图像"})
    define_image(editor.builder, root, "image", parameter=True)
    _nested_page(editor, root, "image", parameters={"art": "alt"})
    saved = _extract(editor, root, parameters={}, operation="apply")
    assert saved["definition"]["asset_ids"] == ["alt"]
    assert saved["definition"]["dependencies"] == ["image"]
    assert saved["replacements"][0]["node_map"] == {"child": "first/child", "inner": "first/inner"}


def test_changed_resolved_coordinates_abort_publication(screen, monkeypatch):
    editor, root = screen
    original = persistent_files(Path(root))
    replace = control_editing.replace_groups

    def moved(*args):
        page, changes = replace(*args)
        page["nodes"][0]["x"] += 1
        return page, changes

    monkeypatch.setattr(control_editing, "replace_groups", moved)
    with pytest.raises(ProjectError, match="替换前后解析出的 .* 不一致"):
        _extract(editor, root, operation="apply")
    assert persistent_files(Path(root)) == original
