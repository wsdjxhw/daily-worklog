#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""静态分析层：把 diff 变成能支撑判断的事实。

分工说明
--------
collect.py  负责「发生了什么」——提交、文件、增删行数。
analyze.py  负责「这意味着什么」——变更性质、影响面、风险点、怎么验证。

它只做机械可推导的事：
  - 从 diff 里抽出新增/移除的类与函数，识别签名变更
  - 用 git grep 查这些符号在仓库里还有多少调用点，哪些文件今天没跟着改
  - 按路径与改动形状判定变更性质（新增能力 / 缺陷修复 / 重构 / 测试 / 配置）
  - 打风险标记（改签名但调用点没跟上、删了异常处理、加调试输出、改表结构…）
  - 从工程文件里推断验证命令

它不判断代码对不对。正确性只有跑起来才知道，这里最多给出「该跑什么」。
输出里不含代码文本，只有标识符、路径、计数与命令。
"""

import argparse
import collections
import datetime
import json
import os
import re
import subprocess
import sys

VERSION = "0.1.0"

MAX_SYMBOLS_PER_COMMIT = 8       # 每个提交最多查几个符号的调用点
GREP_BUDGET_SECONDS = 25.0       # 整轮调用的总耗时上限
MAX_GREP_HITS = 400              # 单个符号最多统计多少命中

# ---------------------------------------------------------------- 路径分类

TEST_PATH_RE = re.compile(
    r"(^|/)(tests?|spec|specs|__tests__|testutils?|testing)(/|$)"
    r"|(^|/)[\w.\-]*(_test|_spec|\.test|\.spec|Test|Tests|Tester)\.\w+$"
    r"|(^|/)test_[\w\-]+\.py$", re.I)

DOC_PATH_RE = re.compile(
    r"\.(md|markdown|rst|txt|adoc)$|(^|/)(docs?|wiki|readme)", re.I)

CONFIG_PATH_RE = re.compile(
    r"\.(ya?ml|properties|ini|conf|cfg|toml|env|xml|json)$"
    r"|(^|/)(config|conf|settings|application|bootstrap)[\w\-.]*"
    r"|(^|/)(Dockerfile|docker-compose[\w\-.]*|Makefile|Jenkinsfile)$"
    r"|(^|/)\.(github|gitlab-ci|env)", re.I)

DEP_PATH_RE = re.compile(
    r"(^|/)(package\.json|package-lock\.json|pnpm-lock\.yaml|yarn\.lock"
    r"|pom\.xml|build\.gradle(\.kts)?|settings\.gradle(\.kts)?"
    r"|requirements[\w\-]*\.txt|pyproject\.toml|poetry\.lock|Pipfile(\.lock)?"
    r"|go\.(mod|sum)|Cargo\.(toml|lock)|composer\.(json|lock)|Gemfile(\.lock)?)$", re.I)

SCHEMA_PATH_RE = re.compile(
    r"\.sql$|(^|/)(migrations?|migrate|db|database|schema|flyway|liquibase)(/|$)"
    r"|(^|/)\d{3,}[_\-].*\.(sql|py|js|ts|rb|java)$", re.I)

AUTH_PATH_RE = re.compile(
    r"(^|/)(auth|authz|security|permission|permissions|acl|rbac|login|session|oauth|jwt)"
    r"[\w\-/]*", re.I)

SOURCE_EXT = {
    ".java", ".kt", ".kts", ".scala", ".groovy",
    ".py", ".pyi",
    ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".vue", ".svelte",
    ".go", ".rs", ".rb", ".php", ".cs", ".fs", ".swift", ".m", ".mm",
    ".c", ".h", ".cc", ".cpp", ".hpp", ".cxx", ".hh",
    ".lua", ".pl", ".r", ".dart", ".ex", ".exs", ".erl", ".clj", ".hs",
}

# ---------------------------------------------------------------- 符号提取

RE_PY_CLASS = re.compile(r"^\s*class\s+([A-Za-z_]\w*)\s*[:(]")
RE_PY_DEF = re.compile(r"^\s*(?:async\s+)?def\s+([A-Za-z_]\w*)\s*\(")
RE_JVM_TYPE = re.compile(
    r"\b(?:class|interface|enum|record|@interface|object|trait)\s+([A-Za-z_$][\w$]*)")
RE_JVM_METHOD = re.compile(
    r"^\s*(?!(?:throw|new|return|else|assert|package|import|case|goto|yield|await)\b)"
    r"(?:(?:public|private|protected|static|final|abstract|synchronized|native"
    r"|default|override|internal|open|inline|suspend|async)\s+)*"
    r"(?:<[^>]+>\s*)?([\w.$<>\[\],?\s]{1,80}?)\s+([A-Za-z_$][\w$]*)\s*\(")
RE_JS_FUNC = re.compile(
    r"\b(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s*\*?\s*([A-Za-z_$][\w$]*)\s*\(")
RE_JS_ARROW = re.compile(
    r"\b(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*(?::[^=]+)?=\s*"
    r"(?:async\s*)?(?:function\s*\*?\s*)?\(?")
RE_JS_CLASS = re.compile(r"\b(?:export\s+)?(?:default\s+)?(?:abstract\s+)?class\s+([A-Za-z_$][\w$]*)")
RE_GO_FUNC = re.compile(r"^func\s+(?:\([^)]*\)\s*)?([A-Za-z_]\w*)\s*[\[(]")
RE_GO_TYPE = re.compile(r"^type\s+([A-Za-z_]\w*)\s+(?:struct|interface)")
RE_RB_DEF = re.compile(r"^\s*def\s+(?:self\.)?([A-Za-z_]\w*[?!]?)")
RE_RB_CLASS = re.compile(r"^\s*(?:class|module)\s+([A-Z]\w*)")
RE_PHP_FUNC = re.compile(r"\bfunction\s+([A-Za-z_]\w*)\s*\(")
RE_RUST_FN = re.compile(r"\bfn\s+([A-Za-z_]\w*)\s*[<(]")
RE_RUST_TYPE = re.compile(r"\b(?:struct|enum|trait)\s+([A-Za-z_]\w*)")
RE_SWIFT = re.compile(r"\b(?:func|class|struct|enum|protocol)\s+([A-Za-z_]\w*)")

JVM_LANGS = {".java", ".kt", ".kts", ".scala", ".groovy", ".cs", ".fs"}
PY_LANGS = {".py", ".pyi"}
JS_LANGS = {".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".vue", ".svelte"}

# 太泛的名字不做调用点统计，避免满屏噪音
GENERIC_NAMES = {
    "get", "set", "run", "main", "init", "__init__", "toString", "equals", "hashCode",
    "test", "setup", "teardown", "render", "update", "handle", "apply", "call", "invoke",
    "constructor", "build", "create", "process", "execute", "start", "stop", "next",
}


def classify_file_kind(path):
    """把文件归到 源码 / 测试 / 文档 / 配置 / 依赖 / 表结构"""
    if TEST_PATH_RE.search(path):
        return "test"
    if DEP_PATH_RE.search(path):
        return "dependency"
    if SCHEMA_PATH_RE.search(path):
        return "schema"
    ext = os.path.splitext(path)[1].lower()
    if ext in SOURCE_EXT:
        return "source"
    if DOC_PATH_RE.search(path):
        return "docs"
    if CONFIG_PATH_RE.search(path):
        return "config"
    return "other"


def symbols_in_line(line, ext):
    """从一行代码里抽 (kind, name)。kind 取 class / func。"""
    out = []
    if ext in PY_LANGS:
        m = RE_PY_CLASS.match(line)
        if m:
            out.append(("class", m.group(1)))
        m = RE_PY_DEF.match(line)
        if m:
            out.append(("func", m.group(1)))
        return out
    if ext in JS_LANGS:
        m = RE_JS_CLASS.search(line)
        if m:
            out.append(("class", m.group(1)))
        m = RE_JS_FUNC.search(line)
        if m:
            out.append(("func", m.group(1)))
        else:
            m = RE_JS_ARROW.search(line)
            if m and "(" in line.split("=", 1)[-1][:3] + "(":
                out.append(("func", m.group(1)))
        return out
    if ext in JVM_LANGS:
        m = RE_JVM_TYPE.search(line)
        if m:
            out.append(("class", m.group(1)))
        m = RE_JVM_METHOD.match(line)
        if m:
            ret, name = m.group(1).strip(), m.group(2)
            # 排除 if/for/while/switch/catch 这类控制语句，以及 Java 里
            # `throw new XxxException(` 这种被误认成「返回类型 + 方法名」的写法
            if name in ("if", "for", "while", "switch", "catch", "return", "new",
                        "throw", "try", "synchronized", "else", "do"):
                return out
            if ret.split()[-1:] == ["new"] or ret.split()[-1:] == ["throw"]:
                return out
            if ret and re.search(r"[\w>\]$]", ret):
                out.append(("func", name))
        return out
    if ext == ".go":
        m = RE_GO_FUNC.match(line)
        if m:
            out.append(("func", m.group(1)))
        m = RE_GO_TYPE.match(line)
        if m:
            out.append(("class", m.group(1)))
        return out
    if ext == ".rb":
        m = RE_RB_CLASS.match(line)
        if m:
            out.append(("class", m.group(1)))
        m = RE_RB_DEF.match(line)
        if m:
            out.append(("func", m.group(1)))
        return out
    if ext == ".php":
        m = RE_PHP_FUNC.search(line)
        if m:
            out.append(("func", m.group(1)))
        return out
    if ext == ".rs":
        m = RE_RUST_TYPE.search(line)
        if m:
            out.append(("class", m.group(1)))
        m = RE_RUST_FN.search(line)
        if m:
            out.append(("func", m.group(1)))
        return out
    if ext == ".swift":
        m = RE_SWIFT.search(line)
        if m:
            out.append(("func", m.group(1)))
        return out
    return out


def signature_of(line, name):
    """抓 name 后面的括号内容，用作签名对比。取不到就返回 None。"""
    idx = line.find(name + "(")
    if idx < 0:
        idx = line.find(name + " (")
    if idx < 0:
        return None
    start = line.find("(", idx)
    if start < 0:
        return None
    depth, buf = 0, []
    for ch in line[start:start + 240]:
        if ch == "(":
            depth += 1
            if depth == 1:
                continue
        elif ch == ")":
            depth -= 1
            if depth == 0:
                break
        buf.append(ch)
    params = "".join(buf).strip()
    params = re.sub(r"\s+", " ", params)
    return "(%s)" % params


def normalize_params(sig):
    """只留类型骨架，忽略参数名与空白差异：create(Order o) → (Order)"""
    if not sig:
        return ""
    inner = sig.strip("()")
    if not inner:
        return "()"
    parts = []
    for p in inner.split(","):
        p = p.strip()
        if not p:
            continue
        # 去掉注解与修饰符
        p = re.sub(r"@\w+(\([^)]*\))?", "", p).strip()
        p = re.sub(r"^(final|var|val|const|let|mut)\s+", "", p)
        tokens = p.split()
        if len(tokens) > 1:
            parts.append(tokens[0])
        else:
            parts.append(p.split(":")[0].strip())
    return "(%s)" % ",".join(parts)


# ---------------------------------------------------------------- diff 解析

RE_DECL_CONTEXT = re.compile(
    r"\b(def|class|function|func|fn|public|private|protected|interface|struct"
    r"|enum|impl|async|void)\b|=>\s*\{?\s*$|\{\s*$")


def parse_diff(patch):
    """解析 -U0 patch → {path: {status, added[], removed[], contexts[]}}"""
    files = {}
    cur = None
    old_path = None
    # new file mode / deleted file mode 出现在 ---/+++ 之前，这时还没有文件句柄，
    # 必须先把状态挂起，等拿到路径再落上去，否则「新增文件」永远判不出来
    pending = None
    for line in patch.split("\n"):
        if line.startswith("diff --git "):
            cur, old_path, pending = None, None, None
            continue
        if line.startswith("new file mode"):
            pending = "新增"
            continue
        if line.startswith("deleted file mode"):
            pending = "删除"
            continue
        if line.startswith("rename from"):
            pending = "重命名"
            continue
        if line.startswith("--- "):
            p = line[4:].strip()
            old_path = None if p == "/dev/null" else re.sub(r"^a/", "", p)
            continue
        if line.startswith("+++ "):
            p = line[4:].strip()
            path = old_path if p == "/dev/null" else re.sub(r"^b/", "", p)
            if path:
                cur = files.setdefault(path, {"added": [], "removed": [],
                                              "contexts": [], "status": "修改"})
                if pending:
                    cur["status"] = pending
            continue
        if line.startswith("@@"):
            if cur is None:
                continue
            m = re.match(r"@@ [^@]* @@\s*(.*)$", line)
            ctx = (m.group(1) if m else "").strip()
            # git 的 hunk 上下文取的是「最近一行看起来像声明的东西」，
            # 文件头改动时会给出 import/注释这类噪音，只留声明形态的
            if ctx and ctx not in cur["contexts"] and RE_DECL_CONTEXT.search(ctx):
                cur["contexts"].append(ctx[:120])
            continue
        if cur is None:
            continue
        if line.startswith("+") and not line.startswith("+++"):
            cur["added"].append(line[1:])
        elif line.startswith("-") and not line.startswith("---"):
            cur["removed"].append(line[1:])
    return files


# ---------------------------------------------------------------- git 调用

def run_git(repo, args, timeout=60):
    try:
        p = subprocess.run(["git", "-C", repo] + args, capture_output=True,
                           timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return "", False
    if p.returncode != 0:
        return "", False
    try:
        return p.stdout.decode("utf-8", "replace"), True
    except Exception:
        return "", False


def grep_refs(repo, token, ref="HEAD"):
    """在某个树里搜 token 的引用，返回 [(path, lineno)]"""
    out, ok = run_git(repo, ["grep", "-n", "-w", "-F", "-I", "-e", token, ref],
                      timeout=30)
    if not ok or not out:
        return []
    hits = []
    prefix = ref + ":"
    for line in out.splitlines():
        if not line.startswith(prefix):
            continue
        rest = line[len(prefix):]
        parts = rest.split(":", 2)
        if len(parts) < 3:
            continue
        try:
            hits.append((parts[0], int(parts[1])))
        except ValueError:
            continue
        if len(hits) >= MAX_GREP_HITS:
            break
    return hits


def detect_verify(repo):
    """从工程文件推断验证命令。只给能直接跑的。"""
    cmds = []

    def has(name):
        return os.path.exists(os.path.join(repo, name))

    if has("pom.xml"):
        cmds.append("mvn -q test")
    if has("build.gradle") or has("build.gradle.kts"):
        cmds.append("./gradlew test" if os.access(os.path.join(repo, "gradlew"), os.X_OK)
                    else "gradle test")
    if has("package.json"):
        try:
            pkg = json.load(open(os.path.join(repo, "package.json"), encoding="utf-8"))
            script = (pkg.get("scripts") or {}).get("test") or ""
            cmds.append("npm test" if script and "no test specified" not in script
                        else "npm run build")
        except Exception:
            cmds.append("npm test")
    if has("pyproject.toml") or has("pytest.ini") or has("setup.cfg") or has("tox.ini"):
        cmds.append("pytest -q")
    elif has("requirements.txt") and os.path.isdir(os.path.join(repo, "tests")):
        cmds.append("pytest -q")
    if has("go.mod"):
        cmds.append("go test ./...")
    if has("Cargo.toml"):
        cmds.append("cargo test")
    if has("Makefile"):
        try:
            text = open(os.path.join(repo, "Makefile"), encoding="utf-8", errors="replace").read()
            if re.search(r"^test\s*:", text, re.M):
                cmds.append("make test")
        except Exception:
            pass
    return cmds[:2]


# ---------------------------------------------------------------- 风险标记

RISK_RULES = [
    # (code, 等级, 触发函数)
    ("removed_error_handling", "high", None),
    ("signature_changed_callers_not_updated", "high", None),
    ("schema_changed", "high", None),
    ("auth_changed", "medium", None),
    ("dependency_changed", "medium", None),
    ("no_test_touched", "medium", None),
    ("debug_output_left", "medium", None),
    ("commented_out_code", "low", None),
    ("todo_added", "low", None),
    ("hardcoded_endpoint", "low", None),
    ("net_deletion", "low", None),
    ("large_single_file", "low", None),
    ("many_files", "low", None),
]

RE_ERROR_HANDLING_REMOVE = re.compile(
    r"\b(catch\s*\(|except\b|rescue\b|recover\(\)|finally\s*{|throw\s+new"
    r"|\.catch\(|Err\(|if\s*\([^)]*==\s*null\)|if\s*\(![a-zA-Z_]\w*\)|"
    r"if\s+not\s+[a-zA-Z_]\w*:|guard\s+let|unwrap_or)")
RE_DEBUG_OUTPUT = re.compile(
    r"\b(System\.out\.print|System\.err\.print|console\.(log|debug|warn)|"
    r"print\(|println!|fmt\.Print|log\.Debug\(|debugger;|var_dump|dd\()")
RE_TODO = re.compile(r"\b(TODO|FIXME|HACK|XXX|临时|待办|先这样)\b")
RE_COMMENTED_CODE = re.compile(
    r"^\s*(//|#|/\*|\*)\s*[^\s].*[;{}()=]\s*$")
RE_HARDCODED = re.compile(
    r"https?://(?!localhost)[\w.\-]+|\b\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}\b"
    r"|/Users/|/home/|[A-Z]:\\\\")


def repo_has_tests(repo):
    """仓库里到底有没有测试文件。没有的话，「本次没动测试」这句话毫无信息量。"""
    out, ok = run_git(repo, ["ls-files"])
    if not ok:
        return None
    for line in out.splitlines():
        if TEST_PATH_RE.search(line):
            return True
    return False


def is_cli_entry(repo, path):
    """脚本里有 __main__ 说明它本来就靠 print 交互，不算「遗留调试输出」"""
    try:
        with open(os.path.join(repo, path), encoding="utf-8", errors="replace") as f:
            head = f.read(20000)
    except OSError:
        return False
    return "__main__" in head or "argparse" in head


def collect_risks(commit_files, kinds, signature_changes, callers_not_updated,
                  total_ins, total_del, repo, has_tests=True):
    risks = []
    paths = list(commit_files.keys())
    kind_set = set(kinds.values())
    scan_kinds = {"source", "test", "schema", "auth", "other"}

    if "source" in kind_set and "test" not in kind_set and has_tests is not False:
        risks.append({"code": "no_test_touched", "level": "medium",
                      "detail": "改了 %d 个源码文件，本提交没有测试文件变动"
                                % len([p for p in paths if kinds[p] == "source"])})
    if "schema" in kind_set:
        risks.append({"code": "schema_changed", "level": "high",
                      "detail": "涉及表结构/迁移文件: " + ", ".join(
                          [p for p in paths if kinds[p] == "schema"][:3])})
    if "auth" in kind_set:
        risks.append({"code": "auth_changed", "level": "medium",
                      "detail": "涉及鉴权/权限相关路径: " + ", ".join(
                          [p for p in paths if kinds[p] == "auth"][:3])})
    if "dependency" in kind_set:
        risks.append({"code": "dependency_changed", "level": "medium",
                      "detail": "依赖清单变动: " + ", ".join(
                          [p for p in paths if kinds[p] == "dependency"][:3])})

    for sc in signature_changes:
        pending = callers_not_updated.get(sc["name"], 0)
        if pending:
            risks.append({"code": "signature_changed_callers_not_updated",
                          "level": "high",
                          "detail": "%s 的参数从 %s 变成 %s，但还有 %d 个调用点所在文件"
                                    "没在本次提交里修改" % (sc["name"], sc["old_params"] or "?",
                                                       sc["new_params"] or "?", pending)})

    debug_hits, todo_hits, comment_hits, hard_hits = [], [], [], []
    error_removed = []
    for path, fd in commit_files.items():
        if kinds.get(path) not in scan_kinds:
            continue          # 文档、依赖清单里的字符串不算代码风险
        cli = path.endswith(".py") and is_cli_entry(repo, path)
        for line in fd["added"]:
            if RE_DEBUG_OUTPUT.search(line) and not cli:
                debug_hits.append(path)
            if RE_TODO.search(line):
                todo_hits.append(path)
            if RE_COMMENTED_CODE.match(line) and len(line) > 20:
                comment_hits.append(path)
            if RE_HARDCODED.search(line):
                hard_hits.append(path)
        for line in fd["removed"]:
            if RE_ERROR_HANDLING_REMOVE.search(line):
                error_removed.append(path)
                break

    if error_removed:
        risks.append({"code": "removed_error_handling", "level": "high",
                      "detail": "删除了含异常/空值判断的行: " +
                                ", ".join(sorted(set(error_removed))[:3])})
    if debug_hits:
        risks.append({"code": "debug_output_left", "level": "medium",
                      "detail": "新增了调试输出: " + ", ".join(sorted(set(debug_hits))[:3])})
    if todo_hits:
        risks.append({"code": "todo_added", "level": "low",
                      "detail": "新增了 TODO/FIXME 类注释: " +
                                ", ".join(sorted(set(todo_hits))[:3])})
    if comment_hits:
        risks.append({"code": "commented_out_code", "level": "low",
                      "detail": "疑似注释掉的代码: " + ", ".join(sorted(set(comment_hits))[:3])})
    if hard_hits:
        risks.append({"code": "hardcoded_endpoint", "level": "low",
                      "detail": "新增行里出现地址/绝对路径: " +
                                ", ".join(sorted(set(hard_hits))[:3])})
    if total_del > total_ins * 2 and total_del >= 30:
        risks.append({"code": "net_deletion", "level": "low",
                      "detail": "删除 %d 行、新增 %d 行，以删为主" % (total_del, total_ins)})
    big = [p for p, fd in commit_files.items()
           if len(fd["added"]) + len(fd["removed"]) >= 400]
    if big:
        risks.append({"code": "large_single_file", "level": "low",
                      "detail": "单文件改动超 400 行: " + ", ".join(big[:2])})
    if len(paths) > 15:
        risks.append({"code": "many_files", "level": "low",
                      "detail": "一个提交改了 %d 个文件，粒度偏大" % len(paths)})
    return risks


def infer_change_kinds(commit_files, kinds, new_symbols, removed_symbols,
                       signature_changes, ins, dele):
    """从改动形状推断变更性质，返回带依据的列表（不是单一结论）"""
    out = []
    kind_set = set(kinds.values())
    paths = list(commit_files.keys())

    if kinds and kind_set <= {"test"}:
        out.append({"kind": "测试", "basis": "本提交只动了测试文件"})
    if kinds and kind_set <= {"docs"}:
        out.append({"kind": "文档", "basis": "本提交只动了文档"})
    if kinds and kind_set <= {"dependency", "config"}:
        out.append({"kind": "工程/配置", "basis": "只改了依赖或配置，无业务代码"})

    # 只算「原本不存在」的符号：改签名和改实现都会出现在新增行里，
    # 但它们是同一个方法，不能当成新能力计数
    sig_names = {s["name"] for s in signature_changes}
    added_classes = [n for n, k in new_symbols.items()
                     if k == "class" and n not in sig_names and n not in removed_symbols]
    added_funcs = [n for n, k in new_symbols.items()
                   if k == "func" and n not in sig_names and n not in removed_symbols]
    if added_classes:
        out.append({"kind": "新增能力", "basis": "新增类型: " + ", ".join(added_classes[:4])})
    elif added_funcs:
        out.append({"kind": "新增能力",
                    "basis": "新增 %d 个函数: %s" % (len(added_funcs),
                                                 ", ".join(added_funcs[:4]))})

    if signature_changes:
        out.append({"kind": "签名调整",
                    "basis": "参数变化: " + "; ".join(
                        "%s %s→%s" % (s["name"], s["old_params"] or "?",
                                      s["new_params"] or "?") for s in signature_changes[:3])})

    if removed_symbols and not added_classes:
        # 同一个名字如果只是改了参数，应该算「签名调整」而不是「移除」
        gone = [n for n in removed_symbols if n not in new_symbols
                and n not in {s["name"] for s in signature_changes}]
        if gone:
            out.append({"kind": "移除/重命名", "basis": "删除符号: " + ", ".join(gone[:4])})

    guard_added = sum(1 for fd in commit_files.values() for line in fd["added"]
                      if RE_ERROR_HANDLING_REMOVE.search(line))
    if guard_added and not added_classes:
        out.append({"kind": "防御性改动",
                    "basis": "新增 %d 处异常/空值/边界判断" % guard_added})

    if dele > ins * 2 and dele >= 30:
        out.append({"kind": "精简/清理", "basis": "删除 %d 行、新增 %d 行" % (dele, ins)})

    if kinds and "source" in kind_set and ins < 10 and dele < 10 and len(paths) <= 3:
        out.append({"kind": "小修", "basis": "改动量很小（+%d/-%d）" % (ins, dele)})

    return out


def sibling_pattern(repo, path, name, exclude=None):
    """同目录同后缀的兄弟文件里，是否有沿用同样命名风格的既有实现

    exclude 是本次提交里新增的文件——它们不能算「已有先例」。
    """
    d = os.path.dirname(os.path.join(repo, path))
    ext = os.path.splitext(name)[1]
    stem = os.path.splitext(name)[0]
    m = re.match(r"([A-Z][\w]*?)(Service|Controller|Repository|Dao|Mapper|Util|Utils"
                 r"|Handler|Manager|Config|Test|Model|Dto|VO|Entity|Factory|Client)$", stem)
    if not m or not os.path.isdir(d):
        return None
    suffix = m.group(2)
    exclude = exclude or set()
    try:
        peers = [f for f in os.listdir(d)
                 if f.endswith(ext) and f.endswith(suffix + ext) and f != name
                 and os.path.join(os.path.dirname(path), f).replace(os.sep, "/") not in exclude]
    except OSError:
        return None
    if not peers:
        return None
    return {"suffix": suffix, "peers": len(peers), "examples": sorted(peers)[:3]}


# ---------------------------------------------------------------- 单提交分析

WEAK_MESSAGE_RE = re.compile(
    r"^(update|updates?|fix|fixes|bugfix|修改|改一下|改|提交|更新|测试|先提交|"
    r"wip|tmp|temp|revert|merge|merge branch.*|\.+)$", re.I)


def message_signal(subject):
    """commit message 是否可用。不可用时报告必须说明结论只来自 diff。"""
    s = (subject or "").strip()
    if not s:
        return {"usable": False, "reason": "提交信息为空"}
    if WEAK_MESSAGE_RE.match(s):
        return {"usable": False, "reason": "提交信息是无内容描述（%s）" % s}
    if len(s) < 6:
        return {"usable": False, "reason": "提交信息过短（%s）" % s}
    if not re.search(r"[\u4e00-\u9fa5A-Za-z]{2,}", s):
        return {"usable": False, "reason": "提交信息缺少可读描述"}
    return {"usable": True, "reason": ""}


def analyze_commit(repo, commit, budget, has_tests=True):
    hash_ = commit["hash"]
    patch, ok = run_git(repo, ["show", "--format=", "--unified=0",
                               "--no-renames", "--no-color", hash_], timeout=90)
    if not ok:
        return {"error": "无法读取 diff"}

    files = parse_diff(patch or "")
    kinds = {p: classify_file_kind(p) for p in files}
    for p in kinds:
        if AUTH_PATH_RE.search(p):
            kinds[p] = "auth"

    new_symbols, removed_symbols, sig_pairs = {}, {}, []
    test_symbols = []
    ins = dele = 0
    for path, fd in files.items():
        ext = os.path.splitext(path)[1].lower()
        ins += len(fd["added"])
        dele += len(fd["removed"])
        in_test = kinds.get(path) == "test"
        removed_map = {}
        for line in fd["removed"]:
            for kind, name in symbols_in_line(line, ext):
                if not in_test:
                    removed_symbols.setdefault(name, kind)
                sig = signature_of(line, name)
                if sig:
                    removed_map[name] = sig
        for line in fd["added"]:
            for kind, name in symbols_in_line(line, ext):
                if in_test:
                    test_symbols.append(name)
                else:
                    new_symbols.setdefault(name, kind)
                sig = signature_of(line, name)
                if sig and name in removed_map:
                    old, new = normalize_params(removed_map[name]), normalize_params(sig)
                    if old != new:
                        sig_pairs.append({"name": name, "file": path,
                                          "old_params": old, "new_params": new})

    # 影响面：只查「本次新增或被改签名」的符号，控制调用次数
    targets = []
    for name in list(new_symbols)[:MAX_SYMBOLS_PER_COMMIT]:
        if name in GENERIC_NAMES or len(name) < 4:
            continue
        targets.append(name)
    for sc in sig_pairs:
        if sc["name"] not in targets:
            targets.append(sc["name"])
    targets = targets[:MAX_SYMBOLS_PER_COMMIT]

    impact, callers_not_updated, budget_hit = [], {}, False
    changed_set = set(files)
    for name in targets:
        if budget["left"] <= 0:
            budget_hit = True
            break
        started = datetime.datetime.now()
        hits = grep_refs(repo, name)
        budget["left"] -= (datetime.datetime.now() - started).total_seconds()
        if not hits:
            continue
        outside = [h for h in hits if h[0] not in changed_set]
        tests = [h for h in hits if TEST_PATH_RE.search(h[0])]
        entry = {"symbol": name,
                 "refs_total": len(hits),
                 "refs_outside_change": len(outside),
                 "ref_files_outside": len({h[0] for h in outside}),
                 "in_tests": len(tests),
                 "sample_files": sorted({h[0] for h in outside})[:4]}
        if outside:
            impact.append(entry)
            callers_not_updated[name] = len({h[0] for h in outside})

    risks = collect_risks(files, kinds, sig_pairs, callers_not_updated, ins, dele,
                          repo, has_tests=has_tests)
    change_kinds = infer_change_kinds(files, kinds, new_symbols, removed_symbols,
                                      sig_pairs, ins, dele)

    patterns = []
    added_paths = {p.replace(os.sep, "/") for p, fd in files.items() if fd["status"] == "新增"}
    for path, fd in files.items():
        if fd["status"] != "新增":
            continue
        sib = sibling_pattern(repo, path, os.path.basename(path), exclude=added_paths)
        if sib:
            patterns.append({"file": path, "peer_suffix": sib["suffix"],
                             "peer_count": sib["peers"],
                             "examples": sib["examples"],
                             "note": "同目录已有 %d 个 *%s，命名风格一致"
                                     % (sib["peers"], sib["suffix"])})

    return {
        "short": commit.get("short"),
        "hash": hash_,
        "subject": commit.get("subject"),
        "message_signal": message_signal(commit.get("subject")),
        "hunk_contexts": {p: fd["contexts"][:3] for p, fd in files.items()
                          if fd["contexts"] and kinds.get(p) in
                          ("source", "test", "schema", "auth")},
        "files": len(files),
        "insertions": ins,
        "deletions": dele,
        "file_kinds": dict(collections.Counter(kinds.values())),
        "new_symbols": list(new_symbols.items())[:12],
        "removed_symbols": list(removed_symbols.items())[:12],
        "test_symbols": test_symbols[:6],
        "signature_changes": sig_pairs[:6],
        "impact": impact[:8],
        "sibling_patterns": patterns[:4],
        "risks": risks,
        "change_kinds": change_kinds,
        "grep_budget_exhausted": budget_hit,
    }


def questions_for(an):
    """把机械发现翻译成具体问题——问题也必须来自事实，不能凭空问"""
    qs = []
    for r in an.get("risks", []):
        if r["code"] == "signature_changed_callers_not_updated":
            qs.append("%s 是编译期就报错、还是靠默认参数兼容的？如果两者都不是，"
                      "未跟改的调用点会不会运行时报错？" % r["detail"].split("，")[0])
        elif r["code"] == "removed_error_handling":
            qs.append("删除的那几行异常/空值判断，是收敛到上层统一处理了，"
                      "还是这个分支现在不需要记日志了？")
        elif r["code"] == "net_deletion":
            qs.append("这次以删除为主（-{d}/+{i}），删掉的是死代码、重复实现，还是整块功能？"
                      .format(d=an.get("deletions"), i=an.get("insertions")))
        elif r["code"] == "debug_output_left":
            qs.append("新增的调试输出是准备提测前留着方便排查，还是忘了删？")
        elif r["code"] == "hardcoded_endpoint":
            qs.append("新增的地址/路径是写死的常量，后面要挪到配置里吗？")
        elif r["code"] == "no_test_touched":
            qs.append("这次没动测试，是已有用例覆盖了，还是靠手工验证的？")
    for ia in an.get("impact", [])[:3]:
        if ia["refs_outside_change"] >= 3 and ia["in_tests"] == 0:
            qs.append("%s 在 %d 个未改动文件里被引用（%s），但没有测试引用它——"
                      "这些调用方是谁在用，改动会不会影响他们？"
                      % (ia["symbol"], ia["ref_files_outside"],
                         "、".join(ia["sample_files"][:2])))
    return qs[:5]


# ---------------------------------------------------------------- 主流程

def default_data_dir():
    env = os.environ.get("DAILY_WORKLOG_HOME")
    if env:
        return os.path.abspath(os.path.expanduser(env))
    home = os.path.expanduser("~")
    wb = os.path.join(home, ".workbuddy")
    if os.path.isdir(wb):
        return os.path.join(wb, "daily-worklog")
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or os.path.join(home, "AppData", "Roaming")
    elif sys.platform == "darwin":
        base = os.path.join(home, "Library", "Application Support")
    else:
        base = os.environ.get("XDG_DATA_HOME") or os.path.join(home, ".local", "share")
    return os.path.join(base, "daily-worklog")


def pick_evidence(data_dir, date_str):
    raw = os.path.join(data_dir, "raw")
    if not os.path.isdir(raw):
        return None
    if date_str:
        cand = os.path.join(raw, date_str + ".json")
        if os.path.isfile(cand):
            return cand
    files = sorted(f for f in os.listdir(raw) if f.endswith(".json"))
    return os.path.join(raw, files[-1]) if files else None


def main():
    ap = argparse.ArgumentParser(description="对采集到的提交做静态分析")
    ap.add_argument("--evidence", help="采集证据 JSON，默认取 raw/ 里最新一份")
    ap.add_argument("--date", help="指定日期 YYYY-MM-DD")
    ap.add_argument("--data-dir", help="数据目录")
    ap.add_argument("--merge", action="store_true",
                    help="把分析结果写回证据 JSON（供 guard 校验与后续复用）")
    ap.add_argument("--summary", action="store_true", help="输出可读摘要")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    args = ap.parse_args()

    data_dir = args.data_dir or default_data_dir()
    ev_path = args.evidence or pick_evidence(data_dir, args.date)
    if not ev_path or not os.path.isfile(ev_path):
        print("找不到采集证据，请先运行 collect.py --save", file=sys.stderr)
        return 1
    with open(ev_path, encoding="utf-8") as f:
        ev = json.load(f)

    budget = {"left": GREP_BUDGET_SECONDS}
    out = {"version": VERSION,
           "date": ev.get("date"),
           "generated_at": datetime.datetime.now().isoformat(timespec="seconds"),
           "repos": [], "warnings": []}

    for repo in ev.get("repos", []):
        path = repo.get("path")
        r = {"name": repo.get("name"), "path": path, "commits": []}
        if not path or not os.path.isdir(path):
            out["warnings"].append("%s: 目录不存在，跳过分析" % repo.get("name"))
            out["repos"].append(r)
            continue
        r["verify"] = detect_verify(path)
        has_tests = repo_has_tests(path)
        r["has_tests"] = has_tests
        if has_tests is False:
            r["notes"] = ["仓库内未发现测试文件，「本次没动测试」这条风险不适用"]
        for c in repo.get("commits", []):
            an = analyze_commit(path, c, budget, has_tests=has_tests)
            an["questions"] = questions_for(an)
            an["short"] = c.get("short")
            an["hash"] = c.get("hash")
            if an.get("grep_budget_exhausted"):
                out["warnings"].append("调用点统计超出时间预算，%s 起的部分只做了符号与风险分析"
                                       % (an.get("short") or ""))
            r["commits"].append(an)
        out["repos"].append(r)

    out["summary"] = summarize(out)

    if args.merge:
        by_hash = {}
        for r in out["repos"]:
            for an in r["commits"]:
                by_hash[an.get("hash")] = an
        for repo in ev.get("repos", []):
            for c in repo.get("commits", []):
                an = by_hash.get(c.get("hash"))
                if an:
                    c["analysis"] = an
        ev["analysis"] = out["summary"]
        with open(ev_path, "w", encoding="utf-8") as f:
            json.dump(ev, f, ensure_ascii=False, indent=2)
        out["merged_into"] = ev_path

    if args.summary:
        print(render(out))
    else:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def summarize(out):
    risks = collections.Counter()
    kinds = collections.Counter()
    high = []
    for r in out["repos"]:
        for an in r["commits"]:
            for rk in an.get("risks") or []:
                risks[rk["code"]] += 1
                if rk["level"] == "high":
                    high.append({"commit": an.get("short"), "detail": rk["detail"]})
            for k in an.get("change_kinds") or []:
                kinds[k["kind"]] += 1
    return {"risk_counts": dict(risks), "high_risks": high[:6],
            "change_kinds": dict(kinds)}


def render(out):
    lines = []
    for r in out["repos"]:
        lines.append("== %s ==" % (r.get("name") or r.get("path")))
        if r.get("verify"):
            lines.append("验证命令: " + " / ".join(r["verify"]))
        for an in r["commits"]:
            if an.get("error"):
                lines.append("  %s  %s" % (an.get("short"), an["error"]))
                continue
            kinds = "、".join(k["kind"] for k in an["change_kinds"]) or "未判定"
            lines.append("  %s  %s" % (an.get("short"), an.get("subject")))
            lines.append("    性质: %s | %d 文件 +%d/-%d"
                         % (kinds, an["files"], an["insertions"], an["deletions"]))
            if not an["message_signal"]["usable"]:
                lines.append("    [!] message 不可用: %s —— 结论只能来自 diff"
                             % an["message_signal"]["reason"])
            shown_ctx = []
            for p, ctxs in (an.get("hunk_contexts") or {}).items():
                for c in ctxs[:1]:
                    shown_ctx.append("%s @ %s" % (p.split("/")[-1], c))
            if shown_ctx:
                lines.append("    改动位置: " + "; ".join(shown_ctx[:3]))
            if an["new_symbols"]:
                lines.append("    新增符号: " + ", ".join(
                    "%s(%s)" % (n, k) for n, k in an["new_symbols"][:6]))
            if an["signature_changes"]:
                lines.append("    签名变化: " + "; ".join(
                    "%s %s→%s" % (s["name"], s["old_params"], s["new_params"])
                    for s in an["signature_changes"][:3]))
            for ia in an["impact"][:4]:
                lines.append("    影响面: %s 共 %d 处引用，其中 %d 处在未改动文件（%d 个文件）"
                             % (ia["symbol"], ia["refs_total"], ia["refs_outside_change"],
                                ia["ref_files_outside"]))
            for rk in an["risks"]:
                lines.append("    [%s] %s: %s" % (rk["level"], rk["code"], rk["detail"]))
            for sp in an.get("sibling_patterns") or []:
                lines.append("    惯例: " + sp["note"])
            for q in an["questions"][:3]:
                lines.append("    ? " + q)
        lines.append("")
    if out.get("warnings"):
        lines.append("提示:")
        for w in out["warnings"]:
            lines.append("  [!] " + w)
    return "\n".join(lines)


if __name__ == "__main__":
    sys.exit(main())
