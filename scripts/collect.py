#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
daily-worklog / collect.py
采集某个工作日的 git 产出证据，输出结构化 JSON。只做确定性采集，不做任何总结。

零配置即可运行：
    python collect.py --init        # 生成配置，自动带上 git 身份
    python collect.py --summary     # 采集今天并打印可读摘要
    python collect.py --discover    # 只看能找到哪些仓库

依赖：Python 3.8+ 与 git，无第三方库。
"""

from __future__ import annotations

import argparse
import collections
import datetime
import json
import os
import subprocess
import sys
import time

VERSION = "0.2.0"

# ---------------------------------------------------------------- 常量

SKIP_DIRS = {
    ".git", ".svn", ".hg", "node_modules", "bower_components", "venv", ".venv",
    "env", ".env", "dist", "build", "out", "__pycache__", ".idea", ".vscode",
    ".next", ".nuxt", "target", "bin", "obj", "vendor", "Pods", ".gradle",
    ".terraform", "coverage", "site-packages",
}

EXT_LANG = {
    ".py": "Python", ".ipynb": "Jupyter", ".js": "JavaScript", ".mjs": "JavaScript",
    ".cjs": "JavaScript", ".ts": "TypeScript", ".tsx": "TypeScript", ".jsx": "JavaScript",
    ".vue": "Vue", ".svelte": "Svelte", ".java": "Java", ".kt": "Kotlin",
    ".go": "Go", ".rs": "Rust", ".c": "C", ".h": "C/C++", ".cc": "C++",
    ".cpp": "C++", ".hpp": "C++", ".cs": "C#", ".php": "PHP", ".rb": "Ruby",
    ".swift": "Swift", ".m": "Objective-C", ".scala": "Scala", ".dart": "Dart",
    ".lua": "Lua", ".r": "R", ".sql": "SQL", ".sh": "Shell", ".ps1": "PowerShell",
    ".bat": "Batch", ".html": "HTML", ".css": "CSS", ".scss": "SCSS", ".less": "Less",
    ".md": "Markdown", ".yml": "YAML", ".yaml": "YAML", ".toml": "TOML",
    ".json": "JSON", ".xml": "XML", ".proto": "Protobuf", ".graphql": "GraphQL",
}

MANIFEST_HINTS = {
    "package.json": "Node.js", "pnpm-lock.yaml": "pnpm", "yarn.lock": "Yarn",
    "requirements.txt": "pip", "pyproject.toml": "Python 工程", "poetry.lock": "Poetry",
    "Pipfile": "Pipenv", "go.mod": "Go Modules", "pom.xml": "Maven",
    "build.gradle": "Gradle", "build.gradle.kts": "Gradle", "Cargo.toml": "Cargo",
    "composer.json": "Composer", "Gemfile": "Bundler", "Dockerfile": "Docker",
    "docker-compose.yml": "Docker Compose", "Makefile": "Make",
    ".gitlab-ci.yml": "GitLab CI", "Jenkinsfile": "Jenkins",
    "tsconfig.json": "TypeScript 工程", "vite.config.ts": "Vite",
    "vite.config.js": "Vite", "next.config.js": "Next.js",
    "tailwind.config.js": "Tailwind CSS", "webpack.config.js": "Webpack",
    "manage.py": "Django", "application.properties": "Spring Boot",
    "application.yml": "Spring Boot",
}

# 这些扩展名属于配置/文档，不计入「语言」统计，避免 package.json 被算成 JSON 语言
NON_LANG_EXT = {".json", ".yml", ".yaml", ".toml", ".xml", ".md"}

FRAMEWORK_KEYS = {
    "react": "React", "vue": "Vue", "next": "Next.js", "nuxt": "Nuxt",
    "express": "Express", "koa": "Koa", "nestjs": "NestJS", "@nestjs/core": "NestJS",
    "fastapi": "FastAPI", "flask": "Flask", "django": "Django", "tornado": "Tornado",
    "spring-boot": "Spring Boot", "spring-cloud": "Spring Cloud", "mybatis": "MyBatis",
    "axios": "Axios", "redux": "Redux", "pinia": "Pinia", "element-plus": "Element Plus",
    "antd": "Ant Design", "tailwindcss": "Tailwind CSS", "echarts": "ECharts",
    "pandas": "pandas", "numpy": "NumPy", "torch": "PyTorch", "tensorflow": "TensorFlow",
    "sqlalchemy": "SQLAlchemy", "redis": "Redis", "celery": "Celery",
    "pymysql": "MySQL", "psycopg2": "PostgreSQL", "mongoengine": "MongoDB",
    "junit": "JUnit", "pytest": "pytest", "gin-gonic": "Gin",
}

DEFAULT_CONFIG = {
    "author_emails": [],
    "author_names": [],
    "repos": [],
    "roots": [],
    "max_depth": 3,
    "scan_budget_seconds": 8,
    "day_start_hour": 4,
    "max_added_lines_per_file": 60,
    "max_commits_detail": 40,
    "max_patch_chars": 150000,
}


# ---------------------------------------------------------------- 路径

def resolve_data_dir(explicit=None):
    """数据目录优先级: --data-dir > $DAILY_WORKLOG_HOME > 平台目录"""
    if explicit:
        return os.path.abspath(os.path.expanduser(explicit))
    env = os.environ.get("DAILY_WORKLOG_HOME")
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


def default_roots():
    """各平台最常见的代码克隆位置，按命中概率排序"""
    home = os.path.expanduser("~")
    names = {
        "win32": ["IdeaProjects", "PycharmProjects", "WebstormProjects", "source/repos",
                  "Projects", "code", "dev", "workspace", "git", "Documents", "Desktop"],
        "darwin": ["Developer", "Projects", "code", "dev", "workspace", "src",
                   "Documents", "Desktop"],
    }.get(sys.platform, ["projects", "code", "dev", "workspace", "src", "repos",
                         "git", "Documents"])
    roots = [os.path.join(home, n) for n in names]
    roots.append(os.getcwd())
    return [r for r in roots if os.path.isdir(r)]


def load_config(data_dir):
    path = os.path.join(data_dir, "config.json")
    cfg = dict(DEFAULT_CONFIG)
    if os.path.isfile(path):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                cfg.update(json.load(fh))
        except (OSError, ValueError) as exc:
            print("[warn] 配置读取失败，使用默认值: %s" % exc, file=sys.stderr)
    return cfg


def save_config(data_dir, cfg):
    os.makedirs(data_dir, exist_ok=True)
    path = os.path.join(data_dir, "config.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, ensure_ascii=False, indent=2)
    return path


# ---------------------------------------------------------------- git

def run_git(repo, args, timeout=120):
    kwargs = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run(
            ["git"] + args, cwd=repo, capture_output=True, timeout=timeout,
            encoding="utf-8", errors="replace", **kwargs
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, str(exc)
    if proc.returncode != 0:
        return None, (proc.stderr or proc.stdout or "").strip()
    return proc.stdout, None


def is_repo(path):
    git_path = os.path.join(path, ".git")
    return os.path.isdir(git_path) or os.path.isfile(git_path)


def detect_git_identity():
    """从全局 git 配置读身份，读不到就返回空（不猜）"""
    info = {"emails": [], "names": []}
    out, _ = run_git(os.getcwd(), ["config", "--global", "--get", "user.email"])
    if out and out.strip():
        info["emails"].append(out.strip())
    out, _ = run_git(os.getcwd(), ["config", "--global", "--get", "user.name"])
    if out and out.strip():
        info["names"].append(out.strip())
    return info


# ---------------------------------------------------------------- 发现

def discover(roots, max_depth=3, budget=8.0):
    """广度优先找 git 仓库。有深度上限和总耗时预算，绝不扫全盘。"""
    started = time.monotonic()
    found, seen = [], set()
    queue = collections.deque((os.path.abspath(r), 0) for r in roots if os.path.isdir(r))
    timed_out = False

    while queue:
        if time.monotonic() - started > budget:
            timed_out = True
            break
        root, depth = queue.popleft()
        real = os.path.realpath(root)
        if real in seen:
            continue
        seen.add(real)
        try:
            entries = os.listdir(root)
        except OSError:
            continue
        if ".git" in entries:
            found.append(root)
            continue
        if depth >= max_depth:
            continue
        for name in entries:
            if name in SKIP_DIRS or name.startswith("."):
                continue
            child = os.path.join(root, name)
            try:
                if os.path.isdir(child) and not os.path.islink(child):
                    queue.append((child, depth + 1))
            except OSError:
                continue
    return found, timed_out, round(time.monotonic() - started, 2)


def load_registry(data_dir):
    path = os.path.join(data_dir, "repos.json")
    if not os.path.isfile(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return [r["path"] for r in data.get("repos", []) if os.path.isdir(r.get("path", ""))]
    except (OSError, ValueError):
        return []


def save_registry(data_dir, repos, source="scan"):
    os.makedirs(data_dir, exist_ok=True)
    path = os.path.join(data_dir, "repos.json")
    existing = {}
    if os.path.isfile(path):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                for r in json.load(fh).get("repos", []):
                    existing[r.get("path")] = r
        except (OSError, ValueError):
            pass
    stamp = datetime.datetime.now().isoformat(timespec="seconds")
    for p in repos:
        if not p:
            continue
        existing.setdefault(p, {"path": p, "first_seen": stamp})
        existing[p]["last_seen"] = stamp
        existing[p]["source"] = source
    payload = {"version": VERSION, "updated_at": stamp,
               "repos": sorted(existing.values(), key=lambda x: x["path"])}
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
    return path


def resolve_repos(cfg, data_dir, explicit, force_rescan, notes):
    """仓库来源优先级: 显式 > 配置 > 注册表 > 扫描"""
    if explicit:
        notes.append("仓库来源: 命令行 --repo")
        return [os.path.abspath(os.path.expanduser(p)) for p in explicit], "explicit"

    if cfg.get("repos"):
        notes.append("仓库来源: config.json 的 repos")
        return [os.path.abspath(os.path.expanduser(p)) for p in cfg["repos"]], "config"

    cached = [] if force_rescan else load_registry(data_dir)
    if cached:
        notes.append("仓库来源: 注册表缓存 (%d 个)，跳过扫描" % len(cached))
        return cached, "registry"

    roots = [os.path.expanduser(os.path.abspath(r)) for r in (cfg.get("roots") or [])]
    roots = roots or default_roots()
    found, timed_out, cost = discover(
        roots,
        max_depth=int(cfg.get("max_depth", 3)),
        budget=float(cfg.get("scan_budget_seconds", 8)),
    )
    notes.append("仓库来源: 扫描 %d 个候选目录，耗时 %ss，找到 %d 个仓库"
                 % (len(roots), cost, len(found)))
    if timed_out:
        notes.append("扫描达到 %ss 预算被截断，可能漏掉部分仓库；可调大 scan_budget_seconds"
                     % cfg.get("scan_budget_seconds", 8))
    if found:
        save_registry(data_dir, found, "scan")
    return found, "scan"


# ---------------------------------------------------------------- 解析

def parse_numstat(text):
    stats = {}
    for line in (text or "").splitlines():
        parts = line.split("\t")
        if len(parts) != 3:
            continue
        add, dele, path = parts
        if "=>" in path:
            path = path.split("=>")[-1].strip().strip("{}").strip()
        try:
            stats[path] = (int(add) if add != "-" else 0, int(dele) if dele != "-" else 0)
        except ValueError:
            stats[path] = (0, 0)
    return stats


def parse_name_status(text):
    mapping = {}
    labels = {"A": "新增", "M": "修改", "D": "删除", "R": "重命名", "C": "复制", "T": "类型变更"}
    for line in (text or "").splitlines():
        parts = line.split("\t")
        if len(parts) < 2:
            continue
        mapping[parts[-1].strip()] = labels.get(parts[0].strip()[:1], parts[0].strip())
    return mapping


def parse_added_lines(patch):
    """从 unified diff 提取每个文件的新增行（真实语义来源）"""
    result, current = collections.OrderedDict(), None
    for line in (patch or "").splitlines():
        if line.startswith("diff --git "):
            current = None
            continue
        if line.startswith("+++ "):
            target = line[4:].strip()
            if target == "/dev/null":
                current = None
                continue
            current = target[2:] if target.startswith("b/") else target
            result.setdefault(current, [])
            continue
        if line.startswith("--- ") or line.startswith("@@"):
            continue
        if current and line.startswith("+") and not line.startswith("+++"):
            body = line[1:].rstrip()
            if body.strip():
                result[current].append(body)
    return result


def detect_manifests(repo):
    hints = []
    for name, label in MANIFEST_HINTS.items():
        if os.path.exists(os.path.join(repo, name)) and label not in hints:
            hints.append(label)
    for manifest in ("package.json", "requirements.txt", "pyproject.toml",
                     "go.mod", "pom.xml", "Cargo.toml", "Gemfile"):
        path = os.path.join(repo, manifest)
        if not os.path.isfile(path):
            continue
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                content = fh.read(20000).lower()
        except OSError:
            continue
        for key, label in FRAMEWORK_KEYS.items():
            if key in content and label not in hints:
                hints.append(label)
    return hints


# ---------------------------------------------------------------- 采集

def window_of(date_str, start_hour):
    if date_str in ("today", "", None):
        day = datetime.date.today()
    elif date_str == "yesterday":
        day = datetime.date.today() - datetime.timedelta(days=1)
    else:
        day = datetime.date.fromisoformat(date_str)
    start = datetime.datetime.combine(day, datetime.time(hour=int(start_hour)))
    return day, start, start + datetime.timedelta(days=1)


def fmt(dt):
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def build_matcher(cfg):
    emails = {str(e).strip().lower() for e in (cfg.get("author_emails") or []) if str(e).strip()}
    names = {str(n).strip() for n in (cfg.get("author_names") or []) if str(n).strip()}
    if not emails and not names:
        return None

    def match(commit):
        return commit["email"].lower() in emails or commit["author"] in names
    return match


def collect_repo(repo, cfg, since, until, matcher):
    info = {
        "path": repo, "name": os.path.basename(repo.rstrip("\\/")) or repo,
        "branch": None, "commits": [], "uncommitted": {"files": [], "diff_stat": ""},
        "unpushed": [], "authors_seen_today": [], "manifest_hints": [], "error": None,
    }
    if not is_repo(repo):
        info["error"] = "不是 git 仓库"
        return info

    branch, _ = run_git(repo, ["rev-parse", "--abbrev-ref", "HEAD"])
    info["branch"] = (branch or "").strip() or "HEAD 游离"
    info["manifest_hints"] = detect_manifests(repo)

    raw, err = run_git(repo, [
        "log", "--all", "--date=iso-strict",
        "--pretty=format:%H%x1f%h%x1f%ad%x1f%an%x1f%ae%x1f%s%x1f%b%x1e",
        "--since=" + fmt(since), "--until=" + fmt(until),
    ])
    if raw is None:
        info["error"] = err or "git log 失败"
        return info

    parsed = []
    for chunk in raw.split("\x1e"):
        chunk = chunk.strip("\x00\n\r ")
        if not chunk:
            continue
        f = chunk.split("\x1f")
        if len(f) < 6:
            continue
        parsed.append({
            "hash": f[0].strip(), "short": f[1].strip(), "time": f[2].strip(),
            "author": f[3].strip(), "email": f[4].strip(), "subject": f[5].strip(),
            "body": f[6].strip() if len(f) > 6 else "",
        })

    if matcher is None:
        matched = parsed
    else:
        matched = [c for c in parsed if matcher(c)]

    if not matched and parsed:
        info["authors_seen_today"] = sorted({"%s <%s>" % (c["author"], c["email"]) for c in parsed})
        matched = parsed  # 宁可多不少，靠上层提示用户修正配置

    patch_budget = int(cfg.get("max_patch_chars", 150000))
    max_lines = int(cfg.get("max_added_lines_per_file", 60))
    max_detail = int(cfg.get("max_commits_detail", 40))

    for c in matched[:max_detail]:
        stats = parse_numstat(run_git(repo, ["show", "--numstat", "--format=",
                                             "--no-renames", c["hash"]])[0])
        statuses = parse_name_status(run_git(repo, ["show", "--name-status", "--format=",
                                                    "--no-renames", c["hash"]])[0])
        patch = ""
        if patch_budget > 0:
            patch, _ = run_git(repo, ["show", "--format=", "-U0", "--no-renames", c["hash"]])
            patch = patch or ""
        added = parse_added_lines(patch)

        changes = []
        for path in sorted(set(stats) | set(statuses)):
            ins, dele = stats.get(path, (0, 0))
            lines = added.get(path, [])[:max_lines]
            patch_budget -= sum(len(x) for x in lines)
            changes.append({"path": path, "status": statuses.get(path, "修改"),
                            "insertions": ins, "deletions": dele, "added_lines": lines})

        c["stats"] = {
            "files": len(changes),
            "insertions": sum(s[0] for s in stats.values()),
            "deletions": sum(s[1] for s in stats.values()),
            "new_files": [x["path"] for x in changes if x["status"] == "新增"],
        }
        c["changes"] = changes
        info["commits"].append(c)

    if info["commits"]:
        info["first_commit_at"] = info["commits"][-1]["time"]
        info["last_commit_at"] = info["commits"][0]["time"]
    elif not parsed:
        seen, _ = run_git(repo, ["log", "--all", "--pretty=format:%an <%ae>",
                                 "--since=" + fmt(since), "--until=" + fmt(until)])
        if seen:
            info["authors_seen_today"] = sorted({x.strip() for x in seen.splitlines() if x.strip()})

    status, _ = run_git(repo, ["status", "--porcelain=v1", "-uall"])
    if status:
        for line in status.splitlines():
            if len(line) > 3:
                info["uncommitted"]["files"].append(
                    {"code": line[:2].strip(), "path": line[3:].strip().strip('"')})
        info["uncommitted"]["files"] = info["uncommitted"]["files"][:80]
    parts = []
    for args in (["diff", "--stat"], ["diff", "--cached", "--stat"]):
        out, _ = run_git(repo, args)
        if out and out.strip():
            parts.append(out.strip())
    info["uncommitted"]["diff_stat"] = "\n".join(parts)[:4000]

    unpushed, _ = run_git(repo, ["log", "--branches", "--not", "--remotes",
                                 "--pretty=format:%h %s"])
    if unpushed:
        info["unpushed"] = [x.strip() for x in unpushed.splitlines() if x.strip()][:20]
    return info


# ---------------------------------------------------------------- 聚合

def aggregate(infos, cfg):
    langs, mods, exts = collections.Counter(), collections.Counter(), collections.Counter()
    frameworks = []
    totals = collections.Counter()

    for info in infos:
        for hint in info.get("manifest_hints", []):
            if hint not in frameworks:
                frameworks.append(hint)
        for c in info.get("commits", []):
            st = c.get("stats", {})
            totals["commits"] += 1
            totals["insertions"] += st.get("insertions", 0)
            totals["deletions"] += st.get("deletions", 0)
            totals["files"] += st.get("files", 0)
            totals["new_files"] += len(st.get("new_files", []))
            for ch in c.get("changes", []):
                path = ch["path"]
                ext = os.path.splitext(path)[1].lower()
                if ext in EXT_LANG:
                    exts[ext] += 1
                    if ext not in NON_LANG_EXT:
                        langs[EXT_LANG[ext]] += 1
                if "/" in path:
                    mods[path.split("/")[0]] += 1
    totals["repos_touched"] = len([i for i in infos if i.get("commits")])
    return {
        "totals": dict(totals),
        "tech_stack": {"languages": langs.most_common(10),
                       "frameworks": frameworks,
                       "extensions": exts.most_common(10)},
        "modules": mods.most_common(12),
    }


def render_summary(payload):
    t = payload["totals"]
    lines = ["== %s 产出速览 ==" % payload["date"],
             "提交 %d 次 | 文件 %d 个（新增 %d）| +%d / -%d | 触及 %d 个仓库"
             % (t.get("commits", 0), t.get("files", 0), t.get("new_files", 0),
                t.get("insertions", 0), t.get("deletions", 0), t.get("repos_touched", 0))]
    stack = payload["tech_stack"]
    if stack["languages"]:
        lines.append("语言: " + "、".join("%s(%d)" % (k, v) for k, v in stack["languages"]))
    if stack["frameworks"]:
        lines.append("框架: " + "、".join(stack["frameworks"]))
    if payload["modules"]:
        lines.append("模块: " + "、".join("%s(%d)" % (k, v) for k, v in payload["modules"][:6]))
    for repo in payload["repos"]:
        lines.append("")
        lines.append("[%s] 分支 %s" % (repo["name"], repo["branch"]))
        for c in repo["commits"]:
            st = c["stats"]
            lines.append("  %s  %s  (+%d/-%d, %d 文件)"
                         % (c["short"], c["subject"], st["insertions"],
                            st["deletions"], st["files"]))
        if repo["uncommitted"]["files"]:
            lines.append("  未提交: " + ", ".join(x["path"] for x in repo["uncommitted"]["files"][:5]))
        if repo["unpushed"]:
            lines.append("  未推送: %d 个提交" % len(repo["unpushed"]))
    if payload["warnings"]:
        lines.append("")
        for w in payload["warnings"]:
            lines.append("[!] " + w)
    return "\n".join(lines)


# ---------------------------------------------------------------- 主流程

def main():
    ap = argparse.ArgumentParser(description="采集某工作日的 git 产出证据")
    ap.add_argument("--date", default="today", help="today / yesterday / 2026-11-30")
    ap.add_argument("--init", action="store_true", help="生成配置并自动填入 git 身份")
    ap.add_argument("--force", action="store_true", help="配合 --init 覆盖已有配置")
    ap.add_argument("--discover", action="store_true", help="只列出发现的仓库")
    ap.add_argument("--rescan", action="store_true", help="忽略注册表重新扫描")
    ap.add_argument("--save", action="store_true", help="把原始证据写入 raw/")
    ap.add_argument("--summary", action="store_true", help="打印可读摘要而非 JSON")
    ap.add_argument("--repo", action="append", help="指定仓库，可重复")
    ap.add_argument("--data-dir", help="数据目录，默认取平台标准位置")
    ap.add_argument("--version", action="version", version=VERSION)
    args = ap.parse_args()

    data_dir = resolve_data_dir(args.data_dir)
    cfg = load_config(data_dir)
    notes, warnings = [], []

    if args.init:
        config_path = os.path.join(data_dir, "config.json")
        if os.path.isfile(config_path) and not args.force:
            print("配置已存在: %s\n如需覆盖请加 --force" % config_path)
            return
        identity = detect_git_identity()
        fresh = dict(DEFAULT_CONFIG)
        fresh["author_emails"] = identity["emails"]
        fresh["author_names"] = identity["names"]
        fresh["_说明"] = "author_* 已从 git config 自动填入；公司邮箱请补进 author_emails"
        fresh["_roots_说明"] = "留空则自动使用各平台常见代码目录，也可写死自己的路径"
        path = save_config(data_dir, fresh)
        print("配置已写入: %s" % path)
        if identity["emails"]:
            print("已识别 git 身份: %s <%s>" % (", ".join(identity["names"]), identity["emails"][0]))
        else:
            print("[!] 未读到全局 git 身份，请手动填写 author_emails")
        return

    if args.discover:
        roots = [os.path.expanduser(r) for r in (cfg.get("roots") or default_roots())]
        found, timed_out, cost = discover(
            roots, int(cfg.get("max_depth", 3)), float(cfg.get("scan_budget_seconds", 8)))
        print(json.dumps({"roots": roots, "repos": found, "cost_seconds": cost,
                          "truncated": timed_out}, ensure_ascii=False, indent=2))
        return

    day, since, until = window_of(args.date, cfg.get("day_start_hour", 4))
    repos, source = resolve_repos(cfg, data_dir, args.repo, args.rescan, notes)

    if not repos:
        warnings.append("没有找到任何 git 仓库。用 --discover 看看能扫到哪些目录，"
                        "或把路径写进 config.json 的 roots / repos")

    matcher = build_matcher(cfg)
    if matcher is None:
        warnings.append("未配置 author_emails / author_names，将汇总当天所有作者的提交")

    infos = [collect_repo(p, cfg, since, until, matcher) for p in repos]
    for info in infos:
        if info["error"] and info["error"] != "不是 git 仓库":
            warnings.append("%s: %s" % (info["name"], info["error"]))
        if info["authors_seen_today"] and any(c["author"] for c in info["commits"]):
            warnings.append(
                "%s 的作者没匹配上你的配置，实际提交者: %s。请把对应姓名/邮箱加进 config.json"
                % (info["name"], ", ".join(info["authors_seen_today"][:5])))

    agg = aggregate(infos, cfg)
    payload = {
        "version": VERSION,
        "date": day.isoformat(),
        "generated_at": datetime.datetime.now().isoformat(timespec="seconds"),
        "window": {"since": fmt(since), "until": fmt(until)},
        "repo_source": source,
        "data_dir": data_dir,
        "repos": [i for i in infos if i["commits"] or i["uncommitted"]["files"]],
        "repos_checked": [i["path"] for i in infos],
        "totals": agg["totals"],
        "tech_stack": agg["tech_stack"],
        "modules": agg["modules"],
        "notes": notes,
        "warnings": warnings,
    }

    if args.save:
        raw_dir = os.path.join(data_dir, "raw")
        os.makedirs(raw_dir, exist_ok=True)
        out_path = os.path.join(raw_dir, "%s.json" % day.isoformat())
        with open(out_path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
        payload["saved_to"] = out_path

    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except AttributeError:
        pass
    if args.summary:
        print(render_summary(payload))
        if payload.get("saved_to"):
            print("\n原始证据: %s" % payload["saved_to"])
    else:
        print(json.dumps(payload, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
