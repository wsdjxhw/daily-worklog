# daily-worklog

> 完成一天的任务后，把你今天的 git 提交整理成一份**日报草稿**，同时攒成以后写简历、做述职的素材库。
>
> 它生成的是草稿——代码能证明的部分写实，需要你判断的部分留成问句，不替你下结论。

一个零配置的 Agent Skill：读你本地的 git 仓库，起草**日报 / 简历候选素材 / 技术复盘 / 踩坑记录**，并把每天的结论沉淀成可累积的成果台账。

- 纯 Python 3.8+ 标准库，无第三方依赖，无网络请求
- 跨平台：Windows / macOS / Linux
- 只读 git，绝不修改你的仓库
- 采集默认脱敏，数据留在本地

---

## 它不会做什么

这一节比功能列表重要，因为它决定了产出的可信度。

- **不会替你判断设计动机**。`audit(o)` 为什么放在 `validate` 之后，diff 看不出来，所以它只会问「这个位置是有意为之吗」。
- **不会编造业务效果**。「提升可维护性」「使链路可追溯」这类话需要证据，没有证据就不写。
- **不会判断是不是你独立完成的**。是否主导、是否独立，只有你自己知道。
- **不会把工作区未提交的改动当成「今天的产出」**。那是采集时刻的快照，可能是三天前遗留的，工具会标出文件修改时间让你确认。
- **不会用代码行数评价你的能力**。行数只反映改动规模，不能衡量贡献。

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
```

看到「提交 N 次 | 文件 M 个」就通了。然后在对话里说「总结今天」，Agent 会按 `SKILL.md` 的规则写出完整报告。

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
├── repos.json       仓库注册表（自动维护）
├── raw/             每天原始证据 JSON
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
| 二、进行中 | 工作区快照 + 文件修改时间 | 需你确认是否算今天 |
| 三、阻塞与需要支持 | 只写你的原话，没有就提问 | 需你补充 |
| 四、明日计划 | 同上，不代填 | 需你补充 |
| 五、待确认清单 | 指向具体 commit 的问句 | 把判断权交回给你 |
| 六、简历候选素材 | 事实基础 + 明确标出「不能用」的表述 | 待本人核实 |
| 七、技术复盘 | 只描述代码结构，不推测动机 | 证据充分时才写 |
| 八、踩坑记录 | 有证据才写，没有就整节省略 | 不编造 |
| 九、当日统计 | 提交数、代码量、语言分布 | **辅助信息，不代表贡献** |
| 十、证据链 | commit ↔ 结论对照表 | 述职时可当场调出来 |

完整示例见 [`assets/example-report.md`](assets/example-report.md)——那份专门演示「message 全是废话、靠 diff 反推产出」，以及哪些话因为证据不足被划掉。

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
| diff 只能证明「改了什么」 | 设计动机、业务效果、是否独立完成，代码都证明不了，工具会把这些留成问句给你 |
| 未跟踪文件没有 diff | 只能报路径和修改时间，说不出文件内容 |
| 字符截断会切掉上下文 | 触发 `code_truncated_files` 时只看到片段开头，别据此推断完整意图 |
| 作者靠邮箱/姓名匹配 | 配漏了会退化成「全部提交」并告警，需要你补 `author_emails` |
| 只读 git 历史 | 强制推送、rebase 掉的历史找不回来；当天被 squash 的提交只算一条 |

---

## 兼容性

`SKILL.md` + 一个 Python 脚本，不绑定特定框架：

- 作为 WorkBuddy / Claude Code 等 Agent Skill 使用：SKILL.md 提供流程规则
- 也可以脱离 Agent 单独用：`collect.py --summary` 本身就输出可读摘要
- 想换语言重写，只需保持 JSON 输出结构不变

---

## License

MIT
