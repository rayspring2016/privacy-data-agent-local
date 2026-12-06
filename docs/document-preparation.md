---
title: "Word/PDF local text preparation"
type: component
tags: [privacy, documents, local]
---

# Word/PDF 局部脱敏

1.15.7 的本地网页提供“Word/PDF 局部脱敏”标签页，支持 DOCX 和可提取文字的 PDF。

可以自动识别敏感信息，也可以在本地填写每行一个的词表：

- 自动识别：使用常见姓名、电话、邮箱、证件、部门以及带标签的客户、工号、银行账号、薪资和个人日期规则。
- 自动识别 + 指定词语：同时应用自动规则和本地词表。
- 仅指定词语：只替换词表；其他个人信息可能保留，不代表全面脱敏。

结果是供 AI 分析的匿名 TXT，不保留原文档版式。Word 正文、拆分文字、页眉页脚、表格、文本框、脚注尾注和批注中的文字参与处理。文档属性、附件和原容器不进入文本输出。PDF 含图页和 DOCX 位图在本机执行 OCR，并与文字层一起脱敏；嵌入对象、不可识别媒体或 OCR 不可用时停止；旧 DOC、空文档、损坏或加密文件不会作为成功结果。

在本机核查匿名文本后再交给 AI。自动规则可能误报或漏检；未检出不代表没有敏感信息。输出、匹配 JSON 和规则 JSON 共用文件名及时间批次前缀。匹配和词表文件含敏感内容，只留本机，不与匿名文本一起发送。

重复词语在文档内复用编号。历史映射存在唯一编号时可以沿用；无法唯一确认的姓名使用 PDA_REVIEW_ 待核验编号，不并入统一人员库，不凭姓名猜测工号。每台电脑默认维护自己的本地编号库，工具安装包不包含任何人的映射。

## 命令行

```text
privacy-data-agent prepare-document example.docx --rules rules.local.json -o runs/documents
```

不传规则文件即自动识别。规则文件在本机创建，示例结构如下：

```json
{"mode":"combined","terms":["本地指定词语"]}
```

mode 可选 auto/custom/combined，auto 不接受词表，custom/combined 要求有效非空词表。真实词语不放进 AI 提示或命令行参数。`--new-ids` 不读写统一编号库；`--keep-salary` 显式保留自动识别到的薪资金额。匿名 TXT 可通过现有报告反脱敏功能和配套映射在本机还原。

## AI 接入边界

本通用安装包提供网页与 CLI，不自动安装 Codex/Claude 的权限规则或 Hook。已有本机网关部署可复用该核心，按 prepare_file → read_prepared 发布匿名文字；自定义词表只通过本地规则文件传入。

只有 MCP 或提示词并不等于操作系统级文件隔离。必须单独验证其他文件工具不能绕过读取原件，处理失败不得回退原文。直接把原件、截图或原文粘贴进 AI 对话，不受本地入口预处理保护。Windows 网页/CLI 安装脚本已包含 PDF 依赖，Windows 自动网关仍需专门适配及实机验收。

相关：[[external-lookup-snapshots]]、[[worksheet-name-anonymization]]。

## 本地 OCR 前提（1.15.7）

需要 Tesseract 及 chi_sim、eng 语言数据。通过 PATH 定位引擎；语言目录可用 TESSDATA_PREFIX 指定。Mac Homebrew 默认使用 /opt/homebrew/share/tessdata，其他平台可显式设置语言目录。不使用联网 OCR，不自动下载文档或上传内容。OCR 存在识别误差，成功只表示完成程序校验，不保证图片文字百分之百识别；复杂表格不应仅靠 OCR 计算指标。扫描内容无法读取或仅为空白时不发布部分正文。

历史映射不再把任意字符串全文替换；仅复用当前识别器认可的同类完整实体。新生成副本受此修复影响，已发布旧副本不会自动更新，应重新 prepare_file。

网关审计错误只暴露固定类别及数量，不暴露命中原文、规则词表或映射。通用发行包 tools/desktop_gateway 为现有 Mac 网关的维护参考代码，依赖现有隔离运行环境，不是自动安装或启用 Hook 的脚本。Hook 是否生效仍取决于客户端信任和加载配置。
