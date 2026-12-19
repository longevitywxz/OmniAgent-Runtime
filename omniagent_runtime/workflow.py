"""Resumable oa-delivery/1 execution over a trusted local workspace."""
from contextlib import closing
import csv
import json
import os
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory
from time import monotonic

from .delivery import (FILES, SIDES, aggregate, bounded_read, check_directory, digest,
                       join_tables, json_text, policy_from, read_tables, render)

STAGES = ('read', 'join', 'aggregate', 'render', 'publish')


class WorkflowError(ValueError):
    def __init__(self, code, reason):
        super().__init__(reason)
        self.code = code


def _identity(value):
    if type(value) is not str or not re.fullmatch(r'[\w.-]{1,128}',value):
        raise ValueError('Scope and run ID must be 1–128 letters, digits, underscores, dots or hyphens')
    return value


class WorkflowRuntime:
    def __init__(self, policy_path, *, store, scope):
        self.policy = Path(policy_path).resolve()
        self.store = Path(store).resolve()
        self.scope = _identity(scope)

    def _snapshot(self):
        raw_policy = bounded_read(self.policy, 65536)
        policy = policy_from(raw_policy)
        paths = {name:self.policy.parent / policy['sources'][name] for name in SIDES}
        raws = {name:bounded_read(path, 1048576) for name,path in paths.items()}
        hashes = {name:digest(raw) for name,raw in raws.items()}
        return policy, paths, raws, hashes, digest(raw_policy)

    def run(self, *, run_id, out, pause_after=None, timeout_seconds=30, request=None):
        started = monotonic()
        reused = []
        completed = []
        stage = None

        def receipt(status, code, output=None, reason=None):
            return dict(status=status,code=code,run_id=run_id,stage=stage,output=output,reason=reason,
                        completed_stages=list(completed),reused_stages=list(reused))

        def deadline():
            if monotonic()-started >= timeout_seconds:
                raise WorkflowError('TIMEOUT','Workflow deadline reached; resume with the same run ID')

        def check_current():
            deadline()
            if digest(bounded_read(self.policy,65536)) != policy_hash:
                raise WorkflowError('INPUT_CHANGED','Policy changed since workflow started')
            if any(digest(bounded_read(paths[name],1048576)) != hashes[name] for name in SIDES):
                raise WorkflowError('INPUT_CHANGED','Source changed since workflow started')
            deadline()

        try:
            _identity(run_id)
            if type(timeout_seconds) not in (int,float) or not 0<timeout_seconds<=120:
                raise ValueError('Timeout must be 0–120 seconds')
            if pause_after is not None and (type(pause_after) is not int or not 1<=pause_after<=len(STAGES)):
                raise ValueError('Pause budget must be between 1 and 5 stages')
            if request is not None and request not in ('按策略汇总订单并生成交付报告', 'Build the grouped delivery report using the policy'):
                raise WorkflowError('UNSUPPORTED_REQUEST','Use the documented workflow request')
            raw_out = Path(out)
            if raw_out.is_symlink():
                raise WorkflowError('TARGET_CONFLICT','Delivery path cannot be a symlink')
            out = raw_out.resolve()
            if not out.parent.is_dir():
                raise ValueError('Create the output parent directory before running')
            policy,paths,raws,hashes,policy_hash = self._snapshot()
            if any(p.resolve().is_relative_to(out) for p in [self.policy,self.store,*paths.values()]):
                raise WorkflowError('TARGET_CONFLICT','Delivery directory overlaps the inputs or checkpoint database')
            if self.store in {p.resolve() for p in [self.policy,*paths.values()]}:
                raise WorkflowError('TARGET_CONFLICT','Checkpoint database overlaps an input file')
            target_key=os.path.normcase(str(out))
            binding=json_text(dict(policy=os.path.normcase(str(self.policy)),policy_sha256=policy_hash,sources=hashes,
                                   target=target_key,schema='oa-delivery/1'))
            with closing(sqlite3.connect(self.store,timeout=min(5,timeout_seconds))) as db:
                db.execute('PRAGMA foreign_keys=ON')
                db.execute('CREATE TABLE IF NOT EXISTS workflow04 (id TEXT PRIMARY KEY, owner TEXT NOT NULL, target TEXT NOT NULL UNIQUE, binding TEXT NOT NULL)')
                db.execute('''CREATE TABLE IF NOT EXISTS workflow_step04 (run TEXT, stage TEXT, value TEXT, sha TEXT,
                           PRIMARY KEY(run,stage), FOREIGN KEY(run) REFERENCES workflow04(id))''')
                with db:
                    db.execute('BEGIN IMMEDIATE')
                    existing=db.execute('SELECT owner,binding FROM workflow04 WHERE id=?',(run_id,)).fetchone()
                    if not existing:
                        if out.exists() or db.execute('SELECT 1 FROM workflow04 WHERE target=?',(target_key,)).fetchone():
                            raise WorkflowError('TARGET_CONFLICT','Delivery directory already exists or is reserved')
                        db.execute('INSERT INTO workflow04 VALUES(?,?,?,?)',(run_id,self.scope,target_key,binding))
                    elif existing[0]!=self.scope:
                        raise WorkflowError('SCOPE_DENIED','Run is owned by another scope')
                    elif existing[1]!=binding:
                        raise WorkflowError('INPUT_CHANGED','Workflow policy, source snapshot or target changed')
                values={}
                newly_done=0
                for stage in STAGES:
                    deadline()
                    with db:
                        db.execute('BEGIN IMMEDIATE')
                        row=db.execute('SELECT value,sha FROM workflow_step04 WHERE run=? AND stage=?',(run_id,stage)).fetchone()
                        if row:
                            if digest(row[0].encode())!=row[1]:
                                raise WorkflowError('CHECKPOINT_CHANGED','Checkpoint checksum mismatch')
                            values[stage]=json.loads(row[0])
                            reused.append(stage)
                        else:
                            if stage=='read':value=read_tables(raws,policy,deadline)
                            elif stage=='join':value=join_tables(values['read'],policy,deadline)
                            elif stage=='aggregate':value=aggregate(values['join'],hashes,deadline)
                            elif stage=='render':value=render(values['aggregate'])
                            else:
                                check_current()
                                self._publish(out,values['render'],check_current)
                                value=dict(directory=str(out),files=list(FILES),report=values['aggregate'])
                            encoded=json_text(value)
                            db.execute('INSERT INTO workflow_step04 VALUES(?,?,?,?)',(run_id,stage,encoded,digest(encoded.encode())))
                            values[stage]=value
                            newly_done+=1
                    completed.append(stage)
                    if stage=='publish':
                        check_current()
                        self._check_output(out,values['render'])
                        return receipt('DELIVERED','ALREADY_DELIVERED' if stage in reused else 'MATCH',values[stage])
                    if pause_after is not None and newly_done>=pause_after:
                        return receipt('PAUSED','PAUSED')
        except WorkflowError as exc:
            return receipt('REVIEW',exc.code,reason=str(exc))
        except (OSError,ValueError,UnicodeError,csv.Error,sqlite3.Error,KeyError,TypeError,RecursionError) as exc:
            return receipt('REVIEW','WORKFLOW_ERROR',reason=str(exc))

    @staticmethod
    def _check_output(out, artifacts):
        try:
            check_directory(out,artifacts)
        except (OSError,ValueError,UnicodeError) as exc:
            raise WorkflowError('OUTPUT_CHANGED',str(exc)) from exc

    def _publish(self, out, artifacts, check_current):
        if out.exists() or out.is_symlink():
            # Crash recovery after rename, before the publish checkpoint commit.
            self._check_output(out,artifacts)
            return
        with TemporaryDirectory(prefix='.oa-delivery-',dir=out.parent) as work:
            staged=Path(work)/'complete'
            staged.mkdir()
            for name in FILES:
                with (staged/name).open('wb') as stream:
                    stream.write(artifacts[name].encode('utf-8'))
                    stream.flush()
                    os.fsync(stream.fileno())
            self._check_output(staged,artifacts)
            check_current()
            if out.exists() or out.is_symlink():
                raise WorkflowError('TARGET_CONFLICT','Delivery target appeared during execution')
            staged.rename(out)
