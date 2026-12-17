# 创建 PyMOL review bundle

把下面整段提示词交给了解本次运行的 agent，替换开头的输入。它覆盖结构、评分、固定参考、审阅命令和可选筛选组；这是本项目生成 review bundle 的统一入口。

## 复制提示词

````text
请把已有运行产物整理为可在 PyMOL Structure Annotator 中打开的 review bundle，并实际写出文件。

输入：
- 运行目录：<真实路径，可列出多个>
- bundle 目标目录：<真实路径>
- 候选范围和关注指标：<此前已确认的范围、指标与方向；未知处注明>
- 固定参考及链对应：<参考路径、用途、候选/参考链；不需要则写无>
- 查看方式：<保持共同坐标系 / 明确要求对齐；默认不移动坐标>

先读取本次运行的已有说明、结构清单和 raw 评分，确认候选粒度、ID 与评分来源。不要凭文件排序、相似文件名或行号猜配对。若缺失信息会改变候选范围、结构对应或科学解释，提出具体缺口；仍可先完成已明确的部分。

1. 结构与评分
- 将指定范围内的候选结构 hardlink 到 structures/；需要的参考放在 references/。名称用稳定候选 ID，避免同名覆盖。hardlink 失败时报告路径和原因，不静默改用复制。硬链接共享内容，后续不得原地修改链接文件。
- 只汇总已有 raw 分数，不重新计算结构评分，不把可视化对齐后的结构覆盖源文件。保留 raw 字段名、数值精度、单位和缺失值；缺失留空，不填 0。多模型、多轮设计或多个预测对应同一设计时，明确一行代表什么；需要拆行就用包含模型/轮次的唯一 ID，不静默取第一条或“最好”的一条。
- 写 sum_scores.csv：每个候选一行，至少包含 id（唯一非空）、structure_path（相对 CSV）、absolute_path、label 和已确认的重要评分列。保留 run_id、原始候选标识和 raw 记录定位等必要溯源字段；这些可留在表中，不必全放进界面。
- 检查并报告：纳入候选数、缺失结构、缺失评分、重复 ID、未匹配 raw 记录与排除原因。结构存在但缺分的候选仍保留，除非已约定排除；无法匹配的记录不要伪造对应关系。
- label 仅稀疏标记典型模式、异常或有解释价值的代表性结构，覆盖多种模式，不只选最好/最差，也不代替人工质量标签。

2. review.json
与 CSV 同级生成配置。基础模板如下；score1–score4 仅表示实际评分列，必须替换：
```json
{
  "path_column": "structure_path",
  "id_column": "id",
  "display_columns": ["score1", "score2", "score3", "score4"],
  "label_column": "label",
  "step_cmd": "hide everything, {object}\nshow cartoon, {object}\norient {object}\nzoom {object}"
}
```
- display_columns 优先选人工最需要的 4–6 项，按重要性排序；真实指标不足四项时如实列出，不补造字段。
- 生成时设置 id_column 指向唯一、非空、跨重排稳定的原表列。已有 CSV 可在 Import options 中选择 Row ID column。保留前导零，人工标签和显示名称都可能重复。
- step_cmd 是整批共用模板。保留字面量 {object}/{selection}/{candidate}，它们都指当前候选；不写死 sa_* 临时对象名，不逐候选生成命令。
- 保持共同坐标系审阅时，去掉 orient/zoom/center 和 align/super，只设置显示、颜色及对象级透明度。相机保持不动需要候选本来就在可比坐标系中；不要因此偷偷对齐。
- 界面查看先确认真实链名；把命令限制在当前候选的蛋白链和指定参考。5 Å 邻域可用于显示接触区域，不能当成结合或成功的评分结论。不要创建无必要的命名 selection。

3. 固定参考和多对象步骤（仅有明确输入时）
参考路径写入 CSV 的 reference_path 列；同一参考可在多行复用。使用通用 steps，按“加载参考 → 加载候选 → 显示/对齐命令”的实际顺序配置。示例仅做叠合查看，要求已有共同坐标系：
```json
{
  "path_column": "structure_path",
  "id_column": "id",
  "display_columns": ["score1", "score2", "score3", "score4"],
  "label_column": "label",
  "steps": [
    {"type": "object", "name": "reference", "path_column": "reference_path", "fixed": true,
     "on_load_cmd": "show cartoon, {reference}\ncolor gray70, {reference}"},
    {"type": "object", "name": "candidate"},
    {"type": "commands"}
  ],
  "step_cmd": "hide everything, {candidate}\nshow cartoon, {candidate}\ncolor cyan, {candidate}"
}
```
- candidate 恰好一次，使用 path_column 指定的主结构列，不能 fixed。辅助对象名唯一，以字母开头，只用字母、数字、下划线；不可占用模板保留名。
- fixed 按对象角色和路径复用，不表示插件会阻止用户命令移动它。命令只能引用当前或此前已加载的对象；辅助路径为空会跳过加载，需要引用它的候选必须有有效路径。
- on_load_cmd 仅在对象加载或定义变化时运行。每候选都需执行的命令放在 commands 项或 step_cmd。{"type":"commands"} 省略 commands 字段才调用 step_cmd；显式空字符串不会调用它。显式 steps 不会额外自动执行一次 step_cmd。
- 仅在要求对齐且链对应已确认时，加命令对齐 candidate 到 reference；固定参考不动。复合物优先限定对应链的 Cα，避免把整复合物链错误配对。说明移动的是会话中的候选；源结构与 raw 分数不变。没有链对应依据就保留叠合显示并说明限制。
- 旧 reference_column 默认不自动对齐；若确需按行参考对齐，在 Table options 开启 **Auto-align to row reference**。不生成插件不支持的 preset 名称字段；需要的实际命令写进 step_cmd/steps。

4. 筛选组（有数据依据时才增加）
- 可选 filter_presets 数组，每组包含唯一 name、expression，可选 sort_column、sort_descending（布尔值）。根据实际数据覆盖优先审阅、指标不一致、缺失/异常或代表性模式，通常 3–6 组；不要为凑数量造组。
- 表达式只用实际 CSV 列、常量、比较、and/or/not、括号、contains(列, "文字")、startswith(列, "文字")、endswith(列, "文字")、is None / is not None；特殊列名用反引号。文本匹配忽略大小写。禁止 Python、in、算术、分位数函数或引用其他组名。例：label is not None；score1 is None（须替换真实列名）。
- 阈值先用已约定或有来源的判据。若以已有分数分布分层，先求出具体阈值再写入表达式，并注明这是探索性分层，不是通过标准；不重新运行结构评分。
- 允许重叠。用实际 CSV 计算每组命中数、组间重叠和未覆盖数，注明有意保留的空组。不拆分/复制每组结构，不自动填写人工标签。除非明确指定默认子集，打开时保留全集，不设置 filter_text 隐藏候选。

5. 保留人工工作
- 已有 review.override.json、.pymolplugins/ 标注和状态、人工导出文件均保留。重新生成不能覆盖这些文件，不能重排身份映射或随意更换稳定 ID/结构路径。
- override 按字段覆盖 review.json；steps、filter_presets 等数组整体替代，不逐项合并，[] 表示清空。若旧 override 遮住新默认值，明确列出受影响字段，由用户决定如何合并。
- 目标目录已有 bundle 时先比较变更；只更新本任务拥有的生成文件，未知来源的文件不得覆盖。

6. 验收与交付
- 从仓库根目录运行 python -m pymolplugins.annotation.review_check "<bundle 目录>"，记录退出码及 JSON 的 rows、paths_checked、errors、warnings 和 issues。缺少稳定 ID 时先确认身份列再导出标签。
- 用完整 CSV 检查所有结构/参考路径、ID 唯一性、结构/raw 配对和列名；检查 JSON、steps 顺序、命令占位符及筛选表达式。可用插件的 validate_review_config/validate_review_columns 与 compile_filter 做合同检查。
- 有真实 PyMOL 时，在隔离会话验证打开、至少两条候选切换、固定参考复用与坐标不动、命令作用范围、人工修改保存后重开。可能干扰当前桌面的 GUI 操作在独立隐藏桌面进行，先验证真实渲染可取证，不切换用户输入桌面。
- 未运行的项目如实写“未验证”；解析成功不等于真实 PyMOL 验收通过，不声称候选有实验活性。
- 最终只保留必要的 structures/、可选 references/、sum_scores.csv、review.json、简洁 README.md 和必要溯源/验收证据。README 写清来源、候选粒度与数量、指标方向、参考/链对应、命令是否移动候选、分组依据与数量、异常和实际验收范围，以及可复制的打开方式。返回 bundle 路径与尚未解决的缺口。
````

## 无界面校验与导出

从仓库根目录运行以下命令。三个入口共用同一检查器，校验过程只读本地文件，模板命令仅检查语法和占位符。

```sh
python -m pymolplugins.annotation.review_check "D:/review"
python -m pymolplugins.annotation.review_check "D:/review/review.json"
python -m pymolplugins.annotation.review_check "D:/review/sum_scores.csv" --path-column structure_path --id-column id
```

目录和配置入口优先使用 `mode: "bundle"` 声明的同目录 `scores_file`，默认 `sum_scores.csv`。普通配置缺少默认表时，按路径列查找唯一匹配表。多表有歧义时传具体表路径。显式列参数仅对本次校验生效。

[review.json 的 JSON Schema](review.schema.json) 使用 Draft 2020-12，供编辑器和生成工具校验字段、类型及步骤结构。CLI 通过插件自身的规则检查配置、相邻 override、真实表头、行 ID、文件、步骤和筛选条件。正常完成时标准输出为 JSON。退出码 0 表示 `status=passed`，1 表示 `status=failed`。检查 `issues` 中的 `severity`、`location`、`message`。每个实际检查的非空参考路径也计入 `paths_checked`。旧表未选 ID 列会产生警告。

在 PyMOL 命令行中，第一条可独立执行。其余命令使用已打开的 CSV 和当前标注。

```text
pp_bundle_validate "D:/review"
sa_export_csv "D:/handoff/reviewed.csv"
sa_export_labels "D:/handoff/labels.jsonl"
```

跨目录导出 CSV 时，主路径列、`reference_column` 和对象步骤声明的本地相对路径会转为原文件的绝对路径。远端源、自定义来源基目录、暂存和映射路径保留原值。导出保留原始其他列及 `pymol_annotation_*` 列。CSV 导出只写表格，跨机器移交还需安排文件和配置。

`sa_export_labels` 默认在本地 CSV 父目录写 `labels.jsonl`。远端 CSV 必须显式指定本地目标。每个原始数据行对应一行 UTF-8 JSON，包含未标注行和筛选隐藏行。缺少 ID 列、ID 为空或重复时导出失败，已有目标文件保留。示例中 `entry_id` 为示意值。

```json
{"schema":"pymolplugins.labels/1","id_column":"id","id":"0007","entry_id":"csv:example","row_number":8,"annotations":{"quality":"Good"},"review_status":""}
```

按原始字符串 `id` 关联同一数据集。`entry_id` 是插件内部标识，`row_number` 用于回查。`annotations` 存放人工标签，`review_status` 为 `later` 或空字符串。交接摘要 JSON 也提供顶层 `id_column` 和各条目的 `id`，未选择 ID 列时为 null。

## 导入并标注

1. 将 `sum_scores.csv` 和生成的 `review.json` 放在同一目录，保留表中相对路径所指向的结构文件。
2. 打开 **Plugin → PymolPlugins → Review structures…**，在 **Open data** 粘贴文件夹、`sum_scores.csv` 或相邻的 `review.json` 路径，按 Enter 或点 **Open**。也接受 `file:///` 链接。文件夹和 `review.json` 会优先打开 Bundle 声明的 `scores_file`。
3. 在 **Review** 查看结构、选定的评分列和代表性 `label`。选择人工标签，点击 **Save and next**；稍后可用 **Tools → Continue last review** 继续。
4. 如需交接，使用 **Tools → Export review handoff…** 导出进度与标签摘要；它不包含结构文件。导出带标注的表格时选择新的输出路径。

插件从 Bundle 清单读取结构路径列、显示列、标签列和可选的行 ID。结构载入后，插件按 `review.json` 自动应用 PyMOL skill 的视图，包括已声明的配体口袋、共价连接和校准膜。切换候选时会重新应用视图。视图失败时，**Review** 显示原因，结构、评分和候选切换仍可用。配置修改写入 `review.override.json`，人工标注另存。[CSV、SSH 与审阅步骤](structure_annotator_csv_walkthrough.md)

配体口袋先显示，空腔随后在后台计算。青点表示水大小的探针可从外部进入、较大探针进不去的凹槽。紫点表示水大小的探针能放进去、但无法沿当前构象通到外部的封闭空间。**Review** 显示两类区域的探针中心体积。输入结构或算法变更时重新计算。缺少 NumPy 或 SciPy 时，插件从 PyPI 自动准备本地计算依赖。任何依赖或计算错误只影响空腔层。

插件安装包自带 Bundle 渲染器。更新 PyMOL skill 的 Bundle 渲染时，同步更新插件 `pymolplugins/annotation/_bundle_skill/` 的脚本和 skill 的 `references/BUNDLE_MODE.md`，再运行 `python scripts/package_plugin.py`。

## 连续审阅

点 **Quality** 表头下的标签进行筛选。可同时勾选多个标签，**Missing** 代表未标注。双击 **Quality** 标题只清除这一列的条件。CSV 中同名的列显示为 **Quality (CSV)**，可与标注条件组合。修改或撤销标注后，候选列表会按当前条件更新。

**Review → View** 中两个选项默认开启，可分别关闭，选择会保存在本机。

- **Keep camera fixed** 控制同一数据集内的视角。开启后，切换、返回和自动前进都沿用最近一次手动调整的视角。
- **Align to first structure** 以本次打开 CSV 或目录后最先显示的结构为基准。切换时按匹配的蛋白 Cα 做刚体叠合，排序和筛选保留基准。关闭后恢复当前候选的原始姿态。变换只应用于 PyMOL 场景。若可匹配的 Cα 少于三个，面板显示跳过原因。

**恢复视角**。每个 CSV 和结构目录分别记住上次的旋转、平移、缩放和裁剪范围。停止调整后自动保存，直接切换来源或关闭面板也会保存。普通打开会恢复视角，**Continue last review** 还会回到上次的候选。首次打开或视角记录无效时，按原有方式取景。即使关闭 **Keep camera fixed**，重开时仍恢复视角，后续切换候选按配置取景。

**按 target 链比较 binder**。在 **Align to first structure** 右侧把 **All chains** 改为首个结构中的 target 链，例如 **Chain A**。插件只用两边 A 链的 Cα 计算旋转和平移，再将同一变换应用于整个候选。这样能看到 binder 相对于 target 的位置和朝向差异。

插件为每个 CSV 或结构目录单独保存选链。筛选、排序、重新打开和重启 PyMOL 都会保留选择。首次打开时默认为 **All chains**，选回这一项即可清除指定链。若重开时首个结构缺少已选链，菜单标记 **(missing)** 并保留选择。缺少同名链或配对不足时跳过叠合并显示原因。

指定候选到参考结构的对齐或在 Review steps 设置对齐命令时，优先使用指定设置。已有场景组沿用其原始摆放。需要让不同链名互相对应时，用 **References** 指定两边的选择。

按 **Ctrl+Shift+P** 搜索审阅动作。多选后搜索 **Save annotation draft**，核对选区行数再保存。按键冲突时也能从面板执行该动作。

在 PyMOL 命令行输入 `pp_perf on` 开始记录，`pp_perf show` 显示最近 256 次操作的耗时，`pp_perf off` 停止，`pp_perf clear` 清空。记录默认关闭。异步操作从任务提交计到主线程处理完成，`navigate` 记录候选的显示及状态更新。后台准备和屏幕重绘可能在该区间之外。

## 用 Step commands 预设调整显示

在 **Review → View** 中可同时选中 **Overview、Interface、Membrane** 和 **MASS**。例如先开 Interface 再开 Membrane，可同时查看界面接触和膜平面。再次点击任意一项可单独关闭它。切换候选时会保留本次会话的组合。全部关闭后，后续候选使用保存的命令。

Interface 默认使用 4 Å，箭头菜单可选 6 Å。MASS 默认给所有蛋白链分别渐变，箭头菜单可选一条链。组合时先应用 Overview 和 Interface，再应用 MASS 配色，最后绘制膜层。

**Show references** 同时控制固定参考和通过 **References** 添加的参考。隐藏参考时保留对齐，切换候选后仍保持隐藏。**Apply View style to references** 单独控制参考结构是否跟随所选视图。

候选结构先加载，界面几何和膜定位在后台计算。预设不适用时，Review 工具栏会显示原因，可以继续切换候选。

需要保存自定义工作流时，打开 **Settings → Saved commands… → Preset editor…**。选择预设和触发时机，点 **Use preset** 生成草稿，再用 **Insert draft…** 和 **Apply commands** 保存。用 **Settings → Run command once…** 直接试跑当前编辑器的命令。窗口菜单提供 **Fit to screen**。

| 预设 | 适用场景 | 相机/坐标 |
| --- | --- | --- |
| Review · keep camera | 同坐标系连续查看蛋白候选 | 都保持 |
| Interface · contacts and voids | 蛋白界面或配体口袋。可选 4 或 6 Å 邻域，以及显示全部邻域侧链或仅显示参与已检出相互作用的侧链。Review 分别显示青点凹槽和紫点封闭空腔的体积，两类散点默认勾选，可单独开关 | 缩放到界面，散点开关只调整对应图层 |
| Membrane · hydrophobic surface and planes | 叠加半透明疏水性表面。用脂质头基或本地 TmDet 估算膜边界，并显示边界附近的 Tyr、Trp、Arg、Lys 侧链 | 都保持 |
| MASS paper · residue-number gradient | 只选 Binder chain 就为 binder 上色。也选 Target chain 时，两条链分别按自己的残基编号范围使用同一色板 | 都保持 |
| Reference · overlay, keep coordinates | 青色候选与灰色半透明固定参考叠合 | 都保持 |
| Reference · align candidate Cα | 按全部蛋白 Cα 对齐候选到固定参考 | 移动候选并缩放，参考不动 |

两个 Reference 预设需在 **Fixed reference** 选择已加载的固定 Review steps 对象。复合物可能需要将草稿改为特定链；全蛋白 Cα 预设不推断链对应。原生 `align` 会创建或更新 `_align1`、`_align2` 选择，草稿提示中也会说明。预设根据当前结构生成，异构候选应检查链选择是否适用。

Interface 中，青绿色细虚线表示极性接触，粉色粗虚线表示盐桥，紫色珠线表示 π–π 堆叠；青点与紫点分别表示前述凹槽和封闭空腔。相互作用涉及蛋白主链时，对应残基的主链也显示为 sticks。配体相互作用取决于载入结构里的原子类型、电荷和键级。

橙色球标出界面新埋藏的未满足极性原子，相应残基也显示为 sticks。用 1.4 Å 水探针估算原子溶剂可及面积，形成界面后面积 ≤ 0.5 Å²，去掉所选界面伙伴后面积 ≥ 1.0 Å²，且整个已载入结构未检出几何相容的供体–受体接触或近距离金属配位时才标记。检查包含同链、其他链、配体和已建模的水。标记受结构构象、原子类型和水模型完整性影响。

Review、Change scene view、`pp_view interface`、Click to focus、Bundle 的蛋白界面和配体口袋，以及配体交互结果的界面层共享这些规则。Click to focus 的显示范围是点击位置周围 5 Å，按 Interface 的 Auto 分组逻辑判断界面埋藏。在 Contacts 中选 Off 可隐藏橙球和接触线。

Membrane 优先使用结构中两层可识别的磷脂头基。其余结构由本地 TmDet 4.1.9 推断。膜定位在本机执行。Windows 优先使用原生 TmDet，运行时位于 `%LOCALAPPDATA%/PymolPlugins/tmdet-4.1.9`，包含 `bin/tmdet.exe`、配套 DLL 和 `data/ccd/`。也可以用 `PYMOLPLUGINS_TMDET_HOME` 指定运行时目录。已有 Debian WSL 安装仍可用。启动失败时，Review 状态区会显示原因和已知的恢复步骤。
