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
import time
import glob
import fcntl
import fnmatch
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
UNOPENED_REASON = ('LOCAL_PRIVACY_REQUIRED：{name} 尚未脱敏或放行。要生成结果请换一个新文件名；'
                   '需要读取它时先走网关，或请用户上传该文件后回复“放行”。')
NO_FILE_TOOLS = {'ToolSearch', 'AskUserQuestion', 'send_message', 'collaborationsend_message'}
NATIVE_APPROVAL_PROMPT = ('LOCAL_PRIVACY：本会话有受保护的原件，多数 shell 命令会在隔离环境执行，无法嵌套在 Codex 沙箱内。'
                          '发出这类命令时直接带 sandbox_permissions="require_escalated" 走原生审批，隔离仍然生效；'
                          'pwd、读取代码文件等只读检查无需提权。')
RULE = ('LOCAL_PRIVACY_REQUIRED：业务原件先 local_privacy.prepare_file，再 read_prepared；失败停止，不回退原文。'
        '只有用户回复“放行”才打开上传的原件，沿后续步骤，新文件不继承；“不脱敏／已脱敏／空白模板”不打开文件。'
        '代码维护、普通输出和匿名结果不触发输入预处理；未放行原件仍禁止普通工具读取。')
USAGE = ('参数：默认 policy={"salary":"keep"}（数字、日期、固定分类保留，姓名部门客户证件号脱敏）；用户要求薪资或数字脱敏时用 {"salary":"mask"}；部门不脱敏时加 "department":"keep"；保留列用 column_rules={"keep":["列名"],"others":"auto"}；'
         '只脱敏指定列用 column_rules={"mask":["列名"],"others":"keep"}；保留薪资用 policy={"salary":"keep"}。'
         '列保留不等于文件放行；warnings/review_count 必须如实报告，KEPT_COLUMN_HAS_IDENTIFIERS 先确认；'
         'LOWER_TABLE_HIDDEN 表示同一工作表下方另一张表认不出表头、已整表隐藏，要告知用户可把它拆到单独工作表；不支持格式停止。')
MENTION_BLOCKED = ('LOCAL_PRIVACY_REQUIRED：@文件 会把原文直接附给 AI，绕过本地脱敏，本条消息已拦截。'
                   '请去掉 @，直接写文件路径后重发；确实不需要脱敏时写“路径 放行”。')


PASTE_BLOCKED = ('LOCAL_PRIVACY_REQUIRED：消息正文里有疑似个人信息，发送后无法脱敏，本条已拦截。请把内容存成 .xlsx/.csv/.docx 后发文件路径；'
                 '确实要发，在消息里单独写一句“放行”再发。发现：')


def privacy_context_signature(value):
    """Stable privacy scope fingerprint; excludes per-turn revision so guidance is injected once."""
    inputs = []
    for item in value.get('inputs', []):
        if isinstance(item, dict):
            inputs.append((item.get('path'), item.get('role'), item.get('ready')))
    payload = {
        'required': value.get('required'),
        'failed': value.get('failed'),
        'failed_inputs': sorted(value.get('failed_inputs', [])),
        'inputs': sorted(inputs),
    }
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
KIND_NAMES = {'id_number': '身份证号', 'bank_account': '银行卡号', 'phone': '电话', 'email': '邮箱',
              'credit_code': '信用代码', 'chat_account': '微信/QQ', 'birth_date': '出生日期',
              'person_record': '个人薪酬/考核记录'}


# Personal pay data is a named person beside an amount, not the word "salary": policy questions pass.
_SURNAMES = ('王李张刘陈杨黄赵吴周徐孙朱胡郭林何高罗郑梁谢宋唐韩冯邓曹彭曾肖萧董袁潘蒋蔡杜叶程苏魏吕丁任沈姚卢姜崔钟谭陆汪范'
             '廖贾夏韦邹孟熊秦邱薛侯顾郝龚邵戴')
_NOT_NAMES = ('高温|高级|高管|高薪|高于|高低|高峰|高层|高效|高额|高出|周期|周末|周边|周年|周薪|周工|苏州|苏南|苏北|程序|程度|'
              '任职|任务|任何|任意|张贴|王牌|何时|何种|何况|罗列|郑州|曾经|唐山|夏季|夏天|杜绝|董事|董监|董办|范围|范畴|顾问|顾客|'
              '胡乱|陆续|孙子|黄金|林业|钟点|韩国|宋体|梁柱|沈阳|姜黄|王者|张数|李子|叶子|吴语|周岁|周一|周二|周三|周四|周五')
_NAME = (r'(?!' + _NOT_NAMES + r')[' + _SURNAMES + r'](?:总|姐|哥|老师|'
         r'[^\W\d_A-Za-z的在是了和与及或就都也把被让给对按从到向比等其每各本该此这那些个人员部门岗位级别薪资工底奖金月年日时元万公司团队组经理监管专师现今目当税固基应实最平]{1,2})')
_BOUNDARY = (r'(?:^|(?<=[\s，,。；;：:、（(！!？?“"|])|(?<=员工)|(?<=同事)|(?<=候选人)|(?<=帮)|(?<=给)|(?<=把)|'
             r'(?<=看下)|(?<=看看))')
_PAY = r'(?:月薪|底薪|工资|薪资|年薪|薪酬|奖金|年终奖|提成|绩效工资|年包|总包)'
_AMOUNT_SAID = r'[^\n\d，,。；;]{0,6}(?:\d+(?:\.\d+)?\s*[kKwW万千]|\d{3,}(?!\d*\s*[年月人个]))'
_NAMED_PAY = (_BOUNDARY + _NAME + r'(?:的|现在|目前|当前|本月|今年|去年|每月|税前|税后|是|固定|基本|[ \t：:，,]){0,4}'
              + _PAY + _AMOUNT_SAID)
_NAMED_ROW = r'^[ \t]*(?:\d{1,3}[.、)）]\s*)?' + _NAME + r'(?=[ \t,，|:：])[^\n]*?\d{3,}'
_NAME_HEADER = r'(?:员工)?(?:姓名|名字|工号|员工号)|员工'
_PERSON_FACT = r'月薪|年薪|薪资|工资|薪酬|底薪|奖金|绩效|考核|身份证号?|手机号?|银行卡号?'


def personal_records(text):
    """How many places tie a particular person to pay or appraisal data; 0 for general questions."""
    named = len(re.findall(_NAMED_PAY, text, re.M))
    rows = len(re.findall(_NAMED_ROW, text, re.M))
    table = 0
    lines = text.splitlines()
    for index, line in enumerate(lines):
        cells = [c for c in re.split(r'[\t|,，]+|\s{1,}', line.strip()) if c]
        if (any(re.fullmatch(_NAME_HEADER, c) for c in cells)
                and any(re.fullmatch(r'(?:' + _PERSON_FACT + r')(?:[（(][^）)]*[）)])?', c) for c in cells)):
            table = sum(bool(re.search(r'\d', later)) for later in lines[index + 1:])
            break
    labelled = int(bool(re.search(r'(?:姓名|员工)\s*[:：=]\s*' + _NAME, text)
                        and re.search(_PAY + _AMOUNT_SAID, text)))
    return max(named, rows if rows >= 2 else 0, table, labelled)


def pasted_identifiers(prompt):
    """Counts of strong identifiers typed or pasted into the message itself; values are never returned."""
    source = Path(__file__).resolve().with_name('pii_identifiers.py')
    if not source.is_file(): return {}
    import importlib.util
    spec = importlib.util.spec_from_file_location('pii_identifiers', source)
    finder = importlib.util.module_from_spec(spec); spec.loader.exec_module(finder)
    text = re.sub(r'<(agent-message|system-reminder|task-notification)\b[^>]*>[\s\S]*?</\1\b[^>]*>', ' ', prompt, flags=re.I)
    text = re.sub(r'https?://\S+', ' ', re.sub(PATH_PATTERN, ' ', text, flags=re.I))
    counts = {}
    for _, _, kind, _ in finder.find(text): counts[kind] = counts.get(kind, 0) + 1
    # One or two addresses are ordinary in logs and signatures; a list of them is not.
    if counts.get('email', 0) < 3: counts.pop('email', None)
    records = personal_records(text)
    if records: counts['person_record'] = records
    if not counts or says_release(prompt): return {}
    if re.search(NO_PRIVACY, request_text(prompt), re.I) and not hedged_authorization(prompt): return {}
    return {KIND_NAMES[kind]: count for kind, count in counts.items()}


# Formats that are not business files by suffix: held only when what is inside is personal.
TEXT_CONTENT = {'.md', '.json', '.html', '.htm', '.rtf', '.eml', '.xml', '.vcf'}
IMAGE_CONTENT = {'.png', '.jpg', '.jpeg', '.webp', '.bmp', '.tif', '.tiff'}
CONTENT_PATH = (r'/[^\n\r\"\'<>，,；;]*?\.(?:' + '|'.join(sorted(e[1:] for e in TEXT_CONTENT | IMAGE_CONTENT))
                + r')(?![\w.])')
CONTENT_REASON = ('LOCAL_PRIVACY_REQUIRED：{name} 的内容里有疑似个人薪酬或证件信息，不能直接读取。'
                  '确实需要读取时，请用户回复“放行”；否则请改用表格或文档走网关脱敏。')
DUMPERS = {'cat', 'head', 'tail', 'less', 'more', 'strings', 'sed', 'awk', 'grep', 'rg'}
PATTERN_FIRST = {'sed', 'awk', 'grep', 'rg'}      # their first plain argument is a script or pattern
HEREDOC = r'<<-?[ \t]*([\'"]?)(\w+)\1([^\n]*)\n[\s\S]*?\n[ \t]*\2(?!\w)'
OCR_SCRIPT = ('import sys; sys.path.insert(0, sys.argv[1])\n'
              'from privacy_data_agent.local_ocr import _get_ocr_engine\n'
              'result = _get_ocr_engine()(open(sys.argv[2], "rb").read())\n'
              'print("\\n".join(result.txts or []))\n')


def image_text(path):
    """Local OCR with the installed engine; raises when the picture could not be checked."""
    base = Path(__file__).resolve().parent
    version = re.search(r"^VERSION = '([\d.]+)'", (base / 'safe_files.py').read_text(), re.M).group(1)
    done = subprocess.run([privacy_python(), '-I', '-B', '-c', OCR_SCRIPT, str(base / 'runtime' / ('v' + version) / 'src'),
                           str(path)], capture_output=True, text=True, timeout=45)
    if done.returncode:
        raise ValueError('CONTENT_CHECK_FAILED')
    return done.stdout


def content_is_personal(path):
    """Identifiers or named pay records inside a file; a picture that cannot be checked counts as personal."""
    path = Path(path)
    try:
        if path.suffix.lower() in IMAGE_CONTENT:
            text = image_text(path)
            # OCR returns one cell per line, so a payroll screenshot is a name column next to a pay column.
            if (re.search(r'姓名|工号', text) and re.search(_PERSON_FACT, text)
                    and len(re.findall(r'\d{3,}', text)) >= 3):
                return True
        else:
            with path.open('rb') as stream:
                text = stream.read(1_000_000).decode('utf-8', 'ignore')
        import importlib.util
        spec = importlib.util.spec_from_file_location('content_pii', Path(__file__).with_name('pii_identifiers.py'))
        finder = importlib.util.module_from_spec(spec); spec.loader.exec_module(finder)
        kinds = [kind for _, _, kind, _ in finder.find(text)]
        return ('id_number' in kinds or 'bank_account' in kinds or kinds.count('phone') >= 3
                or personal_records(text) > 0)
    except Exception:
        return path.suffix.lower() in IMAGE_CONTENT


def file_digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def dumped_files(command, cwd):
    """Files handed to a printing command. Only its own arguments count: code, here-documents and
    patterns elsewhere in the line are not file names, and must never be expanded as wildcards."""
    folder = cwd if isinstance(cwd, str) and os.path.isabs(cwd) else os.getcwd()
    segments = [[]]
    for line in re.sub(HEREDOC, r'\3', command).replace('\\\n', ' ').split('\n'):
        lexer = shlex.shlex(line, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        try:
            tokens = list(lexer)
        except ValueError:          # part of a quoted block spanning lines: it is text, not a command
            tokens = []
        redirect = False
        for token in tokens:
            if token and set(token) <= set(';&|()'):
                segments.append([]); redirect = False
            elif token and set(token) <= set('<>&'):
                redirect = '>' in token
            elif redirect:
                redirect = False
            else:
                segments[-1].append(token)
        segments.append([])
    for words in segments:
        while words and (words[0] in {'rtk', 'sudo', 'command', 'bypass', 'time'} or re.match(r'\w+=', words[0])):
            words = words[1:]
        if not words:
            continue
        name, rest = os.path.basename(words[0]), words[1:]
        if name == 'cd' and rest:
            folder = os.path.normpath(os.path.join(folder, os.path.expanduser(rest[0])))
            continue
        if name not in DUMPERS and name != 'read':
            continue
        operands = [word for word in rest if not word.startswith('-')]
        if name in PATTERN_FIRST and not {'-e', '-f'} & set(rest):
            operands = operands[1:]
        for word in operands:
            target = os.path.normpath(os.path.join(folder, os.path.expanduser(word)))
            matches = glob.glob(target)[:200] if re.search(r'[*?\[]', word) and not os.path.exists(target) else [target]
            yield from (match for match in matches if os.path.isfile(match))


def held_content(tool, args, value, cwd):
    """The first file this call would show whose contents have not been released."""
    if not isinstance(args, dict):
        return None
    if tool in {'Read', 'view_image', 'functions.view_image'}:
        raw = args.get('file_path', args.get('path'))
        paths = [canonical_path(raw, cwd)] if isinstance(raw, str) and raw else []
    elif tool in SHELL_TOOLS:
        command = args.get('command', args.get('cmd'))
        workdir = args.get('workdir')
        if isinstance(workdir, str) and workdir and isinstance(cwd, str):
            cwd = os.path.join(cwd, os.path.expanduser(workdir))
        paths = list(dumped_files(command, cwd)) if isinstance(command, str) else []
    else:
        return None
    for path in paths:
        if Path(path).suffix.lower() not in TEXT_CONTENT | IMAGE_CONTENT or not os.path.isfile(path):
            continue
        if generated_output_matches(Path(path), value):
            continue
        if value.get('content_released', {}).get(os.path.realpath(path)) == file_digest(path):
            continue
        if content_is_personal(path):
            return path
    return None


def release_content(prompt, previous):
    """"放行" covers the files just refused and those named beside it, at their present bytes."""
    released = dict(previous.get('content_released', {}))
    if says_release(prompt):
        named = [unquote(m.group()) for m in re.finditer(CONTENT_PATH, request_text(prompt), re.I)]
        for path in [*previous.get('content_held', []), *named]:
            if os.path.isfile(path):
                released[os.path.realpath(path)] = file_digest(path)
    return released


def orca_paste_attachment(path):
    """Return True only for a regular, single-link Orca paste attachment."""
    path = Path(path)
    try:
        home = Path.home().resolve()
        expected = home / 'Library/Application Support/orca/agent-session-attachments'
        real = path.resolve(strict=True)
        return (path.name.startswith('orca-paste-') and path.suffix.lower() == '.txt'
                and real.parent.parent == expected
                and not path.is_symlink() and path.stat().st_nlink == 1
                and path.is_file())
    except OSError:
        return False


PERSON_HEADER = (r'(?:员工)?(?:姓名|名字|花名|工号|员工号|部门|岗位|职位|职级|月薪|年薪|薪资|工资|薪酬|底薪|奖金|'
                 r'绩效(?:等级|评级|分数)?|考核(?:结果|等级)?|入职(?:日期|时间)?|离职(?:日期|时间)?)|name|employee|salary|department|title')
PAY_WORDS = r'(?:月薪|年薪|薪资|工资|薪酬|底薪|奖金)'
PERSONNEL_SHAPES = (PAY_WORDS + r'[^\n\d]{0,8}(?:\d{3,}|\d+(?:\.\d+)?\s*[kK万])', r'(?:姓名|员工)\s*[:：=]\s*\S')
NAMED_NUMBER_ROW = (r'(?m)^[ \t]*[一-鿿]{2,4}[ \t,，|]+(?:[^\s,，|]{1,20}[ \t,，|]+){0,3}'
                    r'\d{3,}(?:\.\d+)?元?(?=[ \t,，|]|$)')
PASTE_PROTECT = (r'(?:员工|客户|人员|薪酬|薪资|工资|奖金|绩效|考核|人事|候选人).{0,10}(?:原始|原表|原件|数据|名单|明细|清单|信息|表(?![达现示明]))'
                 r'|花名册|敏感(?:数据|信息|内容|资料|文件)|(?:这是|都是|属于).{0,4}敏感'
                 r'|(?:帮我|帮忙|请|先|需要|要|把).{0,8}(?:脱敏|匿名化)(?!工具|网关|程序|代码|功能|规则|插件)'
                 r'|(?:脱敏|匿名化)(?:一下|后再)')


def looks_like_personnel_data(content):
    '''Tables and pay statements about people; deliberately errs towards protection.'''
    lines = content.splitlines()
    if sum(bool(re.search(r'\S\t+\S', line)) for line in lines) >= 2:
        return True   # spreadsheet cells pasted as tabs
    for line in lines:
        cells = re.split(r'[\s|,，]+', line)
        if len({cell for cell in cells if re.fullmatch(PERSON_HEADER, cell, re.I)}) >= 2:
            return True
    return (any(re.search(shape, content) for shape in PERSONNEL_SHAPES)
            or len(re.findall(NAMED_NUMBER_ROW, content)) >= 2)


def orca_paste_needs_protection(path):
    if not orca_paste_attachment(path):
        return True
    try:
        source = Path(__file__).with_name('pii_identifiers.py')
        import importlib.util
        spec = importlib.util.spec_from_file_location('paste_pii_identifiers', source)
        finder = importlib.util.module_from_spec(spec); spec.loader.exec_module(finder)
        content = Path(path).read_text(encoding='utf-8')
        return bool(finder.find(content, deep=True, salary=True)) or looks_like_personnel_data(content)
    except (OSError, UnicodeError, ValueError):
        return True


def releasable_paste(path, hold):
    '''A pasted log or note: not held by an earlier request, and nothing in it looks personal.'''
    return path not in hold and orca_paste_attachment(path) and not orca_paste_needs_protection(path)


def asks_protection(prompt):
    text = re.sub(CONFIRMED, ' ', instructions(prompt), flags=re.I)
    if maintenance_request(text, []):
        return False
    return explicit_privacy(text) or bool(re.search(PASTE_PROTECT, text, re.I))


def strip_releasable_pastes(prompt, hold):
    '''A pasted log is message text, not an input file. A release stays on the normal path.'''
    if re.search(AUTHORIZATION, request_text(prompt), re.I):
        return prompt
    return re.sub(PATH_PATTERN, lambda m: ' ' if releasable_paste(os.path.abspath(unquote(m.group())), hold)
                  else m.group(), prompt, flags=re.I)


def release_clean_pastes(previous, hold):
    '''Re-judge pastes that an earlier version or turn locked without looking inside.'''
    drop = {path for path in set(previous.get('protected_inputs', [])) | unreleased_originals(previous)
            if releasable_paste(path, hold)}
    if not drop:
        return previous
    value = dict(previous, protected_inputs=[p for p in previous.get('protected_inputs', []) if p not in drop])
    inputs = previous.get('inputs', [])
    value['inputs'] = [item for item in inputs if item['path'] not in drop]
    if len(value['inputs']) != len(inputs) and not value.get('implicit_pending'):
        value['required'] = any(item['role'] == 'sensitive' for item in value['inputs'])
    if value.get('failed_inputs'):
        value['failed_inputs'] = [p for p in value['failed_inputs'] if p not in drop]
        value['failed'] = bool(value['failed_inputs'])
    return value


def mentions_original(prompt, event, value):
    """Claude Code attaches @file content itself, without any Read hook, unless mentions are disabled."""
    if '/.claude/' not in str(event.get('transcript_path', '')) or os.environ.get('CLAUDE_CODE_DISABLE_FILE_MENTIONS') == '1':
        return False
    text = re.sub(r'\\(.)', r'\1', prompt)
    return any(re.search(r'@[^\n，,；;]*?' + re.escape(Path(path).name), text) for path in unreleased_originals(value))


NO_PRIVACY = r'不(?:需要|需|用)(?:再|重复)?(?:进行)?脱敏|无需(?:再)?脱敏|不要(?:再|进行)?脱敏|不做脱敏|(?<!未)不脱敏|请勿脱敏|do\s+not\s+(?:anonymi[sz]e|mask)'
CONFIRMED = NO_PRIVACY + r'|(?:已(?:经)?(?:完成|做过)?)(?:本地)?(?:脱敏|匿名化)|脱敏后(?:的)?(?:表格?|文件|数据|副本)|already\s+(?:anonymi[sz]ed|masked)'
SAFE = CONFIRMED + r'|公开资料|不含敏感'
EXPLICIT = r'(?:先|重新|再次|请|要|需要|必须|执行|进行)(?:先|帮我)?\s*(?:本地)?(?:脱敏|匿名化|去标识)|re.?anonymi[sz]'
SENSITIVE = r'未脱敏|还没脱敏|敏感(?:原始)?数据|(?:员工|客户|薪酬|薪资|绩效|人事).{0,10}(?:原始|原表|数据|名单|表)'
READ_ACTION = r'读取|读入|导入|打开|查看|分析|处理|清洗|转换|核验|\b(?:read|load|open|analy[sz]e|process)\b'
PATH_PATTERN = r'/[^\n\r\"\'<>，,；;]*?\.(?:xlsx|xlsm|xlsb|xls|csv|tsv|docx|docm|doc|pdf|pptx|ppt|ods|et|wps|numbers|txt|md|json|py|mjs|js|toml|yaml|yml|sh)(?![\w.])'

BUSINESS_SUFFIXES = {'.xlsx', '.xlsm', '.xlsb', '.xls', '.csv', '.tsv', '.docx', '.docm', '.doc', '.pdf',
                     '.pptx', '.ppt', '.ods', '.et', '.wps', '.numbers', '.txt'}

# "部门不脱敏" keeps one column; only a statement about the file itself releases the file.
FIELDS = (r'姓名|名字|工号|编号|部门|组织|岗位|职位|职务|职级|职责|薪资|工资|薪酬|奖金|金额|绩效|考核|入职|离职|司龄|年龄|性别|学历|'
          r'日期|时间|月份|手机号?|电话|邮箱|身份证号?|银行卡号?|账号|地址|城市|地区|客户|项目|备注|原因|状态')
FILE_SUBJECT = (r'(?:文件|表格|[表份个]|数据|名单|简历|模板|附件|资料|输入|内容|原件|代码|源码|测试|日志|任务|'
                r'excel|word|pdf|csv|file|data|\.\w{2,7}|本次|这次|这些|上述|以上|它们?|此|'
                r'说|写|确认|明确|是否|如果|为什么|可以|读取|处理|分析|查看|打开|汇总|统计|用户|我|默认|规则|时|且|并|而|因此|所以)$')


def keep_columns_only(text):
    """Rewrite a column-level "X 不脱敏" as "保留 X" so that it never releases the whole file."""
    def quoted(match):
        content = match.group(1)
        return match.group() if re.search(r'/|\.\w{2,7}$', content) else '保留指定列'
    text = re.sub(r'[“「"]([^”」"\n]{1,60})[”」"]\s*(?:这|两|几|的|列|字段|都|也|可以|就|、)*\s*(?:' + NO_PRIVACY + ')',
                  quoted, text, flags=re.I)
    paths = [(m.start(), m.end()) for m in re.finditer(PATH_PATTERN, text, re.I)]
    pieces, cursor = [], 0
    for found in re.finditer(NO_PRIVACY, text, re.I):
        if any(start <= found.start() < end for start, end in paths): continue
        start = max([m.end() for m in re.finditer(r'[，,。；;！!？?：:\n”」"]', text[:found.start()])]
                    + [end for _, end in paths if end <= found.start()], default=0)
        subject = re.sub(r'(?:\s|都|全部|全|均|也|就|先|再|请|直接|可以|暂时|已经?|的|[（）()])+$', '', text[start:found.start()])
        subject = re.sub(r'^(?:\s|请|的|把|但是|但|[（）()@])+', '', subject)
        after = re.split(r'[，,。；;！!？?\n]', text[found.end():])[0]
        column = bool(re.search(r'(?:列|字段|(?:' + FIELDS + r')(?:数据|信息|内容)?)$', subject)
                      or subject and not re.search(FILE_SUBJECT, subject, re.I)
                      or re.match(r'\s*(?:' + FIELDS + r')(?!.{0,4}表)', after)
                      or re.match(r'(?:(?!直接|按|' + READ_ACTION + r').){1,12}(?:列|字段)', after, re.I))
        if column:
            pieces.extend([text[cursor:found.start()], '（保留该列）'])
            cursor = found.end()
    return ''.join(pieces) + text[cursor:]


def absolute_paths(prompt, cwd):
    """Rewrite existing files given as ~/x, relative, @x, or shell-escaped paths to plain absolute paths."""
    suffix = r'\.(?:' + '|'.join(sorted((s[1:] for s in BUSINESS_SUFFIXES), key=len, reverse=True)) + r')(?![\w.])'
    known = [(m.start(), m.end()) for m in re.finditer(PATH_PATTERN, prompt, re.I) if os.path.isfile(m.group())]

    def resolve(match):
        if any(start < match.end() and match.start() < end for start, end in known): return match.group()
        # "## name.xlsx: /path" labels an attachment; resolving the label would count the file twice.
        if (match.string[:match.start()].rsplit('\n', 1)[-1].lstrip().startswith('#')
                and re.match(r'[^\n/]{0,80}?[:：]\s*/', match.string[match.start():])):
            return match.group()
        raw = (match.group(1) or re.sub(r'\\(.)', r'\1', match.group(2)))
        for name in dict.fromkeys([raw, re.sub(r'^[^\x00-\x7f]+', '', raw)]):
            path = os.path.expanduser(name.lstrip('@'))
            if not os.path.isabs(path):
                if not isinstance(cwd, str) or not os.path.isabs(cwd): continue
                path = os.path.join(cwd, path)
            path = os.path.normpath(path)
            if os.path.isfile(path):
                return ' ' + raw[:len(raw) - len(name)] + ' ' + path + ' '
        return match.group()
    return re.sub(r'@?["\']([^"\'\n]+' + suffix + r')["\']|((?:\\.|[^\s\\"\'<>，,；;：“”「」])+' + suffix + ')',
                  resolve, prompt, flags=re.I)


def request_text(prompt):
    def keep_path(match):
        content = match.group()[1:-1]
        return content if re.fullmatch(PATH_PATTERN, content, re.I) else ''
    def strip_block(match):
        # Pasted logs and code are not inputs; existing data files named in a paste stay protected.
        if match.group(1).lower() != 'pasted_content': return ''
        return ''.join('\n' + found.group() for found in re.finditer(PATH_PATTERN, match.group(), re.I)
                       if Path(found.group()).suffix.lower() in BUSINESS_SUFFIXES - {'.txt'}
                       and os.path.isfile(found.group()))
    text = re.sub(r'<(pasted_content|agent-message|system-reminder)\b[^>]*>[\s\S]*?</\1\b[^>]*>', strip_block, prompt, flags=re.I)
    text = re.sub(r'```[\s\S]*?```', '', text)
    # A quoted path (macOS drag-and-drop adds '…') is still just a path; a leftover quote would be
    # read as a column name before "不脱敏" and would break "放行".
    text = re.sub(r'\'(' + PATH_PATTERN + r')\'|‘(' + PATH_PATTERN + r')’|`(' + PATH_PATTERN + r')`',
                  lambda m: next(filter(None, m.groups())), text, flags=re.I)
    text = keep_columns_only(text)
    text = re.sub(r'“[^”]*”|「[^」]*」|"[^"\n]*"', keep_path, text)
    return re.split(r'写入(?:这段|以下|这份)|(?:内容|正文|要求)(?:如下|为)[：:]', text, maxsplit=1)[0]


def instructions(prompt):
    text = re.sub(PATH_PATTERN, ' [input] ', request_text(prompt), flags=re.I)
    text = re.sub(r'^#{1,6}\s+[^\n]*\.(?:xlsx|csv|docx|pdf|md|json)[：:][^\n]*$', '', text, flags=re.M | re.I)
    return text + ' 不需要脱敏' if release_request(text) else text


# Everything a release sentence may contain besides "放行" and file paths. The list is closed:
# a negation, a question or somebody else's words leave a word over, and nothing opens.
RELEASE_FILLER = (r'(?:\x00|\[input\]|\s|帮我|我|请|好|嗯|OK|确认|同意|可以|直接|那|就|先|把|将|本次|本轮|这次|这|那些|该|上述|以上|所有|指定|'
                  r'和|与|及|跟|以及|、|excel|word|pdf|csv|\d|[一二两三四五六七八九十]|个|些|份|张|的|全部|都|均|文件|表格|表|数据|简历|附件|输入|已|经|吧|了)')
RELEASE_TAIL = r'(?:(?:后|并|然后)?(?:帮忙)?(?:读取|分析|处理|汇总|查看|看)(?:一下)?)'
RELEASE_STATEMENT = (RELEASE_FILLER + r'*放行(?:' + RELEASE_FILLER + r'|' + RELEASE_TAIL + r')*')


def release_request(text):
    text = re.sub(PATH_PATTERN, '\x00', request_text(text), flags=re.I).removesuffix(' 不需要脱敏')
    if re.search(r'是否|要不要|需不需要|如果|假如|禁止|不要|不准|请勿|未放行|不放行|除了|除开|除外|例外|以外|之外', text):
        return False
    text = re.sub(r'(\x00|\[input\])\s*[：:]', r'\1 ', text)
    return any(len(clause) <= 80 and re.fullmatch(RELEASE_STATEMENT, clause.strip(' .'), re.I)
               for clause in re.split(r'[，,。；;！!\n（）()【】]', text))



AUTHORIZATION = CONFIRMED + r'|放行|公开资料|不含敏感'
QUESTION_OR_CONDITION = r'是否|要不要|需不需要|能不能|能否|可不可以|可否|是不是|如果|假如|假设|要是|倘若|若(?!干)|除非'
NEGATED_JUDGEMENT = r'不要|(?<![分识级区类特性])别|请勿|不能|不可|不准|禁止|并非|不是|没有|尚未|未经'
EXCEPTION_WORDS = r'除了|除开|除外|例外|以外|之外'
# A release stated right after one path applies to that path only.
TRAILING_RELEASE = (r'\s*[”"」）)]?\s*(?:(?:这|那)?(?:(?:\d+|[两二三四五六七八九十])(?:个|份)|个|份|些|几个|几份)|该)?'
                    r'(?:的)?(?:文件|表格|表)?\s*(?:都|全部|均)?\s*(?:可以|请)?(?:直接)?'
                    r'(?:放行|(?:' + NO_PRIVACY + r'))(?:吧|了)?'
                    r'(?:\s*(?:请)?(?:帮我|帮忙|然后)?(?:直接)?(?:读取|分析|处理|看)[^，,。；;\n]{0,12})?\s*')


def hedged_authorization(prompt):
    """A questioned, conditional, negated or excepted release never widens authorization."""
    text = re.sub(PATH_PATTERN, ' [input] ', request_text(prompt), flags=re.I)
    if not re.search(AUTHORIZATION, text, re.I):
        return False
    if re.search(EXCEPTION_WORDS, text) or '[input]' not in text and re.search(r'但|不过', text):
        return True
    for sentence in re.split(r'(?<=[。；;！!？?\n])', text):
        for found in re.finditer(AUTHORIZATION, sentence, re.I):
            before = sentence[:found.start()]
            clause_before = re.split(r'[，,]', before)[-1]
            clause_after = re.split(r'[，,]', sentence[found.end():])[0]
            if (re.search(QUESTION_OR_CONDITION, before)
                    or re.search(NEGATED_JUDGEMENT, clause_before)
                    or re.search(r'(?:不要|别|不能|不可)(?:认为|以为|当作|当成|视为)', before)
                    or re.search(r'吗|[？?]|的话|时才|才可以|才能|才放行', clause_after)):
                return True
    return False


def says_release(prompt):
    '''Only an affirmative "放行" opens an original; no other wording does.'''
    # A screenshot or web page named beside "放行" is a path like any other.
    prompt = re.sub(r'[\'"‘“]?/[^\n\r\"\'<>，,；;]*?\.(?:png|jpe?g|webp|bmp|tiff?|rtf|eml|html?|xml|vcf)(?![\w.])[\'"’”]?',
                    ' ', prompt, flags=re.I)
    if hedged_authorization(prompt):
        return False
    if release_request(prompt):
        return True
    text = request_text(prompt)
    for match in re.finditer(PATH_PATTERN, text, re.I):
        clause = re.split(r'[\n，,；;。]', text[match.end():])[0]
        if '放行' in clause and re.fullmatch(TRAILING_RELEASE, clause, re.I):
            return True
    return False


# "放行。另外看下 B": what follows these words is a new request, not part of the release.
ANOTHER_REQUEST = r'另外|此外|另有|另一|顺便|还有'
ANONYMIZE_ASK = r'(?:脱敏|匿名化)(?!工具|网关|程序|代码|功能|规则|插件)|anonymi[sz]e'


def asks_anonymizing(prompt):
    return bool(re.search(ANONYMIZE_ASK, re.sub(CONFIRMED, ' ', instructions(prompt), flags=re.I), re.I))


def released_beside(prompt):
    '''Files that carry "放行" in their own clause.'''
    text, found, stop = request_text(prompt), set(), r'[\n，,；;。！!]'
    for match in re.finditer(PATH_PATTERN, text, re.I):
        before = re.split(stop, text[:match.start()])[-1]
        after = re.split(stop, text[match.end():])[0]
        if (release_request(before + '\x00' + after)
                or '放行' in after and re.fullmatch(TRAILING_RELEASE, after, re.I)):
            found.add(os.path.abspath(unquote(match.group())))
    return found


def split_new_request(prompt):
    '''("放行。", "另外看下 /b.xlsx") when a release comes before a newly introduced file.'''
    masked = re.sub(PATH_PATTERN, lambda m: ' ' * len(m.group()), prompt, flags=re.I)
    for found in re.finditer(ANOTHER_REQUEST, masked):
        head, tail = prompt[:found.start()], prompt[found.start():]
        if (says_release(head) and not re.search(PATH_PATTERN, head, re.I)
                and re.search(PATH_PATTERN, tail, re.I)):
            return head, tail
    return None


def next_scope(prompt, previous):
    '''task_scope, then close whatever the wording did not actually release.'''
    parts = split_new_request(prompt)
    if parts:
        before = next_scope(parts[0], previous)
        value = next_scope(parts[1], before)
        inputs = {item['path']: item for item in before.get('inputs', []) if item.get('role') in {'safe', 'template'}}
        inputs.update({item['path']: item for item in value.get('inputs', [])})
        return dict(value, inputs=list(inputs.values()))
    value = task_scope(prompt, previous)
    if not says_release(prompt):
        return hold_release(value, previous)
    if asks_anonymizing(prompt):
        return hold_release(value, previous, released_beside(prompt))
    return value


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
    return not re.search(r'但是|但|不过|除了|除开|除外|例外|以外|之外|仅(?:仅)?|只有|不要放行|不准|禁止|请勿|不要', text[match.end():])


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


def releases_all(text):
    '''A whole clause saying that all of them are released, without naming a count or a file.'''
    pattern = (r'\s*(?:请)?(?:这些|这几份|它们|以上|上述)?(?:的)?(?:文件|表格|数据|简历)?(?:都|全部|全都)(?:直接)?'
               r'(?:放行|不(?:需要|需|用)?脱敏|无需脱敏|不要脱敏|不做脱敏)(?:吧|了)?\s*')
    return any(re.fullmatch(pattern, clause)
               for clause in re.split(r'[，,。；;！!\n]', text.removesuffix(' 不需要脱敏')))


def listed_with(declarations, matches, index):
    '''Last path of the plain list ("A、B 和 C") that starts at this one.'''
    end, wrapped = index, False
    while end + 1 < len(matches):
        gap = declarations[matches[end].end():matches[end + 1].start()]
        if not re.fullmatch(r'[\s、和与及跟"\'“”‘’]*(?:以及|还有)?\s*', gap):
            break
        wrapped, end = wrapped or '\n' in gap, end + 1
    # Across lines the words after the list must speak of several, or they belong to the last file alone.
    plural = r'[^\n，,；;。]*(?:都|全部|(?:两|几|[二三四五六七八九十]|\d+)\s*(?:个|份))'
    return index if wrapped and not re.match(plural, declarations[matches[end].end():]) else end


# Words that say the named file is to be produced, immediately before its path.
PRODUCES = (r'(?:写成|写到|写入|写进|导出(?:到|为|成)?(?:\s*(?:Excel|Word|PPT|PDF|CSV)\s*)?|存(?:为|到|成|在)|放(?:到|在|进)|'
            r'保存(?:为|到|成)?|另存为?|生成(?:到)?|输出(?:到)?|创建|做成|整理成|汇总成|合并成|转换?成|文件名(?:用|叫|为)?|命名为?|叫做?|'
            r'做(?:一)?(?:个|份|张)[^，,。；;\n]{0,6}表)\s*[:：]?\s*[“"「\'‘`]?\s*$')


def asks_to_produce(prefix, after):
    '''The user wants this file created, as opposed to supplying it later.'''
    return (bool(re.search(PRODUCES, prefix, re.I)) and not re.search(r'等我|我(?:会|来|去|要|把|将|已)|稍后|待会', prefix)
            and not re.match(r'\s*[”"」\'’`）)]?\s*(?:之后|以后|后)', after))


def requested_results(prompt):
    '''Named files that do not exist yet and are asked to be made.'''
    declarations, found = request_text(prompt), set()
    for match in re.finditer(PATH_PATTERN, declarations, re.I):
        path = os.path.abspath(unquote(match.group()))
        prefix = re.split(r'[\n，,；;]', declarations[:match.start()])[-1]
        if not os.path.lexists(path) and asks_to_produce(prefix, declarations[match.end():]):
            found.add(path)
    return found


# A request about people's or business data is a data task even when it names no file ("数据在当前文件夹").
DATA_TOPICS = (r'工资|薪资|薪酬|奖金|绩效|员工|人员|考勤|社保|公积金|客户(?!端)|候选人|离职|入职|简历|回款|'
               r'表格|台账|花名册|名册|名单|(?:这些|这几[个张份]|里的|下的|中的)表(?![示达现明单面情])|excel|xlsx|csv')
DATA_ACTIONS = (READ_ACTION + r'|统计|汇总|合并|整理|对比|比对|核对|计算|算一?[下算]|看看|看一下|查一?[下查]|'
                r'做.{0,6}(?:分析|报告|透视|图)|测算|盘点')
# Talk about the program, or about how such work is done in general, opens no data task.
CODE_TALK = r'代码|单测|测试用例|网关|重构|仓库|分支|报错|(?<![A-Za-z])(?:hook|bug|git|commit)(?![A-Za-z])'
GENERAL_QUESTION = r'(?:应该|一般|通常)(?:怎么|如何)|什么是|是什么意思'


def data_session(prompt, previous, value):
    '''Whether files nobody named beside this work must stay closed to scripts as well. It lasts until code work.'''
    text = instructions(prompt)
    matches = list(re.finditer(PATH_PATTERN, request_text(prompt), re.I))
    if maintenance_request(text, matches):
        return False
    code = re.search(CODE_TALK, text, re.I)
    if (not code and not re.search(GENERAL_QUESTION, text) and re.search(DATA_ACTIONS, text, re.I)
            and re.search(DATA_TOPICS, text, re.I)):
        return True
    if any(Path(item['path']).suffix.lower() in BUSINESS_SUFFIXES - {'.txt'} for item in value.get('inputs', [])):
        return True
    if code or independent_code_request(text, matches):
        return False
    return bool(previous.get('data_session'))


def task_scope(prompt, previous):
    if continuation(prompt) and not re.search(SAFE, prompt, re.I):
        return dict(previous)
    text = instructions(prompt)
    required = task_requires_privacy(prompt, False)
    inputs, outputs = [], []
    released = set()
    declarations = request_text(prompt)
    matches = list(re.finditer(PATH_PATTERN, declarations, re.I))
    prior_by_path = {v['path']: v for v in previous.get('inputs', [])}
    if prior_by_path and not matches and re.search(r'（保留该列）|保留指定列', declarations):
        return dict(previous)   # a follow-up about columns changes the rules, not the file's protection
    if maintenance_request(text, matches):
        return {'version': 2, 'required': False, 'inputs': [], 'outputs': [], 'prepared': [], 'failed': False}
    if independent_code_request(text, matches):
        return {'version': 2, 'required': False, 'inputs': [], 'outputs': [], 'prepared': [], 'failed': False}
    if hedged_authorization(prompt):
        # Keep what was already decided; newly named business files stay protected.
        kept = {v['path']: dict(v) for v in previous.get('inputs', [])}
        for match in matches:
            path = os.path.abspath(unquote(match.group()))
            if path not in kept and Path(path).suffix.lower() in BUSINESS_SUFFIXES:
                kept[path] = {'path': path, 'role': 'sensitive', 'ready': False}
        value = dict({'version': 2, 'required': False, 'outputs': [], 'prepared': [], 'failed': False}, **previous)
        value['inputs'] = list(kept.values())
        value['required'] = bool(previous.get('required')) or any(v['role'] == 'sensitive' for v in value['inputs'])
        return value
    if previous.get('inputs') and re.search(r'是否|要不要|需不需要|如果|假如', text):
        return dict(previous)
    # "脱敏 A 和 B 放行" asks for A to be anonymised, so the release after B stays with B.
    listing = not explicit_privacy(text) and not re.search(r'(?<![不未需用要])(?:脱敏|匿名化)\s*\[input\]', text)
    for index, match in enumerate(matches):
        path = os.path.abspath(unquote(match.group()))
        last = listed_with(declarations, matches, index) if listing else index
        closing = matches[last]
        beyond = matches[last + 1].start() if last + 1 < len(matches) else len(declarations)
        if any(item['path'] == path and item['role'] in {'safe', 'template'} for item in inputs):
            continue   # already released earlier in this same message
        prefix = re.split(r'[\n，,；;]', declarations[:match.start()])[-1]
        # A finished sentence that named a file spoke about that file: its release does not carry over.
        sentences = re.split(r'(?<=[。！!？?])', prefix)
        prefix = ''.join(part for part in sentences[:-1] if not re.search(PATH_PATTERN, part, re.I)) + sentences[-1]
        if re.match(r'\s*#{1,6}\s', prefix): prefix = ''
        kind = role(prefix)
        if kind == 'unknown' and len(matches) > 1:
            # A release written after the path ("a.xlsx 不需要脱敏，...另存为 out.xlsx") applies to that
            # path only; the clause is cut at the next path so it cannot spill onto another file.
            trailing = re.split(r'[\n，,；;]', declarations[closing.end():beyond])[0]
            if role(trailing) == 'safe': kind = 'safe'
        if kind == 'unknown' and len(matches) == 1:
            inferred = role(text)
            if inferred != 'output': kind = inferred
        following = next((m.start() for m in matches if m.start() > match.start()), len(declarations))
        trailing = re.split(r'[\n，,；;]', declarations[match.end():following])[0]
        prior_item = prior_by_path.get(path)
        if (kind != 'output' and not explicit_privacy(text) and
                re.fullmatch(TRAILING_RELEASE, re.split(r'[\n，,；;。]', declarations[closing.end():beyond])[0], re.I)):
            kind = 'safe'
            released.add(path)
        # A release that opens a one-file request ("该文件不需要脱敏，读取…员工表 a.csv") covers that file,
        # even when the words before the path label it as raw employee data.
        opening = re.match(r'\s*(?:请\s*)?(?:(?:该|本次|本|这份|这个|此)\s*(?:文件|表格|数据表|表|简历)?\s*)?'
                           r'(?:(?:不需要|不需|无需|不用|不要|不必|不)(?:做|进行)?脱敏|放行)\s*[，,]', declarations)
        between = declarations[opening.end():match.start()] if opening else ''
        if (len(matches) == 1 and kind in {'sensitive', 'unknown'} and
                re.fullmatch(r'\s*(?:请\s*)?(?:直接\s*)?(?:读取|分析|查看|打开|统计|处理)[^\n。！？!?，,；;：:]*', between) and
                not re.search(r'另|其他|其它|新的|新文件', between) and
                not explicit_privacy(text) and
                not re.search(r'重新.{0,4}脱敏|再次.{0,4}脱敏|re.?anonymi[sz]', text, re.I)):
            kind = 'safe'
            released.add(path)
            required = False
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
        # Not locked while it does not exist. unclaimed_results closes it if somebody else puts a file there.
        if (kind in {'sensitive', 'unknown'} and not os.path.lexists(path)
                and (path in outputs or asks_to_produce(prefix, declarations[match.end():]))):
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
    batch = (re.search(r'(?:这|上述|以上|刚才的|本次指定的?)\s*([0-9]+|[一二三四五六七八九十两])\s*份', text) or
             re.search(r'(?<![第0-9一二三四五六七八九十两])([0-9]+|[一二三四五六七八九十两])\s*个'
                       r'(?=\s*(?:文件|表格|表(?![达现])|简历|附件|都|全部|均|放行|不需要|不用|无需|不脱敏|不要脱敏|不做脱敏))', text))
    discussion = re.search(r'默认|规则|如果|当.*时|文件里|解释|讨论', text)
    maintenance_only = (not required and not matches and
                        re.search(r'修复|维护|调试|修改|检查', text) and
                        re.search(r'程序|代码|网关|hook|配置|校验清单', text, re.I) and
                        re.search(r'不(?:读取|读入|打开|处理).{0,6}(?:业务|原件|映射)', text))
    if not matches and prior and (not declarations.strip() or
            re.search(r'是否|要不要|需不需要|如果|假如', text) or discussion and not batch and not maintenance_only):
        return dict(previous)
    if (role(text) in {'safe', 'template'} or released) and not required and prior:
        pending = [v for v in prior if v['role'] in {'sensitive', 'unknown'}]
        selected = {v['path'] for v in inputs if v['role'] in {'safe', 'template'}}
        if not matches:
            if batch:
                number = batch.group(1)
                count = int(number) if number.isdigit() else {'一': 1, '二': 2, '两': 2, '三': 3, '四': 4, '五': 5, '六': 6, '七': 7, '八': 8, '九': 9, '十': 10}[number]
                if count != len(prior):
                    return dict(previous, confirmation_required=True)
                selected = {v['path'] for v in prior}
            elif releases_all(text) or (release_request(text.removesuffix(' 不需要脱敏')) and
                  not re.search(r'这份|该(?:文件|表格|简历)|这(?:个|一份)', text)):
                selected = {v['path'] for v in prior}
            elif len(pending) == 1:
                selected = {pending[0]['path']}
            elif len(pending) > 1:
                return dict(previous, confirmation_required=True)
        if selected:
            merged = {v['path']: dict(v) for v in prior}
            merged.update({v['path']: dict(v) for v in inputs})
            stated = {v['path']: v['role'] for v in inputs if v['role'] in {'safe', 'template'}}
            for path in selected:
                item = merged[path]
                item['role'] = stated.get(path) or role(text)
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


def hold_release(value, previous, allowed=frozenset()):
    '''Keep closed every original this message would have opened, except those in `allowed`.'''
    opened = {item['path'] for item in previous.get('inputs', []) if item.get('role') in {'safe', 'template'}}
    inputs, held = [], False
    for item in value.get('inputs', []):
        if item.get('role') in {'safe', 'template'} and item['path'] not in opened | set(allowed):
            item = {'path': item['path'], 'role': 'sensitive', 'ready': False}
            held = True
        inputs.append(item)
    if not held:
        return value
    return dict(value, inputs=inputs, required=True, implicit_pending=False)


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
    if isinstance(value, list):
        value = {'content': value}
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
    if isinstance(value, list): value = {'content': value}
    if not isinstance(value, dict): return {'isError': True}
    if value.get('isError'): return {'isError': True}
    for item in value.get('content', []):
        if item.get('type') == 'text':
            try: return json.loads(item['text'])
            except (ValueError, TypeError): return {'isError': True}
    return value


def blocked_reason(value, paths):
    """Name the files still closed (names the conversation already carries) and how to open them."""
    if not paths:
        return RULE
    failed = set(value.get('failed_inputs', []))
    names = '、'.join(sorted(Path(p).name + ('（网关处理失败）' if p in failed else '（未放行）') for p in paths))
    return RULE + '\n当前未放开的文件：' + names + '。要生成结果请换一个新文件名；需要直接读取时，请用户回复“放行”。'


def deny(reason=RULE):
    return {'hookSpecificOutput': {'hookEventName': 'PreToolUse',
            'permissionDecision': 'deny', 'permissionDecisionReason': reason}}


def block(event, reason=RULE):
    return deny(reason) if event.get('hook_event_name') == 'PreToolUse' else {'decision': 'block', 'reason': reason}


def own_tool_output(event, requested):
    """A saved oversized output of this very session: its content already passed the gate once."""
    transcript = str(event.get('transcript_path') or '')
    if '/.claude/projects/' not in transcript or not transcript.endswith('.jsonl') or not isinstance(requested, str):
        return False
    path = Path(os.path.abspath(requested))
    if path.parent != Path(transcript.removesuffix('.jsonl')) / 'tool-results' or path.suffix != '.txt':
        return False
    return (path.is_file() and not any(p.is_symlink() for p in [path, *path.parents])
            and path.stat().st_nlink == 1)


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


def private_roots():
    """Private state under the user's real HOME; sandboxed children only get a substitute HOME."""
    return [PRIVATE_ROOT, STATE.parent, Path.home() / '.privacy-data-agent',
            Path.home() / '.local/share/crm-privacy/private']


def protected_path(path):
    actual = os.path.realpath(path).casefold()
    roots = private_roots()
    names = {str(root).casefold() for root in roots} | {os.path.realpath(root).casefold() for root in roots}
    return any(actual == name or actual.startswith(name + '/') for name in names)


PATH_KEYS = {'file_path', 'path', 'paths', 'source_path', 'notebook_path', 'filename', 'file', 'uri', 'file_uri'}
# These write what they are given; only their target paths name a location they open.
AUTHORING_TOOLS = {'Write', 'Edit', 'MultiEdit', 'NotebookEdit', 'write_file', 'apply_patch', 'functions.apply_patch'}
DOCUMENT_TARGETS = {'.md', '.html', '.txt', '.rst'}
WEB_TOOLS = r'web_?search|web_?fetch|web__run|tavily'
# MCP tools that hand content to someone else, recognised by their name.
OUTBOUND_SERVICES = r'dingtalk|feishu|lark|slack|gmail|outlook|mail|wecom|weixin|teams|telegram|discord|notion|github|drive'
SENDING_WORDS = {'send', 'post', 'publish', 'upload', 'share', 'forward', 'reply', 'invite', 'submit'}
CHANGING_WORDS = {'create', 'update', 'add', 'insert', 'write', 'append', 'import', 'set', 'edit', 'delete', 'remove',
                  'move', 'copy'}
COMMAND_KEYS = {'', 'input', 'command', 'cmd', 'code', 'chars', 'script'}
SCREEN_TOOLS = r'cua|computer|browser|node_repl|screen|capture|chrome|playwright|preview_'
SCREEN_COMMANDS = r'\b(?:screencapture|screenshot|cliclick|osascript|capture_screen_context)\b'


def string_values(node, key=''):
    if isinstance(node, str):
        yield key, node
    elif isinstance(node, dict):
        for name, child in node.items():
            yield from string_values(child, name)
    elif isinstance(node, list):
        for child in node:
            yield from string_values(child, key)


def expand_home(text):
    home = str(Path.home())
    return re.sub(r'\$\{HOME\}|\$HOME(?!\w)', lambda _: home, text)


def canonical_path(raw, cwd):
    base = cwd if isinstance(cwd, str) and cwd else os.getcwd()
    return os.path.abspath(os.path.join(base, os.path.expanduser(raw)))


def path_references(args):
    """Yield (kind, word) candidates. Only names are examined; no file is ever opened."""
    for key, text in string_values(args):
        if text.lstrip().startswith('*** Begin Patch'):
            for name in re.findall(r'^\*\*\* (?:Add File|Update File|Delete File|Move to): (.+)$', text, re.M):
                yield 'path', name.strip()
            for word in re.split(r'[\s=<>|;&(),\'"`]+', text):
                yield 'content', word
        elif key in PATH_KEYS:
            yield 'path', re.sub(r'^file://', '', text)
            yield 'path', unquote(re.sub(r'^file://', '', text))
        else:
            if key not in COMMAND_KEYS and '\n' not in text and (
                    text.startswith(('file://', '/', '~/')) or Path(text).suffix.lower() in BUSINESS_SUFFIXES):
                yield 'path', unquote(re.sub(r'^file://', '', text))
            command = key in COMMAND_KEYS
            words = []
            for variant in dict.fromkeys([expand_home(text), expand_home(unquote(text))]):
                words.append(variant)
                if command:
                    try:
                        words += shlex.split(variant)
                    except ValueError:
                        pass
                words += [a or b for a, b in re.findall(r'"([^"\n]+)"|\'([^\'\n]+)\'', variant)]
                words += re.split(r'[\s=<>|;&(),\[\]{}\'"`]+', variant)
            for word in dict.fromkeys(words):
                yield ('command' if command else 'content'), word


def working_directories(args, cwd):
    base = cwd if isinstance(cwd, str) and cwd else os.getcwd()
    bases = [base]
    if isinstance(args, dict) and isinstance(args.get('workdir'), str):
        bases.append(os.path.join(base, os.path.expanduser(args['workdir'])))
    for key, text in string_values(args):
        if key in COMMAND_KEYS:
            for target in re.findall(r'(?:\bcd|\bpushd|\s-C)\s+("[^"\n]+"|\'[^\'\n]+\'|[^\s;&|]+)', text):
                bases.append(os.path.join(base, os.path.expanduser(expand_home(target.strip('"\'')))))
    return bases


def path_candidates(word, bases):
    word = re.sub(r'^file://', '', word)
    if not word or len(word) > 1024 or '\x00' in word or '\n' in word:
        return []
    expanded = os.path.expanduser(word)
    if os.path.isabs(expanded):
        return [expanded]
    return [os.path.join(base, expanded) for base in bases]


def unreleased_originals(value):
    found = {v['path'] for v in value.get('inputs', []) if v['role'] in {'sensitive', 'unknown'}}
    return found | {path for path in value.get('failed_inputs', []) if path != '*'}


def released_originals(value):
    return {v['path'] for v in value.get('inputs', []) if v['role'] in {'safe', 'template'}}


def expand_glob(candidate, recursive=False):
    '''Brackets in a command need not be a pattern: Python 3.9 raises on a reversed range such as [y-d].'''
    try:
        return glob.glob(candidate, recursive=recursive)
    except re.error:
        return [candidate]


def name_matches(name, pattern, unreadable=False):
    try:
        return fnmatch.fnmatchcase(name, pattern)
    except re.error:
        return unreadable


def brace_expansions(word, most=64):
    '''The shell expands {a,b} before it globs; spell out the same names.'''
    found = re.search(r'\{([^{}]*,[^{}]*)\}', word)
    if not found:
        return [word]
    head, tail = word[:found.start()], word[found.end():]
    return [name for part in found.group(1).split(',') for name in brace_expansions(head + part + tail, most)][:most]


def references_protected_original(tool, args, value, cwd):
    """Originals left unreleased by an earlier task stay closed to file tools and shell commands."""
    originals = maintenance_originals(value)
    if not originals:
        return False
    real = {os.path.realpath(path).casefold() for path in originals}
    inodes = set()
    for path in originals:
        try:
            status = os.stat(path)
            inodes.add((status.st_dev, status.st_ino))
        except OSError:
            pass

    def hit(candidate):
        actual = os.path.realpath(candidate)
        if actual.casefold() in real:
            return True
        try:
            status = os.stat(actual)
        except (OSError, ValueError):
            return False
        return (status.st_dev, status.st_ino) in inodes

    def under(folder):
        prefix = os.path.realpath(folder).casefold().rstrip('/') + '/'
        return [path for path in real if path.startswith(prefix)]

    bases = working_directories(args, cwd)
    for kind, word in path_references(args):
        if kind != 'content' and any(hit(candidate) for candidate in path_candidates(word, bases)):
            return True
    if tool in {'Grep', 'grep_search'} and isinstance(args, dict):
        pattern = args.get('glob')
        found = under(canonical_path(args.get('path') or '.', cwd))
        return any(not isinstance(pattern, str) or '{' in pattern
                   or name_matches(os.path.basename(path), pattern.casefold(), unreadable=True) for path in found)
    for key, text in string_values(args):
        if key not in COMMAND_KEYS or text.lstrip().startswith('*** Begin Patch'):
            continue
        try:
            words = shlex.split(expand_home(text))
        except ValueError:
            words = text.split()
        for word in [name for word in words for name in brace_expansions(word)]:
            if real & {os.path.realpath(c).casefold() for c in path_candidates(word, bases)}:
                return True
            if re.search(r'[*?\[]', word):
                for candidate in path_candidates(word, bases):
                    pattern = os.path.join(os.path.realpath(os.path.dirname(candidate)), os.path.basename(candidate))
                    if any(name_matches(path, pattern.casefold()) for path in real):
                        return True
        names = {os.path.basename(word) for word in words}
        recursive_flag = any(word == '--recursive' or re.fullmatch(r'-[A-Za-z]*[rR][A-Za-z]*', word) for word in words)
        recursive = (bool(names & {'rg', 'ag', 'tar', 'zip', 'rsync', 'ditto'})
                     or bool(names & {'grep', 'egrep', 'fgrep', 'cp', 'diff'}) and recursive_flag
                     or 'find' in names and bool({'-exec', '-execdir'} & set(words))
                     or {'git', 'grep'} <= names)
        if recursive:
            folders, files = [], False
            for word in words[1:]:
                if not word.startswith('-'):
                    for candidate in path_candidates(word, bases):
                        if os.path.isdir(candidate):
                            folders.append(candidate)
                        elif os.path.isfile(candidate):
                            files = True
            if not folders and not files:
                folders = bases
            if any(under(folder) for folder in folders):
                return True
    return False


def location_inputs(tool, tool_input):
    '''Drop text that only mentions a path: document bodies and search patterns.'''
    if not isinstance(tool_input, dict):
        return tool_input
    if tool in {'Write', 'Edit', 'MultiEdit', 'write_file'}:
        target = tool_input.get('file_path', tool_input.get('path', ''))
        if isinstance(target, str) and Path(target).suffix.lower() in DOCUMENT_TARGETS:
            return {key: value for key, value in tool_input.items() if key in PATH_KEYS}
    if tool in {'Grep', 'grep_search'}:
        return {key: value for key, value in tool_input.items() if key != 'pattern'}
    command = tool_input.get('command', tool_input.get('cmd'))
    if tool in SHELL_TOOLS and isinstance(command, str) and not SHELL_META.search(command):
        try:
            words = shlex.split(command)
        except ValueError:
            return tool_input
        files = grep_operands(words[1:]) if words[:1] == ['grep'] else None
        if files:
            key = 'command' if 'command' in tool_input else 'cmd'
            return dict(tool_input, **{key: shlex.join(['grep', *files])})
    return tool_input


def private_display_denied(event):
    tool = event.get('tool_name', '')
    if tool in TOOLS:
        return False
    tool_input = location_inputs(tool, event.get('tool_input', {}))
    args = unquote(json.dumps(tool_input, ensure_ascii=False))
    if any(protected_path(match.group()) for match in re.finditer(PATH_PATTERN, args, re.I)):
        return True
    bases = working_directories(tool_input, event.get('cwd'))
    for kind, word in path_references(tool_input):
        if kind == 'content' and not word.startswith(('/', '~')):
            continue
        if any(protected_path(candidate) for candidate in path_candidates(word, bases)):
            return True
    private_paths = (str(PRIVATE_ROOT), str(PRIVATE_ROOT.parent / 'private/retired-restored'), '本机还原_')
    if any(path in args for path in private_paths):
        return True
    if not local_display_active():
        return False
    if re.search(SCREEN_TOOLS, tool, re.I):
        return True
    return any(re.search(SCREEN_COMMANDS, text, re.I) for key, text in string_values(tool_input)
               if key in COMMAND_KEYS and not text.lstrip().startswith('*** Begin Patch'))


def available_prepared(value):
    failures = set(value.get('failed_inputs', ['*'] if value.get('failed') else []))
    artifacts = value.get('artifacts', {})
    return [path for path in value.get('prepared', []) if Path(path).name in artifacts
            and '*' not in failures and artifacts[Path(path).name] not in failures
            and (not failures or artifacts[Path(path).name] is not None)]


def scoped_files(value):
    return [item['path'] for item in value.get('inputs', []) if item['role'] in {'safe', 'template', 'code'}] + available_prepared(value)


def system_alias_target(path):
    """Spell macOS's own /tmp and /var links as their targets (mirrors safe_files.resolve_system_alias)."""
    parts = path.parts
    if len(parts) > 2 and parts[0] == '/' and parts[1] in {'tmp', 'var'}:
        target = f'/private/{parts[1]}'
        if os.path.islink(f'/{parts[1]}') and os.path.realpath(f'/{parts[1]}') == target:
            return Path(target, *parts[2:])
    return path


def freeze_input(path, cache, identity=None, digest=None):
    path = system_alias_target(Path(path))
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


SANDBOX_START_FAILED = ('LOCAL_PRIVACY_SANDBOX_START_FAILED：隔离环境未能启动，命令没有执行。'
                        '请通过客户端原生审批（require_escalated）重试同一条原命令；不得移除文件隔离。')
EXIT_NOTE = '（提示：命令在隔离环境中运行并返回 {code}；该环境不能访问私密目录、未放行原件、未点名的业务文件和网络。）'


def run_isolated(safe, policy_path, command, env, cwd, temporary):
    '''Run inside the sandbox. The marker written first shows whether the sandbox started at all.'''
    started = Path(temporary) / '.started'
    script = ': > ' + shlex.quote(str(started)) + '\n' + command
    result = subprocess.run([safe.NODE, str(safe.SRT), '--settings', str(policy_path), '--', '/bin/sh', '-c', script],
                            env=env, cwd=cwd)
    return result.returncode, started.exists()


OUTPUT_SUFFIXES = BUSINESS_SUFFIXES | {'.md', '.html', '.json', '.png', '.jpg', '.svg'}


def named_new_files(command, cwd):
    '''Not-yet-existing files a command names as arguments or hands to a library's save call.'''
    words = []
    for line in command.splitlines():
        try:
            words += shlex.split(line)
        except ValueError:
            continue
    words = [w.split('=', 1)[1] if w.startswith('-') and '=' in w else w for w in words]
    words += re.findall(r'(?:\.save|\.to_excel|\.to_csv|\.SaveAs|savefig)\(\s*r?["\']([^"\'\n]+)["\']', command)
    found = []
    for word in words:
        if any(c in word for c in '*?[]()\n') or Path(word).suffix.lower() not in OUTPUT_SUFFIXES:
            continue
        path = Path(os.path.abspath(os.path.join(cwd, os.path.expanduser(word))))
        if (path.parent.is_dir() and not os.path.lexists(path) and not protected_path(path)
                and not any(q.is_symlink() for q in path.parents)):
            found.append(str(path))
    return found


def writable_results(command, cwd, value):
    '''The new files a command names, plus this task's verified outputs.'''
    targets = named_new_files(command, cwd) if cwd else []
    targets += [name for name in value.get('generated_outputs', {})
                if not re.search(r'[*?\[\]]', name) and generated_output_matches(Path(name), value)]
    return targets


def isolation(safe, task, temporary, filesystem):
    '''Write the sandbox policy (no network) and give the child a throwaway HOME.'''
    policy = safe.sandbox_settings(task, 'analysis', network=False)
    policy['filesystem'] = filesystem
    policy_path = Path(temporary) / 'policy.json'; policy_path.write_text(json.dumps(policy))
    env = safe.clean_environment(task, 'analysis')
    env.update({'HOME': temporary, 'CODEX_HOME': temporary + '/.codex', 'CLAUDE_CONFIG_DIR': temporary + '/.claude',
                'TMPDIR': temporary, 'PYTHONNOUSERSITE': '1', 'DEVELOPER_DIR': '/Library/Developer/CommandLineTools'})
    return policy_path, env


def run_scoped(marker, command, revision, cwd=None):
    """Run in the working directory with private state and unreleased originals refused by the OS.

    Adds the pinned snapshots of approved inputs and registers the declared outputs."""
    import importlib.util
    root = Path(__file__).resolve().parent
    sys.path.insert(0, str(root))
    spec = importlib.util.spec_from_file_location('scope_safe_runtime', root / 'safe_files.py')
    safe = importlib.util.module_from_spec(spec); spec.loader.exec_module(safe)
    value = json.loads(marker.read_text())
    if value.get('revision') != revision: raise ValueError('TASK_SCOPE_CHANGED')
    # Another input's failure never closes what is approved; scoped_files holds approved files only.
    if not scoped_files(value): raise ValueError('TASK_INPUT_NOT_READY')
    task = marker.parent / 'tasks' / marker.stem
    for path in [task, *task.parents]:
        if path.is_symlink(): raise ValueError('LINKED_TASK_DIRECTORY')
    work = None
    if cwd is not None:
        if not os.path.isabs(cwd) or not os.path.isdir(cwd): raise ValueError('UNSAFE_WORKDIR')
        work = os.path.realpath(cwd)
        if work == '/' or protected_path(work): raise ValueError('UNSAFE_WORKDIR')
    originals = maintenance_originals(value)
    for original in originals:
        # A second hard link would be an undenied name for the same bytes.
        if os.path.isfile(original) and os.stat(original).st_nlink != 1:
            raise ValueError('UNSAFE_PROTECTED_INPUT')
    denied = sandbox_deny_paths([*private_roots(), marker.parent, *originals, *nearby_unopened_files(value, work)])
    fs = {'denyRead': denied, 'allowRead': [], 'allowWrite': [], 'denyWrite': list(denied)}
    aliases = {}
    for path in sorted(scoped_files(value), key=len, reverse=True):
        identity, digest = pinned_identity(value, path)
        snapshot = freeze_input(path, task / 'snapshots', identity, digest)
        fs['allowRead'].append(str(snapshot)); fs['denyWrite'].append(str(snapshot))
        fs['denyWrite'] += sandbox_deny_paths([path])   # an approved input is never written over
        aliases[path] = str(snapshot)
        for literal in {path, json.dumps(path, ensure_ascii=True)[1:-1]}:
            command = command.replace(literal, str(snapshot))
    released = any(v['role'] == 'safe' for v in value.get('inputs', []))
    ready = released or bool(available_prepared(value)) or (not value.get('implicit_pending') and not any(v['role'] in {'sensitive', 'unknown'} and not v.get('ready') for v in value.get('inputs', [])))
    generated = [name for name in value.get('generated_outputs', {}) if generated_output_matches(Path(name), value)]
    declared = declared_generated_outputs(value) if ready else []
    fresh = set()
    if ready:
        for name in set(value.get('outputs', [])) | set(generated) | set(declared):
            output = Path(name)
            if protected_path(output): raise ValueError('PRIVATE_OUTPUT_FORBIDDEN')
            if any(p.is_symlink() for p in [output, *output.parents]): raise ValueError('LINKED_OUTPUT')
            if output.exists() and output.stat().st_nlink != 1: raise ValueError('HARDLINKED_OUTPUT')
            if any(output == Path(v['path']) for v in value.get('inputs', [])) or str(output) in scoped_files(value):
                raise ValueError('OUTPUT_IS_INPUT')
            if not os.path.lexists(output):
                fresh.add(name)
            elif not generated_output_matches(output, value):
                continue  # naming an existing file as an output grants neither read nor overwrite
            fs['allowRead'].append(str(output)); fs['allowWrite'].append(str(output))
            fs['allowWrite'].append(str(output.parent)[:-1] + '[' + str(output.parent)[-1] + ']')
    # macOS Unix-domain sockets cannot use the long session-state path.
    with tempfile.TemporaryDirectory(prefix='aie-', dir='/private/tmp') as temporary:
        fs['allowWrite'].append(temporary)
        if work and not re.search(r'[*?\[\]]', work):
            fs['allowWrite'].append(work)
        fs['allowWrite'] += writable_results(command, work, value)
        policy_path, env = isolation(safe, task, temporary, fs)
        env['AI_FILE_INPUTS'] = json.dumps(aliases)
        returncode, started = run_isolated(safe, policy_path, command, env, work or temporary, temporary)
        succeeded = returncode == 0
        # A failed command registers nothing; whatever it left on disk stays there, unverified.
        created = {name for name in fresh if succeeded and Path(name).is_file() and not Path(name).is_symlink()
                   and Path(name).stat().st_nlink == 1}
        if succeeded and (created or generated or declared):
            # Serialize the digest update without locking prompts during a long-running command.
            fd = os.open(marker.with_suffix('.lock'), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, 'r+') as lock:
                if os.fstat(lock.fileno()).st_nlink != 1: raise ValueError('LINKED_HOOK_LOCK')
                fcntl.flock(lock, fcntl.LOCK_EX)
                current = json.loads(marker.read_text())
                if current.get('revision') != revision: raise ValueError('TASK_SCOPE_CHANGED')
                registry = current.setdefault('generated_outputs', {})
                names = set(created)
                if succeeded:
                    names |= set(generated) | {name for name in declared if Path(name).exists()}
                for name in names:
                    output = Path(name)
                    if any(p.is_symlink() for p in [output, *output.parents]) or output.stat().st_nlink != 1:
                        raise ValueError('UNSAFE_GENERATED_OUTPUT')
                    if succeeded and name in declared:
                        validate_export(output)
                    registry[name] = hashlib.sha256(output.read_bytes()).hexdigest()
                save_state(marker, current)
        if returncode:
            print(EXIT_NOTE.format(code=returncode) + '\n' + ISOLATION_HINT if started else SANDBOX_START_FAILED,
                  file=sys.stderr)
        return returncode


SHELL_TOOLS = {'Bash', 'exec_command', 'functions.exec_command'}


def unapproved_outputs(value):
    """A business file that already existed when it was named as an output grants neither read nor overwrite."""
    since, found = value.get('task_started'), set()
    for path in value.get('outputs', []):
        if (Path(path).suffix.lower() in BUSINESS_SUFFIXES - {'.txt'} and os.path.isfile(path)
                and not generated_output_matches(Path(path), value)):
            born = getattr(os.stat(path), 'st_birthtime', None)
            if since is None or born is None or born < since:
                found.add(path)
    return found


def unclaimed_results(value):
    '''A requested result that exists but was not written by the assistant is somebody's own file.'''
    return {path for path in value.get('expected_results', [])
            if os.path.isfile(path) and not generated_output_matches(Path(path), value)}


def maintenance_originals(value):
    """Originals that are closed to every tool: protected, unreleased or never approved."""
    originals = (set(value.get('protected_inputs', [])) | unreleased_originals(value) | unapproved_outputs(value)
                 | unclaimed_results(value))
    return originals - released_originals(value)


def sandbox_deny_paths(paths):
    found = set()
    for path in paths:
        for spelling in (os.path.abspath(path), os.path.realpath(path)):
            # The sandbox reads *?[] as glob syntax; "?" still covers the literal character, so a deny only widens.
            found.add(re.sub(r'[*?\[\]]', '?', spelling))
    return sorted(found)


def maintenance_rewrite(event, tool, args, value, marker):
    command = args.get('command', args.get('cmd'))
    if not isinstance(command, str):
        return block(event)
    cwd = event.get('cwd') if isinstance(event.get('cwd'), str) and event.get('cwd') else os.getcwd()
    if isinstance(args.get('workdir'), str) and args['workdir']:
        cwd = os.path.join(cwd, os.path.expanduser(args['workdir']))
    runner = shlex.join([privacy_python(), '-I', str(Path(__file__).resolve()), '--maintenance-exec',
                         str(marker), command, value.get('revision', ''), cwd])
    updated = dict(args)
    updated['command' if tool == 'Bash' else 'cmd'] = runner
    for key in ('command', 'cmd'):
        if key in updated: updated[key] = runner
    if tool != 'Bash':
        updated['sandbox_permissions'] = 'require_escalated'
        updated['justification'] = '是否允许启动受控维护执行？私密目录和未放行原件保持隔离，不开放网络。'
        updated.pop('prefix_rule', None)
    return {'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'allow',
                                   'updatedInput': updated}}


def run_maintenance(marker, command, revision, cwd):
    """Ordinary maintenance shell, with the OS refusing private roots and unreleased originals.

    Unlike run_scoped it approves no inputs, registers no outputs and never changes task state."""
    import importlib.util
    root = Path(__file__).resolve().parent
    sys.path.insert(0, str(root))
    spec = importlib.util.spec_from_file_location('scope_safe_runtime', root / 'safe_files.py')
    safe = importlib.util.module_from_spec(spec); spec.loader.exec_module(safe)
    if marker.is_symlink() or marker.stat().st_nlink != 1: raise ValueError('INVALID_TASK_STATE')
    value = json.loads(marker.read_text())
    if value.get('revision', '') != revision: raise ValueError('TASK_SCOPE_CHANGED')
    task = marker.parent / 'maintenance' / marker.stem
    for path in [task, *task.parents]:
        if path.is_symlink(): raise ValueError('LINKED_TASK_DIRECTORY')
    if not os.path.isabs(cwd) or not os.path.isdir(cwd): raise ValueError('UNSAFE_WORKDIR')
    work = os.path.realpath(cwd)
    if work == '/' or protected_path(work): raise ValueError('UNSAFE_WORKDIR')
    originals = maintenance_originals(value)
    for original in originals:
        # A second hard link would be an undenied name for the same bytes.
        if os.path.isfile(original) and os.stat(original).st_nlink != 1:
            raise ValueError('UNSAFE_PROTECTED_INPUT')
    nearby = nearby_unopened_files(value, work) if value.get('data_session') else []
    denied = sandbox_deny_paths([*private_roots(), marker.parent, *originals, *nearby])
    with tempfile.TemporaryDirectory(prefix='aim-', dir='/private/tmp') as temporary:
        # Default-readable areas stay readable; allowRead stays empty because it would override denyRead.
        writable = [temporary] + ([] if re.search(r'[*?\[\]]', work) else [work])
        writable += writable_results(command, work, value)
        policy_path, env = isolation(safe, task, temporary,
                                     {'denyRead': denied, 'allowRead': [], 'allowWrite': writable, 'denyWrite': denied})
        returncode, started = run_isolated(safe, policy_path, command, env, work, temporary)
    if returncode:
        print(EXIT_NOTE.format(code=returncode) if started else SANDBOX_START_FAILED, file=sys.stderr)
    return returncode


ISOLATION_HINT = '提示：受控环境不能读取私密目录、未放行原件和未点名的业务文件，也没有网络。批准文件请直接写绝对路径（会自动替换为批准的快照）。'
NATIVE_APPROVAL_HINT = '提示：外层权限不足。请通过客户端原生审批（require_escalated）重试同一条受控命令；内层文件隔离保持开启，不得关闭。'

CODE_SUFFIXES = {'.py', '.js', '.mjs', '.ts', '.sh', '.toml', '.yaml', '.yml', '.cfg', '.ini', '.md', '.html', '.css'}
SHELL_META = re.compile(r'[;&|<>`$\n\r\\*?\[\]{}~]')
# Exact argument lists that print names or statistics only. Anything else takes the controlled path.
CONTENT_FREE_GIT = {
    ('status',), ('status', '--short'), ('status', '-s'), ('status', '-sb'), ('status', '--porcelain'),
    ('status', '--short', '--branch'), ('diff', '--stat'), ('diff', '--name-only'), ('diff', '--name-status'),
    ('diff', '--shortstat'), ('diff', '--numstat'), ('diff', '--cached', '--stat'),
    ('diff', '--cached', '--name-only'), ('diff', '--cached', '--name-status'), ('show', '--stat'),
    ('show', '--stat', 'HEAD'), ('log', '--oneline'), ('branch',), ('branch', '--show-current'),
    ('rev-parse', 'HEAD'), ('rev-parse', '--show-toplevel'), ('ls-files',)}
READER_FLAGS = {'cat': r'-[nbsetuv]+', 'head': r'-(?:[nc]\+?\d+|\d+)', 'tail': r'-(?:[nc]\+?\d+|\d+)',
                'wc': r'-[lwcm]+', 'stat': r'-x', 'file': r'-b'}


def grep_operands(rest):
    """File operands of a non-recursive grep, or None when any option is not fully understood."""
    positional, pattern_given, options, index = [], False, True, 0
    while index < len(rest):
        word = rest[index]
        index += 1
        if not options or not word.startswith('-') or word == '-':
            positional.append(word)
        elif word == '--':
            options = False
        elif word.startswith('--regexp='):
            pattern_given = True
        elif word == '--regexp':
            if index >= len(rest): return None
            pattern_given = True
            index += 1
        elif word in {'--line-number', '--ignore-case', '--fixed-strings', '--extended-regexp', '--count'}:
            continue
        else:
            found = re.fullmatch(r'-[niEFwxclLhHovqs]*(?:([eABCm])(.*))?', word)
            if not found: return None
            letter, attached = found.group(1), found.group(2)
            if letter:
                if not attached:
                    if index >= len(rest): return None
                    attached = rest[index]
                    index += 1
                if letter == 'e':
                    pattern_given = True
                elif not attached.isdigit():
                    return None
    if not pattern_given:
        if not positional: return None
        positional = positional[1:]
    return positional


def _watched_paths(value):
    """Originals and failed inputs of the running task; everything else is not business data."""
    watched = {os.path.realpath(v['path']) for v in value.get('inputs', []) if v['role'] != 'code'}
    watched |= {os.path.realpath(p) for p in value.get('failed_inputs', [])}
    watched |= {os.path.realpath(p) for p in set(value.get('protected_inputs', [])) - released_originals(value)}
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
    if name == 'pwd' and not rest:
        return True
    if name == 'git':
        arguments = tuple(rest)
        if len(arguments) == 3 and arguments[:2] == ('log', '--oneline') and re.fullmatch(r'-\d+', arguments[2]):
            arguments = arguments[:2]
        return arguments in CONTENT_FREE_GIT
    if name == 'sed':
        return (len(rest) == 3 and rest[0] == '-n' and re.fullmatch(r'\d+(?:,\d+)?p', rest[1]) is not None
                and _plain_code_file(rest[2], cwd, watched))
    if name in READER_FLAGS:
        files, index = [], 0
        while index < len(rest):
            word = rest[index]
            index += 1
            if name in {'head', 'tail'} and word in {'-n', '-c'}:
                if index >= len(rest) or not re.fullmatch(r'\+?\d+', rest[index]):
                    return False
                index += 1
            elif word.startswith('-'):
                if not re.fullmatch(READER_FLAGS[name], word):
                    return False
            else:
                files.append(word)
        return bool(files) and all(_plain_code_file(w, cwd, watched) for w in files)
    if name == 'grep':
        files = grep_operands(rest)
        return bool(files) and all(_plain_code_file(w, cwd, watched) for w in files)
    if name == 'ls':
        if any(w.startswith('-') and not re.fullmatch(r'-[1AaFGhlrSt]+', w) for w in rest):
            return False
        positional = [w for w in rest if not w.startswith('-')]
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


def harmless_command(command):
    '''Commands that list names or print metadata: they open no file content and run no repository program.'''
    unquoted = re.sub(r'\'[^\']*\'|"[^"$`\\]*"', ' Q ', command)
    if SHELL_META.search(unquoted):
        return False
    try:
        words = shlex.split(command)
    except ValueError:
        return False
    if not words:
        return False
    name, rest = words[0], words[1:]
    if name in {'ls', 'pwd', 'whoami', 'which', 'echo'}:
        return True
    if name == 'date':
        return all(word.startswith(('+', '-u', '-I')) for word in rest)
    if name == 'find':
        return not any(word in {'-exec', '-execdir', '-ok', '-okdir', '-delete', '-fls'} or word.startswith('-fprint')
                       for word in rest)
    if name == 'git' and rest:
        # status and diff refresh the index and may start fsmonitor or filter programs; these do not.
        if rest[0] == 'log':
            return all(re.fullmatch(r'--oneline|--all|--graph|--decorate|-\d+|-n\d*|\d+|--format=.*|--pretty=.*', word)
                       for word in rest[1:])
        if rest[0] == 'branch':
            return all(word in {'--show-current', '-a', '-v', '-vv', '-r', '--list'} for word in rest[1:])
        if rest[0] == 'rev-parse':
            return all(re.fullmatch(r'HEAD|--short|--abbrev-ref|--show-toplevel|--is-inside-work-tree', word)
                       for word in rest[1:])
    return False


def produced_during_task(path, value, cwd):
    '''A file that appeared under the working directory after the task began is its own output.'''
    try:
        status = os.stat(path)
        born, since = getattr(status, 'st_birthtime', None), value.get('task_started')
        if born is None or since is None or born < since:
            return False
        real = os.path.realpath(path)
        # The gateway's own files are judged by their published state, never by their age.
        if real.startswith(os.path.realpath(STATE.parent.parent) + '/'):
            return False
        roots = [os.path.realpath(cwd)] if isinstance(cwd, str) and cwd else []
        return any(real.startswith(root.rstrip('/') + '/') for root in [*roots, '/private/tmp'])
    except OSError:
        return False


def referenced_files(tool, args, cwd):
    '''Existing files a call names as locations; text that is only written somewhere is not one.'''
    authoring = tool in AUTHORING_TOOLS or any(text.lstrip().startswith('*** Begin Patch')
                                               for _, text in string_values(args))
    bases = working_directories(args, cwd)
    for kind, word in path_references(args):
        if kind == 'content' or authoring and kind != 'path':
            continue
        for candidate in [c for name in brace_expansions(word) for c in path_candidates(name, bases)]:
            matches = expand_glob(candidate, recursive=True)[:200] if re.search(r'[*?\[]', candidate) else [candidate]
            for match in matches:
                if os.path.isfile(match):
                    yield match


def reads_only_open_files(tool, args, value, cwd):
    '''One plain reader of approved files or this task's own results: nothing else can come out of it.'''
    command = args.get('command', args.get('cmd'))
    if tool not in SHELL_TOOLS or SHELL_META.search(command):
        return False
    try:
        name, *rest = shlex.split(command)
    except ValueError:
        return False
    if name == 'sed' and len(rest) == 3 and rest[0] == '-n' and re.fullmatch(r'\d+(?:,\d+)?p', rest[1]):
        rest = rest[2:]
    elif name not in READER_FLAGS:
        return False
    elif name in {'head', 'tail'} and len(rest) > 2 and rest[0] in {'-n', '-c'} and re.fullmatch(r'\+?\d+', rest[1]):
        rest = rest[2:]
    files = [word for word in rest if not (word.startswith('-') and re.fullmatch(READER_FLAGS.get(name, r'(?!)'), word))]
    unopened, bases = unopened_checker(value, cwd), working_directories(args, cwd)
    def readable(word):
        found = [path for path in path_candidates(word, bases) if os.path.isfile(path)]
        return bool(found) and all(
            not os.path.islink(path) and os.stat(path).st_nlink == 1
            and Path(path).suffix.lower() in BUSINESS_SUFFIXES - {'.txt'} and not unopened(path) for path in found)
    return bool(files) and all(not word.startswith('-') and readable(word) for word in files)


def unopened_checker(value, cwd):
    '''Tells whether an existing spreadsheet or document is one nobody named or approved for this task.'''
    spelled = lambda paths: {os.path.realpath(p).casefold() for p in paths}
    # scoped_files holds only approved inputs and intact anonymised copies; a failed copy is not among them.
    opened = spelled([*scoped_files(value), *released_originals(value)])
    closed, outputs = spelled(maintenance_originals(value)), spelled(value.get('outputs', []))

    def unopened(path):
        if Path(path).suffix.lower() not in BUSINESS_SUFFIXES - {'.txt'}:
            return False
        real = os.path.realpath(path)
        if real.casefold() in closed:
            return True      # registered as an original: never counts as this task's own output
        if real.casefold() in opened or generated_output_matches(Path(os.path.abspath(path)), value):
            return False
        # A declared output counts anywhere once the task has written it; others only under the working directory.
        folder = os.path.dirname(real) if real.casefold() in outputs else cwd
        return not produced_during_task(path, value, folder)
    return unopened


def unopened_business_file(tool, args, value, cwd):
    '''During a data task, a spreadsheet or document nobody named or approved stays closed.'''
    unopened = unopened_checker(value, cwd)
    return next((path for path in referenced_files(tool, args, cwd) if unopened(path)), None)


# The whole policy travels on the command line, which macOS caps; about 200 KB of denied paths no longer starts.
DENIED_PATH_BYTES = 110_000


def nearby_unopened_files(value, cwd, limit=300_000):
    '''Unapproved documents beside the inputs and in the working directory, for the OS to refuse as well.

    A script can find files without naming them, so naming checks alone do not cover these. The list is capped
    by the size of its paths; inputs' folders and newer files come first.'''
    unopened, found, seen = unopened_checker(value, cwd), {}, 0
    beside = {os.path.dirname(item['path']) for item in value.get('inputs', [])}
    roots = [*[(folder, False, 0) for folder in sorted(beside)], *([(cwd, True, 1)] if cwd else [])]
    for root, deep, rank in roots:
        for folder, names, files in os.walk(root):
            names[:] = [n for n in names if deep and not n.startswith('.') and n not in {'node_modules', 'Library'}]
            for name in files:
                seen += 1
                path = os.path.join(folder, name)
                if path not in found and unopened(path) and os.path.isfile(path):
                    found[path] = (rank, -os.stat(path).st_mtime)
            if seen >= limit:
                break
    kept, size = [], 0
    for path in sorted(found, key=found.get):
        size += len(os.fsencode(path))
        if size > DENIED_PATH_BYTES:
            break
        kept.append(path)
    return kept


def runs_unconfined_code(tool, args):
    '''Screen, REPL and command tools outside the shell: nothing here can confine what they read.'''
    if re.search(SCREEN_TOOLS, tool, re.I) or tool in {'Monitor', 'write_stdin', 'functions.write_stdin'}:
        return True
    return (tool not in SHELL_TOOLS | AUTHORING_TOOLS and isinstance(args, dict)
            and any(key in args for key in ('command', 'cmd', 'code', 'script'))
            and not any(text.lstrip().startswith('*** Begin Patch') for _, text in string_values(args)))


def searches_unopened_table(tool, args, value, cwd, limit=2000):
    '''A content search over a folder reads every text table in it, named or not.'''
    if tool not in {'Grep', 'grep_search'} or not isinstance(args, dict):
        return None
    unopened, pattern, seen = unopened_checker(value, cwd), args.get('glob'), 0
    for folder, names, files in os.walk(canonical_path(args.get('path') or '.', cwd)):
        names[:] = [n for n in names if not n.startswith('.') and n != 'node_modules']
        for name in files:
            seen += 1
            wanted = not isinstance(pattern, str) or '{' in pattern or name_matches(name, pattern, unreadable=True)
            if Path(name).suffix.lower() in {'.csv', '.tsv'} and wanted and unopened(os.path.join(folder, name)):
                return os.path.join(folder, name)
        if seen >= limit:
            break
    return None


def sends_outward(tool):
    if tool == 'Artifact':
        return True
    if not tool.startswith('mcp__') or tool.startswith('mcp__local_privacy__'):
        return False
    words = {word.lower() for word in re.split(r'[_.\-]+|(?<=[a-z0-9])(?=[A-Z])', tool[5:])}
    return bool(words & SENDING_WORDS or words & CHANGING_WORDS and re.search(OUTBOUND_SERVICES, tool[5:], re.I))


def shell_overwrites_input(args, value, cwd, command=None):
    '''Visible writes over an input of the task. A script file's own writes cannot be seen here.'''
    command = args.get('command', args.get('cmd')) if command is None else command
    inputs = {os.path.realpath(item['path']).casefold() for item in value.get('inputs', []) if item['role'] != 'code'}
    if not inputs or not isinstance(command, str):
        return None
    bases = working_directories(args, cwd)

    def hit(word):
        for name in brace_expansions(word):
            for candidate in path_candidates(name, bases):
                for match in (expand_glob(candidate) if re.search(r'[*?\[]', candidate) else [candidate]):
                    if os.path.realpath(match).casefold() in inputs:
                        return match
        return None

    for line in command.splitlines():
        lexer = shlex.shlex(line, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        try:
            tokens = list(lexer)
        except ValueError:
            tokens = line.split()
        segment = []
        for token in [*tokens, ';']:
            if token and set(token) <= set(';|&()') and token not in {'&>', '>|'}:
                targets, words, redirected = [], [], False
                for word in segment:
                    if word and set(word) <= set('<>&|') and set(word) & set('<>'):
                        redirected = '>' in word
                    elif redirected:
                        targets.append(word)
                        redirected = False
                    else:
                        words.append(word)
                while words and (re.match(r'\w+=', words[0]) or words[0] in {'sudo', 'env', 'command', 'nohup', 'time'}):
                    words.pop(0)
                if words:
                    name, rest = os.path.basename(words[0]), [w for w in words[1:] if not w.startswith('-')]
                    if name in {'rm', 'mv', 'truncate', 'shred', 'unlink', 'tee'}:
                        targets += rest
                    elif name in {'cp', 'ln', 'install', 'rsync', 'ditto'} and rest:
                        targets.append(rest[-1])
                    elif name == 'sed' and any(w.startswith(('-i', '--in-place')) for w in words[1:]):
                        targets += rest
                    elif name == 'dd':
                        targets += [w[3:] for w in words[1:] if w.startswith('of=')]
                    elif name in {'sh', 'bash', 'zsh'}:
                        for position, word in enumerate(words[:-1]):
                            if re.fullmatch(r'-[a-z]*c', word):
                                if found := shell_overwrites_input(args, value, cwd, words[position + 1]):
                                    return found
                for target in targets:
                    if found := hit(target):
                        return found
                segment = []
            else:
                segment.append(token)
    literal = r'["\']([^"\'\n]+)["\']'
    for pattern in (r'open\(\s*' + literal + r'\s*,\s*(?:mode\s*=\s*)?["\'](?:[wax]|r\+)',
                    r'(?:save|to_excel|to_csv|to_json|remove|unlink|rename|replace|rmtree)\(\s*(?:[^()]*?,\s*)?' + literal,
                    r'(?:copy\w*|move)\([^()]*,\s*' + literal,
                    r'Path\(\s*' + literal + r'\s*\)\s*\.\s*(?:write_text|write_bytes|unlink|rename|replace)'):
        for match in re.finditer(pattern, command):
            if found := hit(match.group(1)):
                return found
    return None


def writes_to_input(tool, args, value, cwd):
    '''Writing tools never overwrite an input of the task; program code the user handed over is editable.'''
    if tool not in AUTHORING_TOOLS and not any(text.lstrip().startswith('*** Begin Patch')
                                               for _, text in string_values(args)):
        return None
    inputs = {os.path.realpath(item['path']).casefold() for item in value.get('inputs', []) if item['role'] != 'code'}
    for path in referenced_files(tool, args, cwd):
        if os.path.realpath(path).casefold() in inputs:
            return path
    return None


def foreign_tool_output(tool, args, event):
    '''Saved outputs of another session were never released to this one.'''
    requested = args.get('file_path', args.get('path', '')) if tool == 'Read' and isinstance(args, dict) else ''
    return (isinstance(requested, str) and '/.claude/projects/' in requested and '/tool-results/' in requested
            and not own_tool_output(event, requested))


def changed_approved_input(tool, args, value, cwd):
    '''A release covers the bytes the user approved, not whatever later took their place.'''
    pinned = {os.path.realpath(item['path']).casefold(): item['identity']
              for item in value.get('inputs', []) if item['role'] in {'safe', 'template'} and item.get('identity')}
    for path in referenced_files(tool, args, cwd):
        identity = pinned.get(os.path.realpath(path).casefold())
        if identity:
            status = os.stat(path)
            if [status.st_dev, status.st_ino, status.st_size, status.st_mtime_ns] != identity:
                return path
    return None


def scoped_rewrite(event, tool, args, value, marker):
    command = args.get('command', args.get('cmd'))
    cwd = event.get('cwd') if isinstance(event.get('cwd'), str) and event.get('cwd') else os.getcwd()
    if isinstance(args.get('workdir'), str) and args['workdir']:
        cwd = os.path.join(cwd, os.path.expanduser(args['workdir']))
    runner = shlex.join([privacy_python(), '-I', str(Path(__file__).resolve()), '--scoped-exec', str(marker),
                         command, value['revision'], cwd])
    updated = dict(args); updated['command' if tool == 'Bash' else 'cmd'] = runner
    for key in ('command', 'cmd'):
        if key in updated: updated[key] = runner
    if tool != 'Bash':
        # Native approval for the scoped launch; file isolation inside stays on.
        updated['sandbox_permissions'] = 'require_escalated'
        updated['justification'] = '是否允许启动本次受控执行？私密目录和未放行原件保持隔离，不开放网络。'
        updated.pop('prefix_rule', None)
    return {'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'allow', 'updatedInput': updated}}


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
                or system_alias_target(Path(words[1])) != system_alias_target(launcher)
                or words[2] != '--job' or launcher.is_symlink()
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
                    or system_alias_target(Path(value.get('artifacts', {}).get(roster['artifact_id'], '')))
                       != system_alias_target(Path(roster['path']))):
                return False
        source = Path(spec['source'])
        return (source.is_absolute() and source.suffix.lower() == '.xlsx'
                and generated_output_matches(source, value)
                and spec['sha256'] == registered_digest(source, value))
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


def registered_digest(path, value):
    """Digest recorded for this path under either system alias spelling; user links never match."""
    outputs = value.get('generated_outputs', {})
    if str(path) in outputs:
        return outputs[str(path)]
    wanted = system_alias_target(Path(path))
    return next((digest for name, digest in outputs.items() if system_alias_target(Path(name)) == wanted), None)


def generated_output_matches(path, value):
    """Only trust a tool-confirmed output whose bytes and path still match."""
    digest = registered_digest(path, value)
    if not digest or protected_path(path) or str(path) in _watched_paths(value):
        return False
    real = system_alias_target(path)
    if any(p.is_symlink() for p in [real, *real.parents]):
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
    if kind == 'PostToolUseFailure':
        # Only a failed gateway call changes state; a failed authoring tool registers nothing.
        if event.get('tool_name') not in TOOLS:
            return {}
        kind = 'PostToolUse'
        event = dict(event, hook_event_name=kind, tool_response={
            'isError': True, 'content': [{'type': 'text', 'text': str(event.get('error', ''))}]})
    if kind == 'UserPromptSubmit':
        prompt = absolute_paths(event.get('prompt', ''), event.get('cwd'))
        requested = requested_results(prompt)
        exposed = pasted_identifiers(event.get('prompt', ''))
        if exposed:
            return {'decision': 'block', 'reason': PASTE_BLOCKED + '、'.join(f'{name} {count} 处' for name, count in exposed.items())}
        generated = value.get('generated_outputs', {})
        previous = value if marker.exists() else {'required': False}
        hold = set(previous.get('paste_hold', []))
        if asks_protection(prompt):
            named = {os.path.abspath(unquote(m.group())) for m in re.finditer(PATH_PATTERN, prompt, re.I)}
            hold |= {path for path in named | set(previous.get('protected_inputs', [])) | unreleased_originals(previous)
                     if orca_paste_attachment(path)}
        else:
            previous = release_clean_pastes(previous, hold)
            prompt = strip_releasable_pastes(prompt, hold)
        follow_up = False
        if not asks_protection(prompt):
            named = {os.path.abspath(unquote(m.group())) for m in re.finditer(PATH_PATTERN, prompt, re.I)}
            own = {path for path in named if generated_output_matches(Path(path), previous)}
            if own:
                follow_up = own == named and bool(previous.get('inputs'))
                prompt = re.sub(PATH_PATTERN, lambda m: ' ' if os.path.abspath(unquote(m.group())) in own else m.group(),
                                prompt, flags=re.I)
        carried = set(previous.get('protected_inputs', [])) | unreleased_originals(previous)
        value = dict(previous) if follow_up else next_scope(prompt, previous)
        if previous.get('runs'): value['runs'] = previous['runs']
        released = release_content(prompt, previous)
        if released: value['content_released'] = released
        if previous.get('content_held') and not says_release(prompt): value['content_held'] = previous['content_held']
        else: value.pop('content_held', None)
        expected = set(previous.get('expected_results', [])) | requested
        if expected: value['expected_results'] = sorted(expected)
        if generated: value['generated_outputs'] = generated
        if hold: value['paste_hold'] = sorted(hold)
        if previous.get('native_approval_hint'): value['native_approval_hint'] = True
        # Files newer than the start of the data task count as its outputs; follow-ups keep that start.
        value['data_session'] = data_session(prompt, previous, value)
        ongoing = previous.get('required') or previous.get('inputs') or previous.get('data_session')
        value['task_started'] = ongoing and previous.get('task_started') or time.time()
        value['protected_inputs'] = sorted((carried | unreleased_originals(value)) - released_originals(value))
        value['turn_id'] = event.get('turn_id')
        value['revision'] = uuid4().hex
        save_state(marker, value)
        if mentions_original(event.get('prompt', ''), event, value):
            return {'decision': 'block', 'reason': MENTION_BLOCKED}
        signature = privacy_context_signature(value)
        changed = value.get('privacy_context_signature') != signature
        if changed:
            value['privacy_context_signature'] = signature
            save_state(marker, value)
        # Enforcement remains active on every tool call; only repeated guidance is suppressed.
        guidance = [RULE, USAGE, LOCAL_RULE] if changed and value['required'] else []
        # Codex cannot nest the isolation inside its own sandbox, and drops approval flags added by a hook.
        if (event.get('turn_id') and '/.claude/' not in str(event.get('transcript_path', ''))
                and not value.get('native_approval_hint')
                and (maintenance_originals(value)
                     or value['data_session'] and nearby_unopened_files(value, event.get('cwd')))):
            value['native_approval_hint'] = True
            save_state(marker, value)
            guidance.append(NATIVE_APPROVAL_PROMPT)
        if not guidance:
            return {}
        return {'hookSpecificOutput': {'hookEventName': kind, 'additionalContext': '\n'.join(guidance)}}
    if kind in {'PreToolUse', 'PostToolUse'}:
        if (value.get('turn_id') and event.get('turn_id') and value['turn_id'] != event['turn_id']
                and not event.get('agent_id')):
            return block(event)
        if kind == 'PreToolUse' and private_display_denied(event):
            return {'hookSpecificOutput': {'hookEventName':kind, 'permissionDecision':'deny',
                                          'permissionDecisionReason':LOCAL_RULE}}
        tool = event.get('tool_name', '')
        args = event.get('tool_input', {})
        if tool in NO_FILE_TOOLS:
            return {}   # none of these reads local files
        if kind == 'PreToolUse':
            held = held_content(tool, args, value, event.get('cwd'))
            if held:
                value['content_held'] = sorted(set(value.get('content_held', [])) | {held})
                save_state(marker, value)
                return deny(CONTENT_REASON.format(name=Path(held).name))
        if kind == 'PreToolUse' and tool not in TOOLS and references_protected_original(
                tool, args, value, event.get('cwd')):
            if value.get('confirmation_required') or any(v['role'] == 'unknown' for v in value.get('inputs', [])):
                return deny('INPUT_ROLE_REQUIRED：请用户确认待读取文件：不需要脱敏就回复“放行”，否则走网关脱敏。')
            return deny(blocked_reason(value, maintenance_originals(value)))
        if tool == 'Read' and isinstance(args, dict) and own_tool_output(event, args.get('file_path', args.get('path'))):
            return {}
        if tool == 'Read' and isinstance(args, dict):
            # One canonical spelling for scope lookup, pinned identity and snapshotting.
            key = 'file_path' if 'file_path' in args else 'path'
            if isinstance(args.get(key), str) and args[key]:
                args = dict(args, **{key: canonical_path(args[key], event.get('cwd'))})
        if kind == 'PreToolUse' and tool == 'Read':
            requested = args.get('file_path', args.get('path', ''))
            if isinstance(requested, str) and requested and Path(requested).suffix.lower() in BUSINESS_SUFFIXES:
                path = os.path.abspath(requested)
                known = {v['path'] for v in value.get('inputs', [])} | set(value.get('outputs', [])) | set(value.get('prepared', []))
                if generated_output_matches(Path(path), value): known.add(path)
                if path not in known and not releasable_paste(path, value.get('paste_hold', [])):
                    value.setdefault('inputs', []).append({'path': path, 'role': 'sensitive', 'ready': False})
                    value['required'] = value['data_session'] = True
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
                    # Keep preparation failure diagnostics without revoking an explicit release.
                    code = gateway_error_code(event)
                    if tool.endswith('prepare_file') and origin:
                        value.setdefault('prepare_failures', {})[origin] = code or 'LOCAL_PRIVACY_CHECK_FAILED'
                    released = any(item.get('path') == origin and item.get('role') in {'safe', 'template'}
                                   for item in value.get('inputs', []))
                    if not released:
                        failures.add(origin or '*')
                elif tool.endswith('prepare_file'):
                    failures.discard(origin)
                    value.get('prepare_failures', {}).pop(origin, None)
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
        if trusted_claude_launcher(tool, args):
            if not guarded or kind == 'PostToolUse' or tool == 'Bash':
                return {}
            updated = dict(args)      # command unchanged; the client's native approval lets the inner sandbox start
            updated['sandbox_permissions'] = 'require_escalated'
            updated['justification'] = '是否允许启动受控 Claude？它在独立文件隔离中运行，只能读取已脱敏产物。'
            updated.pop('prefix_rule', None)
            return {'hookSpecificOutput': {'hookEventName': kind, 'permissionDecision': 'allow', 'updatedInput': updated}}
        if anonymous_output(event, value, marker):
            return {}
        if kind == 'PostToolUse':
            # A declared write that did not produce the declared bytes is reported, and stays unregistered.
            pending = value.get('pending_outputs', {})
            if guarded and pending and any(os.path.abspath(path) in pending
                                           for path in referenced_files(tool, args, event.get('cwd'))):
                return block(event)
            return {}
        closed = maintenance_originals(value)
        watching = value.get('data_session')
        if not guarded and not closed and not watching:
            return {}
        cwd = event.get('cwd')
        unreadable = lambda path: deny(UNOPENED_REASON.format(name=Path(path).name))
        if guarded and (found := writes_to_input(tool, args, value, cwd) or
                        tool in SHELL_TOOLS and isinstance(args, dict) and shell_overwrites_input(args, value, cwd)):
            return deny(f'LOCAL_PRIVACY_REQUIRED：{Path(found).name} 是本任务的原件，只读；请写到新文件。')
        if tool in SHELL_TOOLS:
            command = args.get('command', args.get('cmd')) if isinstance(args, dict) else None
            if not isinstance(command, str):
                return block(event) if guarded or closed else {}
            if command.strip() in {'true', ':'} or harmless_command(command):
                return {}
            inspection = static_code_inspection(tool, args, value, cwd)
            if inspection and shlex.split(command)[0] != 'git':
                return {}
            if (guarded or watching) and not inspection:
                if found := unopened_business_file(tool, args, value, cwd):
                    return unreadable(found)
                if guarded and changed_approved_input(tool, args, value, cwd):
                    return deny('APPROVED_INPUT_CHANGED：放行后文件内容已变化，请重新放行或脱敏。')
            if not closed:
                work = cwd
                if isinstance(work, str) and isinstance(args.get('workdir'), str) and args['workdir']:
                    work = os.path.join(work, os.path.expanduser(args['workdir']))
                # A script finds files without naming them, so unnamed documents nearby need the OS to refuse them.
                if (not watching or inspection or reads_only_open_files(tool, args, value, cwd)
                        or not nearby_unopened_files(value, work)):
                    return {}  # nothing to keep away from this command, so it runs as written
            if guarded and scoped_files(value):
                return scoped_rewrite(event, tool, args, value, marker)
            return maintenance_rewrite(event, tool, args, value, marker)
        if not guarded:
            if watching and (found := unopened_business_file(tool, args, value, cwd)
                             or searches_unopened_table(tool, args, value, cwd)):
                return unreadable(found)
            return {}
        if download_controls_only(tool, args):
            return {}
        if found := unopened_business_file(tool, args, value, cwd) or searches_unopened_table(tool, args, value, cwd):
            return unreadable(found)
        if foreign_tool_output(tool, args, event):
            return deny('LOCAL_PRIVACY_REQUIRED：其他会话保存的工具输出不在本任务范围内。')
        if tool == 'Read':
            requested = args.get('file_path', args.get('path', ''))
            if not requested:
                return block(event)
            if (os.path.abspath(requested) in scoped_files(value)
                              or generated_output_matches(Path(requested), value)):
                identity, digest = pinned_identity(value, requested)
                snapshot = freeze_input(requested, state / 'tasks' / marker.stem / 'snapshots', identity, digest)
                updated = dict(args); updated['file_path' if 'file_path' in args else 'path'] = str(snapshot)
                return {'hookSpecificOutput': {'hookEventName': kind, 'permissionDecision': 'allow', 'updatedInput': updated}}
        # Screen and REPL tools run code this hook cannot confine, or show a page not yet anonymised: they wait
        # while an original is closed or the task is still expecting its data.
        if (closed or value.get('implicit_pending')) and runs_unconfined_code(tool, args):
            return deny(blocked_reason(value, closed))
        if value.get('inputs') and (re.search(WEB_TOOLS, tool, re.I) or sends_outward(tool)):
            return deny('LOCAL_PRIVACY_REQUIRED：本任务正在处理业务数据，联网检索和对外发送暂停；'
                        '另发一条不涉及这份数据的新要求即恢复。')
        return {}
    return {}


# Tools whose new files can be the assistant's own work.
PRODUCING_TOOLS = SHELL_TOOLS | AUTHORING_TOOLS | {'mcp__node_repl__js', 'mcp__node_repl.js'}
# A call that moves or fetches bytes does not make them the assistant's work.
BRINGS_FILES_IN = (r'(?<![\w.-])(?:cp|mv|ditto|rsync|scp|sftp|ln|curl|wget|unzip|tar|7z|gh|dws|lark-cli|osascript)(?![\w.-])'
                   r'|shutil\.(?:copy\w*|move|unpack_archive)|os\.(?:rename|replace)\(|copyFile|download|extractall')


def created_since(cwd, since, limit=4000):
    '''Spreadsheets and documents that appeared under the working directory after `since`.'''
    seen = 0
    for folder, names, files in os.walk(cwd):
        names[:] = [n for n in names if not n.startswith('.') and n not in {'node_modules', 'Library'}]
        for name in files:
            seen += 1
            path = os.path.join(folder, name)
            if Path(name).suffix.lower() not in BUSINESS_SUFFIXES or os.path.islink(path):
                continue
            try:
                status = os.stat(path)
            except OSError:
                continue
            born = getattr(status, 'st_birthtime', None)
            if born is not None and born >= since and status.st_nlink == 1:
                yield path
        if seen >= limit:
            return


def born_since(path, since):
    try:
        status = os.stat(path, follow_symlinks=False)
    except OSError:
        return False
    born = getattr(status, 'st_birthtime', None)
    return born is not None and born >= since and stat.S_ISREG(status.st_mode) and status.st_nlink == 1


def record_outputs(event, state, result):
    '''Register files a call produced, so naming them later does not turn them into new originals.'''
    kind, tool, args = event.get('hook_event_name'), event.get('tool_name', ''), event.get('tool_input', {})
    if kind not in {'PreToolUse', 'PostToolUse'} or tool not in PRODUCING_TOOLS or not isinstance(args, dict):
        return
    marker = state / (hashlib.sha256(event['session_id'].encode()).hexdigest() + '.json')
    if marker.is_symlink() or not marker.exists():
        return
    value = json.loads(marker.read_text())
    cwd = event.get('cwd')
    if not isinstance(cwd, str) or not os.path.isabs(cwd):
        return
    if isinstance(args.get('workdir'), str) and args['workdir']:
        cwd = os.path.join(cwd, os.path.expanduser(args['workdir']))
    runs, key = value.setdefault('runs', {}), str(event.get('tool_use_id') or 'last')
    registry = value.get('generated_outputs', {})
    if kind == 'PreToolUse':
        if result.get('hookSpecificOutput', {}).get('permissionDecision') == 'deny':
            return
        matched = [name for name in registry if generated_output_matches(Path(name), value)]
        known = {os.path.realpath(p).casefold() for p in [*matched, *released_originals(value), *scoped_files(value)]}
        unapproved = any(Path(path).suffix.lower() in BUSINESS_SUFFIXES and os.path.realpath(path).casefold() not in known
                         for path in referenced_files(tool, args, cwd))
        text = '\n'.join(text for name, text in string_values(args) if name in COMMAND_KEYS)
        moves = bool(re.search(BRINGS_FILES_IN, text, re.I))
        runs[key] = {'start': time.time(), 'matched': matched, 'moves': moves, 'adopt': not unapproved and not moves}
        for old in list(runs)[:-20]:
            del runs[old]
    else:
        run = runs.pop(key, None)
        if run is None:
            return
        # A write the hook has just reported as wrong stays unregistered.
        if not output_tool_failed(event) and result.get('decision') != 'block':
            changed = [name for name in run['matched']
                       if os.path.isfile(name) and os.stat(name).st_mtime >= run['start']]
            created = list(created_since(cwd, run['start'])) if run['adopt'] else []
            if not run.get('moves', True):
                created += [name for name in value.get('expected_results', []) if born_since(name, run['start'])]
            for name in [*changed, *created]:
                path = Path(name)
                if not protected_path(path) and not any(q.is_symlink() for q in [path, *path.parents]):
                    value.setdefault('generated_outputs', {})[str(path)] = hashlib.sha256(path.read_bytes()).hexdigest()
    save_state(marker, value)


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
            result = _hook(event, state)
            try:
                record_outputs(event, state, result)
            except Exception:
                pass      # bookkeeping never blocks a call; an unrecorded file is simply treated as new
            return result
    except Exception as error:
        # Still refused, but named for what it is, so it is not mistaken for a file that needs anonymising.
        return block(event, f'LOCAL_PRIVACY_HOOK_ERROR：隐私 hook 判断时内部出错（{type(error).__name__}），为安全起见拒绝。'
                            '这不表示有文件需要脱敏；请把出错的命令反馈给维护者。')


def main():
    scoped = len(sys.argv) in {5, 6} and sys.argv[1] == '--scoped-exec'
    maintenance = len(sys.argv) == 6 and sys.argv[1] == '--maintenance-exec'
    if scoped or maintenance:
        try:
            marker = Path(sys.argv[2])
            if marker.parent != STATE or marker.is_symlink(): raise ValueError('INVALID_TASK_STATE')
            if scoped:
                return_code = run_scoped(marker, *sys.argv[3:])
            else:
                return_code = run_maintenance(marker, sys.argv[3], sys.argv[4], sys.argv[5])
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
