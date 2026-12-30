import subprocess,sys,json
from pathlib import Path
from safe_files import prepare
try:
 if len(sys.argv)>1:source=sys.argv[1]
 else:
  selected=subprocess.run(['/usr/bin/osascript','-e','POSIX path of (choose file with prompt "选择先在本地脱敏的CSV或Excel原件；不要直接上传原件")'],capture_output=True,text=True)
  if selected.returncode:raise SystemExit(0)
  source=selected.stdout.strip()
 print(json.dumps(prepare(Path(source)),ensure_ascii=False))
except Exception:
 print('{"status":"blocked","reason":"LOCAL_PRIVACY_CHECK_FAILED"}');raise SystemExit(1)
