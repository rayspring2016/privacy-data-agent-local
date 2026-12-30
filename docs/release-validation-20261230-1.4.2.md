# 1.16.0 / 1.4.2 发布验收

日期：2026-12-30。网关从 1.4.1 升为 1.4.2，原引擎保持 1.16.0。

- 发行目录、安装目录和源码的网关模块与 runtime manifest 一致。
- 新增优化包含 Hook 上下文去重、`read_prepared` 默认 50 行分页和安全模块热重载。
- 安装备份：`~/.local/share/ai-file-privacy-app/backups/gateway-20261230-163156-1798619516481241000`。
- ZIP：`release/privacy-data-agent-local-v1.16.0-gateway-1.4.2.zip`。
- ZIP 大小：27,424,093 字节。
- SHA256：`0a2b6dda7b74f9fd83a55a51572f8199e56bab11cc12d05fec9d321fa6d306b5`。
- 解压验收：引擎 651 passed；网关 645 passed；52 subtests passed；0 failed；0 skipped；包含 LibreOffice 公式重算。
- ZIP 不含 `.DS_Store`、`__pycache__`、凭证、映射或业务数据。
- 仅使用合成数据，未读取真实业务原件。
