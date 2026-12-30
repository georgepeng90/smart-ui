# SmartUI 项目工具与持久化资料

SmartUI PhotoCraft v0.30.0 管理参考、风格规则、文字规范、Python 绘制程序、组件规格、图像资产、正式 PNG 导出及页面布局。PhotoCraft 执行组件制作，宿主图像工具生成或编辑独立图像。项目工具登记实际素材、来源和当前产物。

## 工具参数与调用顺序

`project_root` 是业务工程根目录的绝对路径。参考图、登记图像和字体的输入文件路径也使用绝对路径。项目、参考、程序和组件等 ID 以字母或数字开头，可包含字母、数字、点、下划线和连字符。

| 操作 | 工具 | 使用方式 |
| --- | --- | --- |
| 建立和读取项目 | `project_create`、`project_context` | 建立项目。制作页面时用 `view="ui"` 查规范和索引，默认 `full` 读取完整制作资料 |
| [批量导入可编辑设计](#批量导入可编辑设计) | `project_import_design` | 在同一版本下预演和保存本地图像及一个或多个页面 |
| [检查已有的 Unity 界面](unity-tools.md#检查已有的-unity-界面) | `project_inspect_unity_prefab`、`project_inspect_unity_instance`、`project_compare_unity_prefab`、`project_audit_unity_visual_layers` | 查看改动前后的开关、引用和布局，分状态复核同级图像的重复与遮挡 |
| [检查交付条件和复验回执](unity-tools.md#检查交付条件和复验回执) | `project_check_delivery` | 按目标查看试排、工程依赖与实际复验回执是否匹配 |
| [选择控件与图素](#查询可复用的控件与图素) | `project_search_reusable`、`project_inspect_control`、`project_find_repetitions` | 按用途查已有资源，试排指定控件，从重复分组中寻找待提取的组合 |
| 登记并查看参考 | `project_add_reference`、`project_inspect_reference` | 保存原图并按需预览、裁切及取样 |
| 保存风格 | `project_update_style` | 保存说明、规则、项目共用参数和参考引用 |
| 保存文字规范 | `project_update_typography` | 保存基准字号和完整角色样式，返回使用位置及页面构建状态 |
| 核对文字规范摘要 | `project_repair_typography` | 预览磁盘规范和索引的差异，确认后更新登记 |
| 保存并读取程序 | `project_save_program`、`project_get_program` | 按程序 ID 保存和读取当前 Python 源码 |
| 定义、预检及绘制组件 | `project_define_component`、`project_plan_component`、`project_draw_component` | 定义完整规格，按需预检，以全量或指定节点范围绘制 |
| 参考对照 | `project_compare_component`、`project_get_comparison` | 对照当前组件预览与参考区域，保存及读取对照 |
| 多产物视觉检查 | `project_create_visual_check`、`project_get_visual_check` | 检查一组当前组件产物的目标尺寸和明暗 |
| 组件偏差反馈 | `project_record_feedback`、`project_update_feedback` | 记录偏差与改法，依据对照更新反馈状态 |
| 登记并查看图像 | `project_register_image`、`project_get_image` | 按资产 ID 保存和查看当前文件及来源 |
| 导出并查看正式 PNG | `project_export_assets`、`project_get_export` | 从组件当前产物裁切 PNG，并核对交付清单 |
| 保存并读取布局 | `project_save_layout`、`project_get_layout` | 按布局 ID 保存和查看当前定义 |
| [提取与替换控件](#从页面分组提取和替换控件) | `project_extract_control`、`project_replace_with_control` | 使用项目、目录和制作定义的三个版本预演或整批保存选中分组 |
| 构建和查看页面 | `project_build_layout`、`project_get_page_build` | 构建布局当前定义的离线 HTML 与 PNG，按标识读取当前构建 |
| 查询依赖和集中重建 | `project_page_dependencies`、`project_rebuild_pages` | 定位图像、组件和文字样式的使用位置，按指定顺序重建页面 |
| 检查不同显示场景 | `project_preview_layout_variants` | 用指定尺寸、内缩量和文案构建本机预览并汇总检查结果 |
| 制作和查看静态组合 | `project_create_composition`、`project_get_composition` | 制作或查看当前等比图像与单行文字组合 |

已有项目先读上下文。`project_context(project_root, view="ui", query="", limit=20, offset=0)` 返回基础设置、风格规则和布局、组件、文字角色三个索引。`query` 按 ID、名称或文字用途检索，忽略大小写。每类独立按 ID 排序并分页，`matched` 给出各类命中总数。`limit` 为 1 到 100，`offset` 为非负整数。按需用 `project_get_layout` 读取某页的完整定义。维护完整规范或查看制作记录时，使用默认的 `view="full"`，不传查询或分页参数。

两种视图返回相同的项目 `revision`。写入时传最新的 `expected_revision`，使用返回的 `revision` 继续写入。revision 根据当前结构化项目资料计算，包括分文件保存的记录。冲突时重新读取、核对差异后再决定如何修改。

Unity 控件目录、预制体登记及接入清单使用独立工具和独立的 `revision`。以 `project_unity_context` 返回的 `revision` 写入 Unity 登记，`source_revision` 表示读取的制作资料版本。完整参数和文件校验范围见 [Unity 接入工具](unity-tools.md)。

## 工程目录与持久化路径

Unity 工程仍以工程绝对路径作为 `project_root`。所有项目类型均在项目根目录的 `smart-ui/` 保存 SmartUI 持久资料，项目索引为 `smart-ui/project.json`。`project_create` 不接收 `data_root` 输入参数；`project_create` 和 `project_context` 返回的 `data_root` 固定为 `smart-ui`。

例如，在 Unity 工程中创建项目时传入：

```json
{
  "project_root": "D:/Games/example",
  "project_id": "example",
  "name": "示例工程"
}
```

项目资料目录结构如下：

| 路径 | 内容 |
| --- | --- |
| `smart-ui/project.json` | schema 5 项目索引、当前风格及项目记录 |
| `smart-ui/typography.json` | 已定义的文字规范、字号档位与角色样式；未定义时项目索引为 `null` |
| `smart-ui/docs/` | 工具生成的项目文档 |
| `smart-ui/references/` | 登记的参考原图 |
| `smart-ui/programs/<program_id>.py` | 当前程序源码；同目录的 `<program_id>.json` 保存当前元数据 |
| `smart-ui/components/<component_id>.json` | 组件规格及当前制作记录 |
| `smart-ui/sources/` | `.pcraft` 源文件、项目源图及其登记资料 |
| `smart-ui/layouts/<layout_id>.json` | 当前页面布局定义 |
| `smart-ui/exports/` | 普通项目正式 PNG；所有项目的导出清单均位于 `exports/manifests/` |
| `smart-ui/previews/` | 当前组件预览、对照、视觉检查、静态组合及页面构建 |
| `smart-ui/unity/` | Unity 目录、制作定义、请求、结果和 `import-state/` 基线 |
| `.smartui/` | 本机缓存、临时文件、诊断、锁和 schema 升级迁移备份 |

Unity 构建根目录由 `project_configure_unity_build` 的 `output_root` 指定，默认为 `Assets/SmartUI`。控件、页面和受管 Sprite 分别保存到其下的 `Controls/`、`Pages/`、`Sprites/`。正式导出的 PNG 可直接使用同一受管路径，现有兼容 Sprite 可通过 `external_sprites` 只读复用。业务项目人工维护的说明文档按项目既有约定存放。

将 `smart-ui/` 及项目实际使用的交付文件纳入业务工程 Git。项目内路径以相对业务工程根目录的形式保存，使用 `/` 分隔；调用工具时可以用返回的绝对路径打开文件。项目引用的字体等必要资源也应能从业务工程取得。程序、组件、布局和资产按 ID 保存当前状态，历史变更通过 Git 查阅。

`style.md`、`components.md` 和 `typography.md` 由结构化资料生成。缺失或手改不会阻止读取项目，下一次写入项目资料时会重新生成，手改内容会被覆盖。人工说明请单独保存。首次创建项目仍会保护同名文件。

项目写入时在 `smart-ui/.gitattributes` 确保 `* -text` 生效，避免 Git 转换换行后导致文件摘要不匹配。

创建项目时，工具在业务工程根目录的 `.gitignore` 添加 `/.smartui/`。停止工具后可清理本机数据，清理前先处理 `.smartui/recovery/` 下未完成的恢复，并另存仍需保留的迁移备份。读取项目、继续修改组件、导出和构建页面依赖的是提交的资料以及正常安装的运行环境。同一进程对同一工程的调用会排队。其他进程持有系统文件锁时，等待对方结束后重试。进程退出后系统自动释放锁，保留的 `.smartui/project.lock` 文件不表示仍被占用，勿手动删除。排队不会更新请求里的 revision，版本过期时重新读取项目再决定如何写入。各自检出的分支仍通过 Git 协商合并，工具不会自动合并 JSON 冲突或 PhotoCraft 文件。

## 写入失败与文字规范修复

`project_add_reference` 将参考原图和索引一起发布。写入失败并成功回滚后可重试原 ID。若同名归档存在且没有登记，只有原图摘要相同才允许沿用。存在不同内容时先核对来源，工具不会覆盖。

若 `smart-ui/typography.json` 的摘要与索引不符，先调用 `project_repair_typography(project_root)`。核对 `recorded_sha256`、`actual_sha256`、样式列表和磁盘文件。确认要采用磁盘规范后，将本次返回的 `revision` 作为 `expected_revision` 再调用同一工具。校验字体或样式引用失败时先修正源文件，不能仅改摘要。正常编辑仍用 `project_update_typography`。

项目文件发布后若恢复失败，错误会给出 `.smartui/recovery/publish-…/` 目录。按其中的 `restore.json` 核对每个项目相对路径及对应的旧文件。`null` 表示写入前该文件不存在。恢复前保留现场，确认项目能重新打开后再清理备份。

## 参考区域与规则依据

`region` 和取样 `rect` 都是 `[x, y, width, height]`，相对完整参考图。省略 `coordinate_size` 使用原图坐标；若按 1080 × 1920 整图预览测量，传 `[1080,1920]`，工具映射到原图。

```json
{
  "project_root": "D:/Art/example",
  "reference_id": "main",
  "region": [100, 300, 400, 180],
  "coordinate_size": [1080, 1920],
  "patches": [{"id":"face", "rect":[180,350,20,20]}]
}
```

返回图片和原像素 RGB 中位数、通道范围及透明度，保留色彩元数据；不进行 ICC 转换或背景合成。登记后的原图哈希或尺寸变化会报错。需实际查看图片，避开抗锯齿、文字和遮挡后解释取样。

规则可写为 `{id, description, evidence:[{reference_id, note}]}`，引用的参考必须已登记。把可见观察、制作假设和待测参数分清楚；截图不能唯一证明原始笔刷、真实材质或图层结构。共用 `parameters` 是项目自定义 JSON 对象，通用工具不要求色板、圆角或高光等特定字段。

## 保存程序与定义组件

`project_save_program.source` 是完整 Python 源码。保存不执行源码，也不检查程序是否已定义可用的 build；`project_plan_component` 和 `project_draw_component` 都会执行程序并严格预检计划。需要先查看或诊断计划时使用独立预检入口，已明确的参数调整不要求重复调用两个入口。程序作为可信本机代码运行，独立进程与 60 秒超时不是安全沙箱。

读取项目上下文时检查程序登记信息。读取程序、预检、绘制及正式导出时检查目标程序的实际源码，其他程序的缺失或外部改动不影响本次操作。若在外部修改了已登记的 Python 文件，先核对内容，再用 `project_save_program` 传入与磁盘字节一致的 UTF-8 源码，保留原换行符。工具拒绝用不同内容覆盖尚未登记的外部改动。

通过 `project_update_ui_settings` 保存项目基础分辨率，并将[最小矩形程序](drawing-programs.md#最小程序示例)保存为 `flat-panel`。调用 `project_define_component` 时提供已登记的 `program_id` 和绘制所需的 `design`，再按程序填写其他参数。以下请求可定义一个 320 × 120 的面板。

```json
{
  "project_root":"D:/Art/example",
  "expected_revision":"替换为最新revision",
  "component_id":"panel.primary",
  "name":"主面板",
  "spec": {
    "program_id": "flat-panel",
    "design": {"width": 320, "height": 120, "basis": "面板规范规定主体宽 320、高 120，无外扩"},
    "color": "#6AAD3D"
  }
}
```

执行时 `style.parameters` 作为 `parameters`，完整组件规格作为 `spec`，组件 ID 作为 `component_id`。项目程序负责业务参数、几何约束和具体画法。工具校验计划，并按[组件的设计尺寸与制作区域](#组件的设计尺寸与制作区域)核对 1× 画布或图集裁区。绘制发布前还会核对保存及重开的源文件和实际 PNG 尺寸。

## 原文件更新

`layers=["surface"]` 中的值是计划节点 key，不是显示名称或固定角色。可选择形状、像素图层或分组；选择分组只更新该分组自身属性，不隐式包含子树；需要修改子节点时，逐一列出它们的 key。工具比较新计划与上次实际计划，拒绝非目标节点及绘制内容的变化，因此任何参数都可能用于局部调整，前提是它只影响选中范围。

图层的 `name` 可以重复和修改，更新始终按唯一 `key` 定位，局部修改时将所有改名图层的 key 放入 `layers`。工具用已登记的 `plan.json` 核对原文件，按原生整数 ID 更新，再用新计划核对候选文件。外部改动源文件或计划会阻止覆盖。画布尺寸、节点 key、类型、父级或顺序变化时使用新组件 ID 创建变体。

项目上下文与页面依赖查询分别显示两种状态。

- `style_review` 提示规则或参考引用与制作时有差异。按用途复查外观，仍可直接使用原产物和页面。新建对照可关联当前规则 ID，原运行保留制作时的风格依据。
- `needs_review` 表示组件缺少产物、设计规格待核对或绘制输入尚未核实。共用参数、规格或程序变化后，先核对设计规格，再调用 `project_draw_component`。读取项目、构建页面和导出 PNG 均不会执行绘制程序。

当完整计划与上次已验证计划一致时，工具核对原文件、预览和输入快照的摘要，记录本次输入与原计划的对应关系。返回 `reused=true` 和原 `run_id`，无需启动 PhotoCraft。此时无需重新导出几何未变的有效图素。预览或输入快照缺失时会重新制作，已存在的文件摘要异常时会报错。实际制作成功返回 `reused=false`、新运行及保存重开结果。两种情况都应使用返回的最新 `revision`。独立预检 `project_plan_component` 只返回计划，不更新项目。

## 当前组件产物与诊断

成功制作保存当前组件的可编辑 `.pcraft`、实际 PNG、当前绘制计划、输入和产物摘要，以及保存重开检查结果。根据记录识别后端构建、源码、规格和风格变化。规格、共用参数或程序变动后，检查受影响组件并按需重新绘制。候选文件和原生请求响应在本机 `.smartui/temp/` 生成，成功后清理。预检错误直接返回。候选制作或发布失败时，工具将诊断留在 `.smartui/diagnostics/<component_id>/`。发布中断后恢复已替换的文件。恢复若失败，错误会列出受影响路径，处理前请核对实际产物和项目状态。

组件技术检查比较保存重开前后的原生节点、属性和像素。局部修改还检查非目标内容。用目标尺寸的实际 PNG 判断参考匹配程度，并单独记录用户的美术确认。

## 对照与偏差反馈

`project_compare_component` 使用组件的当前成功预览和已登记参考。参考区域和产物区域均为 `[x, y, width, height]`，省略时取整图。参考区域可按完整缩略图测量，传入 `reference_coordinate_size` 后映射到原图坐标。产物区域以预览像素为坐标。双方分别裁切，再按显式倍率等比缩放，默认均为 1。

同一组件与同一参考可以保存多个部位的对照。每对参考区域与产物区域单独保存两张裁切图和一张棋盘背景拼图。用返回的 `comparison_id` 调用 `project_get_comparison` 可以查看该部位的对照和反馈。重绘后按相同区域重建对照会更新该部位的记录。显示倍率只影响拼图的显示尺寸。每份裁切快照和拼图每边最多 8192 像素、每张最多 3200 万像素。工具校验来源和保存文件的摘要。

`project_record_feedback` 分别记录可见现象 `observation` 和建议改动 `suggested_change`。有依据时用 `target_nodes` 关联计划节点 key，用 `rule_ids` 关联风格规则。用 `project_update_feedback` 更新当前状态和复查说明。`open` 表示继续跟进，`resolved` 表示偏差已修正，`dismissed` 表示结束跟进。复查时，沿用该部位的 `comparison_id`，核对原参考图及其区域，再查看当前产物的对应区域。标记 `resolved` 时，原尺寸产物裁图的摘要必须与提出或重新打开该反馈时不同。修改区域外的内容、改变显示倍率或补充 `open` 说明都不会替代这项检查。反馈缺少原区域摘要时，先用 `open` 记录仍有偏差的区域。复查状态只保留当前结论。用户风格确认由用户明确给出。

## 多产物视觉检查

用 `project_create_visual_check` 并排查看多个当前组件产物。传入稳定的 `check_id`，按显示顺序给出 1 至 16 个检查项。每项使用 `component_id`、`label` 和可选的 `region`、`scale`，倍率默认 1。用 `background` 指定 `#RRGGBB` 纯色背景，`columns` 为 1 至 16 的整数，默认 3。灰度总览默认开启，只看彩色时显式传 `grayscale=false`。

检查保留原尺寸裁切、显示尺寸、背景和来源摘要。已有同条件检查可通过 `project_get_visual_check` 读取；更新检查时复用原 ID。工具不执行 PhotoCraft 绘制，图像处理不做 ICC 转换，视觉判断由查看者完成。

## 组件的设计尺寸与制作区域

先通过 `project_update_ui_settings` 保存项目基础分辨率 `ui_settings.reference_size`。一个设计单位对应 1× 源稿中的一个像素。整页参考只有在页面范围和宽高比都对应时，才可以映射到设计坐标。局部截图、带裁边的截图或宽高比不同的参考，先标明参考区域和对应的布局目标，再观察和取样。

绘制前通过 `project_define_component` 保存 `spec.design`。其中 `width` 和 `height` 是布局主体的设计宽高。阴影、描边或透明留边所需的外扩用 `outsets` 指定四边的非负整数，省略表示没有外扩。例如，主体为 104 × 44、四边外扩各 8 像素的按钮使用下列规格。

```json
{
  "width": 104, "height": 44,
  "basis": {"layout_id": "menu", "node_id": "primary-action"},
  "outsets": {"left": 8, "top": 8, "right": 8, "bottom": 8}
}
```

这个 `basis` 引用基础分辨率页面中已保存、具有固定宽高的节点。工具核对节点与规格的主体尺寸，引用发生变化后会报告受影响的导出。按控件规格或明确设计目标开工时，`basis` 也可写成非空文字，例如“操作栏规范规定主按钮主体为 104 × 44”。文字依据的准确性由制作者核对。工具在保存时绑定当前项目分辨率，绘制时按已保存的规格检查计划。参考像素、预览倍率和最终样片尺寸都不参与设计尺寸推导。

单件的制作画布为主体加四边外扩。一个源稿包含多个图素时，使用 `design.sprites`，每个键是要导出的资产 ID，值包含各自的 `width`、`height`、`basis`、可选的 `outsets`，以及裁切区域在源稿中的左上角 `x`、`y`。工具检查这些区域都能放进画布，导出时逐项核对。画布里留给其他图素或空白区的像素不计入单个图素尺寸。

## 正式 PNG 导出

`project_export_assets` 接收组件 ID 和导出项，使用组件当前成功产物的预览按声明区域裁切。整图导出也要显式声明区域。需要无字的背景时，源程序应提供无示例文案的导出区域。工具处理 PNG，不修改 Unity `.meta` 或导入设置。

每项导出声明资产 ID、名称、输出路径、来源区域、状态、用途和几何。`exports` 包含 1 至 64 项，资产 ID 和输出路径在批次内唯一。`region` 相对来源预览，输入的 `geometry` 相对裁切后的原图。省略 `slice_sample_size` 时，直接输出裁切区域的像素。[几何字段约束](asset-geometry.md#几何字段)

`slice_sample_size` 指定最终 PNG 的完整宽高，仅适用于横向三切片（`horizontal`）、纵向三切片（`vertical`）和九宫格切片（`nine_slice`）。

- 必须且只能提供 `width` 和 `height`，两者都是以像素为单位的正整数，布尔值不合法。
- 各轴的目标尺寸可以等于实际裁切尺寸，且不得超过它。横向三切片的高度、纵向三切片的宽度必须等于实际裁切尺寸。
- 目标宽度必须大于 `left + right`，目标高度必须大于 `top + bottom`，确保中心区有正宽高。
- 缩短宽度时，可伸缩中段内的像素列必须在整个图高上逐像素相同，包括 R、G、B 和 A 通道。缩短高度时，对整个图宽的像素行执行同样的检查。沿纵向变化且每列相同的渐变可以随横向压缩保留。缩短轴上的中段像素不一致时，导出会报错。工具保留两端固定区与外扩。[为切片伸缩制作 UI 图形](asset-geometry.md#为切片伸缩制作-ui-图形)

下面的样片保留固定四边，只缩短横向中段。

```json
{
  "asset_id": "primary-button",
  "name": "主按钮背景",
  "output_path": "smart-ui/exports/primary-button.png",
  "region": {"x": 0, "y": 0, "width": 120, "height": 60},
  "slice_sample_size": {"width": 48, "height": 60},
  "state": "normal",
  "purpose": "主操作按钮的背景，不含文字",
  "geometry": {
    "content_rect": {"x": 8, "y": 8, "width": 104, "height": 44},
    "mode": "nine_slice",
    "borders": {"left": 20, "top": 20, "right": 20, "bottom": 20}
  }
}
```

导出先按上节规格核对来源 PNG、120 × 60 裁区和其中 104 × 44 的主体，再把中段由 80 列缩为 8 列。左右各 20 像素、外扩及高度保持原样。正式 PNG 为 48 × 60，其中 `geometry.content_rect` 为 `x=8, y=8, width=32, height=44`。页面实例单独声明目标内容宽高。来源保留 `provenance.design` 和原 `region`，显式指定样片尺寸时还保存 `provenance.source_geometry` 和 `provenance.slice_sample_size`。

已有导出缺少设计依据时，仍可读取原文件和清单。正式页面构建及 Unity 接入会指出需要补核的资产。先根据原布局确定 1× 规格，列出设计尺寸、原画布、裁区和固定边的差异。尺寸正确时可按原规格重新制作、导出。需要更换已有源稿画布时，使用新组件及资产 ID 按 1× 重做边角、描边和外扩，显式更新引用并复验。缩放整图、只改切片边距或调高 Unity Multiplier 都会绕过原始像素问题。

`output_path` 是工程相对 PNG 路径。上述示例用于普通项目，PNG 保存到 `smart-ui/exports/`，其中 `manifests/` 保留给清单。Unity 项目须使用 `Assets` 下的路径。要让 Unity 构建直接复用导出 PNG，使用精确路径 `<output_root>/Sprites/<asset_id>.png`，文件名和大小写需与资产 ID 一致。已登记的正式资产需沿用对应输出路径。每个组件的当前导出清单在 `smart-ui/exports/manifests/<component_id>.json`。用 `project_get_export` 按导出返回的 ID 查看和校验清单。布局直接引用导出登记的资产 ID。

## 页面制作的项目约定

视觉规则在项目风格中维护，字体和字号复用文字角色，控件尺寸和使用条件复用组件使用约定。
图集、本地化和资源加载路径沿用工程约定。布局对齐、边距及适配检查见页面布局和构建说明。

`project_update_ui_settings(project_root, expected_revision, settings)` 保存完整的项目 UI 设置。
制作组件和基础分辨率验收需要设置 `reference_size`。滚动设置按页面需要填写，`project_context` 返回已保存的 `ui_settings`。

- `reference_size` 包含正整数 `width` 与 `height`，作为正式页面的项目参考尺寸。
- `scroll` 包含 `movement`（`Elastic` 或 `Clamped`）和布尔值 `drag_short_content`。
  普通列表继承此约定，特殊列表在交付记录中声明覆盖值及原因。

静态页面无需滚动设置。浏览器的不同尺寸预览继续使用场景尺寸。滚动行为在 Unity 验收。

## 批量导入可编辑设计

`project_import_design` 把手工整理、工具导出或 Agent 制作的图像和布局放入同一个项目。只需把来源数据整理为已有的页面节点和图像登记字段。接口读取本地文件，不访问外部服务，不执行交稿里的程序，也不会根据整页截图猜测控件层级。缺少可编辑结构时，先将图稿作为参考，依据实际图素、文字和测量结果整理页面。

先用 `project_context(view="ui")` 确认基础分辨率、已有控件和文字规范。设计中有新文字角色时，通过 `project_update_typography` 维护项目的字体和样式。已有图像、控件和文字角色直接按 ID 引用，不需要重新登记。页面使用 1× 逻辑像素，坐标原点在左上角。绝对定位分组的子节点使用相对内容区的坐标。

Agent 先判定哪些是固定图、可拉伸底板、状态或运行时内容。使用真实原件，说明独立导出或其他版本的依据。原图大小、可见内容、布局尺寸与交互区域分开记录。相同名称不能建立关联。没有独立文件时，核实组内是否已包含该图，再查项目库或请求原作者补交。合成参考仅用于目测。由配置或代码更新的图片和文案保留数据槽，样例不能成为固定业务值。

有完整稿时按稳定来源整理并保留可编辑节点。只有部分设计时可以先登记独立素材、取出公共控件、再组装本地页面。完全自主制作使用现有规范及页面保存接口，省略外部来源。只把实际采用的通用样式、文字角色和控件提交到项目库。用项目指定的人工文档补充适用状态和运行时绑定依据，避免手工改写工具生成的文档。

每次调用传入 `project_root`、`expected_revision` 和非空的 `layouts`。以下示例省略前两项。把 `source_path` 换为本地 24×20 PNG 的绝对路径，提前登记文字角色 `action.label`。

```json
{
  "images": {
    "surface.action": {
      "name": "主操作底图",
      "source_path": "<本地 PNG 的绝对路径>",
      "provenance": {"kind": "imported", "description": "来自操作区的正式交稿"},
      "geometry": {
        "mode": "nine_slice",
        "content_rect": {"x": 0, "y": 0, "width": 24, "height": 20},
        "borders": {"left": 8, "right": 8, "top": 6, "bottom": 6}
      }
    }
  },
  "layouts": {
    "offers": {
      "name": "商品列表",
      "source": {"id": "shop/offers", "version": "3"},
      "width": 360, "height": 640, "background": "#172540",
      "nodes": [
        {
          "id": "buy", "kind": "group", "x": 60, "y": 512, "width": 240, "height": 64,
          "layout": {"direction": "absolute"},
          "children": [
            {"id": "buy.art", "kind": "image", "asset_id": "surface.action",
             "x": 0, "y": 0, "width": 240, "height": 64},
            {"id": "buy.label", "kind": "text", "text": "购买", "text_style_id": "action.label",
             "x": 16, "y": 12, "width": 208, "height": 40,
             "align": "center", "wrap": false, "overflow": "error"}
          ]
        }
      ],
      "checks": {"allow_overlap": [["buy.art", "buy.label"]]},
      "unity_adaptation": {
        "buy.art": {"anchor_min": [0, 0], "anchor_max": [1, 1]},
        "buy.label": {"anchor_min": [0, 0.5], "anchor_max": [1, 0.5]}
      }
    }
  }
}
```

1. **预检。** `layouts` 以项目页面 ID 为键。每项的必填字段是 `name`、`width`、`height`、`background` 和 `nodes`。可选字段是 `safe_area`、`checks`、`unity_adaptation` 和 `source`。`images` 以图像 ID 为键，格式与独立图像登记一致。页面和图像 ID 不能以点结尾或使用 Windows 保留设备名。预设 `operation="plan"` 检查本次输入，返回各项的 `create`、`replace` 或 `unchanged` 状态，不发布项目资料。
2. **核对范围。** 修改已有内容须分别用 `replace_layout_ids` 和 `replace_image_ids` 点名。先比较受影响页面 `affected_layout_ids` 和已有预览需要重建的 `stale_layout_ids`，再对同一项目版本传 `operation="apply"`，把返回的 `plan_sha256` 填入 `expected_plan_sha256`。含本地图像的批次必须传此摘要。预演后原件、输入或影响范围变化时，重新预演并核对。共用图像改变尺寸或切片时，工具也会检查批次外引用它的页面。只有整批通过才会发布，图片的公开范围保持不变，Unity 不会自动启动。组件正式导出仍由 `project_export_assets` 管理。
3. **保留本地编辑。** 可选的 `source` 只含本次真实来源的稳定 `id` 和 `version`，不填下载凭据或临时访问链接。工具记录导入时的页面名称和布局摘要。通过 `project_context(view="ui")` 查看 `source.modified_locally`。同一来源、版本和原稿内容重复导入时，已完成的控件提取和本地调整都会保留。新交稿与当前页面有差异时，先用 `project_get_layout` 对照，按需要更新共用控件或有差异的实例。显式替换是整页替换，工具不会自动合并两份结构。
4. **继续制作。** 查看各页的 `reuse_suggestions`，用 `project_find_repetitions` 对照首批页面。确认用途相同后，可将示例中的 `buy` 提取为控件，指定 `{"caption":"buy.label.text"}`。后续页面按实际文案和尺寸试排该控件。用 `project_build_layout` 或 `project_rebuild_pages` 构建正式预览，再用 `project_check_delivery` 核对工程依赖。

## 查询可复用的控件与图素

`project_set_public_images(project_root, expected_revision, asset_ids)` 设置公开图素 ID 集合。
图像文件、来源和伸缩几何沿用现有资产登记及导出清单。

`project_search_reusable(project_root, query="", image_scope="public", width=null, height=null)` 检索控件和公共图素。空查询返回所选范围的全部候选。`image_scope="project"` 包括未列为公共的已登记图像，`is_public` 表示当前公开范围。查询不会更改可见性。图像结果包含尺寸、几何、预览路径、使用位置和来源问题。

查询图像时 `query` 也可传完整 SHA-256。图像结果中的 `sha256` 标识原件字节，`external_sprite` 是已配置的 Unity 引用，文件和 GUID 在准备交付时另行复核。传入目标内容框宽高后，`geometry_fit` 使用正式排版规则试算。成功返回 `fits=true`、实际图像尺寸和内容偏移，失败返回原因。未传尺寸时该字段为空。检查控件还要看其公开尺寸范围与试排结果。几何可用不能单独证明两者是同一款式。

控件结果包含用途、使用位置、公开参数、制作默认值、必填项和文件状态。`recipe_status="missing"` 表示只有目录记录，`resolved` 表示已有可展开的制作定义。宽高须同时提供，`size_match` 表示目标尺寸是否落在公开范围内。该结果尚未核对内边距、文字、嵌套和切片。没有目标尺寸或制作定义时该值为 `null`。搜索不进行试排。

`project_inspect_control(project_root, control_id, parameters={}, width=null, height=null)` 查看一个控件的公开定义、制作定义、依赖和使用位置，用指定参数和尺寸做静态试排。含文字时在 Chromium 中核对文本框和溢出，`measurements` 返回实测节点与警告，不发布截图。`preview_status="ready"` 时可取 `instance` 并按父级布局设置本页的 ID 和位置。`blocked` 时 `instance` 为 `null`。按 `blockers` 和 `missing_parameters` 处理后重新试排。`parameter_defaults` 展示制作定义里的默认值，必填参数仍须显式传入。`file_status="file_checked"` 只表示已核对登记文件，浏览器截图、Unity Editor 回读和业务交互分别验收。

`project_find_repetitions(project_root, layout_id=null, node_id=null, limit=20, offset=0)` 跨页查询重复分组。指定 `layout_id` 时只返回该页涉及的候选，仍展示其他页的匹配位置。`node_id` 必须和 `layout_id` 一起使用。每次可返回 1 到 100 组，`total` 表示总组数。

| 候选字段 | 使用方式 |
| --- | --- |
| `match` | `exact` 表示内部结构及内容相同，`text` 表示文字不同，`asset` 表示图素不同且文字也可能不同。换图候选要额外核对语义 |
| `representative`、`targets` | 代表分组和全部匹配位置。代表分组提取后已被替换时，后续替换须将它排除 |
| `parameters`、`differences` | 建议公开的节点属性及各处相对代表分组的差异。按真实用途命名参数并审查是否应当共用 |
| `existing_controls` | 已能匹配的控件和对应位置。先核对用途及绑定，再传给 `project_replace_with_control` 预演 |

`project_save_layout` 只返回少量 `reuse_suggestions`。完整位置和参数通过上述查询取得。相同页面的多语言样例、同图不同用途的提示和操作按钮均可能出现在候选中。提取和替换需要按实际维护意图选择，不由搜索自动完成。

## 页面预览和适配标注

页面设计稿和整页预览默认交付干净稿、适配标注图和同版 `inputs.json`。
`project_build_layout` 默认保存 `files.annotated` 并返回两张图，内部快速预览可传 `annotate=false`。
标注图以同次 Chromium 渲染的干净稿为底图。灰虚线表示元素范围，金点表示贴边锚定，
两轴均贴边时，金点位于对应角。绿十字表示枢轴，蓝色双向箭头表示拉伸轴。
设备示意开启时，浅色虚线 Design Area 表示完整设计区；绿色虚线 Safe Area 始终表示配置的四边内缩范围。
未声明 `safe_area` 时仍报告缺项，不将设计区边界当作安全区。
箭头优先放在避开可见文字的外缘，再尝试内缘。无合适位置的箭头列在 `files.annotated.omitted_stretch`。
英文图例使用实际标记。精确值保留在 `inputs.json`，缺项列在 `files.annotated.missing`。
默认在完整设计区上下扩展设计宽度的 6% 和 4%，展示刘海和手势区并标明 Illustrative device。
这是示意，不能作为真实机型验收。参数保存到 inputs.json。
传入 `annotation_device` 可覆盖设备绘制区域，用 `top`、`bottom` 指定像素，
并用非空 `label` 说明设备或示意用途。明确无需设备示意时可传入 `{"top": 0, "bottom": 0, "label": "No device"}`。
显式设置 `extend_background=true` 可延伸页面底色，
或用 `background_node` 指定铺满全屏的图像节点。设备扩展仅影响标注图，输入快照记录这些参数。
紫色虚线 Layout Group 表示真实分组边界，包括无背景区块，且不受该分组的 `unity_adaptation.<节点ID>.annotate=false` 隐藏。
设计区、安全区和分组边界重合时，虚线片段错开显示，以保留各自的颜色。
保存布局时可用 `unity_adaptation` 按节点 ID 声明接入约束。
`anchor_min` 和 `anchor_max` 成对提供，`pivot` 可单独提供，坐标为 Unity 约定的两个 0 到 1 的值。
`viewport_insets` 和 `content_insets` 使用布局像素，分别表示遮罩视口和滚动内容的四边内缩。
这些字段随构建快照交付。Unity 构建将锚点和枢轴映射为受管 RectTransform 属性，并保持参考尺寸下的布局。
滚动内缩供工程配置 ScrollRect。浏览器仍按现有布局规则渲染。


区块根节点按页面适配关系锚定边角或拉伸；块内图标、文字、按钮通常相对所属区块中心锚定，
即 `anchor_min = anchor_max = [0.5, 0.5]`，通过相对位置保持排版。先建立真实父子分组，
不能将所有子元素直接锚定页面边角。只有明确的边缘跟随或拉伸需求才使用例外，并记录理由。
`pivot` 独立于锚点决定缩放与旋转中心，默认 `[0.5, 0.5]`，按钮尤其需要保持中心；
即使按钮贴边锚定，也不能据此把 pivot 改到边角。特殊旋转轴、进度填充等按实际需求单独声明。
修正锚点或 pivot 时保持参考尺寸下的视觉位置，再检查不同尺寸及按钮缩放效果。

重复列表保留各条目的外框，内部元素通常只标注一个完整代表条目；其他状态出现新增元素或不同约束时补充标注。
内部元素密集时可将标记分散到多个条目，但须合起来覆盖完整结构与状态差异。
通过 `unity_adaptation.<节点ID>.annotate=false` 隐藏重复内部节点的标记；默认 true，只影响该节点，
不递归隐藏子节点，不改变布局、Unity 属性或约束缺项检查。不得仅按图像或文字相似度自动去重。

## 项目文字规范

文字规范独立于组件绘制参数。`project_update_typography(project_root, expected_revision, typography)` 保存完整当前规范，并生成 `smart-ui/docs/typography.md`。`project_context` 返回规范、`typography_usage` 和 `page_status`。新项目可以暂不定义文字规范，但保存含文字的正式页面前必须定义所引用的角色样式。参考分析和样片校准方法见[文字设计规范](typography-plan.md)。

项目索引使用 `typography_sha256` 校验独立规范内容，未定义规范时为 `null`。规范、文档与索引通过同一次发布更新；文件内容与登记摘要不符时明确失败。

以下为字段示例，字号和颜色不构成通用默认值；字体路径须替换为工程内实际存在的绝对路径。

```json
{
  "description": "竖屏页面的文字规范；以项目参考和目标尺寸样片校准",
  "design_size": {"width": 720, "height": 1280},
  "size_scale": {"body": 24, "title": 36},
  "styles": {
    "button-primary": {
      "name": "主要按钮文字",
      "usage": "主要操作的短文案；使用深色按钮背景",
      "size_id": "body",
      "font_path": "D:/Art/example/Assets/Fonts/UI-Bold.ttf",
      "line_height": 32,
      "letter_spacing": 0,
      "fill": {"color": "#FFFFFF", "opacity": 1},
      "stroke": {"width": 2, "color": "#25344A", "opacity": 1},
      "shadow": {"offset_x": 0, "offset_y": 2, "blur": 1, "color": "#101824", "opacity": 0.6},
      "evidence": []
    }
  }
}
```

- `description` 说明适用语言、设备、背景和设计条件，允许空字符串。设计基准宽高、字号和行高为正整数像素；基准尺寸记录规范的使用条件，不自动缩放页面或文字。
- `size_scale` 和 `styles` 使用稳定 ID。角色的 `name`、`usage` 为非空文字；`size_id` 必须引用已定义档位。同一档位可以被多个角色使用。当前不支持继承或节点外观覆盖。
- `letter_spacing` 为有限的有符号像素值。填色、描边、投影各自具有独立 `color` 和 `opacity`，分别为 `#RRGGBB` 与 0 至 1。描边宽度和投影模糊值是非负有限数；投影偏移允许负数。`stroke` 或 `shadow` 为 `null` 表示不启用，透明度为 0 的效果不占用效果预留空间。
- 字体使用工程内持久的 TTF/OTF，可复用现有字体目录，不能位于 `.smartui/`。保存时登记 `font_sha256`；传入该字段时要求文件与摘要一致。明确接受新字体内容时先核对文件，再省略对应角色的旧摘要并保存。未知字段、非法字体、缺字和摘要冲突明确报错，不替换字体。
- `evidence` 可为空，补充设计写入用途和说明；有依据时每项必须包含 `reference_id`、`region:[x,y,width,height]`、`coordinate_size:[width,height]`、非空 `observation` 和 `decision`，分开记录观察及采用的设计决定。引用必须已登记，区域不得超出指定坐标尺寸。

删除仍被角色引用的档位或被页面、Unity 控件使用的角色会报错，并给出相关位置。旧构建快照和旧接入清单不阻止删除已无当前引用的角色。`typography_usage` 按样式 ID 列出当前布局（包括分组内节点）的 `{layout_id,node_id}`；Unity 控件的角色引用通过 `project_unity_context` 查询，并通过控件定义工具调整。字体内容摘要和效果的实际值参与样式摘要，说明、参考记录、档位名称及未引用角色的变化不影响其他页面。文字变化不改变基础组件的风格摘要。构建状态与更新流程见[页面依赖与集中重建](#页面依赖与集中重建)。

### 已有工程采用文字规范

当前项目接口只接受 schema 5。需要采用规范的 schema 4 工程使用独立转换脚本，先审查页面内容并准备完整文字规范及节点角色映射，不自动推断历史字号的用途。映射格式为 `{"home":{"title":"page-title","confirm-label":"button-primary"}}`，必须覆盖所有含文字的页面及其中每个文字节点，不包含多余页面或节点。

```powershell
uv run --locked python scripts/adopt_typography.py --project-root D:/Art/example --typography D:/Art/typography.json --layout-styles D:/Art/layout-styles.json
uv run --locked python scripts/adopt_typography.py --project-root D:/Art/example --typography D:/Art/typography.json --layout-styles D:/Art/layout-styles.json --apply --expected-revision <预检返回的revision>
```

schema 升级的本机备份按 `.smartui/migrations/<源版本>-to-<目标版本>/<revision>/` 组织。本次 4 → 5 升级引入文字角色规范，预检和应用结果的 `backup_directory` 均为相对业务工程根目录的路径 `.smartui/migrations/4-to-5/<revision>`。预检只返回结果，不创建备份目录或写入文件。应用前校验 revision、原受管文档、布局、原字体摘要、新规范与全部映射。应用一次发布新规范及引用，归档原索引、受影响布局、旧构建记录和含文字页面的独立 HTML/PNG。含文字的旧构建从当前索引移出，页面需重建。纯图像构建保留。目标目录已有同 revision 的备份或项目已有文字规范文件时，转换会拒绝覆盖。历史备份留在原位置，由项目维护者按需移动。

## 可更新的页面布局

用 `project_save_layout` 保存正整数画布宽高、`#RRGGBB` 背景和节点树。用 `project_get_layout` 查看当前定义。节点顺序同时决定绘制叠放次序，排在后面的节点画在上层。节点 ID 在同一布局中唯一，最多 512 个节点（含分组），最多 32 层。长度以布局像素表示。

```json
{"id":"confirm","kind":"image","asset_id":"primary-button","x":32,"y":100,"width":240,"height":48}
```

图像节点在构建时按 `asset_id` 解析当前文件。正式资产遵循其伸缩几何；无几何声明的独立图像按完整原图等比居中。透明边和阴影可能延伸到目标内容框之外，按画布边界裁切。

可选 `tint` 仅作用于这个图像节点。例如 `{"color":"#75BEEA","opacity":0.85}` 分别乘入原图 RGB 与透明度，颜色使用六位十六进制，透明度范围为 0 到 1。源文件和其他实例保持不变，删掉本次设置会撤销受管染色。对照半透明效果时，须同时记录浏览器及目标 Unity 项目的混合颜色空间。

### 控件实例

`control` 节点引用有预览定义的 Unity 控件或变体。每个实例保存独立的 `id`、`control_id`、布局字段和显式 `parameters`。必填参数即使与默认值相同也须传入。可选参数沿用默认值时省略。没有必填参数且无需覆盖时传空对象。业务绑定通过 Unity 接入资料单独维护。实例的实际布局宽高须落在控件的公开范围内。省略试排尺寸时使用设计尺寸。调整范围后，通过页面依赖查询定位需要重新试排的实例。

```json
{"id":"confirm","kind":"control","control_id":"button.primary","x":32,"y":100,"width":240,"height":48,
 "parameters":{"caption":"确认"}}
```

浏览器从控件定义解析内部图文，按实例 ID 生成 `confirm/label` 等预览节点。页面负责放置实例，控件定义负责内部排列、使用约定和子节点的适配。预览展开后同样限制为 512 个节点、32 层。Unity 从同一正式布局取得分组、图文和控件实例的静态矩形。控件制作和接入见 [Unity 接入工具](unity-tools.md)。

### 从页面分组提取和替换控件

已有页面里，一个价格条可能由底图和独立文字组成。若多处价格条承担同一种用途，可以用 `project_extract_control` 把其中一组定义为控件，让其他页面只传价格文案。提取和替换不需要 Unity 工程、Editor 或现成的 Prefab。

两项工具默认 `operation="plan"`。预演会校验选择和实际布局，返回拟写入的实例及内部节点对应关系，保留当前版本。核对结果后，传同一组版本和 `operation="apply"` 保存。三个版本可以由同一次 `project_search_reusable` 或 `project_inspect_control` 调用取得。

| 写入参数 | 取值 |
| --- | --- |
| `expected_revision` | `source_revision`，项目和正式页面的版本 |
| `expected_registry_revision` | `registry_revision`，公开目录的版本，首次为 `null` |
| `expected_construction_revision` | `construction_revision`，制作定义和绑定的版本，首次为 `null` |

`project_extract_control` 在上述参数和 `project_root` 之外接收以下内容。

```json
{
  "layout_id": "offers",
  "node_id": "price-left",
  "control_id": "offer.price",
  "name": "价格条",
  "description": "用于展示单个商品的价格",
  "parameters": {"amount": "price-left.label.text"},
  "replace_source": true
}
```

`parameters` 的值由原节点 ID 和最后一个属性名组成，节点 ID 可含点。只允许公开文字节点的 `text` 和图像节点的 `asset_id`，无参数时传 `{}`。原值作为控件默认值。控件保留内部排列、图文、嵌套引用、组件使用约定、子节点适配及重叠规则。实例保留原分组 ID、在父级里的位置和适配。`replace_source` 默认开启。设为 `false` 时只创建控件，按所选分组和它实际引用的嵌套实例、图像与文字样式试排。其它分组的图像文件过期或缺失不会阻止提取。原页面和项目版本保持不变。工具返回 `definition` 和 `recipe`，不会覆盖同名控件或推断交互逻辑。

保存页面、批量导入或替换分组改变控件引用时，工具随页面一起更新 [控件使用文档](unity-tools.md) 及其登记摘要。只改变页面引用时，`source_revision` 随项目变化，`registry_revision` 和 `construction_revision` 保持不变。

可选的 `size_range` 在分组原宽高的基础上覆盖指定的上下限。例如原分组为 240×64，传 `{"min_width":180,"max_width":360}` 后，宽度允许 180 到 360 像素，高度固定为 64。可用 `min_height` 和 `max_height` 约束高度，上限为 `null` 表示不限制。范围须包含原尺寸。在此例中，300×64 的分组可以进入候选，工具还会检查内部结构和替换后的实际排版。宽度为 361 像素的分组超出范围。

`project_replace_with_control` 使用已有控件。除 `project_root` 和三个版本外，明确给出选中的分组。

```json
{
  "control_id": "offer.price",
  "targets": [
    {"layout_id": "offers", "node_id": "price-right"},
    {"layout_id": "details", "node_id": "price"}
  ]
}
```

工具按树的顺序核对内部结构、布局、样式和适配，忽略不同的节点 ID 和分组外部位置。控件按公开的宽高范围匹配分组。即使设计尺寸不同，只要分组尺寸在范围内，也会列入候选。只有公开参数允许的差异才会转为实例值。预演和保存时按分组的实际尺寸核对替换前后的排版。分组根需要明确的设计宽高，不能直接提取整页区域或未定尺寸的分组。若有不兼容的差异、嵌套实例的业务绑定或必填业务槽位会被隐藏、版本已变化，整批停止。请先处理报出的具体差异。

若内部节点仍是组件、图集元素或已导出资产的 1× 尺寸依据，替换前需要调整相应规格并重新导出受影响的资产。原分组根的 ID 和尺寸保留，引用根的规格可以沿用。也可先用 `replace_source=false` 创建控件，保留原分组。

保存结果的 `revision`、`registry_revision`、`construction_revision` 可分别用于下一次操作。`replacements` 按选择返回 `layout_id`、`node_id`、`instance` 和旧节点到展开路径的 `node_map`。通过 `project_page_dependencies` 查询受影响页面，再重新构建预览。生成过预制体的页面还需单独核对对象身份和绑定，布局转换不会修改现有预制体。

### 分组与尺寸

分组节点包含 `id`、`kind: "group"`、`layout` 和非空 `children`，可嵌套。根节点使用非负 `x`、`y` 和正整数 `width`、`height`。根分组也可用 `region: "canvas"` 或 `region: "safe"` 替代这四个字段，分别占满画布或安全区。使用安全区时，`project_save_layout` 的 `safe_area` 参数必须同时提供 `top`、`right`、`bottom`、`left` 四边的非负整数内缩量，并为画布留下正宽高。

```json
{
  "id": "action-row",
  "kind": "group",
  "region": "canvas",
  "layout": {"direction": "row", "padding": 16, "gap": 8, "align": "center"},
  "children": [
    {"id": "mark", "kind": "image", "asset_id": "confirm-icon", "width": 32, "height": 32},
    {"id": "label", "kind": "text", "text_style_id": "button-primary", "text": "确认",
     "width": "fill", "height": 40, "align": "left", "wrap": false, "overflow": "error"}
  ]
}
```

| `layout.direction` | 子节点定位与尺寸 | 支持的排列参数 |
| --- | --- | --- |
| `absolute` | 必须提供相对于分组内边距起点的 `x`、`y`，宽高为正整数 | `padding` |
| `row` / `column` | 沿水平或垂直主轴排列，省略 `x`、`y`，宽高可用整数或 `fill` | `padding`、`gap`、主轴 `justify`、交叉轴 `align` |
| `overlay` | 在同一内容区域内叠放，省略 `x`、`y`，宽高可用整数或 `fill` | `padding`、水平 `justify`、垂直 `align` |

`padding` 可用一个非负整数表示四边，也可用四边对象。未绑定组件时默认 0，`gap` 默认 0。对齐与分布默认 `start`，也支持 `center` 和 `end`。行、列的 `justify` 另支持 `space-between`，行的 `align` 另支持 `baseline`。主轴上的多个 `fill` 均分扣除固定尺寸及间距后的空间，余数依次分给靠前节点。交叉轴和叠放中的 `fill` 使用该轴全部可用空间。尺寸放不进分组时明确报错。

`visual_offset` 必须同时提供 `x`、`y` 整数校正量，用于可见中心偏离几何中心的资产。仅在居中对齐的轴上填写非零值，正值将节点向左或向上移。行、列的排列轴不支持校正。基线行的直接子节点必须是单行、不换行的文字。Chromium 测量字体实际基线并对齐，若对齐后节点超出分组内容区则报错。

### 组件使用规格

页面分组可用 `component_id` 引用已声明 `spec.usage` 的组件。用 `project_define_component` 随组件规格保存 `usage`，其五个字段如下。

| 字段 | 含义与要求 |
| --- | --- |
| `padding` | 四边非负整数内缩量，作为绑定分组的共享内边距。分组省略 `layout.padding` 时采用此值，显式填写时须与共享值一致 |
| `text_insets` | 四边非负整数内缩量，从分组外框计算文字安全范围 |
| `hit_insets` | 四边整数内缩量，负值扩大该侧的点击范围 |
| `pivot` | `{x,y}`，两个坐标各为 0 到 1 的数值，按分组外框换算枢轴位置 |
| `required_states` | 非空列表，列出不重复的状态名称，与正式导出的 `state` 比对 |

三个四边对象都须完整提供 `top`、`right`、`bottom`、`left`。边距须为实例留下正宽高。构建记录每个绑定分组的实际文字范围、点击范围、枢轴、规格摘要及导出状态。状态报告的 `available` 只包括来源仍有效的导出，`missing` 表示尚未登记的必需状态，`stale` 表示已有导出但全部来源过期的必需状态。点击范围和枢轴供静态检查和后续交付使用。

### 文字节点与溢出策略

`vertical_align` 可取 `top`、`middle` 或 `bottom`，默认顶部对齐。先预留描边与投影所需的空间，再在固定文字框内安排完整行块。检查实际字形与换行，不能以文字框外沿代替字形基线。

文字节点使用 `text_style_id` 引用文字规范中的完整角色，另存文案、文本框和排版策略。字体、字号、颜色和效果由角色样式提供。

```json
{"id":"confirm-label","kind":"text","text_style_id":"button-primary","text":"确认","x":40,"y":104,"width":224,"height":40,"align":"center","wrap":false,"overflow":"error"}
```

`align` 支持 `left`、`center`、`right`，`wrap` 为布尔值。可排列分组内的不换行单行文字可用 `width: "content"`，由 Chromium 按实际字体、字距、字形和效果测量宽度，再安排相邻节点。该宽度策略不能与 `shrink` 同用。

| `overflow` | 超出文本框或可选正整数 `max_lines` 时 |
| --- | --- |
| `error` | 报告节点及实际测量范围，构建失败 |
| `clip` | 按节点框及行数限制裁切，记录实际溢出 |
| `shrink` | 从角色字号逐个整数像素减小，行高按比例调整。必须显式提供正整数 `min_font_size`，不得大于角色字号。减至下限仍放不下时构建失败 |

保存和构建均解析当前样式并校验字体摘要及文案字形。布局保存样式引用，构建记录实际角色 ID、`text_style_sha256`、解析值、字体快照和渲染边界。渲染报告另记录实测行数、实际字号、基线、溢出和效果范围。

`effect_insets` 记录四边效果预留：可见描边占总宽度的一半；投影从字形产生，模糊值大于 0 时每侧预算为 `ceil(2 × blur) + 1` 像素，无模糊时为 0，再分别加减水平和垂直偏移。每侧取描边、投影和 0 的最大值。`effects_bounds` 联合实际断行宽度、CSS 行高及 Canvas 字形外伸，再扩展效果预算；负字距及字体负边距也参与检查。它是布局校验范围，精确像素以 PNG 为准，不能直接作为 Unity 的描边或投影参数。

`project_build_layout` 用已安装的 Chromium 构建当前定义，保存离线 HTML、同页 PNG 和渲染所用资源。每个布局保留一份当前构建，`project_get_page_build` 的 `build_id` 与 `layout_id` 相同。布局、图像、实际使用的文字样式或控件定义变化后显式重建。含控件的构建以 `control_dependencies` 记录实际使用的控件、基础控件和嵌套控件的定义摘要。读取快照不依赖源字体和图像仍然存在；一致性标记比较当前登记资料，重新保存或构建时校验实际来源文件。浏览器在不同系统上的字体栅格化可能不同，保存的 PNG 记录实际输出。页面观察和复查见[页面对照与反馈](style-reproduction-validation.md#页面对照与反馈)。

构建和读取快照均返回 `reference_size_check`。`match` 表示画布与 `ui_settings.reference_size` 一致，`different` 表示尺寸不同，`not_configured` 表示项目尚未设置基础分辨率。按基础分辨率验收时确认状态为 `match`。页面构建允许其他画布尺寸，HTML 缩放仅调整查看倍率。

构建中的图像快照按资产 ID 保存在页面目录，字体快照键由工程相对字体路径确定。完整字体按内容 SHA-256 存入项目的 `smart-ui/previews/fonts/`，页面间复用同一份字节。`inputs.json` 记录相对于页面目录的资源路径，快照清单、节点引用和文件摘要须一致。共享字体随预览目录一起保留，供构建记录独立校验。

离线 HTML 按页面实际文案内嵌字体子集，按内容摘要内嵌每张图片一次。可直接双击 HTML 打开，图像可见边界继续通过 Canvas 像素计算。

### 浏览器检查与显示场景

HTML 可缩放，并可显示安全区、布局框、内容框、可见范围和文字基线。分组绑定组件后也可检查文字范围、点击范围和枢轴。PNG 保存关闭辅助线时的同一页面。图像的 `visible_box_source` 为 `canvas_alpha`，边界来自 Canvas 的非透明像素；文字为 `estimated_text_ink`，边界依据实际显示行的字形与效果估计，裁切隐藏的行不计入。文字完整的 `effects_bounds` 仍用于诊断，不代表裁切后可见范围。无可见内容时 `visible_box` 为 `null`。

渲染结果的 `warnings` 报告内容框重叠、组件文字效果越过文字范围、必需状态缺失或来源过期，以及低于配置阈值的实际字号。浏览器中可展开布局提示查看涉及的节点和原因。

`project_save_layout` 可传入 `checks`。其中 `min_font_size` 为可选正整数，小于它的实际字号会产生警告。此阈值独立于单个节点用于缩字的同名参数。`allow_overlap` 为可选的节点 ID 对列表，允许为顶层同级节点或 `absolute` 分组的同级节点明确放行重叠。每对须引用两个不同的现存 ID，顺序无关且不可重复。`overlay` 本身允许其直接子节点叠放。自动警告帮助定位问题，视觉层级、文字可读性和目标状态仍须查看实际页面。

`checks.visual_alignment_tolerance` 为可选非负整数像素。声明后，工具检查居中轴上各直接子节点的可见中心与分组内容中心的偏移：行分组检查纵向，列分组检查横向，叠放分组按 `align` 与 `justify` 各自启用。子分组采用其内容框中心，完全透明的图像不参与比较。超出容差时记录 `visual_alignment_offset` 提示，不自动移动节点。像素边界和文字估计都只辅助视觉复查；需要校正时可明确设置 `visual_offset`。

`project_preview_layout_variants(project_root, expected_revision, layout_id, variants)` 用同一正式布局对比画布尺寸、安全区、译文、字体角色和图像状态。`variants` 为非空列表，场景 ID 不区分大小写且须唯一。每个场景提供 `id`、`width` 和 `height`。可选的 `texts` 按独立文字节点 ID 替换非空文案。

预览控件时，`control_sizes` 可按正式实例 ID 指定正整数宽度、高度或两者，例如 `{"confirm":{"width":360}}`。`control_states` 选择按钮状态，例如 `{"confirm":"pressed"}`。`normal` 使用本次实例参数生效后的正常图像，其余状态使用控件声明的对应图像。状态仅作用于该场景和实例，报告记录实际使用的图像。`control_parameters` 按正式页面中的实例 ID 覆盖公开参数。以下场景只更换 `confirm` 实例的 `caption`，其他参数沿用本页设置或控件默认值。`texts`、`images` 和 `text_styles` 仍只接受正式布局内的图文节点，不可通过 `confirm/label` 等展开路径改写控件内部。

```json
{"id":"long-label","width":1080,"height":1920,"control_parameters":{"confirm":{"caption":"确认领取全部奖励"}}}
```

可选的 `safe_area` 覆盖内缩量。`text_styles` 将现有文字节点 ID 映射到已登记的文字角色 ID，可与 `texts` 一起检查译文和字体。`images` 将现有图像节点 ID 映射到已登记的资产 ID。对比组件状态时，可将场景命名为 `normal`、`pressed` 等，并给同一节点选用对应的资产。每个场景按实际引用校验资产来源、样式和字体，再按原布局约束排版。

成功时在 `.smartui/previews/variants/<layout_id>/` 发布本机批次索引、报告及各场景的 HTML、PNG、检查报告。返回索引和报告路径、场景结果及所用项目 revision 和布局摘要。场景预览独立于正式布局、正式构建及项目版本记录。批次预检或渲染失败时保留上次成功结果，并报告失败阶段、场景及本机诊断目录。目录保存该布局最近一次成功批次，修改前后的正式产物可用 Git 对应版本复查。

### 页面依赖与集中重建

`project_page_dependencies(project_root)` 返回当前 `revision`，并按 ID 列出 `components`、`assets`、`text_styles`、`unity_controls` 和 `pages`。组件列出正式导出的 `asset_ids`、直接引用组件的分组位置、当前运行及复查状态。`unity_controls` 列出正式页面直接引用各控件的位置。资产和文字样式包含控件内部的实际预览引用位置。未构建页面也纳入查询。每个页面给出 `not_built`、`stale` 或 `current` 状态及对应原因。过期的正式导出会报告来源组件、导出所用的运行、当前运行及需要执行的动作。

`page_status` 和读取快照的结果分别给出 `matches_layout`、`matches_images`、`matches_typography`、`matches_sources`、`matches_component_usage` 和 `matches_unity_controls`。`matches_bindings` 表示图像与文字样式均匹配，`is_current` 要求各项均匹配。图像来源过期时，仍能读取此前的快照。`component_inputs_changed` 时用 `project_draw_component` 核对绘制计划。导出保留原运行作为来源。仅改名等操作产生新运行后，若预览文件摘要、裁区和主体框均未变化且依据仍有效，原图素继续使用。图集只核对所用图素的布局依据，绘制前仍检查整张图集。依赖查询按当前布局列出 `sources_stale` 与 `source_issues`，已保存快照仍按构建时的节点报告来源状态。只绑定 `spec.usage` 的分组可直接应用当前规格。

`project_rebuild_pages(project_root, expected_revision, layout_ids)` 接收非空且无重复的布局 ID 列表。工具先预检所有目标及其构建输入，再按指定顺序逐页发布。成功返回 `completed_layout_ids` 和当前 `revision`。预检失败时不会发布页面。渲染或发布中途失败时停止，错误报告给出失败页面、已完成页面、当前 revision 及原因，便于修正后从对应页面继续。

集中重建预检时完成排版，构建直接使用该结果。一次请求内共享字体字符映射和 Chromium 进程，逐节点检查缺字，每次测量和截图使用独立的浏览器上下文。发布前复制资源时再次核对摘要。

已有页面沿用上次构建的标注开关和 `annotation_device`，包括明确关闭设备示意或只输出干净稿的设置；首次构建默认输出标注及设备示意。保留的设备背景节点在预检时按当前布局校验，引用失效会明确报错。需要改变交付设置时，通过 `project_build_layout` 显式指定后再批量更新。

## 独立图像资产与静态组合预览

用宿主图像工具制作或编辑独立图像，先看实际结果，再将需要使用的 PNG、JPEG 或 WebP 文件交给 `project_register_image`。传入项目最新 revision、`asset_id`、`name`、实际绝对路径 `source_path` 和 `provenance`。登记按原字节保存图像及尺寸、模式、透明度和 SHA-256。同一资产 ID 对应一份当前图像。`project_get_image` 按 ID 查看当前文件及来源。

可选的 `geometry` 与[正式切片几何](asset-geometry.md)使用相同的 `content_rect`、`mode` 和固定边约定。新图未声明时整图等比居中。覆盖时省略该字段会沿用原声明，并用新文件尺寸校验。恢复整图显示时明确传入覆盖完整图像的 `content_rect` 和 `mode="contain"`。只改几何也会使实际引用该图像的页面预览过期。

`provenance.kind` 为 `generated` 或 `edited` 时填写非空 `tool` 和 `prompt`，为 `imported` 时填写非空 `description`。如实记录已取得的模型、种子或参考等信息。正式组件导出由导出工具登记来源。

静态组合将整图或指定裁区等比放进目标框，用于观察和局部对照，结果的 `preview_scope` 说明这一范围。正式切片效果使用 `project_build_layout`。它以当前资产 ID 取得交付 PNG 与几何，按实际节点尺寸计算切片，快照记录图像摘要、布局和各片位置。

用 `project_create_composition` 指定稳定的 `composition_id`、正整数画布尺寸、`#RRGGBB` 背景和按叠放顺序排列的节点。每项使用唯一 ID 和画布像素位置，支持当前组件预览、图像资产和单行文字。文字使用工程内的持久 TTF/OTF 文件。

| `kind` | 除 `id`、`x`、`y` 外的必填字段 | 可选字段 |
| --- | --- | --- |
| `component` | `component_id`、`width`、`height` | `region` |
| `image` | `asset_id`、`width`、`height` | `region` |
| `text` | `text`、`font_path`、`font_size`、`color` | `stroke_width`、`stroke_color` |

需要文本框、换行、明确伸缩几何或 HTML 时使用页面布局。用 `project_get_composition` 按 ID 查看当前组合；引用来源更新后显式重建受影响的组合。
