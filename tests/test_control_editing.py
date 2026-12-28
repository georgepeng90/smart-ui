"""验证正式页面、控件登记和制作定义在同一次编辑中保持一致。"""

import json
import os
from pathlib import Path

import pytest

from smartui_mcp import control_editing
from smartui_mcp.control_editing import ControlEditor
from smartui_mcp.layout import ProjectLayout
from smartui_mcp.page_layouts import resolve_definition
from smartui_mcp.projects import ProjectError, _sha, spec_sha256
from smartui_mcp.unity import DOCUMENT, REGISTRY, UnityStore
from smartui_mcp.unity_builds import CONSTRUCTION, UnityBuildStore
from test_page_layouts import exported_project, image_node, save
from test_review_workflow import project, record_sample_run
from test_unity import persistent_files
from test_unity_builds import FakeCli, define_image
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


@pytest.mark.parametrize("existing", [False, True])
def test_failure_publishing_the_page_restores_new_or_existing_control_files(screen, monkeypatch, existing):
    editor, root = screen
    if existing:
        define_image(editor.builder, root, "previous")
    layout = ProjectLayout(root)
    original = persistent_files(Path(root))
    versions = _versions(editor, root)
    replace = os.replace

    def fail_layout(source, destination):
        if destination == layout.persistent("layouts/screen.json"):
            for relative in (REGISTRY, CONSTRUCTION, DOCUMENT):
                path = layout.persistent(relative)
                assert path.read_bytes() != original.get(path.relative_to(layout.root))
            raise OSError("模拟页面发布失败")
        replace(source, destination)

    monkeypatch.setattr(os, "replace", fail_layout)
    with pytest.raises(ProjectError, match="模拟页面发布失败.*已恢复"):
        _extract(editor, root, operation="apply")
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
    created = _extract(editor, root, replace_source=False, operation="apply")
    assert created["revision"] == current["revision"] and created["replacements"] == []
    snapshot = persistent_files(Path(root))
    assert {key: snapshot[key] for key in files} == files
    versions = _versions(editor, root)
    for target_id, reason in (("tile", "已存在"), ("Tile", "仅大小写不同")):
        with pytest.raises(ProjectError, match=reason):
            _extract(editor, root, control_id=target_id, operation="apply")

    targets = [_target("second"), _target("left", "other"), _target("first")]
    resolved = []
    resolve = control_editing.resolve_definition

    def record(*args, **kwargs):
        resolved.append(kwargs["preview"])
        return resolve(*args, **kwargs)

    monkeypatch.setattr(control_editing, "resolve_definition", record)
    plan = editor.replace(**versions, control_id="tile", targets=targets)
    assert len(resolved) == 4 and len(set(resolved)) == 1
    assert persistent_files(Path(root)) == snapshot
    saved = editor.replace(**versions, control_id="tile", targets=targets, operation="apply")
    assert saved["replacements"] == plan["replacements"]
    assert [entry["node_id"] for entry in saved["replacements"]] == ["second", "left", "first"]
    assert saved["replacements"][1]["instance"]["parameters"] == {"image": "alt"}
    assert saved["replacements"][1]["node_map"] == {"left.art": "left/first.art"}
    assert saved["registry_revision"] == created["registry_revision"]
    assert saved["construction_revision"] == created["construction_revision"]
    assert saved["revision"] != created["revision"]
    after = persistent_files(Path(root))
    assert {key.name for key in after if after[key] != snapshot[key]} == {"screen.json", "other.json"}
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
    with pytest.raises(ProjectError, match="资产来源未就绪.*button"):
        _extract(editor, root, control_id="another", operation="apply")
    with pytest.raises(ProjectError, match="资产来源未就绪.*button"):
        editor.replace(**_versions(editor, root), control_id="tile", targets=[_target("first")])
    assert persistent_files(Path(root)) == snapshot


def _nested_page(editor, root, control_id, *, parameters=None):
    store = editor.projects
    instance = {"id": "inner", "kind": "control", "control_id": control_id, "parameters": parameters or {},
                "x": 0, "y": 0, "width": 18, "height": 12}
    child = _group("child", 0) | {"y": 0, "children": [instance]}
    return save(store, store.context(root), [_group("first") | {"children": [child]},
                                             instance | {"id": "outside", "x": 40}])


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
