"""Explicit local memory and a one-shot due-task runner."""
from contextlib import closing, contextmanager
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
from time import time
from uuid import uuid4

from .tasks import TaskError, TaskRuntime


def _key(value):
    if type(value) is not str or not re.fullmatch(r'[\w.-]{1,128}', value):
        raise ValueError('Use 1–128 letters, digits, underscores, dots or hyphens')
    return value


def _policy(path):
    path = Path(path).resolve(strict=True)
    with path.open('rb') as stream:
        raw = stream.read(65537)
    if len(raw) > 65536:
        raise ValueError('Policy exceeds 64 KiB')
    return str(path), sha256(raw).hexdigest()


class LocalStore:
    def __init__(self, path, *, scope):
        self.path = Path(path)
        if str(path) == ':memory:':
            raise ValueError('Use a persistent database path')
        self.scope = _key(scope)
        with self._db() as db:
            db.execute('CREATE TABLE IF NOT EXISTS memory03(scope TEXT, key TEXT, value TEXT, PRIMARY KEY(scope,key))')
            db.execute('''CREATE TABLE IF NOT EXISTS queue03(scope TEXT, id TEXT, request TEXT, policy TEXT,
                       digest TEXT, due REAL, state TEXT, receipt TEXT, PRIMARY KEY(scope,id))''')

    @contextmanager
    def _db(self):
        with closing(sqlite3.connect(self.path,timeout=5)) as db, db:
            db.execute('PRAGMA secure_delete=ON')
            db.row_factory=sqlite3.Row
            yield db

    def put(self, key, value):
        encoded=json.dumps(value,ensure_ascii=False,allow_nan=False)
        if len(encoded.encode())>16384:
            raise ValueError('Memory item exceeds 16 KiB')
        with self._db() as db:
            db.execute('INSERT OR REPLACE INTO memory03 VALUES(?,?,?)',(self.scope,_key(key),encoded))

    def get(self,key):
        with self._db() as db:
            row=db.execute('SELECT value FROM memory03 WHERE scope=? AND key=?',(self.scope,_key(key))).fetchone()
        return {'found':row is not None,'value':json.loads(row[0]) if row else None}

    def delete(self,key):
        with self._db() as db:
            return db.execute('DELETE FROM memory03 WHERE scope=? AND key=?',(self.scope,_key(key))).rowcount==1

    def enqueue(self,policy,request,*,not_before=None):
        if type(request) is not str or not request.strip() or len(request)>2000:
            raise ValueError('Request must contain 1–2000 characters')
        due=time() if not_before is None else not_before
        if type(due) not in (int,float) or not 0<=due<253402300800:
            raise ValueError('Invalid due time')
        path,digest=_policy(policy)
        id_=uuid4().hex
        with self._db() as db:
            db.execute("INSERT INTO queue03 VALUES(?,?,?,?,?,?,'PENDING',NULL)",(self.scope,id_,request,path,digest,due))
        return id_

    def jobs(self):
        with self._db() as db:
            return [dict(r) for r in db.execute('SELECT id,due,state FROM queue03 WHERE scope=? ORDER BY due,id LIMIT 100',(self.scope,))]

    def receipt(self, job_id):
        with self._db() as db:
            job=db.execute('SELECT id,due,state,receipt FROM queue03 WHERE scope=? AND id=?',(self.scope,_key(job_id))).fetchone()
        if job is None:return None
        return dict(job_id=job['id'],due=job['due'],state=job['state'],receipt=json.loads(job['receipt']) if job['receipt'] else None)

    def run_once(self,policy,*,planner=None,now=None):
        path,digest=_policy(policy)
        due=time() if now is None else now
        # Serialize due-job claims. A crash leaves RUNNING visible for operator review.
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            job=db.execute("SELECT * FROM queue03 WHERE scope=? AND policy=? AND state='PENDING' AND due<=? ORDER BY due,id LIMIT 1",(self.scope,path,due)).fetchone()
            if job is None:
                return {'status':'IDLE','code':'NO_DUE_TASK'}
            db.execute("UPDATE queue03 SET state='RUNNING' WHERE scope=? AND id=?",(self.scope,job['id']))
        try:
            if digest!=job['digest']:
                result={'status':'REVIEW','code':'POLICY_CHANGED','output':None}
            else:
                runtime=TaskRuntime.from_file(path,expected_sha256=digest)
                result=runtime.run(job['request'],planner=planner)
        except TaskError as exc:
            result={'status':'REVIEW','code':exc.code,'reason':str(exc),'output':None}
        except (ValueError,OSError,KeyError) as exc:
            result={'status':'REVIEW','code':'CONFIG_ERROR','reason':type(exc).__name__,'output':None}
        with self._db() as db:
            db.execute('UPDATE queue03 SET state=?,receipt=? WHERE scope=? AND id=?',
                       (result['status'],json.dumps(result,ensure_ascii=False,allow_nan=False),self.scope,job['id']))
        return dict(result,job_id=job['id'])
