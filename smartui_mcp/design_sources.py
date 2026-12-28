"""记录可编辑页面对应的设计来源，保留导入后在项目内做过的修改。"""

import re

from .projects import ProjectError, _text, spec_sha256


def _content_digest(page):
    return spec_sha256({"name": page["name"], "layout_sha256": page["sha256"]})


def _check_identity(value, fields, label):
    if not isinstance(value, dict) or value.keys() != fields:
        raise ProjectError(f"{label} 需要且只接受字段 {', '.join(sorted(fields))}")
    for key in ("id", "version"):
        _text(value[key], f"{label}.{key}")


def imported_layout(page, source):
    """来源版本不参与渲染摘要。原稿摘要只用于比较同一稿件和后续本地修改。"""
    if source is None:
        return page
    _check_identity(source, {"id", "version"}, f"页面 {page['id']} 的 source")
    return {**page, "source": {**source, "imported_sha256": _content_digest(page)}}


def validate_source(page):
    source = page["source"]
    label = f"页面 {page['id']} 的 source"
    _check_identity(source, {"id", "version", "imported_sha256"}, label)
    if not isinstance(source["imported_sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", source["imported_sha256"]):
        raise ProjectError(f"{label}.imported_sha256 必须是有效的原稿摘要")


def same_import(existing, candidate):
    """相同来源和内容重复导入时，沿用当前页面，包括已经提取的控件实例。"""
    return existing == candidate or (existing is not None and "source" in candidate
                                     and existing.get("source") == candidate["source"])


def layout_summary(page):
    result = {"name": page["name"], "width": page["definition"]["width"], "height": page["definition"]["height"]}
    if "source" in page:
        source = page["source"]
        result["source"] = {"id": source["id"], "version": source["version"],
                            "modified_locally": source["imported_sha256"] != _content_digest(page)}
    return result
