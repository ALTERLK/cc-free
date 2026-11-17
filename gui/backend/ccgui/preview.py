"""G10+: file previews (like Claude's): the files a turn made (Word, PDF, Excel, PowerPoint, pictures, web pages, Markdown,
CSV) show as cards under the answer; a click shows the file in the right panel.

Nothing is downloaded or installed: PDF, pictures and web pages are shown by the browser itself (served raw, a web page in
a sandboxed frame); Word / Excel / PowerPoint files are zip archives of XML and are turned into plain HTML here (text,
headings, lists, tables, pictures - not the exact layout); every bit of their text is escaped, so a document can never
put markup or script into the page.

Only files inside the conversation's folder (or a folder it was given) are served, never a key-like name, never through
a link; a whole document is read at most MAX_BYTES."""
import csv
import html
import io
import os
import re
import stat
import time
import zipfile
import xml.etree.ElementTree as ET

from .filepick import SECRET_NAME, SKIP_DIRS

MAX_BYTES = 50 * 1024 * 1024          # a file bigger than this is not previewed (it can still be opened in its own app)
MAX_PART = 30 * 1024 * 1024           # one XML part of a document
MAX_IMAGES = 8 * 1024 * 1024          # pictures inside one document, together
MAX_TEXT = 400 * 1024                 # text / code / Markdown shown
MAX_ROWS, MAX_COLS = 500, 60          # a sheet / CSV
KINDS = {
    "pdf": ("pdf",), "docx": ("docx",), "xlsx": ("xlsx", "xlsm"), "pptx": ("pptx",),
    "image": ("png", "jpg", "jpeg", "gif", "webp", "bmp", "svg", "ico"),
    "html": ("html", "htm"), "markdown": ("md", "markdown"), "csv": ("csv", "tsv"),
    "text": ("txt", "log", "json", "yaml", "yml", "toml", "ini", "cfg", "xml", "py", "js", "ts", "tsx", "jsx", "css", "java",
             "c", "h", "cpp", "hpp", "cs", "go", "rs", "rb", "php", "sh", "ps1", "bat", "sql", "r", "kt", "swift", "lua", "tex"),
}
EXT_KIND = {e: k for k, es in KINDS.items() for e in es}
CARD_KINDS = ("pdf", "docx", "xlsx", "pptx", "image", "html", "markdown", "csv")   # shown as cards after a turn
LABEL = {"pdf": "PDF", "docx": "Word 文档", "xlsx": "Excel 表格", "pptx": "PowerPoint 演示文稿", "image": "图片", "html": "网页",
         "markdown": "Markdown", "csv": "CSV 表格", "text": "文本"}
MIME = {"pdf": "application/pdf", "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "gif": "image/gif",
        "webp": "image/webp", "bmp": "image/bmp", "svg": "image/svg+xml", "ico": "image/x-icon", "html": "text/html; charset=utf-8",
        "htm": "text/html; charset=utf-8"}
# what "用默认程序打开" may start: documents and media only, never anything that runs
OPENABLE = set(KINDS["pdf"] + KINDS["docx"] + KINDS["xlsx"] + KINDS["pptx"] + KINDS["image"] + KINDS["html"] + KINDS["markdown"]
               + KINDS["csv"] + ("txt", "log", "json", "xml", "doc", "xls", "ppt", "rtf", "odt", "ods", "odp", "mp3", "mp4", "wav"))
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
S = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
PR = "{http://schemas.openxmlformats.org/package/2006/relationships}"
CARD_SKIP = SKIP_DIRS - {"dist", "build", "target", "out"}   # documents are often written to out/ or build/
DANGER = re.compile(rb"<!DOCTYPE|<!ENTITY", re.I)


class PreviewError(Exception):
    def __init__(self, code, message, status=400):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


def kind_of(path):
    return EXT_KIND.get(os.path.splitext(str(path))[1].lower().lstrip("."))


def ext_of(path):
    return os.path.splitext(str(path))[1].lower().lstrip(".")


def _inside(full, root):
    try:
        return os.path.commonpath([os.path.normcase(full), os.path.normcase(root)]) == os.path.normcase(root)
    except ValueError:                        # another drive
        return False


def resolve(roots, path):
    """The real file `path` (relative to the first root, or absolute) names, if it is a regular file inside one of `roots`,
    not key-like and not reached through a link. -> absolute path; PreviewError otherwise."""
    if not isinstance(path, str) or not path.strip() or "\x00" in path or len(path) > 1000:
        raise PreviewError("bad_path", "路径不对")
    raw = [os.path.abspath(r) for r in roots if r]
    roots = [os.path.realpath(r) for r in raw]
    if not roots:
        raise PreviewError("no_root", "这个对话没有工作目录", 404)
    p = path.strip().strip('"')
    full = os.path.abspath(p if os.path.isabs(p) else os.path.join(roots[0], p))
    # links ABOVE a root are not the project's (macOS: /var and /tmp are links to /private/...): spell the root's part
    # the real way, so the check below only sees links inside the project
    for a, r in zip(raw, roots):
        if a != r and _inside(full, a):
            full = os.path.normpath(os.path.join(r, os.path.relpath(full, a)))
            break
    if SECRET_NAME.search(os.path.basename(full)):
        raise PreviewError("secret", "密钥类文件不预览", 403)
    if os.path.realpath(full) != full and os.path.normcase(os.path.realpath(full)) != os.path.normcase(full):
        raise PreviewError("link", "不预览链接（快捷方式 / 符号链接）指向的文件", 403)
    if not any(_inside(full, r) for r in roots):
        raise PreviewError("outside", "只能预览这个对话工作目录里的文件", 403)
    try:
        st = os.stat(full)
    except OSError:
        raise PreviewError("missing", "文件不在了：%s" % os.path.basename(full), 404)
    if not stat.S_ISREG(st.st_mode):
        raise PreviewError("not_file", "这不是文件", 400)
    return full


def info(full, root=None):
    st = os.stat(full)
    k = kind_of(full)
    rel = full
    for base in ((os.path.realpath(root), os.path.abspath(root)) if root else ()):   # macOS: /var, /tmp are links
        if _inside(full, base):
            rel = os.path.relpath(full, base).replace("\\", "/")
            break
    return {"path": rel, "name": os.path.basename(full), "kind": k, "label": LABEL.get(k, "文件"), "size": st.st_size,
            "mtime": int(st.st_mtime * 1000), "openable": ext_of(full) in OPENABLE}


def recent(root, since, limit=8, max_entries=20000, max_depth=6):
    """Card-worthy files (CARD_KINDS) in `root` changed at or after `since` (epoch s), newest first: what a turn made."""
    out, seen, stack = [], 0, [(root, 0)]
    while stack and seen < max_entries:
        d, depth = stack.pop()
        try:
            it = os.scandir(d)
        except OSError:
            continue
        with it:
            for e in it:
                seen += 1
                try:
                    if e.is_symlink() or e.name.startswith("."):
                        continue
                    if e.is_dir(follow_symlinks=False):
                        if e.name not in CARD_SKIP and e.name.lower() not in CARD_SKIP and depth + 1 < max_depth:
                            stack.append((e.path, depth + 1))
                        continue
                    if kind_of(e.name) not in CARD_KINDS or SECRET_NAME.search(e.name):
                        continue
                    st = e.stat(follow_symlinks=False)
                    if st.st_mtime >= since and st.st_size > 0:
                        out.append((st.st_mtime, e.path))
                except OSError:
                    continue
    out.sort(reverse=True)
    res = []
    for _, p in out[:limit]:
        try:
            res.append(info(p, root))
        except OSError:
            pass
    return res


# ---------------------------------------------------------------------------------------------------- the conversions
def _xml(z, name):
    try:
        zi = z.getinfo(name)
    except KeyError:
        return None
    if zi.file_size > MAX_PART:
        raise PreviewError("too_big", "文档里的一部分太大（%s），不预览" % name, 413)
    data = z.read(zi)
    if DANGER.search(data[:4096]):
        raise PreviewError("bad_doc", "文档里有不安全的 XML 声明，不预览", 422)
    try:
        return ET.fromstring(data)
    except ET.ParseError:
        raise PreviewError("bad_doc", "文档坏了（%s 读不出来）" % name, 422)


def _rels(z, part):
    """{rId: target path inside the zip (or the external URL)} of a part."""
    d, f = part.rsplit("/", 1) if "/" in part else ("", part)
    root = _xml(z, (d + "/" if d else "") + "_rels/" + f + ".rels")
    out = {}
    if root is None:
        return out
    for r in root.iter(PR + "Relationship"):
        t = r.get("Target") or ""
        if r.get("TargetMode") == "External":
            out[r.get("Id")] = ("ext", t)
            continue
        parts = (t.lstrip("/") if t.startswith("/") else (d + "/" + t if d else t)).split("/")
        norm = []
        for x in parts:
            if x == "..":
                if norm:
                    norm.pop()
            elif x not in ("", "."):
                norm.append(x)
        out[r.get("Id")] = ("in", "/".join(norm))
    return out


class _Pics:
    """Pictures of one document as data: URIs, at most MAX_IMAGES together."""
    IMG = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "gif": "image/gif", "bmp": "image/bmp", "webp": "image/webp"}

    def __init__(self, z):
        self.z, self.left, self.cache = z, MAX_IMAGES, {}

    def uri(self, name):
        if name in self.cache:
            return self.cache[name]
        mime = self.IMG.get(ext_of(name))
        out = None
        try:
            zi = self.z.getinfo(name)
            if mime and zi.file_size <= self.left:
                import base64
                self.left -= zi.file_size
                out = "data:%s;base64,%s" % (mime, base64.b64encode(self.z.read(zi)).decode("ascii"))
        except KeyError:
            pass
        self.cache[name] = out
        return out


def _open_zip(full):
    if os.path.getsize(full) > MAX_BYTES:
        raise PreviewError("too_big", "文件超过 %d MB，不预览：可以用它自己的程序打开" % (MAX_BYTES // 1048576), 413)
    try:
        return zipfile.ZipFile(full)
    except (zipfile.BadZipFile, OSError):
        raise PreviewError("bad_doc", "打不开这个文件（不是有效的 Office 文档，或者正被别的程序占用）", 422)


def docx_html(full):
    """Word -> HTML: headings, paragraphs (bold / italic / underline / strike / colour), lists, tables, pictures, line and
    page breaks. Layout, fonts and headers / footers are left out."""
    with _open_zip(full) as z:
        doc = _xml(z, "word/document.xml")
        if doc is None:
            raise PreviewError("bad_doc", "这不是 Word 文档（没有 word/document.xml）", 422)
        styles, lists = {}, {}
        st = _xml(z, "word/styles.xml")
        if st is not None:
            for s in st.iter(W + "style"):
                n = s.find(W + "name")
                styles[s.get(W + "styleId")] = (n.get(W + "val") if n is not None else "").lower()
        num = _xml(z, "word/numbering.xml")
        if num is not None:
            absfmt = {}
            for an in num.iter(W + "abstractNum"):
                lvl = an.find(W + "lvl")
                f = lvl.find(W + "numFmt") if lvl is not None else None
                absfmt[an.get(W + "abstractNumId")] = f.get(W + "val") if f is not None else "bullet"
            for n in num.iter(W + "num"):
                a = n.find(W + "abstractNumId")
                lists[n.get(W + "numId")] = absfmt.get(a.get(W + "val") if a is not None else None, "bullet")
        rels, pics = _rels(z, "word/document.xml"), _Pics(z)
        body = doc.find(W + "body")
        out = []
        open_list = [None]

        def close_list():
            if open_list[0]:
                out.append("</%s>" % open_list[0])
                open_list[0] = None

        def runs(p):
            buf = []
            for r in p.iter():
                if r.tag == W + "r":
                    rp = r.find(W + "rPr")
                    on = lambda t: rp is not None and rp.find(W + t) is not None and (rp.find(W + t).get(W + "val") or "true") not in ("0", "false", "none")  # noqa: E731
                    txt = []
                    for c in r:
                        if c.tag == W + "t":
                            txt.append(html.escape(c.text or ""))
                        elif c.tag == W + "tab":
                            txt.append("&emsp;")
                        elif c.tag == W + "br":
                            txt.append('<hr class="pv-pb">' if c.get(W + "type") == "page" else "<br>")
                        elif c.tag in (W + "drawing", W + "pict"):
                            for b in c.iter(A + "blip"):
                                rel = rels.get(b.get(R + "embed"))
                                u = pics.uri(rel[1]) if rel and rel[0] == "in" else None
                                if u:
                                    txt.append('<img class="pv-img" alt="" src="%s">' % u)
                    s = "".join(txt)
                    if not s:
                        continue
                    if on("b"):
                        s = "<b>%s</b>" % s
                    if on("i"):
                        s = "<i>%s</i>" % s
                    if on("u"):
                        s = "<u>%s</u>" % s
                    if on("strike"):
                        s = "<s>%s</s>" % s
                    col = rp.find(W + "color") if rp is not None else None
                    if col is not None and re.match(r"^[0-9A-Fa-f]{6}$", col.get(W + "val") or "") and (col.get(W + "val") or "").lower() != "000000":
                        s = '<span style="color:#%s">%s</span>' % (col.get(W + "val"), s)
                    buf.append(s)
            return "".join(buf)

        def para(p, in_cell=False):
            pp = p.find(W + "pPr")
            sid = pp.find(W + "pStyle").get(W + "val") if pp is not None and pp.find(W + "pStyle") is not None else ""
            sname = styles.get(sid, sid.lower())
            numpr = pp.find(W + "numPr") if pp is not None else None
            jc = pp.find(W + "jc").get(W + "val") if pp is not None and pp.find(W + "jc") is not None else ""
            align = ' style="text-align:%s"' % {"center": "center", "right": "right", "end": "right", "both": "justify"}[jc] \
                if jc in ("center", "right", "end", "both") else ""
            text = runs(p)
            m = re.match(r"^heading (\d)$", sname) or re.match(r"^(\d)$", sid if sname in ("", sid.lower()) and sid.isdigit() else "")
            if not in_cell and numpr is not None and sname != "title" and not m:
                nid = numpr.find(W + "numId")
                tag = "ul" if lists.get(nid.get(W + "val") if nid is not None else None, "bullet") in ("bullet", "none") else "ol"
                if open_list[0] != tag:
                    close_list()
                    out.append("<%s>" % tag)
                    open_list[0] = tag
                out.append("<li%s>%s</li>" % (align, text))
                return
            if not in_cell:
                close_list()
            if sname == "title":
                out.append('<h1 class="pv-title"%s>%s</h1>' % (align, text))
            elif sname == "subtitle":
                out.append('<p class="pv-sub"%s>%s</p>' % (align, text))
            elif m:
                lv = min(6, max(1, int(m.group(1))))
                out.append("<h%d%s>%s</h%d>" % (lv + 1 if lv < 6 else 6, align, text, lv + 1 if lv < 6 else 6))
            else:
                out.append("<p%s>%s</p>" % (align, text or "&nbsp;"))

        def table(t):
            close_list()
            out.append('<table class="pv-table">')
            for tr in t.findall(W + "tr"):
                out.append("<tr>")
                for tc in tr.findall(W + "tc"):
                    pr = tc.find(W + "tcPr")
                    vm = pr.find(W + "vMerge") if pr is not None else None
                    if vm is not None and vm.get(W + "val") != "restart":
                        continue
                    gs = pr.find(W + "gridSpan") if pr is not None else None
                    span = ' colspan="%d"' % int(gs.get(W + "val")) if gs is not None and (gs.get(W + "val") or "").isdigit() else ""
                    out.append("<td%s>" % span)
                    for c in tc:
                        if c.tag == W + "p":
                            para(c, in_cell=True)
                        elif c.tag == W + "tbl":
                            table(c)
                    out.append("</td>")
                out.append("</tr>")
            out.append("</table>")

        for c in list(body) if body is not None else []:
            if c.tag == W + "p":
                para(c)
            elif c.tag == W + "tbl":
                table(c)
            elif c.tag == W + "sdt":
                for p in c.iter(W + "p"):
                    para(p)
        close_list()
        return "".join(out)


def _col(ref):
    n = 0
    for ch in re.match(r"^([A-Z]+)", ref or "A").group(1):
        n = n * 26 + ord(ch) - 64
    return n - 1


def xlsx_sheets(full):
    """Excel -> [{name, rows: [[text]], more_rows, more_cols}] (the values Excel saved; formulas are not worked out)."""
    with _open_zip(full) as z:
        wb = _xml(z, "xl/workbook.xml")
        if wb is None:
            raise PreviewError("bad_doc", "这不是 Excel 文件（没有 xl/workbook.xml）", 422)
        rels = _rels(z, "xl/workbook.xml")
        shared = []
        ss = _xml(z, "xl/sharedStrings.xml")
        if ss is not None:
            for si in ss.findall(S + "si"):
                shared.append("".join(t.text or "" for t in si.iter(S + "t")))
        out = []
        for sh in wb.iter(S + "sheet"):
            rel = rels.get(sh.get(R + "id"))
            if not rel or rel[0] != "in":
                continue
            ws = _xml(z, rel[1])
            if ws is None:
                continue
            grid, more_r, more_c = {}, False, False
            for row in ws.iter(S + "row"):
                try:
                    ri = int(row.get("r") or 0) - 1
                except ValueError:
                    continue
                if ri >= MAX_ROWS:
                    more_r = True
                    break
                for c in row.findall(S + "c"):
                    ci = _col(c.get("r"))
                    if ci >= MAX_COLS:
                        more_c = True
                        continue
                    t, v = c.get("t"), c.find(S + "v")
                    if t == "s" and v is not None and (v.text or "").isdigit():
                        val = shared[int(v.text)] if int(v.text) < len(shared) else ""
                    elif t == "inlineStr":
                        val = "".join(x.text or "" for x in c.iter(S + "t"))
                    elif t == "b" and v is not None:
                        val = "TRUE" if v.text == "1" else "FALSE"
                    else:
                        val = (v.text or "") if v is not None else ""
                        if re.match(r"^-?\d+\.\d{9,}$", val):
                            val = ("%.6f" % float(val)).rstrip("0").rstrip(".")
                    if val != "":
                        grid.setdefault(ri, {})[ci] = val[:2000]
            if grid:
                nr, nc = max(grid) + 1, max(max(r) for r in grid.values()) + 1
                rows = [[grid.get(r, {}).get(c, "") for c in range(nc)] for r in range(nr)]
            else:
                rows = []
            out.append({"name": sh.get("name") or "Sheet", "rows": rows, "more_rows": more_r, "more_cols": more_c})
        return out


def pptx_slides(full):
    """PowerPoint -> [{title, lines: [text], images: [data URI]}] in slide order."""
    with _open_zip(full) as z:
        pres = _xml(z, "ppt/presentation.xml")
        if pres is None:
            raise PreviewError("bad_doc", "这不是 PowerPoint 文件（没有 ppt/presentation.xml）", 422)
        rels, pics = _rels(z, "ppt/presentation.xml"), _Pics(z)
        lst = pres.find(P + "sldIdLst")
        out = []
        for sid in (lst if lst is not None else []):
            rel = rels.get(sid.get(R + "id"))
            if not rel or rel[0] != "in":
                continue
            sl = _xml(z, rel[1])
            if sl is None:
                continue
            srels = _rels(z, rel[1])
            title, lines, imgs = "", [], []
            for sp in sl.iter(P + "sp"):
                ph = sp.find(P + "nvSpPr/" + P + "nvPr/" + P + "ph")
                paras = []
                for p in sp.iter(A + "p"):
                    t = "".join(x.text or "" for x in p.iter(A + "t")).strip()
                    if t:
                        paras.append(t)
                if not paras:
                    continue
                if ph is not None and ph.get("type") in ("title", "ctrTitle") and not title:
                    title = " ".join(paras)
                else:
                    lines += paras
            for b in sl.iter(A + "blip"):
                r = srels.get(b.get(R + "embed"))
                u = pics.uri(r[1]) if r and r[0] == "in" else None
                if u:
                    imgs.append(u)
            out.append({"title": title[:300], "lines": [x[:1000] for x in lines[:60]], "images": imgs[:6]})
        return out


def _text(full):
    with open(full, "rb") as f:
        raw = f.read(MAX_TEXT + 1)
    more = len(raw) > MAX_TEXT
    raw = raw[:MAX_TEXT]
    if b"\x00" in raw[:8000]:
        raise PreviewError("binary", "这不是文本文件", 415)
    for enc in ("utf-8-sig", "gb18030"):
        try:
            return raw.decode(enc), more
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace"), more


def csv_rows(full):
    text, more = _text(full)
    try:
        dialect = csv.Sniffer().sniff(text[:4000], delimiters=",\t;|") if not full.lower().endswith(".tsv") else csv.excel_tab
    except csv.Error:
        dialect = csv.excel
    rows = []
    for i, r in enumerate(csv.reader(io.StringIO(text), dialect)):
        if i >= MAX_ROWS:
            more = True
            break
        rows.append([c[:2000] for c in r[:MAX_COLS]])
    return rows, more


def build(full, root=None):
    """The preview of one file: info + what the page needs to show it."""
    out = info(full, root)
    k = out["kind"]
    if k is None:
        raise PreviewError("no_preview", "这种文件（.%s）还不能预览" % (ext_of(full) or "?"), 415)
    t0 = time.time()
    if k in ("pdf", "image", "html"):
        out["raw"] = True                                 # the page fetches /raw itself
    elif k == "docx":
        out["html"] = docx_html(full)
    elif k == "xlsx":
        out["sheets"] = xlsx_sheets(full)
    elif k == "pptx":
        out["slides"] = pptx_slides(full)
    elif k == "csv":
        out["rows"], out["more"] = csv_rows(full)
    else:
        out["text"], out["more"] = _text(full)
    out["ms"] = int((time.time() - t0) * 1000)
    return out


def raw(full):
    """(bytes, content type) of a PDF / picture / web page, for the browser to show."""
    k = kind_of(full)
    if k not in ("pdf", "image", "html"):
        raise PreviewError("no_raw", "这种文件不直接显示", 415)
    if os.path.getsize(full) > MAX_BYTES:
        raise PreviewError("too_big", "文件超过 %d MB，不预览" % (MAX_BYTES // 1048576), 413)
    with open(full, "rb") as f:
        return f.read(), MIME.get(ext_of(full), "application/octet-stream")
