# SmartUI PhotoCraft 本地制作插件

SmartUI PhotoCraft v0.30.0 是通用游戏 UI 制作工具。通过项目 Python 程序制作 PhotoCraft 可编辑组件，管理参考、风格、文字规范、图像资产、正式 PNG 导出和页面布局。页面支持分组排列、对齐、弹性区域、安全区及多场景预览。独立图标由宿主图像工具生成或编辑，SmartUI 登记实际文件和真实来源。Unity 接入工具维护控件制作定义和预制体登记，正式页面可以引用控件并用于静态预览和 uGUI 构建。

外部设计、部分参考和自主设计可以使用同一套控件库与可编辑布局。Agent 负责理解来源、区分固定视觉和动态内容，按[设计导入流程](docs/project-tools.md#批量导入可编辑设计)登记原图和布局。SmartUI 负责控件、文字角色、静态试排和正式构建。已导入工程的兼容 Sprite 可以按路径和 GUID 只读复用。最终画面与交互在项目实际入口核对。

## 安装

需要 Windows、Python 3.12 及以上、uv、PhotoCraft，以及支持本地 stdio MCP 的 Codex。可从官方发布页安装 PhotoCraft。自定义 CLI 路径和检查本机可用功能的方法见制作接口文档。 [PhotoCraft 官方发布页](https://github.com/storytold/photocraft/releases)、[PhotoCraft 制作接口](docs/photocraft-contract.md)

首次安装时，在本仓库根目录运行以下命令：

```powershell
uv sync --locked
uv run --locked playwright install chromium
uv run --locked python scripts/build_plugin.py
codex plugin marketplace add .
codex plugin add smartui-photocraft@smartui-local
```

构建输出为 `dist/smartui-photocraft`，其中包含由 Unity CLI 调用的 C# 构建脚本。本地插件源由 `.agents/plugins/marketplace.json` 定义。插件源已登记时，更新只需重新运行构建命令和 `codex plugin add smartui-photocraft@smartui-local`。安装或更新后，在新聊天中使用插件。浏览器页面构建使用已安装的 Chromium。

## 使用

使用 `reference-style` 分析设计依据。用 [`control-library`](skills/control-library/SKILL.md) 识别已有页面里的重复分组、建立控件库和选择合适的控件。用 `page-composition` 组织页面、移动实例和改文案。基础组件的绘制与修改使用 `photocraft-drawing`，独立图标使用 `icon-assets`。

接手已有工程时，先用 `project_context(view="ui")` 查规范和页面索引。`project_search_reusable` 按用途查控件和图素，`project_inspect_control` 用本页文案和尺寸试排。没有合适控件时，`project_find_repetitions` 可以从已有分组找候选，不会自动合并页面。设计师交付的界面和 Agent 制作的界面都能作为后续页面的依据。

已有可编辑交稿时，用 [`project_import_design`](docs/project-tools.md#批量导入可编辑设计) 批量接收图像、切片和页面。来源可以不同，设计人员和 Agent 使用同一套控件、文字角色和页面节点。只拿到截图时，先登记参考，按实际信息整理图素和布局。

先调用 `project_context` 读取项目。制作组件前，通过 `project_update_ui_settings` 确定项目基础分辨率，再按布局节点、控件规格或明确的设计目标登记组件的 1× 主体尺寸和外扩。参考图用于观察和取样。按这份规格绘制、导出，再将正式 PNG 放入实际布局查看切片效果。写入使用对应工具最近返回的 `revision`。[组件的设计尺寸与制作区域](docs/project-tools.md#组件的设计尺寸与制作区域)

参考风格做新设计时，用代表样片检查新组件与整套 UI 是否协调。按定稿制作图素时，以用户指定的效果图为准，按原图还原高光、阴影和材质纹理。交付前把每个关键部位与成品按相同显示尺寸并排查看，提供各处对照和仍有差异的部分。多层图素还要按实际层序检查组合效果。[绘制与逐处对照方法](docs/style-reproduction-validation.md)

绘制程序返回形状、像素和分组节点的制作计划。工具用 PhotoCraft 创建或更新 `.pcraft`，在保存重开后核对结果。如何为后续修改选择图层、定位属性和交接源文件，见[游戏 UI 组件的可编辑制作与交接](docs/editable-component-artwork.md)。

更新时可用 `layers` 指定稳定节点 key，省略则更新全部。图层可以改名并保留原 ID。画布尺寸、节点 key、类型、父级或顺序变化需使用新组件 ID。项目程序是可信本机代码，独立进程不等同于安全沙箱。

仅修改风格规则或参考引用时，按用途复查外观即可。修改共用参数、组件规格或程序后，调用 `project_draw_component` 核对计划。计划与已验证产物相同且文件完整时，工具返回 `reused=true`，保留原运行和文件。操作细节见[原文件更新](docs/project-tools.md#原文件更新)。

`photocraft_status` 查询实际 CLI 和版本，`photocraft_inspect_document` 检查源文件，`photocraft_preview` 返回原尺寸 PNG。项目接口见[项目工具说明](docs/project-tools.md)，制作计划见[绘制程序约定](docs/drawing-programs.md)，后端边界见[PhotoCraft 接口](docs/photocraft-contract.md)。

## 项目资料与交付

创建 SmartUI 项目时，将工程绝对路径传给 `project_root`。所有项目资料统一保存在项目根目录的 `smart-ui/`，项目索引为 `smart-ui/project.json`。`project_create` 不接收资料目录参数，返回的 `data_root` 为 `smart-ui`。参考、程序、组件规格、可编辑源文件、布局、导出清单、预览和 Unity 登记资料都保存在该目录。普通项目 PNG 导出到 `smart-ui/exports/`。通过项目工具更新受管资料，历史从 Git 查看。

项目持久资料包含 `smart-ui/` 及其 `.gitattributes`、根目录的忽略规则和实际使用的交付文件。提交时遵循项目约定并保留 Unity 资源的 `.meta`。构建根目录由 `output_root` 指定，默认为 `Assets/SmartUI`。控件、页面和受管 Sprite 分别写入该目录的 `Controls/`、`Pages/`、`Sprites/`。业务规则保留在项目指定文档，临时截图和比较材料不进入正式资料。详见[工程目录](docs/project-tools.md#工程目录与持久化路径)与[Unity 配置](docs/unity-tools.md#准备执行与核对构建)。

`.smartui/` 是 Git 忽略的本机目录，保存缓存、临时文件、诊断、锁和 schema 升级迁移备份。停止工具后可清理本机数据，清理前请另存仍需保留的迁移备份。其他成员取得业务项目提交后，可以用自己机器上的依赖继续制作。项目锁和 revision 检查当前目录的并发操作，跨分支冲突由团队在 Git 中处理。

可伸缩组件可以交付只收短中段的切片 PNG。Unity 按目标布局尺寸显示，受管 Sprite 和宿主 Canvas 的参考 PPU 均为 100，切片 Image 的 Pixels Per Unit Multiplier 为 1。切线选择与 Unity 验收见[切片制作指南](docs/asset-geometry.md)，样片尺寸和来源记录见[正式 PNG 导出](docs/project-tools.md#正式-png-导出)。

页面布局按资产 ID 引用当前资产，支持九宫格、独立文本框和嵌套分组。容器可横排、竖排、叠放或使用局部坐标；共享边距、等距分布、内容宽度、弹性区域及文字基线用于保持布局关系。组件可声明文字区域、点击范围、动画中心和所需状态，由引用它的页面复用并检查。

文字默认使用项目规范的固定字号。需要有限缩字时显式声明最小字号，工具先按可用空间换行，再按策略处理溢出；无法完整显示时明确报错。浏览器预览可显示内容框、可见边界、辅助线和基线，并报告几何与组件约定问题。`project_preview_layout_variants` 批量检查文案、画布和安全区组合，本机检查资料保存到 `.smartui/`，正式页面构建保存在项目资料目录的 `previews/`。

`project_page_dependencies` 查询组件、图像、文字样式的页面使用位置及过期原因。按查询结果重新导出受影响的图素，再用 `project_rebuild_pages` 集中重建需要更新的页面。接口见[项目工具说明](docs/project-tools.md)。

从已完成的页面中选取通用分组，用 `project_extract_control` 提取控件，再用 `project_replace_with_control` 替换选中的同类分组。新页面通过 `control` 实例复用控件，按需传入文案和图片。提取、替换和浏览器预览可在没有 Unity 的项目中完成。详见[从页面分组提取和替换控件](docs/project-tools.md#从页面分组提取和替换控件)。

已有业务界面可直接用 `project_inspect_unity_prefab` 和 `project_inspect_unity_instance` 检查静态资源与场景实例。用 `project_compare_unity_prefab` 复核改动前后的组件开关、图像、引用和事件。用 `project_audit_unity_visual_layers` 分状态估算同级图像的遮挡。详见[已有界面换肤与验收](skills/unity-integration/references/reskin.md)。

用 [`project_check_delivery`](docs/unity-tools.md#检查交付条件和复验回执) 同时检查控件、页面的静态试排及工程依赖，按需核对指定的复验回执。使用 `unity-integration` 将控件接入工程。Unity CLI 的 `script run` 在目标 Editor 中运行插件随附的构建脚本，生成基础 Prefab、Prefab Variant 和包含嵌套实例的页面 Prefab。实际工程的保存重开、覆盖语义、对象引用及运行效果分别验收。接口、适配范围和工程接入条件见 [Unity 接入工具](docs/unity-tools.md)。

工具仓库只保存通用代码、Skill、文档、测试及示例。具体项目的参考、程序、源文件和当前制作资料留在项目中，`projects/` 保持忽略。

## 验证

```powershell
uv run --locked pytest
uv run --locked python scripts/verify_page_workflow.py --help
uv run --locked python scripts/verify_program_workflow.py --help
```

`pytest` 在源码仓库中运行；两个验证脚本同时随插件分发。自动测试和页面合成验证不代表真实制作或美术验收。原生制作须使用正常安装的 PhotoCraft，检查创建、保存重开、局部修改和实际 PNG；运行脚本记录真实结果，不预先宣称通过。通用配色及状态示例位于 `examples/drawing-programs/semantic_palette.py`。

总体方向及待验证范围见[工具链规划](docs/toolchain-roadmap.md)。
