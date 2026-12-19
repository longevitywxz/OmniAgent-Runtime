"""CLI integration for host tools, memory and one-shot scheduling."""
import asyncio
import os
from time import time

from omniagent.policy import parse
from .mcp_client import MCPClient
from .planner import LocalPlanner
from .store import LocalStore


def planner_options(parser):
    parser.add_argument('--provider',choices=('ollama','openai'))
    parser.add_argument('--endpoint')
    parser.add_argument('--model')
    parser.add_argument('--key-env')
    parser.add_argument('--planner-timeout',type=float,default=5)


def planner_from(args):
    if not args.provider:
        if args.endpoint or args.model or args.key_env:
            raise ValueError('Planner flags require --provider')
        return None
    if not args.endpoint or not args.model:
        raise ValueError('Provider requires endpoint and model')
    key=os.environ.get(args.key_env) if args.key_env else None
    if args.key_env and not key:
        raise ValueError('Planner key environment variable is unset')
    return LocalPlanner(args.provider,args.endpoint,args.model,timeout=args.planner_timeout,api_key=key)


def add_commands(commands):
    mcp=commands.add_parser('mcp',help='Use explicitly allowed MCP stdio operations')
    mcp.add_argument('--policy',required=True)
    mcp.add_argument('operation',choices=('list','call','read','prompt'))
    mcp.add_argument('name',nargs='?')
    mcp.add_argument('--arguments',help='JSON object')
    for group,actions in [('memory',('put','get','delete')),('queue',('enqueue','list','show','run-once'))]:
        parser=commands.add_parser(group)
        parser.add_argument('--store',required=True)
        parser.add_argument('--scope',required=True)
        sub=parser.add_subparsers(dest='operation',required=True)
        for action in actions:
            p=sub.add_parser(action)
            if group=='memory':
                p.add_argument('key')
                if action=='put':p.add_argument('value',help='JSON value')
            if action in ('enqueue','run-once'):p.add_argument('--policy',required=True)
            if action=='enqueue':
                p.add_argument('--request',required=True)
                p.add_argument('--after',type=float,default=0,help='Delay in seconds')
            if action=='run-once':planner_options(p)
            if action=='show':p.add_argument('job_id')


def operate(args):
    action=args.operation
    if args.command=='mcp':
        client=MCPClient.from_file(args.policy)
        try:
            result=asyncio.run(client.execute(action,args.name,parse(args.arguments) if args.arguments is not None else None))
        except Exception as exc:
            return dict(status='REVIEW',code='MCP_ERROR',reason=str(exc) if type(exc) is ValueError else type(exc).__name__,output=None)
        if action=='call' and result.get('isError'):
            return dict(status='REVIEW',code='MCP_TOOL_ERROR',output=result)
        return dict(status='COMPLETED',code='MCP_OK',output=result)
    store=LocalStore(args.store,scope=args.scope)
    if args.command=='memory':
        if action=='put':
            store.put(args.key,parse(args.value));output={'stored':True}
        elif action=='get':output=store.get(args.key)
        else:output={'deleted':store.delete(args.key)}
    elif action=='enqueue':
        if not 0<=args.after<=31536000:raise ValueError('Delay must be 0–31536000 seconds')
        output={'job_id':store.enqueue(args.policy,args.request,not_before=time()+args.after)}
    elif action=='list':output=store.jobs()
    elif action=='show':output=store.receipt(args.job_id)
    else:return store.run_once(args.policy,planner=planner_from(args))
    return dict(status='COMPLETED',code='OK',output=output)
