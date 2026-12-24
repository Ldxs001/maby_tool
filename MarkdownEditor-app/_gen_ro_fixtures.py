# -*- coding: utf-8 -*-
# 生成只读查看器测试夹具（确定性、可重复运行）：sample.docx / 2 页 sample.pdf /
# 含脚本的 sample.svg / dummy sample.doc；表格类由 _gen_ro_sheets.cjs 生成。
import io
import os
import shutil
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "_test_ro_fixtures")
os.makedirs(OUT, exist_ok=True)


def make_docx(path):
    ct = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
          '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
          '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
          '<Default Extension="xml" ContentType="application/xml"/>'
          '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
          '</Types>')
    rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
            '</Relationships>')
    doc = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
           '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
           '<w:body>'
           '<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>只读测试文档</w:t></w:r></w:p>'
           '<w:p><w:r><w:t>Hello read-only docx.</w:t></w:r></w:p>'
           '<w:tbl>'
           '<w:tr><w:tc><w:p><w:r><w:t>甲</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>乙</w:t></w:r></w:p></w:tc></w:tr>'
           '<w:tr><w:tc><w:p><w:r><w:t>1</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>2</w:t></w:r></w:p></w:tc></w:tr>'
           '</w:tbl>'
           '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/></w:sectPr>'
           '</w:body></w:document>')
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", ct)
        z.writestr("_rels/.rels", rels)
        z.writestr("word/document.xml", doc)


def make_pdf(path, pages=2):
    # 极简两页 PDF（Helvetica 文本），足够 pdf.js 解析、计页与渲染
    objs = []
    # 1 catalog, 2 pages tree
    objs.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    kids = " ".join("%d 0 R" % (3 + i * 2) for i in range(pages))
    objs.append(("<< /Type /Pages /Kids [%s] /Count %d >>" % (kids, pages)).encode())
    font_id = 3 + pages * 2
    for i in range(pages):
        page_id = 3 + i * 2
        cnt_id = page_id + 1
        objs.append(("<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 400] "
                     "/Contents %d 0 R /Resources << /Font << /F1 %d 0 R >> >> >>"
                     % (cnt_id, font_id)).encode())
        stream = ("BT /F1 18 Tf 40 340 Td (ReadOnly PDF Page %d) Tj ET" % (i + 1)).encode()
        objs.append((b"<< /Length %d >>\nstream\n" % len(stream)) + stream + b"\nendstream")
    objs.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    buf = io.BytesIO()
    buf.write(b"%PDF-1.4\n")
    offs = []
    for i, o in enumerate(objs):
        offs.append(buf.tell())
        buf.write(("%d 0 obj\n" % (i + 1)).encode())
        buf.write(o)
        buf.write(b"\nendobj\n")
    xref = buf.tell()
    buf.write(("xref\n0 %d\n" % (len(objs) + 1)).encode())
    buf.write(b"0000000000 65535 f \n")
    for off in offs:
        buf.write(("%010d 00000 n \n" % off).encode())
    buf.write(("trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n"
               % (len(objs) + 1, xref)).encode())
    with open(path, "wb") as f:
        f.write(buf.getvalue())


def main():
    make_docx(os.path.join(OUT, "sample.docx"))
    make_pdf(os.path.join(OUT, "sample.pdf"), 2)
    with open(os.path.join(OUT, "sample.svg"), "w", encoding="utf-8") as f:
        f.write('<svg xmlns="http://www.w3.org/2000/svg" width="120" height="80" '
                'onload="window.__roSvgPwn=1">'
                '<script>window.__roSvgPwn=1;</script>'
                '<rect width="120" height="80" fill="#4a6cf7"/>'
                '<text x="10" y="45" fill="#fff" font-size="14">SVG 只读</text></svg>')
    with open(os.path.join(OUT, "sample.doc"), "wb") as f:
        f.write(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 64)
    src_png = os.path.join(HERE, "_tmp_slice_fixture", "small.png")
    if os.path.exists(src_png):
        shutil.copy2(src_png, os.path.join(OUT, "sample.png"))
    print("fixtures ->", OUT)


if __name__ == "__main__":
    main()
