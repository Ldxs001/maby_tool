# -*- coding: utf-8 -*-
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 wUwproject. Licensed under GNU AGPL v3 (or later).
"""v3.4.0 表格列对齐（:-- / --: / :--:，垂直 -t- / -m- / -b- 及组合）+ D410：四出口断言。

出口清单：
  1 预览 DOM（Playwright 真浏览器：getComputedStyle 的 verticalAlign / textAlign）
  2 导出 HTML（build_standalone_html 透传内联 style）
  3 打印 / 分页（/api/export-paged 产物 + Paged.js 渲染后样式仍在）
  4 Word（docx：单元格 vertical_alignment + 段落对齐）
  + 独立发行版解析器 md-parser.js（node）：非法形态 D410 且不成表；合法零诊断

不自占 18766（本机常驻 MSIX 会让它吐旧页面），自取空闲端口、进程内起服务。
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

DOC = """# 对齐

| 左 | 中 | 右 | 默认 |
| :-- | :--: | --: | --- |
| a | b | c | d |

| 顶 | 中 | 底 | 左上 |
| -t- | -m- | -b- | :-t- |
| 一 | 二 | 三 | 四 |

| 旧写法 | 一 | 二 |
| :--- | ---: | :---: |
| 1 | 2 | 3 |
"""

INJECT = """(t) => {
  const ed = document.getElementById('editor');
  ed.textContent = t;
  ed.dispatchEvent(new Event('input', {bubbles: true}));
}"""

PROBE = """() => {
  const ts = Array.from(document.querySelectorAll('#preview table'));
  const cell = (t, ri, ci, head) => {
    const tr = t.querySelectorAll(head ? 'thead tr' : 'tbody tr')[ri];
    if (!tr) return null;
    const c = tr.children[ci];
    if (!c) return null;
    const cs = getComputedStyle(c);
    return {va: cs.verticalAlign, ta: cs.textAlign, raw: c.getAttribute('style') || ''};
  };
  const out = {n: ts.length, t0: {}, t1: {}};
  if (ts[0]) {
    out.t0.th0 = cell(ts[0], 0, 0, true);
    out.t0.th1 = cell(ts[0], 0, 1, true);
    out.t0.th2 = cell(ts[0], 0, 2, true);
    out.t0.th3 = cell(ts[0], 0, 3, true);
    out.t0.td0 = cell(ts[0], 0, 0, false);
  }
  if (ts[1]) {
    out.t1.th0 = cell(ts[1], 0, 0, true);
    out.t1.th1 = cell(ts[1], 0, 1, true);
    out.t1.th2 = cell(ts[1], 0, 2, true);
    out.t1.th3 = cell(ts[1], 0, 3, true);
    out.t1.td2 = cell(ts[1], 0, 2, false);
  }
  out.text = document.getElementById('preview').textContent;
  return out;
}"""

with sync_playwright() as p:
    b = p.chromium.launch()
    pg = b.new_page()
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.goto("http://127.0.0.1:%d/?file=" % PORT)
    pg.wait_for_timeout(700)

    pg.evaluate(INJECT, DOC)
    pg.wait_for_function("document.querySelectorAll('#preview table').length >= 2", timeout=15000)
    pg.wait_for_timeout(300)
    r = pg.evaluate(PROBE)
    check("P1 合法表渲染为 2 张（旧写法表不成立）", r["n"] == 2, "n=%d" % r["n"])

    t0 = r["t0"]
    check("P2 :-- 左", (t0.get("th0") or {}).get("ta") == "left", str(t0.get("th0")))
    check("P3 :--: 中", (t0.get("th1") or {}).get("ta") == "center", str(t0.get("th1")))
    check("P4 --: 右", (t0.get("th2") or {}).get("ta") == "right", str(t0.get("th2")))
    check("P5 默认列无 style、水平左", (t0.get("th3") or {}).get("raw") == ""
          and (t0.get("th3") or {}).get("ta") == "left", str(t0.get("th3")))
    check("P6 数据行同口径 left", (t0.get("td0") or {}).get("ta") == "left")

    t1 = r["t1"]
    check("P7 -t- → verticalAlign top", (t1.get("th0") or {}).get("va") == "top", str(t1.get("th0")))
    check("P8 -m- → verticalAlign middle", (t1.get("th1") or {}).get("va") == "middle", str(t1.get("th1")))
    check("P9 -b- → verticalAlign bottom", (t1.get("th2") or {}).get("va") == "bottom", str(t1.get("th2")))
    check("P10 :-t- → 左 + 顶", (t1.get("th3") or {}).get("ta") == "left"
          and (t1.get("th3") or {}).get("va") == "top", str(t1.get("th3")))
    check("P11 数据行 -b- 同口径 bottom", (t1.get("td2") or {}).get("va") == "bottom")

    check("P12 非法表按原文显示（:--- 露出）", ":---" in r.get("text", ""))
    check("P13 零 pageerror", not errors, "; ".join(errors)[:120])

    inner = pg.evaluate("document.getElementById('preview').innerHTML")
    body = '<div class="markdown-body">' + inner + '</div>'

    # ---- 出口 2：导出 HTML ----
    out_html = md_server.build_standalone_html(None, body, "")
    check("H1 导出 HTML 含 vertical-align:top", "vertical-align:top" in out_html)
    check("H2 导出 HTML 含 vertical-align:bottom", "vertical-align:bottom" in out_html)
    check("H3 导出 HTML 含 text-align:center", "text-align:center" in out_html)
    check("H4 导出 HTML 保留非法原文（fail-closed）", ":---" in out_html)

    # ---- 出口 3：打印 / 分页 ----
    req = urllib.request.Request(
        "http://127.0.0.1:%d/api/export-paged" % PORT,
        data=json.dumps({"path": None, "bodyHtml": body, "tsCss": "",
                         "cfg": {"paper": "A4", "mt": 25, "mb": 25}}).encode("utf-8"),
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        j = json.loads(resp.read().decode("utf-8"))
    check("P14 /api/export-paged ok", j.get("ok") is True, str(j)[:80])
    with urllib.request.urlopen("http://127.0.0.1:%d/static/document.paged.html" % PORT, timeout=20) as resp:
        paged_html = resp.read().decode("utf-8")
    check("P15 分页 HTML 含 vertical-align:top", "vertical-align:top" in paged_html)
    check("P16 分页 HTML 含 vertical-align:bottom", "vertical-align:bottom" in paged_html)

    pg2 = b.new_page()
    errs2 = []
    pg2.on("pageerror", lambda e: errs2.append(str(e)))
    pg2.goto("http://127.0.0.1:%d/static/document.paged.html" % PORT)
    try:
        pg2.wait_for_function("document.querySelectorAll('.pagedjs_page table').length >= 2", timeout=30000)
    except Exception as e:
        print("  (paged wait: %s)" % str(e)[:80])
    pg2.wait_for_timeout(500)
    pr = pg2.evaluate("""() => {
        const ts = Array.from(document.querySelectorAll('.pagedjs_page table'));
        const va = new Set(), ta = new Set();
        ts.forEach(t => t.querySelectorAll('th,td').forEach(c => {
          const cs = getComputedStyle(c);
          va.add(cs.verticalAlign); ta.add(cs.textAlign);
        }));
        return {tables: ts.length, va: Array.from(va), ta: Array.from(ta)};
    }""")
    check("P17 Paged.js 后样式仍在（top/bottom；center/right）",
          pr["tables"] >= 2 and "top" in pr["va"] and "bottom" in pr["va"]
          and "center" in pr["ta"] and "right" in pr["ta"], str(pr))
    pg2.close()
    b.close()

# ---- 出口 4：Word ----
assert md_server._ensure_docx_deps(), "docx 依赖不可用"
import docx_export  # noqa: E402
from docx import Document  # noqa: E402
from docx.enum.text import WD_ALIGN_PARAGRAPH  # noqa: E402
from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT  # noqa: E402

data = docx_export.build_docx(None, body, None)
check("W1 docx 返回非空字节", bool(data) and len(data) > 1000, "bytes=%d" % len(data))
doc = Document(io.BytesIO(data))
check("W2 docx 表数=2", len(doc.tables) == 2, "n=%d" % len(doc.tables))
if len(doc.tables) == 2:
    t0 = doc.tables[0]
    check("W3 表0 表头段落对齐 左/中/右",
          t0.cell(0, 0).paragraphs[0].alignment == WD_ALIGN_PARAGRAPH.LEFT
          and t0.cell(0, 1).paragraphs[0].alignment == WD_ALIGN_PARAGRAPH.CENTER
          and t0.cell(0, 2).paragraphs[0].alignment == WD_ALIGN_PARAGRAPH.RIGHT,
          "%s/%s/%s" % (t0.cell(0, 0).paragraphs[0].alignment,
                        t0.cell(0, 1).paragraphs[0].alignment,
                        t0.cell(0, 2).paragraphs[0].alignment))
    check("W4 表0 默认列段落对齐不被设置", t0.cell(0, 3).paragraphs[0].alignment is None)
    t1 = doc.tables[1]
    check("W5 表1 垂直对齐 顶/中/底",
          t1.cell(0, 0).vertical_alignment == WD_CELL_VERTICAL_ALIGNMENT.TOP
          and t1.cell(0, 1).vertical_alignment == WD_CELL_VERTICAL_ALIGNMENT.CENTER
          and t1.cell(0, 2).vertical_alignment == WD_CELL_VERTICAL_ALIGNMENT.BOTTOM,
          "%s/%s/%s" % (t1.cell(0, 0).vertical_alignment,
                        t1.cell(0, 1).vertical_alignment,
                        t1.cell(0, 2).vertical_alignment))
    check("W6 表1 数据行垂直对齐照常", t1.cell(1, 2).vertical_alignment == WD_CELL_VERTICAL_ALIGNMENT.BOTTOM)
    check("W7 表1 :-t- = 左 + 顶",
          t1.cell(0, 3).paragraphs[0].alignment == WD_ALIGN_PARAGRAPH.LEFT
          and t1.cell(0, 3).vertical_alignment == WD_CELL_VERTICAL_ALIGNMENT.TOP)

# ---- 独立解析器：node 断言 ----
NODE = """
const { parseMarkdown } = require('./md-parser.js');
const fig = (md) => { const d=[]; const h=parseMarkdown(md,0,{diag:d}); return {h,d}; };
const r = {};
const bad = fig(['| A | B |', '| :--- | --- |', '| 1 | 2 |'].join('\\n'));
r.badTable = /<table>/.test(bad.h);
r.badDiag = bad.d.filter(x => x.code === 'D410').length;
r.badMsg = (bad.d.filter(x => x.code === 'D410')[0] || {}).msg || '';
const good = fig(['| A | B |', '| :-m-: | --- |', '| 1 | 2 |'].join('\\n'));
r.goodDiag = good.d.length;
r.goodHtml = good.h;
const mix = fig(['| A | B | C |', '| -t- | :-- | :-b-: |', '| 1 | 2 | 3 |'].join('\\n'));
r.mixDiag = mix.d.length;
console.log(JSON.stringify(r));
"""
nr = subprocess.run(["node", "-e", NODE], capture_output=True, text=True, encoding="utf-8")
check("N0 node 断言脚本运行", nr.returncode == 0, nr.stderr[:140])
if nr.returncode == 0:
    nrj = json.loads(nr.stdout)
    check("N1 非法 :--- → 不成表", nrj["badTable"] is False)
    check("N2 非法 :--- → D410 ×1", nrj["badDiag"] == 1 and "两横" in nrj["badMsg"], nrj["badMsg"])
    check("N3 合法 :-m-: → 零诊断", nrj["goodDiag"] == 0)
    check("N4 合法 :-m-: 输出 center+middle",
          'style="text-align:center;vertical-align:middle"' in nrj["goodHtml"])
    check("N5 混合列（-t- / :-- / :-b-:）零诊断", nrj["mixDiag"] == 0)

print("\nPASS %d / FAIL %d" % (ncheck[0] - len(fails), len(fails)))
sys.exit(1 if fails else 0)
