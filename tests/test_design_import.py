"""核对设计交稿的整批预检、引用保护、发布与失败恢复。"""

from copy import deepcopy
import json
import os
from pathlib import Path
from unittest.mock import patch

from PIL import Image
import pytest

from smartui_mcp import design_import, image_assets
from smartui_mcp.design_import import import_design
from smartui_mcp.projects import ProjectError, ProjectStore, _sha
from smartui_mcp.unity import UnityStore
from smartui_mcp.unity_builds import UnityBuildStore
from test_compositions import text_node
from test_page_layouts import exported_project, image_node, label, project_font, typography_project, typography_spec
from test_review_workflow import project, record_sample_run
from test_unity import persistent_files
from test_unity_builds import FakeCli, define_image


def _page(*nodes, **fields):
    return {"name": "交稿页面", "width": 64, "height": 48, "background": "#123456",
            "nodes": list(nodes) or [image_node()], **fields}


def _image(path, color="red", fmt="PNG"):
    with Image.new("RGB", (8, 6), color) as image:
        image.save(path, format=fmt)
    return {"name": "底图", "source_path": str(path), "provenance": {"kind": "imported", "description": "交付原件"}}


@pytest.fixture
def draft(tmp_path):
    store = ProjectStore()
    root = str(tmp_path / "work")
    revision = store.create(root, "example", "通用示例")["revision"]
    return store, root, revision, _image(tmp_path / "art.png")


def _import_images(*args, **kwargs):
    plan = import_design(*args, **kwargs)
    return import_design(*args, **kwargs, operation="apply", expected_plan_sha256=plan["plan_sha256"])


@pytest.mark.parametrize("reserved", ["button.", "aux", "CON.png", "lPt1", "com9.menu"])
def test_import_and_registration_reject_nonportable_image_directories(draft, reserved, tmp_path):
    store, root, revision, image = draft
    original = persistent_files(Path(root))
    with pytest.raises(ProjectError, match="asset_id.*Windows"):
        import_design(store, root, revision, {"main": _page()},
                      {"button": image, reserved: _image(tmp_path / "second.png", "blue")})
    with pytest.raises(ProjectError, match="asset_id.*Windows"):
        store.register_image(root, revision, asset_id=reserved, **image)
    with pytest.raises(ProjectError, match="layout_id.*Windows"):
        import_design(store, root, revision, {reserved: _page()}, {"button": image})
    assert persistent_files(Path(root)) == original


def test_batch_shares_asset_verification_and_index_refresh_only_within_one_snapshot(draft):
    store, root, revision, image = draft
    layouts = {f"page{i}": _page() for i in range(12)}
    with (patch.object(image_assets, "verify_image_record", wraps=image_assets.verify_image_record) as verify,
          patch.object(store._repetitions, "_current", wraps=store._repetitions._current) as refresh):
        for count in (1, 2):
            result = import_design(store, root, revision, layouts, {"button": image})
            assert len(result["layouts"]) == len(layouts)
            assert verify.call_count == refresh.call_count == count


def test_apply_requires_current_plan_for_images_even_when_the_filename_is_unchanged(draft):
    store, root, revision, image = draft
    args = store, root, revision, {"main": _page()}, {"button": image}
    original = persistent_files(Path(root))
    plan = import_design(*args)
    with pytest.raises(ProjectError, match="expected_plan_sha256"):
        import_design(*args, operation="apply")
    _image(Path(image["source_path"]), "blue")
    with pytest.raises(ProjectError, match="重新预演"):
        import_design(*args, operation="apply", expected_plan_sha256=plan["plan_sha256"])
    assert persistent_files(Path(root)) == original
    assert _import_images(*args)["images"]["button"]["sha256"] != plan["images"]["button"]["sha256"]


@pytest.mark.parametrize("stage", ["preflight", "render", "staging"])
def test_apply_preserves_concurrent_external_edits_to_existing_images(draft, tmp_path, monkeypatch, stage):
    store, root, revision, image = draft
    layouts = {"main": _page()}
    first = _import_images(store, root, revision, layouts, {"button": image})
    target = Path(store.get_image(root, "button")["image"]["path"])
    options = {"images": {"button": _image(tmp_path / "replacement.png", "blue")}, "replace_image_ids": ["button"]}
    args = store, root, first["revision"], layouts
    plan = import_design(*args, **options)
    owner, method = {"preflight": (design_import, "resolve_definition"),
                     "render": (store, "_render_for_root"), "staging": (os, "fsync")}[stage]
    original = getattr(owner, method)

    def edit(*args, **kwargs):
        result = original(*args, **kwargs)
        _image(target, "green")
        return result

    monkeypatch.setattr(owner, method, edit)
    with pytest.raises(ProjectError, match="button.*SHA-256"):
        import_design(*args, **options, operation="apply", expected_plan_sha256=plan["plan_sha256"])
    with Image.open(target) as modified:
        assert modified.getpixel((0, 0)) == (0, 128, 0)
    assert store.context(root)["revision"] == first["revision"]


def test_plan_and_single_publication_use_real_images_and_preserve_editable_definitions(draft, tmp_path, monkeypatch):
    store, root, revision, _ = draft
    images = {"button": _image(tmp_path / "art.data"), "icon": _image(tmp_path / "icon.jpeg", "blue", "JPEG")}
    group = {"id": "row", "kind": "group", "x": 2, "y": 2, "width": 54, "height": 24,
             "layout": {"direction": "absolute"},
             "children": [image_node(), image_node("icon", x=28, asset_id="icon")]}
    first = _page(group, safe_area={"left": 1, "right": 0, "top": 2, "bottom": 3},
                  checks={"allow_overlap": []}, unity_adaptation={"row": {"pivot": [0.5, 0.5]}})
    layouts = {"first": first, "second": _page(group)}
    supplied = deepcopy((layouts, images))
    original = persistent_files(Path(root))
    calls = []

    def track(method):
        original_method = getattr(store, method)

        def call(*args, **kwargs):
            assert (Path(root) / ".smartui/project.lock").is_file()
            calls.append(method)
            return original_method(*args, **kwargs)

        monkeypatch.setattr(store, method, call)

    for method in ("_read_source", "_revision", "_write", "_publish_batch"):
        track(method)
    plan = import_design(store, root, revision, layouts, images)
    assert calls == ["_read_source", "_revision"]
    assert plan["operation"] == "plan" and plan["revision"] == revision
    assert plan["affected_layout_ids"] == ["first", "second"] and not plan["stale_layout_ids"]
    assert all(page["reuse_suggestions"][0]["count"] == 2 for page in plan["layouts"].values())
    assert persistent_files(Path(root)) == original
    assert not list((Path(root) / ".smartui/temp").iterdir())
    calls.clear()
    saved = import_design(store, root, revision, layouts, images, operation="apply",
                          expected_plan_sha256=plan["plan_sha256"])
    assert calls == ["_read_source", "_revision", "_write", "_publish_batch"]
    assert saved == plan | {"operation": "apply", "revision": saved["revision"]}
    assert saved["revision"] != revision and (layouts, images) == supplied
    state = ProjectStore().context(root)["data"]
    for key, suffix in [("button", "png"), ("icon", "jpg")]:
        record = state["images"][key]
        target = Path(root) / f"smart-ui/sources/images/{key}/image.{suffix}"
        assert Path(record["path"]) == target
        payload = Path(images[key]["source_path"]).read_bytes()
        assert target.read_bytes() == payload and saved["images"][key]["sha256"] == _sha(payload)
        saved_record = json.loads(target.parent.with_suffix(".json").read_bytes())
        assert saved_record["path"] == target.relative_to(root).as_posix() and "source_path" not in saved_record
    assert state["layouts"]["first"]["definition"] == {k: v for k, v in first.items() if k != "name"}
    assert "definition" not in saved["layouts"]["first"] and "data" not in saved
    repeat = import_design(store, root, saved["revision"], layouts, images)
    calls.clear()
    again = import_design(store, root, saved["revision"], layouts, images, operation="apply",
                          expected_plan_sha256=repeat["plan_sha256"])
    assert calls == ["_read_source", "_revision"] and again["revision"] == saved["revision"]
    assert not again["affected_layout_ids"] and not again["stale_layout_ids"]
    assert all(entry["status"] == "unchanged" for group in ("layouts", "images") for entry in again[group].values())


@pytest.mark.parametrize("operation", ["plan", "apply"])
def test_preflight_rejects_a_late_bad_page_or_image_and_stale_revision(draft, tmp_path, operation):
    store, root, revision, image = draft
    original = persistent_files(Path(root))
    layouts = {"first": _page(), "last": _page(image_node(asset_id="missing"))}
    images = {"button": image}
    with pytest.raises(ProjectError, match="last.*missing"):
        import_design(store, root, revision, layouts, images, operation=operation)
    bad = tmp_path / "bad.png"
    bad.write_bytes(b"broken")
    with pytest.raises(ProjectError, match="second.*无法读取"):
        import_design(store, root, revision, layouts, images | {"second": image | {"source_path": str(bad)}},
                      operation=operation)
    with pytest.raises(ProjectError, match="revision 冲突"):
        import_design(store, root, "old", layouts, images, operation=operation)
    with store._lock(Path(root)), pytest.raises(ProjectError, match="正在被其他操作使用"):
        import_design(store, root, revision, layouts, images, operation=operation)
    assert persistent_files(Path(root)) == original


@pytest.mark.parametrize(("kwargs", "message"), [
    ({"operation": "verify"}, "plan.*apply"), ({"layouts": {}}, "非空"),
    ({"layouts": {"bad": _page(extra=True)}}, "bad.*必须提供"),
    ({"layouts": {"Item": _page(), "item": _page()}}, "大小写"),
    ({"images": {"A": {}, "a": {}}}, "大小写"),
    ({"images": {"a": {}, "a.json": {}}}, "路径冲突"),
    ({"replace_layout_ids": ["unknown"]}, "replace_layout_ids"),
    ({"replace_image_ids": "button"}, "replace_image_ids"),
])
def test_bad_batch_options_cannot_publish(draft, kwargs, message):
    store, root, revision, image = draft
    args = {"layouts": {"main": _page()}, "images": {"button": image}, "operation": "apply"}
    before = persistent_files(Path(root))
    with pytest.raises(ProjectError, match=message):
        import_design(store, root, revision, **(args | kwargs))
    assert persistent_files(Path(root)) == before


@pytest.mark.parametrize("relative", ["layouts/main.json", "sources/images/button.json",
                                      "sources/images/button/image.png"])
def test_unregistered_destinations_are_never_overwritten(draft, relative):
    store, root, revision, image = draft
    orphan = Path(root) / "smart-ui" / relative
    orphan.parent.mkdir(parents=True, exist_ok=True)
    orphan.write_bytes(Path(image["source_path"]).read_bytes())
    original = persistent_files(Path(root))
    with pytest.raises(ProjectError, match="未登记"):
        import_design(store, root, revision, {"main": _page()}, {"button": image}, operation="apply")
    assert persistent_files(Path(root)) == original


def test_apply_preserves_a_file_created_by_another_editor_during_preflight(draft, monkeypatch):
    store, root, revision, image = draft
    orphan = Path(root) / "smart-ui/layouts/main.json"
    resolve = design_import.resolve_definition

    def add_file(*args, **kwargs):
        resolved = resolve(*args, **kwargs)
        orphan.parent.mkdir()
        orphan.write_bytes(b"work in progress")
        return resolved

    plan = import_design(store, root, revision, {"main": _page()}, {"button": image})
    monkeypatch.setattr(design_import, "resolve_definition", add_file)
    with pytest.raises(ProjectError, match="未登记.*main.json"):
        import_design(store, root, revision, {"main": _page()}, {"button": image}, operation="apply",
                      expected_plan_sha256=plan["plan_sha256"])
    assert orphan.read_bytes() == b"work in progress" and store.context(root)["revision"] == revision
    assert not (Path(root) / "smart-ui/sources/images").exists()


def test_plan_checks_whether_the_destination_directory_is_blocked(draft):
    store, root, revision, image = draft
    blocked = Path(root) / "smart-ui/layouts"
    blocked.write_bytes(b"unregistered")
    with pytest.raises(ProjectError, match="不是目录.*layouts"):
        import_design(store, root, revision, {"main": _page()}, {"button": image})
    assert blocked.read_bytes() == b"unregistered"


def test_explicit_replacement_is_scoped_and_checks_managed_file_and_format(draft, tmp_path):
    store, root, revision, image = draft
    first = _import_images(store, root, revision, {"main": _page()}, {"button": image})
    replacement = _image(tmp_path / "changed.png", "blue")
    layouts = {"main": _page(background="#000011")}
    options = {"replace_image_ids": ["button"], "replace_layout_ids": ["main"], "operation": "apply"}
    args = (store, root, first["revision"], layouts)
    before = persistent_files(Path(root))
    for key in ("replace_layout_ids", "replace_image_ids"):
        for invalid in (None, options[key] * 2):
            with pytest.raises(ProjectError, match=key):
                import_design(*args, {"button": replacement}, **(options | {key: invalid}))
    with pytest.raises(ProjectError, match="格式"):
        import_design(*args, {"button": _image(tmp_path / "other.jpg", fmt="JPEG")}, **options)
    with pytest.raises(ProjectError, match="大小写"):
        import_design(*args, {"Button": replacement}, operation="apply")
    assert persistent_files(Path(root)) == before
    managed = Path(store.get_image(root, "button")["image"]["path"])
    managed.write_bytes(b"external modification")
    with pytest.raises(ProjectError, match="SHA-256"):
        import_design(*args, {"button": replacement}, **options)
    assert managed.read_bytes() == b"external modification"


def test_apply_rechecks_source_and_rolls_back_files_on_publication_failure(draft, monkeypatch):
    store, root, revision, image = draft
    source = Path(image["source_path"])
    original = persistent_files(Path(root))
    args = store, root, revision, {"main": _page()}, {"button": image}
    plan = import_design(*args)
    resolve = design_import.resolve_definition

    def change_source(*args, **kwargs):
        result = resolve(*args, **kwargs)
        source.write_bytes(b"changed")
        return result

    with monkeypatch.context() as patch:
        patch.setattr(design_import, "resolve_definition", change_source)
        with pytest.raises(ProjectError, match="button.*SHA-256"):
            import_design(*args, operation="apply", expected_plan_sha256=plan["plan_sha256"])
    assert persistent_files(Path(root)) == original
    _image(source)
    replace = os.replace

    def fail_index(src, target):
        if target == Path(root) / "smart-ui/project.json":
            assert (Path(root) / "smart-ui/sources/images/button/image.png").read_bytes() == source.read_bytes()
            raise OSError("模拟索引写入失败")
        replace(src, target)

    monkeypatch.setattr(os, "replace", fail_index)
    with pytest.raises(ProjectError, match="模拟索引写入失败.*已恢复"):
        import_design(*args, operation="apply", expected_plan_sha256=plan["plan_sha256"])
    assert persistent_files(Path(root)) == original and not (Path(root) / "smart-ui/sources/images").exists()


def test_preview_does_not_create_a_missing_project(tmp_path):
    missing = tmp_path / "absent"
    with pytest.raises(ProjectError, match="找不到 SmartUI 项目"):
        import_design(ProjectStore(), str(missing), "unknown", {"first": _page()})
    assert not missing.exists()


def test_geometry_and_content_changes_affect_only_the_actual_users_and_keep_public_images(draft, tmp_path):
    store, root, revision, image = draft
    layouts = {"main": _page(), "shared": _page(), "other": _page(image_node(asset_id="other"))}
    first = _import_images(store, root, revision, layouts, {"button": image, "other": image})
    public = store.set_public_images(root, first["revision"], ["button"])
    built = store.rebuild_pages(root, public["revision"], list(layouts))
    sliced = {"mode": "nine_slice", "content_rect": {"x": 1, "y": 1, "width": 6, "height": 4},
              "borders": {"left": 2, "top": 2, "right": 2, "bottom": 2}}
    page = {"main": _page()}
    options = {"replace_image_ids": ["button"]}
    args = store, root, built["revision"], page, {"button": image | {"geometry": sliced}}
    plan = import_design(*args, **options)
    assert plan["affected_layout_ids"] == plan["stale_layout_ids"] == ["main", "shared"]
    assert store.get_page_build(root, "shared")["is_current"]
    changed = import_design(*args, **options, operation="apply", expected_plan_sha256=plan["plan_sha256"])
    assert changed["images"]["button"]["status"] == "replace"
    assert changed["layouts"]["main"]["status"] == "unchanged"
    assert changed["stale_layout_ids"] == plan["stale_layout_ids"]
    assert store.get_page_build(root, "other")["is_current"]
    assert not store.get_page_build(root, "shared")["is_current"]
    replacement = _image(tmp_path / "new.png", "blue")
    updated = _import_images(store, root, changed["revision"], page, {"button": replacement}, **options)
    assert updated["stale_layout_ids"] == ["main", "shared"]
    state = store.context(root)["data"]
    assert state["public_image_ids"] == ["button"] and state["images"]["button"]["geometry"] == sliced
    assert Path(state["images"]["button"]["path"]).read_bytes() == Path(replacement["source_path"]).read_bytes()
    renamed = _import_images(store, root, updated["revision"], page, {"button": replacement | {"name": "新名称"}},
                             **options)
    assert renamed["revision"] != updated["revision"] and not renamed["affected_layout_ids"]
    assert not renamed["stale_layout_ids"]


def test_new_slice_borders_must_fit_smaller_instances_on_pages_outside_the_batch(draft):
    store, root, revision, image = draft
    layouts = {"main": _page(), "small": _page(image_node("badge", width=3, height=3)),
               "unrelated": _page(image_node(asset_id="icon"))}
    first = _import_images(store, root, revision, layouts, {"button": image, "icon": image})
    # 无关页面缺少自己的文件时，不应阻止检查和更新共享图素。
    Path(store.get_image(root, "icon")["image"]["path"]).unlink()
    before = persistent_files(Path(root))
    sliced = {"mode": "nine_slice", "content_rect": {"x": 0, "y": 0, "width": 8, "height": 6},
              "borders": {"left": 2, "top": 2, "right": 2, "bottom": 2}}
    args = store, root, first["revision"], {"main": layouts["main"]}
    for operation in ("plan", "apply"):
        with pytest.raises(ProjectError, match="small.*badge.*button.*固定边"):
            import_design(*args, {"button": image | {"geometry": sliced}},
                          replace_image_ids=["button"], operation=operation)
        assert persistent_files(Path(root)) == before
    compatible = sliced | {"borders": dict.fromkeys(sliced["borders"], 1)}
    result = _import_images(*args, {"button": image | {"geometry": compatible}}, replace_image_ids=["button"])
    assert result["affected_layout_ids"] == ["main", "small"]


def test_import_keeps_tint_in_the_editable_layout_and_rejects_invalid_values(draft):
    store, root, revision, image = draft
    source = {"id": "draft/toolbar", "version": "3"}
    for tint in ({"color": "#ffaa11", "opacity": 2}, {"color": "red", "opacity": 1}, {}):
        with pytest.raises(ProjectError, match="tint"):
            import_design(store, root, revision, {"main": _page(image_node(tint=tint))}, {"button": image})
    layout = _page(image_node(tint={"color": "#89bce4", "opacity": 0.8}), source=source)
    _import_images(store, root, revision, {"main": layout}, {"button": image})
    saved = store.get_layout(root, "main")["layout"]
    assert source.items() <= saved["source"].items()
    assert saved["definition"]["nodes"][0]["tint"] == {"color": "#89BCE4", "opacity": 0.8}


def test_source_cannot_be_erased_or_replaced_implicitly(draft):
    store, root, revision, image = draft
    origin = {"id": "draft/menu", "version": "1"}
    first = _import_images(store, root, revision, {"main": _page(source=origin)}, {"button": image})
    args = store, root, first["revision"]
    unchanged = import_design(*args, {"main": _page()}, operation="apply")
    assert unchanged["revision"] == first["revision"] and unchanged["layouts"]["main"]["status"] == "unchanged"
    with pytest.raises(ProjectError, match="source.*project_save_layout"):
        import_design(*args, {"main": _page(name="新稿")}, replace_layout_ids=["main"], operation="apply")
    newer = {"main": _page(source=origin | {"version": "2"})}
    with pytest.raises(ProjectError, match="replace_layout_ids"):
        import_design(*args, newer)
    next_version = import_design(*args, newer, replace_layout_ids=["main"], operation="apply")
    assert next_version["layouts"]["main"]["status"] == "replace" and not next_version["affected_layout_ids"]
    assert store.get_layout(root, "main")["layout"]["source"]["version"] == "2"


def test_component_exports_cannot_be_replaced_or_reused_when_stale(exported_project, tmp_path):
    store, context = exported_project
    root = context["project_root"]
    with pytest.raises(ProjectError, match="button.*project_export_assets"):
        import_design(store, root, context["revision"], {"first": _page()}, {"button": _image(tmp_path / "copy.png")},
                      replace_image_ids=["button"], operation="apply")
    changed = record_sample_run(store, context, "second", (0, 60, 255, 255))
    before = persistent_files(Path(root))
    with pytest.raises(ProjectError, match="first.*资产来源未就绪.*button"):
        import_design(store, root, changed["revision"], {"first": _page()}, operation="apply")
    assert persistent_files(Path(root)) == before


def test_replacement_preserves_the_node_used_as_a_design_basis_and_its_size(exported_project):
    store, context = exported_project
    root = context["project_root"]
    first = import_design(store, root, context["revision"], {"main": _page(image_node("base"))}, operation="apply")
    design = {"basis": {"layout_id": "main", "node_id": "base"}, "width": 18, "height": 12}
    dependent = store.define_component(root, first["revision"], "plate", "底板",
                                       {"program_id": "drawing", "design": design})
    args = store, root, dependent["revision"]
    options = {"replace_layout_ids": ["main"], "operation": "apply"}
    before = persistent_files(Path(root))
    for invalid in (_page(), _page(image_node("base", width=20)), _page(image_node("base"), width=70)):
        with pytest.raises(ProjectError, match="1×.*plate.*main/base"):
            import_design(*args, {"main": invalid}, **options)
    assert persistent_files(Path(root)) == before
    moved = import_design(*args, {"main": _page(image_node("base", x=10))}, **options)
    assert moved["layouts"]["main"]["status"] == "replace"
    assert store.get_layout(root, "main")["layout"]["definition"]["nodes"][0]["x"] == 10


def test_bound_instance_cannot_be_removed_or_switched_to_another_control(exported_project):
    store, context = exported_project
    root = context["project_root"]
    builder = UnityBuildStore(UnityStore(store), FakeCli())
    define_image(builder, root, "primary", event=True)
    define_image(builder, root, "secondary", event=True)
    instance = {"id": "use", "kind": "control", "control_id": "primary", "parameters": {},
                "x": 2, "y": 2, "width": 18, "height": 12}
    first = import_design(store, root, context["revision"], {"main": _page(instance)}, operation="apply")
    bindings = {"use": {"click": "confirm"}}
    builder.set_bindings(root, builder.context(root)["revision"], "main", bindings)
    args = store, root, first["revision"]
    options = {"replace_layout_ids": ["main"], "operation": "apply"}
    before = persistent_files(Path(root))
    for invalid in (_page(), _page(instance | {"control_id": "secondary"})):
        with pytest.raises(ProjectError, match="main.*use.*project_set_unity_bindings"):
            import_design(*args, {"main": invalid}, **options)
    assert persistent_files(Path(root)) == before
    import_design(*args, {"main": _page(instance | {"x": 10})}, **options)
    assert builder.context(root)["construction"]["bindings"]["main"] == bindings and not builder.cli.calls


def test_text_is_measured_in_one_browser_and_overflow_on_last_page_stops_publication(typography_project, label,
                                                                                    monkeypatch):
    from playwright.sync_api import BrowserType

    store, context = typography_project
    root = context["project_root"]
    original = persistent_files(Path(root))
    launches = []
    launch = BrowserType.launch

    def count(*args, **kwargs):
        launches.append(True)
        return launch(*args, **kwargs)

    monkeypatch.setattr(BrowserType, "launch", count)
    content = {k: v for k, v in label.items() if k not in ("x", "y")}
    group = {"id": "title", "kind": "group", "x": 0, "y": 0, "width": 64, "height": 40,
             "layout": {"direction": "row", "align": "center"},
             "children": [content | {"width": "content", "wrap": False}]}
    layouts = {"first": _page(group), "last": _page(label | {"width": 4, "wrap": False})}
    with pytest.raises(ProjectError, match="last.*label.*超出文本框"):
        import_design(store, root, context["revision"], layouts, operation="apply")
    assert len(launches) == 1 and persistent_files(Path(root)) == original
    with pytest.raises(ProjectError, match="last.*missing"):
        import_design(store, root, context["revision"], {"last": _page(label | {"text_style_id": "missing"})})
    assert len(launches) == 1
