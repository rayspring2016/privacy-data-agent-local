#!/bin/zsh
# 脱敏网关维护：gateway.sh check | deploy | rollback
# check 只测试；deploy 测试全部通过才备份并安装；rollback 恢复最近一次备份。
set -u
C="${0:A:h}"
A="$HOME/.local/share/ai-file-privacy-app"
P="$HOME/Documents/HR Things/数据清洗/.venv/bin/python"
S="$HOME/.local/share/ai-file-privacy-backups"
FILES=(pii_identifiers.py excel_headers.py document_gateway.py safe_files.py desktop_privacy.py desktop_hook.py)

check() {
  local D; D=$(mktemp -d "$HOME/gw-test.XXXXXX") || return 1
  cp "$C"/*.py "$D"/ && ln -s "$A/runtime" "$D/runtime" && ln -s "$A/vendor" "$D/vendor" || { rm -rf "$D"; return 1; }
  (cd "$D" && HOOK_PATH="$D/desktop_hook.py" PYTHONDONTWRITEBYTECODE=1 "$P" -m pytest -q -p no:cacheprovider \
    -W ignore::DeprecationWarning --tb=short > "$HOME/gateway-check.log" 2>&1)
  local code=$?
  rm -rf "$D"
  grep -E '^(FAILED|ERROR)|[0-9]+ passed' "$HOME/gateway-check.log"
  [ $code -eq 0 ] || echo "未通过，详情：$HOME/gateway-check.log"
  return $code
}

install_from() {  # 逐个写临时文件再改名，避免装到一半；网关主文件最后替换
  local f
  for f in $FILES; do
    [ -f "$1/$f" ] || continue
    cp "$1/$f" "$A/.$f.new" && chmod 600 "$A/.$f.new" && mv -f "$A/.$f.new" "$A/$f" || return 1
  done
}

case "${1:-}" in
  check) check ;;
  deploy)
    check || { echo "没有安装，已装版本未改动。"; exit 1; }
    B="$S/$(date +%Y%m%d-%H%M%S)"; mkdir -p "$B" && chmod 700 "$S" "$B" || exit 1
    for f in $FILES; do [ ! -f "$A/$f" ] || cp -p "$A/$f" "$B/" || exit 1; done
    install_from "$C" || { install_from "$B"; echo "安装失败，已恢复原版本。"; exit 1; }
    for f in $FILES; do cmp -s "$C/$f" "$A/$f" || { install_from "$B"; echo "校验失败，已恢复原版本。"; exit 1; }; done
    echo "已安装：$(grep -o "^GATEWAY_VERSION = .*" "$A/desktop_privacy.py")；备份：$B"
    echo "请完全退出并重开 Codex 和 Claude。" ;;
  rollback)
    backups=("$S"/*(/N))
    [ ${#backups} -gt 0 ] || { echo "没有找到备份。"; exit 1; }
    B="${backups[-1]}"
    install_from "$B" && echo "已恢复：$B。请重开 Codex 和 Claude。" ;;
  *) echo "用法：gateway.sh check | deploy | rollback"; exit 2 ;;
esac
