# 自动记忆

导入 ChatGPT 对话后，模型可以综合跨会话的项目进度、长期偏好和已发生的事件。综合结果直接参与检索。每条模型记忆保留原话、陈述时间和可打开的来源链接。记忆有误时，可以在工作台顶栏打开「自动记忆」，保存纠正、停用或恢复自动结果。

## 配置和运行

使用支持 Chat Completions 的模型 API。将环境变量指向所选的 API 和现有密钥。API 基地址包含服务指定的版本路径，例如 `/v1`。

```bash
export PERSONAL_VAULT_MEMORY_BASE_URL='https://api.example.com/v1'
export PERSONAL_VAULT_MEMORY_MODEL='gpt-6-luna'
export PERSONAL_VAULT_MEMORY_KEY_ENV='CLIPROXY_API_KEY'
personal-vault memory synthesize VAULT_ROOT --limit 8
```

也可通过 `--base-url`、`--model`、`--key-env` 指定本次配置。默认密钥变量是 `PERSONAL_VAULT_MEMORY_API_KEY`。使用 `--account` 时，只向模型发送该导入账号的新增用户消息，以及来源均属于该账号的已有记忆。每批最多包括同一会话的八条新增消息和八条相关记忆。单条消息取开头最多 2,200 字符，每批消息正文最多 8,500 字符。识别出常见凭证的消息会跳过。处理长粘贴内容和附件时，使用归档阅读器查看全文。

归档验收通过后可以自动处理增量。同一个任务可重跑，已成功处理的消息版本会跳过。输出中的 `skipped_messages` 统计本批次因过短或疑似凭证而未发送的消息。手工补档时可重复执行独立综合命令，直到 `pending_messages` 为零。

```bash
bash scripts/update-chatgpt.sh EXPORT_PATH --vault-root VAULT_ROOT --synthesize
```

`personal-vault update chatgpt-official` 同样支持 `--synthesize`。固定使用同一模型的导入环境可以设置 `PERSONAL_VAULT_MEMORY_ON_IMPORT=1`。导入默认最多调用模型八次，可用 `--synthesis-limit` 调整。归档验收和综合分别报告结果。综合出错时，已导入的快照和已提交的批次继续可用，退出码为 `2`。修正原因后重跑会从尚未提交的批次继续。

## 检索和纠错

```bash
personal-vault memory recall VAULT_ROOT '北极星项目'
personal-vault memory recall VAULT_ROOT '北极星项目' --as-of 2025-06-01
personal-vault memory recall VAULT_ROOT --memory-id 12 --history
personal-vault memory correct VAULT_ROOT 12 --statement '项目第一阶段已经完成。'
personal-vault memory correct VAULT_ROOT 12 --forget
personal-vault memory correct VAULT_ROOT 12 --restore
```

默认按主题和正文的关键词匹配。省略查询词可浏览近期记忆。项目记忆按 ChatGPT 归档的 `账号范围:项目原生ID` 隔离，使用 `--project` 将该项目及全局记忆纳入查询。按明确的 `--memory-id` 查询支持管理单条记录。

- `standing` 表示长期背景或偏好。模型综合保留原文依据。
- `dated` 表示记忆成立于当时。读取方应保留日期，尤其是计划、项目阶段和事件。
- `uncertain`、到期或仍有冲突的结果可在历史里查阅。晚导入的早期证据按原陈述时间排序。
- 用户纠正单独保存并优先用于检索。停用可从历史视图恢复，恢复时重新使用现有自动结果。原始聊天仍可在阅读器打开。阅读器的来源排除也作用于自动记忆。

`personal-vault memory serve VAULT_ROOT` 提供两个本地接口，使用现有工作台的 HTTP 访问规则。阅读器在其他端口时，在启动前将 `PERSONAL_VAULT_READER_URL` 设为阅读器根地址。

| 接口 | 参数 |
| --- | --- |
| `GET /api/memories` | `q`、`project`、`as_of`、`memory_id`、`history=1`、`limit` |
| `POST /api/memories/corrections` | JSON 包含 `memory_id` 和 `action`，动作是 `correct`、`forget` 或 `restore`。纠正时另传 `statement` |

数据保存在 vault 的 `memory/synthesis.sqlite`，来源指向同一份规范库。备份时随 vault 一起保存。工作台仍可用于制作人工确认画像和迁移包。
