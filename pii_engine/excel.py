"""Minimal XLSX export for footprint reports. Stdlib only: a .xlsx is a zip of
XML parts, so zipfile + inline strings are enough — no third-party writer.

Sheets (all RTL, Arabic headers): summary, findings (one row per evidence
item), hourly activity, monthly activity, devices by month, mentions, domains.
"""

from __future__ import annotations

import zipfile
from io import BytesIO
from xml.sax.saxutils import escape

from .footprint import CONFIDENCE_LABELS_AR, LEVEL_LABELS_AR


_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_NS_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def _col_letter(index: int) -> str:
    letters = ""
    index += 1
    while index:
        index, remainder = divmod(index - 1, 26)
        letters = chr(65 + remainder) + letters
    return letters


def _cell(row: int, col: int, value) -> str:
    ref = f"{_col_letter(col)}{row}"
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return f'<c r="{ref}"><v>{value}</v></c>'
    text = escape(str(value)) if value is not None else ""
    return f'<c r="{ref}" t="inlineStr"><is><t xml:space="preserve">{text}</t></is></c>'


def _sheet_xml(rows: list) -> str:
    body = "".join(
        f'<row r="{r}">' + "".join(_cell(r, c, v) for c, v in enumerate(row)) + "</row>"
        for r, row in enumerate(rows, start=1)
    )
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<worksheet xmlns="{_NS}">'
        '<sheetViews><sheetView rightToLeft="1" workbookViewId="0"/></sheetViews>'
        f"<sheetData>{body}</sheetData></worksheet>"
    )


def _sheets(report: dict) -> list:
    """Return [(sheet_name, rows), ...]. Sheet names: <=31 chars, no []:*?/\\."""
    profile = report["profile"]
    classifier = "Kimi AI" if report["kimi_used"] else "التصنيف القاعدي المدمج"

    summary_rows = [
        ["الحقل", "القيمة"],
        ["الحساب", f"@{profile['handle']}"],
        ["الاسم المعروض", profile.get("display_name") or "غير متاح"],
        ["التغريدات المحلَّلة", profile["tweets_analyzed"]],
        ["أقدم تغريدة", profile.get("oldest_tweet") or "غير متاح"],
        ["أحدث تغريدة", profile.get("newest_tweet") or "غير متاح"],
        ["وقت إنشاء التقرير", report["generated_at"]],
        ["المصنِّف", classifier],
        [],
        ["الملخص التنفيذي", report.get("summary") or ""],
        [],
        ["قيمة الهجوم (Attack Value)"],
    ]
    for index, point in enumerate(report.get("attack_value") or [], start=1):
        summary_rows.append([index, point])
    if report.get("kimi_error"):
        summary_rows.append([])
        summary_rows.append(["تحذير", f"فشل تصنيف Kimi: {report['kimi_error']}"])

    finding_rows = [["المعرف", "الفئة", "العنوان", "المستوى", "الموثوقية", "حساسة", "الدليل"]]
    for finding in report["findings"]:
        level = finding["level"]
        level_text = f"L{level} — {LEVEL_LABELS_AR[level]}"
        confidence = CONFIDENCE_LABELS_AR.get(finding.get("confidence"), "متوسطة")
        sensitive = "نعم" if finding.get("sensitive") else "لا"
        for evidence in finding["evidence"]:
            finding_rows.append(
                [finding["id"], finding["category"], finding["title_ar"],
                 level_text, confidence, sensitive, evidence]
            )

    hour_rows = [["الساعة (UTC)", "التغريدات"]]
    hour_rows += [[f"{hour:02d}:00", count] for hour, count in enumerate(report["activity"]["hours"])]

    _weekday_names = ["الإثنين", "الثلاثاء", "الأربعاء", "الخميس", "الجمعة", "السبت", "الأحد"]
    weekday_rows = [["اليوم", "التغريدات"]]
    weekday_rows += [
        [_weekday_names[day], count]
        for day, count in enumerate(report["activity"].get("weekdays", [0] * 7))
    ]

    month_rows = [["الشهر", "التغريدات"]] + [list(row) for row in report["activity"]["months"]]

    device_rows = [["الجهاز/التطبيق", "الشهر", "التغريدات"]]
    for client, months in report["activity"].get("clients_by_month", {}).items():
        for month, count in months:
            device_rows.append([client, month, count])

    mention_rows = [["الحساب", "مرات الذكر"]]
    mention_rows += [[f"@{handle}", count] for handle, count in report["mentions"]]

    domain_rows = [["النطاق", "المرات"]] + [list(row) for row in report["domains"]]

    return [
        ("الملخص", summary_rows),
        ("النتائج", finding_rows),
        ("ساعات النشر", hour_rows),
        ("أيام الأسبوع", weekday_rows),
        ("النشاط الشهري", month_rows),
        ("الأجهزة حسب الشهر", device_rows),
        ("الحسابات المذكورة", mention_rows),
        ("النطاقات", domain_rows),
    ]


_CONTENT_TYPES = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    '<Default Extension="xml" ContentType="application/xml"/>'
    '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
    '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
    "{sheet_overrides}</Types>"
)

_ROOT_RELS = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
    "</Relationships>"
)

_STYLES = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    f'<styleSheet xmlns="{_NS}">'
    '<fonts count="1"><font><sz val="11"/><name val="Calibri"/></font></fonts>'
    '<fills count="1"><fill><patternFill patternType="none"/></fill></fills>'
    '<borders count="1"><border/></borders>'
    '<cellStyleXfs count="1"><xf/></cellStyleXfs>'
    '<cellXfs count="1"><xf/></cellXfs>'
    "</styleSheet>"
)


def build_xlsx(report: dict) -> bytes:
    """Serialize the footprint report dict to .xlsx bytes."""
    sheets = _sheets(report)
    overrides = "".join(
        f'<Override PartName="/xl/worksheets/sheet{i}.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        for i in range(1, len(sheets) + 1)
    )
    sheet_entries = "".join(
        f'<sheet name="{escape(name)}" sheetId="{i}" r:id="rId{i}"/>'
        for i, (name, _) in enumerate(sheets, start=1)
    )
    workbook = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<workbook xmlns="{_NS}" xmlns:r="{_NS_R}"><sheets>{sheet_entries}</sheets></workbook>'
    )
    workbook_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        + "".join(
            f'<Relationship Id="rId{i}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{i}.xml"/>'
            for i in range(1, len(sheets) + 1)
        )
        + f'<Relationship Id="rId{len(sheets) + 1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
        + "</Relationships>"
    )

    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", _CONTENT_TYPES.format(sheet_overrides=overrides))
        archive.writestr("_rels/.rels", _ROOT_RELS)
        archive.writestr("xl/workbook.xml", workbook)
        archive.writestr("xl/_rels/workbook.xml.rels", workbook_rels)
        archive.writestr("xl/styles.xml", _STYLES)
        for i, (_, rows) in enumerate(sheets, start=1):
            archive.writestr(f"xl/worksheets/sheet{i}.xml", _sheet_xml(rows))
    return buffer.getvalue()
