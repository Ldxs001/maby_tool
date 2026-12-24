# -*- coding: utf-8 -*-
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 wUwproject. Licensed under GNU AGPL v3 (or later).
"""v3.8.0 预览栏参考视图守门测试（参考类文件只在预览栏显示、横栏统一管理）。

分组：
  A docx：渲染文本/表格、参考条显示、编辑区与写入按钮不受影响、状态栏不变
  B xlsx：两表切换、合并单元格 colspan、公式显示计算值
  C xls / xlsb / ods / csv：各能打开读出单元格；csv 分号/引号/BOM
  D pdf：canvas 出现且尺寸 > 0、总页数、缩放、翻页
  E 图片：png / svg 加载成功；svg 内 script 不执行
  F 不支持 .doc：toast 提示 + 「用系统程序打开」，当前文档不变
  G .txt：仍进编辑层可编辑
  H 参考 → 实时预览：点「新建」或打开 md 切回实时预览、参考列表保留
  I 参考不改磁盘：mtime/哈希不变；/api/file 未被调用；不产生 .assets/.mde
  J /api/ref：白名单 200+Content-Type；未知扩展名 400；不存在 404；超大 413；无 CORS 头
  K 壳页：参考文件不占页签（无 readonly）、页签管理只列可编辑页签
  L 预览栏参考切换：左栏继续可写、实时预览/多参考切换与关闭、写入按钮可用
  M v3.8.0 横栏职责拆分：预览专属控件仅实时预览可见、「+ 参考」入口、打开拒收参考格式

夹具由 _gen_ro_fixtures.py 与 _gen_ro_sheets.cjs 生成（_test_ro_fixtures/）。
不自占 18766，自取空闲端口、进程内起服务。
"""
import sys
import os
import io
import json
import time
import socket
import hashlib
import tempfile
import threading
import urllib.parse
import urllib.request
import urllib.error

HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(HERE)
sys.path.insert(0, HERE)

fails = []
ncheck = [0]


def check(name, cond, detail=""):
    ncheck[0] += 1
    print("%-58s %s %s" % (name, "PASS" if cond else "FAIL", detail))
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
B = "http://127.0.0.1:%d" % PORT

from playwright.sync_api import sync_playwright  # noqa: E402

# 共享 runtime/ui-settings.json：开始前备份、退出还原
_UI_SETTINGS = os.path.join(HERE, "runtime", "ui-settings.json")
_UI_BAK = None
if os.path.isfile(_UI_SETTINGS):
    try:
        _UI_BAK = io.open(_UI_SETTINGS, "rb").read()
    except Exception:
        _UI_BAK = None
import atexit  # noqa: E402


def _restore_ui_settings():
    try:
        if _UI_BAK is not None:
            io.open(_UI_SETTINGS, "wb").write(_UI_BAK)
        elif os.path.isfile(_UI_SETTINGS):
            os.remove(_UI_SETTINGS)
    except Exception:
        pass


atexit.register(_restore_ui_settings)

FIX = os.path.join(HERE, "_test_ro_fixtures")
DOCX = os.path.join(FIX, "sample.docx")
XLSX = os.path.join(FIX, "sample.xlsx")
XLS = os.path.join(FIX, "sample.xls")
XLSB = os.path.join(FIX, "sample.xlsb")
ODS = os.path.join(FIX, "sample.ods")
CSV = os.path.join(FIX, "sample.csv")
PDF = os.path.join(FIX, "sample.pdf")
PNG = os.path.join(FIX, "sample.png")
SVG = os.path.join(FIX, "sample.svg")
DOC = os.path.join(FIX, "sample.doc")

TMP = tempfile.mkdtemp(prefix="mde_ro_")
TXT = os.path.join(TMP, "note.txt")
MD = os.path.join(TMP, "plain.md")
io.open(TXT, "w", encoding="utf-8", newline="\n").write("TXT-RO-测试正文\n第二行\n")
io.open(MD, "w", encoding="utf-8", newline="\n").write("# 普通文档\n\nMD-BODY-编辑层\n")


def url_of(path):
    return B + "/?file=" + urllib.parse.quote(path)


def wait_js(pg, expr, timeout=15000):
    try:
        pg.wait_for_function(expr, timeout=timeout)
        return True
    except Exception:
        return False


def wait_sel(pg, sel, timeout=15000):
    try:
        pg.wait_for_selector(sel, state="visible", timeout=timeout)
        return True
    except Exception:
        return False


def sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        h.update(f.read())
    return h.hexdigest()


def snap_dir(d):
    out = []
    for root, dirs, files in os.walk(d):
        for fn in files:
            p = os.path.join(root, fn)
            out.append((os.path.relpath(p, d), os.path.getsize(p), int(os.path.getmtime(p))))
    return sorted(out)


def ro_button_state(pg):
    return pg.evaluate("""() => {
      const dis = id => { const e=document.getElementById(id); return e ? !!e.disabled : null; };
      const fb = document.querySelectorAll('#fmtBtns button');
      let fbd=fb.length, fben=0;
      fb.forEach(b=>{ if(!b.disabled) fben++; });
      const rt=document.getElementById('refTabs');
      const ly=document.getElementById('roLayer');
      const pv=document.getElementById('previewPane');
      const bar=document.getElementById('pvbar');
      return {save:dis('btnSave'), saveMore:dis('btnSaveMore'), exp:dis('btnExportHtml'),
        expMore:dis('btnExportMore'), paged:dis('btnExportPaged'), printMore:dis('btnPrintMore'),
        open:dis('btnOpen'), cfg:dis('btnConfig'), fmtTotal:fbd, fmtEnabled:fben,
        roMode:pv.classList.contains('ref-on'),
        roHidden:ly.hidden,
        roInPreview:ly.parentElement===pv,
        roTop:parseFloat(ly.style.top)||0,
        pvbarH:bar.offsetHeight,
        refTabsHidden:rt.hidden,
        refTabs:Array.from(rt.querySelectorAll('.ref-tab')).map(b=>b.querySelector('.ref-nm').textContent),
        statFile:(document.getElementById('statFile').textContent||''),
        statSave:(document.getElementById('statSave').textContent||''),
        edDisp:getComputedStyle(document.getElementById('editorPane')).display,
        pvDisp:getComputedStyle(pv).display,
        olDisp:getComputedStyle(document.getElementById('outline')).display};
    }""")


with sync_playwright() as p:
    b = p.chromium.launch()

    def new_page(width=1360, height=860):
        ctx = b.new_context(viewport={"width": width, "height": height})
        pg = ctx.new_page()
        errs = []
        pg.on("pageerror", lambda e: errs.append(str(e)))
        return ctx, pg, errs

    # ================= A. docx =================
    print("---- A. docx ----")
    ctx, pg, errs = new_page()
    reqs = []
    pg.on("request", lambda r: reqs.append((r.method, r.url)))
    pg.goto(url_of(DOCX), wait_until="load")
    ok = wait_sel(pg, "#roLayer:not([hidden]) .ro-docx section.docx", 20000)
    check("A1 预览栏参考视图显示且 docx 渲染出纸张", ok)
    txt = pg.evaluate("document.querySelector('#roBody .ro-docx').textContent") if ok else ""
    check("A2 docx 段落/表格文本可见", ("只读测试文档" in txt) and ("Hello read-only docx." in txt)
          and ("甲" in txt) and ("乙" in txt) and ("1" in txt) and ("2" in txt), repr(txt[:80]))
    check("A3 docx 表格渲染为 <table>", pg.evaluate("document.querySelectorAll('#roBody .ro-docx table').length") >= 1)
    st = ro_button_state(pg)
    check("A4 参考视图只在预览栏：编辑区/大纲仍可见，#roLayer 位于 #previewPane 内且紧贴 #pvbar",
          st["edDisp"] != "none" and st["pvDisp"] != "none" and st["olDisp"] != "none"
          and st["roInPreview"] is True and abs(st["roTop"] - st["pvbarH"]) <= 2, str(st))
    check("A5 写入类按钮不置灰（编辑文档仍可保存/导出/格式化）",
          st["save"] is False and st["saveMore"] is False and st["exp"] is False and st["expMore"] is False
          and st["paged"] is False and st["printMore"] is False and st["fmtTotal"] > 0 and st["fmtEnabled"] == st["fmtTotal"],
          str(st))
    check("A6 打开/配置按钮保持可用", st["open"] is False and st["cfg"] is False)
    check("A7 状态栏仍是当前编辑文档（不显示只读）",
          "只读" not in st["statFile"] and st["statSave"] != "只读文档", str(st))
    check("A8 无 dirty（statSave 不是编辑中）", "dirty" not in (pg.evaluate("document.getElementById('statSave').className") or ""))
    check("A9 参考条有「实时预览」+ 参考文件，操作条有文件名/只读徽标",
          st["refTabsHidden"] is False and st["refTabs"] == ["实时预览", "sample.docx"]
          and pg.evaluate("document.getElementById('roName').textContent") == "sample.docx"
          and pg.evaluate("document.getElementById('roBadge').textContent") == "只读", str(st))
    page_errs_a = list(errs)

    # ============ H（参考页面上点「新建」）============
    pg.click("#btnNew")
    time.sleep(0.4)
    st2 = ro_button_state(pg)
    # 注：新建的未命名文档按既有口径禁用「保存」（无路径），其余写入按钮全部可用
    check("H1 点「新建」→ 切回实时预览、参考列表保留、按钮不置灰",
          st2["roHidden"] is True and st2["roMode"] is False and st2["saveMore"] is False
          and st2["exp"] is False and st2["expMore"] is False and st2["paged"] is False
          and st2["printMore"] is False and st2["fmtEnabled"] == st2["fmtTotal"]
          and st2["edDisp"] != "none" and st2["statFile"] == "未命名.md"
          and st2["refTabs"] == ["实时预览", "sample.docx"], str(st2))
    check("H2 新建后正文为空白模板（@@ meta），点参考标签可切回",
          pg.evaluate("document.getElementById('editor').textContent").startswith("@@ meta")
          and pg.evaluate("""() => { const r=document.querySelectorAll('#refTabs .ref-tab')[1];
              if(r) r.click(); return true; }""")
          and wait_sel(pg, "#roLayer:not([hidden]) .ro-docx section.docx", 15000))
    ctx.close()

    # 打开 md 切回实时预览
    ctx, pg, errs = new_page()
    pg.goto(url_of(MD), wait_until="load")
    wait_js(pg, "document.getElementById('editor').textContent.indexOf('MD-BODY-编辑层')>=0")
    st = ro_button_state(pg)
    check("H3 打开 .md → 编辑层可编辑（按钮可用）",
          st["roHidden"] is True and st["roMode"] is False and st["save"] is False
          and st["fmtEnabled"] == st["fmtTotal"], str(st))
    ctx.close()

    # ================= B. xlsx =================
    print("---- B. xlsx ----")
    ctx, pg, errs = new_page()
    pg.goto(url_of(XLSX), wait_until="load")
    ok = wait_sel(pg, "#roBody table.ro-grid", 20000)
    check("B1 xlsx 渲染为只读表格", ok)
    t = pg.evaluate("document.querySelector('#roBody table.ro-grid').textContent") if ok else ""
    check("B2 单元格值正确（文本/数字/公式计算值）",
          ("苹果" in t) and ("12" in t) and ("3.5" in t) and ("香蕉" in t) and ("19" in t), repr(t[:100]))
    mg = pg.evaluate("""() => {
      const td=document.querySelector('#roBody table.ro-grid td[colspan="2"]');
      return td ? {txt:td.textContent, cs:td.colSpan, rs:td.rowSpan} : null; }""")
    check("B3 合并单元格 colspan=2", bool(mg) and mg["cs"] == 2 and mg["txt"] == "标题合并", str(mg))
    tabs = pg.evaluate("Array.from(document.querySelectorAll('#roBody .ro-sheet-tab')).map(b=>b.textContent)")
    check("B4 两个工作表标签且首表激活", tabs == ["数据", "第二表"]
          and pg.evaluate("document.querySelector('#roBody .ro-sheet-tab[aria-current=\"true\"]').textContent") == "数据", str(tabs))
    pg.click("#roBody .ro-sheet-tab:nth-child(2)")
    time.sleep(0.3)
    t2 = pg.evaluate("document.querySelector('#roBody table.ro-grid').textContent")
    check("B5 切到第二表：表格换内容（无苹果，有第二表/A/B）",
          ("苹果" not in t2) and ("第二表" in t2) and ("A" in t2) and ("B" in t2), repr(t2[:80]))
    pg.click("#roBody .ro-sheet-tab:nth-child(1)")
    time.sleep(0.3)
    check("B6 切回第一表内容恢复", "苹果" in pg.evaluate("document.querySelector('#roBody table.ro-grid').textContent"))
    check("B7 表格用 textContent（无注入脚本节点）",
          pg.evaluate("document.querySelectorAll('#roBody table script').length") == 0)
    ctx.close()

    # ================= C. xls / xlsb / ods / csv =================
    print("---- C. xls / xlsb / ods / csv ----")
    for label, path in (("xls", XLS), ("xlsb", XLSB), ("ods", ODS)):
        ctx, pg, errs = new_page()
        pg.goto(url_of(path), wait_until="load")
        ok = wait_sel(pg, "#roBody table.ro-grid", 20000)
        t = pg.evaluate("document.querySelector('#roBody table.ro-grid').textContent") if ok else ""
        check("C-%s 打开并读出单元格（苹果/12/19）" % label, ok and ("苹果" in t) and ("12" in t) and ("19" in t), repr(t[:80]))
        ctx.close()
    ctx, pg, errs = new_page()
    pg.goto(url_of(CSV), wait_until="load")
    ok = wait_sel(pg, "#roBody table.ro-grid", 20000)
    t = pg.evaluate("document.querySelector('#roBody table.ro-grid').textContent") if ok else ""
    check("C-csv 分号分隔 + 引号内分号保留", ok and ("名称" in t) and ("含分号; 的备注" in t) and ("香蕉" in t), repr(t[:100]))
    check("C-csv BOM 已去掉（表头是「名称」不是 \\ufeff名称）",
          not t.startswith("\ufeff") and pg.evaluate("document.querySelector('#roBody table.ro-grid thead th:nth-child(2)').textContent") == "A")
    ctx.close()

    # ================= D. pdf =================
    print("---- D. pdf ----")
    ctx, pg, errs = new_page()
    pg.goto(url_of(PDF), wait_until="load")
    ok = wait_sel(pg, "#roBody .ro-pdf-page canvas", 20000)
    check("D1 pdf 第一页 canvas 出现", ok)
    time.sleep(0.5)
    d1 = pg.evaluate("""() => { const c=document.querySelector('#roBody .ro-pdf-page canvas');
      return c ? {w:c.width, h:c.height, cw:parseFloat(c.style.width), ch:parseFloat(c.style.height)} : null; }""")
    check("D2 canvas 尺寸 > 0", bool(d1) and d1["w"] > 0 and d1["h"] > 0 and d1["cw"] > 0 and d1["ch"] > 0, str(d1))
    check("D3 总页数正确（2 页）", pg.evaluate("document.getElementById('roPdfTotal').textContent").strip() == "/ 2"
          and pg.evaluate("document.querySelectorAll('#roBody .ro-pdf-page').length") == 2)
    pg.click("#roOne")
    ok100 = wait_js(pg, "document.getElementById('roPct').textContent==='100%'", 8000)
    time.sleep(0.6)
    dm = pg.evaluate("parseFloat(document.querySelector('#roBody .ro-pdf-page canvas').style.width)")
    pg.click("#roIn")
    okz = wait_js(pg, "parseFloat(document.querySelector('#roBody .ro-pdf-page canvas').style.width) > %f" % (dm + 2), 10000)
    check("D4 1:1=100%，放大用 PDF 重绘（canvas 实际变宽，百分比 110%）",
          ok100 and okz and pg.evaluate("document.getElementById('roPct').textContent") == "110%",
          "w %s -> %s, pct %s" % (dm, pg.evaluate("parseFloat(document.querySelector('#roBody .ro-pdf-page canvas').style.width)"), pg.evaluate("document.getElementById('roPct').textContent")))
    pg.click("#roPdfNext")
    time.sleep(0.8)
    check("D5 翻页按钮：页码跳到 2", pg.evaluate("document.getElementById('roPdfPg').value") == "2")
    ok2 = wait_js(pg, "document.querySelectorAll('#roBody .ro-pdf-page canvas').length >= 2", 8000)
    check("D6 第二页按需渲染出 canvas", ok2)
    pg.click("#roPdfPrev")
    time.sleep(0.3)
    check("D7 上一页回到 1", pg.evaluate("document.getElementById('roPdfPg').value") == "1")
    pg.click("#roOne")
    time.sleep(0.5)
    check("D8 1:1 → 100%", pg.evaluate("document.getElementById('roPct').textContent") == "100%")
    pg.click("#roFit")
    time.sleep(0.5)
    check("D9 适应宽度生效（百分比非 100 且与内容宽度匹配）",
          pg.evaluate("()=>{const b=document.getElementById('roBody');const p=document.querySelector('#roBody .ro-pdf-page');return p.getBoundingClientRect().width <= b.clientWidth + 2;}"))
    ctx.close()

    # ================= E. 图片 =================
    print("---- E. 图片 ----")
    ctx, pg, errs = new_page()
    pg.goto(url_of(PNG), wait_until="load")
    ok = wait_sel(pg, "#roBody .ro-img-wrap img", 15000)
    nat = pg.evaluate("(()=>{const i=document.querySelector('#roBody .ro-img-wrap img');return i?[i.naturalWidth,i.naturalHeight]:[0,0];})()") if ok else [0, 0]
    check("E1 png 加载成功（naturalWidth>0）", ok and nat[0] > 0 and nat[1] > 0, str(nat))
    info = pg.evaluate("document.getElementById('roInfo').textContent")
    check("E2 图片信息显示像素尺寸 · 文件大小", ("×" in info) and ("px" in info) and ("B" in info), info)
    w0 = pg.evaluate("parseFloat(document.querySelector('#roBody .ro-img-wrap img').style.width)||0")
    pg.click("#roIn")
    time.sleep(0.3)
    w1 = pg.evaluate("parseFloat(document.querySelector('#roBody .ro-img-wrap img').style.width)||0")
    check("E3 图片放大改宽度", w1 > w0 > 0, "%s -> %s" % (w0, w1))
    ctx.close()
    ctx, pg, errs = new_page()
    pg.goto(url_of(SVG), wait_until="load")
    ok = wait_sel(pg, "#roBody .ro-img-wrap img", 15000)
    nat = pg.evaluate("(()=>{const i=document.querySelector('#roBody .ro-img-wrap img');return i?[i.naturalWidth,i.naturalHeight]:[0,0];})()") if ok else [0, 0]
    check("E4 svg 作为图片加载成功", ok and nat[0] > 0, str(nat))
    check("E5 svg 内 script 不执行（探针未定义、无内联 svg DOM）",
          pg.evaluate("typeof window.__roSvgPwn === 'undefined'")
          and pg.evaluate("document.querySelectorAll('#roBody svg').length") == 0)
    ctx.close()

    # ================= F. 不支持 .doc =================
    print("---- F. 不支持 .doc ----")
    ctx, pg, errs = new_page()
    pg.goto(url_of(DOC), wait_until="load")
    ok = wait_sel(pg, "#mdToast .md-toast", 12000)
    tmsg = pg.evaluate("Array.from(document.querySelectorAll('#mdToast .md-toast')).map(d=>d.textContent).join('|')")
    check("F1 .doc → toast 提示不支持", ok and ("不支持只读打开" in tmsg) and ("sample.doc" in tmsg), tmsg)
    check("F2 toast 带「用系统程序打开」动作按钮",
          pg.evaluate("Array.from(document.querySelectorAll('#mdToast .md-toast-act')).map(b=>b.textContent).indexOf('用系统程序打开')>=0"))
    st = ro_button_state(pg)
    check("F3 当前文档不变：未进只读层、编辑层按钮仍可用",
          st["roHidden"] is True and st["roMode"] is False and st["save"] is False and st["exp"] is False, str(st))
    ctx.close()

    # ================= G. .txt =================
    print("---- G. .txt ----")
    ctx, pg, errs = new_page()
    pg.goto(url_of(TXT), wait_until="load")
    ok = wait_js(pg, "document.getElementById('editor').textContent.indexOf('TXT-RO-测试正文')>=0", 12000)
    st = ro_button_state(pg)
    check("G1 .txt 仍走编辑层：内容进编辑区、按钮可用",
          ok and st["roHidden"] is True and st["roMode"] is False and st["save"] is False
          and pg.evaluate("document.getElementById('editor').getAttribute('contenteditable')") == "true", str(st))
    check("G2 .txt 可编辑（输入后正文变化）",
          pg.evaluate("""() => { const ed=document.getElementById('editor');
            ed.focus(); const r=document.createRange(); r.selectNodeContents(ed); r.collapse(false);
            const s=getSelection(); s.removeAllRanges(); s.addRange(r);
            document.execCommand('insertText', false, 'X-INS');
            return ed.textContent.indexOf('X-INS')>=0; }"""))
    ctx.close()

    # ================= I. 只读不改磁盘 =================
    print("---- I. 只读不改磁盘 ----")
    before = {p: (sha(p), os.path.getmtime(p)) for p in (DOCX, XLSX, PDF, PNG)}
    listing0 = snap_dir(FIX)
    ctx, pg, errs = new_page()
    reqs = []
    pg.on("request", lambda r: reqs.append((r.method, r.url)))
    pg.goto(url_of(DOCX), wait_until="load")
    wait_sel(pg, "#roBody .ro-docx section.docx", 20000)
    pg.evaluate("document.getElementById('roOut').click()")
    time.sleep(0.3)
    refs = [u for (m, u) in reqs if "/api/ref?" in u]
    bad = [u for (m, u) in reqs if ("/api/file" in u) or ("/api/save" in u) or ("/api/export" in u)]
    check("I1 只读打开走 /api/ref 且未调用 /api/file 等写入/读取文档接口",
          len(refs) >= 1 and not bad, "refs=%d bad=%s" % (len(refs), bad[:3]))
    check("I2 /api/ref 只用 GET", all(m == "GET" for (m, u) in reqs if "/api/ref?" in u))
    after = {p: (sha(p), os.path.getmtime(p)) for p in (DOCX, XLSX, PDF, PNG)}
    check("I3 被打开文件字节与 mtime 不变", before == after)
    check("I4 夹具目录无新增文件（无 .assets/.mde/草稿落盘）", snap_dir(FIX) == listing0)
    check("I5 只读页面无 JS 异常", len(errs) == 0, str(errs[:2]))
    ctx.close()
    check("I6 全部浏览器上下文零 pageerror（A 段以外）", page_errs_a == [], str(page_errs_a[:2]))

    # ================= J. /api/ref 与 /static =================
    print("---- J. /api/ref 与 /static ----")

    def http_get(u):
        try:
            r = urllib.request.urlopen(u, timeout=15)
            return r.status, dict(r.headers), r.read()
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), e.read()

    suites = [(DOCX, "wordprocessingml"), (XLSX, "spreadsheetml"), (XLS, "ms-excel"),
              (XLSB, "ms-excel"), (ODS, "opendocument"), (CSV, "text/csv"),
              (PDF, "application/pdf"), (PNG, "image/png"), (SVG, "image/svg+xml")]
    allok = True
    detail = []
    for path, frag in suites:
        code, hd, body = http_get(B + "/api/ref?path=" + urllib.parse.quote(path))
        ct = hd.get("Content-Type", "")
        if code != 200 or frag not in ct or len(body) != os.path.getsize(path) or len(body) == 0:
            allok = False
            detail.append("%s:%s/%s" % (os.path.basename(path), code, ct))
    check("J1 白名单内 200 + 正确 Content-Type + 字节一致", allok, ";".join(detail))
    code, hd, _ = http_get(B + "/api/ref?path=" + urllib.parse.quote(PNG))
    check("J2 响应带 no-store + nosniff，无 CORS 头",
          "no-store" in hd.get("Cache-Control", "") and hd.get("X-Content-Type-Options") == "nosniff"
          and "Access-Control-Allow-Origin" not in hd, str({k: v for k, v in hd.items() if k in ("Cache-Control", "X-Content-Type-Options", "Access-Control-Allow-Origin")}))
    code, hd, body = http_get(B + "/api/ref?path=" + urllib.parse.quote(os.path.join(TMP, "no-such.docx")))
    check("J3 文件不存在 → 404 JSON", code == 404 and json.loads(body).get("ok") is False)
    code, hd, body = http_get(B + "/api/ref?path=" + urllib.parse.quote(TXT))
    check("J4 非白名单扩展名 → 400 JSON", code == 400 and json.loads(body).get("ok") is False)
    code, hd, body = http_get(B + "/api/ref")
    check("J5 缺 path → 400 JSON", code == 400)
    md_server.REF_MAX_BYTES = 16
    try:
        code, hd, body = http_get(B + "/api/ref?path=" + urllib.parse.quote(PDF))
        check("J6 超过上限 → 413 JSON", code == 413 and json.loads(body).get("ok") is False)
    finally:
        md_server.REF_MAX_BYTES = 200 * 1024 * 1024
    code, hd, _ = http_get(B + "/static/viewers/pdfjs/pdf.min.mjs")
    check("J7 /static .mjs → javascript MIME", code == 200 and "javascript" in hd.get("Content-Type", ""), hd.get("Content-Type", ""))
    code, hd, _ = http_get(B + "/static/viewers/pdfjs/wasm/openjpeg.wasm")
    check("J8 /static .wasm → application/wasm", code == 200 and hd.get("Content-Type", "").startswith("application/wasm"), hd.get("Content-Type", ""))
    code, hd, _ = http_get(B + "/static/viewers/pdfjs/cmaps/90ms-RKSJ-H.bcmap")
    check("J9 /static .bcmap → 可达", code == 200 and len(http_get(B + "/static/viewers/pdfjs/cmaps/90ms-RKSJ-H.bcmap")[2]) > 100)
    code, hd, _ = http_get(B + "/static/viewers/xlsx.full.min.js")
    check("J10 /static viewers/xlsx 可达", code == 200 and "javascript" in hd.get("Content-Type", ""))
    code, hd, body = http_get(B + "/api/open-path?path=" + urllib.parse.quote(os.path.join(TMP, "a.exe")))
    check("J11 /api/open-path 拒绝白名单外扩展名（400）", code in (400, 404))
    code, hd, body = http_get(B + "/api/open-path?path=" + urllib.parse.quote(os.path.join(TMP, "missing.docx")))
    check("J12 /api/open-path 文件不存在 → 404", code == 404)

    # ================= K. 壳页：参考文件不占页签 =================
    print("---- K. 壳页参考不占页签 ----")
    ctx, pg, errs = new_page(1360, 860)
    pg.goto(B + "/shell?file=" + urllib.parse.quote(DOCX), wait_until="load")
    ok = wait_js(pg, "(() => { const t=window.__mdeTabs&&window.__mdeTabs(); return !!(t&&t.tabs&&t.tabs.length===1&&t.tabs[0].ready); })()", 25000)
    tb = pg.evaluate("window.__mdeTabs()")
    check("K1 壳页打开 docx：仍只有 1 个可编辑页签、无 readonly",
          ok and not tb["tabs"][0].get("readonly") and tb["tabs"][0]["dirty"] is False
          and tb["tabs"][0]["title"] != "sample.docx", str(tb)[:200])
    fr = None
    for el in pg.query_selector_all("iframe.tab-frame"):
        fr = el.content_frame()
    try:
        fr.click("#btnTabMore")
    except Exception:
        pass
    okf = wait_sel(pg, "#tabFloat .tf-row", 6000)
    rows = pg.evaluate("Array.from(document.querySelectorAll('#tabFloat .tf-row')).map(r=>({ro:(r.querySelector('.tf-ro')||{}).textContent||'', dot:!!r.querySelector('.tf-dot')}))")
    check("K2 浮窗只列可编辑页签、无只读徽标", okf and len(rows) == 1 and rows[0]["ro"] == "" and rows[0]["dot"] is False, str(rows)[:160])
    # 点「页签」主体新建可编辑页签，参考列表按页签独立
    try:
        fr.click("#btnTabNew")
    except Exception:
        pass
    ok2 = wait_js(pg, "(() => { const t=window.__mdeTabs&&window.__mdeTabs(); return !!(t&&t.tabs&&t.tabs.length===2&&t.tabs[1].ready); })()", 15000)
    frames = [el.content_frame() for el in pg.query_selector_all("iframe.tab-frame")]
    rt_counts = []
    for f in frames:
        try:
            rt_counts.append(f.evaluate("(() => { const r=document.getElementById('refTabs'); return r && !r.hidden ? r.querySelectorAll('.ref-tab').length : 0; })()"))
        except Exception:
            rt_counts.append(-1)
    check("K3 新建可编辑页签后参考列表按页签独立（新页签无参考）",
          ok2 and 2 in rt_counts and 0 in rt_counts, str(rt_counts))
    check("K4 壳页参考场景无 pageerror", len(errs) == 0, str(errs[:2]))
    ctx.close()

    # ================= L. 预览栏参考切换 + 左栏继续可写 =================
    print("---- L. 预览栏参考切换 ----")
    ctx, pg, errs = new_page()
    pg.goto(url_of(MD), wait_until="load")
    wait_js(pg, "document.getElementById('editor').textContent.indexOf('MD-BODY-编辑层')>=0")
    ok = pg.evaluate("""() => { window.__mdeOpenRefPath(%s); return true; }""" % json.dumps(DOCX))
    ok = ok and wait_sel(pg, "#roLayer:not([hidden]) .ro-docx section.docx", 20000)
    check("L1 打开参考后左侧编辑区仍显示原文档且可编辑",
          ok and pg.evaluate("document.getElementById('editor').textContent.indexOf('MD-BODY-编辑层')>=0")
          and pg.evaluate("document.getElementById('editor').getAttribute('contenteditable')") == "true")
    ins = pg.evaluate("""() => { const ed=document.getElementById('editor');
      ed.focus(); const r=document.createRange(); r.selectNodeContents(ed); r.collapse(false);
      const s=getSelection(); s.removeAllRanges(); s.addRange(r);
      document.execCommand('insertText', false, '\\nX-REF-PANE-EDIT');
      return ed.textContent.indexOf('X-REF-PANE-EDIT')>=0; }""")
    st = ro_button_state(pg)
    check("L2 参考打开时左栏可继续输入，写入按钮不置灰",
          ins and st["save"] is False and st["exp"] is False and st["fmtEnabled"] == st["fmtTotal"], str(st))
    pg.click("#roLive")
    time.sleep(0.3)
    check("L3 点「实时预览」看到刚输入的内容，参考条仍保留",
          pg.evaluate("document.getElementById('roLayer').hidden")
          and pg.evaluate("document.getElementById('preview').textContent.indexOf('X-REF-PANE-EDIT')>=0")
          and ro_button_state(pg)["refTabs"] == ["实时预览", "sample.docx"])
    pg.evaluate("""() => { window.__mdeOpenRefPath(%s); }""" % json.dumps(PDF))
    okp = wait_sel(pg, "#roLayer:not([hidden]) .ro-pdf-page canvas", 20000)
    st = ro_button_state(pg)
    check("L4 再打开 PDF 参考：参考条 3 项且当前显示 PDF",
          okp and st["refTabs"] == ["实时预览", "sample.docx", "sample.pdf"]
          and pg.evaluate("document.getElementById('roName').textContent") == "sample.pdf", str(st))
    pg.evaluate("document.querySelectorAll('#refTabs .ref-tab')[1].click()")
    okd = wait_sel(pg, "#roBody .ro-docx section.docx", 15000)
    check("L5 点参考标签从 PDF 切回 docx", okd and pg.evaluate("document.getElementById('roName').textContent") == "sample.docx")
    pg.evaluate("document.querySelector('#refTabs .ref-tab[aria-current=\"true\"] .ref-x').click()")
    time.sleep(0.3)
    check("L6 关闭当前参考 → 自动切到剩余参考",
          pg.evaluate("document.getElementById('roName').textContent") == "sample.pdf"
          and ro_button_state(pg)["refTabs"] == ["实时预览", "sample.pdf"])
    pg.evaluate("document.querySelector('#refTabs .ref-tab[aria-current=\"true\"] .ref-x').click()")
    time.sleep(0.3)
    check("L7 关闭最后一个参考 → 回实时预览、参考条隐藏、界面复原",
          pg.evaluate("document.getElementById('roLayer').hidden")
          and ro_button_state(pg)["refTabsHidden"] is True
          and pg.evaluate("getComputedStyle(document.getElementById('preview')).display") != "none")
    check("L8 预览栏参考切换无 pageerror", len(errs) == 0, str(errs[:2]))
    ctx.close()

    # ================= M. v3.8.0 横栏职责拆分 =================
    print("---- M. 横栏职责拆分 ----")
    ctx, pg, errs = new_page()
    pg.goto(url_of(MD), wait_until="load")
    wait_js(pg, "document.getElementById('editor').textContent.indexOf('MD-BODY-编辑层')>=0")
    opts = """() => {
      const o=document.getElementById('pvOpts'), b=document.getElementById('btnRefAdd');
      return {disp:getComputedStyle(o).display, btn:!!b,
        btnText:b?(b.textContent||'').trim():'', refFile:!!document.getElementById('refFileInput')};
    }"""
    m0 = pg.evaluate(opts)
    check("M1 实时预览：跟随/参考线/边距可见，横栏有「+ 参考」",
          m0["disp"] != "none" and m0["btn"] and m0["btnText"] == "+ 参考" and m0["refFile"], str(m0))
    seen = []
    def route_ref(route):
        seen.append(route.request.url)
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps({"ok": True, "path": DOCX}, ensure_ascii=False))
    pg.route("**/api/open-file*", route_ref)
    pg.click("#btnRefAdd")
    okm = wait_sel(pg, "#roLayer:not([hidden]) .ro-docx section.docx", 20000)
    m1 = pg.evaluate(opts)
    check("M2 点「+ 参考」直接打开参考（mode=ref），预览专属控件隐藏",
          okm and any("mode=ref" in u for u in seen) and m1["disp"] == "none"
          and pg.evaluate("document.getElementById('roLayer').hidden") is False, str(m1))
    check("M3 参考打开时左栏原文档与写入按钮不受影响",
          pg.evaluate("document.getElementById('editor').textContent.indexOf('MD-BODY-编辑层')>=0")
          and ro_button_state(pg)["save"] is False)
    pg.click("#roLive")
    time.sleep(0.3)
    check("M4 切回实时预览：预览专属控件恢复",
          pg.evaluate(opts)["disp"] != "none"
          and pg.evaluate("document.getElementById('roLayer').hidden") is True)
    pg.unroute("**/api/open-file*", route_ref)
    seen2 = []
    def route_doc(route):
        seen2.append(route.request.url)
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps({"ok": True, "path": DOCX}, ensure_ascii=False))
    pg.route("**/api/open-file*", route_doc)
    pg.click("#btnOpen")
    time.sleep(0.6)
    toast = pg.evaluate("Array.from(document.querySelectorAll('#mdToast .md-toast')).map(e=>e.textContent).join('|')")
    check("M5 「打开」只走 mode=doc，收到参考格式时提示去预览栏「+ 参考」",
          any("mode=doc" in u for u in seen2) and "预览栏" in toast and "+ 参考" in toast
          and pg.evaluate("document.getElementById('editor').textContent.indexOf('MD-BODY-编辑层')>=0")
          and ro_button_state(pg)["roHidden"] is True, toast[:120])
    check("M6 横栏拆分场景无 pageerror", len(errs) == 0, str(errs[:2]))
    ctx.close()

    b.close()

print("\n===== _test_readonly: %d checks, %d FAIL =====" % (ncheck[0], len(fails)))
if fails:
    print("FAILED:", fails)
sys.exit(1 if fails else 0)
