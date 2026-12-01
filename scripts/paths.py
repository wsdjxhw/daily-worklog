#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""产物目录与文件命名的解析规则（所有脚本共用这一份，避免各算各的）。

两处目录，职责分开：

  配置目录   ~/.workbuddy/daily-worklog     config.json、repos.json（全局共享，换项目不用重配）
  产物目录   <仓库父目录>/worklog           与仓库同级，不写进仓库内部（跟着项目走）

目录形状：一天一个日期文件夹，文件名中文可读。

  worklog/
  ├── 2026-12-01/
  │   ├── 工作日报.md
  │   ├── 代码review.md
  │   ├── 采集证据.json
  │   ├── 办公证据.json
  │   └── 补记.txt
  ├── 台账.jsonl
  ├── 出口白名单.txt
  └── 说明.md

产物目录优先级：

  1. --data-dir 显式指定
  2. $DAILY_WORKLOG_HOME
  3. config.json 里的 data_dir（用户自己钉死一个位置）
  4. 当前仓库同级：<仓库父目录>/worklog
  5. config.json 里的 last_data_dir（上次采集用的位置，给不在仓库里跑的脚本兜底）
  6. 配置目录（没仓库、也没历史时的退路）

为什么第 4 优先于第 5：在仓库里跑就跟着这个仓库走，换项目只要 cd 过去，
不用改配置；不在仓库里跑（比如在笔记目录里补日报）才沿用上次的位置。
"""

import json
import os
import subprocess
import sys

CONFIG_NAME = "config.json"

# 产物名字：中文可读，改这里就全局生效
DIR_NAME = "worklog"
NAME_REPORT = "工作日报.md"
NAME_REVIEW = "代码review.md"
NAME_EVIDENCE = {"code": "采集证据.json", "office": "办公证据.json"}
NAME_NOTES = "补记.txt"
NAME_LEDGER = "台账.jsonl"
NAME_ALLOW = "出口白名单.txt"
NAME_READ_ME = "说明.md"

# 旧版布局（reports/、raw/），只在迁移与兼容读取时用到
LEGACY_REPORTS = "reports"
LEGACY_RAW = "raw"


# ---------------------------------------------------------------- 配置目录

def settings_dir():
    """全局配置目录：所有项目共用一份 config.json。"""
    env = os.environ.get("DAILY_WORKLOG_CONFIG_HOME")
    if env:
        return os.path.abspath(os.path.expanduser(env))
    home = os.path.expanduser("~")
    workbuddy = os.path.join(home, ".workbuddy")
    if os.path.isdir(workbuddy):
        return os.path.join(workbuddy, "daily-worklog")
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or os.path.join(home, "AppData", "Roaming")
    elif sys.platform == "darwin":
        base = os.path.join(home, "Library", "Application Support")
    else:
        base = os.environ.get("XDG_DATA_HOME") or os.path.join(home, ".local", "share")
    return os.path.join(base, "daily-worklog")


def config_path():
    return os.path.join(settings_dir(), CONFIG_NAME)


def read_settings():
    path = config_path()
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def write_settings(cfg):
    path = config_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, path)
    return path


def remember_data_dir(path):
    """记下这次用的产物目录，给下次在非仓库目录里跑的脚本兜底。"""
    try:
        cfg = read_settings()
        if cfg.get("last_data_dir") != path:
            cfg["last_data_dir"] = path
            write_settings(cfg)
    except OSError:
        pass


# ---------------------------------------------------------------- 仓库检测

def git_root(path=None):
    """返回 path（默认 cwd）所在的仓库根目录，不在仓库里返回 None。"""
    start = os.path.abspath(path or os.getcwd())
    if not os.path.isdir(start):
        start = os.path.dirname(start)
    try:
        out = subprocess.run(
            ["git", "-C", start, "rev-parse", "--show-toplevel"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    try:
        root = out.stdout.decode("utf-8", "replace").strip()
    except AttributeError:
        root = (out.stdout or "").strip()
    return os.path.abspath(root) if root else None


def repo_worklog_dir(repo_path):
    """<仓库父目录>/worklog：和仓库同级，不写进仓库内部。

    故意不带项目名——同一父目录下的多个仓库共用一份台账，周报才能跨项目统计；
    台账每条记录里有 repo 字段，来源分得清。
    """
    repo_path = os.path.abspath(repo_path.rstrip("\\/"))
    parent = os.path.dirname(repo_path)
    return os.path.join(parent, DIR_NAME)


# ---------------------------------------------------------------- 产物目录

def default_data_dir(repo=None):
    """第 4~6 优先级：仓库同级 → 上次使用 → 配置目录。"""
    repo = repo or git_root()
    if repo:
        return repo_worklog_dir(repo)
    last = read_settings().get("last_data_dir")
    if last:
        return os.path.abspath(os.path.expanduser(last))
    return settings_dir()


def resolve_data_dir(explicit=None, repo=None):
    """完整优先级解析，见模块文档。"""
    if explicit:
        return os.path.abspath(os.path.expanduser(explicit))
    env = os.environ.get("DAILY_WORKLOG_HOME")
    if env:
        return os.path.abspath(os.path.expanduser(env))
    pinned = read_settings().get("data_dir")
    if pinned:
        return os.path.abspath(os.path.expanduser(pinned))
    return default_data_dir(repo)


def describe(explicit=None, repo=None):
    """给摘要用：说明这次的产物目录是怎么定下来的。"""
    if explicit:
        return resolve_data_dir(explicit, repo), "--data-dir"
    if os.environ.get("DAILY_WORKLOG_HOME"):
        return resolve_data_dir(None, repo), "$DAILY_WORKLOG_HOME"
    if read_settings().get("data_dir"):
        return resolve_data_dir(None, repo), "config.data_dir"
    repo = repo or git_root()
    if repo:
        return resolve_data_dir(None, repo), "仓库同级（%s 的上级目录）" % os.path.basename(repo)
    if read_settings().get("last_data_dir"):
        return resolve_data_dir(None, repo), "last_data_dir"
    return resolve_data_dir(None, repo), "配置目录（未发现仓库）"


# ---------------------------------------------------------------- 一天的位置

README_TEXT = """# 工作日志

这个目录是 daily-worklog 技能的产物目录，和项目仓库**同级**存在，不写进仓库内部。

## 结构

```
worklog/
├── 2026-12-01/            一天一个文件夹，日期就是文件夹名
│   ├── 工作日报.md         给组长/周报/述职看的：今天推进到哪
│   ├── 代码review.md       给自己看的：代码有没有问题
│   ├── 采集证据.json       当天的原始证据（已脱敏），报告里的每句话都能回指到这里
│   ├── 办公证据.json       办公模式（非代码）的证据
│   └── 补记.txt            你随手写的补充说明
├── 台账.jsonl             成果台账，一天一条，按日期覆盖
├── 出口白名单.txt          校验白名单（可选，一行一个允许出现的串）
└── 说明.md                本文件
```

## 想换个位置

在 `~/.workbuddy/daily-worklog/config.json` 里写 `"data_dir": "D:/worklogs"` 就钉死了；
临时换一次用 `--data-dir`。
"""


def ensure_readme(data_dir):
    """首次创建产物目录时放一份说明，免得几个月后忘了这是什么。"""
    path = os.path.join(data_dir, NAME_READ_ME)
    if os.path.isfile(path):
        return path
    try:
        os.makedirs(data_dir, exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(README_TEXT)
    except OSError:
        return None
    return path


def day_dir(data_dir, day):
    """<产物目录>/2026-12-01 —— 一天一个文件夹，文件名不用再带日期以外的东西。"""
    return os.path.join(data_dir, day)


def report_path(data_dir, day):
    return os.path.join(day_dir(data_dir, day), NAME_REPORT)


def review_path(data_dir, day):
    return os.path.join(day_dir(data_dir, day), NAME_REVIEW)


def evidence_path(data_dir, day, mode="code"):
    return os.path.join(day_dir(data_dir, day), NAME_EVIDENCE.get(mode, NAME_EVIDENCE["code"]))


def notes_path(data_dir, day):
    return os.path.join(day_dir(data_dir, day), NAME_NOTES)


def ledger_path(data_dir):
    return os.path.join(data_dir, NAME_LEDGER)


def allow_path(data_dir):
    return os.path.join(data_dir, NAME_ALLOW)


def find_evidence(report, data_dir=None, day=None):
    """按报告路径找它对应的证据：同一天文件夹里的采集证据/办公证据。

    报告放在 `<产物目录>/2026-12-01/工作日报.md` 时，日期直接从父目录名取，
    不用解析文件名；返回第一个存在的证据文件，找不到返回 None。
    """
    day = day or day_of(report)
    base = data_dir or (os.path.dirname(os.path.dirname(os.path.abspath(report)))
                        if os.path.basename(os.path.dirname(os.path.abspath(report))) == day
                        else None)
    if not base or not day:
        return None
    for mode in ("code", "office"):
        path = evidence_path(base, day, mode)
        if os.path.isfile(path):
            return path
    return None


def day_of(report):
    """从报告路径推断日期：优先用父目录名（2026-12-01），否则从文件名前 10 位取。"""
    path = os.path.abspath(report)
    parent = os.path.basename(os.path.dirname(path))
    if _looks_like_day(parent):
        return parent
    stem = os.path.basename(path)[:10]
    return stem if _looks_like_day(stem) else None


def _looks_like_day(text):
    if len(text) != 10 or text[4] != "-" or text[7] != "-":
        return False
    return text[:4].isdigit() and text[5:7].isdigit() and text[8:10].isdigit()
