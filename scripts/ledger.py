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
import paths  # noqa: E402


def ledger_path(data_dir):
    """台账固定叫 台账.jsonl，放在产物目录顶层（不按天分）。"""
    return paths.ledger_path(data_dir)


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


FINDING_LEVELS = ("P0", "P1", "P2")
FINDING_STATUSES = ("open", "fixed", "wontfix", "stale")
STORY_STATUSES = ("draft", "ready")

# 面试故事的七个字段。ready 的判定只认这张表，不认 missing_fields 有没有被填——
# 少填一个键就自动 ready 的故事，等于没有校验。
STORY_FIELDS = ("background", "goal", "ownership", "decision",
                "tradeoff", "result", "reflection")


def confirmed_story_fields(s):
    """故事里已确认的字段（去掉未知字段名和正文为空的）。"""
    raw = [f for f in (s.get("confirmed_fields") or []) if isinstance(f, str)]
    fields = s.get("fields") if isinstance(s.get("fields"), dict) else {}
    return [f for f in STORY_FIELDS
            if f in raw and not (f in fields and not str(fields[f]).strip())]


def story_is_ready(s):
    """能不能当面试故事用：状态为 ready 且七个字段都确认过。

    stats 和 check 都走这个判定，避免只有 upsert 一条路径在把关。
    """
    return ((s.get("status") or "") == "ready"
            and len(confirmed_story_fields(s)) == len(STORY_FIELDS))


def normalize_story(s, notes):
    """按必填字段清单校验单个故事，返回修正后的 status。

    规则：confirmed_fields 是唯一事实来源，missing_fields 由它推导。
    七个字段全部确认才算 ready；`fields` 里内容为空的，即使标了 confirmed 也不作数。
    """
    sid = s.get("id") or s.get("title") or "?"

    raw = [f for f in (s.get("confirmed_fields") or []) if isinstance(f, str)]
    unknown = [f for f in raw if f not in STORY_FIELDS]
    if unknown:
        notes.append("故事 %s 的 confirmed_fields 里有不认识的字段 %s，已忽略"
                     % (sid, "、".join(unknown)))

    # 标了确认但正文是空的，等于没确认
    want = [f for f in STORY_FIELDS if f in raw]
    fields = s.get("fields") if isinstance(s.get("fields"), dict) else {}
    blank = [f for f in want if f in fields and not str(fields[f]).strip()]
    if blank:
        notes.append("故事 %s 的 %s 标了 confirmed 但内容为空，已按未确认处理"
                     % (sid, "、".join(blank)))
    confirmed = [f for f in want if f not in blank]

    s["confirmed_fields"] = confirmed
    missing = [f for f in STORY_FIELDS if f not in confirmed]
    declared = s.get("missing_fields")
    if isinstance(declared, list) and sorted(declared) != sorted(missing):
        notes.append("故事 %s 的 missing_fields 与 confirmed_fields 对不上，已按后者重算"
                     % sid)
    s["missing_fields"] = missing

    state = (s.get("status") or "draft").lower()
    if state not in STORY_STATUSES:
        notes.append("故事状态 %r 不认识，已置为 draft" % state)
        state = "draft"
    if state == "ready" and missing:
        notes.append("故事 %s 标了 ready 但 %d 个字段未确认（%s），已改回 draft"
                     % (sid, len(missing), "、".join(missing)))
        state = "draft"
    s["status"] = state
    if state == "draft" and not missing:
        notes.append("故事 %s 七个字段已齐，确认无误后可手动改成 ready" % sid)
    return state


def normalize_record(record):
    """把 review / stories 的枚举字段规整一遍，返回提示信息。

    不阻断写入——台账是人的记录，写错了应该提示而不是把整天的数据丢掉；
    但级别、状态拼错会让 stats 的统计出错，所以顺手修正并告警。
    """
    notes = []
    review = record.get("review")
    if isinstance(review, dict):
        for f in review.get("findings") or []:
            level = (f.get("level") or "").upper()
            if level and level not in FINDING_LEVELS:
                notes.append("finding 级别 %r 不是 P0/P1/P2，已置为 P2" % level)
                level = "P2"
            f["level"] = level or "P2"
            status = (f.get("status") or "open").lower()
            if status not in FINDING_STATUSES:
                notes.append("finding 状态 %r 不认识，已置为 open" % status)
                status = "open"
            f["status"] = status
    for s in record.get("stories") or []:
        if not isinstance(s, dict):
            continue
        normalize_story(s, notes)
    return notes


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
    for note in normalize_record(record):
        print("[warn] " + note, file=sys.stderr)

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
    findings, story_state, themes = collections.Counter(), collections.Counter(), []
    open_findings = []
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

        # review：按级别计数，未关闭的单列出来，避免周报漏掉遗留问题
        review = rec.get("review") or {}
        for f in review.get("findings") or []:
            level = (f.get("level") or "?").upper()
            findings[level] += 1
            if (f.get("status") or "open") == "open":
                open_findings.append({"date": rec.get("date"), "level": level,
                                      "title": f.get("title") or "(未命名)",
                                      "location": f.get("location") or ""})
        for s in rec.get("stories") or []:
            if isinstance(s, dict):
                story_state["ready" if story_is_ready(s) else "draft"] += 1
        for t in rec.get("themes") or []:
            label = t.get("label") if isinstance(t, dict) else str(t)
            if label and label not in themes:
                themes.append(label)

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

    if themes:
        print("主线: " + "、".join(themes[:10]))
    if findings:
        order = ["P0", "P1", "P2"]
        parts = ["%s %d" % (lv, findings[lv]) for lv in order if findings[lv]]
        parts += ["%s %d" % (lv, findings[lv]) for lv in sorted(findings)
                  if lv not in order]
        print("review 问题: " + " / ".join(parts))
    if open_findings:
        print("未关闭 %d 条:" % len(open_findings))
        for f in open_findings[:8]:
            print("  [%s] %s  %s%s" % (f["level"], f["date"], f["title"],
                                       "  @ " + f["location"] if f["location"] else ""))
    if story_state:
        print("面试故事: 可用 %d / 待补 %d"
              % (story_state["ready"], story_state["draft"]))
    print("\n注：以上是工作痕迹统计，不代表贡献大小。")
    return 0


def cmd_check(args):
    data_dir = resolve_data_dir(args.data_dir)
    records = read_records(data_dir)
    counter = collections.Counter(r.get("date") for r in records)
    dupes = {d: n for d, n in counter.items() if n > 1}
    bad = 0
    for rec in records:
        for s in rec.get("stories") or []:
            if not isinstance(s, dict) or (s.get("status") or "") != "ready":
                continue
            confirmed = confirmed_story_fields(s)
            if len(confirmed) < len(STORY_FIELDS):
                print("故事 %s（%s）标了 ready，但只有 %d/%d 个字段确认：%s"
                      % (s.get("id") or s.get("title") or "?", rec.get("date"),
                         len(confirmed), len(STORY_FIELDS),
                         "、".join(f for f in STORY_FIELDS if f not in confirmed)))
                bad += 1
    if dupes:
        print("发现重复日期（会导致周报重复计数）: %s" % dupes)
        print("运行 `--fix` 可保留每个日期最后一条")
        return 1
    if bad:
        print("发现 %d 个「字段没齐却标 ready」的故事，重新 upsert 当天记录即可自动降级" % bad)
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
