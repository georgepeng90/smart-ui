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
    original = store.build_layout(root, saved["revision"], "screen")
    other = save(store, original, [image_node()], layout_id="independent")
    built = store.build_layout(root, other["revision"], "independent")
    previous = {path: path.read_bytes() for path in folders.rglob("*") if path.is_file()}
    process = StdioServerParameters(
        command=sys.executable, args=["-m", "smartui_mcp"], cwd=str(Path(__file__).resolve().parents[1]),
        env={**os.environ, "SMARTUI_PHOTOCRAFT_CLI": str(Path(root) / "missing.exe")})

    async def workflow():
        async with project_session(process) as client:
            fields = {"project_root": root, "expected_revision": built["revision"],
                      "expected_registry_revision": None, "expected_construction_revision": None,
                      "layout_id": "screen", "node_id": "first", "control_id": "action",
                      "parameters": {"caption": "first.label.text"}}
            plan = await call_tool(client, "project_extract_control", **fields)
            assert plan["operation"] == "plan" and plan["revision"] == built["revision"]
            assert {path: path.read_bytes() for path in folders.rglob("*") if path.is_file()} == previous
            created = await call_tool(client, "project_extract_control", **fields, operation="apply")
            assert created["recipe"] == plan["recipe"]
            assert created["definition"] == plan["definition"]
        async with project_session(process) as client:
            fields = {"project_root": root, "expected_revision": created["revision"],
                      "expected_registry_revision": created["registry_revision"],
                      "expected_construction_revision": created["construction_revision"], "control_id": "action",
                      "targets": [{"layout_id": "screen", "node_id": "next"}]}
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
