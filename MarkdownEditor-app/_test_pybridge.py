# -*- coding: utf-8 -*-
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 wUwproject. Licensed under GNU AGPL v3 (or later).
"""v3.8.1 宿主桥穿透多页签 iframe 守门测试。

背景：v3.5.0 起顶层窗口是 /shell 多页签壳，编辑器跑在同源 iframe 里；
pywebview 6.2.1 只把 window.pywebview 注入顶层文档，iframe 内为 undefined。
修复后 pyApi() 在本窗无桥时同源回退读 window.parent.pywebview.api。

口径：
  P1 模拟成立：iframe 内本窗无 window.pywebview，桥只在顶层
  P5 打印面板（do_print）在 iframe 内经父窗口桥可用，不再报「不支持直接打印」
  P6 导出 PDF 全链路：pick-save 命中后经父窗口桥调 pdf_save 并 toast 成功
  P7 无桥对照（浏览器直开 /shell）：打印面板仍报「不支持直接打印」（不误判）
  P8 静态钉死：裸读 window.pywebview 全文件只剩 pyApi 一处、5 消费点走 pyApi()
  P9 顶层 / 单页模式注入桥仍直接可用（不破坏旧路径）

自取空闲端口、进程内起服务。
"""
import sys
import os
import io
import json
import re
import shutil
import socket
import tempfile
import threading
import time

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

TMP = tempfile.mkdtemp(prefix="mde_pybridge_")

# 只注入顶层窗口的宿主桥桩：模拟 pywebview（iframe 内没有 window.pywebview）
STUB_TOP = r"""
(function(){
  if (window !== window.top) return;
  window.__calls = [];
  window.pywebview = { api: {
    api_version: function(){ return Promise.resolve('stub'); },
    pdf_save: function(abs, path){
      window.__calls.push(['pdf_save', String(abs), String(path)]);
      return Promise.resolve({ok:true, pages:3, path:path});
    },
    do_print: function(){ window.__calls.push(['do_print']); return Promise.resolve({ok:true}); },
    list_printers: function(){
      window.__calls.push(['list_printers']);
      return Promise.resolve({ok:true, printers:['StubPrinter']});
    },
    /* 量真值返回失败 → pagedTruePass 走 truth:null 分支，导出继续落盘 */
    pdf_measure: function(){ window.__calls.push(['pdf_measure']); return Promise.resolve({ok:false}); },
    set_tab_guard: function(){ return Promise.resolve(); }
  }};
})();
"""


def get_tab_frame(pg):
    """等 /shell 的页签 iframe 载入编辑器，返回 Frame。"""
    end = time.time() + 25
    while time.time() < end:
        for el in pg.query_selector_all("iframe.tab-frame"):
            try:
                fr = el.content_frame()
            except Exception:
                fr = None
            if fr is None:
                continue
            try:
                if fr.evaluate("!!document.getElementById('editor') && !!document.getElementById('ppPrint')"):
                    return fr
            except Exception:
                pass
        time.sleep(0.15)
    return None


def toasts_of(fr):
    return fr.evaluate(
        "Array.from(document.querySelectorAll('#mdToast .md-toast')).map(function(e){return e.textContent;})")


with sync_playwright() as p:
    b = p.chromium.launch()

    # ================= 1. /shell iframe 内使用父窗口桥 =================
    ctx = b.new_context(viewport={"width": 1280, "height": 820})
    ctx.add_init_script(STUB_TOP)

    def _route_pick(route):
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps({"ok": True, "path": "C:/tmp/demo.pdf"}))

    def _route_paged(route):
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps({"ok": True, "url": "/x/out.html"}))

    ctx.route("**/api/pick-save*", _route_pick)
    ctx.route("**/api/export-paged*", _route_paged)
    pg = ctx.new_page()
    errs = []
    pg.on("pageerror", lambda e: errs.append(str(e)))
    pg.goto(B + "/shell", wait_until="load")
    fr = get_tab_frame(pg)
    check("P0 /shell 页签 iframe 载入编辑器", fr is not None)

    if fr is not None:
        has_own = fr.evaluate("typeof window.pywebview")
        check("P1 模拟成立：iframe 内本窗无 window.pywebview", has_own == "undefined", has_own)

        # ---- P5 打印面板：do_print 经父窗口桥取到，不报不支持 ----
        fr.locator("#ppPrint").dispatch_event("click")
        time.sleep(0.4)
        pp = fr.evaluate("""(function(){
          var m=document.getElementById('ppMsg'), g=document.getElementById('ppGo');
          return {msg:(m?m.textContent:''), dis:!!(g&&g.disabled)};
        })()""")
        check("P5 iframe 内打印面板：不报不支持、前往按钮可用",
              pp["msg"] == "" and pp["dis"] is False, str(pp))
        time.sleep(0.3)
        calls = pg.evaluate("window.__calls.map(function(c){return c[0];})")
        check("P5b 打印面板经父窗口桥调了 list_printers", "list_printers" in calls, str(calls))

        # ---- P6 导出 PDF 全链路：经父窗口桥调 pdf_save ----
        fr.locator("#expPdf").dispatch_event("click")
        try:
            pg.wait_for_function("window.__calls.some(function(c){return c[0]==='pdf_save';})", timeout=10000)
        except Exception:
            pass
        time.sleep(0.4)
        saved = pg.evaluate("window.__calls.filter(function(c){return c[0]==='pdf_save';})")
        toasts = toasts_of(fr)
        exp_url = B + "/x/out.html"
        check("P6 iframe 内导出 PDF → 父窗口 pdf_save(abs, path)",
              len(saved) == 1 and saved[0][1] == exp_url and saved[0][2] == "C:/tmp/demo.pdf",
              str(saved))
        check("P6b 导出 PDF 成功 toast（不报当前环境不能导出）",
              any("PDF 已导出" in x and "demo.pdf" in x for x in toasts)
              and not any("不能导出" in x for x in toasts), str(toasts))
        check("P0b 全程零 pageerror", not errs, "; ".join(errs)[:160])
    ctx.close()

    # ================= 2. 无桥对照：浏览器直开 /shell =================
    ctx2 = b.new_context(viewport={"width": 1280, "height": 820})
    pg2 = ctx2.new_page()
    errs2 = []
    pg2.on("pageerror", lambda e: errs2.append(str(e)))
    pg2.goto(B + "/shell", wait_until="load")
    fr2 = get_tab_frame(pg2)
    check("P7a 无桥 /shell 页签 iframe 载入", fr2 is not None)
    if fr2 is not None:
        fr2.locator("#ppPrint").dispatch_event("click")
        time.sleep(0.4)
        pp2 = fr2.evaluate("""(function(){
          var m=document.getElementById('ppMsg'), g=document.getElementById('ppGo');
          return {msg:(m?m.textContent:''), dis:!!(g&&g.disabled)};
        })()""")
        check("P7b 无桥时打印面板仍报「不支持直接打印」",
              "不支持直接打印" in pp2["msg"] and pp2["dis"] is True, str(pp2))
        check("P7c 无桥全程零 pageerror", not errs2, "; ".join(errs2)[:160])
    ctx2.close()

    # ================= 3. 顶层 / 单页模式注入桥仍直接可用 =================
    ctx3 = b.new_context(viewport={"width": 1280, "height": 820})
    ctx3.add_init_script(STUB_TOP)
    pg3 = ctx3.new_page()
    errs3 = []
    pg3.on("pageerror", lambda e: errs3.append(str(e)))
    pg3.goto(B + "/", wait_until="load")
    pg3.wait_for_function("!!document.getElementById('ppPrint')", timeout=15000)
    pg3.locator("#ppPrint").dispatch_event("click")
    try:
        pg3.wait_for_function("window.__calls.some(function(c){return c[0]==='list_printers';})", timeout=8000)
    except Exception:
        pass
    pp3 = pg3.evaluate("""(function(){
      var m=document.getElementById('ppMsg'), g=document.getElementById('ppGo');
      return {msg:(m?m.textContent:''), dis:!!(g&&g.disabled)};
    })()""")
    check("P9 / 顶层直开：打印面板经本窗桥可用（旧路径不破）",
          pp3["msg"] == "" and pp3["dis"] is False, str(pp3))
    check("P9b 顶层零 pageerror", not errs3, "; ".join(errs3)[:160])
    ctx3.close()

    b.close()

# ================= 4. 静态钉死：裸读只剩 pyApi 一处 =================
src = io.open(os.path.join(HERE, "markdown-editor.html"), encoding="utf-8").read()
raw_expr = src.count("(window.pywebview && window.pywebview.api)")
check("P8a 裸读 (window.pywebview && window.pywebview.api) 全文件仅 1 处",
      raw_expr == 1, "count=%d" % raw_expr)
m = re.search(r"function pyApi\(\)\{(.*?)\n  \}", src, re.S)
blob = m.group(1) if m else ""
check("P8b pyApi 内含 window.parent.pywebview.api 同源回退",
      "window.parent.pywebview.api" in blob and "window.parent !== window" in blob)
consumers = ["function pagedTruePass", "function openPrintPanel", "function exportPdf"]
check("P8c 三处消费函数存在", all(c in src for c in consumers))
check("P8d 5 个消费点统一走 pyApi()", src.count("var api = pyApi();") == 5,
      "count=%d" % src.count("var api = pyApi();"))
check("P8e window.pywebview.api 字面量仅剩 pyApi 内 2 处",
      src.count("window.pywebview.api") == 2, "count=%d" % src.count("window.pywebview.api"))

shutil.rmtree(TMP, ignore_errors=True)
print("\nPASS %d / FAIL %d" % (ncheck[0] - len(fails), len(fails)))
sys.exit(1 if fails else 0)
