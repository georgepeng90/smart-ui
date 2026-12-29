using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using Newtonsoft.Json.Linq;
using UnityEditor;
using UnityEditor.SceneManagement;
using UnityEngine;

namespace SmartUI.UGUI.Editor
{
    public static class PrefabBuild
    {
        internal const int SchemaVersion = 4;

        public static object Execute(string requestPath)
        {
            if (!Path.IsPathFullyQualified(requestPath))
                throw new ArgumentException("SmartUI requires an absolute request path.", nameof(requestPath));
            var fullPath = Path.GetFullPath(requestPath);
            var relative = Path.GetRelativePath(PrefabAssets.ProjectPath, fullPath).Replace('\\', '/');
            var match = Regex.Match(relative, @"\Asmart-ui/unity/operations/([0-9a-f]{32})/request\.json\z");
            if (!match.Success || !string.Equals(fullPath, BuildFiles.RelativePath(relative),
                    Path.DirectorySeparatorChar == '\\' ? StringComparison.OrdinalIgnoreCase : StringComparison.Ordinal))
                throw new ArgumentException("SmartUI request must be in the current project's operation directory.", nameof(requestPath));

            var bytes = File.ReadAllBytes(fullPath);
            string requestSha;
            using (var sha = SHA256.Create())
                requestSha = BitConverter.ToString(sha.ComputeHash(bytes)).Replace("-", "").ToLowerInvariant();
            var request = BuildFiles.Deserialize<BuildRequest>(new UTF8Encoding(false, true).GetString(bytes));
            const string dataRoot = "smart-ui";
            string id = match.Groups[1].Value;
            string resultPath = $"{dataRoot}/unity/operations/{id}/result.json";
            if (request.SchemaVersion != SchemaVersion || request.RequestId != id || request.DataRoot != dataRoot ||
                request.ProjectFile != $"{dataRoot}/project.json" || request.ResultPath != resultPath)
                throw new InvalidOperationException($"SmartUI request '{relative}' has an invalid schema, identity or project paths.");
            BuildFiles.RequireId(request.ProjectId, "project");

            var fullResult = BuildFiles.RelativePath(resultPath);
            var previous = BuildFiles.Read<BuildResult>(fullResult);
            if (previous != null)
            {
                if (previous.SchemaVersion != SchemaVersion || previous.RequestId != id || previous.RequestSha256 != requestSha)
                    throw new InvalidOperationException($"Existing receipt for '{id}' does not match the request.");
                return Receipt(previous.Status);
            }

            // A cancelled operation reserves this same path. Never replay a delayed apply.
            using var claim = request.Operation == "apply" ? new FileStream(
                BuildFiles.RelativePath($"{dataRoot}/unity/operations/{id}/apply.claim"),
                FileMode.CreateNew,
                FileAccess.Write,
                FileShare.None) : null;
            var result = new BuildResult
            {
                SchemaVersion = SchemaVersion, RequestId = id, RequestSha256 = requestSha, Status = "success"
            };
            var rollback = new BuildRollback(request.RequestId, result);
            new BuildExecution(request).Run(result, rollback);
            BuildFiles.Write(fullResult, result);
            rollback.Discard();
            return Receipt(result.Status);

            object Receipt(string status) => new { request_id = id, result_path = resultPath, status };
        }
    }

    internal sealed class BuildExecution
    {
        readonly BuildRequest request;
        readonly BuildResources resources;
        bool IsPlan => request.Operation == "plan";
        bool IsVerify => request.Operation == "verify";

        internal BuildExecution(BuildRequest request)
        {
            this.request = request;
            resources = new BuildResources(request);
        }

        internal void Run(BuildResult result, BuildRollback rollback)
        {
            result.Targets = (request.Targets ?? Array.Empty<Target>()).Select(target => new TargetResult
            {
                Id = target?.Id, Kind = target?.Kind, Path = target?.Path
            }).ToArray();
            try
            {
                var conflicts = new List<string>();
                ValidateRequest(result, conflicts);
                foreach (var pair in request.Assets)
                {
                    try
                    {
                        resources.ValidateImage(pair, IsVerify || request.AdoptMatching);
                    }
                    catch (Exception error)
                    {
                        conflicts.Add($"Image {pair.Key} {error.Message}");
                    }
                }
                foreach (var id in request.Fonts.Keys)
                {
                    try
                    {
                        resources.Font(id);
                    }
                    catch (Exception error)
                    {
                        conflicts.Add($"Font {id} {error.Message}");
                    }
                }
                var states = new TargetState[request.Targets.Length];
                var actions = new string[request.Targets.Length];
                for (int i = 0; i < request.Targets.Length; i++)
                {
                    var item = result.Targets[i];
                    if (item.Status != null)
                        continue;
                    try
                    {
                        var target = request.Targets[i];
                        (states[i], actions[i]) = Preflight(target, item);
                        PrefabGraph.CheckDeclaredText(target, resources);
                        if (IsPlan)
                            item.Status = actions[i];
                    }
                    catch (Exception error)
                    {
                        Fail(item, error.Message);
                        conflicts.Add($"{item.Id} {error.Message}");
                    }
                }
                if (conflicts.Count != 0)
                    throw new InvalidOperationException(string.Join("\n", conflicts));
                if (IsPlan)
                    return;

                if (!IsVerify && !request.AdoptMatching)
                    resources.ImportImages(rollback);
                for (int i = 0; i < request.Targets.Length; i++)
                {
                    var item = result.Targets[i];
                    try
                    {
                        ExecuteTarget(
                            request.Targets[i],
                            states[i],
                            actions[i],
                            item,
                            rollback);
                    }
                    catch (Exception error)
                    {
                        Fail(item, error.Message);
                        throw;
                    }
                }
            }
            catch (Exception error)
            {
                result.Status = "failed";
                result.Error = error.Message;
                rollback.Restore();
                foreach (var item in result.Targets)
                {
                    if (item.Status == null)
                    {
                        item.Status = "skipped";
                        item.Error = "Not executed because the batch failed.";
                    }
                    else if (!IsPlan && !IsVerify && item.Status != "failed")
                        item.Status = result.RecoveryRequired ? "recovery_required" : "rolled_back";
                    if (result.TouchedAssets.Contains(item.Path))
                        UpdateFileResult(item);
                }
            }
        }

        void Fail(TargetResult item, string error)
        {
            item.Status = IsPlan ? "conflict" : "failed";
            item.Error = error;
            if (item.Path == null)
                return;
            try
            {
                PrefabAssets.RequireAssetPath(item.Path, true);
                BuildFiles.RequireOutputPath(
                    request.OutputRoot,
                    item.Kind == "page" ? "Pages" : "Controls",
                    item.Path);
                UpdateFileResult(item);
            }
            catch (Exception inspectionError)
            {
                item.Error += $" Could not inspect the target files: {inspectionError.Message}";
            }
        }

        void ValidateRequest(BuildResult result, List<string> conflicts)
        {
            if (!(request.Operation is "plan" or "apply" or "verify") || request.Targets == null ||
                request.Targets.Length == 0 || request.Assets == null || request.Fonts == null || request.Controls == null)
                throw new InvalidOperationException("SmartUI request has an invalid operation or missing collections.");
            if (EditorApplication.isPlayingOrWillChangePlaymode || EditorApplication.isCompiling || EditorApplication.isUpdating)
                throw new InvalidOperationException("SmartUI requires an idle Unity Editor in Edit Mode.");
            if (EditorSettings.serializationMode != SerializationMode.ForceText)
                throw new InvalidOperationException("SmartUI requires Force Text asset serialization.");
            var project = BuildFiles.Read<JObject>(BuildFiles.RelativePath(request.ProjectFile));
            if (project == null || (string)project["project_id"] != request.ProjectId)
                throw new InvalidOperationException($"Current SmartUI project does not match '{request.ProjectId}'.");
            var config = BuildFiles.Read<JObject>(BuildFiles.RelativePath($"{request.DataRoot}/unity/construction.json"))?["config"];
            string root = (string)config?["output_root"] ?? BuildFiles.DefaultOutputRoot;
            if (request.OutputRoot != root || !root.StartsWith("Assets/", StringComparison.Ordinal))
                throw new InvalidOperationException($"Unity output root does not match the configured directory '{root}'.");
            BuildFiles.RelativePath(root);

            var paths = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            var keys = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            foreach (var pair in request.Assets)
            {
                BuildFiles.RequireId(pair.Key, "image");
                var asset = pair.Value;
                string spritePath = BuildResources.ImagePath(asset);
                if (!paths.Add(spritePath))
                    throw new InvalidOperationException($"Duplicate Sprite path '{spritePath}'.");
                var external = config?["external_sprites"]?[pair.Key];
                if (external != null || asset.ExternalPath != null)
                {
                    if (asset.OutputPath != null || asset.ExternalPath == null ||
                        asset.ExternalPath != (string)external?["path"] || asset.ExternalGuid != (string)external?["guid"])
                        throw new InvalidOperationException($"Read-only Sprite mapping changed for '{pair.Key}'.");
                }
                if (asset.OutputPath != null && asset.Path == asset.OutputPath)
                {
                    string recordPath = $"{request.DataRoot}/sources/images/{pair.Key}.json";
                    if (asset.Path != $"{root}/Sprites/{pair.Key}.png" || (string)project["images"]?[pair.Key] != recordPath)
                        throw new InvalidOperationException($"'{asset.Path}' is not the registered Sprite path for '{pair.Key}'.");
                    var record = BuildFiles.Read<JObject>(BuildFiles.RelativePath(recordPath));
                    if ((string)record?["path"] != asset.Path || (string)record?["output_path"] != asset.Path ||
                        (string)record?["sha256"] != asset.Sha256 || (string)record?["provenance"]?["kind"] != "component_export")
                        throw new InvalidOperationException($"'{asset.Path}' does not match the registered component export.");
                }
            }

            var targetControls = request.Targets.Where(target => target != null && target.Kind != "page").Select(target => target.Id).ToHashSet();
            var requiredParameters = new Dictionary<string, List<string>>();
            foreach (var pair in request.Controls)
            {
                BuildFiles.RequireId(pair.Key, "control");
                var control = pair.Value;
                PrefabAssets.RequireAssetPath(control.Path, true);
                requiredParameters.Add(pair.Key, ValidateControlDefinition(pair.Key, control));
                if (control.Guid != null)
                {
                    var asset = PrefabAssets.RequirePrefab(control.Path, control.Guid);
                    PrefabAssets.RequireClean(control.Path, asset);
                    if (!targetControls.Contains(pair.Key) && (control.Sha256 != null || control.MetaSha256 != null))
                        BuildFiles.RequireSnapshot(control.Path, BuildFiles.Snapshot(control.Path), new FileSnapshot
                            { Sha256 = control.Sha256, MetaSha256 = control.MetaSha256 });
                }
                else if (!targetControls.Contains(pair.Key))
                    throw new InvalidOperationException($"'{pair.Key}' has no registered Prefab GUID.");
            }
            var built = new HashSet<string>();
            for (int i = 0; i < request.Targets.Length; i++)
            {
                var item = result.Targets[i];
                try
                {
                    ValidateTarget(request.Targets[i]);
                }
                catch (Exception error)
                {
                    Fail(item, error.Message);
                    conflicts.Add($"{item.Id} {error.Message}");
                }
            }

            void ValidateTarget(Target target)
            {
                BuildFiles.RequireId(target.Id, "target");
                PrefabAssets.RequireAssetPath(target.Path, true);
                BuildFiles.RequireOutputPath(
                    request.OutputRoot,
                    target.Kind == "page" ? "Pages" : "Controls",
                    target.Path);
                if (!(target.Kind is "base" or "page" or "variant") || !keys.Add(target.Kind + "/" + target.Id) ||
                    !paths.Add(target.Path) || target.Nodes == null || target.Overrides == null || target.Slots == null ||
                    target.Expected == null || !Positive(target.Width) || !Positive(target.Height))
                    throw new InvalidOperationException($"'{target.Id}' has an invalid or duplicate target declaration.");
                if (target.Kind != "page")
                {
                    var control = request.Controls[target.Id];
                    if (control.Path != target.Path || control.Width != target.Width || control.Height != target.Height)
                        throw new InvalidOperationException($"'{target.Id}' does not match its control mapping path or design size.");
                }
                if (target.Kind == "page" ? target.Background == null || !Regex.IsMatch(target.Background, @"\A#[0-9a-fA-F]{6}\z") : target.Background != null)
                    throw new InvalidOperationException($"'{target.Id}' requires #RRGGBB background on page targets only.");
                if (target.Kind == "variant")
                {
                    CheckDependency(target.BaseControlId, target.Id);
                    if (target.Nodes.Length != 0 || target.Button != null)
                        throw new InvalidOperationException($"Variant '{target.Id}' must inherit its structure and Button.");
                }
                else if (target.BaseControlId != null || target.Overrides.Length != 0)
                    throw new InvalidOperationException($"'{target.Id}' has overrides reserved for variants.");
                ValidateNodes(
                    target,
                    CheckDependency,
                    requiredParameters);
                if (target.Kind != "page")
                    built.Add(target.Id);
            }

            void CheckDependency(string id, string owner)
            {
                if (id == null || !request.Controls.ContainsKey(id) || (targetControls.Contains(id) && !built.Contains(id)))
                    throw new InvalidOperationException($"'{owner}' must follow its dependency '{id}' in the build order.");
            }
        }

        static bool Positive(float value) => value > 0 && !float.IsInfinity(value);

        static List<string> ValidateControlDefinition(string id, Control control)
        {
            if (control.Slots == null || control.SlotSources == null || control.Parameters == null)
                throw new InvalidOperationException($"'{id}' has an incomplete control mapping.");
            var layout = control.Layout;
            if (layout == null)
                throw new InvalidOperationException($"'{id}' is missing its public layout.");
            if (!Positive(control.Width) || !Positive(control.Height))
                throw new InvalidOperationException($"'{id}' has an invalid design size {control.Width:G9} x {control.Height:G9}.");
            RequireRange(
                "width",
                layout.MinWidth,
                layout.MaxWidth);
            RequireRange(
                "height",
                layout.MinHeight,
                layout.MaxHeight);
            RequireControlSize(
                $"'{id}' design",
                layout,
                control.Width,
                control.Height);

            var required = new List<string>();
            foreach (var pair in control.Parameters)
            {
                var parameter = pair.Value;
                if (parameter?.SlotId == null || !control.Slots.TryGetValue(parameter.SlotId, out var slot) ||
                    (slot?.Component, parameter.Property, parameter.ValueType) is not
                        (("text", "text", "string") or ("image", "asset_id", "asset_id")))
                    throw new InvalidOperationException($"'{id}' has unsupported parameter '{pair.Key}'.");
                if (parameter.Required)
                    required.Add(pair.Key);
            }
            return required;

            void RequireRange(
                string axis,
                float minimum,
                float? maximum)
            {
                if (!(minimum >= 0) || float.IsInfinity(minimum) ||
                    maximum is float limit && (!Positive(limit) || minimum > limit))
                    throw new InvalidOperationException($"'{id}' has invalid layout.min_{axis} {minimum:G9} or layout.max_{axis} {maximum?.ToString("G9") ?? "null"}.");
            }
        }

        static void RequireControlSize(
            string owner,
            ControlLayout layout,
            float width,
            float height)
        {
            Check(
                "width",
                width,
                layout.MinWidth,
                layout.MaxWidth);
            Check(
                "height",
                height,
                layout.MinHeight,
                layout.MaxHeight);

            void Check(
                string axis,
                float value,
                float minimum,
                float? maximum)
            {
                if (value < minimum || value > maximum)
                    throw new InvalidOperationException($"{owner} {axis} {value:G9} does not satisfy layout.min_{axis} {minimum:G9} and layout.max_{axis} {maximum?.ToString("G9") ?? "null"}.");
            }
        }

        void ValidateNodes(
            Target target,
            Action<string, string> requireDependency,
            Dictionary<string, List<string>> requiredParameters)
        {
            var nodes = new Dictionary<string, Node>(StringComparer.OrdinalIgnoreCase);
            foreach (var node in target.Nodes)
            {
                BuildFiles.RequireId(node.Id, "node");
                if (node.Id.Equals("root", StringComparison.OrdinalIgnoreCase) ||
                    (node.ParentId != null && (!nodes.TryGetValue(node.ParentId, out var parent) || parent.Kind != "group")) ||
                    !nodes.TryAdd(node.Id, node) || !Positive(node.Width) || !Positive(node.Height) ||
                    float.IsNaN(node.X) || float.IsNaN(node.Y) || float.IsInfinity(node.X) || float.IsInfinity(node.Y))
                    throw new InvalidOperationException($"'{target.Id}' has an invalid node '{node.Id}', parent or rectangle.");

                if ((node.AnchorMin == null) != (node.AnchorMax == null) ||
                    !NormalizedPoint(node.AnchorMin) || !NormalizedPoint(node.AnchorMax) ||
                    !NormalizedPoint(node.Pivot) ||
                    (node.AnchorMin != null &&
                     (node.AnchorMin[0] > node.AnchorMax[0] || node.AnchorMin[1] > node.AnchorMax[1])))
                    throw new InvalidOperationException($"'{target.Id}' has invalid anchors or pivot on '{node.Id}'.");

                switch (node.Kind)
                {
                    case "group": break;
                    case "image":
                        BuildResources.ImageRect(resources.Image(node.AssetId), NodeRect(node));
                        break;
                    case "text":
                        if (node.Text == null || node.Wrap == null || !(node.Align is "left" or "center" or "right") ||
                            !(node.VerticalAlign is "top" or "middle" or "bottom") || node.Overflow != "error")
                            throw new InvalidOperationException($"'{node.Id}' requires fixed TMP text with overflow 'error'.");
                        resources.Font(node.TextStyleId);
                        break;
                    case "control":
                        requireDependency(node.ControlId, target.Id);
                        var control = request.Controls[node.ControlId];
                        RequireControlSize(
                            $"'{target.Id}/{node.Id}' instance of '{node.ControlId}'",
                            control.Layout,
                            node.Width,
                            node.Height);
                        if (node.Parameters == null)
                            throw new InvalidOperationException($"'{node.Id}' is missing its parameter mapping.");
                        foreach (var pair in node.Parameters)
                        {
                            if (!control.Parameters.TryGetValue(pair.Key, out var parameter))
                                throw new InvalidOperationException($"'{node.Id}' has unknown parameter '{pair.Key}' for '{node.ControlId}'.");
                            if (pair.Value?.Type != JTokenType.String)
                                throw new InvalidOperationException($"'{node.Id}.{pair.Key}' must be a string.");
                            if (parameter.Property == "asset_id")
                                resources.Image((string)pair.Value);
                        }
                        foreach (var name in requiredParameters[node.ControlId])
                            if (!node.Parameters.ContainsKey(name))
                                throw new InvalidOperationException($"'{node.Id}' is missing required parameter '{name}'.");
                        break;
                    default: throw new InvalidOperationException($"'{node.Id}' uses unsupported node type '{node.Kind}'.");
                }
            }
            foreach (var change in target.Overrides)
            {
                if (change.Value?.Type != JTokenType.String || !(change.Property is "text" or "asset_id" or "text_style_id"))
                    throw new InvalidOperationException($"'{target.Id}' has an unsupported variant override.");
                if (change.Property == "asset_id")
                    resources.Image((string)change.Value);
                if (change.Property == "text_style_id")
                    resources.Font((string)change.Value);
            }
            if (target.Button != null)
            {
                var button = target.Button;
                if (target.Kind != "base" || !nodes.TryGetValue(button.TargetGraphic, out var image) || image.Kind != "image" || button.States == null)
                    throw new InvalidOperationException($"'{target.Id}' Button requires an Image target in its own hierarchy.");
                foreach (var state in button.States)
                {
                    if (state.Key == "normal" ? state.Value != image.AssetId : !PrefabGraph.ButtonStates.ContainsKey(state.Key))
                        throw new InvalidOperationException($"'{target.Id}' has an unsupported Button state or normal Sprite '{state.Key}'.");
                    resources.RequireSwapGeometry(resources.Image(image.AssetId), resources.Image(state.Value), NodeRect(image));
                }
            }
        }

        static bool NormalizedPoint(float[] value) =>
            value == null || value.Length == 2 && value.All(axis => axis >= 0 && axis <= 1);

        static Rect NodeRect(Node node) => new(node.X, node.Y, node.Width, node.Height);

        (TargetState state, string action) Preflight(Target target, TargetResult result)
        {
            var statePath = BuildFiles.StatePath(request.DataRoot, target.Kind, target.Id);
            var files = BuildFiles.Snapshot(target.Path);
            BuildFiles.RequireSnapshot(target.Path, files, new FileSnapshot
                { Sha256 = target.Expected.PrefabSha256, MetaSha256 = target.Expected.MetaSha256 });
            if (PrefabAssets.FileHash(statePath) != target.Expected.BaselineSha256)
                throw new InvalidOperationException($"'{target.Path}' baseline changed after the request was prepared.");
            BuildFiles.RequireNoPending(statePath);
            var state = BuildFiles.Read<TargetState>(statePath);
            if (state == null)
            {
                if (request.AdoptMatching)
                    throw new InvalidOperationException($"'{target.Path}' has no baseline to adopt.");
                if (files.Sha256 != null || files.MetaSha256 != null)
                    throw new InvalidOperationException($"'{target.Path}' already exists without a SmartUI baseline.");
                if (IsVerify)
                    throw new InvalidOperationException($"'{target.Path}' has not been created.");
                return (null, "create");
            }
            if (state.ProjectId != request.ProjectId || state.Path != target.Path || files.Sha256 == null || files.MetaSha256 == null)
                throw new InvalidOperationException($"'{target.Path}' does not match its SmartUI baseline.");
            RequireSameStructure(target, state.Declaration);
            if (target.Kind != "page")
                UpdateControl(target, state.Guid, state.Identities);
            bool inheritedResize = target.Kind == "variant" &&
                (target.Width != state.Declaration.Width || target.Height != state.Declaration.Height);
            int previousFieldCount = state.Managed.Count;
            var old = Inspect(target, state.Guid, result, false, state.Managed,
                state.DirectSha256 == target.DirectSha256 && !inheritedResize, state.Declaration, inheritedResize);
            ManagedProperties.RequireEqual(old.identities, state.Identities, target.Path + " identity");
            if (request.AdoptMatching && request.Operation == "apply")
            {
                Inspect(target, state.Guid, result, true);
                return (state, "verify");
            }
            // Before multiplier ownership, sliced Images already used uGUI's default of one.
            // Compare that contract to the live field without rewriting a legacy baseline.
            var expectedManaged = (JObject)state.Managed.DeepClone();
            foreach (var field in old.managed.Properties())
            {
                if (expectedManaged.Property(field.Name) != null)
                    continue;
                if (field.Name.EndsWith("/m_PixelsPerUnitMultiplier", StringComparison.Ordinal))
                    expectedManaged.Add(field.Name, 1.0);
                // An untinted Image can opt into tinting only if its unmanaged color is still white.
                if (field.Name.EndsWith("/m_Color", StringComparison.Ordinal))
                    expectedManaged.Add(field.Name, JArray.FromObject(new[] { 1d, 1d, 1d, 1d }));
            }
            ManagedProperties.RequireEqual(old.managed, expectedManaged, target.Path + " (SmartUI import baseline and design pixel scale)");
            if (state.DirectSha256 != target.DirectSha256)
            {
                if (IsVerify)
                    throw new InvalidOperationException($"'{target.Path}' has unapplied changes in its own declaration.");
                BuildFiles.RequireWritable(target.Path);
                return (state, "update");
            }
            return (state, previousFieldCount != state.Managed.Count || state.DependencySha256 != target.DependencySha256 ||
                state.Files.Sha256 != files.Sha256 || state.Files.MetaSha256 != files.MetaSha256 ? "verify" : "keep");
        }

        static void RequireSameStructure(Target target, Target old)
        {
            var currentNodes = target.Nodes.Select(node => (node.Id, node.Kind, node.ParentId, node.ControlId)).ToHashSet();
            if (!currentNodes.SetEquals(old.Nodes.Select(node => (node.Id, node.Kind, node.ParentId, node.ControlId))) ||
                target.BaseControlId != old.BaseControlId || target.Button?.TargetGraphic != old.Button?.TargetGraphic ||
                !target.Slots.Select(pair => (pair.Key, pair.Value.NodeId, pair.Value.Component))
                    .ToHashSet().SetEquals(old.Slots.Select(pair => (pair.Key, pair.Value.NodeId, pair.Value.Component))))
                throw new InvalidOperationException($"'{target.Id}' changed its hierarchy, control source, Button target or public slots. It needs a separate migration.");
        }

        void ExecuteTarget(
            Target target,
            TargetState previous,
            string action,
            TargetResult result,
            BuildRollback rollback)
        {
            var statePath = BuildFiles.StatePath(request.DataRoot, target.Kind, target.Id);
            bool write = false;
            if (!IsVerify && action != "keep")
                rollback.Capture(target.Path, statePath);
            if (!IsVerify && (action == "create" || action == "update"))
                write = Save(target, previous, statePath);
            UpdateFileResult(result);
            if (previous != null && result.Guid != previous.Guid)
                throw new InvalidOperationException($"'{target.Path}' changed its Prefab GUID.");
            var found = Inspect(target, result.Guid, result, true);
            if (previous != null)
                ManagedProperties.RequireEqual(found.identities, previous.Identities, target.Path + " identity");
            if (target.Kind != "page")
                UpdateControl(target, result.Guid, found.identities);
            if (!IsVerify && (write || action != "keep"))
            {
                // Refreshing other fields does not opt a pre-existing sliced Image into the new baseline field.
                if (previous != null && !request.AdoptMatching)
                    foreach (var node in target.Nodes.Where(node => node.Kind == "image"))
                    {
                        string key = node.Id + "/m_PixelsPerUnitMultiplier";
                        if (previous.Managed.Property(key) == null &&
                            (int?)previous.Managed[node.Id + "/m_Type"] == (int)UnityEngine.UI.Image.Type.Sliced)
                            found.managed.Remove(key);
                    }
                target.Expected = null;
                var state = new TargetState
                {
                    ProjectId = request.ProjectId, Path = target.Path, Guid = result.Guid,
                    DirectSha256 = target.DirectSha256, DependencySha256 = target.DependencySha256,
                    Declaration = target, Managed = found.managed, Identities = found.identities,
                    Files = new FileSnapshot { Sha256 = result.Sha256, MetaSha256 = result.MetaSha256 }
                };
                BuildFiles.Complete(statePath, state);
            }
            result.Status = IsVerify || action == "verify" || (action == "update" && !write) ? "verified"
                : action == "create" ? "created" : action == "update" ? "updated" : "unchanged";
        }

        bool Save(Target target, TargetState previous, string statePath)
        {
            bool create = previous == null;
            var scene = create ? EditorSceneManager.NewPreviewScene() : default;
            GameObject root = null;
            try
            {
                if (!create)
                    root = PrefabUtility.LoadPrefabContents(target.Path);
                else if (target.Kind == "variant")
                {
                    var source = request.Controls[target.BaseControlId];
                    root = PrefabAssets.Instantiate(PrefabAssets.RequirePrefab(source.Path, source.Guid), scene);
                    root.name = Path.GetFileNameWithoutExtension(target.Path);
                    PrefabUtility.RecordPrefabInstancePropertyModifications(root);
                }
                else
                {
                    root = PrefabAssets.NewRect(Path.GetFileNameWithoutExtension(target.Path), scene);
                    root.SetActive(false);
                }
                var graph = new PrefabGraph(request, resources, target, root, create);
                var properties = graph.Properties(true, previous?.Managed);
                var desired = properties.Desired();
                // Unity initially gives a variant root local width and height even when equal to its base.
                // Release only those axes that should inherit, preserving all other instance overrides.
                if (create && target.Kind == "variant")
                    VariantSizeOverrides(root, true, true, remove: true);
                if (!create && JToken.DeepEquals(properties.Snapshot(), desired))
                    return false;
                properties.Apply();
                if (create && target.Kind != "variant")
                    root.SetActive(true);
                ManagedProperties.RequireEqual(properties.Snapshot(), desired, target.Path);
                properties.RequireEffectiveOverrides();
                graph.RequireTextFits();
                BuildFiles.RequireWritable(target.Path);
                BuildFiles.MarkPending(statePath, target.Path);
                PrefabAssets.EnsureOutputDirectory(target.Path);
                PrefabUtility.SaveAsPrefabAsset(root, target.Path, out bool saved);
                if (!saved)
                    throw new IOException($"Unity did not report a successful save for '{target.Path}'.");
                return true;
            }
            finally
            {
                if (create)
                    EditorSceneManager.ClosePreviewScene(scene);
                else if (root != null)
                    PrefabUtility.UnloadPrefabContents(root);
            }
        }

        (JObject managed, JObject identities) Inspect(Target target, string guid, TargetResult result,
            bool verifyDesired, JObject baseline = null, bool sameDesign = false, Target previous = null, bool inheritedResize = false)
        {
            var asset = PrefabAssets.RequirePrefab(target.Path, guid);
            PrefabAssets.RequireClean(target.Path, asset);
            var expectedType = target.Kind == "variant" ? PrefabAssetType.Variant : PrefabAssetType.Regular;
            if (PrefabUtility.GetPrefabAssetType(asset) != expectedType)
                throw new InvalidOperationException($"'{target.Path}' must remain a {expectedType} Prefab.");
            result.SlotBindings.Clear();
            result.Instances.Clear();
            var saved = new PrefabGraph(request, resources, target, asset, false);
            var identities = saved.ReadIdentities(guid, result);
            string text = File.ReadAllText(BuildFiles.RelativePath(target.Path));
            var sources = Regex.Matches(text, @"(?m)^  m_SourcePrefab: \{fileID: -?[0-9]+, guid: ([0-9a-f]{32}), type: 3\}\r?$")
                .Cast<Match>().Select(match => match.Groups[1].Value).ToHashSet();
            if (!text.StartsWith("%YAML 1.1", StringComparison.Ordinal) || !sources.SetEquals(result.SourceGuids))
                throw new InvalidOperationException($"'{target.Path}' has unexpected serialized Prefab sources.");
            var loaded = PrefabUtility.LoadPrefabContents(target.Path);
            try
            {
                var graph = new PrefabGraph(request, resources, target, loaded, false);
                if (inheritedResize)
                    CheckInheritedSizeBeforeResize(target, previous, loaded);
                var properties = graph.Properties(verifyDesired, baseline);
                var managed = properties.Snapshot();
                if (baseline != null && previous != null)
                {
                    foreach (var node in target.Nodes.Where(node => node.Kind == "control"))
                    {
                        var prior = previous.Nodes.Single(old => old.Id == node.Id);
                        foreach (var parameter in request.Controls[node.ControlId].Parameters)
                        {
                            string key = node.Id + "/parameter/" + parameter.Key;
                            if (!parameter.Value.Required && !node.Parameters.ContainsKey(parameter.Key) &&
                                !prior.Parameters.ContainsKey(parameter.Key) && baseline.Property(key) == null &&
                                managed[key]?.Type == JTokenType.Null)
                                baseline.Add(key, JValue.CreateNull());
                        }
                    }
                }
                if (baseline != null && !JToken.DeepEquals(baseline, managed))
                {
                    JObject desired = null;
                    foreach (string key in baseline.Properties().Select(item => item.Name)
                                 .Union(managed.Properties().Select(item => item.Name)))
                    {
                        if (JToken.DeepEquals(baseline[key], managed[key]))
                            continue;
                        bool multiplier = key.EndsWith("/m_PixelsPerUnitMultiplier", StringComparison.Ordinal);
                        if (multiplier && baseline.Property(key) == null && (float?)managed[key] == 1f)
                            continue;
                        result.ManagedDifferences ??= new JObject();
                        if (!multiplier)
                            desired ??= graph.Properties(true, baseline).Desired();
                        result.ManagedDifferences[key] = new JObject
                        {
                            ["baseline"] = baseline[key]?.DeepClone(),
                            ["unity"] = managed[key]?.DeepClone(),
                            ["design"] = multiplier ? new JValue(1.0) : desired[key]?.DeepClone(),
                            ["source"] = multiplier ? "SmartUI sliced Image design pixel scale" : target.Kind + "/" + target.Id
                        };
                    }
                }
                // Preflight reads the saved declaration before new Sprite imports or base updates.
                // Explicit adoption and the post-save readback compare against the requested design.
                var readDeclaration = request.AdoptMatching ? target : previous ?? target;
                var readBaseline = request.AdoptMatching ? null : baseline;
                resources.CheckHostAndImages(loaded, readDeclaration, result, readBaseline);
                resources.CheckLoadedHosts(asset, readDeclaration, result, readBaseline);
                if (verifyDesired)
                {
                    ManagedProperties.RequireEqual(managed, properties.Desired(), target.Path);
                    properties.RequireEffectiveOverrides();
                    graph.RequireTextFits();
                }
                if (verifyDesired || (sameDesign && result.ManagedDifferences == null))
                    graph.RequireDesignRectangles();
                UpdateFileResult(result);
                return (managed, identities);
            }
            finally
            {
                PrefabUtility.UnloadPrefabContents(loaded);
            }
        }

        void CheckInheritedSizeBeforeResize(Target target, Target previous, GameObject variant)
        {
            // All targets are preflighted before any base is saved. ExecuteTarget verifies the new design after inheritance.
            var source = request.Controls[target.BaseControlId];
            var baseRect = (RectTransform)PrefabAssets.RequirePrefab(source.Path, source.Guid).transform;
            var inherited = baseRect.rect.size;
            var actual = ((RectTransform)variant.transform).rect.size;
            bool Matches(float value, float baseline, float desired, float sourceValue) =>
                value == baseline || value == desired && value == sourceValue;
            if (!Matches(actual.x, previous.Width, target.Width, inherited.x) ||
                !Matches(actual.y, previous.Height, target.Height, inherited.y))
                throw new InvalidOperationException($"'{target.Path}' root RectTransform expected recorded {new Vector2(previous.Width, previous.Height)} or the new design inherited from '{source.Path}', actual {actual}.");
            var axes = VariantSizeOverrides(variant, actual.x != target.Width, actual.y != target.Height, remove: false);
            if (axes.Length > 0)
                throw new InvalidOperationException($"'{target.Path}' root RectTransform has local overrides {string.Join(", ", axes)}. Expected to inherit {new Vector2(target.Width, target.Height)} from '{source.Path}', actual {actual}. Review and explicitly revert these overrides before resizing.");
        }

        static string[] VariantSizeOverrides(GameObject variant, bool width, bool height, bool remove)
        {
            var source = PrefabUtility.GetCorrespondingObjectFromSource(variant.transform);
            var original = PrefabUtility.GetCorrespondingObjectFromOriginalSource(variant.transform);
            var changes = PrefabUtility.GetPropertyModifications(variant) ?? Array.Empty<PropertyModification>();
            var size = changes.Where(change => change.target != null && (change.target == source || change.target == original) &&
                ((width && change.propertyPath == "m_SizeDelta.x") || (height && change.propertyPath == "m_SizeDelta.y"))).ToArray();
            if (remove && size.Length > 0)
                PrefabUtility.SetPropertyModifications(variant, changes.Except(size).ToArray());
            return size.Select(change => change.propertyPath).ToArray();
        }

        void UpdateControl(Target target, string guid, JObject identities)
        {
            var control = request.Controls[target.Id];
            if (control.Guid != null && control.Guid != guid)
                throw new InvalidOperationException($"'{target.Id}' changed its Prefab GUID.");
            control.Guid = guid;
            control.SlotSources = target.Kind == "variant" ? new Dictionary<string, SlotSource>(request.Controls[target.BaseControlId].SlotSources)
                : target.Slots.ToDictionary(pair => pair.Key, pair => new SlotSource
                    { ControlId = target.Id, FileId = (long)identities["slot/" + pair.Key] });
        }

        static void UpdateFileResult(TargetResult result)
        {
            var snapshot = BuildFiles.Snapshot(result.Path);
            result.Sha256 = snapshot.Sha256;
            result.MetaSha256 = snapshot.MetaSha256;
            result.Guid = snapshot.MetaSha256 == null ? null : AssetDatabase.AssetPathToGUID(result.Path);
        }
    }
}
