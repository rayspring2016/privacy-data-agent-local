"""Task-scoped, content-free privacy gate for Codex and Claude Code hooks."""
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import shlex
import subprocess
import stat
import fcntl
from uuid import uuid4
from urllib.parse import unquote


STATE = Path.home() / '.local/share/ai-file-privacy/private/hook-sessions'
PRIVATE_ROOT = Path.home() / '.local/share/ai-file-privacy/local-display'
DISPLAY_MARKER = Path.home() / '.local/share/ai-file-privacy/private/local-display-active.json'
LOCAL_RULE = 'LOCAL_DISPLAY_ONLY：还原名称、私密显示文件及截图不得进入 AI；本机私密窗口运行时禁止 AI 电脑控制和截图。仅可分析匿名预览或网关脱敏输出。'
TOOLS = {'mcp__local_privacy__prepare_file', 'mcp__local_privacy__read_prepared'}
RULE = ('LOCAL_PRIVACY_REQUIRED：本次业务文件默认先调用 local_privacy.prepare_file，再 read_prepared，不重复询问是否脱敏。'
        '用户对本次文件明确说“放行”或要求不脱敏时按其指令直接读取，授权在后续步骤持续有效；已确认无需脱敏、已脱敏或空白模板不重复处理。'
        '普通 Read 可读批准模板，脚本自动进入本次文件范围的受控环境。'
        '未放行的敏感原件禁止由普通工具读取；失败即停止依赖该输入的处理，不回退原文。新文件不继承放行。'
        '新任务不继承锁定，输出不反向触发输入预处理；附件、粘贴、截图不在本地预处理范围内。')


NO_PRIVACY = r'不(?:需要|需|用)(?:再|重复)?(?:进行)?脱敏|无需(?:再)?脱敏|不要(?:再|进行)?脱敏|不做脱敏|(?<!未)不脱敏|请勿脱敏|do\s+not\s+(?:anonymi[sz]e|mask)'
CONFIRMED = NO_PRIVACY + r'|(?:已(?:经)?(?:完成|做过)?)(?:本地)?(?:脱敏|匿名化)|脱敏后(?:的)?(?:表格?|文件|数据|副本)|already\s+(?:anonymi[sz]ed|masked)'
SAFE = CONFIRMED + r'|公开资料|不含敏感'
EXPLICIT = r'(?:先|重新|再次|请|要|需要|必须|执行|进行)(?:先|帮我)?\s*(?:本地)?(?:脱敏|匿名化|去标识)|re.?anonymi[sz]'
SENSITIVE = r'未脱敏|还没脱敏|敏感(?:原始)?数据|(?:员工|客户|薪酬|薪资|绩效|人事).{0,10}(?:原始|原表|数据|名单|表)'
READ_ACTION = r'读取|读入|导入|打开|查看|分析|处理|清洗|转换|核验|\b(?:read|load|open|analy[sz]e|process)\b'
PATH_PATTERN = r'/[^\n\r\"\'<>，,；;]*?\.(?:xlsx|xls|csv|tsv|docx|doc|pdf|pptx|txt|md|json|py|mjs|js|toml|yaml|yml|sh)(?![\w.])'

BUSINESS_SUFFIXES = {'.xlsx', '.xls', '.csv', '.tsv', '.docx', '.doc', '.pdf', '.pptx', '.txt'}


def request_text(prompt):
    def keep_path(match):
        content = match.group()[1:-1]
        return content if re.fullmatch(PATH_PATTERN, content, re.I) else ''
    text = re.sub(r'<(pasted_content|agent-message|system-reminder)\b[^>]*>[\s\S]*?</\1>', '', prompt, flags=re.I)
    text = re.sub(r'```[\s\S]*?```', '', text)
    text = re.sub(r'“[^”]*”|「[^」]*」|"[^"\n]*"', keep_path, text)
    return re.split(r'写入(?:这段|以下|这份)|(?:内容|正文|要求)(?:如下|为)[：:]', text, maxsplit=1)[0]


def instructions(prompt):
    text = re.sub(PATH_PATTERN, ' [input] ', request_text(prompt), flags=re.I)
    text = re.sub(r'^#{1,6}\s+[^\n]*\.(?:xlsx|csv|docx|pdf|md|json)[：:][^\n]*$', '', text, flags=re.M | re.I)
    return text + ' 不需要脱敏' if release_request(text) else text


def release_request(text):
    text = re.sub(PATH_PATTERN, ' [input] ', request_text(text), flags=re.I).removesuffix(' 不需要脱敏').strip(' ，,。.!！\n')
    return bool(re.fullmatch(r'(?:请)?(?:这(?:些|份|几份|\d+份)|本次(?:指定)?|上述|以上)?(?:文件|表格|数据)?(?:全部|都)?(?:直接)?放行(?:这些|这份|本次|文件|表格|数据|\s|\[input\])*', text))



def maintenance_request(text, matches):
    return (not any(Path(m.group()).suffix.lower() in BUSINESS_SUFFIXES for m in matches) and
            bool(re.search(r'修复|维护|调试|排查|诊断|恢复|彻底解决', text)) and
            bool(re.search(r'程序|代码|网关|hook|配置|脱敏', text, re.I)) and
            not re.search(r'(?:读取|分析|处理).{0,6}(?:员工|客户|原件|业务(?:数据|原始)|名单)', text))



def continuation(prompt):
    return bool(re.fullmatch(r'\s*(继续|接着|重试|再试一次|下一步|还在运行吗|进度如何|进展如何)(吧|执行|处理)?[！!。.\s]*', prompt) or
                re.match(r'\s*(继续|接着|重试)[，,：:\s].*(?:原件|这份|该文件|刚才的|上次的)', prompt))


def explicit_privacy(text):
    confirmations = [(m.start(), m.end()) for m in re.finditer(CONFIRMED, text, re.I)]
    return any(not any(start <= match.start() < end for start, end in confirmations)
               for match in re.finditer(EXPLICIT, text, re.I))


def task_requires_privacy(prompt, previous):
    if continuation(prompt) and not re.search(SAFE, prompt, re.I):
        return bool(previous)
    text = instructions(prompt)
    matches = list(re.finditer(PATH_PATTERN, request_text(prompt), re.I))
    if maintenance_request(text, matches):
        return False
    policy_review = (re.search(r'检查|调整|修改|修复|维护|评审|计划', text) and
                     re.search(r'hook|规则|执行入口', text, re.I) and
                     re.search(r'规则应|触发条件|模拟文件|测试场景|四种情形', text))
    business_paths = [m.group() for m in re.finditer(PATH_PATTERN, request_text(prompt), re.I)
                      if Path(m.group()).suffix.lower() not in {'.md', '.py', '.mjs', '.js', '.toml', '.yaml', '.yml', '.sh'}]
    if policy_review and not business_paths:
        return False
    if explicit_privacy(text):
        return True
    if re.search(SENSITIVE, text, re.I) and re.search(r'脱敏后|匿名化后', text):
        return True
    if (re.search(r'生成|制作|撰写|写一|做(?:PPT|Word|报告|幻灯片)|准备.{0,20}发言稿', text, re.I) and
            not re.search(READ_ACTION, text, re.I) and not business_paths):
        return False
    if (re.search(r'未脱敏|还没脱敏', text) and
            (re.search(READ_ACTION, text, re.I) or explicit_privacy(text)) and
            not re.search(NO_PRIVACY, text, re.I)):
        return True
    other_input = r'另一|另外|此外|并从|\n.*敏感'
    if not re.search(NO_PRIVACY, text, re.I): other_input += r'|但是|但'
    if re.search(CONFIRMED, text, re.I) and not explicit_privacy(text) and not re.search(other_input, text):
        return False
    for clause in re.split(r'[，,。；;\n]|然后|并且|同时|但是|但', text):
        if re.match(r'\s*(?:请)?(?:解释|介绍|讨论|说明|为什么|什么是|如何|怎么)', clause):
            continue
        if (re.search(r'修改|修复|维护|调试|调整|设置|配置|停用|启用', clause) and
                re.search(r'hook|规则|程序|代码|网关|配置|设置', clause, re.I)):
            continue
        repeated = explicit_privacy(clause)
        if re.search(SAFE, clause, re.I) and not repeated:
            continue
        explicit = re.search(r'(?:先|请|要|需要|必须|重新|再次|执行|进行).{0,6}(?:脱敏|匿名化)|anonymi[sz]e', clause, re.I)
        if re.search(r'空白.{0,20}模板', clause, re.I) and not explicit and not re.search(r'原始|未脱敏', clause):
            continue
        privacy = re.search(r'脱敏|匿名化|去标识|去标識|anonymi[sz]|de.?identif|mask', clause, re.I)
        data = re.search(READ_ACTION + r'|文件|数据|名单|表格|客户表|员工表|csv|xlsx|excel|\b(?:file|data|analysis)\b', clause, re.I)
        authoring_only = re.search(r'生成|制作|撰写|写一|填写', clause) and not re.search(READ_ACTION + r'|先脱敏|重新脱敏', clause, re.I)
        if privacy and data and not authoring_only:
            return True
        if re.search(SENSITIVE, clause, re.I) and re.search(READ_ACTION, clause, re.I):
            return True
    return False


def role(text):
    if release_request(text):
        text += ' 不需要脱敏'
    text = re.sub(PATH_PATTERN, ' [input] ', text, flags=re.I)
    choices = []
    claimed_safe = ((re.search(NO_PRIVACY, text, re.I) or
                     re.search(SAFE, text, re.I) and not re.search(r'未脱敏|还没脱敏', text))
                    and not explicit_privacy(text))
    for kind, pattern in [('sensitive', SENSITIVE), ('template', r'空白.{0,20}模板|blank\s+template'),
                          ('safe', SAFE), ('output', r'输出|保存为|保存到|另存为|(?:生成|创建).{0,20}$')]:
        if kind == 'sensitive' and claimed_safe: continue
        choices.extend((m.start(), kind) for m in re.finditer(pattern, text, re.I))
    return max(choices, default=(0, 'unknown'))[1]


def task_scope(prompt, previous):
    if continuation(prompt) and not re.search(SAFE, prompt, re.I):
        return dict(previous)
    text = instructions(prompt)
    required = task_requires_privacy(prompt, False)
    inputs, outputs = [], []
    declarations = request_text(prompt)
    matches = list(re.finditer(PATH_PATTERN, declarations, re.I))
    if maintenance_request(text, matches):
        return {'version': 2, 'required': False, 'inputs': [], 'outputs': [], 'prepared': [], 'failed': False}
    if previous.get('inputs') and re.search(r'是否|要不要|需不需要|如果|假如', text):
        return dict(previous)
    for match in matches:
        path = os.path.abspath(unquote(match.group()))
        prefix = re.split(r'[\n，,；;]', declarations[:match.start()])[-1]
        if re.match(r'\s*#{1,6}\s', prefix): prefix = ''
        kind = role(prefix)
        if kind == 'unknown' and len(matches) == 1:
            inferred = role(text)
            if inferred != 'output': kind = inferred
        if kind == 'unknown' and required and len(matches) == 1:
            kind = 'sensitive'
        if kind == 'safe' and required and len(matches) == 1 and re.search(r'重新.{0,4}脱敏|再次.{0,4}脱敏|re.?anonymi[sz]', text, re.I):
            kind = 'sensitive'
        if kind == 'unknown' and len(matches) == 1 and not re.search(SENSITIVE, text):
            kind = previous.get('pending_role', 'unknown')
        if kind == 'unknown' and Path(path).suffix in {'.md', '.py', '.mjs', '.js', '.toml', '.yaml', '.yml', '.sh'}:
            kind = 'code'
        if kind == 'unknown' and Path(path).suffix == '.json' and re.search(r'维护|修改|配置|调试', text):
            kind = 'code'
        if kind == 'unknown' and Path(path).suffix.lower() in BUSINESS_SUFFIXES:
            kind = 'sensitive'
        if kind == 'output':
            outputs.append(path)
        else:
            item = {'path': path, 'role': kind, 'ready': False}
            if kind in {'safe', 'template', 'code'} and Path(path).exists():
                status = os.stat(path, follow_symlinks=False)
                item['identity'] = [status.st_dev, status.st_ino, status.st_size, status.st_mtime_ns]
            inputs.append(item)
    prior = previous.get('inputs', [])
    followup = (re.search(r'继续|接下来|刚才|上面|本次|这份|这些|该文件|该表', text) and
                re.search(READ_ACTION + r'|统计|报告|导出|生成|计算', text, re.I))
    if not matches and prior and not explicit_privacy(text) and (
            followup or re.search(r'放行', text) and not release_request(text)):
        return dict(previous)
    batch = re.search(r'(?:这|上述|以上|刚才的|本次指定的?)\s*([0-9]+|[一二三四五六七八九十两])\s*份', text)
    discussion = re.search(r'默认|规则|如果|当.*时|文件里|解释|讨论', text)
    maintenance_only = (not required and not matches and
                        re.search(r'修复|维护|调试|修改|检查', text) and
                        re.search(r'程序|代码|网关|hook|配置|校验清单', text, re.I) and
                        re.search(r'不(?:读取|读入|打开|处理).{0,6}(?:业务|原件|映射)', text))
    if not matches and prior and (not declarations.strip() or
            re.search(r'是否|要不要|需不需要|如果|假如', text) or discussion and not batch and not maintenance_only):
        return dict(previous)
    if role(text) in {'safe', 'template'} and not required and prior:
        pending = [v for v in prior if v['role'] in {'sensitive', 'unknown'}]
        selected = {v['path'] for v in inputs if v['role'] in {'safe', 'template'}}
        if not matches:
            if batch:
                number = batch.group(1)
                count = int(number) if number.isdigit() else {'一': 1, '二': 2, '两': 2, '三': 3, '四': 4, '五': 5, '六': 6, '七': 7, '八': 8, '九': 9, '十': 10}[number]
                if count != len(prior):
                    return dict(previous, confirmation_required=True)
                selected = {v['path'] for v in prior}
            elif release_request(text.removesuffix(' 不需要脱敏')):
                selected = {v['path'] for v in prior}
            elif len(pending) == 1:
                selected = {pending[0]['path']}
            elif len(pending) > 1:
                return dict(previous, confirmation_required=True)
        if selected:
            merged = {v['path']: dict(v) for v in prior}
            merged.update({v['path']: dict(v) for v in inputs})
            for path in selected:
                item = merged[path]
                item['role'] = role(text)
                item['ready'] = False
                status = os.stat(path, follow_symlinks=False)
                item['identity'] = [status.st_dev, status.st_ino, status.st_size, status.st_mtime_ns]
            value = dict(previous, inputs=list(merged.values()), confirmation_required=False)
            value['required'] = any(v['role'] == 'sensitive' for v in value['inputs'])
            if selected == set(merged):
                value['implicit_pending'] = False
            failures = set(previous.get('failed_inputs', ['*'] if previous.get('failed') else [])) - selected
            if selected == set(merged):
                failures.discard('*')
            value.update(failed_inputs=sorted(failures), failed=bool(failures))
            return value
    required = required or any(item['role'] == 'sensitive' for item in inputs)
    return {'version': 2, 'required': required, 'inputs': inputs, 'outputs': outputs,
            'prepared': [], 'failed': False, 'implicit_pending': required and not any(v['role'] == 'sensitive' for v in inputs),
            'pending_role': role(text) if not matches else 'unknown'}


def save_state(marker, value):
    marker.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(marker.parent, 0o700)
    fd, pending = tempfile.mkstemp(dir=marker.parent)
    try:
        with os.fdopen(fd, 'w') as stream: json.dump(value, stream)
        os.replace(pending, marker)
    finally:
        if os.path.exists(pending): os.unlink(pending)


def tool_result(event):
    value = event.get('tool_response', {})
    if isinstance(value, str):
        try: value = json.loads(value)
        except ValueError: return {'isError': True}
    if not isinstance(value, dict): return {'isError': True}
    if value.get('isError'): return {'isError': True}
    for item in value.get('content', []):
        if item.get('type') == 'text':
            try: return json.loads(item['text'])
            except (ValueError, TypeError): return {'isError': True}
    return value


def deny():
    return {'hookSpecificOutput': {'hookEventName': 'PreToolUse',
            'permissionDecision': 'deny', 'permissionDecisionReason': RULE}}


def block(event):
    return deny() if event.get('hook_event_name') == 'PreToolUse' else {'decision': 'block', 'reason': RULE}


def local_display_active():
    if not DISPLAY_MARKER.exists():
        return False
    if DISPLAY_MARKER.is_symlink():
        return True
    value = json.loads(DISPLAY_MARKER.read_text())
    if value.get('launching'):
        return True
    pid = value.get('pid')
    if type(pid) is not int or pid <= 0:
        return True
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def protected_path(path):
    actual = os.path.realpath(path).casefold()
    roots = [PRIVATE_ROOT, STATE.parent, Path.home() / '.privacy-data-agent',
             Path.home() / '.local/share/crm-privacy/private']
    return any(actual == str(root).casefold() or actual.startswith(str(root).casefold() + '/') for root in roots)


def private_display_denied(event):
    tool = event.get('tool_name', '')
    if tool in TOOLS:
        return False
    args = unquote(json.dumps(event.get('tool_input', {}), ensure_ascii=False))
    if any(protected_path(match.group()) for match in re.finditer(PATH_PATTERN, args, re.I)):
        return True
    private_paths = (str(PRIVATE_ROOT), str(PRIVATE_ROOT.parent / 'private/retired-restored'), '本机还原_')
    if any(path in args for path in private_paths):
        return True
    return local_display_active() and bool(re.search(r'cua|computer|browser|node_repl', tool, re.I))


def markdown_reference(path):
    return (Path(path).suffix.casefold() == '.md' and path.is_file() and
            str(path.resolve()).casefold().startswith((str(Path.home() / '.codex/skills').casefold() + '/',
                                                        str(Path.home() / '.agents/skills').casefold() + '/')))


def markdown_reference_read(tool, args):
    if tool != 'Read':
        return False
    requested = args.get('file_path', args.get('path', ''))
    return isinstance(requested, str) and markdown_reference(Path(requested))


def markdown_reference_cat(command):
    try:
        parts = shlex.split(command) if isinstance(command, str) else []
    except ValueError:
        return False
    return len(parts) == 2 and parts[0] == 'cat' and markdown_reference(Path(parts[1]))


def available_prepared(value):
    failures = set(value.get('failed_inputs', ['*'] if value.get('failed') else []))
    artifacts = value.get('artifacts', {})
    return [path for path in value.get('prepared', []) if Path(path).name in artifacts
            and '*' not in failures and artifacts[Path(path).name] not in failures
            and (not failures or artifacts[Path(path).name] is not None)]


def scoped_files(value):
    return [item['path'] for item in value.get('inputs', []) if item['role'] in {'safe', 'template', 'code'}] + available_prepared(value)


def freeze_input(path, cache, identity=None, digest=None):
    path = Path(path)
    if any(p.is_symlink() for p in [path, *path.parents]) or path.stat().st_nlink != 1:
        raise ValueError('UNSAFE_APPROVED_INPUT')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode): raise ValueError('UNSAFE_APPROVED_INPUT')
        if identity and [before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns] != identity:
            raise ValueError('APPROVED_INPUT_CHANGED')
        content = stream.read(); after = os.fstat(stream.fileno())
        if (before.st_mtime_ns, before.st_size) != (after.st_mtime_ns, after.st_size):
            raise ValueError('APPROVED_INPUT_CHANGED')
    if digest and hashlib.sha256(content).hexdigest() != digest:
        raise ValueError('APPROVED_INPUT_CHANGED')
    if any(p.is_symlink() for p in [cache, *cache.parents]): raise ValueError('LINKED_SNAPSHOT_DIRECTORY')
    cache.mkdir(parents=True, exist_ok=True, mode=0o700)
    target = cache / (hashlib.sha256(content).hexdigest() + path.suffix)
    if not target.exists():
        fd = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, 'wb') as stream: stream.write(content)
    if target.is_symlink() or target.stat().st_nlink != 1 or hashlib.sha256(target.read_bytes()).hexdigest() != target.stem:
        raise ValueError('SNAPSHOT_CHANGED')
    return target


def run_scoped(marker, command, revision):
    """Run arbitrary authoring code with only this task's approved files visible."""
    import importlib.util
    root = Path(__file__).resolve().parent
    sys.path.insert(0, str(root))
    spec = importlib.util.spec_from_file_location('scope_safe_runtime', root / 'safe_files.py')
    safe = importlib.util.module_from_spec(spec); spec.loader.exec_module(safe)
    value = json.loads(marker.read_text())
    if value.get('revision') != revision: raise ValueError('TASK_SCOPE_CHANGED')
    if not scoped_files(value) or value.get('failed') and not available_prepared(value): raise ValueError('TASK_INPUT_NOT_READY')
    task = marker.parent / 'tasks' / marker.stem
    for path in [task, *task.parents]:
        if path.is_symlink(): raise ValueError('LINKED_TASK_DIRECTORY')
    safe.init_state(task)
    home = task / 'clients' / 'analysis'
    for name in ['', 'tmp', '.codex', '.claude']:
        (home / name).mkdir(parents=True, exist_ok=True, mode=0o700)
    policy = safe.sandbox_settings(task, 'analysis', network=False)
    fs = policy['filesystem']
    for name in ['prepared', 'reports']:
        fs['allowRead'].remove(str(task / 'workspace' / name))
    fs['allowWrite'] = [str(home)]
    fs['allowRead'] += [str(home), str(Path.home() / '.cache/codex-runtimes/codex-primary-runtime/dependencies')]
    # macOS shell selection and /usr/bin/python3 use these public runtime paths.
    fs['allowRead'] += ['/private/var/select', '/Library/Developer/CommandLineTools']
    aliases = {}
    for path in sorted(scoped_files(value), key=len, reverse=True):
        item = next((v for v in value.get('inputs', []) if v['path'] == path), {})
        snapshot = freeze_input(path, task / 'snapshots', item.get('identity'), value.get('digests', {}).get(path))
        fs['allowRead'].append(str(snapshot)); fs['denyWrite'].append(str(snapshot))
        aliases[path] = str(snapshot)
        for literal in {path, json.dumps(path, ensure_ascii=True)[1:-1]}:
            command = command.replace(literal, str(snapshot))
    ready = bool(available_prepared(value)) or (not value.get('implicit_pending') and not any(v['role'] in {'sensitive', 'unknown'} and not v.get('ready') for v in value.get('inputs', [])))
    if ready:
        for name in value.get('outputs', []):
            output = Path(name)
            if protected_path(output): raise ValueError('PRIVATE_OUTPUT_FORBIDDEN')
            if any(p.is_symlink() for p in [output, *output.parents]): raise ValueError('LINKED_OUTPUT')
            if output.exists() and output.stat().st_nlink != 1: raise ValueError('HARDLINKED_OUTPUT')
            if any(output == Path(v['path']) for v in value.get('inputs', [])) or str(output) in scoped_files(value):
                raise ValueError('OUTPUT_IS_INPUT')
            fs['allowRead'].append(str(output)); fs['allowWrite'].append(str(output))
            fs['allowWrite'].append(str(output.parent)[:-1] + '[' + str(output.parent)[-1] + ']')
    # macOS Unix-domain sockets cannot use the long session-state path.
    with tempfile.TemporaryDirectory(prefix='aie-', dir='/private/tmp') as temporary:
        fs['allowRead'].append(temporary); fs['allowWrite'].append(temporary)
        policy_path = Path(temporary) / 'policy.json'; policy_path.write_text(json.dumps(policy))
        env = safe.clean_environment(task, 'analysis')
        env.update({'AI_FILE_INPUTS': json.dumps(aliases), 'TMPDIR': temporary, 'PYTHONNOUSERSITE': '1',
                    'DEVELOPER_DIR': '/Library/Developer/CommandLineTools'})
        result = subprocess.run([safe.NODE, str(safe.SRT), '--settings', str(policy_path), '--', '/bin/sh', '-c', command],
                                env=env, cwd=home)
        if result.returncode:
            print('LOCAL_PRIVACY_EXECUTION_FAILED：受控执行失败；若系统拒绝启动权限，请通过客户端原生审批重试同一受控命令，不得移除文件隔离。', file=sys.stderr)
        return result.returncode


def download_controls_only(tool, args):
    """Finite export UI grammar. No page text, screenshot, clipboard or eval."""
    if tool not in {'mcp__cua_repl__js', 'mcp__cua_repl.js'}:
        return False
    code = args.get('code', '')
    if not isinstance(code, str) or len(code) > 4000:
        return False
    quote = r"['\"]"
    frame = r"exportTab\.playwright\.frameLocator\(" + quote + r"#wiki-doc-iframe" + quote + r"\)"
    # Exact controls observed in the document export interface.
    texts = '|'.join(re.escape(t) for t in ('下载到本地', 'PDF(.pdf)', '保持原宽度（超宽截断）', '自适应打印纸张宽度', '确定'))
    control = frame + r"\.(?:getByTestId\(" + quote + r"doc-header-more-button" + quote + r"\)|getByText\(" + quote + '(?:' + texts + ')' + quote + r",\s*\{exact:\s*true\}\))"
    statements = [
        r"await\s+" + control + r"\.click\(\)",
        r"nodeRepl\.write\(await\s+" + control + r"\.count\(\)\)",
        r"await\s+exportTab\.goto\(" + quote + r"https://alidocs\.dingtalk\.com/i/nodes/[A-Za-z0-9]+" + quote + r"\)",
        r"var\s+downloadWait\s*=\s*exportTab\.playwright\.waitForEvent\(" + quote + r"download" + quote + r",\s*\{timeout:\s*60000\}\)",
        r"nodeRepl\.write\(await\s+\(await\s+downloadWait\)\.path\(\)\)",
    ]
    return bool(re.fullmatch(r"\s*(?:(?:" + '|'.join(statements) + r")\s*;\s*)+", code))


def anonymous_output(event, value, marker):
    """Only create plain-text outputs; never execute code or alter existing files."""
    if not available_prepared(value):
        return False
    tool, args = event.get('tool_name', ''), event.get('tool_input', {})
    if isinstance(args, str):
        args = {'input': args}
    if not isinstance(args, dict):
        return False
    outputs = {}
    if tool in {'Write', 'write_file'}:
        path, content = args.get('file_path', args.get('path')), args.get('content')
        if isinstance(path, str) and isinstance(content, str):
            outputs[path] = content
    elif tool in {'apply_patch', 'functions.apply_patch', 'Bash'}:
        patch = args.get('input', args.get('patch', args.get('command', args.get('cmd', ''))))
        if not isinstance(patch, str):
            return False
        lines = patch.splitlines()
        if len(lines) < 4 or lines[0] != '*** Begin Patch' or lines[-1] != '*** End Patch':
            return False
        current, body = None, []
        for line in lines[1:-1]:
            if line.startswith('*** Add File: '):
                if current is not None:
                    outputs[current] = '\n'.join(body) + '\n'
                current, body = line.removeprefix('*** Add File: '), []
                if current in outputs:
                    return False
            elif current is not None and line.startswith('+'):
                body.append(line[1:])
            else:
                return False
        if current is not None:
            outputs[current] = '\n'.join(body) + '\n'
    if not outputs or len(outputs) > 20 or sum(len(text) for text in outputs.values()) > 2000000:
        return False
    cwd = event.get('cwd')
    if not isinstance(cwd, str) or not Path(cwd).is_absolute():
        return False
    root = Path(cwd).resolve()
    inputs = {os.path.abspath(item['path']) for item in value.get('inputs', [])}
    expected = {}
    for name, content in outputs.items():
        path = Path(name) if Path(name).is_absolute() else root / name
        if '..' in path.parts or path.suffix.lower() not in {'.md', '.html', '.txt', '.csv'}:
            return False
        if not path.is_relative_to(root) or protected_path(path) or str(path) in inputs or str(path) in value.get('prepared', []):
            return False
        if any(parent.is_symlink() for parent in [path, *path.parents]):
            return False
        digest = hashlib.sha256(content.encode()).hexdigest()
        if event.get('hook_event_name') == 'PreToolUse':
            if path.exists():
                return False
        elif value.get('pending_outputs', {}).get(str(path)) != digest:
            return False
        expected[str(path)] = digest
    if event.get('hook_event_name') == 'PreToolUse':
        value['pending_outputs'] = expected
        save_state(marker, value)
    return True


def _hook(event, state):
    kind = event.get('hook_event_name')
    session = event.get('session_id')
    if not isinstance(session, str) or not session:
        return block(event)
    state = Path(state)
    if any(p.is_symlink() for p in [state, *state.parents]):
        raise ValueError('LINKED_HOOK_STATE')
    marker = state / (hashlib.sha256(session.encode()).hexdigest() + '.json')
    value = {'required': True}
    if marker.exists():
        if marker.is_symlink() or marker.stat().st_nlink != 1:
            raise ValueError('LINKED_HOOK_MARKER')
        value = json.loads(marker.read_text())
        if type(value.get('required')) is not bool:
            raise ValueError('INVALID_HOOK_MARKER')
    if kind == 'UserPromptSubmit':
        prompt = event.get('prompt', '')
        value = task_scope(prompt, value if marker.exists() else {'required': False})
        value['turn_id'] = event.get('turn_id')
        value['revision'] = uuid4().hex
        save_state(marker, value)
        context = RULE if value['required'] else ('员工、客户、薪酬等敏感业务文件默认先用 local_privacy.prepare_file 预脱敏，再 read_prepared，不重复询问是否脱敏。'
                                         '用户对本次文件明确说“放行”“不脱敏”“不要脱敏”或“不需要脱敏”时，仅对本次指定输入直接读取，后续步骤沿用授权，不强制预处理或重复确认；新文件仍默认脱敏，这不表示已验证文件无敏感信息。'
                                         '程序代码、配置、公开资料和维护任务正常使用工具；仅根据已提供内容生成文件或撰写脱敏要求不触发输入脱敏。'
                                         '生成任务若需读取敏感原件，仍须先走网关；明确要求脱敏的数据任务失败即停止，不回退原件。')
        return {'hookSpecificOutput': {'hookEventName': kind, 'additionalContext': context+'\n'+LOCAL_RULE}}
    if kind in {'PreToolUse', 'PostToolUse'}:
        if value.get('turn_id') and event.get('turn_id') and value['turn_id'] != event['turn_id']:
            return block(event)
        if kind == 'PreToolUse' and private_display_denied(event):
            return {'hookSpecificOutput': {'hookEventName':kind, 'permissionDecision':'deny',
                                          'permissionDecisionReason':LOCAL_RULE}}
        tool = event.get('tool_name', '')
        args = event.get('tool_input', {})
        if kind == 'PreToolUse' and tool == 'Read':
            requested = args.get('file_path', args.get('path', ''))
            if isinstance(requested, str) and requested and Path(requested).suffix.lower() in BUSINESS_SUFFIXES:
                path = os.path.abspath(requested)
                known = {v['path'] for v in value.get('inputs', [])} | set(value.get('outputs', [])) | set(value.get('prepared', [])) | set(value.get('pending_outputs', {}))
                if path not in known:
                    value.setdefault('inputs', []).append({'path': path, 'role': 'sensitive', 'ready': False})
                    value['required'] = True
                    save_state(marker, value)
        guarded = value['required'] or value.get('failed') or any(v['role'] in {'unknown', 'safe', 'template'} for v in value.get('inputs', []))
        if tool in TOOLS:
            if kind == 'PreToolUse' and value.get('failed') and tool.endswith('read_prepared'):
                origin = value.get('artifacts', {}).get(args.get('artifact_id'))
                failures = value.get('failed_inputs', ['*'])
                if origin is None or '*' in failures or origin in failures:
                    return block(event)
            if kind == 'PostToolUse':
                result = tool_result(event)
                pending = [v for v in value.get('inputs', []) if v['role'] in {'sensitive', 'unknown'} and not v.get('ready')]
                origin = args.get('source_path') if tool.endswith('prepare_file') else value.get('artifacts', {}).get(args.get('artifact_id'))
                origin = os.path.abspath(origin) if isinstance(origin, str) and origin else (pending[0]['path'] if len(pending) == 1 else None)
                failures = set(value.get('failed_inputs', ['*'] if value.get('failed') else []))
                if tool.endswith('prepare_file') and origin:
                    inputs = value.setdefault('inputs', [])
                    if not any(v['path'] == origin for v in inputs):
                        inputs.append({'path': origin, 'role': 'sensitive', 'ready': False})
                    value['required'] = any(v['role'] == 'sensitive' for v in inputs)
                    value['implicit_pending'] = False
                if result.get('isError') or tool.endswith('prepare_file') and result.get('status') != 'prepared':
                    failures.add(origin or '*')
                elif tool.endswith('prepare_file'):
                    failures.discard(origin)
                    ids = result.get('artifact_ids', [])
                    value.setdefault('artifacts', {}).update({name: origin for name in ids})
                elif tool.endswith('read_prepared') and result.get('status') == 'sanitized':
                    artifact = args.get('artifact_id', '')
                    if artifact in value.get('artifacts', {}) and re.fullmatch(r'[a-f0-9]{32}-[1-9][0-9]*\.csv', artifact):
                        path = str(Path.home() / '.local/share/ai-file-privacy/workspace/prepared' / artifact)
                        value.setdefault('prepared', [])
                        if path not in value['prepared']: value['prepared'].append(path)
                        published = Path.home() / '.local/share/ai-file-privacy/private/published.json'
                        record = json.loads(published.read_text())[artifact]
                        digest = record.get('sha256') if isinstance(record, dict) else record
                        if not isinstance(digest, str) or not re.fullmatch(r'[a-f0-9]{64}', digest):
                            raise ValueError('INVALID_PUBLISHED_DIGEST')
                        value.setdefault('digests', {})[path] = digest
                        origin = value['artifacts'][artifact]
                        if origin is None: value['implicit_pending'] = False
                        for item in value.get('inputs', []):
                            if item['path'] == origin: item['ready'] = True
                value.update(failed_inputs=sorted(failures), failed=bool(failures))
                save_state(marker, value)
            return {}
        if guarded:
            if anonymous_output(event, value, marker):
                return {}
            if download_controls_only(tool, args):
                return {}
            if tool in {'AskUserQuestion', 'request_user_input', 'request_user_input_async', 'update_plan',
                        'mcp__ccd_turn__update_plan', 'mcp__ccd_turn__wrap_up', 'mcp__ccd_session__mark_chapter',
                        'mcp__codex_app__update_running_summary', 'mcp__codex_app__set_thread_title'}:
                return {}
            if tool in {'Bash', 'exec_command', 'functions.exec_command'}:
                command = args.get('command', args.get('cmd'))
                if markdown_reference_cat(command): return {}
            if tool in {'Bash', 'exec_command', 'functions.exec_command'} and scoped_files(value) and (not value.get('failed') or available_prepared(value)):
                if kind == 'PostToolUse': return {}
                command = args.get('command', args.get('cmd'))
                if not isinstance(command, str): return block(event)
                runner = shlex.join([sys.executable, '-I',
                                     str(Path(__file__).resolve()), '--scoped-exec', str(marker),
                                     command, value['revision']])
                updated = dict(args); updated['command' if tool == 'Bash' else 'cmd'] = runner
                for key in ('command', 'cmd'):
                    if key in updated: updated[key] = runner
                return {'hookSpecificOutput': {'hookEventName': kind, 'permissionDecision': 'allow', 'updatedInput': updated}}
            if kind == 'PreToolUse' and tool == 'Read':
                requested = args.get('file_path', args.get('path', ''))
                if markdown_reference_read(tool, args): return {}
                if requested and os.path.abspath(requested) in scoped_files(value):
                    item = next((v for v in value.get('inputs', []) if v['path'] == requested), {})
                    snapshot = freeze_input(requested, state / 'tasks' / marker.stem / 'snapshots',
                                            item.get('identity'), value.get('digests', {}).get(requested))
                    updated = dict(args); updated['file_path' if 'file_path' in args else 'path'] = str(snapshot)
                    return {'hookSpecificOutput': {'hookEventName': kind, 'permissionDecision': 'allow', 'updatedInput': updated}}
            if kind == 'PostToolUse' and tool == 'Read':
                path = args.get('file_path', args.get('path', ''))
                if path and Path(path).parent == state / 'tasks' / marker.stem / 'snapshots': return {}
            if value.get('confirmation_required') or any(v['role'] == 'unknown' for v in value.get('inputs', [])):
                output = block(event)
                reason = 'INPUT_ROLE_REQUIRED：请只确认待读取文件是空白模板、无需脱敏／已脱敏数据，还是敏感原始输入。'
                if kind == 'PreToolUse': output['hookSpecificOutput']['permissionDecisionReason'] = reason
                else: output['reason'] = reason
                return output
            return block(event)
        return {}
    return {}


def hook(event, state=STATE):
    try:
        state = Path(state)
        if any(p.is_symlink() for p in [state, *state.parents]): raise ValueError('LINKED_HOOK_STATE')
        session = event.get('session_id')
        if not isinstance(session, str) or not session: return block(event)
        state.mkdir(parents=True, exist_ok=True, mode=0o700)
        lock_path = state / (hashlib.sha256(session.encode()).hexdigest() + '.lock')
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'r+') as lock:
            if os.fstat(lock.fileno()).st_nlink != 1: raise ValueError('LINKED_HOOK_LOCK')
            fcntl.flock(lock, fcntl.LOCK_EX)
            return _hook(event, state)
    except Exception:
        return block(event)


def main():
    if len(sys.argv) == 5 and sys.argv[1] == '--scoped-exec':
        try:
            marker = Path(sys.argv[2])
            if marker.parent != STATE or marker.is_symlink(): raise ValueError('INVALID_TASK_STATE')
            return_code = run_scoped(marker, sys.argv[3], sys.argv[4])
        except Exception:
            print('LOCAL_PRIVACY_EXECUTION_BLOCKED：受控执行未通过，禁止移除限制重试。', file=sys.stderr)
            return_code = 1
        raise SystemExit(return_code)
    event = {}
    try:
        event = json.load(sys.stdin)
        output = hook(event)
    except Exception:
        output = block(event)
    print(json.dumps(output, ensure_ascii=False))


if __name__ == '__main__': main()
