"""Метрики качества ответов по историям сессий Claude Code (~/.claude/projects/*/*.jsonl).

Считает за период: долю реплик пользователя с маркерами недовольства, их долю сразу после компакции,
ответы с отговорками («решать вам», «не дошли руки») и сколько из них получили претензию следующей репликой,
медианную длину длинных (от 200 символов) текстовых блоков ответа.
Маркеры – регулярки, поэтому числа сравнивать только между периодами, посчитанными одной версией скрипта.

Пример:
  python scripts/answer_quality_metrics.py --since 2026-12-23 --until 2026-12-30 --json out.json --samples samples.md
"""

import argparse
import glob
import json
import os
import re
import sys

COMPLAINT = re.compile(
    r"не понял|непонятн|не ясно|нихуя не|из середины|бесполезн|для человека|по-человечески|не понимаю"
    r"|с чего ты взял|я же (просил|говорил)|сколько раз|опять|снова|дойди|белых пятен|сам не можешь"
    r"|блять|блядь|\bбля\b|нахуя|хуйн|заебал|пиздец|ебан",
    re.I,
)
ENGLISH = re.compile(r"англ\w*.{0,20}(опять|снова)|(опять|снова).{0,20}англ", re.I)
# Та же регулярка, что в scripts/Test-DeferralReply.ps1.
DEFERRAL = re.compile(
    r"не дошли руки|заново не проверял|не уточнял|решаете вы|решать вам|решение за вами|ответ за тобой"
    r"|спросить (у )?владельц|отдать .{0,20}форм-мастеру",
    re.I,
)
# Цитаты и код – упоминание фразы, а не отговорка (так же в Test-DeferralReply.ps1).
QUOTED = re.compile(r"```.*?```|`[^`]*`|«[^»]*»", re.S)
AFTER_COMPACTION = 3  # реплик пользователя после сводки компакции


def text_of(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(x.get("text", "") for x in content if isinstance(x, dict) and x.get("type") == "text")
    return ""


def is_human(text):
    t = text.strip()
    return t and not t.startswith("<") and not t.startswith("[bb message from") and len(t) < 3000


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", required=True, help="начало периода, UTC, YYYY-MM-DD")
    ap.add_argument("--until", required=True, help="конец периода (не включая), UTC, YYYY-MM-DD")
    ap.add_argument("--projects", default=os.path.expanduser("~/.claude/projects"))
    ap.add_argument("--json", help="куда записать метрики")
    ap.add_argument("--samples", help="markdown с претензиями и ответом перед ними – для разбора причин")
    a = ap.parse_args()

    m = dict(user_msgs=0, complaints=0, english_complaints=0, compactions=0,
             msgs_after_compaction=0, complaints_after_compaction=0,
             long_answers=0, deferrals=0, deferrals_then_complaint=0)
    samples = []
    answer_lengths = []
    seen = set()  # форк сессии копирует историю в новый файл с новыми uuid, но тем же временем и текстом
    for path in glob.glob(os.path.join(a.projects, "*", "*.jsonl")):
        since_compact = None
        last_answer = ""
        pending_deferral = False
        try:
            lines = open(path, encoding="utf-8").readlines()
        except OSError:
            continue
        for line in lines:
            try:
                d = json.loads(line)
            except ValueError:
                continue
            ts = d.get("timestamp", "")
            key = (d.get("type"), ts, str((d.get("message") or {}).get("content"))[:300])
            duplicate = key in seen
            seen.add(key)
            in_period = a.since <= ts[:10] < a.until and not duplicate
            msg = d.get("message") or {}
            if d.get("type") == "assistant":
                t = text_of(msg.get("content"))
                if t.strip():
                    last_answer = t
                if in_period and len(t) >= 200:
                    m["long_answers"] += 1
                    answer_lengths.append(len(t))
                    if DEFERRAL.search(QUOTED.sub(" ", t)):
                        m["deferrals"] += 1
                        pending_deferral = True
                continue
            if d.get("type") != "user" or d.get("isMeta"):
                continue
            t = text_of(msg.get("content"))
            if t.startswith("This session is being continued"):
                since_compact = 0
                if in_period:
                    m["compactions"] += 1
                continue
            if not is_human(t):
                continue
            if since_compact is not None:
                since_compact += 1
            after = since_compact is not None and since_compact <= AFTER_COMPACTION
            complaint = bool(COMPLAINT.search(t))
            if in_period:
                m["user_msgs"] += 1
                m["msgs_after_compaction"] += after
                if complaint:
                    m["complaints"] += 1
                    m["complaints_after_compaction"] += after
                    m["english_complaints"] += bool(ENGLISH.search(t))
                    if pending_deferral:
                        m["deferrals_then_complaint"] += 1
                    samples.append((ts[:16], os.path.basename(path)[:8], last_answer[-700:], t[:700]))
            pending_deferral = False

    def ratio(x, y, k=100):
        return round(x * k / y, 1) if y else None

    m["complaints_per_100_msgs"] = ratio(m["complaints"], m["user_msgs"])
    m["after_compaction_share_of_complaints"] = ratio(m["complaints_after_compaction"], m["complaints"])
    m["after_compaction_share_of_msgs"] = ratio(m["msgs_after_compaction"], m["user_msgs"])
    m["deferrals_per_1000_answers"] = ratio(m["deferrals"], m["long_answers"], 1000)
    answer_lengths.sort()
    m["median_long_answer_chars"] = answer_lengths[len(answer_lengths) // 2] if answer_lengths else None
    m["period"] = [a.since, a.until]
    out = json.dumps(m, ensure_ascii=False, indent=2)
    if a.json:
        open(a.json, "w", encoding="utf-8").write(out + "\n")
    sys.stdout.reconfigure(encoding="utf-8")
    print(out)
    if a.samples:
        samples.sort()
        with open(a.samples, "w", encoding="utf-8") as f:
            for ts, sid, ans, user in samples:
                f.write(f"## {ts}Z {sid}\n\n**Ответ:** {ans}\n\n**Пользователь:** {user}\n\n")


if __name__ == "__main__":
    main()
