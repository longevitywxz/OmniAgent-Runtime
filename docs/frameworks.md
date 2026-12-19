# Run OmniAgent tasks from agent frameworks

Use the read-only `TaskRuntime` as a native tool. The host chooses a catalog, source directory, allowed operations and budgets once. The tool exposes one argument, `request`. Its response is a JSON receipt including the status, plan, line locations and source digests. Only consume `output` when `status == "COMPLETED"`. A tool completion does not approve edits an agent makes afterward.

## 用真实框架运行离线示例

在仓库根目录、独立 Python 3.11+ 环境中选择一项安装。建议 CrewAI 单独使用一个环境。安装包按需加载框架。示例源码和原始材料随仓库提供。

| 宿主 | 安装命令 | 示例参数 | 可复用工厂 | 验证层级 |
|---|---|---|---|---|
| CrewAI | `python -m pip install ".[crewai]"` | `crewai` | `crewai_tool` | Agent、Task、Crew.kickoff 和工具派发 |
| AutoGen Core | `python -m pip install ".[autogen-core]"` | `autogen` | `autogen_tool` | SingleThreadedAgentRuntime 向 RoutedAgent 发消息，调用 FunctionTool |
| LangChain | `python -m pip install ".[langchain-core]"` | `langchain` | `langchain_tool` | StructuredTool.invoke |
| LangGraph | `python -m pip install ".[langgraph,langchain-core]"` | `langgraph` | `langgraph_node` | StateGraph 按状态路由至 success 或 review |
| OpenAI Agents SDK | `python -m pip install ".[openai-agents]"` | `openai` | `openai_tool` | FunctionTool.on_invoke_tool |

PowerShell 复现。示例只使用仓库内的合成数据，无需密钥。建议关闭外部跟踪并为 CrewAI 设置单独的输出目录。

```powershell
$env:CREWAI_DISABLE_TELEMETRY="true"
$env:OTEL_SDK_DISABLED="true"
$env:OPENAI_AGENTS_DISABLE_TRACING="1"
$env:LANGSMITH_TRACING="false"
$env:CREWAI_STORAGE_DIR=Join-Path $env:TEMP ([guid]::NewGuid().ToString())
python -m examples.framework_host crewai
python -m examples.framework_host crewai --request "read notes lines 1-1; read orders lines 1-1"
```

将两行中的 `crewai` 换成上表其他已安装框架的示例参数即可复现。默认英文请求先查日志中的 timeout，再汇总 3 行订单。预期日志位置为第 3 行，精确合计字符串为 `15`，退出码 0。第二条请求尝试读取仅允许求和的 orders。预期 `REVIEW / TOOL_DENIED`，`bytes_read=0`、`output=null`、退出码 1。中文组合也可用：

```sh
python -m examples.framework_host autogen --request "在 notes 中查找“超时”，并汇总 orders 的 amount 列"
```

预期中文日志位置为第 2 行。原始证据、工具许可及执行限制见 [policy.json](../examples/general/policy.json)。

## Bind a task to your own host

```python
from omniagent_runtime import TaskRuntime
from omniagent_runtime.frameworks import crewai_tool

runtime = TaskRuntime.from_file("examples/general/policy.json")
tool = crewai_tool(runtime, result_as_answer=True)
# Supply tools=[tool] to your CrewAI Agent. Set cache=False on both Agent and Crew.
```

```python
from autogen_core import CancellationToken
from omniagent_runtime import TaskRuntime
from omniagent_runtime.frameworks import autogen_tool

async def run_once():
    tool = autogen_tool(TaskRuntime.from_file("examples/general/policy.json"))
    return await tool.run_json({"request": "sum orders column amount"}, CancellationToken())
```

[Full orchestration examples](../examples/framework_host.py) include a scripted CrewAI BaseLLM that emits one action and a real AutoGen Core message handler. The script supplies a deterministic action to isolate SDK behavior. It does not evaluate model planning. AutoGen Core is tested separately from AgentChat or AG2. The OpenAI example invokes a native tool locally without starting a hosted model run. LangGraph expects a state field `request` and replaces `receipt` with a decoded dictionary on each call.

Use one host-selected catalog per trust boundary. Tool output may include file contents, which a framework can cache, trace or pass to a model. Keep output, telemetry and storage isolated. Disable host tool caches so changed source files are read again. Check authorization before sending any private content to an external system. Runtime limits apply separately to each invocation. Limit host iterations and total usage separately.

## Checks

```sh
python -m unittest discover -s tests -p test_frameworks.py -v
```

Uninstalled frameworks are reported as skipped. The two isolated environments used Python 3.12, Evidence SDK 0.9.0 and either CrewAI 1.15.52 or AutoGen Core 0.7.5, LangChain Core 1.9.4, LangGraph 1.3.3 and OpenAI Agents 0.27.0. The [tests](../tests/test_frameworks.py) compare each receipt directly with the runtime, including the denied second step.
