"""Run in a fresh venv. Compare installed public interfaces before, with, after."""
import argparse, hashlib, json, subprocess, sys, tempfile, venv
from pathlib import Path

PROBE = """
from importlib import metadata as m, util
import inspect, hashlib, json
import omniagent as sdk
d=m.distribution('omniagent-evidence')
api={k:str(inspect.signature(getattr(sdk,k))) for k in sdk.__all__ if callable(getattr(sdk,k))}
files={str(f):hashlib.sha256(f.locate().read_bytes()).hexdigest() for f in d.files if str(f).startswith('omniagent/') and f.suffix!='.pyc'}
assert 'omniagent_runtime' not in __import__('sys').modules
assert sdk.calculate(dict(op='sum',values=['1','2']))['result']=='3'
print(json.dumps([{'version':d.version,'dependencies':d.requires,'api':api,'files':files,'scripts':sorted(e.name for e in d.entry_points)},util.find_spec('omniagent_runtime') is not None]))
"""

def check(component, app):
    with tempfile.TemporaryDirectory() as tmp:
        d=Path(tmp)
        venv.create(d, with_pip=True)
        bindir=d/('Scripts' if sys.platform=='win32' else 'bin')
        py=bindir/'python'
        def call(*args):
            return subprocess.run(args,cwd=tmp,capture_output=True,encoding='utf8',errors='replace',check=True).stdout
        def pip(*args):
            call(py,'-I','-m','pip','--disable-pip-version-check',*args)
        def probe(present):
            state,installed=json.loads(call(py,'-I','-B','-c',PROBE))
            assert installed==present
            assert (bindir/('oa-agent.exe' if sys.platform=='win32' else 'oa-agent')).exists()==present
            assert state['scripts']==['oa-check','oa-mcp','oa-rest','omniagent']
            assert not any('omniagent-runtime' in name for name in state['dependencies'])
            assert 'CITATION_KEY_MISMATCH' in call(bindir/'omniagent','demo')
            pip('check')
            return state
        pip('install','--no-index',component)
        before=probe(False)
        pip('install','--no-index',app)
        assert probe(True)==before
        results={}
        for domain in ['shipping','laboratory']:
            sample=Path(__file__).resolve().parents[1]/'examples'/domain/'policy.json'
            raw=call(bindir/'oa-agent','run','--policy',sample,'--task',domain,'--store',d/'app.sqlite')
            out=json.loads(raw)
            assert out['status']=='DELIVERED' and out['verification']['allowed'] and out['output']
            results[domain]=out['code']
        pip('uninstall','-y','omniagent-runtime')
        assert probe(False)==before
        print(json.dumps(dict(files=len(before['files']),sdk=len(before['api']),cli=before['scripts'],
            app=results,after_uninstall='identical',wheel_sha256=hashlib.sha256(app.read_bytes()).hexdigest())))

if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('component',type=Path)
    parser.add_argument('app',type=Path)
    args=parser.parse_args()
    check(args.component.resolve(),args.app.resolve())
