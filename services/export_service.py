import html as html_mod
import io
import re
from pathlib import Path

from bs4 import BeautifulSoup, NavigableString, Tag
from flask import current_app
from PIL import Image as PILImage

from services.storage_service import resolve_image_bytes

VERSION_LABELS = {"student": "学生版", "teacher": "教师版", "answer": "答案版"}

_INLINE_RL_TAGS = {"span", "strong", "b", "em", "i", "u", "sub", "super", "br"}


def _unbrace_simple(s: str) -> str:
    prev = None
    while prev != s:
        prev = s
        s = re.sub(r"\\(?:text|mathrm|ce)\{([^{}]*)\}", r"\1", s)
    return s


def _latex_to_markup(expr: str) -> str:
    """将常见 LaTeX 化学式/上下标转为 ReportLab/HTML 通用标签。化学方程式推荐直接用 Unicode。"""
    s = _unbrace_simple(expr.strip().strip("$"))
    replacements = [
        (r"\\xrightarrow\{([^{}]*)\}", lambda m: f" →" + (f"({m.group(1)})" if m.group(1) else "") + " "),
        (r"\\xrightleftharpoons(?:\[[^\]]*\])?\{([^{}]*)\}", " ⇌ "),
        (r"\\rightleftharpoons", " ⇌ "), (r"\\longrightarrow", " → "), (r"\\rightarrow", " → "),
        (r"\\leftarrow", " ← "), (r"\\Delta", "Δ"), (r"\\alpha", "α"), (r"\\beta", "β"), (r"\\gamma", "γ"),
        (r"\\mu", "μ"), (r"\\rho", "ρ"), (r"\\cdot", "·"), (r"\\times", "×"), (r"\\approx", "≈"),
        (r"\\geq|\\ge", "≥"), (r"\\leq|\\le", "≤"), (r"\\pm", "±"), (r"\\uparrow", "↑"), (r"\\downarrow", "↓"),
        (r"\\%", "%"), (r"\\,", " "), (r"\\\s", " "),
    ]
    for pat, rep in replacements:
        s = re.sub(pat, rep, s)
    s = re.sub(r"\\frac\{([^{}]*)\}\{([^{}]*)\}", r"(\1)/(\2)", s)
    # 先对普通字符转义，再恢复上下标标签
    s = html_mod.escape(s, quote=False)
    s = re.sub(r"_\{([^{}]*)\}", r"<sub>\1</sub>", s)
    s = re.sub(r"_([A-Za-z0-9])", r"<sub>\1</sub>", s)
    s = re.sub(r"\^\{([^{}]*)\}", r"<super>\1</super>", s)
    s = re.sub(r"\^([A-Za-z0-9+\-])", r"<super>\1</super>", s)
    s = s.replace("{", "").replace("}", "").replace("\\", "")
    return s


def preprocess_math_html(raw_html: str) -> str:
    def repl(m):
        expr = m.group(2) or m.group(3) or ""
        return _latex_to_markup(expr)

    return re.sub(r"(\$\$([^$]+)\$\$|\$([^$\n]+)\$)", repl, raw_html or "")


# ============================== PDF 导出（ReportLab） ==============================

_FONT_REGISTERED = None


def register_pdf_fonts() -> tuple[str, str]:
    global _FONT_REGISTERED
    if _FONT_REGISTERED:
        return _FONT_REGISTERED
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont

    project_dir = Path(current_app.root_path) / "fonts"
    regular_font = project_font = project_dir / "NotoSansSC-Regular.ttf"
    bold_font_file = project_dir / "NotoSansSC-Bold.ttf"
    candidates = []
    if regular_font.exists() and regular_font.stat().st_size > 1_000_000:
        candidates.append(("regular_bold", str(regular_font), str(bold_font_file if bold_font_file.exists() else regular_font), {}))
    elif (project_dir / "NotoSansSC.ttf").exists():
        candidates.append(("regular_bold", str(project_dir / "NotoSansSC.ttf"), str(project_dir / "NotoSansSC.ttf"), {}))
    candidates.extend([
        ("single", r"C:\Windows\Fonts\msyh.ttc", "", {"subfontIndex": 0}),
        ("single", r"C:\Windows\Fonts\simhei.ttf", "", {}),
        ("single", r"C:\Windows\Fonts\simsun.ttc", "", {"subfontIndex": 0}),
        ("single", "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", "", {"subfontIndex": 0}),
        ("single", "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc", "", {"subfontIndex": 0}),
    ])
    for kind, path, bold_path, kwargs in candidates:
        if not Path(path).exists():
            continue
        try:
            pdfmetrics.registerFont(TTFont("ChemCN", path, **kwargs))
            if kind == "regular_bold":
                pdfmetrics.registerFont(TTFont("ChemCN-Bold", bold_path, **kwargs))
            else:
                pdfmetrics.registerFont(TTFont("ChemCN-Bold", path, **kwargs))
            pdfmetrics.registerFontFamily("ChemCN", normal="ChemCN", bold="ChemCN-Bold", italic="ChemCN", boldItalic="ChemCN-Bold")
            _FONT_REGISTERED = ("ChemCN", "ChemCN-Bold")
            return _FONT_REGISTERED
        except Exception as exc:
            current_app.logger.warning("字体 %s 注册失败：%s", path, exc)
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    pdfmetrics.registerFontFamily("STSong-Light", normal="STSong-Light", bold="STSong-Light", italic="STSong-Light", boldItalic="STSong-Light")
    _FONT_REGISTERED = ("STSong-Light", "STSong-Light")
    return _FONT_REGISTERED


def _rl_inline_html(node_html: str) -> str:
    soup = BeautifulSoup(preprocess_math_html(node_html or ""), "html.parser")
    for tag in list(soup.find_all(True)):
        if tag.name in ("sub",):
            continue
        if tag.name == "sup":
            tag.name = "super"
        elif tag.name == "br":
            continue
        elif tag.name not in _INLINE_RL_TAGS:
            # p/div 内部换行
            if tag.name in ("p", "div"):
                tag.insert_before(BeautifulSoup("<br/>", "html.parser"))
            tag.unwrap()
    out = str(soup)
    # 清理首尾多余 br
    out = re.sub(r"^(<br\s*/?>)+|(<br\s*/?>)+$", "", out.strip())
    return out


def _rl_image_flowable(src: str, max_w_pt=450, max_h_pt=280):
    from reportlab.platypus import Image

    data = resolve_image_bytes(src)
    if not data:
        return None
    try:
        im = PILImage.open(io.BytesIO(data))
        w_px, h_px = im.size
        fmt = (im.format or "PNG").upper()
        buf = io.BytesIO()
        if fmt not in ("PNG", "JPEG"):
            im.convert("RGB").save(buf, format="PNG")
        else:
            buf.write(data)
        buf.seek(0)
        scale = min(max_w_pt / max(w_px, 1), max_h_pt / max(h_px, 1), 1.5)
        # 假设屏幕 110 dpi，转为点
        w_pt = w_px * 72 / 110
        h_pt = h_px * 72 / 110
        scale = min(max_w_pt / max(w_pt, 1), max_h_pt / max(h_pt, 1), 1.0)
        flow = Image(buf, width=w_pt * scale, height=h_pt * scale)
        flow.hAlign = "CENTER"
        return flow
    except Exception:
        return None


def _rl_table_flowable(tag: Tag, font_name: str, max_width_pt: float):
    from reportlab.platypus import Paragraph, Table, TableStyle
    from reportlab.lib import colors
    from reportlab.lib.styles import ParagraphStyle

    rows_tags = tag.find_all("tr")
    if not rows_tags:
        return None
    matrix = []
    for tr in rows_tags:
        cells = tr.find_all(["th", "td"], recursive=False) or tr.find_all(["th", "td"])
        if not cells:
            continue
        row = []
        for c in cells:
            inner = _rl_inline_html("".join(str(x) for x in c.contents))
            st = ParagraphStyle("cell", fontName=font_name, fontSize=9.2, leading=13, wordWrap="CJK")
            row.append(Paragraph(inner or " ", st))
        if row:
            matrix.append(row)
    if not matrix:
        return None
    ncols = max(len(r) for r in matrix)
    for r in matrix:
        while len(r) < ncols:
            r.append(Paragraph(" ", ParagraphStyle("e", fontName=font_name, fontSize=9)))
    col_w = [max_width_pt / ncols] * ncols
    tbl = Table(matrix, colWidths=col_w, repeatRows=1 if matrix[0] else 0)
    tbl.setStyle(TableStyle([
        ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#64748B")),
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#E8F0FE")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 4), ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    return tbl


def html_to_rl_blocks(html_str: str, font_name: str, max_width_pt=480, answer_bg=False):
    from reportlab.lib import colors
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus import Paragraph, Spacer, Table, TableStyle

    body_style = ParagraphStyle("qbody", fontName=font_name, fontSize=10.5, leading=17, spaceAfter=4, wordWrap="CJK")
    ans_style = ParagraphStyle(
        "ans", parent=body_style, fontSize=10, leading=16, textColor=colors.HexColor("#1E3A8A"),
        backColor=colors.HexColor("#F0F6FF"), borderColor=colors.HexColor("#BFDBFE"), borderWidth=0.5,
        borderPadding=5, leftIndent=8, rightIndent=4, spaceBefore=4, spaceAfter=4,
    )
    soup = BeautifulSoup(preprocess_math_html(html_str or ""), "html.parser")
    wrapper = soup.find(["div", "body"]) or soup
    flowables = []

    def handle_node(node):
        if isinstance(node, NavigableString):
            txt = str(node).strip()
            if txt:
                flowables.append(Paragraph(_rl_inline_html(txt), ans_style if answer_bg else body_style))
            return
        if not isinstance(node, Tag):
            return
        if node.name == "table":
            t = _rl_table_flowable(node, font_name, max_width_pt - 8)
            if t:
                flowables.append(t)
                flowables.append(Spacer(1, 4))
            return
        if node.name in ("ul", "ol"):
            for idx, li in enumerate(node.find_all("li", recursive=False), 1):
                prefix = f"{idx}. " if node.name == "ol" else "• "
                inner = _rl_inline_html("".join(str(x) for x in li.contents))
                flowables.append(Paragraph(prefix + inner, ans_style if answer_bg else body_style))
            return
        if node.name == "img":
            img = _rl_image_flowable(node.get("src", ""), max_w_pt=max_width_pt - 20)
            if img:
                flowables.append(img)
                flowables.append(Spacer(1, 4))
            return
        # p/div/h 中直接含 table/img 时拆开处理
        if node.find(["table", "img", "ul", "ol"]):
            for child in node.children:
                if isinstance(child, Tag) and child.name in ("table", "img", "ul", "ol"):
                    handle_node(child)
                elif isinstance(child, (Tag, NavigableString)):
                    inner = _rl_inline_html(str(child) if isinstance(child, Tag) else html_mod.escape(str(child)))
                    if inner.strip("<br/> "):
                        flowables.append(Paragraph(inner, ans_style if answer_bg else body_style))
            return
        inner = _rl_inline_html("".join(str(x) for x in node.contents))
        if inner.strip():
            st = ans_style if answer_bg else body_style
            if node.name in ("h3", "h4"):
                st = ParagraphStyle("subhead", parent=st, fontSize=11.5, leading=18)
            flowables.append(Paragraph(inner, st))

    if wrapper.name in ("div", "body"):
        for child in wrapper.children:
            handle_node(child)
    else:
        handle_node(wrapper)
    if not flowables:
        flowables.append(Paragraph("（无内容）", ans_style if answer_bg else body_style))
    return flowables


class NumberedCanvasMixin:
    pass


def _make_numbered_canvas(font_name: str):
    from reportlab.pdfgen import canvas

    class NumberedCanvas(canvas.Canvas):
        def __init__(self, *args, **kwargs):
            self._header_text = kwargs.pop("header_text", "化学智能题库")
            self._version_label = kwargs.pop("version_label", "")
            super().__init__(*args, **kwargs)
            self._saved_page_states = []

        def showPage(self):
            self._saved_page_states.append(dict(self.__dict__))
            self._startPage()

        def save(self):
            page_count = len(self._saved_page_states)
            for state in self._saved_page_states:
                self.__dict__.update(state)
                self.draw_page_number(page_count)
                super().showPage()
            super().save()

        def draw_page_number(self, page_count):
            width, height = self._pagesize
            self.saveState()
            self.setFont(font_name, 8.5)
            self.setFillColorRGB(0.4, 0.45, 0.52)
            self.drawString(45, height - 28, self._header_text[:60])
            self.drawRightString(width - 45, height - 28, self._version_label)
            self.line(45, height - 33, width - 45, height - 33)
            self.drawCentredString(width / 2, 24, f"第 {self._pageNumber} 页  共 {page_count} 页")
            self.restoreState()

    return NumberedCanvas


def export_paper_pdf(paper, version: str = "student") -> bytes:
    if version not in VERSION_LABELS:
        raise ValueError("版本必须是 student、teacher 或 answer")
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_CENTER
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import cm
    from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    font_name, bold_font = register_pdf_fonts()
    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf, pagesize=A4, leftMargin=1.8 * cm, rightMargin=1.8 * cm,
        topMargin=1.6 * cm, bottomMargin=1.6 * cm,
        title=f"{paper.title}（{VERSION_LABELS[version]}）", author="化学智能题库",
    )
    title_style = ParagraphStyle("title", fontName=bold_font, fontSize=17, leading=24, alignment=TA_CENTER, spaceAfter=8)
    meta_style = ParagraphStyle("meta", fontName=font_name, fontSize=9.8, leading=15, alignment=TA_CENTER, spaceAfter=5)
    sec_style = ParagraphStyle("sec", fontName=bold_font, fontSize=12, leading=18, spaceBefore=10, spaceAfter=5, textColor=colors.HexColor("#1D4ED8"))
    qhead_style = ParagraphStyle("qhead", fontName=bold_font, fontSize=10.8, leading=17, spaceBefore=7, spaceAfter=3, keepWithNext=True)

    story = []
    story.append(Paragraph(f"{html_mod.escape(paper.school_name or '')}  {html_mod.escape(paper.title)}".strip(), title_style))
    story.append(Paragraph(f"{html_mod.escape(paper.exam_type or '化学测试')}　｜　适用年级：{html_mod.escape(paper.grade)}　｜　考试时间：{paper.duration_minutes} 分钟　｜　满分：{paper.total_score:g} 分", meta_style))
    if version == "student":
        story.append(Paragraph("班级：______________　姓名：______________　考号/座位号：______________", meta_style))
    else:
        story.append(Paragraph(f"版本说明：{VERSION_LABELS[version]}" + ("（每题后附参考答案与详细解析）" if version == "teacher" else "（参考答案与详细解析统一附在试卷末尾）"), meta_style))

    # 学生信息横线框
    info_tbl = Table([[Paragraph("注意事项：请将答案写在规定答题区域；选择题用 2B 铅笔或按考试要求填涂。", ParagraphStyle("note", fontName=font_name, fontSize=9, textColor=colors.HexColor("#475569")))]], colWidths=[17.4 * cm])
    info_tbl.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), 0.4, colors.HexColor("#CBD5E1")), ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#F8FAFC")), ("LEFTPADDING", (0, 0), (-1, -1), 8), ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]))
    story.append(info_tbl)

    cn_nums = ["一", "二", "三", "四", "五", "六", "七", "八", "九", "十", "十一", "十二"]
    last_type = None
    type_idx = -1
    items = paper.questions
    for idx, pq in enumerate(items, 1):
        q = pq.question
        if q.question_type != last_type:
            type_idx += 1
            label = cn_nums[type_idx] if type_idx < len(cn_nums) else str(type_idx + 1)
            same_count = sum(1 for x in items if x.question.question_type == q.question_type)
            story.append(Paragraph(f"{label}、{html_mod.escape(q.question_type)}（本类共 {same_count} 题）", sec_style))
            last_type = q.question_type

        meta_tag = f"<font color='#64748B' size='8.8'>[{html_mod.escape(q.difficulty)}｜{q.score if pq.score == q.score else ''}{pq.score:g} 分]</font>"
        story.append(Paragraph(f"{idx}．{meta_tag}", qhead_style))
        story.extend(html_to_rl_blocks(q.content, font_name, max_width_pt=16.8 * cm))

        if q.options:
            # 短选项两栏表格，长选项单列
            plain_lens = [len(BeautifulSoup(o.content, "html.parser").get_text()) for o in q.options]
            cols = 2 if max(plain_lens or [0]) <= 38 else 1
            rows = []
            cur_row = []
            for opt in q.options:
                cell_p = html_to_rl_blocks(f"<p><strong>{opt.label}．</strong>{opt.content}</p>", font_name, max_width_pt=(8.2 * cm if cols == 2 else 16.8 * cm))
                cur_row.append(cell_p)
                if len(cur_row) == cols:
                    rows.append(cur_row)
                    cur_row = []
            if cur_row:
                while len(cur_row) < cols:
                    cur_row.append("")
                rows.append(cur_row)
            opt_tbl = Table(rows, colWidths=[8.4 * cm] * cols)
            opt_tbl.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 4), ("RIGHTPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 2)]))
            story.append(opt_tbl)

        if version == "student" and not q.is_choice():
            # 正式答题留白框，高度按分值控制，防跨页用高度适中的行
            h_pt = min(3.2 * cm, max(1.2 * cm, (0.7 + pq.score * 0.12) * cm))
            box = Table([[Paragraph("答：", ParagraphStyle("da", fontName=font_name, fontSize=9.5, textColor=colors.HexColor("#64748B")))]], colWidths=[17.4 * cm], rowHeights=[h_pt])
            box.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), 0.35, colors.HexColor("#CBD5E1")), ("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 6), ("TOPPADDING", (0, 0), (-1, -1), 4)]))
            story.append(box)
            story.append(Spacer(1, 4))

        if version == "teacher":
            story.append(Paragraph("<strong>【参考答案】</strong>", ParagraphStyle("alabel", parent=ParagraphStyle("b", fontName=font_name, fontSize=10, leading=15), textColor=colors.HexColor("#1D4ED8"), spaceBefore=4)))
            if q.correct_answer:
                story.extend(html_to_rl_blocks(q.correct_answer, font_name, max_width_pt=16.8 * cm, answer_bg=True))
            else:
                story.append(Paragraph("【缺少参考答案】请在题库审核页补充。", ans_paragraph_style(font_name)))
            story.append(Paragraph("<strong>【详细解析】</strong>", ParagraphStyle("slabel", parent=ParagraphStyle("b2", fontName=font_name, fontSize=10, leading=15), textColor=colors.HexColor("#1D4ED8"), spaceBefore=2)))
            if q.detailed_analysis:
                story.extend(html_to_rl_blocks(q.detailed_analysis, font_name, max_width_pt=16.8 * cm, answer_bg=True))
            else:
                story.append(Paragraph("【缺少解析】本题解析尚未补充或审核。", ans_paragraph_style(font_name)))

    if version == "answer":
        story.append(PageBreak())
        story.append(Paragraph(f"{html_mod.escape(paper.title)} —— 参考答案与详细解析", title_style))
        for idx, pq in enumerate(items, 1):
            q = pq.question
            story.append(Paragraph(f"{idx}．【{html_mod.escape(q.question_type)}】", sec_style))
            if q.correct_answer:
                story.extend(html_to_rl_blocks(f"<p><strong>参考答案：</strong></p>{q.correct_answer}", font_name, max_width_pt=16.8 * cm, answer_bg=True))
            else:
                story.append(Paragraph("参考答案：【缺少参考答案】", ans_paragraph_style(font_name)))
            if q.detailed_analysis:
                story.extend(html_to_rl_blocks(f"<p><strong>详细解析：</strong></p>{q.detailed_analysis}", font_name, max_width_pt=16.8 * cm))
            else:
                story.append(Paragraph("详细解析：【缺少解析】", ans_paragraph_style(font_name)))

    numbered_cls = _make_numbered_canvas(font_name)
    header_txt = f"{paper.school_name} {paper.title}".strip() or "化学智能题库"
    doc.build(story, canvasmaker=lambda *a, **kw: numbered_cls(*a, header_text=header_txt, version_label=f"高中化学 · {VERSION_LABELS[version]}", **kw))
    return buf.getvalue()


def body_style_for(font_name: str):
    from reportlab.lib.styles import ParagraphStyle

    return ParagraphStyle("optcell", fontName=font_name, fontSize=10.5, leading=16, wordWrap="CJK")


def ans_paragraph_style(font_name: str):
    from reportlab.lib import colors
    from reportlab.lib.styles import ParagraphStyle

    return ParagraphStyle("ansp", fontName=font_name, fontSize=10, leading=16, textColor=colors.HexColor("#B45309"), backColor=colors.HexColor("#FFFBEB"), borderPadding=4, spaceAfter=4)


# ============================== Word DOCX 导出 ==============================

def _set_cell_shading(cell, fill_hex: str):
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    tcPr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:fill"), fill_hex)
    tcPr.append(shd)


def _add_page_field(paragraph, field_name: str):
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    run = paragraph.add_run()
    fldChar1 = OxmlElement("w:fldChar")
    fldChar1.set(qn("w:fldCharType"), "begin")
    instrText = OxmlElement("w:instrText")
    instrText.set(qn("xml:space"), "preserve")
    instrText.text = f" {field_name} "
    fldChar2 = OxmlElement("w:fldChar")
    fldChar2.set(qn("w:fldCharType"), "end")
    run._r.append(fldChar1)
    run._r.append(instrText)
    run._r.append(fldChar2)


def _docx_walk_inline(paragraph, node, bold=False, sub=False, sup=False):
    from docx.shared import Pt

    if isinstance(node, NavigableString):
        text = str(node)
        if text:
            r = paragraph.add_run(text)
            r.bold = bold or None
            r.font.subscript = True if sub else None
            r.font.superscript = True if sup else None
        return
    if not isinstance(node, Tag):
        return
    if node.name == "br":
        paragraph.add_run().add_break()
        return
    if node.name == "img":
        data = resolve_image_bytes(node.get("src", ""))
        if data:
            try:
                from docx.shared import Cm

                im = PILImage.open(io.BytesIO(data))
                w_px, h_px = im.size
                width_cm = min(14.5, max(2.0, w_px * 72 / 110 / 28.35))
                run = paragraph.add_run()
                run.add_picture(io.BytesIO(data), width=Cm(width_cm))
            except Exception:
                paragraph.add_run("[图片加载失败]")
        return
    nb = bold or node.name in ("strong", "b", "th")
    ns = sub or node.name == "sub"
    nsp = sup or node.name in ("sup",)
    for child in node.children:
        _docx_walk_inline(paragraph, child, bold=nb, sub=ns, sup=nsp)


def _docx_add_html(doc_or_cell, html_str: str, default_size_pt=10.5):
    from docx.shared import Pt

    soup = BeautifulSoup(preprocess_math_html(html_str or ""), "html.parser")
    wrapper = soup.find("div") if soup.find("div") else None

    def handle_block(node):
        if isinstance(node, NavigableString):
            if str(node).strip():
                p = doc_or_cell.add_paragraph()
                _docx_walk_inline(p, node)
                _set_para_font_size(p, default_size_pt)
            return
        if not isinstance(node, Tag):
            return
        if node.name == "table":
            tr_list = node.find_all("tr")
            if not tr_list:
                return
            ncols = max((len(tr.find_all(["td", "th"], recursive=False) or tr.find_all(["td", "th"])) for tr in tr_list), default=1)
            table = doc_or_cell.add_table(rows=0, cols=max(1, ncols))
            table.style = "Table Grid"
            for ridx, tr in enumerate(tr_list):
                cells = tr.find_all(["td", "th"], recursive=False) or tr.find_all(["td", "th"])
                row_cells = table.add_row().cells
                # 设置行不可跨页断裂
                from docx.oxml import OxmlElement
                from docx.oxml.ns import qn

                trPr = row_cells[0]._tc.getparent().get_or_add_trPr()
                cantSplit = OxmlElement("w:cantSplit")
                trPr.append(cantSplit)
                for cidx in range(max(1, ncols)):
                    target = row_cells[cidx]
                    target.text = ""
                    p = target.paragraphs[0]
                    _set_para_font_size(p, 9.5)
                    if cidx < len(cells):
                        for sub_child in cells[cidx].children:
                            if isinstance(sub_child, Tag) and sub_child.name in ("p", "div"):
                                for gc in sub_child.children:
                                    _docx_walk_inline(p, gc, bold=(cells[cidx].name == "th"))
                            else:
                                _docx_walk_inline(p, sub_child, bold=(cells[cidx].name == "th"))
                        if ridx == 0:
                            _set_cell_shading(target, "E8F0FE")
            doc_or_cell.add_paragraph()
            return
        if node.name in ("ul", "ol"):
            for idx, li in enumerate(node.find_all("li", recursive=False), 1):
                p = doc_or_cell.add_paragraph()
                p.add_run(f"{idx}. " if node.name == "ol" else "• ")
                for ch in li.children:
                    _docx_walk_inline(p, ch)
                _set_para_font_size(p, default_size_pt)
            return
        if node.name == "img":
            p = doc_or_cell.add_paragraph()
            p.alignment = 1
            _docx_walk_inline(p, node)
            return
        if node.find(["table", "ul", "ol"]):
            buf = doc_or_cell.add_paragraph()
            for ch in node.children:
                if isinstance(ch, Tag) and ch.name in ("table", "ul", "ol"):
                    _set_para_font_size(buf, default_size_pt)
                    handle_block(ch)
                    buf = doc_or_cell.add_paragraph()
                else:
                    _docx_walk_inline(buf, ch)
            _set_para_font_size(buf, default_size_pt)
            if not buf.text and not buf.runs:
                el = buf._element
                el.getparent().remove(el)
            return
        p = doc_or_cell.add_paragraph()
        for ch in node.children:
            _docx_walk_inline(p, ch, bold=node.name in ("h3", "h4"))
        _set_para_font_size(p, default_size_pt)

    if wrapper:
        for ch in wrapper.children:
            handle_block(ch)
    else:
        for ch in soup.contents:
            handle_block(ch)
    if not soup.find(["p", "div", "table", "ul", "ol"]) and html_str.strip():
        p = doc_or_cell.add_paragraph()
        _docx_walk_inline(p, soup)
        _set_para_font_size(p, default_size_pt)


def _set_para_font_size(paragraph, pt: float, color_hex=None):
    from docx.shared import Pt, RGBColor

    paragraph.paragraph_format.space_after = Pt(3)
    paragraph.paragraph_format.line_spacing = 1.25
    for run in paragraph.runs:
        run.font.size = Pt(pt)
        run.font.name = "Microsoft YaHei"
        from docx.oxml.ns import qn

        run._element.rPr.rFonts.set(qn("w:eastAsia"), "微软雅黑")
        if color_hex:
            run.font.color.rgb = RGBColor.from_string(color_hex)


def _style_docx_after_fill(container, pt=10.5, color=None):
    for p in container.paragraphs:
        if p.runs:
            _set_para_font_size(p, pt, color)


def export_paper_docx(paper, version: str = "student") -> bytes:
    if version not in VERSION_LABELS:
        raise ValueError("版本必须是 student、teacher 或 answer")
    from docx import Document
    from docx.enum.table import WD_TABLE_ALIGNMENT
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Cm, Mm, Pt, RGBColor

    doc = Document()
    sec = doc.sections[0]
    sec.page_width = Mm(210)
    sec.page_height = Mm(297)
    sec.top_margin = Mm(18)
    sec.bottom_margin = Mm(18)
    sec.left_margin = Mm(19)
    sec.right_margin = Mm(19)

    normal = doc.styles["Normal"]
    normal.font.name = "Microsoft YaHei"
    normal.font.size = Pt(10.5)
    normal.element.rPr.rFonts.set(qn("w:eastAsia"), "微软雅黑")

    # 页眉与页脚页码
    header_p = sec.header.paragraphs[0]
    header_p.text = f"{paper.school_name} {paper.title}".strip() + f"（{VERSION_LABELS[version]}）"
    header_p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    _set_para_font_size(header_p, 8.5, "64748B")

    footer_p = sec.footer.paragraphs[0]
    footer_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    footer_p.add_run("第 ")
    _add_page_field(footer_p, "PAGE")
    footer_p.add_run(" 页  共 ")
    _add_page_field(footer_p, "NUMPAGES")
    footer_p.add_run(" 页")
    _set_para_font_size(footer_p, 9, "64748B")

    title = doc.add_paragraph()
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = title.add_run(f"{paper.school_name}  {paper.title}".strip())
    r.bold = True
    r.font.size = Pt(17)

    meta = doc.add_paragraph()
    meta.alignment = WD_ALIGN_PARAGRAPH.CENTER
    meta.add_run(f"{paper.exam_type or '化学测试'}　｜　年级：{paper.grade}　｜　时间：{paper.duration_minutes} 分钟　｜　满分：{paper.total_score:g} 分")
    _set_para_font_size(meta, 10)

    if version == "student":
        info = doc.add_paragraph()
        info.alignment = WD_ALIGN_PARAGRAPH.CENTER
        info.add_run("班级：______________    姓名：______________    考号/座位号：______________")
        _set_para_font_size(info, 10.5)

    note_tbl = doc.add_table(rows=1, cols=1)
    note_tbl.style = "Table Grid"
    note_tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    note_tbl.cell(0, 0).text = f"说明：本卷为{VERSION_LABELS[version]}。" + ("请把答案写在答题区域。" if version == "student" else ("每题后附参考答案与详细解析。" if version == "teacher" else "参考答案与详细解析统一附在最后。"))
    _style_docx_after_fill(note_tbl.cell(0, 0), 9, "475569")

    cn_nums = ["一", "二", "三", "四", "五", "六", "七", "八", "九", "十", "十一", "十二"]
    last_type = None
    type_idx = -1
    items = paper.questions

    def add_q_content(q):
        start_idx = len(doc.paragraphs)
        _docx_add_html(doc, q.content, 10.5)
        if q.options:
            plain_lens = [len(BeautifulSoup(o.content, "html.parser").get_text()) for o in q.options]
            cols = 2 if max(plain_lens or [0]) <= 38 else 1
            opt_tbl = doc.add_table(rows=0, cols=cols)
            opt_tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
            row_cells = None
            for idx, opt in enumerate(q.options):
                if idx % cols == 0:
                    row_cells = opt_tbl.add_row().cells
                cell = row_cells[idx % cols]
                cell.text = ""
                p = cell.paragraphs[0]
                r = p.add_run(f"{opt.label}．")
                r.bold = True
                _docx_walk_inline(p, BeautifulSoup(preprocess_math_html(opt.content), "html.parser"))
                _set_para_font_size(p, 10)
            # 无边框选项表
            tblPr = opt_tbl._tbl.tblPr
            borders = OxmlElement("w:tblBorders")
            for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
                el = OxmlElement(f"w:{edge}")
                el.set(qn("w:val"), "none")
                borders.append(el)
            tblPr.append(borders)

    for idx, pq in enumerate(items, 1):
        q = pq.question
        if q.question_type != last_type:
            type_idx += 1
            label = cn_nums[type_idx] if type_idx < len(cn_nums) else str(type_idx + 1)
            sp = doc.add_paragraph()
            sr = sp.add_run(f"{label}、{q.question_type}")
            sr.bold = True
            sr.font.size = Pt(12)
            sr.font.color.rgb = RGBColor(0x1D, 0x4E, 0xD8)
            last_type = q.question_type

        hp = doc.add_paragraph()
        hr = hp.add_run(f"{idx}．（{pq.score:g} 分）")
        hr.bold = True
        hr.font.size = Pt(10.8)
        hr.font.color.rgb = RGBColor(0x1E, 0x29, 0x3B)
        # keep_with_next 避免题号孤立在页底
        hp.paragraph_format.keep_with_next = True

        add_q_content(q)

        if version == "student" and not q.is_choice():
            box = doc.add_table(rows=1, cols=1)
            box.style = "Table Grid"
            box.rows[0].height = Cm(min(3.0, max(1.2, 0.7 + pq.score * 0.1)))
            box.cell(0, 0).text = "答："
            _style_docx_after_fill(box.cell(0, 0), 9.5, "94A3B8")

        if version == "teacher":
            _add_answer_block_docx(doc, q)

    if version == "answer":
        doc.add_page_break()
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        r = p.add_run(f"{paper.title} —— 参考答案与详细解析")
        r.bold = True
        r.font.size = Pt(16)
        for idx, pq in enumerate(items, 1):
            q = pq.question
            hp = doc.add_paragraph()
            hr = hp.add_run(f"{idx}．【{q.question_type}】")
            hr.bold = True
            _add_answer_block_docx(doc, q)

    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


def _add_answer_block_docx(doc, q):
    from docx.shared import Pt, RGBColor

    p1 = doc.add_paragraph()
    r1 = p1.add_run("【参考答案】")
    r1.bold = True
    r1.font.color.rgb = RGBColor(0x1D, 0x4E, 0xD8)
    if q.correct_answer:
        start_idx = len(doc.paragraphs)
        _docx_add_html(doc, q.correct_answer, 10)
        for p in doc.paragraphs[start_idx:]:
            _set_para_font_size(p, 10)
    else:
        pe = doc.add_paragraph("【缺少参考答案】")
        _set_para_font_size(pe, 10, "B45309")

    p2 = doc.add_paragraph()
    r2 = p2.add_run("【详细解析】")
    r2.bold = True
    r2.font.color.rgb = RGBColor(0x1D, 0x4E, 0xD8)
    if q.detailed_analysis:
        start_idx = len(doc.paragraphs)
        _docx_add_html(doc, q.detailed_analysis, 10)
        for p in doc.paragraphs[start_idx:]:
            _set_para_font_size(p, 10)
    else:
        pe2 = doc.add_paragraph("【缺少解析】")
        _set_para_font_size(pe2, 10, "B45309")
