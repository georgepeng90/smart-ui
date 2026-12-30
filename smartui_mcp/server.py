"""提供 PhotoCraft 制作与 SmartUI 项目管理 MCP 工具。"""

import asyncio
import base64
import hashlib
import json
import shutil
import tempfile
from pathlib import Path
from typing import Annotated, Any, Literal

from mcp.server.fastmcp import FastMCP, Image
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictFloat, StrictInt, StrictStr

from .client import PhotoCraftClient
from .photocraft import editable_parts, read_document
from .projects import ProjectStore, ProjectError
from .references import inspect_reference
from .pipeline import draw_component, plan_component


class VisualCheckItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    component_id: StrictStr
    label: StrictStr
    region: list[StrictInt] | None = None
    scale: StrictFloat = 1.0


class ControlTarget(BaseModel):
    model_config = ConfigDict(extra="forbid")

    layout_id: StrictStr
    node_id: StrictStr


class DesignImage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: StrictStr
    source_path: StrictStr
    provenance: dict[str, Any]
    geometry: dict[str, Any] | None = None


class DesignSource(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: StrictStr
    version: StrictStr


class DesignLayout(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: StrictStr
    width: StrictInt
    height: StrictInt
    background: StrictStr
    nodes: list[dict[str, Any]]
    safe_area: dict[str, Any] | None = None
    checks: dict[str, Any] | None = None
    unity_adaptation: dict[str, Any] | None = None
    source: DesignSource | None = None


class CompositionNodeBase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: StrictStr
    x: StrictInt
    y: StrictInt


class CompositionComponent(CompositionNodeBase):
    kind: Literal["component"]
    component_id: StrictStr
    width: StrictInt
    height: StrictInt
    region: list[StrictInt] | None = None


class CompositionImage(CompositionNodeBase):
    kind: Literal["image"]
    asset_id: StrictStr
    width: StrictInt
    height: StrictInt
    region: list[StrictInt] | None = None


class CompositionText(CompositionNodeBase):
    kind: Literal["text"]
    text: StrictStr
    font_path: StrictStr
    font_size: StrictInt
    color: StrictStr
    stroke_width: StrictInt = 0
    stroke_color: StrictStr = "#000000"


CompositionNode = Annotated[CompositionComponent | CompositionImage | CompositionText, Field(discriminator="kind")]


def _project_summary(context):
    """返回当前制作定义和检查状态，省略冗长原生节点检查。"""
    from copy import deepcopy
    data = deepcopy(context["data"])
    for component in data["components"].values():
        if component["latest_run"]:
            component["latest_run"].pop("inspection", None)
    from .layout import ProjectLayout
    return {"project_root": context["project_root"], "data_root": ProjectLayout(context["project_root"]).data_root,
            "revision": context["revision"], **data}


def _document_path(document: str) -> str:
    path = Path(document)
    if not path.is_absolute() or path.suffix.lower() != ".pcraft":
        raise ValueError(f"document 必须是绝对 .pcraft 路径：{document}")
    return str(path)


def _verified_png(artifact, label):
    path = Path(artifact["path"])
    payload = path.read_bytes()
    if hashlib.sha256(payload).hexdigest() != artifact["sha256"]:
        raise ProjectError(f"返回的{label} SHA-256 不符：{path}")
    return Image(data=payload, format="png")


def _comparison_image(result):
    return _verified_png(result["comparison"]["images"]["comparison"], "对照图片")


def _page_build_content(result):
    files = result["page_build"]["files"]
    content = [json.dumps(result, ensure_ascii=False), _verified_png(files["overview"], "页面干净稿")]
    if "annotated" in files:
        content.append(_verified_png(files["annotated"], "页面适配标注图"))
    return content


def _visual_check_content(result):
    images = result["visual_check"]["images"]
    content = [json.dumps(result, ensure_ascii=False), _verified_png(images["overview"], "视觉检查总览图")]
    if "grayscale" in images:
        content.append(_verified_png(images["grayscale"], "视觉检查灰度图"))
    return content


def _image_content(result):
    record = result["image"]
    path = Path(record["path"])
    payload = path.read_bytes()
    if hashlib.sha256(payload).hexdigest() != record["sha256"]:
        raise ProjectError(f"返回的图像资产 SHA-256 不符：{path}")
    image_format = {".png": "png", ".jpg": "jpeg", ".webp": "webp"}[path.suffix]
    return [json.dumps(result, ensure_ascii=False), Image(data=payload, format=image_format)]


def _composition_content(result):
    return [json.dumps(result, ensure_ascii=False),
            _verified_png(result["composition"]["images"]["overview"], "组合预览")]


def create_server(client: PhotoCraftClient | None = None) -> FastMCP:
    renderer = client if client is not None else PhotoCraftClient()
    projects = ProjectStore()
    from .unity import UnityStore
    unity = UnityStore(projects)
    from .unity_builds import UnityBuildStore
    unity_builds = UnityBuildStore(unity)
    from .control_editing import ControlEditor
    control_editor = ControlEditor(unity_builds)
    server = FastMCP(
        "SmartUI PhotoCraft",
        instructions=(
            "通过 PhotoCraft 无窗口引擎制作可编辑 .pcraft，项目程序先严格预检，再执行、保存重开并核验。"
            "局部修改使用计划节点 key。失败保留候选文件与请求记录，不自动重放写操作。"
            "制作页面先用 project_search_reusable 查控件和图素。缺少合适控件时，可从已有分组提取。"
            "已有可编辑设计资料时，用 project_import_design 预演图像和页面批量导入。"
            "正式页面使用控件实例、独立图文和布局。用 project_check_delivery 检查预览和 Unity 构建条件，技术检查不代表用户美术确认。"
        ),
    )

    @server.tool()
    async def photocraft_status() -> Any:
        """返回本机 PhotoCraft CLI 的路径、完整版本、可执行文件的 SHA-256 和制作所缺的接口与命令。"""
        return await asyncio.to_thread(renderer.status)

    @server.tool()
    async def photocraft_inspect_document(document: str, view: Literal["full", "editable"] = "full") -> Any:
        """核验绝对路径的 .pcraft。editable 按图层列出形状填充、路径描边和有序图层效果，full 返回原生属性与内容摘要。"""
        result = await asyncio.to_thread(read_document, Path(_document_path(document)))
        if view == "editable":
            return {"width": result["width"], "height": result["height"],
                    "nodes": [{key: node[key] for key in ("id", "name", "kind", "parent")} | editable_parts(node)
                              for node in result["nodes"]]}
        return {key: value for key, value in result.items() if key != "manifest"}

    @server.tool(structured_output=False)
    async def photocraft_preview(document: str) -> list[Any]:
        """在独立会话中打开 .pcraft 并返回原尺寸 PNG，不修改源文件。"""
        path = Path(_document_path(document))
        def render():
            project = next((parent for parent in path.parents
                            if (parent / "ProjectSettings/ProjectVersion.txt").is_file()), None)
            if project is None:
                project = next((parent.parent for parent in path.parents if parent.name == "smart-ui"), path.parent)
            temporary_root = project / ".smartui/temp"
            temporary_root.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=temporary_root) as temporary:
                shutil.copyfile(path, Path(temporary) / path.name)
                with renderer.session(Path(temporary), preview_only=True) as session:
                    opened = session.call("doc.open", {"path": path.name})
                    result = session.call("doc.render", {"maxSide": 0})
            if not isinstance(result, dict) or result.get("mime") != "image/png":
                raise ValueError("PhotoCraft 未返回文档 PNG")
            payload = base64.b64decode(result["base64"], validate=True)
            return {"document": str(path), "width": opened["width"], "height": opened["height"]}, payload
        info, payload = await asyncio.to_thread(render)
        return [json.dumps(info, ensure_ascii=False), Image(data=payload, format="png")]

    @server.tool()
    async def project_create(project_root: str, project_id: str, name: str) -> Any:
        """创建项目；制作资料统一保存于工程根目录的 smart-ui/，Unity 正式图元单独导出至 Assets。"""
        return _project_summary(await asyncio.to_thread(projects.create, project_root, project_id, name))

    @server.tool()
    async def project_context(project_root: str, view: Literal["full", "ui"] = "full",
                              query: StrictStr = "", limit: StrictInt = 20, offset: StrictInt = 0) -> Any:
        """制作页面时用 view=ui 读取规范和分页的布局、文字角色及组件索引。默认 full 读取完整制作资料。"""
        if view == "ui":
            return await asyncio.to_thread(projects.ui_context, project_root, query, limit=limit, offset=offset)
        if query or limit != 20 or offset:
            raise ProjectError("仅 view=ui 支持查询和分页")
        return _project_summary(await asyncio.to_thread(projects.context, project_root))

    @server.tool()
    async def project_update_ui_settings(project_root: str, expected_revision: str, settings: dict[str, Any]) -> Any:
        """保存项目参考尺寸和滚动默认行为；project_context 返回当前设置。"""
        return _project_summary(await asyncio.to_thread(
            projects.update_ui_settings, project_root, expected_revision, settings))

    @server.tool()
    async def project_set_public_images(project_root: str, expected_revision: str, asset_ids: list[StrictStr]) -> Any:
        """设置项目中公开可复用的已登记图素 ID。"""
        return _project_summary(await asyncio.to_thread(
            projects.set_public_images, project_root, expected_revision, asset_ids))

    @server.tool()
    async def project_search_reusable(project_root: str, query: StrictStr = "",
                                      image_scope: Literal["public", "project"] = "public",
                                      width: StrictInt | None = None, height: StrictInt | None = None) -> Any:
        """按用途、名称或完整图像 SHA-256 查复用候选。传目标内容宽高检查切片几何和控件尺寸。image_scope=project 包含项目内图素。"""
        return await asyncio.to_thread(unity.search_reusable, project_root, query,
                                       image_scope=image_scope, width=width, height=height)

    @server.tool()
    async def project_inspect_control(project_root: str, control_id: StrictStr, parameters: dict[str, Any] | None = None,
                                      width: StrictInt | None = None, height: StrictInt | None = None) -> Any:
        """用指定参数和尺寸试排单个控件，查看实例写法、使用位置、资源依赖与阻塞原因。无需 Unity。"""
        return await asyncio.to_thread(unity.inspect_control, project_root, control_id,
                                       parameters=parameters, width=width, height=height)

    @server.tool()
    async def project_find_repetitions(project_root: str, layout_id: StrictStr | None = None,
                                        node_id: StrictStr | None = None, limit: StrictInt = 20,
                                        offset: StrictInt = 0) -> Any:
        """查找重复分组、可公开的文字和图像差异以及已有控件。可聚焦某页面或分组，结果供判断用途，不会自动合并。"""
        return await asyncio.to_thread(projects.find_repetitions, project_root, layout_id, node_id,
                                       limit=limit, offset=offset)

    @server.tool()
    async def project_add_reference(project_root: str, expected_revision: str, reference_id: str, source_path: str) -> Any:
        """登记 PNG/JPEG/WebP 参考，原图归档到 references 目录并计算摘要。

        原输入保持只读；归档使用 reference_id/原文件名，不覆盖已有文件。查看参考时生成预览。
        """
        return _project_summary(await asyncio.to_thread(
            projects.import_reference, project_root, expected_revision, reference_id, source_path))

    @server.tool(structured_output=False)
    async def project_inspect_reference(project_root: str, reference_id: str, region: list[int] | None = None,
                                        patches: list[dict[str, Any]] | None = None, coordinate_size: list[int] | None = None) -> list[Any]:
        """返回参考区域图片和原图取色依据，不自动判断艺术风格。

        region=[x,y,width,height] 控制预览；patches=[{id,rect:[x,y,width,height]}] 指定取样色块。
        坐标都相对完整参考图。coordinate_size 省略时使用原图坐标，传 [1080,1920] 时按该基准映射。
        返回原始 RGB 中位数、通道范围和透明度；不进行 ICC 转换或背景合成。
        """
        current = await asyncio.to_thread(projects.context, project_root)
        if reference_id not in current["data"]["references"]:
            raise ProjectError("未登记参考：" + reference_id)
        result = await asyncio.to_thread(inspect_reference, project_root, current["data"]["references"][reference_id],
                                        region, [] if patches is None else patches, coordinate_size)
        return [json.dumps(result, ensure_ascii=False), Image(data=await asyncio.to_thread(Path(result["preview"]).read_bytes), format="png")]

    @server.tool()
    async def project_update_style(project_root: str, expected_revision: str, description: str,
                                   rules: list[dict[str, Any]], parameters: dict[str, Any], reference_ids: list[str]) -> Any:
        """更新风格。规则和参考变化只提示 style_review，共用参数变化需用 project_draw_component 核对计划。"""
        return _project_summary(await asyncio.to_thread(projects.update_style, project_root, expected_revision,
                                                        description, rules, parameters, reference_ids))

    @server.tool()
    async def project_repair_typography(project_root: str, expected_revision: StrictStr | None = None) -> Any:
        """核对磁盘文字规范和引用。先省略版本预览摘要，确认采用磁盘文件后再传入返回的 revision 修复索引。"""
        return await asyncio.to_thread(projects.repair_typography, project_root, expected_revision)

    @server.tool()
    async def project_update_typography(project_root: str, expected_revision: str,
                                        typography: dict[str, Any]) -> Any:
        """保存固定字号档位及完整文字角色样式，返回引用节点和构建一致性。

        typography 包含 description、design_size、size_scale、styles。角色包含 name、usage、size_id、
        font_path、line_height、letter_spacing、fill、stroke、shadow、evidence；font_sha256 可用于拒绝字体变化。
        fill={color,opacity}，stroke=null 或 {width,color,opacity}，shadow=null 或 {offset_x,offset_y,blur,color,opacity}。
        字体必须在工程内持久目录；不允许逐节点覆盖样式，更新不自动重建页面。
        """
        return _project_summary(await asyncio.to_thread(projects.update_typography, project_root,
                                                        expected_revision, typography))

    @server.tool()
    async def project_define_component(project_root: str, expected_revision: str, component_id: str,
                                       name: str, spec: dict[str, Any]) -> Any:
        """创建或更新组件规格并生成组件文档，不伪造制作结果。

        spec.program_id 引用项目程序。绘制前须登记 spec.design 的 1× 主体 width、height 和 basis。
        basis 可用 {layout_id,node_id} 引用基准页面的固定尺寸节点，或用文字说明控件规格或明确设计目标。
        需要外扩时用 outsets 描述四边。图集在 design.sprites 中按资产 ID 登记这些字段及裁区起点 x、y。
        工具把当前 ui_settings.reference_size 存入规格。其他绘制参数由项目程序自行定义。
        """
        return _project_summary(await asyncio.to_thread(projects.define_component, project_root, expected_revision,
                                                        component_id, name, spec))

    @server.tool()
    async def project_draw_component(project_root: str, expected_revision: str, component_id: str,
                                     layers: list[str] | None = None) -> Any:
        """执行项目程序。计划相同且已验证的原产物完整时返回 reused=true，沿用原运行。计划变化时保存重开校验再发布。layers 选择局部节点，改名也须选中，未选节点必须保持。"""
        return await asyncio.to_thread(draw_component, project_root, expected_revision, component_id, layers,
                                        client=renderer, store=projects)

    @server.tool()
    async def project_save_program(project_root: str, expected_revision: str, program_id: str,
                                   name: str, description: str, source: str) -> Any:
        """登记实现 build(parameters, spec, component_id) 的 Python 源码，校验语法并更新摘要。接纳外部编辑时必须传入与磁盘字节一致的源码。"""
        return _project_summary(await asyncio.to_thread(projects.save_program, project_root, expected_revision,
                                                        program_id, name, description, source))

    @server.tool()
    async def project_get_program(project_root: str, program_id: str) -> Any:
        """读取当前程序源码、说明和内容摘要。"""
        return await asyncio.to_thread(projects.get_program, project_root, program_id)

    @server.tool()
    async def project_plan_component(project_root: str, component_id: str) -> Any:
        """执行当前项目 Python 程序并返回经过校验的绘制计划，不启动绘图进程。

        使用与绘制相同的独立 Python 进程和 60 秒限制；用于检查节点结构、参数计算及批量笔触。
        """
        return await asyncio.to_thread(plan_component, project_root, component_id, store=projects)

    @server.tool(structured_output=False)
    async def project_compare_component(project_root: str, expected_revision: str, component_id: str,
                                        reference_id: str, reference_region: list[StrictInt] | None = None,
                                        reference_coordinate_size: list[StrictInt] | None = None,
                                        artifact_region: list[StrictInt] | None = None, reference_scale: StrictFloat = 1.0,
                                        artifact_scale: StrictFloat = 1.0) -> list[Any]:
        """对照当前组件产物与参考，按组件、参考和两侧实际裁切区域保存。相同区域的复查更新原对照，其他区域各自保存。region=[x,y,width,height]。"""
        result = await asyncio.to_thread(projects.compare_component, project_root, expected_revision, component_id,
                                        reference_id, reference_region, reference_coordinate_size,
                                        artifact_region, reference_scale, artifact_scale)
        return [json.dumps(result, ensure_ascii=False), await asyncio.to_thread(_comparison_image, result)]

    @server.tool(structured_output=False)
    async def project_get_comparison(project_root: str, comparison_id: str) -> list[Any]:
        """校验并读取当前对照图及反馈；is_current 表示检查依据是否仍匹配当前产物。"""
        result = await asyncio.to_thread(projects.get_comparison, project_root, comparison_id)
        return [json.dumps(result, ensure_ascii=False), await asyncio.to_thread(_comparison_image, result)]

    @server.tool(structured_output=False)
    async def project_create_visual_check(project_root: str, expected_revision: str, check_id: StrictStr, items: list[VisualCheckItem],
                                          background: StrictStr, columns: StrictInt = 3,
                                          grayscale: StrictBool = True) -> list[Any]:
        """以稳定 check_id 覆盖当前视觉检查。items 引用 component_id 和 label，可指定 region/scale；不自动判断美术质量。"""
        result = await asyncio.to_thread(projects.create_visual_check, project_root, expected_revision, check_id,
                                         [item.model_dump() for item in items], background=background,
                                         columns=columns, grayscale=grayscale)
        return await asyncio.to_thread(_visual_check_content, result)

    @server.tool(structured_output=False)
    async def project_get_visual_check(project_root: str, check_id: str) -> list[Any]:
        """校验并读取当前视觉检查图和来源摘要。"""
        result = await asyncio.to_thread(projects.get_visual_check, project_root, check_id)
        return await asyncio.to_thread(_visual_check_content, result)

    @server.tool()
    async def project_register_image(project_root: str, expected_revision: str, asset_id: StrictStr,
                                     name: StrictStr, source_path: StrictStr, provenance: dict,
                                     geometry: dict[str, Any] | None = None) -> Any:
        """登记图像及可选的内容框和切片 geometry。generated/edited 必须填写实际 tool/prompt，imported 必须填写 description。"""
        return await asyncio.to_thread(projects.register_image, project_root, expected_revision,
                                       asset_id, name, source_path, provenance, geometry=geometry)

    @server.tool()
    async def project_import_design(
        project_root: str, expected_revision: StrictStr, layouts: dict[StrictStr, DesignLayout],
        images: dict[StrictStr, DesignImage] | None = None, operation: Literal["plan", "apply"] = "plan",
        replace_layout_ids: list[StrictStr] | None = None, replace_image_ids: list[StrictStr] | None = None,
        expected_plan_sha256: StrictStr | None = None,
    ) -> Any:
        """批量接收可编辑页面和本地图像。默认预演，变更已有内容须指定替换 ID。带图 apply 须将预演返回的 plan_sha256 传给 expected_plan_sha256。"""
        from .design_import import import_design
        return await asyncio.to_thread(
            import_design, projects, project_root, expected_revision,
            {key: item.model_dump(exclude_none=True) for key, item in layouts.items()},
            {key: item.model_dump(exclude_none=True) for key, item in (images or {}).items()},
            operation=operation, replace_layout_ids=replace_layout_ids, replace_image_ids=replace_image_ids,
            expected_plan_sha256=expected_plan_sha256)

    @server.tool()
    async def project_export_assets(project_root: str, expected_revision: str, component_id: StrictStr,
                                    exports: list[dict[str, Any]]) -> Any:
        """先按已登记的 1× 设计规格核对制作区域与主体，再导出正式 PNG。切片可用 slice_sample_size 收短均匀中段。Unity 图元写入 Assets，普通项目写入 smart-ui/exports。"""
        return await asyncio.to_thread(projects.export_assets, project_root, expected_revision, component_id, exports)

    @server.tool()
    async def project_get_export(project_root: str, export_id: StrictStr) -> Any:
        """校验并读取当前导出清单和资产。"""
        return await asyncio.to_thread(projects.get_export, project_root, export_id)

    @server.tool(structured_output=False)
    async def project_get_image(project_root: str, asset_id: StrictStr) -> list[Any]:
        """校验并读取当前图像及真实来源。"""
        result = await asyncio.to_thread(projects.get_image, project_root, asset_id)
        return await asyncio.to_thread(_image_content, result)

    @server.tool(structured_output=False)
    async def project_create_composition(project_root: str, expected_revision: str, composition_id: StrictStr, width: StrictInt,
                                          height: StrictInt, background: StrictStr,
                                          nodes: list[CompositionNode]) -> list[Any]:
        """等比组合裁图与文字，用于局部观察。正式切片效果和 Unity 尺寸使用 project_build_layout 核对。"""
        result = await asyncio.to_thread(projects.create_composition, project_root, expected_revision, composition_id,
                                         width, height, background, [node.model_dump() for node in nodes])
        return await asyncio.to_thread(_composition_content, result)

    @server.tool(structured_output=False)
    async def project_get_composition(project_root: str, composition_id: StrictStr) -> list[Any]:
        """读取并校验当前组合预览及来源是否仍匹配。"""
        result = await asyncio.to_thread(projects.get_composition, project_root, composition_id)
        return await asyncio.to_thread(_composition_content, result)

    @server.tool()
    async def project_extract_control(
        project_root: str, expected_revision: StrictStr, expected_registry_revision: StrictStr | None,
        expected_construction_revision: StrictStr | None, layout_id: StrictStr, node_id: StrictStr,
        control_id: StrictStr, parameters: dict[StrictStr, StrictStr],
        name: StrictStr | None = None, description: StrictStr = "", replace_source: StrictBool = True,
        size_range: dict[str, Any] | None = None,
        operation: Literal["plan", "apply"] = "plan",
    ) -> Any:
        """提取页面分组。parameters 如 {"caption":"label.text","icon":"art.asset_id"}。size_range 可覆盖原尺寸上下限，如 {"min_width":80,"max_width":240}。默认预演，apply 保存。"""
        return await asyncio.to_thread(
            control_editor.extract, project_root, expected_revision, expected_registry_revision,
            expected_construction_revision, layout_id, node_id, control_id, parameters,
            name=name, description=description, replace_source=replace_source, size_range=size_range, operation=operation)

    @server.tool()
    async def project_replace_with_control(
        project_root: str, expected_revision: StrictStr, expected_registry_revision: StrictStr | None,
        expected_construction_revision: StrictStr | None, control_id: StrictStr, targets: list[ControlTarget],
        operation: Literal["plan", "apply"] = "plan",
    ) -> Any:
        """将选定页面分组替换为同一控件的实例。保留实例 ID 与公开参数差异，默认预演，apply 整批保存。"""
        return await asyncio.to_thread(
            control_editor.replace, project_root, expected_revision, expected_registry_revision,
            expected_construction_revision, control_id, [target.model_dump() for target in targets], operation=operation)

    @server.tool()
    async def project_save_layout(project_root: str, expected_revision: str, layout_id: StrictStr, name: StrictStr,
                                  width: StrictInt, height: StrictInt, background: StrictStr,
                                  nodes: list[dict[str, Any]], safe_area: dict[str, Any] | None = None,
                                  checks: dict[str, Any] | None = None,
                                  unity_adaptation: dict[str, Any] | None = None) -> Any:
        """按 control_id 和 parameters 引用控件，图文引用 asset_id 或 text_style_id。保存后查看 reuse_suggestions。"""
        return await asyncio.to_thread(projects.save_layout, project_root, expected_revision, layout_id, name,
                                       width, height, background, nodes, safe_area, checks, unity_adaptation)

    @server.tool()
    async def project_preview_layout_variants(project_root: str, expected_revision: str, layout_id: StrictStr,
                                               variants: list[dict[str, Any]]) -> Any:
        """批量预览不同尺寸、语言和状态。按实例 ID 指定 control_parameters、control_sizes 和 control_states（按钮状态），正式布局保持不变。"""
        from .page_variants import preview_layout_variants

        return await asyncio.to_thread(preview_layout_variants, projects, project_root, expected_revision,
                                       layout_id, variants)

    @server.tool()
    async def project_get_layout(project_root: str, layout_id: StrictStr) -> Any:
        """读取当前可编辑布局定义。"""
        return await asyncio.to_thread(projects.get_layout, project_root, layout_id)

    @server.tool(structured_output=False)
    async def project_build_layout(project_root: str, expected_revision: str, layout_id: StrictStr,
                                   annotate: bool = True,
                                   annotation_device: dict[str, Any] | None = None) -> list[Any]:
        """默认交付干净稿、人工评审标注图和同版 inputs.json。默认附刘海和手势区示意；annotation_device 可覆盖设备区域。正式交付必须展示两张图。"""
        result = await asyncio.to_thread(projects.build_layout, project_root, expected_revision, layout_id,
                                         annotate=annotate, annotation_device=annotation_device)
        return await asyncio.to_thread(_page_build_content, result)

    @server.tool(structured_output=False)
    async def project_get_page_build(project_root: str, build_id: StrictStr) -> list[Any]:
        """校验并读取当前页面快照，分别检查布局、图像和文字样式是否符合当前定义。"""
        result = await asyncio.to_thread(projects.get_page_build, project_root, build_id)
        return await asyncio.to_thread(_page_build_content, result)

    @server.tool()
    async def project_page_dependencies(project_root: str) -> Any:
        """查询组件导出、图像和文字样式在当前布局中的使用位置，以及页面过期原因。"""
        return await asyncio.to_thread(projects.page_dependencies, project_root)

    @server.tool()
    async def project_rebuild_pages(project_root: str, expected_revision: str, layout_ids: list[StrictStr]) -> Any:
        """预检并顺序重建，保留已有标注设置，首次默认标注；失败时报告已完成页面、原因和当前 revision。"""
        return await asyncio.to_thread(projects.rebuild_pages, project_root, expected_revision, layout_ids)

    @server.tool()
    async def project_record_feedback(project_root: str, expected_revision: str, comparison_id: str,
                                       observation: str, suggested_change: str, target_nodes: list[str] | None = None,
                                       rule_ids: list[str] | None = None, source: str = "model") -> Any:
        """记录对照中的具体偏差与修改建议，返回稳定反馈 ID 和新 revision。

        target_nodes 是该次绘制计划的节点 key，rule_ids 是该次风格规则 ID，可省略。
        source 为 model/user，仅记录调用方声明的反馈来源，不证明身份，也不表示用户风格确认。
        观察与建议由调用模型填写，工具不自动判断视觉偏差或改变技术检查状态。
        """
        return await asyncio.to_thread(projects.record_feedback, project_root, expected_revision, comparison_id,
                                        observation, suggested_change, target_nodes, rule_ids, source)

    @server.tool()
    async def project_update_feedback(project_root: str, expected_revision: str, feedback_id: str, status: str,
                                      comment: str, comparison_id: str, source: str = "model") -> Any:
        """更新反馈状态和复查说明。标为 resolved 前须复查发生变化的原产物区域。用户美术确认单独记录。"""
        return await asyncio.to_thread(projects.update_feedback, project_root, expected_revision, feedback_id,
                                        status, comment, comparison_id, source)

    @server.tool()
    async def unity_protocol_schema() -> Any:
        """读取 Unity 控件定义、实例交付请求及输出清单的当前 JSON Schema，不连接 Editor。"""
        from .unity_contract import protocol_schema
        return protocol_schema()

    @server.tool()
    async def project_unity_context(project_root: str) -> Any:
        """读取控件目录、有效继承、使用位置及预制体文件问题；返回独立 Unity revision。"""
        return await asyncio.to_thread(unity.context, project_root)

    @server.tool()
    async def project_define_unity_control(project_root: str, expected_revision: StrictStr | None,
                                           control_id: StrictStr, definition: dict[str, Any]) -> Any:
        """定义或更新基础控件及使用说明，校验引用与继承并同步生成文档；首次 revision 为 null。"""
        return await asyncio.to_thread(unity.define_control, project_root, expected_revision, control_id, definition)

    @server.tool()
    async def project_register_unity_prefab(project_root: str, expected_revision: StrictStr | None,
                                            control_id: StrictStr, path: StrictStr, guid: StrictStr,
                                            slot_bindings: dict[str, StrictInt]) -> Any:
        """核对 Assets 下真实文本预制体与 meta，登记公开槽位和源连接；不表示 Unity 导入或运行通过。"""
        return await asyncio.to_thread(unity.register_prefab, project_root, expected_revision,
                                       control_id, path, guid, slot_bindings)

    @server.tool()
    async def project_prepare_unity_handoff(project_root: str, expected_revision: StrictStr | None,
                                            handoff_id: StrictStr, request: dict[str, Any]) -> Any:
        """校验控件实例及真实来源，保存含直接输入与传递依赖摘要的交付清单；不创建 Unity 页面。"""
        return await asyncio.to_thread(unity.prepare_handoff, project_root, expected_revision, handoff_id, request)

    @server.tool()
    async def project_inspect_unity_prefab(project_root: str, prefab_path: StrictStr, root_path: StrictStr = "",
                                           offset: StrictInt = 0, limit: StrictInt = 40) -> Any:
        """只读采集工程现有 Prefab。可限定根下的相对路径。返回摘要和本机完整记录，不要求登记控件。"""
        from .unity_inspection import inspect_ui
        return await asyncio.to_thread(inspect_ui, project_root, prefab_path=prefab_path, root_path=root_path,
                                       offset=offset, limit=limit)

    @server.tool()
    async def project_inspect_unity_instance(project_root: str, hierarchy_path: StrictStr, root_path: StrictStr = "",
                                             offset: StrictInt = 0, limit: StrictInt = 40) -> Any:
        """只读采集已加载场景中的完整层级路径，可限定相对路径。保留当前播放状态，按业务状态分别采集。"""
        from .unity_inspection import inspect_ui
        return await asyncio.to_thread(inspect_ui, project_root, hierarchy_path=hierarchy_path, root_path=root_path,
                                       offset=offset, limit=limit)

    @server.tool()
    async def project_compare_unity_prefab(project_root: str, before_id: StrictStr, after_id: StrictStr,
                                           offset: StrictInt = 0, limit: StrictInt = 50) -> Any:
        """按两次检查的 snapshot_id 对比同一界面的层级、启用、图像、布局和绑定变化，优先列出需复核项。"""
        from .unity_inspection import compare_ui
        return await asyncio.to_thread(compare_ui, project_root, before_id, after_id, offset=offset, limit=limit)

    @server.tool()
    async def project_audit_unity_visual_layers(project_root: str, snapshot_id: StrictStr,
                                                offset: StrictInt = 0, limit: StrictInt = 50) -> Any:
        """用本机界面快照和当前工程 PNG 估算同级 Image 的重复与遮挡。按状态分别复核，不能替代实际画面。"""
        from .unity_visual_audit import audit_ui
        return await asyncio.to_thread(audit_ui, project_root, snapshot_id, offset=offset, limit=limit)

    @server.tool()
    async def project_unity_build_context(project_root: str) -> Any:
        """读取 Unity 制作定义、构建配置、独立 revision 和执行状态，不连接 Editor。"""
        return await asyncio.to_thread(unity_builds.context, project_root)

    @server.tool()
    async def project_check_delivery(project_root: str, control_ids: list[StrictStr] | None = None,
                                     page_ids: list[StrictStr] | None = None,
                                     verify_request_ids: list[StrictStr] | None = None) -> Any:
        """只读检查控件和页面的静态试排及 Unity 构建条件，列出依赖、字体和绑定问题。可用 verify_request_ids 核对已有回执。不生成请求或启动 Unity。"""
        from .delivery import check_delivery
        return await asyncio.to_thread(check_delivery, unity_builds, project_root, control_ids or [], page_ids or [],
                                       verify_request_ids=verify_request_ids)

    @server.tool()
    async def project_configure_unity_build(project_root: str, expected_revision: StrictStr | None,
                                            config: dict[str, Any]) -> Any:
        """配置 fonts，可指定 output_root 和只读 external_sprites。使用构建资料 revision，首次为 null。"""
        return await asyncio.to_thread(unity_builds.configure, project_root, expected_revision, config)

    @server.tool()
    async def project_define_unity_recipe(project_root: str, expected_revision: StrictStr | None,
                                          control_id: StrictStr, recipe: dict[str, Any],
                                          definition: dict[str, Any] | None = None,
                                          expected_registry_revision: StrictStr | None = None) -> Any:
        """维护控件制作定义；修改耦合的公开接口或状态时，一并传 definition 和目录 revision 原子保存。"""
        return await asyncio.to_thread(unity_builds.define_recipe, project_root, expected_revision, control_id, recipe,
                                       definition, expected_registry_revision)

    @server.tool()
    async def project_set_unity_bindings(project_root: str, expected_revision: StrictStr | None,
                                         page_id: StrictStr, bindings: dict[str, Any]) -> Any:
        """保存正式页面控件实例的公开业务槽位到绑定键映射；不复制布局或生成业务事件代码。"""
        return await asyncio.to_thread(unity_builds.set_bindings, project_root, expected_revision, page_id, bindings)

    @server.tool()
    async def project_prepare_unity_build(project_root: str, expected_revision: StrictStr | None,
                                          control_ids: list[StrictStr], page_ids: list[StrictStr],
                                          operation: Literal["plan", "apply", "verify"] = "plan",
                                          adopt_matching: bool = False) -> Any:
        """从当前控件及正式页面生成持久化请求；不启动 Unity。构建控件并登记后再准备引用它们的页面。"""
        return await asyncio.to_thread(unity_builds.prepare, project_root, expected_revision,
                                       control_ids, page_ids, operation, adopt_matching)

    @server.tool(structured_output=False)
    async def project_compare_unity_screenshot(project_root: str, build_id: StrictStr,
                                                screenshot_path: StrictStr) -> list[Any]:
        """核对当前正式页面、交付图像及项目基础分辨率，将同尺寸 Unity 截图并排显示并返回摘要。"""
        def compare():
            from io import BytesIO
            from PIL import Image as PillowImage

            result = projects.get_page_build(project_root, build_id, for_unity_comparison=True)
            build = result["page_build"]
            overview = build["files"]["overview"]
            design = Path(overview["path"]).read_bytes()
            if hashlib.sha256(design).hexdigest() != overview["sha256"]:
                raise ProjectError("读取期间设计预览摘要变化")
            screenshot = Path(screenshot_path)
            if not screenshot.is_absolute():
                raise ProjectError("Unity 截图必须使用绝对路径")
            unity_image = screenshot.read_bytes()
            with PillowImage.open(BytesIO(design)) as left, PillowImage.open(BytesIO(unity_image)) as right:
                if left.size != right.size:
                    raise ProjectError(f"设计稿尺寸 {left.size} 与 Unity 截图尺寸 {right.size} 不一致")
                combined = PillowImage.new("RGBA", (left.width * 2, left.height))
                combined.paste(left.convert("RGBA"), (0, 0))
                combined.paste(right.convert("RGBA"), (left.width, 0))
                with BytesIO() as buffer:
                    combined.save(buffer, format="PNG")
                    return [
                        json.dumps({"layout_sha256": build["layout_sha256"], "design_sha256": overview["sha256"],
                                    "unity_sha256": hashlib.sha256(unity_image).hexdigest(), "size": left.size}),
                        Image(data=buffer.getvalue(), format="png"),
                    ]

        return await asyncio.to_thread(compare)

    @server.tool()
    async def project_check_localization(keys: list[StrictStr], source: dict[str, StrictStr],
                                         generated: dict[str, StrictStr],
                                         placeholders: list[StrictStr] | None = None) -> Any:
        """比对项目适配器为同一语言读取的源表与生成文案，报告缺项、不一致及占位 Key。"""
        from .unity_builds import check_localization
        return check_localization(keys, source, generated, set(placeholders or ()))

    @server.tool()
    async def project_execute_unity_build(project_root: str, request_id: StrictStr) -> Any:
        """通过 Unity CLI 单次执行已准备请求，核对实际资源并登记；不自动重试或启动另一个工程副本。"""
        return await asyncio.to_thread(unity_builds.execute, project_root, request_id)

    @server.tool()
    async def project_recover_unity_build(project_root: str, request_id: StrictStr,
                                          confirm_stopped: StrictBool = False) -> Any:
        """默认只核对中断请求。确认 Editor 已停止本次执行并且产物未变化后传 confirm_stopped=true 关闭请求。"""
        return await asyncio.to_thread(unity_builds.recover, project_root, request_id, confirm_stopped=confirm_stopped)

    @server.tool()
    async def project_reconcile_unity_build(project_root: str, request_id: StrictStr) -> Any:
        """核对同一次 Unity 请求留下的结果和资源，处理超时后的登记，不再次执行构建。"""
        return await asyncio.to_thread(unity_builds.reconcile, project_root, request_id)

    return server
