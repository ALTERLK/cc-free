"""Small but real Word / Excel / PowerPoint / PDF / PNG files, written by hand (no library), for the preview tests.
    python docfixtures.py <folder>   writes report.docx, data.xlsx, deck.pptx, paper.pdf, chart.png, page.html, notes.md, table.csv"""
import base64
import os
import sys
import zipfile

CT = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
def _png(w=48, h=32):
    import struct
    import zlib

    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
    rows = b"".join(b"\x00" + b"".join(bytes((40 + 4 * x, 120, 200 - 5 * y)) for x in range(w)) for y in range(h))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


PNG = _png()
W_NS = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" ' \
       'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" ' \
       'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" ' \
       'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" ' \
       'xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture"'


def _zip(path, parts):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in parts.items():
            z.writestr(name, data)


def docx(path, title="季度报告", evil=False):
    body = (
        '<w:p><w:pPr><w:pStyle w:val="Title"/></w:pPr><w:r><w:t>%s</w:t></w:r></w:p>' % title
        + '<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>一、概况</w:t></w:r></w:p>'
        + '<w:p><w:r><w:t xml:space="preserve">普通文字，</w:t></w:r><w:r><w:rPr><w:b/></w:rPr><w:t>加粗</w:t></w:r>'
          '<w:r><w:rPr><w:i/><w:color w:val="C00000"/></w:rPr><w:t>红色斜体</w:t></w:r>'
          '<w:r><w:t>&lt;script&gt;alert(1)&lt;/script&gt;</w:t></w:r></w:p>'
        + '<w:p><w:pPr><w:numPr><w:ilvl w:val="0"/><w:numId w:val="1"/></w:numPr></w:pPr><w:r><w:t>要点一</w:t></w:r></w:p>'
        + '<w:p><w:pPr><w:numPr><w:ilvl w:val="0"/><w:numId w:val="1"/></w:numPr></w:pPr><w:r><w:t>要点二</w:t></w:r></w:p>'
        + '<w:tbl><w:tr><w:tc><w:p><w:r><w:t>项目</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>金额</w:t></w:r></w:p></w:tc></w:tr>'
          '<w:tr><w:tc><w:p><w:r><w:t>收入</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>1,200</w:t></w:r></w:p></w:tc></w:tr></w:tbl>'
        + '<w:p><w:r><w:drawing><wp:inline><a:graphic><a:graphicData><pic:pic><pic:blipFill><a:blip r:embed="rIdImg1"/>'
          '</pic:blipFill></pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing></w:r></w:p>'
        + '<w:p><w:r><w:br w:type="page"/></w:r><w:r><w:t>第二页</w:t></w:r></w:p>')
    doc = CT + ('<!DOCTYPE x [<!ENTITY a "aaaa">]>' if evil else "") + '<w:document %s><w:body>%s</w:body></w:document>' % (W_NS, body)
    styles = CT + ('<w:styles %s><w:style w:type="paragraph" w:styleId="Title"><w:name w:val="Title"/></w:style>'
                   '<w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/></w:style></w:styles>' % W_NS)
    numbering = CT + ('<w:numbering %s><w:abstractNum w:abstractNumId="0"><w:lvl w:ilvl="0"><w:numFmt w:val="bullet"/></w:lvl>'
                      '</w:abstractNum><w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num></w:numbering>' % W_NS)
    rels = CT + ('<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                 '<Relationship Id="rIdImg1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" '
                 'Target="media/image1.png"/></Relationships>')
    _zip(path, {"[Content_Types].xml": CT + '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>',
                "word/document.xml": doc, "word/styles.xml": styles, "word/numbering.xml": numbering,
                "word/_rels/document.xml.rels": rels, "word/media/image1.png": PNG})


def xlsx(path):
    ns = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" ' \
         'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
    wb = CT + '<workbook %s><sheets><sheet name="汇总" sheetId="1" r:id="rId1"/><sheet name="明细" sheetId="2" r:id="rId2"/></sheets></workbook>' % ns
    rels = CT + ('<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                 '<Relationship Id="rId1" Type="x" Target="worksheets/sheet1.xml"/>'
                 '<Relationship Id="rId2" Type="x" Target="/xl/worksheets/sheet2.xml"/></Relationships>')
    ss = CT + '<sst %s><si><t>城市</t></si><si><t>人数</t></si><si><r><t>北</t></r><r><t>京</t></r></si></sst>' % ns
    s1 = CT + ('<worksheet %s><sheetData><row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c></row>'
               '<row r="2"><c r="A2" t="s"><v>2</v></c><c r="B2"><v>2189</v></c><c r="D2" t="b"><v>1</v></c></row>'
               '<row r="3"><c r="A3" t="inlineStr"><is><t>上海</t></is></c><c r="B3"><v>0.30000000000000004</v></c></row>'
               '</sheetData></worksheet>' % ns)
    s2 = CT + '<worksheet %s><sheetData/></worksheet>' % ns
    _zip(path, {"[Content_Types].xml": CT + "<Types/>", "xl/workbook.xml": wb, "xl/_rels/workbook.xml.rels": rels,
                "xl/sharedStrings.xml": ss, "xl/worksheets/sheet1.xml": s1, "xl/worksheets/sheet2.xml": s2})


def pptx(path):
    ns = 'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" ' \
         'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" ' \
         'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
    pres = CT + '<p:presentation %s><p:sldIdLst><p:sldId id="256" r:id="rId2"/><p:sldId id="257" r:id="rId3"/></p:sldIdLst></p:presentation>' % ns
    rels = CT + ('<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                 '<Relationship Id="rId2" Type="x" Target="slides/slide1.xml"/><Relationship Id="rId3" Type="x" Target="slides/slide2.xml"/>'
                 '</Relationships>')

    def slide(title, lines, pic=False):
        sp = ('<p:sp><p:nvSpPr><p:cNvPr id="2" name="t"/><p:cNvSpPr/><p:nvPr><p:ph type="title"/></p:nvPr></p:nvSpPr>'
              '<p:txBody><a:p><a:r><a:t>%s</a:t></a:r></a:p></p:txBody></p:sp>' % title)
        sp += '<p:sp><p:nvSpPr><p:cNvPr id="3" name="b"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr><p:txBody>%s</p:txBody></p:sp>' % "".join(
            "<a:p><a:r><a:t>%s</a:t></a:r></a:p>" % x for x in lines)
        if pic:
            sp += '<p:pic><p:blipFill><a:blip r:embed="rIdP"/></p:blipFill></p:pic>'
        return CT + "<p:sld %s><p:cSld><p:spTree>%s</p:spTree></p:cSld></p:sld>" % (ns, sp)
    srels = CT + ('<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                  '<Relationship Id="rIdP" Type="x" Target="../media/image1.png"/></Relationships>')
    _zip(path, {"[Content_Types].xml": CT + "<Types/>", "ppt/presentation.xml": pres, "ppt/_rels/presentation.xml.rels": rels,
                "ppt/slides/slide1.xml": slide("开场", ["第一点", "第二点"], pic=True), "ppt/slides/_rels/slide1.xml.rels": srels,
                "ppt/slides/slide2.xml": slide("结论", ["谢谢"]), "ppt/media/image1.png": PNG})


def pdf(path, text="Hello cc-free PDF"):
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 144] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>"]
    stream = "BT /F1 18 Tf 20 70 Td (%s) Tj ET" % text
    objs.append("<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream))
    objs.append("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    out, offs = "%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offs.append(len(out))
        out += "%d 0 obj\n%s\nendobj\n" % (i, o)
    xref = len(out)
    out += "xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1) + "".join("%010d 00000 n \n" % x for x in offs)
    out += "trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    with open(path, "wb") as f:
        f.write(out.encode("latin-1"))


def all_in(folder):
    os.makedirs(folder, exist_ok=True)
    docx(os.path.join(folder, "report.docx"))
    xlsx(os.path.join(folder, "data.xlsx"))
    pptx(os.path.join(folder, "deck.pptx"))
    pdf(os.path.join(folder, "paper.pdf"))
    with open(os.path.join(folder, "chart.png"), "wb") as f:
        f.write(PNG)
    with open(os.path.join(folder, "page.html"), "w", encoding="utf-8") as f:
        f.write("<!doctype html><meta charset=utf-8><h1>网页</h1><p id=x>…</p><script>document.getElementById('x').textContent="
                "'脚本运行了；能读到 cookie 吗：' + (function(){try{return document.cookie||'空'}catch(e){return '不能（'+e.name+'）'}})()</script>")
    with open(os.path.join(folder, "notes.md"), "w", encoding="utf-8") as f:
        f.write("# 笔记\n\n- 一\n- 二\n\n**粗体** 和 `代码`\n")
    with open(os.path.join(folder, "table.csv"), "w", encoding="utf-8") as f:
        f.write("名字,分数\n甲,90\n乙,85\n")


if __name__ == "__main__":
    all_in(sys.argv[1])
    print("ok")
