#!/usr/bin/env python3
"""Check (default) or apply (--apply) the privacy hooks of Claude Code and Codex.

Only the `hooks` subtree is changed. Configuration values are never printed.
The clients' own "trust these hooks" confirmation is not bypassed.
"""
import argparse
import json
import os
from pathlib import Path
import shlex
import stat
import sys
import tempfile
import time
from uuid import uuid4

CLIENTS = {
    'claude': (('UserPromptSubmit', 'PreToolUse', 'PostToolUse', 'PostToolUseFailure'), '*'),
    'codex': (('UserPromptSubmit', 'PreToolUse', 'PostToolUse'), '.*'),
}
REASON = 'LOCAL_PRIVACY_HOOK_UNAVAILABLE: the local privacy hook could not run, so this action is blocked.'


class ConfigError(Exception):
    pass


def fallback(event):
    if event == 'PreToolUse':
        return {'hookSpecificOutput': {'hookEventName': event, 'permissionDecision': 'deny',
                                       'permissionDecisionReason': REASON}}
    return {'decision': 'block', 'reason': REASON}


def hook_command(app, event):
    run = shlex.join(['/usr/bin/python3', '-I', str(app / 'desktop_hook.py')])
    denied = shlex.quote(json.dumps(fallback(event), separators=(',', ':')))
    # Output is captured first so a crash can never leave partial JSON in front of the refusal.
    return ('out=$(' + run + ') && [ -n "$out" ] && printf \'%s\\n\' "$out" || printf \'%s\\n\' ' + denied)


def is_privacy_hook(hook, app):
    command = hook.get('command') if isinstance(hook, dict) else None
    if not isinstance(command, str) or 'desktop_hook.py' not in command:
        return False
    try:
        words = shlex.split(command)
    except ValueError:
        return False
    for word in words:
        path = Path(os.path.expandvars(os.path.expanduser(word.rstrip(');'))))
        if path.name == 'desktop_hook.py' and (
                path.parent == app or 'privacy' in str(path).casefold() or (path.parent / 'safe_files.py').is_file()):
            return True
    return False


def merge(config, app, events, matcher):
    hooks = config.setdefault('hooks', {})
    if not isinstance(hooks, dict):
        raise ConfigError('INVALID_HOOKS')
    changed = 0
    for event in events:
        groups = hooks.get(event, [])
        if not isinstance(groups, list) or not all(
                isinstance(group, dict) and isinstance(group.get('hooks'), list) for group in groups):
            raise ConfigError('INVALID_HOOKS')
        desired = {'hooks': [{'type': 'command', 'command': hook_command(app, event), 'timeout': 60}]}
        if event != 'UserPromptSubmit':
            desired['matcher'] = matcher
        ours = [group for group in groups for hook in group['hooks'] if is_privacy_hook(hook, app)]
        if len(ours) == 1 and ours[0] == desired:
            continue
        kept = []
        for group in groups:
            others = [hook for hook in group['hooks'] if not is_privacy_hook(hook, app)]
            if len(others) == len(group['hooks']):
                kept.append(group)
            elif others:
                kept.append(dict(group, hooks=others))
        hooks[event] = kept + [desired]
        changed += 1
    return changed


def linked(path):
    """True if the path or any ancestor is a symlink, apart from the fixed macOS system aliases."""
    aliases = {Path('/etc'), Path('/tmp'), Path('/var')}
    return any(part.is_symlink() and not (part in aliases and os.path.realpath(part) == '/private' + str(part))
               for part in [path, *path.parents])


def load(path):
    if linked(path):
        raise ConfigError('LINKED_CONFIG')
    if not os.path.lexists(path):
        return None, None, {}
    info = os.lstat(path)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ConfigError('UNSAFE_CONFIG')
    raw = path.read_bytes()
    try:
        config = json.loads(raw.decode('utf-8')) if raw.strip() else {}
    except ValueError:
        raise ConfigError('INVALID_JSON') from None
    if not isinstance(config, dict):
        raise ConfigError('INVALID_JSON')
    return raw, stat.S_IMODE(info.st_mode), config


def atomic_write(path, data, mode):
    fd, pending = tempfile.mkstemp(dir=path.parent, prefix='.hooks-')
    try:
        with os.fdopen(fd, 'wb') as stream:
            os.fchmod(stream.fileno(), mode)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(pending, path)
    finally:
        if os.path.exists(pending):
            os.unlink(pending)


def apply(pending, backup_root):
    backup_root = Path(os.path.abspath(backup_root))
    if linked(backup_root):
        raise ConfigError('LINKED_BACKUP_DIRECTORY')
    backup = backup_root / (time.strftime('%Y%m%d-%H%M%S') + '-' + uuid4().hex[:8])
    backup.mkdir(parents=True, mode=0o700)
    os.chmod(backup, 0o700)
    manifest = []
    for client, path, raw, mode, _ in pending:
        if raw is not None:
            atomic_write(backup / (client + '.orig'), raw, 0o600)
        manifest.append({'client': client, 'path': str(path), 'existed': raw is not None, 'mode': mode})
    atomic_write(backup / 'manifest.json', json.dumps(manifest).encode(), 0o600)
    written = []
    try:
        for client, path, raw, mode, data in pending:
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            if load(path)[0] != raw:
                raise ConfigError('CONFIG_CHANGED_DURING_UPDATE')
            atomic_write(path, data, 0o600)
            written.append((path, raw, mode))
    except BaseException:
        for path, raw, mode in reversed(written):
            if raw is None:
                path.unlink()
            else:
                atomic_write(path, raw, mode)
        raise
    return backup


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--app', default=str(Path.home() / '.local/share/ai-file-privacy-app'),
                        help='installed gateway directory')
    parser.add_argument('--client', choices=('claude', 'codex', 'both'), default='both',
                        help='which client configuration to check or update')
    parser.add_argument('--apply', action='store_true', help='write changes (default: check only)')
    parser.add_argument('--claude-settings', default=str(Path.home() / '.claude/settings.json'))
    parser.add_argument('--codex-hooks', default=str(Path.home() / '.codex/hooks.json'))
    parser.add_argument('--backup-dir',
                        default=str(Path.home() / '.local/share/ai-file-privacy/private/config-backups'))
    args = parser.parse_args(argv)
    try:
        app = Path(args.app).expanduser().resolve()
        script = app / 'desktop_hook.py'
        if script.is_symlink() or not script.is_file():
            raise ConfigError('HOOK_SCRIPT_MISSING')
        total, pending = 0, []
        for client, target in (('claude', args.claude_settings), ('codex', args.codex_hooks)):
            if args.client not in (client, 'both'):
                continue
            path = Path(os.path.abspath(os.path.expanduser(target)))
            raw, mode, config = load(path)
            changed = merge(config, app, *CLIENTS[client])
            total += changed
            if changed:
                data = (json.dumps(config, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
                pending.append((client, path, raw, mode, data))
        backup = apply(pending, Path(args.backup_dir).expanduser()) if args.apply and pending else None
    except ConfigError as error:
        print(json.dumps({'error': error.args[0]}))
        return 1
    except OSError:
        print(json.dumps({'error': 'FILE_OPERATION_FAILED'}))
        return 1
    print(json.dumps({'changed_events': total, 'applied': bool(backup),
                      'backup': str(backup) if backup else None}, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    sys.exit(main())
