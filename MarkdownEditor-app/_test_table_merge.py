# -*- coding: utf-8 -*-
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 wUwproject. Licensed under GNU AGPL v3 (or later).
"""v3.3.0 表格合并单元格 {r1,c1:r2,c2}：四条出口逐条断言 + fail-closed + 老表格零回归。

出口清单（先枚举，再逐条断言；任一条不验即视为漏验）：
  1 预览 DOM（Playwright 真浏览器，colspan/rowspan/被覆盖格/内容归属）
  2 导出 HTML（build_standalone_html 透传属性）
  3 打印 / 分页（/api/export-paged 产物 + Paged.js 渲染后表结构仍在）
  4 Word（docx_export.build_docx → w:gridSpan / w:vMerge / 文本只出现一次 / 无多余空段）
  + 独立发行版解析器 md-parser.js（node）：D409 诊断 + 无指令表格输出逐字节不变

不自占 18766（本机常驻 MSIX 安装版会占该端口并返回旧页面），自取空闲端口、进程内起服务。
用 py -3.11 跑（docx 依赖 PIL）。
"""
import sys
import os
import io
import json
import re
import socket
import subprocess
import threading
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(HERE)
sys.path.insert(0, HERE)

fails = []
ncheck = [0]


def check(name, cond, detail=""):
    ncheck[0] += 1
    print("%-50s %s %s" % (name, "PASS" if cond else "FAIL", detail))
    if not cond:
        fails.append(name)


_s = socket.socket()
_s.bind(("127.0.0.1", 0))
PORT = _s.getsockname()[1]
_s.close()

sys.argv = ["md_server.py"]
import md_server  # noqa: E402
httpd = md_server.ReuseTCPServer(("127.0.0.1", PORT), md_server.Handler)
threading.Thread(target=httpd.serve_forever, daemon=True).start()
time.sleep(0.4)

from playwright.sync_api import sync_playwright  # noqa: E402

DOC_ALL = """# 合并

| 项目 | 试剂盒 | 反应液(μL) | 酶(μL) | 内标(μL) | 无样体积(μL) | 样本/管(μL) |
| -- | -- | -- | -- | -- | -- | -- |
| 12联 | 12联试剂盒 | 26 | 4 | - | 30 | 20 |
| 合并16联{3,1:4,1} | 百日咳试剂盒 | 38 | 2 | - | 40 | 10 |
|  | 肠道、柯萨奇、肠道71试剂盒 | 37 | 2 | 取1μL内标加入9μL反应液，稀释后，取稀释内标1μL。 | 40 | 10 |

| 项目 | 甲 | 乙 | 丙 |
| --- | --- | --- | --- |
| 合计 | {2,1:2,3} |  |  |

| 表头{1,1:1,2} |  | 第三列 |
| --- | --- | --- |
| a | b | c |

| H1 | H2 |
| --- | --- |
| x{9,9:10,10} | y |"""

INJECT = """(t) => {
  const ed = document.getElementById('editor');
  ed.textContent = t;
  ed.dispatchEvent(new Event('input', {bubbles: true}));
}"""

PROBE = """() => {
  const ts = Array.from(document.querySelectorAll('#preview table'));
  const out = {n: ts.length, tables: []};
  ts.forEach((t) => {
    out.tables.push({
      text: t.textContent,
      tbodyTds: t.querySelectorAll('tbody td').length,
      tbodyTrs: t.querySelectorAll('tbody tr').length,
      theadThs: t.querySelectorAll('thead th').length,
      spanAttrs: t.querySelectorAll('[colspan],[rowspan]').length,
      anchor: (() => {
        const td = Array.from(t.querySelectorAll('td')).find((x) => x.textContent.trim() === '合并16联');
        return td ? {rs: td.getAttribute('rowspan'), cs: td.getAttribute('colspan')} : null;
      })(),
      cs3: (() => {
        const td = Array.from(t.querySelectorAll('td')).find((x) => x.textContent.trim() === '合计');
        return td ? td.getAttribute('colspan') : null;
      })(),
      thCs2: (() => {
        const th = Array.from(t.querySelectorAll('th')).find((x) => x.textContent.trim() === '表头');
        return th ? th.getAttribute('colspan') : null;
      })()
    });
  });
  return out;
}"""

with sync_playwright() as p:
    b = p.chromium.launch()
    pg = b.new_page()
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.goto("http://127.0.0.1:%d/?file=" % PORT)
    pg.wait_for_timeout(700)

    pg.evaluate(INJECT, DOC_ALL)
    pg.wait_for_function("document.querySelectorAll('#preview table').length >= 4", timeout=15000)
    pg.wait_for_timeout(300)
    r = pg.evaluate(PROBE)
    check("P1 四张表全部渲染", r["n"] == 4, "n=%d" % r["n"])

    t0 = r["tables"][0] if r["n"] > 3 else {}
    check("A1 示例表 rowspan=2 落在「合并16联」", (t0.get("anchor") or {}).get("rs") == "2",
          str(t0.get("anchor")))
    check("A2 示例表 tbody td=20（3×7−1 被覆盖）", t0.get("tbodyTds") == 20,
          "td=%s" % t0.get("tbodyTds"))
    check("A3 示例表 tbody 行数=3", t0.get("tbodyTrs") == 3)
    check("A4 示例表不再显示合并指令原文", "{3,1:4,1}" not in (t0.get("text") or ""))
    check("A5 示例表内容保留（肠道…）", "肠道、柯萨奇、肠道71试剂盒" in (t0.get("text") or ""))

    t1 = r["tables"][1] if r["n"] > 3 else {}
    check("B1 任意格写标记：合计 colspan=3", t1.get("cs3") == "3", str(t1.get("cs3")))
    check("B2 B 表 tbody td=2（跨列锚点 + 末列）", t1.get("tbodyTds") == 2,
          "td=%s" % t1.get("tbodyTds"))
    check("B3 B 表标记原文不显示", "{2,1:2,3}" not in (t1.get("text") or ""))

    t2 = r["tables"][2] if r["n"] > 3 else {}
    check("C1 表头横向合并 th colspan=2", t2.get("thCs2") == "2", str(t2.get("thCs2")))
    check("C2 C 表 thead th=2（3 列−1 被覆盖）", t2.get("theadThs") == 2,
          "th=%s" % t2.get("theadThs"))

    t3 = r["tables"][3] if r["n"] > 3 else {}
    check("D1 非法（越界）fail-closed：无任何 span 属性", t3.get("spanAttrs") == 0,
          "attrs=%s" % t3.get("spanAttrs"))
    check("D2 非法指令原文原样显示（不吞字）", "x{9,9:10,10}" in (t3.get("text") or ""))
    check("D3 非法表仍是 2×2", t3.get("tbodyTds") == 2 and t3.get("theadThs") == 2)
    check("D4 零 pageerror", not errors, "; ".join(errors)[:120])

    inner = pg.evaluate("document.getElementById('preview').innerHTML")
    body = '<div class="markdown-body">' + inner + '</div>'

    # ---- 出口 2：导出 HTML ----
    out_html = md_server.build_standalone_html(None, body, "")
    check("H1 导出 HTML 含 rowspan=2", 'rowspan="2"' in out_html)
    check("H2 导出 HTML 含 colspan=3", 'colspan="3"' in out_html)
    check("H3 导出 HTML 含表头 colspan=2", 'colspan="2"' in out_html)
    check("H4 导出 HTML 不残留合法合并指令原文", "{3,1:4,1}" not in out_html and "{2,1:2,3}" not in out_html)
    check("H5 导出 HTML 保留非法指令原文（fail-closed）", "x{9,9:10,10}" in out_html)

    # ---- 出口 3：打印 / 分页 ----
    req = urllib.request.Request(
        "http://127.0.0.1:%d/api/export-paged" % PORT,
        data=json.dumps({"path": None, "bodyHtml": body, "tsCss": "",
                         "cfg": {"paper": "A4", "mt": 25, "mb": 25}}).encode("utf-8"),
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        j = json.loads(resp.read().decode("utf-8"))
    check("P2 /api/export-paged ok", j.get("ok") is True, str(j)[:80])
    with urllib.request.urlopen("http://127.0.0.1:%d/static/document.paged.html" % PORT, timeout=20) as resp:
        paged_html = resp.read().decode("utf-8")
    check("P3 分页 HTML 含 rowspan=2", 'rowspan="2"' in paged_html)
    check("P4 分页 HTML 含 colspan=3", 'colspan="3"' in paged_html)

    pg2 = b.new_page()
    errs2 = []
    pg2.on("pageerror", lambda e: errs2.append(str(e)))
    pg2.goto("http://127.0.0.1:%d/static/document.paged.html" % PORT)
    try:
        pg2.wait_for_function("document.querySelectorAll('.pagedjs_page table').length >= 4", timeout=30000)
    except Exception as e:
        print("  (paged wait: %s)" % str(e)[:80])
    pg2.wait_for_timeout(500)
    pr = pg2.evaluate("""() => ({
        pages: document.querySelectorAll('.pagedjs_page').length,
        tbls: document.querySelectorAll('.pagedjs_page table').length,
        rs: document.querySelectorAll('.pagedjs_page table td[rowspan="2"]').length,
        cs3: document.querySelectorAll('.pagedjs_page table td[colspan="3"]').length,
        cs2: document.querySelectorAll('.pagedjs_page table th[colspan="2"]').length
    })""")
    check("P5 Paged.js 渲染后页面/表存在", pr["pages"] >= 1 and pr["tbls"] >= 4, str(pr))
    check("P6 Paged.js 后 rowspan/colspan 仍在",
          pr["rs"] >= 1 and pr["cs3"] >= 1 and pr["cs2"] >= 1, str(pr))
    pg2.close()
    b.close()

# ---- 出口 4：Word ----
assert md_server._ensure_docx_deps(), "docx 依赖不可用"
import docx_export  # noqa: E402
from docx import Document  # noqa: E402

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
data = docx_export.build_docx(None, body, None)
check("W1 docx 返回非空字节", bool(data) and len(data) > 1000, "bytes=%d" % len(data))
doc = Document(io.BytesIO(data))
check("W2 docx 表数=4", len(doc.tables) == 4, "n=%d" % len(doc.tables))
if len(doc.tables) == 4:
    t0 = doc.tables[0]
    xml0 = t0._tbl.xml
    check("W3 表0 含 vMerge", "vMerge" in xml0)
    check("W4 表0 合并格文本=合并16联且唯一", t0.cell(2, 0).text.strip() == "合并16联"
          and t0.cell(2, 0)._tc is t0.cell(3, 0)._tc, repr(t0.cell(2, 0).text))
    check("W5 表0 合并格只有 1 个段落（无多余空段）",
          len(t0.cell(2, 0).paragraphs) == 1,
          "paras=%d" % len(t0.cell(2, 0).paragraphs))
    check("W6 表0 全表文本仍含被合并行其余列",
          "肠道、柯萨奇、肠道71试剂盒" in "\n".join(c.text for r in t0.rows for c in r.cells))
    t1 = doc.tables[1]
    check("W7 表1 含 gridSpan=3", 'w:val="3"' in t1._tbl.xml and "gridSpan" in t1._tbl.xml)
    check("W8 表1 合计为合并格", t1.cell(1, 0).text.strip() == "合计"
          and t1.cell(1, 0)._tc is t1.cell(1, 2)._tc)
    t2 = doc.tables[2]
    check("W9 表2 表头 gridSpan=2",
          "gridSpan" in t2._tbl.xml and t2.cell(0, 0).text.strip() == "表头")
    t3 = doc.tables[3]
    check("W10 表3（fail-closed）无 gridSpan/vMerge 且保留原文",
          "gridSpan" not in t3._tbl.xml and "vMerge" not in t3._tbl.xml
          and "x{9,9:10,10}" in t3.cell(1, 0).text)

# ---- 独立解析器：node 断言 ----
NODE = """
const { parseMarkdown } = require('./md-parser.js');
const fig = (md, withDiag) => {
  const d = withDiag ? [] : undefined;
  const h = parseMarkdown(md, 0, withDiag ? { diag: d } : undefined);
  return { h, d };
};
const r = {};
const bad = fig(['| H1 | H2 |', '| --- | --- |', '| x{9,9:10,10} | y |'].join('\\n'), true);
r.badDiag = (bad.d || []).filter(x => x.code === 'D409').length;
r.badMsg = (bad.d || []).filter(x => x.code === 'D409').map(x => x.msg)[0] || '';
const good = fig(['| H1 | H2 |', '| --- | --- |', '| a | b |'].join('\\n'), true);
r.goodDiag = (good.d || []).length;
const base = fig(['| 左 | 中 | 右 |', '| :--- | :---: | ---: |', '| a | b | c |'].join('\\n'), false);
r.baseHtml = base.h;
const ov = fig(['| H1 | H2 | H3 |', '| --- | --- | --- |', '| A | B{2,1:2,3} | C |'].join('\\n'), true);
r.ovDiag = (ov.d || []).filter(x => x.code === 'D409').length;
const ne = fig(['| H1 | H2 |', '| --- | --- |', '| A | B{2,1:2,2} |'].join('\\n'), true);
r.neDiag = (ne.d || []).filter(x => x.code === 'D409').length;
console.log(JSON.stringify(r));
"""
nr = subprocess.run(["node", "-e", NODE], capture_output=True, text=True, encoding="utf-8")
check("N0 node 断言脚本运行", nr.returncode == 0, nr.stderr[:140])
if nr.returncode == 0:
    nrj = json.loads(nr.stdout)
    check("N1 越界指令落 1 条 D409", nrj["badDiag"] == 1 and "超出" in nrj["badMsg"], nrj["badMsg"])
    check("N2 合法表零诊断", nrj["goodDiag"] == 0, "diag=%d" % nrj["goodDiag"])
    BASE = ('<table><thead><tr><th style="text-align:left">左</th>'
            '<th style="text-align:center">中</th>'
            '<th style="text-align:right">右</th></tr></thead><tbody><tr>'
            '<td style="text-align:left">a</td>'
            '<td style="text-align:center">b</td>'
            '<td style="text-align:right">c</td></tr></tbody></table>')
    check("N3 无指令表格输出逐字节不变（老表格零回归）", nrj["baseHtml"] == BASE,
          nrj["baseHtml"][:120])
    check("N4 区域内非空格（B 有字）→ D409", nrj["ovDiag"] == 1, "n=%d" % nrj["ovDiag"])
    check("N5 非左上格有字 → D409", nrj["neDiag"] == 1, "n=%d" % nrj["neDiag"])

print("\nPASS %d / FAIL %d" % (ncheck[0] - len(fails), len(fails)))
sys.exit(1 if fails else 0)
