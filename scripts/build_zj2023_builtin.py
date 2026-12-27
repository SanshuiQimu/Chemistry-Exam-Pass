"""从 2023 浙江化学真题试卷与答案 PDF 生成内置题库数据（可复现脚本）。

用法：
  python scripts/build_zj2023_builtin.py <试卷.pdf> <答案.pdf>

产物：
  - services/builtin_data/zj2023.json
  - static/builtin_figures/zj2023/*.png（并同步镜像到 public/static/builtin_figures/zj2023/）
仅保留做题必要附图（装置、模型、流程、结构、晶胞、表格等）；绝不保存整题裁切截图。
答案中原生为作图曲线或复杂有机结构的官方答案附图，从答案 PDF 对应小图区域精准提取。
"""
import html
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

BUILTIN_SOURCE_NAME = "2023年高考浙江卷化学真题（内置）"

# 人工对照答案 PDF 原件逐字核验后的非选择题官方文字答案（消除纯公式图碎片错位）
VERIFIED_ANS_TEXT = {
    17: (
        "（1）2s²2p³\n"
        "（2）①A　②NₙHₙ₊₂₋₂ₘ（m ≤ n/2，m 为正整数）　③＜　④[CuNH₃]²⁺形成配位键后，由于 Cu 对电子的吸引，使得电子云向铜偏移，进一步使氮氢键的极性变大，故其更易断裂\n"
        "（3）①CaCN₂　②6"
    ),
    18: (
        "（1）2SO₂+O₂+2CaCO₃ =(高温)= 2CaSO₄+2CO₂\n"
        "（2）①BCD　②硫酸分子能形成更多的分子间氢键\n"
        "（3）①取化合物 A 加入足量氢氧化钠，反应完全后加入盐酸酸化，无明显现象，再加入氯化钡生成白色沉淀，说明 A 中含有 S 元素\n"
        "②CH₃OSO₃H + 2NaOH = CH₃OH + Na₂SO₄ + H₂O；Na₂SO₄ + BaCl₂ = BaSO₄↓ + 2NaCl"
    ),
    19: (
        "（1）6\n"
        "（2）①2　②CO + 3H₂ ⇌ CH₄ + H₂O\n"
        "（3）AC\n"
        "（4）①AC　②作图答案见下方官方曲线图（在平衡曲线上方作一条略高于原曲线的平滑曲线，趋势随温度升高而下降）\n"
        "（5）温度过高时，不利于反应物分子在催化剂表面的吸附，从而导致其反应物分子在催化剂表面的吸附量及浓度降低，反应速率减小；温度过高还会导致催化剂的活性降低，从而使化学反应速率减小"
    ),
    20: (
        "（1）NaAlO₂\n"
        "（2）C\n"
        "（3）①蒸发皿　②酒精灯直接加热受热不均匀，会导致产品盐基度不均匀\n"
        "（4）①0.7　②pH 过低，指示剂会与氢离子反应生成重铬酸根，会氧化氯离子，导致消耗的硝酸银偏少；而 pH 过高，氢氧根会与银离子反应，导致消耗的硝酸银偏多"
    ),
}

CJK_RE = re.compile(r"(?<=[\u4e00-\u9fff]) +(?=[\u4e00-\u9fff])")


def clean_text(t: str) -> str:
    from services.pdf_box_service import _clean_math_spacing
    t = _clean_math_spacing(t or "")
    t = CJK_RE.sub("", t)
    t = t.replace("Kₐl", "Kₐ₁").replace("Agl", "AgI")
    t = re.sub(r"(?<=[0-9])NA(?![A-Za-z])", "Nₐ", t).replace("NA为", "Nₐ为")
    t = t.replace("重铬酸跟", "重铬酸根")
    return t.strip()


def join_wrapped(text: str) -> str:
    """合并 PDF 物理换行造成的半句断行（遇到完整句号/冒号/选项标签/小问序号则保留分段）。"""
    raw_lines = [clean_text(x) for x in (text or "").splitlines() if clean_text(x)]
    out = []
    cur = ""
    start_pat = re.compile(r"^(（\d+）|\(\d+\)|[①②③④⑤⑥⑦⑧]|[A-D]\s*[.．、]|【|请回答|已知：|实验[ⅠI1一二]|下列说法正确的是)")
    end_pat = re.compile(r"(。|！|？|；|：|_____+$|[)）]$)")
    for ln in raw_lines:
        if not cur:
            cur = ln
            continue
        if end_pat.search(cur) or start_pat.match(ln):
            out.append(cur)
            cur = ln
        else:
            cur += ln
    if cur:
        out.append(cur)
    return "\n".join(out)


def build(exam_pdf: Path, answer_pdf: Path):
    import fitz
    from services.pdf_box_service import analyze_pdf, extract_group_data, _extract_fig_png

    exam_bytes = exam_pdf.read_bytes()
    ans_bytes = answer_pdf.read_bytes()
    ana = analyze_pdf(exam_bytes)
    groups, meta = extract_group_data(exam_bytes, ans_bytes, ana["boxes"], {"ocr_mode": "auto"})
    if len(groups) != 21 or [g["number"] for g in groups] != list(range(1, 22)):
        raise SystemExit(f"题号解析异常，期望 1-21，实际：{[g['number'] for g in groups]}")

    fig_static_dir = ROOT / "static" / "builtin_figures" / "zj2023"
    pub_fig_dir = ROOT / "public" / "static" / "builtin_figures" / "zj2023"
    fig_static_dir.mkdir(parents=True, exist_ok=True)
    pub_fig_dir.mkdir(parents=True, exist_ok=True)

    def write_fig(fname: str, png_bytes: bytes) -> str:
        (fig_static_dir / fname).write_bytes(png_bytes)
        (pub_fig_dir / fname).write_bytes(png_bytes)
        return f"/static/builtin_figures/zj2023/{fname}"

    items = []
    for gd in groups:
        num = gd["number"]
        # 为每题必要附图分配固定文件名并落盘
        fig_url_by_id = {}
        stem_fig_urls = []
        opt_fig_urls = {c: [] for c in "ABCD"}
        for idx, fig in enumerate(gd["figures"], start=1):
            fname = f"q{num:02d}_fig{idx}.png"
            url = write_fig(fname, fig["png"])
            fig["saved_static_url"] = url
            fig_url_by_id[id(fig)] = url
            tag = f'<img src="{url}" alt="题目必要附图" width="{min(560, max(110, fig["w_px"]))}">'
            fig["tag_html"] = tag
            if fig.get("opt_label") in ("A", "B", "C", "D"):
                opt_fig_urls[fig["opt_label"]].append(tag)
            else:
                stem_fig_urls.append((fig, tag))

        options_html = {}
        if gd["is_choice"]:
            for c in "ABCD":
                val = clean_text(gd["options"].get(c, ""))
                imgs = "".join(f"<p>{t}</p>" for t in opt_fig_urls[c])
                options_html[c] = (f"<p>{html.escape(val)}</p>" if val else "") + imgs

        if gd["is_choice"]:
            stem_clean = join_wrapped(gd["stem"])
            stem_parts = [f"<p>{html.escape(ln)}</p>" for ln in stem_clean.splitlines() if ln]
            # 非选项附图按原题位置放在题干文字与选项之间
            for _f, tag in stem_fig_urls:
                stem_parts.append(f"<p>{tag}</p>")
            if gd["tables_html"]:
                stem_parts.append(gd["tables_html"])
            content_html = "".join(stem_parts)
        else:
            # 非选择题按 ordered_blocks 交错排列文字与附图，纯文字连续段合并折行
            content_parts = []
            text_buf = []
            seen_f = set()

            def flush_text():
                nonlocal text_buf
                if text_buf:
                    merged = join_wrapped("\n".join(text_buf))
                    for ln in merged.splitlines():
                        if ln.strip():
                            content_parts.append(f"<p>{html.escape(ln)}</p>")
                    text_buf = []

            for ob in gd.get("ordered_blocks", []):
                if ob["type"] == "line":
                    t = clean_text(ob["text"])
                    if t in ("（", "）", ")", "(") and not t.strip():
                        continue
                    text_buf.append(t)
                elif ob["type"] == "figure":
                    flush_text()
                    fref = ob["fig_ref"]
                    key = id(fref)
                    if key in seen_f:
                        continue
                    seen_f.add(key)
                    bkey = tuple(round(v, 1) for v in fref["bbox"])
                    ttag = next((fg.get("tag_html", "") for fg in gd["figures"] if tuple(round(v, 1) for v in fg["bbox"]) == bkey), "")
                    if ttag:
                        content_parts.append(f"<p>{ttag}</p>")
                elif ob["type"] == "table_html":
                    flush_text()
                    content_parts.append(ob["html"])
            flush_text()
            content_html = "".join(content_parts)

        # 针对性精修已人工对照原图核实的少量文字细节
        if num == 21:
            content_html = content_html.replace(
                "<p>—⁻—H²O—→—CH=N—</p>",
                "<p>—CH(OH)—NH— →（脱水，失去 H₂O）→ —CH=N—</p>",
            ).replace("<p>已知：</p><p><img", "<p>已知：</p><p><img")
        content_html = content_html.replace("²⁺", "²⁺")

        ans_html = ""
        if num in VERIFIED_ANS_TEXT:
            ans_html = "".join(f"<p>{html.escape(ln)}</p>" for ln in VERIFIED_ANS_TEXT[num].splitlines() if ln)
        elif gd["is_choice"]:
            ans_html = f"<p>{html.escape(gd['answer'].strip())}</p>" if gd["answer"].strip() else ""

        qtype = gd["qtype"]
        difficulty = "中等" if num <= 13 or num in (17, 18) else ("较难" if num <= 20 else "高考压轴")
        item = {
            "builtin_key": f"zj2023_q{num:02d}",
            "content": content_html,
            "options": options_html if gd["is_choice"] else {},
            "answer": ans_html if ans_html else clean_text(gd["answer"]),
            "analysis": "",
            "question_type": qtype if not gd["is_choice"] else "单项选择题",
            "grade": "高三",
            "difficulty": difficulty,
            "score": 3.0 if gd["is_choice"] else (10.0 if num < 21 else 12.0),
            "source_type": "各省市高考真题",
            "source_name": BUILTIN_SOURCE_NAME,
            "year": 2023,
            "region": "浙江",
            "exam_type": "高考",
            "authorization_status": "用户本地自有资料导入",
            "license_note": "由用户提供的 2023 浙江卷 PDF 经 PDF 智能框选识别入库，答案据官方参考答案核对；权利归原权利人所有，仅供个人学习使用",
        }
        items.append(item)

    # 追加答案中的官方作图曲线与有机结构原图（从答案 PDF 原生图像/对应区域精准裁出，非题目截图）
    adoc = fitz.open(str(answer_pdf))
    ap3 = adoc[2]
    curve_png, cw, ch = _extract_fig_png(ap3, (170.4, 48.6, 317.4, 167.2))
    curve_url = write_fig("ans_q19_curve.png", curve_png)
    for it in items:
        if it["builtin_key"] == "zj2023_q19":
            it["answer"] += f'<p><img src="{curve_url}" alt="第19题(4)②官方作图答案" width="{min(320, cw)}"></p>'

    # Q21 (4)(5)(6) 官方答案结构图
    ans21_imgs = {}
    png4 = _extract_fig_png(ap3, (76, 404, 336, 466))[0]
    ans21_imgs["4"] = write_fig("ans_q21_4.png", png4)
    png5 = _extract_fig_png(ap3, (85, 470, 420, 557))[0]
    ans21_imgs["5"] = write_fig("ans_q21_5.png", png5)
    iso_boxes = [(476.8, 476.4, 528.5, 550.7), (54.0, 560.8, 119.3, 684.5), (129.7, 571.0, 234.7, 674.5), (245.3, 566.8, 350.3, 678.5)]
    iso_urls = []
    for i, bb in enumerate(iso_boxes, 1):
        u = write_fig(f"ans_q21_6_{i}.png", _extract_fig_png(ap3, bb)[0])
        iso_urls.append(u)

    ans21_html = (
        "<p>（1）羟基、醛基</p><p>（2）BC</p><p>（3）ClCH₂CH₂N(CH₃)₂</p>"
        "<p>（4）E → F（醛肟 CH=NOH 加氢还原为 CH₂NH₂，结构简式反应式如下）：</p>"
        f'<p><img src="{ans21_imgs["4"]}" alt="第21题(4)官方答案方程式" width="560"></p>'
        "<p>（5）以苯甲醛为原料合成 N-苄基苯甲酰胺的官方合成路线如下：</p>"
        f'<p><img src="{ans21_imgs["5"]}" alt="第21题(5)官方合成路线" width="560"></p>'
        "<p>（6）同时满足条件的化合物 D 的同分异构体结构简式（4 种，任写合理答案）：</p>"
        "<p>" + "、".join(f'<img src="{u}" alt="第21题(6)参考结构{i}" width="150">' for i, u in enumerate(iso_urls, 1)) + "</p>"
    )
    for it in items:
        if it["builtin_key"] == "zj2023_q21":
            it["answer"] = ans21_html

    out_json = ROOT / "services" / "builtin_data" / "zj2023.json"
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps({"source_name": BUILTIN_SOURCE_NAME, "items": items}, ensure_ascii=False, indent=2), encoding="utf-8")
    fig_files = sorted(fig_static_dir.glob("*.png"))
    print(f"built {len(items)} items, {len(fig_files)} figure png files, json size={out_json.stat().st_size}")


if __name__ == "__main__":
    ex = Path(sys.argv[1]) if len(sys.argv) > 1 else Path.home() / "Desktop/高考真题合集/化学/试卷/2023_浙江卷_化学_试卷.pdf"
    an = Path(sys.argv[2]) if len(sys.argv) > 2 else Path.home() / "Desktop/高考真题合集/化学/答案与解析/2023_浙江卷_化学_答案与解析.pdf"
    build(ex, an)
