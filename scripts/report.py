"""Weekly PDF report: one page block per monitored name, charts drawn with matplotlib, laid out with reportlab.
Pure function of the data it is given (engine.weekly prepares it), so it can be tested without the database.
Fonts: DejaVu Sans, bundled with matplotlib, covers Armenian, Cyrillic and Latin."""
import io, os
from xml.sax.saxutils import escape

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib import colors
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (SimpleDocTemplate, Paragraph, Spacer, Image, Table, TableStyle,
                                KeepTogether, PageBreak)

FONT_DIR = os.path.join(matplotlib.get_data_path(), "fonts", "ttf")
pdfmetrics.registerFont(TTFont("DV", os.path.join(FONT_DIR, "DejaVuSans.ttf")))
pdfmetrics.registerFont(TTFont("DVB", os.path.join(FONT_DIR, "DejaVuSans-Bold.ttf")))
plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 9, "axes.edgecolor": "#e7e7e7",
                     "axes.labelcolor": "#666666", "xtick.color": "#666666", "ytick.color": "#666666"})

INK, INK2, GRID, SURF = "#191919", "#666666", "#e7e7e7", "#ffffff"
VOLUME, PREV = "#6a4ce2", "#c9c9c9"                       # this week / last week
TONE = {"neg": "#ec4647", "neu": "#efefef", "pos": "#257de0"}  # diverging red <-> blue, gray midpoint
TONE_INK = {"neg": "#ffffff", "neu": INK, "pos": "#ffffff"}
TONE_NAME = {"pos": "Դրական", "neu": "Չեզոք", "neg": "Քննադատական"}

H1 = ParagraphStyle("h1", fontName="DVB", fontSize=18, leading=22, textColor=INK)
H2 = ParagraphStyle("h2", fontName="DVB", fontSize=13, leading=17, textColor=INK, spaceBefore=4, spaceAfter=2)
P = ParagraphStyle("p", fontName="DV", fontSize=9.5, leading=13, textColor=INK)
SMALL = ParagraphStyle("s", fontName="DV", fontSize=8.5, leading=11, textColor=INK2)
CELL = ParagraphStyle("c", fontName="DV", fontSize=9, leading=11.5, textColor=INK)
CELLB = ParagraphStyle("cb", parent=CELL, fontName="DVB")


def _png(fig, width_mm):
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=200, facecolor=SURF)
    plt.close(fig)
    buf.seek(0)
    w, h = fig.get_size_inches()
    return Image(buf, width=width_mm * mm, height=width_mm * mm * h / w)


def _clean(ax):
    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)
    ax.spines["bottom"].set_color(GRID)
    ax.tick_params(length=0)


def daily_chart(days):
    """days: [(label, this_week, last_week_same_weekday)] for 7 days. Bars = this week, ticks = last week."""
    fig, ax = plt.subplots(figsize=(4.3, 2.0))
    xs = range(len(days))
    cur = [d[1] for d in days]
    ax.bar(xs, cur, width=0.55, color=VOLUME, zorder=2)
    ax.scatter(xs, [d[2] for d in days], marker="_", s=260, linewidths=2, color="#9c9c9c", zorder=3)
    top = max(cur + [d[2] for d in days] + [1])
    for x, v in zip(xs, cur):
        if v:
            ax.text(x, v + top * 0.03, str(v), ha="center", va="bottom", fontsize=8, color=INK)
    ax.set_xticks(list(xs), [d[0] for d in days])
    ax.set_ylim(0, top * 1.22)
    ax.set_yticks([])
    _clean(ax)
    ax.set_title("Նյութեր ըստ օրերի  ▮ այս շաբաթ   — նախորդ շաբաթ", fontsize=8.5, color=INK2, loc="left")
    fig.tight_layout(pad=0.4)
    return _png(fig, 86)


def tone_chart(tone):
    """One 100% bar: critical | neutral | positive, labelled with counts."""
    total = sum(tone.values())
    fig, ax = plt.subplots(figsize=(4.3, 0.95))
    left = 0
    for k in ("neg", "neu", "pos"):
        v = tone.get(k, 0)
        if not v:
            continue
        w = v / total
        ax.barh(0, w - 0.004, left=left, height=0.55, color=TONE[k], edgecolor=SURF, linewidth=0)
        if w >= 0.05:
            ax.text(left + w / 2, 0, str(v), ha="center", va="center", fontsize=8, color=TONE_INK[k])
        left += w
    ax.set_xlim(0, 1)
    ax.set_ylim(-0.5, 0.5)
    ax.axis("off")
    parts = [f"{TONE_NAME[k]} {tone[k]}" for k in ("neg", "neu", "pos") if tone.get(k)]
    ax.set_title("Տոնայնություն  ·  " + "  ·  ".join(parts), fontsize=8.5, color=INK2, loc="left")
    fig.tight_layout(pad=0.3)
    return _png(fig, 86)


def sources_chart(sources):
    """Horizontal bars, most active source on top, value at the bar end."""
    sources = sources[:6][::-1]
    fig, ax = plt.subplots(figsize=(4.3, 0.42 * len(sources) + 0.45))
    names = [n if len(n) <= 26 else n[:25] + "…" for n, _ in sources]
    vals = [v for _, v in sources]
    ax.barh(range(len(vals)), vals, height=0.55, color=VOLUME)
    for i, v in enumerate(vals):
        ax.text(v + max(vals) * 0.02, i, str(v), va="center", fontsize=8, color=INK)
    ax.set_yticks(range(len(vals)), names, fontsize=8.5, color=INK)
    ax.set_xticks([])
    ax.set_xlim(0, max(vals) * 1.15)
    _clean(ax)
    ax.spines["bottom"].set_visible(False)
    ax.set_title("Ամենաակտիվ աղբյուրները (նյութ)", fontsize=8.5, color=INK2, loc="left")
    fig.tight_layout(pad=0.4)
    return _png(fig, 86)


def overview_chart(names):
    """Several names: this week vs last week per name, grouped horizontal bars."""
    names = names[::-1]
    fig, ax = plt.subplots(figsize=(7.4, 0.5 * len(names) + 0.6))
    ys = range(len(names))
    cur, prev = [n["cur"] for n in names], [n["prev"] for n in names]
    ax.barh([y + 0.2 for y in ys], cur, height=0.36, color=VOLUME, label="Այս շաբաթ")
    ax.barh([y - 0.2 for y in ys], prev, height=0.36, color=PREV, label="Նախորդ շաբաթ")
    m = max(cur + prev + [1])
    for y, c, p in zip(ys, cur, prev):
        ax.text(c + m * 0.01, y + 0.2, str(c), va="center", fontsize=8, color=INK)
        ax.text(p + m * 0.01, y - 0.2, str(p), va="center", fontsize=8, color=INK2)
    ax.set_yticks(list(ys), [n["name"] for n in names], fontsize=9, color=INK)
    ax.set_xticks([])
    ax.set_xlim(0, m * 1.12)
    _clean(ax)
    ax.spines["bottom"].set_visible(False)
    ax.legend(loc="lower right", frameon=False, fontsize=8, labelcolor=INK2)
    fig.tight_layout(pad=0.4)
    return _png(fig, 178)


def _change(cur, prev):
    if not prev:
        return "նոր" if cur else "—"
    d = round((cur - prev) * 100 / prev)
    return f"{'+' if d > 0 else ''}{d}%"


def build_pdf(subscriber, period, names, site="https://mamulai.github.io"):
    """names: [{name, cur, prev, days:[(label,cur,prev)], tone:{pos,neu,neg}, sources:[(name,n)],
    stories:[(tone, title, url, n_sources, summary)]}] -> PDF bytes."""
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=16 * mm, rightMargin=16 * mm, topMargin=14 * mm, bottomMargin=14 * mm,
                            title=f"MamulAI · Շաբաթական հաշվետվություն · {period}", author="MamulAI")
    flow = [Paragraph("MamulAI · Շաբաթական հաշվետվություն", H1),
            Paragraph(f"{escape(period)} · {escape(subscriber)}", SMALL), Spacer(1, 6 * mm)]

    rows = [[Paragraph(h, CELLB) for h in ("Անուն", "Այս շաբաթ", "Նախորդ", "Փոփոխ.", "Քննադատական")]]
    for n in names:
        neg = n["tone"].get("neg", 0)
        rows.append([Paragraph(escape(n["name"]), CELL), Paragraph(str(n["cur"]), CELL), Paragraph(str(n["prev"]), CELL),
                     Paragraph(_change(n["cur"], n["prev"]), CELL),
                     Paragraph(f"{neg} ({round(neg * 100 / n['cur'])}%)" if n["cur"] else "—", CELL)])
    t = Table(rows, colWidths=[60 * mm, 26 * mm, 24 * mm, 24 * mm, 44 * mm], repeatRows=1)
    t.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, 0), 0.8, colors.HexColor(INK)),
                           ("LINEBELOW", (0, 1), (-1, -1), 0.4, colors.HexColor(GRID)),
                           ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("TOPPADDING", (0, 0), (-1, -1), 4),
                           ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]))
    flow += [t, Spacer(1, 3 * mm),
             Paragraph("«Նյութ»՝ մեկ պատմություն, նույնիսկ եթե այն տպագրել են մի քանի աղբյուրներ։", SMALL), Spacer(1, 5 * mm)]
    if len(names) > 1 and any(n["cur"] or n["prev"] for n in names):
        flow += [overview_chart(names), Spacer(1, 4 * mm)]

    for i, n in enumerate([n for n in names if n["cur"]]):  # names without news stay in the summary table only
        if i or len(names) > 1:
            flow.append(PageBreak())
        head = [Paragraph(escape(n["name"]), H2),
                Paragraph(f"{n['cur']} նյութ · նախորդ շաբաթ՝ {n['prev']} ({_change(n['cur'], n['prev'])})"
                          + (f" · <font color=\"#8a5a00\"><b>հայտարարագրի և գույքի մասին՝ {n['decl']}</b></font>" if n.get("decl") else ""), SMALL),
                Spacer(1, 3 * mm)]
        if not n["cur"]:
            flow += head + [Paragraph("Այս շաբաթ նոր հիշատակում չի գտնվել։", P)]
            continue
        charts = [[daily_chart(n["days"]), ([tone_chart(n["tone"]), Spacer(1, 2 * mm)] if sum(n["tone"].values()) else []) + ([sources_chart(n["sources"])] if n["sources"] else [])]]
        grid = Table(charts, colWidths=[89 * mm, 89 * mm])
        grid.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                                  ("RIGHTPADDING", (0, 0), (-1, -1), 0)]))
        flow.append(KeepTogether(head + [grid]))
        flow += [Spacer(1, 4 * mm), Paragraph("Շաբաթվա կարևոր նյութերը", H2)]
        for tone, title, url, nsrc, summary, *rest in n["stories"][:6]:
            tag = f'<font color="{TONE.get(tone, INK2) if tone != "neu" else INK2}"><b>{TONE_NAME.get(tone, "Չստուգված")}</b></font>'
            if rest and rest[0]:
                tag += ' <font color="#8a5a00"><b>· Հայտարարագիր և գույք</b></font>'
            more = f' <font color="{INK2}">· {nsrc} աղբյուր</font>' if nsrc > 1 else ""
            body = f'{tag}{more}<br/><link href="{escape(url, {chr(34): "&quot;"})}" color="{INK}"><b>{escape(title[:160])}</b></link>'
            if summary:
                body += f'<br/><font color="{INK2}">{escape(summary[:260])}</font>'
            flow += [Paragraph(body, P), Spacer(1, 2.5 * mm)]

    flow += [Spacer(1, 6 * mm), Paragraph(f'Բոլոր նյութերը՝ <link href="{site}/cabinet.html" color="{INK}">{site}/cabinet.html</link>', SMALL)]

    def footer(canvas, d):
        canvas.setFont("DV", 7.5)
        canvas.setFillColor(colors.HexColor(INK2))
        canvas.drawString(16 * mm, 8 * mm, "MamulAI · mamulai.github.io")
        canvas.drawRightString(A4[0] - 16 * mm, 8 * mm, str(d.page))

    doc.build(flow, onFirstPage=footer, onLaterPages=footer)
    return buf.getvalue()
