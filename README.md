# 小X

原版 DeepSeek Harness 启动后默认进入「小X」。使用右上角「原生 DSH」切回原生界面，再从原生左栏进入「小X」。在图纸整理或设备清单页面选取或拖入本地文件，填写项目名称。图纸整理输出 ZIP 和 CSV。设备清单先预览，选择需要确认的消防系统，再生成原版模板 `.xls`。可在批次记录中恢复查看结果。

图纸整理逐张提取 PDF 文字层并进行本地 OCR。需要补读时，小X使用已登录的 DSH 账号或已配置的 DeepSeek API 密钥，仅向 DeepSeek Flash 发送局部截图。无法补读的字段按文件名和同组图纸信息补齐。整理清单记录每张图的命名依据，缓存仅保存已识别的字段。

## 文件和依赖

- `panel/` 是 DeepSeek Harness 本地插件包。若启动后未显示小X，在「插件 → 添加插件」中选此目录，安装后按应用提示重启。
- `processors/` 包含处理器、macOS PDFKit/Vision 图签读取器与原生 XLS 写入器。`rules/` 保存工作区规则。
- 两项业务分别在 `02_equipment_lists/batches/`、`03_drawings/batches/` 保存原件副本、任务状态和产物。
- 共享 Python 位于 `~/.local/share/agent-runtimes/python-office/`。Python 包版本见 `requirements.txt`。旧 Word `.doc` 转换用本机 `soffice`。7z/RAR 走本机 7-Zip 或 bsdtar。XLS 写入器调用 JDK、Maven 和共享 Maven 缓存。

## 在另一台 Mac 上从源码安装

1. 安装 DeepSeek Harness 桌面版并打开一次。将本仓库检出到本机的 `firecheck` 目录。
2. 准备 Python 3.12，并在 `~/.local/share/agent-runtimes/python-office/` 建立 Python 环境。在该环境中安装 `requirements.txt` 中的依赖。
3. 装好 Xcode Command Line Tools。在仓库根目录用以下命令编译本机的图签读取器。

   ```sh
   xcrun swiftc -O processors/titleblock_reader.swift -o processors/titleblock_reader
   ```

4. 准备 JDK 17 或更新版本和 Maven。导出器使用 Maven 离线模式，首次使用前运行 `mvn -f processors/poi/pom.xml compile` 缓存编译依赖。需要处理 RAR、7Z 或旧 Word 文件时，按上面的依赖说明配置解压工具或 LibreOffice。
5. 在 DeepSeek Harness 中选择「插件 → 添加插件」，指向仓库下的 `panel/` 目录。按提示重启。若界面要求定位工作区，选择仓库根目录。

仓库内的设备清单模板保留表头、样式和数据验证，便于生成原生 `.xls`。各台设备的原件副本、批次记录、成品和运行配置保存在本机。后续发布的 Mac 安装包会另行提供安装和更新入口。
