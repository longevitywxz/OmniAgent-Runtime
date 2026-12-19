# Hand a delivery workflow from one framework to another

Use one trusted host binding for one invocation. The host selects the policy, SQLite store, scope, run ID, delivery directory, timeout and pause budget. The model sees one input, `action`, which must equal `advance`. Completion can write three files. Only register the tool when the host authorizes that operation.

## 五个独立进程交接

从仓库根目录运行以下 PowerShell 示例。Python 3.11+，CrewAI 使用独立环境。每次命令结束后进程退出。所有进程使用同一工作区，保留工作文件、SQLite 和策略所在路径。示例不需要模型密钥。两个环境均可预先离线安装。

```powershell
python -m venv .crew-env
python -m venv .host-env
.crew-env/Scripts/python -m pip install ".[crewai]"
.host-env/Scripts/python -m pip install ".[autogen-core,langchain-core,langgraph,openai-agents]"
$env:OTEL_SDK_DISABLED = "true"
$env:CREWAI_DISABLE_TELEMETRY = "true"
$env:OPENAI_AGENTS_DISABLE_TRACING = "1"
$env:LANGSMITH_TRACING = "false"
$workspace = New-Item -ItemType Directory -Path (Join-Path $env:TEMP ([guid]::NewGuid().ToString()))
$env:CREWAI_STORAGE_DIR = Join-Path $workspace.FullName "crew"
$store = Join-Path $workspace.FullName "workflow.sqlite3"
$out = Join-Path $workspace.FullName "reports"
$job = @("--policy","examples/workflow-logistics/policy.json","--store",$store,"--scope","demo","--run-id","shipment","--out",$out)
.crew-env/Scripts/python -m examples.workflow_hosts crewai @job --pause-after 1
.host-env/Scripts/python -m examples.workflow_hosts autogen @job --pause-after 1
.host-env/Scripts/python -m examples.workflow_hosts langchain @job --pause-after 1
.host-env/Scripts/python -m examples.workflow_hosts langgraph @job --pause-after 1
.host-env/Scripts/python -m examples.workflow_hosts openai @job
Get-Content (Join-Path $out "report.csv")
.host-env/Scripts/python -m examples.workflow_hosts autogen @job
```

前四行工作流命令各提交一个新增阶段，预期退出码 3 表示 `PAUSED`。逐条运行，检查回执后再授权下一步。第 5 个宿主发布后退出码为 0。最后的重复请求应返回 `DELIVERED / ALREADY_DELIVERED`。退出码 1 的 `REVIEW` 要求停止并由宿主检查。框架自身报错或无有效回执时也必须停止。每次调用可通过 `reused_stages` 查看从 SQLite 重用的阶段。

| 阶段 | 宿主调用 | 工厂 | 预期可见结果 |
|---|---|---|---|
| read | CrewAI Crew.kickoff | crewai_tool | 两表已读，目录尚未发布 |
| join | AutoGen Core RoutedAgent | autogen_tool | 按 id 和 version 匹配错序记录 |
| aggregate | LangChain StructuredTool | langchain_tool | 计算各区域的金额 |
| render | LangGraph StateGraph | langgraph_node | 三份输出准备完成 |
| publish | OpenAI Agents SDK FunctionTool | openai_tool | JSON、CSV、Markdown 均已写入并回读 |

[物流示例](../examples/workflow-logistics/policy.json) 的预期合计为 East 12 CNY，West 12.75 CNY。各框架仅负责调度同一套持久任务，顺序可以互换。CrewAI 采用可控的本地 BaseLLM，AutoGen 使用 Core 消息派发，OpenAI Agents 调用本地工具。此示例测量框架交接和执行状态，不评估模型自主规划。

## Host API

```python
from omniagent_runtime import WorkflowRuntime
from omniagent_runtime.workflow_hosts import BoundWorkflow, langchain_tool

workflow = WorkflowRuntime("examples/workflow-logistics/policy.json",
                           store="local.sqlite3", scope="operations")
binding = BoundWorkflow(workflow, run_id="delivery-01", out="my-report", pause_after=2)
tool = langchain_tool(binding)
receipt_json = tool.invoke({"action": "advance"})
```

Supply the binding to any of the five factories. For LangGraph the node returns a dictionary containing the decoded receipt under `receipt`. The other tools return a JSON string. Expect only the stage names, status, code and names of published files. Full reports, local directory names and exception details stay out of the framework reply. The host must read and verify the actual artifacts at the point of use.

- The first authorized call consumes the binding. Reuse, including concurrent calls, returns `REVIEW / INVOCATION_CONSUMED`. A new approval creates a new binding to the same workflow. Disable framework caches and implicit retries. A paused execution is a checkpoint, not a durable access control decision. Limit who can construct bindings or run CLI commands.
- The same run ID and store bind the scope, source snapshot, policy and output path. Changing the scope returns `SCOPE_DENIED`; changing a valid input on resume returns `INPUT_CHANGED`. Editing a published Markdown file before replay returns `OUTPUT_CHANGED`. Preserve evidence and use a new run and directory for an intentional revision.
- A timeout, failed call or missing receipt may follow a local write. Inspect the workspace before resuming. Trusted callers own the SQLite database, parent directories, source files and choice of installed SDKs. Never let a model choose the host configuration.

[Adapter code](../omniagent_runtime/workflow_hosts.py) · [Example](../examples/workflow_hosts.py) · [Tests](../tests/test_workflow_hosts.py)

Run `python -m unittest discover -s tests -p test_workflow_hosts.py -v` in both environments. Tests for missing optional SDKs appear as skipped.
