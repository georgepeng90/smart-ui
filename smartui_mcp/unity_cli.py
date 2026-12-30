"""通过官方 Unity CLI 命令执行插件随附的预制体构建脚本。"""

import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from .unity_script import SCRIPT_DIRECTORY, SCRIPT_ENTRY, SCRIPT_NAME, write_script


COMMAND_ID = "script run"
COMMAND_PACKAGE = "Unity.Pipeline.Editor"
COMMAND_PARAMETERS = {
    "file": ("String", True),
    "entry": ("String", False),
    "args": ("JArray", False),
    "mode": ("String", False),
    "timeout": ("Double", False),
}


class UnityCliError(ValueError):
    """Unity CLI 调用失败；indeterminate 表示需要检查同一次执行的结果。"""

    def __init__(self, message, *, indeterminate=False, response=None):
        if indeterminate:
            message += "。执行结果未确定，请检查同一次请求的结果文件和目标资源，避免重复提交"
        super().__init__(message)
        self.indeterminate = indeterminate
        self.response = response


class UnityCliClient:
    def __init__(self, *, timeout_seconds=180):
        if type(timeout_seconds) is not int or not 1 <= timeout_seconds <= 86400:
            raise ValueError("Unity CLI 超时秒数必须是 1 到 86400 之间的整数")
        self.timeout_seconds = timeout_seconds

    def inspect(self, project_root):
        project = Path(project_root).resolve()
        registration, _ = self._inspect(project)
        return {
            "project_path": str(project),
            "command": COMMAND_ID,
            "available": registration is not None,
            "registration": registration,
        }

    def _inspect(self, project):
        if not project.is_dir():
            raise UnityCliError(f"Unity 工程目录不存在：{project}")
        options = self._command_options(project)
        result_only = "--result-only" in options
        query = ("--query", COMMAND_ID, "--detail", "full") if {"--query", "--detail"} <= options else ()
        response = self._run(project, *query, result_only=result_only)
        commands = response["data"].get("commands")
        if not isinstance(commands, list) or any(not isinstance(row, dict) for row in commands):
            raise UnityCliError(f"Unity CLI 命令目录缺少有效的 data.commands：{project}")
        matches = [
            row for row in commands
            if row.get("name") == "run" and row.get("group") == "script" and row.get("package") == COMMAND_PACKAGE
        ]
        if len(matches) > 1:
            raise UnityCliError(f"Unity CLI 命令目录重复登记了 {COMMAND_ID}：{project}")
        registration = matches[0] if matches else None
        if registration is not None:
            parameters = registration.get("parameters")
            if not isinstance(parameters, list) or any(not isinstance(row, dict) for row in parameters):
                raise UnityCliError(f"Unity CLI 命令 {COMMAND_ID} 缺少参数定义：{project}")
            for name, (kind, required) in COMMAND_PARAMETERS.items():
                matching = [row for row in parameters if row.get("name") == name]
                if len(matching) != 1 or matching[0].get("type") != kind or matching[0].get("required") is not required:
                    raise UnityCliError(f"Unity CLI 命令 {COMMAND_ID} 的 {name} 参数定义不匹配（要求 {kind}）：{project}")
        return registration, result_only

    def inspect_ui(self, project_root, request):
        project = Path(project_root).resolve()
        registration, result_only = self._inspect(project)
        if registration is None:
            raise UnityCliError(f"目标 Unity Editor 未登记官方命令 {COMMAND_ID}：{project}")
        script = SCRIPT_DIRECTORY / "InspectUGUI.cs"
        if not script.is_file() or script.resolve().is_relative_to(project / "Assets"):
            raise UnityCliError(f"需要插件随附的独立检查脚本：{script}")
        response = self._run(
            project, COMMAND_ID, "--file", str(script), "--entry", "SmartUI.UGUI.Editor.InspectUGUI.Main",
            "--args", json.dumps([json.dumps(request, ensure_ascii=False)], ensure_ascii=False),
            "--mode", "ephemeral", "--timeout", str(self.timeout_seconds), executing=True, read_only=True, result_only=result_only,
        )
        execution = response if result_only else response["data"].get("result")
        result = execution.get("result") if isinstance(execution, dict) else None
        if not isinstance(result, dict) or type(result.get("is_playing")) is not bool:
            raise UnityCliError(f"缺少 Unity 界面检查结果：{execution}")
        return result

    def execute(self, project_root, request_path):
        project = Path(project_root).resolve()
        request = Path(request_path).absolute()
        if not request.is_relative_to(project) or request.resolve() != request or not request.is_file():
            raise UnityCliError(f"Unity 执行请求必须是工程目录 {project} 下的现有文件：{request}")
        registration, result_only = self._inspect(project)
        if registration is None:
            raise UnityCliError(f"目标 Unity Editor 未登记官方命令 {COMMAND_ID}：{project}")
        script = SCRIPT_DIRECTORY / SCRIPT_NAME
        if script.is_file():
            return self._execute_script(project, request, script, result_only)
        dispatched = False
        try:
            with TemporaryDirectory(prefix="smartui-unity-") as directory:
                script = Path(directory) / SCRIPT_NAME
                write_script(script)
                dispatched = True
                return self._execute_script(project, request, script, result_only)
        except OSError as exc:
            raise UnityCliError(f"无法处理 SmartUI 构建脚本：{exc}", indeterminate=dispatched) from exc

    def _execute_script(self, project, request, script, result_only):
        if script.resolve().is_relative_to(project / "Assets"):
            raise UnityCliError(f"SmartUI 构建脚本必须在工程 Assets 目录之外：{script}")
        response = self._run(
            project, COMMAND_ID, "--file", str(script), "--entry", SCRIPT_ENTRY,
            "--args", json.dumps([str(request)]), "--mode", "ephemeral",
            "--timeout", str(self.timeout_seconds), executing=True, result_only=result_only,
        )
        execution = response if result_only else response["data"].get("result")
        receipt = execution.get("result") if isinstance(execution, dict) else None
        if (
            not isinstance(receipt, dict)
            or receipt.keys() != {"request_id", "result_path", "status"}
            or receipt["request_id"] != request.parent.name
            or receipt["result_path"] != request.with_name("result.json").relative_to(project).as_posix()
            or receipt["status"] not in ("success", "failed")
        ):
            raise UnityCliError(
                f"Unity CLI {COMMAND_ID} 缺少有效的 SmartUI 执行回执（{project}）",
                indeterminate=True, response=response,
            )
        return receipt

    def _command_options(self, project):
        context = f"Unity CLI 命令选项检查（{project}）"
        completed = self._invoke(["unity", "--no-banner", "command", "--help"], context)
        help_text = completed.stdout.decode("utf-8", errors="replace")
        options = {line.split(maxsplit=1)[0] for line in help_text.splitlines() if line.lstrip().startswith("--")}
        if completed.returncode != 0 or "--project-path" not in options:
            details = completed.stderr.decode("utf-8", errors="replace").strip() or help_text.strip()
            raise UnityCliError(f"{context}失败，无法确认 --project-path 选项：{details}")
        return options

    def _invoke(self, argv, context, *, executing=False):
        try:
            return subprocess.run(
                argv,
                shell=False,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=self.timeout_seconds + 5,
            )
        except subprocess.TimeoutExpired as exc:
            raise UnityCliError(f"{context}等待超时", indeterminate=executing) from exc
        except OSError as exc:
            raise UnityCliError(f"{context}无法启动：{exc}") from exc

    def _run(self, project, *arguments, result_only, executing=False, read_only=False):
        may_write = executing and not read_only
        argv = [
            "unity", "--format", "json", "--no-banner", "--non-interactive",
            "command", "--project-path", str(project), "--timeout", str(self.timeout_seconds),
        ]
        if result_only:
            argv.append("--result-only")
        argv.extend(arguments)
        operation = COMMAND_ID if executing else "命令发现"
        context = f"Unity CLI {operation}（{project}）"
        completed = self._invoke(argv, context, executing=may_write)
        try:
            response = json.loads(completed.stdout)
        except ValueError:
            response = None
        data = response.get("data") if isinstance(response, dict) else None
        cli_failed = isinstance(response, dict) and (response.get("success") is False or response.get("errors"))
        script_failed = executing and isinstance(data, dict) and data.get("success") is False
        if completed.returncode != 0 or cli_failed or script_failed:
            stderr = completed.stderr.decode("utf-8", errors="replace").strip()
            stdout = completed.stdout.decode("utf-8", errors="replace").strip()
            details = "\n".join(filter(None, (stdout, stderr)))
            raise UnityCliError(
                f"{context}失败（退出码 {completed.returncode}）：{details}",
                indeterminate=may_write,
                response=response,
            )
        # 命令目录始终含目标工程，只有脚本执行的 --result-only 响应省略了外层信息。
        if executing and result_only and isinstance(response, dict):
            return response
        if not isinstance(data, dict) or response.get("success") is not True:
            raise UnityCliError(
                f"{context}返回了无效的 Unity CLI JSON 响应", indeterminate=may_write, response=response,
            )
        expected = f"command {COMMAND_ID}" if executing else "command"
        if response.get("command") != expected or (executing and data.get("command") != COMMAND_ID):
            raise UnityCliError(
                f"{context}返回的命令不匹配，command={response.get('command')!r}，data.command={data.get('command')!r}",
                indeterminate=may_write, response=response,
            )
        target = data.get("target")
        reported_path = target.get("projectPath") if isinstance(target, dict) else None
        if not isinstance(reported_path, str) or not Path(reported_path).is_absolute() or Path(reported_path).resolve() != project:
            raise UnityCliError(
                f"{context}返回的工程路径不匹配：{reported_path!r}",
                indeterminate=may_write, response=response,
            )
        if executing and data.get("success") is not True:
            raise UnityCliError(f"{context}失败，未返回有效的执行状态", indeterminate=may_write, response=response)
        return response
