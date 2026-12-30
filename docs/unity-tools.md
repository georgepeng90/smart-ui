# Unity 控件制作、预制体登记和页面构建

SmartUI 保存公开控件目录、控件制作定义和预制体登记。正式页面可以用 `control` 节点引用控件，浏览器根据制作定义展开图文，Unity CLI 在目标 Editor 中运行构建脚本，按页面实例和排列结构生成嵌套预制体。使用已有预制体时，可核对并登记实际文件。接入清单也可单独记录手工指定的静态实例，供项目核对依赖。

## 工具与持久化

在当前 Unity 工程中建立 SmartUI 项目。所有持久项目资料都位于工程根目录的 `smart-ui/`，索引为 `smart-ui/project.json`。`project_create` 不接收 `data_root` 输入参数，返回的 `data_root` 固定为 `smart-ui`。先读 `project_context` 确认来源项目、组件、图像和文字角色。生成型控件可以先定义再构建，复用工程内已有控件时需要提供真实预制体。除协议查询外，`project_root` 均为该工程根目录的绝对路径。下面的调用对象省略这一公共参数。

| 工具 | 输入与用途 |
| --- | --- |
| `unity_protocol_schema` | 无参数。返回协议版本、控件定义、清单请求和清单输出的 JSON Schema |
| `project_unity_context` | 读取目录、继承解析后的控件定义、直接使用位置、文件状态、清单登记和 revision |
| `project_define_unity_control` | 传入 `expected_revision`、`control_id`、完整 `definition`，定义或更新控件 |
| `project_register_unity_prefab` | 传入 `expected_revision`、`control_id`、`path`、`guid`、`slot_bindings`，核对并登记实际文件 |
| `project_prepare_unity_handoff` | 传入 `expected_revision`、`handoff_id`、`request`，检查来源与实例并生成清单 |
| `project_inspect_unity_prefab` | 只读采集已有 Prefab 的组件、层级、布局、图像和绑定 |
| `project_inspect_unity_instance` | 只读采集已加载场景的实例，记录当时的播放状态、Canvas、相机和组件值 |
| `project_compare_unity_prefab` | 比较本机两份界面快照，列出节点、开关、图像、事件及引用差异 |
| `project_audit_unity_visual_layers` | 读取一次检查结果和当前工程 PNG，估算同级图像的重复和遮挡 |
| `project_check_delivery` | 按 `control_ids` 和 `page_ids` 批量检查静态试排和 Unity 构建条件，可用 `verify_request_ids` 核对指定的 Editor 复验回执 |
| `project_unity_build_context` | 读取构建配置、制作定义、已解析的控件和请求状态 |
| `project_configure_unity_build` | 传入 `expected_revision`、完整 `config`，设置 TMP 字体、材质、构建根目录和可选只读 Sprite |
| `project_define_unity_recipe` | 传入 `expected_revision`、`control_id`、`recipe`；同时修改公开接口或状态时，一并传完整 `definition` 和 `expected_registry_revision`，原子保存两份资料 |
| `project_set_unity_bindings` | 传入 `expected_revision`、`page_id`、`bindings`，保存正式页面实例的业务槽位映射 |
| `project_prepare_unity_build` | 传入 `expected_revision`、`control_ids`、`page_ids` 和 `operation`，从当前资料生成构建请求 |
| `project_execute_unity_build` | 传入 `request_id`，通过目标 Editor 执行该请求并核对结果 |
| `project_reconcile_unity_build` | 传入同一个 `request_id`，只核对已有执行结果和资源 |
| `project_recover_unity_build` | 核对中断请求的输出差异。确认执行已停止且文件未变化后可关闭该请求 |

公开目录的版本来自 `project_unity_context`，由 `smart-ui/unity/registry.json` 中的登记格式、控件、预制体信息和接入计划决定。页面引用变化会更新文档摘要 `document_sha256`，该摘要不参与目录版本计算。构建配置、制作定义与业务绑定共用 `project_unity_build_context` 的 `revision`，对应 `smart-ui/unity/construction.json`。两种记录首次写入时分别使用 `expected_revision: null`，之后使用各自的最新版本。请求记录制作资料、控件目录和构建资料的版本，用于判断执行和登记前是否需要复核所选内容。

一次持锁操作共用同一份公开目录和构建资料。控件的结构和槽位映射按定义核对，每个实例仍须满足实际尺寸、必填参数、文字排版和资源约束。更新控件时，工具重新解析该控件及继承或嵌套它的制作定义，并检查受影响的页面引用。Unity 执行前和执行后分别读取当前资料，复核所选目标及其依赖。

已存在制作定义时，如果修改状态图或公开槽位会同时影响目录和制作输入，通过 `project_define_unity_recipe` 一次提交 `recipe` 与完整 `definition`，并分别提供构建资料和公开目录的 revision。工具核对最终组合及受影响页面的实例引用和参数后，一起保存目录、使用文档和制作定义。修改控件尺寸后，通过 `project_page_dependencies` 定位页面，再更新实例尺寸。保存和构建页面时仍会核对尺寸和所用文件。单独修改文案或节点属性时只传 `recipe`。

目录登记和静态交付清单使用 schema 1。当前清单位于 `smart-ui/unity/handoffs/<handoff_id>.json`，同 ID 重新准备时保存当前结果。工具维护 `smart-ui/docs/unity-controls.md`。每个控件列出使用约定、预制体、基础控件、嵌套依赖以及直接使用位置。控件继承与嵌套、正式页面实例、静态接入计划实例分别标明。页面分组内的实例同样计入。查询间接依赖时，沿控件的嵌套和继承关系逐层查看。

保存正式页面、批量导入或替换分组改变引用关系时，页面、目录文档和登记摘要在同一批次发布。读取或预演不会写入文档。需要重新生成文档时，从 `project_unity_context` 读取现有控件的 `definition` 和目录 `revision`，用 `project_define_unity_control` 原样保存该控件。使用原始定义可以保留继承关系。文档和登记应随相关页面一起纳入项目的 Git 提交。

重新准备同一 ID 的静态交付前，工具会检查该清单的文件、摘要和请求，拒绝覆盖异常清单。其他清单文件的缺失或改动不阻止当前操作。工程持久化资料随 Git 保存。

## 检查已有的 Unity 界面

只需要当前 Unity 工程、运行中的目标 Editor 和可用的 Unity CLI `script run`。可直接从业务 Prefab 开始，无需创建制作项目、定义控件或登记资源。检查脚本不会保存或实例化 Prefab、切换场景、改变播放状态或触发交互。已有业务页面的核对顺序见[换肤与验收](../skills/unity-integration/references/reskin.md)。

所有调用都传工程绝对路径 `project_root`。例如改版前和保存后各调用一次 `project_inspect_unity_prefab`，传 `prefab_path="Assets/UI/Collection.prefab"` 和 `root_path="Body/Slots"`。在业务入口切换到待查状态后，调用 `project_inspect_unity_instance`，传 `hierarchy_path="/Canvas/Collection(Clone)"` 与相同的 `root_path`。省略相对路径时检查目标及全部子节点。场景路径须唯一，重名时可改查共同父级。编辑态检查结果的 `is_playing` 为 false。

检查结果包含 `node_count`、节点摘要 `nodes`、`snapshot_id` 和完整记录 `snapshot_path`。摘要可用 `offset`、`limit` 控制展示范围，默认从头展示 40 个节点，最多 200 个。每次调用都会重新采集。要复核同一时刻的数据，读取已返回的文件。记录按内容摘要保存到工程的 `.smartui/temp/unity-inspections/`，只用于本机诊断，不进入制作资料或构建基线。

- 对照 `active_self`、祖先开关合成的 `active_chain`、`image.enabled` 和 `image.effective_enabled`。最后一项只说明激活链和图像开关均已打开。透明度、材质、遮罩及遮挡仍可能使图像不可见。资源对象的 `active_in_hierarchy` 无法代表实际场景。
- 查看 `image.sprite`、`override_sprite` 与 `effective_sprite` 的 GUID、文件 ID 和边框。当前 uGUI 的公开属性会合并默认图与覆盖图。检查脚本读取 `m_OverrideSprite` 区分显式覆盖，字段不可用时报告 Unity 版本并停止。实例另有渲染器颜色、继承透明度和屏幕角点等信息，屏幕原点在左下角。实际材质、图集与设备渲染仍需看图。
- 结合 `ancestors`、`components`、`prefab_source` 与 `button` 查看父级影响、序列化对象引用、嵌套来源、持久事件的目标、方法和开关。不会收集业务文本、事件参数或运行时代码注册的回调。参数、绑定路径、动画与业务切换须另查项目实现和现场。

调用 `project_compare_unity_prefab`，将两次检查的摘要分别传给 `before_id`、`after_id`。结果按 `review_counts` 汇总需复核的项目，`changes` 给出节点、字段、前值和后值。默认展示 50 条，可用 `offset`、`limit` 分页，最多 200 条。同一 Prefab 根按持久对象 ID 对比，其他情况按所选根的相对路径对比。路径不唯一时拒绝猜测。场景与资源的差异可能由业务赋值引起，结合状态和实际画面判断合理性。该检查独立于受管构建的 `verify`，不会自动修改或删除节点。

### 检查同级图像遮挡

调用 `project_audit_unity_visual_layers(project_root, snapshot_id)`。用每个业务状态各自的检查记录，图像文件变更后重新采集。结果按 `result_counts` 汇总，`pairs` 默认列出 50 对，可用 `offset`、`limit` 分页，每页最多 200 对。对照 `lower`、`upper` 的路径与对象 ID 查原记录。同一 Sprite、同一位置和尺寸的候选还会标记 `same_sprite_and_bounds`，有意的叠色也可能符合条件。

- `fully_covered` 表示在当前计算条件下，下层所有非透明采样点都被这一张上图盖住。`contributes` 表示仍有点可透过该上图。分别看 `nonzero_pixels` 和 `remaining_pixels`。下图本身全透明会返回 `transparent_source`。
- `unverified` 同时给出原因，如遮罩、非标准材质、旋转或缩放、非整数的相对位置与尺寸、资源不匹配或超过采样预算。缩小采集范围或在实际画面中核实。`excluded` 单列跳过的节点或图像对，包括未启用、不可见和半透明上图等情况。

只检查同一父节点下、上层矩形包含下层矩形的 Image 对。顺序取自层级，实例还要核对渲染深度、屏幕四角投影和画布相机。世界空间画布实例、已启用的内置阴影与描边等情况标为无法确定。按每个局部单位一个采样点，使用当前工程完整 PNG 的 Alpha 和双线性采样计算 Simple 与 Sliced 图像，九宫格考虑边距、中心填充和像素倍率。无 Canvas 时按每单位 100 参考像素计算并标记 `assumed_reference_ppu`。资源身份与尺寸会核对，记录中没有封存历史 PNG 内容。

跨父级、部分相交、多层共同遮挡、文字、自定义网格效果、布局脚本后续写入、压缩与屏幕实际采样均需结合运行画面另查。超过 25 万对同级组合或 2,000 对待查图像时需要缩小范围。每次检查最多采样 800 万个点，结果只供复核，不修改资产或交付状态。

## 检查交付条件和复验回执

`project_check_delivery` 接受 `control_ids`、`page_ids` 中的一项或两项，至少选一个目标。可先在设计项目中检查页面，不需要安装 Unity。它只在内存中检查构建条件，不写入预览、操作记录或工程资源。不同目标分别报告问题。

在一次批量检查中，构建计划和静态试排共用已解析的布局。多个页面使用同一个控件时，只需核对一次该控件的制作输入与构建基线。图像校验失败时，所有受影响的目标都会报告原因。修改资料或修复文件后重新调用，工具会重新读取并核对当前内容。

```json
{"control_ids":["button.primary"],"page_ids":["home","offers"]}
```

- `preview_status` 为 `ready` 时，当前设计或页面的静态排版、图像来源和文字测量已通过。`blocked` 时查看 `preview_issues`。试排使用控件本身的默认内容，带参数的具体用例另用 `project_inspect_control` 和页面场景验证。
- `unity_status` 为 `ready_to_plan` 表示可单独准备该目标的构建计划。`blocked` 时查看 `unity_issues` 中的节点、槽位、文字角色和问题说明。尚未登记的控件会阻止所引用页面的构建，先按 `dependency_control_ids` 确认需要处理的依赖。多个目标的只读检查不会假定另一个目标已经构建。
- `external_reference` 表示外部预制体的文件和登记关系通过核对，预览仍须逐项检查。`registered_only` 表示已登记文件但没有制作定义，只可核对登记信息。两者都不通过生成器改写。
- 如需核实此前的工程复验，传入一个或多个成功执行 `verify` 时返回的请求 ID 组成的 `verify_request_ids`。只在当前构建目标、资源、绑定、相关文件摘要与已核对回执一致时，结果才包含 `matched_verify_request_ids`。无效或不匹配的请求列入 `verification_issues`。未指定时不搜索历史回执。
- 返回的 `revision` 属于构建资料，`source_revision` 和 `registry_revision` 分别属于项目与控件目录。此次检查的 `unity_execution` 和 `runtime_validation` 都是 `not_performed`。仍应核对 Editor 的实际计划、正式预制体和游戏运行效果。

## 检查目标工程的 Unity CLI 能力

在目标 Unity 6 工程的当前目录和分支操作。工程须启用 Force Text 资源序列化，已具备 Unity Pipeline 的 `script run` 能力及 uGUI、TextMeshPro 和 Newtonsoft JSON。运行构建时 Editor 须处于空闲的编辑模式。先运行 `unity --no-banner command --help` 确认命令选项。支持结果选项与筛选时，可用以下命令核对工程的命令目录。

```powershell
unity --format json --no-banner --non-interactive command --project-path "<Unity 工程绝对路径>" --result-only --query "script run" --detail full
```

SmartUI 通过同一个绝对工程路径发现并调用 Unity Pipeline 注册的 `script run`。工具先从 `command --help` 读取可用选项。`--query` 与 `--detail` 同时可用时只查匹配命令，否则读取完整目录。无论采用哪种格式，都先核对工程路径、命令来源和参数。支持 `--result-only` 时使用该选项并从 `result` 读取回执，否则核对完整响应中的命令和工程，再从 `data.result.result` 读取回执。执行只发起一次，工具按请求 ID、结果路径和状态核验返回值。直接调用时，将带空格的命令名作为一个参数传给 `unity command`。Unity Pipeline 接收插件随附的固定 C# 脚本，在内存中编译，并把请求路径作为 JSON 参数交给固定静态入口。构建使用 Unity 原生 API 导入资源、保存预制体及核对受管属性。构建脚本位于工程 `Assets` 之外，工程依赖由项目维护。必需的命令、程序集或字体材质缺失时，工具明确报错。

## 定义控件

做页面前，可用 `project_search_reusable` 确认控件有无制作定义，再用 `project_inspect_control` 查看默认值、依赖和使用位置，并指定本页参数和尺寸试排。`preview_status` 反映静态试排，`file_status` 反映登记文件检查，Editor 的构建结果需通过实际请求核对。详见[查询可复用的控件与图素](project-tools.md#查询可复用的控件与图素)。

如果页面已经有承担同一用途的分组，用 [`project_extract_control`](project-tools.md#从页面分组提取和替换控件) 从一组实际节点建立公开定义和制作定义，再用 `project_replace_with_control` 替换明确选中的同类分组。这个步骤可在选择 Unity 工程前完成。生成的基础控件只描述页面中已有的内容，需要事件、状态映射或项目绑定时再显式配置。

下例以文字按钮说明各字段。来源数组暂为空，实际引用已有制作资料时填写对应 ID。为共用状态指定图像时，例如 `"states": {"pressed": {"background": "button.pressed"}}`，需要先公开 `kind: "image"` 的 `background` 槽位，并登记 `button.pressed` 图像。

```json
{
  "expected_revision": null,
  "control_id": "button.primary",
  "definition": {
    "name": "主按钮",
    "description": "用于页面的主要操作。",
    "control_type": "button",
    "base_control_id": null,
    "dependencies": [],
    "source_component_ids": [],
    "asset_ids": [],
    "text_style_ids": [],
    "preview_asset_id": null,
    "layout": {
      "min_width": 120,
      "min_height": 48,
      "max_width": null,
      "max_height": 72
    },
    "slots": {
      "label": {
        "kind": "text",
        "component_type": "TextMeshProUGUI",
        "required": true,
        "description": "按钮标题"
      },
      "click": {
        "kind": "event",
        "component_type": "Button",
        "required": true,
        "description": "点击操作"
      }
    },
    "parameters": {
      "caption": {
        "slot_id": "label",
        "property": "text",
        "value_type": "string",
        "required": false,
        "description": "实例文案，省略时继承控件文案"
      }
    },
    "states": {}
  }
}
```

- ID 以字母或数字开头，可包含字母、数字、点、下划线和连字符。同一范围内的 ID 不得重复或仅大小写不同。矩形尺寸使用有限数值，最小值可为零，最大值为正数或 `null`，且有最大值时不得小于最小值。
- `source_component_ids` 引用制作组件，`asset_ids`、`preview_asset_id` 和状态图引用已登记图像，`text_style_ids` 引用项目文字角色。控件和制作组件各自使用独立的 ID。Editor 构建按节点、按钮状态、变体覆盖和实例参数收集实际使用的图像与文字角色。只作目录展示的图像不会单独触发导入。参数说明由公开目录维护，修改说明不影响构建。
- 删除被 Unity 控件引用的文字角色前，先通过控件工具调整 `text_style_ids`。文字规范工具会拒绝删除仍被引用的角色，并指出对应控件。
- `text` 和 `image` 槽位可声明实例参数；一个槽位的同一属性只能由一个参数控制。参数类型为 `string`、`number`、`boolean` 或 `asset_id`。实例须提供所有必需参数，其余按需传入。状态映射只接受公开图像槽位和已登记的资产。
- `content`、`event` 和 `data` 槽位接收业务绑定键。实例须提供必需业务槽位的绑定。`control_type`、`component_type`、参数属性名和绑定键由项目约定，实际 Unity 组件及业务行为仍须工程验证。
- `base_control_id` 指向已登记的基础控件，`dependencies` 指向直接嵌套的其他控件。继承和嵌套关系不得形成循环，变体不能同时嵌套其祖先。变体继承基础控件的依赖、来源引用、槽位、参数和状态映射，可以扩展接口并覆盖状态图。重新声明已有槽位时须保持类别、组件类型和必需条件，重新声明已有参数时须保持目标槽位、属性、值类型和必需条件。变体单独声明自己的尺寸约定。

## 控件制作定义与页面引用

公开目录声明控件的用途、尺寸约定、槽位、参数及依赖。制作定义补充浏览器或 Editor 使用的节点树、默认值和槽位目标。基础控件和已有控件的制作定义使用以下字段。

| 字段 | 含义 |
| --- | --- |
| `kind` | `base` 生成普通 Prefab，`external` 为已有 Prefab 提供预览定义 |
| `width`、`height` | 正整数设计尺寸，须符合公开目录的尺寸范围 |
| `nodes` | 控件根的直接子节点，使用页面节点格式。图像和文字样式须已登记。隐含控件根使用保留 ID `root` |
| `root_layout` | 可选。控件根的内部排列，沿用页面分组的 `layout`，例如行排列、内边距和间距。省略时使用绝对定位，并检查同级节点的内容重叠。有意叠放的节点对用 `allow_overlap` 声明，整个分组需要叠放排列时用 `overlay` |
| `component_id` | 可选。沿用制作组件声明的 `spec.usage`，将使用约定应用到控件根 |
| `unity_adaptation` | 可选。按内部节点的本地 ID 指定锚点、轴心和标注选项。控件根在外部的适配由引用它的实例声明 |
| `allow_overlap` | 可选。沿用页面 `checks.allow_overlap` 的节点对格式，按控件内部 ID 声明允许重叠的同级节点。页面预览会为每个实例单独应用这些规则 |
| `slots` | 每个公开槽位的 `node_id` 和 `component`。文字与图像分别指向对应节点，内容和数据槽位可指向根或分组的 `rect`，事件槽位可指向根的 `button` |
| `button` | 无 Button 时为 `null`。否则填 `target_graphic` 图像节点 ID 和 `states` 状态图映射。目标图像对应一个公开槽位，映射与目录中的状态一致。可使用 `normal`、`highlighted`、`pressed`、`selected`、`disabled`；显式声明的 `normal` 须与目标图像节点的资产相同 |

变体制作定义使用 `kind: "variant"` 和 `overrides`。每个覆盖指定 `node_id`、`property` 和 `value`，支持文字节点的 `text`、`text_style_id` 以及图像节点的 `asset_id`。生成型变体从目录的 `base_control_id` 继承尺寸、节点、槽位、参数及 Button 定义。其公开目录中的 `dependencies` 填空数组，嵌套依赖由基础控件继承。省略的覆盖继续继承，显式指定当前基础值仍保留固定该值的制作意图。制作定义的实例参数支持文字槽位的 `text` 和图像槽位的 `asset_id`。

生成的控件通过实例参数或变体替换图像时，Unity 只会替换 Sprite 引用。原图和替换图的像素宽高、缩放方式、内容区域和切片边距须一致。未指定几何时按全图 `contain` 比较。`project_check_delivery` 的 `sprite_override_geometry` 会列出节点、两张图的 ID 和不同字段。准备构建请求时也会检查这些条件。外部预制体的原图引用由 Editor 核对。

当前 `external` 预览要求目录的 `base_control_id` 为 `null`；它的预览节点不授权修改实际内部对象，因此不能作为生成型变体的基础控件。现有 Prefab Variant 可通过目录工具登记并用于静态交付清单；将它纳入正式页面的只读预览尚需扩展。Unity 导出时，节点 ID 不得使用任意大小写的 `root`，同一预制体内也不得有仅大小写不同的节点 ID。

在页面节点中保存控件 ID、布局字段和显式参数。例如，以下页面实例引用设计尺寸为 320×64 的主按钮。

```json
{
  "id": "start",
  "kind": "control",
  "control_id": "button.primary",
  "x": 160,
  "y": 640,
  "width": 320,
  "height": 64,
  "parameters": {"caption": "开始"}
}
```

生成控件的实例可在公开的最小、最大宽高之间取值，普通页面节点的布局字段同样适用。外部预制体的预览定义无法证明其实际内部锚点，交付时只允许使用设计尺寸。内部节点的标注按实例分开。例如控件定义中 `label` 的适配在页面里显示为 `start/label`。变体继承基础控件的内部布局和适配。浏览器预览验证必需参数、图像和文字样式。业务绑定按页面、实例与槽位单独保存，页面预览只依赖控件制作和显示数据。

浏览器会根据文案重新计算 `width="content"` 的文字宽度。Unity 静态预制体覆盖文字或文字角色后无法自动重排同级节点，所以准备请求时会拒绝对这种文字做上述更改。需要在实例或变体中换文案时，请使用固定宽度或 `fill`。

## 准备、执行与核对构建

先通过 `project_configure_unity_build` 保存配置。以下示例中的 GUID 和路径应替换为工程中现有的 TextMeshPro 字体资源、材质和各自的实际 GUID。每个用于构建的文字角色都需要映射。没有文字输入时可使用空的 `fonts` 对象。 这是整份配置，先读取 `project_unity_build_context`，保留无关的映射和构建目录。首次保存使用空修订号。

```json
{
  "output_root": "Assets/UINew",
  "external_sprites": {
    "surface.action": {
      "path": "Assets/UINew/Sprites/Action.png",
      "guid": "cbdc451aae5d44b6ac57580d6f350c73"
    }
  },
  "fonts": {
    "button-title": {
      "font_asset_path": "Assets/UI/Fonts/Button SDF.asset",
      "font_asset_guid": "e411e53ae7f541659054d09af4469881",
      "material_path": "Assets/UI/Fonts/Button.mat",
      "material_guid": "727569f7ca2546dcbcf12016f1ec5e67"
    }
  }
}
```

### 构建目录和现有 Sprite

`output_root` 是可选的 `Assets` 子目录，默认为 `Assets/SmartUI`。控件预制体、页面预制体和受管 Sprite 分别写入其下的 `Controls/`、`Pages/`、`Sprites/`。在首次构建前确定目录。修改配置不会搬迁旧资源，路径、GUID 和引用需要单独迁移。

同一份 Unity Sprite 选择一种维护方式。

- **SmartUI 管理。** 正式导出到 `<output_root>/Sprites/<asset_id>.png` 时，构建使用同一文件并管理 Sprite 导入设置。其他来源的图像默认生成构建副本。
- **只读复用。** 先把实际原图登记为项目图像，再在 `external_sprites` 按图素 ID 填写已有 PNG 的工程相对路径和 GUID。与引用整个 Prefab 的 `external` 控件分开管理。准备时核对原图摘要及 GUID，执行前核对文件及 `.meta`。Editor 检查现有 Sprite 的 Single、Full Rect、尺寸、100 PPU 和 Border。静态原稿和 Unity 引用必须是同一原图。不会另建 Unity 副本或重设共享导入参数。设置不匹配时，选用正确资产或独立导入，再准备请求。

新控件先保存公开目录和制作定义。引用已有 Prefab 时，先保存 `external` 预览定义并登记真实资源。修改受管控件后先应用控件构建，再准备依赖它的页面。

跨次构建只比较受管 Sprite 的导入属性。项目可调整 Android、iOS 等平台的压缩覆盖设置。准备请求后再修改任何 `.meta` 内容都会使本次请求过期，需重新准备。手工改动 PPU、Border、网格方式等受管属性时仍会报告冲突。只读复用的 Sprite 不会被重新配置。

### 映射有描边或投影的文字

1. 选择现有 TMP 字体资产和同图集的材质。对照原稿核对字号、字形、行高、描边宽度和颜色、投影偏移与模糊。项目已使用的共享材质不要直接改写。设计像素不能直接换算成材质参数。
2. 通过 `project_check_delivery` 查看 `font_effects` 问题中的 `text_style_id` 和 `expected_effects_sha256`。缺少摘要时先补齐文件和映射。实际核对材质后才把本次摘要登记到 `config.fonts[角色].effects_sha256`。样式、字体、材质或 GUID 变化后重新核对，移除效果时清掉旧确认。
3. Editor 核对图集、描边宽度和颜色是否有效、需要的描边关键字和 `UNDERLAY_ON` 等。浏览器与 TMP 使用相同的效果留白，Unity 结合字体度量调整文字行位置。工具只能排除明显不兼容的材质，仍需在目标 Canvas 和实际文案下截图检查文字基线、效果边缘、换行与缺字。

### 构建和接入

在 `project_set_unity_bindings` 中按实例 ID 和公开槽位 ID 提供业务键。例如，为 `start` 实例的 `click` 槽位保存 `{"start":{"click":"menu.start"}}`。准备页面构建时核对必需绑定。业务键用于项目接入记录，事件处理和运行时绑定由项目代码实现。

用 `project_prepare_unity_build` 选择构建对象。每次请求填写 `control_ids` 或 `page_ids`，另一项传空列表。根据目的选择操作，再将返回的 `request_id` 交给 `project_execute_unity_build`。

| `operation` | Editor 执行内容 |
| --- | --- |
| `plan` | 预检并报告新建、更新、复验、保持或冲突 |
| `apply` | 构建和保存需要写入的对象，重新加载并核对真实资源 |
| `verify` | 复验当前资源和引用关系。共用 PNG 首次导出或内容变化后，先运行普通 `apply` 导入当前内容，再执行 `verify` 或使用 `adopt_matching` |

请求中的相对路径字段 `data_root` 固定为 `smart-ui`，`project_file` 为 `smart-ui/project.json`，用于识别资料目录和项目索引。请求、状态与结果保存在 `smart-ui/unity/operations/<request_id>/` 的 `request.json`、`operation.json` 和 `result.json`。Editor 为各目标保存成功基线及未完成写入记录，位置为 `smart-ui/unity/import-state/`。页面的直接摘要覆盖背景颜色、本页排列、显式参数和直接资源属性；继承的控件声明及资源内容变化进入依赖摘要，可触发复验。业务绑定保存在项目资料中。

结果按实例 ID 和槽位 ID 记录嵌套槽位。每条记录包含当前预制体中实例排列容器的 `scope_file_id`，以及槽位来源预制体的 `control_id`、`guid` 和 `file_id`。两个同源实例可共享来源身份，各自在当前预制体中使用不同的实例容器。Editor 保存重开后核对各实例范围内的目标对象，SmartUI 再核对本地容器和已登记的来源。

Unity Editor 构建请求与回执使用 `schema_version=4`，其中每个控件都携带公开的 `layout`。准备前会检查本次使用的页面、控件和 Sprite 是否存在 `.pending` 记录。出现标记时暂停写入并核对原请求。在更换构建工具之前，通过 `project_unity_build_context` 检查 `operations`，对 `running`、`indeterminate` 或 `reconcile_required` 的记录，先用发起执行的工具核对原回执。已执行的请求不得删除或重放。

构建请求只能执行一次。准备后若制作资料、控件目录或构建资料的版本变化，工具复核所选目标、依赖及页面业务绑定。执行前还核对请求中的预期文件状态。执行后按目标路径、直接和依赖摘要、控件登记与实际回执核对，允许本次构建写入目标文件。即使资料版本未变，登记前仍会核对本次引用但未参与写入的预制体文件。无关页面或控件的修改不会阻断执行或登记。执行前发现相关输入已改变时，核对差异并重新准备。执行后发现冲突时，先处理冲突，再核对原请求。失败且已完整恢复的请求只记录执行结果，不更新控件登记。

查询操作列表和检查能否开始构建时读取 `operation.json`。已结束请求的明细缺失不阻断新构建。执行或核对指定请求时必须验证对应的 `request.json`，重新导出构建目录中的 Sprite 时也须检查未完成请求是否使用该图像。

### 预检、回滚与中断恢复

先看整批结果。目标冲突分别列在对应项下，预检中没有冲突的目标仍显示计划动作。执行时若预检不通过，未执行的目标标为 `skipped`。直接声明的文字在导入图片前检查字形和排版。依赖实际嵌套实例或变体的文字还要在组装后检查。字形检查遵循 TextMeshPro 的备用字体查找规则，不向动态图集写入新字符。检查范围仅为制作定义声明的文本节点，业务脚本另加的文字由项目自行验收。

已有实例新增可选参数时，只有旧记录中未声明、当前也未赋值且 Unity 中没有本地覆盖的字段，才会按继承关系补齐基线。必填参数仍须传入，显式赋值或本地覆盖不能按未设置处理。

可捕获的执行错误会触发本批次回滚，范围包括实际写入的 Sprite、Prefab、对应的 `.meta` 和导入基线。核对 `touched_assets`、`restored_assets` 和每项状态。若 `recovery_required=true`，保护 `recovery_path` 下的备份和 `restore.json`，按清单逐项核对文件。Unity 进程被终止时可能来不及回滚，先查看 `.smartui/recovery/unity-<request_id>/`。不要清理尚未核对的备份。

1. `plan` 或 `verify` 超时不会阻止新请求。对于可能写入资源的 `apply`，保留 `request_id`，先调用 `project_reconcile_unity_build` 核对原回执，不要重放。
2. 回执缺失或无法核对时，调用 `project_recover_unity_build(project_root, request_id)` 查看 `has_result` 和 `differences`。它默认不写文件。若有差异，先核对 Prefab、Sprite、各自的 `.meta`、基线及 `.pending`，根据备份恢复或核实实际产物。
3. 仅在确认 Editor 已停止该请求、没有待登记结果且文件与执行前一致时，传入 `confirm_stopped=true`。工具再次检查后将原请求关闭为失败，防止迟到的写入。之后可准备新请求。关闭操作不改 Unity 资源，也不补造回执。

页面实例变宽或变高时，绝对定位的内部子节点按 `unity_adaptation` 中的锚点响应父级尺寸变化。未指定时保持左上角和原宽高。行、列和叠放分组根据剩余空间重新排列。准备 Unity 请求会逐层比对实际图像矩形和文字位置，检查静态锚点能否复现该尺寸下的排版。浏览器按边取整，单边差异允许半个像素。无法复现时按报错的实例路径修正锚点、缩放方式或尺寸。此检查只覆盖所请求的布局，不保证运行中任意尺寸都能重排。

浏览器会先裁出切片区域再缩放。Unity 双线性采样可能在切片交界处读到相邻颜色，线性色彩空间下的半透明混合也可能与浏览器不同。请在目标工程复核固定边、切片交界和透明边缘，以实际渲染判断外观。

Sprite 的源文件须为 PNG，宽高均不能超过 16384 像素。登记的 JPEG 和 WebP 可先用于设计预览，准备工程请求时须提供实际的 PNG。

当前构建以固定参考尺寸生成 uGUI 预制体、Sprite、TextMeshPro 文字和标准 Button，并映射页面声明的锚点与枢轴。文字支持固定字号、填色、行高、字距、水平及垂直对齐、换行和经确认的 TMP 材质效果，溢出策略须为 `error`。无换行符且 `wrap=false` 的单行文字可以保留 `max_lines=1`。多行上限、缩字、裁切和基线排列待后续适配。图像可用 `tint` 调整单个节点的颜色及透明度。删除已受管的染色时恢复白色，未受管的本地颜色有冲突时先核对。图像实例参数和变体换图要求源图与替换图的几何和尺寸一致。已生成预制体支持调整受管属性、页面排列和显式参数。增删节点、改变父级、更换嵌套来源、修改 Button 目标或公开槽位时，需要单独迁移。

准备请求返回所选页面的 `reference_size_checks`，按项目设置报告 `match`、`different` 或 `not_configured`。
交付时按[检查清单](ui-delivery-checklists.md)记录已明确允许的尺寸例外及运行结果。人工修改受管属性后，
回执可包含 `managed_differences`，给出基线、Unity 与当前设计值。显式设置 `adopt_matching=true` 的
`apply` 请求可在对象身份与全部受管属性通过复验后采用当前文件，更新基线。

### 基础分辨率下的尺寸回读

正式页面和 Unity 请求使用同一份布局、控件定义、交付 PNG 和 `geometry`。受管 Sprite 的 PPU（每单位像素数）为 100，切片 Image 的 Pixels Per Unit Multiplier 为 1。Sprite Border 从交付 PNG 的固定边距按左、下、右、上换算。Editor 用布局节点的目标内容框及外扩核对实际 RectTransform，子节点的位置相对各自父级核对。

目标回执的 `canvas_reference_pixels_per_unit` 按层级路径记录所查 Canvas 的参考 PPU。对已加载场景中的实例，Editor 核对图像实际使用的 Canvas，跳过层级中被禁用的 Canvas。宿主 Canvas 和启用的根 CanvasScaler 的参考 PPU 均应为 100。空字典表示本次没有读到宿主，需在实际挂载后复验。CanvasScaler 的屏幕适配和动画缩放仍由项目控制。

回读已保存的变体和页面 Prefab 时，Editor 核对嵌套控件内部节点继承的锚点、枢轴、位置和尺寸，并按制作定义及实例换图参数检查 Image 类型、Sprite 和切片倍率。即使页面没有挂入场景，手工改动嵌套图像的类型或位置也会报告具体对象、来源、期望值和实际值。

对已加载的场景实例，受管切片图像还会按所属 Prefab 检查 Image 类型、倍率和实际显示的 Sprite。Button 声明的 SpriteSwap 状态可以使用对应的状态图。

旧基线缺少 Multiplier 时，工具读取当前受管切片 Image 的实际值。实际值为 1 时可正常复验。需要把该字段写入基线时，使用 `apply` 和 `adopt_matching=true`，所有受管属性和对象身份都须匹配设计。实际值为 2 时，先报告对象、设计要求和读到的倍率，保留现场。根据原设计核查源图的固定边和高光尺寸，按 1× 规格迁移后显式修正对应的 Unity 对象。

生成型变体的根宽高继承基础 Prefab。基础控件改尺寸时，工具先检查变体在受影响轴上的本地覆盖，再回读更新后的实际尺寸。已有的 `m_SizeDelta.x` 或 `.y` 覆盖可能来自 Unity 的默认序列化，也可能是手工设置。即使当前值与旧设计相等，工具也会在写入前报告需要改尺寸的轴。原尺寸仍可正常复验。确认该轴应随基础尺寸变化后，在 Unity 撤销对应覆盖，再执行构建。

`project_compare_unity_screenshot` 只接收正式页面构建 ID。工具核对布局和项目基础分辨率，并读取该页使用的交付 PNG 和字体文件，确认内容摘要与构建记录一致，然后并排显示正式页面和同尺寸的 Unity 截图。普通快照读取仍可用于查看历史构建。其他屏幕尺寸使用对应的场景预览比对。
`project_check_localization` 比对项目适配器按语言提供的源表与生成值，按本次使用的 Key 报告缺项、
值差异和适配器标记的占位。

通用样片在 Unity 6 Editor 中核对受管 Sprite、切片 Image 和嵌套页面的基础分辨率显示。业务实例的持久对象引用、覆盖与恢复继承、点击和目标设备显示按项目验收。

## 登记实际预制体

```json
{
  "expected_revision": "<最新 Unity revision>",
  "control_id": "button.primary",
  "path": "Assets/UI/Prefabs/PrimaryButton.prefab",
  "guid": "8fa741009b9f4836a0cc64ff230cabee",
  "slot_bindings": {
    "label": 11400001,
    "click": 11400002
  }
}
```

将示例中的路径、GUID 和对象标识替换为现有文件中的实际值。`path` 使用 `Assets/` 下正斜杠分隔的工程相对路径。工具读取 UTF-8 Unity 文本序列化的 `.prefab` 及相邻的 `.prefab.meta`，核对文件头、对象声明和正文、`.meta` 中的 GUID、提供的槽位对象 fileID，以及文件摘要。GUID 使用 32 位十六进制字符串，fileID 使用有符号 64 位整数。同一预制体路径或 GUID 只能登记给一个控件。

没有基础控件时，`slot_bindings` 必须覆盖全部公开槽位，包括实例可选的槽位。变体须绑定自己新增的槽位，继承的槽位可以省略。显式绑定继承槽位时，须使用该变体文件中实际存在的对象 fileID。登记和交付清单中的 `slot_sources` 记录每个槽位所属的控件 ID 和对象 fileID。登记中的 `file.slot_bindings` 和清单中的 `prefab.slot_bindings` 只记录当前文件的绑定。基础控件的槽位对象映射变更后，按继承顺序重新核对并登记受影响的变体。

变体和复合控件先登记其基础及直接嵌套控件的预制体。工具用这些预制体的 GUID 核对当前文本中 `PrefabInstance` 对象的 `m_SourcePrefab` 引用集合，并在登记中保存 `source_guids`。该字段由工具推导，无需传参。不支持旧式 `Prefab` 对象记录。核对范围限于对象记录，不验证完整 YAML 语法；实际 Unity 导入、对象的组件类型、嵌套和继承效果、业务行为及视觉结果需要单独验证。

上下文用 `file_status` 区分 `not_registered`、`invalid` 和 `file_checked`，并在 `issue` 中说明问题。文件字节或控件契约变化后，先核对变更，再使用当前 GUID 和槽位对象重新登记。使用位置与控件目录文档一致，包含直接引用此控件的其它控件、正式页面和接入计划。

## 准备页面接入清单

```json
{
  "expected_revision": "<最新 Unity revision>",
  "handoff_id": "main-menu",
  "request": {
    "schema_version": 1,
    "adapter_id": "project-ugui",
    "adapter_version": "1.0.0",
    "pages": [
      {
        "id": "main-menu",
        "name": "主菜单",
        "width": 640,
        "height": 960,
        "instances": [
          {
            "id": "start",
            "control_id": "button.primary",
            "x": 160,
            "y": 640,
            "width": 320,
            "height": 64,
            "parameters": {"caption": "开始"},
            "bindings": {"click": "menu.start"}
          }
        ]
      }
    ]
  }
}
```

矩形在页面左上坐标系内，位置非负，宽高为正，边缘不得超出页面，实例尺寸须满足控件约定。页面 ID 在请求内唯一，实例 ID 在本页内唯一。请求中的适配器标识和版本用于标注接入目标及计算签名，工具此时不执行适配器。清单保留参数和绑定的显式值，省略可选参数表示按控件继承约定处理。

准备时检查实例引用的控件、基础和嵌套依赖均已通过当前文件核对。静态清单包含目录声明的资产和展示图。工具检查这些图像的真实文件及来源是否过期、文字角色对应的字体文件与摘要、来源组件是否按当前输入制作。来源组件必须有成功产物，其计划和风格快照还须与登记的组件、规格及风格摘要一致。风格规则或参考变化可以单独复查外观。绘制输入变化时先调用 `project_draw_component` 核对计划，再根据依赖查询重导受影响的资产。图像、字体、预制体或本次要更新的清单与登记不符时，先核对差异，再恢复文件或通过相应工具更新登记。

清单记录控件和预制体身份、工程相对资源路径、来源摘要、实例和每页签名。`direct_sha256` 对应页面输入、适配器标识与版本、实例直接选择的预制体 GUID。`dependency_sha256` 覆盖当前页引用的控件契约、预制体记录和槽位来源，包含继承和嵌套依赖，以及相关制作资源。用同一 ID 重做清单时，返回的 `page_changes` 标记新增（`new`）、直接输入变化（`inputs_changed`）、仅依赖签名变化（`dependencies_changed`）或无变化（`unchanged`）。清单的 `unity_validation` 为 `not_performed`。
