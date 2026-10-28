# 导入 CUH 活动日报

Computer Use History（CUH，电脑使用历史）日报作为活动文档保存，保留模型总结与活动观察的区别。日报不创建聊天中的 user 消息，也不会在导入时自动确认候选或重建画像。

## 导出、导入与审核

```bash
personal-vault cuh export /path/to/computer-history /path/to/cuh-snapshot \
  --identity-scope my-history --device-id my-device --snapshot-id daily-2026-10-28 \
  --day 2026-10-27
personal-vault cuh import /path/to/cuh-snapshot /path/to/vault
personal-vault cuh verify /path/to/vault
personal-vault cuh search /path/to/vault '项目名称'
personal-vault cuh scan /path/to/vault --snapshot-id 1
```

`export` 只读 CUH 的已完成日报 JSON、其材料明确引用的十分钟记忆及事件引用；不运行采集器或模型。`--day` 可重复，省略则导出所有已完成日报。导出目录必须不存在。日报材料和当前十分钟记忆的活动段落若不匹配，会拒绝导出，需先在 CUH 重新生成日报，防止把后来的修订冒充当时来源。

默认复制日报和十分钟记忆，原始事件保留为外部引用。`--include-events` 将 CUH 根目录内引用的 `events.jsonl` 或 `events.jsonl.gz` 一并复制到包内；不导入每次鼠标或键盘操作为长期记忆。外部引用明确标记为尚未离线验证，不会由阅读器任意打开本机路径。

`import` 返回活动库的 snapshot_id；将该数字传给 `cuh scan`。扫描为每份日报创建一条待审核的活动计划候选，可先编辑为单条陈述，再确认并设置日期、作用域或结束状态。模型日报始终标记 `model_summary`，非模型活动材料标记 `activity_observation`；人工确认不会改变其来源类型。不会从活动日报自动推断身份、偏好或长期承诺。

活动来源链接打开 `/activities`，可搜索、阅读格式化正文、打开指定版本并展开来源；审核页可查看同一份证据。Pi 提供 `memory_activity_search` 与 `memory_activity_context`，返回带形成方式和日期的摘要，以及固定版本的原始引用。聊天检索的结果集合保持聊天消息语义。

## 快照与版本

活动规范库位于 vault 的 `canonical/activities.sqlite`，与原有聊天库分开，独立保存来源、快照、日报身份、版本、观察记录及全文索引；聊天库的验收不代替活动库验收。首次导入活动的空 vault 同时初始化空聊天库，供现有阅读器和审核服务启动。

来源身份由 identity_scope 和 device_id 确定；日报稳定身份包含来源、本地日期和 IANA 时区。重生成同一天日报产生新版本；引用的随包证据变化也形成新版本。历史候选固定到原版本，不随最新日报漂移。新快照缺少某天日报不会删除旧文档或候选。

同一快照包重复导入返回 no_op，并核对原证据与数据库投影。同一来源的 snapshot_id 若对应不同内容则拒绝，需另取快照名称。导入后保留独立证据副本，原导出包的后续编辑不会改写归档。

## 交换包契约

格式标记由 `activities.FORMAT` 定义。`manifest.json` 包含：

- `schema`、`source.identity_scope`、`source.device_id`、`snapshot_id`、带时区的 `captured_at`。
- `files`：包内相对路径到 SHA-256 的清单，用于导入校验、版本身份和后续验收。
- `reports`：每项包含日报 JSON 的 `path` 和结构化 `references`。

日报 JSON 沿用 CUH 的 `ActivityReport` 字段：kind=daily、key、本地 timeZone、generatedAt、preview=false、usedModel、title、material、body。每个引用包含稳定 `source_id`、形成方式 `kind`、来源载体 `artifact_type`（ten_minute_summary 或 event_stream），以及已列入文件清单的 `path` 或外部 `external_ref`。形成方式支持 model_summary、activity_observation、user_edit、unknown_summary；十分钟记忆的 generation=model/factual 分别映射为模型总结/活动观察；未记录形成方式时保留 unknown_summary。

所有包内路径限定在快照目录，禁止越界和符号链接。阅读器仅展示随包摘要与引用元数据，原始事件流留在快照包中，不一次载入网页。`offline_complete` 仅在存在原始活动观察引用且所有引用随包保存时成立。

CUH 包有自己的活动文档契约，不改变 [聊天交换事件 v1](interchange-v1.md) 的含义。`cuh verify` 检查文件清单、来源身份、日报版本、观察记录、SQLite 完整性/外键和全文索引是否与证据一致。合成测试见 `tests/test_activities.py`；个人快照、数据库和报告放在 checkout 外。
