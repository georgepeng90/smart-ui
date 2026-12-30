"""只读检查已有界面，完整快照留在目标工程本机目录。"""

from collections import Counter
import hashlib
import json
import re

from .layout import ProjectLayout
from .projects import ProjectStore
from .unity_cli import UnityCliClient


def _layout(project_root):
    layout = ProjectLayout(ProjectStore._root(project_root))
    if not layout.is_unity:
        raise ValueError(f"需要 Unity 工程根目录：{project_root}")
    return layout


def _page(offset, limit):
    if offset < 0 or not 1 <= limit <= 200:
        raise ValueError("offset 必须非负，limit 范围为 1 到 200")


def _snapshot_path(layout, key):
    if not re.fullmatch("[0-9a-f]{64}", key):
        raise ValueError("snapshot_id 必须为检查返回的完整摘要")
    return layout.resolve(f".smartui/temp/unity-inspections/{key}.json")


def _save(layout, record):
    payload = json.dumps(record, ensure_ascii=False, allow_nan=False, indent=2).encode("utf-8")
    key = hashlib.sha256(payload).hexdigest()
    path = _snapshot_path(layout, key)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists() or path.read_bytes() != payload:
        path.write_bytes(payload)
    return key, str(path)


def read_snapshot(layout, key):
    path = _snapshot_path(layout, key)
    payload = path.read_bytes()
    if hashlib.sha256(payload).hexdigest() != key:
        raise ValueError(f"检查记录被修改，请重新采集：{path}")
    return json.loads(payload)


def _summary(node):
    row = {k: node[k] for k in ("path", "id", "order", "active_self", "active_chain")}
    row["components"] = ["<missing>" if c.get("missing") else c["type"] for c in node["components"]]
    image = node.get("image")
    if image:
        sprite = image.get("effective_sprite") or {}
        row["image"] = {k: image[k] for k in ("enabled", "effective_enabled", "color", "type", "raycast_target")}
        row["image"]["sprite"] = sprite.get("name")
    return row


def inspect_ui(project_root, *, prefab_path=None, hierarchy_path=None, root_path="", offset=0, limit=40):
    _page(offset, limit)
    layout = _layout(project_root)
    if prefab_path is not None:
        if not prefab_path.startswith("Assets/") or not prefab_path.endswith(".prefab"):
            raise ValueError("prefab_path 必须为 Assets/ 下的 .prefab 相对路径")
        path = layout.resolve(prefab_path)
        if not path.is_file():
            raise ValueError(f"Prefab 不存在：{path}")
        kind, request = "prefab", {"prefab_path": prefab_path}
    else:
        if not hierarchy_path or not hierarchy_path.startswith("/") or not hierarchy_path.strip("/ "):
            raise ValueError("hierarchy_path 必须为以 / 开头的完整层级路径")
        kind, request = "instance", {"hierarchy_path": hierarchy_path}
    request["root_path"] = root_path or "."
    with ProjectStore._lock(layout.root):
        result = UnityCliClient().inspect_ui(layout.root, request)
        snapshot = result.get(kind)
        if not isinstance(snapshot, dict) or not snapshot.get("nodes"):
            raise ValueError(f"未返回目标 {kind} 的节点：{request}")
        record = {"kind": kind, "request": request, "is_playing": result["is_playing"],
                  "screen": result.get("screen"), **snapshot}
        nodes = record["nodes"]
        rows = [_summary(n) for n in nodes[offset:offset + limit]]
        key, path = _save(layout, record)
    return {"snapshot_id": key, "snapshot_path": path, "kind": kind, "request": request,
            "is_playing": record["is_playing"], "screen": record["screen"],
            "node_count": len(nodes), "offset": offset, "nodes": rows}


def _value_changes(before, after, prefix=""):
    if before == after:
        return
    if isinstance(before, dict) and isinstance(after, dict):
        # 资源及对象引用整体展示，便于追踪替换、丢失和文件改名。
        if not ("file_id" in before or "path" in before and "type" in before):
            for key in sorted(before.keys() | after.keys()):
                yield from _value_changes(before.get(key), after.get(key), prefix + "." + key)
            return
    yield prefix.lstrip("."), before, after


def _component_map(node, by_path):
    groups = Counter()
    components = {}
    for entry in node["components"]:
        name = "<missing>" if entry.get("missing") else entry["type"]
        groups[name] += 1
        key = f"{name}[{groups[name]}]"
        fields = {k: v for k, v in entry.items() if k not in ("id", "type", "references")}
        if not by_path and "id" in entry:
            fields["id"] = entry["id"]
        fields["references"] = {r["property"]: ({"missing": True} if r.get("missing") else r["target"])
                                for r in entry.get("references", [])}
        components[key] = fields
    return components


def _fields(node, by_path):
    values = {k: v for k, v in node.items() if k not in ("id", "parent", "components")}
    if not by_path:
        values["parent"] = node.get("parent")
    values["components"] = _component_map(node, by_path)

    def normalize(value):
        if isinstance(value, list):
            return [normalize(v) for v in value]
        if isinstance(value, dict):
            # 同一资产内的引用比较持久标识，改名不代表换绑。不同实例使用目标路径。
            omit = ()
            if "node_id" in value:
                omit = ("id", "node_id") if by_path else ("path",)
            return {k: normalize(v) for k, v in value.items() if k not in omit}
        return value

    return normalize(values)


def _risk(field, old, new):
    if field in ("active_self", "active_chain") and new is True:
        return "activated"
    if field == "image.enabled" and new is True:
        return "image_enabled"
    if field in ("order", "path", "parent"):
        return "hierarchy_changed"
    if field == "image.raycast_target" and new is True:
        return "raycast_enabled"
    if field.endswith(".enabled") and new is True:
        return "component_enabled"
    if field.startswith(("mask", "rect_mask", "image.maskable", "canvas_group")):
        return "visibility_changed"
    if field.startswith("prefab_source"):
        return "prefab_source_changed"
    if field.startswith("button") or ".references" in field or "event" in field:
        return "binding_changed"
    if field.startswith("components.") and (field.endswith(".id") or old is None or new is None):
        return "component_changed"
    return None


def compare_snapshots(before, after):
    # 同一资源内的 fileID 可跨改名、移动保持。不同实例不能依赖会话内 ID。
    same_prefab = (before["kind"] == after["kind"] == "prefab" and
                   before["nodes"][0]["id"] == after["nodes"][0]["id"])
    key = "id" if same_prefab else "path"

    def index(snapshot):
        rows = {}
        for node in [*snapshot.get("ancestors", []), *snapshot["nodes"]]:
            identity = node[key]
            if not identity or identity in rows:
                raise ValueError(f"无法按 {key} 唯一定位节点：{identity}，请缩小检查范围")
            rows[identity] = node
        return rows

    left, right = index(before), index(after)
    changes = []
    for identity in dict.fromkeys([*left, *right]):
        old, new = left.get(identity), right.get(identity)
        path = (new or old)["path"]
        if old is None or new is None:
            changes.append({"path": path, "field": "node", "before": _summary(old) if old else None,
                            "after": _summary(new) if new else None, "review": "node_added" if new else "node_removed"})
            continue
        for field, a, b in _value_changes(_fields(old, not same_prefab), _fields(new, not same_prefab)):
            changes.append({"path": path, "field": field, "before": a, "after": b, "review": _risk(field, a, b)})
    changes.sort(key=lambda row: row["review"] is None)
    return key, changes


def compare_ui(project_root, before_id, after_id, offset=0, limit=50):
    _page(offset, limit)
    layout = _layout(project_root)
    with ProjectStore._lock(layout.root):
        before, after = (read_snapshot(layout, key) for key in (before_id, after_id))
    match_by, changes = compare_snapshots(before, after)
    return {"before": before["request"], "after": after["request"], "match_by": match_by, "count": len(changes),
            "review_counts": dict(Counter(c["review"] for c in changes if c["review"])),
            "offset": offset, "changes": changes[offset:offset + limit]}
