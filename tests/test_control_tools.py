"""跨进程检查控件提取、实例替换和重新打开后的实际页面。"""

import asyncio
import os
from pathlib import Path
import sys

import pytest
from mcp import StdioServerParameters

from smartui_mcp.control_editing import ControlEditor
from smartui_mcp.projects import ProjectError
from smartui_mcp.unity import UnityStore
from smartui_mcp.unity_builds import UnityBuildStore
from test_compositions import text_node
from test_export_workflow import export_item
from test_page_layouts import exported_project, image_node, label, project_font, save, typography_project, typography_spec
from test_review_workflow import SAMPLE_DESIGN, call_tool, project, project_session, record_sample_run


def _group(label, key, x, text):
    return {"id": key, "kind": "group", "x": x, "y": 4, "width": 56, "height": 34,
            "layout": {"direction": "absolute"}, "children": [
                image_node(f"{key}.art", x=0, y=0, width=56, height=34),
                label | {"id": f"{key}.label", "text": text, "width": 52, "wrap": False},
            ]}


def test_extract_parameterized_group_and_replace_in_another_process(typography_project, label):
    store, context = typography_project
    root = context["project_root"]
    folders = Path(root) / "smart-ui"
    anchor = {"anchor_min": [0, 0.5], "anchor_max": [1, 0.5], "pivot": [0.5, 0.5]}
    saved = save(store, context, [_group(label, "first", 2, "A"), _group(label, "next", 64, "A A")],
                 width=124, checks={"allow_overlap": [["first.art", "first.label"], ["next.label", "next.art"]]},
                 unity_adaptation={"first.art": anchor, "next.art": anchor, "next": {"pivot": [0, 1]}})
    assert saved["reuse_suggestions"][0]["match"] == "text"
    original = store.build_layout(root, saved["revision"], "screen")
    other = save(store, original, [image_node()], layout_id="independent")
    built = store.build_layout(root, other["revision"], "independent")
    previous = {path: path.read_bytes() for path in folders.rglob("*") if path.is_file()}
    process = StdioServerParameters(
        command=sys.executable, args=["-m", "smartui_mcp"], cwd=str(Path(__file__).resolve().parents[1]),
        env={**os.environ, "SMARTUI_PHOTOCRAFT_CLI": str(Path(root) / "missing.exe")})

    async def workflow():
        async with project_session(process) as client:
            overview = await call_tool(client, "project_context", project_root=root, view="ui", limit=1)
            assert overview["revision"] == built["revision"] and overview["matched"]["layouts"] == 2
            assert len(overview["layouts"]) == 1 and "page_builds" not in overview
            assert overview["text_styles"]["button-label"]["font_size"] == 20
            candidates = await call_tool(client, "project_find_repetitions", project_root=root,
                                         layout_id="screen", node_id="first")
            match = candidates["candidates"][0]
            assert match["count"] == 2 and list(match["parameters"].values()) == ["first.label.text"]
            fields = {"project_root": root, "expected_revision": built["revision"],
                      "expected_registry_revision": None, "expected_construction_revision": None,
                      "layout_id": "screen", "node_id": "first", "control_id": "action",
                      "parameters": {"caption": "first.label.text"}, "size_range": {"max_width": 96}}
            plan = await call_tool(client, "project_extract_control", **fields)
            assert plan["operation"] == "plan" and plan["revision"] == built["revision"]
            assert {path: path.read_bytes() for path in folders.rglob("*") if path.is_file()} == previous
            created = await call_tool(client, "project_extract_control", **fields, operation="apply")
            assert created["recipe"] == plan["recipe"]
            assert created["definition"] == plan["definition"]
            assert created["definition"]["layout"] == {"min_width": 56, "max_width": 96,
                                                       "min_height": 34, "max_height": 34}
        async with project_session(process) as client:
            library = await call_tool(client, "project_search_reusable", project_root=root, query="caption")
            assert library["controls"]["action"]["recipe_status"] == "resolved"
            check = await call_tool(client, "project_inspect_control", project_root=root, control_id="action",
                                    parameters={"caption": "A A"}, width=56, height=34)
            assert check["preview_status"] == "ready" and check["instance"]["parameters"] == {"caption": "A A"}
            assert check["measurements"]["engine"] == "chromium"
            large = await call_tool(client, "project_inspect_control", project_root=root, control_id="action",
                                    parameters={"caption": "A A"}, width=96, height=34)
            assert large["size_match"] and large["preview_status"] == "ready"
            assert large["instance"]["width"] == 96 and large["design_size"]["width"] == 56
            matches = await call_tool(client, "project_search_reusable", project_root=root,
                                      query="caption", width=96, height=34)
            assert matches["controls"]["action"]["size_match"]
            too_long = await call_tool(client, "project_inspect_control", project_root=root, control_id="action",
                                       parameters={"caption": "A" * 40})
            assert too_long["preview_status"] == "blocked"
            assert "instance/first.label" in too_long["blockers"][0]["message"]
            assert check["file_status"] == "not_registered"
            candidates = await call_tool(client, "project_find_repetitions", project_root=root,
                                         layout_id="screen", node_id="next")
            existing = candidates["candidates"][0]["existing_controls"][0]
            assert existing == {"control_id": "action", "targets": [{"layout_id": "screen", "node_id": "next"}]}
            fields = {"project_root": root, "expected_revision": check["source_revision"],
                      "expected_registry_revision": check["registry_revision"],
                      "expected_construction_revision": check["construction_revision"], **existing}
            plan = await call_tool(client, "project_replace_with_control", **fields)
            assert plan["replacements"][0]["instance"]["parameters"] == {"caption": "A A"}
            changed = await call_tool(client, "project_replace_with_control", **fields, operation="apply")
            current = await call_tool(client, "project_get_layout", project_root=root, layout_id="screen")
            assert current["revision"] == changed["revision"]
            definition = current["layout"]["definition"]
            assert [node["control_id"] for node in definition["nodes"]] == ["action", "action"]
            assert definition["unity_adaptation"] == {"next": {"pivot": [0, 1]}}
            result = await call_tool(client, "project_build_layout", project_root=root,
                                     expected_revision=changed["revision"], layout_id="screen")
            page = result["page_build"]
            assert page["files"]["overview"]["sha256"] == original["page_build"]["files"]["overview"]["sha256"]
            assert page["unity_adaptation"]["next/first.art"] == anchor
            assert ["next/first.art", "next/first.label"] in page["checks"]["allow_overlap"]
            recipe = created["recipe"]
            recipe["nodes"][1]["text"] = "AA"
            await call_tool(client, "project_define_unity_recipe", project_root=root, control_id="action",
                            expected_revision=changed["construction_revision"], recipe=recipe)
            dependencies = await call_tool(client, "project_page_dependencies", project_root=root)
            assert dependencies["pages"]["screen"]["stale_reasons"] == ["unity_controls_changed"]
            assert dependencies["pages"]["independent"]["stale_reasons"] == []

    asyncio.run(workflow())


def test_extract_validates_public_size_range_before_replacing_the_group(exported_project):
    store, context = exported_project
    root = context["project_root"]
    group = {"id": "tile", "kind": "group", "x": 0, "y": 0, "width": 18, "height": 12,
             "layout": {"direction": "absolute"}, "children": [image_node("art", x=0, y=0)]}
    saved = save(store, context, [group])
    editor = ControlEditor(UnityBuildStore(UnityStore(store)))
    args = (root, saved["revision"], None, None, "screen", "tile", "badge", {})
    for bounds in ({"min_width": 19, "max_width": None}, {"max_width": 10}, {"min_height": True},
                   {"width": 35}, {"max_height": 0}, []):
        with pytest.raises(ProjectError):
            editor.extract(*args, operation="apply", size_range=bounds)
        assert store.get_layout(root, "screen")["revision"] == saved["revision"]
    planned = editor.extract(*args, size_range={"max_width": None})
    assert planned["definition"]["layout"] == {"min_width": 18, "max_width": None, "min_height": 12, "max_height": 12}


def test_ui_context_returns_project_rules_and_only_matching_index_entries(typography_project, label, monkeypatch):
    store, context = typography_project
    root = context["project_root"]
    first = save(store, context, [label], layout_id="intro", name="说明")
    second = save(store, first, [label], layout_id="menu", name="菜单")

    def fail_on_full_context(*_):
        pytest.fail("页面索引不应展开所有构建、对照和使用记录")

    monkeypatch.setattr(store, "_context", fail_on_full_context)
    overview = store.ui_context(root, limit=1, offset=1)
    assert overview["revision"] == second["revision"]
    assert overview["style"] == context["data"]["style"]
    assert overview["ui_settings"] == context["data"]["ui_settings"]
    assert overview["layouts"] == {"menu": {"name": "菜单", "width": 64, "height": 48}}
    assert overview["matched"] == {"components": 1, "text_styles": 1, "layouts": 2}
    assert not overview["text_styles"] and not overview["components"]
    assert list(store.ui_context(root, " MENU ")["layouts"]) == ["menu"]
    assert list(store.ui_context(root, "短按钮")["text_styles"]) == ["button-label"]
    assert list(store.ui_context(root, "样片")["components"]) == ["sample"]
    for values in ({"limit": 101}, {"limit": 0}, {"offset": -1}):
        with pytest.raises(ProjectError, match="limit"):
            store.ui_context(root, **values)


@pytest.mark.parametrize("basis_type", ["component", "atlas", "export", "root"])
def test_replacement_preserves_design_bases_used_by_other_assets(project, tmp_path, basis_type):
    store, context = project
    root = context["project_root"]
    imported = store.register_image(root, context["revision"], "source", "原始图素", str(tmp_path / "reference.png"),
                                    {"kind": "imported", "description": "布局样片"})
    group = {"id": "tile", "kind": "group", "x": 2, "y": 2, "width": 6, "height": 4,
             "layout": {"direction": "absolute"},
             "children": [image_node("art", asset_id="source", x=0, y=0, width=6, height=4)]}
    saved = save(store, imported, [group])
    basis = {"layout_id": "screen", "node_id": "tile" if basis_type == "root" else "art"}
    design = SAMPLE_DESIGN | {"basis": basis}
    if basis_type == "atlas":
        design = {"sprites": {"hero": design | {"x": 0, "y": 0}}}
    spec = {"program_id": "drawing", "width": 8, "height": 6, "design": design}
    updated = store.define_component(root, saved["revision"], "sample", "图素", spec)
    if basis_type == "export":
        run = record_sample_run(store, updated, "layout-basis", (10, 20, 30, 255))
        exported = store.export_assets(root, run["revision"], "sample", [export_item()])
        updated = store.define_component(root, exported["revision"], "sample", "图素", spec | {"design": SAMPLE_DESIGN})

    editor = ControlEditor(UnityBuildStore(UnityStore(store)))
    args = (root, updated["revision"], None, None, "screen", "tile", "badge", {})
    if basis_type == "root":
        editor.extract(*args, operation="apply")
        assert store.get_layout(root, "screen")["layout"]["definition"]["nodes"][0]["kind"] == "control"
        return
    source = {"component": "组件 sample", "atlas": "图集元素 hero", "export": "导出资产 button"}[basis_type]
    for operation in ("plan", "apply"):
        with pytest.raises(ProjectError, match=f"{source}.*screen/art"):
            editor.extract(*args, operation=operation)
    assert store.context(root)["revision"] == updated["revision"]
    assert not (Path(root) / "smart-ui/unity/registry.json").exists()
    editor.extract(*args, operation="apply", replace_source=False)
    assert store.get_layout(root, "screen")["layout"] == saved["layout"]
