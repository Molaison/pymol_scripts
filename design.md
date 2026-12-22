# **UI / UX 设计与交互术语**

这部分术语同样具有很高的表达价值。比如，你觉得一个软件「很丑」「很乱」「用起来不顺手」，实际上可能分别对应 **Visual Hierarchy（视觉层级）不清晰、Information Architecture（信息架构）不合理、Interaction Cost（交互成本）过高** 等不同问题。

掌握这些术语后，你就能够向 Agent 提出具体的设计要求，而不是让它反复尝试更换颜色、圆角和组件。

UI 设计可以按照以下几个维度学习：

| 维度                       | 核心问题                |
| ------------------------ | ------------------- |
| Visual Design            | 如何让界面清晰、美观、有秩序？     |
| Information Architecture | 如何组织信息与功能？          |
| Layout Patterns          | 如何安排窗口、面板与工作区域？     |
| Interaction Design       | 用户如何完成操作？           |
| Feedback & State         | 如何让用户理解系统正在发生什么？    |
| Cognitive Ergonomics     | 如何降低记忆、判断和注意力负担？    |
| Design System            | 如何保持整个软件的设计一致性？     |
| Accessibility            | 如何让界面适应不同操作方式与用户需求？ |

下面重点介绍适用于桌面软件、Agent 管理平台、开发工具和科研工作台的术语。★ 表示值得优先掌握。

# **一、Visual Design：视觉设计**

## **01. Visual Hierarchy（视觉层级）★**

**通过字号、字重、颜色、位置、间距等视觉属性，引导用户按照重要程度阅读信息。**

视觉层级决定用户第一眼看到什么、接下来注意什么，以及哪些内容可以暂时忽略。

缺乏视觉层级

Agent #037

Running

GPU workflow

24 tasks

Updated 2 min ago

有明确视觉层级

Agent #037

### **GPU workflow**

Running

24 tasks

Updated 2 min ago

很多 Agent 生成的 UI 看起来很乱，就是因为标题、按钮、状态、数字、边框都在争夺用户的注意力。

相关术语：

| 术语                   | 含义                 |
| -------------------- | ------------------ |
| Visual Weight        | 视觉重量：元素吸引注意力的程度    |
| Salience             | 显著性：元素从背景中突出的程度    |
| Focal Point          | 视觉焦点：界面希望用户首先关注的位置 |
| Contrast             | 对比度：通过视觉差异区分信息     |
| Typography Hierarchy | 通过字号、字重、行高建立文字层级   |

## **02. Gestalt Principles（格式塔原则）★**

描述人如何自然地将视觉元素组织为具有意义的整体。

**Proximity（邻近性）**

距离较近的元素被认为属于同一组。

**Similarity（相似性）**

外观相似的元素被认为具有相同性质。

**Common Region（共同区域）**

同一区域内的元素自然形成分组。

**Continuity（连续性）**

人倾向于沿连续的方向理解视觉信息。

一个很实用的推论：**能用间距建立分组时，不一定需要再添加卡片、边框和背景色。**

## **03. Whitespace / Negative Space（留白）**

留白用于分隔信息、建立层级、提供阅读节奏。

需要注意，留白并非越多越好。对于 IDE、Agent 控制台、科研计算管理软件，过度留白会降低屏幕的有效信息容量。

这就涉及另一个重要概念。

## **04. Information Density（信息密度）★**

单位界面空间内展示的有效信息量。

低密度：适合低频浏览

**Research agent**

Running · Updated recently

**Slurm monitor**

Running · Updated recently

高密度：适合持续监控与操作

| Agent    | State   | Tasks |
| -------- | ------- | ----- |
| Research | Running | 24    |
| Slurm    | Running | 8     |
| Review   | Idle    | 0     |
| Analysis | Waiting | 3     |

对于复杂专业软件，较高的信息密度通常更有价值，前提是信息层级明确，用户能够快速扫描。

相关概念包括 **Compact Mode、Density Settings、Scannability（可扫读性）**。

## **05. Visual Rhythm / Alignment / Spacing System**

| 术语                | 含义                  |
| ----------------- | ------------------- |
| Alignment         | 元素沿共同的基准线排列         |
| Visual Rhythm     | 通过重复的间距、尺寸和排列建立视觉节奏 |
| Spacing Scale     | 使用一套有限的间距值，而不是任意设置  |
| Grid System       | 使用统一网格组织页面结构        |
| Optical Alignment | 根据视觉感受进行对齐，而不只是几何对齐 |

这些概念非常适合用来修复 Agent 生成的 UI 中间距杂乱、元素不对齐、视觉比例不一致的问题。

# **二、Information Architecture：信息架构**

信息架构决定了用户应该去哪里寻找信息、怎样理解信息之间的关系，以及如何在不同功能之间切换。

## **06. Mental Model（心智模型）★**

用户对系统如何组织、如何运行形成的内部理解。

例如，在 Agent 管理系统中，用户可能天然认为：

```
Workspace
 └─ Project
     └─ Session
         ├─ Agent
         ├─ Execution
         └─ Artifacts
```

如果界面实际按照内部数据库、通信协议和进程类型组织功能，用户就需要不断理解实现细节，才能完成日常操作。

**好的信息架构应该尽可能符合用户的心智模型，而不是直接映射代码架构。**

## **07. Information Scent（信息气味）**

用户通过名称、图标、说明等线索，判断某个入口是否包含自己想要的信息。

例如，要查看 Agent 执行失败的原因：

| 较弱的信息线索   | 较强的信息线索               |
| --------- | --------------------- |
| Activity  | Execution history     |
| Details   | Failure details       |
| Advanced  | Runtime configuration |
| Resources | GPU allocation        |

信息气味不足会导致用户频繁打开页面、返回、再打开其他页面。

## **08. Wayfinding（寻路）**

用户能否知道自己当前在哪里、从哪里进入这里，以及接下来可以去哪里。

常见实现包括 Breadcrumb（面包屑导航）、当前选中状态、页面标题、导航历史等。

Projects

Astrolabe

Sessions

Runtime refactor

### **Runtime refactor**

Session #128 · Running

## **09. Progressive Disclosure（渐进式披露）★**

默认展示最重要的信息，将次要信息和高级功能放在需要时可以展开的位置。

例如：

- 任务列表展示名称、状态、进度。
- 选中任务后展示执行环境、配置和最近日志。
- 展开高级详情后展示完整参数、事件历史和原始输出。

渐进式披露的目标不是隐藏信息，而是控制用户在不同阶段需要处理的信息量。

## **10. Navigation Depth / Information Breadth**

- **Navigation Depth**：找到某项功能需要经过多少层导航。
- **Information Breadth**：同一层级包含多少个选项。

层级太深需要不断跳转；层级太宽又会造成选择困难。高频功能应该具有较浅的访问路径。

# **三、Layout Patterns：界面布局模式**

这部分术语尤其适合直接用于要求 Agent 修改桌面软件布局。

**Sidebar Navigation**

侧边栏负责全局导航，主体区域承载当前功能。

**List-detail**

左侧选择对象，右侧显示详情，无需离开列表。

**Three-pane Layout**

导航、主要工作区、辅助详情同时存在。

**Split View**

可同时查看多个工作区域，通常支持调整分隔线。

**Tabbed Workspace**

通过标签页保存并切换多个任务或文档。

**Dashboard Grid**

通过多个信息模块提供全局概况。

这些是常见的布局模式，可以在 Windows Fluent Design、Material Design 等设计体系中找到相应实现。

[image](https://www.google.com/s2/favicons?domain=https://learn.microsoft.com\&sz=32)

Microsoft Learn+1



## **11. Dockable Panels（可停靠面板）★**

面板可以调整位置、大小、停靠区域，也可能支持浮动、隐藏或合并成标签页。

IDE 经常使用这种模式，例如 Terminal、Explorer、Problems、Output 面板。

对于你使用的 3440×1440 超宽屏，Dockable Panels、Resizable Split View 比固定宽度的居中网页布局更能利用可用空间。

## **12. Contextual Inspector（上下文检查器）★**

根据用户当前选中的对象，展示相关属性、状态和操作。

例如，选择某个 Agent 后，右侧 Inspector 自动显示：

- 当前任务、运行环境和模型。
- 状态、耗时和资源消耗。
- Stop、Resume、Retry 等适用操作。

这比为每个对象打开一个全新的详情页面更适合需要持续观察多个任务的工作台。

## **13. Overview + Detail / Focus + Context**

这两个模式特别适合复杂系统。

| 模式                | 核心机制                 |
| ----------------- | -------------------- |
| Overview + Detail | 同时提供系统全局概况与选定对象的详细信息 |
| Focus + Context   | 突出当前关注对象，同时保留足够的周围信息 |

例如查看某个失败的 Slurm 任务时，仍然可以看见其他任务的状态、所属批次和集群整体情况，而不必在不同页面来回跳转。

## **14. Responsive / Adaptive / Fluid Layout**

| 术语                  | 含义             |
| ------------------- | -------------- |
| Responsive Layout   | 布局随可用屏幕尺寸调整    |
| Adaptive Layout     | 根据不同尺寸采用不同布局结构 |
| Fluid Layout        | 元素尺寸随容器连续伸缩    |
| Breakpoint          | 触发布局改变的尺寸阈值    |
| Min/Max Constraints | 限制元素最小、最大尺寸    |
| Overflow            | 内容超过容器尺寸时的处理机制 |
| Sticky Header       | 滚动时仍然保留可见的标题栏  |

对于桌面工具，尤其需要避免在大屏幕上单纯放大所有元素。更合理的适配方式往往是展示更多列、并排面板或更长的列表。

# **四、Interaction Design：交互设计**

## **15. Affordance / Signifier（可供性与示意线索）★**

Affordance 描述对象能够支持什么操作；Signifier 是帮助用户发现这些操作的视觉线索。

例如一个面板可以改变宽度，这是 Affordance；面板分隔线上的拖拽手柄，则是 Signifier。

分隔线的拖拽手柄提示用户这里可以调整面板宽度。

很多 UI 的问题不是缺乏功能，而是缺乏足够明确的 Signifier，导致用户根本不知道功能存在。

## **16. Direct Manipulation（直接操作）★**

用户直接操作屏幕上的对象，并立即获得相应反馈。

例如：

| 间接操作          | 直接操作                |
| ------------- | ------------------- |
| 在设置中输入侧边栏宽度   | 拖动侧边栏边界             |
| 打开配置页面修改任务优先级 | 在任务列表中直接调整优先级       |
| 输入标签页的新位置     | 拖动标签页重新排序           |
| 打开表单修改任务名称    | Inline Editing，原位编辑 |

Direct Manipulation 可以减少用户在操作意图与具体实现步骤之间进行转换的成本。

## **17. Interaction Cost / Friction（交互成本与摩擦）★**

用户完成操作所需的全部努力，包括鼠标移动、点击、页面跳转、等待、记忆和判断。

例如，收到 Agent 的执行完成通知后，用户需要：

1. 打开 Agent 管理软件。
2. 找到所属服务器。
3. 找到对应 Project。
4. 找到 Session。
5. 切换到终端。

更好的方案是通过 **Deep Link（深层链接）**，直接打开通知对应的 Session 或 tmux 窗口。

这正是你之前希望实现的 Agent 通知跳转功能所要解决的问题。

## **18. Command Surface（命令界面）**

用户可以通过哪些界面元素执行操作。

Command Bar / Toolbar · 常用操作

New

Context Menu · 针对选中对象的操作

&#x20;Open terminal

&#x20;Restart session

&#x20;Copy session ID

Delete session

Command Palette · 搜索式命令入口

Switch session

Esc

Switch to active session

↵

Switch to previous session

Switch workspace

| 术语              | 适用场景          |
| --------------- | ------------- |
| Toolbar         | 持续可见的常用操作     |
| Context Menu    | 针对当前对象的相关操作   |
| Command Palette | 大量命令的快速搜索与调用  |
| Overflow Menu   | 收纳低频、次要操作     |
| Inline Action   | 在列表行或对象旁直接操作  |
| Batch Action    | 对多个选中对象执行相同操作 |

对于专业软件，我尤其推荐 **Command Palette + Context Menu + Inline Action**，分别满足全局快速调用、对象操作和高频操作需求。

## **19. Modal vs. Modeless Interaction（模态与非模态交互）★**

Modal 指当前交互会阻止用户操作其他区域，直到该交互被关闭或处理。

Modeless 则允许用户在保持当前面板打开的同时，继续进行其他操作。

**Modal Dialog**

必须处理当前对话框，才能继续其他操作。

**Modeless Panel**

查看详情时，其他工作区域仍可以操作。

对于 Agent 管理平台，频繁使用 Modal 会严重打断工作流。只有确实需要用户先处理的决策，才适合阻断整个界面。

## **20. Selection Model / Focus Management**

**Selection** 是当前选中的对象；**Focus** 是键盘输入或下一步交互作用的位置。

例如，一个任务已经被选中，但键盘焦点仍然可以位于搜索框中。

二者混淆会造成非常糟糕的交互体验：用户本来想删除输入框中的文字，结果删除了选中的任务。

其他相关术语：

| 术语                   | 含义             |
| -------------------- | -------------- |
| Multi-selection      | 同时选中多个对象       |
| Range Selection      | 选中一个连续范围       |
| Focus Restoration    | 关闭临时界面后恢复原来的焦点 |
| Tab Order            | 按 Tab 时焦点移动的顺序 |
| Keyboard Trap        | 键盘焦点进入后无法正常退出  |
| Keyboard Accelerator | 用快捷键加速高频操作     |

W3C 的 ARIA 设计实践明确要求区分焦点与选择状态，并维护可预测的键盘操作行为。

[image](https://www.google.com/s2/favicons?domain=https://www.w3.org\&sz=32)

W3C



# **五、Feedback & State：反馈与状态**

## **21. Visibility of System Status（系统状态可见性）★**

用户应该能够了解系统当前正在做什么、之前的操作是否生效，以及是否需要自己介入。

对于 Agent UI，最忌讳的就是一个无限旋转的 Spinner，用户完全不知道 Agent 是在执行命令、等待模型响应、等待权限，还是已经卡死。

**Runtime refactor**

Running

当前阶段：Running integration tests

14 / 20 tests

Elapsed 2m 31s

Last activity

3 seconds ago

Worker

gamma / worker-2

这种状态呈现比单纯展示 Running 更具有信息价值。进度无法可靠计算时，应使用当前阶段和最近活动时间，而不是虚构百分比。

## **22. UI State Taxonomy（界面状态分类）**

一个组件或页面不能只设计正常状态，还需要考虑其他真实状态。

**Loading State**

数据正在获取

**Empty State**

目前没有可显示的任务

**No Results State**

数据存在，但不符合当前筛选条件

**Error State**

加载失败，提供原因和恢复入口

**Stale State**

正在显示旧数据，尚未成功刷新

**Offline State**

远程服务器连接已断开

**Success State**

操作已完成并得到确认

这些状态对于 SSH 远程管理软件尤其重要。

例如，服务器断开连接时，可以继续展示最近一次获得的任务列表，但应明确标记为 Stale，而不是将所有任务显示为停止运行。

## **23. Microinteraction（微交互）**

围绕一个具体操作发生的小范围交互反馈。

例如：

- 点击复制按钮后显示 Copied。
- 拖动分隔线时改变光标。
- 保存配置后显示保存状态。
- 切换任务时立即更新选中状态。

微交互的主要价值在于确认用户的操作已经被系统识别，而不是增加无意义的动画。

[image](https://www.google.com/s2/favicons?domain=https://www.nngroup.com\&sz=32)

NN/G



## **24. Optimistic UI（乐观式界面更新）**

在服务端确认操作成功之前，先按照预期结果更新界面；如果失败，则恢复之前的状态或显示冲突。

适合点赞、可撤销的标签修改、列表排序等低风险操作。

对于提交 GPU 任务、终止 Agent 等重要操作，则更适合展示明确的 Pending 状态，等待服务端确认。

例如：

```
Running → Cancel requested → Cancelled
```

而不是点击 Cancel 后，立即假装任务已经停止。

## **25. Perceived Performance（感知性能）★**

用户主观感受到的响应速度。

实际执行时间相同的两个系统，可能因为反馈机制不同，给用户完全不同的速度感受。

| 模式                     | 作用               |
| ---------------------- | ---------------- |
| Skeleton Screen        | 在数据加载前展示页面结构     |
| Incremental Rendering  | 数据逐步到达时逐步展示      |
| Non-blocking UI        | 后台操作不阻止其他界面交互    |
| Stale-while-revalidate | 暂时使用已有数据，同时在后台刷新 |
| Immediate Feedback     | 用户操作后立即提供已收到的反馈  |

感知性能不能代替真实性能优化，但可以减少无反馈等待造成的困惑。

# **六、Cognitive Ergonomics：认知工效学**

这一部分我认为对你的实际使用体验特别重要。软件即使响应速度很快，如果不断要求用户寻找、记忆、判断和切换上下文，仍然会令人疲惫。

## **26. Recognition Rather Than Recall（识别优于回忆）★**

让用户通过识别界面上的信息完成操作，而不是依靠记忆。

例如：

| 依赖回忆              | 依赖识别          |
| ----------------- | ------------- |
| 手动输入历史 Session ID | 从最近会话中选择      |
| 记住某个实验的完整名称       | 搜索并显示匹配实验及其说明 |
| 记住不同集群的 GPU 类型    | 在集群选择器中直接展示资源 |
| 记住上次工作做到哪里        | 展示最近任务及未完成事项  |

这是 Nielsen 十项可用性原则之一。

[image](https://www.google.com/s2/favicons?domain=https://www.nngroup.com\&sz=32)

NN/G



## **27. Context Switching Cost（上下文切换成本）★**

用户从一个任务切换到另一个任务时，需要重新建立工作环境、注意力和任务理解。

减少切换成本的设计包括：

| 术语                   | 用途               |
| -------------------- | ---------------- |
| Session Restoration  | 恢复上次工作会话         |
| State Preservation   | 切换页面时保留原有状态      |
| Persistent Workspace | 保存工作区布局、打开的文档和任务 |
| Quick Switcher       | 快速切换最近使用的对象      |
| Pinned Items         | 固定高频项目、会话或文档     |
| Recent Items         | 保留最近访问记录         |
| Deep Linking         | 直接进入特定任务和对象      |

你之前遇到的「重新回到一个项目，却忘记了之前做到哪里」的问题，也可以通过这些交互机制部分解决。

## **28. Attention Management / Interruption Management（注意力与打断管理）★**

不是所有事件都值得立即通知用户。

一个 Agent 管理系统应该按照事件的重要性和是否需要人介入，决定如何呈现。

| 事件        | 推荐呈现方式          |
| --------- | --------------- |
| 普通工具调用结束  | Activity Log    |
| 后台任务顺利完成  | 非阻塞通知           |
| 多个任务持续运行  | 状态栏或任务列表        |
| 需要用户提供输入  | Attention Queue |
| 关键任务失败    | 持久可见的异常状态       |
| 高风险操作等待审批 | 明确的审批入口         |

相关术语还包括 **Notification Fatigue（通知疲劳）、Alert Fatigue（告警疲劳）、Notification Batching（通知合并）**。

其中 Attention Queue 是一种适合 Agent 管理系统的描述性设计模式：将需要人介入的事项汇聚到一个入口，而不是让用户逐个检查所有 Agent。

## **29. User Control and Freedom（用户控制与自由）★**

用户应该能够中止、撤销、修改或退出不符合预期的操作。

几个重要的实现模式：

- **Undo / Redo**：撤销与重做。
- **Reversibility**：操作具有可恢复性。
- **Escape Hatch**：可以退出当前自动化流程，使用手动控制。
- **Non-destructive Editing**：修改过程中保留原始内容。
- **Human Override**：用户可以覆盖系统的自动决策。

如果操作可以低成本撤销，通常比每次操作都弹出确认窗口更流畅。不可逆、高影响范围的操作则需要明确的预防机制。

## **30. 经典 HCI 定律**

| 定律                 | 核心思想                  | 设计启示          |
| ------------------ | --------------------- | ------------- |
| **Fitts's Law**    | 目标越远、越小，指向它通常越耗时      | 高频按钮应容易到达和点击  |
| **Hick–Hyman Law** | 在一定条件下，选择复杂度增加会延长决策时间 | 对选项分类，减少无意义选择 |
| **Jakob's Law**    | 用户会将其他软件中形成的预期迁移到当前软件 | 遵循成熟交互惯例      |
| **Steering Law**   | 沿狭窄路径移动指针通常需要更多时间     | 避免难以操作的多层悬浮菜单 |

这些规律用于辅助判断，而不是机械地推导按钮数量、菜单深度或布局尺寸。

# **七、Design System：设计系统**

很多 Agent 编写的 UI 在初期看起来还行，但随着功能不断增加，按钮、卡片、文字、颜色和布局就会逐渐失去一致性。

Design System 可以从根本上减少这种问题。

## **31. Design Token（设计令牌）★**

将可复用的设计决策表示为有明确名称的变量。

Primitive Tokens · 原始设计值

Gray 100

Gray 500

Gray 800

Gray 900

Semantic Tokens · 按用途命名

surface.background

\#18181b

surface.panel

\#27272a

text.primary

\#f5f5f5

text.muted

\#a1a1aa

status.error

\#c36760

相比让 Agent 在每个组件中直接写颜色值，Semantic Token 能够使它根据用途选择颜色，也方便统一管理深色和浅色主题。

## **32. Component Variants / Component States**

组件变体描述同一个组件的不同用途；组件状态描述它在不同交互阶段的表现。

Variants · 操作用途

Primary

Secondary

Ghost

Destructive

States · 交互状态

Default

Hover

Pressed

Focused

Disabled

Loading

关联术语：

| 术语                        | 含义                |
| ------------------------- | ----------------- |
| Component Library         | 可复用的 UI 组件库       |
| Pattern Library           | 可复用的交互与布局方案       |
| Style Guide               | 颜色、字体、间距等设计规范     |
| Theming                   | 根据主题统一改变视觉表现      |
| Component Composition     | 将基础组件组合成复杂功能      |
| Visual Regression Testing | 检测修改代码后出现的非预期视觉变化 |
| Design Drift              | 不同页面逐渐偏离共同设计规范    |

对于已有成熟 UI 组件库的项目，通常应该优先复用组件及其设计规则，而不是重新建立一套 Design System。

# **八、Agent 专业工作台的特有交互**

除了传统 UI / UX，Agent 软件还需要处理自主执行、不确定性、长时间任务以及人工干预等问题。

微软在 CHI 2019 提出的 Human-AI Interaction Guidelines 中，强调了 AI 能力说明、便捷纠错、适时打断、全局控制及可解释性。

[image](https://www.google.com/s2/favicons?domain=https://www.microsoft.com\&sz=32)

Microsoft Research



我认为以下概念尤其值得关注：

| 术语                               | 在 Agent UI 中的具体应用              |
| -------------------------------- | ------------------------------ |
| **Mixed-initiative Interaction** | 人与 Agent 都能主动推进任务，必要时将控制权交还给对方 |
| **Human-on-the-loop**            | Agent 自主运行，人主要负责监督和必要干预        |
| **Human-in-the-loop**            | 在特定执行节点要求人工参与                  |
| **Adjustable Autonomy**          | 根据任务风险调整 Agent 的自主权限           |
| **Situation Awareness**          | 用户能够理解当前发生了什么、为什么发生、接下来可能发生什么  |
| **Execution Trace**              | 查看工具调用、操作结果和执行历史               |
| **Audit Trail**                  | 记录重要操作及其责任主体                   |
| **Intervention Point**           | 用户能够暂停、修改或接管执行的位置              |
| **Trust Calibration**            | 让用户对 Agent 能力和可靠性形成适当预期        |
| **Exception-based Management**   | 正常任务自主运行，用户集中处理异常事项            |

其中 Exception-based Management 特别适合你的多 Agent 管理需求：用户的注意力应该优先分配给真正需要决策的事情，而非持续检查每个 Worker 是否正常运行。

# **九、值得主动规避的 UI 反模式**

| 反模式                     | 具体表现               |
| ----------------------- | ------------------ |
| Visual Clutter          | 过多边框、图标、色彩和装饰      |
| Flat Hierarchy          | 所有信息具有相同视觉权重       |
| Card Proliferation      | 无必要地将所有内容放进独立卡片    |
| Excessive Whitespace    | 大量留白挤占实际工作区域       |
| Mystery Meat Navigation | 仅凭含义不明的图标进行导航      |
| Modal Overuse           | 频繁通过弹窗阻断工作         |
| Navigation Thrashing    | 为完成任务反复切换页面        |
| Mode Error              | 用户误以为系统处于另一种操作模式   |
| False Affordance        | 看起来可以点击或拖动，实际却不支持  |
| Confirmation Fatigue    | 频繁确认导致用户习惯性忽略风险    |
| Layout Shift            | 内容加载或状态更新时导致界面突然移动 |
| Scroll Hijacking        | 软件擅自控制用户的滚动位置      |
| Focus Stealing          | 后台更新或弹窗抢占当前键盘焦点    |
| State Loss              | 切换页面后丢失筛选、选择或工作进度  |
| Notification Overload   | 大量低价值通知争夺注意力       |

其中一些是通用 HCI 概念，另一些属于常见的描述性反模式名称，并不是统一标准中的正式术语。

# **十、你可以怎样使用这些术语？**

最实际的学习方式，就是尝试将自己对 UI 的主观感受转换成准确的工程需求。

| 原来的表达           | 更专业、可执行的表达                                                        |
| --------------- | ----------------------------------------------------------------- |
| 这个 UI 太丑了       | Establish a clear visual hierarchy and consistent spacing.        |
| 卡片实在太多          | Reduce visual clutter and card proliferation.                     |
| 一屏显示的东西太少       | Increase information density and use compact layouts.             |
| 我老是要切换页面        | Use a list-detail layout with a contextual inspector.             |
| 这个按钮怎么都找不到      | Improve discoverability and information scent.                    |
| 不要老是弹窗          | Prefer modeless interactions and non-blocking feedback.           |
| 我不知道 Agent 在干什么 | Improve visibility of system status and execution trace.          |
| 每次回来都不知道上次做到哪里  | Implement session restoration and state preservation.             |
| 不要老是提醒我没用的东西    | Apply exception-based management and notification prioritization. |
| 每个页面风格都不一样      | Reuse semantic tokens and component variants.                     |

## **推荐优先深入学习**

Information Density & Visual Hierarchy如何设计高信息密度、低认知负担的专业 UIInformation Architecture & Mental Model如何合理组织复杂软件的功能与对象Interaction Cost如何降低操作步骤、等待与注意力切换成本List-detail & Contextual Inspector如何设计 Agent、任务和科研计算管理工作台Attention Management如何管理大量 Agent 的事件、通知与人工干预Design Tokens & Design System如何避免 Agent 持续修改 UI 后产生设计混乱UI State Management如何保证异步界面的状态准确、一致且可恢复Mixed-initiative Interaction如何设计人与自主 Agent 之间的控制权交互

## **值得收藏的设计资料**

| 资源                                                                                          | 重点学习内容               |
| ------------------------------------------------------------------------------------------- | -------------------- |
| [Nielsen Norman Group](https://www.nngroup.com/articles/?utm_source=chatgpt.com)            | HCI、认知心理学、可用性研究      |
| [Fluent Design](https://learn.microsoft.com/windows/apps/design/?utm_source=chatgpt.com)    | Windows 桌面软件设计       |
| [Carbon Design System](https://carbondesignsystem.com/?utm_source=chatgpt.com)              | 高信息密度的企业级软件与数据表格     |
| [Material Design](https://m3.material.io/?utm_source=chatgpt.com)                           | 组件、布局、交互状态           |
| [Microsoft HAX Toolkit](https://www.microsoft.com/en-us/haxtoolkit/?utm_source=chatgpt.com) | Human-AI Interaction |
| [W3C ARIA Patterns](https://www.w3.org/WAI/ARIA/apg/patterns/?utm_source=chatgpt.com)       | 键盘交互、焦点管理与可访问性       |

以上概念是针对专业工作台筛选的，并非对 ORCA 当前 UI 的实际审计。

如果是为了改善 ORCA 这一类软件，我会优先研究 **Information Density、Contextual Inspector、Dockable Panels、State Preservation、Attention Management**。这五个方向对专业工具的长期使用体验，通常比单纯调整配色、圆角和阴影更有价值。

