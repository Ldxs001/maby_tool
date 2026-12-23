# -*- coding: utf-8 -*-
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 wUwproject. Licensed under GNU AGPL v3 (or later).
"""mermaid 渲染失败错误提示只留在预览容器内（playwright 真浏览器）。

mermaid 10 渲染失败时会把 error diagram 画进 body 下的 #d<id> 容器且不清理
（成功路径会自己删），每失败一次多一个、堆成页底一栏；修复后 catch 里即时移除。

断言出口清单（单出口：预览 DOM + body）：
- 失败图：.diagram 内显示 .diagram-err 与原文，body 无 div[id^="dmmd-"]
- 成功图：同文档另一块 graph TD 正常出 svg（回归）
- 连续两次失败仍零残留（旧行为会堆两个）
- 零 pageerror
不复用 18766：本机常驻的 MSIX 安装版会占该端口并返回旧页面（假失败），
故自取空闲端口、进程内起 md_server。"""
import sys
import os
import socket
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

fails = []


def check(name, cond, detail=""):
    print("%-44s %s %s" % (name, "PASS" if cond else "FAIL", detail))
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

DOC1 = ("# 图表\n\n```mermaid\n```\n\n```mermaid\ngraph TD\nA-->B\n```\n")
DOC2 = ("# 图表\n\n```mermaid\n   \n```\n\n```mermaid\ngraph TD\nA-->B\n```\n")

INJECT = """(t) => {
  const ed = document.getElementById('editor');
  ed.textContent = t;
  ed.dispatchEvent(new Event('input', {bubbles: true}));
}"""
PROBE = """() => {
  const ds = Array.from(document.querySelectorAll('.diagram[data-diagram="mermaid"]'));
  const d0 = ds[0], d1 = ds[1];
  return {
    n: ds.length,
    err: d0 ? ((d0.querySelector('.diagram-err') || {}).textContent || '') : '',
    ok0: d0 ? d0.classList.contains('diagram-ok') : false,
    svg1: d1 ? !!d1.querySelector('svg') : false,
    ok1: d1 ? d1.classList.contains('diagram-ok') : false,
    stray: document.querySelectorAll('body > div[id^="dmmd-"]').length
  };
}"""

with sync_playwright() as p:
    b = p.chromium.launch()
    pg = b.new_page()
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.goto("http://127.0.0.1:%d/?file=" % PORT)
    pg.wait_for_timeout(700)

    pg.evaluate(INJECT, DOC1)
    pg.wait_for_function(
        "document.querySelectorAll('.diagram[data-diagram=\"mermaid\"][data-done]').length >= 2",
        timeout=20000)
    pg.wait_for_timeout(300)
    r1 = pg.evaluate(PROBE)
    check("D1 失败图错误提示在预览容器内", "No diagram type detected" in r1["err"],
          repr(r1["err"][:60]))
    check("D2 失败图未标 diagram-ok", r1["ok0"] is False)
    check("D3 成功图正常出 svg（回归）", r1["svg1"] and r1["ok1"])
    check("D4 首次失败 body 零残留", r1["stray"] == 0, "stray=%d" % r1["stray"])

    # 连续第二次失败（旧行为每个失败留一个 #dmmd-N）
    pg.evaluate(INJECT, DOC2)
    pg.wait_for_timeout(1200)
    pg.wait_for_function(
        "document.querySelectorAll('.diagram[data-diagram=\"mermaid\"][data-done]').length >= 2",
        timeout=20000)
    pg.wait_for_timeout(300)
    r2 = pg.evaluate(PROBE)
    check("D5 二次失败仍零残留", r2["stray"] == 0, "stray=%d" % r2["stray"])
    check("D6 二次失败错误仍在容器内", "No diagram type detected" in r2["err"])
    check("D7 零 pageerror", not errors, "; ".join(errors)[:120])

    b.close()

print("\nPASS %d / FAIL %d" % (7 - len(fails), len(fails)))
sys.exit(1 if fails else 0)
