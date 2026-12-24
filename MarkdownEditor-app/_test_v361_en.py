# -*- coding: utf-8 -*-
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 wUwproject. Licensed under GNU AGPL v3 (or later).
"""英文界面守门测试（v3.6.1 建立，v3.7.0 适配预览栏参考视图）。

  E 壳页 / 页签按钮：「页签」按钮与 tooltip、▾ 的 tooltip 为英文，浮窗标题/新建按钮英文；
  R 参考视图：参考条「Live preview」+ 参考文件名 + 关闭 tooltip、只读徽标、
    适应宽度 / 缩小 / 放大 / 实际大小 / 用系统程序打开 及 tooltip、PDF 翻页 tooltip；
    编辑区与写入按钮不受影响，浮窗无只读徽标；
  T 参考视图打开状态下点语言按钮中英往返，上述文案与 tooltip 同步切换。
"""
import sys
import os
import io
import json
import shutil
import socket
import tempfile
import threading
import time
import urllib.parse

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
TMP = tempfile.mkdtemp(prefix="mde_v361_")


def wait_sel(pg, sel, timeout=15000):
    try:
        pg.wait_for_selector(sel, state="visible", timeout=timeout)
        return True
    except Exception:
        return False


def grab(f):
    """读 iframe 内页签按钮、参考条、操作条与写入按钮的文案与 tooltip。"""
    return f.evaluate("""() => {
      const g = id => document.getElementById(id);
      const o = {};
      ['btnTabNew','btnNew','btnRefAdd','roBadge','roFit','roSys','roOut','roIn','roOne','roPdfPrev','roPdfNext','btnSave'].forEach(k => {
        const e = g(k); if (!e) return;
        o[k] = {t: (e.textContent || '').trim(), ti: e.title || '', dis: !!e.disabled};
      });
      o.tabMoreTi = g('btnTabMore') ? g('btnTabMore').title : '';
      o.statFile = (g('statFile') || {}).textContent || '';
      o.statSave = (g('statSave') || {}).textContent || '';
      const rt = g('refTabs');
      o.refTabs = rt ? Array.from(rt.querySelectorAll('.ref-tab')).map(b => ({
        nm: (b.querySelector('.ref-nm') || {}).textContent || '', ti: b.title || '',
        cur: b.getAttribute('aria-current') === 'true',
        xTi: b.querySelector('.ref-x') ? b.querySelector('.ref-x').title : ''
      })) : [];
      o.liveTi = g('roLive') ? g('roLive').title : '';
      o.edDisp = getComputedStyle(g('editorPane')).display;
      return o;
    }""")


with sync_playwright() as p:
    b = p.chromium.launch()
    ctx = b.new_context(viewport={"width": 1360, "height": 860})
    ctx.add_init_script("try{localStorage.setItem('md-editor-lang','en');}catch(e){}")
    pg = ctx.new_page()
    errs = []
    pg.on("pageerror", lambda e: errs.append(str(e)))

    # ================= E. 英文启动：壳页 + 页签按钮 =================
    print("---- E. 英文启动：壳页 + 页签按钮 ----")
    pg.goto(B + "/shell?file=" + urllib.parse.quote(DOCX), wait_until="load")
    ok = pg.wait_for_function(
        "window.__mdeTabs && window.__mdeTabs().tabs.length===1 && window.__mdeTabs().tabs[0].ready",
        timeout=25000)
    fr = None
    for el in pg.query_selector_all("iframe.tab-frame"):
        try:
            fr = el.content_frame()
        except Exception:
            pass
    ro_ok = wait_sel(fr, "#roLayer:not([hidden]) .ro-docx section.docx", 20000)
    e = grab(fr)
    check("E1 英文启动：页签按钮文案为 Tabs", e["btnTabNew"]["t"] == "Tabs", str(e["btnTabNew"]))
    check("E2 页签按钮及 ▾ 的 tooltip 为英文",
          e["btnTabNew"]["ti"] == "New tab" and e["tabMoreTi"] == "Tab manager (drag anywhere)",
          e["btnTabNew"]["ti"] + " / " + e["tabMoreTi"])
    check("E3 对照：新建按钮仍为 New", e["btnNew"]["t"] == "New", str(e["btnNew"]))
    tf = pg.evaluate("() => { const g=id=>document.getElementById(id); return {title:(g('tfTitle')||{}).textContent||'', neu:(g('tfNew')||{}).textContent||''}; }")
    check("E4 浮窗标题 Tabs、新建按钮 + New tab", tf["title"] == "Tabs" and tf["neu"] == "+ New tab", str(tf))

    # ================= R. 英文启动：参考条与操作条 =================
    print("---- R. 英文启动：参考条与操作条 ----")
    check("R1 参考 docx 已渲染", ro_ok)
    check("R2 只读徽标为 Read-only", e["roBadge"]["t"] == "Read-only", str(e["roBadge"]))
    check("R3 适应宽度/缩小/放大/实际大小 文案与 tooltip 为英文",
          e["roFit"]["t"] == "Fit width" and e["roFit"]["ti"] == "Fit width"
          and e["roOut"]["ti"] == "Zoom out" and e["roIn"]["ti"] == "Zoom in"
          and e["roOne"]["ti"] == "Actual size",
          str([e["roFit"], e["roOut"], e["roIn"], e["roOne"]]))
    check("R4 用系统程序打开文案与 tooltip 为英文",
          e["roSys"]["t"] == "Open with system app"
          and e["roSys"]["ti"] == "Open this file with the system default app", str(e["roSys"]))
    check("R5 PDF 翻页 tooltip 为英文",
          e["roPdfPrev"]["ti"] == "Previous page" and e["roPdfNext"]["ti"] == "Next page",
          e["roPdfPrev"]["ti"] + " / " + e["roPdfNext"]["ti"])
    check("R6 参考条「Live preview」+ 参考文件名 + 关闭 tooltip 为英文",
          len(e["refTabs"]) == 2 and e["refTabs"][0]["nm"] == "Live preview"
          and e["refTabs"][0]["ti"] == "Switch back to the live preview of the current document"
          and e["refTabs"][1]["nm"] == "sample.docx" and e["refTabs"][1]["cur"] is True
          and e["refTabs"][1]["xTi"] == "Close reference: sample.docx",
          str(e["refTabs"]))
    check("R7 编辑区仍可见、写入按钮不置灰、状态栏不是只读",
          e["edDisp"] != "none" and e["btnSave"]["dis"] is False
          and "Read-only" not in e["statFile"] and e["statSave"] != "Read-only document",
          str([e["edDisp"], e["btnSave"], e["statFile"], e["statSave"]]))
    try:
        fr.click("#btnTabMore")
    except Exception:
        pass
    okf = wait_sel(pg, "#tabFloat .tf-row", 6000)
    row = pg.evaluate("() => { const r=document.querySelector('#tabFloat .tf-row'); return r ? {ro:(r.querySelector('.tf-ro')||{}).textContent||'', dot:!!r.querySelector('.tf-dot')} : null; }")
    check("R8 浮窗只列可编辑页签、无只读徽标",
          okf and bool(row) and row["ro"] == "" and row["dot"] is False, str(row))
    check("R9 横栏「+ 参考」按钮与 tooltip 为英文",
          e["btnRefAdd"]["t"] == "+ Reference"
          and e["btnRefAdd"]["ti"] == "Open a reference file (read-only in the preview pane)",
          str(e["btnRefAdd"]))

    # ================= T. 参考视图下中英往返 =================
    print("---- T. 参考视图下中英往返 ----")
    fr.click("#btnLang")
    time.sleep(0.5)
    z = grab(fr)
    check("T1 切中文：页签按钮、参考条与操作条全部回中文",
          z["btnTabNew"]["t"] == "页签" and z["btnTabNew"]["ti"] == "新建页签"
          and z["tabMoreTi"] == "页签管理（拖到任意位置）"
          and z["roBadge"]["t"] == "只读" and z["roFit"]["t"] == "适应宽度" and z["roFit"]["ti"] == "适应宽度"
          and z["roSys"]["t"] == "用系统程序打开" and z["roSys"]["ti"] == "用系统默认程序打开这个文件"
          and z["roOut"]["ti"] == "缩小" and z["roIn"]["ti"] == "放大" and z["roOne"]["ti"] == "实际大小"
          and z["roPdfPrev"]["ti"] == "上一页" and z["roPdfNext"]["ti"] == "下一页"
          and len(z["refTabs"]) == 2 and z["refTabs"][0]["nm"] == "实时预览"
          and z["refTabs"][0]["ti"] == "切回当前文档的实时预览"
          and z["refTabs"][1]["xTi"] == "关闭参考：sample.docx"
          and z["btnRefAdd"]["t"] == "+ 参考"
          and z["btnRefAdd"]["ti"] == "打开参考文件（在预览栏只读查看）"
          and "只读：" not in z["statFile"] and z["statSave"] != "只读文档",
          json.dumps(z, ensure_ascii=False)[:400])
    check("T2 切中文：写入按钮仍不置灰",
          z["btnSave"]["dis"] is False and z["edDisp"] != "none", str(z["btnSave"]))
    zrow = pg.evaluate("() => { const r=document.querySelector('#tabFloat .tf-row'); return r ? (r.querySelector('.tf-ro')||{}).textContent||'' : null; }")
    check("T3 切中文：浮窗仍无只读徽标", zrow == "", str(zrow))
    fr.click("#btnLang")
    time.sleep(0.5)
    e2 = grab(fr)
    check("T4 再切回英文：全部恢复英文",
          e2["btnTabNew"]["t"] == "Tabs" and e2["btnTabNew"]["ti"] == "New tab"
          and e2["roBadge"]["t"] == "Read-only" and e2["roFit"]["t"] == "Fit width"
          and e2["roSys"]["t"] == "Open with system app"
          and len(e2["refTabs"]) == 2 and e2["refTabs"][0]["nm"] == "Live preview"
          and e2["refTabs"][1]["xTi"] == "Close reference: sample.docx"
          and e2["btnRefAdd"]["t"] == "+ Reference"
          and e2["btnRefAdd"]["ti"] == "Open a reference file (read-only in the preview pane)"
          and e2["btnSave"]["dis"] is False,
          json.dumps(e2, ensure_ascii=False)[:400])
    check("T5 全程零 pageerror", len(errs) == 0, "; ".join(errs)[:200])

    ctx.close()
    b.close()

shutil.rmtree(TMP, ignore_errors=True)
print("\n===== _test_v361_en: %d checks, %d FAIL =====" % (ncheck[0], len(fails)))
if fails:
    print("FAILED:", fails)
sys.exit(1 if fails else 0)
