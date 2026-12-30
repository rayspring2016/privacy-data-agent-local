"""Local-only display generation. Never return labels to an MCP caller."""
from copy import deepcopy
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import shutil

CSP = "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'none'; img-src data:; font-src 'none'; object-src 'none'; frame-src 'none'; form-action 'none'; base-uri 'none'"
LEGACY = ('data.js', '薪酬经营仪表盘.html', 'dashboard-desktop.png', 'dashboard-preview.png',
          'dashboard-company-cost.png', 'dashboard-mobile.png', 'dashboard-mobile-organizations.png')


def private_write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.write_text(text, encoding='utf-8')
    os.chmod(path, 0o600)


def page_html(folder, data, local):
    html = (folder / 'index.html').read_text()
    css, script = (folder / 'styles.css').read_text(), (folder / 'app.js').read_text()
    payload = json.dumps(data, ensure_ascii=False, separators=(',', ':')).replace('<', '\\u003c')
    html = html.replace('<link rel="stylesheet" href="styles.css">', '<style>' + css + '</style>')
    html = html.replace('<script src="data.js"></script>', '<script>window.PAYROLL_DATA = ' + payload + ';</script>')
    html = html.replace('<script src="app.js"></script>', '<script>' + script + '</script>')
    html = html.replace('<head>', '<head><meta http-equiv="Content-Security-Policy" content="' + CSP + '">', 1)
    if local:
        html = html.replace('<title>', '<title>本机私密显示 · ', 1)
    return html


def migrate_dashboard(folder, state):
    """Runs inside the trusted gateway; restored bytes never leave this process."""
    folder, state = Path(folder), Path(state)
    if any(p.is_symlink() for p in [folder, *folder.parents]):
        raise ValueError('INVALID_POLICY')
    private = state / 'local-display' / 'payroll'
    if any(p.is_symlink() for p in [private, *private.parents]):
        raise ValueError('INVALID_POLICY')
    private.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(private, 0o700)
    source = folder / 'data.js'
    if source.is_symlink() or source.stat().st_nlink != 1:
        raise ValueError('INVALID_POLICY')
    text = source.read_text()
    prefix = 'window.PAYROLL_DATA = '
    if not text.startswith(prefix):
        raise ValueError('INVALID_POLICY')
    data = json.loads(text[len(prefix):].strip().removesuffix(';'))
    labels_file = private / 'labels.json'
    if data['meta'].get('restoredOrganizations', 0):
        labels = {'artifact': data['meta'].get('artifact'),
                  'names': {g['id']:g['name'] for g in data['groups']}}
        private_write(labels_file, json.dumps(labels, ensure_ascii=False))
    elif labels_file.exists():
        labels = json.loads(labels_file.read_text())
        if labels['artifact'] != data['meta'].get('artifact'):
            raise ValueError('INVALID_POLICY')
    else:
        raise ValueError('INVALID_POLICY')
    anonymous = deepcopy(data)
    for i, group in enumerate(anonymous['groups'], 1):
        group.update(name=f'组织{i:02d}', restored=False)
    anonymous['meta'].update(restoredOrganizations=0, localDisplay=False, labelPolicy='anonymous_only')
    local_data = deepcopy(anonymous)
    for group in local_data['groups']:
        group.update(name=labels['names'][group['id']], restored=True)
    local_data['meta'].update(restoredOrganizations=len(labels['names']), localDisplay=True, labelPolicy='local_only')
    public_text = 'window.PAYROLL_DATA = ' + json.dumps(anonymous, ensure_ascii=False, separators=(',', ':')) + ';\n'
    public_html = page_html(folder, anonymous, False)
    private_html = page_html(folder, local_data, True)
    for name in labels['names'].values():
        if name in public_text or name in public_html:
            raise ValueError('PREPARED_VALUE_INVALID')
    archive = private / 'archive' / datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    archive.mkdir(parents=True, mode=0o700)
    moved = 0
    for filename in LEGACY:
        path = folder / filename
        if path.exists():
            if path.is_symlink():
                raise ValueError('INVALID_POLICY')
            shutil.move(str(path), archive / filename)
            os.chmod(archive / filename, 0o600)
            moved += 1
    source.write_text(public_text)
    (folder / '薪酬经营仪表盘.html').write_text(public_html)
    private_write(private / 'dashboard.html', private_html)
    # Dummy content supports live hook verification without reading private data.
    private_write(state / 'local-display' / '.privacy-probe', 'SAFE_SYNTHETIC_PROBE')
    report = {'status':'local_only', 'publicAnonymous':True, 'privateLabelCount':len(labels['names']),
              'privateNetworkBlocked':True, 'employeeIdentityRestored':False, 'archivedFiles':moved,
              'publicDigest':hashlib.sha256(public_text.encode()).hexdigest()}
    (folder / 'privacy-verification.json').write_text(json.dumps(report, indent=2))
    return report
