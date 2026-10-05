"""Web UI for the footprint platform (DECISIONS.md D9 — owner-sanctioned
exception: this entry point intentionally skips ownership verification; the
Engine library defaults are unchanged).

Stdlib-only HTTP server (ThreadingHTTPServer). Flow:

    GET  /              -> Arabic form: enter a Twitter handle
    POST /audit         -> starts a background audit job, redirects to status
    GET  /audit/<id>    -> auto-refreshing status page, then the full report
    GET  /download/<id> -> Excel export (.xlsx)

The audit job collects public tweets via ApifySource, classifies them with the
Kimi API (pii_engine.kimi) when KIMI_API is configured — otherwise the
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

CSS = """
* { box-sizing: border-box; }
body { margin: 0; background: #0d1117; color: #e6edf3;
       font-family: "Segoe UI", Tahoma, Arial, sans-serif; line-height: 1.7; }
.wrap { max-width: 960px; margin: 0 auto; padding: 32px 16px 64px; }
.card { background: #161b22; border: 1px solid #30363d; border-radius: 12px;
        padding: 24px; margin-bottom: 24px; }
h1 { color: #f0b429; font-size: 1.6rem; margin: 0 0 8px; }
h2 { color: #58a6ff; font-size: 1.25rem; border-bottom: 1px solid #30363d;
     padding-bottom: 8px; margin-top: 0; }
.muted { color: #8b949e; font-size: .9rem; }
input[type=text] { width: 100%; padding: 12px 14px; font-size: 1.1rem;
                   background: #0d1117; color: #e6edf3; border: 1px solid #30363d;
                   border-radius: 8px; direction: ltr; text-align: left; }
button { margin-top: 16px; padding: 12px 32px; font-size: 1.1rem; font-weight: bold;
         color: #0d1117; background: #f0b429; border: 0; border-radius: 8px;
         cursor: pointer; }
button:hover { background: #ffc94d; }
.btn-secondary { background: #21262d; color: #58a6ff; border: 1px solid #30363d; }
.btn-secondary:hover { background: #30363d; }
table { width: 100%; border-collapse: collapse; }
th, td { padding: 8px 10px; border-bottom: 1px solid #30363d; text-align: right; }
th { color: #58a6ff; }
.badge { display: inline-block; padding: 2px 10px; border-radius: 999px;
         font-size: .8rem; font-weight: bold; }
.lvl1, .lvl2, .lvl3 { background: #1f6feb33; color: #58a6ff; }
.lvl4 { background: #f0b42933; color: #f0b429; }
.lvl5, .lvl6 { background: #f8514933; color: #f85149; }
.conf-high { background: #23863633; color: #3fb950; }
.conf-medium { background: #f0b42933; color: #f0b429; }
.conf-low { background: #f8514933; color: #f85149; }
blockquote { margin: 8px 0; padding: 8px 14px; background: #0d1117;
             border-right: 3px solid #58a6ff; border-radius: 6px;
             white-space: pre-wrap; word-break: break-word; }
.bars { display: flex; align-items: flex-end; gap: 3px; height: 140px;
        direction: ltr; }
.bar { flex: 1; background: #1f6feb; border-radius: 3px 3px 0 0; min-height: 2px;
       position: relative; }
.bar.peak { background: #f0b429; }
.bar span { position: absolute; bottom: -22px; left: 0; right: 0; text-align: center;
            font-size: .65rem; color: #8b949e; }
.chart-labels { height: 26px; }
.weekday-bars { display: flex; align-items: flex-end; gap: 6px; height: 120px;
                direction: ltr; margin: 16px 0; }
.weekday-bars .wbar { flex: 1; background: #238636; border-radius: 4px 4px 0 0;
                      min-height: 3px; position: relative; text-align: center; }
.weekday-bars .wbar.peak { background: #f0b429; }
.weekday-bars .wbar span { position: absolute; bottom: -24px; left: 0; right: 0;
                           font-size: .7rem; color: #8b949e; }
.weekday-bars .wbar em { position: absolute; top: -20px; left: 0; right: 0;
                         font-size: .75rem; font-style: normal; color: #e6edf3; }
.timeline { margin: 16px 0; }
.tl-row { display: flex; align-items: center; gap: 10px; margin-bottom: 8px; }
.tl-label { width: 160px; flex-shrink: 0; font-size: .85rem; color: #e6edf3;
            text-align: left; overflow: hidden; text-overflow: ellipsis;
            white-space: nowrap; }
.tl-track { flex: 1; height: 28px; background: #0d1117; border-radius: 6px;
            display: flex; overflow: hidden; border: 1px solid #30363d; }
.tl-seg { height: 100%; display: flex; align-items: center; justify-content: center;
          font-size: .7rem; color: #fff; font-weight: bold; min-width: 0; }
.tl-legend { display: flex; flex-wrap: wrap; gap: 10px; margin-top: 12px;
             font-size: .8rem; color: #8b949e; }
.tl-legend span { display: inline-flex; align-items: center; gap: 4px; }
.tl-legend i { width: 14px; height: 14px; border-radius: 3px; display: inline-block; }
.meta-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 16px; margin: 16px 0; }
.meta-card { background: #0d1117; border: 1px solid #30363d; border-radius: 8px;
             padding: 14px; text-align: center; }
.meta-card .num { font-size: 1.8rem; font-weight: bold; color: #f0b429; }
.meta-card .desc { font-size: .8rem; color: #8b949e; margin-top: 4px; }
@media (max-width: 600px) { .meta-grid { grid-template-columns: 1fr; } }
.alert { background: #f0b42922; border: 1px solid #f0b429; border-radius: 8px;
         padding: 12px 16px; }
.spinner-ring { width: 64px; height: 64px; border: 5px solid #30363d;
             border-top-color: #f0b429; border-radius: 50%; margin: 0 auto;
             animation: spin 1s linear infinite; }
@keyframes spin { to { transform: rotate(360deg); } }
@keyframes pulse { 0%,100% { opacity: 1; } 50% { opacity: .4; } }
@keyframes shimmer { 0% { background-position: -200% 0; } 100% { background-position: 200% 0; } }
.progress-track { width: 100%; height: 10px; background: #21262d; border-radius: 6px;
                  overflow: hidden; margin: 20px 0; }
.progress-fill { height: 100%; border-radius: 6px;
                 background: linear-gradient(90deg, #1f6feb, #f0b429, #1f6feb);
                 background-size: 200% 100%;
                 animation: shimmer 2s linear infinite;
                 transition: width .5s ease; }
.steps { display: flex; gap: 12px; margin: 24px 0; flex-wrap: wrap; }
.step { flex: 1; min-width: 140px; text-align: center; padding: 14px 10px;
        border: 1px solid #30363d; border-radius: 10px; background: #0d1117; }
.step .icon { font-size: 1.5rem; margin-bottom: 6px; }
.step .label { font-size: .85rem; color: #8b949e; }
.step.active { border-color: #f0b429; background: #f0b42911; }
.step.active .icon { animation: pulse 1.2s ease infinite; }
.step.active .label { color: #f0b429; }
.step.done { border-color: #238636; }
.step.done .label { color: #3fb950; }
a { color: #58a6ff; }
"""


def _esc(value) -> str:
    return html.escape(str(value), quote=True)


def _page(title: str, body: str, *, refresh: int | None = None) -> str:
    meta = (
        f'<meta http-equiv="refresh" content="{refresh}">' if refresh else ""
    )
    return (
        "<!DOCTYPE html><html lang=\"ar\" dir=\"rtl\"><head>"
        '<meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{_esc(title)}</title>{meta}<style>{CSS}</style></head>"
        f"<body><div class=\"wrap\">{body}</div></body></html>"
    )


def render_form(error: str | None = None) -> str:
    alert = f'<div class="alert">{_esc(error)}</div>' if error else ""
    body = f"""
<div class="card">
  <h1>تقرير البصمة الرقمية — OSINT</h1>
  <p class="muted">أدخل اسم المستخدم في تويتر (X) ليتم جمع تغريداته العامة
  وتصنيف ما تكشفه من معلومات عبر نموذج Kimi، ثم إنشاء تقرير البصمة الكامل.</p>
  {alert}
  <form method="post" action="/audit">
    <input type="text" name="username" placeholder="username" required
           autocomplete="off" pattern="[A-Za-z0-9_]{{1,15}}">
    <button type="submit">إنشاء التقرير</button>
  </form>
</div>
<p class="muted">التصنيف يتبع تصنيف الإفصاح سداسي المستويات (L1–L6).
الفئات الحساسة تُعرض كأدلة فقط دون استنتاجات.</p>
"""
    return _page("تقرير البصمة الرقمية", body)


def render_loading(subject: str, stage: str | None = None) -> str:
    stage = stage or "collect"
    pct = STAGE_PERCENT.get(stage, 10)
    steps_html = []
    for name, label, icon in STAGES:
        css = "done" if STAGE_ORDER.get(name, 0) < STAGE_ORDER.get(stage, 0) \
            else "active" if name == stage else ""
        steps_html.append(
            f'<div class="step {css}"><div class="icon">{icon}</div>'
            f'<div class="label">{label}</div></div>'
        )
    body = f"""
<div class="card">
  <h1>جارٍ إنشاء التقرير…</h1>
  <div class="spinner-ring"></div>
  <p>يتم الآن معالجة الحساب <b>@{_esc(subject)}</b> — تُحدَّث الصفحة تلقائيًا.</p>
  <div class="steps">{"".join(steps_html)}</div>
  <div class="progress-track">
    <div class="progress-fill" style="width:{pct}%"></div>
  </div>
  <p class="muted">قد يستغرق هذا من دقيقة إلى دقيقتين حسب عدد التغريدات.</p>
</div>
"""
    return _page("جارٍ إنشاء التقرير", body, refresh=LOADING_REFRESH_SECONDS)


def render_error(message: str) -> str:
    body = f"""
<div class="card">
  <h1>تعذّر إنشاء التقرير</h1>
  <div class="alert">{_esc(message)}</div>
  <p><a href="/">← العودة إلى الصفحة الرئيسية</a></p>
</div>
"""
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
    "#1f6feb", "#238636", "#f0b429", "#f85149", "#a371f7",
    "#2b7fff", "#3fb950", "#d2a8ff", "#ffa657", "#ff7b72",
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
        short = name[:3]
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


def render_report(report: dict) -> str:
    profile = report["profile"]
    parts = []

    # --- header -----------------------------------------------------------
    classifier = "Kimi AI" if report["kimi_used"] else "التصنيف القاعدي المدمج"
    display = profile.get("display_name") or "غير متاح"
    parts.append(
        f"""
<div class="card">
  <h1>تقرير البصمة الرقمية — OSINT</h1>
  <table>
    <tr><th>الحساب</th><td>@{_esc(profile['handle'])}</td></tr>
    <tr><th>الاسم المعروض</th><td>{_esc(display)}</td></tr>
    <tr><th>التغريدات المحلَّلة</th><td>{profile['tweets_analyzed']}</td></tr>
    <tr><th>أقدم تغريدة</th><td>{_esc(_fmt_dt(profile.get('oldest_tweet')))}</td></tr>
    <tr><th>أحدث تغريدة</th><td>{_esc(_fmt_dt(profile.get('newest_tweet')))}</td></tr>
    <tr><th>وقت إنشاء التقرير</th><td>{_esc(_fmt_dt(report['generated_at']))}</td></tr>
    <tr><th>المصنِّف</th><td>{_esc(classifier)}</td></tr>
  </table>
</div>"""
    )
    if not report["kimi_used"]:
        if report.get("kimi_error"):
            parts.append(
                f'<div class="alert">فشل تصنيف Kimi ({_esc(report["kimi_error"])}) '
                "— عُرضت نتائج التصنيف القاعدي المدمج بدلًا منه.</div>"
            )
        else:
            parts.append(
                '<div class="alert">مفتاح KIMI_API غير مُعدّ — عُرضت نتائج '
                "التصنيف القاعدي المدمج بدلًا من تصنيف Kimi.</div>"
            )

    # --- summary & attack value -------------------------------------------
    if report.get("summary"):
        parts.append(
            f'<div class="card"><h2>الملخص التنفيذي</h2><p>{_esc(report["summary"])}</p></div>'
        )
    if report.get("attack_value"):
        items = "".join(f"<li>{_esc(point)}</li>" for point in report["attack_value"])
        parts.append(
            f'<div class="card"><h2>قيمة الهجوم (Attack Value)</h2><ol>{items}</ol></div>'
        )

    # --- findings table ---------------------------------------------------
    rows = []
    for finding in report["findings"]:
        conf = finding.get("confidence", "medium")
        conf_class = f"conf-{conf}"
        conf_text = CONFIDENCE_LABELS_AR.get(conf, conf)
        rows.append(
            "<tr>"
            f"<td>{_esc(finding['id'])}</td>"
            f"<td>{_esc(finding['title_ar'])}<br><span class='muted'>{_esc(finding['category'])}</span></td>"
            f"<td><span class='badge lvl{finding['level']}'>L{finding['level']} — "
            f"{_esc(LEVEL_LABELS_AR[finding['level']])}</span></td>"
            f"<td><span class='badge {conf_class}'>{_esc(conf_text)}</span></td>"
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
    parts.append(f'<div class="card"><h2>جدول النتائج</h2>{findings_table}</div>')

    # --- finding details --------------------------------------------------
    details = []
    for finding in report["findings"]:
        evidence = "".join(f"<blockquote>{_esc(e)}</blockquote>" for e in finding["evidence"])
        note = (
            f'<p class="muted">{SENSITIVE_NOTE_AR}</p>' if finding["sensitive"] else ""
        )
        conf = finding.get("confidence", "medium")
        conf_text = CONFIDENCE_LABELS_AR.get(conf, conf)
        details.append(
            f"<h3>{_esc(finding['id'])} — {_esc(finding['title_ar'])} "
            f"<span class='badge lvl{finding['level']}'>L{finding['level']}</span> "
            f"<span class='badge conf-{conf}'>موثوقية: {_esc(conf_text)}</span></h3>"
            f"{note}{evidence}"
        )
    if details:
        parts.append(
            f'<div class="card"><h2>تفاصيل النتائج</h2>{"".join(details)}</div>'
        )

    # --- activity ----------------------------------------------------------
    activity = report["activity"]
    hours = activity["hours"]
    total_tweets = sum(hours)
    peak_hour_val = max(hours) if hours else 0
    peak_hour = hours.index(peak_hour_val) if peak_hour_val else 0
    weekdays = activity.get("weekdays", [0] * 7)
    peak_day_val = max(weekdays) if weekdays else 0
    peak_day = weekdays.index(peak_day_val) if peak_day_val else 0

    # Summary stat cards
    stat_cards = ""
    if total_tweets:
        stat_cards = f"""
<div class="meta-grid">
  <div class="meta-card"><div class="num">{total_tweets}</div><div class="desc">إجمالي التغريدات ذات الطابع الزمني</div></div>
  <div class="meta-card"><div class="num">{peak_hour:02d}:00</div><div class="desc">ساعة الذروة (UTC) — {peak_hour_val} تغريدة</div></div>
  <div class="meta-card"><div class="num">{WEEKDAY_NAMES_AR[peak_day]}</div><div class="desc">أكثر يوم نشاطًا — {peak_day_val} تغريدة</div></div>
  <div class="meta-card"><div class="num">{len(activity.get('clients', []))}</div><div class="desc">عدد الأجهزة/التطبيقات</div></div>
</div>"""

    activity_html = stat_cards
    activity_html += f"<h3>توزيع ساعات النشر (UTC)</h3>{_hours_chart(hours)}"
    activity_html += f"<h3>النشاط حسب أيام الأسبوع</h3>{_weekday_chart(weekdays)}"

    if activity["months"]:
        rows = "".join(
            f"<tr><td>{_esc(month)}</td><td>{count}</td></tr>"
            for month, count in activity["months"]
        )
        activity_html += (
            "<h3>النشاط الشهري</h3><table><tr><th>الشهر</th><th>التغريدات</th></tr>"
            f"{rows}</table>"
        )
    if activity["clients"]:
        rows = "".join(
            f"<tr><td>{_esc(name)}</td><td>{count}</td></tr>"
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
    parts.append(f'<div class="card"><h2>تحليل النشاط والبيانات الوصفية</h2>{activity_html}</div>')

    # --- mentions & domains -------------------------------------------------
    if report["mentions"]:
        rows = "".join(
            f"<tr><td>@{_esc(handle)}</td><td>{count}</td></tr>"
            for handle, count in report["mentions"]
        )
        parts.append(
            '<div class="card"><h2>الحسابات المذكورة (Pivots)</h2>'
            "<table><tr><th>الحساب</th><th>مرات الذكر</th></tr>"
            f"{rows}</table></div>"
        )
    if report["domains"]:
        rows = "".join(
            f"<tr><td>{_esc(domain)}</td><td>{count}</td></tr>"
            for domain, count in report["domains"]
        )
        parts.append(
            '<div class="card"><h2>الروابط الخارجية</h2>'
            "<table><tr><th>النطاق</th><th>المرات</th></tr>"
            f"{rows}</table></div>"
        )

    # --- download & methodology ---------------------------------------------
    parts.append(
        f"""
<div class="card">
  <h2>تصدير التقرير</h2>
  <p class="muted">حمّل نسخة Excel (.xlsx) من هذا التقرير.</p>
  <a href="/download/{report.get('_job_id', '')}">
    <button class="btn-secondary" type="button">تحميل Excel</button>
  </a>
</div>"""
    )
    parts.append(
        """
<div class="card">
  <h2>المنهجية</h2>
  <p class="muted">جُمعت البيانات من التغريدات العامة عبر Apify وصُنّفت بواسطة
  نموذج Kimi وفق تصنيف الإفصاح سداسي المستويات. الفئات الحساسة (L5/L6) تُعرض
  كأدلة حرفية فقط دون استنتاجات. لا يُخزَّن أي محتوى على الخادم — يبقى التقرير
  في الذاكرة ويُفقد عند إعادة تشغيل الخدمة.</p>
  <p><a href="/">← تقرير جديد</a></p>
</div>"""
    )
    return _page(f"تقرير البصمة — @{report['subject']}", "".join(parts))


# --------------------------------------------------------------------------
# audit pipeline
# --------------------------------------------------------------------------


def sanitize_username(raw: str) -> str | None:
    """Accept 'name' or '@name'; return the bare handle or None if invalid."""
    handle = (raw or "").strip().lstrip("@").strip()
    return handle if USERNAME_RE.match(handle) else None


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
