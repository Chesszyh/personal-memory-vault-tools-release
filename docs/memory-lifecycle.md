# 记忆的适用范围与生命周期

确认表示接受一条陈述。当前画像还要求其作用域、有效期和关系在查询日期适用。历史证据、原表述、审核后的表述和决定分别保留；更改生命周期不改写来源。

## 审核与适用性

审核仍使用 pending（待审核/暂缓）、confirmed（已确认）、rejected（已拒绝）。独立的适用状态为 unknown（待确认）、active（适用）、ended（已结束）。新候选和旧库升级得到的候选默认为未知作用域与未知有效期，不自动推定全局适用。

作用域可以是 global，或带名称的 project、relationship、device、conversation。全局记忆可进入项目画像，项目记忆不会进入其他项目或全局画像。unknown 不能作为当前事实使用。

日期使用 `YYYY-MM-DD`，开始日期包含当天，结束日期不包含当天。设为 active 必须指定开始日期；结束日期为空表示用户尚未指定结束，查询不会因此断言其永久有效。ended 必须指定结束日期。计划完成、取消或偏好改变时记录结束或替代关系，原来的真实陈述仍可在历史日期查询。

```bash
personal-vault memory lifecycle /path/to/vault memc_ID \
  --scope-type project --scope-key project-A \
  --valid-from 2026-09-01 --valid-until 2026-10-01 --applicability ended
personal-vault memory profile /path/to/vault \
  --as-of 2026-09-15 --scope-type project --scope-key project-A
```

审核页详情中可以保存这些字段；重建画像和迁移包时选择日期及作用域。`memory profile` 输出 Markdown 文件路径、适用记忆数量和待复审数量。画像中的待复审区保留候选 ID 和原因。`--historical-confirmed` 单独导出全部历史确认项，不进行当前适用性筛选。

## 替代、冲突与撤销

```bash
personal-vault memory relate /path/to/vault memc_OLD memc_NEW \
  --relation supersedes --effective-from 2026-10-01
personal-vault memory relate /path/to/vault memc_A memc_B --relation conflict
personal-vault memory relate /path/to/vault memc_A memc_B --relation resolve_conflict
personal-vault memory history /path/to/vault --candidate-id memc_A
personal-vault memory undo /path/to/vault EVENT_ID
```

`supersedes` 表示第一条自指定日期起由第二条替代。双方须已确认、具有相同的已知作用域，新条目在生效日适用。替代关系禁止自引用和替代环。替代前的查询仍能返回旧条目。后续变化可从当前条目继续建立替代关系。若需更正已登记的替代对象或生效日期，先撤销原替代事件。

冲突由审核者显式标记。在给定日期和作用域内，两条已确认记忆都适用时，双方都进入待复审。例如全局条目与项目条目发生冲突时，该项目的画像会把两条都列入待复审。解除操作只接受尚未解决的冲突。若裁定只保留一条，可另行拒绝、设置替代关系或设定结束日期。

生命周期与关系操作可按事件 ID 撤销；撤销也形成新事件。相关候选在操作后若已被更改，拒绝覆盖较新的状态，需要先查看最新记录。审核决定和表述编辑继续使用原来的历史记录；所有新决定、编辑与生命周期事件也保留完整状态，供 `--known-at` 重建查询。

`--as-of` 是陈述在现实中适用的日期；`--known-at` 是系统当时已知状态的带时区时间戳。两者独立。旧库升级只记录迁移时的基线，不伪造升级前未曾保存的完整状态；迁移前的审核与编辑历史仍保留在原表。

## 存储与升级

实现入口为 `memory_store._connect_memory` 与 `memory_lifecycle`。记忆库升级前使用 SQLite backup 接口保存一致备份，文件位于原数据库旁，名为 `memory.sqlite.v<版本>-<时间>.backup`。升级检查完整性和外键，按版本顺序执行，并在事务内提交新结构；失败时回滚该步，原备份可供恢复。

规范聊天库、活动库、独立标注库不被这项迁移改写。消息级反馈继续通过 `AnnotationStore` 保存；其原有日期语义不会被静默转成候选的日期端点规则。画像和迁移包遵守消息上的排除；其他来源纠错标记会将相关候选列入待复审，不静默覆盖其生命周期。`memory_remember` 保存的原话、自动分组与未知生命周期的确认项属于历史或待复审资料。

默认迁移包与 Pi 的 `memory_profile` 使用当前适用性；历史条目与未知值不会混入当前事实。实际库版本由各模块的 schema 常量和 `PRAGMA user_version` 给出。
