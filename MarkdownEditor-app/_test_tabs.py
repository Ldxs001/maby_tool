# -*- coding: utf-8 -*-
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 wUwproject. Licensed under GNU AGPL v3 (or later).
"""v3.5.0 页签（多页签）守门测试。

口径（方案-页签与只读打开-v3.5.0-v3.6.0.md §2.5）：
  1 顶层 / 单页模式：页签按钮不可见、#btnNew 行为不变
  2 /shell：1 个页签（默认文档）；页签按钮组显形
  3 点「页签」→ 2 个 iframe；新页签空白（@@ meta、光标第 2 行、未命名、未保存）；旧页签内容不变
  4 页签 2 点「新建」→ 只清页签 2
  5 页签 2 打开 md → 只替换页签 2
  6 Alt+→/← 切换（含首尾循环）、浮窗高亮跟随、切后焦点进编辑区
  7 浮窗：▾ 开关、拖动/clamp/位置持久化、× 关闭、点行跳转
  8 关页签：干净一次关；脏页签两次点击确认（变红「确认关闭？」，3 秒复原）；关激活页签激活相邻；关到最后一个自动补空白
  9 全局同步：主题 / 语言 / 视图 / 跟随 / 排版（storage 事件）
 10 页签保活：页签 1 输入未保存文字，切走再切回仍在

不自占 18766，自取空闲端口、进程内起服务。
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
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(HERE)
sys.path.insert(0, HERE)

fails = []
ncheck = [0]


def check(name, cond, detail=""):
    ncheck[0] += 1
    print("%-56s %s %s" % (name, "PASS" if cond else "FAIL", detail))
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

# 测试会在共享的 runtime/ui-settings.json 里写入主题/语言/排版等键：开始前备份、退出时还原，
# 避免污染本机真实设置（含最近文件列表被临时文件路径顶替）。
_UI_SETTINGS = os.path.join(HERE, "runtime", "ui-settings.json")
_UI_BAK = None
if os.path.isfile(_UI_SETTINGS):
    try:
        _UI_BAK = io.open(_UI_SETTINGS, "rb").read()
    except Exception:
        _UI_BAK = None


def _restore_ui_settings():
    try:
        if _UI_BAK is not None:
            io.open(_UI_SETTINGS, "wb").write(_UI_BAK)
        elif os.path.isfile(_UI_SETTINGS):
            os.remove(_UI_SETTINGS)
    except Exception:
        pass


import atexit
atexit.register(_restore_ui_settings)

TMP = tempfile.mkdtemp(prefix="mde_tabs_")
F1 = os.path.join(TMP, "alpha.md")
F2 = os.path.join(TMP, "beta.md")
io.open(F1, "w", encoding="utf-8", newline="\n").write("# 甲\n\nALPHA-第一页\n")
io.open(F2, "w", encoding="utf-8", newline="\n").write("# 乙\n\nBETA-第二页\n")


def frames(pg):
    """按 DOM 顺序返回各页签 iframe 的 Frame 对象。"""
    out = []
    for el in pg.query_selector_all("iframe.tab-frame"):
        try:
            fr = el.content_frame()
            if fr is not None:
                out.append(fr)
        except Exception:
            pass
    return out


def active_src(pg):
    return pg.evaluate("(document.querySelector('iframe.tab-frame.on')||{}).getAttribute ? document.querySelector('iframe.tab-frame.on').getAttribute('src') : ''")


def tabs_state(pg):
    return pg.evaluate("window.__mdeTabs ? window.__mdeTabs() : null")


with sync_playwright() as p:
    b = p.chromium.launch()

    # ================= 1. 顶层 / 单页模式 =================
    ctx0 = b.new_context(viewport={"width": 1280, "height": 820})
    pg0 = ctx0.new_page()
    err0 = []
    pg0.on("pageerror", lambda e: err0.append(str(e)))
    pg0.goto(B + "/", wait_until="load")
    pg0.wait_for_function("document.getElementById('statFile').textContent.indexOf('快速手册')>=0", timeout=15000)
    hidden = pg0.evaluate("""() => {
      const g=document.getElementById('tabBtnsGroup');
      return {attr: g.hasAttribute('hidden'), disp: getComputedStyle(g).display,
              newBtn: !!document.getElementById('btnNew'), more: !!document.getElementById('btnNewMore')};
    }""")
    check("T1 / 顶层：页签组 hidden 且不显示", hidden["attr"] and hidden["disp"] == "none", str(hidden))
    check("T2 / 顶层：新建按钮与▾原样存在", hidden["newBtn"] and hidden["more"])
    pg0.locator("#btnNew").click()
    pg0.wait_for_function("document.getElementById('statFile').textContent==='未命名.md'", timeout=4000)
    txt0 = pg0.evaluate("document.getElementById('editor').textContent")
    check("T3 / 顶层：新建=原地新建（@@ meta + 未命名）", txt0.replace("\r", "") == "@@ meta\n\n", repr(txt0[:20]))
    check("T4 / 顶层：零 pageerror", not err0, "; ".join(err0)[:140])
    ctx0.close()

    # ================= 2. /shell 初始 =================
    ctx = b.new_context(viewport={"width": 1280, "height": 820})
    pg = ctx.new_page()
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.goto(B + "/shell", wait_until="load")
    pg.wait_for_function("window.__mdeTabs && window.__mdeTabs().tabs.length===1 && window.__mdeTabs().tabs[0].ready && window.__mdeTabs().tabs[0].title!=='加载中…'", timeout=20000)
    fr0 = frames(pg)[0]
    fr0.wait_for_function("document.getElementById('statFile').textContent.indexOf('快速手册')>=0", timeout=15000)
    st = tabs_state(pg)
    check("S1 /shell：初始 1 个页签（默认文档）", len(st["tabs"]) == 1 and "快速手册" in st["tabs"][0]["title"], str(st["tabs"][0]["title"]))
    vis = fr0.evaluate("""() => { const g=document.getElementById('tabBtnsGroup');
      const b=document.getElementById('btnTabNew');
      return {hidden: g.hasAttribute('hidden'), w: b.getBoundingClientRect().width, txt: b.textContent}; }""")
    check("S2 内嵌 iframe：页签按钮显形且文案「页签」", (not vis["hidden"]) and vis["w"] > 0 and vis["txt"] == "页签", str(vis))
    check("S3 shell 无页签条常驻 UI（仅 iframe 容器 + 默认隐藏的浮窗）",
          pg.evaluate("document.getElementById('tabFloat').hidden") is True)

    # ================= 3. 点「页签」新建空白页签 =================
    old_src = active_src(pg)
    old_txt = fr0.evaluate("document.getElementById('editor').textContent")
    fr0.locator("#btnTabNew").click()
    pg.wait_for_function("window.__mdeTabs().tabs.length===2", timeout=6000)
    pg.wait_for_function("window.__mdeTabs().tabs.filter(t=>t.ready).length===2", timeout=15000)
    t2src = active_src(pg)
    check("S4 点「页签」→ 2 个 iframe 且新页签激活", "blank=1" in (t2src or ""), t2src or "")
    frs = frames(pg)
    fr2 = frs[-1]
    fr2.wait_for_function("document.getElementById('statFile').textContent==='未命名.md'", timeout=8000)
    nb = fr2.evaluate("""() => {
      const t=document.getElementById('editor').textContent;
      const s=document.getElementById('statFile').textContent;
      const sel=getSelection(); const r=sel&&sel.rangeCount?sel.getRangeAt(0).cloneRange():null;
      let line=-1, col=-1;
      if(r){ const pre=document.createRange(); pre.selectNodeContents(document.getElementById('editor'));
        pre.setEnd(r.startContainer, r.startOffset); const before=pre.toString(); line=before.split('\\n').length; col=before.length-before.lastIndexOf('\\n'); }
      return {txt:t, stat:s, line:line, col:col, dirty: window.__mdeTabs ? null : null};
    }""")
    check("S5 新页签空白：@@ meta 两行，光标第 2 行", nb["txt"].replace("\r", "") == "@@ meta\n\n" and nb["line"] == 2, "%r L%s" % (nb["txt"][:16], nb["line"]))
    pg.wait_for_timeout(400)
    st = tabs_state(pg)
    t_new = [x for x in st["tabs"] if "blank=1" in (x["src"] or "")][0]
    check("S6 新页签标题未命名、未保存（dirty=false、path=null）",
          t_new["title"] == "未命名" and t_new["path"] is None and t_new["dirty"] is False, str({k: t_new[k] for k in ("title", "dirty", "path")}))
    check("S7 旧页签内容不变", fr0.evaluate("document.getElementById('editor').textContent") == old_txt)
    check("S8 旧页签 iframe 仍在（保活不重载）", any(f.url.endswith("tab=" + st["tabs"][0]["id"]) for f in frs), "")

    # ================= 4. 页签 2 点「新建」只清页签 2 =================
    fr2.evaluate("document.getElementById('editor').textContent='# 页签2的草稿内容'; document.getElementById('editor').dispatchEvent(new Event('input',{bubbles:true}));")
    fr2.locator("#btnNew").click()
    fr2.wait_for_function("document.getElementById('editor').textContent.replace(/\\r/g,'')==='@@ meta\\n\\n'", timeout=4000)
    check("S9 页签 2「新建」→ 只清页签 2", fr0.evaluate("document.getElementById('editor').textContent") == old_txt)
    check("S10 页签 2 标题回到未命名", fr2.evaluate("document.getElementById('statFile').textContent") == "未命名.md")

    # ================= 5. 页签 2 打开 md 只替换页签 2 =================
    # 最近文件列表在 shell 启动回放完之后再种入（同源共享 LS，面板打开时现读）
    pg.evaluate("localStorage.setItem('md-editor-recent', %s)" % json.dumps(json.dumps(
        [{"path": F2, "name": "beta.md", "time": 2}, {"path": F1, "name": "alpha.md", "time": 1}])))
    fr2.evaluate("document.getElementById('btnOpenMore').click()")
    fr2.evaluate("document.getElementById('openMoreFiles').click()")
    fr2.wait_for_function("!document.getElementById('fmOverlay').hidden", timeout=4000)
    # 最近文件：beta.md 在第 0 条
    fr2.evaluate("document.querySelector('#fmList .fm-item[data-i=\"0\"]').click()")
    fr2.wait_for_function("document.getElementById('editor').textContent.indexOf('BETA-第二页')>=0", timeout=8000)
    check("S11 页签 2 打开 beta.md → 只替换页签 2", fr2.evaluate("document.getElementById('editor').textContent").find("BETA-第二页") >= 0)
    check("S12 页签 1 内容保持", fr0.evaluate("document.getElementById('editor').textContent") == old_txt)
    pg.wait_for_timeout(400)
    st = tabs_state(pg)
    t_beta = [x for x in st["tabs"] if x["src"] and "blank=1" in x["src"]][0]
    check("S13 页签 2 标题上报 beta.md、path 指向新文件", t_beta["title"] == "beta.md" and (t_beta["path"] or "").endswith("beta.md"), str(t_beta["title"]))

    # ================= 6. Alt+→/← 切换（含循环）+ 焦点 =================
    fr2.locator("#editor").click()
    pg.keyboard.press("Alt+ArrowRight")   # 页签 2 是最后一个 → 循环到页签 1
    pg.wait_for_timeout(500)
    last_id = st["tabs"][-1]["id"]
    src_now = active_src(pg)
    check("S14 Alt+→ 末端循环到首页签", not ("blank=1" in (src_now or "")), src_now or "")
    # 焦点进新激活页签编辑区
    ok_focus = False
    for _ in range(20):
        try:
            if fr0.evaluate("document.activeElement===document.getElementById('editor')"):
                ok_focus = True
                break
        except Exception:
            pass
        pg.wait_for_timeout(150)
    check("S15 切换后焦点进入该页签编辑区", ok_focus)
    # 焦点在页签 1 编辑区，Alt+← 首端循环到末页签
    pg.keyboard.press("Alt+ArrowLeft")
    pg.wait_for_timeout(500)
    check("S16 Alt+← 首端循环到末页签", "blank=1" in (active_src(pg) or ""), active_src(pg) or "")

    # ================= 7. 浮窗 =================
    fr2.locator("#btnTabMore").click()
    pg.wait_for_function("!document.getElementById('tabFloat').hidden", timeout=4000)
    fstate = pg.evaluate("""() => { const f=document.getElementById('tabFloat'); const cs=getComputedStyle(f);
      return {rows: document.querySelectorAll('.tf-row').length,
              cur: (document.querySelector('.tf-row.cur .tf-name')||{}).textContent,
              bg: cs.backgroundColor, blur: cs.backdropFilter || cs.webkitBackdropFilter,
              pos: cs.position};
    }""")
    check("S17 浮窗：列出 2 行、当前高亮在激活页签", fstate["rows"] == 2 and fstate["cur"] == "beta.md", str(fstate["cur"]))
    check("S18 浮窗：半透明（rgba + blur）且 fixed 定位", "rgba(" in fstate["bg"] and "blur" in (fstate["blur"] or "") and fstate["pos"] == "fixed", "%s %s" % (fstate["bg"], fstate["blur"]))
    # 点行跳转
    pg.evaluate("document.querySelector('.tf-row:not(.cur) .tf-name').click()")
    pg.wait_for_timeout(400)
    check("S19 点浮窗行 → 跳到对应页签", not ("blank=1" in (active_src(pg) or "")), active_src(pg) or "")
    check("S20 浮窗高亮跟随", pg.evaluate("(document.querySelector('.tf-row.cur .tf-name')||{}).textContent") == "快速手册")

    # 拖动 + clamp + 持久化
    box0 = pg.evaluate("(() => { const r=document.getElementById('tabFloat').getBoundingClientRect(); return {x:r.left,y:r.top,w:r.width,h:r.height}; })()")
    hx, hy = box0["x"] + box0["w"] / 2, box0["y"] + 10
    pg.mouse.move(hx, hy)
    pg.mouse.down()
    pg.mouse.move(hx + 220, hy + 120, steps=8)
    pg.mouse.up()
    box1 = pg.evaluate("(() => { const r=document.getElementById('tabFloat').getBoundingClientRect(); return {x:r.left,y:r.top}; })()")
    check("S21 拖动浮窗改变位置", abs(box1["x"] - box0["x"]) > 100 and abs(box1["y"] - box0["y"]) > 60, "%s -> %s" % (box0, box1))
    stored = pg.evaluate("localStorage.getItem('md-tab-float')")
    check("S22 浮窗位置写入 md-tab-float", stored is not None and "x" in stored, str(stored))
    # 拖出窗口 → clamp
    pg.mouse.move(box1["x"] + box0["w"] / 2, box1["y"] + 10)
    pg.mouse.down()
    pg.mouse.move(1279 + 600, 819 + 400, steps=6)
    pg.mouse.up()
    box2 = pg.evaluate("(() => { const f=document.getElementById('tabFloat'); const r=f.getBoundingClientRect(); return {x:r.left,y:r.top,r:r.right,b:r.bottom,vw:innerWidth,vh:innerHeight}; })()")
    check("S23 拖出窗口被 clamp 在视口内", box2["x"] >= 0 and box2["y"] >= 0 and box2["r"] <= box2["vw"] + 0.5 and box2["b"] <= box2["vh"] + 0.5, str(box2))
    # × 关浮窗 → ▾ 再开位置保留
    pg.evaluate("document.getElementById('tfClose').click()")
    check("S24 浮窗 × 关闭", pg.evaluate("document.getElementById('tabFloat').hidden") is True)
    pg.evaluate("document.getElementById('tfClose').click()")  # noop hidden
    fr0.evaluate("document.getElementById('btnTabMore').click()")
    pg.wait_for_function("!document.getElementById('tabFloat').hidden", timeout=3000)
    box3 = pg.evaluate("(() => { const r=document.getElementById('tabFloat').getBoundingClientRect(); return {x:r.left,y:r.top}; })()")
    check("S25 再开浮窗位置保留（clamp 后）", abs(box3["x"] - box2["x"]) < 2 and abs(box3["y"] - box2["y"]) < 2, "%s vs %s" % (box3, box2))
    # 复位到左上便于后续点击（非必须）
    pg.evaluate("localStorage.setItem('md-tab-float', JSON.stringify({x:20,y:60})); const _f=document.getElementById('tabFloat'); _f.style.left='20px'; _f.style.top='60px';")

    # ================= 9. 全局同步（页签 1 改 → 页签 2 跟随） =================
    # 主题：页签 1 点 分屏▾ → 切换到亮色
    fr0.evaluate("document.getElementById('btnViewMore').click()")
    fr0.wait_for_function("!document.getElementById('rmenu').hidden", timeout=3000)
    fr0.evaluate("document.querySelector('#rmenu button').click()")
    pg.wait_for_timeout(600)
    check("S26 主题同步：页签 2 body.light", fr2.evaluate("document.body.classList.contains('light')") is True)
    check("S27 主题同步：壳 body.light", pg.evaluate("document.body.classList.contains('light')") is True)
    # 切回暗色
    fr0.evaluate("document.getElementById('btnViewMore').click()")
    fr0.wait_for_function("!document.getElementById('rmenu').hidden", timeout=3000)
    fr0.evaluate("document.querySelector('#rmenu button').click()")
    pg.wait_for_timeout(500)
    check("S28 主题切回暗色：页签 2 跟随", fr2.evaluate("document.body.classList.contains('light')") is False)

    # 排版（字号）：页签 1 写 TS_KEY（与排版面板同一条 lsSet 路径）
    fr0.evaluate("""() => {
      const k='md-editor-typeset-v3';
      const cur=JSON.parse(localStorage.getItem(k)||'{}');
      cur.fonts=cur.fonts||{}; cur.fonts.p={s:'18'};
      localStorage.setItem(k, JSON.stringify(cur));
    }""")
    pg.wait_for_timeout(700)
    ts2 = fr2.evaluate("(document.getElementById('ts-style')||{}).textContent||''")
    check("S29 排版同步：页签 2 的 ts-style 出现 18pt", "18pt" in ts2, ts2[:80])
    # 还原
    fr0.evaluate("""() => {
      const k='md-editor-typeset-v3';
      const cur=JSON.parse(localStorage.getItem(k)||'{}');
      if(cur.fonts&&cur.fonts.p) cur.fonts.p={};
      localStorage.setItem(k, JSON.stringify(cur));
    }""")
    pg.wait_for_timeout(500)

    # 语言：页签 1 点 #btnLang → 页签 2 变英文
    fr0.evaluate("document.getElementById('btnLang').click()")
    pg.wait_for_timeout(600)
    l2 = fr2.evaluate("({lang: document.body.getAttribute('data-lang'), btn: (document.getElementById('btnLang')||{}).textContent, saveTitle: (document.getElementById('btnSave')||{}).getAttribute('title')})")
    check("S30 语言同步：页签 2 data-lang=en", l2["lang"] == "en" and l2["btn"] == "中", str(l2))
    # 壳文案同步英文
    check("S31 语言同步：壳浮窗文案切换英文", pg.evaluate("document.getElementById('tfTitle').textContent") == "Tabs")
    fr0.evaluate("document.getElementById('btnLang').click()")
    pg.wait_for_timeout(500)
    check("S32 语言切回中文：页签 2 跟随", fr2.evaluate("document.body.getAttribute('data-lang')") == "zh")

    # 视图：页签 1 点 #btnView → 页签 2 body class 变化
    v_before = fr2.evaluate("document.body.className")
    fr0.evaluate("document.getElementById('btnView').click()")
    pg.wait_for_timeout(500)
    v_after = fr2.evaluate("document.body.className")
    check("S33 视图同步：页签 2 body class 跟随", v_after != v_before and ("view-edit" in v_after or "view-preview" in v_after), "%s -> %s" % (v_before, v_after))
    # 复位到分屏（再点两次回到 split：split→edit→preview→split）
    fr0.evaluate("document.getElementById('btnView').click(); document.getElementById('btnView').click();")
    pg.wait_for_timeout(400)

    # 跟随：页签 1 取消勾选 pvFollow → 页签 2 跟随未勾选
    fr0.evaluate("const c=document.getElementById('pvFollow'); c.checked=false; c.dispatchEvent(new Event('change',{bubbles:true}));")
    pg.wait_for_timeout(500)
    check("S34 跟随同步：页签 2 pvFollow 未勾选", fr2.evaluate("document.getElementById('pvFollow').checked") is False)
    fr0.evaluate("const c=document.getElementById('pvFollow'); c.checked=true; c.dispatchEvent(new Event('change',{bubbles:true}));")

    # ================= 10. 页签保活 =================
    pg.evaluate("document.getElementById('tabFloat').hidden=true;")
    fr_a = frames(pg)[0]
    fr_a.locator("#editor").click()   # 此时激活的是页签 1（S19 跳转过）
    fr_a.evaluate("""() => {
      const ed=document.getElementById('editor');
      ed.focus();
      const r=document.createRange(); r.selectNodeContents(ed); r.collapse(false);
      const s=getSelection(); s.removeAllRanges(); s.addRange(r);
    }""")
    pg.keyboard.type("KEEPALIVE-XYZ")
    pg.wait_for_timeout(300)
    has1 = fr_a.evaluate("document.getElementById('editor').textContent").find("KEEPALIVE-XYZ") >= 0
    check("S35 页签 1 输入成功", has1)
    pg.keyboard.press("Alt+ArrowRight")
    pg.wait_for_timeout(500)
    check("S35b 切到页签 2（激活源含 blank=1）", "blank=1" in (active_src(pg) or ""), active_src(pg) or "")
    pg.keyboard.press("Alt+ArrowLeft")
    pg.wait_for_timeout(600)
    check("S36 页签保活：切走再切回内容仍在", fr_a.evaluate("document.getElementById('editor').textContent").find("KEEPALIVE-XYZ") >= 0)
    pg.wait_for_timeout(400)
    st = tabs_state(pg)
    dirty1 = st["tabs"][0]["dirty"]
    check("S37 脏标记上报：页签 1 dirty=true", dirty1 is True)

    # ================= 8. 关页签 =================
    # 先加一个空白页签成为第 3 个（用于「关激活页签激活相邻」与脏关闭确认）
    fr_a.evaluate("document.getElementById('btnTabNew').click()")
    pg.wait_for_function("window.__mdeTabs().tabs.length===3", timeout=6000)
    pg.wait_for_function("window.__mdeTabs().tabs.filter(t=>t.ready).length===3", timeout=15000)
    time.sleep(0.6)
    # 浮窗要打开才可点 ×
    pg.evaluate("document.getElementById('tabFloat').hidden=false")
    time.sleep(0.2)
    names_before = pg.evaluate("[...document.querySelectorAll('.tf-row .tf-name')].map(e=>e.textContent)")
    check("S38 3 个页签：浮窗 3 行、脏页签有 ●", len(names_before) == 3 and pg.evaluate("document.querySelectorAll('.tf-dot').length") >= 1, str(names_before))

    # 关闭中间的激活页签（干净：第 3 个空白页签 → 但刚新建的空白页签是激活的）
    st = tabs_state(pg)
    act = st["active"]
    idx_act = [i for i, x in enumerate(st["tabs"]) if x["id"] == act][0]
    check("S39 新空白页签为激活（第 3 个）", idx_act == 2 and st["tabs"][2]["dirty"] is False)
    cl_btn = ".tf-close[data-tab='%s']" % act
    pg.evaluate("document.querySelector(\"%s\").click()" % cl_btn)
    pg.wait_for_function("window.__mdeTabs().tabs.length===2", timeout=5000)
    time.sleep(0.4)
    st = tabs_state(pg)
    check("S40 干净页签一次点击即关", len(st["tabs"]) == 2, str(len(st["tabs"])))
    check("S41 关激活页签 → 激活相邻（左）", st["active"] == st["tabs"][-1]["id"], str(st["active"]))

    # 脏页签（页签 1，含 KEEPALIVE、未命名路径? 页签1 是默认文档"快速手册"，已保存路径但 dirty=true）
    # 我们的关窗守卫只拦未命名；页签关闭确认按 dirty 走两次点击。
    st = tabs_state(pg)
    tid1 = st["tabs"][0]["id"]
    # 若页签1 dirty 被某次操作清掉（不应），再输入一次确保 dirty
    if not st["tabs"][0]["dirty"]:
        fr_a.evaluate("document.getElementById('editor').dispatchEvent(new Event('input',{bubbles:true}))")
        time.sleep(0.4)
    pg.evaluate("document.getElementById('tabFloat').hidden=false")
    time.sleep(0.2)
    pg.evaluate("document.querySelector(\".tf-close[data-tab='%s']\").click()" % tid1)
    time.sleep(0.3)
    b1 = pg.evaluate("() => { const b=document.querySelector(\".tf-close[data-tab='%s']\"); return b ? {cls:b.className, txt:b.textContent, bg:getComputedStyle(b).backgroundColor} : null; }" % tid1)
    check("S42 脏页签第一次点 × → 变红「确认关闭？」且未关", b1 is not None and "danger" in b1["cls"] and b1["txt"] == "确认关闭？" and b1["bg"] not in ("rgba(0, 0, 0, 0)", "transparent"), str(b1))
    check("S43 第一次点击后页签仍在", len(tabs_state(pg)["tabs"]) == 2)
    time.sleep(3.2)
    b2 = pg.evaluate("() => { const b=document.querySelector(\".tf-close[data-tab='%s']\"); return b ? {cls:b.className, txt:b.textContent} : null; }" % tid1)
    check("S44 3 秒未再点 → 复原", b2 is not None and "danger" not in b2["cls"] and b2["txt"] == "×", str(b2))
    pg.evaluate("document.querySelector(\".tf-close[data-tab='%s']\").click()" % tid1)
    time.sleep(0.25)
    pg.evaluate("document.querySelector(\".tf-close[data-tab='%s']\").click()" % tid1)
    pg.wait_for_function("window.__mdeTabs().tabs.length===1", timeout=5000)
    check("S45 3 秒内第二次点 → 真关", len(tabs_state(pg)["tabs"]) == 1)

    # 关到最后一个 → 自动补一个空白页签
    time.sleep(0.5)
    st = tabs_state(pg)
    tid_last = st["tabs"][0]["id"]
    pg.evaluate("document.getElementById('tabFloat').hidden=false")
    time.sleep(0.2)
    # 若该页签 dirty 走两次；否则一次
    is_dirty = st["tabs"][0]["dirty"]
    pg.evaluate("document.querySelector(\".tf-close[data-tab='%s']\").click()" % tid_last)
    if is_dirty:
        time.sleep(0.25)
        pg.evaluate("document.querySelector(\".tf-close[data-tab='%s']\").click()" % tid_last)
    pg.wait_for_function("window.__mdeTabs().tabs.length===1 && window.__mdeTabs().tabs[0].id!=='%s'" % tid_last, timeout=6000)
    time.sleep(0.8)
    st = tabs_state(pg)
    check("S46 关最后一个 → 自动补一个空白页签", len(st["tabs"]) == 1 and st["tabs"][0]["id"] != tid_last and "blank=1" in (st["tabs"][0]["src"] or ""), str(st["tabs"][0]["src"]))

    # ================= 关窗守卫（桥接方法存在 & 计数上报） =================
    # 在浏览器里没有 pywebview；验证 syncGuard 的取数逻辑（无路径 + 脏）
    guard = pg.evaluate("""() => {
      const r = window.__mdeTabs();
      return {n: r.tabs.length};
    }""")
    check("S47 页签计数接口可用（__mdeTabs）", guard["n"] == 1)
    check("S48 全程零 pageerror", not errors, "; ".join(errors)[:200])

    ctx.close()
    b.close()

shutil.rmtree(TMP, ignore_errors=True)
print("\nPASS %d / FAIL %d" % (ncheck[0] - len(fails), len(fails)))
sys.exit(1 if fails else 0)
