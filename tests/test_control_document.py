"""控件目录中的直接引用与正式布局使用同一次发布结果。"""

import json
import os
from pathlib import Path

import pytest

from smartui_mcp.design_import import import_design
from smartui_mcp.layout import ProjectLayout
from smartui_mcp.projects import ProjectError, _sha
from smartui_mcp.unity import DOCUMENT, REGISTRY, UnityStore
from smartui_mcp.unity_builds import CONSTRUCTION
from test_control_editing import _extract, _group, screen
from test_page_layouts import exported_project, save
from test_review_workflow import project
from test_unity import persistent_files


def _instance(key, x=1):
    return {"kind": "control", "id": key, "control_id": "tile", "width": 18, "height": 12, "x": x, "y": 1,
            "parameters": {}}


def _document(root):
    layout = ProjectLayout(root)
    payload = layout.persistent(DOCUMENT).read_bytes()
    registry = json.loads(layout.persistent(REGISTRY).read_bytes())
    assert registry["document_sha256"] == _sha(payload)
    return payload.decode("utf-8")


def _check_uses(root, created, locations):
    context = UnityStore().context(root)
    assert context["revision"] == created["registry_revision"]
    assert context["controls"]["tile"]["uses"] == [
        {"kind": "layout", "page_id": page, "instance_id": node} for page, node in locations]
    document = _document(root)
    assert [line for line in document.splitlines() if line.startswith("- 正式页面")] == [
        f"- 正式页面 `{page}` / 实例 `{node}`" for page, node in locations]
    assert ("尚无已登记使用位置" in document) == (not locations)


def test_extract_save_rename_and_remove_page_references(screen, monkeypatch):
    editor, root = screen
    created = _extract(editor, root, operation="apply")
    _check_uses(root, created, [("screen", "first")])
    store = editor.projects
    wrapped = _group("box") | {"width": 50, "height": 30, "children": [_instance("left"), _instance("right", 22)]}
    current = save(store, store.context(root), [wrapped])
    _check_uses(root, created, [("screen", "left"), ("screen", "right")])
    with monkeypatch.context() as patch:
        patch.setattr(UnityStore, "_registry_artifacts", lambda *_: pytest.fail("仅改变坐标无需重建控件目录"))
        current = save(store, current, [wrapped | {"x": 4}])
    current = save(store, current, [_instance("renamed")])
    _check_uses(root, created, [("screen", "renamed")])
    save(store, current, [_group("standalone")])
    _check_uses(root, created, [])


@pytest.mark.parametrize("batch", [False, True])
def test_removing_last_instance_updates_registered_catalog_even_without_recipes(screen, batch):
    editor, root = screen
    created = _extract(editor, root, operation="apply")
    ProjectLayout(root).persistent(CONSTRUCTION).unlink()
    _check_uses(root, created, [("screen", "first")])
    store = editor.projects
    nodes = [_group("plain")]
    if batch:
        page = {"name": "页面", "width": 64, "height": 48, "background": "#123456", "nodes": nodes}
        import_design(store, root, created["revision"], {"screen": page},
                      replace_layout_ids=["screen"], operation="apply")
    else:
        save(store, {"project_root": root, "revision": created["revision"]}, nodes)
    _check_uses(root, created, [])


def test_batch_import_updates_all_usage_once_and_rolls_back_with_layout(screen, monkeypatch):
    editor, root = screen
    store = editor.projects
    created = _extract(editor, root, replace_source=False, operation="apply")
    _check_uses(root, created, [])

    def page(key):
        return {"name": key, "width": 64, "height": 48, "background": "#123456", "nodes": [_instance(key)]}

    before = persistent_files(Path(root))
    pages = {"shop": page("pay"), "bag": page("use")}
    render = UnityStore._render
    calls = []

    def record(*args):
        calls.append(None)
        return render(*args)

    monkeypatch.setattr(UnityStore, "_render", staticmethod(record))
    import_design(store, root, created["revision"], pages)
    assert not calls and persistent_files(Path(root)) == before
    saved = import_design(store, root, created["revision"], pages, operation="apply")
    assert len(calls) == 1
    _check_uses(root, created, [("bag", "use"), ("shop", "pay")])
    snapshot = persistent_files(Path(root))
    replace = os.replace
    layout = ProjectLayout(root)

    def fail_page(source, destination):
        if destination == layout.persistent("layouts/shop.json"):
            assert "`buy`" in _document(root)
            raise OSError("页面保存失败")
        replace(source, destination)

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", fail_page)
        with pytest.raises(ProjectError, match="页面保存失败.*已恢复"):
            import_design(store, root, saved["revision"], {"shop": page("buy")},
                          replace_layout_ids=["shop"], operation="apply")
    assert persistent_files(Path(root)) == snapshot
    import_design(store, root, saved["revision"], {"shop": page("buy")},
                  replace_layout_ids=["shop"], operation="apply")
    _check_uses(root, created, [("bag", "use"), ("shop", "buy")])
