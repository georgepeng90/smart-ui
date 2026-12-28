"""用子进程替身检查 Unity CLI 参数与失败处理。"""

import json
from pathlib import Path
import subprocess
import sys

import pytest

from smartui_mcp.unity_cli import UnityCliClient, UnityCliError
from smartui_mcp.unity_script import SCRIPT_NAME, write_script


@pytest.fixture
def cli(tmp_path, monkeypatch):
    project = tmp_path / "含空格 Unity 工程 & UI"
    project.mkdir()
    request = project / "smart-ui" / "unity" / "operations" / ("a" * 32) / "request.json"
    request.parent.mkdir(parents=True)
    request.write_text("{}", encoding="utf-8")
    log = tmp_path / "calls.jsonl"
    script = tmp_path / "fake_cli.py"
    script.write_text(
        """
import json
import os
from pathlib import Path
import sys

args = sys.argv[2:]
with Path(sys.argv[1]).open("a", encoding="utf-8") as log:
    log.write(json.dumps(args) + "\\n")
case = os.environ["SMARTUI_TEST_CLI_CASE"]
mode = os.environ["SMARTUI_TEST_CLI_MODE"]
if "--help" in args:
    if case == "help_failed":
        print("Command help unavailable", file=sys.stderr)
        sys.exit(1)
    if case == "help_invalid":
        print("No command options")
        sys.exit(0)
    print("  --project-path <path>      Path to Unity project")
    print("  --timeout <seconds>        Timeout in seconds")
    if mode != "catalog":
        print("  --query [term]             Search editor commands")
        print("  --detail [level]           Listing detail")
    if mode == "result_only":
        print("  --result-only              Print command result")
    else:
        print("  --result-only-example      Different option")
    sys.exit(0)
target = Path(args[args.index("--project-path") + 1])
data = {"target": {"projectPath": str(target)}}
response = {"success": True, "command": "command", "data": data, "errors": [], "warnings": []}
if "--file" not in args:
    if case == "discovery_failed":
        print(json.dumps({
            "success": False, "data": None,
            "errors": [{"code": "COMMAND_FAILED", "message": "Not a Unity project"}],
        }))
        sys.exit(1)
    registration = {
        "name": "run", "group": "script", "package": "Unity.Pipeline.Editor",
        "parameters": [
            {"name": "file", "type": "String", "required": True},
            {"name": "entry", "type": "String", "required": False},
            {"name": "args", "type": "JArray", "required": False},
            {"name": "mode", "type": "String", "required": False},
            {"name": "timeout", "type": "Double", "required": False},
            {"name": "dry-run", "type": "Boolean", "required": False},
        ],
    }
    if case == "missing":
        registration = {"group": "smartui", "name": "execute", "parameters": []}
    if case == "non_official":
        registration["package"] = "Project.Editor"
    if case == "wrong_parameter":
        registration["parameters"][0]["name"] = "path"
    if case == "wrong_project":
        data["target"]["projectPath"] = str(target.parent / "Different Project")
    data["commands"] = [registration]
    if mode == "catalog":
        data["commands"].insert(0, {"group": "script", "name": "eval", "parameters": []})
    if case == "discovery_errors":
        response["errors"] = [{"message": "Listing incomplete"}]
    elif case == "wrong_listing":
        response["command"] = "status"
    elif case == "missing_commands":
        del data["commands"]
    elif case == "missing_discovery_target":
        del data["target"]
else:
    if case == "timeout":
        import time
        time.sleep(60)
    if case == "editor_failed":
        print(json.dumps({
            "success": False, "data": None,
            "errors": [{"code": "COMMAND_FAILED", "message": "Editor timed out"}],
        }))
        print("Editor diagnostic", file=sys.stderr)
        sys.exit(1)
    if case == "malformed":
        print("broken")
        sys.exit(0)
    path = Path(args[args.index("--file") + 1])
    assert "class PrefabBuild" in path.read_text(encoding="utf-8")
    receipt = {"request_id": "a" * 32, "result_path": "smart-ui/unity/operations/" + "a" * 32 + "/result.json",
               "status": "success"}
    execution = {
        "result": receipt, "diagnostics": [], "compileMs": 16, "executeMs": 2, "assemblyName": "TestScript",
    }
    response["command"] = "command script run"
    data.update({
        "success": True, "command": "script run", "result": execution,
        "parameters": {"file": str(path), "entry": args[args.index("--entry") + 1],
                       "args": json.loads(args[args.index("--args") + 1]), "mode": "ephemeral"},
    })
    if case == "wrong_id":
        receipt["request_id"] = "b" * 32
    elif case == "wrong_result":
        receipt["result_path"] = "another/result.json"
    elif case == "build_failed":
        receipt["status"] = "failed"
    elif case == "invalid_status":
        receipt["status"] = "unknown"
    elif case == "wrong_execution_project":
        data["target"]["projectPath"] = str(target.parent / "Different Project")
    elif case == "missing_execution_target":
        del data["target"]
    elif case == "wrong_command":
        response["command"] = "command script eval"
    elif case == "wrong_inner_command":
        data["command"] = "script eval"
    elif case == "command_list":
        response["command"] = "command"
        response["data"] = {"commands": [], "target": data["target"]}
    elif case == "outer_failure":
        response["success"] = False
        response["errors"] = [{"message": "Command rejected"}]
    elif case == "missing_outer_success":
        del response["success"]
    elif case == "execution_errors":
        response["errors"] = [{"message": "Execution incomplete"}]
    elif case == "inner_failure":
        data["success"] = False
        execution["diagnostics"] = [{"message": "Compilation failed"}]
    elif case == "missing_inner_success":
        del data["success"]
    elif case == "missing_execution":
        data["result"] = None
    elif case == "missing_receipt":
        execution["result"] = None
    if case == "unexpected_format":
        response = response if mode == "result_only" else execution
    elif mode == "result_only" and case != "command_list":
        response = execution
        if case == "inner_failure":
            response = {"success": False, "errors": [{"message": "Compilation failed"}]}
print(json.dumps(response))
""",
        encoding="utf-8",
    )
    monkeypatch.setenv("SMARTUI_TEST_CLI_CASE", "ok")
    monkeypatch.setenv("SMARTUI_TEST_CLI_MODE", "catalog")
    original_run = subprocess.run

    def run_fake(argv, **options):
        assert argv[0] == "unity"
        assert options["shell"] is False
        assert options["stdin"] == subprocess.DEVNULL
        assert options["timeout"] == 185
        if "--file" in argv:
            options["timeout"] = 1
        return original_run([sys.executable, str(script), str(log), *argv[1:]], **options)

    monkeypatch.setattr(subprocess, "run", run_fake)

    def calls():
        return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]

    return UnityCliClient(), project, request, calls


@pytest.mark.parametrize("mode", ["result_only", "catalog", "query"])
def test_discovers_then_executes_fixed_command(cli, monkeypatch, mode):
    client, project, request, calls = cli
    monkeypatch.setenv("SMARTUI_TEST_CLI_MODE", mode)
    assert client.execute(project, request) == {
        "request_id": "a" * 32, "result_path": request.with_name("result.json").relative_to(project).as_posix(),
        "status": "success",
    }
    help_call, discovery, execute = calls()
    assert help_call == ["--no-banner", "command", "--help"]
    common_args = [
        "--format", "json", "--no-banner", "--non-interactive",
        "command", "--project-path", str(project), "--timeout", "180",
    ]
    if mode == "result_only":
        common_args.append("--result-only")
    query = [] if mode == "catalog" else ["--query", "script run", "--detail", "full"]
    assert discovery == [*common_args, *query]
    script = Path(execute[execute.index("--file") + 1])
    assert script.is_absolute() and not script.is_relative_to(project)
    assert script.name == "SmartUIBuild.cs"
    assert execute == [
        *common_args, "script run", "--file", str(script),
        "--entry", "SmartUI.UGUI.Editor.PrefabBuild.Execute", "--args", json.dumps([str(request)]),
        "--mode", "ephemeral", "--timeout", "180",
    ]


def test_dispatches_the_packaged_script_from_the_plugin(cli, monkeypatch, tmp_path):
    client, project, request, calls = cli
    plugin = tmp_path / "插件 安装目录"
    plugin.mkdir()
    script = plugin / SCRIPT_NAME
    write_script(script)
    monkeypatch.setattr("smartui_mcp.unity_cli.SCRIPT_DIRECTORY", plugin)

    assert client.execute(project, request)["status"] == "success"
    _, _, execute = calls()
    assert execute[execute.index("--file") + 1] == str(script)


def test_returns_a_valid_failed_build_receipt(cli, monkeypatch):
    client, project, request, calls = cli
    monkeypatch.setenv("SMARTUI_TEST_CLI_CASE", "build_failed")
    assert client.execute(project, request)["status"] == "failed"
    assert len(calls()) == 3


@pytest.mark.parametrize("case", ["missing", "non_official"])
def test_inspection_reports_missing_registration(cli, monkeypatch, case):
    client, project, request, calls = cli
    monkeypatch.setenv("SMARTUI_TEST_CLI_CASE", case)
    assert client.inspect(project) == {
        "project_path": str(project), "command": "script run",
        "available": False, "registration": None,
    }
    with pytest.raises(UnityCliError, match="未登记官方命令") as error:
        client.execute(project, request)
    assert not error.value.indeterminate
    assert all("--file" not in call for call in calls())


@pytest.mark.parametrize(
    ("case", "reason"),
    [("help_failed", "Command help unavailable"), ("help_invalid", "无法确认 --project-path")],
)
def test_invalid_options_block_discovery(cli, monkeypatch, case, reason):
    client, project, request, calls = cli
    monkeypatch.setenv("SMARTUI_TEST_CLI_CASE", case)
    with pytest.raises(UnityCliError, match=reason) as error:
        client.execute(project, request)
    assert not error.value.indeterminate
    assert calls() == [["--no-banner", "command", "--help"]]


@pytest.mark.parametrize(
    ("case", "reason"),
    [
        ("wrong_parameter", "file 参数定义不匹配"),
        ("discovery_failed", "Not a Unity project"),
        ("wrong_project", "返回的工程路径不匹配"),
        ("missing_discovery_target", "返回的工程路径不匹配"),
        ("discovery_errors", "Listing incomplete"),
        ("wrong_listing", "返回的命令不匹配"),
        ("missing_commands", "缺少有效的 data.commands"),
    ],
)
def test_discovery_failure_blocks_dispatch(cli, monkeypatch, case, reason):
    client, project, request, calls = cli
    monkeypatch.setenv("SMARTUI_TEST_CLI_CASE", case)
    with pytest.raises(UnityCliError, match=reason) as error:
        client.execute(project, request)
    assert not error.value.indeterminate
    assert len(calls()) == 2
    assert all("--file" not in call for call in calls())


@pytest.mark.parametrize(
    ("case", "reason"),
    [
        ("timeout", "等待超时"), ("editor_failed", "Editor timed out"), ("malformed", "无效的 Unity CLI JSON"),
        ("wrong_execution_project", "返回的工程路径不匹配"),
        ("missing_execution_target", "返回的工程路径不匹配"),
        ("missing_outer_success", "无效的 Unity CLI JSON"), ("unexpected_format", "无效的 Unity CLI JSON"),
        ("wrong_command", "返回的命令不匹配"), ("wrong_inner_command", "返回的命令不匹配"),
        ("command_list", "返回的命令不匹配"),
        ("outer_failure", "Command rejected"), ("execution_errors", "Execution incomplete"),
        ("missing_inner_success", "失败"), ("missing_execution", "缺少有效的 SmartUI 执行回执"),
        ("inner_failure", "Compilation failed"), ("missing_receipt", "缺少有效的 SmartUI 执行回执"),
        ("wrong_id", "缺少有效的 SmartUI 执行回执"), ("wrong_result", "缺少有效的 SmartUI 执行回执"),
        ("invalid_status", "缺少有效的 SmartUI 执行回执"),
    ],
)
def test_execution_failure_preserves_diagnostics_and_does_not_retry(cli, monkeypatch, case, reason):
    client, project, request, calls = cli
    monkeypatch.setenv("SMARTUI_TEST_CLI_CASE", case)
    with pytest.raises(UnityCliError, match=reason) as error:
        client.execute(project, request)
    assert error.value.indeterminate
    if case == "editor_failed":
        assert "Editor diagnostic" in str(error.value)
        assert error.value.response["errors"][0]["code"] == "COMMAND_FAILED"
    if case == "inner_failure":
        assert error.value.response["data"]["result"]["diagnostics"][0]["message"] == "Compilation failed"
    assert len(calls()) == 3
    assert sum("--file" in call for call in calls()) == 1


@pytest.mark.parametrize(
    ("case", "reason"),
    [
        ("command_list", "缺少有效的 SmartUI 执行回执"), ("inner_failure", "Compilation failed"),
        ("wrong_id", "缺少有效的 SmartUI 执行回执"), ("unexpected_format", "缺少有效的 SmartUI 执行回执"),
    ],
)
def test_result_only_failure_never_replays_the_command(cli, monkeypatch, case, reason):
    client, project, request, calls = cli
    monkeypatch.setenv("SMARTUI_TEST_CLI_MODE", "result_only")
    monkeypatch.setenv("SMARTUI_TEST_CLI_CASE", case)
    with pytest.raises(UnityCliError, match=reason) as error:
        client.execute(project, request)
    assert error.value.indeterminate
    assert len(calls()) == 3
    assert sum("--file" in call for call in calls()) == 1
