# iBoard：产品开发自动化 Harness 工作台（原型）

iBoard 组织智能体完成需求实现、故障修复、隔离验证、独立验收和 PR 提交；符合任务授权与交付策略时，可进一步自动合并。当前基于 Claude Code、GLM 和 Python 工作流。

## 实验报告与架构

- **在线阅读：[新版报告](https://leewbl.github.io/iBoard/) · [当前架构 Archify](https://leewbl.github.io/iBoard/reports/2026-11-12/paper/architecture/iboard_as_is.archify.html) · [目标架构 Archify](https://leewbl.github.io/iBoard/reports/2026-11-12/paper/architecture/iboard_to_be.archify.html) · [PDF](https://leewbl.github.io/iBoard/reports/2026-11-12/iboard-experiment-report.pdf)**
- [新版实验报告](docs/reports/2026-11-12/iboard-experiment-report.md) · [论文式网页](docs/reports/2026-11-12/iboard-experiment-report.html) · [PDF](docs/reports/2026-11-12/iboard-experiment-report.pdf)
- [当前架构 Archify](docs/reports/2026-11-12/paper/architecture/iboard_as_is.archify.html) · [当前架构 SVG](docs/reports/2026-11-12/paper/architecture/iboard_as_is.svg)
- [目标架构 Archify](docs/reports/2026-11-12/paper/architecture/iboard_to_be.archify.html) · [目标架构 SVG](docs/reports/2026-11-12/paper/architecture/iboard_to_be.svg)
- [文档索引与本地预览方法](docs/README.md) · [技术附件及证据范围](docs/reports/2026-11-12/technical-notes.md)

报告以需求开发自动化为背景；十题故障评测取得80/100、8/10固定验收通过，需求分支已有实现，真实需求至PR的完整能力仍待专门验证。GitHub Pages 提供网页和交互图的在线版本，也可下载仓库按文档索引中的方法本地预览。

![iBoard产品框架与两类验收](docs/reports/2026-11-12/paper/figures/fig1-harness-overview.svg)

## 运行与试点状态

这是供 Claude Code 使用的通用工程任务工作流原型。首个 OpenClaw [#186875](https://github.com/openclaw/openclaw/issues/186875) 试点已完成本地独立验证和个人 fork 自动交付，结果与后续工作见 [交接文档](HANDOFF.md)。

> 本仓库是从本机工作台整理的源码快照。原始任务报告、机器专用沙箱配置和密钥未包含；公开摘要提供本次报告的文件名与哈希；示例中引用的本机日志不随仓库分发。`claude-sandbox-settings.json` 需要在本机按可信路径单独配置。

## 当前状态

本次任务的总时间与迭代上限均为 `null`，单次操作仍有超时。完成判断使用 `autopilot.json` 的 `phase=complete`、进程退出与远端合并记录；`task.status` 保留现有预算控制语义，可能仍显示 `running`。

真实锁验证脚本及其适用范围见 [OpenClaw 沙箱说明](examples/openclaw-186875/README.md)。正式任务已从固定基线真实复现问题，完成双主体候选验证、双方各109项门禁和逐条独立审查，并自动合并 [myopenclaw PR #2](https://github.com/leewbl/myopenclaw/pull/2)。远端与本地 `main` 均已核对为 `54710b123fe94a2139930c1d7c038e7623345a5e`。[证据摘要](evidence/openclaw-186875-local-validation.json) 记录10份报告的哈希、提交和验证结果；原始报告保留本机。4 GiB 运行出现过 OOM，必须作为无效试验保留；本次有效对照使用显式 7168 MiB，资源上限为 8192 MiB，默认值保持不变。

尚未生成成功证据的暂停非界面接纳任务，可通过 `python3 -m workbench.replan --task ... --plan-file ... --reason ...` 登记明确审查过的计划。入口保存旧计划与摘要链，核对原输入、验收和干净基线，之后仍须重新执行两主体基线复现和独立确认，不导入手工 PASS。镜像构建失败现在会提供本机诊断日志路径；这些日志与凭据不随仓库发布。

镜像模式会在校验过的 `/app` 源码根目录中运行，以使用镜像内的依赖；工作区模式仍在 `/workspace` 中运行。Docker 创建诊断单独保存在 `create_*` 字段中，测试标准输出保留原样，交给严格 JSON 门禁验证。

本地门禁已作为显式选项接入。它目前适配 OpenClaw 的固定 Vitest JSON 命令，仍保留真实问题复现、候选恢复、双主体验证及逐条独立审查；不能代表 macOS、iOS 或其他框架的完整 CI 覆盖。最近完整隔离回归运行 449 项测试，447 项通过、2 项跳过；真实离线容器的运行器兼容检查通过 5 项。本次真实自动交付已完成；通用框架及其他工程仍需各自验证。

对已有验收条件的暂停任务，可以明确选择防护文件，再恢复：

```bash
python3 -m workbench.local_gate --task /path/to/task.json \
  --file src/gateway/agent-input-recovery.test.ts \
  --reason '使用本地隔离验证，原验收条件不变'
python3 -m workbench.resume --task /path/to/task.json
```

示例中的文件只是运行器适配示例；实际任务必须选择覆盖相关功能的防护文件。已到交付阶段的任务会重新验证。每轮候选与镜像、两份实际报告独立绑定，测试及辅助文件变更须由独立审查说明。发布或合并前要求目标个人 fork 的 GitHub Actions 已禁用；查询失败或状态未知会停止。工作台不自动更改远端设置。管理员在检查后改变设置仍属于无法原子锁定的外部边界。

本次非界面试点已验证旧候选接纳、真实复现、独立验收和自动发布/合并。插件提供工作流和独立验证者的指导；`workbench/cli.py` 记录任务、验收条件和证据，`workbench/workflow.py` 创建独立工作区并执行容器检查，`workbench/autopilot.py` 串联任务阶段，`workbench/publish.py` 在门禁通过后推送分支并创建 PR。真实 PR #2 已由该流程自动创建并合并，未使用远端 CI。新需求、不同项目和各种失败后自动修复路径仍需分别验证。记录和文件哈希不判断测试是否真实、有效或充分，也不是不可篡改的安全边界。

2026-10-29 已对独立的本地练习仓库运行真实 GLM 和 Docker：模型规划验收条件、两次复现、修改代码、分别执行解决检查和测试，并由独立模型调用审查通过；因练习仓库没有 PR，流程在交付阶段按设计暂停。记录位于 `.sandbox-check/autopilot-live-3e042eb1/tasks/live-smoke/`。该练习不证明 OpenClaw 问题已解决，也不验证 GitHub 发布和合并。

新的启动入口也已用该练习仓库运行：首次因模型在 JSON 前输出说明而暂停，修正解析器后在原任务预算内恢复，最终通过本地独立验证并停在交付阶段；记录位于 `.sandbox-check/launcher-live/tasks/launcher-live/`。这证明创建、恢复和本地验证可以衔接，但不等同于一次全程无中断的启动或真实 GitHub 交付。

`runner/sandbox.py` 提供单条命令的 Docker 执行器：要求本地已有镜像，关闭容器网络，并限制单次执行时间。本机 Docker 已安装，已在真实容器中验证无外网、隔离状态以及 Gateway 就绪。调用者仍须确保挂载的工作区不含生产数据或凭证。

已用 `WORKBENCH_DOCKER_TEST=1 python3 -m unittest discover -s tests -p '*integration.py' -v` 在真实 Docker 中验证截图文件和运行报告绑定到提交，以及候选源码镜像反映文件新增、修改和删除；两项测试均通过。截图测试只验证文件传递，并非浏览器界面验收。

CLI 工作流已接入预算、受限恢复和 GitHub 交付；完整插件交互和准备阶段的事务恢复仍待扩展。合并守卫需要已有 PR 和完整证据；受保护分支还需要严格的必要状态检查。未受保护的个人 fork 可使用基线匹配的快速前进推送，远端主分支发生变化时推送会被拒绝。缺少真实复现或充分证据时必须停止。厂商不提供用量时，费用上限依赖厂商额度错误；本原型不会估算费用。

通过启动入口创建的任务，时间上限从开始读取输入时按实际流逝时间计算，暂停期间也会继续流逝。分支推送、创建 PR、合并和关闭 Issue 前会再次检查预算，GitHub 命令也受剩余时间限制；若网络写入超时，服务器仍可能已经执行，必须先核对远端状态再重试。用户明确同意增加某项任务的上限后，可先暂停任务，再使用 `python3 workbench/cli.py extend-time --task <任务记录> --seconds <新的总秒数> --reason <用户授权依据>` 记录变更；这不会自动恢复任务，也不会更改起始时间。

模型适配器从本目录 `glm.ini` 读取用户提供的密钥，以环境变量交给 Claude Code；密钥不放入参数、任务记录或测试容器。`glm.ini` 已加入忽略列表，文件权限为当前用户可读写。多个 Git 工作树共用已有密钥时，可将 `IBOARD_GLM_KEY_FILE` 设为该文件的绝对路径。把密钥放在目标工程和证据目录之外。

模型调用超时或 Python 收到键盘中断时会清理 Claude 的进程组；系统强制结束工作台进程时无法保证执行清理，恢复前应先检查残留进程和容器。

## 运行

### Claude Code 自带沙箱（Mac 试点）

`sh run-claude-sandbox.sh` 打开一个使用 Claude Code 内置沙箱的会话，工作目录是 `workspaces/myopenclaw`，并设置独立的 OpenClaw 状态和配置路径。该启动器使用 safe mode 和仅 Bash 工具，禁用插件和自定义 hooks；它是隔离试验入口，不是已接入工作台自动流程的启动器。

配置需在本机创建 `claude-sandbox-settings.json`，仓库不包含原机器专用配置。探测确认工作区可读、工作区外测试文件读写被拒绝、主机测试端口不能连接、模型服务令牌不传给测试命令；探测数据见 `.sandbox-check/.sandbox-probe-result.json`。这只是对列出的边界和一次运行的检查，不是对全部系统资源的安全证明。测试的版本命令输出 `OpenClaw 2026.10.8`。

网络与本机端口关闭，当前不能用这个配置启动需要监听本地端口的 Gateway；macOS 上开放本地绑定也会允许访问宿主机本地服务，不能直接满足不连接生产实例的要求。项目依赖尚未安装。Git 的外部元数据受读取限制，不能把一个可读工作树当成已经验证过的 Git 提交/合并环境。当前配置包含此机器的绝对路径，迁移后须调整并重新验证。

### OpenClaw 可复用验证

功能对标范围与验收条件见 [iBoard 与 pstack 的功能对标](docs/pstack-parity.md)。

在 Claude Code 中使用 [`/agent-workbench:poteto-help`](skills/poteto-help/SKILL.md) 查询适合当前任务的入口。也可运行 `python3 -m workbench.pstack_help scenario pr-status` 查看入口、前置条件和应保留的证据，或用 `show` 查询指定 pstack 技能的接入状态。

[创建和维护形式化验证技能](skills/create-formal-verification-skill/SKILL.md) 支持按源码定义一项属性，并在断网容器中检验指定范围与反例。可从 [OpenClaw 命令队列示例](examples/formal/openclaw-command-lane/README.md) 开始。

[verify-openclaw](skills/verify-openclaw/SKILL.md) 在断网 Docker 中验证 Gateway 启动和健康检查。技能与配置改动触发对应的 CLI 场景。会话界面相关改动触发浏览器验收，核对取消改名时无写入，以及保存后重启 Gateway 仍能读回同一会话的新名称。交付前，必跑场景需要同一候选镜像的两份通过报告和一次独立审查。使用 `--source-mode image --build-source-image` 启动交付任务，涉及浏览器验收时需在本地基线镜像预装 Chromium。仅提交 PR 时加 `--publish-only`。

[生成项目验证技能](skills/create-verification-skill/SKILL.md)可把已有的源码锚点和真实场景封装为项目自己的功能地图。[维护验证技能](skills/maintain-verification-skill/SKILL.md)对照选定的 Git 版本逐条重跑，所有场景通过后才导出地图修订。

[TDD 回归验证](skills/tdd/SKILL.md)支持独立 Node 测试和 OpenClaw 原生 Vitest。新建故障任务时加上 `--require-regression`，即可将测试先行列为交付条件。同一份测试必须先在干净基线触发指定断言，再在候选上通过。原生 Vitest 在基线只读挂入新用例，在候选直接运行已提交文件。新任务在规划时把用例绑定到具体的验收条件。基线终审先确认这个条件确实被触发，最终交付时同一条条件必须同时引用独立复验的失败和通过报告。工作台核对四份运行证据及测试源码。

[重构行为对照](skills/refactor/SKILL.md)在改代码前冻结用户可见的行为和允许改动的路径。断网 Docker 用同一份只读验证脚本逐个检查提交，对照退出码及 stdout、stderr 的原始字节。用 `workbench.start --kind refactor` 执行时，独立终审必须引用对照报告，PR 写入前还会重核原始证据。中间提交改变行为时，即使最终提交改回去，检查也会在该步拦下。

[运行时诊断](skills/runtime-forensics/SKILL.md)在断网 Docker 中采集 Node CPU profile 和堆快照，保留原始文件、源码版本、热点或引用链。失败的沙箱运行会记录对应容器的状态和 OOM 事件。确认是 Docker OOM 时暂停验证并保留候选和证据。

[离线轨迹分析](skills/trace-forensics/SKILL.md)可导入已有的 CPU profile、V8 堆快照、Chrome 轨迹和支持的 macOS 采样文本，生成带原始文件校验值的 SQLite 数据库。可以查询热点、引用链或线程调用栈，再对照同一格式的前后两份记录。

[视觉一致性验收](skills/visual-parity/SKILL.md)可在改动前冻结组件的浏览器交互状态，再对候选逐像素比较。[多阶段派发](skills/multi-phase-plan/SKILL.md)会从同一主线提前采集各组件状态，之后的依赖阶段和重放候选沿用原始基线。可在批准的计划中启用独立组件并发实现。同一轮派发逐项安排 Docker 验证，避免相互干扰性能测量。提交 PR 前，每个状态都需要两次独立抓取且像素差为零。

[OpenClaw Control UI 实例](examples/openclaw-control-ui-parity/README.md)从指定提交离线构建真实界面，验证未连接 Gateway 时错误详情的折叠和展开状态。样式整理后两种状态均为零像素差异。故意改色后，两次展开截图各出现 2,519 个差异像素，验收拒绝候选。

[Control UI 连接验证](skills/verify-openclaw/SKILL.md)在同一个断网容器里启动临时 Gateway 和 Chromium，通过原生表单认证，并用实际的会话列表响应和截图核对页面。

### 工作台插件原型

装载插件后，可以直接输入 `/agent-workbench:principle-prove-it-works` 并附上待核验的结果。24 条工程原则均支持点名调用。用 `claude --bare --restricted --plugin-dir "$PWD" plugin details agent-workbench` 可在仓库根目录查看本机 Claude Code 实际发现的技能。[原则、适用场景与执行阶段](docs/pstack/principles-agents.md#工程原则)

从终端加载本地插件（插件加载不代表任务已执行）：

```bash
claude --plugin-dir "$WORKBENCH_DIR"
```

在 Claude Code 中运行 `/agent-workbench:optimize`，并提供明确的任务、目标仓库及个人 fork。具体输入应包括截图和日志（如有）。若运行环境缺少真实隔离环境或其他强制条件，工作流会报告阻断，不在宿主机替代执行。

也可以从插件目录用单条命令创建并运行一个明确指定的非界面任务，例如：

```bash
python3 -m workbench.start --id my-task --repo /path/to/repo \
  --issue-file /path/to/request.txt --source '用户提供的问题描述' \
  --kind bug --surface non-ui --iterations 3 --seconds 3600 \
  --image local-test-image --pr-repo owner/personal-fork \
  --required-ci-workflow CI
```

将 `--issue-file ... --source ...` 换成 `--issue-url https://github.com/owner/repo/issues/123` 可读取指定的 GitHub Issue；不会自动领取其他 Issue。镜像须已存在本地，仓库须干净；创建后会保存任务路径和原始问题副本，后续失败时保留工作区和记录。该入口不会自动下载 Issue 附件。

指定 `--pr-repo` 时必须同时通过 `--required-ci-workflow` 指定至少一个必需的 GitHub Actions 工作流名称；该参数可重复，例如再加 `--required-ci-workflow 'Security Review'`。名称须与仓库 Actions 中的工作流名称完全一致，且工作流必须由对应 PR 触发。工作台会将名称保存到任务记录，等待对应 PR、基线及候选提交上的工作流成功；缺失、失败或身份不匹配时不交付。未指定 PR 的本地验证可以省略该参数。原有交付门禁仍会检查全部状态，因此条件跳过或中立状态可能导致交付停止，需要查明原因。

交付门禁目前只接受工作流的首次运行。GitHub 对失败作业的局部重跑只返回该次重跑的作业，不能据此证明所有原始作业均已通过；若运行已被重跑，须创建新的完整工作流运行，等待其首次运行完成并重新验证。

可重复指定 `--log-file /path/to/log.txt`，最多提供八个 UTF-8 文本日志；总问题材料不得超过 100000 个字符。工作台保存日志原文、文件哈希和合并后的问题材料供模型使用，并将日志视为不可信数据。恢复时会检查问题材料、日志快照和清单是否与原任务一致；这些本地哈希不是防篡改安全边界。旧版未绑定问题内容、且已经开始执行的任务不能自动恢复，需要先保留证据并人工处理。

可重复指定 `--screenshot /path/to/image.png`，最多四张 PNG、JPEG 或 WebP 图片，每张不超过 5 MB。工作台保存原图，并用编程套餐中的 `glm-5.3-flash` 生成供任务规划参考的文字描述；描述可能出错，不是修复证据。当前已测试三张纯色图片及一张合成的 503 错误截图，不代表复杂截图识别已充分验证。

新启动的文本、日志和截图任务会保存运行设置。在时间预算仍有效、任务处于暂停状态时，可运行 `python3 -m workbench.resume --task <任务记录>` 按原设置继续，并检查已保存的输入哈希。截图描述已成功的部分不会重复调用。旧任务或中断发生在恢复状态建立之前的任务可能缺少所需记录；中断在代码实现或修复阶段时，流程会停止并保留现场供检查，不会自动重做。启动、恢复、检查、发布、交付和任务记录命令通过任务目录中的文件锁拒绝同时操作同一任务；任务运行时记录命令包括 `pause` 也会被拒绝。直接修改文件不会受锁约束，锁文件不能在运行中删除。

界面任务的实验流程要求计划提供已跟踪的浏览器截图脚本，并将 PNG 写入 `WORKBENCH_SCREENSHOT_PATH`。独立验证者运行截图脚本后，工作台保存图片、容器报告和哈希，并调用视觉模型提供审查描述；最终审查必须引用截图哈希。也可直接通过 `workbench.workflow check --kind screenshot` 调用底层收集能力。文件和哈希无法单独证明图片反映目标界面，审查仍须核实截图脚本及可见结果。已验证独立浏览器截图与视觉描述，完整界面任务流程仍在试验中。

本地界面练习中曾发现截图证据被后续记录覆盖；修正后，另一个按钮状态练习使用真实 GLM、浏览器、视觉模型完成复现、修改和独立审查，并按每项验收条件记录证据引用。任务未指定 PR，停在交付阶段；记录位于 `.sandbox-check/ui-button-e1fc4a3c/tasks/ui-button-live/`。这是隔离练习，尚未验证真实 GitHub 交付或所有界面类型。

最终独立审查必须逐条说明验收条件，并引用经哈希绑定的运行报告；源码静态条件可以引用与提交绑定的代码差异。整个审查仍须引用运行报告，界面任务还须引用独立截图报告。旧版仅包含 PASS 的审查不能通过新的交付门禁；在预算有效、候选提交未变的情况下，可先恢复任务，再运行 `python3 -m workbench.autopilot --task <任务记录> --issue-file <问题材料> --image <镜像> --reverify` 重跑验证，原有审查记录会保留。

问题描述、日志正文及提供的图片会发送给配置的 GLM 模型服务；提交材料前请自行移除不希望发送的凭证和其他内容。

模型调用按阶段单独计时，并受任务剩余时间约束。规划最多 180 秒，实施 480 秒，修复 300 秒；终审走直接 GLM 审查时最多 90 秒，须读取源码和报告时最多 240 秒。Claude Code 仅使用文件工具，目标测试交给 Docker。修复输入保留关键错误和日志末尾，完整原始报告仍在任务目录。超时会保留模型记录并暂停；写入阶段超时不会擅自提交或清空部分改动。

对于缺少 `input-stage.json` 和 `autopilot.json` 的暂停旧任务，可用独立接纳入口创建新任务并重新验证：

```bash
python3 -m workbench.adopt --legacy-task /path/to/old/task.json --id new-task \
  --tasks-root /path/to/tasks --workspaces-root /path/to/workspaces \
  --image local-baseline-image --pr-repo owner/personal-fork
```

该入口当前只支持非界面问题，且旧任务不能有未迁移的附件。它保留旧任务，将现存问题文本标记为接纳时重新绑定的输入，并保存旧任务快照；由于历史摘要缺失，无法证明现存文本与原始输入完全相同。新任务以旧基线重新规划和复现，复现经独立确认后才接纳旧工作区当前的干净候选提交，并重新执行完整独立验证及现有 CI 和交付门禁。旧任务与原 PR 不被直接修改；新任务使用新分支和新 PR。提交进入 main 后，GitHub可能将原 PR 标记为间接合并。镜像必须与旧基线的全部受版本控制源码一致，候选镜像通过重建源码层得到；这不保证已有构建产物适用于候选代码。旧任务明确取消的时间和迭代上限会被保留；单次操作仍有超时。创建新任务时中断，可能留下部分任务和工作树；部分情形可用下述命令恢复，其余情形应保留现场，检查后可使用新的任务 ID 重新开始。该接纳入口已用于本次真实试点，完成从新基线复现到自动合并；准备中断的完整事务恢复仍不支持。

如果接纳创建已写入完整任务记录，但写入 `input-stage.json` 前中断，可在可信本地环境中显式运行：

```bash
python3 -m workbench.adoption_stage_repair --task /path/to/tasks/new-task/task.json \
  --tasks-root /path/to/tasks
python3 -m workbench.resume --task /path/to/tasks/new-task/task.json
```

修复命令要求暂停状态的完整接纳记录、原始输入及旧任务快照可核对，且新工作区干净地停留在记录的基线；它检查候选提交、验收条件、隔离设置和 CI 策略依据，不替代后续基线复现和独立验证。可信任务根目录可包含系统提供的路径别名，根目录以下不得使用符号链接。此命令使用工作台锁协调协作进程，不防御其他本机进程在检查期间恶意替换路径。如果 Git 工作树创建中断且缺少完整任务记录，命令会拒绝修复；保留现场检查，不会自动接管或删除工作树。

任务记录工具：

```bash
python3 workbench/cli.py --help
python3 workbench/cli.py init --help
python3 workbench/cli.py gate --help
```

本地测试与插件格式检查：

```bash
python3 -m unittest discover -s tests -v
claude plugin validate .
```

自动流程的 `--source-mode image` 支持将 `--image` 作为基线镜像、`--candidate-image` 作为候选提交的镜像，并可用 `--memory-mb` 调整容器内存限制。每次检查前都会核对镜像内的受版本控制文件与当前提交是否一致。

指定的 CI 工作流失败时，工作台仅在运行、提交、PR 和基线可核对，且每个失败作业都有完整、大小受限的失败注释时，使用这些不可信数据尝试修复。修复占用一次迭代，并重新执行原有验证和独立审查；通过后才以旧提交为条件更新同一个 PR。失败信息不足、作业被取消、预算耗尽或远程状态变化时会暂停。镜像模式需要 `--build-source-image` 才能自动验证修复后的新提交。此 CI 修复路径目前仅经模拟测试，尚未完成真实端到端验证。

也可用 `--build-source-image` 将候选源码叠加到已核对的本地基线镜像。默认只更新源码。声明 [OpenClaw Control UI 重建配置](examples/openclaw-control-ui-parity/README.md)后，iBoard 会在断网环境用已有依赖生成每个提交的界面产物，再执行验收。其他需要构建的项目可提供按指定提交生成的候选镜像。真实 Docker 集成检查可用 `WORKBENCH_DOCKER_TEST=1 python3 -m unittest discover -s tests -p test_source_image_integration.py -v` 运行，需要本地已有 `node:24-slim`。

## 交付规则

问题必须先在基线提交复现，再在最终提交独立重跑并提供解决证据；无法复现则保留调查记录。需求须有功能说明、测试结果及界面截图；无界面时可用实际日志或请求响应。任何验收条件变更必须记录原因和依据，不能因通过困难而降低条件。真实 PR 合并前，还必须验证远程 PR 头、基础分支和所需检查；仅凭本地 `gate` 通过不能自动合并。

PR 正文使用绑定提交和哈希的独立沙箱报告，列出复现、修复和测试的退出状态及有限的真实日志摘录；摘录会移除常见凭证、URL、邮箱、路径和控制字符，但不能保证识别所有敏感内容，也不能代表完整日志。功能任务的文档链接指向候选提交中的已验证文件。界面任务将独立审查引用的截图和绑定清单放在个人 fork 的孤立证据分支，以认证 GitHub API 核对远端内容后，在 PR 中链接到固定证据提交；截图不会进入 main。发布图会删除 PNG 的文本、EXIF 和时间块，保留图像、动画、透明度及色彩配置，清单记录原图与发布图的哈希；如果 EXIF 方向无法安全移除则拒绝发布。ICC 和其他保留的视觉/扩展块仍可能包含元信息；截图发布路径目前只经过模拟测试，隐私也取决于截图本身的内容。

问题来源如果是目标个人 fork 中明确指定的 GitHub Issue，新任务会保存原始地址；确认对应的验证提交已合并后，工作台可关闭该 Issue。关闭失败时保留交付阶段，恢复后不重复合并。上游仓库 Issue 不会由个人 fork 工作台关闭；旧任务未保存原始地址时也不会自动关闭。该行为目前只有模拟测试，尚未对 GitHub 真实执行。

未受保护分支的快速前进推送会使候选提交直接进入 `main`，GitHub 随后可能将对应 PR 标记为间接合并。推送前检查分支保护和 PR，但 GitHub 不提供把这些检查与推送合为一个操作的方法；如果检查后保护规则或 PR 头发生变化，可能已推送经验证的旧提交，却无法确认 PR 合并。间接合并也可能绕过 PR 保护；有保护或无法确认分支状态时不会主动采用此路径。本次个人 fork 已通过该路径完成真实写入和合并。受保护分支的真实合并仍未实测。
