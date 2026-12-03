# 多来源对话导入

阅读器支持 ChatGPT、Claude 和 DeepSeek。选择来源后，可以按账号浏览各账号的最新快照。搜索结果可直接打开命中的消息及其分支，历史快照可从当前来源的详情打开。

| 来源 | 输入与验证范围 |
|---|---|
| ChatGPT | 官方 ZIP、解压目录或会话 JSON。独立解码支持官方会话树和分片。原有 `update chatgpt-official` 流程继续导入群聊、文件库、分享和账号资料。 |
| DeepSeek | 官方新版 v3 ZIP 或目录，含 `chat_sessions/*.json` 和随包附件。旧版支持 ZIP、目录或单独的 `chat.csv` / `coder.csv`。两种格式都用真实导出验证过。 |
| Claude | 已验证官方 `conversations-000.zip`，其中的 `conversations.json` 保留消息父子关系和文件引用。可与 `light_metadata-000.zip` 中的 `users.json` 放入同一目录，以识别账号。 |

DeepSeek 旧 CSV 没有会话 ID。导入器仅把时间相同且相邻的 user / assistant 行视为一组，其余行各自保留。每组保留推断诊断。CSV 时间没有给出时区时，原始时间保留在来源记录，阅读器的绝对时间字段留空。

## 独立解码

```bash
personal-vault adapter decode chatgpt /path/to/export.zip > chatgpt.ndjson
personal-vault adapter decode deepseek /path/to/export.zip > deepseek.ndjson
personal-vault adapter decode claude /path/to/conversations.json --identity-scope claude-personal > claude.ndjson
```

输出沿用档案的逐行 JSON（NDJSON）布局。第一行是 `pmv.decoded-conversation.v1` 导出头，含厂商、账号范围和诊断。每个后续对象是一条会话，包含规范化的消息、节点父关系、当前分支、附件引用、原始内容和诊断。定位字段 `source_file` 相对于输入目录或 ZIP 根，JSON 使用 JSON Pointer，CSV 使用从零开始的 `/rows/N`。未提供的源字段保留为 `null` 或空集合，时间采用 Unix 秒。JSON 文件或 ZIP 都能在 vault 之外解码。输入缺少账号 ID 时，独立解码仍可输出，导入则需要提供账号范围。

这里按会话输出，保留对话树和原始对象，与现有档案的会话级 NDJSON 一致。[事件交换格式](interchange-v1.md)仍用于校验按实体拆分的 JSONL。

## 导入档案

```bash
personal-vault adapter import deepseek /path/to/export.zip /path/to/vault --captured-at 2026-12-03
personal-vault adapter import deepseek /path/to/old-export.zip /path/to/vault --identity-scope deepseek-legacy
personal-vault adapter import claude /path/to/downloaded-conversations.zip /path/to/vault --identity-scope claude-personal
```

有原生账号 ID 时默认据此生成稳定账号范围，缺少 ID 时由 `--identity-scope` 指定。同一厂商同一账号的连续快照沿用同一个范围。会话身份包含厂商和账号。同一账号的同一来源文件树再次导入时，复用既有快照；输入包自己的文件名不参与 ZIP 内容去重。缺少明确捕获时间时使用输入文件或目录的修改时间。

导入将原始文件、来源清单和派生记录分别放在 vault 的 `raw/`、`manifests/` 和 `decoded/`，并把可定位的附件存入原有按内容寻址的附件存储。导入路径复用原有 SQLite 会话树、快照和 FTS5 全文索引。旧 ChatGPT 会话键和标注照常使用。

Claude 导出有多个末端且未指定当前分支时，阅读器展示所有分支。独立的反馈和记忆分卷可与对话分卷一起保存。

Claude 对话导出请从已登录账户下载，因为 Anthropic 的下载链接有登录和时效要求。官方导出也有其附件覆盖范围。见 [Claude 导出说明](https://support.claude.com/en/articles/9450526-export-your-claude-data)。
