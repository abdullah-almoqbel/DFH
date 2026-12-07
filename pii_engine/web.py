"""Web UI for the footprint platform (DECISIONS.md D9 — owner-sanctioned
exception: this entry point intentionally skips ownership verification; the
Engine library defaults are unchanged).

Stdlib-only HTTP server (ThreadingHTTPServer). Flow:

    GET  /              -> Arabic form: enter a Twitter handle
    POST /audit         -> starts a background audit job, redirects to status
    GET  /audit/<id>    -> auto-refreshing status page, then the full report
    GET  /download/<id> -> Excel export (.xlsx)

The audit job collects public tweets via ApifySource, classifies them with the
Kimi API (pii_engine.kimi) when API_KEY is configured — otherwise the
rule-based taxonomy is the fallback — and renders an Arabic RTL report
mirroring the sample OSINT footprint PDF. Reports live in memory only; the
web path persists nothing.
"""

from __future__ import annotations

import html
import re
import threading
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

from .excel import build_xlsx
from .footprint import (
    CONFIDENCE_LABELS_AR,
    LEVEL_LABELS_AR,
    build_report,
)
from .kimi import classify_tweets
from .normalize import SPECS_BY_KIND, dedup, normalize_record
from .taxonomy import classify, default_taxonomy

USERNAME_RE = re.compile(r"^[A-Za-z0-9_]{1,15}$")
MAX_JOBS = 50
LOADING_REFRESH_SECONDS = 3

# Job-stage labels (shown in the progress UI on each refresh).
STAGES = [
    ("collect", "جمع التغريدات", "📡"),
    ("classify", "تصنيف Kimi", "🤖"),
    ("report", "تجميع التقرير", "📊"),
]
STAGE_ORDER = {name: i for i, (name, _, _) in enumerate(STAGES)}
STAGE_PERCENT = {"collect": 25, "classify": 65, "report": 90}

SENSITIVE_NOTE_AR = "فئة حساسة (L5/L6): تُعرض الأدلة كما وردت حرفيًا دون أي استنتاج."

FONTS_HREF = (
    "https://fonts.googleapis.com/css2?family=IBM+Plex+Sans+Arabic:wght@400;600;700"
    "&family=JetBrains+Mono:wght@400;700&family=Silkscreen:wght@400;700&display=swap"
)

# Visual identity follows the DFH poster: white paper, KSU green, orange
# accents, red for HIGH risk, pixel display type and monospace body text.
CSS = """
:root { --green: #1d7a35; --green-d: #145c26; --green-l: #e9f4ec;
        --orange: #c8721a; --orange-l: #fbf0e3; --red: #c62f2f; --red-l: #fcecec;
        --ink: #1b1b1b; --muted: #6d6d6d; --line: #d6d6d6; --paper: #ffffff;
        --pixel: "Silkscreen", "Consolas", monospace;
        --mono: "JetBrains Mono", "IBM Plex Sans Arabic", "Consolas", "Tahoma", monospace;
        --arabic: "IBM Plex Sans Arabic", "Tahoma", sans-serif; }
* { box-sizing: border-box; }
body { margin: 0; background: var(--paper); color: var(--ink);
       font-family: var(--arabic); line-height: 1.75; font-size: 15px; }
.en, .prompt, .tag, .scan-row, .foot, .pct, .term .st, .term .n, .steps-list b,
.risk-top > span:first-child, .panel-title > span:first-child, .lvl-row .code,
.lvl-row .count, .sev .count, td.en, .uni .en { font-family: var(--mono); }
.wrap { max-width: 1000px; margin: 0 auto; padding: 24px 20px 48px; }
.en { direction: ltr; unicode-bidi: isolate; }
td.en { text-align: right; }
.ar { font-family: var(--arabic); }
.muted { color: var(--muted); font-size: .88rem; }
a { color: var(--green); }

/* masthead ------------------------------------------------------------ */
.uni { text-align: center; color: var(--green); letter-spacing: .25em;
       font-size: .8rem; font-weight: 700; line-height: 1.9; }
.uni .ar { letter-spacing: 0; color: var(--ink); font-weight: 400; font-size: .85rem; }
.rule { border: 0; border-top: 1px solid var(--line); margin: 18px 0 22px; }
.hero { text-align: center; margin-bottom: 28px; }
.prompt { color: var(--muted); letter-spacing: .08em; }
.prompt b { color: var(--orange); font-weight: 400; }
.logo { font-family: var(--pixel); font-weight: 700; color: var(--green);
        font-size: clamp(64px, 14vw, 128px); line-height: 1.05; letter-spacing: .04em; }
.logo i { color: var(--orange); font-style: normal; }
.name { font-family: var(--pixel); font-weight: 700; color: var(--green);
        font-size: clamp(20px, 4vw, 34px); letter-spacing: .08em; }
.name em { color: var(--orange); font-style: normal; }
.name-ar { font-family: var(--arabic); font-weight: 700; font-size: clamp(26px, 5vw, 40px);
           line-height: 1.4; }
.tag { letter-spacing: .12em; margin-top: 6px; }
.cursor { display: inline-block; width: .55em; height: 1.05em; background: var(--green);
          vertical-align: -.15em; margin-inline-start: 4px; animation: blink 1s steps(1) infinite; }
@keyframes blink { 50% { opacity: 0; } }
.topbar { display: flex; align-items: center; justify-content: space-between; gap: 16px;
          direction: ltr; flex-wrap: wrap; }
.topbar .mini { font-family: var(--pixel); font-weight: 700; color: var(--green);
                font-size: 2.2rem; line-height: 1; text-decoration: none; }
.topbar .mini i { color: var(--orange); font-style: normal; }
.topbar .mini small { display: block; font-size: .7rem; letter-spacing: .1em; margin-top: 4px; }
.topbar .mini small em { color: var(--orange); font-style: normal; }

/* window cards ---------------------------------------------------------- */
.win { border: 1.5px solid var(--green); background: var(--paper); margin-bottom: 22px; }
.win-bar { display: flex; justify-content: space-between; direction: ltr;
           background: var(--green); color: #fff; padding: 5px 12px;
           font-family: var(--pixel); font-size: .85rem; letter-spacing: .08em; }
.win-body { padding: 18px 22px 22px; }
.win-head { display: flex; justify-content: space-between; align-items: baseline;
            direction: ltr; gap: 12px; margin-bottom: 12px; flex-wrap: wrap; }
.win-head h2 { font-family: var(--pixel); font-weight: 700; color: var(--green);
               font-size: 1.7rem; margin: 0; letter-spacing: .04em; line-height: 1.2; }
.win-head .ar-label { font-family: var(--arabic); color: var(--muted); font-size: 1.05rem; }
.win.danger { border-color: var(--red); }
.win.danger .win-bar { background: var(--red); }
.win.danger .win-head h2 { color: var(--red); }
.grid2 { display: grid; grid-template-columns: 1fr 1fr; gap: 22px; }
.grid2 > .win { margin-bottom: 0; }
.grid2 + * { margin-top: 22px; }
@media (max-width: 720px) { .grid2 { grid-template-columns: 1fr; } }
h3 { font-family: var(--arabic); font-size: 1.05rem; color: var(--green-d);
     margin: 22px 0 8px; }
h3::before { content: "> "; color: var(--orange); font-family: var(--mono); }
.steps-list { list-style: none; padding: 0; margin: 0; }
.steps-list li { margin: 4px 0; }
.steps-list b { color: var(--orange); font-family: var(--mono); margin-inline-end: 8px; }
ol.arrow, ul.arrow { list-style: none; padding: 0; margin: 0; }
ol.arrow li, ul.arrow li { padding: 4px 0; font-family: var(--arabic); }
ol.arrow li::before, ul.arrow li::before { content: "> "; color: var(--orange);
                                           font-family: var(--mono); }

/* form ------------------------------------------------------------------- */
.scan-row { display: flex; direction: ltr; border: 2px solid var(--green); }
.scan-row label { background: var(--green-l); color: var(--green); padding: 12px 14px;
                  white-space: nowrap; border-right: 2px solid var(--green); }
.scan-row input { flex: 1; min-width: 0; border: 0; padding: 12px 14px; font: inherit;
                  font-size: 1.1rem; color: var(--ink); outline: none; background: #fff; }
button, .btn { display: inline-block; margin-top: 16px; padding: 11px 28px; font: inherit;
               font-weight: 700; letter-spacing: .06em; color: #fff; background: var(--green);
               border: 2px solid var(--green); border-radius: 0; cursor: pointer;
               text-decoration: none; }
button:hover, .btn:hover { background: var(--green-d); border-color: var(--green-d); }
.btn-secondary { background: #fff; color: var(--green); }
.btn-secondary:hover { background: var(--green-l); }

/* tables, badges, evidence ---------------------------------------------- */
table { width: 100%; border-collapse: collapse; }
th, td { padding: 8px 10px; border-bottom: 1px dashed var(--line); text-align: right; }
th { color: var(--green); font-size: .85rem; letter-spacing: .04em;
     border-bottom: 1.5px solid var(--green); }
.badge { display: inline-block; padding: 1px 9px; font-size: .78rem; font-weight: 700;
         border: 1.5px solid currentColor; white-space: nowrap; }
.lvl1, .lvl2, .lvl3 { background: var(--green-l); color: var(--green); }
.lvl4 { background: var(--orange-l); color: var(--orange); }
.lvl5, .lvl6 { background: var(--red-l); color: var(--red); }
.conf-high { background: var(--green-l); color: var(--green); }
.conf-medium { background: var(--orange-l); color: var(--orange); }
.conf-low { background: #f1f1f1; color: var(--muted); }
.finding { border-top: 1px dashed var(--line); padding-top: 4px; }
.finding:first-of-type { border-top: 0; }
blockquote { margin: 8px 0; padding: 8px 14px; background: #f6f8f6;
             border-right: 3px solid var(--green); font-family: var(--arabic);
             white-space: pre-wrap; word-break: break-word; }
.alert { background: var(--orange-l); border: 1.5px solid var(--orange); padding: 12px 16px;
         margin-bottom: 22px; font-family: var(--arabic); }
.alert.error { background: var(--red-l); border-color: var(--red); margin-bottom: 0; }

/* dashboard ------------------------------------------------------------- */
.dash { display: grid; grid-template-columns: 1fr 1fr; gap: 14px; }
@media (max-width: 720px) { .dash { grid-template-columns: 1fr; } }
.tiles { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
.tile { border: 1px solid var(--line); background: #fafafa; padding: 10px 14px; }
.tile .num { font-family: var(--pixel); font-weight: 700; font-size: 2rem;
             color: var(--green); line-height: 1.1; text-align: left; }
.tile .desc { font-family: var(--arabic); font-size: .8rem; color: var(--muted); }
.risk { border: 1.5px solid var(--green); background: var(--green-l); padding: 12px 16px; }
.risk.medium { border-color: var(--orange); background: var(--orange-l); }
.risk.high { border-color: var(--red); background: var(--red-l); }
.risk-top { display: flex; justify-content: space-between; direction: ltr;
            font-size: .72rem; letter-spacing: .1em; color: var(--muted); }
.risk-word { font-family: var(--pixel); font-weight: 700; font-size: 3rem; line-height: 1.1;
             color: var(--green); direction: ltr; text-align: left; }
.risk.medium .risk-word { color: var(--orange); }
.risk.high .risk-word { color: var(--red); }
.risk-sub { font-family: var(--arabic); font-size: .9rem; }
.strip { display: flex; gap: 4px; direction: ltr; margin-top: 10px; }
.strip span { flex: 1; text-align: center; font-size: .72rem; font-weight: 700;
              border: 1.5px solid var(--line); background: #fff; color: var(--muted); }
.strip .on.l1, .strip .on.l2, .strip .on.l3 { background: var(--green); border-color: var(--green); color: #fff; }
.strip .on.l4 { background: var(--orange); border-color: var(--orange); color: #fff; }
.strip .on.l5, .strip .on.l6 { background: var(--red); border-color: var(--red); color: #fff; }
.panel { border: 1px solid var(--line); padding: 12px 14px; }
.panel-title { display: flex; justify-content: space-between; direction: ltr;
               font-size: .72rem; letter-spacing: .1em; color: var(--orange);
               margin-bottom: 8px; }
.panel-title .ar { color: var(--ink); letter-spacing: 0; font-weight: 700; }
.lvl-row { display: grid; grid-template-columns: 34px 1fr 90px 24px; gap: 8px;
           align-items: center; direction: ltr; font-size: .8rem; padding: 2px 0; }
.lvl-row .code { color: var(--green); font-weight: 700; }
.lvl-row .label { font-family: var(--arabic); text-align: right; direction: rtl;
                  white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.lvl-row .track { height: 8px; background: #eee; }
.lvl-row .fill { height: 100%; background: var(--green); }
.lvl-row.l4 .fill { background: var(--orange); }
.lvl-row.l5 .fill, .lvl-row.l6 .fill { background: var(--red); }
.lvl-row .count { text-align: right; font-weight: 700; }
.sev { display: flex; justify-content: space-between; align-items: center; direction: ltr;
       border: 1.5px solid var(--green); padding: 6px 12px; margin-bottom: 8px; }
.sev:last-child { margin-bottom: 0; }
.sev b { font-family: var(--pixel); font-size: 1.15rem; color: var(--green); }
.sev .ar { font-size: .85rem; }
.sev .count { font-weight: 700; font-size: 1.1rem; }
.sev.medium { border-color: var(--orange); }
.sev.medium b { color: var(--orange); }
.sev.high { border-color: var(--red); }
.sev.high b { color: var(--red); }

/* activity charts ------------------------------------------------------- */
.bars { display: flex; align-items: flex-end; gap: 3px; height: 140px; direction: ltr; }
.bar { flex: 1; background: var(--green); min-height: 2px; position: relative; }
.bar.peak { background: var(--orange); }
.bar span { position: absolute; bottom: -22px; left: 0; right: 0; text-align: center;
            font-size: .65rem; color: var(--muted); }
.chart-labels { height: 26px; }
.weekday-bars { display: flex; align-items: flex-end; gap: 6px; height: 120px;
                direction: ltr; margin: 24px 0 36px; }
.weekday-bars .wbar { flex: 1; background: var(--green); min-height: 3px;
                      position: relative; text-align: center; }
.weekday-bars .wbar.peak { background: var(--orange); }
.weekday-bars .wbar span { position: absolute; bottom: -24px; left: 0; right: 0;
                           font-size: .7rem; color: var(--muted); font-family: var(--arabic); }
.weekday-bars .wbar em { position: absolute; top: -20px; left: 0; right: 0;
                         font-size: .75rem; font-style: normal; }
.timeline { margin: 16px 0; }
.tl-row { display: flex; align-items: center; gap: 10px; margin-bottom: 8px; }
.tl-label { width: 170px; flex-shrink: 0; font-size: .82rem; text-align: left;
            overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.tl-track { flex: 1; height: 26px; background: #f3f3f3; display: flex; overflow: hidden;
            border: 1px solid var(--line); }
.tl-seg { height: 100%; display: flex; align-items: center; justify-content: center;
          font-size: .7rem; color: #fff; font-weight: 700; min-width: 0; }
.tl-legend { display: flex; flex-wrap: wrap; gap: 10px; margin-top: 12px;
             font-size: .8rem; color: var(--muted); }
.tl-legend span { display: inline-flex; align-items: center; gap: 4px; }
.tl-legend i { width: 14px; height: 14px; display: inline-block; }
.meta-grid { display: grid; grid-template-columns: repeat(4, 1fr); gap: 10px; margin: 6px 0 10px; }
@media (max-width: 720px) { .meta-grid { grid-template-columns: 1fr 1fr; } }
.meta-card { border: 1px solid var(--line); background: #fafafa; padding: 10px; text-align: center; }
.meta-card .num { font-family: var(--pixel); font-size: 1.5rem; font-weight: 700; color: var(--green); }
.meta-card .desc { font-size: .75rem; color: var(--muted); font-family: var(--arabic); }

/* loading ---------------------------------------------------------------- */
.term { background: #fbfbf8; border: 1px dashed var(--line); padding: 14px 16px; }
.term .line { display: flex; gap: 10px; align-items: baseline; padding: 3px 0; }
.term .st { direction: ltr; font-weight: 700; width: 44px; color: var(--muted); }
.term .done .st { color: var(--green); }
.term .active .st { color: var(--orange); animation: blink 1s steps(1) infinite; }
.term .active { font-weight: 700; }
.term .n { color: var(--orange); }
.blocks { display: flex; gap: 3px; direction: ltr; margin: 18px 0 8px; }
.blocks span { flex: 1; height: 16px; border: 1.5px solid var(--green); }
.blocks span.on { background: var(--green); }
.pct { direction: ltr; text-align: left; color: var(--green); font-weight: 700; }

/* footer ----------------------------------------------------------------- */
.foot { border-top: 1px solid var(--line); margin-top: 30px; padding-top: 14px;
        display: flex; justify-content: space-between; direction: ltr; flex-wrap: wrap;
        gap: 8px; font-size: .78rem; color: var(--muted); letter-spacing: .06em; }
.foot b { color: var(--orange); font-weight: 400; }
"""


def _esc(value) -> str:
    return html.escape(str(value), quote=True)


LOGO_HTML = "D<i>.</i>F<i>.</i>H<i>_</i>"


def _page(title: str, body: str, *, refresh: int | None = None) -> str:
    meta = (
        f'<meta http-equiv="refresh" content="{refresh}">' if refresh else ""
    )
    footer = (
        '<div class="foot"><span><b>&gt;</b> D.F.H — Digital Footprint Hunter</span>'
        "<span>King Saud University · Applied Information Systems · ISY 497</span></div>"
    )
    return (
        "<!DOCTYPE html><html lang=\"ar\" dir=\"rtl\"><head>"
        '<meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<link rel="preconnect" href="https://fonts.googleapis.com">'
        '<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>'
        f'<link rel="stylesheet" href="{FONTS_HREF}">'
        f"<title>{_esc(title)}</title>{meta}<style>{CSS}</style></head>"
        f"<body><div class=\"wrap\">{body}{footer}</div></body></html>"
    )


def _university() -> str:
    return (
        '<div class="uni"><div class="en">KING SAUD UNIVERSITY</div>'
        '<div class="en">COLLEGE OF APPLIED COMPUTER SCIENCES</div>'
        '<div class="ar">جامعة الملك سعود - كلية علوم الحاسب التطبيقي</div></div>'
        '<hr class="rule">'
    )


def _hero() -> str:
    return (
        _university()
        + '<div class="hero">'
        '<div class="prompt en">C:\\&gt; <b>dfh --scan me</b></div>'
        f'<div class="logo en">{LOGO_HTML}</div>'
        '<div class="name en">DIGITAL FOOTPRINT <em>HUNTER</em></div>'
        '<div class="name-ar">صائد البصمة الرقمية</div>'
        '<div class="tag en">See what the internet knows about you.<span class="cursor"></span></div>'
        "</div>"
    )


def _topbar(command: str) -> str:
    return (
        _university()
        + '<div class="topbar">'
        f'<a class="mini" href="/">{LOGO_HTML}'
        "<small>DIGITAL FOOTPRINT <em>HUNTER</em></small></a>"
        f'<div class="prompt en">C:\\&gt; <b>{_esc(command)}</b><span class="cursor"></span></div>'
        "</div><hr class=\"rule\">"
    )


def _win(file: str, title_en: str, title_ar: str, body: str, cls: str = "") -> str:
    return (
        f'<section class="win {cls}">'
        f'<div class="win-bar"><span>{_esc(file)}</span><span>[X]</span></div>'
        '<div class="win-body">'
        f'<div class="win-head"><h2>{_esc(title_en)}</h2>'
        f'<span class="ar-label">{_esc(title_ar)}</span></div>'
        f"{body}</div></section>"
    )


def render_form(error: str | None = None) -> str:
    alert = f'<div class="alert">{_esc(error)}</div>' if error else ""
    scan = f"""
{alert}
<p class="ar">أدخل اسم المستخدم في تويتر (X) ليتم جمع تغريداته العامة وتصنيف ما تكشفه
من معلومات، ثم إنشاء تقرير البصمة الكامل.</p>
<form method="post" action="/audit">
  <div class="scan-row">
    <label for="username">C:\\&gt; dfh --scan @</label>
    <input type="text" id="username" name="username" placeholder="username" required
           autocomplete="off" pattern="[A-Za-z0-9_]{{1,15}}">
  </div>
  <button type="submit">[ ابدأ الفحص ]</button>
</form>"""
    problem = """
<p class="ar">آثار عامة صغيرة، مثل تغريدة أو نبذة تعريفية، يمكن <b>ربطها معًا</b>
لتكشف من أنت، وأين تعمل، وكيف يمكن الوصول إليك.</p>
<p class="ar">يستغل المهاجمون ذلك في <b style="color:var(--orange)">الهندسة الاجتماعية</b>.</p>"""
    how = """
<ul class="steps-list ar">
  <li><b>01</b>جمع التغريدات العامة فقط</li>
  <li><b>02</b>كشف البيانات الحساسة (عربي + إنجليزي)</li>
  <li><b>03</b>تقييم مستوى الخطورة (L1–L6)</li>
  <li><b>04</b>تقرير مفصّل قابل للتصدير</li>
</ul>"""
    legend = """
<div class="sev"><b>LOW</b><span class="ar">انكشاف محدود</span></div>
<div class="sev medium"><b>MEDIUM</b><span class="ar">يمكن الربط والتواصل</span></div>
<div class="sev high"><b>HIGH</b><span class="ar">معرّفات وفئات حساسة مكشوفة</span></div>"""
    body = (
        _hero()
        + _win("SCAN.EXE", "START SCAN", "ابدأ الفحص", scan)
        + '<div class="grid2">'
        + _win("PROBLEM.TXT", "THE PROBLEM", "المشكلة", problem)
        + _win("HOW.BAT", "HOW IT WORKS", "آلية العمل", how)
        + "</div>"
        + _win("RESULT.LOG", "RISK SCORE", "مستوى الخطورة", legend)
        + '<p class="muted ar">فحص سلبي للبيانات العامة فقط. الفئات الحساسة تُعرض كأدلة '
        "حرفية دون استنتاجات.</p>"
    )
    return _page("D.F.H — صائد البصمة الرقمية", body)


def render_loading(subject: str, stage: str | None = None) -> str:
    stage = stage or "collect"
    pct = STAGE_PERCENT.get(stage, 10)
    lines = []
    for index, (name, label, _icon) in enumerate(STAGES, start=1):
        order, current = STAGE_ORDER.get(name, 0), STAGE_ORDER.get(stage, 0)
        if order < current:
            css, status = "done", "[OK]"
        elif name == stage:
            css, status = "active", "[..]"
        else:
            css, status = "", "[  ]"
        lines.append(
            f'<div class="line {css}"><span class="st">{status}</span>'
            f'<span class="n">{index:02d}</span><span class="ar">{label}</span></div>'
        )
    filled = round(pct / 5)
    blocks = "".join(
        f'<span class="{"on" if i < filled else ""}"></span>' for i in range(20)
    )
    inner = f"""
<p class="ar">يتم الآن فحص الحساب <b class="en">@{_esc(subject)}</b> — تُحدَّث الصفحة تلقائيًا.</p>
<div class="term">{"".join(lines)}</div>
<div class="blocks">{blocks}</div>
<div class="pct">{pct}%</div>
<p class="muted ar">قد يستغرق هذا عدة دقائق حسب عدد التغريدات، فتصنيف Kimi يحتاج وقتًا للتحليل.</p>"""
    body = _topbar(f"dfh --scan @{subject}") + _win(
        "SCANNING.EXE", "SCANNING", "جارٍ إنشاء التقرير", inner
    )
    return _page("جارٍ إنشاء التقرير", body, refresh=LOADING_REFRESH_SECONDS)


def render_error(message: str) -> str:
    inner = (
        f'<div class="alert error">{_esc(message)}</div>'
        '<a class="btn btn-secondary" href="/">&lt; العودة إلى الصفحة الرئيسية</a>'
    )
    body = _topbar("dfh --scan") + _win(
        "ERROR.LOG", "SCAN FAILED", "تعذّر إنشاء التقرير", inner, "danger"
    )
    return _page("خطأ", body)


def _fmt_dt(iso: str | None) -> str:
    if not iso:
        return "غير متاح"
    try:
        return datetime.fromisoformat(iso).astimezone(timezone.utc).strftime(
            "%Y-%m-%d %H:%M UTC"
        )
    except ValueError:
        return str(iso)


WEEKDAY_NAMES_AR = ["الإثنين", "الثلاثاء", "الأربعاء", "الخميس", "الجمعة", "السبت", "الأحد"]

# Distinct colors for device timeline segments
_TIMELINE_COLORS = [
    "#1d7a35", "#c8721a", "#c62f2f", "#4f9a62", "#e0a35a",
    "#145c26", "#8a5214", "#86bf94", "#9e2626", "#555555",
]


def _hours_chart(hours: list) -> str:
    peak_val = max(hours) or 1
    peak_hour = hours.index(peak_val) if peak_val else -1
    bars = []
    for hour, count in enumerate(hours):
        height = max(int(count / peak_val * 100), 2) if count else 1
        is_peak = hour == peak_hour and count > 0
        css = "bar peak" if is_peak else "bar"
        label = f"<span>{hour:02d}</span>" if hour % 3 == 0 else "<span></span>"
        title = f"{hour:02d}:00 UTC — {count} تغريدة"
        if is_peak:
            title += " (ذروة النشاط)"
        bars.append(
            f'<div class="{css}" style="height:{height}%" title="{_esc(title)}">{label}</div>'
        )
    chart = '<div class="bars">' + "".join(bars) + '</div><div class="chart-labels"></div>'
    if peak_val and peak_val > 0:
        chart += f'<p class="muted">ذروة النشاط عند الساعة {peak_hour:02d}:00 UTC ({peak_val} تغريدة)</p>'
    return chart


def _weekday_chart(weekdays: list) -> str:
    peak_val = max(weekdays) or 1
    peak_day = weekdays.index(peak_val) if peak_val else -1
    bars = []
    for day, count in enumerate(weekdays):
        height = max(int(count / peak_val * 100), 3) if count else 1
        is_peak = day == peak_day and count > 0
        css = "wbar peak" if is_peak else "wbar"
        name = WEEKDAY_NAMES_AR[day]
        short = name
        title = f"{name} — {count} تغريدة"
        if is_peak:
            title += " (ذروة الأسبوع)"
        bars.append(
            f'<div class="{css}" style="height:{height}%" title="{_esc(title)}">'
            f'{"<em>" + str(count) + "</em>" if count else ""}'
            f'<span>{short}</span></div>'
        )
    chart = '<div class="weekday-bars">' + "".join(bars) + '</div>'
    if peak_val:
        chart += f'<p class="muted">أكثر يوم نشاطًا: {WEEKDAY_NAMES_AR[peak_day]} ({peak_val} تغريدة)</p>'
    return chart


def _device_timeline(clients_by_month: dict) -> str:
    """Horizontal bar chart showing each device's usage across months."""
    if not clients_by_month:
        return ""
    # Collect all months across all devices to build a shared time axis
    all_months = sorted({m for months in clients_by_month.values() for m, _ in months})
    if not all_months:
        return ""
    total_months = len(all_months)
    # Sort devices by total tweets descending
    sorted_devices = sorted(
        clients_by_month.items(),
        key=lambda kv: sum(c for _, c in kv[1]),
        reverse=True,
    )
    # Assign colors per device (not per month)
    color_map = {}
    for i, (device, _) in enumerate(sorted_devices):
        color_map[device] = _TIMELINE_COLORS[i % len(_TIMELINE_COLORS)]
    rows = []
    for device, months in sorted_devices:
        count_map = dict(months)
        segs = []
        for month in all_months:
            count = count_map.get(month, 0)
            if count > 0:
                width = max(round(100 / total_months), 5)
                color = color_map[device]
                segs.append(
                    f'<div class="tl-seg" style="background:{color};flex:{width}" '
                    f'title="{_esc(month)} — {count} تغريدة">{count}</div>'
                )
        track = f'<div class="tl-track">{"".join(segs)}</div>' if segs else '<div class="tl-track"></div>'
        rows.append(
            f'<div class="tl-row"><div class="tl-label" title="{_esc(device)}">{_esc(device)}</div>{track}</div>'
        )
    # Legend — shows devices, not months
    legend_items = []
    for device, _ in sorted_devices:
        legend_items.append(
            f'<span><i style="background:{color_map[device]}"></i>{_esc(device)}</span>'
        )
    legend = '<div class="tl-legend">' + "".join(legend_items) + '</div>'
    return '<div class="timeline">' + "".join(rows) + legend + '</div>'
    """Horizontal bar chart showing each device's usage across months."""
    if not clients_by_month:
        return ""
    # Collect all months across all devices to build a shared time axis
    all_months = sorted({m for months in clients_by_month.values() for m, _ in months})
    if not all_months:
        return ""
    total_months = len(all_months)
    color_map = {}
    for i, month in enumerate(all_months):
        color_map[month] = _TIMELINE_COLORS[i % len(_TIMELINE_COLORS)]
    rows = []
    # Sort devices by total tweets descending
    sorted_devices = sorted(
        clients_by_month.items(),
        key=lambda kv: sum(c for _, c in kv[1]),
        reverse=True,
    )
    for device, months in sorted_devices:
        count_map = dict(months)
        segs = []
        for month in all_months:
            count = count_map.get(month, 0)
            if count > 0:
                width = max(round(100 / total_months), 5)
                color = color_map[month]
                segs.append(
                    f'<div class="tl-seg" style="background:{color};flex:{width}" '
                    f'title="{_esc(month)} — {count} تغريدة">{count}</div>'
                )
        track = f'<div class="tl-track">{"".join(segs)}</div>' if segs else '<div class="tl-track"></div>'
        rows.append(
            f'<div class="tl-row"><div class="tl-label" title="{_esc(device)}">{_esc(device)}</div>{track}</div>'
        )
    # Legend
    legend_items = []
    for month in all_months:
        legend_items.append(
            f'<span><i style="background:{color_map[month]}"></i>{_esc(month)}</span>'
        )
    legend = '<div class="tl-legend">' + "".join(legend_items) + '</div>'
    return '<div class="timeline">' + "".join(rows) + legend + '</div>'


RISK_LEVELS = {
    "low": ("LOW", "انكشاف محدود"),
    "medium": ("MEDIUM", "يمكن الربط والتواصل"),
    "high": ("HIGH", "معرّفات وفئات حساسة مكشوفة"),
}


def _risk_of(level: int) -> str:
    if level >= 5:
        return "high"
    if level == 4:
        return "medium"
    return "low"


def _dashboard(report: dict) -> str:
    findings = report["findings"]
    profile = report["profile"]
    levels = [int(f["level"]) for f in findings]
    top = max(levels) if levels else 0
    risk = _risk_of(top)
    word, desc = RISK_LEVELS[risk]
    sub = f"{desc} — أعلى مستوى L{top}" if top else "لم تُرصد انكشافات"

    tiles = "".join(
        f'<div class="tile"><div class="num">{num}</div><div class="desc">{label}</div></div>'
        for num, label in (
            (len(findings), "انكشاف مكتشف"),
            (profile["tweets_analyzed"], "تغريدة محلَّلة"),
            (len(report["mentions"]), "حساب مذكور"),
            (len(report["domains"]), "رابط خارجي"),
        )
    )
    strip = "".join(
        f'<span class="l{lvl}{" on" if lvl <= top else ""}">L{lvl}</span>'
        for lvl in range(1, 7)
    )
    risk_tile = (
        f'<div class="risk {risk}"><div class="risk-top"><span>RISK SCORE</span>'
        '<span class="ar">مستوى الخطورة</span></div>'
        f'<div class="risk-word">{word}</div><div class="risk-sub">{_esc(sub)}</div>'
        f'<div class="strip">{strip}</div></div>'
    )

    counts = {lvl: levels.count(lvl) for lvl in range(1, 7)}
    peak = max(counts.values()) or 1
    level_rows = "".join(
        f'<div class="lvl-row l{lvl}"><span class="code">L{lvl}</span>'
        f'<span class="label">{_esc(LEVEL_LABELS_AR[lvl])}</span>'
        f'<span class="track"><span class="fill" style="display:block;width:{round(counts[lvl] / peak * 100)}%"></span></span>'
        f'<span class="count">{counts[lvl]}</span></div>'
        for lvl in range(1, 7)
    )
    sev_counts = {"low": 0, "medium": 0, "high": 0}
    for lvl in levels:
        sev_counts[_risk_of(lvl)] += 1
    sev_rows = "".join(
        f'<div class="sev {key}"><b>{RISK_LEVELS[key][0]}</b>'
        f'<span class="ar">{RISK_LEVELS[key][1]}</span>'
        f'<span class="count">{sev_counts[key]}</span></div>'
        for key in ("low", "medium", "high")
    )
    inner = (
        f'<div class="dash"><div class="tiles">{tiles}</div>{risk_tile}'
        '<div class="panel"><div class="panel-title"><span>&gt; DISCLOSURE LEVELS</span>'
        f'<span class="ar">مستويات الإفصاح</span></div>{level_rows}</div>'
        '<div class="panel"><div class="panel-title"><span>&gt; RISK BREAKDOWN</span>'
        f'<span class="ar">توزيع الخطورة</span></div>{sev_rows}</div></div>'
    )
    return _win(
        "DASHBOARD.EXE", "DASHBOARD", f"@{profile['handle']} — لوحة المؤشرات", inner
    )


def render_report(report: dict) -> str:
    profile = report["profile"]
    parts = [_topbar(f"dfh --scan @{report['subject']}"), _dashboard(report)]

    # --- subject info ----------------------------------------------------
    classifier = "Kimi AI" if report["kimi_used"] else "التصنيف القاعدي المدمج"
    display = profile.get("display_name") or "غير متاح"
    parts.append(
        _win(
            "SUBJECT.DAT",
            "SUBJECT",
            "بيانات الحساب",
            f"""
<table>
  <tr><th>الحساب</th><td class="en">@{_esc(profile['handle'])}</td></tr>
  <tr><th>الاسم المعروض</th><td>{_esc(display)}</td></tr>
  <tr><th>التغريدات المحلَّلة</th><td>{profile['tweets_analyzed']}</td></tr>
  <tr><th>أقدم تغريدة</th><td class="en">{_esc(_fmt_dt(profile.get('oldest_tweet')))}</td></tr>
  <tr><th>أحدث تغريدة</th><td class="en">{_esc(_fmt_dt(profile.get('newest_tweet')))}</td></tr>
  <tr><th>وقت إنشاء التقرير</th><td class="en">{_esc(_fmt_dt(report['generated_at']))}</td></tr>
  <tr><th>المصنِّف</th><td>{_esc(classifier)}</td></tr>
</table>""",
        )
    )
    if not report["kimi_used"]:
        if report.get("kimi_error"):
            parts.append(
                f'<div class="alert">فشل تصنيف Kimi ({_esc(report["kimi_error"])}) '
                "— عُرضت نتائج التصنيف القاعدي المدمج بدلًا منه.</div>"
            )
        else:
            parts.append(
                '<div class="alert">مفتاح API_KEY غير مُعدّ — عُرضت نتائج '
                "التصنيف القاعدي المدمج بدلًا من تصنيف Kimi.</div>"
            )

    # --- summary & attack value -------------------------------------------
    if report.get("summary"):
        parts.append(
            _win("SUMMARY.TXT", "SUMMARY", "الملخص التنفيذي",
                 f'<p class="ar">{_esc(report["summary"])}</p>')
        )
    if report.get("attack_value"):
        items = "".join(f"<li>{_esc(point)}</li>" for point in report["attack_value"])
        parts.append(
            _win("ATTACK.LOG", "ATTACK VALUE", "قيمة الهجوم",
                 f'<ol class="arrow">{items}</ol>', "danger")
        )

    # --- findings table ---------------------------------------------------
    rows = []
    for finding in report["findings"]:
        conf = finding.get("confidence", "medium")
        conf_text = CONFIDENCE_LABELS_AR.get(conf, conf)
        rows.append(
            "<tr>"
            f"<td class='en'>{_esc(finding['id'])}</td>"
            f"<td class='ar'>{_esc(finding['title_ar'])}<br>"
            f"<span class='muted en'>{_esc(finding['category'])}</span></td>"
            f"<td><span class='badge lvl{finding['level']}'>L{finding['level']} — "
            f"{_esc(LEVEL_LABELS_AR[finding['level']])}</span></td>"
            f"<td><span class='badge conf-{conf}'>{_esc(conf_text)}</span></td>"
            f"<td>{len(finding['evidence'])}</td>"
            "</tr>"
        )
    findings_table = (
        "<table><tr><th>المعرف</th><th>الفئة</th><th>المستوى</th><th>الموثوقية</th><th>الأدلة</th></tr>"
        + "".join(rows)
        + "</table>"
        if rows
        else "<p class='muted'>لم يتم العثور على انكشافات في التغريدات المحلَّلة.</p>"
    )
    parts.append(_win("FINDINGS.CSV", "FINDINGS", "جدول النتائج", findings_table))

    # --- finding details --------------------------------------------------
    details = []
    for finding in report["findings"]:
        evidence = "".join(f"<blockquote>{_esc(e)}</blockquote>" for e in finding["evidence"])
        note = (
            f'<p class="muted ar">{SENSITIVE_NOTE_AR}</p>' if finding["sensitive"] else ""
        )
        conf = finding.get("confidence", "medium")
        conf_text = CONFIDENCE_LABELS_AR.get(conf, conf)
        details.append(
            f"<div class='finding'><h3>{_esc(finding['id'])} — {_esc(finding['title_ar'])} "
            f"<span class='badge lvl{finding['level']}'>L{finding['level']}</span> "
            f"<span class='badge conf-{conf}'>موثوقية: {_esc(conf_text)}</span></h3>"
            f"{note}{evidence}</div>"
        )
    if details:
        parts.append(_win("EVIDENCE.TXT", "EVIDENCE", "تفاصيل النتائج", "".join(details)))

    # --- activity ----------------------------------------------------------
    activity = report["activity"]
    hours = activity["hours"]
    total_tweets = sum(hours)
    peak_hour_val = max(hours) if hours else 0
    peak_hour = hours.index(peak_hour_val) if peak_hour_val else 0
    weekdays = activity.get("weekdays", [0] * 7)
    peak_day_val = max(weekdays) if weekdays else 0
    peak_day = weekdays.index(peak_day_val) if peak_day_val else 0

    stat_cards = ""
    if total_tweets:
        stat_cards = f"""
<div class="meta-grid">
  <div class="meta-card"><div class="num">{total_tweets}</div><div class="desc">تغريدات ذات طابع زمني</div></div>
  <div class="meta-card"><div class="num">{peak_hour:02d}:00</div><div class="desc">ساعة الذروة (UTC) — {peak_hour_val} تغريدة</div></div>
  <div class="meta-card"><div class="num">{WEEKDAY_NAMES_AR[peak_day]}</div><div class="desc">أكثر يوم نشاطًا — {peak_day_val} تغريدة</div></div>
  <div class="meta-card"><div class="num">{len(activity.get('clients', []))}</div><div class="desc">الأجهزة والتطبيقات</div></div>
</div>"""

    activity_html = stat_cards
    activity_html += f"<h3>توزيع ساعات النشر (UTC)</h3>{_hours_chart(hours)}"
    activity_html += f"<h3>النشاط حسب أيام الأسبوع</h3>{_weekday_chart(weekdays)}"
    if activity["months"]:
        rows = "".join(
            f"<tr><td class='en'>{_esc(month)}</td><td>{count}</td></tr>"
            for month, count in activity["months"]
        )
        activity_html += (
            "<h3>النشاط الشهري</h3><table><tr><th>الشهر</th><th>التغريدات</th></tr>"
            f"{rows}</table>"
        )
    if activity["clients"]:
        rows = "".join(
            f"<tr><td class='en'>{_esc(name)}</td><td>{count}</td></tr>"
            for name, count in activity["clients"]
        )
        activity_html += (
            "<h3>الأجهزة والتطبيقات</h3><table><tr><th>المصدر</th><th>التغريدات</th></tr>"
            f"{rows}</table>"
        )
    clients_by_month = activity.get("clients_by_month", {})
    if clients_by_month:
        activity_html += (
            "<h3>التسلسل الزمني لاستخدام الأجهزة</h3>"
            + _device_timeline(clients_by_month)
        )
    parts.append(
        _win("ACTIVITY.LOG", "ACTIVITY", "تحليل النشاط والبيانات الوصفية", activity_html)
    )

    # --- mentions & domains -------------------------------------------------
    pivots = []
    if report["mentions"]:
        rows = "".join(
            f"<tr><td class='en'>@{_esc(handle)}</td><td>{count}</td></tr>"
            for handle, count in report["mentions"]
        )
        pivots.append(
            _win("PIVOTS.LST", "MENTIONS", "الحسابات المذكورة",
                 "<table><tr><th>الحساب</th><th>مرات الذكر</th></tr>"
                 f"{rows}</table>")
        )
    if report["domains"]:
        rows = "".join(
            f"<tr><td class='en'>{_esc(domain)}</td><td>{count}</td></tr>"
            for domain, count in report["domains"]
        )
        pivots.append(
            _win("LINKS.LST", "LINKS", "الروابط الخارجية",
                 "<table><tr><th>النطاق</th><th>المرات</th></tr>"
                 f"{rows}</table>")
        )
    if len(pivots) == 2:
        parts.append('<div class="grid2">' + "".join(pivots) + "</div>")
    else:
        parts.extend(pivots)

    # --- download & methodology ---------------------------------------------
    export = (
        '<p class="muted ar">حمّل نسخة Excel (.xlsx) من هذا التقرير.</p>'
        f'<a class="btn" href="/download/{report.get("_job_id", "")}">[ تحميل Excel ]</a> '
        '<a class="btn btn-secondary" href="/">[ فحص جديد ]</a>'
    )
    method = (
        '<p class="muted ar">جُمعت البيانات من التغريدات العامة عبر Apify وصُنّفت بواسطة '
        "نموذج Kimi وفق تصنيف الإفصاح سداسي المستويات. الفئات الحساسة (L5/L6) تُعرض "
        "كأدلة حرفية فقط دون استنتاجات. لا يُخزَّن أي محتوى على الخادم — يبقى التقرير "
        "في الذاكرة ويُفقد عند إعادة تشغيل الخدمة.</p>"
    )
    parts.append(
        '<div class="grid2">'
        + _win("EXPORT.BAT", "EXPORT", "تصدير التقرير", export)
        + _win("README.TXT", "METHOD", "المنهجية", method)
        + "</div>"
    )
    return _page(f"D.F.H — @{report['subject']}", "".join(parts))


# --------------------------------------------------------------------------
# audit pipeline
# --------------------------------------------------------------------------


def sanitize_username(raw: str) -> str | None:
    """Accept 'name' or '@name'; return the bare handle or None if invalid."""
    handle = (raw or "").strip().lstrip("@").strip()
    return handle if USERNAME_RE.match(handle) else None


NO_TWEETS_MESSAGE = (
    "لم يُرجع Apify أي تغريدات لهذا الحساب. تأكد من صحة اسم المستخدم وأن الحساب "
    "عام، ومن أن ACTOR_ID في ملف .env يشير إلى أداة جمع مدعومة ولديك رصيد كافٍ في Apify. "
    "الخطة المجانية في Apify محدودة بعدد تشغيلات شهري، وقد تُرجع الأداة نتائج فارغة عند تجاوزه."
)


def run_audit_job(subject: str, *, source, kimi_client=None, taxonomy=None) -> dict:
    """Collect -> classify (Kimi, else rule-based fallback) -> report dict.

    A Kimi failure degrades to the rule-based classifier with a `kimi_error`
    banner on the report; a collection failure raises and renders the error
    page."""
    try:
        records = source.collect(subject, "twitter")
    except Exception as exc:
        raise RuntimeError(f"فشل جمع التغريدات عبر Apify: {exc}") from exc
    tweets = [r.data for r in records if r.kind == "post"]
    if not tweets:
        raise RuntimeError(NO_TWEETS_MESSAGE)

    kimi_data = None
    kimi_error = None
    if kimi_client is not None:
        try:
            kimi_data = classify_tweets(kimi_client, subject, tweets)
        except Exception as exc:
            kimi_error = str(exc) or type(exc).__name__

    if kimi_data is not None:
        report = build_report(subject, tweets, kimi_data=kimi_data)
    else:
        normalized = [
            normalize_record(record, SPECS_BY_KIND[record.kind])
            for record in records
            if record.kind in SPECS_BY_KIND
        ]
        unique = dedup(normalized)
        findings = classify(subject, unique.records, taxonomy or default_taxonomy())
        report = build_report(subject, tweets, rule_findings=findings)
    if kimi_error:
        report["kimi_error"] = kimi_error
    return report


# --------------------------------------------------------------------------
# HTTP server
# --------------------------------------------------------------------------


def create_server(
    port: int,
    *,
    source,
    kimi_client=None,
    taxonomy=None,
    secrets_to_scrub=(),
) -> ThreadingHTTPServer:
    jobs: dict = {}
    lock = threading.Lock()
    secrets = tuple(s for s in secrets_to_scrub if s)

    def _scrub(message: str) -> str:
        for secret in secrets:
            message = message.replace(str(secret), "***")
        return message

    def _work(job_id: str, subject: str) -> None:
        try:
            with lock:
                jobs[job_id]["stage"] = "collect"
            try:
                records = source.collect(subject, "twitter")
            except Exception as exc:
                raise RuntimeError(f"فشل جمع التغريدات عبر Apify: {exc}") from exc
            tweets = [r.data for r in records if r.kind == "post"]
            if not tweets:
                raise RuntimeError(NO_TWEETS_MESSAGE)

            with lock:
                jobs[job_id]["stage"] = "classify"
            kimi_data = None
            kimi_error = None
            if kimi_client is not None:
                try:
                    kimi_data = classify_tweets(kimi_client, subject, tweets)
                except Exception as exc:
                    kimi_error = str(exc) or type(exc).__name__

            with lock:
                jobs[job_id]["stage"] = "report"
            if kimi_data is not None:
                report = build_report(subject, tweets, kimi_data=kimi_data)
            else:
                normalized = [
                    normalize_record(record, SPECS_BY_KIND[record.kind])
                    for record in records
                    if record.kind in SPECS_BY_KIND
                ]
                unique = dedup(normalized)
                findings = classify(subject, unique.records, taxonomy or default_taxonomy())
                report = build_report(subject, tweets, rule_findings=findings)
            if kimi_error:
                report["kimi_error"] = kimi_error
            report["_job_id"] = job_id
        except Exception as exc:  # surfaced on the job's error page
            with lock:
                jobs[job_id].update(status="error", error=_scrub(str(exc) or type(exc).__name__))
            return
        if report.get("kimi_error"):
            report["kimi_error"] = _scrub(report["kimi_error"])
        with lock:
            jobs[job_id].update(status="done", report=report)

    class Handler(BaseHTTPRequestHandler):
        def _send(self, body: str, status: int = 200) -> None:
            payload = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self) -> None:  # noqa: N802 (stdlib naming)
            if self.path == "/":
                self._send(render_form())
                return
            match = re.fullmatch(r"/audit/([0-9a-f]{32})", self.path)
            if match:
                with lock:
                    job = jobs.get(match.group(1))
                if job is None:
                    self._send(render_error("المهمة غير موجودة أو انتهت صلاحيتها."), 404)
                elif job["status"] == "running":
                    self._send(render_loading(job["subject"], job.get("stage")))
                elif job["status"] == "error":
                    self._send(render_error(job["error"]))
                else:
                    self._send(render_report(job["report"]))
                return
            dl_match = re.fullmatch(r"/download/([0-9a-f]{32})", self.path)
            if dl_match:
                with lock:
                    job = jobs.get(dl_match.group(1))
                if job is None or job["status"] != "done":
                    self._send(render_error("التقرير غير جاهز أو غير موجود."), 404)
                    return
                xlsx_bytes = build_xlsx(job["report"])
                self.send_response(200)
                self.send_header("Content-Type", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
                self.send_header("Content-Disposition", f'attachment; filename="footprint_{job["subject"]}.xlsx"')
                self.send_header("Content-Length", str(len(xlsx_bytes)))
                self.end_headers()
                self.wfile.write(xlsx_bytes)
                return
            self._send(render_error("الصفحة غير موجودة."), 404)

        def do_POST(self) -> None:  # noqa: N802 (stdlib naming)
            if self.path != "/audit":
                self._send(render_error("الصفحة غير موجودة."), 404)
                return
            length = int(self.headers.get("Content-Length") or 0)
            form = parse_qs(self.rfile.read(length).decode("utf-8"))
            subject = sanitize_username((form.get("username") or [""])[0])
            if subject is None:
                self._send(render_form("اسم مستخدم غير صالح."), 400)
                return
            job_id = uuid.uuid4().hex
            with lock:
                while len(jobs) >= MAX_JOBS:
                    oldest = next(iter(jobs))
                    del jobs[oldest]
                jobs[job_id] = {"status": "running", "subject": subject}
            threading.Thread(target=_work, args=(job_id, subject), daemon=True).start()
            self.send_response(303)
            self.send_header("Location", f"/audit/{job_id}")
            self.end_headers()

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)
