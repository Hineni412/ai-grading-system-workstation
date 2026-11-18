# 成熟产品的通知样式参考

调查日期为 2026 年 11 月 17 日。用于学情后台计算和班级组卷考试依据读取失败的样式选型。这两处的正式用法见[界面样式](../../ui/STYLE.md#页面中的应用)。 [本次原型](README.md)

## 产品里的做法

- **Microsoft Power BI** 在报表标题旁展开查看上次刷新时间。工作区列表中的刷新异常用小图标标在刷新时间旁，点击可看详情。两处都有官方截图。 [报表与工作区的刷新时间](https://learn.microsoft.com/en-us/power-bi/explore-reports/end-user-fresh) · [刷新状态与历史](https://learn.microsoft.com/en-us/power-bi/connect-data/refresh-data#checking-refresh-status-and-history)
- **Stripe Workbench** 在事件投递列表中标记已投递、待投递和失败。点开某条事件可查看投递详情，重发动作也在这条事件里。 [事件投递列表](https://docs.stripe.com/webhooks#view-event-deliveries) · [手动重发](https://docs.stripe.com/webhooks#manual-retries)
- **GitLab** 的文件变更区在部分或全部变更读取失败时持续显示错误和「重新加载页面」。已有的文件变更仍可显示在提示下方。 [文件变更区的产品源码](https://gitlab.com/gitlab-org/gitlab/-/blob/master/app/assets/javascripts/diffs/components/app.vue#L818-845)

## 设计系统的用法

- **Shopify Polaris** 将「同步中」「完成」「失败」列为简短状态标签的用例。 [状态标签](https://shopify.dev/docs/api/app-home/latest/web-components/feedback-and-status-indicators/badge#use-cases)
- **Atlassian Design** 将持续的区块消息放在受影响的内容处，可附上处理操作。屏幕顶部横幅用于数据丢失、功能不可用等影响应用使用的关键信息。 [区块消息](https://atlassian.design/components/section-message/usage) · [页首横幅](https://atlassian.design/components/banner/usage)
- **IBM Carbon** 建议在无法取得数据的区域说明原因，并提供能做的下一步。**GitLab Pajamas** 在搜索或筛选完成后没有结果时提示调整条件。 [Carbon 无法取得数据](https://www.carbondesignsystem.com/building-blocks/core/patterns/empty-states#error-management-empty-states) · [GitLab 搜索结果为空](https://design.gitlab.com/patterns/empty-states/#empty-search-results)

## 对本项目的建议

| 情形 | 拟展示的内容 |
| --- | --- |
| 学情正在后台计算，当前范围已有可用结果 | 学期范围旁显示「后台计算中」，表格可继续查看与筛选。如果表格显示上次结果，在标签旁写明。展开可看自动或手动刷新说明。 |
| 读取失败，仍有当前范围的上次可用结果 | 在数据区上方持续显示「最新结果暂时无法读取，当前显示上次结果」和重试入口，保留可查看的内容。 |
| 班级组卷读取考试依据失败，当前范围没有可用候选题 | 候选题区持续显示「考试依据暂时无法读取」和「重试读取依据」。把范围栏原有的重试操作放到这里。 |
| 考试依据读取成功，候选题匹配确认当前条件下为零道题 | 候选题区显示「当前条件下没有合适的候选题」，提示可调整题型、出卷设置或所选目标。 |
| 整页的主要操作受阻 | 可用页首横幅说明影响和恢复操作。 |

当前学情页已有首次加载、上次结果可读和最新结果读取失败等状态。班级组卷的配题区可同时出现读取错误和无题说明。这里的建议基于各状态对老师当前操作的影响。 [学情页面](../../../frontend/src/views/KnowledgeOverviewView.vue#L320) · [班级组卷页面](../../../frontend/src/components/question-assembly/AssemblyAssistantPanel.vue#L288)
