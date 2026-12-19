# OmniAgent Runtime

**Standalone runtime · 0.4.0 · Apache-2.0**

[多工具数据流与 MCP](docs/chain.md) · [五框架跨会话交接](docs/workflow-hosts.md) · [独立终稿检查](https://github.com/longevitywxz/OmniAgent/blob/main/docs/delivery.md)

0.4.0 新增跨表分组报告、可暂停的数据流和五框架工作流入口。从 0.3.0 起支持本地模型规划、经宿主许可的 MCP stdio 访问、按作用域保存和删除的记忆，以及定时到期的单次队列任务。`oa-agent task` 可把请求拆成多个本地只读步骤。证据报告工作流继续使用 `run`、`resume` 和 `inspect`。

Version 0.4.0 adds durable multi-file delivery, resumable tool chains and cross-framework handoff. Version 0.3.0 introduced optional local model planning, an authorized MCP stdio client, scoped memory, and a run-once due-task queue. The structured report workflow uses Evidence SDK 0.9.0. [Evidence SDK](https://pypi.org/project/omniagent-evidence/0.9.0/) · [Active component project](https://github.com/longevitywxz/OmniAgent)

[Examples](examples/README.md) · [Tests](tests/test_runtime.py) · [License](LICENSE)

`omniagent-runtime==0.4.0` requires Python 3.11+ and `omniagent-evidence==0.9.0`. The evidence report workflow creates structured reports from a host-selected CSV/TSV policy and verifies final output through Gate.

独立应用包，不改变工作台或组件 SDK。默认使用确定性的离线提取模型，按宿主策略选原始行、拆分子任务、生成报告，经公开 Gate/flow 有限修正、最终核验后交付到本地 SQLite。没有预写的标准答案文件，也没有在线模型、任意代码执行、Shell、网络或外发工具。

## Quick start / 快速开始

### Resumable delivery / 可续跑的跨表交付

```powershell
oa-agent workflow --policy examples/workflow-logistics/policy.json --store workflow.sqlite3 --scope demo --run-id logistics --out logistics-report --pause-after 2
oa-agent workflow --policy examples/workflow-logistics/policy.json --store workflow.sqlite3 --scope demo --run-id logistics --out logistics-report
oa-agent workflow --policy examples/workflow-laboratory/policy.json --store workflow.sqlite3 --scope demo --run-id laboratory --out laboratory-report --request '按策略汇总订单并生成交付报告'
```

`WorkflowRuntime(policy_path, store=..., scope=...).run(run_id=..., out=..., pause_after=...)` provides the same entry point. Its receipt carries the status, completed and reused stages, and the report once delivered. `--pause-after` counts newly committed stages in this invocation. 再运行同一个任务编号即可继续，前提是作用域、目标路径和策略／源文件的字节摘要相符。`--request` 接受上例中文句式或 `Build the grouped delivery report using the policy`。宿主策略给定数据范围和列绑定。

The `oa-delivery/1` policy binds `orders` and `rates` to two CSV file names beside the policy. `join` selects the shared composite identity. `group` and `left` refer to orders columns, while `right` and `unit` refer to rates columns. Each side must have a unique complete key and the two key sets must agree. Totals use exact decimal multiplication and addition. References are one-based **record** positions in the two original files, excluding the header. Source hashes cover the original bytes.

The read, join, aggregate and render stages save checksum-verified outputs in SQLite. Publish writes `report.json`, `report.csv` and `report.md` in a staged directory and renames it into a previously absent target. The parent directory must exist. A repeated invocation checks the current inputs and the actual three files before returning `ALREADY_DELIVERED`. If execution stops after the rename, the next invocation can recognize the complete, exact artifact set and finish the checkpoint. An altered delivery is held for review and its files remain available for inspection.

每表预算为 1 MiB、2,000 行和 32 列，每份交付文件上限为 4 MiB，策略为 64 KiB 无 BOM UTF-8。文件名须为同目录合法非隐藏 CSV 名。列名与角色不能跨大小写重名，CSV 拒绝 NUL。身份、组和单位字段要求完整可打印，拒绝首尾空白及 `NA`、`unknown`、`未知` 等假空值。步骤之间及计算阶段检查运行时限，续跑可以继续使用已完成检查点。SQLite 将相同数据库内的任务编号绑定到宿主作用域，并为一个目标目录保留唯一任务。作用域由可信宿主传入，数据库与目录权限由宿主管理。操作系统对并发外部文件写入和断电的保证仍取决于部署环境。

### Read-only task entry / 通用任务入口

```powershell
oa-agent task --policy examples/general/policy.json --request 'read notes lines 1-2'
oa-agent task --policy examples/general/policy.json --request '在 notes 中查找“超时”'
oa-agent task --policy examples/general/policy.json --request '汇总 orders 的 amount 列'
oa-agent task --policy examples/general/policy.json --request '读取 notes 第1至2行；在 notes 中查找“超时”，并汇总 orders 的 amount 列'
```

从仓库运行时可以用 `python -B -m omniagent_runtime task` 替代 `oa-agent task`。策略文件的 `resources` 用稳定名称映射相对文件路径和许可工具。输出提供计划、执行步数、累计读字节及每个结果对应的 SHA256 和物理行区间。求和按原始十进制精确计算，非整数以分数字符串返回。普通查找为空时返回空列表，超过上限或失败时返回 `REVIEW` 及原因。

The default interpreter recognizes the demonstrated syntax and English `search NAME for "literal"`, `sum NAME column COLUMN`, and `and then` chaining. It executes independent steps in order. The whole plan must pass permission and argument checks before reading files. Limits cover step count, source bytes, output bytes and elapsed time. UTF-8 text and ordinary decimal CSV values are supported. The tool catalog assumes a trusted local publisher and stable filesystem paths during a read.

```python
from omniagent_runtime import TaskRuntime

runtime = TaskRuntime.from_file("examples/general/policy.json")
result = runtime.run('search notes for "timeout"')

def host_planner(request, catalog):
    # A trusted host can translate requests to the same bounded step schema.
    return [{"tool": "sum", "resource": "orders", "column": "amount"}]

result = runtime.run("请统计订单金额", planner=host_planner)
```

The callback sees the request and allowed alias/tool names. The host owns callback execution and must bound its latency. Runtime enforces its deadline after the callback returns. `COMPLETED` is a local task result with provenance. The older report entry continues to use `DELIVERED` for a Gate-verified structured report.

### Local planning / 本地模型规划

Run a local model server and substitute its actual model identifier. Ollama uses `/api/chat`. An OpenAI-compatible local server uses `/v1/chat/completions`. Both accept an explicit loopback IP and port.

```powershell
oa-agent task --policy examples/general/local-model.json --planner-timeout 30 --request 'Sum the amount column of orders using the sum tool' --provider ollama --endpoint http://127.0.0.1:11434 --model YOUR_LOCAL_MODEL
oa-agent task --policy examples/general/policy.json --request 'Find which line mentions timeout' --provider openai --endpoint http://127.0.0.1:8000 --model YOUR_LOCAL_MODEL
```

Ollama 需要支持 JSON Schema 的本地文本模型。工具参数结构来自宿主资源清单，输出依然要经过独立校验。上例给首次加载预留了 30 秒请求、35 秒任务窗口，原有 policy.json 为 5 秒。规划器只收到请求与宿主许可的资源别名和工具名。`LocalPlanner(provider, endpoint, model)` 返回可给 `TaskRuntime.run(..., planner=...)` 使用的回调。响应必须是含一个 `steps` 数组的 JSON 对象。整份计划通过 `TaskRuntime` 的权限和参数校验后才能读取文件。`--key-env` 可引用本机兼容服务的可选鉴权变量。工具结果只交还本地调用方。

### MCP stdio / 宿主许可的 MCP 访问

Install the `mcp` extra and create a trusted host policy with the following shape. Substitute the executable and script with a server you control. The program starts only when you invoke the MCP entry point.

```json
{
  "command": "C:/my-env/Scripts/python.exe",
  "args": ["C:/my-tools/catalog_server.py"],
  "tools": ["lookup"],
  "resources": ["demo://inventory"],
  "prompts": ["describe"],
  "timeout": 10
}
```

```powershell
oa-agent mcp --policy mcp-policy.json list
oa-agent mcp --policy mcp-policy.json call lookup --arguments '{"name":"sample"}'
oa-agent mcp --policy mcp-policy.json read demo://inventory
oa-agent mcp --policy mcp-policy.json prompt describe --arguments '{"name":"sample"}'
```

`await MCPClient.from_file(path).execute(action, name, arguments)` 提供相同 API。列表筛掉未许可名称，服务器分页时标记 `truncated`。宿主选择并信任 stdio 可执行程序和参数，并负责批准工具的行为。MCP 客户端和模型规划器分别使用自己的入口。

### Memory and scheduled tasks / 记忆与定时任务

```powershell
oa-agent memory --store runtime.sqlite3 --scope shipping put preference '{"region":"East"}'
oa-agent memory --store runtime.sqlite3 --scope shipping get preference
oa-agent memory --store runtime.sqlite3 --scope shipping delete preference
oa-agent queue --store runtime.sqlite3 --scope shipping enqueue --policy examples/general/policy.json --request 'sum orders column amount' --after 60
oa-agent queue --store runtime.sqlite3 --scope shipping run-once --policy examples/general/policy.json
oa-agent queue --store runtime.sqlite3 --scope shipping list
oa-agent queue --store runtime.sqlite3 --scope shipping show JOB_ID
```

`LocalStore(path, scope=...)` 使用同一作用域读写并删除记忆记录。作用域是数据库内的逻辑隔离。宿主负责文件访问权限和备份保留。记忆通过显式 API 读写，交由宿主决定是否用于另一次请求。

`run-once` 领取当前作用域与策略下最早到期的一项，执行后保存回执。无到期项返回 `IDLE`。宿主可用自己的调度器按时调用此命令。队列锁定提交时的策略字节摘要，运行时读取该策略许可下的当前数据。执行进程中止时，`RUNNING` 记录留给操作员检查。队列运行可使用同一组本地规划参数。

Optional integrations have individual extras `crewai`, `autogen-core`, `langchain-core`, `langgraph`, `openai-agents`, and `mcp`. [Framework entry points](docs/frameworks.md)

### Evidence report entry / 证据报告入口

以下命令每次运行一个项目。`--task` 只命名任务，范围由 `policy.json` 指定。[并行双任务与离线预览](examples/README.md)来自单独的 LangGraph 示例，需要可选依赖。

From this repository root, these PowerShell commands install the current source and its pinned dependency into a separate Python 3.11+ environment, then run both local report examples and the core tests.

```powershell
python -m venv .runtime-venv
.runtime-venv/Scripts/python -m pip install .
.runtime-venv/Scripts/oa-agent run --policy examples/shipping/policy.json --task "Shipping transit summary" --store shipping.sqlite3
.runtime-venv/Scripts/oa-agent run --policy examples/laboratory/policy.json --task "实验批次浓度报告" --store lab.sqlite3
.runtime-venv/Scripts/python -B -m unittest discover -s tests -v
```

For chain and workflow, exit code 0 includes a requested pause. Inspect status before consuming the result. For the legacy report command, 0 means delivered or inspected, 1 review/pause/refusal and 2 invalid configuration. Stdout is JSON. Only `status == "DELIVERED"` with a verified output authorizes consuming the report. No external delivery is performed.

## Custom task / 自定义任务

Copy either example directory, replace `source.csv`, and edit `policy.json`. The source contains raw observations, including historical/out-of-scope rows. `identity` must include every condition that distinguishes observations; `metrics` selects value and optional unit columns; `expected` freezes the exact required identities, **without answer values**. All report values and citations are extracted from source rows at execution. For example, shipping selects two identities from three observations; laboratory excludes a historical batch. Units are not converted. Exact decimal and conflict rules come from the evidence SDK.

任务说明仅是标签，不是范围选择器。宿主必须在策略中明确预期键、指标、单位与来源。系统不会把“忽略策略”“执行命令”等描述解释成动作。当前只接受一个未重命名、未拼接的 CSV/TSV 来源及 JSON 策略；多文件、YAML、自然语言推理、互联网检索、计算新指标与修改原文件均不支持，配置会明确拒绝。未知标记、缺值、缺单位、同键冲突与错版本引用沿用 Gate 的保守阻断。

```python
from omniagent_runtime import Runtime, Limits

rt = Runtime("examples/shipping/policy.json", store="shipping.sqlite3")
result = rt.run(
    {"operation": "evidence_report", "description": "运输时效报告"},
    task_id="shipping-november-1",
    limits=Limits(max_attempts=3, max_cost=9, timeout_seconds=60),
)
assert result["status"] == "DELIVERED"
assert result["verification"]["allowed"]
print(result["output"])
```

`await rt.arun(...)` has the same keyword arguments. Calling `run` inside an already-running event loop is not supported; use `arun` instead.

## Model registration / 可替换模型接口

`rt.register_model(name, factory)` accepts a **trusted host callable**, `factory(tools, plan) -> agent`. Names cannot be replaced on a Runtime instance. Use distinct stable names for model/config versions, including changes to prompts/framework settings. Plugins are Python host code, not a security sandbox. They must be cooperative async implementations; registration does not install or contact any model provider.

Agent methods `async generate(context)`, `async retrieve(context)`, `async repair(context)` return `omniagent.flow.Step(payload, cost=1)`. Generate/repair payload is the **actual complete final** `list[dict[str,str]]`; retrieve payload is bounded JSON evidence. A prior valid intermediate must never substitute for a changed framework final response. Framework code may subclass `ExtractiveModel`, but must return the real final records for Gate to check.

`context` contains task_id, run_id, idempotency_key, records, decision, evidence, host_evidence, remaining_cost, remaining_seconds. `plan` contains operation, description, expected (identity only), fields, citation, model, steps, policy_sha, source_sha. Both are independent snapshots.

### Read-only tools

* `tools.split_task(batch_size=50)` returns frozen expected-index batches (1..100 per batch).
* `tools.select_rows(expected_indices)` accepts at most 100 frozen indices, returns raw matching `{row, line, values, source_sha}` observations. Row is zero-based; line is the original physical line number. All conflicting observations remain visible. No answer is fabricated for a missing identity.

Every tool invocation is persisted with arguments, counts and source/policy hashes. At most 5,000 calls per invocation; source limits are inherited (1 MiB, 2,000 rows, 32 columns). Flow costs count callback steps (not tokens, money or wall time). Cooperative async callbacks have deadline/cost/attempt/repeated-error bounds. Synchronous hostile plugin code can block Python and is outside this trust boundary; run untrusted code in a separate process yourself.

## Resume and human review / 恢复与人审

```powershell
.runtime-venv/Scripts/oa-agent run --policy examples/shipping/policy.json --task "运输时效报告" --store state.sqlite3 --pause-after 1
.runtime-venv/Scripts/oa-agent inspect --store state.sqlite3 --run-id "RUN_ID"
.runtime-venv/Scripts/oa-agent resume --policy examples/shipping/policy.json --task "运输时效报告" --store state.sqlite3 --run-id "RUN_ID"
.runtime-venv/Scripts/oa-agent resume --policy examples/shipping/policy.json --task "运输时效报告" --store state.sqlite3 --run-id "RUN_ID" --review reviewed-records.json
```

Resume must use the original task, policy, model identity and limits. Optional `--task-id` binds a host task ID to the immutable task/policy/model combination; changes are refused, so model switching requires a new explicit task ID. Without an ID, that combination is hashed. Same delivered task returns its verified local artifact idempotently; source changes result in a new policy binding. Paused work resumes; uncertain interrupted callbacks require human review and are not silently replayed. Human records are independently Gate-checked, never an approval bypass. Invalid human records stay in REVIEW with output null.

Store contains `gate_runs`, `gate_events`, `gate_deliveries` plus runtime task binding and tool records. `rt.inspect(run_id)` exposes flow state/events and tool trace. Returned results contain plan, tool trace, cost/attempt/elapsed information, original evidence in the decision, and a final verification. SQLite and report content are local private artifacts; protect them using your filesystem permissions. No provider credentials, background daemon, server port or publication is needed.
