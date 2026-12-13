# OmniAgent Runtime

**Archived prototype · 2026-12-13 · 0.1.0.dev0 · Apache-2.0**

本仓库只读封存通用 Agent 方向的早期原型。开发已暂停。保留了本地结构化报告任务、工具调用、检查点、人审及可选的双任务示例。任务由宿主策略限定，暂不具备开放式任务规划能力。

Development is paused. This standalone snapshot preserves the runtime code, synthetic examples and tests. It uses the published [Evidence SDK 0.9.0](https://pypi.org/project/omniagent-evidence/0.9.0/) as a dependency. This repository contains no SDK source, Studio frontend or integration packages. [Active component project](https://github.com/longevitywxz/OmniAgent).

[Examples](examples/README.md) · [Tests](tests/test_runtime.py) · [License](LICENSE)

Independent package `omniagent-runtime==0.1.0.dev0`, Python 3.11+, with one mandatory dependency: `omniagent-evidence==0.9.0`. It does not change Studio or the component SDK. This first runtime creates structured evidence reports from a host-selected CSV/TSV policy. It is a bounded application runtime, not an unrestricted autonomous agent.

独立应用包，不改变工作台或组件 SDK。默认使用确定性的离线提取模型，按宿主策略选原始行、拆分子任务、生成报告，经公开 Gate/flow 有限修正、最终核验后交付到本地 SQLite。没有预写的标准答案文件，也没有在线模型、任意代码执行、Shell、网络或外发工具。

## Quick start / 快速开始

以下命令每次运行一个项目。`--task` 只命名任务，范围由 `policy.json` 指定。[并行双任务与离线预览](examples/README.md)来自单独的 LangGraph 示例，需要可选依赖。

From this repository root, create a separate Python 3.11+ environment. These PowerShell commands install the archived source and its pinned dependency, then run both local examples and the core tests.

```powershell
python -m venv .runtime-venv
.runtime-venv/Scripts/python -m pip install .
.runtime-venv/Scripts/oa-agent run --policy examples/shipping/policy.json --task "Shipping transit summary" --store shipping.sqlite3
.runtime-venv/Scripts/oa-agent run --policy examples/laboratory/policy.json --task "实验批次浓度报告" --store lab.sqlite3
.runtime-venv/Scripts/python -B -m unittest discover -s tests -v
```

Exit code 0 means delivered (or existing run inspected); 1 review/pause/refusal; 2 invalid configuration. Stdout is JSON. Only `status == "DELIVERED"` with a verified output authorizes consuming the report. No external delivery is performed.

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
