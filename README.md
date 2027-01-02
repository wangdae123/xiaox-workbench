# 小X

## 用 DSH 聊天安装

在 Mac 或 Windows 10/11（x64）上打开 DeepSeek Harness 桌面版，在「创造模式」的聊天里发送这一句。

> 帮我安装小X https://github.com/wangdae123/xiaox-workbench

安装好后从 DSH 左栏打开「小X」。首次安装系统依赖时，按提示确认即可。

### DSH 安装步骤

收到安装请求后，直接在当前电脑上执行以下步骤。

1. 识别当前系统。从用户给的 GitHub 地址通过 HTTPS 克隆到本机「文档」下的 `deepseek-harness/xiaox-workbench`。此目录就是小X 的 DSH 工作区。已有同一仓库的检出时，在原目录使用 `git pull --ff-only`。若目标目录存放了其他内容，另选一个空目录。
   - Windows 若缺少 Git，先用 `winget install --exact --id Git.Git --source winget` 安装。安装后可用系统新会话的 `git` 或 `C:\Program Files\Git\cmd\git.exe` 继续克隆。若系统缺少 WinGet，先安装或更新微软的「应用安装程序」。
   - Mac 若 Git 需要 Xcode 命令行工具，发起 macOS 安装并等用户确认。
2. 在检出目录运行对应脚本。两种脚本都会准备本地 PDF 识别和离线 XLS 导出。
   - Windows 用 `powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\install-windows.ps1`。脚本用 WinGet 补装缺少的系统依赖，再在小X目录里准备 Python、OCR 和 Maven。遇到 Windows 安装确认时等用户确认并继续。
   - Mac 用 `/bin/bash scripts/install-macos.sh`。若需要 Homebrew，打开 [Homebrew 官网](https://brew.sh/) 提供的 macOS 安装包，安装完成后续跑脚本。
3. 脚本成功后，用 DSH 的 `plugin_manager` 工具执行 `install_bundle`，把脚本输出的 **`panel` 绝对路径** 作为安装来源并启用组合包 `@local/firecheck-workbench`。已有安装时，核对已启用插件指向这个 `panel`。更新已有安装后，提示用户完全退出 DSH 再打开，使界面和后端一起加载新版。若当前会话缺少安装工具，请切到「创造模式」继续，或通过 DSH「插件 → 添加插件」安装该目录。

## 使用小X

从小 X 左栏打开[微信助手](docs/wechat.md)，扫码连接本人微信 ClawBot，添加项目文件夹。通过微信可以查找和收发文件、获取截图、修改文档、整理图纸或生成设备清单。发送「菜单」查看用法。

启用插件后，DeepSeek Harness 启动时进入「小X」。使用右上角「原生 DSH」切回原生界面，再从原生左栏进入「小X」。在图纸整理或设备清单页面选取或拖入本地文件，填写项目名称。图纸整理输出 ZIP 和 CSV。设备清单先预览，选择需要确认的消防系统，再生成原版模板 `.xls`。可在批次记录中恢复查看结果。

遇到问题时，回到首页，点击左下角「导出日志」，把自动选中的「小X日志」ZIP 文件发给开发者即可，无需解压。文件优先保存在桌面，桌面无法写入时保存到下载文件夹。

小 X 自动记录最近 48 小时的操作、处理阶段、识别依据、异常、更新及微信助手运行状态。诊断包附带本机运行环境和摘要，不含项目名称、文件路径、原件、聊天正文、截图或账号凭据。日志保存在本机用户目录的 `.xiaox-logs` 中，按工作区分开，最多占用 100 MB。运行期间定期清理过期记录，关闭期间过期的记录下次启动时清理。手动导出的 ZIP 由你保管，不会自动发送或删除。

首页左下角的「更新」会从本仓库的 `main` 分支拉取最新版，并在安装依赖有变化时自动执行安装脚本。看到「更新已安装」后完全退出 DSH 再打开。遇到本机代码冲突，先保留或处理改动，再点「更新」。历史批次和原件仍从本机工作区读取。

如果更新时显示「未知的小X操作」或提示 DSH 仍在使用旧版小X，请切回「原生 DSH」，在 Windows 的「应用」菜单选择「退出」，再重新打开 DSH。若重开后仍提示旧版，请在 DSH 中让它更新当前已注册的 `@local/firecheck-workbench` 插件所指向的 Git 工作区，并核对插件路径为该工作区下的 `panel`。

图纸整理默认使用「标准模式」，逐张提取 PDF 文字层并进行本地 OCR。需要补读时，小X使用已登录的 DSH 账号或已配置的 DeepSeek API 密钥，仅向 DeepSeek Flash 发送局部截图。无法补读的字段按文件名和同组图纸信息补齐。整理清单记录每张图的命名依据，缓存仅保存已识别的字段。

Windows 和 Mac 均可在图纸整理中选择「极速模式」。小X先复用可信缓存和 PDF 文字层，再并行发送图签等局部截图给 DeepSeek Flash。该模式消耗更多 Token，适合本机 OCR 较慢、网络稳定的环境。两种模式共用整理及交付规则。[查看极速模式的使用说明](panel/README.md#极速模式)

Windows 和 Mac 版整理完成后均可点「查找设备与部位」，或在「图纸查找」选择历史批次。小X按专业和图名选图，将相关图面分块发给 DeepSeek Flash 识别气体灭火系统、防火窗、消防水泵房、发电机房、报警阀间、各类风机房及消防电梯机房。每处只标在对应专业的原 PDF 副本上，标好的图纸打包为 ZIP。[查看选图和合并规则](panel/README.md#图纸查找)

## 文件和依赖

- `panel/` 是 DeepSeek Harness 本地插件包。
- `processors/` 包含处理器、图签读取器与原生 XLS 写入器。Mac 的本地识别使用 PDFKit/Vision，Windows 使用 PDFium 和 RapidOCR。`rules/` 保存工作区规则。
- 设备清单和图纸整理分别在 `02_equipment_lists/batches/`、`03_drawings/batches/` 保存原件副本、任务状态和产物。查找结果独立保存在 `04_drawing_lookup/batches/`。
- Mac 和 Windows 分别通过 `requirements-macos.txt` 和 `requirements-windows.txt` 安装依赖，共用依赖见 `requirements.txt`。7z/RAR 支持本机 7-Zip 或 bsdtar。XLS 写入器使用 JDK、Maven 和本机 Maven 缓存。需要处理旧 Word `.doc` 时，需安装 LibreOffice。

仓库内的设备清单模板保留表头、样式和数据验证，便于生成原生 `.xls`。各台设备的原件副本、批次记录、成品和运行配置保存在本机。

## 版本与开发

在首页左下角「更新」下方查看当前运行的版本。查看[版本记录](CHANGELOG.md)或[小X 的 Git 操作指南与对话示例](docs/git-guide.md)。一键更新读取 GitHub 的 main 分支，开发分支和单独的标签不会触发用户更新。
