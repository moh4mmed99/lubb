"""Meeting minutes as a Word (.docx) document, in the meeting's minutes language (Arabic = right-to-left).

PDF export is done by the browser (print the minutes page), which shapes Arabic correctly for free.
"""

import shutil
import subprocess
import tempfile
import threading
from datetime import datetime
from io import BytesIO
from pathlib import Path

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Mm, Pt, RGBColor

from ..config import settings
from ..models import Meeting

FONT = "Arial"  # ships with Word everywhere and has full Arabic glyphs
MUTED = RGBColor(0x6B, 0x6B, 0x67)  # grey for labels and secondary detail

LABELS = {
    "ar": {
        "minutes": "محضر اجتماع",
        "date": "التاريخ",
        "time": "الوقت",
        "duration": "المدة",
        "attendees": "الحضور",
        "chair": "رئيس الجلسة",
        "agenda": "جدول الأعمال",
        "covered": "تمت مناقشته",
        "skipped": "لم يُناقش",
        "summary": "الملخص",
        "decisions": "القرارات",
        "tasks": "المهام",
        "task": "المهمة",
        "owner": "المسؤول",
        "due": "الموعد",
        "status": "الحالة",
        "done": "منجزة",
        "open": "مفتوحة",
        "followups": "متابعة المهام السابقة",
        "from": "من اجتماع",
        "transcript": "النص الكامل",
        "slide": "الشريحة",
        "draft": "مسودة — لم يُعتمد بعد",
        "approved": "معتمد",
        "minutesUnit": "دقيقة",
        "none": "لا يوجد.",
    },
    "en": {
        "minutes": "Meeting minutes",
        "date": "Date",
        "time": "Time",
        "duration": "Duration",
        "attendees": "Attendees",
        "chair": "Chair",
        "agenda": "Agenda",
        "covered": "Discussed",
        "skipped": "Not discussed",
        "summary": "Summary",
        "decisions": "Decisions",
        "tasks": "Tasks",
        "task": "Task",
        "owner": "Owner",
        "due": "Due",
        "status": "Status",
        "done": "Done",
        "open": "Open",
        "followups": "Follow-up on previous tasks",
        "from": "From meeting",
        "transcript": "Full transcript",
        "slide": "slide",
        "draft": "Draft — not approved yet",
        "approved": "Approved",
        "minutesUnit": "min",
        "none": "None.",
    },
}


def _rtl_paragraph(paragraph) -> None:
    # Right-to-left paragraph. No explicit alignment: an RTL paragraph already starts on the right,
    # and jc="right" inside one is read as the *far* side (left) by Word and LibreOffice.
    paragraph._p.get_or_add_pPr().insert(0, OxmlElement("w:bidi"))


def _style_run(run, rtl: bool, size: float = 11, bold: bool = False, color: RGBColor | None = None) -> None:
    run.font.name = FONT
    run.font.size = Pt(size)
    run.bold = bold
    if color:
        run.font.color.rgb = color
    rpr = run._r.get_or_add_rPr()
    fonts = rpr.find(qn("w:rFonts"))
    if fonts is None:
        fonts = OxmlElement("w:rFonts")
        rpr.append(fonts)
    for attr in ("w:ascii", "w:hAnsi", "w:cs"):  # cs = the font Word uses for Arabic
        fonts.set(qn(attr), FONT)
    size_cs = OxmlElement("w:szCs")
    size_cs.set(qn("w:val"), str(int(size * 2)))
    rpr.append(size_cs)
    if bold:
        rpr.append(OxmlElement("w:bCs"))
    if rtl:
        rpr.append(OxmlElement("w:rtl"))


class _Writer:
    def __init__(self, rtl: bool) -> None:
        self.rtl = rtl
        self.doc = Document()
        for section in self.doc.sections:
            # A4 is the standard page size in Oman; python-docx otherwise defaults to US Letter.
            section.page_width = Mm(210)
            section.page_height = Mm(297)
            section.top_margin = Cm(2.6)
            section.bottom_margin = Cm(2.4)
            section.left_margin = Cm(2.4)
            section.right_margin = Cm(2.4)
            if rtl:
                section._sectPr.append(OxmlElement("w:bidi"))

    def para(self, text: str = "", size: float = 11.5, bold: bool = False, color: RGBColor | None = None, space_after: float = 7):
        p = self.doc.add_paragraph()
        if self.rtl:
            _rtl_paragraph(p)
        p.paragraph_format.space_after = Pt(space_after)
        p.paragraph_format.line_spacing = 1.15
        if text:
            _style_run(p.add_run(text), self.rtl, size, bold, color)
        return p

    def heading(self, text: str) -> None:
        p = self.para(text, size=13.5, bold=True, space_after=5)
        p.paragraph_format.space_before = Pt(18)

    def rule(self, space_before: float = 2, space_after: float = 8) -> None:
        """A thin hairline divider, as a paragraph's bottom border."""
        p = self.doc.add_paragraph()
        p.paragraph_format.space_before = Pt(space_before)
        p.paragraph_format.space_after = Pt(space_after)
        border = OxmlElement("w:pBdr")
        bottom = OxmlElement("w:bottom")
        for k, v in (("w:val", "single"), ("w:sz", "4"), ("w:space", "1"), ("w:color", "C9C9C5")):
            bottom.set(qn(k), v)
        border.append(bottom)
        p._p.get_or_add_pPr().append(border)


def _hm(dt: datetime | None) -> str:
    return dt.strftime("%H:%M") if dt else "—"


def minutes_docx(meeting: Meeting) -> bytes:
    lang = meeting.language.value if meeting.language.value in LABELS else "ar"
    L = LABELS[lang]
    w = _Writer(rtl=lang == "ar")
    names = {p.id: p.name for p in meeting.participants}
    report = meeting.report

    sep = " · "
    bullet = "•  "

    # Letterhead — kept spare: a small caption, the title, then one line of meta.
    if settings.org_name:
        w.para(settings.org_name, size=11, bold=True, space_after=1, color=MUTED)
    w.para(L["minutes"], size=9.5, space_after=1, color=MUTED)
    w.para(meeting.title, size=20, bold=True, space_after=3)
    if report:
        w.para(L["approved"] if report.approved else L["draft"], size=9, space_after=2, color=MUTED)

    # Details — one or two muted lines instead of a bordered box.
    minutes = (
        round((meeting.ended_at - meeting.started_at).total_seconds() / 60) if meeting.started_at and meeting.ended_at else None
    )
    chair = next((p.name for p in meeting.participants if p.is_chair), None)
    attendees = "، ".join(p.name for p in meeting.participants) if lang == "ar" else ", ".join(p.name for p in meeting.participants)
    meta = [
        f"{L['date']}: {meeting.started_at.strftime('%Y-%m-%d')}" if meeting.started_at else f"{L['date']}: —",
        f"{L['time']}: {_hm(meeting.started_at)} – {_hm(meeting.ended_at)}",
    ]
    if minutes is not None:
        meta.append(f"{L['duration']}: {minutes} {L['minutesUnit']}")
    w.para(sep.join(meta), size=10.5, color=MUTED, space_after=1)
    people = f"{L['attendees']}: {attendees}"
    if chair:
        people += f"{sep}{L['chair']}: {chair}"
    w.para(people, size=10.5, color=MUTED, space_after=2)
    w.rule()

    if meeting.agenda:
        w.heading(L["agenda"])
        said = {u.agenda_index for u in meeting.utterances}
        for i, item in enumerate(meeting.agenda):
            w.para(f"{i + 1}.  {item}  —  {L['covered'] if i in said else L['skipped']}")

    if meeting.followups:
        w.heading(L["followups"])
        for f in meeting.followups:
            tail = sep.join(x for x in (f.owner, f.due_date, L["done"] if f.done else L["open"]) if x)
            source = f"  ({L['from']} {f.meeting_title})" if f.meeting_title else ""
            w.para(f"{bullet}{f.text}  —  {tail}{source}" if tail else f"{bullet}{f.text}{source}")

    w.heading(L["summary"])
    for line in (report.summary if report else []) or [L["none"]]:
        w.para(f"{bullet}{line}")

    w.heading(L["decisions"])
    decisions = report.decisions if report else []
    if decisions:
        for d in decisions:
            w.para(f"{bullet}{d.text}")
    else:
        w.para(L["none"])

    # Tasks — bullet points, not a table: task, then owner / due / status inline.
    w.heading(L["tasks"])
    tasks = report.tasks if report else []
    if tasks:
        for x in tasks:
            tail = sep.join(
                part for part in (names.get(x.owner_id), x.due_date, L["done"] if x.done else L["open"]) if part
            )
            w.para(f"{bullet}{x.text}  —  {tail}" if tail else f"{bullet}{x.text}")
    else:
        w.para(L["none"])

    if meeting.utterances:
        w.heading(L["transcript"])
        for u in meeting.utterances:
            on_screen = f"  ({L['slide']} {u.slide.slide})" if u.slide else ""
            w.para(f"[{_hm(u.started_at)}] {names.get(u.participant_id, '?')}: {u.text}{on_screen}", size=9.5)

    out = BytesIO()
    w.doc.save(out)
    return out.getvalue()


# One LibreOffice conversion at a time: parallel runs fight over the shared profile directory.
_pdf_lock = threading.Lock()


def minutes_pdf(meeting: Meeting) -> bytes:
    """The minutes as a PDF, rendered from the Word document with LibreOffice.

    A real PDF — not a browser printout — so it has no browser header/footer (the localhost/URL/date
    bands) and keeps the document's own A4 layout.
    """
    office = shutil.which("soffice") or shutil.which("libreoffice")
    if not office:
        raise RuntimeError("LibreOffice is not installed on the hub (sudo apt install libreoffice)")
    profile = (Path(settings.db_path).parent / ".lo-profile-export").resolve()
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        (folder / "minutes.docx").write_bytes(minutes_docx(meeting))
        with _pdf_lock:
            subprocess.run(
                [
                    office,
                    "--headless",
                    f"-env:UserInstallation=file://{profile}",
                    "--convert-to",
                    "pdf",
                    "--outdir",
                    str(folder),
                    str(folder / "minutes.docx"),
                ],
                check=True,
                capture_output=True,
                timeout=120,
            )
        pdf = folder / "minutes.pdf"
        if not pdf.exists():
            raise RuntimeError("LibreOffice could not render the minutes")
        return pdf.read_bytes()
