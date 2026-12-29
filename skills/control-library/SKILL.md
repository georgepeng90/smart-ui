---
name: control-library
description: 从已有页面识别和提取通用控件，为新页面选择、试排、复用控件，或把重复分组改成参数化实例。适用于已有设计交稿、由 Agent 制作的页面和两者混合的项目。
---

# 建立和复用项目控件

## 制作页面前

先核对工程约定和本次业务状态。用 `project_search_reusable` 查公共资源，必要时用 `image_scope="project"` 扩大到本项目。用完整 SHA-256 查原件，传入目标内容框宽高核对 `geometry_fit`，检查 `external_sprite`、来源问题和使用处。相同文件可以支撑不同控件，尺寸可用的候选还要比对视觉和行为。

通用按钮分别检查最低可用宽度、固定高度或允许的高度范围、拉伸方向、装饰与点击区。不同高度款式不要擅自合成一个任意拉伸的按钮。用最小、常用、最大尺寸和长文案试排。状态图尺寸不同且布局有变化时，按状态安排独立视觉节点并保留同一个交互入口。图标和数量由运行时填入时保留公开槽或已有模板。

用 `project_context(view="ui")` 看设计基准、风格和文字角色。按用途调用 `project_search_reusable`，有目标尺寸时一并提供宽高。图素负责外观，控件还定义内部排版及允许改变的内容。同一张底图可以用于不同用途，先比较用途、状态、尺寸和变化规则。

同一项目的查询和写入共用项目锁，逐个调用。需要多个实例时，一次查目录，依次试排有代表性的不同文案。遇到另一个操作正在进行，待它完成后再读取，不要移除它的锁文件。

- **找到合适控件**。用 `project_inspect_control` 传入本页文案、图像参数和尺寸。`preview_status="ready"` 表示静态试排通过，含文字时查看 `measurements` 里的实际字号和警告。只有试排通过才会返回可用的 `instance`。若为 `blocked`，按 `blockers` 和 `missing_parameters` 处理后重新试排。必填参数必须显式提供，可选参数沿用默认值时可以省略。把通过试排的实例放进正式布局，指定页面内唯一的 ID。在行、列或叠放分组里去掉 `x` 和 `y`，由父级排列。准备用于 Unity 的换图参数须与原图的像素尺寸、缩放方式、内容区域和切片边距一致。保存布局后用 `project_check_delivery` 检查。
- **目录里只有登记信息**。`recipe_status="missing"` 时，检查已有页面或可编辑来源。可以从有依据的节点补齐 `project_define_unity_recipe`，或选择其他可用控件。仅凭预览图和 Prefab 名称无法恢复内部结构。
- **找不到合适的控件**。用 `project_find_repetitions` 查看相似的已有分组。公共图素不足时，可用 `image_scope="project"` 查阅本项目的其他图像，核对用途和来源。保持原有公开范围。

## 从设计和首批页面建立控件

已有结构化交稿时，直接使用 [`project_import_design`](../../docs/project-tools.md#批量导入可编辑设计) 的原生图像和布局字段。先核对 `source.modified_locally`，新版本中只有文案或底图改变时，优先保留已经提取的控件和实例参数。导入后逐页查看 `reuse_suggestions`。

先用[参考与风格](../reference-style/SKILL.md)归纳有依据的共用规则，保留实际文字角色、图素尺寸、切片和状态。只有截图时先确认能识别的结构与缺失资料。已有可编辑页面时，直接从实际分组开始。制作首个界面时为确认会重复的单元建立有语义的分组，使用独立文字和图像节点，保留内部锚点与外部排列。

保存后检查 `reuse_suggestions`。用 `project_find_repetitions(layout_id=..., node_id=...)` 对照相关位置。相同结构、翻译样例或不同图标都只能提供线索。以实际用途和后续是否应同步变化决定复用范围。只有外观共用时复用图素或文字角色即可。

1. 已有合适控件时，优先使用它。否则选一个有代表性的分组，调用 [`project_extract_control`](../../docs/project-tools.md#从页面分组提取和替换控件)。按用途给控件和参数命名，例如 `{"caption":"buy-title.text","icon":"buy-icon.asset_id"}`。只公开确实需要变化的属性，保留其余默认值。提取时默认沿用分组尺寸。确认底图可伸缩、文案留白足够，且内部锚点或排列能正确变化时，用 `size_range` 限定实际可用的宽高范围。
2. 从 `project_search_reusable` 或 `project_inspect_control` 取 `source_revision`、`registry_revision`、`construction_revision`，分别传给 `expected_revision`、`expected_registry_revision`、`expected_construction_revision`。默认预演。核对内部路径、实例值和影响范围后，在任务授权内传 `operation="apply"`。保留原稿时用 `replace_source=false`，仅核对所选分组及其依赖。保存后用结果中的 `revision` 作为新的 `expected_revision`，另两个版本沿用同名字段。引用关系变化后，检查 `smart-ui/docs/unity-controls.md` 中的页面和实例 ID，用户要求提交页面时，一并核对目录文档及登记摘要。
3. 现有页面需要一起调整时，用上次保存返回的三个版本和 `project_replace_with_control` 处理选中的分组，去掉已经替换的代表分组。未获授权的其他页面保持原样。无法无损替换时按报错核对差异，保留确有独立用途的分组。
4. 回到[页面组合](../page-composition/SKILL.md)，用 `project_page_dependencies` 找到受影响的页面并重建。用 `project_preview_layout_variants` 比较最小和最大可用尺寸、长译文与换图，按钮还需对比已声明的交互状态。调整公共控件前先看使用位置，单页变化优先改实例参数。

控件可以先用于页面预览。需要评估能否交付时，调用 `project_check_delivery` 同时传入控件和页面 ID，分开看静态预览和 Unity 构建条件。需要交付预制体时，再按 [Unity 接入](../unity-integration/SKILL.md) 核对槽位、资源、预制体引用和实际工程中的显示。
