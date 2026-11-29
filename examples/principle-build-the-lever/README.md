# 保存的配置迁移

用户要求把已启用配置中的 `shade` 移到 `color`。如果已有 `color`，保留原值。停用的配置、嵌套字段和数组顺序均须保留。[原始任务](request.txt)

本次使用 iBoard 提交 `ac4317a` 的技能正文。Claude Code 和 GLM 读取样本，生成了[预期结果](sample.after.json)与[迁移程序](migrate.mjs)。该会话只使用文件工具。独立验证器随后在禁止联网和写盘的 macOS 沙箱中运行程序，从标准输入传入 JSON，并把解析后的输出与事先确定的预期值比较。第二组数据对实现者保密，包含 Unicode、空值和空字符串。验证器又把两组输出各送入程序一次，确认第二次执行后数据保持一致。[四次运行的输入输出、哈希和隔离检查](verification.json) · [工作区清理记录](cleanup.json)

独立审查随后补了一个反例。原程序把应当保留的 `archiveId` 从 `9007199254740993` 改成了 `9007199254740992`。两次执行的结果相同，错误依然存在。Claude Code 与 GLM 根据这条失败记录修正了数值解析。验证器用 Python 的十进制数精确比较基线与修复版，覆盖原样本、未公开样本及包含大整数、高精度小数和大指数的输入，并对每个输出执行第二次迁移。[修复请求](revised/request.txt) · [模型记录](revised/model.json) · [逐版本运行结果](revised/verification.json)

在实验使用的 Node.js 24.16.0 环境中，可从本目录运行修复后的程序。

```sh
node revised/migrate.mjs < sample.json
```

任务明确要求交付可重用程序。本次实验验证了该程序的行为；模型是否会在没有这项要求时自行选择编写工具，尚待检验。

在装有 `sandbox-exec` 的 macOS 上执行 `python3 replay.py` 可复跑两个版本及上述反例。
