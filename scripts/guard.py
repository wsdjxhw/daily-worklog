#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""出口校验：报告写盘前，检查有没有把证据之外的内容带出来。

思路和正则脱敏相反。脱敏是在采集时猜「哪些是密钥」，猜不全；
出口校验是比对「报告里出现的长随机串，有没有在采集证据里出现过」，
没出现过的一律拦下，不管它是什么形态。

用法:
    python guard.py --report reports/2026-11-30.md
    python guard.py --report reports/2026-11-30.md --evidence raw/2026-11-30.json
    python guard.py --report reports/2026-11-30.md --fix      # 生成 .guarded.md
    python guard.py --report reports/2026-11-30.md --doc      # 校验任意文档

退出码: 0 通过 / 2 发现可疑 / 1 出错
"""

import argparse
import datetime
import json
import math
import os
import re
import sys

VERSION = "0.1.0"

# 长串候选：包含 base64 / hex / 标识符会用到的字符
CAND_RE = re.compile(r"[A-Za-z0-9+/=_-]{20,}")

# 这些前缀本身就是凭据，不看长度直接判可疑
PREFIX_RES = [
    re.compile(p) for p in (
        r"AKIA[0-9A-Z]{16}",
        r"ASIA[0-9A-Z]{16}",
        r"gh[pousr]_[A-Za-z0-9]{20,}",
        r"github_pat_[A-Za-z0-9_]{20,}",
        r"glpat-[A-Za-z0-9_-]{16,}",
        r"sk-[A-Za-z0-9_-]{16,}",
        r"xox[baprs]-[A-Za-z0-9-]{10,}",
        r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}",
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
    )
]

HEX_RE = re.compile(r"^[0-9a-fA-F]{32,}$")
IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def shannon(text):
    if not text:
        return 0.0
    counts = {}
    for ch in text:
        counts[ch] = counts.get(ch, 0) + 1
    total = float(len(text))
    return -sum((n / total) * math.log(n / total, 2) for n in counts.values())


def classify(token):
    """返回 (是否可疑, 原因)"""
    for pattern in PREFIX_RES:
        if pattern.search(token):
            return True, "凭据前缀"
    if HEX_RE.match(token):
        return True, "长十六进制串"
    if len(token) < 24:
        return False, ""
    entropy = shannon(token)
    if not any(ch.isdigit() for ch in token):
        # 纯标识符（方法名、类名、英文词）通常无数字
        return False, ""
    if IDENT_RE.match(token):
        # 驼峰/下划线命名天然熵在 4.0 上下，密钥一般在 4.6 以上
        return (entropy >= 4.4), "高熵标识符(%.1f)" % entropy
    if "/" in token and not ("+" in token or "=" in token):
        return False, ""          # URL 路径段，如 github.com/foo/bar/issues/123
    return (entropy >= 3.5), "高熵串(%.1f)" % entropy


def mask(token):
    """输出时不回显完整敏感内容"""
    if len(token) <= 12:
        return token[:3] + "*" * (len(token) - 3)
    return "%s…%s(%d 字符)" % (token[:4], token[-2:], len(token))


def line_of(text, pos):
    return text.count("\n", 0, pos) + 1


def context_of(text, start, end, width=18):
    """只取同一行内的上下文：跨行回显会把相邻行的密钥尾巴一起带出来"""
    line_start = text.rfind("\n", 0, start) + 1
    line_end = text.find("\n", end)
    if line_end == -1:
        line_end = len(text)
    left = text[max(line_start, start - width):start]
    right = text[end:min(line_end, end + width)]
    return (left + "〔?〕" + right).strip()


def extract(text):
    """产出 [(token, 行号, 上下文)]，按出现位置去重"""
    hits = {}   # (start, end) -> token
    for m in CAND_RE.finditer(text):
        token = m.group(0)
        bad, _reason = classify(token)
        if bad:
            hits[(m.start(), m.end())] = token
    for pattern in PREFIX_RES:
        for m in pattern.finditer(text):
            hits[(m.start(), m.end())] = m.group(0)
    out = [(tok, line_of(text, start), context_of(text, start, end))
           for (start, end), tok in hits.items()]
    return sorted(out, key=lambda x: x[1])


def load_allow(paths):
    allow = set()
    for p in paths:
        if not p or not os.path.isfile(p):
            continue
        with open(p, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#"):
                    allow.add(line)
    return allow


def guess_evidence(report, data_dir):
    """按报告文件名推断当天的证据。

    代码模式写 raw/<date>.json，办公模式写 raw/<date>.files.json，
    同一天可能两种都有，所以这里返回列表，比对时合并。
    """
    if not data_dir:
        return []
    raw_dir = os.path.join(data_dir, "raw")
    if not os.path.isdir(raw_dir):
        return []
    name = os.path.splitext(os.path.basename(report))[0]
    m = re.match(r"(\d{4}-\d{2}-\d{2})", name)
    if m:
        hits = sorted(os.path.join(raw_dir, f) for f in os.listdir(raw_dir)
                      if f.startswith(m.group(1)) and f.endswith(".json"))
        if hits:
            return hits
    files = sorted(os.path.join(raw_dir, f) for f in os.listdir(raw_dir)
                   if f.endswith(".json"))
    return files[-1:] if files else []


def default_data_dir():
    """和采集器保持同一套数据目录规则，避免两边算出不同路径"""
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


def run(argv=None):
    ap = argparse.ArgumentParser(description="报告出口校验：拦截证据之外的长随机串")
    ap.add_argument("--report", required=True, help="待校验的报告文件")
    ap.add_argument("--evidence", help="采集证据 JSON，默认按报告日期在 raw/ 里找")
    ap.add_argument("--data-dir", help="数据目录，默认 $DAILY_WORKLOG_HOME 或平台目录")
    ap.add_argument("--allow", action="append", default=[],
                    help="白名单文件，一行一个允许出现的串")
    ap.add_argument("--fix", action="store_true", help="输出 <报告>.guarded.md，把可疑串替换为 REDACTED")
    ap.add_argument("--doc", action="store_true", help="校验任意文档（不检查证据来源）")
    ap.add_argument("--json", action="store_true", help="以 JSON 输出结果")
    ap.add_argument("--quiet", action="store_true", help="只在失败时输出")
    args = ap.parse_args(argv)

    if not os.path.isfile(args.report):
        sys.stderr.write("报告不存在: %s\n" % args.report)
        return 1
    with open(args.report, encoding="utf-8") as f:
        text = f.read()

    data_dir = args.data_dir or default_data_dir()
    if args.evidence:
        evidence_paths = [args.evidence]
    else:
        evidence_paths = guess_evidence(args.report, data_dir)
    evidence_text = ""
    for path in evidence_paths:
        if path and os.path.isfile(path):
            with open(path, encoding="utf-8") as f:
                evidence_text += f.read() + "\n"

    allow = load_allow(args.allow)
    if data_dir:
        allow |= load_allow([os.path.join(data_dir, "guard-allow.txt")])

    suspects = extract(text)
    if not args.doc:
        suspects = [s for s in suspects if s[0] not in evidence_text and s[0] not in allow]
    else:
        suspects = [s for s in suspects if s[0] not in allow]

    result = {
        "version": VERSION,
        "report": os.path.abspath(args.report),
        "evidence": [os.path.abspath(p) for p in evidence_paths if p] or None,
        "evidence_found": bool(evidence_text),
        "checked_at": datetime.datetime.now().isoformat(timespec="seconds"),
        "suspects": [{"line": line, "token": mask(tok), "context": ctx}
                     for tok, line, ctx in suspects],
        "passed": not suspects,
    }

    if args.fix and suspects:
        fixed = text
        for tok, _line, _ctx in suspects:
            fixed = fixed.replace(tok, "***REDACTED***")
        out_path = os.path.splitext(args.report)[0] + ".guarded.md"
        with open(out_path, "w", encoding="utf-8") as f:
            f.write(fixed)
        result["fixed_path"] = out_path

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif not (args.quiet and result["passed"]):
        if not evidence_text and not args.doc:
            print("[!] 没找到采集证据，无法比对来源（用 --evidence 指定，或加 --doc 只查形态）")
        if result["passed"]:
            print("== 出口校验通过 ==  无可疑长串")
        else:
            print("== 出口校验未通过 ==  发现 %d 处证据之外的串" % len(suspects))
            for item in result["suspects"]:
                print("  L%-5d %-22s %s" % (item["line"], item["token"], item["context"]))
            if result.get("fixed_path"):
                print("  已生成脱敏版本: %s" % result["fixed_path"])
            else:
                print("  处理方式: 删掉这些内容，或改成描述性文字；确认无害可加进 guard-allow.txt")
    return 0 if result["passed"] else 2


if __name__ == "__main__":
    sys.exit(run())
