# 小X

## 在 Mac 上用 DSH 聊天安装

打开 DeepSeek Harness 桌面版，在「创造模式」的聊天里发送这一句。

> 帮我安装小X https://github.com/wangdae123/xiaox-workbench

安装好后从 DSH 左栏打开「小X」。第一次安装系统依赖时，按 macOS 的提示确认即可。

### DSH 安装步骤

收到安装请求后，直接在当前 Mac 上执行以下步骤。

1. 从用户给的 GitHub 地址通过 HTTPS 克隆到 `~/Documents/deepseek-harness/xiaox-workbench`（与 DSH 的 `default-workspace` 并列；该目录就是小X 的 DSH 工作区，也可改放到其他空目录）。已有同一仓库的检出时，在原目录使用 `git pull --ff-only`。若目标目录存放了其他内容，另选一个空目录。若 GitHub 要求认证，等用户授权后继续。若 Git 需要 Xcode 命令行工具，发起 macOS 安装并等用户确认。
2. 在检出目录运行 `/bin/bash scripts/install-macos.sh`。脚本在项目内创建 Python 环境、编译图签读取器并准备离线导出设备清单所需的 Java 依赖。若需要 Homebrew，打开 [Homebrew 官网](https://brew.sh/) 提供的 macOS 安装包，等安装完成后续跑脚本。
3. 脚本成功后，用 DSH 的 `plugin_manager` 工具执行 `install_bundle`，把脚本输出的 **`panel` 绝对路径** 作为安装来源并启用组合包 `@local/firecheck-workbench`。已有同一目录的安装时，确认插件已启用。若工具提示需要重启，告知用户关闭并重新打开 DSH。若当前会话缺少安装工具，请切到「创造模式」继续，或通过 DSH「插件 → 添加插件」安装该目录。

## 使用小X

启用插件后，DeepSeek Harness 启动时进入「小X」。使用右上角「原生 DSH」切回原生界面，再从原生左栏进入「小X」。在图纸整理或设备清单页面选取或拖入本地文件，填写项目名称。图纸整理输出 ZIP 和 CSV。设备清单先预览，选择需要确认的消防系统，再生成原版模板 `.xls`。可在批次记录中恢复查看结果。

图纸整理逐张提取 PDF 文字层并进行本地 OCR。需要补读时，小X使用已登录的 DSH 账号或已配置的 DeepSeek API 密钥，仅向 DeepSeek Flash 发送局部截图。无法补读的字段按文件名和同组图纸信息补齐。整理清单记录每张图的命名依据，缓存仅保存已识别的字段。

## 文件和依赖

- `panel/` 是 DeepSeek Harness 本地插件包。
- `processors/` 包含处理器、macOS PDFKit/Vision 图签读取器与原生 XLS 写入器。`rules/` 保存工作区规则。
- 两项业务分别在 `02_equipment_lists/batches/`、`03_drawings/batches/` 保存原件副本、任务状态和产物。
- Python 包版本见 `requirements.txt`。7z/RAR 支持本机 7-Zip 或 bsdtar。XLS 写入器使用 JDK、Maven 和本机 Maven 缓存。需要处理旧 Word `.doc` 时，需安装 LibreOffice。

仓库内的设备清单模板保留表头、样式和数据验证，便于生成原生 `.xls`。各台设备的原件副本、批次记录、成品和运行配置保存在本机。
