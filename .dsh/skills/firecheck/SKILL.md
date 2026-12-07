---
name: firecheck
description: 小X 消防资料整理。用户要求整理图纸、生成设备清单或检查小X批次时使用，说明图签优先、原件保留和清单预览规则。
---

# 小X 消防资料整理

在 DeepSeek Harness 左侧打开「小X」。图纸选择 ZIP、RAR、7Z 或 PDF，确认项目名后开始。设备清单选择 XLS、XLSX、CSV、DOC 或 DOCX，先读取预览，再确认待分类设备和生成原版 XLS。

- 图纸业务规则在 `rules/drawings.md`。图签和图面标题优先，待复核事项查看整理清单。
- 设备清单业务规则在 `rules/equipment.md`。未能在原件找到的出厂日期和合格证保持空白，并在预览中显示。
- `/firecheck` 可以在这个工作区查询批次。批次、原件和输出文件位于 `02_equipment_lists/batches/` 或 `03_drawings/batches/`。以各批次的 `job.json` 为准，交付用该批次列出的文件。
