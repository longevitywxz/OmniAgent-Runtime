# Resumable tool chains · 跨会话数据流

Run a host-authored recipe from the Runtime source checkout. Use a fresh store outside the inputs. One process looks up the customer's region and finds the corresponding policy line. A second process uses that region to filter another file and total the matching amounts.

```sh
python -m omniagent_runtime chain --recipe examples/chain/recipe.json --store chain.sqlite3 --scope ops --run-id first --pause-after 2
python -m omniagent_runtime chain --recipe examples/chain/recipe.json --store chain.sqlite3 --scope ops --run-id first
```

The first command exits 0 with PAUSED and no final output. The second exits 0 with COMPLETED, reused=2, region East, and 12.50 − 1.25 = 11.25. Repeating a completed request returns the stored snapshot. Use a new run ID for a fresh read of changing external information.

## 契约

- 宿主显式选择可信 recipe，不接受模型生成的文件名、命令、任意模板或代码。files 中的名称是同目录普通文件。每个别名对应一个文件。每个文件最多 256 KiB，总计 1 MiB。按字节摘要固定本地输入。
- 按 steps 的顺序运行 1–16 步。步骤包含唯一 id 与 op。字符串是常量，`{"from":"area"}` 取已完成步骤的 value。只允许向前引用。上游返回的内容仅用作值，不会作为下一条指令执行。
- lookup 选取 file 表中 match 列等于 value 的唯一行，返回 column 列。sum_where 对全部对应行的 column 精确求和。search 要求 file 文本恰好一行包含 value。assert_equal 对 left 与 right 做全文本相等校验。缺项、歧义或断言失败均不提供最终结果。记录号从首条数据起算，文本行号从 1 起算。
- 可选 peer 对象采用 [MCP Client 配置](../README.md)。只允许宿主事先信任的本地只读服务，且要批准向该服务提供对应参数值。mcp_read 的 name 必须在 resources 中，mcp_call 的 name 必须在 tools 中。arguments 的值可引用前序结果。返回值须为单个短文本。例子采用测试服务 tests/mcp_peer.py，需安装 mcp extra。
- 使用独立可信 SQLite 文件。scope 是调用宿主的命名空间，不能替代登录鉴权。数据库保存输入摘要和中间输出，按含敏感材料管理。暂停后若策略或本地输入改变，改用新编号。每个会话在步骤间检查 60 秒预算，外部服务调用有独立超时。
- 处理期间中断、失败或外部调用状态不明会留下 CLAIMED。再次运行返回 INTERRUPTED_OR_ACTIVE，需人工查明状态后决定是否以新编号开始，系统不会静默重发。外部服务结果只代表调用时的快照，不保证一直有效。COMPLETED 不代表独立组件已经验收。

Example extra steps after the region lookup, with a trusted peer configured at the recipe root:

```json
[
  {"op":"mcp_call","id":"tag","name":"lookup","arguments":{"name":{"from":"area"}}},
  {"op":"assert_equal","id":"checked","left":{"from":"tag"},"right":"catalog:East"}
]
```

For cross-file reporting, use [the five-stage workflow](workflow-hosts.md) and verify its three output files from the separate Evidence application.
