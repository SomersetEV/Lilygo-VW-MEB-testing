"""Builds "MEB BMS test guide.pdf" in the project folder:  python docs/make_guide.py"""
from pathlib import Path

from reportlab.graphics.shapes import Drawing, Line, PolyLine, Rect, String
from reportlab.lib.colors import HexColor, white
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import KeepTogether, PageBreak, Paragraph, Preformatted, SimpleDocTemplate, Spacer, Table, TableStyle

OUT = Path(__file__).resolve().parents[1] / "MEB BMS test guide.pdf"
FONTS = Path("C:/Windows/Fonts")
for name, file in (("Body", "segoeui.ttf"), ("Bold", "segoeuib.ttf"), ("Mono", "consola.ttf"), ("MonoB", "consolab.ttf")):
    pdfmetrics.registerFont(TTFont(name, str(FONTS / file)))
pdfmetrics.registerFontFamily("Body", normal="Body", bold="Bold", italic="Body", boldItalic="Bold")

INK, MUTED, RULE, PANEL = HexColor("#1B1F24"), HexColor("#5B636E"), HexColor("#CBD2D9"), HexColor("#F3F5F7")
RED, AMBER, BLUE, AMBER_BG = HexColor("#B3261E"), HexColor("#B45F06"), HexColor("#1F5FA8"), HexColor("#FFF5E5")
W = A4[0] - 36 * mm - 12      # the page frame pads 6 pt each side

P = ParagraphStyle("p", fontName="Body", fontSize=10, leading=14, textColor=INK, spaceAfter=5)
SMALL = ParagraphStyle("s", P, fontSize=8.5, leading=11.5, textColor=MUTED)
CELL = ParagraphStyle("c", P, fontSize=9.2, leading=12.2, spaceAfter=0)
HEAD = ParagraphStyle("h", CELL, fontName="Bold")
TITLE = ParagraphStyle("t", P, fontName="Bold", fontSize=21, leading=26, spaceAfter=3)
H1 = ParagraphStyle("h1", P, fontName="Bold", fontSize=13.5, leading=17, spaceBefore=11, spaceAfter=5, keepWithNext=1)
STEP = ParagraphStyle("step", P, leftIndent=18, bulletIndent=2, bulletFontName="Bold", bulletFontSize=10, spaceAfter=4)


def steps(*items, start=1):
    return [Paragraph(t, STEP, bulletText=f"{n}.") for n, t in enumerate(items, start)]


def table(rows, widths, heights=None):
    data = [[Paragraph(str(c), HEAD if r == 0 else CELL) for c in row] for r, row in enumerate(rows)]
    t = Table(data, colWidths=[w * W for w in widths], rowHeights=heights, repeatRows=1)
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), PANEL), ("LINEBELOW", (0, 0), (-1, -1), 0.5, RULE),
        ("LINEABOVE", (0, 0), (-1, 0), 0.5, RULE), ("VALIGN", (0, 0), (-1, -1), "MIDDLE" if heights else "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ("LEFTPADDING", (0, 0), (-1, -1), 6), ("RIGHTPADDING", (0, 0), (-1, -1), 6)]))
    return t


def warning(*paras):
    t = Table([[[Paragraph(x, ParagraphStyle("w", P, fontSize=9.6, leading=13, spaceAfter=3)) for x in paras]]], colWidths=[W])
    t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), AMBER_BG), ("LINEBEFORE", (0, 0), (0, -1), 3, AMBER),
                           ("LEFTPADDING", (0, 0), (-1, -1), 10), ("TOPPADDING", (0, 0), (-1, -1), 6),
                           ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]))
    return t


def diagram():
    d = Drawing(W, 178)

    def box(x, y, w, h, *lines, fill=PANEL):
        d.add(Rect(x, y, w, h, rx=4, ry=4, fillColor=fill, strokeColor=INK, strokeWidth=1))
        top = y + h / 2 + (len(lines) - 1) * 6.5 - 3.5
        for k, s in enumerate(lines):
            d.add(String(x + w / 2, top - k * 13, s, fontName="Bold" if k == 0 else "Body", fontSize=10 if k == 0 else 8.5,
                         fillColor=INK if k == 0 else MUTED, textAnchor="middle"))

    def text(x, y, s, color=INK, size=8.5, anchor="middle", font="Bold"):
        d.add(String(x, y, s, fontName=font, fontSize=size, fillColor=color, textAnchor=anchor))

    def wire(pts, color, width=1.8):
        d.add(PolyLine([v for p in pts for v in p], strokeColor=color, strokeWidth=width))

    top, h = 92, 78
    mod, brd, lil, pc = (0, 82), (124, 104), (314, 84), (434, W - 434)
    wire([(mod[0] + mod[1], top + 39), (brd[0], top + 39)], MUTED, 3)
    text(103, top + 47, "sense", MUTED, 8, font="Body")
    wire([(brd[0] + brd[1], top + 58), (lil[0], top + 58)], AMBER)
    text(234, top + 62, "pin 7", MUTED, 8, "start", "Body")
    text(310, top + 62, "CAN H", AMBER, anchor="end")
    wire([(brd[0] + brd[1], top + 24), (lil[0], top + 24)], BLUE)
    text(234, top + 28, "pin 9", MUTED, 8, "start", "Body")
    text(310, top + 28, "CAN L", BLUE, anchor="end")
    wire([(lil[0] + lil[1], top + 39), (pc[0], top + 39)], MUTED, 3)
    text(416, top + 47, "USB", MUTED, 8, font="Body")
    # 12 V and ground
    wire([(152, 38), (152, top)], RED)
    text(147, 70, "+12 V", RED, anchor="end")
    text(147, 59, "pin 11", MUTED, 8, "end", "Body")
    wire([(200, 38), (200, top)], INK)
    text(205, 80, "pin 1", MUTED, 8, "start", "Body")
    wire([(200, 58), (360, 58), (360, top)], INK)
    text(280, 62, "ground (joins all three)", INK)
    box(mod[0], top, mod[1], h, "4 modules", "not linked", "together")
    box(brd[0], top, brd[1], h, "BMS board", "12-way plug")
    box(lil[0], top, lil[1], h, "LilyGo", "T-CAN485")
    box(pc[0], top, pc[1], h, "PC")
    box(brd[0], 0, brd[1], 38, "12 V supply", "limit 0.5 A")
    return d


SAMPLE = """\
  VW MEB BMS reader      10:42:07      160 messages a second

  BOARD 1C0: modules 1-4, 12-cell type, 0Z1140F BE1d
  DATA OK: 1 board, 4 modules, 48 cells, 4 temperatures

  Module    Voltage   Lowest    Highest   Temp
  1          44.18 V   3.680 V   3.684 V   19.5 C
  2          44.21 V   3.682 V   3.686 V   20.0 C
  3          44.23 V   3.684 V   3.688 V   20.5 C
  4          44.25 V   3.686 V   3.690 V   21.0 C

  Cell      1      2      3      4      5      6      7      8      9     10     11     12
  M1    3.680  3.682  3.684  3.681  3.683  3.680  3.682  3.684  3.681  3.683  3.680  3.682
  M2    3.682  3.684  3.686  3.683  3.685  3.682  3.684  3.686  3.683  3.685  3.682  3.684
  M3    3.684  3.686  3.688  3.685  3.687  3.684  3.686  3.688  3.685  3.687  3.684  3.686
  M4    3.686  3.688  3.690  3.687  3.689  3.686  3.688  3.690  3.687  3.689  3.686  3.688"""


def sample():
    pre = Preformatted(SAMPLE, ParagraphStyle("m", fontName="Mono", fontSize=8, leading=10.4, textColor=white))
    t = Table([[pre]], colWidths=[W])
    t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), HexColor("#16191D")), ("TOPPADDING", (0, 0), (-1, -1), 7),
                           ("BOTTOMPADDING", (0, 0), (-1, -1), 9), ("LEFTPADDING", (0, 0), (-1, -1), 4)]))
    return t


story = [
    Paragraph("Reading the VW MEB BMS board", TITLE),
    Paragraph("Connect the BMS board to the computer through the LilyGo, then check that its readings are right. "
              "Flash the LilyGo first: the README says how.", P),

    Paragraph("1. Wire it up, with everything off", H1),
    diagram(),
    Spacer(1, 8),
    warning("<b>Confirm the BMS board's pins before powering it.</b> These pin numbers come from one unconfirmed web "
            "comment. Check them against your harness or board. Leave pin 5 open: its purpose isn't known.",
            "<b>The modules are always live.</b> Leave their main terminals unconnected: four linked together make "
            "about 175 V. Keep them clear of the 12 V ground and the computer."),
    Spacer(1, 7),
    *steps(
        "<b>Connect CAN H, CAN L and ground</b> between the BMS board and the LilyGo.",
        "<b>Measure between CAN H and CAN L.</b> It should be about 60 ohms. If it's about 120, add a 120 ohm resistor "
        "across the two wires. If it's much higher, add two.",
        "<b>Connect the 12 V supply</b>, still switched off.",
        "<b>Find out which type of board you have.</b> Do section 2 with no modules plugged in. The screen says whether "
        "it's an 8-cell or 12-cell board. Then switch the 12 V off.",
        "<b>Measure each module</b> with the multimeter, across its main terminals. Write it in the table on page 2.",
        "<b>Plug the modules into the BMS board</b>, then do section 2 again. Never plug an 8-cell board into 12-cell "
        "modules, and use 12-cell cables on 12-cell modules. The wrong cable can blow a module's internal fuses."),

    Paragraph("2. Read the data", H1),
    *steps(
        "Plug the LilyGo into the computer.",
        "In this project's folder, double-click <b>Read BMS.bat</b>.",
        "Switch the 12 V on. Readings should appear within a few seconds. If the supply hits its current limit, "
        "switch off and recheck the wiring."),

    PageBreak(),
    Paragraph("3. Check the data is correct", H1),
    Paragraph("You should see a screen like this. These numbers are an example.", P),
    sample(),
    Spacer(1, 9),
    Paragraph("The data is correct if all three are true:", P),
    *steps(
        "The screen says <b>DATA OK</b>, with the right number of modules and cells for your board.",
        "Each module's <b>voltage is within 0.2 V</b> of your multimeter reading.",
        "The <b>temperatures</b> are close to room temperature, if the modules have been sitting there a while."),
    Spacer(1, 3),
    table([["Module", "Multimeter", "On screen", "Within 0.2 V?"],
           *[[str(n), "", "", ""] for n in range(1, 5)]], [.16, .28, .28, .28], [20] + [20] * 4),
    Spacer(1, 4),
    Paragraph("The modules may be numbered 5 to 8, or 9 to 12, instead. That's fine: it depends which of the pack's boards you have. "
              "If the voltages match but in a different order, the modules are just plugged in in a different order.", SMALL),

    Paragraph("4. If it doesn't work", H1),
    table([
        ["The screen says", "What to do"],
        ["Waiting for the LilyGo", "Check the USB cable (some only charge) and close SavvyCAN if it's open."],
        ["Nothing is answering on the CAN wires", "Check the 12 V and ground, whether CAN H and CAN L are swapped, and the 60 ohms."],
        ["Something is answering... but there are no readings", "The CAN wiring is fine, but the board isn't waking up."],
        ["Nothing from module...", "A module may not be plugged in fully. Switch the 12 V off before reseating it."],
        ["No reading, or not a sensible voltage", "A loose sense plug or a blown fuse in the module."],
        ["Use this board only on 8-cell modules", "If it's plugged into 12-cell modules, switch off and unplug it."],
        ["No cell voltages", "Normal with no modules plugged in. Otherwise, check the sense cables."],
        ["Two boards are using the same address", "They can't share one CAN bus. Read them one at a time."],
    ], [.36, .64]),
    Spacer(1, 5),
    Paragraph("Every session is saved in the <b>logs</b> folder.", P),
]


def footer(c, doc):
    c.saveState()
    c.setFont("Body", 8)
    c.setFillColor(MUTED)
    c.drawRightString(A4[0] - 18 * mm, 10 * mm, f"Page {doc.page}")
    c.restoreState()


SimpleDocTemplate(str(OUT), pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm, topMargin=15 * mm, bottomMargin=16 * mm,
                  title="Reading the VW MEB BMS board").build(story, onFirstPage=footer, onLaterPages=footer)
print(OUT)
