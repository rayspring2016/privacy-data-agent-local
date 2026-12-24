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


INTERPRETER_FILE = Path(__file__).resolve().parent / 'python-interpreter'


def privacy_python():
    """Interpreter for scoped execution. Hooks start under the system python (no pandas/openpyxl),
    so sys.executable is only the last resort: env override, then a pointer file written at deploy."""
    candidates = [os.environ.get('PDA_PYTHON')]
    try:
        candidates.append(INTERPRETER_FILE.read_text().strip())
    except OSError:
        pass
    for candidate in candidates:
        if candidate and os.path.isabs(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return sys.executable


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
    text = re.sub(PATH_PATTERN, ' [input] ', request_text(text), flags=re.I).removesuffix(' 不需要脱敏').strip(' ，,。.!！\n（）()')
    if re.search(r'是否|要不要|需不需要|如果|假如|禁止|不要|不准|请勿|未放行|不放行', text):
        return False
    target = r'(?:这(?:些|份|几份|\d+份)|本次(?:指定)?|上述|以上|该)?(?:文件|表格|数据|简历|输入)?'
    statement = (r'(?:请)?(?:已)?' + target + r'(?:\s*\[input\])*\s*(?:全部|都)?(?:直接)?放行'
                 r'(?:这些|这份|本次|指定|文件|表格|数据|简历|输入|\s|\[input\])*')
    return any(re.fullmatch(statement, clause.strip(' （）()'))
               for clause in re.split(r'[，,。；;\n]', text))



WHOLE_TASK_RELEASE = (r'(?:本次|这次)(?:指定|已指定)?(?:的)?(?:这些|这几份|全部)?(?:文件|表格|数据|输入)?'
                      r'(?:全部|都|均)?(?:先|再)?(?:就)?(?:不用|不需要|无需|不做|不要|不)(?:再)?(?:进行)?脱敏(?:吧|了)?')


def whole_task_release(prompt):
    """Only a message that *leads* with "本次/这次 … 不脱敏" releases this task's pending inputs.

    Quotes, pasted blocks and code fences are dropped first, so a discussed or quoted
    instruction never qualifies. Any exception or negation after the statement keeps the lock.
    """
    text = request_text(prompt).strip()
    match = re.match(r'^(?:' + WHOLE_TASK_RELEASE + r')(?=[，,。；;！!\s]|$)', text)
    if not match:
        return False
    return not re.search(r'但是|但|不过|除了|仅(?:仅)?|只有|不要放行|不准|禁止|请勿|不要', text[match.end():])


def maintenance_request(text, matches):
    # A prohibition on reading originals is a maintenance boundary, not a data-read request.
    actions = re.sub(r'(?:不|不要|禁止|不再)(?:读取|读入|打开|处理|分析)'
                     r'(?:(?!同时|然后|并且|并读取|并分析|但)[^，,。；;\n])*', '', text)
    return (not any(Path(m.group()).suffix.lower() in BUSINESS_SUFFIXES for m in matches) and
            bool(re.search(r'修复|维护|调试|排查|诊断|恢复|彻底解决', text)) and
            bool(re.search(r'程序|代码|网关|hook|配置|脱敏', text, re.I)) and
            not re.search(r'(?:读取|分析|处理).{0,6}(?:员工|客户|原件|业务(?:数据|原始)|名单)', actions))



def independent_code_request(text, matches):
    # Writing generic code is a new task even if it mentions "if/default/rules";
    # any reference to prior files or business data keeps the previous scope.
    return (not matches and
            bool(re.search(r'写|编写|生成|实现|创建', text)) and
            bool(re.search(r'脚本|代码|函数|程序|命令|正则', text)) and
            not re.search(r'继续|接下来|刚才|上面|本次|这份|这些|该文件|该表|上述|以上|员工|客户|薪资|工资|名单|原件|业务|脱敏|放行', text))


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
    prior_by_path = {v['path']: v for v in previous.get('inputs', [])}
    if maintenance_request(text, matches):
        return {'version': 2, 'required': False, 'inputs': [], 'outputs': [], 'prepared': [], 'failed': False}
    if independent_code_request(text, matches):
        return {'version': 2, 'required': False, 'inputs': [], 'outputs': [], 'prepared': [], 'failed': False}
    if previous.get('inputs') and re.search(r'是否|要不要|需不需要|如果|假如', text):
        return dict(previous)
    for match in matches:
        path = os.path.abspath(unquote(match.group()))
        prefix = re.split(r'[\n，,；;]', declarations[:match.start()])[-1]
        if re.match(r'\s*#{1,6}\s', prefix): prefix = ''
        kind = role(prefix)
        if kind == 'unknown' and len(matches) > 1:
            # A release written after the path ("a.xlsx 不需要脱敏，...另存为 out.xlsx") applies to that
            # path only; the clause is cut at the next path so it cannot spill onto another file.
            following = next((m.start() for m in matches if m.start() > match.start()), len(declarations))
            trailing = re.split(r'[\n，,；;]', declarations[match.end():following])[0]
            if role(trailing) == 'safe': kind = 'safe'
        if kind == 'unknown' and len(matches) == 1:
            inferred = role(text)
            if inferred != 'output': kind = inferred
        following = next((m.start() for m in matches if m.start() > match.start()), len(declarations))
        trailing = re.split(r'[\n，,；;]', declarations[match.end():following])[0]
        prior_item = prior_by_path.get(path)
        if (kind == 'unknown' and prior_item and
                prior_item['role'] in {'safe', 'template', 'code'} and
                not explicit_privacy(prefix + trailing)):
            # Preserve the original approval identity; a follow-up must never re-pin changed bytes.
            inputs.append(dict(prior_item))
            continue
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
        if kind in {'safe', 'template', 'code'} and not os.path.lexists(path):
            # "写到 report.md": a file that does not exist yet is an output, never an approved input.
            kind = 'output'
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
    if whole_task_release(prompt) and prior and not matches and not explicit_privacy(text):
        merged = {v['path']: dict(v) for v in prior}
        for item in merged.values():
            item['role'] = 'safe'
            item['ready'] = False
            try:
                status = os.stat(item['path'], follow_symlinks=False)
                item['identity'] = [status.st_dev, status.st_ino, status.st_size, status.st_mtime_ns]
            except OSError:
                pass
        return dict(previous, inputs=list(merged.values()), required=False, confirmation_required=False,
                    failed_inputs=[], failed=False, implicit_pending=False)
    if not matches and prior and not explicit_privacy(text) and role(text) not in {'safe', 'template'} and (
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
            elif (release_request(text.removesuffix(' 不需要脱敏')) and
                  not re.search(r'这份|该(?:文件|表格|简历)|这(?:个|一份)', text)):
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
    if inputs and prior and (followup or any(v['path'] in prior_by_path for v in inputs)):
        merged = {v['path']: v for v in inputs}
        for item in prior:
            merged.setdefault(item['path'], dict(item))
        value = dict(previous, inputs=list(merged.values()),
                     outputs=list(dict.fromkeys(previous.get('outputs', []) + outputs)))
        value['required'] = any(v['role'] == 'sensitive' for v in value['inputs'])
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


BENIGN_READ_ERRORS = {'INVALID_PAGE', 'INVALID_ARGUMENTS', 'INVALID_ARTIFACT'}


def gateway_error_code(event):
    """The gateway's fixed error code from a failed tool response (never any other text)."""
    value = event.get('tool_response', {})
    if isinstance(value, str):
        text = value
    elif isinstance(value, dict):
        text = ' '.join(str(item.get('text', '')) for item in value.get('content', []) if isinstance(item, dict))
    else:
        return None
    found = re.search(r'错误码：([A-Z][A-Z_]{3,40})', text)
    return found.group(1) if found else None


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
    if not os.path.lexists(path):
        raise ValueError('APPROVED_INPUT_MISSING')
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
        identity, digest = pinned_identity(value, path)
        snapshot = freeze_input(path, task / 'snapshots', identity, digest)
        fs['allowRead'].append(str(snapshot)); fs['denyWrite'].append(str(snapshot))
        aliases[path] = str(snapshot)
        for literal in {path, json.dumps(path, ensure_ascii=True)[1:-1]}:
            command = command.replace(literal, str(snapshot))
    ready = bool(available_prepared(value)) or (not value.get('implicit_pending') and not any(v['role'] in {'sensitive', 'unknown'} and not v.get('ready') for v in value.get('inputs', [])))
    generated = [name for name in value.get('generated_outputs', {}) if generated_output_matches(Path(name), value)]
    declared = declared_generated_outputs(value) if ready else []
    if ready:
        for name in set(value.get('outputs', [])) | set(generated) | set(declared):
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
        if result.returncode == 0 and (generated or declared):
            # Serialize the digest update without locking prompts during a long-running command.
            fd = os.open(marker.with_suffix('.lock'), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, 'r+') as lock:
                if os.fstat(lock.fileno()).st_nlink != 1: raise ValueError('LINKED_HOOK_LOCK')
                fcntl.flock(lock, fcntl.LOCK_EX)
                current = json.loads(marker.read_text())
                if current.get('revision') != revision: raise ValueError('TASK_SCOPE_CHANGED')
                for name in set(generated) | {name for name in declared if Path(name).exists()}:
                    output = Path(name)
                    if any(p.is_symlink() for p in [output, *output.parents]) or output.stat().st_nlink != 1:
                        raise ValueError('UNSAFE_GENERATED_OUTPUT')
                    if name in declared:
                        validate_export(output)
                    current['generated_outputs'][name] = hashlib.sha256(output.read_bytes()).hexdigest()
                save_state(marker, current)
        if result.returncode:
            print('LOCAL_PRIVACY_EXECUTION_FAILED：受控执行失败；若系统拒绝启动权限，请通过客户端原生审批重试同一受控命令，不得移除文件隔离。\n' + ISOLATION_HINT, file=sys.stderr)
        return result.returncode


ISOLATION_HINT = ('提示：受控环境只能读取本次已批准文件；命令中请直接写该文件的绝对路径（会自动替换为批准的快照），'
                  '不要用相对路径、cd 或变量拼接。读取未批准文件仍会被拒绝。')
NATIVE_APPROVAL_HINT = '提示：外层权限不足。请通过客户端原生审批（require_escalated）重试同一条受控命令；内层文件隔离保持开启，不得关闭。'

CODE_SUFFIXES = {'.py', '.js', '.mjs', '.ts', '.sh', '.toml', '.yaml', '.yml', '.cfg', '.ini', '.md', '.html', '.css'}
SHELL_META = re.compile(r'[;&|<>`$\n\r\\*?\[\]{}~]')
CONTENT_FREE_GIT = {'status', 'log', 'branch', 'rev-parse', 'ls-files'}


def _watched_paths(value):
    """Originals and failed inputs of the running task; everything else is not business data."""
    watched = {os.path.realpath(v['path']) for v in value.get('inputs', []) if v['role'] != 'code'}
    watched |= {os.path.realpath(p) for p in value.get('failed_inputs', [])}
    return watched


def _plain_code_file(raw, cwd, watched):
    """True only for an existing regular code-suffix file that is not a watched original or private state."""
    try:
        path = Path(raw) if os.path.isabs(raw) else Path(cwd or '.') / raw
        real = os.path.realpath(path)
        return (Path(real).suffix.lower() in CODE_SUFFIXES and Path(real).is_file() and real not in watched
                and not protected_path(real) and Path(real).stat().st_nlink == 1)
    except OSError:
        return False


def _clean_directory(raw, cwd, watched):
    """A directory whose listing cannot name an in-flight original or any business-suffix file."""
    try:
        real = os.path.realpath(Path(raw) if os.path.isabs(raw) else Path(cwd or '.') / raw)
        folder = Path(real)
        if not folder.is_dir() or protected_path(real):
            return False
        if any(w == real or w.startswith(real + os.sep) for w in watched):
            return False
        return not any(child.suffix.lower() in BUSINESS_SUFFIXES for child in folder.iterdir())
    except OSError:
        return False


def static_code_inspection(tool, args, value, cwd):
    """Read-only program-code inspection that cannot reach the in-flight business files.

    Deliberately narrow: one simple command, no shell metacharacters, every path argument a plain code
    file. Anything that executes code, recurses, or could touch a business file stays on the gateway path."""
    watched = _watched_paths(value)
    if tool == 'Read':
        requested = args.get('file_path', args.get('path', ''))
        return isinstance(requested, str) and bool(requested) and _plain_code_file(requested, cwd, watched)
    if tool not in {'Bash', 'exec_command', 'functions.exec_command'}:
        return False
    command = args.get('command', args.get('cmd'))
    if not isinstance(command, str) or SHELL_META.search(command):
        return False
    try:
        words = shlex.split(command)
    except ValueError:
        return False
    if not words:
        return False
    name, rest = words[0], words[1:]
    flags = [w for w in rest if w.startswith('-')]
    positional = [w for w in rest if not w.startswith('-')]
    if name == 'git':
        if not rest or rest[0] in {'-c', '--exec-path'} or '-c' in flags or any(f.startswith(('--ext-diff', '--output', '--exec')) for f in flags):
            return False
        sub, tail = rest[0], [w for w in rest[1:] if not w.startswith('-')]
        if sub in CONTENT_FREE_GIT:
            return not any(f in {'-p', '--patch'} for f in flags)
        if sub in {'diff', 'show'}:
            stat_only = any(f in {'--stat', '--name-only', '--name-status', '--shortstat', '--numstat'} for f in flags)
            return stat_only or bool(tail) and all(_plain_code_file(w, cwd, watched) for w in tail)
        return False
    if name == 'sed':
        return (len(rest) == 3 and rest[0] == '-n' and re.fullmatch(r'\d+(?:,\d+)?p', rest[1]) is not None
                and _plain_code_file(rest[2], cwd, watched))
    if name in {'cat', 'head', 'tail', 'wc', 'stat', 'file'}:
        if any(re.fullmatch(r'-[A-Za-z]*[fF][A-Za-z]*', f) for f in flags) and name == 'tail':
            return False
        files = [w for w in positional if not re.fullmatch(r'\d+', w)]
        return bool(files) and all(_plain_code_file(w, cwd, watched) for w in files)
    if name == 'grep':
        # No recursion, no pattern files; the first positional is the pattern.
        if any(re.fullmatch(r'-[A-Za-z]*[rRf][A-Za-z]*', f) or f.startswith(('--recursive', '--file', '--include', '--exclude')) for f in flags):
            return False
        files = positional[1:]
        return bool(positional) and bool(files) and all(_plain_code_file(w, cwd, watched) for w in files)
    if name == 'ls':
        if any(re.fullmatch(r'-[A-Za-z]*R[A-Za-z]*', f) for f in flags) or '--recursive' in flags:
            return False
        return bool(positional) and all(_plain_code_file(w, cwd, watched) or _clean_directory(w, cwd, watched)
                                         for w in positional)
    return False


# Flags that change what the launched Claude may do or see; the launcher's own sandbox is untouched.
CLAUDE_WIDENING_FLAGS = {'--add-dir', '--settings', '--setting-sources', '--mcp-config', '--plugin-dir', '--tools',
                         '--allowedtools', '--allowed-tools', '--disallowedtools', '--disallowed-tools',
                         '--permission-mode', '--dangerously-skip-permissions', '--allow-dangerously-skip-permissions',
                         '--append-system-prompt', '--system-prompt', '--system-prompt-file', '--safe-mode',
                         '--disable-slash-commands', '--strict-mcp-config', '--agents', '--add-dir='}


def trusted_claude_launcher(tool, args):
    """Exactly `<privacy python> [-I] <this dir>/safe_files.py launch claude [safe flags / prompt]`.

    That launcher starts Claude inside its own OS sandbox (anonymised workspace only, Anthropic domains only,
    no originals or mappings), so a sensitive task may call it. Nothing else about Claude is opened up."""
    if tool not in {'Bash', 'exec_command', 'functions.exec_command'}:
        return False
    command = args.get('command', args.get('cmd'))
    if not isinstance(command, str) or SHELL_META.search(command):
        return False
    try:
        words = shlex.split(command)
    except ValueError:
        return False
    if len(words) < 4 or os.path.realpath(words[0]) != os.path.realpath(privacy_python()):
        return False
    index = 2 if words[1] == '-I' else 1
    script = Path(__file__).resolve().parent / 'safe_files.py'
    if len(words) < index + 3 or os.path.realpath(words[index]) != str(script) or words[index + 1:index + 3] != ['launch', 'claude']:
        return False
    return not any(w.startswith('-') and w.split('=')[0].lower() in CLAUDE_WIDENING_FLAGS for w in words[index + 3:])


def pinned_identity(value, path):
    """Approved business files stay pinned to what the user approved; code files are the thing being
    maintained, so they are frozen as they are now instead of failing after every edit."""
    item = next((v for v in value.get('inputs', []) if v['path'] == path), {})
    if item.get('role') == 'code':
        return None, None
    if path in value.get('generated_outputs', {}):
        return None, value['generated_outputs'][path]
    return item.get('identity'), value.get('digests', {}).get(path)


def trusted_local_restore_launcher(tool, args, value):
    if tool not in {'Bash', 'exec_command', 'functions.exec_command'} or type(args) is not dict:
        return False
    command = args.get('command', args.get('cmd'))
    if type(command) is not str or SHELL_META.search(command):
        return False
    try:
        words = shlex.split(command)
        if len(words) > 1 and words[1] == '-I':
            words.pop(1)
        names_mode = len(words) == 5 and words[-1] == '--names'
        roles_mode = len(words) == 5 and words[-1] == '--roles'
        if names_mode or roles_mode:
            words.pop()
        launcher = Path(__file__).resolve().parent / 'local_restore_excel.py'
        if (len(words) != 4 or os.path.realpath(words[0]) != os.path.realpath(privacy_python())
                or words[1] != str(launcher) or words[2] != '--job' or launcher.is_symlink()
                or hashlib.sha256(launcher.read_bytes()).hexdigest() != 'bdf839018b3a2828d08df2cde2d4527caa75f121c402b89181a619a71c3f5f44'):
            return False
        job = Path(words[3])
        if not job.is_absolute() or not job.name.endswith('.restore-job.json') or not generated_output_matches(job, value):
            return False
        spec = json.loads(job.read_text())
        if type(spec) is not dict or set(spec) not in ({'source', 'sha256'}, {'source', 'sha256', 'roster'}) or type(spec['source']) is not str:
            return False
        if roles_mode and 'roster' not in spec:
            return False
        if 'roster' in spec:
            roster = spec['roster']
            if (not (names_mode or roles_mode) or type(roster) is not dict or set(roster) != {'path', 'artifact_id'}
                    or type(roster['path']) is not str or not Path(roster['path']).is_absolute()
                    or Path(roster['path']).suffix.lower() != '.xlsx' or protected_path(roster['path'])
                    or type(roster['artifact_id']) is not str
                    or roster['artifact_id'] not in {Path(path).name for path in available_prepared(value)}
                    or value.get('artifacts', {}).get(roster['artifact_id']) != roster['path']):
                return False
        source = Path(spec['source'])
        return (source.is_absolute() and source.suffix.lower() == '.xlsx'
                and generated_output_matches(source, value)
                and spec['sha256'] == value['generated_outputs'].get(str(source)))
    except (OSError, ValueError):
        return False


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


def generated_output_matches(path, value):
    """Only trust a tool-confirmed output whose bytes and path still match."""
    digest = value.get('generated_outputs', {}).get(str(path))
    if not digest or protected_path(path) or str(path) in _watched_paths(value):
        return False
    if any(p.is_symlink() for p in [path, *path.parents]):
        return False
    return path.is_file() and path.stat().st_nlink == 1 and hashlib.sha256(path.read_bytes()).hexdigest() == digest


def declared_generated_outputs(value):
    outputs = set()
    for name in value.get('generated_outputs', {}):
        manifest = Path(name)
        if not name.endswith('.outputs.json') or not generated_output_matches(manifest, value):
            continue
        if manifest.stat().st_size > 65536:
            raise ValueError('INVALID_EXPORT_MANIFEST')
        spec = json.loads(manifest.read_text())
        if type(spec) is not dict or set(spec) != {'outputs'} or type(spec['outputs']) is not list or not 1 <= len(spec['outputs']) <= 20:
            raise ValueError('INVALID_EXPORT_MANIFEST')
        for filename in spec['outputs']:
            if (type(filename) is not str or not filename or Path(filename).name != filename
                    or '/' in filename or '\\' in filename or Path(filename).suffix.lower() not in {'.xlsx', '.pptx', '.png'}):
                raise ValueError('INVALID_EXPORT_MANIFEST')
            output = manifest.parent / filename
            if (protected_path(output) or str(output) in _watched_paths(value)
                    or str(output) in scoped_files(value)
                    or any(parent.is_symlink() for parent in [output, *output.parents])
                    or output.exists() and not generated_output_matches(output, value)):
                raise ValueError('UNSAFE_EXPORT_OUTPUT')
            if str(output) in outputs:
                raise ValueError('DUPLICATE_EXPORT_OUTPUT')
            outputs.add(str(output))
    return sorted(outputs)


def validate_export(path):
    if path.suffix.lower() == '.png':
        with path.open('rb') as stream:
            if stream.read(8) != b'\x89PNG\r\n\x1a\n':
                raise ValueError('INVALID_EXPORT_FORMAT')
        return
    import zipfile
    try:
        with zipfile.ZipFile(path) as archive:
            expected = 'xl/workbook.xml' if path.suffix.lower() == '.xlsx' else 'ppt/presentation.xml'
            if not {'[Content_Types].xml', expected}.issubset(archive.namelist()) or archive.testzip() is not None:
                raise ValueError('INVALID_EXPORT_FORMAT')
    except zipfile.BadZipFile:
        raise ValueError('INVALID_EXPORT_FORMAT') from None


def updated_output(path, lines, value):
    if not generated_output_matches(path, value):
        raise ValueError('UNVERIFIED_GENERATED_OUTPUT')
    text = path.read_text()
    result, old, new = text.splitlines(), [], []
    def apply_hunk():
        if not old:
            raise ValueError('EMPTY_OUTPUT_HUNK')
        starts = [i for i in range(len(result) - len(old) + 1) if result[i:i + len(old)] == old]
        if len(starts) != 1:
            raise ValueError('AMBIGUOUS_OUTPUT_HUNK')
        result[starts[0]:starts[0] + len(old)] = new
    for line in lines:
        if line.startswith('@@'):
            if old or new:
                apply_hunk(); old, new = [], []
        elif line.startswith((' ', '-', '+')):
            if line[0] != '+': old.append(line[1:])
            if line[0] != '-': new.append(line[1:])
        else:
            raise ValueError('UNSUPPORTED_OUTPUT_PATCH')
    apply_hunk()
    return '\n'.join(result) + ('\n' if text.endswith('\n') else '')


def output_tool_failed(event):
    """Authoring tools may return ordinary text; gateway JSON parsing does not apply."""
    response = event.get('tool_response', {})
    if isinstance(response, str):
        try:
            response = json.loads(response)
        except ValueError:
            return False
    return isinstance(response, dict) and bool(
        response.get('isError') or response.get('exit_code') not in {None, 0}
        or response.get('status') in {'error', 'failed'})


def anonymous_output(event, value, marker):
    """Create text outputs or revise verified outputs from this session, never arbitrary files."""
    guarded = value.get('required') or value.get('failed') or any(v['role'] in {'unknown', 'safe', 'template'} for v in value.get('inputs', []))
    if guarded and not available_prepared(value):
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
        current, body, operation = None, [], None
        for line in [*lines[1:-1], '*** Finish']:
            if line.startswith(('*** Add File: ', '*** Update File: ')) or line == '*** Finish':
                if current is not None:
                    if operation == 'Add':
                        if not all(v.startswith('+') for v in body): return False
                        outputs[current] = '\n'.join(v[1:] for v in body) + '\n'
                    elif event.get('hook_event_name') == 'PostToolUse':
                        outputs[current] = None
                    else:
                        path = Path(current) if Path(current).is_absolute() else Path(event.get('cwd', '')) / current
                        try: outputs[current] = updated_output(path, body, value)
                        except (ValueError, OSError): return False
                if line == '*** Finish': break
                operation, current = line[4:].split(' File: ', 1)
                body = []
                if current in outputs:
                    return False
                if operation == 'Add' and (Path(current) if Path(current).is_absolute() else Path(event.get('cwd', '')) / current).exists() and event.get('hook_event_name') == 'PreToolUse':
                    return False
            elif current is not None:
                body.append(line)
            else:
                return False
    if not outputs or len(outputs) > 20 or sum(len(text or '') for text in outputs.values()) > 2000000:
        return False
    cwd = event.get('cwd')
    if not isinstance(cwd, str) or not Path(cwd).is_absolute():
        return False
    root = Path(cwd).resolve()
    inputs = {os.path.abspath(item['path']) for item in value.get('inputs', [])}
    expected = {}
    for name, content in outputs.items():
        path = Path(name) if Path(name).is_absolute() else root / name
        if '..' in path.parts or path.suffix.lower() not in {'.md', '.html', '.txt', '.csv', '.json', '.py', '.js', '.mjs'}:
            return False
        if not path.is_relative_to(root) or protected_path(path) or str(path) in inputs or str(path) in value.get('prepared', []):
            return False
        if any(parent.is_symlink() for parent in [path, *path.parents]):
            return False
        digest = (value.get('pending_outputs', {}).get(str(path)) if content is None
                  else hashlib.sha256(content.encode()).hexdigest())
        if event.get('hook_event_name') == 'PreToolUse':
            if path.exists() and not generated_output_matches(path, value):
                return False
        elif value.get('pending_outputs', {}).get(str(path)) != digest:
            return False
        elif (output_tool_failed(event) or not digest or not path.is_file() or path.stat().st_nlink != 1
              or hashlib.sha256(path.read_bytes()).hexdigest() != digest):
            return False
        expected[str(path)] = digest
    if event.get('hook_event_name') == 'PreToolUse':
        value.setdefault('pending_outputs', {}).update(expected)
    else:
        value.setdefault('generated_outputs', {}).update(expected)
        for path in expected: value.get('pending_outputs', {}).pop(path, None)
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
        generated = value.get('generated_outputs', {})
        value = task_scope(prompt, value if marker.exists() else {'required': False})
        if generated: value['generated_outputs'] = generated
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
                known = {v['path'] for v in value.get('inputs', [])} | set(value.get('outputs', [])) | set(value.get('prepared', []))
                if generated_output_matches(Path(path), value): known.add(path)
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
                if (result.get('isError') and tool.endswith('read_prepared')
                        and gateway_error_code(event) in BENIGN_READ_ERRORS):
                    pass   # a bad page/argument request reached no data; it must not lock the whole task
                elif result.get('isError') or tool.endswith('prepare_file') and result.get('status') != 'prepared':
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
        if trusted_local_restore_launcher(tool, args, value):
            if kind == 'PostToolUse' or tool == 'Bash':
                return {}
            updated = dict(args, sandbox_permissions='require_escalated',
                           justification='是否允许调用本机隐私处理程序？仅处理本次已核验文件，实名内容和映射不进入AI；只返回受保护文件位置或匿名角色信息。')
            updated.pop('prefix_rule', None)
            return {'hookSpecificOutput': {'hookEventName': kind, 'permissionDecision': 'allow', 'updatedInput': updated}}
        if guarded:
            if anonymous_output(event, value, marker):
                return {}
            if download_controls_only(tool, args):
                return {}
            if kind == 'PreToolUse' and static_code_inspection(tool, args, value, event.get('cwd')):
                return {}
            if trusted_claude_launcher(tool, args):
                if kind == 'PostToolUse' or tool == 'Bash':
                    return {}
                updated = dict(args)      # command unchanged; the client's native approval lets the inner sandbox start
                updated['sandbox_permissions'] = 'require_escalated'
                updated['justification'] = '是否允许启动受控 Claude？它在独立文件隔离中运行，只能读取已脱敏产物。'
                updated.pop('prefix_rule', None)
                return {'hookSpecificOutput': {'hookEventName': kind, 'permissionDecision': 'allow', 'updatedInput': updated}}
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
                runner = shlex.join([privacy_python(), '-I',
                                     str(Path(__file__).resolve()), '--scoped-exec', str(marker),
                                     command, value['revision']])
                updated = dict(args); updated['command' if tool == 'Bash' else 'cmd'] = runner
                for key in ('command', 'cmd'):
                    if key in updated: updated[key] = runner
                if tool in {'exec_command', 'functions.exec_command'}:
                    # Native approval for the scoped launch; file isolation inside stays on.
                    updated['sandbox_permissions'] = 'require_escalated'
                    updated['justification'] = '是否允许启动本次受控执行？文件隔离保持开启，仅可读取本次批准输入并写入声明输出。'
                    updated.pop('prefix_rule', None)
                return {'hookSpecificOutput': {'hookEventName': kind, 'permissionDecision': 'allow', 'updatedInput': updated}}
            if kind == 'PreToolUse' and tool == 'Read':
                requested = args.get('file_path', args.get('path', ''))
                if markdown_reference_read(tool, args): return {}
                if requested and (os.path.abspath(requested) in scoped_files(value) or generated_output_matches(Path(requested), value)):
                    identity, digest = pinned_identity(value, requested)
                    snapshot = freeze_input(requested, state / 'tasks' / marker.stem / 'snapshots', identity, digest)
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
        if not guarded:
            anonymous_output(event, value, marker)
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
        except Exception as error:
            # Only fixed internal tokens are named; paths, commands and exception text never are.
            token = error.args[0] if type(error) is ValueError and len(error.args) == 1 and type(error.args[0]) is str else ''
            if re.fullmatch(r'[A-Z][A-Z_]{3,40}', token):
                reason = token
            elif isinstance(error, PermissionError):
                reason = 'OS_PERMISSION_DENIED'      # e.g. launched without the client's native approval
            elif isinstance(error, FileNotFoundError):
                reason = 'FILE_NOT_FOUND'
            else:
                reason = 'UNEXPECTED_ERROR'
            print(f'LOCAL_PRIVACY_EXECUTION_BLOCKED：受控执行未通过，禁止移除限制重试。原因：{reason}'
                  + ('\n' + NATIVE_APPROVAL_HINT if reason == 'OS_PERMISSION_DENIED' else ''), file=sys.stderr)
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
