# 小X 开发和发布

GitHub 的 main 是小X 客户端一键更新的来源。写入远程 main 会直接影响其他用户。

- 开始前检查分支、工作区、远程进度和版本标签。保留现有修改和本机业务数据。参考 [Git 指南](docs/git-guide.md)。
- 在独立工作目录和短期分支开发，避免直接在正在使用的 main 修改或提交。只暂存本次改动，排除原始图纸、设备数据、运行配置、密钥和生成文件。
- 先审核差异并运行相关测试。用户要求开发、保存或推送开发分支时，保留待验收状态。只有用户授权发布时才更新 GitHub main。
- 每次发布都要提高 panel/package.json 的版本号，同步在 CHANGELOG.md 顶部写明版本、日期和实际改动。修复升修订版本，兼容新增功能升次版本，不兼容变更升主版本。
- 发布前获取远程 main 和标签，确认没有遗漏远程改动。核对测试和差异，在干净的候选提交上运行 node scripts/check-release.mjs。快进合入本机 main，在最终提交上创建新的 vX.Y.Z 附注标签，运行 node scripts/check-release.mjs --tagged。
- 使用 git push --atomic origin main refs/tags/vX.Y.Z 一次推送。不要跳过推送检查、强推或移动已发布标签。发布后核对远程 main、标签和 Windows 测试结果。
- 本机检查只覆盖安装了钩子的仓库。通过 GitHub 网页合并 PR 前，同样核对版本与记录。合并后为实际的 main 提交打标签并核实。
