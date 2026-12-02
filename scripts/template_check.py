#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""结构校验：报告有没有按 assets/template-report.md 的骨架写。

为什么需要它：模板本身不会约束模型。只给一份「示例」时，模型很容易
按自己的理解压成三五节，读起来也通顺，但和你要的格式不是一回事。
这个脚本把「章节名、顺序、是否多出/缺少」变成可判定的结果，
写盘前跑一次，跑不过就不是成品。

用法:
    python template_check.py --report reports/2026-12-01.md
    python template_check.py --report reports/2026-12-01.md --mode office
    python template_check.py --report reports/2026-12-01.md --json

退出码: 0 通过 / 2 结构不符 / 1 出错
"""

import argparse
import io
import json
import os
import re
import sys

VERSION = "0.1.0"

# 期望章节：按顺序，用关键字匹配（标题里的「一、」编号和括注不参与比对）
EXPECTED = {
    "code": [
        ("今日完成", "有证据的已提交事项"),
        ("进行中", "采集时刻的工作区快照"),
        ("阻塞", "只能来自本人补记"),
        ("明日计划", "只能来自本人补记"),
        ("待确认清单", "所有 C 级内容集中在此"),
        ("简历候选素材", "事实底座 + 不能写的话"),
        ("技术复盘", "只描述看得见的结构"),
        ("踩坑记录", "有证据才写，没有就说明省略原因"),
        ("当日统计", "辅助信息，不代表贡献"),
        ("证据链", "commit ↔ 结论对照表"),
        ("本次采集", "脱敏情况"),
    ],
    "office": [
        ("今日完成", "动作 + 文件名 + 可核验痕迹"),
        ("推进中", "多次修改仍未定稿"),
        ("沟通与协作", "只能来自补记"),
        ("问题与风险", "只能来自补记"),
        ("明日安排", "只能来自补记"),
        ("成果化表述", "候选，待本人核实"),
        ("待确认清单", "C 级内容集中在此"),
        ("证据链", "结论 ↔ 证据对照表"),
        ("当日工作分布", "辅助信息，不代表工作量"),
        ("本次采集", "隐私/脱敏情况"),
    ],
}

H2_RE = re.compile(r"^##\s+(.+?)\s*$")
FENCE_RE = re.compile(r"^\s*(```|~~~)")


def headings(path):
    out = []
    in_fence = False
    with io.open(path, "r", encoding="utf-8", errors="replace") as fh:
        for lineno, line in enumerate(fh, 1):
            if FENCE_RE.match(line):
                in_fence = not in_fence
                continue
            if in_fence:
                continue
            m = H2_RE.match(line)
            if m:
                out.append((lineno, m.group(1).strip()))
    return out


def detect_mode(found):
    text = " ".join(h for _, h in found)
    if "技术复盘" in text or "踩坑记录" in text:
        return "code"
    if "沟通与协作" in text or "问题与风险" in text or "工作分布" in text:
        return "office"
    return "code"


def check(found, mode):
    expected = EXPECTED[mode]
    problems = []
    matched = {}          # 关键字 -> (行号, 标题)
    used = set()

    for key, why in expected:
        for idx, (lineno, title) in enumerate(found):
            if idx in used:
                continue
            if key in title:
                matched[key] = (lineno, title)
                used.add(idx)
                break
        if key not in matched:
            problems.append({
                "type": "missing",
                "section": key,
                "detail": "缺少章节，模板里这节是「%s」" % why,
            })

    order = [matched[k][0] for k, _ in expected if k in matched]
    if order != sorted(order):
        seq = [matched[k][1] for k, _ in expected if k in matched]
        problems.append({
            "type": "order",
            "section": "-",
            "detail": "章节顺序与模板不一致，实际顺序：%s" % " > ".join(seq),
        })

    extra = [(n, t) for i, (n, t) in enumerate(found) if i not in used]
    for lineno, title in extra:
        problems.append({
            "type": "extra",
            "section": title,
            "line": lineno,
            "detail": "模板里没有这一节，要么并进对应章节，要么删掉",
        })

    return problems


def main(argv=None):
    ap = argparse.ArgumentParser(description="检查报告结构是否符合模板骨架")
    ap.add_argument("--report", required=True, help="待校验的报告文件")
    ap.add_argument("--mode", choices=["code", "office", "auto"], default="auto")
    ap.add_argument("--lenient", action="store_true", help="多出的章节只警告，不判失败")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    # Windows 控制台默认 GBK，中文输出会变乱码；统一强制 UTF-8（与 collect.py/ledger.py 同款）
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except AttributeError:
        pass

    if not os.path.isfile(args.report):
        sys.stderr.write("找不到报告文件：%s\n" % args.report)
        return 1

    found = headings(args.report)
    if not found:
        sys.stderr.write("报告里没有二级标题，无法校验结构\n")
        return 2

    mode = detect_mode(found) if args.mode == "auto" else args.mode
    problems = check(found, mode)

    hard = [p for p in problems if not (args.lenient and p["type"] == "extra")]

    if args.json:
        print(json.dumps({
            "report": args.report,
            "mode": mode,
            "headings": [t for _, t in found],
            "problems": problems,
            "passed": not hard,
        }, ensure_ascii=False, indent=2))
        return 0 if not hard else 2

    print("结构校验：%s（%s 模式，%d 个章节）" % (args.report, mode, len(found)))
    if not problems:
        print("通过：章节齐全、顺序正确、没有多余章节。")
        return 0

    label = {"missing": "缺节", "order": "顺序", "extra": "多出"}
    for p in problems:
        print("  [%s] %s：%s" % (label.get(p["type"], p["type"]), p["section"], p["detail"]))
    if hard:
        print("\n结论：结构与模板不符，按 assets/template-report.md 补齐后重跑。")
        return 2
    print("\n结论：仅有多余章节（--lenient），可用但建议合并。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
