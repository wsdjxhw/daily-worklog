#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""静态分析层：为每日 review 准备素材，而不是替 review 下结论。

分工说明
--------
collect.py  负责「发生了什么」——提交、文件、增删行数。
analyze.py  负责「按什么顺序看、看哪里、看完能主张什么」。
SKILL.md    负责「怎么判断」——把线索判成问题、需确认，或放行。

为什么不再输出「风险」
----------------------
早期版本直接把规则命中（删了 try/catch、改了签名、动了迁移脚本）写成
`risks[].level = high`，报告里就成了「存在高危风险」。这是把**线索**当
**结论**用：命中规则只说明「这里值得看一眼」，说明不了「这里有问题」。

所以现在输出的是 `signals`：
  - `priority`  审查优先级，不是严重程度。high 只表示「先看这条」
  - `shows`     这条线索能证明什么
  - `not_shows` 它证明不了什么（必须写，防止下游脑补）
  - `check`     怎么花一分钟核实
  - `is_finding` 恒为 false —— signal 永远不是 finding，finding 必须由人补上判断

另外三项是原有字段撑不起来的：
  - `coverage` 审到了什么、哪里是盲区（截断、无 diff、grep 超预算）
  - `themes`   跨 commit 的机械聚类，供日报归纳主线，而不是逐条列文件
  - `verify`   验证命令 + 执行状态。默认 `not_run`，脚本不执行任何测试

它仍然不判断代码对不对。正确性只有跑起来才知道。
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

import paths

VERSION = "0.2.0"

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
    """解析 -U0 patch → {path: {status, added[], added_at[], removed[], removed_at[], contexts[]}}

    added_at / removed_at 与 added / removed 等长，存的是文件内的行号，
    这样线索能给到「哪个文件第几行」，而不是只报文件名。
    """
    files = {}
    cur = None
    old_path = None
    new_lineno = 0
    old_lineno = 0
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
                cur = files.setdefault(path, {"added": [], "added_at": [],
                                              "removed": [], "removed_at": [],
                                              "contexts": [], "status": "修改"})
                if pending:
                    cur["status"] = pending
            continue
        if line.startswith("@@"):
            if cur is None:
                continue
            hm = re.match(r"@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@", line)
            if hm:
                old_lineno, new_lineno = int(hm.group(1)), int(hm.group(2))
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
            cur["added_at"].append(new_lineno)
            new_lineno += 1
        elif line.startswith("-") and not line.startswith("---"):
            cur["removed"].append(line[1:])
            cur["removed_at"].append(old_lineno)
            old_lineno += 1
        elif line.startswith(" "):
            new_lineno += 1
            old_lineno += 1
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


# ---------------------------------------------------------------- 审查线索

# 每条线索都带「能证明什么 / 证明不了什么 / 怎么核实」。
# priority 是**审查顺序**，不是严重程度：high 只表示先看这条。
# 报告里把 priority 写成「高危」就是误用，SKILL.md 有对应的禁用表述。
SIGNAL_SPECS = {
    "signature_changed_callers_not_updated": {
        "title": "签名变更后仍有调用点未跟改",
        "priority": "high",
        "shows": "被改符号的参数列表发生了变化；仓库里还有其他文件调用它，"
                 "而这些文件不在本次提交里",
        "not_shows": "这些调用点是否真的会失败。静态类型语言通常在编译期就报错，"
                     "动态类型语言要运行到那一行才暴露；重载、默认值、可变参数"
                     "也可能把它兜住",
        "check": "编译或跑一次最小用例；或打开列出的文件核对调用处的实参个数",
    },
    "removed_error_handling": {
        "title": "删除了含异常/空值判断的行",
        "priority": "high",
        "shows": "被删除的行里出现 catch / except / null 判断 / guard 之类结构",
        "not_shows": "错误处理是否变弱。可能收敛到上层统一拦截（全局异常处理器、"
                     "框架中间件），也可能这段分支本来就走不到",
        "check": "往调用链上层找一层，看有没有统一处理；找不到就问作者",
    },
    "schema_changed": {
        "title": "改动了表结构 / 迁移脚本",
        "priority": "high",
        "shows": "本次提交涉及 SQL 或迁移目录下的文件",
        "not_shows": "是否需要回滚脚本、是否兼容存量数据、上线窗口怎么排。"
                     "这些都在 diff 之外",
        "check": "确认有没有对应的 down 迁移；确认新增列是否允许 NULL 或带默认值",
    },
    "auth_changed": {
        "title": "改动涉及鉴权 / 权限路径",
        "priority": "medium",
        "shows": "改动文件路径命中 auth / security / permission / session 一类命名",
        "not_shows": "权限是放宽了还是收紧了、越权场景有没有覆盖",
        "check": "对比改动前后的判断条件；跑权限相关的已有用例",
    },
    "dependency_changed": {
        "title": "依赖清单变动",
        "priority": "medium",
        "shows": "package.json / pom.xml / requirements 一类文件被改动",
        "not_shows": "是否引入已知漏洞、是否和现有版本冲突、锁文件是否同步更新",
        "check": "确认锁文件有没有一起改；跑一次完整构建",
    },
    "no_test_touched": {
        "title": "本次提交没有测试文件变动",
        "priority": "low",
        "shows": "本次提交的文件列表里没有测试路径",
        "not_shows": "是否缺少测试覆盖。可能已有用例覆盖了这个行为，"
                     "也可能这个仓库根本没有测试体系",
        "check": "在测试目录里搜一下相关符号，有命中就不算缺口",
    },
    "debug_output_left": {
        "title": "新增行里出现调试输出",
        "priority": "medium",
        "shows": "新增行含 print / console.log / System.out 一类输出调用",
        "not_shows": "是不是忘了删。CLI 工具、脚本、批处理任务本来就用标准输出交互",
        "check": "看输出内容是不是临时变量或中文调试语；看同文件原本有没有日志调用",
    },
    "commented_out_code": {
        "title": "新增了疑似注释掉的代码",
        "priority": "low",
        "shows": "新增行以注释符开头且带语句结构（分号、括号、赋值）",
        "not_shows": "是否该删。可能是留作切换开关，也可能是忘了清理",
        "check": "看这段代码有没有对应的 TODO；问作者是否还要用",
    },
    "todo_added": {
        "title": "新增 TODO / FIXME 注释",
        "priority": "low",
        "shows": "新增行含 TODO / FIXME / HACK / 临时 一类标记",
        "not_shows": "是否是本次留下的技术债，也可能只是标注了既有问题",
        "check": "看注释指向的问题是否已在本提交里处理",
    },
    "hardcoded_endpoint": {
        "title": "新增硬编码地址或绝对路径",
        "priority": "low",
        "shows": "新增行里有非 localhost 的 URL、IP 或本机绝对路径",
        "not_shows": "是否是问题。测试夹具、示例代码、默认配置里出现地址是正常的",
        "check": "看这段代码是否会在生产路径上执行；确认有没有配置项可替代",
    },
    "net_deletion": {
        "title": "改动以删除为主",
        "priority": "low",
        "shows": "删除行数明显多于新增行数",
        "not_shows": "删掉的是死代码、重复实现，还是整块功能",
        "check": "看被删符号还有没有引用；确认对应功能是否另有实现",
    },
    "large_single_file": {
        "title": "单文件改动量偏大",
        "priority": "low",
        "shows": "某一个文件的增删行数合计超过 400",
        "not_shows": "改动质量。大改动可能是合理的重构，也可能夹带了无关修改",
        "check": "看是否混入了格式化、重排、无关文件的改动",
    },
    "many_files": {
        "title": "单个提交涉及文件较多",
        "priority": "low",
        "shows": "一个提交改了超过 15 个文件",
        "not_shows": "提交粒度是否合理。跨模块的机械改名也会命中这条",
        "check": "看这些文件是否属于同一件事；不相关的话建议拆分提交",
    },
}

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


def make_signal(code, detail, locations=None):
    """线索统一结构。is_finding 恒为 False：线索不是结论。"""
    spec = SIGNAL_SPECS.get(code, {})
    locs = []
    for item in locations or []:
        p = item[0] if isinstance(item, (tuple, list)) else item
        ln = item[1] if isinstance(item, (tuple, list)) and len(item) > 1 else None
        loc = {"file": p}
        if ln:
            loc["line"] = ln
        if loc not in locs:
            locs.append(loc)
        if len(locs) >= 4:
            break
    return {
        "code": code,
        "title": spec.get("title", code),
        "priority": spec.get("priority", "low"),
        "detail": detail,
        "locations": locs,
        "shows": spec.get("shows", ""),
        "not_shows": spec.get("not_shows", ""),
        "check": spec.get("check", ""),
        "is_finding": False,
    }


def collect_signals(commit_files, kinds, signature_changes, callers_not_updated,
                    total_ins, total_del, repo, has_tests=True):
    """把 diff 形状翻译成待审查的线索。这里只标「值得看什么」，不标「有什么问题」。"""
    signals = []
    paths = list(commit_files.keys())
    kind_set = set(kinds.values())
    scan_kinds = {"source", "test", "schema", "auth", "other"}

    if "source" in kind_set and "test" not in kind_set and has_tests is not False:
        src = [p for p in paths if kinds[p] == "source"]
        signals.append(make_signal(
            "no_test_touched",
            "改了 %d 个源码文件，本次提交没有测试文件变动" % len(src),
            [(p, None) for p in src]))
    if "schema" in kind_set:
        sch = [p for p in paths if kinds[p] == "schema"]
        signals.append(make_signal("schema_changed",
                                   "涉及表结构/迁移文件: " + ", ".join(sch[:3]),
                                   [(p, None) for p in sch]))
    if "auth" in kind_set:
        au = [p for p in paths if kinds[p] == "auth"]
        signals.append(make_signal("auth_changed",
                                   "涉及鉴权/权限相关路径: " + ", ".join(au[:3]),
                                   [(p, None) for p in au]))
    if "dependency" in kind_set:
        dep = [p for p in paths if kinds[p] == "dependency"]
        signals.append(make_signal("dependency_changed",
                                   "依赖清单变动: " + ", ".join(dep[:3]),
                                   [(p, None) for p in dep]))

    for sc in signature_changes:
        pending = callers_not_updated.get(sc["name"], 0)
        if pending:
            signals.append(make_signal(
                "signature_changed_callers_not_updated",
                "%s 的参数从 %s 变成 %s；仓库里有 %d 个文件调用它，但本次没有修改"
                % (sc["name"], sc["old_params"] or "?", sc["new_params"] or "?", pending),
                [(sc.get("file"), sc.get("line"))]))

    debug_hits, todo_hits, comment_hits, hard_hits = [], [], [], []
    error_removed = []
    for path, fd in commit_files.items():
        if kinds.get(path) not in scan_kinds:
            continue          # 文档、依赖清单里的字符串不算代码线索
        added_at = fd.get("added_at") or []
        cli = path.endswith(".py") and is_cli_entry(repo, path)
        for idx, line in enumerate(fd["added"]):
            ln = added_at[idx] if idx < len(added_at) else None
            if RE_DEBUG_OUTPUT.search(line) and not cli:
                debug_hits.append((path, ln))
            if RE_TODO.search(line):
                todo_hits.append((path, ln))
            if RE_COMMENTED_CODE.match(line) and len(line) > 20:
                comment_hits.append((path, ln))
            if RE_HARDCODED.search(line):
                hard_hits.append((path, ln))
        removed_at = fd.get("removed_at") or []
        per_file = 0
        for idx, line in enumerate(fd["removed"]):
            if RE_ERROR_HANDLING_REMOVE.search(line):
                # 一个文件里删了整段 try/catch，不必把每一行都列出来
                if per_file < 2:
                    ln = removed_at[idx] if idx < len(removed_at) else None
                    error_removed.append((path, ln))
                per_file += 1

    if error_removed:
        files_n = len({p for p, _ in error_removed})
        signals.append(make_signal(
            "removed_error_handling",
            "删除的行里含异常/空值判断结构，涉及 %d 个文件" % files_n,
            error_removed))
    if debug_hits:
        signals.append(make_signal("debug_output_left",
                                   "新增 %d 处调试输出" % len(debug_hits), debug_hits))
    if todo_hits:
        signals.append(make_signal("todo_added",
                                   "新增 %d 处 TODO/FIXME 类标记" % len(todo_hits), todo_hits))
    if comment_hits:
        signals.append(make_signal("commented_out_code",
                                   "新增 %d 行疑似注释掉的代码" % len(comment_hits),
                                   comment_hits))
    if hard_hits:
        signals.append(make_signal("hardcoded_endpoint",
                                   "新增行里出现 %d 处地址/绝对路径" % len(hard_hits),
                                   hard_hits))
    if total_del > total_ins * 2 and total_del >= 30:
        signals.append(make_signal(
            "net_deletion",
            "删除 %d 行、新增 %d 行，以删为主" % (total_del, total_ins)))
    big = [(p, None) for p, fd in commit_files.items()
           if len(fd["added"]) + len(fd["removed"]) >= 400]
    if big:
        signals.append(make_signal("large_single_file",
                                   "单文件改动超过 400 行", big))
    if len(paths) > 15:
        signals.append(make_signal("many_files",
                                   "一个提交改了 %d 个文件" % len(paths)))

    order = {"high": 0, "medium": 1, "low": 2}
    signals.sort(key=lambda s: order.get(s["priority"], 3))
    return signals


# ---------------------------------------------------------------- 审查覆盖

def build_coverage(files, kinds, budget_hit, truncated_files=None):
    """审到了什么、哪里是盲区。review 报告必须能回答这个问题。"""
    truncated_files = {p.replace(os.sep, "/") for p in (truncated_files or [])}
    reviewed, no_diff, truncated, not_code = [], [], [], []
    for path, fd in files.items():
        norm = path.replace(os.sep, "/")
        total = len(fd["added"]) + len(fd["removed"])
        if total == 0:
            no_diff.append(path)
        elif norm in truncated_files:
            truncated.append(path)
        elif kinds.get(path) in ("docs", "dependency"):
            not_code.append(path)
        else:
            reviewed.append(path)
    notes = []
    if no_diff:
        notes.append("%d 个文件没有可解析的增删行（二进制、纯重命名或仅改权限），"
                     "内容未审" % len(no_diff))
    if truncated:
        notes.append("%d 个文件被采集的字符上限截断，只看到片段开头，"
                     "不能据此判断完整意图" % len(truncated))
    if not_code:
        notes.append("%d 个文件属于文档或依赖清单，未做代码级审查" % len(not_code))
    if budget_hit:
        notes.append("调用点统计超出时间预算，部分符号的影响面没有算完")
    return {
        "reviewed_count": len(reviewed),
        "reviewed_files": reviewed,
        "no_diff_files": no_diff[:6],
        "truncated_files": truncated[:6],
        "not_code_files": not_code[:6],
        "grep_budget_exhausted": bool(budget_hit),
        "scope": "只覆盖 diff 的新增与删除行（-U0），不含未改动的上下文与函数体全貌",
        "notes": notes,
    }


def merge_coverage(items):
    """把各 commit 的覆盖情况汇总成仓库级，供 review 报告写「覆盖与盲区」"""
    items = [c for c in items if c]
    if not items:
        return {}

    def uniq(seq):
        out = []
        for x in seq:
            if x not in out:
                out.append(x)
        return out

    reviewed, no_diff, truncated, not_code, notes = [], [], [], [], []
    budget = False
    for c in items:
        reviewed += c.get("reviewed_files") or []
        no_diff += c.get("no_diff_files") or []
        truncated += c.get("truncated_files") or []
        not_code += c.get("not_code_files") or []
        notes += c.get("notes") or []
        budget = budget or c.get("grep_budget_exhausted")
    reviewed, no_diff = uniq(reviewed), uniq(no_diff)
    truncated, not_code = uniq(truncated), uniq(not_code)
    return {
        "reviewed_count": len(reviewed),
        "reviewed_files": reviewed[:12],
        "no_diff_files": no_diff[:8],
        "truncated_files": truncated[:8],
        "not_code_files": not_code[:8],
        "grep_budget_exhausted": budget,
        "notes": uniq(notes),
        "scope": "只覆盖 diff 的新增与删除行（-U0），不含未改动的上下文与函数体全貌",
    }


# ---------------------------------------------------------------- 主题聚类

SRC_ROOT_SEGS = {"src", "main", "test", "tests", "java", "kotlin", "scala",
                 "python", "lib", "source", "sources"}
TLD_SEGS = {"com", "org", "net", "io", "cn", "dev", "app"}


def module_key(path):
    """把文件路径压成一个模块标识，用来跨 commit 归并主题。"""
    d = os.path.dirname(path.replace("\\", "/"))
    if not d:
        return "(仓库根)"
    parts = [x for x in d.split("/") if x]
    i = 0
    while i < len(parts) and parts[i].lower() in SRC_ROOT_SEGS:
        i += 1
    rest = parts[i:]
    while len(rest) > 1 and rest[0].lower() in TLD_SEGS:
        rest = rest[1:]
    return "/".join(rest) if rest else parts[-1]


def _theme_label(mod_lists):
    """按「有多少个 commit 碰到这个模块」排序，而不是按 de-dupe 后的并集计数。

    并集会把重复元素吃掉，导致所有模块计数都是 1，标签顺序随 set 的哈希顺序漂移。
    """
    score = collections.Counter()
    for mods in mod_lists:
        for seg in {m.split("/")[-1] for m in mods}:
            if seg == "(仓库根)":
                continue          # 根目录文件不构成主题名
            score[seg] += 1
    return "、".join(s for s, _ in score.most_common(2)) or "(未识别模块)"


def group_themes(commit_infos):
    """把同一天多个 commit 按改动模块与公共符号聚类。

    这是机械归并，只回答「哪几个提交明显在改同一块东西」，
    回答不了「它们合起来讲了一件什么事」——后者要人来归纳。
    """
    n = len(commit_infos)
    if n == 0:
        return []
    mods, syms = [], []
    for an in commit_infos:
        mods.append({module_key(p) for p in (an.get("paths") or [])})
        syms.append({name for name, _ in (an.get("new_symbols") or [])}
                    | {sc["name"] for sc in (an.get("signature_changes") or [])})

    parent = list(range(n))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for i in range(n):
        for j in range(i + 1, n):
            if (mods[i] & mods[j]) or (syms[i] & syms[j]):
                ri, rj = find(i), find(j)
                if ri != rj:
                    parent[rj] = ri

    buckets = collections.defaultdict(list)
    for i in range(n):
        buckets[find(i)].append(i)

    themes = []
    for idxs in buckets.values():
        keys, shared = set(), set()
        members = []
        for i in idxs:
            keys |= mods[i]
            shared |= syms[i]
            members.append(mods[i])
        themes.append({
            "label": _theme_label(members),
            "modules": sorted(keys)[:6],
            "commits": [commit_infos[i].get("short") for i in idxs],
            "commit_count": len(idxs),
            "shared_symbols": sorted(shared)[:6],
            "is_single": len(idxs) == 1,
            "insertions": sum(commit_infos[i].get("insertions") or 0 for i in idxs),
            "deletions": sum(commit_infos[i].get("deletions") or 0 for i in idxs),
        })
    themes.sort(key=lambda t: (-t["commit_count"], t["label"]))
    for i, t in enumerate(themes, 1):
        t["id"] = i
    return themes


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


def analyze_commit(repo, commit, budget, has_tests=True, truncated_files=None):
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
        added_at = fd.get("added_at") or []
        removed_map = {}
        for line in fd["removed"]:
            for kind, name in symbols_in_line(line, ext):
                if not in_test:
                    removed_symbols.setdefault(name, kind)
                sig = signature_of(line, name)
                if sig:
                    removed_map[name] = sig
        for idx, line in enumerate(fd["added"]):
            ln = added_at[idx] if idx < len(added_at) else None
            for kind, name in symbols_in_line(line, ext):
                if in_test:
                    test_symbols.append(name)
                else:
                    new_symbols.setdefault(name, kind)
                sig = signature_of(line, name)
                if sig and name in removed_map:
                    old, new = normalize_params(removed_map[name]), normalize_params(sig)
                    if old != new:
                        sig_pairs.append({"name": name, "file": path, "line": ln,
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

    signals = collect_signals(files, kinds, sig_pairs, callers_not_updated, ins, dele,
                              repo, has_tests=has_tests)
    change_kinds = infer_change_kinds(files, kinds, new_symbols, removed_symbols,
                                      sig_pairs, ins, dele)
    coverage = build_coverage(files, kinds, budget_hit, truncated_files)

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
        "paths": sorted(files)[:30],
        "signals": signals,
        "coverage": coverage,
        "change_kinds": change_kinds,
        "grep_budget_exhausted": budget_hit,
    }


STATIC_LANGS = {".java", ".kt", ".kts", ".scala", ".cs", ".fs", ".go", ".rs",
                ".swift", ".c", ".cc", ".cpp", ".h", ".hpp", ".m", ".mm", ".dart"}
DYNAMIC_LANGS = {".py", ".pyi", ".js", ".jsx", ".mjs", ".cjs", ".vue", ".svelte",
                 ".rb", ".php", ".lua", ".pl"}
TYPED_JS = {".ts", ".tsx"}


def lang_trait(path):
    """语言决定了「调用点没跟改」在什么时候爆炸。

    Java 没有默认参数，C# 有 optional，Python 要到运行到那一行才报错。
    问句必须按语言分开，否则会问出「Java 靠默认参数兼容吗」这种外行问题。
    """
    ext = os.path.splitext(path or "")[1].lower()
    if ext in STATIC_LANGS:
        return "static"
    if ext in TYPED_JS:
        return "typed-js"
    if ext in DYNAMIC_LANGS:
        return "dynamic"
    return "unknown"


def questions_for(an):
    """把线索翻译成具体问题。

    只问「线索指向的、本人一句话能答清的」事，不生成万能问句。
    每个问题都要能指到某个文件或某次提交，指不到就不问。
    """
    qs, seen = [], set()

    def add(q):
        if q not in seen:
            seen.add(q)
            qs.append(q)

    for sig in an.get("signals") or []:
        code = sig["code"]
        locs = sig.get("locations") or []
        where = ""
        if locs:
            f = locs[0]["file"].replace("\\", "/")
            where = f.split("/")[-1]
            if locs[0].get("line"):
                where += ":%d" % locs[0]["line"]

        if code == "signature_changed_callers_not_updated":
            for sc in (an.get("signature_changes") or [])[:2]:
                trait = lang_trait(sc.get("file"))
                samples = []
                for ia in an.get("impact") or []:
                    if ia["symbol"] == sc["name"]:
                        samples = [f.split("/")[-1] for f in ia["sample_files"][:2]]
                        break
                tg = "、".join(samples) or "其他未改动的文件"
                if trait == "static":
                    add("`%s` 从 %s 改成 %s 后，%s 里的调用还缺实参 —— "
                        "编译一次就会报错。是这次没改完，还是有重载版本兜住了？"
                        % (sc["name"], sc["old_params"], sc["new_params"], tg))
                elif trait == "typed-js":
                    add("`%s` 的参数变了，%s 没有跟改 —— 开了 strict 的话编译期会报错，"
                        "如果调用处传的是 any 就会漏到运行时。哪种情况？"
                        % (sc["name"], tg))
                elif trait == "dynamic":
                    add("`%s` 从 %s 改成 %s，%s 里的调用没有跟改 —— "
                        "这种要执行到那一行才会报错。那条路径跑过了吗？"
                        % (sc["name"], sc["old_params"], sc["new_params"], tg))
                else:
                    add("`%s` 的参数变了，%s 里的调用没有跟改。"
                        "这个调用路径验证过吗？" % (sc["name"], tg))

        elif code == "removed_error_handling":
            add("%s 里被删掉的异常/空值判断，是收敛到上层统一处理了，"
                "还是这个分支现在走不到了？" % (where or "这次提交"))
        elif code == "schema_changed":
            add("这次动了表结构，有配套的回滚脚本吗？存量数据是兼容的还是要回填？")
        elif code == "debug_output_left":
            add("%s 新增的输出是排查时留着，还是提测前要删掉？" % (where or "这几处新增行"))
        elif code == "hardcoded_endpoint":
            add("%s 里的地址是写死的，后面要挪到配置里吗？" % (where or "新增行"))
        elif code == "net_deletion":
            add("这次以删除为主（-%s/+%s），删掉的是死代码、重复实现，还是整块功能？"
                % (an.get("deletions"), an.get("insertions")))
        elif code == "no_test_touched":
            add("仓库里已有测试，本次没动 —— 是这次改动能被既有用例覆盖，"
                "还是只做了手工验证？")
        elif code == "commented_out_code":
            add("%s 里注释掉的那段是准备回滚用的吗？如果是临时的，提测前清掉比较好。"
                % (where or "新增行"))

    # 影响面：只在「引用多、且完全没有测试引用」时才值得问
    for ia in (an.get("impact") or [])[:3]:
        if ia["refs_outside_change"] >= 3 and ia["in_tests"] == 0:
            add("`%s` 在 %d 个本次未改动的文件里被引用（%s），没有任何测试引用它 —— "
                "这些调用方现在还在用吗？"
                % (ia["symbol"], ia["ref_files_outside"],
                   "、".join(f.split("/")[-1] for f in ia["sample_files"][:2])))
    return qs[:6]


# ---------------------------------------------------------------- 主流程

def default_data_dir():
    """和采集器同一套规则，见 paths.py（仓库同级 <repo>-worklog 优先）。"""
    return paths.resolve_data_dir(None)


def pick_evidence(data_dir, date_str):
    """按日期文件夹找采集证据；没指定日期就取最新的那一天。"""
    if date_str:
        cand = paths.evidence_path(data_dir, date_str, "code")
        if os.path.isfile(cand):
            return cand
    if not os.path.isdir(data_dir):
        return None
    for name in sorted(os.listdir(data_dir), reverse=True):
        if not paths._looks_like_day(name):
            continue
        cand = paths.evidence_path(data_dir, name, "code")
        if os.path.isfile(cand):
            return cand
    return None


def main():
    ap = argparse.ArgumentParser(
        description="为每日 review 准备素材：主题归类、审查线索、覆盖范围、验证命令")
    ap.add_argument("--evidence", help="采集证据 JSON，默认取 <产物目录> 里最新一天的采集证据.json")
    ap.add_argument("--date", help="指定日期 YYYY-MM-DD")
    ap.add_argument("--data-dir", help="产物目录（默认与仓库同级的 worklog/）")
    ap.add_argument("--merge", action="store_true",
                    help="把分析结果写回证据 JSON（供 guard 校验与后续复用）")
    ap.add_argument("--summary", action="store_true", help="输出可读摘要")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    ap.add_argument("--digest", action="store_true",
                    help="输出紧凑摘要（含已保存的 diff 行与全部报告所需字段），"
                         "写报告时用它替代整读采集证据.json；"
                         "单独使用（不带 --merge/--summary）时直接读已合并的证据文件，不重新分析")
    args = ap.parse_args()

    # Windows 控制台默认 GBK，中文输出会变乱码；统一强制 UTF-8（与 collect.py/ledger.py 同款）
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except AttributeError:
        pass

    data_dir = paths.resolve_data_dir(args.data_dir)
    ev_path = args.evidence or pick_evidence(data_dir, args.date)
    if not ev_path or not os.path.isfile(ev_path):
        print("找不到采集证据，请先运行 collect.py --save", file=sys.stderr)
        return 1

    if args.digest and not args.merge and not args.summary:
        with open(ev_path, encoding="utf-8") as f:
            print(render_digest(json.load(f)))
        return 0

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
        cmds = detect_verify(path)
        r["verify"] = {
            "commands": cmds,
            "state": "not_run",
            "note": ("以上命令从工程文件推断，本次没有执行任何测试。"
                     "跑没跑、通没通只有你的终端知道——报告里不许写成「已验证」。"
                     if cmds else
                     "没能从工程文件推出测试命令，本次无法验证。"),
        }
        has_tests = repo_has_tests(path)
        r["has_tests"] = has_tests
        if has_tests is False:
            r["notes"] = ["仓库内未发现测试文件，所以「本次没动测试」这条线索不成立"]
        truncated = (ev.get("privacy") or {}).get("code_truncated_files") or []
        for c in repo.get("commits", []):
            an = analyze_commit(path, c, budget, has_tests=has_tests,
                                truncated_files=truncated)
            an["questions"] = questions_for(an)
            an["short"] = c.get("short")
            an["hash"] = c.get("hash")
            if an.get("grep_budget_exhausted"):
                out["warnings"].append("调用点统计超出时间预算，%s 起的部分只做了符号与线索分析"
                                       % (an.get("short") or ""))
            r["commits"].append(an)
        r["themes"] = group_themes([a for a in r["commits"] if not a.get("error")])
        r["coverage"] = merge_coverage([a.get("coverage") for a in r["commits"]
                                        if a.get("coverage")])
        out["repos"].append(r)

    out["summary"] = summarize(out)

    if args.merge:
        by_hash = {}
        for r in out["repos"]:
            for an in r["commits"]:
                by_hash[an.get("hash")] = an
        # 仓库级信息（验证命令、主题、覆盖范围）也写回，
        # 否则报告里引用了 themes 或 verify 时，guard 对不上证据
        by_path = {r.get("path"): r for r in out["repos"]}
        for repo in ev.get("repos", []):
            meta = by_path.get(repo.get("path")) or {}
            for key in ("verify", "themes", "coverage"):
                if meta.get(key):
                    repo[key] = meta[key]
            for c in repo.get("commits", []):
                an = by_hash.get(c.get("hash"))
                if an:
                    c["analysis"] = an
        ev["analysis"] = out["summary"]
        with open(ev_path, "w", encoding="utf-8") as f:
            json.dump(ev, f, ensure_ascii=False, indent=2)
        out["merged_into"] = ev_path

    if args.digest:
        # --merge 时 ev 已含本轮分析；否则重读文件里的既有分析（可能为空，render_digest 会标注）
        if args.merge:
            print(render_digest(ev))
        else:
            with open(ev_path, encoding="utf-8") as f:
                print(render_digest(json.load(f)))
        return 0

    if args.summary:
        print(render(out))
    else:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def summarize(out):
    signals = collections.Counter()
    kinds = collections.Counter()
    themes, ask_first = [], []
    total_commits = 0
    for r in out["repos"]:
        total_commits += len(r.get("commits") or [])
        for t in r.get("themes") or []:
            themes.append({"repo": r.get("name"), "label": t["label"],
                           "commits": t["commits"], "commit_count": t["commit_count"]})
        for an in r.get("commits") or []:
            for sg in an.get("signals") or []:
                signals[sg["code"]] += 1
                if sg["priority"] == "high":
                    ask_first.append({"commit": an.get("short"),
                                      "title": sg["title"],
                                      "detail": sg["detail"]})
            for k in an.get("change_kinds") or []:
                kinds[k["kind"]] += 1
    return {
        "commits": total_commits,
        "signal_counts": dict(signals),
        "ask_first": ask_first[:6],
        "change_kinds": dict(kinds),
        "themes": themes[:8],
        "note": "signal 是审查线索，不是问题清单。"
                "问题必须由审查者补上依据后自行判定，工具不做这个判断。",
    }


def _dg_short(v, n=80):
    """压成单行并截断，只用于 digest 展示，不改变证据本身"""
    v = " ".join(str(v).split())
    return v if len(v) <= n else v[:n - 1] + "…"


def render_digest(ev):
    """采集证据.json 的紧凑重排：一屏给出写报告所需的全部字段（含已保存的 diff 行），
    供模型替代整读证据文件。内容全部来自证据本身，不新增信息、不重复样板字段。"""
    L = []
    totals = ev.get("totals") or {}
    pv = ev.get("privacy") or {}
    lim = (pv.get("limits") or {}).get("max_patch_chars")
    ts = ev.get("tech_stack") or {}
    mods = ev.get("modules") or []

    for repo in ev.get("repos", []):
        name = repo.get("name") or repo.get("path") or "?"
        head = "== DIGEST %s" % name
        if repo.get("branch"):
            head += " (%s)" % repo["branch"]
        head += " %s | %s commits | +%s/-%s | %s files(新增%s)" % (
            ev.get("date"), totals.get("commits"), totals.get("insertions"),
            totals.get("deletions"), totals.get("files"), totals.get("new_files"))
        L.append(head)
        if ts.get("languages"):
            L.append("语言: " + " ".join("%s×%s" % (a, b) for a, b in ts["languages"]))
        if mods:
            L.append("模块: " + " ".join("%s×%s" % (a, b) for a, b in mods))
        L.append("privacy: code_included=%s | omitted=%s | masked=%s | truncated=%s | chars=%s%s"
                 % (pv.get("code_included"), pv.get("code_omitted_files") or [],
                    pv.get("secret_masked_files") or [],
                    pv.get("code_truncated_files") or [],
                    pv.get("code_chars_total"), ("/%s" % lim) if lim else ""))
        v = repo.get("verify") or {}
        L.append("verify[%s]: %s" % (v.get("state"), _dg_short(v.get("note") or "", 120)))
        if v.get("commands"):
            L.append("verify_commands(建议,未运行): " + " / ".join(v["commands"]))
        th = repo.get("themes") or []
        if th:
            L.append("themes(机械聚类): " + " | ".join(
                "%s←%s" % (x.get("label"), ",".join(x.get("commits") or [])) for x in th))
        unc = repo.get("uncommitted") or {}
        if unc.get("files"):
            today = [f["path"] for f in unc["files"] if f.get("modified_today")]
            rest = [f["path"] for f in unc["files"] if not f.get("modified_today")]
            L.append("工作区快照(≠今日产出): 共%d个, 今日改动=%d%s, 其余: %s" % (
                len(unc["files"]), len(today),
                (" -> " + " | ".join(today)) if today else "",
                " | ".join(rest) or "无"))
        if repo.get("unpushed"):
            L.append("unpushed: " + ",".join(repo["unpushed"]))
        for note in ev.get("notes") or []:
            L.append("note: " + _dg_short(note, 120))
        for w in ev.get("warnings") or []:
            L.append("警告: " + _dg_short(w, 160))
        if not any(c.get("analysis") for c in repo.get("commits", [])):
            L.append("分析: 证据未合并（先跑 analyze.py --summary --merge），"
                     "themes/signals/questions 暂缺")

        for c in repo.get("commits", []):
            an = c.get("analysis") or {}
            L.append("")
            L.append("[%s] %s %s" % (c.get("short"),
                     (c.get("time") or "")[11:16], c.get("subject")))
            ch = c.get("changes") or []
            if ch:
                L.append("  files: " + " | ".join(
                    "%s %s +%s/-%s" % (x.get("status"), x.get("path"),
                                       x.get("insertions"), x.get("deletions"))
                    for x in ch))
            kinds = an.get("change_kinds") or []
            if kinds:
                L.append("  kinds: " + ", ".join(
                    x.get("kind") for x in kinds if x.get("kind")))
            ns = an.get("new_symbols") or []
            rs = an.get("removed_symbols") or []
            if ns or rs:
                sym = []
                if ns:
                    sym.append("+" + ",".join(s for s, _ in ns))
                if rs:
                    sym.append("-" + ",".join(s for s, _ in rs))
                L.append("  symbols: " + " ".join(sym))
            sc = an.get("signature_changes") or []
            if sc:
                L.append("  signature: " + " | ".join(
                    _dg_short(json.dumps(x, ensure_ascii=False), 140) for x in sc))
            hc = an.get("hunk_contexts") or {}
            if hc:
                parts = []
                for k, ctx in hc.items():
                    if isinstance(ctx, list):
                        ctx = ctx[0] if ctx else ""
                    parts.append("%s@%s" % (os.path.basename(k), _dg_short(ctx, 70)))
                L.append("  contexts: " + " | ".join(parts))
            imp = an.get("impact") or []
            if imp:
                L.append("  impact(引用关系,同名符号可能误报): " + " | ".join(
                    "%s %srefs/%s文件未改/%stests" % (
                        x.get("symbol"), x.get("refs_total"),
                        x.get("ref_files_outside"), x.get("in_tests"))
                    for x in imp))
            for sg in an.get("signals") or []:
                locs = ",".join(os.path.basename(l.get("file", "?"))
                                for l in sg.get("locations") or [])
                L.append("  signal[%s][%s] %s @%s" % (
                    sg.get("priority"), sg.get("code"),
                    _dg_short(sg.get("detail") or sg.get("title"), 110), locs))
            for q in an.get("questions") or []:
                L.append("  question: " + _dg_short(q, 200))
            cov = an.get("coverage") or {}
            if cov.get("truncated_files"):
                L.append("  truncated: " + ",".join(cov["truncated_files"]))
            al_total = sum(len(x.get("added_lines") or []) for x in ch)
            if al_total:
                L.append("  diff(%d行新增,采集时已脱敏限量):" % al_total)
                for x in ch:
                    for ln in x.get("added_lines") or []:
                        L.append("   + " + ln)

    if not ev.get("repos"):
        L.append("(证据里没有仓库数据)")
    L.append("")
    L.append("-- digest 结束：以上即采集证据.json 的报告所需全集"
             "（diff 行为采集时保存的上限内片段，截断文件已在 privacy.truncated 声明）。")
    return "\n".join(L)


PRIORITY_LABEL = {"high": "先看", "medium": "留意", "low": "低"}


def render(out):
    lines = []
    for r in out["repos"]:
        lines.append("== %s ==" % (r.get("name") or r.get("path")))
        v = r.get("verify") or {}
        if v.get("commands"):
            lines.append("验证命令（本次未执行）: " + " / ".join(v["commands"]))
        elif v.get("note"):
            lines.append("验证: " + v["note"])
        if r.get("themes"):
            lines.append("主题（机械聚类，供归纳主线用）:")
            for t in r["themes"]:
                lines.append("  T%d %s ← %s%s"
                             % (t["id"], t["label"], ", ".join(t["commits"]),
                                "（单提交）" if t["is_single"] else ""))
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
            if an.get("signals"):
                lines.append("    审查线索（不是结论）:")
                for sg in an["signals"][:6]:
                    loc = ""
                    if sg.get("locations"):
                        l0 = sg["locations"][0]
                        loc = " @ %s%s" % (l0["file"].split("/")[-1],
                                           ":%d" % l0["line"] if l0.get("line") else "")
                    lines.append("      [%s] %s%s"
                                 % (PRIORITY_LABEL.get(sg["priority"], sg["priority"]),
                                    sg["title"], loc))
                    lines.append("            %s" % sg["detail"])
                    if sg.get("not_shows"):
                        lines.append("            证明不了: %s" % sg["not_shows"])
            for sp in an.get("sibling_patterns") or []:
                lines.append("    惯例: " + sp["note"])
            for q in an["questions"][:3]:
                lines.append("    ? " + q)
        cov = r.get("coverage") or {}
        if cov:
            lines.append("审查覆盖: %d 个文件读到 diff" % (cov.get("reviewed_count") or 0)
                         + ("；盲区 %d 项" % len(cov.get("notes") or [])
                            if cov.get("notes") else ""))
            for n in cov.get("notes") or []:
                lines.append("  · " + n)
        lines.append("")
    if out.get("warnings"):
        lines.append("提示:")
        for w in out["warnings"]:
            lines.append("  [!] " + w)
    return "\n".join(lines)


if __name__ == "__main__":
    sys.exit(main())
