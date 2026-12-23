"""Отчет о расходе токенов по историям Claude Code (~/.claude/projects/*/*.jsonl).

python usage_report.py [--since 2026-12-01] [--until 2027-01-01] [--split 2026-12-15] [--top 10]

--split делит выборку на «до» и «после» даты, чтобы сравнить метрики до и после правки правил.
Вес токенов – пропорции цен API: чтение кэша 0.1, запись кэша на 1 час 2, ответ 5.
Как подписка считает лимит, неизвестно, поэтому вес годится для сравнения, а не для процента лимита.
"""

import argparse
import collections
import datetime as dt
import glob
import json
import os
import re

W_CR, W_CC, W_OUT = 0.1, 2.0, 5.0
SLEEP_RE = re.compile(r"sleep|Start-Sleep|Wait-Job|until ", re.I)
CI_RE = re.compile(r"pipelines?/\d+|/jobs\b|glab ci")


def ts(s):
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))


def result_len(content):
    if isinstance(content, str):
        return len(content)
    if isinstance(content, list):
        return sum(len(x.get("text", "")) for x in content if isinstance(x, dict))
    return 0


def new_period():
    return collections.Counter()


def scan(path, since, until, split, periods, sessions, bigs, baseline):
    title = None
    tools = {}
    seen = set()
    prev_ts = None
    after_compact = False
    first = True
    pre_attach = collections.Counter()
    sess = collections.Counter()
    reads = collections.Counter()
    tools_by_msg = {}
    for line in open(path, encoding="utf-8", errors="replace"):
        try:
            d = json.loads(line)
        except ValueError:
            continue
        t = d.get("type")
        if t == "custom-title":
            title = d.get("customTitle")
            continue
        if t == "system" and d.get("subtype") == "compact_boundary":
            after_compact = True
        if t == "attachment" and first:
            a = d.get("attachment") or {}
            pre_attach[a.get("type")] += len(json.dumps(a, ensure_ascii=False))
        stamp = d.get("timestamp")
        if not stamp or not (since <= stamp[:10] < until):
            continue
        pkey = ("до " if stamp[:10] < split else "после ") + split if split else "все"
        p = periods[pkey]
        if t == "user":
            content = (d.get("message") or {}).get("content")
            if isinstance(content, str):
                if not d.get("isMeta") and not d.get("isCompactSummary"):
                    p["prompts"] += 1
                    if content.lstrip().startswith("<task-notification>"):
                        p["task_notifications"] += 1
                continue
            for x in content or []:
                if isinstance(x, dict) and x.get("type") == "tool_result":
                    name, inp = tools.get(x.get("tool_use_id"), ("?", {}))
                    n = result_len(x.get("content"))
                    p["result_chars"] += n
                    if n > 15000:
                        what = inp.get("command") or inp.get("file_path") or json.dumps(inp, ensure_ascii=False)
                        bigs.append((n, name, str(what)[:120].replace("\n", " "), os.path.basename(path)[:8]))
        elif t == "assistant":
            m = d.get("message") or {}
            if m.get("model") == "<synthetic>":
                continue
            new = m.get("id") not in seen
            msg_tools = []
            for c in m.get("content") or []:
                if c.get("type") != "tool_use" or c["id"] in tools:
                    continue
                inp = c.get("input") or {}
                tools[c["id"]] = (c["name"], inp)
                msg_tools.append(c["name"])
                cmd = str(inp.get("command", ""))
                if SLEEP_RE.search(cmd):
                    p["sleep_cmds"] += 1
                if CI_RE.search(cmd):
                    p["ci_api_cmds"] += 1
                if c["name"] == "Monitor":
                    p["monitor"] += 1
                if c["name"] == "Read":
                    reads[pkey, (inp.get("file_path") or "").lower(), inp.get("offset")] += 1
            tools_by_msg.setdefault(m.get("id"), [p, 0])[1] += len(msg_tools)
            if not new:
                continue
            seen.add(m.get("id"))
            u = m.get("usage") or {}
            cr = u.get("cache_read_input_tokens", 0)
            cc = u.get("cache_creation_input_tokens", 0)
            ctx = u.get("input_tokens", 0) + cr + cc
            p["calls"] += 1
            p["cr"] += cr
            p["cc"] += cc
            p["out"] += u.get("output_tokens", 0)
            p["ctx"] += ctx
            sess["calls"] += 1
            sess["cr"] += cr
            sess["cc"] += cc
            sess["maxctx"] = max(sess["maxctx"], ctx)
            if first:
                baseline.append((ctx, os.path.basename(os.path.dirname(path))[:40], pre_attach))
                first = False
            if cc > 30000 and prev_ts:
                gap = (ts(stamp) - ts(prev_ts)).total_seconds() / 60
                if after_compact:
                    p["cc_after_compact"] += cc
                elif gap > 60:
                    p["cc_after_gap60"] += cc
                    p["gap60_events"] += 1
            after_compact = False
            prev_ts = stamp
    for p, n in tools_by_msg.values():
        if n == 1:
            p["solo_tool_msgs"] += 1
    for (pkey, _, _), n in reads.items():
        if n > 1:
            periods[pkey]["repeat_reads"] += n - 1
    if sess["calls"]:
        sessions.append((sess, title or "", path))


def weight(c):
    return c["cr"] * W_CR + c["cc"] * W_CC + c["out"] * W_OUT


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--projects", default=os.path.expanduser("~/.claude/projects"))
    ap.add_argument("--since", default="2000-01-01")
    ap.add_argument("--until", default="2999-01-01")
    ap.add_argument("--split")
    ap.add_argument("--top", type=int, default=10)
    a = ap.parse_args()

    periods = collections.defaultdict(new_period)
    sessions, bigs, baseline = [], [], []
    files = glob.glob(os.path.join(a.projects, "*", "*.jsonl")) + glob.glob(
        os.path.join(a.projects, "*", "*", "subagents", "*.jsonl"))
    for f in files:
        scan(f, a.since, a.until, a.split, periods, sessions, bigs, baseline)

    M = lambda x: f"{x / 1e6:.1f}M"
    print(f"Файлов: {len(files)}, период {a.since}..{a.until}")
    print("\n== Метрики по периодам")
    keys = sorted(periods)
    rows = [
        ("вызовов модели", lambda c: c["calls"]),
        ("вес (усл. ед.)", lambda c: M(weight(c))),
        ("  чтение кэша", lambda c: f"{M(c['cr'])} ({100 * c['cr'] * W_CR / max(weight(c), 1):.0f}%)"),
        ("  запись кэша", lambda c: f"{M(c['cc'])} ({100 * c['cc'] * W_CC / max(weight(c), 1):.0f}%)"),
        ("  ответы", lambda c: f"{M(c['out'])} ({100 * c['out'] * W_OUT / max(weight(c), 1):.0f}%)"),
        ("средний контекст", lambda c: c["ctx"] // max(c["calls"], 1)),
        ("реплик пользователя", lambda c: c["prompts"]),
        ("  из них task-notification", lambda c: f"{100 * c['task_notifications'] // max(c['prompts'], 1)}%"),
        ("вызовов на реплику", lambda c: f"{c['calls'] / max(c['prompts'], 1):.1f}"),
        ("вес на реплику", lambda c: M(weight(c) / max(c["prompts"], 1))),
        ("запись кэша после паузы >60м", lambda c: f"{M(c['cc_after_gap60'])} ({c['gap60_events']} раз, {100 * c['cc_after_gap60'] // max(c['cc'], 1)}% записи)"),
        ("запись кэша после компакции", lambda c: M(c["cc_after_compact"])),
        ("шагов с одним инструментом", lambda c: f"{100 * c['solo_tool_msgs'] // max(c['calls'], 1)}%"),
        ("sleep / Monitor / CI API", lambda c: f"{c['sleep_cmds']} / {c['monitor']} / {c['ci_api_cmds']}"),
        ("символов в результатах", lambda c: M(c["result_chars"])),
        ("лишних повторных Read", lambda c: c["repeat_reads"]),
    ]
    print(f"{'':32}" + "".join(f"{k:>34}" for k in keys))
    for name, fn in rows:
        print(f"{name:32}" + "".join(f"{str(fn(periods[k])):>34}" for k in keys))

    print("\n== Стартовый контекст (медиана первого вызова) по проектам")
    by_proj = collections.defaultdict(list)
    for ctx, proj, att in baseline:
        by_proj[proj].append((ctx, att))
    for proj, v in sorted(by_proj.items(), key=lambda x: -len(x[1]))[:8]:
        v.sort(key=lambda x: x[0])
        ctx, att = v[len(v) // 2]
        parts = ", ".join(f"{k} {n // 1000}K" for k, n in att.most_common(6) if k != "prompt_snapshot")
        print(f"  {proj:40} сессий {len(v):3}  {ctx // 1000}K токенов; символов до первого вызова: {parts}")

    print(f"\n== Топ-{a.top} сессий по весу")
    for s, title, path in sorted(sessions, key=lambda x: -weight(x[0]))[: a.top]:
        print(f"  {M(weight(s)):>7} вызовов {s['calls']:5} макс.контекст {s['maxctx'] // 1000:4}K  {title[:50]:50} {os.path.basename(path)[:8]}")

    print(f"\n== Топ-{a.top} самых больших результатов инструментов")
    for n, name, what, sid in sorted(bigs, reverse=True)[: a.top]:
        print(f"  {n // 1000:4}K {name[:40]:40} {sid} {what}")


main()
