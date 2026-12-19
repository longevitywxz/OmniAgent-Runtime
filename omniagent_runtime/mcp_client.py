"""Host-authorized MCP stdio client. Its peer is trusted executable code."""
import asyncio
import json
from pathlib import Path
import stat

from omniagent.policy import parse


class MCPClient:
    @classmethod
    def from_file(cls, path):
        with Path(path).open('rb') as stream:
            raw=stream.read(65537)
        if len(raw)>65536:
            raise ValueError('MCP policy exceeds 64 KiB')
        config=parse(raw.decode('utf-8-sig'))
        if type(config) is not dict or set(config)-{'command','args','tools','resources','prompts','timeout'} or 'command' not in config:
            raise ValueError('Invalid MCP policy')
        return cls(**config)

    def __init__(self, command, *, args=(), tools=(), resources=(), prompts=(), timeout=10):
        if type(command) is not str or not Path(command).is_absolute():
            raise ValueError('An absolute host-selected executable is required')
        executable=Path(command).resolve(strict=True)
        if not stat.S_ISREG(executable.stat().st_mode) or executable.suffix.lower() in ('.bat','.cmd','.ps1'):
            raise ValueError('Use a regular executable, not a shell script')
        self.command=str(executable)
        for items in (args,tools,resources,prompts):
            if type(items) not in (list,tuple) or len(items)>64 or any(type(s) is not str or not s or len(s)>2048 for s in items):
                raise ValueError('Invalid MCP arguments or allowlist')
        if type(timeout) not in (int,float) or not 0<timeout<=30:
            raise ValueError('Invalid MCP timeout')
        self.args=list(args);self.timeout=timeout
        self.allowed={'call':frozenset(tools),'read':frozenset(resources),'prompt':frozenset(prompts)}

    async def execute(self, action, name=None, arguments=None):
        if action!='list' and (action not in self.allowed or type(name) is not str or name not in self.allowed[action]):
            raise ValueError('MCP operation or name not authorized')
        if arguments is not None and (action not in ('call','prompt') or type(arguments) is not dict
                or len(json.dumps(arguments,allow_nan=False).encode())>16384):
            raise ValueError('Invalid MCP arguments')
        try:
            from mcp import ClientSession, StdioServerParameters
            from mcp.client.stdio import stdio_client
        except ImportError as exc:
            raise ValueError('Install the mcp extra to use stdio') from exc
        async with asyncio.timeout(self.timeout):
            params=StdioServerParameters(command=self.command,args=self.args)
            async with stdio_client(params) as (read,write):
                async with ClientSession(read,write) as session:
                    initialized=await session.initialize()
                    caps=initialized.capabilities
                    if action=='list':
                        tool_page=await session.list_tools() if caps.tools is not None else None
                        resource_page=await session.list_resources() if caps.resources is not None else None
                        prompt_page=await session.list_prompts() if caps.prompts is not None else None
                        result=dict(tools=[x.model_dump(mode='json') for x in tool_page.tools if x.name in self.allowed['call']] if tool_page else [],
                                    resources=[x.model_dump(mode='json') for x in resource_page.resources if str(x.uri) in self.allowed['read']] if resource_page else [],
                                    prompts=[x.model_dump(mode='json') for x in prompt_page.prompts if x.name in self.allowed['prompt']] if prompt_page else [],
                                    truncated=any(p is not None and p.nextCursor is not None for p in (tool_page,resource_page,prompt_page)))
                    elif action=='call':
                        result=(await session.call_tool(name,arguments or {})).model_dump(mode='json')
                    elif action=='read':
                        from pydantic import AnyUrl
                        result=(await session.read_resource(AnyUrl(name))).model_dump(mode='json')
                    else:
                        result=(await session.get_prompt(name,arguments or {})).model_dump(mode='json')
        if len(json.dumps(result,ensure_ascii=False,allow_nan=False).encode())>262144:
            raise ValueError('MCP response exceeds 256 KiB')
        return result
