using System;
using System.Collections.Generic;
using System.Linq;
using System.Reflection;
using Newtonsoft.Json.Linq;
using UnityEditor;
using UnityEditor.SceneManagement;
using UnityEngine;
using UnityEngine.Events;
using UnityEngine.UI;
using Object = UnityEngine.Object;

namespace SmartUI.UGUI.Editor
{
    // Runs in memory through Unity CLI. Read the imported asset directly so no
    // prefab instance, preview scene or business lifecycle is created.
    public sealed class InspectUGUI
    {
        readonly Transform root;
        readonly bool isAsset;

        InspectUGUI(Transform root)
        {
            this.root = root;
            isAsset = EditorUtility.IsPersistent(root);
        }

        public static object Main(string requestJson)
        {
            var request = JObject.Parse(requestJson);
            string prefabPath = (string)request["prefab_path"];
            string hierarchyPath = (string)request["hierarchy_path"];
            string relative = (string)request["root_path"];
            if (string.IsNullOrEmpty(relative))
                relative = ".";
            if (prefabPath == null && hierarchyPath == null)
                throw new ArgumentException("Provide prefab_path or hierarchy_path.");

            var result = new JObject { ["is_playing"] = Application.isPlaying };
            if (prefabPath != null)
            {
                if (!prefabPath.StartsWith("Assets/", StringComparison.Ordinal) ||
                    !prefabPath.EndsWith(".prefab", StringComparison.OrdinalIgnoreCase) ||
                    prefabPath.Contains('\\') || prefabPath.Split('/').Any(InvalidSegment))
                    throw new ArgumentException($"Invalid prefab_path '{prefabPath}'.");
                var prefab = AssetDatabase.LoadAssetAtPath<GameObject>(prefabPath);
                if (prefab == null || !PrefabUtility.IsPartOfPrefabAsset(prefab))
                    throw new ArgumentException($"Prefab not found at '{prefabPath}'.");
                result["prefab"] = Capture(prefab.transform, relative);
            }
            if (hierarchyPath != null)
            {
                // Include inactive roots and DontDestroyOnLoad, excluding prefab stages.
                var roots = Resources.FindObjectsOfTypeAll<Transform>().Where(t =>
                    t.parent == null && t.gameObject.scene.isLoaded &&
                    !EditorSceneManager.IsPreviewScene(t.gameObject.scene));
                var target = Resolve(roots, hierarchyPath.StartsWith("/") ? hierarchyPath.Substring(1) : hierarchyPath);
                result["instance"] = Capture(target, relative);
                result["screen"] = new JObject
                {
                    ["width"] = Screen.width,
                    ["height"] = Screen.height,
                    ["safe_area"] = Bounds(Screen.safeArea)
                };
            }
            return result;
        }

        static bool InvalidSegment(string part) => part.Length == 0 || part == "." || part == "..";

        static Transform Resolve(IEnumerable<Transform> candidates, string path)
        {
            Transform match = null;
            foreach (var part in path.Split('/'))
            {
                if (InvalidSegment(part))
                    throw new ArgumentException($"Invalid hierarchy path '{path}'.");
                var matches = candidates.Where(t => t.name == part).Take(2).ToArray();
                if (matches.Length == 0)
                    throw new ArgumentException($"Cannot find '{part}' in '{path}'.");
                if (matches.Length > 1)
                    throw new ArgumentException($"Ambiguous name '{part}' in '{path}'.");
                match = matches[0];
                candidates = match.Cast<Transform>();
            }
            return match;
        }

        internal static JObject Capture(Transform target, string relative)
        {
            var selected = relative == "." ? target : Resolve(target.Cast<Transform>(), relative);
            var view = new InspectUGUI(selected);
            var ancestors = new Stack<Transform>();
            for (var p = selected.parent; p != null; p = p.parent)
                ancestors.Push(p);
            return new JObject
            {
                ["root_path"] = relative,
                ["ancestors"] = new JArray(ancestors.Select(view.Node)),
                ["nodes"] = new JArray(selected.GetComponentsInChildren<Transform>(true).Select(view.Node))
            };
        }

        string PathOf(Transform t)
        {
            if (t == root)
                return ".";
            var names = new Stack<string>();
            while (t != null && t != root)
            {
                names.Push(t.name);
                t = t.parent;
            }
            return (t == null ? "/" : "") + string.Join("/", names);
        }

        static string Identity(Object obj, JObject asset = null)
        {
            if (EditorUtility.IsPersistent(obj) && AssetDatabase.TryGetGUIDAndLocalFileIdentifier(
                obj,
                out string guid,
                out long fileId) && !string.IsNullOrEmpty(guid) && fileId != 0)
            {
                if (asset != null)
                {
                    asset["guid"] = guid;
                    asset["file_id"] = fileId;
                }
                return $"{guid}:{fileId}";
            }
            return $"session:{obj.GetInstanceID()}";
        }

        static JObject Asset(Object value)
        {
            if (value == null)
                return null;
            var asset = new JObject { ["name"] = value.name, ["path"] = AssetDatabase.GetAssetPath(value) };
            asset["id"] = Identity(value, asset);
            return asset;
        }

        JObject Reference(Object value)
        {
            if (value == null)
                return null;
            var t = value is Component c ? c.transform : (value as GameObject)?.transform;
            var target = t == null || (EditorUtility.IsPersistent(t) && t.root != root.root)
                ? Asset(value)
                : new JObject { ["path"] = PathOf(t), ["id"] = Identity(value), ["node_id"] = Identity(t.gameObject) };
            target["type"] = value.GetType().FullName;
            return target;
        }

        JObject Node(Transform t)
        {
            var go = t.gameObject;
            bool active = go.activeSelf;
            for (var p = t.parent; active && p != null; p = p.parent)
                active = p.gameObject.activeSelf;
            var components = new JArray();
            var node = new JObject
            {
                ["path"] = PathOf(t),
                ["name"] = go.name,
                ["id"] = Identity(go),
                ["parent"] = t.parent == null ? null : Identity(t.parent.gameObject),
                ["order"] = t.GetSiblingIndex(),
                ["active_self"] = go.activeSelf,
                ["active_in_hierarchy"] = go.activeInHierarchy,
                ["active_chain"] = active,
                ["layer"] = go.layer,
                ["components"] = components
            };
            var source = PrefabUtility.GetCorrespondingObjectFromSource(go);
            if (source != null)
                node["prefab_source"] = Asset(source);
            if (t is RectTransform rect)
                node["rect"] = Layout(rect);
            foreach (var c in go.GetComponents<Component>())
            {
                if (c == null)
                {
                    components.Add(new JObject { ["type"] = "<missing>", ["missing"] = true });
                    continue;
                }
                var info = new JObject { ["type"] = c.GetType().FullName, ["id"] = Identity(c) };
                components.Add(info);
                if (c is Behaviour behaviour)
                    info["enabled"] = behaviour.enabled;
                if (c is MonoBehaviour)
                {
                    using var data = new SerializedObject(c);
                    JArray clicks = null;
                    if (c is Button button)
                    {
                        clicks = new JArray();
                        node["button"] = new JObject
                        {
                            ["enabled"] = button.enabled,
                            ["interactable"] = button.interactable,
                            ["target_graphic"] = Reference(button.targetGraphic),
                            ["on_click"] = clicks
                        };
                    }
                    ReadBindings(
                        data,
                        info,
                        clicks);
                    if (c is Image image)
                        node["image"] = ReadImage(
                            image,
                            data,
                            active);
                }
                switch (c)
                {
                    case Canvas canvas:
                        node["canvas"] = ReadCanvas(canvas);
                        break;
                    case CanvasGroup group:
                        node["canvas_group"] = new JObject
                        {
                            ["enabled"] = group.enabled,
                            ["alpha"] = group.alpha,
                            ["interactable"] = group.interactable,
                            ["blocks_raycasts"] = group.blocksRaycasts,
                            ["ignore_parent_groups"] = group.ignoreParentGroups
                        };
                        break;
                    case Mask mask:
                        node["mask"] = new JObject { ["enabled"] = mask.enabled, ["show_graphic"] = mask.showMaskGraphic };
                        break;
                    case RectMask2D mask2D:
                        node["rect_mask"] = new JObject
                        {
                            ["enabled"] = mask2D.enabled,
                            ["padding"] = Vector(mask2D.padding),
                            ["softness"] = new JArray(mask2D.softness.x, mask2D.softness.y)
                        };
                        break;
                }
            }
            return node;
        }

        // No text, parameter values or other script data leave the Editor.
        void ReadBindings(
            SerializedObject data,
            JObject info,
            JArray clicks)
        {
            const string calls = ".m_PersistentCalls.m_Calls.Array.data[";
            const string target = ".m_Target";
            var references = new JArray();
            var events = new JArray();
            var visited = new HashSet<long>();
            using var field = data.GetIterator();
            bool descend = true;
            while (field.Next(descend))
            {
                descend = field.propertyType == SerializedPropertyType.Generic ||
                    (field.propertyType == SerializedPropertyType.ManagedReference && visited.Add(field.managedReferenceId));
                if (field.propertyType != SerializedPropertyType.ObjectReference)
                    continue;
                string path = field.propertyPath;
                if (path == "m_Script" || path == "m_GameObject" || path == "m_PrefabAsset" ||
                    path == "m_CorrespondingSourceObject" || path == "m_PrefabInstance")
                    continue;
                if (path.Contains(calls))
                {
                    // Include empty slots in order and omit all call arguments.
                    if (!path.EndsWith(target, StringComparison.Ordinal))
                        continue;
                    string slot = path.Substring(0, path.Length - target.Length);
                    var destination = clicks != null && path.StartsWith("m_OnClick" + calls, StringComparison.Ordinal)
                        ? clicks : events;
                    destination.Add(new JObject
                    {
                        ["property"] = slot,
                        ["target"] = Reference(field.objectReferenceValue),
                        ["method"] = data.FindProperty(slot + ".m_MethodName").stringValue,
                        ["state"] = ((UnityEventCallState)data.FindProperty(slot + ".m_CallState").intValue).ToString()
                    });
                    continue;
                }
                var value = field.objectReferenceValue;
                if (value == null && field.objectReferenceInstanceIDValue == 0)
                    continue;
                references.Add(new JObject
                {
                    ["property"] = path,
                    ["target"] = Reference(value),
                    ["missing"] = value == null
                });
            }
            if (references.Count > 0)
                info["references"] = references;
            if (events.Count > 0)
                info["events"] = events;
        }

        JObject ReadCanvas(Canvas canvas)
        {
            var camera = canvas.worldCamera;
            var info = new JObject
            {
                ["enabled"] = canvas.enabled,
                ["render_mode"] = canvas.renderMode.ToString(),
                ["camera"] = Reference(camera),
                ["target_display"] = canvas.targetDisplay,
                ["scale_factor"] = canvas.scaleFactor,
                ["reference_ppu"] = canvas.referencePixelsPerUnit,
                ["override_sorting"] = canvas.overrideSorting,
                ["sorting_layer"] = canvas.sortingLayerName,
                ["sorting_order"] = canvas.sortingOrder
            };
            if (camera != null)
            {
                info["camera"]["enabled"] = camera.enabled;
                info["camera"]["depth"] = camera.depth;
                info["camera"]["pixel_rect"] = Bounds(camera.pixelRect);
                info["camera"]["culling_mask"] = camera.cullingMask;
            }
            var scaler = canvas.GetComponent<CanvasScaler>();
            if (scaler != null)
                info["scaler"] = new JObject
                {
                    ["enabled"] = scaler.enabled,
                    ["mode"] = scaler.uiScaleMode.ToString(),
                    ["reference_resolution"] = Pair(scaler.referenceResolution),
                    ["reference_ppu"] = scaler.referencePixelsPerUnit,
                    ["match_width_or_height"] = scaler.matchWidthOrHeight,
                    ["screen_match_mode"] = scaler.screenMatchMode.ToString()
                };
            return info;
        }

        static JArray Pair(Vector2 v) => new JArray(v.x, v.y);
        static JArray Triple(Vector3 v) => new JArray { v.x, v.y, v.z };
        static JArray Vector(Vector4 v) => new JArray { v.x, v.y, v.z, v.w };
        static JArray Bounds(Rect r) => new JArray { r.x, r.y, r.width, r.height };

        JObject Layout(RectTransform t)
        {
            var rotation = t.localRotation;
            var layout = new JObject
            {
                ["anchor_min"] = Pair(t.anchorMin),
                ["anchor_max"] = Pair(t.anchorMax),
                ["pivot"] = Pair(t.pivot),
                ["anchored_position"] = Pair(t.anchoredPosition),
                ["size_delta"] = Pair(t.sizeDelta),
                ["local_scale"] = Triple(t.localScale),
                ["local_rotation"] = new JArray { rotation.x, rotation.y, rotation.z, rotation.w },
                ["size"] = Pair(t.rect.size),
                ["position"] = Pair(t.rect.position)
            };
            if (isAsset)
                return layout;
            if (t.drivenByObject != null)
                layout["driven_by"] = Reference(t.drivenByObject);
            var canvas = t.GetComponentInParent<Canvas>(true);
            var host = canvas != null ? canvas.rootCanvas : null;
            if (host == null)
                return layout;
            var overlay = host.renderMode == RenderMode.ScreenSpaceOverlay;
            var camera = overlay ? null : host.worldCamera;
            if (!overlay && camera == null)
                return layout;
            var corners = new Vector3[4];
            t.GetWorldCorners(corners);
            layout["screen_corners"] = new JArray(corners.Select(p => Pair(RectTransformUtility.WorldToScreenPoint(camera, p))));
            return layout;
        }

        static JObject SpriteInfo(Sprite sprite)
        {
            if (sprite == null)
                return null;
            var info = Asset(sprite);
            info["ppu"] = sprite.pixelsPerUnit;
            info["border"] = Vector(sprite.border);
            info["size"] = Pair(sprite.rect.size);
            info["rect"] = Bounds(sprite.rect);
            var texture = sprite.texture;
            if (texture != null)
                info["texture_size"] = new JArray(texture.width, texture.height);
            return info;
        }

        // Image.overrideSprite returns the effective sprite, including the base
        // sprite when there is no override. Inspect the actual override separately.
        const BindingFlags PrivateInstance = BindingFlags.Instance | BindingFlags.NonPublic;
        static readonly FieldInfo OverrideField = typeof(Image).GetField("m_OverrideSprite", PrivateInstance);

        JObject ReadImage(
            Image image,
            SerializedObject data,
            bool active)
        {
            if (OverrideField == null)
                throw new NotSupportedException($"Unsupported uGUI in Unity {Application.unityVersion}: Image.m_OverrideSprite is unavailable.");
            var sprite = SpriteInfo(image.sprite);
            var replacement = SpriteInfo((Sprite)OverrideField.GetValue(image));
            var effective = replacement ?? sprite;
            var color = data.FindProperty("m_Color").colorValue;
            var info = new JObject
            {
                ["enabled"] = image.enabled,
                ["effective_enabled"] = active && image.enabled,
                ["sprite"] = sprite,
                ["override_sprite"] = replacement,
                ["effective_sprite"] = effective,
                ["color"] = Vector(color),
                ["alpha"] = color.a,
                ["type"] = image.type.ToString(),
                ["fill_center"] = image.fillCenter,
                ["fill_amount"] = image.fillAmount,
                ["preserve_aspect"] = image.preserveAspect,
                ["material"] = Asset(data.FindProperty("m_Material").objectReferenceValue),
                ["ppu_multiplier"] = image.pixelsPerUnitMultiplier,
                ["ppu"] = effective?["ppu"],
                ["raycast_target"] = data.FindProperty("m_RaycastTarget").boolValue,
                ["maskable"] = image.maskable
            };
            // Graphic.canvasRenderer can add a missing component. Never use it
            // during inspection. Renderer values only describe a loaded instance.
            if (!isAsset && image.TryGetComponent<CanvasRenderer>(out var renderer))
            {
                var tint = renderer.GetColor();
                var inherited = renderer.GetInheritedAlpha();
                var combined = color * tint;
                combined.a *= inherited;
                info["renderer_color"] = Vector(tint);
                info["inherited_alpha"] = inherited;
                info["effective_color"] = Vector(combined);
                info["culled"] = renderer.cull;
                info["depth"] = renderer.absoluteDepth;
            }
            return info;
        }
    }
}
