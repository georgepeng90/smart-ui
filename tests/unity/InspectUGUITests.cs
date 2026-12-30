// Append to InspectUGUI.cs and invoke SmartUI.UGUI.Editor.Tests.InspectUGUITests.RunAll.
namespace SmartUI.UGUI.Editor.Tests
{
    using System.Linq;
    using Newtonsoft.Json.Linq;
    using NUnit.Framework;
    using UnityEditor;
    using UnityEditor.Events;
    using UnityEngine;
    using UnityEngine.UI;

    public static class InspectUGUITests
    {
        public static object RunAll()
        {
            var root = EditorUtility.CreateGameObjectWithHideFlags(
                "Fixture",
                HideFlags.HideAndDontSave,
                typeof(RectTransform));
            Sprite sprite = null;
            try
            {
                root.SetActive(false);
                var child = EditorUtility.CreateGameObjectWithHideFlags(
                    "Action",
                    HideFlags.HideAndDontSave,
                    typeof(RectTransform));
                child.transform.SetParent(root.transform, false);
                var image = child.AddComponent<Image>();
                sprite = Sprite.Create(
                    Texture2D.whiteTexture,
                    new Rect(Vector2.zero, Vector2.one),
                    Vector2.zero);
                image.sprite = sprite;
                var button = child.AddComponent<Button>();
                button.targetGraphic = image;
                UnityEventTools.AddBoolPersistentListener(
                    button.onClick,
                    child.SetActive,
                    false);

                var toggle = root.AddComponent<Toggle>();
                UnityEventTools.AddPersistentListener<bool>(toggle.onValueChanged, child.SetActive);
                UnityEventTools.AddPersistentListener(toggle.onValueChanged);
                // Hidden fixtures are deliberately outside the live scene lookup.
                var result = InspectUGUI.Capture(root.transform, "Action");
                var ancestor = result["ancestors"].Single();
                var node = result["nodes"].Single();
                Assert.That((string)node["path"], Is.EqualTo("."));
                Assert.That((string)node["parent"], Is.EqualTo((string)ancestor["id"]));
                Assert.That((bool)node["active_self"], Is.True);
                Assert.That((bool)node["active_chain"], Is.False);
                Assert.That((bool)node["image"]["effective_enabled"], Is.False);
                Assert.That(node["image"]["override_sprite"].Type, Is.EqualTo(JTokenType.Null));
                Assert.That(JToken.DeepEquals(node["image"]["sprite"], node["image"]["effective_sprite"]), Is.True);

                var calls = ancestor["components"].Single(c => (string)c["type"] == typeof(Toggle).FullName)["events"];
                Assert.That(calls.Count(), Is.EqualTo(2));
                Assert.That((string)calls[0]["method"], Is.EqualTo("SetActive"));
                Assert.That((string)calls[0]["target"]["path"], Is.EqualTo("."));
                Assert.That(calls[1]["target"].Type, Is.EqualTo(JTokenType.Null));
                var click = node["button"]["on_click"].Single();
                Assert.That((string)click["target"]["node_id"], Is.EqualTo((string)node["id"]));
                Assert.That((string)click["method"], Is.EqualTo("SetActive"));
                Assert.That(result.ToString(), Does.Not.Contain("m_Arguments"));
                Assert.That(root.activeSelf, Is.False);
                Assert.That(child.activeSelf, Is.True);
                Assert.That(toggle.onValueChanged.GetPersistentEventCount(), Is.EqualTo(2));
                Assert.That(button.targetGraphic, Is.SameAs(image));

                // The public getter returns the same sprite in both states.
                image.overrideSprite = sprite;
                var updated = InspectUGUI.Capture(root.transform, "Action");
                var readback = updated["nodes"].Single()["image"];
                Assert.That(JToken.DeepEquals(readback["override_sprite"], readback["sprite"]), Is.True);
                Assert.That((string)readback["effective_sprite"]["id"], Is.EqualTo((string)node["image"]["sprite"]["id"]));
                return new { passed = true };
            }
            finally
            {
                UnityEngine.Object.DestroyImmediate(root);
                UnityEngine.Object.DestroyImmediate(sprite);
            }
        }
    }
}
