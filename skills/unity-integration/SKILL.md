---
name: unity-integration
description: 为已有 Unity 业务界面换肤，检查 Prefab 和场景实例、比较改动前后状态、核对绑定与交互。也可维护控件目录与制作定义，通过 Unity CLI 构建并登记基础预制体、变体和嵌套页面，准备静态交付清单。
---

# 为已有 Unity 界面换肤或构建控件与页面

根据目标选择流程。交付前按[设计稿和 Unity 交付检查](../../docs/ui-delivery-checklists.md)核对适用项。

操作 Unity 时，为当前任务编写的临时脚本统一放在目标 Unity 工程根目录的 `.smartui/temp/`。使用 Unity CLI 执行时，向 `unity command --project-path <工程> "script run" --file <脚本>` 传入实际工程和脚本的绝对路径。

## 已有业务界面换肤

原界面已有脚本、事件或运行时状态时，先读[已有业务界面换肤与验收](references/reskin.md)。从原 Prefab 和真实业务入口开始，不要求先建立受管页面。按区域核对取材和绑定，分别检查组件状态与业务切换。用 `project_inspect_unity_prefab`、`project_inspect_unity_instance` 只读观察，用 `project_compare_unity_prefab` 对照同一目标的两次记录，用 `project_audit_unity_visual_layers` 检查各业务状态的同级图像遮挡。外部 Prefab 由原工程维护，生成器不接管。

## 构建受管控件和页面

先按[控件库](../control-library/SKILL.md)检查现有控件、公开参数和使用位置。可试排、已登记文件、已在目标 Editor 回读和已在游戏中验证是不同结论。已有可编辑分组可以直接提取控件并复用，再补充工程要求的状态和绑定。

先用 `project_check_delivery` 同时检查控件与页面。`ready_to_plan` 说明可以准备构建计划。若页面缺少已登记的预制体，先按 `dependency_control_ids` 处理控件。遇到 `sprite_override_geometry` 时，查看 `differences` 并核对原图与替换图的尺寸和几何，在发起请求前改用匹配的图像。完成 `verify` 后把复验请求 ID 放入 `verify_request_ids`，检查哪些目标的 `matched_verify_request_ids` 仍匹配本次资料。此查询不启动 Editor。

人工调整后先用只读请求核对差异。采纳的变化写入对应设计来源，重新构建预览后按清单更新同步基线。

1. 读取 `unity_protocol_schema`、`project_context`、`project_unity_context` 和 `project_unity_build_context`，确认实际工程、固定的 `smart-ui/` 资料目录、公开目录、制作定义和各自的 revision。创建项目时不传 `data_root`；返回值为 `smart-ui`。`project_root` 始终传工程根目录的绝对路径。公开目录与构建资料独立版本化，首次写入各自使用 `null`。字段及当前限制见 [Unity 接入工具](../../docs/unity-tools.md)。
2. 需要一起保存公开定义和制作定义时，用 `project_define_unity_recipe` 传入完整的 `definition`、`recipe` 和两份资料的 revision。只维护公开目录时用 `project_define_unity_control`。基础控件用 `base`，变体用 `variant` 和显式属性差异，引用现有工程资产用 `external` 预览定义。用 `root_layout` 保存内部排列，用 `unity_adaptation` 按内部节点 ID 保存锚点和轴心。控件本身在父级中的位置和适配由实例决定。始终传入必填参数。省略可选参数表示继承，显式传入与默认值相同的参数仍表示覆盖。不要从 PNG 或说明文字猜测组件层级。
3. 在用户指定的当前工程目录和分支核对 Force Text 资源序列化、Unity CLI 的 `script run` 能力，以及目标工程已有的 uGUI、TextMeshPro 和 Newtonsoft JSON。通过 `project_configure_unity_build` 保存完整配置，包含 TMP 字体与材质、工程约定的 `output_root` 和必要的 `external_sprites`。构建目录默认 `Assets/SmartUI`。选定目录不会自动迁移旧资源。插件随附的固定脚本由 `script run` 在 Editor 内存中编译并执行。尚未选择工程时，可维护通用定义和预览。
4. 用 `project_prepare_unity_build` 准备控件的 `plan` 请求，再通过 `project_execute_unity_build` 执行预检。输入明确且在用户已授权范围内时，继续准备并执行 `apply`，无需额外逐步审批。仅用于目录展示的图片无需单独导入。每批按依赖先构建基础、再构建变体或复合控件。工具核对实际产物后登记和维护使用文档；已有资源通过 `project_register_unity_prefab` 登记，不由生成器接管内部结构。
5. 通过 [page-composition](../page-composition/SKILL.md) 在正式页面中使用 `control` 节点，保留稳定实例 ID、排列和明确参数。生成的控件可以按公开范围调整实例宽高。先用实际尺寸试排，再确认内部锚点能复现排版，尤其要检查伸缩背景和居中文案。引用外部预制体时保持设计尺寸。用 `project_set_unity_bindings` 保存公开业务槽位的键；当前不生成业务回调。先完成控件构建登记，再另行按 `page_ids` 准备和执行页面构建，不复制坐标到另一份布局。
6. 共用修改先应用到对应控件，再处理受影响变体和页面。未变化的本地声明只需复验。缺资源、制作输入未应用、对象身份或受管属性冲突时修正明确的问题。已生成预制体的节点、层级、嵌套来源、Button 目标或公开槽位发生变化时，需要单独迁移。
7. 按目标查看预检冲突，修复后重新准备。执行失败时核对 `touched_assets`、`restored_assets` 和 `recovery_required`。保存未恢复的备份及 `restore.json`。只读请求超时不阻塞构建。写入请求中断时先用原 `request_id` 调用 `project_reconcile_unity_build`。若回执无法核对，先用 `project_recover_unity_build` 检查差异。只有确认原执行已停止、没有待登记结果、文件及基线未变化且没有 `.pending` 时才传 `confirm_stopped=true` 关闭原请求。不要删除记录或重放请求。
8. 需要单独交付手工指定的静态实例时，使用 `project_prepare_unity_handoff`；该操作只保存清单。汇报实际请求、产物和核对范围，分别说明工具层检查、真实 Editor 保存重开、场景引用与交互、美术确认。验证工程条件和验收用例见 [预制体复用方案](../../docs/unity-prefab-reuse-plan.md)。

新增可选参数时，确认实例是否应继承。不要为了补齐旧基线而显式填入默认值。有本地覆盖时先核对实际用途。

## 复用现有 Sprite 和校准文字

保留项目已有的平台压缩覆盖。准备请求后若 `.meta` 变动，先重新准备并核对受管属性。文字预检会使用备用字体，范围仅限制作定义中的文本。业务动态文字仍需在实际语言和运行状态下复查。

同一文件只由一个工具维护。已导入的正式 Sprite 按图素 ID 登记 `path` 和 `guid`，使用同一原图的文件摘要与几何。来源文件在项目制作资料中留存，Unity 使用已有文件。导入设置冲突时停止引用并核对，不改共享图。

使用可见描边或投影时，用 `project_check_delivery` 定位 `font_effects`。实际检查同图集 TMP 材质和设计样例后，再登记角色的 `effects_sha256`。不能把检查结果里的摘要直接自动填回配置。按[材质校准流程](../../docs/unity-tools.md#映射有描边或投影的文字)复查字形边缘、行高和投影。浏览器与线性空间 Canvas 的半透明叠色可能不同，按游戏实际渲染条件核验。构建回读后从业务入口切换状态、文案和分辨率，对照截图并检查交互。

## 切片图素的导入和检查

从正式布局和导出 PNG 构建。新增正式导出可使用 `<output_root>/Sprites/<asset_id>.png`，让 Unity 构建复用同一 PNG，并维护其 `.meta` 中的 Sprite 导入设置。核对受管 Sprite PPU 为 100、Border 对应导出的 `geometry.borders`，宿主 Canvas Reference PPU 为 100，受管切片 Image 的 Pixels Per Unit Multiplier 为 1。对照基础分辨率下的正式页面，检查完整外框、固定角和子节点间距。若目标未挂入已加载的宿主，记录 Canvas 待验证。正常 CanvasScaler 适配和动画缩放按使用情景检查。发现两倍源稿时回到设计规格和源图修正，不通过 Multiplier、Sprite PPU 或父级 Scale 补偿。旧基线缺字段及实际值冲突的处理见[Unity 接入工具](../../docs/unity-tools.md)。

## 锚点、枢轴与代表条目标注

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

## 新建布局和正式设计稿的层级与交付要求

先定义真实语义层级，再排列元素：页面 → 功能区块 → 列表／条目／复合控件 → 内部图文。
无背景、透明的区块也必须有 group／RectTransform 容器。归属同一区块的元素放入其子层级，
禁止把大量内部图标、文字、按钮平铺在页面第一层；不以命名分组或标注框代替真实父子关系。
层级按共同移动、适配、显隐和复用边界划分，不为每个单元素机械加容器。
Unity 制作前核对布局树，交付前读取实际 Prefab 层级，确认父子关系与区块归属；平坦结构不能判为完成。
标注图必须显示不可见区块边界。紫色虚线 Layout Group 表示真实布局分组，即使关闭该组其他标记也保留边界。
设备示意中的浅色 Design Area 边框表示设计区，绿色 Safe Area 内缩边框表示实际声明的安全区，不能互相替代。
没有分组数据时先修正来源层级，不能在截图上虚构分区。

正式交付必须在回复中同时展示同次构建的干净稿、标注图，并链接 inputs.json；只有工具返回或磁盘存在不算展示。
发送回复前逐项核对两张图均已嵌入、标注含区块划分及刘海和手势区示意。缺图或旧快照缺设备区域时先重建。
未指定设备时工具按设计宽度的 6%／4% 扩展顶部／底部，并标明 Illustrative device；这是示意尺寸，不是真实机型验收。
已知设备参数时显式传入 annotation_device。仅用户明确要求无设备示意时将 top、bottom 均设为 0。
内部快速预览可关闭标注，但不得将这种预览直接作为正式交付；用户明确只要干净稿时除外。
