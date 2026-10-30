# 特殊选择控件统一调查

用途：为学生搜索和自由输入候选选择统一方向。
状态：普通选择框的 TDesign 统一已实现；本文提出的特殊控件替换尚未实现。
调查日期：2026-10-30。

## 建议

两类控件统一采用项目已有的 TDesign 主题。学生搜索采用可搜索 Select，自由输入候选采用 AutoComplete。保留 StudentMatchSelect 作为学生业务组件，在组件内部复用 Select。两类控件的输入含义不同，分别保留现有规则。

| 比较项 | 学生搜索 | 自由输入候选 |
|---|---|---|
| 当前入口 | StudentMatchSelect，5 个调用位置 | 4 处 datalist 声明，列映射会重复使用同一候选表 |
| 保存值 | 已有学生的数字标识，或未选择 | 任意允许的文字 |
| 新文字 | 搜索词不能直接成为学生身份 | 可以输入候选表以外的文字 |
| 主要功能 | 姓名、学号、班级、拼音检索；已归属提示与排序 | 从常用项中选择，或输入题号、自定义试卷类型等 |
| 推荐控件 | TDesign Select，开启搜索并保留业务筛选 | TDesign AutoComplete，保留自由输入 |

## 已核实的现状

[学生搜索组件](../../frontend/src/components/scan-grading/StudentMatchSelect.vue)已使用项目的颜色、字号和阴影变量。它自行绘制输入框、清除按钮和候选列表。浮层使用控件圆角、逐项分隔线和两行信息，区别于普通 Select 的浮层圆角和选项排版。候选列表使用组件内绝对定位，保留最多 80 项；有归属的学生仍可选择，但排在后面。

组件自行处理上下方向键、Enter 和 Escape。当前代码没有随键盘高亮滚动候选项的处理。该差异可能影响长名单操作，本次未逐页复现，不把它记为已证实的界面故障。

[成绩表列映射](../../frontend/src/components/config/ScoreSheetMapping.vue)使用 1 处 datalist。常用项包括姓名、学号、班级、总分、题号、得分、科目、卷别和忽略。教师也能输入 14(1)、9-13 等题号。

[试卷信息编辑](../../frontend/src/components/question-bank/PaperLibrary.vue)使用另外 3 处 datalist，分别对应试卷类型、年级和学期。试卷类型可以填写自定义名称。输入框外观已使用 app-input，候选列表仍由浏览器绘制，未接管为项目浮层样式。

## 现有复用候选

- TDesign Select 已用于普通选择框。它支持自定义搜索、数字身份和自定义选项内容，适合学生搜索。应沿用现有学生业务组件，保留姓名、学号、班级、拼音匹配、80 项上限、归属提示、排序、清除及保存值。
- TDesign AutoComplete 已包含在当前依赖中。它以文字为输入结果，支持可选候选项，适合替换原生 datalist。应保留输入新文字、长度限制和现有提交时机。
- 当前 StudentMatchSelect 包含学生身份和归属规则。将这些规则扩展到试卷类型或表格列名，会混合不同业务含义。
- Select 的 creatable 模式需要创建或选定新条目。它会给现有直接输入增加确认步骤，因此本次优先推荐 AutoComplete。

## 后续实施范围

后续若确认实施，学生侧只替换 StudentMatchSelect 内部的基础选择控件。5 个调用方继续接收原有学生标识，不改学生归属、评分或导入规则。

候选输入侧只替换 4 处 datalist 及关联输入。列映射和试卷信息继续保存原文字；不能把候选表变成允许值白名单。

验收应使用合成名单和试卷信息。核对同名学生、拼音检索、已归属学生、清除、无匹配，以及新题号和自定义试卷类型的输入、保存与重新进入。普通界面的样式规则以[界面样式](../ui/STYLE.md)为准。

## 能力依据

调查同时核对了项目已安装的 TDesign Vue Next 1.20.10 类型与实现。官方接口提供搜索过滤、自定义选项内容、自动补全及受控文字值：[Select](https://github.com/Tencent/tdesign-vue-next/blob/develop/packages/components/select/type.ts)、[AutoComplete](https://github.com/Tencent/tdesign-vue-next/blob/develop/packages/components/auto-complete/type.ts)。网页代表官方当前接口，具体实现仍以项目安装版本为准。
