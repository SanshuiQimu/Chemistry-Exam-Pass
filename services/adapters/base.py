import ipaddress
import re
import socket
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from services.security import clean_html, plain_multiline, text_to_html


class FetchBlockedError(RuntimeError):
    pass


def assert_safe_public_url(url: str, allowed_domains: list[str] | None = None):
    """阻止内网/环回/云元数据地址，防止 SSRF。返回解析后的主机名。"""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError("仅支持 http/https 链接")
    host = (parsed.hostname or "").lower()
    if not host or host in ("localhost", "localhost.localdomain"):
        raise ValueError("不允许访问本机或内网地址")
    if allowed_domains:
        ok = any(host == d.lower() or host.endswith("." + d.lower()) for d in allowed_domains)
        if not ok:
            raise ValueError(f"该域名 {host} 不在数据源允许的域名列表内：{allowed_domains}")
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror as exc:
        raise ValueError(f"域名解析失败：{host}") from exc
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast or ip.is_unspecified:
            raise ValueError(f"目标地址解析到非公网 IP（{ip}），已阻止访问")
    return host


# 选择器移植自用户提供的 zujuan-main/src/lib/scraper.ts，并补充通用回退选择器。
# 所有选择器均允许在数据源 config["selectors"] 中覆盖，核心代码不写死某一站点 DOM。
ZUJUAN_SELECTORS = {
    "question_item": ["div.tk-quest-item.quesroot", "div.tk-quest-item", ".quesroot", ".question-item", ".exam-item"],
    "question_content": ["div.exam-item__cnt", ".exam-item__cnt", ".question-stem", ".stem", ".question-content", ".ques-text"],
    "option_block": ["div.exam-item__opt", ".option-item", ".option", "li.opt", "div.opt-item"],
    "answer_wrapper": ["div.wrapper.quesdiv", ".wrapper.quesdiv"],
    "answer_block": [
        "div.exam-item__opt > div.item.answer", ".answer-content", ".reference-answer",
        ".answer-text", "[class*='answer-box']", ".answer",
    ],
    "answer_image": ["div.exam-item__opt > div.item.answer img", ".answer img", "img.answer-img"],
    "analysis_block": [
        "div.exam-item__opt > div.item.analysis", "div.exam-item__opt > div.item.solution",
        ".analysis-content", ".solution-content", ".explain-content", ".analysis", ".solution", ".explain",
    ],
    "additional": ["div.ques-additional", ".ques-additional", ".question-meta", ".exam-meta"],
    "source_anchor": ["span.addi-msg > a", ".addi-msg a", ".source a", ".question-source a"],
    "left_msg": ["div.msg-box > div.left-msg", ".left-msg"],
    "info_spans": ["span.addi-info > span.info-cnt", ".info-cnt", ".info span"],
    "knowledge_list": [
        "div.knowledge-list-wrapper > div.knowledge-list > a", ".knowledge-list a",
        ".knowledge-tag", ".knowledge-list-wrapper a", ".knowledge-points a",
    ],
    "quota_message": ["div.quota-instuff p", ".quota-instuff p", ".vip-tip", ".limit-tip"],
    "example_images": ["div.wrapper > div.exam-item__cnt > p img", ".exam-item__cnt img", "img"],
    "title": ["h1.exam-title", ".paper-title", ".exam-title", "h1"],
    "login_indicator": ["a.login-btn"],
}

PROVINCES = ["北京", "天津", "上海", "重庆", "浙江", "江苏", "广东", "山东", "湖北", "湖南", "四川", "福建", "安徽", "江西", "河南", "河北", "山西", "陕西", "辽宁", "吉林", "黑龙江", "广西", "海南", "贵州", "云南", "甘肃", "青海", "宁夏", "新疆", "内蒙古", "西藏", "全国"]


@dataclass
class ParsedPage:
    title: str = ""
    questions: list[dict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    blocked_reason: str = ""


class QuestionAdapter:
    name = "generic"
    default_selectors = ZUJUAN_SELECTORS

    def __init__(self, config: dict | None = None):
        self.config = config or {}
        self.selectors = dict(self.default_selectors)
        for k, v in (self.config.get("selectors") or {}).items():
            self.selectors[k] = v if isinstance(v, list) else [v]

    def _find_first(self, node, key):
        for sel in self.selectors.get(key, []):
            try:
                found = node.select_one(sel)
                if found:
                    return found
            except Exception:
                continue
        return None

    def _find_all(self, node, key):
        out = []
        for sel in self.selectors.get(key, []):
            try:
                found = node.select(sel)
                if found:
                    out.extend(found)
                    if key == "question_item":
                        break  # 避免不同选择器重复命中同一组题目
            except Exception:
                continue
        seen = set()
        uniq = []
        for el in out:
            if id(el) not in seen:
                seen.add(id(el))
                uniq.append(el)
        return uniq

    def _outer_inner_html(self, node) -> str:
        if not node:
            return ""
        clone = BeautifulSoup(str(node), "html.parser")
        root = clone.find()
        if not root:
            return ""
        for sel in (".ques-additional", ".knowledge-list-wrapper", ".answer", ".analysis", ".solution", "script", "style", "button"):
            for x in root.select(sel):
                x.decompose()
        return clean_html("".join(str(c) for c in root.contents))

    def detect_block(self, html: str, soup: BeautifulSoup) -> str:
        if len(html) < 20000 and 'name="parm_0"' in html and 'name="parm_1"' in html and "function check()" in html:
            return "目标站点返回了 JavaScript 浏览器安全校验页。平台不会绕过反爬校验；请在本人账号正常访问后将页面保存为 HTML 文件导入，或使用本地授权浏览器模式。"
        if re.search(r"安全验证|滑块验证|验证码|访问过于频繁|请登录后查看", soup.get_text(" ", strip=True)[:800]):
            return "页面触发安全验证、登录限制或访问频率提示，已停止采集。请勿频繁重试。"
        quota = self._find_first(soup, "quota_message")
        if quota and ("每日最多" in quota.get_text() or "上限" in quota.get_text()):
            return f"来源平台额度提示：{quota.get_text(strip=True)}"
        return ""

    def parse_html(self, html: str, base_url: str = "", page_title: str = "") -> ParsedPage:
        soup = BeautifulSoup(html, "html.parser")
        title_node = self._find_first(soup, "title")
        doc_title = (page_title or (soup.title.get_text(strip=True) if soup.title else "") or (title_node.get_text(strip=True) if title_node else ""))
        result = ParsedPage(title=doc_title)
        blocked = self.detect_block(html, soup)
        if blocked:
            result.blocked_reason = blocked
            result.warnings.append(blocked)
            return result

        items = self._find_all(soup, "question_item")
        # 只保留最外层题目容器，避免嵌套 question-item 重复
        item_set = set(items)
        top_items = []
        for el in items:
            parent = el.parent
            nested = False
            while parent is not None:
                if parent in item_set:
                    nested = True
                    break
                parent = getattr(parent, "parent", None)
            if not nested:
                top_items.append(el)

        if not top_items:
            # 单题详情页或开放网页：尝试主内容区或全文按答案标记切分
            main = soup.select_one("article") or soup.select_one("main") or soup.select_one(".question-detail") or soup.body
            if main:
                single = self.parse_question_node(main, base_url, fallback_single=True)
                if single and len(single.get("content_plain", "")) >= 12:
                    result.questions.append(single)
                    result.warnings.append("页面未命中列表容器选择器，已按单题页面解析。若解析不完整，可在数据源配置中自定义 CSS 选择器。")
            return result

        seen_hash = set()
        for item in top_items:
            q = self.parse_question_node(item, base_url)
            if not q or len(q.get("content_plain", "")) < 6:
                continue
            key = re.sub(r"\s+", "", q["content_plain"])[:180]
            if key in seen_hash:
                continue
            seen_hash.add(key)
            result.questions.append(q)
        if len(items) == 0:
            login_btn = self._find_first(soup, "login_indicator")
            if login_btn:
                result.warnings.append("页面存在登录按钮（a.login-btn）且未解析到题目，可能需要登录或页面结构已更新。")
        return result

    def parse_question_node(self, item, base_url="", fallback_single=False) -> dict | None:
        item_soup = BeautifulSoup(str(item), "html.parser")
        content_node = self._find_first(item_soup, "question_content")
        if not content_node:
            if fallback_single:
                content_node = item_soup.select_one("article") or item_soup.select_one("main") or item_soup
            else:
                # 有些题容器自身就是内容节点
                content_node = item_soup if len(item_soup.get_text(strip=True)) > 20 else None
        if not content_node:
            return None

        # 在副本中移除答案与解析块，防止混入题干
        stem_soup = BeautifulSoup(str(content_node), "html.parser")
        root_stem = stem_soup.find() or stem_soup
        for sel in [".answer", ".analysis", ".solution", ".explain", ".answer-box", ".ques-additional", "script", "style"]:
            try:
                for x in root_stem.select(sel):
                    x.decompose()
            except Exception:
                pass

        # 选项提取：先从专用选项容器提取，再回退到文本 A. B. C. D.
        options = {}
        opt_blocks = []
        for sel in self.selectors.get("option_block", []):
            try:
                found = root_stem.select(sel) or item_soup.select(sel)
            except Exception:
                found = []
            for f in found:
                # 排除答案/解析子块
                classes = " ".join(f.get("class", []))
                if re.search(r"answer|analysis|solution", classes):
                    continue
                if f not in opt_blocks:
                    opt_blocks.append(f)
        for block in opt_blocks:
            btext = plain_multiline(str(block))
            m = re.match(r"^\s*([A-F])\s*[.、．:：]?\s*(.+)$", btext, re.S)
            if m:
                label, val = m.group(1), m.group(2)
                # 部分 DOM 一个容器里放了 A...B...
                parts = re.split(r"\s*(?=[B-F]\s*[.、．]\s*)", val)
                if len(parts) > 1 and parts[0]:
                    options[label] = text_to_html(parts[0].strip())
                    for extra in parts[1:]:
                        m2 = re.match(r"^([B-F])\s*[.、．]\s*(.+)$", extra.strip(), re.S)
                        if m2:
                            options[m2.group(1)] = text_to_html(m2.group(2))
                else:
                    options[label] = text_to_html(val.strip())

        full_plain = plain_multiline("".join(str(c) for c in root_stem.contents))
        if len(options) < 2:
            options = extract_inline_options(full_plain)
            stem_plain = re.split(r"(?:^|\n|\s{2,})A\s*[.、．]\s*", full_plain, maxsplit=1)[0].strip() if options else full_plain
            stem_html = text_to_html(stem_plain)
        else:
            for block in opt_blocks:
                try:
                    block.decompose()
                except Exception:
                    pass
            stem_html = clean_html("".join(str(c) for c in root_stem.contents))
            stem_plain = plain_multiline(stem_html)
            # 清理题干末尾残留的“选项”二字
            if stem_html and len(options) >= 2 and re.search(r"选项\s*$", stem_plain):
                stem_html = re.sub(r"<p>选项</p>$", "", stem_html)
                stem_plain = plain_multiline(stem_html)

        # 答案、答案图、解析
        answer_html = ""
        analysis_html = ""
        answer_node = self._find_first(item_soup, "answer_block")
        if answer_node:
            # 有些容器里同时放了答案和解析，尝试分离“答案”和“解析”
            a_html = self._outer_inner_html(answer_node)
            a_text = plain_multiline(a_html)
            split_m = re.split(r"(?:详细解析|【解析】|解析：|解析:)\s*", a_text, maxsplit=1)
            if len(split_m) == 2:
                ans_clean = re.sub(r"^(参考答案|答案)\s*[：:]?\s*", "", split_m[0]).strip()
                answer_html = text_to_html(ans_clean) if ans_clean else ""
                analysis_html = text_to_html(split_m[1])
            else:
                answer_html = strip_label_html(a_html, ("参考答案", "答案"))
        answer_images = []
        for img in self._find_all(item_soup, "answer_image"):
            src = img.get("src") or img.get("data-src")
            if src and src not in answer_images:
                answer_images.append(urljoin(base_url, src))
        if answer_images and len(plain_multiline(answer_html)) < 1:
            answer_html = "<p><strong>原页答案图片：</strong></p>" + "".join(f'<p><img src="{u}" alt="答案图片"></p>' for u in answer_images)

        analysis_node = self._find_first(item_soup, "analysis_block")
        if analysis_node and not analysis_html:
            a_raw_html = self._outer_inner_html(analysis_node)
            analysis_html = strip_label_html(a_raw_html, ("详细解析", "【解析】", "解析"))

        # 附加元信息：来源、题型、难度(得分率)、知识点、图片
        source_name = ""
        src_anchor = self._find_first(item_soup, "source_anchor")
        source_url = ""
        if src_anchor:
            source_name = src_anchor.get("title") or src_anchor.get_text(" ", strip=True)
            href = src_anchor.get("href")
            if href:
                source_url = urljoin(base_url, href)
        additional = self._find_first(item_soup, "additional")
        qtype = ""
        difficulty = ""
        score_rate = None
        if additional:
            for sp in self._find_all(additional, "info_spans"):
                txt = sp.get_text(" ", strip=True)
                if ("题型" in txt or "题类" in txt or ("题" in txt and "(" not in txt and "（" not in txt)) and not qtype:
                    qtype = txt.split("：")[-1].split(":")[-1].strip()
                m = re.match(r"^([^\(（]+)[\(（]([0-9.]+)[\)）]$", txt)
                if m:
                    difficulty = m.group(1).strip()
                    try:
                        score_rate = float(m.group(2))
                    except ValueError:
                        pass
            if not source_name:
                sm = re.search(r"来源\s*[：:]\s*([^\n]+)", plain_multiline(str(additional)))
                if sm:
                    source_name = sm.group(1).strip()

        keywords = []
        for kw in self._find_all(item_soup, "knowledge_list"):
            title = kw.get("title") or kw.get_text(" ", strip=True)
            if title and title not in keywords and len(title) <= 40:
                keywords.append(title)

        # 若解析节点未找到，在整题文本中查找显式解析段落
        item_plain = plain_multiline(str(item_soup))
        if not analysis_html and "解析" in item_plain:
            m = re.split(r"(?:详细解析|【解析】)\s*[:：]?", item_plain, maxsplit=1)
            if len(m) == 2 and len(m[1]) >= 10:
                analysis_html = text_to_html(m[1].split("来源")[0].split("知识点")[0].strip()[:6000])

        images = []
        for img in root_stem.find_all("img"):
            src = img.get("src") or img.get("data-src")
            if src and not src.startswith("data:"):
                full_u = urljoin(base_url, src)
                if full_u not in images:
                    images.append(full_u)
                img["src"] = full_u
        stem_html = clean_html("".join(str(c) for c in root_stem.contents)) if not stem_html else stem_html
        # 若上面已重建纯文本 stem_html，原配图用追加方式保留
        if images and not BeautifulSoup(stem_html, "html.parser").find("img"):
            stem_html += "".join(f'<p><img src="{u}" alt="题目配图"></p>' for u in images if u not in (answer_images or []))

        combined_text = source_name + " " + (page_source_context(item_plain) or "")
        year_m = re.search(r"(20\d{2})\s*年?", combined_text)
        year = int(year_m.group(1)) if year_m else None
        region = next((p for p in PROVINCES if p in combined_text), "")
        source_type = infer_source_type(source_name + " " + item_plain[:250])
        if not source_name:
            source_name = (source_url or base_url or "HTML导入")[:200]

        return {
            "content": stem_html or text_to_html(stem_plain),
            "options": options,
            "answer": answer_html,
            "analysis": analysis_html,
            "question_type": qtype or ("单项选择题" if len(options) >= 2 else "填空题"),
            "difficulty": difficulty or "中等",
            "source_name": source_name,
            "source_url": base_url or source_url,
            "detail_url": source_url,
            "year": year,
            "region": region,
            "source_type": source_type,
            "knowledge_keywords": keywords,
            "images": [u for u in images if u not in answer_images],
            "answer_images": answer_images,
            "score_rate": score_rate,
            "content_plain": plain_multiline(stem_html or text_to_html(stem_plain)),
        }


def page_source_context(text: str) -> str:
    m = re.search(r"来源\s*[：:]\s*([^\n]{0,120})", text)
    return m.group(1) if m else ""


def infer_source_type(text: str) -> str:
    if "高考" in text and ("全国" in text or "新课标" in text or "甲卷" in text or "乙卷" in text or "I卷" in text or "Ⅰ卷" in text or "Ⅱ卷" in text):
        return "全国高考真题"
    if "高考" in text and any(p in text for p in PROVINCES if p != "全国"):
        return "各省市高考真题"
    if "模拟" in text or "一模" in text or "二模" in text or "三模" in text:
        return "模拟考试"
    if "期中" in text:
        return "期中考试"
    if "期末" in text:
        return "期末考试"
    if "月考" in text:
        return "月考"
    if "专题" in text:
        return "专题训练"
    return "专题训练" if "训练" in text else "模拟考试"


def extract_inline_options(text: str) -> dict:
    """从连续文本 A. ... B. ... C. ... D. ... 中切分四个及以上选项。"""
    if not re.search(r"(?:^|\s|[\n\r])A\s*[.、．]", text):
        return {}
    matches = list(re.finditer(r"(?:^|\n|\s{2,}|(?<=[\u4e00-\u9fff）\)）]))([A-F])\s*[.、．]\s*", text))
    if len(matches) < 3:
        # 更宽松：整段按 A. B. C. D. 标记切分
        matches = list(re.finditer(r"([A-D])\s*[.、．]\s*", text))
        # 必须包含顺序 A,B,C
        labels_order = [m.group(1) for m in matches]
        if not ("A" in labels_order and "B" in labels_order and "C" in labels_order):
            return {}
    opts = {}
    expected = "ABCDEF"
    for idx, m in enumerate(matches):
        label = m.group(1)
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(text)
        # 截断选项后可能跟着的答案或解析
        val = text[m.end():end]
        val = re.split(r"(?:【答案】|参考答案|答案：|答案:|【解析】|解析：|解析:)", val)[0].strip()
        # 清理前置空格符号
        val = val.strip(" \t\r\n：:")
        if val:
            opts[label] = text_to_html(val)
    return opts if len(opts) >= 3 else {}


def parse_text_blocks(text: str, source_name="文本导入", source_type="专题训练") -> list[dict]:
    """解析 Word/PDF/OCR 纯文本题目流：按题号分段，识别 A-D、答案和解析。"""
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n").replace("\u3000", " ")
    text = re.sub(r"\n{3,}", "\n\n", text)
    lines = text.split("\n")
    blocks = []
    cur = []
    start_re = re.compile(r"^\s*(?:第\s*\d+\s*题|\d{1,3}\s*[.、．)）])\s*(.+)")
    for line in lines:
        m = start_re.match(line)
        # 排除 1.5 mol 这种小数（题号点后通常紧跟非纯小数）
        is_qstart = bool(m) and not re.match(r"^\d+\.\d+", line.strip())
        if is_qstart and cur and any(len(x.strip()) > 0 for x in cur):
            joined = "\n".join(cur)
            if len(joined.strip()) >= 8:
                blocks.append(joined)
            cur = [m.group(1)]
        else:
            cur.append(line)
    if cur and len("\n".join(cur).strip()) >= 8:
        blocks.append("\n".join(cur))

    # 若全文没有题号标记，按【答案】或答案：切段兜底
    if len(blocks) <= 1 and len(re.findall(r"(?:【答案】|答案[:：])", text)) >= 2:
        parts = re.split(r"(?=【?答案】?\s*[:：])", text)
        blocks = []
        cur_p = ""
        for p in parts:
            if re.match(r"^\s*【?答案", p):
                cur_p += p
                blocks.append(cur_p)
                cur_p = ""
            else:
                cur_p += p
        if cur_p.strip():
            blocks.append(cur_p)

    results = []
    for b in blocks:
        # 分离答案与解析
        answer = ""
        analysis = ""
        ans_split = re.split(r"(?:【答案】|参考答案\s*[:：]?|答案\s*[:：])", b, maxsplit=1)
        body_text = ans_split[0]
        if len(ans_split) > 2 or len(ans_split) == 2:
            if len(ans_split) == 2:
                tail = ans_split[1]
                an_split = re.split(r"(?:【解析】|详细解析\s*[:：]?|解析\s*[:：])", tail, maxsplit=1)
                answer = an_split[0].strip()
                if len(an_split) == 2:
                    analysis = an_split[1].strip()
                else:
                    # 有时解析在答案后面直接出现“解析”
                    analysis = ""
            # 若无独立答案但题干尾部有解析
        elif "解析：" in body_text or "【解析】" in body_text:
            p2 = re.split(r"(?:【解析】|解析\s*[:：])", body_text, maxsplit=1)
            body_text = p2[0]
            analysis = p2[1].strip()

        # 切分选项：寻找选项区域起点 A.
        opts = extract_inline_options(body_text)
        qtype = ""
        if opts:
            body_lines = body_text.split("\n")
            kept = []
            in_opts = False
            for ln in body_lines:
                if re.match(r"^\s*A\s*[.、．]\s*", ln):
                    in_opts = True
                if not in_opts and not re.match(r"^\s*[B-F]\s*[.、．]\s*", ln):
                    # 单行选项 A...B...C...D... 也去掉
                    if not (opts and re.search(r"A[.、．].{1,80}\s+B[.、．]", ln)):
                        kept.append(ln)
            body_text = "\n".join(kept).strip()
            answer_letters = "".join(sorted(set(re.findall(r"[A-D]", answer.upper()))))
            qtype = "不定项选择题" if len(answer_letters) >= 2 and len(answer.strip()) <= 10 else "单项选择题"
        else:
            # 填空/解答粗略判断
            qtype = "填空题" if ("___" in body_text or "（　　）" in body_text or "（ ）" in body_text) and len(body_text) < 180 else "综合题"

        if len(body_text.strip()) < 4 and not answer:
            continue
        results.append({
            "content": text_to_html(body_text),
            "options": opts,
            "answer": text_to_html(answer),
            "analysis": text_to_html(analysis) if analysis else "",
            "question_type": qtype,
            "source_name": source_name,
            "source_type": source_type,
            "knowledge_keywords": [],
            "images": [],
        })
    return results


def strip_label_html(html_str: str, labels) -> str:
    if not html_str:
        return ""
    soup = BeautifulSoup(html_str, "html.parser")
    for text_node in list(soup.find_all(string=True)):
        t = str(text_node).lstrip()
        for label in labels:
            if t.startswith(label):
                new_t = re.sub(r"^" + re.escape(label) + r"\s*[：:]?\s*", "", t, count=1)
                text_node.replace_with(new_t)
                return clean_html(str(soup))
    return clean_html(html_str)


class GenericAdapter(QuestionAdapter):
    name = "generic"


class ZujuanAdapter(QuestionAdapter):
    name = "zujuan"

    def build_list_url(self, knowledge_id: str, *, question_type_code: str = "", difficulty_code: str = "", year=None, order="o2", page=1) -> str:
        """移植自附件 UrlBuilder，改为化学前缀 gzhx；题型码必须显式配置（数学的 2701 等码不用于化学）。"""
        subject_code = self.config.get("subject_code") or "gzhx"
        if subject_code not in ("gzhx",):
            if not re.fullmatch(r"[a-z]{3,6}", subject_code):
                raise ValueError("非法学科前缀")
        order = order if order in ("o0", "o1", "o2") else "o2"
        kid = re.sub(r"^zsd", "", str(knowledge_id).strip())
        if not re.fullmatch(r"\d+", kid):
            raise ValueError("知识点 ID 应为数字或 zsd+数字（可在页面链接中获取）")
        parts = []
        if question_type_code:
            if not re.fullmatch(r"qt\d{4,6}(?:0[123])?", question_type_code):
                raise ValueError("题型码格式不正确，应类似 qtXXXX（从目标化学页面链接中复制）")
            parts.append(question_type_code)
        if difficulty_code:
            if not re.fullmatch(r"d[1-5]", difficulty_code):
                raise ValueError("难度码应为 d1~d5")
            parts.append(difficulty_code)
        if year:
            y = int(year)
            if y != -1 and not (2000 <= y <= 2100):
                raise ValueError("年份应为 2000~2100 或 -1（更早）")
            parts.append(f"y{y}")
        parts.append(f"{order}p{int(page)}" if int(page) > 1 else order)
        return f"https://zujuan.xkw.com/{subject_code}/zsd{kid}/" + "".join(parts) + "/"


class ZxxkAdapter(QuestionAdapter):
    name = "zxxk"

    def __init__(self, config=None):
        super().__init__(config)
        if not config or "selectors" not in config:
            self.selectors["question_item"] = [".question-item", ".ques-item", ".exam-item", ".tk-item", ".item-question", "div[class*='questionItem']"]
            self.selectors["question_content"] = [".stem-txt", ".question-stem", ".stem", ".content-txt", ".ques-content", "div[class*='stem']"]
            self.selectors["answer_block"] = [".answer-txt", ".answer-content", ".answer", "div[class*='answer']"]
            self.selectors["analysis_block"] = [".analysis-txt", ".analysis-content", ".analysis", "div[class*='analysis']"]


ADAPTERS = {"generic": GenericAdapter, "zujuan": ZujuanAdapter, "zxxk": ZxxkAdapter}


def get_adapter(name: str, config: dict | None = None) -> QuestionAdapter:
    cls = ADAPTERS.get(name or "generic", GenericAdapter)
    return cls(config)
