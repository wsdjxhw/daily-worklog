# daily-worklog

> 下班时，把你今天的 git 提交变成一份能直接交的日报，同时攒成以后写简历、做述职的素材库。

一个零配置的 Agent Skill：读你本地的 git 仓库，生成**日报 / 简历化表述 / 技术复盘 / 踩坑记录**，并把每天的结论沉淀成可累积的成果台账。

- 纯 Python 3.8+ 标准库，无第三方依赖，无网络请求
- 跨平台：Windows / macOS / Linux
- 只读 git，绝不修改你的仓库
- 数据全部留在本地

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
| 未提交的改动 + 未推送的分支 | 下班时还在手上的活，往往最有价值 |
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
| `max_added_lines_per_file` | `60` | 单文件最多取多少新增行 |
| `max_patch_chars` | `150000` | 单日 patch 总量上限 |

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
└── ledger.jsonl     成果台账，一天一条，只追加
```

---

## 产出

每天的报告含六个板块：

| 板块 | 用途 |
|---|---|
| 一、日报 | 今日完成 / 进行中 / 阻塞与需要支持 / 明日计划，直接交 |
| 二、简历化表述 | 动词 + 技术 + 量化，攒够五条就是简历上的一段项目经历 |
| 三、技术栈与实现逻辑 | 今天用了什么、怎么实现的、为什么这么选 |
| 四、踩坑记录 | 问题 / 根因 / 解法 / 标签，面试素材库 |
| 五、能力雷达 | 语言分布、触及模块、跨层情况 |
| 六、证据链 | 每条结论挂 commit 哈希，述职时能当场调出来 |

完整示例见 [`assets/example-report.md`](assets/example-report.md)——那份专门演示了「message 全是废话、靠 diff 反推产出」的场景。

攒一段时间后可以这样用：

| 想做 | 说什么 |
|---|---|
| 周报 | 「用台账生成本周周报」 |
| 述职 | 「整理我这三个月的成长，挑三件最有分量的事」 |
| 改简历 | 「把台账里的表述合并成一段项目经历，按 STAR 组织」 |
| 面试 | 「从踩坑记录里挑根因最透的几条，展开成场景-排查-解决-收获」 |

---

## 隐私

- 全程只调用本地 `git` 命令，**不发任何网络请求**
- 数据写在本地数据目录，不上传
- `raw/` 里会存 diff 的新增行片段。如果你的仓库涉密，注意：
  - 可以调小 `max_added_lines_per_file` 与 `max_patch_chars`
  - 或把 `raw/` 排除在同步盘之外
- 交给云端模型总结时，只传提炼后的结论和函数名，别整段贴公司代码
- 建议把 `config.json`、`repos.json`、`raw/`、`ledger.jsonl` 加进 `.gitignore`（本仓库已默认忽略）

---

## 兼容性

`SKILL.md` + 一个 Python 脚本，不绑定特定框架：

- 作为 WorkBuddy / Claude Code 等 Agent Skill 使用：SKILL.md 提供流程规则
- 也可以脱离 Agent 单独用：`collect.py --summary` 本身就输出可读摘要
- 想换语言重写，只需保持 JSON 输出结构不变

---

## License

MIT
