import io
import json
import re
from pathlib import Path

from bs4 import BeautifulSoup, UnicodeDammit

from services.adapters.base import get_adapter, parse_text_blocks
from services.ocr_service import ocr_image_bytes, ocr_status
from services.security import text_to_html
from services.storage_service import save_bytes


def decode_html_bytes(data: bytes) -> str:
    dammit = UnicodeDammit(data, is_html=True)
    if dammit.unicode_markup:
        return dammit.unicode_markup
    for enc in ("utf-8", "gb18030", "utf-16"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="ignore")


def markdown_tables_to_html(text: str) -> str:
    """把 OCR 输出的 Markdown 管道表格转为 HTML 表格，其他文本走段落转换。"""
    lines = (text or "").splitlines()
    out = []
    buf = []
    i = 0

    def flush_buf():
        if buf:
            joined = "\n".join(buf).strip()
            if joined:
                out.append(text_to_html(joined))
            buf.clear()

    while i < len(lines):
        line = lines[i].strip()
        if line.startswith("|") and "|" in line[1:]:
            table_lines = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                table_lines.append(lines[i].strip())
                i += 1
            flush_buf()
            rows = []
            for idx, tl in enumerate(table_lines):
                cells = [c.strip() for c in tl.strip("|").split("|")]
                if idx == 1 and all(re.fullmatch(r":?-{2,}:?", c or "---") for c in cells):
                    continue
                rows.append(cells)
            if rows:
                html_rows = []
                for ridx, r in enumerate(rows):
                    tag = "th" if ridx == 0 else "td"
                    html_rows.append("<tr>" + "".join(f"<{tag}>{c}</{tag}>" for c in r) + "</tr>")
                out.append("<table><tbody>" + "".join(html_rows) + "</tbody></table>")
            continue
        if line.startswith("### "):
            flush_buf()
            out.append(f"<h4>{line[4:].strip()}</h4>")
        elif line.startswith("## ") or line.startswith("# "):
            flush_buf()
            out.append(f"<h4>{line.lstrip('#').strip()}</h4>")
        else:
            buf.append(line)
        i += 1
    flush_buf()
    return "".join(out)


def parse_html_bytes(data: bytes, adapter_name="generic", adapter_config=None, source_name="HTML文件导入", source_url="") -> list[dict]:
    html = decode_html_bytes(data)
    adapter = get_adapter(adapter_name, adapter_config)
    parsed = adapter.parse_html(html, base_url=source_url)
    if parsed.blocked_reason:
        raise ValueError(parsed.blocked_reason)
    items = parsed.questions
    for item in items:
        if not item.get("source_name") or item["source_name"] in ("HTML导入", ""):
            item["source_name"] = source_name
        if source_url:
            item["source_url"] = source_url
    if not items:
        # 直接 HTML 纯文本提取后按题号识别
        soup = BeautifulSoup(html, "html.parser")
        for s in soup(["script", "style"]):
            s.decompose()
        items = parse_text_blocks(soup.get_text("\n", strip=True), source_name=source_name, source_type="专题训练")
    if not items:
        detail = "；".join(parsed.warnings) or "未识别到题目，可能是页面结构不同或答案需展开。请检查选择器配置或改用手动录入/JSON/Excel 导入。"
        raise ValueError(detail)
    return items


def _parse_pdf_text_blocks(text: str, source_name: str) -> list[dict]:
    # PDF 常见行首如 "1 . " 或 "1、" 已在 parse_text_blocks 兼容
    text = re.sub(r"(\d+)\s+\.\s+(?=[^\d])", r"\1. ", text)
    return parse_text_blocks(text, source_name=source_name)


def parse_pdf_bytes(data: bytes, source_name="PDF导入") -> list[dict]:
    try:
        import fitz
    except ImportError:
        import pymupdf as fitz

    doc = fitz.open(stream=data, filetype="pdf")
    page_texts = [p.get_text("text") or "" for p in doc]
    # 去除跨页重复页眉页脚
    line_freq = {}
    for t in page_texts:
        for ln in set(x.strip() for x in t.splitlines() if 2 <= len(x.strip()) <= 45):
            line_freq[ln] = line_freq.get(ln, 0) + 1
    threshold = max(3, int(len(page_texts) * 0.6))
    cleaned_pages = []
    for t in page_texts:
        lines = [ln for ln in t.splitlines() if line_freq.get(ln.strip(), 0) < threshold or ln.strip().startswith(("第", "-"))]
        cleaned_pages.append("\n".join(lines))

    full_text = "\n\n".join(cleaned_pages)
    items = _parse_pdf_text_blocks(full_text, source_name)

    # 若文本极少（扫描版 PDF），逐页 OCR 或保留页图像进入审核
    non_ws_chars = len(re.sub(r"\s+", "", full_text))
    if len(items) < 2 and non_ws_chars < max(80, 50 * len(doc)):
        items = []
        for idx, page in enumerate(doc):
            pix = page.get_pixmap(dpi=160, alpha=False)
            png_bytes = pix.tobytes("png")
            key, url, _ = save_bytes(png_bytes, f"pdf_page_{idx+1}.png", prefix="pdf-pages")
            try:
                md = ocr_image_bytes(png_bytes, "image/png")
                page_items = parse_text_blocks(md, source_name=source_name)
                if page_items:
                    for it in page_items:
                        it.setdefault("content", "")
                        it["images"] = [url] + list(it.get("images") or [])
                    items.extend(page_items)
                else:
                    items.append({
                        "content": f'<p>OCR 文本（原页见下图，请审核校对）：</p>{markdown_tables_to_html(md)}',
                        "answer": "", "analysis": "", "options": {}, "question_type": "综合题",
                        "source_name": source_name, "source_type": "专题训练", "images": [url],
                    })
            except RuntimeError as exc:
                items.append({
                    "content": f'<p><strong>扫描页图像题（第 {idx+1} 页）：未配置 OCR，文字未转写，请人工补录或补答案。</strong></p><p><img src="{url}" alt="PDF扫描页 {idx+1}"></p>',
                    "answer": "", "analysis": "", "options": {}, "question_type": "综合题",
                    "source_name": source_name, "source_type": "专题训练", "images": [url], "image_note": str(exc),
                })
    doc.close()
    if not items:
        raise ValueError("PDF 中未解析到有效文字或题目，请确认文件不是加密文档，或配置 OCR 后重试。")
    return items


def _paragraph_html(p, doc_part) -> tuple[str, str]:
    import html as html_mod

    pieces = []
    for run in p.runs:
        txt = run.text
        esc = html_mod.escape(txt).replace("\n", "<br>")
        if run.bold:
            esc = f"<strong>{esc}</strong>"
        if run.font.subscript:
            esc = f"<sub>{esc}</sub>"
        elif run.font.superscript:
            esc = f"<sup>{esc}</sup>"
        pieces.append(esc)
    # 行内图片
    blips = p._p.xpath(".//a:blip")
    for blip in blips:
        rid = blip.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed")
        if not rid:
            continue
        try:
            part = doc_part.related_parts[rid]
            ext = Path(str(part.partname)).suffix or ".png"
            _, url, _ = save_bytes(part.blob, f"word_img{ext}", prefix="question-images")
            pieces.append(f'<img src="{url}" alt="Word图片">')
        except Exception:
            continue
    html = "".join(pieces).strip()
    plain = p.text.strip()
    return (f"<p>{html}</p>" if html else ""), plain


def parse_docx_bytes(data: bytes, source_name="Word导入") -> list[dict]:
    from docx import Document
    from docx.oxml.text.paragraph import CT_P
    from docx.oxml.table import CT_Tbl
    from docx.text.paragraph import Paragraph
    from docx.table import Table

    doc = Document(io.BytesIO(data))
    chunks = []  # (html, plain)
    for child in doc.element.body.iterchildren():
        if isinstance(child, CT_P):
            p = Paragraph(child, doc)
            h, pl = _paragraph_html(p, doc.part)
            if pl or "<img" in h:
                chunks.append((h, pl))
        elif isinstance(child, CT_Tbl):
            tbl = Table(child, doc)
            rows_html = []
            plain_rows = []
            for row in tbl.rows:
                cells = [c.text.strip().replace("\n", " ") for c in row.cells]
                plain_rows.append("  ".join(cells))
                rows_html.append("<tr>" + "".join(f"<td>{c}</td>" for c in cells) + "</tr>")
            if rows_html:
                chunks.append(("<table><tbody>" + "".join(rows_html) + "</tbody></table>", "\n".join(plain_rows)))

    # 按题号、答案、解析分组，尽量保留 HTML 上下标与图片
    groups = []
    cur = {"content": [], "answer": [], "analysis": [], "plain_content": []}
    mode = "content"
    start_re = re.compile(r"^\s*(?:第\s*\d+\s*题|\d{1,3}\s*[.、．)）])\s*(.+)")
    any_marker = False

    def flush():
        nonlocal cur
        body_plain = "\n".join(x for x in cur["plain_content"] if x).strip()
        body_html = "".join(cur["content"])
        ans_html = "".join(cur["answer"])
        ana_html = "".join(cur["analysis"])
        if len(body_plain) < 4 and not body_html and not ans_html:
            return
        opts = {}
        text_parsed = parse_text_blocks(body_plain, source_name)
        if text_parsed:
            opts = text_parsed[0].get("options") or {}
        # 去掉 content 中纯选项段，避免详情页选项重复
        content_chunks = [c for c in cur["content"] if not re.match(r"^\s*<p>\s*[A-F]\s*[.、．]\s*", c)]
        qtype = "单项选择题" if len(opts) >= 3 else ("填空题" if ("___" in body_plain or "（　　）" in body_plain) and len(body_plain) < 180 else "综合题")
        groups.append({
            "content": "".join(content_chunks) if content_chunks else text_to_html(body_plain),
            "options": opts,
            "answer": ans_html,
            "analysis": ana_html,
            "question_type": qtype,
            "source_name": source_name,
            "source_type": "专题训练",
            "images": [],
        })
        cur = {"content": [], "answer": [], "analysis": [], "plain_content": []}

    for h, pl in chunks:
        if start_re.match(pl) and not re.match(r"^\d+\.\d+", pl):
            if cur["content"] or cur["answer"]:
                flush()
            pl_clean = start_re.match(pl).group(1)
            h_clean = re.sub(r"^(<p>)?\s*(?:第\s*\d+\s*题|\d{1,3}\s*[.、．)）])\s*", "", h)
            cur["plain_content"].append(pl_clean)
            cur["content"].append(h_clean)
            mode = "content"
            any_marker = True
            continue
        if re.match(r"^\s*(【答案】|参考答案|答案\s*[：:])", pl):
            mode = "answer"
            clean_pl = re.sub(r"^\s*(【答案】|参考答案|答案)\s*[：:]?\s*", "", pl)
            if clean_pl:
                cur["answer"].append(text_to_html(clean_pl))
            any_marker = True
            continue
        if re.match(r"^\s*(【解析】|详细解析|解析\s*[：:])", pl):
            mode = "analysis"
            clean_pl = re.sub(r"^\s*(【解析】|详细解析|解析)\s*[：:]?\s*", "", pl)
            if clean_pl:
                cur["analysis"].append(text_to_html(clean_pl))
            any_marker = True
            continue
        if mode == "answer":
            cur["answer"].append(h)
        elif mode == "analysis":
            cur["analysis"].append(h)
        else:
            cur["content"].append(h)
            cur["plain_content"].append(pl)
    flush()

    if not groups:
        plain_all = "\n".join(pl for _, pl in chunks)
        groups = parse_text_blocks(plain_all, source_name)
    if not groups:
        raise ValueError("Word 文档中未解析到题目，请检查格式（建议每题以“1. ”编号，答案行以“答案：”开头）。")
    return groups


EXCEL_FIELD_ALIASES = {
    "content": ["题干", "题目", "题目内容", "题目正文", "content", "question"],
    "question_type": ["题型", "question_type", "类型"],
    "grade": ["年级", "grade"],
    "difficulty": ["难度", "difficulty"],
    "score": ["分值", "分数", "score"],
    "answer": ["答案", "参考答案", "correct_answer", "answer"],
    "analysis": ["解析", "详细解析", "analysis"],
    "A": ["A", "选项A", "opt_A"], "B": ["B", "选项B", "opt_B"],
    "C": ["C", "选项C", "opt_C"], "D": ["D", "选项D", "opt_D"],
    "E": ["E", "选项E", "opt_E"], "F": ["F", "选项F", "opt_F"],
    "knowledge": ["知识点", "知识点标签", "knowledge", "knowledge_points"],
    "year": ["年份", "year"], "region": ["地区", "region", "省份"],
    "source_type": ["来源类型", "试题来源", "source_type"],
    "source_name": ["来源", "来源名称", "source_name"],
    "source_url": ["来源链接", "source_url", "url"],
    "grade_label": ["适用年级"],
}


def _match_excel_field(header: str) -> str | None:
    h = str(header or "").strip()
    for field, names in EXCEL_FIELD_ALIASES.items():
        if field == "grade_label":
            continue
        if h.lower() == field.lower() or h in names:
            return "grade" if field == "grade_label" else field
    for field, names in EXCEL_FIELD_ALIASES.items():
        if field == "grade_label":
            continue
        if h and any(n and n in h for n in names if len(n) >= 2):
            return field
    return None


def parse_excel_bytes(data: bytes) -> list[dict]:
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    ws = wb.active
    rows = list(ws.iter_rows(values_only=True))
    wb.close()
    if len(rows) < 2:
        raise ValueError("Excel 文件至少需要表头和 1 行数据")
    header_map = {}
    for idx, h in enumerate(rows[0]):
        field = _match_excel_field(h)
        if field and field not in header_map.values():
            header_map[idx] = field
    if not any(v == "content" for v in header_map.values()):
        raise ValueError("Excel 表头中未找到“题干”或“content”列，可下载导入模板查看列名。")
    items = []
    for row in rows[1:]:
        d = {}
        options = {}
        kps = []
        for idx, field in header_map.items():
            val = row[idx] if idx < len(row) else None
            if val is None:
                continue
            val = str(val).strip()
            if field in ("A", "B", "C", "D", "E", "F"):
                if val:
                    options[field] = val
            elif field == "knowledge":
                kps = [x.strip() for x in re.split(r"[、,，;；\n]+", val) if x.strip()]
            else:
                d[field] = val
        if not d.get("content") and not options:
            continue
        d["options"] = options
        d["knowledge_names"] = kps
        d.setdefault("source_name", "Excel批量导入")
        d.setdefault("source_type", "自主原创题")
        items.append(d)
    if not items:
        raise ValueError("Excel 数据行中没有有效题干")
    return items


def parse_json_data(data, custom_mapping: dict | None = None) -> list[dict]:
    """支持数组、{questions:[...]} 以及自定义字段映射。custom_mapping 形如 {'stem':'content','ans':'answer'}。"""
    if isinstance(data, dict):
        if isinstance(data.get("questions"), list):
            raw_list = data["questions"]
        elif isinstance(data.get("data"), list):
            raw_list = data["data"]
        else:
            raw_list = [data]
    elif isinstance(data, list):
        raw_list = data
    else:
        raise ValueError("JSON 顶层应为数组或包含 questions 数组的对象")

    reverse_map = {}
    if custom_mapping:
        for target_key, source_keys in custom_mapping.items():
            keys = source_keys if isinstance(source_keys, list) else [source_keys]
            for k in keys:
                reverse_map[str(k)] = target_key

    standard_keys = {
        "content", "question_type", "grade", "difficulty", "score", "answer", "correct_answer",
        "analysis", "options", "knowledge_names", "knowledge_keywords", "knowledge_points",
        "year", "region", "source_type", "source_name", "source_url", "images",
    }
    out = []
    for obj in raw_list:
        if not isinstance(obj, dict):
            continue
        item = {}
        options = obj.get("options") or {}
        if not isinstance(options, (dict, list)):
            options = {}
        for k, v in obj.items():
            target = reverse_map.get(k) or (k if k in standard_keys else None)
            if target:
                if target == "correct_answer":
                    item["answer"] = v
                elif target in ("knowledge_points",):
                    item["knowledge_names"] = v if isinstance(v, list) else [x.strip() for x in re.split(r"[、,，;；]", str(v)) if x.strip()]
                elif target == "knowledge_keywords":
                    item["knowledge_keywords"] = v if isinstance(v, list) else [str(v)]
                else:
                    item[target] = v
        for letter in ("A", "B", "C", "D", "E", "F"):
            for candidate in (letter, f"opt_{letter}", f"option_{letter.lower()}", f"选项{letter}"):
                if candidate in obj and obj[candidate] not in (None, ""):
                    if isinstance(options, dict):
                        options = dict(options)
                    options[letter] = obj[candidate]
        item["options"] = options
        if item.get("content"):
            out.append(item)
    if not out:
        raise ValueError("JSON 中未解析到带 content 的题目对象（可在“自定义字段映射”中填写映射关系）")
    return out


def parse_file_bytes(filename: str, data: bytes, adapter_name="generic", adapter_config=None, json_mapping=None, source_url="") -> list[dict]:
    ext = Path(filename).suffix.lower()
    source_label = f"文件导入：{filename[:120]}"
    if ext in (".html", ".htm"):
        return parse_html_bytes(data, adapter_name=adapter_name, adapter_config=adapter_config, source_name=source_label, source_url=source_url)
    if ext == ".pdf":
        return parse_pdf_bytes(data, source_name=source_label)
    if ext in (".docx",):
        return parse_docx_bytes(data, source_name=source_label)
    if ext == ".doc":
        raise ValueError("旧版 .doc 二进制格式不支持直接解析，请在 Word/WPS 中另存为 .docx 后上传")
    if ext in (".xlsx", ".xlsm"):
        return parse_excel_bytes(data)
    if ext == ".json":
        try:
            payload = json.loads(data.decode("utf-8-sig"))
        except UnicodeDecodeError:
            payload = json.loads(data.decode("gb18030"))
        return parse_json_data(payload, json_mapping)
    if ext in (".txt", ".md", ".ocr"):
        text = data.decode("utf-8", errors="ignore") if b"\x00" not in data[:200] else data.decode("gb18030", errors="ignore")
        return parse_text_blocks(text, source_name=source_label)
    if ext in (".png", ".jpg", ".jpeg", ".webp", ".bmp"):
        _, url, _ = save_bytes(data, filename, prefix="ocr-source")
        try:
            md = ocr_image_bytes(data, "image/jpeg" if ext in (".jpg", ".jpeg") else f"image/{ext.lstrip('.')}")
            items = parse_text_blocks(md, source_name=f"OCR图片：{filename[:100]}")
            if items:
                for it in items:
                    # 保留原图到第一张题，方便人工核对
                    it["content"] = it["content"] + f'<p><img src="{url}" alt="OCR原图"></p>'
                    it["images"] = [url] + list(it.get("images") or [])
                    return [items[0]] if len(items) == 1 else _attach_original_image_only_first(items, url)
            return [{
                "content": markdown_tables_to_html(md) + f'<p><img src="{url}" alt="OCR原图"></p>',
                "options": {}, "answer": "", "analysis": "", "question_type": "综合题",
                "source_name": f"OCR图片：{filename[:100]}", "source_type": "专题训练", "images": [url],
            }]
        except RuntimeError:
            return [{
                "content": f'<p><strong>图片题目（未配置 OCR 或识别失败，请人工核对图片并补录题干/答案）</strong></p><p><img src="{url}" alt="题目图片"></p>',
                "options": {}, "answer": "", "analysis": "", "question_type": "综合题",
                "source_name": f"图片导入：{filename[:100]}", "source_type": "专题训练", "images": [url],
            }]
    raise ValueError(f"暂不支持的文件类型：{ext}")


def _attach_original_image_only_first(items: list[dict], url: str) -> list[dict]:
    for idx, it in enumerate(items):
        imgs = list(it.get("images") or [])
        if idx == 0:
            imgs.append(url)
        it["images"] = imgs
    return items


def make_excel_template_bytes() -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill

    wb = Workbook()
    ws = wb.active
    ws.title = "试题批量导入"
    headers = ["题干", "题型", "年级", "难度", "分值", "选项A", "选项B", "选项C", "选项D", "答案", "解析", "知识点", "年份", "地区", "来源类型", "来源"]
    ws.append(headers)
    ws.append([
        "向 50 mL 0.2 mol·L⁻¹ 的 NaOH 溶液中滴加酚酞，溶液呈什么颜色？",
        "填空题", "高一", "基础", 4, "", "", "", "", "红色（或粉红色）",
        "酚酞遇碱变红，NaOH 溶液呈碱性，因此溶液变红。", "电解质溶液", 2026, "浙江", "自主原创题", "学校教研组自编",
    ])
    ws.append([
        "常温下，下列物质属于强电解质的是（　　）", "单项选择题", "高一", "基础", 3,
        "CH₃COOH", "HCl", "NH₃·H₂O", "H₂O", "B",
        "HCl 为强酸，在水溶液中完全电离；A、C 为弱电解质，D 为极弱电解质。", "电解质溶液、离子反应", 2026, "浙江", "自主原创题", "学校教研组自编",
    ])
    fill = PatternFill("solid", fgColor="1D4ED8")
    for c in ws[1]:
        c.font = Font(color="FFFFFF", bold=True)
        c.fill = fill
    widths = [48, 14, 10, 10, 8, 16, 16, 16, 16, 20, 50, 26, 10, 10, 16, 22]
    for i, w in enumerate(widths, 1):
        ws.column_dimensions[chr(65 + i) if i <= 26 else "A"].width = w
    help_ws = wb.create_sheet("填写说明")
    help_ws.append(["字段", "说明"])
    notes = [
        ("题干", "必填，可写 Unicode 上下标（H₂SO₄、Fe³⁺）或 LaTeX $...$"),
        ("题型", "单项选择题/不定项选择题/填空题/实验题/推断题/工艺流程题/计算题/综合题"),
        ("年级", "高一/高二/高三"), ("难度", "基础/中等/较难/高考压轴"),
        ("知识点", "多个用顿号、逗号或分号分隔"), ("答案与解析", "分属不同列，入库时分别写入 answers 和 analyses 表"),
    ]
    for r in notes:
        help_ws.append(r)
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()
