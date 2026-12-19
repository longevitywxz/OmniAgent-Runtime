# Mission · 本地证据任务

Mission 将宿主许可的自然语言任务拆为依赖图，用只读工具收集证据，最后重新核对本地文件的 SHA-256 或已接收的 MCP 回执。SQLite 保存检查点和角色轨迹。默认离线，旧版 task、workflow 与 Evidence SDK 入口继续可用。

Run the stock example from the Runtime checkout. The first process pauses after one tool, and the second resumes the same run. This example uses the standard CSV and Markdown paths.

```powershell
oa-agent mission --policy examples/mission/policy.json --store mission.db --scope demo --run-id stock --goal 'read material guide; sum stock column quantity' --pause-after 1
oa-agent mission --policy examples/mission/policy.json --store mission.db --scope demo --run-id stock --goal 'read material guide; sum stock column quantity'
```

也可用 `python -m omniagent_runtime mission` 替换 `oa-agent mission`。未命中查找且宿主允许读取时，离线执行器会读取同一文件第一行供诊断，后续独立的原任务仍会执行。回执标为 `RECOVERED`，轨迹保留 `NO_MATCH`，建议性读取的 `fallback_for` 指向未命中的节点。比如使用新运行号执行 `search stock for "plum"; sum stock column quantity`。完全命中的对照可以查找 `apple`。中文语法示例为 `读取材料 guide；汇总 stock 的 quantity 列`。

## Host policy · 宿主策略

A UTF-8 JSON object can grant:

| Field | Meaning |
| --- | --- |
| `task_policy` | Neighboring TaskRuntime policy file. Grants read, search or exact sum per local resource. |
| `mcp_policy` | Neighboring MCPClient policy. Grants a trusted executable and named tools, resources and prompts. |
| `documents` | Up to eight aliases pointing to neighboring documents. Supported types depend on Archive. PDF, XLSX and DOCX require the `documents` extra. |
| `recall` | Explicit opt-in to scoped Archive preferences and notes from the same SQLite store. Defaults to false. |
| `max_steps` | 2–64, default 16. Counts MCP discovery, attempted tool nodes and mandatory final review. |
| `max_replans` | 0–8, default 2. Applies to the whole run, including resumed sessions. |
| `max_bytes` | 1 KiB–4 MiB, default 512 KiB. Charges local reads, review reads and accepted context and observations. |
| `timeout_seconds` | 1–180, default 45. Cumulative processing time across checkpoints, excluding pauses between invocations. |

离线命令支持 TaskRuntime 的中英文读取、查找和汇总语法，以及 `read material ALIAS`、`mcp call NAME {"argument":"value"}`、`mcp read URI`、`mcp prompt NAME {"argument":"value"}`。用分号隔开多步。MCP 需要 `mcp` extra，子进程从已冻结的宿主策略读取。只有同时在宿主许可与发现结果中的名称才可调用。策略只应连接可信、只读的本地 peer，其内部行为由宿主控制。模型和材料无法选择进程、读任意路径或扩大许可。

## Python and local planners

```python
from omniagent_runtime import MissionRuntime

mission = MissionRuntime("examples/mission/policy.json", store="mission.db", scope="demo")
receipt = mission.run("sum stock column quantity", run_id="another-run")
```

Pass a trusted synchronous `planner(goal, context)` callable to propose nodes. Use a fresh runtime instance per concurrent caller. Give a callback a stable `mission_id` attribute for cross-process resume and change that identity when changing its implementation. An example proposal, listed out of dependency order:

```json
[
  {"id":"total","tool":"sum","role":"analyst","deps":["guide"],"args":{"resource":"stock","column":"quantity"}},
  {"id":"guide","tool":"document","role":"scout","deps":[],"args":{"name":"guide"}}
]
```

The context supplies `phase`, filtered `catalog`, `observations`, `materials`, `recall`, `remaining_steps` and `failed`. On `replan`, provide a replacement DAG for the failed node with fresh IDs and one terminal node. The host reconnects pending dependents and validates the resulting graph. Document text and notes are advisory data. Plans cannot override allowlists or schedule the final reviewer themselves.

For a locally running model, add `--provider ollama --endpoint http://127.0.0.1:11434 --model MODEL` or use `--provider openai` with an OpenAI-compatible loopback endpoint. Python accepts `MissionPlanner(LocalPlanner(...))`. The transport asks for a structured `{"steps":[...]}` response. Planning quality and goal interpretation depend on the chosen model. The regression suite uses a loopback fixture.

## Receipts and resume

`PAUSED`, `REVIEW` and `COMPLETED` are stable statuses. Successful outputs have evidence references and `MATCH` or `RECOVERED` codes. Local citations contain the resource alias, source hash and 1-based physical line spans. Document citations name the alias and hash. MCP citations identify the action and permitted name and hash the received payload. The reviewer reopens local sources, checks their hashes, and recomputes CSV or text tool results and line spans. It checks MCP content against its recorded receipt. It does not independently attest remote facts or semantically prove the goal.

Scout, analyst and reviewer are execution roles with separate responsibilities and trace entries. Offline roles are deterministic and need no separate model. The persistent trace includes plans, tool attempts, observations, fallback relations and cross-review events. Scope, goal, policy and planner identity are bound to the run. Use a new run ID to authorize new work or retry a terminal refusal. Replay of a completed run returns its stored receipt; it does not refresh the source evidence.

Abrupt termination may interrupt an uncommitted read. Resume repeats that read from the last committed checkpoint, so every granted MCP operation must be safe to repeat. Timeout prevents further calls or delivery after expiration. Host callbacks and document parsers must return control themselves. Store the database and receipts with the same access controls as their input data.

## Three-agent planning

Pass an optional `Council` as the planner. It hands the goal to three distinct trusted callables in sequence. The scout proposes observations, the analyst receives a private copy and composes the DAG, and the critic receives both proposals. Only the literal boolean True clears this step. The host still validates every node and performs the final review. Replanning calls the same team with the failed observation.

```python
from omniagent_runtime import MissionRuntime
from omniagent_runtime.council import Council

def scout(goal, ctx):
    return [dict(id="guide", tool="document", role="scout", deps=[], args={"name": "guide"})]

def analyst(goal, ctx):
    return ctx["scout_proposal"] + [dict(id="total", tool="sum", role="analyst",
        deps=["guide"], args={"resource": "stock", "column": "quantity"})]

def critic(goal, ctx):
    return [node["tool"] for node in ctx["proposed_plan"]] == ["document", "sum"]

team = Council(scout=scout, analyst=analyst, critic=critic, revision="inventory-v1")
runner = MissionRuntime("examples/mission/policy.json", store="inventory.db", scope="ops")
receipt = runner.run("Read the guide and total stock", planner=team, run_id="check")
print(receipt["status"], team.messages)
```

This example uses deterministic agents. The callbacks can wrap different model clients. Use a separate instance per mission. Change the revision when changing any role, model or prompt. The callback owner is responsible for deadlines and side effects. Message hashes are local to the instance. The mission persists the approved plan and execution trace. A fallback read supplies diagnostic context only. Inspect the original missed search before treating a RECOVERED receipt as sufficient.
