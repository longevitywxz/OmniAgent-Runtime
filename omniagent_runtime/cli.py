import argparse
import json
from pathlib import Path
import sys
from sqlite3 import Error as SQLiteError

from omniagent.flow import Store, Limits
from .runtime import Runtime, connection
from .tasks import TaskRuntime
from .operations import add_commands,operate,planner_from,planner_options
from .workflow import WorkflowRuntime


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8')
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == 'mission':
        from .mission import main as mission_main
        return mission_main(argv[1:])
    if argv and argv[0] == 'chain':
        from .chain import main as chain_main
        return chain_main(argv[1:])
    parser = argparse.ArgumentParser(description='Local bounded evidence-report runtime / 本地证据报告运行时')
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('mission', help='Plan and run a checkpointed, reviewed local mission')
    task = commands.add_parser('task', help='Run a bounded read-only natural-language task')
    task.add_argument('--policy', required=True)
    task.add_argument('--request', required=True)
    planner_options(task)
    add_commands(commands)
    commands.add_parser('chain', help='Run a host-defined cross-tool data flow')
    workflow = commands.add_parser('workflow', help='Resume a local oa-delivery/1 workflow')
    for flag in ('policy', 'store', 'scope', 'run-id', 'out'):
        workflow.add_argument('--'+flag, required=True)
    workflow.add_argument('--pause-after', type=int)
    workflow.add_argument('--timeout', type=float, default=30)
    workflow.add_argument('--request')
    for command in ('run', 'resume'):
        p = commands.add_parser(command)
        p.add_argument('--policy', required=True)
        p.add_argument('--task', required=True, help='Report description; policy alone defines scope')
        p.add_argument('--store', default='runtime.sqlite3')
        p.add_argument('--run-id', required=command=='resume')
        p.add_argument('--task-id')
        p.add_argument('--max-attempts', type=int, default=3)
        p.add_argument('--max-cost', type=int, default=9)
        p.add_argument('--timeout', type=float, default=60)
        p.add_argument('--pause-after', type=int)
        p.add_argument('--review', help='Host-approved JSON records; still checked by Gate')
    p = commands.add_parser('inspect')
    p.add_argument('--store', required=True)
    p.add_argument('--run-id', required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == 'task':
            result = TaskRuntime.from_file(args.policy).run(args.request,planner=planner_from(args))
        elif args.command == 'workflow':
            result = WorkflowRuntime(args.policy,store=args.store,scope=args.scope).run(
                run_id=args.run_id,out=args.out,pause_after=args.pause_after,timeout_seconds=args.timeout,request=args.request)
        elif args.command in ('mcp','memory','queue'):
            result=operate(args)
        elif args.command == 'inspect':
            if not Path(args.store).is_file():
                raise ValueError('Store does not exist')
            store = Store(args.store)
            try:
                result = dict(run_id=args.run_id, state=store.inspect(args.run_id), trace=store.events(args.run_id))
            finally:
                store.close()
            with connection(args.store) as db:
                result['tools'] = [json.loads(row[0]) for row in db.execute(
                    'SELECT body FROM runtime_tools WHERE run=? ORDER BY seq', (args.run_id,))]
        else:
            review = None
            if args.review:
                path = Path(args.review)
                if path.stat().st_size > 8*1024*1024:
                    raise ValueError('Review input exceeds 8 MiB')
                from omniagent.policy import parse
                review = parse(path.read_text(encoding='utf-8-sig'))
                if not args.run_id:
                    raise ValueError('Review requires --run-id')
            result = Runtime(args.policy, store=args.store).run(
                dict(operation='evidence_report', description=args.task), run_id=args.run_id, task_id=args.task_id,
                review_records=review, pause_after=args.pause_after,
                limits=Limits(max_attempts=args.max_attempts, max_cost=args.max_cost, timeout_seconds=args.timeout))
        print(json.dumps(result, ensure_ascii=False, allow_nan=False))
        return 0 if (result.get('status') in ('DELIVERED','COMPLETED','IDLE')
                     or args.command == 'inspect' and result['state']
                     or args.command == 'workflow' and result.get('status') == 'PAUSED') else 1
    except (ValueError, OSError, KeyError, SQLiteError) as exc:
        print(json.dumps(dict(status='REVIEW', code='CONFIG_ERROR', reason=str(exc), output=None), ensure_ascii=False))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
