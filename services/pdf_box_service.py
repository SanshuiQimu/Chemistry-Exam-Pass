"""PDF 自动框选题目 + 跨页链接拼接 + OCR 文字识别 + 仅保留必要附图的解析与入库服务。

核心原则：
1. 整题裁切图只在内存中渲染并交给 OCR，绝不写入磁盘或对象存储（识别后内存缓冲立即释放）。
2. 只保留内嵌的实验装置、结构模型、流程图、晶胞等「做题必要附图」，并将 <img> 写入题干或选项 HTML。
3. 答案来自答案 PDF 的识别结果或用户手动填写；识别不到答案一律留空（missing_answer），绝不编造。
4. 解析缺失时若已配置 AI_API_KEY 则自动 AI 补全解析（标记 is_ai_generated，不改写答案）；未配置则记入待补队列。
5. 加速：文字层 PDF 用精确 span 还原 Unicode 上下标（毫秒级）；扫描/图片区用本地 ONNX RapidOCR 多线程并发。
"""
from __future__ import annotations

import base64
import html
import io
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from flask import current_app
from PIL import Image, ImageChops

from extensions import db
from models.question import Question
from models.source import ImportTask, ImportTaskItem
from services.ai_analysis import ai_enabled, auto_fill_analysis_for_question
from services.question_service import upsert_question
from services.storage_service import save_bytes

_SUB_MAP = str.maketrans({
    "0": "₀", "1": "₁", "2": "₂", "3": "₃", "4": "₄", "5": "₅", "6": "₆", "7": "₇", "8": "₈", "9": "₉",
    "+": "₊", "-": "₋", "−": "₋", "=": "₌", "(": "₍", ")": "₎", "a": "ₐ", "e": "ₑ", "n": "ₙ", "x": "ₓ", "m": "ₘ", "i": "ᵢ",
})
_SUP_MAP = str.maketrans({
    "0": "⁰", "1": "¹", "2": "²", "3": "³", "4": "⁴", "5": "⁵", "6": "⁶", "7": "⁷", "8": "⁸", "9": "⁹",
    "+": "⁺", "-": "⁻", "−": "⁻", "=": "⁼", "(": "⁽", ")": "⁾", "n": "ⁿ",
})
_PUA_MAP = {
    "\uf028": "(", "\uf029": ")", "\uf05b": "[", "\uf05d": "]",
    "\uf0a3": "≤", "\uf0b3": "≥", "\uf02d": "−", "\uf02b": "+", "\uf03d": "=",
    "\uf0d7": "·", "\uf0b4": "×", "\uf0ba": "≡", "\uf0ad": "↑", "\uf0ae": "→", "\uf0af": "↓",
    "\uf0be": "—", "\uf083": "⇌", "\uf0eb": "⇌", "\uf067": "",
    "\uf0e9": "[", "\uf0e8": "→", "\uf0e0": "←",
}
_BIG_BRACKET_PUA = {"\uf0e9", "\uf0eb", "\uf0f9", "\uf0fb"}
_QNUM_RE = re.compile(r"^\s*(\d{1,2})\s*[\.．、]\s*(.*)$", re.S)
_OPT_RE = re.compile(r"^\s*([A-D])\s*[\.．、]\s*(.*)$", re.S)
_TAG_ANS_RE = re.compile(r"^【\s*(\d+)\s*题答案\s*】$")

_rapid_engine = None
_rapid_lock = threading.Lock()


def rapid_ocr_available() -> bool:
    try:
        import rapidocr_onnxruntime  # noqa: F401

        return True
    except ImportError:
        return False


def get_rapid_engine():
    global _rapid_engine
    if _rapid_engine is None:
        with _rapid_lock:
            if _rapid_engine is None:
                from rapidocr_onnxruntime import RapidOCR

                _rapid_engine = RapidOCR(intra_op_num_threads=1, inter_op_num_threads=1)
    return _rapid_engine


def _ocr_items_to_lines(res) -> list[dict]:
    """RapidOCR 返回的每个检测块直接作为一条行（不同栏选项天然是不同检测块），按从上到下、从左到右排序。"""
    items = []
    for entry in res or []:
        if not isinstance(entry, (list, tuple)) or len(entry) < 2:
            continue
        box = entry[0]
        txt = str(entry[1] or "").strip()
        if not txt:
            continue
        xs = [float(p[0]) for p in box]
        ys = [float(p[1]) for p in box]
        items.append({"x0": min(xs), "y0": min(ys), "x1": max(xs), "y1": max(ys), "text": txt})
    # 先按 y 中心聚类成行，行内按 x 排序
    items.sort(key=lambda d: (d["y0"] + d["y1"], d["x0"]))
    rows = []
    for it in items:
        cy = (it["y0"] + it["y1"]) / 2.0
        h = max(8.0, it["y1"] - it["y0"])
        placed = False
        for row in rows:
            rcy = sum((r["y0"] + r["y1"]) / 2.0 for r in row) / len(row)
            if abs(cy - rcy) < h * 0.45:
                row.append(it)
                placed = True
                break
        if not placed:
            rows.append([it])
    rows.sort(key=lambda r: min(x["y0"] for x in r))
    out = []
    for row in rows:
        row.sort(key=lambda x: x["x0"])
        for it in row:
            out.append({"text": it["text"], "x0": it["x0"], "y0": it["y0"], "y1": it["y1"], "bbox": [it["x0"], it["y0"], it["x1"], it["y1"]]})
    return out


def ocr_pngs_parallel(png_list: list[bytes], max_workers: int = 8, dpi: float = 200.0) -> list[list[dict]]:
    """内存 PNG 并发本地 OCR，返回每框的行列表（行坐标已换算回 PDF pt 尺度，含相对偏移）。"""
    if not png_list:
        return []
    if not rapid_ocr_available():
        raise RuntimeError("本地高速 OCR 组件未安装：请运行 pip install rapidocr-onnxruntime -i https://mirrors.huaweicloud.com/repository/pypi/simple/ 后重启服务。")
    engine = get_rapid_engine()
    engine(png_list[0])  # 预热模型

    def _one(b):
        res, _ = engine(b)
        # 像素坐标换算为 PDF pt（相对框左上角）
        sx = 72.0 / dpi
        lines = _ocr_items_to_lines(res)
        for l in lines:
            l["x0"] *= sx
            l["y0"] *= sx
            l["y1"] *= sx
        return lines

    if len(png_list) == 1:
        return [_one(png_list[0])]
    workers = max(1, min(int(max_workers), (os.cpu_count() or 4), len(png_list)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(_one, png_list))


def _clean_span_text(txt: str) -> str:
    t = txt or ""
    for k, v in _PUA_MAP.items():
        t = t.replace(k, v)
    return re.sub(r"[\ue000-\uf8ff]", "", t)


def _sub_or_sup(txt: str, is_sup: bool) -> str:
    t = txt.strip()
    return t.translate(_SUP_MAP if is_sup else _SUB_MAP) if t else ""


_SECTION_HDR_RE = __import__("re").compile(r"^\s*(?:非选择题部分|选择题部分|[一二三四五六七八九十]+、\S)")


def is_section_header(text: str) -> bool:
    return bool(_SECTION_HDR_RE.match(text or ""))


def _extract_page_chars(page, rect) -> list[dict]:
    d = page.get_text("rawdict", clip=rect) or {}
    chars = []
    for blk in d.get("blocks", []):
        if blk.get("type") != 0:
            continue
        for ln in blk.get("lines", []):
            for s in ln.get("spans", []):
                size = float(s.get("size") or 10)
                flags = int(s.get("flags") or 0)
                for ch in s.get("chars", []):
                    raw_c = ch.get("c") or ""
                    if not raw_c or not raw_c.strip():
                        continue
                    bb = ch["bbox"]
                    cx = (bb[0] + bb[2]) / 2.0
                    cy = (bb[1] + bb[3]) / 2.0
                    if not (rect[0] - 1 <= cx <= rect[2] + 1 and rect[1] - 1 <= cy <= rect[3] + 1):
                        continue
                    if raw_c in _BIG_BRACKET_PUA and (bb[3] - bb[1]) > 22:
                        continue  # 忽略 MathType 大型括号的半边构件，避免重复括号
                    c = _clean_span_text(raw_c)
                    if not c:
                        continue
                    oy = float((ch.get("origin") or (bb[0], bb[1]))[1])
                    sup_flag = bool(flags & 1)
                    small = size < 8.2 or sup_flag
                    chars.append({
                        "c": c, "x0": float(bb[0]), "x1": float(bb[2]), "y0": float(bb[1]), "y1": float(bb[3]),
                        "oy": oy, "size": size, "sup_flag": sup_flag, "small": small,
                    })
    return chars


def _page_figures(page, min_w=20.0, min_h=16.0) -> list[dict]:
    figs = []
    seen = set()
    for info in page.get_image_info(xrefs=True) or []:
        bb = [float(v) for v in info.get("bbox", (0, 0, 0, 0))]
        w, h = bb[2] - bb[0], bb[3] - bb[1]
        if w < min_w or h < min_h or w * h < 380:
            continue
        if w * h > page.rect.width * page.rect.height * 0.75:
            continue
        key = tuple(round(v, 1) for v in bb)
        if key in seen:
            continue
        seen.add(key)
        figs.append({"bbox": bb, "w": w, "h": h})
    for fb_render, fb_bounds in _page_flowcharts(page):
        fx0, fy0, fx1, fy1 = fb_render
        fw, fh = fx1 - fx0, fy1 - fy0
        if any(abs(f["bbox"][1] - fy0) < 15 and abs(f["bbox"][0] - fx0) < 25 for f in figs):
            continue
        key = tuple(round(v, 1) for v in fb_render)
        if key not in seen:
            seen.add(key)
            figs.append({"bbox": list(fb_render), "w": fw, "h": fh, "is_flowchart": True, "box_bounds": fb_bounds})
    figs.sort(key=lambda f: (f["bbox"][1], f["bbox"][0]))
    return figs


def _page_flowcharts(page) -> list[tuple]:
    """由水平/垂直细线描边配对出矩形节点框，识别 >=3 个横向等高度节点组成的流程图区域。"""
    h_segs, v_segs = [], []
    try:
        for d in page.get_drawings() or []:
            r = d.get("rect")
            if r is None:
                continue
            if r.height < 1.5 and 20 <= r.width <= 145:
                h_segs.append((float(r.x0), float(r.x1), float((r.y0 + r.y1) / 2.0)))
            elif r.width < 1.5 and 9 <= r.height <= 26:
                v_segs.append((float((r.x0 + r.x1) / 2.0), float(r.y0), float(r.y1)))
    except Exception:
        return []
    rects = []
    for i in range(len(h_segs)):
        for j in range(i + 1, len(h_segs)):
            a, b = h_segs[i], h_segs[j]
            top, bot = (a, b) if a[2] <= b[2] else (b, a)
            hh = bot[2] - top[2]
            if not (9 <= hh <= 26):
                continue
            if abs(top[0] - bot[0]) < 3.0 and abs(top[1] - bot[1]) < 3.0:
                x0, x1 = (top[0] + bot[0]) / 2, (top[1] + bot[1]) / 2
                # 左右两侧需有竖线支撑
                left_ok = any(abs(v[0] - x0) < 3 and v[1] <= top[2] + 2 and v[2] >= bot[2] - 2 for v in v_segs)
                right_ok = any(abs(v[0] - x1) < 3 and v[1] <= top[2] + 2 and v[2] >= bot[2] - 2 for v in v_segs)
                if left_ok and right_ok:
                    rects.append((round(x0, 1), round(top[2], 1), round(x1, 1), round(bot[2], 1)))
    # 去重
    uniq = []
    for r in rects:
        if r not in uniq:
            uniq.append(r)
    uniq.sort(key=lambda b: (b[1], b[0]))
    bands = []
    for b in uniq:
        placed = False
        for band in bands:
            if abs(b[1] - band["y0"]) <= 4.0:
                band["bs"].append(b)
                band["y0"] = sum(x[1] for x in band["bs"]) / len(band["bs"])
                placed = True
                break
        if not placed:
            bands.append({"y0": b[1], "bs": [b]})
    out = []
    for band in bands:
        if len(band["bs"]) < 3:
            continue
        bs = sorted(band["bs"], key=lambda b: b[0])
        clusters = [[bs[0]]]
        for b in bs[1:]:
            if b[0] - clusters[-1][-1][2] <= 150:
                clusters[-1].append(b)
            else:
                clusters.append([b])
        for cl in clusters:
            if len(cl) < 3:
                continue
            x0 = min(c[0] for c in cl) - 4
            x1 = max(c[2] for c in cl) + 4
            y0 = min(c[1] for c in cl) - 26
            y1 = max(c[3] for c in cl) + 4
            bbounds = (min(c[0] for c in cl), min(c[1] for c in cl), max(c[2] for c in cl), max(c[3] for c in cl))
            out.append(((x0, max(0.0, y0), x1, y1), bbounds))
    return out


def _page_tables(page) -> list[dict]:
    out = []
    try:
        tabs = page.find_tables()
        for t in tabs.tables or []:
            bb = [float(v) for v in t.bbox]
            rows = []
            for row in t.rows:
                cells = []
                for cb in row.cells:
                    cells.append([float(v) for v in cb] if cb else None)
                rows.append(cells)
            out.append({"bbox": bb, "nrows": t.row_count, "ncols": t.col_count, "row_cells": rows})
    except Exception:
        pass
    return out


def _in_large_figure(cx: float, cy: float, figs: list[dict]) -> bool:
    for f in figs:
        if f["w"] < 45 or f["h"] < 26:
            continue
        b = f["bbox"]
        if b[0] - 2 <= cx <= b[2] + 2 and b[1] - 2 <= cy <= b[3] + 2:
            return True
    return False


def _inside_any_bbox(cx, cy, bboxes) -> bool:
    for b in bboxes:
        if b[0] - 1 <= cx <= b[2] + 1 and b[1] - 1 <= cy <= b[3] + 1:
            return True
    return False


def _extract_raw_lines(page, rect, figs=None, seg_gap_pt: float = 18.0, exclude_table_boxes=None) -> list[dict]:
    """基于字符级坐标还原行：上下标按精确字符位置插入，多栏选项按大间距切分。"""
    if figs is None:
        figs = _page_figures(page)
    exclude_table_boxes = exclude_table_boxes or []
    chars = _extract_page_chars(page, rect)
    big_figs = [f for f in figs if not f.get("is_flowchart") and f["w"] >= 40 and f["h"] >= 22]
    if big_figs:
        chars = [c for c in chars if not _in_large_figure((c["x0"] + c["x1"]) / 2.0, (c["y0"] + c["y1"]) / 2.0, big_figs)]
    flow_figs = [f for f in figs if f.get("is_flowchart") and f.get("box_bounds")]
    if flow_figs:
        kept_chars = []
        for c in chars:
            cx = (c["x0"] + c["x1"]) / 2.0
            in_flow = False
            for ff in flow_figs:
                bx0, by0, bx1, by1 = ff["box_bounds"]
                if (by0 - 8.0) <= c["y0"] and c["y1"] <= (by1 + 4.0) and (bx0 - 1.0) <= cx <= (bx1 + 1.0):
                    in_flow = True
                    break
            if not in_flow:
                kept_chars.append(c)
        chars = kept_chars
    normals = [c for c in chars if not c["small"]]
    smalls = [c for c in chars if c["small"]]
    if not normals and smalls:
        normals, smalls = smalls, []

    normals.sort(key=lambda c: (c["oy"], c["x0"]))
    rows = []
    for c in normals:
        placed = False
        for row in rows:
            if abs(c["oy"] - row["oy"]) <= 3.8:
                row["cs"].append(c)
                row["oy"] = sum(x["oy"] for x in row["cs"]) / len(row["cs"])
                placed = True
                break
        if not placed:
            rows.append({"oy": c["oy"], "cs": [c]})

    for sp in smalls:
        best, best_d = None, 999.0
        for row in rows:
            dy = sp["oy"] - row["oy"]
            if -11.0 <= dy <= 7.0:
                min_dx = min(max(0.0, r["x0"] - sp["x1"], sp["x0"] - r["x1"]) for r in row["cs"])
                if min_dx < 20.0 and abs(dy) < best_d:
                    best_d = abs(dy)
                    best = row
        if best is not None:
            sp["is_sup"] = bool(sp["sup_flag"] or (sp["oy"] - best["oy"]) < -1.5)
            best["cs"].append(sp)
        else:
            rows.append({"oy": sp["oy"], "cs": [dict(sp, is_sup=False)]})

    final_lines = []
    for row in rows:
        ss = sorted(row["cs"], key=lambda c: (c["x0"], 1 if c.get("is_sup") else 0, c["y0"]))
        x0, x1 = min(c["x0"] for c in ss), max(c["x1"] for c in ss)
        y0, y1 = min(c["y0"] for c in ss), max(c["y1"] for c in ss)
        cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
        if _inside_any_bbox(cx, cy, exclude_table_boxes):
            continue

        segs, cur, prev = [], [], None
        for c in ss:
            gap = (c["x0"] - prev["x1"]) if prev is not None else 0.0
            if prev is not None and gap > seg_gap_pt:
                if cur:
                    segs.append(cur)
                cur = []
            cur.append(c)
            prev = c
        if cur:
            segs.append(cur)

        for seg in segs:
            parts, prev_end = [], None
            for c in seg:
                txt = c["c"] if not c.get("small") else _sub_or_sup(c["c"], c.get("is_sup", False))
                if not txt:
                    continue
                gap = 0.0 if prev_end is None else (c["x0"] - prev_end)
                # 正常字符之间间距超过阈值补空格；上下标紧贴前一个字符
                space_th = 2.3 if c["size"] < 9.5 else 2.8
                if prev_end is not None and gap > space_th and parts and not parts[-1].endswith(" ") and not c.get("small"):
                    parts.append(" ")
                parts.append(txt)
                prev_end = max(prev_end or 0.0, c["x1"])
            txt = "".join(parts).strip()
            if not txt or re.fullmatch(r"[．.。…·\s]+", txt):
                continue
            sx0 = min(c["x0"] for c in seg)
            sx1 = max(c["x1"] for c in seg)
            sy0 = min(c["y0"] for c in seg)
            sy1 = max(c["y1"] for c in seg)
            final_lines.append({"text": txt, "x0": sx0, "y0": sy0, "y1": sy1, "x1": sx1})

    final_lines.sort(key=lambda l: (round(l["y0"] / 5.0), l["x0"]))
    return final_lines


def extract_lines_from_page(page, rect, figs=None, seg_gap_pt: float = 18.0, exclude_tables=True) -> list[dict]:
    tb_boxes = [t["bbox"] for t in _page_tables(page)] if exclude_tables else []
    return _extract_raw_lines(page, rect, figs=figs, seg_gap_pt=seg_gap_pt, exclude_table_boxes=tb_boxes)


def extract_tables_html_and_cells(page, bbox) -> list[dict]:
    """提取框内表格为 HTML 与按行清洗后的单元格文字列表。"""
    res = []
    r = _fitz_rect(page, bbox)
    figs = _page_figures(page)
    for t in _page_tables(page):
        tb = t["bbox"]
        cx, cy = (tb[0] + tb[2]) / 2.0, (tb[1] + tb[3]) / 2.0
        if not (r.x0 - 8 <= cx <= r.x1 + 8 and r.y0 - 6 <= cy <= r.y1 + 6):
            continue
        cells_rows = []
        html_rows = []
        for ri, row_cells in enumerate(t["row_cells"]):
            row_texts = []
            tds = []
            for cb in row_cells:
                if cb is None:
                    row_texts.append("")
                    tds.append("<td></td>")
                    continue
                c_lines = _extract_raw_lines(page, cb, figs=figs, seg_gap_pt=30.0, exclude_table_boxes=[])
                # 保持自然阅读顺序（按 y 后 x）
                c_lines = sorted(c_lines, key=lambda l: (round(l["y0"] / 4.0), l["x0"]))
                txt = " ".join(l["text"] for l in c_lines if l["text"]).strip()
                txt = re.sub(r"\s+", " ", txt)
                row_texts.append(txt)
                tag = "th" if ri == 0 else "td"
                tds.append(f"<{tag}>{html.escape(txt)}</{tag}>")
            cells_rows.append(row_texts)
            html_rows.append("<tr>" + "".join(tds) + "</tr>")
        res.append({"html": "<table><tbody>" + "".join(html_rows) + "</tbody></table>", "rows": cells_rows})
    return res


def _fitz_rect(page, bbox):
    import fitz

    r = fitz.Rect(float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3])) & page.rect
    if r.is_empty or r.width < 5 or r.height < 5:
        raise ValueError("框选区域过小或超出页面范围，请调整框的位置与大小")
    return r


def _render_box_png(page, bbox, dpi=200.0) -> bytes:
    """内存中渲染选框 PNG（绝不写盘，仅供 OCR）。"""
    r = _fitz_rect(page, bbox)
    return page.get_pixmap(clip=r, dpi=int(round(float(dpi))), alpha=False).tobytes("png")


def _extract_fig_png(page, bbox, max_px_w=1000) -> tuple[bytes, int, int]:
    """提取题目必要附图本身，裁白边并压缩，返回 PNG 字节与像素宽高。"""
    r = _fitz_rect(page, bbox)
    pix = page.get_pixmap(clip=r, dpi=200, alpha=False)
    im = Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGB")
    bg = Image.new("RGB", im.size, (255, 255, 255))
    diff = ImageChops.difference(im, bg)
    bb = diff.point(lambda p: 255 if p > 22 else 0).getbbox()
    if bb:
        pad = 4
        l, t = max(0, bb[0] - pad), max(0, bb[1] - pad)
        rr, bb2 = min(im.size[0], bb[2] + pad), min(im.size[1], bb[3] + pad)
        if (rr - l) > 8 and (bb2 - t) > 8:
            im = im.crop((l, t, rr, bb2))
    if im.size[0] > max_px_w:
        ratio = max_px_w / im.size[0]
        im = im.resize((max_px_w, max(1, int(im.size[1] * ratio))), Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, format="PNG", optimize=True)
    return buf.getvalue(), im.size[0], im.size[1]


def _repeated_header_footer_texts(doc) -> set[str]:
    freq = {}
    n = len(doc)
    if n < 3:
        return set()
    for page in doc:
        seen = set()
        for line in extract_lines_from_page(page, (30, 0, page.rect.width - 20, page.rect.height)):
            t = re.sub(r"\d+", "", line["text"]).strip()
            if 3 <= len(t) <= 40 and (line["y0"] < 55 or line["y1"] > page.rect.height - 50):
                seen.add(t)
        for t in seen:
            freq[t] = freq.get(t, 0) + 1
    return {t for t, c in freq.items() if c >= max(2, int(n * 0.4))}


def analyze_pdf(data: bytes, preview_dpi=96) -> dict:
    """自动框选 PDF 题目，生成页面预览（data URL JPEG）与框列表；跨页残留内容自动生成 linked_prev=True 的框。"""
    import fitz

    doc = fitz.open(stream=data, filetype="pdf")
    if len(doc) == 0:
        raise ValueError("PDF 文件为空")
    if len(doc) > 120:
        raise ValueError("单份 PDF 页数超过 120 页上限，请拆分后分批导入")

    repeated = _repeated_header_footer_texts(doc)
    pages_info, page_lines, page_figs, page_sec_ys = [], [], [], []
    for i, page in enumerate(doc):
        rect_full = (30, 34, page.rect.width - 25, page.rect.height - 38)
        figs = _page_figures(page)
        lines = [l for l in extract_lines_from_page(page, rect_full, figs) if re.sub(r"\d+", "", l["text"]).strip() not in repeated]
        lines = [l for l in lines if not (re.fullmatch(r"[-–—\s]*\d{1,3}[-–—\s]*", l["text"]) and l["y0"] > page.rect.height - 55)]
        sec_ys_page = [l["y0"] for l in lines if is_section_header(l["text"]) and 38 < l["y0"] < page.rect.height - 50]
        sec_y = min(sec_ys_page) if sec_ys_page else None
        lines = [l for l in lines if not is_section_header(l["text"])]
        page_lines.append(lines)
        page_sec_ys.append(sec_y)
        page_figs.append(figs)
        pix = page.get_pixmap(dpi=preview_dpi, alpha=False)
        im = Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGB")
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=70)
        pages_info.append({
            "page_index": i, "width": page.rect.width, "height": page.rect.height,
            "img_data_url": "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii"),
            "image_count": len(figs),
        })

    anchors = []
    expected = 1
    for pno, lines in enumerate(page_lines):
        for l in lines:
            m = _QNUM_RE.match(l["text"])
            if not m:
                continue
            num = int(m.group(1))
            rest = m.group(2) or ""
            if l["x0"] > pages_info[pno]["width"] * 0.33:
                continue
            if rest and re.fullmatch(r"[\d\.\s]+", rest):
                continue
            if num == expected:
                anchors.append((pno, num, l))
                expected += 1
            elif not anchors and expected < num <= expected + 1:
                anchors.append((pno, num, l))
                expected = num + 1

    boxes = []
    prev_num = 0
    for pno, page in enumerate(doc):
        pw, ph = page.rect.width, page.rect.height
        p_anchors = [(num, l) for (pn, num, l) in anchors if pn == pno]
        figs, lines = page_figs[pno], page_lines[pno]
        left_x = max(30.0, min([l["x0"] for _, l in p_anchors] + [54.0]) - 5.0)
        xs1 = [l["x1"] for l in lines if l["x0"] < pw * 0.5] + [f["bbox"][2] for f in figs if f["bbox"][0] < pw * 0.5]
        right_x = min(pw - 28.0, max(xs1 + [pw - 50.0]) + 14.0)

        sec_y_page = page_sec_ys[pno]
        first_y = min([l["y0"] for _, l in p_anchors] + [ph - 38])
        top_candidates = [l["y0"] for l in lines if l["y1"] <= first_y - 2]
        fig_top = [f["bbox"][1] for f in figs if f["bbox"][1] + 6 < first_y]
        top_y_cands = [y for y in top_candidates + fig_top if y >= 36]
        if pno > 0 and prev_num and top_y_cands:
            top_y = max(30.0, min(top_y_cands) - 4.0)
            bottom_before = first_y - 3.5
            if sec_y_page is not None and sec_y_page < bottom_before:
                bottom_before = sec_y_page - 3.5
            if bottom_before - top_y > 14:
                boxes.append({
                    "id": f"b{len(boxes) + 1}", "number": prev_num, "page_index": pno,
                    "bbox": [round(left_x, 1), round(top_y, 1), round(right_x, 1), round(bottom_before, 1)],
                    "linked_prev": True, "qtype": "auto",
                })

        for idx, (num, l) in enumerate(p_anchors):
            y0 = max(30.0, l["y0"] - 3.5)
            if idx + 1 < len(p_anchors):
                y1 = p_anchors[idx + 1][1]["y0"] - 4.0
            else:
                below_ys = [l2["y1"] for l2 in lines if l2["y1"] > y0 + 8]
                below_ys += [f["bbox"][3] for f in figs if f["bbox"][3] > y0 + 10 and f["bbox"][1] < ph - 45]
                y1 = min(ph - 36.0, (max(below_ys) if below_ys else (y0 + 40)) + 8.0)
                if sec_y_page is not None and sec_y_page > y0 + 5 and y1 > sec_y_page - 3:
                    y1 = max(y0 + 14.0, sec_y_page - 3.0)
            if y1 - y0 < 14:
                y1 = min(ph - 34.0, y0 + 24)
            boxes.append({
                "id": f"b{len(boxes) + 1}", "number": num, "page_index": pno,
                "bbox": [round(left_x, 1), round(y0, 1), round(right_x, 1), round(y1, 1)],
                "linked_prev": False, "qtype": "auto",
            })
            prev_num = num

    return {
        "page_count": len(doc), "pages": pages_info, "boxes": boxes,
        "anchors_count": len(anchors), "ocr_rapid": rapid_ocr_available(),
    }


# ---------------- 答案 PDF 解析 ----------------

def _format_answer_lines(lines: list[str]) -> str:
    clean = []
    for ln in lines:
        t = (ln or "").strip().replace("【答案】", "").strip()
        t = re.sub(r"\s+", " ", t)
        if t:
            clean.append(t)
    if not clean:
        return ""
    text = "\n".join(clean)
    text = re.sub(r"\s*([①②③④⑤⑥])\s*[\.、]\s*", lambda m: ("\n" if m.start() > 0 else "") + m.group(1) + ". ", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip("\n ")


def extract_answer_map(answer_bytes: bytes, ocr_mode: str = "auto") -> dict[int, str]:
    """解析答案 PDF 为 {题号: 纯文字答案}，不保存任何答案裁切图片。"""
    import fitz

    doc = fitz.open(stream=answer_bytes, filetype="pdf")
    repeated = _repeated_header_footer_texts(doc)
    all_lines = []
    for page in doc:
        rect_full = (30, 30, page.rect.width - 25, page.rect.height - 36)
        figs = _page_figures(page)
        lines = [l for l in extract_lines_from_page(page, rect_full, figs) if re.sub(r"\d+", "", l["text"]).strip() not in repeated]
        all_lines.extend(lines)

    blocks: dict[int, list[str]] = {}
    cur_num = None
    use_tags = sum(1 for l in all_lines if _TAG_ANS_RE.match(l["text"].strip())) >= 2
    plain_hdr_pat = re.compile(r"^\s*(\d{1,2})\s*[\.．、]\s*([A-D]{1,4})\s*$")

    if use_tags:
        in_analysis = False
        for l in all_lines:
            t = l["text"].strip()
            if is_section_header(t) or t.startswith(("【思路", "【点评", "【点睛")):
                if t.startswith(("【思路", "【点评", "【点睛")):
                    in_analysis = True
                continue
            m = _TAG_ANS_RE.match(t)
            if m:
                cur_num = int(m.group(1))
                blocks.setdefault(cur_num, [])
                in_analysis = False
                continue
            if t.startswith(("【解析】", "【详解】")):
                in_analysis = True
                continue
            if t.startswith("【答案】"):
                in_analysis = False
            if cur_num is not None and not in_analysis:
                blocks[cur_num].append(t)
    else:
        joined = "\n".join(l["text"] for l in all_lines)
        quick = re.findall(r"(\d{1,2})\s*[-~—]\s*(\d{1,2})\s+([A-D\s]{2,30})", joined)
        if quick:
            for s_s, e_s, letters in quick:
                letters = re.sub(r"[^A-D]", "", letters)
                a, b = int(s_s), int(e_s)
                for idx, n in enumerate(range(a, b + 1)):
                    if idx < len(letters):
                        blocks[n] = [letters[idx]]
        for l in all_lines:
            m = plain_hdr_pat.match(l["text"].strip())
            if m:
                blocks[int(m.group(1))] = [m.group(2)]

    result = {num: _format_answer_lines(lns) for num, lns in blocks.items() if _format_answer_lines(lns)}

    # 对答案中的纯图片小问（如有机结构式方程式图）用内存 OCR 转文字（仅文字入库，不留图片）
    if rapid_ocr_available():
        tag_search = re.compile(r"【\s*(\d+)\s*题答案\s*】")
        for pno, page in enumerate(doc):
            marks = []
            for inst in page.search_for("题答案"):
                txt = page.get_textbox(fitz_rect_raw(page, inst.x0 - 20, inst.y0 - 5, inst.x1 + 5, inst.y1 + 5))
                m = tag_search.search(txt)
                if m:
                    marks.append((int(m.group(1)), inst.y0 - 4))
            marks.sort(key=lambda x: x[1])
            for i, (num, y0) in enumerate(marks):
                end_y = marks[i + 1][1] if i + 1 < len(marks) else page.rect.height - 36
                figs = [f for f in _page_figures(page, min_w=20, min_h=14) if y0 < (f["bbox"][1] + f["bbox"][3]) / 2 < end_y]
                if not figs or len(result.get(num, "")) >= 25:
                    continue
                pngs = []
                valid_boxes = []
                for f in figs:
                    try:
                        pngs.append(_render_box_png(page, f["bbox"], dpi=220.0))
                        valid_boxes.append(f["bbox"])
                    except Exception:
                        continue
                if not pngs:
                    continue
                try:
                    ocr_res = ocr_pngs_parallel(pngs, max_workers=4, dpi=220.0)
                except Exception:
                    continue
                cur = result.get(num, "")
                for rlines in ocr_res:
                    frag = " ".join(l["text"] for l in rlines).strip()
                    if len(frag) >= 2 and frag not in cur:
                        cur = (cur + ("\n" if cur else "") + frag).strip()
                if cur:
                    result[num] = cur
    return result


def fitz_rect_raw(page, x0, y0, x1, y1):
    import fitz

    return fitz.Rect(max(0, x0), max(0, y0), min(page.rect.width, x1), min(page.rect.height, y1))


# ---------------- 选项切分 ----------------

def _split_inline_options(line: str) -> list[str]:
    text = line.strip()
    if not text:
        return []
    matches = [(m.start(1), m.group(1)) for m in re.finditer(r"(?:^|(?<=\s))([A-D])\s*[\.．、]\s*", text)]
    if len(matches) < 2:
        return [text]
    chosen = []
    want = "A"
    for pos, lab in matches:
        if lab == want:
            chosen.append((pos, lab))
            want = chr(ord(want) + 1)
    if len(chosen) < 2:
        best_run, cur_run, prev_ord = [], [], None
        for pos, lab in matches:
            if prev_ord is None or ord(lab) == prev_ord + 1:
                cur_run.append((pos, lab))
            else:
                if len(cur_run) > len(best_run):
                    best_run = cur_run
                cur_run = [(pos, lab)]
            prev_ord = ord(lab)
        if len(cur_run) > len(best_run):
            best_run = cur_run
        chosen = best_run if len(best_run) >= 2 else []
    if len(chosen) < 2:
        return [text]
    parts = []
    head = text[:chosen[0][0]].strip()
    if head:
        parts.append(head)
    for idx, (pos, _) in enumerate(chosen):
        end = chosen[idx + 1][0] if idx + 1 < len(chosen) else len(text)
        parts.append(text[pos:end].strip())
    return [p for p in parts if p]


def parse_box_texts(lines: list[dict], forced_qtype: str = "auto", strip_leading_num: bool = True) -> dict:
    texts = []
    for l in lines:
        t = l["text"].strip() if isinstance(l, dict) else str(l).strip()
        if t:
            texts.append(t)
    if strip_leading_num and texts:
        texts[0] = _QNUM_RE.sub(r"\2", texts[0], count=1).strip()

    expanded = []
    for t in texts:
        expanded.extend(_split_inline_options(t))

    first_a = None
    for idx, t in enumerate(expanded):
        m = _OPT_RE.match(t)
        if m and m.group(1) == "A":
            first_a = idx
            break

    has_subq_before_a = False
    if first_a is not None:
        before_join = " ".join(expanded[:first_a])
        has_subq_before_a = bool(re.search(r"[（(]\s*1\s*[）)]", before_join))

    opt_labels = [m.group(1) for t in expanded for m in [_OPT_RE.match(t)] if m]
    if forced_qtype in ("choice", "单项选择题", "不定项选择题"):
        is_choice = True
    elif forced_qtype == "nonchoice":
        is_choice = False
    else:
        is_choice = bool(first_a is not None and not has_subq_before_a and ("B" in opt_labels or len(opt_labels) >= 2))

    stem_lines, options = [], {}
    if is_choice:
        cur_label = None
        for i, t in enumerate(expanded):
            m = _OPT_RE.match(t)
            if m:
                cur_label = m.group(1)
                val = m.group(2).strip()
                options[cur_label] = (options.get(cur_label, "") + " " + val).strip() if options.get(cur_label) else val
            elif first_a is not None and i < first_a:
                stem_lines.append(t)
            else:
                if cur_label:
                    options[cur_label] = (options[cur_label] + " " + t).strip()
                else:
                    stem_lines.append(t)
        missing = [c for c in "ABCD" if not options.get(c)]
    else:
        stem_lines = expanded
        options, missing = {}, []

    stem_text = "\n".join(x for x in stem_lines if x).strip()
    return {
        "stem": stem_text, "options": options, "is_choice": is_choice, "missing_options": missing,
        "sub_count": len(re.findall(r"[（(]\s*\d+\s*[）)]", stem_text)), "raw_text": "\n".join(texts),
    }


def _clean_math_spacing(text: str) -> str:
    t = text or ""
    t = re.sub(r"[．.]{2,}(?=[^\d]|$)", "", t)
    t = re.sub(r"([⁻⁺])([₀₁₂₃₄₅₆₇₈₉]+)", r"\2\1", t)
    if "pH" in t:
        t = t.replace("pH⁼", "pH=").replace("⁼", "=").replace("⁶", "6").replace("⁵", "5").replace("⁰", "0")
    t = re.sub(r"[ \t]{2,}", " ", t)
    return t.strip()


def _infer_question_type(stem_text: str, is_choice: bool, fallback: str = "") -> str:
    if is_choice:
        return "单项选择题"
    if fallback and fallback not in ("auto", "nonchoice"):
        return fallback
    t = stem_text
    if any(k in t for k in ("同分异构", "结构简式", "羟基", "醛基", "有机物")) and ("合成" in t or "命名" in t):
        return "推断题"
    if any(k in t for k in ("滴定", "仪器", "实验装置", "实验操作", "检验") ):
        return "实验题"
    if any(k in t for k in ("流程", "浸出", "焙烧", "滤渣", "工艺")):
        return "工艺流程题"
    if any(k in t for k in ("平衡常数", "Kp", "转化率", "焓变", "ΔH")):
        return "计算题"
    return "填空题"


# ---------------- 完整导入流程 ----------------

def extract_group_data(exam_bytes: bytes, answer_bytes: bytes | None, boxes: list[dict], options: dict | None = None) -> tuple[list[dict], dict]:
    """纯内存解析所有框（含跨页拼接、OCR、选项切分、表格、答案匹配、必要附图提取），不写库不存文件。

    返回 (groups_data, meta)。每个 group 含 stem/options/figures 等；figures 仅含必要附图 PNG 字节。
    """
    import fitz

    t_start = time.time()
    options = options or {}
    if not exam_bytes:
        raise ValueError("未收到试卷 PDF 文件")
    if not boxes:
        raise ValueError("当前没有任何有效题框，请先框选题目")

    doc = fitz.open(stream=exam_bytes, filetype="pdf")
    page_count = len(doc)

    clean_boxes = []
    for i, b in enumerate(boxes):
        pi = int(b.get("page_index", 0))
        if pi < 0 or pi >= page_count:
            raise ValueError(f"第 {i + 1} 个框页码 {pi + 1} 超出 PDF 总页数 {page_count}")
        bb = [float(v) for v in (b.get("bbox") or [])]
        if len(bb) != 4:
            raise ValueError(f"第 {i + 1} 个框坐标格式错误")
        r = _fitz_rect(doc[pi], bb)
        clean_boxes.append({
            "id": str(b.get("id") or f"b{i+1}"),
            "number": int(b.get("number") or (i + 1)),
            "page_index": pi, "bbox": [r.x0, r.y0, r.x1, r.y1],
            "linked_prev": bool(b.get("linked_prev")) and i > 0,
            "qtype": b.get("qtype") or "auto",
            "manual_answer": str(b.get("manual_answer") or "").strip(),
        })

    ocr_mode = (options.get("ocr_mode") or "auto").strip()
    seg_gap_pt = float(options.get("seg_gap_pt") or 18.0)
    used_ocr = [False] * len(clean_boxes)
    need_ocr_idx, render_pngs = [], []
    figs_by_page = {pi: _page_figures(doc[pi], min_w=22.0, min_h=16.0) for pi in range(page_count)}
    for i, b in enumerate(clean_boxes):
        page = doc[b["page_index"]]
        if ocr_mode == "full_ocr":
            used_ocr[i] = True
            need_ocr_idx.append(i)
            render_pngs.append(_render_box_png(page, b["bbox"], dpi=200.0))
        else:
            ls = extract_lines_from_page(page, b["bbox"], figs_by_page[b["page_index"]], seg_gap_pt=seg_gap_pt)
            if sum(len(l["text"].strip()) for l in ls) < 8:
                used_ocr[i] = True
                need_ocr_idx.append(i)
                render_pngs.append(_render_box_png(page, b["bbox"], dpi=200.0))

    ocr_elapsed = 0.0
    ocr_map = {}
    if render_pngs:
        to = time.time()
        workers = min(8, (os.cpu_count() or 4), len(render_pngs))
        results = ocr_pngs_parallel(render_pngs, max_workers=workers, dpi=200.0)
        ocr_elapsed = round(time.time() - to, 2)
        for idx, res in zip(need_ocr_idx, results):
            ocr_map[idx] = res
        render_pngs.clear()
    del render_pngs

    bundles = []
    for i, b in enumerate(clean_boxes):
        page = doc[b["page_index"]]
        rect = _fitz_rect(page, b["bbox"])
        figs = figs_by_page[b["page_index"]]
        if used_ocr[i]:
            lines = [
                {"text": l["text"], "x0": rect.x0 + l["x0"], "y0": rect.y0 + l["y0"], "y1": rect.y0 + l["y1"], "x1": rect.x0 + l["x1"]}
                for l in ocr_map[i]
            ]
        else:
            lines = extract_lines_from_page(page, b["bbox"], figs, seg_gap_pt=seg_gap_pt)
        lines = [l for l in lines if not is_section_header(l["text"])]
        tables_in_box = extract_tables_html_and_cells(page, b["bbox"])
        # 表格 bbox 内的文字已从正文剔除，也不当作位图附图（防止重复或误图）
        tb_boxes = [t["html"] for t in tables_in_box]  # placeholder kept simple below
        t_rects = [t["bbox"] for t in _page_tables(page)]
        in_figs = []
        for f in figs:
            fb = f["bbox"]
            fcx, fcy = (fb[0] + fb[2]) / 2.0, (fb[1] + fb[3]) / 2.0
            if rect.x0 - 4 <= fcx <= rect.x1 + 4 and rect.y0 - 4 <= fcy <= rect.y1 + 4:
                # 若附图被 PDF 表格框完全包住，不重复作为图片（表格 HTML 已含其文字）
                in_figs.append({"bbox": fb, "png": _extract_fig_png(page, fb)[0], "page_index": b["page_index"],
                                "key": tuple(round(v, 1) for v in fb)})
        raw_join = "\n".join(l["text"].strip() for l in lines if l["text"].strip())
        bundles.append({
            "box": b, "lines": lines, "figures": in_figs, "tables": tables_in_box,
            "raw_join": raw_join,
            "own_parsed": parse_box_texts(lines, forced_qtype="auto", strip_leading_num=not b["linked_prev"]),
        })
        for f in in_figs:
            # 计算像素宽高
            im_tmp = Image.open(io.BytesIO(f["png"]))
            f["w_px"], f["h_px"] = im_tmp.size
            im_tmp.close()

    groups = []
    for bd in bundles:
        if bd["box"]["linked_prev"] and groups:
            groups[-1]["parts"].append(bd)
        else:
            groups.append({"number": bd["box"]["number"], "parts": [bd]})

    amap = extract_answer_map(answer_bytes, ocr_mode=ocr_mode) if answer_bytes else {}

    results = []
    for g in groups:
        parts = g["parts"]
        head = parts[0]
        head_qtype = head["box"]["qtype"]
        combined_lines = []
        for part in parts:
            combined_lines.extend(part["lines"])
        forced = "choice" if head_qtype in ("choice", "单项选择题", "不定项选择题") else ("nonchoice" if head_qtype in ("nonchoice", "填空题", "实验题", "推断题", "工艺流程题", "计算题", "综合题") else "auto")
        parsed_all = parse_box_texts(combined_lines, forced_qtype=forced, strip_leading_num=True)

        extra_tables_html = []
        seen_tb_html = set()
        tbl_opt_overrides = {}
        stem_dedupe_lines = set()
        for part in parts:
            for tb in part.get("tables", []):
                if tb["html"] in seen_tb_html:
                    continue
                seen_tb_html.add(tb["html"])
                rows_t = tb["rows"]
                row_map = {}
                for rr in rows_t:
                    first_c = (rr[0] if rr else "").strip().upper()
                    if first_c in ("A", "B", "C", "D") and len(rr) >= 2:
                        row_map[first_c] = rr
                if "A" in row_map and "B" in row_map:
                    hdr = rows_t[0] if rows_t else []
                    hdr_names = [h for h in hdr[1:] if h] if len(hdr) >= 2 else []
                    for lab, rr in row_map.items():
                        vals = []
                        for ci, cellv in enumerate(rr[1:], start=1):
                            col_name = hdr_names[ci - 1] if ci - 1 < len(hdr_names) and hdr_names[ci - 1] else ""
                            vals.append(f"{col_name}：{cellv}" if col_name else cellv)
                        tbl_opt_overrides[lab] = "；".join(vals)
                    for r_label in row_map:
                        stem_dedupe_lines.add(r_label)
                extra_tables_html.append(tb["html"])

        is_choice = parsed_all["is_choice"] or bool(tbl_opt_overrides)
        merged_opts = dict(parsed_all["options"])
        merged_opts.update(tbl_opt_overrides)
        missing_opts = [k for k in "ABCD" if not merged_opts.get(k, "").strip()] if is_choice else []

        stem_lines_final = []
        for sl in parsed_all["stem"].splitlines():
            s = sl.strip()
            if s in ("A", "B", "C", "D") or s in stem_dedupe_lines:
                continue
            stem_lines_final.append(sl)
        stem_text_final = _clean_math_spacing("\n".join(stem_lines_final).strip())
        merged_opts = {k: _clean_math_spacing(v) for k, v in merged_opts.items()}

        if qtype_forced := (head_qtype if head_qtype in ("单项选择题", "不定项选择题", "填空题", "实验题", "推断题", "工艺流程题", "计算题", "综合题") else ""):
            qtype_final = qtype_forced
        else:
            qtype_final = (options.get("default_question_type") or "单项选择题") if is_choice else _infer_question_type(stem_text_final, False, options.get("default_question_type") or "")
        if is_choice and qtype_final not in ("单项选择题", "不定项选择题"):
            qtype_final = "单项选择题"

        # 为每张必要附图匹配所属选项（按与选项行纵向区间的重叠长度判定）
        fig_items = []
        seen_fig_keys = set()
        for part in parts:
            opt_bands = []
            if is_choice:
                ol = part["lines"]
                opts_found = []
                for li, l in enumerate(ol):
                    m = _OPT_RE.match(l["text"])
                    if m and m.group(1) in "ABCD":
                        opts_found.append((m.group(1), li, l["y0"]))
                # 合并同一选项的折行区间：按选项字母首次出现排序，范围到下一个选项起点
                if opts_found:
                    for pos, (lab, li, ly0) in enumerate(opts_found):
                        end_y = opts_found[pos + 1][2] - 3 if pos + 1 < len(opts_found) else (ol[-1]["y1"] + 22 if ol else ly0 + 30)
                        opt_bands.append((lab, ly0 - 5, max(ly0 + 10, end_y)))
            for fig in part["figures"]:
                if fig["key"] in seen_fig_keys:
                    continue
                seen_fig_keys.add(fig["key"])
                fb = fig["bbox"]
                fcy = (fb[1] + fb[3]) / 2.0
                best_lab, best_ov = None, 0.0
                for lab, ys0, ys1 in opt_bands:
                    ov = min(fb[3], ys1) - max(fb[1], ys0)
                    # 若中心点在区间内额外加权
                    if ys0 <= fcy <= ys1:
                        ov += 25.0
                    if ov > best_ov:
                        best_ov, best_lab = ov, lab
                placed_opt = best_lab if (best_lab and best_ov > 0) else None
                fig_items.append({"png": fig["png"], "w_px": fig["w_px"], "h_px": fig["h_px"],
                                  "opt_label": placed_opt, "page_index": fig["page_index"], "bbox": fb})

        manual_ans = ""
        for part in parts:
            if part["box"].get("manual_answer"):
                manual_ans = part["box"]["manual_answer"]
        ans_text = (manual_ans or amap.get(g["number"], "") or "").strip()

        ordered_blocks = []
        for part in parts:
            part_items = []
            for ln in part["lines"]:
                t = ln["text"].strip()
                if not t or t in stem_dedupe_lines:
                    continue
                if t in ("A", "B", "C", "D") and tbl_opt_overrides:
                    continue
                part_items.append((round(ln["y0"], 1), 0, {"type": "line", "text": t}))
            for f_item in part["figures"]:
                part_items.append((round((f_item["bbox"][1] + f_item["bbox"][3]) / 2.0, 1), 1, {"type": "figure", "fig_ref": f_item}))
            part_items.sort(key=lambda z: (z[0], z[1]))
            ordered_blocks.extend(x[2] for x in part_items)
        for th in extra_tables_html:
            ordered_blocks.append({"type": "table_html", "html": th})

        results.append({
            "number": g["number"], "stem": stem_text_final, "options": merged_opts if is_choice else {},
            "ordered_blocks": ordered_blocks,
            "is_choice": is_choice, "missing_options": missing_opts, "qtype": qtype_final,
            "answer": ans_text, "figures": fig_items, "tables_html": "".join(extra_tables_html),
            "pages": sorted({p["box"]["page_index"] + 1 for p in parts}),
            "linked_boxes": len(parts) if len(parts) > 1 else 0,
            "sub_count": parsed_all["sub_count"],
        })

    meta = {"ocr_elapsed_seconds": ocr_elapsed, "extract_elapsed_seconds": round(time.time() - t_start, 2), "groups_count": len(results)}
    return results, meta


def run_pdf_box_import(exam_bytes: bytes, answer_bytes: bytes | None, boxes: list[dict], options: dict, user_id=None) -> dict:
    """执行框选导入：整题裁切图仅在内存用于 OCR 后立即释放销毁（crop_images_saved=0）；只保存做题必要附图。"""
    options = options or {}
    groups_data, meta = extract_group_data(exam_bytes, answer_bytes, boxes, options)

    default_source_type = options.get("source_type") or "各省市高考真题"
    default_year = int(options["year"]) if str(options.get("year") or "").strip().isdigit() else None
    default_region = options.get("region") or ""
    default_grade = options.get("grade") or "高三"
    default_difficulty = options.get("difficulty") or "中等"
    default_source_name = (options.get("source_name") or "PDF框选导入").strip()
    auto_approve = bool(options.get("auto_approve", False))
    do_ai_analysis = bool(options.get("auto_ai_analysis", True))

    report_rows = []
    all_fig_urls_global = []
    for gd in groups_data:
        # 落盘前先校验题干/选项是否有有效内容：空框或误框直接跳过且零文件写入，不拖垮整批
        _probe_plain = re.sub(r"\s+", "", (gd.get("stem") or "") + "".join(gd.get("options", {}).values()))
        if len(_probe_plain) < 4:
            report_rows.append({
                "number": gd["number"], "question_id": "", "qid": None,
                "pages": gd["pages"], "linked_boxes": gd["linked_boxes"], "is_choice": gd["is_choice"],
                "qtype": gd.get("qtype") or "单项选择题", "missing_options": gd.get("missing_options", []),
                "abcd_ok": False if gd["is_choice"] else None, "answer_preview": "", "has_answer": False,
                "figures_count": 0, "ai_analysis_status": "题干为空已跳过（未写入任何文件）", "ai_filled": False,
                "status_badges": ["空框跳过"], "created": False, "duplicate": False, "failed": True,
                "stem_preview": "",
            })
            continue
        stem_imgs_html, opt_imgs_html = [], {c: [] for c in "ABCDEF"}
        own_urls = []
        for fig in gd["figures"]:
            _, url, _ = save_bytes(fig["png"], f"q{gd['number']}_fig.png", prefix="question-images")
            fig["saved_url"] = url  # 内存对象写引用，不落裁切原图
            fig["img_tag"] = f'<img src="{url}" alt="题目必要附图" width="{min(560, max(120, fig["w_px"]))}">'
            all_fig_urls_global.append(url)
            own_urls.append(url)
            img_tag = f'<img src="{url}" alt="题目必要附图" width="{min(560, max(120, fig["w_px"]))}">'
            if fig["opt_label"] in ("A", "B", "C", "D"):
                opt_imgs_html[fig["opt_label"]].append(img_tag)
            else:
                stem_imgs_html.append(f"<p>{img_tag}</p>")

        if gd["is_choice"]:
            content_html = "".join(f"<p>{html.escape(t)}</p>" for t in gd["stem"].splitlines() if t.strip()) + "".join(stem_imgs_html) + gd["tables_html"]
        else:
            content_parts_html, placed_figs = [], set()
            tag_by_bkey = {tuple(round(v, 1) for v in fg["bbox"]): fg.get("img_tag", "") for fg in gd["figures"]}
            opt_bkeys = {tuple(round(v, 1) for v in fg["bbox"]) for fg in gd["figures"] if fg.get("opt_label") in ("A", "B", "C", "D")}
            for ob in gd.get("ordered_blocks", []):
                if ob["type"] == "line":
                    content_parts_html.append(f"<p>{html.escape(_clean_math_spacing(ob['text']))}</p>")
                elif ob["type"] == "figure":
                    bkey = tuple(round(v, 1) for v in ob["fig_ref"]["bbox"])
                    if bkey in opt_bkeys or bkey in placed_figs:
                        continue
                    placed_figs.add(bkey)
                    ttag = tag_by_bkey.get(bkey, "")
                    if ttag:
                        content_parts_html.append(f"<p>{ttag}</p>")
                elif ob["type"] == "table_html":
                    content_parts_html.append(ob["html"])
            content_html = "".join(content_parts_html)
        options_html = {}
        if gd["is_choice"]:
            for c in "ABCD":
                v = gd["options"].get(c, "").strip()
                imgs = "".join(f"<p>{tag}</p>" for tag in opt_imgs_html.get(c, []))
                if v or imgs:
                    options_html[c] = (f"<p>{html.escape(v)}</p>" if v else "") + imgs

        ans_text = gd["answer"]
        qtype_final = gd["qtype"]
        q_data = {
            "content": content_html, "options": options_html if gd["is_choice"] else {},
            "answer": ans_text, "analysis": "", "question_type": qtype_final,
            "grade": default_grade, "difficulty": default_difficulty,
            "score": float(options.get("score") or (3.0 if gd["is_choice"] else 10.0)),
            "source_type": default_source_type, "source_name": default_source_name,
            "year": default_year, "region": default_region, "exam_type": options.get("exam_type") or "高考",
            "authorization_status": options.get("authorization_status") or "用户本地自有资料导入",
            "license_note": "用户上传 PDF 自动框选 OCR 导入，仅限个人学习使用，权利归原权利人所有",
            "images": own_urls,
        }
        q_obj, created, is_dup = upsert_question(q_data, user_id=user_id, default_audit=("approved" if auto_approve else "pending"), allow_duplicate=False)
        if auto_approve and q_obj.audit_status != "approved":
            q_obj.audit_status = "approved"
            db.session.commit()

        ai_note, ai_filled = "解析已存在", False
        if not q_obj.detailed_analysis:
            if do_ai_analysis and ai_enabled():
                ok_ai, msg_ai = auto_fill_analysis_for_question(q_obj, user_id=user_id)
                ai_note, ai_filled = msg_ai, ok_ai
            elif do_ai_analysis and not ai_enabled():
                ai_note = "未配置 AI_API_KEY，解析已留空（配置后可一键 AI 补全）"
            else:
                ai_note = "已按选项暂不自动生成解析，可稍后一键 AI 补全"

        missing_flags = []
        if gd["is_choice"] and gd["missing_options"]:
            missing_flags.append("ABCD缺:" + "".join(gd["missing_options"]))
        if not ans_text:
            missing_flags.append("缺答案(已留空)")
        if not q_obj.detailed_analysis:
            missing_flags.append("解析待AI补" if ai_enabled() else "缺解析(未配AI密钥)")

        report_rows.append({
            "failed": False, "number": gd["number"], "question_id": q_obj.question_id, "qid": q_obj.id,
            "pages": gd["pages"], "linked_boxes": gd["linked_boxes"],
            "is_choice": gd["is_choice"], "qtype": q_obj.question_type,
            "missing_options": gd["missing_options"] if gd["is_choice"] else [],
            "abcd_ok": (len(gd["missing_options"]) == 0) if gd["is_choice"] else None,
            "answer_preview": ans_text[:100], "has_answer": bool(ans_text),
            "figures_count": len(set(own_urls)), "ai_analysis_status": ai_note, "ai_filled": ai_filled,
            "status_badges": missing_flags, "created": bool(created), "duplicate": bool(is_dup),
            "stem_preview": q_obj.plain_text[:110],
        })

    now = datetime.now(timezone.utc)
    ok_rows = [r for r in report_rows if not r.get("failed")]
    summary = {
        "questions_count": len(ok_rows), "skipped_empty_count": len(report_rows) - len(ok_rows), "task_no": "", "task_id": None,
        "choice_count": sum(1 for r in ok_rows if r["is_choice"]),
        "nonchoice_count": sum(1 for r in ok_rows if not r["is_choice"]),
        "abcd_ok_count": sum(1 for r in ok_rows if r["is_choice"] and r["abcd_ok"]),
        "incomplete_abcd_count": sum(1 for r in ok_rows if r["is_choice"] and not r["abcd_ok"]),
        "missing_answer_count": sum(1 for r in ok_rows if not r["has_answer"]),
        "ai_filled_count": sum(1 for r in ok_rows if r["ai_filled"]),
        "missing_analysis_count": sum(1 for r in ok_rows if not r["ai_filled"] and "解析已存在" not in r["ai_analysis_status"]),
        "ai_configured": ai_enabled(), "linked_groups_count": sum(1 for gd in groups_data if gd["linked_boxes"] > 0),
        "figures_total": len(all_fig_urls_global), "crop_images_saved": 0,
        "ocr_elapsed_seconds": meta["ocr_elapsed_seconds"], "total_elapsed_seconds": meta["extract_elapsed_seconds"],
        "auto_approve": auto_approve, "source_name": default_source_name, "rows": report_rows,
    }
    task = ImportTask(
        task_no=f"PDFB{int(time.time())}{os.urandom(2).hex()}",
        name=f"PDF智能框题导入：{default_source_name}（{len(ok_rows)}题）",
        user_id=user_id, task_type="pdf_box", fetch_method="local_pdf", status="completed",
        total_count=len(report_rows), processed_count=len(report_rows), success_count=len(ok_rows), failed_count=len(report_rows) - len(ok_rows),
        started_at=now, finished_at=now, current_item="",
        config={
            "source_name": default_source_name, "source_type": default_source_type, "year": default_year,
            "region": default_region, "linked_groups": summary["linked_groups_count"],
            "figures_total": len(all_fig_urls_global), "crop_images_saved": 0,
        },
    )
    db.session.add(task)
    db.session.flush()
    for idx, row in enumerate(report_rows, 1):
        if row.get("failed"):
            db.session.add(ImportTaskItem(
                task_id=task.id, sequence=idx, label=f"第 {row['number']} 题（页码 {','.join(str(x) for x in row['pages'])}）空框跳过",
                payload={"question_data": {"source_name": default_source_name}}, status="failed",
                error_message="题干为空已跳过，未写入任何截图或附图", processed_at=now,
            ))
            continue
        err = f"附图 {row['figures_count']} 张（整题裁切图已删除/未保存）；"
        if row["missing_options"]:
            err += f"ABCD缺{''.join(row['missing_options'])}；"
        if not row["has_answer"]:
            err += "缺答案已留空；"
        err += row["ai_analysis_status"]
        db.session.add(ImportTaskItem(
            task_id=task.id, sequence=idx, label=f"第 {row['number']} 题（页码 {','.join(str(x) for x in row['pages'])}）→ {row['question_id']}",
            payload={"question_data": {"source_name": default_source_name}}, status="success",
            result_question_id=row["question_id"], error_message=err, processed_at=now,
        ))
    summary["task_id"] = task.id
    summary["task_no"] = task.task_no
    task.config = {**(task.config or {}), "last_report_summary": summary}
    db.session.commit()
    return summary
