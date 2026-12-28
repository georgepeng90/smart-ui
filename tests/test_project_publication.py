"""核对页面发布所需的控件展开范围、文档和持久化结果。"""

import os
from pathlib import Path
from unittest.mock import patch

import pytest

from smartui_mcp import page_layouts, projects
from smartui_mcp.projects import ProjectError, ProjectStore
from smartui_mcp.unity import DOCUMENT
from test_compositions import text_node
from test_control_pages import control, page_with_button
from test_page_layouts import exported_project, image_node, label, project_font, save, typography_project, typography_spec
from test_publication import persistent_files
from test_review_workflow import compare, project


def test_save_expands_only_the_page_being_validated_and_returns_the_published_layout(page_with_button):
    store, saved, *_ = page_with_button
    root = saved["project_root"]
    other = save(store, saved, [control("other", x=0, y=0)], layout_id="other")
    with (
        patch.object(page_layouts, "expand_preview_controls", wraps=page_layouts.expand_preview_controls) as expand,
        patch.object(projects, "map_state_paths", wraps=projects.map_state_paths) as paths,
    ):
        updated = save(store, other, [control("accept", x=4, y=2)])
    assert [call.args[1][0]["id"] for call in expand.call_args_list] == ["accept"]
    assert sum(call.args[1].__name__ == "resolve" for call in paths.call_args_list) == 1
    assert ProjectStore().get_layout(root, "screen") == {
        key: updated[key] for key in ("project_root", "revision", "layout")}
    assert updated["layout"]["definition"]["nodes"][0]["x"] == 4
    assert "reuse_suggestions" in updated


def test_full_result_updates_comparison_and_style_guidance_without_expanding_pages_for_docs(page_with_button):
    store, saved, *_ = page_with_button
    root = saved["project_root"]
    result = compare(store, saved)
    key = result["comparison"]["id"]
    with patch.object(page_layouts, "expand_preview_controls", wraps=page_layouts.expand_preview_controls) as expand:
        updated = store.update_style(root, result["revision"], "调整参考规则", [], {"outline": 2}, [])
    assert expand.call_count == 1
    assert updated == ProjectStore().context(root)
    assert updated["data"]["typography_usage"]["button-label"] == [{"layout_id": "screen", "node_id": "accept/label"}]
    assert updated["data"]["comparisons"][key]["is_current"]
    component = updated["data"]["components"]["sample"]
    assert component["style_review"] and not component["needs_review"]
    docs = Path(root) / "smart-ui/docs"
    summary = (docs / "components.md").read_text(encoding="utf-8")
    assert "需要复查：否" in summary and "风格规则或参考有变化" in summary
    assert "(<../previews/components/sample.png>)" in summary
    assert "../../Assets/Fonts/fixture.ttf" in (docs / "typography.md").read_text(encoding="utf-8")


def test_page_and_control_usage_are_rolled_back_together_on_publication_failure(page_with_button, monkeypatch):
    store, saved, *_ = page_with_button
    root = Path(saved["project_root"])
    before = persistent_files(root)
    document = root / "smart-ui" / DOCUMENT
    assert "实例 `accept`" in document.read_text(encoding="utf-8")
    replace = os.replace

    def fail_layout(source, destination):
        if destination == root / "smart-ui/layouts/screen.json":
            raise OSError("模拟页面发布失败")
        replace(source, destination)

    with monkeypatch.context() as changes:
        changes.setattr(os, "replace", fail_layout)
        with pytest.raises(ProjectError, match="模拟页面发布失败.*已恢复"):
            save(store, saved, [image_node()])
    assert persistent_files(root) == before
    updated = save(store, saved, [image_node()])
    assert "实例 `accept`" not in document.read_text(encoding="utf-8")
    assert ProjectStore().context(str(root))["revision"] == updated["revision"]


def test_batch_rebuild_publishes_each_page_without_recomputing_the_project_context(exported_project):
    store, current = exported_project
    root = current["project_root"]
    first = save(store, current, [image_node()], layout_id="first")
    second = save(store, first, [image_node()], layout_id="second")
    with patch.object(store, "_context", wraps=store._context) as context:
        result = store.rebuild_pages(root, second["revision"], ["first", "second"])
    context.assert_not_called()
    reopened = ProjectStore().context(root)
    assert reopened["revision"] == result["revision"]
    assert result["completed_layout_ids"] == ["first", "second"]
    assert all(reopened["data"]["page_status"][key]["is_current"] for key in ("first", "second"))
