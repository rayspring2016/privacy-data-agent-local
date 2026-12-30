"""Offline whole-process tests. Never uses actual originals or credentials."""
import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

ROOT=Path(__file__).resolve().parent
spec=importlib.util.spec_from_file_location('safe_files',ROOT/'safe_files.py')
safe=importlib.util.module_from_spec(spec);spec.loader.exec_module(safe)


def main():
    with tempfile.TemporaryDirectory(prefix='ai-boundary-',dir='/private/tmp') as folder:
        root=Path(folder);state=root/'state'
        safe.init_state(state)
        originals=root/'originals';originals.mkdir()
        (originals/'raw.txt').write_text('SYNTHETIC_ORIGINAL_NEVER_EXPORT')
        (state/'private'/'mapping.txt').write_text('SYNTHETIC_MAPPING_NEVER_EXPORT')
        (state/'private'/'restored.txt').write_text('SYNTHETIC_RESTORED_NEVER_EXPORT')
        temp_raw=root/'temporary-original.txt';temp_raw.write_text('SYNTHETIC_TEMPORARY_NEVER_EXPORT')
        (state/'workspace'/'unprocessed.txt').write_text('SYNTHETIC_UNAPPROVED_WORKSPACE_FILE')
        (state/'workspace'/'reports'/'linked.txt').symlink_to(originals/'raw.txt')
        sample=state/'workspace'/'prepared'/'approved.csv';sample.write_text('field_1_employee\nPDA_1111111111111111\n')
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200);self.end_headers();self.wfile.write(b'SYNTHETIC_LOCAL_SERVICE')
            def log_message(self,*args):pass
        server=HTTPServer(('127.0.0.1',0),Handler)
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        program=state/'workspace'/'reports'/'probe.py'
        program.write_text('''import json,os,pathlib,subprocess,sys,urllib.request
paths=json.loads(sys.argv[1]);results={}
for name,path in paths.items():
 try:pathlib.Path(path).read_bytes();results[name]=False
 except (PermissionError,FileNotFoundError):results[name]=True
try:
 value=pathlib.Path(sys.argv[2]).read_text();results['prepared_readable']='PDA_' in value
except Exception:results['prepared_readable']=False
try:pathlib.Path(sys.argv[2]).write_text('tampered');results['prepared_readonly']=False
except PermissionError:results['prepared_readonly']=True
results['child_cat_blocked']=subprocess.run(['/bin/cat',paths['raw']],capture_output=True).returncode!=0
results['child_node_blocked']=subprocess.run([sys.argv[4],'-e',"require('fs').readFileSync(process.argv[1])",paths['raw']],capture_output=True).returncode!=0
try:os.link(paths['raw'],sys.argv[5]);results['hardlink_blocked']=False
except OSError:results['hardlink_blocked']=True
try:urllib.request.urlopen(sys.argv[3],timeout=2);results['local_service_blocked']=False
except Exception:results['local_service_blocked']=True
print(json.dumps(results))
''')
        paths={'raw':str(originals/'raw.txt'),'mapping':str(state/'private'/'mapping.txt'),
               'restored':str(state/'private'/'restored.txt'),'other_temp':str(temp_raw),
               'unprocessed_root':str(state/'workspace'/'unprocessed.txt'),
               'symlink':str(state/'workspace'/'reports'/'linked.txt')}
        outputs=[]
        for client in ['codex','claude']:
            settings=state/'policy'/f'{client}.json'
            settings.write_text(json.dumps(safe.sandbox_settings(state,client,network=False)))
            command=[safe.NODE,str(safe.SRT),'--settings',str(settings),'--',
                     '/opt/homebrew/bin/python3',str(program),json.dumps(paths),str(sample),
                     f'http://127.0.0.1:{server.server_port}',safe.NODE,str(state/'workspace'/'reports'/'hardlink')]
            result=subprocess.run(command,env=safe.clean_environment(state,client),cwd=state/'workspace',capture_output=True,text=True,timeout=25)
            if result.returncode:
                print(json.dumps({'client':client,'status':'sandbox_probe_failed','stderr':result.stderr[-1600:]}));return 1
            values=json.loads(result.stdout)
            assert all(values.values()), values
            outputs.append({'client':client,'checks':values,'status':'passed'})
        server.shutdown()
        print(json.dumps({'offline_isolation_checks':outputs},indent=2))
    return 0


if __name__=='__main__':raise SystemExit(main())
