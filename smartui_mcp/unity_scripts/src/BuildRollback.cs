using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using UnityEditor;

namespace SmartUI.UGUI.Editor
{
    // Only include outputs that actually reach a write boundary, never external Sprite inputs.
    internal sealed class BuildRollback
    {
        readonly string directory;
        readonly Dictionary<string, string> backups = new();
        readonly List<string> assets = new();
        readonly Dictionary<string, string> states = new();
        readonly BuildResult result;

        internal BuildRollback(string requestId, BuildResult result)
        {
            this.result = result;
            directory = BuildFiles.RelativePath($".smartui/recovery/unity-{requestId}");
        }

        internal void Capture(string assetPath, string statePath)
        {
            if (assets.Count == 0 && Directory.Exists(directory))
                throw new IOException($"Unresolved backup at '{directory}'.");
            Directory.CreateDirectory(directory);
            string state = Path.GetRelativePath(PrefabAssets.ProjectPath, statePath).Replace('\\', '/');
            foreach (var path in new[] { assetPath, assetPath + ".meta", state, state + ".pending" })
            {
                string source = BuildFiles.RelativePath(path);
                string copy = null;
                if (File.Exists(source))
                {
                    copy = $"{backups.Count}.old";
                    File.Copy(source, Path.Combine(directory, copy));
                }
                backups.Add(path, copy);
            }
            BuildFiles.Write(
                Path.Combine(directory, "restore.json"),
                backups,
                replace: true);
            states.Add(assetPath, state);
            assets.Add(assetPath);
            result.TouchedAssets = assets.ToArray();
        }

        internal void Restore()
        {
            var errors = new List<string>();
            var restored = new List<string>();
            foreach (var pair in backups.Reverse())
            {
                try
                {
                    var path = BuildFiles.RelativePath(pair.Key);
                    if (pair.Value == null)
                    {
                        if (File.Exists(path))
                            File.Delete(path);
                    }
                    else
                    {
                        var source = Path.Combine(directory, pair.Value);
                        if (PrefabAssets.FileHash(path) != PrefabAssets.FileHash(source))
                            File.Copy(
                                source,
                                path,
                                true);
                    }
                }
                catch (Exception error)
                {
                    errors.Add($"{pair.Key} {error.Message}");
                }
            }
            if (assets.Any(path => backups[path] == null))
            {
                try
                {
                    AssetDatabase.Refresh(ImportAssetOptions.ForceSynchronousImport);
                }
                catch (Exception error)
                {
                    errors.Add($"AssetDatabase.Refresh {error.Message}");
                }
            }
            foreach (var path in assets)
            {
                try
                {
                    if (File.Exists(BuildFiles.RelativePath(path)))
                        AssetDatabase.ImportAsset(path, ImportAssetOptions.ForceSynchronousImport | ImportAssetOptions.ForceUpdate);
                    var state = states[path];
                    foreach (var key in new[] { path, path + ".meta", state, state + ".pending" })
                    {
                        var backup = backups[key];
                        if (PrefabAssets.FileHash(BuildFiles.RelativePath(key)) !=
                            (backup == null ? null : PrefabAssets.FileHash(Path.Combine(directory, backup))))
                            throw new IOException($"'{key}' differs after rollback.");
                    }
                    restored.Add(path);
                }
                catch (Exception error)
                {
                    errors.Add($"{path} {error.Message}");
                }
            }
            result.RestoredAssets = restored.ToArray();
            if (errors.Count == 0)
                return;
            result.RecoveryRequired = true;
            result.RecoveryPath = directory;
            result.Error += "\nRollback incomplete. " + string.Join("\n", errors);
        }

        internal void Discard()
        {
            if (result.RecoveryRequired || backups.Count == 0)
                return;
            foreach (var name in backups.Values.Where(name => name != null))
                File.Delete(Path.Combine(directory, name));
            File.Delete(Path.Combine(directory, "restore.json"));
            Directory.Delete(directory);
        }
    }
}
