# 两个项目并行核验 · Optional LangGraph host

[单任务运行器](../README.md)默认仅依赖核验组件。下列多任务例子可独立选择安装。先在根目录创建并使用单独的环境，Windows PowerShell 示例需要 Python 3.11 或更新版本。

```powershell
python -m venv .venv-agent
.venv-agent/Scripts/python -m pip install . "langgraph==1.3.3" "langchain-core==1.9.4"
.venv-agent/Scripts/python examples/graph_host.py --store runs/agent shipping laboratory
.venv-agent/Scripts/python examples/preview.py runs/preview
```

打开 `runs/preview/OmniAgent-preview.html`，选择正常交付或错引拦截。该页只读展示刚刚运行的两组结果。复现两组运行需重新执行 preview.py。样例使用固定的运输时效、实验室浓度数据，无外部服务。错引场景让运输分支持续错误引用 10 月而非 11 月，图中待复核状态来自真实终稿检查。

`graph_host.py` 使用 LangGraph Send 分派子任务，最多并发 4 项，主程序只接受登记的项目。每个分支以独立 SQLite 留存本地结果。汇总时复查实际返回记录和策略摘要。任一失败时汇总 output 为空，已经独立完成的分支仍可在其本地库中查看。外部业务只应消费允许交付的汇总。仅包含原始结构化记录，无未经核验的额外概括。

`supervise(..., policies={'project': policy_path})` 可挂入其他宿主策略。可用 `factory=chat_adapter(chat), model='my-chat-v1'` 传入受信任的异步聊天客户端，要求客户端返回 JSON 记录数组。选择远程客户端会把所选数据发给该提供商，应由宿主确定数据授权和费用。示例中仅用受控本地模型验证修正，默认不联网。跨项目并发时客户端必须支持并发调用。每个分支的次数、成本单独计算，并非外部账单。

Use `.venv-agent/Scripts/python -m unittest discover -s examples -p test_graph_host.py -v` in the optional environment for the five offline checks. No hosted model, agent server, or account is needed. The one-task runtime, multi-project example and Studio have independent entry points.
