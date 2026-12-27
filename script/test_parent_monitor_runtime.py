"""Only a synthetic parent/child: no real app, audio, account, or network."""
import os, sys, json, subprocess, time, resource, selectors, tempfile, signal
from pathlib import Path
CHILD = r'''
import importlib.util, json, os, resource, sys, threading, time, types
# The monitor does not use tag readers or media.
mock=types.ModuleType('mutagen');mock.File=lambda *a, **k:None;sys.modules['mutagen']=mock
spec=importlib.util.spec_from_file_location('bookbind_test',sys.argv[1])
app=importlib.util.module_from_spec(spec);spec.loader.exec_module(app)
calls={'sleep':0,'parent_checks':0}
s,pp=time.sleep,os.getppid
def sleep(n):
    if threading.current_thread().name=='synthetic-monitor': calls['sleep']+=1
    return s(n)
def parent():
    if threading.current_thread().name=='synthetic-monitor': calls['parent_checks']+=1
    return pp()
app.time.sleep=sleep; app.os.getppid=parent
os.environ['BOOKBIND_PARENT']=str(pp())
t=threading.Thread(target=app.follow_parent,name='synthetic-monitor',daemon=True)
t.start()
print(json.dumps({'pid':os.getpid(),'state':'ready'}),flush=True)
start=resource.getrusage(resource.RUSAGE_SELF);a=time.monotonic()
s(5.15)
end=resource.getrusage(resource.RUSAGE_SELF)
elapsed=time.monotonic()-a
print(json.dumps(dict(calls,elapsed=elapsed,idle_cpu_pct=100*((end.ru_utime+end.ru_stime)-(start.ru_utime+start.ru_stime))/elapsed,peak_rss_bytes=end.ru_maxrss)),flush=True)
# Main thread has no timeout/polling once the sample is complete.
threading.Event().wait()
'''
PARENT = r'''
import subprocess,sys
child=subprocess.Popen([sys.executable,'-c',sys.argv[1],sys.argv[2]],stdin=subprocess.DEVNULL)
sys.stdin.readline()
# synthetic parent exits normally; actual test child must stop.
'''
def run(source):
    parent=subprocess.Popen([sys.executable,'-c',PARENT,CHILD,str(Path(source).resolve())],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,bufsize=0,start_new_session=True)
    sel=selectors.DefaultSelector()
    sel.register(parent.stdout,selectors.EVENT_READ)
    data=b''; lines=[]; childpid=None; complete=False
    def line(timeout):
        nonlocal data
        deadline=time.monotonic()+timeout
        while b'\n' not in data:
            if time.monotonic()>=deadline: raise TimeoutError('synthetic child response timeout')
            if not sel.select(max(0,deadline-time.monotonic())): raise TimeoutError('synthetic child response timeout')
            chunk=os.read(parent.stdout.fileno(),4096)
            if not chunk: return None
            data+=chunk
        result,data=data.split(b'\n',1)
        return json.loads(result)
    try:
        witness=line(4);assert witness and witness['state']=='ready';childpid=witness['pid']
        result=line(7);assert result
        a=time.monotonic()
        parent.stdin.write(b'exit\n'); parent.stdin.close()
        assert parent.wait(3)==0
        # The child inherited the parent's pipe; EOF is proof that it closed its descriptors.
        assert line(3) is None
        result['exit_latency_ms']=(time.monotonic()-a)*1000
        result['child_pid']=childpid
        complete=True
        return result
    finally:
        if parent.poll() is None: parent.terminate(); parent.wait(3)
        # This process group was just created by this fixture.
        if not complete:
            try: os.killpg(parent.pid,signal.SIGTERM)
            except ProcessLookupError: pass
        sel.close();parent.stdout.close(); err=parent.stderr.read();parent.stderr.close()
        if err: print(err.decode(errors='replace'),file=sys.stderr)
if __name__=='__main__':
    source=sys.argv[1]
    result=run(source)
    print(json.dumps(result),flush=True)
    # No time-based cap: Darwin's supported wait should not cycle.
    if sys.platform=='darwin' and (result['sleep'] or result['parent_checks']>3):sys.exit(1)
