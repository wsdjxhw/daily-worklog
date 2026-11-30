#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
daily-worklog / ledger.py
成果台账读写。核心是 upsert：同一天重跑只覆盖当天记录，不会重复累计。

用法:
    python ledger.py upsert --date 2026-11-30 --file today.json
    python ledger.py upsert --date 2026-11-30 --json '{"headline":"..."}'
    python ledger.py list --last 5
    python ledger.py stats --days 7
    python ledger.py check
"""

from __future__ import annotations

import argparse
import collections
import datetime
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from collect import resolve_data_dir  # noqa: E402


def ledger_path(data_dir):
    return os.path.join(data_dir, "ledger.jsonl")


def read_records(data_dir):
    path = ledger_path(data_dir)
    if not os.path.isfile(path):
        return []
    records = []
    with open(path, "r", encoding="utf-8") as fh:
        for lineno, line in enumerate(fh, 1):
            line = line.strip()
            if not line:
                continue
            try:
                records.append(json.loads(line))
            except ValueError:
                print("[warn] 第 %d 行不是合法 JSON，已跳过" % lineno, file=sys.stderr)
    return records


def write_records(data_dir, records):
    os.makedirs(data_dir, exist_ok=True)
    path = ledger_path(data_dir)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        for rec in records:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    os.replace(tmp, path)


def cmd_upsert(args):
    data_dir = resolve_data_dir(args.data_dir)
    if args.file:
        with open(args.file, "r", encoding="utf-8") as fh:
            record = json.load(fh)
    elif args.json:
        record = json.loads(args.json)
    else:
        print("需要 --file 或 --json", file=sys.stderr)
        return 2

    record["date"] = args.date
    record.setdefault("updated_at", datetime.datetime.now().isoformat(timespec="seconds"))

    records = read_records(data_dir)
    kept = [r for r in records if r.get("date") != args.date]
    replaced = len(records) - len(kept)
    kept.append(record)
    kept.sort(key=lambda r: r.get("date", ""))
    write_records(data_dir, kept)

    if replaced:
        print("已覆盖 %s 的已有记录 1 条（原有 %d 条，现有 %d 条）"
              % (args.date, replaced, len(kept)))
    else:
        print("已新增 %s 记录（现共 %d 条）" % (args.date, len(kept)))
    return 0


def cmd_list(args):
    data_dir = resolve_data_dir(args.data_dir)
    records = read_records(data_dir)
    if args.last:
        records = records[-args.last:]
    for rec in records:
        print("%s  %s  [%d 提交 / +%d -%d / %d 文件]"
              % (rec.get("date", "?"), rec.get("headline", "(无一句话总结)"),
                 rec.get("commits", 0), rec.get("insertions", 0),
                 rec.get("deletions", 0), rec.get("files", 0)))
    if not records:
        print("台账为空")
    return 0


def cmd_stats(args):
    data_dir = resolve_data_dir(args.data_dir)
    records = read_records(data_dir)
    if args.days:
        cutoff = (datetime.date.today() - datetime.timedelta(days=args.days)).isoformat()
        records = [r for r in records if r.get("date", "") >= cutoff]
    if not records:
        print("区间内没有记录")
        return 0

    totals = collections.Counter()
    langs, frameworks, modules = collections.Counter(), collections.Counter(), collections.Counter()
    kinds, projects, modes = collections.Counter(), collections.Counter(), collections.Counter()
    for rec in records:
        totals["days"] += 1
        for key in ("commits", "insertions", "deletions", "files"):
            totals[key] += int(rec.get(key) or 0)
        for name in rec.get("languages") or []:
            langs[name] += 1
        for name in rec.get("frameworks") or []:
            frameworks[name] += 1
        for name in rec.get("modules") or []:
            modules[name] += 1
        # 办公模式：按文件类型和项目统计
        for name, count in (rec.get("kinds") or {}).items():
            kinds[name] += int(count or 0)
        for name in rec.get("projects") or []:
            projects[name] += 1
        if rec.get("mode"):
            modes[rec["mode"]] += 1

    print("区间: %s ~ %s（%d 个有记录的日子）"
          % (records[0]["date"], records[-1]["date"], totals["days"]))
    if modes:
        print("模式: " + "、".join("%s %d 天" % (k, v) for k, v in modes.most_common()))
    if totals["commits"] or totals["insertions"] or totals["deletions"]:
        print("提交 %d 次 | 文件 %d 个 | +%d / -%d"
              % (totals["commits"], totals["files"], totals["insertions"], totals["deletions"]))
    elif totals["files"]:
        print("涉及文件 %d 个" % totals["files"])
    if kinds:
        print("文件类型: " + "、".join("%s %d" % (k, v) for k, v in kinds.most_common(8)))
    if projects:
        print("高频项目: " + "、".join("%s(%d天)" % (k, v) for k, v in projects.most_common(8)))
    if langs:
        print("涉及语言: " + "、".join("%s(%d天)" % (k, v) for k, v in langs.most_common(8)))
    if frameworks:
        print("涉及框架: " + "、".join("%s(%d天)" % (k, v) for k, v in frameworks.most_common(8)))
    if modules:
        print("高频模块: " + "、".join("%s(%d)" % (k, v) for k, v in modules.most_common(8)))
    print("\n注：以上是工作痕迹统计，不代表贡献大小。")
    return 0


def cmd_check(args):
    data_dir = resolve_data_dir(args.data_dir)
    records = read_records(data_dir)
    counter = collections.Counter(r.get("date") for r in records)
    dupes = {d: n for d, n in counter.items() if n > 1}
    if dupes:
        print("发现重复日期（会导致周报重复计数）: %s" % dupes)
        print("运行 `--fix` 可保留每个日期最后一条")
        return 1
    print("台账无重复日期，共 %d 条" % len(records))
    return 0


def cmd_fix(args):
    data_dir = resolve_data_dir(args.data_dir)
    records = read_records(data_dir)
    seen, deduped, removed = set(), [], 0
    for rec in reversed(records):
        day = rec.get("date")
        if day in seen:
            removed += 1
            continue
        seen.add(day)
        deduped.append(rec)
    deduped.sort(key=lambda r: r.get("date", ""))
    write_records(data_dir, deduped)
    print("已去重：删除 %d 条重复记录，现有 %d 条" % (removed, len(deduped)))
    return 0


def main():
    ap = argparse.ArgumentParser(description="成果台账读写（按日期 upsert，不重复计数）")
    ap.add_argument("--data-dir")
    sub = ap.add_subparsers(dest="cmd", required=True)

    up = sub.add_parser("upsert", help="写入/覆盖某天记录")
    up.add_argument("--date", required=True)
    up.add_argument("--file")
    up.add_argument("--json")
    up.set_defaults(func=cmd_upsert)

    ls = sub.add_parser("list", help="列出记录")
    ls.add_argument("--last", type=int, default=0)
    ls.set_defaults(func=cmd_list)

    st = sub.add_parser("stats", help="区间聚合，供周报/述职使用")
    st.add_argument("--days", type=int, default=0)
    st.set_defaults(func=cmd_stats)

    ck = sub.add_parser("check", help="检查重复日期")
    ck.set_defaults(func=cmd_check)

    fx = sub.add_parser("fix", help="按日期去重，保留最后一条")
    fx.set_defaults(func=cmd_fix)

    args = ap.parse_args()
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except AttributeError:
        pass
    sys.exit(args.func(args))


if __name__ == "__main__":
    main()
