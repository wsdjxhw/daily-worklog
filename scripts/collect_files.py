#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""文档与文件活动采集：给不写代码的人用。

git 采集解决的是「提交了什么」，但大量岗位的产出来自文档、表格、演示和会议，
没有 commit 可读。这个采集器换一套证据：

  今天哪些文件被改过 → 文件名、类型、修改时间
  文件里大致有什么 → 文档标题、表格 sheet 名、幻灯片页数（轻量解析，不全量读）

能证明的：你动过这些文件。
不能证明的：你写完了、内容是你写的、这是今天从零做的。
这条边界在输出里用 evidence_level 标出来，报告不能越过它。

用法:
    python collect_files.py --list-dirs          # 看会扫哪些目录
    python collect_files.py --summary            # 今天动了哪些文件
    python collect_files.py --save               # 存证据到 raw/<date>.files.json
    python collect_files.py --note "下午和客户过了需求"   # 补记不产生文件的工作
"""

import argparse
import collections
import datetime
import json
import os
import re
import sys
import time
import zipfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import collect  # 复用脱敏规则、数据目录解析、时间窗口

VERSION = "0.1.0"

# 文档类文件按用途分类，报告里按这个维度组织
KIND_BY_EXT = {
    ".doc": "文档", ".docx": "文档", ".dot": "文档", ".wps": "文档",
    ".pdf": "文档", ".rtf": "文档", ".odt": "文档",
    ".xls": "表格", ".xlsx": "表格", ".xlsm": "表格", ".csv": "表格",
    ".tsv": "表格", ".et": "表格",
    ".ppt": "演示", ".pptx": "演示", ".dps": "演示", ".odp": "演示",
    ".md": "文本", ".txt": "文本", ".log": "文本",
    ".png": "图片", ".jpg": "图片", ".jpeg": "图片", ".gif": "图片",
    ".bmp": "图片", ".webp": "图片", ".svg": "图片", ".psd": "图片",
    ".ai": "图片", ".sketch": "图片", ".fig": "图片",
    ".zip": "压缩包", ".rar": "压缩包", ".7z": "压缩包",
    ".mp4": "音视频", ".mov": "音视频", ".mp3": "音视频", ".wav": "音视频",
}

# Office 会生成 ~$ 开头的锁文件，浏览器会有 .crdownload 这类半成品
TEMP_NAME_RE = re.compile(r"(^~\$|^\.~|\.tmp$|\.temp$|\.crdownload$|\.part$|~$|^\.DS_Store$)",
                          re.IGNORECASE)

# 版本后缀：方案v3 / 预算_终版 / 报表(1) / 计划-副本
# 要求版本号前有分隔符，且最多三位数字，避免把「2026」这种年份当成版本剥掉
VERSION_SUFFIX_RES = [
    re.compile(r"[\s_\-]+(?:v|V|第)?\d{1,3}(?:\.\d{1,2}){0,2}\s*版?$"),
    re.compile(r"[vV]\d{1,3}(?:\.\d{1,2}){0,2}版?$"),
    re.compile(r"[\s_\-]+(?:最终版?|终版|定稿|修改版?|初稿|送审版?|副本|"
               r"final|copy|new|old|backup|bak)\d{0,2}$", re.IGNORECASE),
    re.compile(r"\s*\(\d{1,2}\)$"),
]

DEFAULT_IGNORE_DIRS = {
    "node_modules", ".git", ".svn", ".hg", "__pycache__", ".idea", ".vscode",
    "AppData", "Library", "$RECYCLE.BIN", "System Volume Information",
    ".Trash", ".cache", "Temp", "temp", "tmp",
}

OFFICE_DEFAULTS = {
    "work_dirs": [],
    "max_depth": 5,
    "max_files": 150,
    "scan_budget_seconds": 20,
    "include_text": True,
    "max_text_preview_chars": 500,
    "max_text_chars": 6000,
    "max_parse_bytes": 12 * 1024 * 1024,
    "min_size": 0,
}


# ---------------------------------------------------------------- 目录

def default_work_dirs():
    """各平台「工作产出最可能出现」的位置，按命中概率排序，只返回真实存在的"""
    home = os.path.expanduser("~")
    cands = [
        os.path.join(home, "Documents"),
        os.path.join(home, "Desktop"),
        os.path.join(home, "OneDrive"),
        os.path.join(home, "Downloads"),
    ]
    if sys.platform == "win32":
        onedrive = os.environ.get("OneDrive") or os.environ.get("OneDriveConsumer")
        if onedrive:
            cands.insert(0, onedrive)
        userprofile = os.environ.get("USERPROFILE")
        if userprofile:
            cands.append(os.path.join(userprofile, "WPS Cloud Files"))
    elif sys.platform == "darwin":
        cands.append(os.path.join(home, "Library", "Mobile Documents",
                                  "com~apple~CloudDocs"))
    else:
        cands.append(os.path.join(home, "Nextcloud"))
    seen, out = set(), []
    for p in cands:
        if p and os.path.isdir(p) and p not in seen:
            seen.add(p)
            out.append(p)
    return out


def resolve_dirs(cfg, explicit):
    if explicit:
        return [os.path.abspath(os.path.expanduser(p)) for p in explicit]
    conf = (cfg.get("office") or {}).get("work_dirs") or []
    if conf:
        return [os.path.abspath(os.path.expanduser(p)) for p in conf]
    return default_work_dirs()


def walk_files(root, max_depth, ignore_dirs):
    """深度优先遍历，返回 [(绝对路径, 相对 root 的路径)]"""
    out = []
    root = os.path.abspath(root)
    base_depth = root.rstrip("\\/").count(os.sep)
    for cur, dirs, files in os.walk(root, onerror=lambda e: None):
        depth = cur.rstrip("\\/").count(os.sep) - base_depth
        dirs[:] = [d for d in dirs
                   if d not in ignore_dirs and not d.startswith(".")
                   and not d.startswith("$")]
        for name in files:
            if TEMP_NAME_RE.search(name):
                continue
            full = os.path.join(cur, name)
            out.append((full, os.path.relpath(full, root)))
        if depth >= max_depth:
            dirs[:] = []
    return out


def version_base(name):
    """去掉版本后缀，用于识别「同一个文件的多个版本」"""
    stem, ext = os.path.splitext(name)
    changed = True
    while changed:
        changed = False
        for pattern in VERSION_SUFFIX_RES:
            new = pattern.sub("", stem).strip(" _-")
            if new and new != stem:
                stem, changed = new, True
                break
    return stem + ext


# ---------------------------------------------------------------- 内容信号

def _read_zip_text(zf, part, limit=400000):
    try:
        with zf.open(part) as fh:
            return fh.read(limit).decode("utf-8", "ignore")
    except (KeyError, OSError, RuntimeError):
        return ""


def signals_docx(path):
    """取段落数、标题、字数。只读 word/document.xml，不解压媒体资源"""
    with zipfile.ZipFile(path) as zf:
        xml = _read_zip_text(zf, "word/document.xml")
    if not xml:
        return {}
    paragraphs = re.split(r"</w:p>", xml)
    headings, words, body_paras = [], 0, 0
    for para in paragraphs:
        texts = re.findall(r"<w:t[^>]*>(.*?)</w:t>", para, re.S)
        text = "".join(texts).strip()
        if not text:
            continue
        body_paras += 1
        words += len(re.findall(r"[\u4e00-\u9fa5]|[A-Za-z0-9]+", text))
        style = re.search(r'w:pStyle w:val="([^"]+)"', para)
        if style and re.search(r"(?i)heading|标题|Title", style.group(1)):
            headings.append(collect.redact_line(text)[:60])
    return {"paragraphs": body_paras, "words": words, "headings": headings[:8]}


def signals_xlsx(path):
    """取 sheet 名和总行数。不逐格读值，避免大表拖慢"""
    with zipfile.ZipFile(path) as zf:
        wb = _read_zip_text(zf, "xl/workbook.xml")
        sheets = re.findall(r'<sheet[^>]*name="([^"]+)"', wb)
        total_rows = 0
        names = [n for n in zf.namelist() if re.match(r"xl/worksheets/sheet\d+\.xml$", n)]
        for part in names[:20]:
            xml = _read_zip_text(zf, part)
            if xml:
                total_rows += len(re.findall(r"<row[ >]", xml))
    return {"sheets": sheets[:12], "sheet_count": len(sheets), "rows": total_rows}


def signals_pptx(path):
    """取页数和每页第一段文字，当作标题"""
    with zipfile.ZipFile(path) as zf:
        slides = sorted((n for n in zf.namelist()
                         if re.match(r"ppt/slides/slide\d+\.xml$", n)),
                        key=lambda s: int(re.search(r"(\d+)", os.path.basename(s)).group(1)))
        titles = []
        for part in slides[:40]:
            xml = _read_zip_text(zf, part)
            texts = re.findall(r"<a:t>(.*?)</a:t>", xml, re.S)
            if texts:
                titles.append(collect.redact_line(texts[0].strip())[:60])
    return {"slides": len(slides), "titles": titles[:10]}


def signals_text(path, limit):
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as fh:
            content = fh.read(limit)
    except OSError:
        return {}
    lines = content.splitlines()
    headings = [collect.redact_line(x.strip())[:60] for x in lines
                if re.match(r"^#{1,4}\s+\S", x)][:8]
    return {"lines": len(lines), "headings": headings}


def extract_signals(path, ext, cfg):
    """轻量解析，失败不影响主流程"""
    conf = cfg.get("office") or {}
    max_bytes = int(conf.get("max_parse_bytes", OFFICE_DEFAULTS["max_parse_bytes"]))
    try:
        if os.path.getsize(path) > max_bytes:
            return {"skipped": "文件过大，未解析"}
    except OSError:
        return {}
    try:
        if ext == ".docx":
            return signals_docx(path)
        if ext in (".xlsx", ".xlsm"):
            return signals_xlsx(path)
        if ext == ".pptx":
            return signals_pptx(path)
        if ext in (".md", ".txt", ".csv", ".tsv"):
            # 最多读 200KB，够取开头标题，又不至于把大文件整个吞进来
            return signals_text(path, 200000)
    except (zipfile.BadZipFile, OSError, ValueError):
        return {"skipped": "解析失败，可能不是标准格式"}
    return {}


# ---------------------------------------------------------------- 采集

def collect_dirs(dirs, since, until, cfg):
    conf = cfg.get("office") or {}
    max_files = int(conf.get("max_files", OFFICE_DEFAULTS["max_files"]))
    max_depth = int(conf.get("max_depth", OFFICE_DEFAULTS["max_depth"]))
    include_text = conf.get("include_text", True)
    scan_budget = float(conf.get("scan_budget_seconds",
                                 OFFICE_DEFAULTS["scan_budget_seconds"]))
    ignore = set(DEFAULT_IGNORE_DIRS) | set(conf.get("ignore_dirs") or {})
    extra_exts = {e.lower() if e.startswith(".") else "." + e.lower()
                  for e in (conf.get("extra_exts") or [])}

    warnings, skipped_sensitive = [], []
    candidates, seen = [], set()
    deadline = time.time() + scan_budget
    truncated_scan = False

    # 第一段：只取元数据。先排序再解析，才能保证 max_files 留下的是「最近的」
    for root in dirs:
        if not os.path.isdir(root):
            warnings.append("目录不存在，已跳过: %s" % root)
            continue
        if truncated_scan:
            break
        for full, rel in walk_files(root, max_depth, ignore):
            if time.time() > deadline:
                truncated_scan = True
                break
            if full in seen:
                continue
            try:
                st = os.stat(full)
            except OSError:
                continue
            mtime = datetime.datetime.fromtimestamp(st.st_mtime)
            if not (since <= mtime < until):
                continue
            seen.add(full)
            # 敏感判定放在扩展名过滤之前：.env / *.pem 这类本来就不在白名单里，
            # 若在后面判断，报告里的 skipped_sensitive 永远是空的，等于没记录
            # 路径要先归一化成正斜杠，否则 Windows 的反斜杠匹配不上规则里的 "/"
            if collect.is_sensitive_path(full.replace(os.sep, "/")):
                skipped_sensitive.append(rel.replace(os.sep, "/"))
                continue
            ext = os.path.splitext(full)[1].lower()
            kind = KIND_BY_EXT.get(ext)
            if kind is None and ext not in extra_exts:
                continue
            if st.st_size < int(conf.get("min_size", 0)):
                continue
            candidates.append({
                "full": full, "rel": rel.replace(os.sep, "/"),
                "name": os.path.basename(full), "root": root,
                "ext": ext, "kind": kind or "其他",
                "size": st.st_size, "mtime": mtime,
            })

    if truncated_scan:
        warnings.append("扫描超过 %.0f 秒已中断，结果可能不完整。"
                        "缩小 office.work_dirs 范围或调小 max_depth" % scan_budget)

    candidates.sort(key=lambda x: x["mtime"], reverse=True)
    if len(candidates) > max_files:
        warnings.append("当天改动 %d 个文件，超过上限 %d，只保留最近修改的"
                        % (len(candidates), max_files))
        candidates = candidates[:max_files]
    candidates.sort(key=lambda x: x["mtime"])

    # 第二段：只为保留下来的文件解析内容
    text_budget = int(conf.get("max_text_chars", OFFICE_DEFAULTS["max_text_chars"]))
    files = []
    for c in candidates:
        if include_text and text_budget > 0:
            sig = extract_signals(c["full"], c["ext"], cfg)
            text_budget -= len(json.dumps(sig, ensure_ascii=False))
        elif include_text:
            sig = {"skipped": "已达内容解析总量上限"}
        else:
            sig = {"skipped": "已关闭内容解析"}
        files.append({
            "path": c["rel"], "name": c["name"], "root": c["root"],
            "ext": c["ext"], "kind": c["kind"], "size": c["size"],
            "mtime": c["mtime"].isoformat(timespec="seconds"),
            "modified_at": c["mtime"].strftime("%H:%M"),
            # 文件时间只能证明「动过」，不能证明「写完了」
            "evidence_level": "touched",
            "signals": sig,
        })
    return files, warnings, skipped_sensitive


def group_files(files):
    """按归属目录和文件类型分组，报告里据此讲「今天在忙哪几块」"""
    by_dir = collections.OrderedDict()
    for f in files:
        parts = f["path"].split("/")
        key = parts[0] if len(parts) > 1 else "（根目录）"
        by_dir.setdefault(key, []).append(f)

    groups = []
    for key, items in by_dir.items():
        kinds = collections.Counter(i["kind"] for i in items)
        groups.append({
            "name": key,
            "files": len(items),
            "kinds": dict(kinds),
            "latest": items[-1]["modified_at"],
            "samples": [i["name"] for i in items[-4:]],
        })
    groups.sort(key=lambda g: -g["files"])

    # 同一份文件的多个版本：说明在反复改，是当天最真实的工作量信号
    by_base = collections.defaultdict(list)
    for f in files:
        by_base[version_base(f["name"])].append(f)
    revisions = [{"base": base, "count": len(items),
                  "versions": [i["name"] for i in items]}
                 for base, items in by_base.items() if len(items) > 1]
    revisions.sort(key=lambda r: -r["count"])
    return groups, revisions


def read_notes(data_dir, day):
    path = os.path.join(data_dir, "raw", "%s.notes.txt" % day.isoformat())
    if not os.path.isfile(path):
        return []
    with open(path, encoding="utf-8") as fh:
        return [x.strip() for x in fh if x.strip()]


def append_note(data_dir, day, text):
    os.makedirs(os.path.join(data_dir, "raw"), exist_ok=True)
    path = os.path.join(data_dir, "raw", "%s.notes.txt" % day.isoformat())
    with open(path, "a", encoding="utf-8") as fh:
        fh.write("%s %s\n" % (datetime.datetime.now().strftime("%H:%M"), text.strip()))
    return path


def render_summary(payload):
    lines = ["== %s 文件活动速览 ==" % payload["date"]]
    if not payload["files"]:
        lines.append("今天没有采集到文件改动")
        if payload.get("manual_notes"):
            lines.append("手写补记 %d 条:" % len(payload["manual_notes"]))
            for n in payload["manual_notes"]:
                lines.append("  - %s" % n)
        return "\n".join(lines)
    tot = payload["totals"]
    lines.append("文件 %d 个 | 类型: %s" % (
        tot["files"], "、".join("%s %d" % (k, v) for k, v in tot["by_kind"].items())))
    lines.append("")
    for g in payload["groups"][:6]:
        lines.append("[%s] %d 个文件，最近 %s" % (g["name"], g["files"], g["latest"]))
        for s in g["samples"]:
            lines.append("  %s" % s)
    if payload.get("revisions"):
        lines.append("")
        lines.append("多版本文件（说明在反复修改）:")
        for r in payload["revisions"][:5]:
            lines.append("  %s: %s" % (r["base"], " / ".join(r["versions"])))
    if payload.get("manual_notes"):
        lines.append("")
        lines.append("手写补记:")
        for n in payload["manual_notes"]:
            lines.append("  - %s" % n)
    if payload.get("warnings"):
        lines.append("")
        for w in payload["warnings"]:
            lines.append("[!] %s" % w)
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description="采集文档与文件活动，供非代码岗位生成日报")
    ap.add_argument("--dir", action="append", default=[], help="监控目录，可重复")
    ap.add_argument("--date", default="today", help="today / yesterday / YYYY-MM-DD")
    ap.add_argument("--data-dir", help="数据目录")
    ap.add_argument("--summary", action="store_true", help="输出可读摘要")
    ap.add_argument("--save", action="store_true", help="写入 raw/<date>.files.json")
    ap.add_argument("--list-dirs", action="store_true", help="只列出会被扫描的目录")
    ap.add_argument("--note", action="append", default=[], help="补记一条工作")
    ap.add_argument("--no-text", action="store_true", help="不解析文件内容，只留元数据")
    args = ap.parse_args(argv)

    data_dir = collect.resolve_data_dir(args.data_dir)
    os.makedirs(data_dir, exist_ok=True)
    cfg = collect.load_config(data_dir)

    day, since, until = collect.window_of(args.date, cfg.get("day_start_hour", 4))
    dirs = resolve_dirs(cfg, args.dir)

    if args.list_dirs:
        print("数据目录: %s" % data_dir)
        print("监控目录:")
        for d in dirs:
            print("  %s%s" % (d, "" if os.path.isdir(d) else "  （不存在）"))
        if not dirs:
            print("  （没有可用目录，用 --dir 指定，或写进 config.json 的 office.work_dirs）")
        return 0

    for note in args.note:
        append_note(data_dir, day, note)

    if args.no_text:
        cfg = dict(cfg)
        cfg["office"] = dict(cfg.get("office") or {}, include_text=False)

    files, warnings, skipped = collect_dirs(dirs, since, until, cfg)
    groups, revisions = group_files(files)
    notes = read_notes(data_dir, day)

    payload = {
        "version": VERSION,
        "mode": "office",
        "date": day.isoformat(),
        "generated_at": datetime.datetime.now().isoformat(timespec="seconds"),
        "window": {"since": collect.fmt(since), "until": collect.fmt(until)},
        "data_dir": data_dir,
        "watch_dirs": dirs,
        "files": files,
        "groups": groups,
        "revisions": revisions,
        "manual_notes": notes,
        "totals": {
            "files": len(files),
            "by_kind": dict(collections.Counter(f["kind"] for f in files)),
            "total_size": sum(f["size"] for f in files),
        },
        "privacy": {
            "text_included": bool((cfg.get("office") or {}).get("include_text", True)) and not args.no_text,
            "skipped_sensitive": skipped,
            "note": "文件活动只能证明「动过」，不能证明「完成」；内容信号是轻量摘取，不是全文",
        },
        "evidence_note": ("这批证据只到「文件被修改过」这一层。不要据此写「完成了」「交付了」"
                          "「写好了」，除非我在对话里明确说过"),
        "warnings": warnings,
    }

    if args.save:
        raw_dir = os.path.join(data_dir, "raw")
        os.makedirs(raw_dir, exist_ok=True)
        path = os.path.join(raw_dir, "%s.files.json" % day.isoformat())
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
        payload["saved_to"] = path

    if args.summary:
        print(render_summary(payload))
        if payload.get("saved_to"):
            print("\n证据已保存: %s" % payload["saved_to"])
    else:
        payload.pop("saved_to", None)
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
