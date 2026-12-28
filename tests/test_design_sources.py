"""通过真实 MCP 会话核对交稿、控件提取和同版交稿重放。"""

import asyncio
from copy import deepcopy
import os
from pathlib import Path
import sys

from mcp import StdioServerParameters
from PIL import Image
import pytest

from smartui_mcp.design_sources import imported_layout, same_import, validate_source
from smartui_mcp.projects import ProjectError
from test_compositions import text_node
from test_control_library import snapshot
from test_page_layouts import exported_project, label, project_font, typography_project, typography_spec
from test_review_workflow import call_tool, project, project_session, record_sample_run


def _original(key, text, label):
    background, caption = f"{key}.art", f"{key}.caption"
    group = {"id": key, "kind": "group", "x": 4, "y": 5, "width": 56, "height": 34,
             "layout": {"direction": "absolute"}, "children": [
                 {"id": background, "kind": "image", "asset_id": "bar", "x": 0, "y": 0, "width": 56, "height": 34},
                 label | {"id": caption, "x": 4, "width": 48, "text": text, "wrap": False, "max_lines": 1},
             ]}
    return {"name": key, "width": 64, "height": 48, "background": "#123456", "nodes": [group],
            "checks": {"allow_overlap": [[background, caption]]},
            "unity_adaptation": {background: {"anchor_min": [0, 0], "anchor_max": [1, 1]},
                                 caption: {"anchor_min": [0, 0.5], "anchor_max": [1, 0.5]}},
            "source": {"id": f"collection/{key}", "version": "1"}}


@pytest.mark.parametrize("bad", [[], {}, {"id": "", "version": "1"}, {"id": "draft", "version": True},
                                 {"id": "draft", "version": "1", "token": "disallowed"}])
def test_source_identity_requires_an_explicit_version_without_unrelated_fields(bad):
    with pytest.raises(ProjectError, match="source"):
        imported_layout({"id": "sample", "name": "页", "sha256": "0" * 64}, bad)


def test_source_identity_alone_does_not_hide_changed_content():
    original = {"id": "demo", "name": "页面", "sha256": "0" * 64}
    source = {"id": "original", "version": "1"}
    saved = imported_layout(original, source)
    validate_source(saved)
    local = saved | {"name": "本地修改"}
    assert same_import(local, imported_layout(original, source))
    assert not same_import(local, imported_layout(original | {"sha256": "1" * 64}, source))
    assert not same_import(local, imported_layout(original, source | {"version": "2"}))
    bad = saved | {"source": source | {"imported_sha256": "invalid"}}
    with pytest.raises(ProjectError, match="imported_sha256"):
        validate_source(bad)


def test_import_two_pages_extract_reuse_and_keep_local_edits_on_duplicate_delivery(typography_project, label, tmp_path):
    _, context = typography_project
    root = context["project_root"]
    file = tmp_path / "bar.png"
    with Image.new("RGBA", (12, 8), (25, 80, 150, 255)) as image:
        image.save(file)
    geometry = {"mode": "nine_slice", "content_rect": {"x": 0, "y": 0, "width": 12, "height": 8},
                "borders": {"left": 4, "right": 4, "top": 2, "bottom": 2}}
    data = {"layouts": {"offers": _original("buy", "A", label), "rewards": _original("claim", "A A", label)},
            "images": {"bar": {"source_path": str(file), "name": "背景", "geometry": geometry,
                               "provenance": {"kind": "imported", "description": "交付的底图"}}}}
    process = StdioServerParameters(command=sys.executable, args=["-m", "smartui_mcp"],
                                    cwd=str(Path(__file__).resolve().parents[1]),
                                    env={**os.environ, "SMARTUI_PHOTOCRAFT_CLI": str(tmp_path / "missing.exe")})

    async def workflow():
        async with project_session(process) as client:
            before = snapshot(root)
            original = {"project_root": root, "expected_revision": context["revision"], **data}
            plan = await call_tool(client, "project_import_design", **original)
            assert plan["operation"] == "plan" and snapshot(root) == before
            assert plan["layouts"]["offers"]["reuse_suggestions"]
            imported = await call_tool(client, "project_import_design", **original, operation="apply",
                                       expected_plan_sha256=plan["plan_sha256"])
            assert imported["images"]["bar"]["status"] == "create"
            index = await call_tool(client, "project_context", project_root=root, view="ui")
            assert not index["layouts"]["offers"]["source"]["modified_locally"]
            registry = await call_tool(client, "project_search_reusable", project_root=root, query="bar",
                                       image_scope="project")
            assert registry["images"]["bar"]["geometry"] == geometry
            created = await call_tool(client, "project_extract_control", project_root=root,
                                      expected_revision=imported["revision"], control_id="button.action",
                                      expected_registry_revision=registry["registry_revision"],
                                      expected_construction_revision=registry["construction_revision"],
                                      layout_id="offers", node_id="buy", parameters={"caption": "buy.caption.text"},
                                      size_range={"max_width": 128}, operation="apply")
            await call_tool(client, "project_replace_with_control", project_root=root,
                            expected_revision=created["revision"], control_id=created["control_id"],
                            expected_registry_revision=created["registry_revision"],
                            expected_construction_revision=created["construction_revision"],
                            targets=[{"layout_id": "rewards", "node_id": "claim"}], operation="apply")
        async with project_session(process) as client:
            current = await call_tool(client, "project_get_layout", project_root=root, layout_id="rewards")
            layout = deepcopy(current["layout"]["definition"])
            assert layout["nodes"][0]["parameters"] == {"caption": "A A"}
            layout["nodes"][0]["parameters"]["caption"] = "AA"
            changed = await call_tool(client, "project_save_layout", project_root=root, layout_id="rewards",
                                      expected_revision=current["revision"], name="本地领取", **layout)
            before = snapshot(root)
            options = dict(data, project_root=root, expected_revision=changed["revision"])
            repeat = await call_tool(client, "project_import_design", **options)
            again = await call_tool(client, "project_import_design", **options, operation="apply",
                                    expected_plan_sha256=repeat["plan_sha256"])
            assert all(entry["status"] == "unchanged" for entry in again["layouts"].values())
            assert not again["affected_layout_ids"] and again["revision"] == changed["revision"]
            assert snapshot(root) == before
            latest = await call_tool(client, "project_context", project_root=root, view="ui")
            assert latest["layouts"]["rewards"]["source"] == {"id": "collection/claim", "version": "1",
                                                              "modified_locally": True}
            assert latest["layouts"]["offers"]["source"]["modified_locally"]
            assert latest["layouts"]["rewards"]["name"] == "本地领取"
            rendered = await call_tool(client, "project_build_layout", project_root=root, layout_id="rewards",
                                       expected_revision=again["revision"])
            art, title = rendered["page_build"]["nodes"]
            assert art["geometry"] == geometry and title["text"] == "AA"
            direct = await call_tool(client, "project_register_image", project_root=root,
                                     expected_revision=rendered["revision"], asset_id="another", **data["images"]["bar"])
            assert direct["image"]["geometry"] == geometry

    asyncio.run(workflow())
