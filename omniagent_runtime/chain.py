"""Bounded dataflow over trusted, host-authored recipes. Inputs are never instructions."""
import argparse
import asyncio
from contextlib import closing
import csv
from decimal import Decimal, localcontext
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
import re
import sqlite3
import time

from omniagent.policy import parse
from .mcp_client import MCPClient

NAME = re.compile(r'[a-zA-Z0-9_-]{1,64}')
OPS = {
    'lookup': {'file','match','value','column'},
    'sum_where': {'file','match','value','column'},
    'search': {'file','value'},
    'assert_equal': {'left','right'},
    'mcp_read': {'name'},
    'mcp_call': {'name','arguments'},
}


class Halt(ValueError):
    pass


def check(condition, code='INVALID_RECIPE'):
    if not condition:
        raise Halt(code)


def dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',',':'), allow_nan=False)


def read(path, limit):
    check(path.is_file() and not path.is_symlink(), 'INVALID_FILE')
    with path.open('rb') as stream:
        data = stream.read(limit+1)
    check(len(data)<=limit,'BYTE_LIMIT')
    return data


def snapshot(path, spec):
    files = {}
    for alias, filename in spec['files'].items():
        check(NAME.fullmatch(alias) and type(filename) is str and
              re.fullmatch(r'[A-Za-z0-9_-][A-Za-z0-9_.-]{0,100}', filename))
        files[alias] = read(path.parent/filename,262144)
    check(sum(map(len,files.values()))<=1048576, 'BYTE_LIMIT')
    return files


def validate(spec):
    check(type(spec) is dict and set(spec) in ({'files','steps'},{'files','steps','peer'}))
    check(type(spec['files']) is dict and len(spec['files'])<=12)
    steps = spec['steps']
    check(type(steps) is list and 1<=len(steps)<=16)
    client = MCPClient(**spec['peer']) if 'peer' in spec else None
    seen = set()

    def validate_value(value):
        if type(value) is str:
            check(0<len(value)<=512)
        else:
            check(type(value) is dict and set(value)=={'from'} and value['from'] in seen)

    for s in steps:
        check(type(s) is dict and s.get('op') in OPS)
        op = s['op']
        check(set(s)=={'id','op'}|OPS[op] and NAME.fullmatch(s['id']) and s['id'] not in seen)
        if 'file' in s:
            check(s['file'] in spec['files'])
        for field in ('value','left','right'):
            if field in s:
                validate_value(s[field])
        for field in ('match','column'):
            if field in s:
                check(type(s[field]) is str and bool(s[field].strip()))
        if op.startswith('mcp_'):
            check(client and s['name'] in client.allowed[op[4:]],'MCP_DENIED')
            if op=='mcp_call':
                check(type(s['arguments']) is dict)
                for v in s['arguments'].values():
                    validate_value(v)
        seen.add(s['id'])
    return client


def execute(step, files, client, results):
    def resolve(v):
        return v if isinstance(v,str) else results[v['from']]['value']

    op = step['op']
    if op=='assert_equal':
        check(resolve(step['left'])==resolve(step['right']),'ASSERTION_FAILED')
        return dict(value=resolve(step['left']))
    if op.startswith('mcp_'):
        args = {k:resolve(v) for k,v in step['arguments'].items()} if op=='mcp_call' else None
        response = asyncio.run(client.execute(op[4:],step['name'],args))
        parts = response.get('content' if args is not None else 'contents',[])
        check(not response.get('isError') and len(parts)==1,'MCP_REVIEW')
        value = parts[0].get('text')
        check(type(value) is str and 0<len(value)<=2048,'MCP_REVIEW')
        return dict(value=value,peer_item=step['name'],response_sha=sha256(dump(response).encode()).hexdigest())

    text = files[step['file']].decode('utf-8-sig')
    wanted = resolve(step['value'])
    check(wanted.strip(), 'EMPTY_SELECTION')
    if op=='search':
        hits = [(i,line) for i,line in enumerate(text.splitlines(),1) if wanted in line]
        check(len(hits)==1,'EXPECTED_ONE_LINE')
        return dict(value=hits[0][1],file=step['file'],lines=[hits[0][0]])
    reader = csv.reader(StringIO(text,newline=''),strict=True)
    header = next(reader,[])
    check(1<=len(header)<=32 and all(k.strip() for k in header) and len(set(header))==len(header),'BAD_HEADER')
    match, column = [header.index(step[k]) for k in ('match','column')]
    cells = []
    for i,row in enumerate(reader,1):
        check(i<=2000 and len(row)==len(header),'BAD_TABLE')
        if row[match]==wanted:
            cells.append((i,row[column]))
    check(cells,'NO_ROWS')
    if op=='lookup':
        check(len(cells)==1 and cells[0][1].strip(),'EXPECTED_ONE_CELL')
        value=cells[0][1]
    else:
        with localcontext() as ctx:
            ctx.prec=40
            check(all(re.fullmatch(r'[+-]?[0-9]{1,18}(?:\.[0-9]{1,8})?',v) for _,v in cells),'NON_DECIMAL')
            total=sum(Decimal(v) for _,v in cells)
            value=format(total.normalize(),'f') if total else '0'
    return dict(value=value,file=step['file'],records=[i for i,_ in cells],column=step['column'])


def run_chain(recipe, *, store, scope, run_id, pause_after=None):
    """Resume committed outputs. Uncertain remote calls are never replayed automatically."""
    try:
        check(NAME.fullmatch(scope) and NAME.fullmatch(run_id))
        path = Path(recipe).absolute()
        raw = read(path,65536)
        spec = parse(raw.decode('utf-8-sig'))
        peer = validate(spec)
        check(pause_after is None or type(pause_after) is int and 1<=pause_after<len(spec['steps']))
        files = snapshot(path,spec)
        hashes = {k:sha256(v).hexdigest() for k,v in files.items()}
        binding = sha256(dump(['oa-chain/1',str(path.resolve()),sha256(raw).hexdigest(),hashes]).encode()).hexdigest()
        key=(scope,run_id)
        check(Path(store).resolve() not in {path.resolve(),*((path.parent/n).resolve() for n in spec['files'].values())},'STORE_OVERLAP')
        with closing(sqlite3.connect(store,timeout=5)) as db:
            db.execute('CREATE TABLE IF NOT EXISTS chains04(scope TEXT,id TEXT,binding TEXT,state TEXT,steps TEXT,PRIMARY KEY(scope,id))')
            with db:
                db.execute('BEGIN IMMEDIATE')
                db.execute("INSERT OR IGNORE INTO chains04 VALUES(?,?,?,'READY','{}')",(*key,binding))
                identity,state,previous=db.execute('SELECT binding,state,steps FROM chains04 WHERE scope=? AND id=?',key).fetchone()
                check(identity==binding,'INPUT_CHANGED')
                check(state!='CLAIMED','INTERRUPTED_OR_ACTIVE')
                if state=='READY':
                    db.execute("UPDATE chains04 SET state='CLAIMED' WHERE scope=? AND id=?",key)
            info=json.loads(previous)
            if info:
                values=info['values']
                check(sha256(dump([binding,values]).encode()).hexdigest()==info.get('sha'), 'CHECKPOINT_CHANGED')
            else:
                values={}
                check(state=='READY','CHECKPOINT_CHANGED')
            check(set(values)=={s['id'] for s in spec['steps'][:len(values)]},'CHECKPOINT_CHANGED')
            check(state!='DONE' or len(values)==len(spec['steps']),'CHECKPOINT_CHANGED')
            reuse=len(values)
            end=time.monotonic()+60
            for i,s in enumerate(spec['steps']):
                if i<reuse:
                    check(s['id'] in values,'BAD_CHECKPOINT')
                    continue
                check(time.monotonic()<end,'TIMEOUT')
                data=execute(s,files,peer,values)
                check(time.monotonic()<end,'TIMEOUT')
                check(len(dump(data).encode())<=32768,'RESULT_LIMIT')
                values[s['id']]=data
                check(read(path,65536)==raw and files==snapshot(path,spec),'INPUT_CHANGED')
                paused=i+1==pause_after
                with db:
                    db.execute('UPDATE chains04 SET steps=?, state=? WHERE scope=? AND id=?',
                               (dump({'values':values,'sha':sha256(dump([binding,values]).encode()).hexdigest()}),
                                'READY' if paused else 'CLAIMED',*key))
                if paused:
                    return dict(status='PAUSED',code='CHECKPOINT',completed=len(values),reused=reuse,output=None)
            check(read(path,65536)==raw and files==snapshot(path,spec),'INPUT_CHANGED')
            with db:
                db.execute("UPDATE chains04 SET state='DONE' WHERE scope=? AND id=?",key)
            return dict(status='COMPLETED',code='OK',reused=reuse,completed=len(values),
                        binding=binding,source_sha=hashes,output=values)
    except Exception as exc:
        return dict(status='REVIEW',code=str(exc) if isinstance(exc,Halt) else 'CHAIN_ERROR',output=None)


def main(argv=None):
    parser=argparse.ArgumentParser()
    for name in ('recipe','store','scope','run-id'):
        parser.add_argument('--'+name,required=True)
    parser.add_argument('--pause-after',type=int)
    result=run_chain(**vars(parser.parse_args(argv)))
    print(dump(result))
    return 0 if result['status'] in ('COMPLETED','PAUSED') else 1


if __name__=='__main__':
    raise SystemExit(main())
