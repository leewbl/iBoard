"""List reusable iBoard prompts or print one with literal field substitutions."""

import argparse
import json
import re
from typing import NamedTuple


# The line numbers refer to the raw Markdown, including blank lines.
SOURCE_COMMIT = '41e400932eca14f289e7db717a70455256b6d388'
SOURCE_PATH = 'skills/poteto-help/references/recipes.md'
SOURCE_URL = f'https://github.com/cursor/plugins/blob/{SOURCE_COMMIT}/pstack/{SOURCE_PATH}'
FIELD = re.compile(r'\{([a-z][a-z0-9_]*)\}')


class Recipe(NamedTuple):
    line: int
    title: str
    routes: tuple
    prompt: str
    scope: str


SECTIONS = {
    'Understand': {
        'explain-thread': Recipe(7, '用白话解释讨论中的问题', ('in-your-own-words',),
            '读完 {thread}，用简明英语说清大家遇到的究竟是什么问题。指出哪几句支持这个理解。',
            '只读选定的讨论。会话或私有链接需要实际可读的原文。'),
        'restate-request': Recipe(8, '理清一段杂乱的需求', ('in-your-own-words',),
            '把这段需求用你自己的话讲给我听：{request}。保留我的限制，标出你仍拿不准的地方。',
            '产出供核对的复述；这一步不开始实现。'),
        'sharpen-prompt': Recipe(9, '改好一条即将发出的提示词', ('sharpen',),
            '这是我准备发的提示词：{draft}。帮我改到别人拿来就能做、做完能验收的程度。保持原来的任务范围。',
            '返回提示词草稿，保留尚待用户决定的事项。'),
        'investigate-symptom': Recipe(10, '调查症状并列出假设', ('investigate',),
            '先只调查 {symptom}。把已知事实和支持它们的数据列出来，再按证据解释最可能的原因。先不要改代码。',
            '只调查和记录证据。推测与已证实的原因分开写。'),
        'explain-regression': Recipe(11, '从当前机制追查近期回归', ('how', 'why'),
            '先沿调用路径解释 {subsystem} 现在怎样工作，再查提交历史，看看最近哪项变化能解释 {regression}。'
            '把支持因果判断的证据和仍待验证的环节交给我。',
            '只读源码与历史。需要 PR 讨论时另选具体 PR。'),
        'recall-then-read': Recipe(12, '找回上周的上下文再读新问题', ('recall',),
            '先找回我上周在这个项目处理 {topic} 的决定和遗留问题，再读 {issue}。旧决定对这个问题有什么影响？',
            '限定项目和时间窗口。议题正文需可访问或由用户提供；聊天命中不能代替阅读议题。'),
        'explain-tradeoff': Recipe(13, '解释实现为何这样取舍', ('teach',),
            '拿 {implementation} 和 {alternative} 来比较。结合实际代码教我当前做法解决了什么、付出了什么代价。'
            '没有记录的选择理由请标为推断。',
            '只解释现有实现与设计取舍。'),
        'resume-branch': Recipe(14, '从已有决定和进度继续分支', ('pickup-history', 'audit-decisions', 'resume-task'),
            '接手 {branch}。先看决策日志，对照当前提交列出已经完成的工作和剩余目标，再从第一个未完成项继续。'
            '沿用原任务授权，别重复做已完成的部分。',
            '历史查询和日志审计只读。恢复执行要求有匹配且可恢复的任务记录、原授权和剩余预算。'),
    },
    'Build': {
        'reproduce-fix': Recipe(18, '先复现再修复', ('fix-bug',),
            '从实际入口复现 {symptom}，保存触发输入和错误结果。确认复现后修复，并用同一输入在候选版本上验证。',
            '允许修复已复现的问题；交付权限沿用任务设置。'),
        'app-bug-video': Recipe(19, '从应用入口复现并录下修复结果', ('verify-feature-entrypoints', 'fix-bug', 'review-browser-recording'),
            '用 {app} 的项目验证步骤在 main 上重现 {symptom}。只有 main 也出现该问题才改代码。'
            '修复后从同一入口再走一遍，把实际操作和结果录成视频给我。若没有可用的录像驱动，说明缺了哪份证据。',
            '需项目已有可驱动的用户路径。受支持的浏览器任务可把实际录制的数据渲染为 MP4；其他应用须提供自己的录像能力。'),
        'cheap-regression': Recipe(20, '有便宜的回归测试时从它开始', ('fix-bug', 'test-first'),
            '先重现 {bug}。如果现有测试入口能低成本覆盖这个错误，先让回归断言在原版本上失败，再修复并复跑原断言。'
            '如果测试代价高，就说明原因，并重跑原来的复现步骤。',
            '先判断是否适合 TDD。选用 test-first 后，验证使用同一份冻结的回归测试。'),
        'add-compatible-feature': Recipe(21, '新增功能并保留旧输出的每个字节', ('build-feature',),
            '请实现「{behavior}」。先保存「{existing_output}」的原始字节。改完后演示新行为，逐字节比对旧输出，报告两项结果。',
            '实现已批准的设计。验收须覆盖新入口与旧输出；提交 PR 需任务已有交付授权。'),
        'refactor-one-module': Recipe(22, '把代码归到一个模块并对照基线', ('refactor',),
            '把 {code} 收到一个模块里。先保存现有输入、输出和可观察行为，移动代码后按原样复跑。'
            '给我前后对照，任何行为差异都要指出。',
            '只改变代码结构，先冻结基线和探针。行为结论限于核验过的输入与入口。'),
        'measure-slow-operation': Recipe(23, '定位影响耗时的原因再复测', ('perf-issue',),
            '{operation} 在 {fixture} 上耗时 {duration}。先固定负载并采集轨迹，找到有数据支持的瓶颈再改。'
            '在相同条件下重测，给我前后指标、轨迹和行为检查结果。',
            '只修复测到的原因。基线用时、测量方法、候选数据应可复查。'),
    },
    'Design and plan': {
        'compare-prototypes': Recipe(27, '用实拍画面对比原型', ('prototype',),
            '给 {feature} 做几种可操作的原型，用同一组操作展示各方案的差异。每个方案附上实际运行的截图或录像，方便我选。',
            '本地原型支持 2–4 个变体；视觉路径可采集 Chromium 截图。录像需要另有录制证据。原型在产品源码之外制作。'),
        'design-before-build': Recipe(28, '先看设计和原型再决定实现', ('plan-design', 'prototype'),
            '我需要 {feature}。先基于现有代码比较设计，用小原型回答仍有争议的问题。'
            '把方案、取舍和实验结果交给我评审，在我确认前停在设计阶段。',
            '允许制作隔离原型，产品实现须等用户评审。'),
        'teach-package-first': Recipe(29, '先写教程再比较新旧包', ('technical-writing', 'teach'),
            '先写一篇我能跟着操作的 {package} 入门教程，再用同一个用例与当前的 {current_package} 比较。'
            '解释换包会改善什么、带来什么代价，每项差异依据什么。',
            '产出教程和技术解释。使用可核验的项目资料，这一步不迁移依赖。'),
        'second-opinion': Recipe(30, '请独立评审者重看当前方案', ('plan-design', 'compare-patches'),
            '请独立评审者阅读 {thread} 和我们的方案 {approach}，找出它同意或质疑的具体取舍，以及什么证据能裁决分歧。'
            '先交给我第二意见。',
            '本地 Architect 能比较有源码依据的设计。Arena 比较限定范围的代码补丁；纯聊天讨论需另有独立评审者。'),
        'plan-small-prs': Recipe(31, '把设计拆成可独立验证的 PR', ('plan-phases',),
            '把 {design} 拆成若干小 PR。注明每个 PR 依赖谁、只改变哪项行为、通过哪个入口检查、预期看到什么。先交付计划。',
            '只制订计划。阶段调度、开 PR 和合并使用各自的授权。'),
        'plan-exact-migration': Recipe(32, '计划与旧实现精确一致的迁移', ('plan-phases', 'refactor'),
            '规划将 {library} 迁移到 {target} 的步骤。每个小 PR 都要能独立验收；'
            '列出同一输入下新旧结果的精确对照，把已知旧缺陷也作为必须保留的行为。',
            '只规划迁移。基线采样用来界定能验证的范围；计划本身不能证明整库等价。'),
    },
    'Review and ship': {
        'review-whole-branch': Recipe(36, '审查整个分支并交代被排除的发现', ('review-pr', 'discover-functional-checks'),
            '审查 {branch} 相对基线的全部改动。先不要改代码。只报告有证据的功能缺陷或回归，'
            '复核 Dropped 清单，对每个被排除的疑点说明原因。',
            '使用指定基线、候选和获准的探针。可查重复观测和 dismissed 等处置记录；未覆盖的路径应注明。'),
        'prove-and-maintain': Recipe(37, '验证交错与重试下的性质，并随代码维护', ('create-formal-verify', 'maintain-formal-verify'),
            '为 {module} 建立可复跑的形式验证技能，检查 {steps} 的交错和重试下 {property} 是否成立。'
            '交代模型假设、检查界限和反例。涉及这段代码的合并或重构完成后，维护这项技能并重新验证。',
            '需有可运行的验证器和真实代码的负对照。区分有界检查与证明；维护是后续单独调用。'),
        'check-packages': Recipe(38, '每个包独立检查并汇总', ('swarm',),
            '列出 {directory} 下的每个包，给每个包分配一条独立执行通道，运行它自己的检查脚本。'
            '汇总为一份报告，逐项列出通过、失败和缺少脚本的包。',
            '先将包清单和已提交的检查脚本写入 coverage manifest。通道按并行槽位运行，合并结果须包含全部必检包。'),
        'open-verified-pr': Recipe(39, '提交有验证证据的 PR', ('open-verified-pr',),
            '为 {task} 整理小而有序的提交。独立验证最终提交后，把验收证据写进描述，在任务已授权的 fork 打开 PR，'
            '把 PR 链接交给我。',
            'prepare 只准备简报；open 会在获准的 GitHub 目标创建 PR。这里没有合并授权。'),
        'follow-pr': Recipe(40, '跟进 PR 直至检查通过', ('pr-status', 'fix-bug'),
            '跟进 {pr} 的必需检查，查明阻塞原因。在已有任务的修复授权内解决问题，重新验证候选并跟到检查转绿。'
            '报告仍待人工处理的阻塞项，保留 PR 等待合并。',
            'pr_watch 的 drive 模式只轮询。修复及远程更新要走已授权的任务流程。只想看一次状态时，使用 --status-only。'),
        'land-stack': Recipe(41, '依序合并已验证的 PR 栈', ('ship-stack',),
            '在已授权的个人 fork 上，从栈底按依赖顺序合并 {stack}。逐个核对当前提交、独立验收和 CI，'
            '遇到第一个未满足的门禁就停下，报告已合并项和阻塞项。',
            'stack_ship plan 只生成计划。获得该目标和栈的合并授权后，独立的 land 或 continue 步骤才会产生远程写入。'),
    },
    'Away and back': {
        'overnight-work': Recipe(45, '在新工作树内推进到约定的完成条件', ('autonomous-run', 'decision-log-template'),
            '我离开期间，从 {base} 新建独立工作树处理 {goal}，通过 {checks} 才算完成。每次重要取舍都写进决策日志。'
            '可以直接在该工作树提交。循环核验直到达标；若持续数小时确实无法推进或耗尽约定预算，停止并留下尝试记录和阻塞原因。',
            '先准备任务、独立工作树、完成条件和运行预算，再启动本地监督进程。本地提交许可不包含推送或合并。'),
        'overnight-audit': Recipe(46, '先看夜间工作中需要关注的事', ('audit-decisions',),
            '复盘 {run} 昨晚的工作。先列 Attention 里需要我处理的事项，再用决策日志、提交和运行证据交代做完了什么、还差什么。',
            '审计只读选定任务。Attention 依赖已有的独立审查；缺少审查时应标明，不能把缺失视为无问题。'),
        'catch-up-chat': Recipe(47, '从上次发言处补看当前对话', ('catch-up',),
            '从我上次在 {chat} 发言的地方开始，概括此后发生的事。把每一项等我选择、补充或批准的事项单独列出。',
            '限定到实际可读取的本地会话或已记录的调用窗口；没有完整记录时交代缺口。'),
        'run-independent-queue': Recipe(48, '分别完成队列中的独立任务', ('autopilot-full',),
            '执行 {queue} 里互相独立的任务。每项使用各自的工作树、完成条件、预算和交付授权。'
            '逐项核验并汇报最终结果、证据和未完成原因。',
            '本地队列要求先准备各任务并冻结 manifest；支持 1–24 项、1–4 个并行槽。发布或合并须有该项已有授权；'
            '一条提示词不会创建持续运行的云队列。'),
        'prepare-without-merge': Recipe(49, '自动核验后交接，由我合并', ('autonomous-run', 'prepare-stack'),
            '自动推进 {changes}。逐项完成独立验证，把候选提交、已有 PR 和剩余门禁交接给我。不要合并，由我来落地。',
            '新任务选择 verified，已获开 PR 授权时可选择 published；现有 PR 栈走 prepare-stack。两者都须停在合并前。'),
        'reflect-on-session': Recipe(50, '留下会改变下次决定的经验', ('reflect',),
            '回顾 {session}，找出值得写进现有技能的经验。每条都说清它将改变下一次的哪个具体决定。'
            '把建议和证据给我选，只应用我批准的修改。',
            '先收集和评审。应用只限用户逐项批准的本地技能编辑。'),
        'simplify-last-reply': Recipe(51, '用白话重说上一条回答', ('bro',),
            '把上一条回复 {reply} 用日常语言再讲一遍，保留原来的数字、限制和不确定之处。',
            '只改写选定的上一条回复。'),
    },
}

STATUS_ONLY = Recipe(40, '查看一次 PR 状态', ('pr-status',),
    '只查一次 {pr} 当前的状态，列出未通过或仍在等待的检查、评审和其他阻塞。不要改代码、回复讨论、更新分支或合并。',
    'pr_watch --mode check 读取 GitHub 快照。读取失败或尚未结束的检查应明确报告。')


def recipe_index():
    return {key: (section, recipe) for section, entries in SECTIONS.items() for key, recipe in entries.items()}


def render(template, assignments):
    fields = list(dict.fromkeys(FIELD.findall(template)))
    values = {}
    for assignment in assignments:
        name, separator, value = assignment.partition('=')
        if not separator or name not in fields or not value.strip():
            raise ValueError(f'expected a named field and a nonempty value: {", ".join(fields)}')
        if name in values:
            raise ValueError(f'field set more than once: {name}')
        values[name] = value
    prompt = FIELD.sub(lambda match: values.get(match[1], match[0]), template)
    return prompt, [name for name in fields if name not in values]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('list', help='List all prompts by upstream section')
    show = commands.add_parser('show', help='Print a prompt and its source, scope and local help routes')
    recipes = recipe_index()
    show.add_argument('key', choices=recipes, metavar='KEY')
    show.add_argument('--set', action='append', default=[], metavar='FIELD=VALUE',
                      help='Insert literal text in a field; may be repeated')
    show.add_argument('--prompt-only', action='store_true', help='Print only the copyable prompt')
    show.add_argument('--status-only', action='store_true', help='For follow-pr, print the read-only status request')
    args = parser.parse_args(argv)
    if args.command == 'list':
        result = {'source': SOURCE_URL, 'sections': {
            section: [{'key': key, 'title': recipe.title, 'line': recipe.line} for key, recipe in entries.items()]
            for section, entries in SECTIONS.items()
        }}
    else:
        section, recipe = recipes[args.key]
        if args.status_only:
            if args.key != 'follow-pr':
                parser.error('--status-only applies only to follow-pr')
            recipe = STATUS_ONLY
        try:
            prompt, unfilled = render(recipe.prompt, args.set)
        except ValueError as error:
            parser.error(str(error))
        if args.prompt_only:
            print(prompt)
            return
        result = {'key': args.key, 'title': recipe.title, 'section': section, 'source': f'{SOURCE_URL}#L{recipe.line}',
                  'prompt': prompt, 'unfilled_fields': unfilled, 'scope': recipe.scope,
                  'local_help': [f'python3 -m workbench.pstack_help scenario {route}' for route in recipe.routes]}
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
