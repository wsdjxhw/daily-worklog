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

import paths

VERSION = "0.2.1"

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

# ---------------------------------------------------------------- 脱敏
# 采集结果会被交给模型生成日报。默认只保留经过筛选的少量代码片段，
# 并且命中下列规则的文件/内容一律不进入输出，从源头降低泄漏面。

import re  # noqa: E402  (放在此处便于与脱敏规则就近阅读)

SENSITIVE_PATH_RES = [
    re.compile(p, re.IGNORECASE) for p in (
        r"(^|/)\.env(\..*)?$",                       # .env / .env.local
        r"(^|/)(secrets?|credentials?|private)(\.|/|$)",
        r"\.(pem|key|p12|pfx|jks|keystore|asc|gpg|ppk)$",
        r"(^|/)id_(rsa|dsa|ecdsa|ed25519)",
        r"(^|/)\.(npmrc|pypirc|netrc|git-credentials)$",
        r"(^|/)(node_modules|dist|build|target|vendor|coverage|\.next)/",
        r"\.min\.(js|css)$",
        r"\.(snap|map|lock)$",
        r"(^|/)(package-lock\.json|yarn\.lock|pnpm-lock\.yaml|poetry\.lock|Cargo\.lock)$",
        r"(^|/)(test|tests|spec|__tests__)/(fixtures|mocks|data)/",
        r"\.(log|logs|tmp|bak|sqlite|db)$",
    )
]

SECRET_KEY_NAMES = (
    r"api[_-]?key|apikey|secret|token|passwd|password|pwd|"
    r"access[_-]?key|private[_-]?key|client[_-]?secret|session[_-]?key|"
    r"auth[_-]?token|refresh[_-]?token|access[_-]?token|credential"
)

# key = value / key: value / "key": "value"
# 旧规则要求 \b\s*[:=]，遇到 JSON 的 "token": "xxx" 会在键名后的引号处卡住，
# 于是整类 JSON 凭据漏过。这里把两侧引号和分隔符都收进分组。
SECRET_KV_RE = re.compile(
    r"(?i)(?P<kq>['\"]?)\b(?P<key>" + SECRET_KEY_NAMES + r")\b(?P=kq)"
    r"(?P<sp>\s*)(?P<sep>[:=])\s*(?P<vq>['\"]?)(?P<val>[^\s'\",}]{6,})(?P<close>['\"]?)"
)


def _mask_kv(m):
    """只替换值，保留键名、空格和引号样式，让代码结构仍可读"""
    vq = m.group("vq")
    return "%s%s%s%s%s %s%s%s" % (
        m.group("kq"), m.group("key"), m.group("kq"), m.group("sp"),
        m.group("sep"), vq, REDACTED, vq or m.group("close"))


SECRET_VALUE_RES = [
    re.compile(p) for p in (
        r"(?i)\bauthorization\s*:\s*(bearer|basic|token)\s+[A-Za-z0-9._~+/=-]{6,}",
        r"\bAKIA[0-9A-Z]{16}\b",                      # AWS Access Key
        r"\bASIA[0-9A-Z]{16}\b",                      # AWS 临时凭据
        r"\bgh[pousr]_[A-Za-z0-9]{20,}\b",            # GitHub token
        r"\bgithub_pat_[A-Za-z0-9_]{20,}\b",          # GitHub fine-grained PAT
        r"\bsk-[A-Za-z0-9_-]{16,}\b",                 # OpenAI / Anthropic 风格
        r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b",          # Slack
        r"\bglpat-[A-Za-z0-9_-]{16,}\b",              # GitLab PAT
        r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}",  # JWT
        r"(?i)\b(jdbc:[a-z]+|mysql|postgres(?:ql)?|mongodb(?:\+srv)?|redis|amqp)"
        r"://[^\s'\"]+",
    )
]
# 私钥是跨行的：只有 BEGIN 行被替换，中间的 base64 正文仍会整段泄漏。
# 单独用块级状态机处理，见 redact_lines()。
PRIVATE_KEY_BEGIN_RE = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")
PRIVATE_KEY_END_RE = re.compile(r"-----END [A-Z0-9 ]*PRIVATE KEY-----")

REDACTED = "***REDACTED***"


def is_sensitive_path(path):
    return any(p.search(path) for p in SENSITIVE_PATH_RES)


def redact_line(line):
    out = SECRET_KV_RE.sub(_mask_kv, line)
    for pattern in SECRET_VALUE_RES:
        out = pattern.sub(REDACTED, out)
    return out


def redact_lines(lines):
    """过滤空行并遮蔽疑似密钥的值。返回 (保留行, 是否发生过遮蔽)

    私钥是跨行结构，必须在行列表这一层处理：一旦遇到 BEGIN 行就进入块状态，
    丢弃其中所有 base64 正文，直到 END 行；否则正文会整段进入采集结果。
    """
    kept, masked = [], False
    in_key_block = False
    for raw in lines:
        if in_key_block:
            masked = True
            if PRIVATE_KEY_END_RE.search(raw):
                in_key_block = False
            continue
        if PRIVATE_KEY_BEGIN_RE.search(raw):
            masked = True
            if PRIVATE_KEY_END_RE.search(raw):
                kept.append(REDACTED + "  # 私钥整行已移除")
            else:
                in_key_block = True
                kept.append(REDACTED + "  # 私钥块正文已整段移除")
            continue
        cleaned = redact_line(raw)
        if cleaned != raw:
            masked = True
        if cleaned.strip():
            kept.append(cleaned)
    return kept, masked


def limit_lines(lines, budget):
    """按字符预算严格截断。返回 (保留行, 剩余预算, 是否被截断)

    旧实现只在「开工前」判断预算是否大于 0，所以第一个文件无论多长都会整段放行。
    这里改成逐行扣减，最后一行超出时直接切到剩余长度。
    """
    if budget <= 0:
        return [], 0, bool(lines)
    kept, used = [], 0
    for line in lines:
        remain = budget - used
        if remain <= 0:
            return kept, 0, True
        if len(line) <= remain:
            kept.append(line)
            used += len(line)
        else:
            piece = line[:remain]
            # 切口正好落在 ***REDACTED*** 中间时整段丢掉，避免输出半截标记
            at = line.rfind(REDACTED)
            if 0 <= at < remain < at + len(REDACTED):
                piece = line[:at]
            if piece:
                kept.append(piece)
            return kept, 0, True
    return kept, budget - used, False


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
    # 默认只保留少量经过脱敏的代码片段：采集结果通常会被交给模型总结，
    # 默认值是「够用来判断改了什么」的最小量，而不是「尽量多给」。
    "include_code": True,
    "max_added_lines_per_file": 25,
    "max_files_with_code": 12,
    "max_patch_chars": 24000,
    "max_commits_detail": 40,
}


# ---------------------------------------------------------------- 路径

def resolve_data_dir(explicit=None, repo=None):
    """数据目录：--data-dir > $DAILY_WORKLOG_HOME > config.data_dir >
    仓库同级 <repo>-worklog > last_data_dir > 配置目录。规则见 paths.py"""
    return paths.resolve_data_dir(explicit, repo)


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


def load_config(_unused=None):
    """配置固定在全局目录（~/.workbuddy/daily-worklog/config.json），与产物分开。

    参数保留是为了兼容旧调用方；传进来的目录不再影响配置位置。
    """
    path = paths.config_path()
    cfg = dict(DEFAULT_CONFIG)
    if os.path.isfile(path):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                cfg.update(json.load(fh))
        except (OSError, ValueError) as exc:
            print("[warn] 配置读取失败，使用默认值: %s" % exc, file=sys.stderr)
    return cfg


def save_config(cfg, _unused=None):
    """写回全局配置目录。data_dir 由 paths.write_settings 统一处理。"""
    base = paths.read_settings()
    merged = dict(base)
    merged.update(cfg)
    return paths.write_settings(merged)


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


def load_registry(_unused=None):
    """仓库注册表也放全局目录，换项目不用重扫。"""
    path = os.path.join(paths.settings_dir(), "repos.json")
    if not os.path.isfile(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return [r["path"] for r in data.get("repos", []) if os.path.isdir(r.get("path", ""))]
    except (OSError, ValueError):
        return []


def save_registry(repos, source="scan", _unused=None):
    settings = paths.settings_dir()
    os.makedirs(settings, exist_ok=True)
    path = os.path.join(settings, "repos.json")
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


def resolve_repos(cfg, explicit, force_rescan, notes, data_dir=None):
    """仓库来源优先级: 显式 > 配置 > 注册表 > 扫描"""
    if explicit:
        notes.append("仓库来源: 命令行 --repo")
        return [os.path.abspath(os.path.expanduser(p)) for p in explicit], "explicit"

    if cfg.get("repos"):
        notes.append("仓库来源: config.json 的 repos")
        return [os.path.abspath(os.path.expanduser(p)) for p in cfg["repos"]], "config"

    cached = [] if force_rescan else load_registry()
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
        save_registry(found, "scan")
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


def collect_repo(repo, cfg, since, until, matcher, include_code=True):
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

    patch_budget = int(cfg.get("max_patch_chars", 24000))
    max_lines = int(cfg.get("max_added_lines_per_file", 25))
    max_detail = int(cfg.get("max_commits_detail", 40))
    max_code_files = int(cfg.get("max_files_with_code", 12))

    code_kept_files = 0
    redacted_paths, masked_files, truncated_files = [], [], []

    for c in matched[:max_detail]:
        stats = parse_numstat(run_git(repo, ["show", "--numstat", "--format=",
                                             "--no-renames", c["hash"]])[0])
        statuses = parse_name_status(run_git(repo, ["show", "--name-status", "--format=",
                                                    "--no-renames", c["hash"]])[0])
        patch = ""
        if include_code and patch_budget > 0:
            patch, _ = run_git(repo, ["show", "--format=", "-U0", "--no-renames", c["hash"]])
            patch = patch or ""
        added = parse_added_lines(patch)

        changes = []
        for path in sorted(set(stats) | set(statuses)):
            ins, dele = stats.get(path, (0, 0))
            lines, omitted = [], None
            if not include_code:
                omitted = "code-disabled"
            elif is_sensitive_path(path):
                omitted = "sensitive-path"
                redacted_paths.append(path)
            elif code_kept_files >= max_code_files or patch_budget <= 0:
                omitted = "budget"
            else:
                cand, masked = redact_lines(added.get(path, [])[:max_lines])
                kept, patch_budget, truncated = limit_lines(cand, patch_budget)
                if kept:
                    code_kept_files += 1
                if masked:
                    masked_files.append(path)
                if truncated:
                    # 不往行尾拼说明文字，否则总字符数会再次超出预算
                    truncated_files.append(path)
                lines = kept
            entry = {"path": path, "status": statuses.get(path, "修改"),
                     "insertions": ins, "deletions": dele, "added_lines": lines}
            if omitted:
                entry["code_omitted"] = omitted
            if path in truncated_files:
                entry["code_truncated"] = True
            changes.append(entry)

        c["stats"] = {
            "files": len(changes),
            "insertions": sum(s[0] for s in stats.values()),
            "deletions": sum(s[1] for s in stats.values()),
            "new_files": [x["path"] for x in changes if x["status"] == "新增"],
        }
        c["changes"] = changes
        info["commits"].append(c)

    info["redacted_paths"] = redacted_paths
    info["masked_files"] = masked_files
    info["truncated_files"] = truncated_files

    if info["commits"]:
        info["first_commit_at"] = info["commits"][-1]["time"]
        info["last_commit_at"] = info["commits"][0]["time"]
    elif not parsed:
        seen, _ = run_git(repo, ["log", "--all", "--pretty=format:%an <%ae>",
                                 "--since=" + fmt(since), "--until=" + fmt(until)])
        if seen:
            info["authors_seen_today"] = sorted({x.strip() for x in seen.splitlines() if x.strip()})

    # 工作区快照：这些改动未必是「今天做的」，可能是几天前遗留或他人的改动，
    # 因此额外记录文件 mtime，由上层判断能不能算进「今日进行中」。
    status, _ = run_git(repo, ["status", "--porcelain=v1", "-uall"])
    snapshot = []
    if status:
        target_day = since.date()
        for line in status.splitlines():
            if len(line) <= 3:
                continue
            rel = line[3:].strip().strip('"')
            full = os.path.join(repo, rel)
            mtime, today = None, None
            try:
                stamp = os.path.getmtime(full)
                mtime = datetime.datetime.fromtimestamp(stamp).isoformat(timespec="seconds")
                today = datetime.date.fromtimestamp(stamp) == target_day
            except OSError:
                pass
            snapshot.append({"code": line[:2].strip(), "path": rel,
                             "mtime": mtime, "modified_today": today,
                             # 未跟踪文件没有 diff 可比，无法据此说明「改了什么」
                             "untracked": line[:2].strip() == "??",
                             "has_diff": line[:2].strip() not in ("??",)})
        info["uncommitted"]["files"] = snapshot[:80]
    info["uncommitted"]["is_snapshot"] = True
    info["uncommitted"]["note"] = (
        "这是采集时刻的工作区状态，不代表都在今天发生；只有 modified_today 为 true "
        "的文件才较可能是今天的改动，仍需本人确认。untracked 为 true 的文件没有 diff，"
        "不能据此描述其内容"
    )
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
            files = repo["uncommitted"]["files"]
            today_n = len([f for f in files if f.get("modified_today")])
            lines.append("  工作区快照（非今日产出）: %d 个文件，其中 %d 个今天有改动"
                         % (len(files), today_n))
        if repo["unpushed"]:
            lines.append("  未推送: %d 个提交" % len(repo["unpushed"]))
    if payload.get("privacy", {}).get("code_omitted_files"):
        lines.append("")
        lines.append("[脱敏] %d 个文件未输出代码片段: %s"
                     % (len(payload["privacy"]["code_omitted_files"]),
                        ", ".join(payload["privacy"]["code_omitted_files"][:5])))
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
    ap.add_argument("--save", action="store_true", help="把原始证据写入 <产物目录>/<日期>/采集证据.json")
    ap.add_argument("--summary", action="store_true", help="打印可读摘要而非 JSON")
    ap.add_argument("--no-code", action="store_true",
                    help="完全不输出代码片段，只保留提交摘要与文件路径（最保守）")
    ap.add_argument("--repo", action="append", help="指定仓库，可重复")
    ap.add_argument("--data-dir", help="数据目录，默认取平台标准位置")
    ap.add_argument("--version", action="version", version=VERSION)
    args = ap.parse_args()

    cfg = load_config()
    notes, warnings = [], []

    if args.init:
        config_path = paths.config_path()
        if os.path.isfile(config_path) and not args.force:
            print("配置已存在: %s\n如需覆盖请加 --force" % config_path)
            return
        identity = detect_git_identity()
        fresh = dict(DEFAULT_CONFIG)
        fresh["author_emails"] = identity["emails"]
        fresh["author_names"] = identity["names"]
        fresh["_说明"] = "author_* 已从 git config 自动填入；公司邮箱请补进 author_emails"
        fresh["_roots_说明"] = "留空则自动使用各平台常见代码目录，也可写死自己的路径"
        path = save_config(fresh)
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
    repos, source = resolve_repos(cfg, args.repo, args.rescan, notes)

    if not repos:
        warnings.append("没有找到任何 git 仓库。用 --discover 看看能扫到哪些目录，"
                        "或把路径写进 config.json 的 roots / repos")

    matcher = build_matcher(cfg)
    if matcher is None:
        warnings.append("未配置 author_emails / author_names，将汇总当天所有作者的提交")

    include_code = bool(cfg.get("include_code", True)) and not args.no_code
    infos = [collect_repo(p, cfg, since, until, matcher, include_code) for p in repos]
    for info in infos:
        if info["error"] and info["error"] != "不是 git 仓库":
            warnings.append("%s: %s" % (info["name"], info["error"]))
        if info["authors_seen_today"] and any(c["author"] for c in info["commits"]):
            warnings.append(
                "%s 的作者没匹配上你的配置，实际提交者: %s。请把对应姓名/邮箱加进 config.json"
                % (info["name"], ", ".join(info["authors_seen_today"][:5])))

    primary = None
    if infos:
        primary = sorted(infos, key=lambda i: (len(i.get("commits") or []), i["path"]),
                         reverse=True)[0]["path"]
    data_dir, data_dir_from = paths.describe(args.data_dir, primary)
    if args.repo and len(args.repo) == 1:
        data_dir, data_dir_from = paths.describe(args.data_dir, os.path.abspath(args.repo[0]))
    notes.append("数据目录: %s (%s)" % (data_dir, data_dir_from))

    agg = aggregate(infos, cfg)
    redacted = sorted({p for i in infos for p in i.get("redacted_paths", [])})
    masked = sorted({p for i in infos for p in i.get("masked_files", [])})
    truncated = sorted({p for i in infos for p in i.get("truncated_files", [])})
    code_chars = sum(len(line)
                     for i in infos for c in i.get("commits", [])
                     for ch in c.get("changes", []) for line in ch.get("added_lines", []))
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
        "privacy": {
            "code_included": include_code,
            "code_omitted_files": redacted,
            "secret_masked_files": masked,
            "code_truncated_files": truncated,
            "code_chars_total": code_chars,
            "limits": {
                "max_added_lines_per_file": cfg.get("max_added_lines_per_file", 25),
                "max_files_with_code": cfg.get("max_files_with_code", 12),
                "max_patch_chars": cfg.get("max_patch_chars", 24000),
            },
        },
        "notes": notes,
        "warnings": warnings,
    }
    limit = int(cfg.get("max_patch_chars", 24000))
    if include_code and code_chars > limit:
        # 自检：任何后续改动再次绕过预算，这里会立刻暴露，而不是静默超量
        warnings.append("内部错误：代码字符数 %d 超过上限 %d，请检查 limit_lines 的调用"
                        % (code_chars, limit))

    if args.save:
        out_path = paths.evidence_path(data_dir, day.isoformat(), "code")
        os.makedirs(os.path.dirname(out_path), exist_ok=True)
        with open(out_path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
        payload["saved_to"] = out_path
        paths.ensure_readme(data_dir)
        if not args.data_dir:
            # 只有自动推导出来的位置才记住；--data-dir 是一次性覆盖，不该改默认值
            paths.remember_data_dir(data_dir)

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
