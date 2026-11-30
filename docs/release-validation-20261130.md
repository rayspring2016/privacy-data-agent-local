---
title: "1.15.6 release validation"
type: release
tags: [privacy, testing, documents, formulas]
---

# 1.15.6 发行验证

日期：2026-11-30。基线：origin/main 的 0b2db5b（1.15.5）。整合本地文档处理、配套映射命名、Mac/Windows 安装依赖和薪资隐藏快照修复；保留数组公式、模拟运算表、核验选项记忆及预览容错。

## 测试结果

- 原 1.15.5 基线：455 passed、7 skipped。
- 开启 PDA_NATIVE_RECALC=1 的 1.15.6 全量测试：528 passed、1 xfailed、0 skipped、0 failed。
- 解压安装包后明确从发行代码导入，执行同样完整测试：528 passed、1 xfailed、0 skipped、0 failed。
- xfailed 是原有 strict ISSUE-003：动态单元格拼接表名的 INDIRECT 尚不支持引用同步，未计入通过项，没有将新失败改为跳过。
- 5 条既有 PyMuPDF/SWIG 弃用警告保留。
- 全部使用合成样例和临时 HOME/编号库，不读取真实业务输入、正式映射或还原文件。

另有本机独立网关/Hook 模拟测试 147 passed；表头选择通过测试替身完成，不触发本机原生选择窗口。

覆盖：前三行说明及第 4/8 行字段定位、单/批 CSV/XLSX、中文编码、同名下载、明文/加密映射与还原、统一编号、Word/PDF 自动/指定词语、页眉页脚及文本框提取、OCR 缺失停止、薪资快照脱敏、数组/模拟运算表属性与缓存、跨表引用及表名还原、LibreOffice 强制重算、网页下载和核验开关状态。

## 发行一致性

项目声明、内部版本、网页和 CLI 统一为 1.15.6。源码与发行目录逐文件相同，安装脚本和说明同步，ZIP 完整性、路径安全、源码集合及摘要检查通过。ZIP 重新生成，不沿用旧压缩包条目；保留历史版本包。通用包不包含编号库、词表、密钥、运行环境或业务输入/输出，也不自动部署客户端 Hook。

安装包：release/privacy-data-agent-local-v1.15.6.zip

SHA256：`a90f1114fa93cbcf9862d5ad750dd9ee945ebe2aaa7ae621410625b4b2dee3b4`

## 验收边界

测试环境为本机 macOS / Python 3.12，原生重算使用 LibreOffice，不代表 Excel/WPS 或 Windows 已通过实机验收。图片、扫描页、旧 DOC 等不受支持的文档会停止并要求本地 OCR 或转换。自动识别可能误报/漏检，仅词表模式不保护词表外信息；在本机核查后再提供匿名文本给 AI。通用 Windows 网页/CLI 与另外部署的 Mac 自动网关需分别验收。

相关：[[document-preparation]]、[[special-formula-preservation]]、[[worksheet-name-anonymization]]、[[external-lookup-snapshots]]。
