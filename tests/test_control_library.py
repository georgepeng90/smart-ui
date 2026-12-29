"""使用临时项目、合成图像和字体验证控件库的只读查询。"""

from pathlib import Path
from unittest.mock import patch

from PIL import Image
import pytest

from smartui_mcp import browser_preview, control_library, image_assets, typography
from smartui_mcp.projects import ProjectError, ProjectStore
from smartui_mcp.unity import UnityStore
from smartui_mcp.unity_builds import UnityBuildStore
from smartui_mcp.unity_contract import ControlDefinition
from test_compositions import text_node
from test_page_layouts import exported_project, project_font, typography_project, typography_spec
from test_review_workflow import project
from test_unity import BUTTON_GUID, BUTTON_PATH, button_definition, handoff_request, write_prefab
from test_unity_builds import catalog_validations, expect_single_catalog_read
from test_unity_recipes import definition, node, recipe, slot


def snapshot(root):
    return {file.relative_to(root): (file.read_bytes(), file.stat().st_mtime_ns)
            for file in Path(root).rglob("*") if file.is_file()}


def image_control(asset, *, required=False):
    public = definition(name="操作图标", description="用于主要操作", control_type="icon",
                        layout={"min_width": 100, "max_width": 100, "min_height": 20, "max_height": 20},
                        slots={"art": slot("image")}, parameters={"picture": {
                            "slot_id": "art", "property": "asset_id", "value_type": "asset_id",
                            "required": required, "description": "替换图案"}})
    drawing = recipe(node("image", "artwork", asset_id=asset),
                     slots={"art": {"node_id": "artwork", "component": "image"}})
    return public, drawing


@pytest.fixture
def library(tmp_path):
    root = str(tmp_path / "project")
    projects = ProjectStore()
    context = projects.create(root, "sample", "样例项目")
    for key, color in (("primary", "red"), ("alternate", "blue")):
        file = tmp_path / f"{key}.png"
        with Image.new("RGB", (10, 2), color) as image:
            image.save(file)
        context = projects.register_image(root, context["revision"], key, "图标底图", str(file),
                                          {"kind": "imported", "description": "合成样片"})
    context = projects.set_public_images(root, context["revision"], ["primary"])
    store = UnityStore(projects)
    builder = UnityBuildStore(store)
    public, drawing = image_control("primary")
    public["preview_asset_id"] = "primary"
    saved = builder.define_recipe(root, None, "symbol", drawing, public)
    variant = {"kind": "variant", "overrides": [{"node_id": "artwork", "property": "asset_id", "value": "alternate"}]}
    saved = builder.define_recipe(root, saved["revision"], "choice", variant, definition(base_control_id="symbol"),
                                  saved["registry_revision"])
    wrapper = recipe(node("control", "inner", control_id="choice", parameters={"picture": "primary"}))
    builder.define_recipe(root, saved["revision"], "wrapper", wrapper, definition(dependencies=["choice"]),
                          saved["registry_revision"])
    projects.save_layout(root, context["revision"], "page", "示例页面", 100, 20, "#000000",
                         [node("control", "outer", control_id="wrapper", parameters={})])
    return root, store


def test_empty_library_has_no_registry_or_construction_side_effects(tmp_path):
    root = str(tmp_path / "project")
    projects = ProjectStore()
    context = projects.create(root, "sample", "样例项目")
    before = snapshot(root)
    result = UnityStore(projects).search_reusable(root, "")
    assert result["source_revision"] == context["revision"]
    assert result["registry_revision"] is None and result["construction_revision"] is None
    assert not result["images"] and not result["controls"] and snapshot(root) == before


def test_digest_identifies_image_candidates_without_approving_arbitrary_button_heights(library):
    root, store = library
    entry = store.search_reusable(root, "", image_scope="project")["images"]["alternate"]
    digest = entry["sha256"]
    assert not store.search_reusable(root, digest)["images"]
    result = store.search_reusable(root, digest.upper(), image_scope="project", width=100, height=20)
    assert set(result["images"]) == {"alternate"}
    assert result["images"]["alternate"]["geometry_fit"]["fits"]
    assert not result["controls"]
    from smartui_mcp.control_library import _image_fit
    geometry = {"mode": "horizontal", "content_rect": {"x": 1, "y": 2, "width": 64, "height": 90},
                "borders": {"left": 12, "top": 0, "right": 12, "bottom": 0}}
    image = {"width": 66, "height": 94}
    assert _image_fit(image, geometry, {"width": 606, "height": 90})["image_size"] == [608, 94]
    assert not _image_fit(image, geometry, {"width": 606, "height": 150})["fits"]


def test_image_scope_and_direct_uses_without_repeated_page_scans(library, monkeypatch):
    root, store = library
    before = snapshot(root)
    public = store.search_reusable(root, "")
    assert public["image_scope"] == "public"
    assert set(public["images"]) == {"primary"}
    assert public["images"]["primary"]["is_public"]
    assert public["images"]["primary"]["uses"] == [{"layout_id": "page", "node_id": "outer/inner/artwork"}]
    assert public["controls"]["symbol"]["uses"] == [{"kind": "control", "control_id": "choice"}]
    assert public["controls"]["choice"]["uses"] == [{"kind": "control", "control_id": "wrapper"}]
    assert public["controls"]["wrapper"]["uses"] == [{"kind": "layout", "page_id": "page", "instance_id": "outer"}]

    scans, checked = [], []
    walk = control_library.iter_layout_nodes
    verify = image_assets.verify_image_record

    def count_scans(nodes):
        if nodes[0]["id"] == "outer":
            scans.append("page")
        yield from walk(nodes)

    def count_files(record):
        checked.append(record["id"])
        verify(record)

    monkeypatch.setattr(control_library, "iter_layout_nodes", count_scans)
    monkeypatch.setattr(image_assets, "verify_image_record", count_files)
    result = store.search_reusable(root, "", image_scope="project")
    assert scans == ["page"]
    assert sorted(checked) == ["alternate", "primary"]
    assert not result["images"]["alternate"]["is_public"]
    assert result["images"]["alternate"]["uses"] == []
    assert store.search_reusable(root, "合成样片", image_scope="project")["images"] == result["images"]
    assert snapshot(root) == before


def test_one_catalog_per_operation_and_new_revision_visible_after_publish(library):
    root, store = library
    with (expect_single_catalog_read(root),
          patch.object(ControlDefinition, "model_validate", wraps=ControlDefinition.model_validate) as parse):
        found = store.search_reusable(root, "")
        assert parse.call_count == len(found["controls"]) == 3
    with expect_single_catalog_read(root):
        checked = store.inspect_control(root, "wrapper")
        assert checked["preview_status"] == "ready"
    with expect_single_catalog_read(root):
        current = store.context(root)
    public = current["controls"]["symbol"]["definition"] | {"description": "弹窗操作图标"}
    with patch.object(control_library, "control_uses", wraps=control_library.control_uses) as uses:
        saved = store.define_control(root, current["revision"], "symbol", public)
        uses.assert_called_once()
    assert saved["revision"] != checked["registry_revision"]
    with expect_single_catalog_read(root):
        updated = store.search_reusable(root, "弹窗操作图标")
    assert updated["registry_revision"] == saved["revision"]
    assert updated["controls"]["symbol"]["definition"] == public


def test_page_update_and_derived_document_reuse_the_same_catalog(library):
    root, store = library
    before = store.context(root)
    with catalog_validations() as validate:
        store.projects.save_layout(root, before["source_revision"], "page", "示例页面", 100, 20, "#000000",
                                   [node("control", "new", control_id="choice", parameters={})])
        validate.assert_called_once()
    after = store.context(root)
    assert after["revision"] == before["revision"]
    assert after["controls"]["choice"]["uses"][-1] == {"kind": "layout", "page_id": "page", "instance_id": "new"}


def test_search_and_inspect_resolve_inheritance_and_return_reusable_page_node(library):
    root, store = library
    before = snapshot(root)
    for query in ("主要操作", "ICON", " PICTURE ", "替换图案", "asset_id"):
        assert "symbol" in store.search_reusable(root, query)["controls"]
    result = store.search_reusable(root, "替换图案", width=100, height=20)
    assert set(result["controls"]) == {"symbol", "choice"}
    choice = result["controls"]["choice"]
    assert choice["recipe_status"] == "resolved" and choice["recipe_kind"] == "variant"
    assert choice["preview_status"] == "not_checked" and choice["unity_validation"] == "not_performed"
    assert choice["file_status"] == "not_registered" and choice["size_match"]
    assert choice["parameter_defaults"] == {"picture": "alternate"}
    assert choice["effective_definition"]["parameters"]["picture"]["required"] is False
    assert choice["design_size"] == {"width": 100, "height": 20}
    assert result["controls"]["symbol"]["preview_path"] == store.projects.get_image(root, "primary")["image"]["path"]

    checked = store.inspect_control(root, "choice")
    for revision in ("source_revision", "registry_revision", "construction_revision"):
        assert checked[revision] and checked[revision] == result[revision]
    assert checked["preview_status"] == "ready" and checked["size_match"] is None
    assert checked["blockers"] == [] and checked["asset_issues"] == {}
    assert checked["recipe"]["kind"] == "variant"
    assert checked["resolved_recipe"]["nodes"][0]["asset_id"] == "alternate"
    assert checked["dependencies"] == {"control_ids": ["symbol"], "asset_ids": ["alternate"],
                                       "component_ids": [], "text_style_ids": []}
    assert checked["instance"] == node("control", "instance", control_id="choice", parameters={})
    expanded = store.inspect_control(root, "wrapper")
    assert expanded["dependencies"]["control_ids"] == ["choice", "symbol"]
    assert expanded["preview_status"] == "ready" and snapshot(root) == before

    changed = store.inspect_control(root, "choice", parameters={"picture": "primary"}, width=100, height=20)
    assert changed["instance"]["parameters"] == {"picture": "primary"}
    assert changed["parameter_defaults"] == {"picture": "alternate"}
    saved = store.projects.save_layout(root, changed["source_revision"], "another", "实例复用", 100, 20, "#000000",
                                       [changed["instance"]])
    assert saved["layout"]["definition"]["nodes"] == [changed["instance"]]


def test_required_image_must_be_explicit_even_when_it_matches_the_default(exported_project):
    projects, context = exported_project
    root = context["project_root"]
    store = UnityStore(projects)
    public, drawing = image_control("button", required=True)
    UnityBuildStore(store).define_recipe(root, None, "action", drawing, public)
    before = snapshot(root)
    blocked = store.inspect_control(root, "action", parameters={})
    assert blocked["preview_status"] == "blocked" and blocked["instance"] is None
    assert blocked["parameter_defaults"] == {"picture": "button"}
    assert blocked["missing_parameters"] == ["picture"]
    assert blocked["blockers"][0]["code"] == "missing_parameters"
    checked = store.inspect_control(root, "action", parameters={"picture": "button"})
    assert checked["preview_status"] == "ready" and checked["missing_parameters"] == []
    assert checked["instance"]["parameters"] == {"picture": "button"}
    assert snapshot(root) == before


def test_registration_and_prefab_checks_do_not_imply_a_preview(tmp_path):
    root = tmp_path / "project"
    projects = ProjectStore()
    projects.create(str(root), "sample", "样例项目")
    store = UnityStore(projects)
    entry = store.define_control(str(root), None, "button", button_definition())
    write_prefab(root, BUTTON_PATH, BUTTON_GUID)
    registered = store.register_prefab(str(root), entry["revision"], "button", BUTTON_PATH, BUTTON_GUID, {"label": 700})
    store.prepare_handoff(str(root), registered["revision"], "sample", handoff_request())
    before = snapshot(root)
    result = store.inspect_control(str(root), "button", parameters={"caption": "A"}, width=100, height=36)
    assert result["construction_revision"] is None and result["recipe_status"] == "missing"
    assert result["file_status"] == "file_checked" and result["unity_validation"] == "not_performed"
    assert result["instance"] is None and result["size_match"] is None
    assert result["preview_status"] == "blocked" and result["blockers"][0]["code"] == "missing_recipe"
    assert [item["kind"] for item in result["uses"]] == ["handoff", "handoff"]
    assert snapshot(root) == before
    (root / BUTTON_PATH).write_text("changed", encoding="utf-8")
    invalid = store.search_reusable(str(root), "button")["controls"]["button"]
    assert invalid["file_status"] == "invalid" and invalid["issue"]["code"] == "prefab_invalid"


def test_fixed_design_size_invalid_inputs_and_invalid_instance_parameters(library):
    root, store = library
    before = snapshot(root)
    for operation in (store.inspect_control, store.search_reusable):
        for width, height in ((10, None), (None, 20), (False, 20), (0, 20), (10, 2.1)):
            with pytest.raises(ProjectError, match="width 和 height"):
                operation(root, "symbol", width=width, height=height)
    with pytest.raises(ProjectError, match="image_scope"):
        store.search_reusable(root, "", image_scope="unknown")
    with pytest.raises(ProjectError, match="控件不存在"):
        store.inspect_control(root, "missing")
    with pytest.raises(ProjectError, match="parameters"):
        store.inspect_control(root, "symbol", parameters=[])
    assert store.search_reusable(root, "symbol", width=99, height=20)["controls"]["symbol"]["size_match"] is False
    result = store.inspect_control(root, "symbol", width=99, height=20)
    assert not result["size_match"] and result["preview_status"] == "blocked"
    assert result["instance"] is None
    assert result["blockers"][0]["code"] == "size_mismatch" and "100×20" in result["blockers"][0]["message"]
    for parameters, text in (({"unknown": "A"}, "未公开"), ({"picture": 2}, "picture"), ({"picture": "gone"}, "gone")):
        invalid = store.inspect_control(root, "symbol", parameters=parameters)
        assert invalid["preview_status"] == "blocked" and text in invalid["blockers"][0]["message"]
        assert invalid["instance"] is None
    assert snapshot(root) == before


def test_broken_image_only_blocks_instances_that_use_it(library):
    root, store = library
    path = Path(store.projects.get_image(root, "alternate")["image"]["path"])
    path.write_bytes(b"changed")
    before = snapshot(root)
    result = store.search_reusable(root, "", image_scope="project")
    issue = result["images"]["alternate"]["file_issue"]
    assert "SHA-256" in issue and result["controls"]["choice"]["asset_issues"]["alternate"]["file_issue"] == issue
    blocked = store.inspect_control(root, "choice")
    assert blocked["preview_status"] == "blocked" and "SHA-256" in blocked["blockers"][0]["message"]
    assert blocked["instance"] is None
    assert store.inspect_control(root, "choice", parameters={"picture": "primary"})["preview_status"] == "ready"
    assert store.inspect_control(root, "wrapper")["preview_status"] == "ready"
    assert snapshot(root) == before


def test_stale_export_blocks_preview_even_when_file_is_intact(exported_project):
    projects, context = exported_project
    root = context["project_root"]
    store = UnityStore(projects)
    public, drawing = image_control("button")
    UnityBuildStore(store).define_recipe(root, None, "action", drawing, public)
    projects.update_style(root, context["revision"], "", [], {"outline": 4}, [])
    before = snapshot(root)
    result = store.inspect_control(root, "action")
    assert result["dependencies"]["component_ids"] == ["sample"]
    issue = result["asset_issues"]["button"]
    assert issue["file_issue"] is None and issue["source_issue"]["reason"] == "component_inputs_changed"
    assert result["preview_status"] == "blocked" and result["blockers"][0]["code"] == "source_stale"
    assert result["instance"] is None
    assert issue["source_issue"]["action"] in result["blockers"][0]["message"]
    assert snapshot(root) == before


def test_search_defers_font_checks_and_inspection_requires_explicit_text(typography_project, monkeypatch):
    projects, context = typography_project
    root = context["project_root"]
    store = UnityStore(projects)
    text = {"id": "title", "kind": "text", "width": "content", "height": 30, "text": "A",
            "align": "center", "wrap": False, "overflow": "error", "text_style_id": "button-label"}
    drawing = recipe(text, slots={"label": {"node_id": "title", "component": "text"}})
    drawing.update(height=30, root_layout={"direction": "row"})
    UnityBuildStore(store).define_recipe(root, None, "label", drawing, button_definition())
    before = snapshot(root)

    def unexpected(*args, **kwargs):
        pytest.fail("搜索或缺参时不应加载字体或启动浏览器")

    with monkeypatch.context() as checks:
        checks.setattr(typography, "validate_font", unexpected)
        checks.setattr(browser_preview, "measure_text_widths", unexpected)
        summary = store.search_reusable(root, "caption")["controls"]["label"]
        assert summary["required_parameters"] == ["caption"]
        assert summary["parameter_defaults"] == {"caption": "A"}
        result = store.inspect_control(root, "label")
        assert result["preview_status"] == "blocked" and result["missing_parameters"] == ["caption"]
        assert result["blockers"][0]["code"] == "missing_parameters"
        assert result["parameter_defaults"] == {"caption": "A"} and result["instance"] is None
    checked = store.inspect_control(root, "label", parameters={"caption": "A A"})
    assert checked["preview_status"] == "ready" and checked["instance"]["parameters"] == {"caption": "A A"}
    invalid = store.inspect_control(root, "label", parameters={"caption": "B"})
    assert invalid["preview_status"] == "blocked" and "缺少字符" in invalid["blockers"][0]["message"]
    assert invalid["instance"] is None
    too_long = store.inspect_control(root, "label", parameters={"caption": "A" * 20})
    assert too_long["preview_status"] == "blocked" and "width" in too_long["blockers"][0]["message"]
    assert too_long["instance"] is None
    assert snapshot(root) == before
