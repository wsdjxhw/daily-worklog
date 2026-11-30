# daily-worklog

> 完成一天的任务后，把你今天的产出整理成一份**日报草稿**，同时攒成以后写简历、做述职的素材库。
>
> 它生成的是草稿——证据能证明的部分写实，需要你判断的部分留成问句，不替你下结论。

一个零配置的 Agent Skill：起草**日报 / 简历候选素材 / 复盘记录**，并把每天的结论沉淀成可累积的成果台账。

**两套证据源，覆盖两类人：**

| | 谁用 | 证据来源 |
|---|---|---|
| 代码模式 | 写代码的人 | git 提交 + diff |
| 办公模式 | 运营、行政、财务、销售、设计、产品、学生 | 当天被修改的文档、表格、演示 |

- 纯 Python 3.8+ 标准库，无第三方依赖，无网络请求
- 跨平台：Windows / macOS / Linux
- 只读：不修改你的仓库，也不改动你的文档
- 采集默认脱敏，数据留在本地

---

## 它不会做什么

这一节比功能列表重要，因为它决定了产出的可信度。

- **不会替你判断设计动机**。`audit(o)` 为什么放在 `validate` 之后，diff 看不出来，所以它只会问「这个位置是有意为之吗」。
- **不会编造业务效果**。「提升可维护性」「使链路可追溯」这类话需要证据，没有证据就不写。
- **不会判断是不是你独立完成的**。是否主导、是否独立，只有你自己知道。
- **不会宣布代码正确**。它做静态分析，给的是「改了签名、还有 1 个调用点没跟上、该跑 `mvn test`」，
  而不是「已验证通过」。跑没跑、通没通，只有你的终端知道。
- **不会把工作区未提交的改动当成「今天的产出」**。那是采集时刻的快照，可能是三天前遗留的，工具会标出文件修改时间让你确认。
- **不会把「文件被改过」说成「完成了」**。办公模式下这一点尤其重要：文件时间只能证明你动过它。
- **不会用代码行数或文件数量评价你的能力**。那只反映规模，不能衡量贡献。

换句话说：**它负责把事实整理干净，判断权留给你。**

---

## 为什么不是「自动总结 commit message」

因为 commit message 是全世界最不可靠的数据源。真实项目里最常见的是：

```
fix bug
update
改一下
```

如果直接拿 message 生成日报，写出来是「今天修复了 bug，更新了代码」——这种日报交上去等于没交。

所以这个工具采集四类证据互相补位：

| 证据 | 解决什么 |
|---|---|
| 提交记录 + 改动行数 | 干了多少活、什么时候干的 |
| **代码 diff 的新增行** | 到底干了什么（message 不可靠时的主要依据） |
| 未提交的改动 + 未推送的分支 | 下班时还在手上的活，**标注为快照，需本人确认** |
| 你的补记 | 开会、调研、读代码这些不产生 diff 的产出 |

**关键设计：报告是表象，台账才是资产。**
每天一个独立 md 文件，三十天后你会得到三十个互不相干的文件；而有 `ledger.jsonl`，写周报和述职就是一次查询。

---

## 它读 diff 干什么：把「改了什么」推到「意味着什么」

只列新增行，日报只能写「新建了 OrderService」。但 diff 里还有更多能确定的事，
`scripts/analyze.py` 把它们算出来：

| 它算什么 | 怎么算 | 日报里能写成 |
|---|---|---|
| 变更性质 | 按新增的类/函数、签名变化、删改比例、文件类型 | 「这次是签名调整，不是新增功能」 |
| 签名变化 | 同名函数在删除行与新增行里的参数列表对比 | 「`create` 从 `(Order)` 变成 `(Order, boolean)`」 |
| 影响面 | 对每个新符号 `git grep` 全仓引用，扣掉本次已改文件 | 「5 处引用，其中 `CartController` 本次没跟改」 |
| 风险标记 | 删了 try/catch、动了迁移脚本、加了调试输出、硬编码地址、TODO… | 「删除了 1 处异常处理，待确认是否收敛到上层」 |
| 改动位置 | `-U0` hunk header 里的所属类/方法 | 「改动集中在 `create` 方法」 |
| 工程惯例 | 同目录是否有 `*Service` / `*Controller` 先例 | 「同目录已有 3 个 `*Service`，命名一致」 |
| 验证命令 | 从 `pom.xml` / `package.json` / `go.mod` 推断 | 「验证方式：`mvn test`」 |
| message 可用性 | 命中 `update` / `fix` / 过短 / 无实义 | 「message 不可用，结论只来自 diff」 |

```bash
python ~/.workbuddy/skills/daily-worklog/scripts/analyze.py --summary --merge
```

### 它到此为止，不往下走

静态分析**不执行代码**，所以这四个问题它答不了，也不许猜：

- 代码是对的 / 逻辑没问题 —— 要跑测试才知道
- 性能提升、缺陷减少 —— 要前后对比数据
- 为什么这么设计 —— diff 只有结果，没有决策过程
- 业务影响多大 —— 只有工程结构，没有业务上下文

所以报告里把「影响面」写死成**引用关系**：「被 5 处引用，1 处未跟改」，
而不是「影响订单主链路」。后者听着更漂亮，但那是编的。

---

## 安装

把 `daily-worklog/` 整个目录放进你的 skills 目录：

```bash
# WorkBuddy / Claude Code 类工具的常见位置
git clone <this-repo> ~/.workbuddy/skills/daily-worklog

# 或直接复制
cp -r daily-worklog ~/.workbuddy/skills/
```

Windows:

```powershell
Copy-Item -Recurse daily-worklog "$env:USERPROFILE\.workbuddy\skills\"
```

要求：Python 3.8+、git 在 PATH 里。

---

## 快速开始

```bash
# 1. 生成配置，自动读你的 git 身份
python ~/.workbuddy/skills/daily-worklog/scripts/collect.py --init

# 2. 看看能找到哪些仓库
python ~/.workbuddy/skills/daily-worklog/scripts/collect.py --discover

# 3. 试采今天的产出
python ~/.workbuddy/skills/daily-worklog/scripts/collect.py --summary

# 4. 把 diff 分析成「性质 / 影响面 / 风险 / 验证命令」
python ~/.workbuddy/skills/daily-worklog/scripts/analyze.py --summary --merge
```

看到「提交 N 次 | 文件 M 个」就通了。然后在对话里说「总结今天」，Agent 会按 `SKILL.md` 的规则写出完整报告。

---

## 不写代码也能用（办公模式）

运营、行政、财务、销售、设计、产品、学生的一天不产生 commit，但会产生文件。办公模式换一套证据：**当天哪些文档被改过，以及它们大致是什么**。

```bash
# 1. 先看会扫哪些目录（默认是文档/桌面/下载/OneDrive）
python ~/.workbuddy/skills/daily-worklog/scripts/collect_files.py --list-dirs

# 2. 试采今天的文件活动
python ~/.workbuddy/skills/daily-worklog/scripts/collect_files.py --summary

# 3. 把开会、打电话这类不产生文件的工作补记进去
python ~/.workbuddy/skills/daily-worklog/scripts/collect_files.py --note "下午和财务对齐了预算口径"
```

输出长这样：

```
== 2026-11-30 文件活动速览 ==
文件 7 个 | 类型: 文档 2、文本 1、演示 1、表格 3

[项目A] 6 个文件，最近 16:30
  需求说明.docx
  Q3预算表 v2.xlsx
  Q3预算表.xlsx
  Q3预算表_终版.xlsx

多版本文件（说明在反复修改）:
  Q3预算表.xlsx: Q3预算表 v2.xlsx / Q3预算表.xlsx / Q3预算表_终版.xlsx
```

它不止数文件，还会从文件里取一点结构信息——**不读正文全文**：

| 文件类型 | 取什么 |
|---|---|
| `.docx` | 段落数、字数、各级标题 |
| `.xlsx` | sheet 名、总行数 |
| `.pptx` | 页数、每页第一段文字（当标题用） |
| `.md` / `.txt` / `.csv` | 行数、Markdown 标题 |

这样报告里能写出「`Q3预算表_终版.xlsx` 有 3 个 sheet（汇总/明细/附注），183 行」，而不是只有一句「修改了预算表」。

**办公模式的证据比代码模式更窄**：文件时间只能证明你动过它，连改了多少都不知道。所以工具在输出里给每个文件标了 `evidence_level: "touched"`，并附一句 `evidence_note`，提醒模型不许写成「完成了」「交付了」。反复出现多个版本（`v2`、`终版`、`(1)`）会被识别为「在反复打磨」，但同样不等于改好了。

报告结构也不一样：办公版是八节（今日完成 / 推进中 / 沟通与协作 / 问题与风险 / 明日安排 / 成果化表述 / 待确认 / 证据链），没有技术复盘和能力雷达。示例见 [`assets/example-report-office.md`](assets/example-report-office.md)。

**只想留文件名、不解析内容**：

```bash
python ~/.workbuddy/skills/daily-worklog/scripts/collect_files.py --no-text
```

监控哪些目录写在 `config.json`：

```json
{"office": {"work_dirs": ["D:/工作/2026"], "max_files": 150, "include_text": true}}
```

---

## 它怎么找到你的仓库

这是这类工具最容易做废的地方——要么让你手填路径，要么偷偷全盘扫描。这里的做法是五级优先：

| 优先级 | 来源 | 说明 |
|---|---|---|
| 1 | `--repo <path>` | 命令行显式指定，最高优先级 |
| 2 | `config.json` 的 `repos` | 固定几个仓库时写死，最稳 |
| 3 | `repos.json` 注册表缓存 | 首次扫描后自动写入，之后**不再扫盘** |
| 4 | `roots` 候选目录 | 未配置则用各平台常见代码目录 + 当前工作目录 |
| 5 | 全盘遍历 | **不做** |

候选目录按平台预设：

- Windows：`~/IdeaProjects` `~/PycharmProjects` `~/WebstormProjects` `~/source/repos` `~/Projects` `~/code` `~/dev` `~/workspace` `~/Documents` `~/Desktop`
- macOS：`~/Developer` `~/Projects` `~/code` `~/dev` `~/workspace` `~/src` `~/Documents` `~/Desktop`
- Linux：`~/projects` `~/code` `~/dev` `~/workspace` `~/src` `~/repos` `~/git` `~/Documents`

扫描受两道保险约束，避免卡死或误伤：

- **深度上限 3 层**（`max_depth`）
- **总耗时预算，默认 8 秒**（`scan_budget_seconds`），超时立刻停止并告警
- 自动跳过 `node_modules`、`venv`、`dist`、`target`、`.git` 等 30+ 个目录

`--discover` 可以随时查看当前扫描范围和命中结果。

---

## 身份识别

`--init` 会从 `git config --global` 读取 `user.name` / `user.email` 自动填入配置，不需要手写。

**公司邮箱是最大的坑**：很多人私人邮箱配在全局，公司仓库用公司邮箱提交，结果每天采集回来都是「今天 0 提交」。所以：

```json
"author_emails": ["you@example.com", "you@company.example.com"],
"author_names": ["Your Name"]
```

配漏了也不会静默失败——工具会把当天实际提交者列出来告警：

```
[!] proj3 的作者没匹配上你的配置，实际提交者: someone <someone@example.com>
```

---

## 配置

`config.json` 位于数据目录，全部字段可省略：

| 字段 | 默认 | 说明 |
|---|---|---|
| `author_emails` / `author_names` | 从 git config 读 | 精确匹配提交者 |
| `repos` | `[]` | 固定仓库列表，填了就跳过扫描 |
| `roots` | `[]` | 扫描起点，空则用平台预设 |
| `max_depth` | `3` | 扫描深度上限 |
| `scan_budget_seconds` | `8` | 扫描总耗时预算 |
| `day_start_hour` | `4` | 工作日从几点算起，见下 |
| `include_code` | `true` | 是否采集代码片段，`false` 等同 `--no-code` |
| `max_added_lines_per_file` | `25` | 单文件最多取多少新增行 |
| `max_files_with_code` | `12` | 最多多少个文件带代码片段 |
| `max_patch_chars` | `24000` | 单日代码片段总字符上限，严格截断（设成 1 就只有 1 个字符） |

办公模式用 `office` 这一段，全部可省略：

| 字段 | 默认 | 说明 |
|---|---|---|
| `office.work_dirs` | `[]` | 监控目录，空则用文档/桌面/下载/OneDrive 等平台预设 |
| `office.max_depth` | `5` | 目录遍历深度 |
| `office.max_files` | `150` | 当天最多保留多少个文件（超出只留最近修改的） |
| `office.scan_budget_seconds` | `20` | 遍历耗时上限，超时中断并告警 |
| `office.include_text` | `true` | 是否解析文件结构信息，`false` 等同 `--no-text` |
| `office.max_text_chars` | `6000` | 所有文件的结构信息字符总量上限 |
| `office.max_parse_bytes` | `12MB` | 超过这个大小的文件不解析 |
| `office.extra_exts` | `[]` | 额外要关注的文件类型，如 `[".psd", ".ai"]` |
| `office.ignore_dirs` | `[]` | 额外要跳过的目录名 |

**为什么默认值这么小**：采集结果通常会被交给模型生成文字。默认只给「够判断改了什么」的最小量，而不是「尽量多给」。需要更多上下文时再手动调大。

**`day_start_hour = 4` 是有意为之**：加班到凌晨一点提交的代码，如果按自然日切会被算到第二天，然后你就漏了一整块产出。设成 4 表示凌晨 4 点前都归前一天。

### 数据目录

按顺序取第一个可用的：

```
--data-dir  →  $DAILY_WORKLOG_HOME  →  ~/.workbuddy/daily-worklog
            →  %APPDATA%\daily-worklog  (Windows)
            →  ~/Library/Application Support/daily-worklog  (macOS)
            →  $XDG_DATA_HOME/daily-worklog  (Linux)
```

目录结构：

```
<data_dir>/
├── config.json      配置
├── repos.json       仓库注册表（自动维护，仅代码模式）
├── raw/             每天原始证据
│   ├── 2026-11-30.json          代码模式证据
│   ├── 2026-11-30.files.json    办公模式证据
│   └── 2026-11-30.notes.txt     你的手写补记
├── reports/         每天成品报告 md
├── ledger.jsonl     成果台账，一天一条（按日期 upsert，重跑不会重复）
└── guard-allow.txt  出口校验白名单（可选，一行一个允许出现的串）
```

台账通过 `ledger.py` 读写，同一天重跑只覆盖当天记录：

```bash
python scripts/ledger.py upsert --date 2026-11-30 --file today.json
python scripts/ledger.py list --last 5
python scripts/ledger.py stats --days 7
python scripts/ledger.py check          # 检查历史遗留的重复日期
```

---

## 产出

每天的报告是**草稿**，结构按证据强度分层：

| 板块 | 内容 | 性质 |
|---|---|---|
| 一、今日完成 | 每条挂 commit 哈希 | 代码可证的事实 |
| 二、改动的性质与影响 | 变更性质、签名变化、引用数、风险标记、验证命令 | 静态分析可证的事实 |
| 三、进行中 | 工作区快照 + 文件修改时间 | 需你确认是否算今天 |
| 四、阻塞与需要支持 | 只写你的原话，没有就提问 | 需你补充 |
| 五、明日计划 | 同上，不代填 | 需你补充 |
| 六、待确认清单 | 指向具体 commit 的问句 | 把判断权交回给你 |
| 七、简历候选素材 | 事实基础 + 明确标出「不能用」的表述 | 待本人核实 |
| 八、技术复盘 | 只描述代码结构，不推测动机 | 证据充分时才写 |
| 九、踩坑记录 | 有证据才写，没有就整节省略 | 不编造 |
| 十、当日统计 | 提交数、代码量、语言分布 | **辅助信息，不代表贡献** |
| 十一、证据链 | commit ↔ 结论对照表 | 述职时可当场调出来 |

完整示例见 [`assets/example-report.md`](assets/example-report.md)——那份专门演示「message 全是废话、靠 diff 反推产出」，以及第二节如何区分「可证的事实」和「待确认的判断」。

**办公模式的报告不同**，八节结构：

| 板块 | 内容 | 性质 |
|---|---|---|
| 一、今日完成 | 动作 + 文件名 + 可核验痕迹（时间 / 页数 / sheet 名） | 文件可证的事实 |
| 二、推进中 | 多次修改仍未定稿，标注「采集时仍在改」 | 需你确认 |
| 三、沟通与协作 | 只能来自你的补记 | 需你补充 |
| 四、问题与风险 | 同上，不代填 | 需你补充 |
| 五、明日安排 | 同上，不代填 | 需你补充 |
| 六、成果化表述 | 简历/述职候选，标为待核实 | 待本人核实 |
| 七、待确认清单 | 指向具体文件的问句 | 把判断权交回给你 |
| 八、证据链 | 文件 ↔ 结论对照表 | 可当场打开核验 |

没有技术复盘、没有能力雷达——那些对办公岗位是硬套。示例见 [`assets/example-report-office.md`](assets/example-report-office.md)。

攒一段时间后可以这样用：

| 想做 | 说什么 |
|---|---|
| 周报 | 「用台账生成本周周报」 |
| 述职 | 「整理我这三个月的成长，挑三件最有分量的事」 |
| 改简历 | 「把台账里的表述合并成一段项目经历，按 STAR 组织」 |
| 面试 | 「从踩坑记录里挑根因最透的几条，展开成场景-排查-解决-收获」 |

---

## 隐私

### 先说清楚一件事

「采集在本地」**不等于**「代码不会离开你的电脑」。

工具本身只调本地 `git`，不发任何网络请求。但采集结果要交给模型生成日报——如果你用的是云端模型，**进入采集结果的内容会随请求一起发出去**。这是这条链路上唯一的外发点，也是这一节存在的理由。

### 默认已经做了什么

采集器在输出前会过滤一遍，不需要你额外配置：

**整段不输出代码的文件**

`.env*`、密钥证书（`*.pem` / `*.key` / `*.p12` / `id_rsa*` / `*.jks`）、`secrets*` / `credentials*`、日志（`*.log`）、打包产物（`dist/`、`*.min.js`、`*.map`）、锁文件、测试夹具、`.npmrc` / `.netrc`

**值会被替换成 `***REDACTED***` 的行**（保留键名，代码结构仍可读）

| 形态 | 例子 |
|---|---|
| 赋值 | `password = "…"`、`api_key: …`、`credential=…` |
| JSON | `"token": "…"`、`"client_secret": "…"` |
| 已知前缀 | `AKIA…` / `ASIA…`（AWS）、`ghp_…` / `github_pat_…`（GitHub）、`glpat-…`（GitLab）、`sk-…`、`xox…`（Slack）、`eyJ….….…`（JWT） |
| 请求头 | `Authorization: Bearer …` |
| 连接串 | `mysql://…`、`redis://…`、`jdbc:…` |
| **私钥块** | `-----BEGIN … PRIVATE KEY-----` 到 `-----END … -----` 之间的 base64 正文**整段移除**，只留一行标记 |

**量上限**：单文件 25 行、最多 12 个文件带代码、单日 24k 字符。字符上限是严格截断——最后一行装不下就按字符切开，`privacy.code_chars_total` 保证不会超过 `max_patch_chars`，哪怕你把它设成 1。

被处理过的内容会记录在输出的 `privacy` 字段里，报告末尾也会声明：

```
整段跳过：.env、dist/bundle.min.js
密钥遮蔽：src/db.py
字符截断：src/service.py
```

### 最保守的用法

涉密仓库、客户代码、或不确定模型是否在云端时：

```bash
python scripts/collect.py --no-code
```

此时只输出提交摘要和文件路径，**一个代码字符都不带**。日报依然能生成，只是技术复盘的颗粒度会粗一些。

办公模式的对应开关是 `--no-text`，只留文件名和修改时间，不解析文档里的任何内容：

```bash
python scripts/collect_files.py --no-text
```

**办公模式要额外想一层**：文档标题、sheet 名、幻灯片小标题往往会直接暴露项目名、客户名、内部代号。这些内容会随采集结果进入模型上下文。如果文件名本身就敏感（比如「XX 公司收购方案.docx」），连 `--summary` 的输出都不要贴到外部——路径本身已经是信息。

### 你还需要自己注意

- `raw/<日期>.json` 里存的是过滤后的证据，但仍然包含路径和部分代码。**不要整份贴给外部服务**，也不要放进同步盘
- 别因为「已经脱敏了」就放松。这是**模式匹配**，能挡住的是常见凭据写法，挡不住业务逻辑本身、自研格式的密钥、加密后的载荷、把密钥拆开拼接的代码。真正的保密要求，用 `--no-code`
- 报告的每一处结论都不该引用被遮蔽的内容。看见 `***REDACTED***` 就当那一行不存在
- `.gitignore` 已默认排除 `config.json`、`repos.json`、`raw/`、`reports/`、`ledger.jsonl`

---

## 出口校验

脱敏是在**采集时**猜「哪些内容不能出去」，猜不全。出口校验换个方向：在**报告写完之后**检查「有没有出现采集证据里从未有过的长随机串」。两者互补——前者防源头，后者防事故。

```bash
python scripts/guard.py --report reports/2026-11-30.md
```

```
== 出口校验未通过 ==  发现 2 处证据之外的串
  L17    sk-a…45(35 字符)         本地联调时用的测试密钥：〔?〕
  L18    9f86…08(64 字符)         临时口令缓存哈希：〔?〕
  处理方式: 删掉这些内容，或改成描述性文字；确认无害可加进 guard-allow.txt
```

返回码 `0` 通过，`2` 拦截。

**它抓的是这类事故**：模型在总结时把上下文里的测试密钥顺手写进报告；或者某个字段本该是 `***REDACTED***`，却被「补全」成了一个看起来合理的值。这类内容脱敏规则查不出来（它根本不在采集结果里），但出口校验一眼能看出「证据里没有这个东西」。

**判定规则**（都是启发式，可调）

| 情况 | 判定 |
|---|---|
| `AKIA…` / `ghp_…` / `sk-…` / `eyJ…` / `glpat-…` 等已知前缀 | 直接可疑，不看长度 |
| 32 位以上连续十六进制 | 可疑 |
| 24 字符以上、含数字、熵 ≥ 4.4 的标识符 | 可疑 |
| 24 字符以上、含数字、含 `+/=`、熵 ≥ 3.5 | 可疑 |
| 纯英文词、驼峰命名、URL 路径段 | 放行，避免误报 |
| **能在采集证据里找到原串** | 放行（这是唯一可靠的放行依据） |

所以它的强度取决于证据是否完整：证据里有的东西放行，证据里没有的东西一律要你说清楚。误报就往 `guard-allow.txt` 加白名单，别改判定阈值。

```bash
--evidence <file>   指定证据，默认按报告日期去 raw/ 找
--doc               校验任意文档，不比对证据，只查形态
--fix               生成 <报告>.guarded.md，把可疑串替换为 REDACTED
--json              给自动化流程读
```

`--fix` 是兜底，不是默认动作：它会**悄悄擦掉**问题。校验没过时优先删掉那句话，改成描述性文字。

---

## 已知限制

写在这里是为了不让使用者误判它的能力：

| 限制 | 说明 |
|---|---|
| 脱敏是模式匹配 | 覆盖常见凭据写法，不覆盖业务逻辑、自研格式、拼接生成的密钥。**不是保密屏障** |
| 出口校验依赖证据 | 没有 `raw/` 证据时只能查形态，查不出「来源不对」的内容 |
| 出口校验只认字符串 | 用中文转述的业务机密、口头描述的内部信息，它一句都拦不住 |
| 办公模式看不到「改了什么」 | 只有文件名和修改时间，内容信号是结构摘取（标题、sheet 名），不是正文 |
| 办公模式漏掉无文件的工作 | 开会、电话、当面沟通必须自己 `--note` 补记，否则整天可以是空白 |
| 办公模式不认 WPS/金山专有格式 | `.wps`/`.et`/`.dps` 只按扩展名归类，不解析内部结构（本质是 OLE 复合文档，需要额外依赖） |
| diff 只能证明「改了什么」 | 设计动机、业务效果、是否独立完成，代码都证明不了，工具会把这些留成问句给你 |
| 静态分析不执行代码 | 只能给出「该跑什么」，给出不了「跑通了」。判断正确性必须真跑一遍 |
| 影响面是引用关系，不是业务影响 | `git grep` 数的是调用点，不是流量、不是用户、不是营收 |
| 风险标记是待核实项 | 「删了 try/catch」不等于「错误处理变差」，可能只是收敛到上层 |
| 符号提取靠正则 | 支持常见语言的主流派写法，宏、代码生成、DSL 里定义的符号会漏 |
| 未跟踪文件没有 diff | 只能报路径和修改时间，说不出文件内容 |
| 字符截断会切掉上下文 | 触发 `code_truncated_files` 时只看到片段开头，别据此推断完整意图 |
| 作者靠邮箱/姓名匹配 | 配漏了会退化成「全部提交」并告警，需要你补 `author_emails` |
| 只读 git 历史 | 强制推送、rebase 掉的历史找不回来；当天被 squash 的提交只算一条 |

---

## 兼容性

`SKILL.md` + 五个 Python 脚本，不绑定特定框架：

| 文件 | 作用 |
|---|---|
| `scripts/collect.py` | 代码模式采集（git） |
| `scripts/analyze.py` | diff 静态分析（性质 / 影响面 / 风险 / 验证命令） |
| `scripts/collect_files.py` | 办公模式采集（文件活动） |
| `scripts/ledger.py` | 台账读写与聚合 |
| `scripts/guard.py` | 出口校验 |

- 作为 WorkBuddy / Claude Code 等 Agent Skill 使用：SKILL.md 提供流程规则
- 也可以脱离 Agent 单独用：`collect.py --summary`、`analyze.py --summary`、`collect_files.py --summary` 都直接输出可读摘要
- 想换语言重写，只需保持 JSON 输出结构不变

---

## License

MIT
