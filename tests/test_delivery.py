"""用临时项目核对静态试排、构建条件和只读边界。"""

from pathlib import Path
from unittest.mock import patch

from PIL import Image
import pytest

from smartui_mcp import browser_preview, delivery, image_assets, page_layouts, unity
from smartui_mcp.delivery import check_delivery
from smartui_mcp.projects import ProjectError
from smartui_mcp.unity import REGISTRY
from smartui_mcp.unity_builds import CONSTRUCTION, UnityBuildStore
from test_compositions import text_node
from test_control_library import snapshot
from test_control_pages import control
from test_export_workflow import export_item
from test_page_layouts import image_node, label, project_font, save, typography_spec
from test_review_workflow import record_sample_run
from test_unity import BUTTON_GUID, BUTTON_PATH, WRAPPER_GUID, WRAPPER_PATH, write_prefab
from test_unity_builds import (builder_project, define_image, expect_single_catalog_read, exported_project,
                               prepare, prepared_result, project, write_result)
from test_unity_recipes import definition, recipe, slot


def test_mixed_targets_are_checked_individually_under_one_lock_without_publication(builder_project):
    root, store, builder, cli = builder_project
    define_image(builder, root, "button", event=True)
    builder.unity.define_control(root, builder.unity.context(root)["revision"], "draft", definition())
    saved = save(store, store.context(root), [
        control("start", "button", x=2, y=2, width=18, height=12),
        control("next", "button", x=24, y=2, width=18, height=12)])
    save(store, saved, [image_node()], layout_id="button")
    versions = builder.context(root)
    before = snapshot(root)
    with (expect_single_catalog_read(root),
          patch.object(store, "_lock", wraps=store._lock) as lock,
          patch.object(builder, "_ensure_idle", wraps=builder._ensure_idle) as idle,
          patch.object(delivery, "collect_issues", wraps=delivery.collect_issues) as diagnose):
        report = check_delivery(builder, root, ["absent", "draft", "button"], ["screen", "missing", "button"])
    assert lock.call_count == idle.call_count == 1
    assert diagnose.call_count == 1 and diagnose.call_args.args[-2:] == ([], ["screen"])
    for field in ("revision", "source_revision", "registry_revision"):
        assert report[field] == versions[field]
    assert report["unity_execution"] == report["runtime_validation"] == "not_performed"
    controls, pages = report["controls"], report["pages"]
    assert controls["absent"]["unity_issues"][0]["code"] == "control_missing"
    assert controls["draft"]["preview_issues"][0]["code"] == "missing_recipe"
    assert pages["missing"]["unity_issues"][0]["code"] == "page_missing"
    for entry in (controls["button"], pages["button"]):
        assert entry["preview_status"] == "ready" and entry["unity_status"] == "ready_to_plan"
        assert entry["preview_issues"] == entry["unity_issues"] == entry["dependency_control_ids"] == []
        assert not {"request", "request_id", "nodes", "layout_tree"}.intersection(entry)
    screen = pages["screen"]
    assert screen["preview_status"] == "ready" and screen["unity_status"] == "blocked"
    assert screen["dependency_control_ids"] == ["button"]
    assert [(item["instance_id"], item["slot_id"]) for item in screen["unity_issues"]
            if item["code"] == "binding_missing"] == [("start", "click"), ("next", "click")]
    assert any(issue.get("control_id") == "button" and issue["code"] == "not_registered"
               for issue in screen["unity_issues"])
    assert len(screen["unity_issues"]) == len({issue["message"] for issue in screen["unity_issues"]})
    assert not cli.calls and snapshot(root) == before


def test_shared_control_and_image_are_checked_once_per_delivery_with_independent_page_results(builder_project):
    root, store, builder, cli = builder_project
    define_image(builder, root, "button")
    create = prepare(builder, root, ["button"])
    cli.callback = lambda _, path: write_result(path, prepared_result(path, ["created"]))
    assert builder.execute(root, create["request_id"])["status"] == "completed"
    context = store.context(root)
    page_ids = ["button", "invalid", "other"]
    for page_id in page_ids:
        nodes = [control("tile", "button", x=0, y=0, width=18, height=12),
                 image_node("Root" if page_id == "invalid" else "icon", x=24)]
        context = save(store, context, nodes, layout_id=page_id)
    image = Path(store.get_image(root, "button")["image"]["path"])

    def check_once():
        with (patch.object(image_assets, "_sha256", wraps=image_assets._sha256) as hashes,
              patch.object(page_layouts, "arrange_definition", wraps=page_layouts.arrange_definition) as arrange):
            report = check_delivery(builder, root, ["button"], page_ids)
        hashes.assert_called_once_with(image)
        assert arrange.call_count == 1 + len(page_ids)
        return report

    before = snapshot(root)
    prefab = Path(root) / create["request"]["targets"][0]["path"]
    with (expect_single_catalog_read(root, prefab, prefab.with_suffix(".prefab.meta")),
          patch.object(unity, "verify_prefab", wraps=unity.verify_prefab) as verify):
        report = check_once()
    verify.assert_called_once()
    assert snapshot(root) == before and len(cli.calls) == 1
    pages = report["pages"]
    for target in (report["controls"]["button"], pages["button"], pages["other"]):
        assert target["unity_status"] == "ready_to_plan" and target["preview_status"] == "ready"
    assert pages["invalid"]["preview_status"] == "ready" and pages["invalid"]["unity_status"] == "blocked"
    assert [item["code"] for item in pages["invalid"]["unity_issues"]] == ["reserved_node"]

    original = image.read_bytes()
    image.write_bytes(b"changed")
    changed = check_once()
    for target in (changed["controls"]["button"], *changed["pages"].values()):
        assert target["preview_status"] == target["unity_status"] == "blocked"
        assert "SHA-256" in target["preview_issues"][0]["message"]
        assert any(issue["code"] == "asset_file" and issue["asset_id"] == "button"
                   for issue in target["unity_issues"])
    assert [key for key, page in changed["pages"].items()
            if any(issue["code"] == "reserved_node" for issue in page["unity_issues"])] == ["invalid"]
    image.write_bytes(original)
    assert check_once() == report


def test_rebuildable_control_does_not_authorize_an_unverified_page_dependency(builder_project):
    root, store, builder, cli = builder_project
    define_image(builder, root, "button")
    save(store, store.context(root), [control("tile", "button", x=2, y=2, width=18, height=12)])

    def check_blocked_page(code):
        report = check_delivery(builder, root, ["button"], ["screen"])
        assert report["controls"]["button"]["unity_status"] == "ready_to_plan"
        page = report["pages"]["screen"]
        assert page["preview_status"] == "ready" and page["unity_status"] == "blocked"
        assert any(entry["code"] == code and entry["control_id"] == "button" for entry in page["unity_issues"])

    check_blocked_page("not_registered")
    create = prepare(builder, root, ["button"])
    cli.callback = lambda _, path: write_result(path, prepared_result(path, ["created"]))
    assert builder.execute(root, create["request_id"])["status"] == "completed"
    assert check_delivery(builder, root, ["button"], ["screen"])["pages"]["screen"]["unity_status"] == "ready_to_plan"
    prefab = Path(root) / create["request"]["targets"][0]["path"]
    prefab.write_bytes(prefab.read_bytes() + b"\n# edited\n")
    check_blocked_page("prefab_invalid")
    prefab.unlink()
    check_blocked_page("prefab_invalid")
    assert len(cli.calls) == 1


@pytest.mark.parametrize("controls,pages", [
    ([], []), (["a", "a"], []), ([], ["a", "a"]), ("a", []), ([], [None]), (["../a"], [])])
def test_rejects_invalid_selections_before_reading_a_project(tmp_path, controls, pages):
    with pytest.raises(ProjectError, match="至少选择|control_ids|page_ids"):
        check_delivery(UnityBuildStore(), str(tmp_path), controls, pages)
    assert not list(tmp_path.iterdir())


def test_read_only_check_does_not_create_a_missing_project(tmp_path):
    missing = tmp_path / "missing"
    with pytest.raises(ProjectError, match="项目文件"):
        check_delivery(UnityBuildStore(), str(missing), ["button"], [])
    assert not missing.exists()


def test_page_with_a_missing_control_retains_other_diagnostics_and_does_not_block_other_pages(builder_project):
    root, store, builder, _ = builder_project
    define_image(builder, root, "known", event=True)
    folder = Path(root) / "smart-ui"
    original = {key: (folder / key).read_bytes() for key in (REGISTRY, CONSTRUCTION)}
    define_image(builder, root, "lost")
    saved = save(store, store.context(root), [
        control("first", "lost", x=0, y=0, width=18, height=12),
        control("second", "known", x=20, y=0, width=18, height=12)])
    save(store, saved, [image_node()], layout_id="unrelated")
    # 模拟只同步了页面，控件登记和制作定义仍为保存前的版本。
    for key, data in original.items():
        (folder / key).write_bytes(data)
    pages = check_delivery(builder, root, [], ["screen", "unrelated"])["pages"]
    assert pages["unrelated"]["unity_status"] == "ready_to_plan"
    page = pages["screen"]
    assert page["preview_status"] == page["unity_status"] == "blocked"
    assert page["dependency_control_ids"] == ["known", "lost"]
    assert {issue["code"] for issue in page["unity_issues"]} >= {"control_missing", "binding_missing"}


def test_distinguishes_same_named_nodes_on_separate_nested_controls(builder_project):
    root, store, builder, _ = builder_project
    for key in ("left", "right"):
        versions = builder.context(root)
        builder.define_recipe(root, versions["revision"], key, recipe(image_node("Root", x=0, y=0)),
                              definition(), versions["registry_revision"])
    versions = builder.context(root)
    pair = recipe(control("first", "left", x=0, y=0, width=100, height=20),
                  control("second", "right", x=100, y=0, width=100, height=20)) | {"width": 200}
    builder.define_recipe(root, versions["revision"], "pair", pair,
                          definition(dependencies=["left", "right"]), versions["registry_revision"])
    save(store, store.context(root), [control("row", "pair", x=0, y=0, width=200, height=20)], width=200)
    report = check_delivery(builder, root, ["pair"], ["screen"])
    assert report["controls"]["pair"]["dependency_control_ids"] == ["left", "right"]
    assert report["pages"]["screen"]["dependency_control_ids"] == ["left", "pair", "right"]
    for entry in (report["controls"]["pair"], report["pages"]["screen"]):
        assert entry["preview_status"] == "ready" and entry["unity_status"] == "blocked"
        reserved = [item for item in entry["unity_issues"] if item["code"] == "reserved_node"]
        assert {(item["control_id"], item["node_id"]) for item in reserved} == {("left", "Root"), ("right", "Root")}


def test_preview_follows_actual_instance_images_and_their_sources(builder_project, tmp_path):
    root, store, builder, _ = builder_project
    define_image(builder, root, "button", parameter=True)
    other = tmp_path / "override.png"
    Image.new("RGB", (18, 12), "red").save(other)
    store.register_image(root, store.context(root)["revision"], "other", "替代图", str(other),
                         {"kind": "imported", "description": "合成图像"})
    save(store, store.context(root), [control("start", "button", x=2, y=2, width=18, height=12,
                                             parameters={"art": "other"})])
    record_sample_run(store, store.context(root), "changed", (40, 50, 60, 255))
    report = check_delivery(builder, root, ["button"], ["screen"])
    base = report["controls"]["button"]
    assert base["preview_status"] == base["unity_status"] == "blocked"
    for name in ("preview_issues", "unity_issues"):
        assert any(item["code"] == "source_stale" and item["asset_id"] == "button" for item in base[name])
    assert report["pages"]["screen"]["preview_status"] == "ready"
    Path(store.get_image(root, "other")["image"]["path"]).write_bytes(b"changed")
    page = check_delivery(builder, root, [], ["screen"])["pages"]["screen"]
    assert page["preview_status"] == "blocked" and "SHA-256" in page["preview_issues"][0]["message"]
    assert any(item.get("asset_id") == "other" and item["code"] == "asset_file" for item in page["unity_issues"])


@pytest.mark.parametrize("difference", ["width", "height", "mode", "content_rect", "borders"])
def test_incompatible_sprite_parameter_blocks_the_request_before_unity_writes(builder_project, tmp_path, difference):
    root, store, builder, cli = builder_project
    define_image(builder, root, "button", parameter=True)
    source = tmp_path / "replacement.png"
    size = (8 + int(difference == "width"), 6 + int(difference == "height"))
    with Image.new("RGB", size, "blue") as art:
        art.save(source)
    geometry = export_item()["geometry"]
    if difference == "mode":
        geometry = {"mode": "stretch", "content_rect": geometry["content_rect"]}
    elif difference == "content_rect":
        geometry["content_rect"]["x"] = 0
    elif difference == "borders":
        geometry["borders"]["left"] += 1
    store.register_image(root, store.context(root)["revision"], "other", "替代图", str(source),
                         {"kind": "imported", "description": "合成图像"}, geometry)
    save(store, store.context(root), [control("tile", "button", x=0, y=0, width=18, height=12,
                                             parameters={"art": "other"})])
    before = snapshot(root)
    report = check_delivery(builder, root, [], ["screen"])["pages"]["screen"]
    assert report["preview_status"] == "ready" and report["unity_status"] == "blocked"
    issue = next(item for item in report["unity_issues"] if item["code"] == "sprite_override_geometry")
    assert (issue["page_id"], issue["instance_id"], issue["node_id"]) == ("screen", "tile", "bg")
    assert (issue["original_asset_id"], issue["asset_id"]) == ("button", "other")
    assert difference in issue["differences"]
    with pytest.raises(ProjectError, match=f"tile.*bg.*other.*button.*{difference}"):
        prepare(builder, root, [], ["screen"])
    assert snapshot(root) == before and not cli.calls


def test_variant_compares_replacement_with_base_and_normalizes_implicit_contain(builder_project, tmp_path):
    root, store, builder, cli = builder_project
    context = store.context(root)
    for key, mode in [("base", None), ("same", "contain"), ("other", "stretch")]:
        source = tmp_path / f"{key}.png"
        with Image.new("RGB", (8, 6), "blue") as art:
            art.save(source)
        geometry = {"mode": mode, "content_rect": {"x": 0, "y": 0, "width": 8, "height": 6}} if mode else None
        context = store.register_image(root, context["revision"], key, key, str(source),
                                       {"kind": "imported", "description": "合成图像"}, geometry)
    drawing = recipe(image_node("bg", asset_id="base", x=0, y=0))
    current = builder.define_recipe(root, builder.context(root)["revision"], "card", drawing, definition())
    for key in ["same", "other"]:
        variant = {"kind": "variant", "overrides": [{"node_id": "bg", "property": "asset_id", "value": key}]}
        current = builder.define_recipe(root, current["revision"], key, variant, definition(base_control_id="card"),
                                        expected_registry_revision=current["registry_revision"])
    before = snapshot(root)
    with pytest.raises(ProjectError, match="变体 other.*bg.*mode"):
        prepare(builder, root, ["card", "other"])
    assert snapshot(root) == before and not cli.calls
    assert prepare(builder, root, ["card", "same"], operation="plan")["status"] == "prepared"


def test_external_references_check_files_and_dependencies_without_generating_prefabs(builder_project):
    root, _, builder, cli = builder_project
    unity = builder.unity
    public = unity.define_control(root, None, "part", definition())
    write_prefab(Path(root), BUTTON_PATH, BUTTON_GUID)
    registered = unity.register_prefab(root, public["revision"], "part", BUTTON_PATH, BUTTON_GUID, {})
    drawing = recipe(image_node(x=0, y=0), kind="external")
    saved = builder.define_recipe(root, builder.context(root)["revision"], "wrapper", drawing,
                                  definition(dependencies=["part"]), registered["revision"])
    missing = check_delivery(builder, root, ["wrapper"], [])["controls"]["wrapper"]
    assert missing["unity_status"] == "blocked" and missing["unity_issues"][0]["code"] == "not_registered"
    write_prefab(Path(root), WRAPPER_PATH, WRAPPER_GUID, nested_guid=BUTTON_GUID)
    unity.register_prefab(root, saved["registry_revision"], "wrapper", WRAPPER_PATH, WRAPPER_GUID, {})
    before = snapshot(root)
    with (expect_single_catalog_read(root),
          patch.object(builder, "_request", side_effect=AssertionError("外部引用不能作为生成目标"))):
        controls = check_delivery(builder, root, ["part", "wrapper"], [])["controls"]
    assert controls["part"]["unity_status"] == "registered_only"
    assert controls["part"]["preview_status"] == "blocked"
    assert controls["part"]["preview_issues"][0]["code"] == "missing_recipe"
    assert controls["wrapper"]["recipe_kind"] == "external"
    assert controls["wrapper"]["preview_status"] == "ready"
    assert controls["wrapper"]["unity_status"] == "external_reference"
    assert controls["wrapper"]["dependency_control_ids"] == ["part"]
    assert not cli.calls and snapshot(root) == before
    (Path(root) / BUTTON_PATH).write_text("changed", encoding="utf-8")
    changed = check_delivery(builder, root, ["wrapper"], [])["controls"]["wrapper"]
    assert changed["unity_status"] == "blocked" and changed["preview_status"] == "ready"
    assert any(issue["control_id"] == "part" and issue["code"] == "prefab_invalid" for issue in changed["unity_issues"])


def test_real_browser_measures_all_text_with_one_session_and_isolates_overflow(builder_project, typography_spec, label):
    root, store, builder, _ = builder_project
    context = store.update_typography(root, store.context(root)["revision"], typography_spec)
    saved = save(store, context, [label | {"text": "AAAAAA", "wrap": False}], layout_id="overflow")
    save(store, saved, [label], layout_id="fits")
    text = {key: value for key, value in label.items() if key not in ("x", "y")}
    drawing = recipe(text | {"width": "content", "wrap": False}) | {"height": 30, "root_layout": {"direction": "row"}}
    builder.define_recipe(root, builder.context(root)["revision"], "caption", drawing, definition())
    before = snapshot(root)
    with (patch.object(delivery, "measure_page", wraps=delivery.measure_page) as measure,
          patch.object(browser_preview, "measure_text_widths", wraps=browser_preview.measure_text_widths) as widths):
        report = check_delivery(builder, root, ["caption"], ["overflow", "fits"])
    widths.assert_called_once()
    session = widths.call_args.kwargs["preview"]
    assert session is not None and measure.call_count == 3
    assert all(call.kwargs["preview"] is session for call in measure.call_args_list)
    assert report["controls"]["caption"]["preview_status"] == report["pages"]["fits"]["preview_status"] == "ready"
    overflow = report["pages"]["overflow"]
    assert overflow["preview_status"] == "blocked" and "超出文本框" in overflow["preview_issues"][0]["message"]
    for entry in (report["controls"]["caption"], *report["pages"].values()):
        assert entry["unity_status"] == "blocked"
        assert any(issue.get("text_style_id") == "button-label" and issue["code"] == "font_mapping"
                   for issue in entry["unity_issues"])
    assert snapshot(root) == before


def test_resizable_layout_reports_the_actual_unity_anchor_error(builder_project):
    root, store, builder, _ = builder_project
    drawing = {"kind": "base", "width": 18, "height": 12, "root_layout": {"direction": "row"},
               "nodes": [{"kind": "image", "asset_id": "button", "id": "bg", "width": "fill", "height": 12}],
               "slots": {}, "button": None}
    builder.define_recipe(root, builder.context(root)["revision"], "panel", drawing, definition())
    save(store, store.context(root), [control("tile", "panel", x=0, y=0, width=50, height=12)])
    page = check_delivery(builder, root, [], ["screen"])["pages"]["screen"]
    assert page["preview_status"] == "ready" and page["unity_status"] == "blocked"
    assert any("tile/bg" in issue["message"] and "锚点" in issue["message"] for issue in page["unity_issues"])


def test_jpeg_can_be_previewed_but_cannot_be_copied_to_a_png_sprite(builder_project, tmp_path):
    root, store, builder, cli = builder_project
    file = tmp_path / "art.jpg"
    with Image.new("RGB", (18, 12), "blue") as image:
        image.save(file)
    current = store.register_image(root, store.context(root)["revision"], "art", "蓝色", str(file),
                                   {"kind": "imported", "description": "对照图片"})
    save(store, current, [image_node(asset_id="art")])
    page = check_delivery(builder, root, [], ["screen"])["pages"]["screen"]
    assert page["preview_status"] == "ready" and page["unity_status"] == "blocked"
    assert page["unity_issues"][0]["code"] == "sprite_format"
    with pytest.raises(ProjectError, match="art.*PNG"):
        prepare(builder, root, [], ["screen"])
    assert not cli.calls and not (Path(root) / "smart-ui/unity/operations").exists()


def test_pending_operation_blocks_only_unity_plans(builder_project):
    root, store, builder, _ = builder_project
    define_image(builder, root, "button")
    save(store, store.context(root), [image_node()])
    with patch.object(builder, "_ensure_idle", side_effect=ProjectError("尚未核对的请求")) as idle:
        report = check_delivery(builder, root, ["button"], ["screen"])
    idle.assert_called_once()
    for entry in (report["controls"]["button"], report["pages"]["screen"]):
        assert entry["preview_status"] == "ready" and entry["unity_status"] == "blocked"
        assert entry["unity_issues"] == [{"code": "unity_operation_pending", "message": "尚未核对的请求"}]


@pytest.mark.parametrize("recover_registration", [False, True])
def test_verify_evidence_requires_current_target_inputs_and_an_intact_receipt(builder_project, recover_registration):
    root, store, builder, cli = builder_project
    define_image(builder, root, "button")
    registry = Path(root) / "smart-ui" / REGISTRY
    unregistered = registry.read_bytes()
    create = prepare(builder, root, ["button"])
    cli.callback = lambda _, path: write_result(path, prepared_result(path, ["created"]))
    assert builder.execute(root, create["request_id"])["status"] == "completed"
    # 不影响受管属性的文件变化可通过复验，登记摘要会随复验成功而更新。
    output = Path(root) / create["request"]["targets"][0]["path"]
    output.write_bytes(output.read_bytes() + b"\n")
    if recover_registration:
        registry.write_bytes(unregistered)
    verify = prepare(builder, root, ["button"], operation="verify")
    cli.callback = lambda _, path: write_result(path, prepared_result(path, ["verified"], write_files=False))
    request_id = verify["request_id"]
    assert builder.execute(root, request_id)["status"] == "completed"
    save(store, store.context(root), [image_node()], layout_id="button")
    before = snapshot(root)
    report = check_delivery(builder, root, ["button"], ["button"], verify_request_ids=[request_id, create["request_id"]])
    assert report["controls"]["button"]["matched_verify_request_ids"] == [request_id]
    assert "matched_verify_request_ids" not in report["pages"]["button"]
    assert [issue["request_id"] for issue in report["verification_issues"]] == [create["request_id"]]
    assert report["unity_execution"] == "not_performed" and snapshot(root) == before
    output.write_bytes(output.read_bytes() + b"\n")
    report = check_delivery(builder, root, ["button"], [], verify_request_ids=[request_id])
    assert "matched_verify_request_ids" not in report["controls"]["button"]
    assert report["verification_issues"][0]["id"] == "button"
    Path(verify["request_path"]).with_name("result.json").write_bytes(b"{}")
    report = check_delivery(builder, root, ["button"], [], verify_request_ids=[request_id])
    assert "摘要已改变" in report["verification_issues"][0]["message"]
    assert len(cli.calls) == 2


@pytest.mark.parametrize("kind", ["sprites", "base"])
def test_pending_writes_block_affected_targets_without_modifying_the_marker(builder_project, kind):
    root, store, builder, cli = builder_project
    define_image(builder, root, "button")
    save(store, store.context(root), [image_node()])
    clean = check_delivery(builder, root, ["button"], ["screen"])
    assert clean["controls"]["button"]["unity_status"] == clean["pages"]["screen"]["unity_status"] == "ready_to_plan"
    marker = Path(root) / "smart-ui/unity/import-state" / kind / "button.json.pending"
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_bytes(b'{"path": "Assets/SmartUI/Controls/button.prefab", "before": {}}')
    before = snapshot(root)
    report = check_delivery(builder, root, ["button"], ["screen"])
    target = report["controls"]["button"]
    assert target["unity_status"] == "blocked" and target["unity_issues"][0]["code"] == "pending_write"
    assert report["pages"]["screen"]["unity_issues"] == (target["unity_issues"] if kind == "sprites" else [])
    with pytest.raises(ProjectError, match="未完成的写入"):
        prepare(builder, root, ["button"])
    assert snapshot(root) == before and not cli.calls


def test_combined_receipt_remains_valid_for_the_control_whose_slots_did_not_change(builder_project):
    root, _, builder, cli = builder_project
    targets = {"one": BUTTON_GUID, "two": WRAPPER_GUID}
    for key, guid in targets.items():
        define_image(builder, root, key)
        create = prepare(builder, root, [key])
        cli.callback = lambda _, path: write_result(path, prepared_result(path, ["created"]))
        with patch("test_unity_builds.BUTTON_GUID", guid):
            assert builder.execute(root, create["request_id"])["status"] == "completed"

    def verify(_, path):
        result = prepared_result(path, ["verified", "verified"], write_files=False)
        for item in result["targets"]:
            item["guid"] = targets[item["id"]]
        write_result(path, result)

    cli.callback = verify
    request_id = prepare(builder, root, list(targets), operation="verify")["request_id"]
    assert builder.execute(root, request_id)["status"] == "completed"
    context = builder.context(root)
    changed = context["construction"]["recipes"]["one"] | {"slots": {}}
    builder.define_recipe(root, context["revision"], "one", changed, definition(), context["registry_revision"])
    report = check_delivery(builder, root, list(targets), [], verify_request_ids=[request_id])
    assert report["controls"]["two"]["matched_verify_request_ids"] == [request_id]
    assert "matched_verify_request_ids" not in report["controls"]["one"]
    assert [issue["id"] for issue in report["verification_issues"]] == ["one"]


@pytest.mark.parametrize("configured", [False, True])
def test_early_binding_failure_still_checks_resizing_and_static_text(exported_project, typography_spec, label, configured):
    store, context = exported_project
    root = context["project_root"]
    builder = UnityBuildStore(unity.UnityStore(store))
    if configured:
        builder.configure(root, None, {"fonts": {}})
    typography_spec["styles"]["button-label"]["stroke"] = {"color": "#000000", "opacity": 1, "width": 1}
    context = store.update_typography(root, store.context(root)["revision"], typography_spec)
    declaration = definition(slots={"click": slot("event"), "art": slot("image")})
    drawing = {"kind": "base", "width": 18, "height": 12, "root_layout": {"direction": "row"},
               "nodes": [{"kind": "image", "asset_id": "button", "id": "bg", "width": "fill", "height": 12}],
               "slots": {"click": {"node_id": "root", "component": "button"},
                         "art": {"node_id": "bg", "component": "image"}},
               "button": {"target_graphic": "bg", "states": {}}}
    builder.define_recipe(root, builder.context(root)["revision"], "panel", drawing, declaration)
    save(store, context, [control("tile", "panel", x=0, y=0, width=50, height=12),
                          label | {"y": 15, "text": "A", "wrap": False, "max_lines": 1}])
    entry = check_delivery(builder, root, [], ["screen"])["pages"]["screen"]
    assert entry["preview_status"] == "ready"
    codes = {issue["code"] for issue in entry["unity_issues"]}
    assert ("config_missing" in codes) == (not configured)
    assert {"binding_missing", "font_mapping", "font_effects", "static_geometry", "not_registered"} <= codes
    assert "max_lines" not in codes


def test_static_single_line_does_not_allow_multiline_parameters_or_wrapping(builder_project, typography_spec, label):
    root, store, builder, _ = builder_project
    context = store.update_typography(root, store.context(root)["revision"], typography_spec)
    caption = {"slot_id": "title", "property": "text", "value_type": "string", "required": False, "description": ""}
    drawing = {"kind": "base", "width": 54, "height": 34, "button": None,
               "nodes": [label | {"max_lines": 1, "wrap": False, "text": "A"}],
               "slots": {"title": {"node_id": "label", "component": "text"}}}
    builder.define_recipe(root, builder.context(root)["revision"], "tag", drawing,
                          definition(slots={"title": slot("text")}, parameters={"caption": caption}))
    saved = save(store, context, [control("start", "tag", x=0, y=0, width=54, parameters={"caption": "A\nA"})])
    with pytest.raises(ProjectError, match="start.*label.*max_lines"):
        prepare(builder, root, [], ["screen"], "plan")
    save(store, saved, [label | {"max_lines": 1}])
    with pytest.raises(ProjectError, match="label.*max_lines"):
        prepare(builder, root, [], ["screen"], "plan")
