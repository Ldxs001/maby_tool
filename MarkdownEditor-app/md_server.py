# -*- coding: utf-8 -*-
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 wUwproject. Licensed under GNU AGPL v3 (or later).
"""
MD 编辑器本地后端 + 系统托盘（纯标准库，零第三方依赖）
- 标准库 http.server 提供页面 / 读文件 / 写文件路由
- 仅在 127.0.0.1 监听，单实例（由 md_launch.pyw 负责端口占用检测）
- 托盘用 ctypes 直接调用 Shell_NotifyIcon，无 pystray；失败则降级无托盘常驻
- LLM 客户端（润色/注解）为纯标准库 urllib 实现，见 llm_client.py
本文件与 markdown-editor.html 一同分发，配合内置 python/ 即可在任意 Windows 运行。
"""
import http.server
import itertools
import io
import base64
import time
import subprocess
import tempfile
import socketserver
import socket
import shutil
import errno
import threading
import os
import sys
import json
import re
import struct
import zlib
import atexit
import zipfile
import urllib.parse
import urllib.request
import webbrowser
import html as html_module

try:
    if os.path.dirname(os.path.abspath(__file__)) not in sys.path:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import llm_client as _llm
except Exception as _e:
    _llm = None
    try:
        os.makedirs(os.path.join(os.path.dirname(os.path.abspath(__file__)), "runtime"), exist_ok=True)
        with io.open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                  "runtime", "_llm.err"), "w", encoding="utf-8") as _f:
            _f.write(repr(_e))
    except Exception:
        pass

try:
    if os.path.dirname(os.path.abspath(__file__)) not in sys.path:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import rag_client as _ragc
    import web_search as _ws_mod
except Exception as _e:
    _ragc = None
    _ws_mod = None
    try:
        os.makedirs(os.path.join(os.path.dirname(os.path.abspath(__file__)), "runtime"), exist_ok=True)
        with io.open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                  "runtime", "_ragc.err"), "w", encoding="utf-8") as _f:
            _f.write(repr(_e))
    except Exception:
        pass

PORT = int(os.environ.get("MD_PORT") or 18766)  # MD_PORT：多实例/测试隔离用，默认不变
HERE = os.path.dirname(os.path.abspath(__file__))
EDITOR_HTML = os.path.join(HERE, "markdown-editor.html")
MD_SERVER_VERSION = 161  # 每次服务端路由/能力变更时 +1；md_launch 依此自愈换代（161：只读打开——GET /api/ref 只读二进制（白名单扩展名+MIME+no-store，不写盘不清理资产）、/api/open-path 用系统程序打开、/static 补 .mjs/.wasm/.bcmap/.pfb；160：多页签壳页 /shell——根 / 仍是编辑器单页模式，md_app 与 /open 指向 /shell；159：表格列对齐重写——分隔行只认 :-- / --: / :--: / -t- / -m- / -b- 及其组合，新增 D410；docx 单元格垂直/水平对齐；旧进程须被强杀重开；158：表格合并单元格——docx 导出支持 colspan/rowspan（gridSpan/vMerge），旧进程须被强杀重开；157：run-llm 空数据试跑闸——生成后真跑、报错反馈重写一轮、trial/retried 随响应返回，旧进程须被强杀重开；156：front matter 面板只读化——通道 a 回写移除、列表聚合显示与提示文案换代，旧进程须被强杀重开；155：英文界面补漏——词表、扫描根与三处浮层文案随页面换代，旧进程须被强杀重开；154：内置文档拆三份——快速手册为默认、实操手册改名、图解手册走 /static/docs/ 由 iframe 载入；153：引用块 CSS 生成器收口与导出模板调用；152：@@ blank{break} 的分页 CSS、页数测量镜像与搬页模拟；151：元数据档案锁位在已存在路径补回）

_APP_VERSION = ""       # 缓存：CHANGELOG.md 首个版本号（与 detect_version 同源）

def _app_version():
    """产品版本号单一来源 = CHANGELOG.md 首个版本标题（installer/_build_installer.py
    detect_version 同口径）。读取失败返回空串，前端显示「版本 -」，不抛错。"""
    global _APP_VERSION
    if _APP_VERSION:
        return _APP_VERSION
    try:
        with io.open(os.path.join(HERE, "CHANGELOG.md"), "r", encoding="utf-8") as f:
            m = re.search(r"^#{1,3}\s*v?(\d+\.\d+\.\d+)", f.read(4096), re.M)
        _APP_VERSION = m.group(1) if m else ""
    except Exception:
        _APP_VERSION = ""
    return _APP_VERSION

# ---------- v2.40.1 自动化写围栏 ----------
# 前端在自动化浏览器（Playwright/CDP，navigator.webdriver=true）里会给全部
# API 请求附加 X-MD-Automation: 1 头；本端对"目标路径由客户端给定"的写盘
# 端点启用硬围栏：目标只许落在草场白名单（项目 Temp/、系统临时目录，外加
# Temp/_md_test_lock.json 中 allow_dirs 追加项），其余一律拒绝。
# 人工使用永不带此头，行为零变化。事故背景：2026-11-05 使用指南被测试覆盖。
_TEST_LOCK_FILE = os.path.join(HERE, "Temp", "_md_test_lock.json")

def _fence_allow_roots():
    roots = [os.path.normcase(os.path.join(HERE, "Temp")),
             os.path.normcase(tempfile.gettempdir())]
    try:
        with io.open(_TEST_LOCK_FILE, "r", encoding="utf-8") as _f:
            for _d in (json.loads(_f.read()).get("allow_dirs") or []):
                roots.append(os.path.normcase(os.path.abspath(_d)))
    except Exception:
        pass
    return roots

def _auto_write_guard(is_auto, *targets):
    """is_auto 为 False 直接放行；否则 targets 必须全部落在草场白名单内。"""
    if not is_auto:
        return
    _roots = _fence_allow_roots()
    for _t in targets:
        if not _t:
            continue
        _p = os.path.normcase(os.path.abspath(str(_t)))
        if not any(_p == _r or _p.startswith(_r.rstrip(os.sep) + os.sep)
                   for _r in _roots):
            raise PermissionError(
                "自动化会话禁止写入测试草场以外的路径（" + _p + "）；"
                "如确需写该路径，请把它加入 Temp/_md_test_lock.json 的 allow_dirs。")


# MSIX 商城版判定（微软商店政策 11.16 的"报告 AI 生成内容"入口用）：
# 商城包与侧载包恒落在 WindowsApps 之下，Release 安装包/便携形态不会。
# 判定结果只用于给 <body> 注 data-msix 属性（前端据此渲染举报按钮），
# 不改变任何其他行为。
_IS_MSIX = ('windowsapps' in HERE.lower()
            or 'windowsapps' in (sys.executable or '').lower())

# 举报收件邮箱（微软商店政策 11.16「报告 AI 生成内容」入口用）：
# 真地址只存在于构建产物——安装目录下的 _report_mail.txt（不入库），
# 源码仓库恒不含明文。缺文件 / 格式不合法 → 空串，前端隐藏「打开邮件
# 客户端」按钮、只留复制路径，不报错、不降级其它功能。
def _read_report_mail():
    p = os.path.join(HERE, "_report_mail.txt")
    try:
        with io.open(p, "r", encoding="utf-8") as f:
            for ln in f:
                v = ln.strip()
                if v:
                    if "@" in v and " " not in v and len(v) <= 120:
                        return v
                    return ""
    except Exception:
        pass
    return ""

_REPORT_MAIL = _read_report_mail()

# ---------- 可写 runtime 目录 ----------
# 普通安装（目录可写）：runtime 留在安装目录，历史行为零变化。
# 只读安装目录（MSIX 商城包落在 WindowsApps，或其他只读位置）：runtime
# 整体回退到 %LOCALAPPDATA%\MDEditor\runtime；包内 runtime/runs 的 run 库
# 种子在此模式下首次运行补种到可写目录。判定方式 = 探针写测试，不猜 ACL。
def _resolve_runtime_dir():
    rt = os.path.join(HERE, "runtime")
    probe = os.path.join(rt, ".writable")
    try:
        os.makedirs(rt, exist_ok=True)
        with io.open(probe, "w", encoding="utf-8") as _f:
            _f.write("ok")
        os.remove(probe)
        return rt
    except Exception:
        pass
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    alt = os.path.join(base, "MDEditor", "runtime")
    try:
        os.makedirs(alt, exist_ok=True)
    except Exception:
        alt = tempfile.gettempdir()
    return alt

RUNTIME_DIR = _resolve_runtime_dir()

if RUNTIME_DIR != os.path.join(HERE, "runtime"):
    # 回退模式：只读包内带一份 run 库种子，缺哪个补哪个（幂等）。
    try:
        _seed_src = os.path.join(HERE, "runtime", "runs")
        _seed_dst = os.path.join(RUNTIME_DIR, "runs")
        if os.path.isdir(_seed_src):
            os.makedirs(_seed_dst, exist_ok=True)
            for _fn in os.listdir(_seed_src):
                if _fn.endswith(".py"):
                    _dst = os.path.join(_seed_dst, _fn)
                    if not os.path.exists(_dst):
                        shutil.copy2(os.path.join(_seed_src, _fn), _dst)
    except Exception:
        pass

SETTINGS_PATH = os.path.join(RUNTIME_DIR, "settings.json")

# ---------- low runner（v2.4）：文档内参数值的自动化计算 ----------
# run 库（编辑器级统一管理，所有文档共用；分发 = 拷 runs 目录）。
# 三方包：pip --target runtime/pylibs 安装，执行时挂 PYTHONPATH——
# 编辑器只管通道不管装包（集成边界）。run 代码 cwd=run_cache（作图落此处）。
RUNS_DIR = os.path.join(RUNTIME_DIR, "runs")
PYLIBS_DIR = os.path.join(RUNTIME_DIR, "pylibs")
RUN_CACHE_DIR = os.path.join(RUNTIME_DIR, "run_cache")
PORTABLE_PY = os.path.join(HERE, "python", "python.exe")


# ---------------------------------------------------------------------------
# 本机字体的「真实面」枚举（v2.33.0）
# ---------------------------------------------------------------------------
# 旧实现把注册表 value 名按 & 拆开直接当字体名返回，于是 "Microsoft YaHei
# Light" 与 "Microsoft YaHei" 并列摆在下拉里。问题不在列得全不全，而在**选了
# 不生效且无提示**：实测（2026-11-04，DOM 宽度判定，见 _probe_v233_weight2.py）
#   font-family:"Microsoft YaHei Light"   → 1119.20（命中 Light 面）
#   font-family:"Arial Bold"             → 1187.02（= sans-serif，回落）
#   font-family:"Arial"; font-weight:700 → 1172.47（命中 Bold 面）
# 同一个「带样式后缀的名字」，Light 有效、Bold 无效——差别在字体文件自身的
# name 表：非 RIBBI 字重（Light/Semibold/Black…）是独立 family 名，RIBBI
# （Regular/Bold/Italic/Bold Italic）不是。靠词表猜后缀必然出错，故改为直接读
# 字体文件的 name / OS/2 表，取确定性的四项：
#   fam1      name ID 1，CSS 的 font-family 用这个名字（实测两种情况都对）
#   sub2      name ID 2，判断要不要额外加粗/斜体
#   full      name ID 4，给人看的显示名
#   usWeightClass OS/2 偏移 4，CSS font-weight 的真值
# 判例：msyhl.ttc 的 usWeightClass 是 290 而不是 300——写 300 浏览器也能就近
# 匹配到 Light，但「真值」才谈得上确定性，所以坚持取表里的数。
# Word 侧同源于此：rFonts 写 fam1，weight>=600 再加 w:b。Light 的 fam1 本身
# 就是「Microsoft YaHei Light」，Word 字体列表里有这一条，于是 docx 无需拼后缀。
# 不引入 fontTools：便携发行版 python/Lib/site-packages 里没有它，为读三个表
# 拉 10MB 依赖不划算。这里只 seek 读表目录/name/OS2，单文件毫秒级，零依赖。
_SFNT_NAME_WANT = (1, 2, 4, 16, 17)


def _sfnt_pick_name(recs):
    """从 name 表记录里挑出 (nameID -> 字符串)。优先英文 0x409，再 0x804。"""
    best = {}
    for pid, eid, lid, nid, raw in recs:
        if nid not in _SFNT_NAME_WANT:
            continue
        try:
            s = raw.decode("utf-16-be") if pid in (0, 3) else raw.decode("latin-1")
        except Exception:
            continue
        s = s.strip()
        if not s:
            continue
        rank = 0 if lid == 0x409 else (1 if lid == 0x804 else 2)
        if nid not in best or rank < best[nid][0]:
            best[nid] = (rank, s)
    return {k: v[1] for k, v in best.items()}


def _read_one_face(fh, off):
    """读一个 sfnt face（ttc 里第 off 字节起）的 name/OS2/head 摘要。"""
    fh.seek(off)
    hdr = fh.read(12)
    if len(hdr) < 12:
        return None
    num = struct.unpack_from(">H", hdr, 4)[0]
    if num <= 0 or num > 512:
        return None
    fh.seek(off + 12)
    dir_raw = fh.read(16 * num)
    if len(dir_raw) < 16 * num:
        return None
    tabs = {}
    for i in range(num):
        tag, _chk, toff, tlen = struct.unpack_from(">4sIII", dir_raw, i * 16)
        tabs[tag] = (toff, tlen)
    if b"name" not in tabs:
        return None
    noff, nlen = tabs[b"name"]
    if nlen <= 0 or nlen > 4 << 20:
        return None
    fh.seek(noff)
    nb = fh.read(nlen)
    if len(nb) < 6:
        return None
    _fmt, count, str_off = struct.unpack_from(">HHH", nb, 0)
    recs = []
    p = 6
    for _ in range(min(count, 4096)):
        if p + 12 > len(nb):
            break
        pid, eid, lid, nid, ln, so = struct.unpack_from(">HHHHHH", nb, p)
        p += 12
        s = str_off + so
        if s < 0 or s + ln > len(nb) or ln > 4096:
            continue
        recs.append((pid, eid, lid, nid, nb[s:s + ln]))
    names = _sfnt_pick_name(recs)
    fam1 = names.get(1) or names.get(16)
    if not fam1:
        return None
    sub2 = names.get(2) or names.get(17) or "Regular"
    full = names.get(4) or (fam1 if sub2.lower() == "regular" else fam1 + " " + sub2)
    wt = 400
    if b"OS/2" in tabs:
        ooff, olen = tabs[b"OS/2"]
        if olen >= 6:
            try:
                fh.seek(ooff + 4)
                wt = struct.unpack(">H", fh.read(2))[0]
            except Exception:
                wt = 400
    if not (1 <= wt <= 1000):
        wt = 400
    italic = False
    if b"head" in tabs:
        hoff, hlen = tabs[b"head"]
        if hlen >= 46:
            try:
                fh.seek(hoff + 44)
                italic = bool(struct.unpack(">H", fh.read(2))[0] & 0x02)
            except Exception:
                italic = False
    if not italic:
        _s = sub2.lower()
        italic = ("italic" in _s) or ("oblique" in _s)
    return {"fam1": fam1, "sub2": sub2, "full": full, "w": wt,
            "i": 1 if italic else 0}


def _read_font_faces_file(path):
    """一个字体文件 → 全部 face。ttc/otc 逐个子字体读。"""
    out = []
    try:
        fh = open(path, "rb")
    except OSError:
        return out
    try:
        head = fh.read(12)
        if len(head) < 12:
            return out
        if head[:4] == b"ttcf":
            n = struct.unpack_from(">I", head, 8)[0]
            n = max(0, min(n, 64))
            raw = fh.read(4 * n)
            offs = list(struct.unpack_from(">%dI" % n, raw, 0)) if n else []
        else:
            offs = [0]
        for off in offs:
            try:
                fa = _read_one_face(fh, off)
            except Exception:
                fa = None
            if fa:
                out.append(fa)
    except Exception:
        pass
    finally:
        try:
            fh.close()
        except Exception:
            pass
    return out


def _font_registry_items():
    """注册表 → [(注册名, 文件绝对路径)]。不拆 &（拆了会造出假字体名）。"""
    items = []
    try:
        import winreg
    except Exception:
        return items
    windir = os.environ.get("WINDIR", r"C:\Windows")
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            k = winreg.OpenKey(
                hive, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Fonts")
        except OSError:
            continue
        i = 0
        while True:
            try:
                name, val, _t = winreg.EnumValue(k, i)
                i += 1
            except OSError:
                break
            if not isinstance(val, str) or not val:
                continue
            name = re.sub(r"\s*\((TrueType|OpenType|PostScript)\)$", "",
                          name, flags=re.IGNORECASE)
            p = val if os.path.isabs(val) else os.path.join(windir, "Fonts", val)
            items.append((name, p))
        try:
            winreg.CloseKey(k)
        except OSError:
            pass
    return items


_FACES_LOCK = threading.Lock()
_FACES_MEMO = {"sig": None, "faces": None}


def _enum_font_faces():
    """本机全部字体面，按 (fam1, weight, italic) 去重。

    返回值每项：{"n": 显示名, "f": fam1, "w": usWeightClass, "i": 0/1}
    结果落盘缓存（runtime/fonts-cache.json），键为注册表条目数 + 文件 mtime
    之和——装/删字体后自动失效，无需手动清缓存。
    """
    items = _font_registry_items()
    if not items:
        return []
    sig = "%d:%d" % (len(items), int(sum(
        (os.path.getmtime(p) if os.path.exists(p) else 0) for _n, p in items)))
    with _FACES_LOCK:
        if _FACES_MEMO["sig"] == sig and _FACES_MEMO["faces"]:
            return _FACES_MEMO["faces"]
        cache_p = os.path.join(RUNTIME_DIR, "fonts-cache.json")
        try:
            with io.open(cache_p, encoding="utf-8") as fh:
                cd = json.load(fh)
            if cd.get("v") == 2 and cd.get("sig") == sig and cd.get("faces"):
                _FACES_MEMO["sig"] = sig
                _FACES_MEMO["faces"] = cd["faces"]
                return cd["faces"]
        except Exception:
            pass
        per_file = {}
        seen = {}
        for _name, p in items:
            if p not in per_file:
                per_file[p] = _read_font_faces_file(p)
            for fa in per_file[p]:
                key = (fa["fam1"].lower(), fa["w"], fa["i"])
                cur = seen.get(key)
                if cur is None:
                    seen[key] = {"n": fa["full"], "f": fa["fam1"],
                                 "w": fa["w"], "i": fa["i"]}
                elif len(fa["full"]) < len(cur["n"]):
                    # 同 face 多个显示名时取较短者（"Arial Bold" 优于
                    # "Arial Bold & Arial Bold Italic" 这类拼串）
                    cur["n"] = fa["full"]
        faces = sorted(seen.values(), key=lambda d: d["n"].lower())
        _FACES_MEMO["sig"] = sig
        _FACES_MEMO["faces"] = faces
        try:
            os.makedirs(RUNTIME_DIR, exist_ok=True)
            with io.open(cache_p, "w", encoding="utf-8") as fh:
                fh.write(json.dumps({"v": 2, "sig": sig, "faces": faces},
                                    ensure_ascii=False))
        except Exception:
            pass
        return faces



# 子进程一律不带控制台（v2.9.0 修）：本服务跑在 pythonw.exe 里（GUI 子系统、
# 无控制台），被拉起的 python.exe 是控制台程序——不指定 CREATE_NO_WINDOW 时
# Windows 必须为每个子进程新建一个 conhost.exe。实测（pythonw 当父进程，8 次
# run 一组）：无 flags 均 0.386s、净增 2 个 conhost；带 flags 均 0.058s、净增 0。
# 更要紧的是控制台初始化失败会弹「应用程序无法正常启动(0xc0000142)」，进程挂在
# 对话框上不退出，父进程等 stdout EOF 等满 10s 才 kill，前端误报"执行超时"。
# 非 Windows 上该常量为 0，等价于不传。
_NO_WIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
for _d in (RUNS_DIR, RUN_CACHE_DIR):
    try:
        os.makedirs(_d, exist_ok=True)
    except Exception:
        pass

# UI 状态服务端持久化（v2.0.x）：WebView2 内嵌窗口下 localStorage 只活在内存
# （关窗进程终止，异步刷盘从未发生——实测 userdata leveldb 自安装日起零增长）。
# 排版/主题/视图/跟随/最近文件/草稿等 UI 状态单一来源 = 本文件；前端启动时
# 同步拉取回放进 localStorage（后续代码照旧读 LS，零侵入），写入经 lsSet
# 节流后 POST 增量合并到此。原子写（tmp+replace）+ 线程锁防多窗口并发竞态。
UI_SETTINGS_PATH = os.path.join(RUNTIME_DIR, "ui-settings.json")
_UI_LOCK = threading.Lock()


def _ui_settings_read():
    try:
        with io.open(UI_SETTINGS_PATH, "r", encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _ui_settings_write(d):
    """写 UI 状态（排版/主题/视图）。返回 True/False。

    v2.40.3 之前这里是 `except Exception: pass`：MSIX 虚拟化下写盘失败被吞掉，
    端点照样回 ok:true，前端还把「设置已保存」写死在状态栏——用户改完排版
    重开就丢，且无从发现。现在失败落日志、由端点回 500、前端据此提示。
    """
    try:
        os.makedirs(os.path.dirname(UI_SETTINGS_PATH), exist_ok=True)
        tmp = UI_SETTINGS_PATH + ".tmp"
        with io.open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False)
        _replace_retry(tmp, UI_SETTINGS_PATH)
        return True
    except Exception as e:
        try:
            os.makedirs(RUNTIME_DIR, exist_ok=True)
            with io.open(os.path.join(RUNTIME_DIR, "ui-settings-write.log"),
                         "a", encoding="utf-8") as f:
                f.write("%s %s: %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"),
                                         type(e).__name__, e))
        except Exception:
            pass
        return False

# .smd 自包含文档格式（v1.2.0）；导入失败落错误日志，相关路由返回明确错误而非静默
try:
    if HERE not in sys.path:
        sys.path.insert(0, HERE)
    import _smd
except Exception as _e:  # embedded Python 下兜底，与 md_assets 同模式
    _smd = None
    try:
        os.makedirs(RUNTIME_DIR, exist_ok=True)
        with io.open(os.path.join(RUNTIME_DIR, "_smd.err"), "w", encoding="utf-8") as _f:
            _f.write(repr(_e))
    except Exception:
        pass


# 元数据档案（v2.23.0）：assets/.mde/{zero.json,up.md}。与 md_assets 同模式，
# 导入失败不阻断服务——元数据不可用只让对应入口报错，文档照常打开保存。
try:
    if HERE not in sys.path:
        sys.path.insert(0, HERE)
    # SM3 先行：md_meta 依赖它，先探一次能把「环境不带 SM3」的问题指到正确的模块
    import md_sm3
    import md_meta as _meta
except Exception as _e:
    _meta = None
    try:
        os.makedirs(RUNTIME_DIR, exist_ok=True)
        with io.open(os.path.join(RUNTIME_DIR, "_meta.err"), "w", encoding="utf-8") as _f:
            _f.write(repr(_e))
    except Exception:
        pass


# 外部 Markdown → 本方言 转换器（v2.26.0）。纯函数、无 IO，导入失败不影响编辑器本体，
# 只让「导入」入口报错。函数名加下划线：打包时与 _smd / md_meta 同一套白名单。
try:
    if HERE not in sys.path:
        sys.path.insert(0, HERE)
    import md_convert as _conv
except Exception as _e:
    _conv = None
    try:
        os.makedirs(RUNTIME_DIR, exist_ok=True)
        with io.open(os.path.join(RUNTIME_DIR, "_conv.err"), "w", encoding="utf-8") as _f:
            _f.write(repr(_e))
    except Exception:
        pass


def _read_text_any(path):
    """按常见编码读文本文件，读不干净也不抛：最后一步 errors=replace。

    外部 Markdown 来源杂（网页复制、Windows 记事本、老编辑器），BOM 与 GBK
    都遇得到。宁可个别字符变形，也不让导入直接失败。
    """
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            with io.open(path, "r", encoding=enc, newline="") as f:
                return f.read()
        except (UnicodeDecodeError, LookupError):
            continue
    with io.open(path, "r", encoding="utf-8", errors="replace", newline="") as f:
        return f.read()


def _rewrite_assets_ref(text, old, new):
    """把文档内 "old/..." 资源引用改写为 "new/..."（.smd 打包/导出的路径契约换算）。

    old/new 均为不含尾斜杠的目录引用，如 "我的文档.assets"（磁盘契约）或
    "assets"（.smd 包内契约）。左边界断言 (?<![\\w\\-.]) 防止误伤更长名字的
    尾段（如 "xA.assets" 不会被 "A.assets" 命中，"Xassets/" 不会被 "assets" 命中）。
    返回 (新文本, 替换次数)。
    """
    if not text or not old or old == new:
        return text, 0
    pat = re.compile(r"(?<![\w\-.])" + re.escape(old) + r"/")
    out, n = pat.subn(new + "/", text)
    return out, n


def _copy_tree(src, dst):
    """资产目录整树拷贝（保留子目录），返回拷贝文件数。

    为什么不用 os.listdir + isfile：那会**静默丢掉子目录**。图片子目录
    assets/sub/x.png 与元数据目录 assets/.mde/ 都会被跳过一次——.md ↔ .smd
    互转之后正文引用的图不见了、元数据档案不见了，而保存过程一句错都不报
    （包本身是完好的，所以没有任何报错线索）。这是 v2.22 及更早的既有缺陷。
    """
    n = 0
    if not src or not os.path.isdir(src):
        return 0
    for dp, _dns, fns in os.walk(src):
        rel = os.path.relpath(dp, src)
        out = dst if rel == "." else os.path.join(dst, rel)
        os.makedirs(out, exist_ok=True)
        for fn in sorted(fns):
            fp = os.path.join(dp, fn)
            if os.path.isfile(fp):
                dstp = os.path.join(out, fn)
                # 目标已存在且是只读时 copy2 会 PermissionError：元数据档案的
                # zero.json 建档即只读（.mde/），整树拷贝到已有档案的目录
                # （另存为覆盖、.md ↔ .smd 互转二次执行）就会在这里炸。
                # 先解位再写；copy2 会把源文件属性一并带过去，档案仍是只读。
                try:
                    if os.path.exists(dstp):
                        os.chmod(dstp, 0o666)
                except Exception:
                    pass
                shutil.copy2(fp, dstp)
                n += 1
    return n


# ---------------------------------------------------------------------------
# 批注与 LLM 配置持久化
#   .md  → 同目录 <文档名>.assets/annotations.json
#   .smd → 解包目录 assets/annotations.json（随包分发，_smd.PROTECTED 豁免清理）
# ---------------------------------------------------------------------------
ANNOT_NAME = "annotations.json"
LLM_DEFAULTS = {"backend": "lmstudio", "base_url": "", "model": "", "api_key": "",
                "timeout": 180, "max_tokens": 2048, "temperature": 0.7,
                "web_search": None}   # web_search 由 _norm_web_search_config 填充
WS_DEFAULTS = {"enabled": False, "backend": "duckduckgo", "api_key": "",
               "google_key": "", "google_cx": "", "bing_key": "",
               "custom_url": "", "max_results": 3}
_WS_BACKENDS = ("duckduckgo", "tavily", "google", "bing", "custom")


def _load_json(path, default):
    try:
        with io.open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _save_json(path, data):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = path + ".tmp"
    with io.open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    _replace_retry(tmp, path)


_TMP_SEQ = itertools.count()
_TEXT_LOCKS = {}
_TEXT_LOCKS_GUARD = threading.Lock()


def _text_lock(path):
    """同一文件的写入串行化（路径规范化后同一把锁）。"""
    key = os.path.normcase(os.path.abspath(str(path)))
    with _TEXT_LOCKS_GUARD:
        lk = _TEXT_LOCKS.get(key)
        if lk is None:
            lk = threading.Lock()
            _TEXT_LOCKS[key] = lk
    return lk


_CROSS_VOLUME_DIRS = set()


def _is_cross_volume(e):
    """同目录 rename 被判跨卷：Windows WinError 17 / POSIX EXDEV。

    MSIX 商店版开启文件系统虚拟化后（包被装在非系统卷时生效）：
    AppData 里**已存在的文件**留在真实 AppData（系统卷），而**新建文件**
    （我们写的 .tmp）落进包所在卷的私有存储（D:\\WpSystem\\...）。
    同一个可见目录，底层是两个卷；os.replace 是 MoveFileEx，不带跨卷复制，
    于是抛 ERROR_NOT_SAME_DEVICE(17)。目录看起来相同，卷不同。
    """
    return (getattr(e, "winerror", None) == 17
            or getattr(e, "errno", None) == errno.EXDEV)


def _note_cross_volume(dst):
    """跨卷降级第一次发生在某个目录时记一行日志，便于事后定位。"""
    d = os.path.dirname(os.path.abspath(str(dst))) or "."
    if d in _CROSS_VOLUME_DIRS:
        return
    _CROSS_VOLUME_DIRS.add(d)
    try:
        os.makedirs(RUNTIME_DIR, exist_ok=True)
        with io.open(os.path.join(RUNTIME_DIR, "fs-fallback.log"),
                     "a", encoding="utf-8") as f:
            f.write("%s not-same-device fallback in %s\n"
                    % (time.strftime("%Y-%m-%d %H:%M:%S"), d))
    except Exception:
        pass


def _copy_over(src, dst):
    """跨卷降级：逐字节把 src 覆盖进 dst，落盘后才删 src。

    只在 _is_cross_volume 命中时走这条路。同卷永远走原子 os.replace，
    所以 exe 安装版 / zip 便携版 / 正常商店安装的行为一个字节都不变。
    代价：这条降级路径失去原子性（复制中途断电会留半截目标文件），
    但这是「能保存」与「保存必失败」之间唯一可选的取舍。
    """
    with open(src, "rb") as fs, open(dst, "wb") as fd:
        shutil.copyfileobj(fs, fd, 128 * 1024)
        fd.flush()
        try:
            os.fsync(fd.fileno())
        except OSError:
            pass
    try:
        os.remove(src)
    except OSError:
        pass


def _replace_retry(src, dst, tries=6):
    """os.replace 重试：Windows 上目标文件被杀毒/索引/并发替换瞬时占用时报
    WinError 5（拒绝访问）。退避重试，全部失败再抛原始异常，不吞错。

    跨卷（WinError 17 / EXDEV）是确定性错误，重试没有意义：直接降级为
    逐字节复制 + 删临时文件（v2.40.3，MSIX 虚拟化场景）。"""
    last = None
    for i in range(tries):
        try:
            os.replace(src, dst)
            return
        except OSError as e:
            if _is_cross_volume(e):
                _note_cross_volume(dst)
                _copy_over(src, dst)
                return
            last = e
            time.sleep(0.02 * (i + 1))
    raise last


def _target_eol(path):
    """该文件应当使用的行尾：已存在的跟随它，新建的跟随平台默认。

    为什么不一刀切换成 LF：磁盘上已有的 .md 多是 CRLF（历史版本一律 CRLF），
    强行改会让 git diff 整篇变红，而换行本身不是用户改的内容。跟随现状，
    新建文件保持平台默认——行为与旧版一致，只是不再无脑覆盖。
    """
    try:
        if os.path.isfile(path):
            with open(path, "rb") as f:
                head = f.read(65536)
            crlf = head.count(b"\r\n")
            lf = head.count(b"\n") - crlf
            if crlf > lf:
                return "\r\n"
            if lf > 0:
                return "\n"
    except Exception:
        pass
    return os.linesep


def _write_text_atomic(path, text):
    """原子写普通文档：tmp → fsync → os.replace，行尾跟随该文件既有风格。

    为什么必须原子：open(path, "w") 先把文件截成 0 字节再写，写到一半崩溃、
    断电、或被并发请求读到，得到的就是半截正文。.smd 早就是两阶段提交，
    .md 一直不是——两条保存路径的可靠性不该不一样。
    """
    d = os.path.dirname(os.path.abspath(path)) or "."
    os.makedirs(d, exist_ok=True)
    with _text_lock(path):                 # 写 tmp 与替换是一段，不能拆
        eol = _target_eol(path)
        if eol != "\n":
            text = text.replace("\r\n", "\n").replace("\n", eol)
        # 临时名必须唯一：同一毫秒内的并发保存若撞名，一个线程的 replace 会把
        # 另一个线程正在写的临时文件搬走，结果是「保存成功但内容缺失」。
        tmp = os.path.join(d, ".%s.tmp%d_%d_%d" % (
            os.path.basename(path), os.getpid(), int(time.time() * 1000),
            next(_TMP_SEQ)))
        with io.open(tmp, "w", encoding="utf-8", newline="") as f:
            f.write(text)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass
        _replace_retry(tmp, path)


def _annotations_path(doc_path):
    if _smd is not None and _smd.is_smd(doc_path):
        return os.path.join(_smd.base_dir_for(doc_path), _smd.ASSETS_DIR, ANNOT_NAME)
    stem = os.path.splitext(os.path.basename(doc_path))[0]
    return os.path.join(os.path.dirname(doc_path), stem + ".assets", ANNOT_NAME)


def _meta_assets_dir(doc_path):
    """文档 → 元数据档案所在的资产目录。

    .md  → <同目录>/<stem>.assets
    .smd → 解包目录 assets/（包内契约恒为 assets/）
    """
    if _smd is not None and _smd.is_smd(doc_path):
        return os.path.join(_smd.base_dir_for(doc_path), _smd.ASSETS_DIR)
    stem = os.path.splitext(os.path.basename(doc_path))[0]
    return os.path.join(os.path.dirname(doc_path), stem + ".assets")


def _meta_of(doc_path):
    """读档案；任何异常一律返回 None。

    元数据不可用绝不能挡住文档的打开与保存——它是文档的附录，不是文档本身。
    """
    try:
        if _meta is None or not doc_path:
            return None
        return _meta.read(_meta_assets_dir(doc_path))
    except Exception:
        return None


# 历史保留份数由前端 lsSet 落到 runtime/ui-settings.json（键名带 md-editor-
# 前缀才参与上云同步）。每次进入相关接口前同步一次：不做缓存，避免"改了设置
# 但进程里还是旧值"这种要重启才生效的假象。
HIST_KEEP_KEY = "md-editor-hist-keep"


def _apply_hist_keep():
    if _smd is None:
        return 30
    try:
        raw = _ui_settings_read().get(HIST_KEEP_KEY)
    except Exception:
        raw = None
    return _smd.set_hist_keep(_smd.HIST_KEEP if raw is None else raw)


def _cleanup_md_assets(doc_path, text):
    """打开普通 .md 时回收 <stem>.assets 里正文已不再引用的文件（v2.24.0）。

    判据与 .smd 同一套（`assets/<名>` 子串，含 URL 解码与反斜杠归一形态），
    单纯 .md 只有当前正文一个版本，所以并集退化成单份。

    返回 {cleaned, bytes}：前端据此在状态栏说一句"已清理 N 个未引用文件"。
    删除不可恢复——.assets 里"备着但还没引用"的素材也会被清掉，这是
    2026-10-31 定下的口径（清理只在打开时做，保存时一律不动）。
    """
    out = {"cleaned": 0, "bytes": 0}
    if _smd is None or not doc_path or not os.path.isfile(doc_path):
        return out
    stem = os.path.splitext(os.path.basename(doc_path))[0]
    adir = os.path.join(os.path.dirname(os.path.abspath(doc_path)), stem + ".assets")
    if not os.path.isdir(adir):
        return out
    texts = _smd._ref_texts(text or "")
    n = 0
    freed = 0
    for dp, _dns, fns in os.walk(adir):
        for fn in fns:
            fp = os.path.join(dp, fn)
            rel = os.path.relpath(fp, adir).replace("\\", "/")
            if _smd.is_protected(rel):
                continue
            if _smd.is_asset_used(rel, texts):
                continue
            try:
                sz = os.path.getsize(fp)
                os.remove(fp)
                n += 1
                freed += sz
            except OSError:
                pass
    if n:
        _smd._prune_empty_dirs(adir)
    out["cleaned"] = n
    out["bytes"] = freed
    return out


def _smd_tmp_backups(smd_path):
    """列出某文档未完成的保存备份（<文档名>.tmp<毫秒时间戳>），按时间升序。

    保存失败时 tmp 故意保留：会话结束解包工作目录会被 clear_tmp 清掉，
    它是本次内容跨会话的唯一幸存副本（打开文档时提供恢复入口）。
    """
    d = os.path.dirname(smd_path)
    base = os.path.basename(smd_path)
    if not d or not os.path.isdir(d):
        return []
    out = []
    for fn in os.listdir(d):
        m = re.match(re.escape(base) + r"\.tmp(\d+)$", fn)
        if m and os.path.isfile(os.path.join(d, fn)):
            out.append((int(m.group(1)), os.path.join(d, fn)))
    out.sort()
    return [fp for _, fp in out]


def _friendly_save_error(e, path):
    """保存失败 → 说人话。只读目标是高频根因（OneDrive/手工设置 R 属性）。"""
    if not isinstance(e, OSError):
        return str(e)
    ro = False
    try:
        if os.path.exists(path):
            ro = not (os.stat(path).st_mode & 0o222)
    except OSError:
        pass
    if ro:
        kept = ""
        try:
            tmps = _smd_tmp_backups(path)
            if tmps:
                kept = "\n本次内容已保留在 %s（重新打开本文档时可恢复）" % tmps[-1]
        except OSError:
            pass
        return ("目标文件为只读（可能被 OneDrive 或手工设置了只读属性），"
                "请解除只读后重新保存。%s" % kept)
    return str(e)


def _norm_llm_config(cfg):
    """LLM 配置归一：backend 白名单、数值限幅，防手写 settings.json 脏数据打崩客户端。"""
    cfg = cfg if isinstance(cfg, dict) else {}
    out = dict(LLM_DEFAULTS)
    backend = str(cfg.get("backend") or "").lower()
    if backend in ("lmstudio", "ollama", "openai"):
        out["backend"] = backend
    for k in ("base_url", "model", "api_key"):
        v = cfg.get(k)
        out[k] = v.strip() if isinstance(v, str) else ""
    for k, lo, hi in (("timeout", 5, 600), ("max_tokens", 64, 32768)):
        try:
            out[k] = max(lo, min(hi, int(cfg.get(k, out[k]))))
        except Exception:
            pass
    try:
        out["temperature"] = max(0.0, min(2.0, float(cfg.get("temperature", out["temperature"]))))
    except Exception:
        pass
    out["web_search"] = _norm_web_search_config(cfg.get("web_search"))
    return out


def _norm_web_search_config(cfg):
    """联网查询子配置归一：backend 白名单、布尔/数值限幅（模式同 rag-assistant）。"""
    cfg = cfg if isinstance(cfg, dict) else {}
    out = dict(WS_DEFAULTS)
    out["enabled"] = bool(cfg.get("enabled"))
    backend = str(cfg.get("backend") or "").lower()
    if backend in _WS_BACKENDS:
        out["backend"] = backend
    for k in ("api_key", "google_key", "google_cx", "bing_key", "custom_url"):
        v = cfg.get(k)
        out[k] = v.strip() if isinstance(v, str) else ""
    try:
        out["max_results"] = max(1, min(10, int(cfg.get("max_results", out["max_results"]))))
    except Exception:
        pass
    return out


def _llm_saved_config():
    settings = _load_json(SETTINGS_PATH, {})
    cfg = settings.get("llm") if isinstance(settings, dict) else None
    return _norm_llm_config(cfg if isinstance(cfg, dict) else {})


def _llm_config_from_request(obj):
    """按请求携带的 config（未保存的表单值）归一配置；未携带则用已存配置。"""
    cfg = obj.get("config") if isinstance(obj, dict) else None
    return _norm_llm_config(cfg) if isinstance(cfg, dict) else _llm_saved_config()


def _llm_from_request(obj):
    """按请求携带的 config（未保存的表单值）构造 LLMClient；未携带则用已存配置。"""
    if _llm is None:
        raise _LLM_ERR("llm_client.py 加载失败，详见 runtime/_llm.err")
    return _llm.LLMClient(_llm_config_from_request(obj))


_LLM_ERR = _llm.LLMError if _llm is not None else RuntimeError


# ---------------------------------------------------------------------------
# low runner 执行器（v2.4）
# ---------------------------------------------------------------------------
# LLM 生成 run 的系统提示词（v2.4.2→v2.6 演进）。
# v2.6 全面重写（用户三要求：明确规范 / 举例 / 正反例并指出错在哪）：
# 数据契约 = 前端传入的固定类型集（六形式 → kv/vals/raw/marks 四通道，
# 全 Python 原生类型），LLM 按契约生成不会错位；三方包转换路径明牌。
# 历史纪律保留的：A 幻觉函数（product 非内置）/ B 顶层函数可导入 /
# 中文无空格分词；D 类角色映射纪律由结构化通道取代（框架已给结构）。
# 原则（v2.4.3 用户纠偏，不变）：三方库正规不劝退；场景中性；
# run 库是源头不从文档反推。
_LR_LLM_SYS = """你是 MDEditor low runner 的代码生成器。产物固定两段：① 一段 Python 代码（存进 run 库）；② 一份用法说明（用户照抄就能跑）。用法说明里写的每一行数据点、每一行执行点，都是用户要原样粘进文档的可执行 MDE 语法。

═══ 一、代码能拿到什么：data 只有四个键 ═══
data['kv']    dict，键与值都是 str（数字也是字符串）
data['vals']  list，元素只有四种形状，按用户的写法决定（见二）：
              1) str                     一段文字
              2) list[str]               一串值
              3) list[list[str]]         二维（行 × 列，单元格全 str）
              4) list[list[list[str]]]   三维（多张二维表）
              元素按文档里出现的顺序排列；不同形状可以混在同一个 list 里。
data['raw']   list[str]，数据点的原文（含 == 与 (( )) 等语法字符）。它是原文备份，不是正文、不是全文、不含任何标记。
data['marks'] 只有 global 执行点才有，见三-b。

═══ 二、用户能写的数据点：六种形式（全部，没有第七种） ═══
格式：编号｜用户写法｜屏幕上显示什么｜data 里产生什么
1 单值文本｜@@ MDE_甲{今天买了苹果}｜原文｜vals += "今天买了苹果"（str）
2 单键值对｜@@ MDE_甲{苹果 == 3}｜3｜kv["苹果"] = "3"
3 纯值向量｜@@ MDE_甲{3,4,5}｜原文｜vals += ["3","4","5"]（list[str]）
4 键值对向量｜@@ MDE_甲{A == 3, B == 4}｜3、4｜kv 合并 {"A":"3","B":"4"}
5 行文抽取｜@@ MDE_甲{…上涨((8%))，同比上涨((1.5%))}｜去掉 (()) 的句子｜vals += ["8%","1.5%"]（list[str]）
  键值版：((A == 8%))｜显示 8%｜kv["A"] = "8%"
6 二维表｜@@ MDE_甲:2(2x2){ 表格行 }｜渲染成真表格（整张原表）｜vals += [["tony","59"],["lily","18"]]
  三维表｜@@ MDE_甲:3(){ 多张二维表，空行分隔 }｜渲染成多张真表格｜vals += [[[...],[...]],[[...]]]

这六种形式被解释时必须知道的规则（决定 data 的真实形状）：
- 半角逗号 , 是向量分隔符；全角 ， 与顿号 、 是普通字。
- 表格行按 Markdown 写（每行以 | 起止）；:2 是二维、:3 是三维；坐标 (rxc) 为 1-based 起点，() 表示全表；表头下面的 |:-|:-| 是结构行，不计入坐标也不进数据。
- 跨行 body＝形式1 整段文字；:2/:3 例外：跨行写表格行，:3 空行分表，:2 空行分块即失效。
- 语法不合规（直写与 (()) 混用、(( 未闭合、坐标越界、键值段缺 ==、:2 里放多张表）→ 整个数据点按普通文字显示，不产生任何数据。这种失效是静默的：代码只能通过"没收到数据"发现。
- 池名：@@ MDE_甲 只喂 is 甲 的执行点；@@ MDE__甲 是隐性的（屏幕不显示，只供数据）；@@ MDE_ 是公共池。
- 同一池名可以写多行数据点，自动合并进同一个 data。
- kv 是 dict：同名键**后写的覆盖先写的**，所以一组键值对里名字必须各不相同。

═══ 三、执行点：两种形式（全部） ═══
a) 普通
   写法：@@ MDE import 库名 is 池名 ／ @@ MDE from 库名 import 函数名 is 池名
   没有 is → 吃公共池。data 只有 kv / vals / raw 三个键。
   框架把函数返回值直接显示在执行点位置，按形状渲染、不做猜测：
     · 单行 str → 行内文本（粗体、行内码、链接可用），就在执行点原位
     · 多行 str（字符串里带真换行 \\n）→ 逐行显示
     · 表格 → 字符串里写出表头行 + 分隔行（|---|---|）+ 数据行，
       前端渲染成真表格，分隔行只定列数与对齐、自身不显示；
       缺分隔行就不认表格，整段原样当文字
       例：return "|项目|一月|\\n|---|---|\\n|收入|100|\\n|成本|60|"
     · list（非 global）→ 逐元素 str 后用逗号连成一行
   表格单元格里的竖线写成 \\|；单元格内不能换行、不能合并单元格。
   返回值里出现 @@ MDE… 或 '''标记 只当普通文字，不会生成数据点。
   图片：当前目录＝文档资产目录，写这里，返回 "![](x.png)"，别写绝对路径。
   kv 里的本地文件值已是绝对路径，直接 open(值,'rb')；解析自己定，只用标准库。
b) 全局 global
   写法：@@ MDE from 库名 import 函数名{global 标记名}（import 库名{global 标记名} 亦可；is 池 可与 global 并存，此时 data 同时带池数据）
   执行点自身不显示。
   标记 = 正文里的三单引号加名字：'''标记名。
   框架全文扫描该标记的每一处，按文档顺序放进 data['marks']：
     每项 {'mark': '标记名', 'ctx': '该标记所在那一段的文字（截断）'}
   函数必须返回 list[str]，长度等于 len(data['marks'])；第 i 项替换第 i 个标记。
   返回非 list、或长度不符 → 按执行失败处理，标记保持原文 '''标记名。
   替换只做一轮：替换文本里若再出现 '''标记名 不会被再次展开。
   '''标记名 在文档里本来是普通文字，只有被 {global} 接管时才替换；没声明就没变化。

═══ 四、代码怎么消费这些形状 ═══
- 一段文字 → vals 里的 str 元素
- 一串值   → vals 里的 list 元素，遍历它的元素
- 名字→值  → data['kv'] 的 items()/values()
- 表格     → vals 里的嵌套 list，先行后列
- 全文标记 → data['marks']
用户写的是哪种形式，就决定它落在哪种形状；代码必须按形状分支（isinstance），不能假设 vals[0] 一定是数字、也不能假设某形状一定存在。
两条硬规矩：
- **vals 是"装着不同形状的容器"，不是"一串值"本身**。每个元素都要先判形状再消费：
  isinstance(item, list) 才是向量/表格。禁止把整个 vals 直接 join / sum / 当 list[str] 用
  ——那会拿 list 去当字符串拼，当场 TypeError。
- **代码里每一处读 data（kv / vals / raw / marks），都必须在用法说明里对得上一行数据点**；
  对不上就是代码要了用户没给的东西。用 data['kv']['某名'] 却没有任何一行数据点写 `某名 == 值`，
  就是错（要么改成遍历 kv.values()，要么在用法说明里补上该键的数据点）。

═══ 五、写代码前先定两件事 ═══
1) 执行点用哪种：需要"全文某个标记的每一处"→ global；其余 → 普通。
2) 数据点写几行、每行哪种形式：把代码要吃的每一样东西列出来，每一样选**一种**形式。
   选择的唯一依据是那样东西的**形状**——整段文字／一串独立值／名字→值／一句话里的几个值／表格；
   不是它像哪个例子。一行数据点只产生一种形状；要两种形状就写两行（同一池名自动合并）。
   global 执行点不需要数据点，除非它还要额外吃池数据（is 池 与 global 并存）。
   判定结果写进代码第二行注释，并原样落进用法说明。

═══ 六、违反即废的硬约束 ═══
- 禁 input()、sys.stdin（后台子进程无人按键，当场 EOF），禁 print（stdout 被框架独占传结果）。
- 代码需要的每一样东西都必须在 data 里指得出来；指不出来 → 返回一句说明文字（如 '未找到关键词，请在数据点里写一行词列表，如 {你好,中国话}'），不提问、不用 0 或空串冒充结果。
- 只许用二的六种写法，禁止自造（例如把 (()) 当向量容器装一串独立值；一行数据点兼两种形状 —— 一行只能产一种形状）。
- 禁止猜用户的键名（if k in ['苹果','A','B']）；代码自己在用法说明里约定的键名可以按名取，但必须写进用法说明让用户照着填。
- 一个操作一个顶层 def；禁止把多个操作合并进一个 def、禁止加参数开关；run(data) 只做汇总。
- 返回值显式转成 str（numpy 数值、None、dict 都要转），否则显示不可控。
- 用户指定了输出形态就逐字照办：说 ^[x] 就产出 ^[1]、^[2]，不要自行加 {}、** 等修饰；用法说明里的「返回值」必须与代码实际输出逐字一致。
- 输出里要出现字面 { 或 } 字符时，str.format() 与 f-string 里的花括号必须双写（{{ }}），或改用 % / 字符串拼接；单写会被当成替换字段 —— '^{[{}]}'.format(1) 直接抛 'int' object is not subscriptable。
- 中文没有空格分词：统计用 count 子串，不要 split()。

═══ 七、两个语法标本（只示范两段输出的形状；判定按五，不要照抄标本的语义） ═══
标本 A（普通执行点）：
```python
# run-name: flat
# 依据：普通执行点；一行数据点产一种形状，代码按形状分支
def run(data):
    out = []
    for item in data['vals']:
        if isinstance(item, list):
            for row in item:
                if isinstance(row, list):
                    out.extend(str(c) for c in row)
                else:
                    out.append(str(row))
        else:
            out.append(str(item))
    for v in data['kv'].values():
        out.append(str(v))
    if not out:
        return '没有收到数据，请检查数据点写法'
    return ' / '.join(out)
```
```text
数据点写法：@@ MDE_甲{A == 3, B == 4}（产生 kv，一组名字→值）
执行点写法：@@ MDE import flat is 甲
返回值：3 / 4
注意：vals 四种形状与 kv 都会被吃；没有任何数据时返回提示文字
```
标本 B（global 执行点）：
标本里的替换文本（#1）只是占位，不是格式规范：用户说 ^[x] 就输出 ^[1]、^[2]，不要自行加 {} 等修饰。
```python
# run-name: indexes
# 依据：global 执行点；data['marks'] 每项一处标记，返回等长列表逐个替换
def run(data):
    marks = data.get('marks') or []
    return ['#%d' % (i + 1) for i in range(len(marks))]
```
```text
数据点写法：无（global 的标记本身就是数据源）
执行点写法：@@ MDE from indexes import run{global p}
返回值：正文每处 '''p 依次替换成 #1、#2…
注意：返回 list 长度必须等于标记数；少一个即整点失败、标记保持原文
```

═══ 八、输出格式（严格两段，多一个字都不要） ═══
1) 一个 ```python 代码块：首行 # run-name: 短名（英文小写+下划线，即入库名）；第二行 # 依据：<形式编号或 global> + 一句判定；然后是代码。
2) 紧跟一个 ```text 块，行序固定：
   数据点写法：<可原样粘贴的一行>（这一行产生什么形状）
   ……每个数据点 1 行；如果不需要数据点，写「数据点写法：无」
   内容必须取自**用户文档里的实际内容，或末尾给的「当前文档数据点样例」**——
   禁止把二的语法说明行原样搬过来充数（那是语法示意，不是用户数据）；也禁止写
   「段落内容」「词1」「示例文本」这类占位符——那一行是要直接粘进文档跑的，占位符等于没做完。
   执行点写法：<@@ MDE …>
   ……每个函数 1 行
   返回值：<照上面写法真算出来的具体结果；global 写它替换成什么>
   注意：<值的约束、空数据时的行为>
输出前自检一遍（不通过就重写，不许把问题留给用户）：
① 代码里每一次读 data，都能在上面某一行数据点里找到来源（键名、形状都要对得上）；
② vals 的每个元素都判了形状，没有把整个 vals 当 list[str] 直接拼接；
③ 需要几样不同形状的东西，就有几行数据点；
④ 全局执行点返回的是 list，长度跟标记数对得上。
除这两个代码块外，不得输出任何解释、前言、后语。"""


def _lr_valid_name(name):
    """run 库条目名：字母/数字/下划线/连字符/点/中文（\\w unicode 含中文）。
    防路径穿越（拒绝 /\\ .. 等）。"""
    return bool(re.match(r"^[\w.-]+$", str(name or ""), re.U)) and ".." not in str(name)


def _lr_parse_llm_output(raw):
    """拆模型输出（v2.6.2 输出契约）：
      1) 第一个 ```python 围栏 → code（无围栏则整段当代码，兼容旧行为）
      2) 其后的 ```text/```md/```markdown 围栏 → usage（用户侧用法说明）
      3) usage 缺失但尾巴里有「数据点写法/执行点写法」→ 直接取尾巴
    返回 (code, name, usage)。"""
    s = str(raw or "")
    m = re.search(r"```(?:python|py)?[ \t]*\r?\n([\s\S]*?)```", s)
    if m:
        code = m.group(1).strip()
        rest = s[m.end():]
    else:
        code = s.strip()
        rest = ""
    nm = re.search(r"#\s*run-name\s*[:：]\s*(.+)", code)
    name = nm.group(1).strip() if nm else ""
    usage = ""
    mu = re.search(r"```(?:text|md|markdown)?[ \t]*\r?\n([\s\S]*?)```", rest)
    if mu:
        usage = mu.group(1).strip()
    else:
        tail = rest.replace("```", "").strip()
        if "数据点写法" in tail or "执行点写法" in tail:
            usage = tail
    return code, name, usage


# 常见 import 名 ≠ pip 包名映射（提醒命令要正确）
_LR_PIP_MAP = {
    "PIL": "Pillow", "cv2": "opencv-python", "sklearn": "scikit-learn",
    "bs4": "beautifulsoup4", "yaml": "PyYAML", "OpenSSL": "pyOpenSSL",
    "Crypto": "pycryptodome", "dateutil": "python-dateutil",
    "dotenv": "python-dotenv", "attr": "attrs", "skimage": "scikit-image",
    "serial": "pyserial", "usb": "pyusb", "win32com": "pywin32",
    "win32api": "pywin32", "win32gui": "pywin32",
}


def _lr_pip_cmd(module):
    """缺包提醒的安装命令（用户自装：便携包无 pip，任何有 pip 的
    Python 都行，--target 落 pylibs；需 cp311 版本的编译型包）。
    路径动态：PYLIBS_DIR 随 md_server.py 所在目录（拷到哪跟到哪，
    用户 maby_tool 安装位的命令即该位路径——非写死）。
    反斜杠不转义：这是给用户复制进终端的命令原文，单反斜杠即正确
    形态（v2.6.1 前误做双重转义，显示为 C:\\\\Users 形态）"""
    pkg = _LR_PIP_MAP.get(module, module)
    return 'pip install --target "%s" %s' % (PYLIBS_DIR, pkg), pkg


def _lr_missing_from_error(err):
    """错误串 → 缺包结构（module/pip_name/cmd）。仅 ModuleNotFoundError。"""
    m = re.search(r"No module named '([\w.]+)'", str(err))
    if not m:
        return None
    module = m.group(1).split(".")[0]
    cmd, pkg = _lr_pip_cmd(module)
    return {"module": module, "pip_name": pkg, "cmd": cmd}


def _lr_guess_fn(code):
    """生成代码 → 入口函数名：第一个 def xxx(data)。空串＝没找到。"""
    m = re.search(r"^\s*def\s+(\w+)\s*\(\s*data\s*\)", str(code or ""), re.M)
    return m.group(1) if m else ""


def _lr_trial(code_text, fn):
    """空数据试跑（v3.1.1 AI 生成后置闸第一层）：生成代码落临时文件，
    按 run 契约子进程空跑一遍。ok 只代表"能导入、能调用、不崩"——
    业务对错仍由人工查阅把关。临时文件名带线程号防并发互踩，finally 必删。"""
    if not _lr_valid_name(fn):
        return {"ok": False, "error": "未找到 def xxx(data) 入口函数，无法试跑"}
    tname = "_llm_trial_%d" % threading.get_ident()
    tpath = os.path.join(RUNS_DIR, tname + ".py")
    try:
        with open(tpath, "w", encoding="utf-8") as f:
            f.write(str(code_text or ""))
        r = _lr_run(tname, fn, {"kv": {}, "vals": [], "raw": [], "marks": []})
    finally:
        try:
            os.remove(tpath)
        except OSError:
            pass
    if r.get("ok"):
        res = r.get("result", "")
        return {"ok": True,
                "result": (res if isinstance(res, str) else str(res))[:200]}
    return {"ok": False, "error": str(r.get("error", ""))[:300]}


def _lr_check_deps(code):
    """静态依赖检测：解析 import → 便携 python find_spec → 缺哪些包。
    返回 [{module, installed, pip_name, cmd}]（只含三方包；标准库过滤
    在子进程里用 sys.stdlib_module_names——3.11 支持，与执行环境同源）。"""
    mods = []
    for m in re.finditer(
            r"^\s*(?:from\s+([\w.]+)\s+import|import\s+([\w.]+))",
            str(code or ""), re.M):
        # 取顶层模块名去重
        top = (m.group(1) or m.group(2) or "").split(".")[0]
        if top and top not in mods:
            mods.append(top)
    if not mods:
        return []
    py = PORTABLE_PY if os.path.exists(PORTABLE_PY) else sys.executable
    driver = (
        "import sys, json, importlib.util\n"
        "mods = json.loads(sys.stdin.read())\n"
        "out = []\n"
        "for m in mods:\n"
        "    if m in sys.stdlib_module_names:\n"
        "        continue\n"
        "    out.append({'module': m,"
        " 'installed': importlib.util.find_spec(m) is not None})\n"
        "sys.stdout.write(json.dumps(out, ensure_ascii=False))\n"
    )
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONPATH"] = PYLIBS_DIR if os.path.isdir(PYLIBS_DIR) else ""
    try:
        cp = subprocess.run(
            [py, "-c", driver],
            input=json.dumps(mods).encode("utf-8"),
            capture_output=True, timeout=15, env=env,
            creationflags=_NO_WIN)
        raw = cp.stdout.decode("utf-8", "replace").strip()
        deps = json.loads(raw) if raw else []
    except Exception:
        return []
    for d in deps:
        cmd, pkg = _lr_pip_cmd(d["module"])
        d["pip_name"] = pkg
        d["cmd"] = cmd
    return deps


def _lr_driver_code(mod, fn):
    """子进程驱动：stdin 喂 data JSON → import 用户模块 → 调函数 → stdout JSON。
    多行字符串经 -c 执行；UTF-8 输入输出由 env（PYTHONIOENCODING）保证。
    v2.6：返回 str（普通执行点）或 list[str]（global 执行点——前端按
    标记顺序逐个替换）；其他类型 str() 化。"""
    return (
        "import sys, json\n"
        "sys.path.insert(0, %r)\n"
        "sys.path.insert(0, %r)\n"
        "try:\n"
        "    import importlib\n"
        "    m = importlib.import_module(%r)\n"
        "    f = getattr(m, %r)\n"
        "    data = json.loads(sys.stdin.read())\n"
        "    r = f(data)\n"
        "    if isinstance(r, (list, tuple)):\n"
        "        r = [str(x) for x in r]\n"
        "    elif not isinstance(r, str):\n"
        "        r = str(r)\n"
        "    sys.stdout.write(json.dumps({'ok': True, 'result': r},"
        " ensure_ascii=False))\n"
        "except Exception as e:\n"
        "    sys.stdout.write(json.dumps({'ok': False, 'error': str(e)},"
        " ensure_ascii=False))\n"
    ) % (RUNS_DIR, PYLIBS_DIR, mod, fn)


def _doc_ref_base(doc_path):
    """文档里“相对路径”的解析基准：.md → 文档所在目录；.smd → 解包工作目录。
    未保存/文件不存在 → None（调用方自行回落）。"""
    if not doc_path:
        return None
    try:
        p = os.path.abspath(str(doc_path))
    except Exception:
        return None
    if not os.path.isfile(p):
        return None
    if _smd is not None and _smd.is_smd(p):
        try:
            return _smd.base_dir_for(p)
        except Exception:
            return None
    return os.path.dirname(p)


def _doc_assets_dir(doc_path):
    """文档资产目录（图片与外部引用文件的落点，v2.8）：
    .md → <目录>/<文档名>.assets/    .smd → <解包目录>/assets/
    与 /api/paste-image 的落位规则同一口径；未保存 → None。"""
    base = _doc_ref_base(doc_path)
    if not base:
        return None
    try:
        p = os.path.abspath(str(doc_path))
    except Exception:
        return None
    if _smd is not None and _smd.is_smd(p):
        return os.path.join(base, "assets")
    stem = os.path.splitext(os.path.basename(p))[0]
    return os.path.join(base, stem + ".assets")


def _within(path, root):
    """path 是否落在 root 内（拒绝 ../ 穿越；跨盘符安全失败）。"""
    try:
        return (os.path.commonpath([os.path.abspath(path),
                                    os.path.abspath(root)])
                == os.path.abspath(root))
    except Exception:
        return False


# 引用型相对路径：<名>.assets/xxx 或 assets/xxx（v2.8 粘贴外部文件落盘形状）
_ASSET_REL_RE = re.compile(r"^(?:[^/\\]+\.assets|assets)[/\\].+$")


def _lr_expand_refs(node, base):
    """data 里形如 <名>.assets/x / assets/x 的相对路径 → 绝对路径（v2.8）。
    只替换“真实存在且落在 base 内”的文件，其余字符串原样；vals 可嵌套。"""
    if isinstance(node, str):
        s = node.strip()
        if not s or not _ASSET_REL_RE.match(s) or os.path.isabs(s):
            return node
        try:
            ap = os.path.normpath(os.path.join(base, s.replace("\\", "/")))
        except Exception:
            return node
        if not _within(ap, base) or not os.path.isfile(ap):
            return node
        return ap.replace("\\", "/")
    if isinstance(node, list):
        return [_lr_expand_refs(x, base) for x in node]
    if isinstance(node, dict):
        return {k: _lr_expand_refs(v, base) for k, v in node.items()}
    return node


def _drop_empty_dir(d):
    """run 结束后清掉“为当 cwd 临时创建、且仍为空”的资产目录。"""
    try:
        if d and os.path.isdir(d) and not os.listdir(d):
            os.rmdir(d)
    except Exception:
        pass


def _dir_writable(d):
    """目录存在 ≠ 可写（只读安装位里的文档：.assets 目录随包预置）。
    探针写测试，与 _resolve_runtime_dir 同一判定哲学：不猜 ACL。"""
    try:
        os.makedirs(d, exist_ok=True)
        probe = os.path.join(d, ".writable")
        with io.open(probe, "w", encoding="utf-8") as f:
            f.write("ok")
        os.remove(probe)
        return True
    except Exception:
        return False


# 文档所在目录只读（只读安装位/只读介质）时，随文档落盘的三条路
# （粘贴图/引用文件/批注）都无处可写——如实报错，不静默回落：
# 回落到 run_cache 会让文档里的相对引用变成跨目录死链。
_DOC_RO_ERR = ("文档所在目录不可写，无法随文档保存——请把文档另存到可写位置"
               "（或改用 .smd 自包含格式）后重试")


TEMPLATES_DIR = os.path.join(RUNTIME_DIR, "templates")
TPL_EXT = ".smdm"
try:
    os.makedirs(TEMPLATES_DIR, exist_ok=True)
except Exception:
    pass

# ---------- 母版（v2.28.0）：.smdm 模板库 ----------
# 与 runs 库同构——挂在同一个 RUNTIME_DIR 下，只读安装（MSIX 落在 WindowsApps）
# 自动继承 %LOCALAPPDATA%\MDEditor\runtime 回退，不需要第二套可写性判据。
# 代价讲明白：MSIX 卸载会把库一起带走，所以「导出母版」不是锦上添花——
# 库是工作副本，手里的 .smdm 文件才是可带走的正本。
_WIN_RESERVED = ({"CON", "PRN", "AUX", "NUL"}
                 | {"COM%d" % _i for _i in range(1, 10)}
                 | {"LPT%d" % _i for _i in range(1, 10)})


def _tpl_name(name):
    """母版名 = 文件名 = 唯一身份，所以在这里一次性把非法输入挡掉。
    空名、路径穿越、Windows 保留字符与保留设备名一律返回 ""。"""
    n = str(name or "").strip()
    if not n:
        return ""
    n = os.path.basename(n.replace("\\", "/")).strip()
    if n.lower().endswith(TPL_EXT):
        n = n[:-len(TPL_EXT)].strip()
    n = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", n)
    n = re.sub(r"\s+", " ", n).strip().rstrip(".")
    if not n or n in (".", "..") or len(n) > 80:
        return ""
    if n.split(".")[0].strip().upper() in _WIN_RESERVED:
        return ""
    return n


def _tpl_file(name):
    n = _tpl_name(name)
    if not n:
        return "", ""
    return os.path.join(TEMPLATES_DIR, n + TPL_EXT), n


def _tpl_zip_meta(p):
    """列表里的两个轻量摘要：图片数、正文第一行。包坏了就给 0/空，不让一条
    坏文件把整个列表打成 500——它仍然要出现在列表里，用户才知道该删它。"""
    try:
        with zipfile.ZipFile(p) as z:
            pre = (_smd.ASSETS_DIR if _smd else "assets") + "/"
            imgs = sum(1 for n in z.namelist()
                       if n.startswith(pre) and not n.endswith("/"))
            doc = (_smd.DOC_NAME if _smd else "doc.md")
            txt = z.read(doc).decode("utf-8", "replace")
        first = ""
        for ln in txt.splitlines():
            s = ln.strip()
            if s and not s.startswith("@@"):
                first = s.lstrip("#").strip()[:60]
                break
        return imgs, first
    except Exception:
        return 0, ""


def _tpl_list():
    items = []
    if os.path.isdir(TEMPLATES_DIR):
        for fn in os.listdir(TEMPLATES_DIR):
            if not fn.lower().endswith(TPL_EXT):
                continue
            p = os.path.join(TEMPLATES_DIR, fn)
            if not os.path.isfile(p):
                continue
            try:
                stt = os.stat(p)
            except OSError:
                continue
            imgs, first = _tpl_zip_meta(p)
            items.append({"name": fn[:-len(TPL_EXT)], "file": fn, "path": p,
                          "size": stt.st_size, "mtime": int(stt.st_mtime),
                          "images": imgs, "title": first})
    items.sort(key=lambda x: (-x["mtime"], x["name"]))
    return items


def _safe_asset_name(name):
    """外部引用文件名清洗（v2.8）：去路径、替换数据点分隔符
    （, = { } 与换行会让 @@ MDE 那一行解析错），保留扩展名与原名主干。"""
    n = os.path.basename(str(name or "").replace("\\", "/")).strip()
    if not n or n in (".", ".."):
        return ""
    n = re.sub(r"[,={}\r\n\t]", "_", n).strip().lstrip(".")
    # 空白折成下划线：与图片物化同口径。链接目标里带空格在本编辑器的解析器
    # 能认（src 取到右括号为止），但 CommonMark 严格解析器（GitHub / Obsidian
    # 一类）会在首个空格处断开，迁出去就是一条死链。新落盘的名字从源头掐掉。
    n = re.sub(r"\s+", "_", n).strip("_")
    if not n:
        return ""
    if len(n) > 120:
        stem, ext = os.path.splitext(n)
        n = stem[:100] + ext[:20]
    return n


def _lr_rewrite_imgs(result, assets_dir=None, ref_base=None):
    """run 结果里的相对路径图片引用 → /img 代理（v2.8 多基址）：
    文档资产目录优先（run 的 cwd 已是它）、ref_base 兜住 <名>.assets/x 写法、
    run_cache 兜底（旧约定仍可跑）；http/data/file:// 原样不动。"""
    bases = []
    for b in (assets_dir, ref_base, RUN_CACHE_DIR):
        if b and b not in bases:
            bases.append(b)

    def _rw(m):
        alt, src = m.group(1), m.group(2).strip()
        if re.match(r"^(https?:|data:|file:|/)", src):
            return m.group(0)
        for b in bases:
            p = os.path.join(b, src)
            if os.path.isfile(p):
                return "![%s](/img?path=%s)" % (
                    alt, urllib.parse.quote(p.replace("\\", "/")))
        return m.group(0)
    return re.sub(r"!\[([^\]]*)\]\(([^)]+)\)", _rw, result)


def _lr_run(mod, fn, data, doc_path=None):
    """执行 run：便携 python 子进程，超时 10s、stdout 1MB。返回 dict。

    v2.8 文档上下文（doc_path 给出时）：
    - 子进程 cwd = 本文档资产目录 —— run 里 save('x.png') 直接落到能跟着
      文档走的地方；目录不存在则临时创建，跑完仍空即删掉；
    - data 里 <名>.assets/x、assets/x 形式的相对路径展开成绝对路径 ——
      run 只拿到一个能 open() 的地址，怎么解析由 run 自己负责；
    - 结果图片改写多一个基址。
    文档未保存时全部回落 run_cache（旧行为，逐字节一致）。"""
    if not _lr_valid_name(mod) or not _lr_valid_name(fn):
        return {"ok": False, "error": "run 名或函数名不合法"}
    py = PORTABLE_PY if os.path.exists(PORTABLE_PY) else sys.executable
    path = os.path.join(RUNS_DIR, mod + ".py")
    if not os.path.exists(path):
        return {"ok": False, "error": "run 不存在：%s（low runner 界面可创建）" % mod}
    ref_base = _doc_ref_base(doc_path)
    assets_dir = _doc_assets_dir(doc_path)
    if ref_base and isinstance(data, dict):
        for _k in ("kv", "vals", "raw"):
            if _k in data:
                data[_k] = _lr_expand_refs(data[_k], ref_base)
    cwd = RUN_CACHE_DIR
    created = False
    if assets_dir:
        try:
            if not os.path.isdir(assets_dir):
                os.makedirs(assets_dir, exist_ok=True)
                created = True
            # 探针确认可写才用（商城包内示例文档：目录在但只读），
            # 不可写整体回落 run_cache——图照出，_lr_rewrite_imgs 的
            # 基址链里有 run_cache，/img 代理照样回显。
            if _dir_writable(assets_dir):
                cwd = assets_dir
            else:
                cwd = RUN_CACHE_DIR
        except Exception:
            cwd = RUN_CACHE_DIR
    code = _lr_driver_code(mod, fn)
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONPATH"] = PYLIBS_DIR if os.path.isdir(PYLIBS_DIR) else ""
    try:
        try:
            cp = subprocess.run(
                [py, "-c", code],
                input=json.dumps(data, ensure_ascii=False).encode("utf-8"),
                capture_output=True, timeout=10, cwd=cwd, env=env,
                creationflags=_NO_WIN)
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": "run 执行超时（>10s）"}
        except Exception as e:
            return {"ok": False, "error": "子进程启动失败：%s" % e}
        out = cp.stdout.decode("utf-8", "replace").strip()
        if len(out) > 1024 * 1024:
            return {"ok": False, "error": "run 输出超过 1MB 限制"}
        try:
            j = json.loads(out)
        except Exception:
            err = cp.stderr.decode("utf-8", "replace").strip()
            if not out and cp.returncode not in (0, None):
                # 一个字都没输出就非零退出 = 进程没跑起来（典型 0xC0000142：
                # 控制台/DLL 初始化失败）。报准确退出码，别误报"输出非 JSON"。
                return {"ok": False, "error": "子进程异常退出（0x%08X）%s"
                        % (cp.returncode & 0xFFFFFFFF,
                           ("：" + err[:300]) if err else "")}
            return {"ok": False, "error": "run 输出非 JSON：%s%s"
                    % (out[:200], ("\nstderr: " + err[:300]) if err else "")}
        if j.get("ok") and isinstance(j.get("result"), (str, list)):
            if isinstance(j["result"], str):
                j["result"] = _lr_rewrite_imgs(
                    j["result"], assets_dir, ref_base)[:1024 * 1024]
            else:
                j["result"] = [_lr_rewrite_imgs(
                    str(x), assets_dir, ref_base)[:1024 * 1024]
                    for x in j["result"]]
            return j
        # 失败：错误串解析缺包（前端跟随错误块显示"缺少包"+ 安装命令）
        miss = _lr_missing_from_error(j.get("error") or "")
        if miss:
            j["missing"] = miss
        return j
    finally:
        if created:
            _drop_empty_dir(assets_dir)


# ---------------------------------------------------------------------------
# RAG（rag-assistant 检索增强）：只检索不生成 —— /api/kb/query 拿上下文，
# 拼进 LLM prompt 后仍走 llm_client 生成；原润色/解释路径零改动。
# 服务端为 rag-assistant 外部 API（:8767），与它的 Web UI（:8765/18765）隔离。
# ---------------------------------------------------------------------------
RAG_PORT = 8767
RAG_DEFAULTS = {"path": "", "kb": ""}   # 路径默认空：分发给谁都是无效值，由用户自填

_rag_lock = threading.Lock()
_rag_process = None        # 本服务拉起的 rag-assistant 子进程（手动启停）
_rag_starting = False      # 冷启动中（后台线程轮询就绪）
_rag_process_stderr = ""   # 子进程崩掉时的 Traceback 摘录（诊断用）

_RAG_SYS_POLISH = (
    "你是一个中文写作润色助手。用户给你一段文本，并附上从其知识库检索到的参考资料。"
    "请结合参考资料润色优化：保持原意、结构、篇幅和 Markdown 标记（#、*、`、链接等）完全不变，"
    "仅优化表达的通顺、准确与书面化，术语与事实尽量与参考资料一致。"
    "只输出润色后的文本，不要解释。\n\n【参考资料】\n%s")

_RAG_SYS_EXPLAIN = (
    "你是一个 Markdown 文档注释助手。用户给出一段文本，并附上从其知识库检索到的参考资料。"
    "请结合参考资料为它写一条简洁的备注/批注：解释它的含义或补充要点，2-4 句，第一人称可省略。"
    "直接输出备注内容，不要引号、不要'备注：'前缀。\n\n【参考资料】\n%s")

_WS_SYS_POLISH = (
    "你是一个中文写作润色助手。用户给你一段文本，并附上联网搜索到的网络资料。"
    "请结合网络资料润色优化：保持原意、结构、篇幅和 Markdown 标记（#、*、`、链接等）完全不变，"
    "仅优化表达的通顺、准确与书面化，事实性内容尽量与网络资料一致。"
    "只输出润色后的文本，不要解释。\n\n【网络资料】\n%s")

_WS_SYS_EXPLAIN = (
    "你是一个 Markdown 文档注释助手。用户给出一段文本，并附上联网搜索到的网络资料。"
    "请结合网络资料为它写一条简洁的备注/批注：解释它的含义或补充要点，2-4 句，第一人称可省略。"
    "直接输出备注内容，不要引号、不要'备注：'前缀。\n\n【网络资料】\n%s")


def _norm_rag_config(cfg):
    """RAG 配置归一：路径与知识库名；key 缺失/脏数据保留默认，防手写 settings.json 打崩。"""
    cfg = cfg if isinstance(cfg, dict) else {}
    out = dict(RAG_DEFAULTS)
    for k in ("path", "kb"):
        v = cfg.get(k)
        out[k] = v.strip() if isinstance(v, str) else out[k]
    return out


def _rag_saved_config():
    settings = _load_json(SETTINGS_PATH, {})
    cfg = settings.get("rag") if isinstance(settings, dict) else None
    return _norm_rag_config(cfg if isinstance(cfg, dict) else {})


def _rag_from_request(obj):
    """按请求携带的 rag 段构造配置；未携带则用已存配置。"""
    cfg = obj.get("rag") if isinstance(obj, dict) else None
    return _norm_rag_config(cfg) if isinstance(cfg, dict) else _rag_saved_config()


def _probe_rag():
    """探测 :8767 是否在线。先 socket 短超时探端口（毫秒级~0.5s，且 IPv4
    直连绕开 localhost→IPv6 解析），端口活着才走 HTTP 拿 health/KB 列表。
    本机对未监听端口可能是 drop 而非 RST，直接 HTTP 探测会等满超时。"""
    s = socket.socket()
    s.settimeout(0.5)
    try:
        if s.connect_ex(("127.0.0.1", RAG_PORT)) != 0:
            return {"online": False, "health": None, "kbs": []}
    finally:
        s.close()
    try:
        req = urllib.request.Request("http://127.0.0.1:%d/api/health" % RAG_PORT)
        with urllib.request.urlopen(req, timeout=3) as resp:
            health = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return {"online": False, "health": None, "kbs": []}
    kbs = []
    try:
        req2 = urllib.request.Request("http://127.0.0.1:%d/api/kb/list" % RAG_PORT)
        with urllib.request.urlopen(req2, timeout=3) as resp2:
            kb_data = json.loads(resp2.read().decode("utf-8"))
        kbs_raw = kb_data.get("kbs", kb_data.get("data", []))
        if isinstance(kbs_raw, dict):
            kbs = list(kbs_raw.keys())
        elif isinstance(kbs_raw, list):
            kbs = [k if isinstance(k, str) else k.get("name", "") for k in kbs_raw]
    except Exception:
        pass
    return {"online": True, "health": health, "kbs": kbs}


def _rag_python_cmd(rag_path):
    """挑能跑 rag-assistant 重依赖（torch/chromadb…）的解释器：
    venv → PATH 里的 python → py -3 → 当前解释器兜底。
    本服务可能由内嵌纯净 Python 运行，直接用 sys.executable 大概率缺依赖。"""
    venv_py = os.path.join(rag_path, ".venv", "Scripts", "python.exe")
    if os.path.isfile(venv_py):
        return [venv_py]
    for name in ("python", "python3"):
        w = shutil.which(name)
        if w and os.path.normcase(w) != os.path.normcase(sys.executable):
            return [w]
    w = shutil.which("py")
    if w:
        return [w, "-3"]
    return [sys.executable]


def _rag_start_async(rag_path):
    """异步冷启动 rag-assistant 外部 API。返回 (ok, msg)。"""
    global _rag_starting, _rag_process, _rag_process_stderr
    main_py = os.path.join(rag_path, "main.py")
    if not os.path.isfile(main_py):
        return False, "路径下未找到 main.py：%s" % main_py
    if _probe_rag()["online"]:
        return False, "RAG 服务已在运行（端口 %d），无需启动" % RAG_PORT
    with _rag_lock:
        if _rag_starting:
            return False, "正在启动中，请稍候"
        _rag_starting = True
    try:
        # stderr 落临时文件而非 pipe：子进程输出多时 pipe 缓冲区满会卡死双方
        stderr_tmp = tempfile.NamedTemporaryFile(
            delete=False, suffix=".log", prefix="rag_", mode="w", encoding="utf-8")
        stderr_path = stderr_tmp.name
        # 子进程强制 UTF-8 输出，防中文/emoji 在 GBK 控制台报编码错
        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "utf-8"
        cmd = _rag_python_cmd(rag_path) + [main_py, "--port", "18765",
                                           "--api-port", str(RAG_PORT)]
        proc = subprocess.Popen(cmd, cwd=rag_path, env=env,
                                stdout=subprocess.DEVNULL, stderr=stderr_tmp,
                                creationflags=_NO_WIN)
        stderr_tmp.close()
        with _rag_lock:
            _rag_process = proc
            _rag_process_stderr = ""
    except Exception as e:
        with _rag_lock:
            _rag_starting = False
        return False, "启动失败：%s" % e

    def _poll():
        global _rag_starting, _rag_process_stderr
        try:
            for _ in range(45):          # 最多等 90 秒（embedding 冷加载）
                time.sleep(2)
                if _probe_rag()["online"]:
                    return
                if proc.poll() is not None:
                    # 子进程挂了：读临时文件找 Traceback
                    err = ""
                    try:
                        with open(stderr_path, "r", encoding="utf-8", errors="replace") as ef:
                            full = ef.read()
                        idx = full.rfind("Traceback (most recent call last)")
                        err = full[idx:][:2000] if idx >= 0 else full[-2000:]
                    except Exception:
                        err = "(无法读取启动输出)"
                    with _rag_lock:
                        _rag_process_stderr = err
                    return
        finally:
            with _rag_lock:
                _rag_starting = False
            try:
                os.unlink(stderr_path)
            except Exception:
                pass

    threading.Thread(target=_poll, daemon=True).start()
    return True, "RAG 启动中（冷加载 embedding 可能需数十秒），请稍候…"


def _rag_stop():
    """停 RAG：terminate 本服务拉起的子进程 → 清 :8767 全部 PID → 等端口释放。
    rag-assistant 带看护自动重启，kill 后端口可能复活，只能尽力而为；
    返回 True=端口仍活着（复活），False=已真停。"""
    global _rag_process, _rag_process_stderr
    with _rag_lock:
        if _rag_process is not None:
            try:
                _rag_process.terminate()
                _rag_process.wait(timeout=3)
            except Exception:
                try:
                    _rag_process.kill()
                except Exception:
                    pass
            _rag_process = None
            _rag_process_stderr = ""
    try:
        r = subprocess.run("netstat -ano", capture_output=True, text=True,
                           shell=True, timeout=5)
        for line in r.stdout.splitlines():
            if str(RAG_PORT) in line and ("LISTENING" in line or "ESTABLISHED" in line):
                parts = line.strip().split()
                if parts and parts[-1].isdigit():
                    subprocess.run(["taskkill", "/F", "/T", "/PID", parts[-1]],
                                   capture_output=True, timeout=5)
    except Exception:
        pass
    for _ in range(10):
        try:
            s = socket.socket()
            s.settimeout(0.5)
            s.connect(("127.0.0.1", RAG_PORT))
            s.close()
            time.sleep(0.5)
        except Exception:
            return False        # 连不上 = 端口已释放
    return _probe_rag()["online"]


class ReuseTCPServer(socketserver.ThreadingTCPServer):
    # 线程化：LLM 润色/解释最长可达 timeout 秒（默认 180），单线程会卡死
    # 心跳/保存等全部路由；HTTP/1.0 每请求一线程，用完即回收
    daemon_threads = True
    allow_reuse_address = True


class Handler(http.server.BaseHTTPRequestHandler):
    def _send(self, code, body, ctype="text/plain; charset=utf-8", extra=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        if u.path in ("/", "/index.html"):
            try:
                with open(EDITOR_HTML, "r", encoding="utf-8") as f:
                    html = f.read()
            except Exception as e:  # pragma: no cover
                self._send(500, "read editor failed: %s" % e)
                return
            build = md_sm3.hexdigest(html)[:10]
            _attrs = ' data-msix="1"' if _IS_MSIX else ''
            if _REPORT_MAIL:
                _attrs += ' data-report-mail="%s"' % _REPORT_MAIL.replace('"', '')
            html = html.replace("<body>", '<body data-build="%s"%s>'
                                % (build, _attrs), 1)
            self._send(200, html, "text/html; charset=utf-8",
                       {"Cache-Control": "no-store"})
            return
        if u.path in ("/shell", "/shell.html"):
            # v3.5.0 页签壳页：只装页签列表/浮窗/快捷键/关页签确认；各页签是
            # 一个指向 / 的 iframe（编辑器本体原样）。根路径 / 仍是编辑器，
            # 直接打开 / 即单页模式（页签按钮隐藏），既有测试与书签零影响。
            try:
                with open(os.path.join(HERE, "shell.html"), "r", encoding="utf-8") as f:
                    shtml = f.read()
            except Exception as e:  # pragma: no cover
                self._send(500, "read shell failed: %s" % e)
                return
            self._send(200, shtml, "text/html; charset=utf-8",
                       {"Cache-Control": "no-store"})
            return
        if u.path == "/api/convert-mapping":
            # 「导入」界面的默认映射表。左边可改、右边只读——右边是方言标记
            # 和它的呈现形式，属于方言本体，不许用户动。
            # lang：界面语言（zh / en）。英文界面取 *_en 文案，控件取值不变。
            try:
                if _conv is None:
                    self._send(200, json.dumps({"ok": False, "groups": [],
                                                "error": "转换模块不可用"},
                                               ensure_ascii=False))
                    return
                q = urllib.parse.parse_qs(u.query or "")
                lang = (q.get("lang") or ["zh"])[0]
                self._send(200, json.dumps({"ok": True,
                                            "groups": _conv.mapping_table(lang)},
                                           ensure_ascii=False))
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "error": str(e)},
                                           ensure_ascii=False))
            return
        if u.path == "/api/version":
            # sessions：当前活跃页面会话数（页面加载完成即发首个 ping 登记）。
            # 启动画面据此判断"窗口真正加载出来了"再淡出（v1.11.1）。
            self._send(200, json.dumps(
                {"ok": True, "version": MD_SERVER_VERSION,
                 "app": _app_version(),
                 "sessions": len(_LIVE_SESSIONS)},
                ensure_ascii=False))
            return
        if u.path == "/api/ui-settings":
            # UI 状态全量读取（前端启动时同步 XHR 回放进 localStorage）
            self._send(200, json.dumps(
                {"ok": True, "data": _ui_settings_read()},
                ensure_ascii=False))
            return
        if u.path == "/api/ping":
            # 页面心跳：登记本会话存活（token 区分多窗口/多标签），并撤销待退出。
            # 注意：闲置（切标签页/最小化）绝不触发退出。
            _keepalive_ping(_live_tok(u.query))
            self._send(200, '{"ok":true}', "application/json; charset=utf-8")
            return
        if u.path == "/api/bye":
            # 页面卸载通知（pagehide -> sendBeacon）。刷新也会走到这里，
            # 因此只"登记"，由看门狗在宽限期后再决定是否退出。
            # 多窗口共享本服务：仅当【最后一个】会话 bye 后才进入待退出。
            _keepalive_bye(_live_tok(u.query))
            self._send(200, '{"ok":true}', "application/json; charset=utf-8")
            return
        if u.path == "/api/browse-dir":
            try:
                d = _pick_dir_subprocess()
                self._send(200, json.dumps({"ok": True, "dir": d or ""},
                                           ensure_ascii=False))
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "error": str(e)},
                                           ensure_ascii=False))
            return
        if u.path == "/api/open-file":
            # 浏览器模式专用：用原生"打开"框拿真实完整路径
            try:
                q = urllib.parse.parse_qs(u.query)
                initdir = q.get("dir", [""])[0]
                mode = q.get("mode", [""])[0]
                p = _pick_file_subprocess(initdir, mode)
                if p and mode != "ref":
                    # v3.8.0：参考文件走预览栏「+ 参考」，不污染「打开」的初始目录
                    _LAST_DOC_DIR[0] = os.path.dirname(p)
                self._send(200, json.dumps({"ok": True, "path": p},
                                           ensure_ascii=False))
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "error": str(e)},
                                           ensure_ascii=False))
            return
        if u.path == "/api/pick-save":
            # 原生"另存为"框：前端先来此拿用户所选路径，再去导出端点写盘
            try:
                q = urllib.parse.parse_qs(u.query)
                ext = (q.get("ext", ["docx"])[0] or "docx").strip().lstrip(".")
                initdir = q.get("dir", [""])[0] or ""
                name = q.get("name", [""])[0] or ("未命名文档." + ext)
                title = q.get("title", ["导出为 .%s" % ext])[0]
                path = _pick_save_subprocess(ext, initdir, title, name)
                if not path:
                    self._send(200, json.dumps({"ok": False, "canceled": True},
                                               ensure_ascii=False))
                    return
                if not path.lower().endswith(".%s" % ext.lower()):
                    path += ".%s" % ext
                self._send(200, json.dumps({"ok": True, "path": path},
                                           ensure_ascii=False))
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "error": str(e)},
                                           ensure_ascii=False))
            return
        if u.path == "/api/common-dirs":
            try:
                out = _common_dirs()
                self._send(200, json.dumps({"ok": True, "dirs": out},
                                           ensure_ascii=False))
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "error": str(e)},
                                           ensure_ascii=False))
            return
        if u.path == "/api/version":
            # sessions：当前活跃页面会话数（页面加载完成即发首个 ping 登记）。
            # 启动画面据此判断"窗口真正加载出来了"再淡出（v1.11.1）。
            self._send(200, json.dumps(
                {"ok": True, "version": MD_SERVER_VERSION,
                 "app": _app_version(),
                 "sessions": len(_LIVE_SESSIONS)},
                ensure_ascii=False))
            return
        if u.path == "/api/runs" and self.command == "GET":
            try:
                qs = urllib.parse.parse_qs(u.query)
                name = (qs.get("name") or [""])[0]
                if name:
                    if not _lr_valid_name(name):
                        self._send(200, json.dumps(
                            {"ok": False, "error": "名称不合法"},
                            ensure_ascii=False),
                            "application/json; charset=utf-8")
                        return
                    p = os.path.join(RUNS_DIR, name + ".py")
                    if not os.path.exists(p):
                        self._send(200, json.dumps(
                            {"ok": False, "error": "不存在"},
                            ensure_ascii=False),
                            "application/json; charset=utf-8")
                        return
                    code = open(p, encoding="utf-8").read()
                    self._send(200, json.dumps(
                        {"ok": True, "name": name, "code": code},
                        ensure_ascii=False),
                        "application/json; charset=utf-8")
                    return
                items = []
                if os.path.isdir(RUNS_DIR):
                    for fn_ in sorted(os.listdir(RUNS_DIR)):
                        if fn_.endswith(".py"):
                            fp = os.path.join(RUNS_DIR, fn_)
                            items.append({
                                "name": fn_[:-3],
                                "mtime": int(os.path.getmtime(fp)),
                                "size": os.path.getsize(fp)})
                self._send(200, json.dumps(
                    {"ok": True, "runs": items}, ensure_ascii=False),
                    "application/json; charset=utf-8")
            except Exception as e:
                self._send(200, json.dumps({"ok": False, "error": str(e)},
                                           ensure_ascii=False),
                           "application/json; charset=utf-8")
            return
        if u.path == "/favicon.ico":
            ico = os.path.join(HERE, "md-editor.ico")
            try:
                with open(ico, "rb") as f:
                    self._send(200, f.read(), "image/x-icon",
                               {"Cache-Control": "max-age=86400"})
            except Exception:
                self._send(404, "not found")
            return
        if u.path == "/api/fonts":
            try:
                # v2.33.0：faces 是「真实面」（family + 字重 + 斜体），
                # fonts 是旧的纯名字数组，留着只为兼容旧前端缓存/旧调用方。
                faces = _enum_font_faces()
                names = sorted({d["f"] for d in faces}, key=lambda s: s.lower())
                self._send(200, json.dumps({"ok": True, "faces": faces,
                                            "fonts": names},
                                           ensure_ascii=False))
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "error": str(e)},
                                           ensure_ascii=False))
            return
        if u.path.startswith("/static/"):
            rel = urllib.parse.unquote(u.path[len("/static/"):])
            # 两级查找：工具目录优先；导出期产物（document.paged.html、
            # /api/export 的 html、_slice/ 切片缓存）落可写 runtime——
            # 商城包安装目录只读，写不了 HERE。越界一律拒绝。
            full = None
            for base_dir in (HERE, RUNTIME_DIR):
                r = os.path.normpath(base_dir)
                cand = os.path.normpath(os.path.join(r, rel))
                if not (cand != r and cand.startswith(r + os.sep)):
                    continue
                if os.path.isfile(cand):
                    full = cand
                    break
            ctypes_map = {
                ".css": "text/css; charset=utf-8",
                ".js": "application/javascript; charset=utf-8",
                # v3.6.0 只读打开（pdf.js）：ES 模块、wasm、CMap 与标准字体
                ".mjs": "text/javascript; charset=utf-8",
                ".wasm": "application/wasm",
                ".bcmap": "application/octet-stream",
                ".pfb": "application/octet-stream",
                ".woff2": "font/woff2", ".woff": "font/woff", ".ttf": "font/ttf",
                ".html": "text/html; charset=utf-8", ".png": "image/png",
                ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp",
                ".svg": "image/svg+xml", ".ico": "image/x-icon",
                # PDF 必须按 application/pdf 发，浏览器/内核才会内嵌查看器；
                # 发 octet-stream 会变成「下载」。分页预览（v2.39.0）就是把
                # 打印引擎出的 PDF 直接显示在预览栏里。
                ".pdf": "application/pdf",
            }
            ctype = ctypes_map.get(os.path.splitext(full)[1].lower(),
                                   "application/octet-stream")
            try:
                with open(full, "rb") as f:
                    data = f.read()
            except Exception:
                self._send(404, "not found")
                return
            self._send(200, data, ctype)
            return
        if u.path == "/api/ref":
            # v3.6.0 只读打开：按扩展名白名单把本地参考文件按二进制原样发回
            # （docx / xlsx / xls / xlsb / ods / csv / pdf / 图片）。与 /api/file
            # 严格分开：这里只读——不写盘、不清理资产、不写草稿/最近/元数据，
            # 不更新 _LAST_DOC_DIR，也不加 CORS。路径口径同 /api/file（绝对路径）。
            q = urllib.parse.parse_qs(u.query)
            p = q.get("path", [""])[0]
            if not p:
                self._send(400, json.dumps({"ok": False, "error": "missing path"},
                                           ensure_ascii=False),
                           "application/json; charset=utf-8")
                return
            _ref_mime = {
                ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                ".xls": "application/vnd.ms-excel",
                ".xlsb": "application/vnd.ms-excel.sheet.binary.macroEnabled.12",
                ".ods": "application/vnd.oasis.opendocument.spreadsheet",
                ".csv": "text/csv; charset=utf-8",
                ".pdf": "application/pdf",
                ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                ".gif": "image/gif", ".webp": "image/webp", ".bmp": "image/bmp",
                ".svg": "image/svg+xml", ".ico": "image/x-icon",
            }
            ext = os.path.splitext(p)[1].lower()
            ctype = _ref_mime.get(ext)
            if not ctype:
                self._send(400, json.dumps({"ok": False,
                                            "error": "unsupported type"},
                                           ensure_ascii=False),
                           "application/json; charset=utf-8")
                return
            try:
                if not os.path.isfile(p):
                    self._send(404, json.dumps({"ok": False,
                                                "error": "not found"},
                                               ensure_ascii=False),
                               "application/json; charset=utf-8")
                    return
                if os.path.getsize(p) > REF_MAX_BYTES:
                    self._send(413, json.dumps({"ok": False, "error": "too large"},
                                               ensure_ascii=False),
                               "application/json; charset=utf-8")
                    return
                with open(p, "rb") as f:
                    data = f.read()
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "error": str(e)},
                                           ensure_ascii=False),
                           "application/json; charset=utf-8")
                return
            self._send(200, data, ctype,
                       {"Cache-Control": "no-store",
                        "X-Content-Type-Options": "nosniff"})
            return
        if u.path == "/api/file":
            q = urllib.parse.parse_qs(u.query)
            p = q.get("path", [""])[0]
            if not p:
                self._send(400, json.dumps({"ok": False, "error": "missing path"}, ensure_ascii=False))
                return
            if _smd is not None and _smd.is_smd(p):
                # .smd 自包含文档：解包（幂等）后返回 doc.md 内容 + 工作目录，
                # 前端以 base 为图片基址（assets/ 引用经 /img 代理指向解包目录）
                try:
                    _apply_hist_keep()
                    base = _smd.base_dir_for(p)
                    # 打开即整理：按「当前 + 全部历史」并集回收未引用资产、
                    # 按保留份数裁剪历史。没有可回收/可裁剪的条目时零写入。
                    try:
                        _mt = _smd.maintain(p, base)
                    except Exception:
                        _mt = {"cleaned": 0, "bytes": 0, "trimmed": 0}
                    with open(os.path.join(base, _smd.DOC_NAME), "r", encoding="utf-8") as f:
                        content = f.read()
                    _LAST_DOC_DIR[0] = base
                    self._send(200, json.dumps({"ok": True, "smd": True, "base": base,
                                                "content": content,
                                                "cleanup": _mt,
                                                "meta": _meta_of(p)},
                                               ensure_ascii=False),
                               "application/json; charset=utf-8")
                except Exception as e:
                    self._send(500, json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False))
                return
            try:
                _LAST_DOC_DIR[0] = os.path.dirname(p)
                with open(p, "r", encoding="utf-8", errors="replace") as f:
                    data = f.read()
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False))
                return
            # 普通 .md：打开即回收 .assets 里正文不再引用的文件；清理结果走响应头
            # （正文按纯文本回，前端已经在用 text 分支，不改成 JSON 包一层）
            try:
                _cl = _cleanup_md_assets(p, data)
            except Exception:
                _cl = {"cleaned": 0, "bytes": 0}
            self._send(200, data, "text/plain; charset=utf-8",
                       {"X-MDE-Cleanup": "%d,%d" % (_cl["cleaned"], _cl["bytes"])})
            return
        if u.path == "/api/history":
            # 历史版本列表。.md 不支持（覆盖写，没有可回溯的副本），如实返回
            # kind="md" 让前端显示一句说明，而不是报错。
            q = urllib.parse.parse_qs(u.query)
            p = q.get("path", [""])[0]
            if not p:
                self._send(400, json.dumps({"ok": False, "error": "missing path"}, ensure_ascii=False))
                return
            keep = _apply_hist_keep()
            if _smd is None:
                kind = "none"
            elif _smd.is_smd(p):
                kind = "smd"
            elif os.path.isfile(p):
                kind = "md"
            else:
                kind = "none"
            items = []
            if kind == "smd" and os.path.isfile(p):
                try:
                    items = _smd.list_history(p)
                except Exception as e:
                    self._send(500, json.dumps({"ok": False, "error": str(e)},
                                               ensure_ascii=False))
                    return
            self._send(200, json.dumps({"ok": True, "kind": kind, "keep": keep,
                                        "items": items}, ensure_ascii=False),
                       "application/json; charset=utf-8")
            return
        if u.path == "/api/history-item":
            q = urllib.parse.parse_qs(u.query)
            p = q.get("path", [""])[0]
            try:
                seq = int(q.get("seq", [""])[0])
            except (TypeError, ValueError):
                seq = None
            if not p or seq is None:
                self._send(400, json.dumps({"ok": False, "error": "missing path/seq"},
                                           ensure_ascii=False))
                return
            try:
                text = _smd.read_history(p, seq)
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "error": str(e)},
                                           ensure_ascii=False))
                return
            self._send(200, json.dumps({"ok": True, "seq": seq, "text": text},
                                       ensure_ascii=False),
                       "application/json; charset=utf-8")
            return
        if u.path == "/img":
            q = urllib.parse.parse_qs(u.query)
            p = q.get("path", [""])[0]
            if p and not os.path.isabs(p):
                cand = os.path.join(HERE, p)
                if os.path.exists(cand):
                    p = cand
            exts = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
                    ".webp": "image/webp", ".gif": "image/gif", ".svg": "image/svg+xml",
                    ".bmp": "image/bmp"}
            # v2.16.0 缩略图：w=目标像素宽。预览按栏宽×DPR、打印按渲染宽×dpi 传入。
            # 原图本来就不宽于 w、或压缩没收益时 _shrink_image 返回 None -> 原图直供。
            try:
                _wtxt = (q.get("w", [""])[0] or "").strip()
                want_w = int(round(float(_wtxt))) if _wtxt else 0
            except (TypeError, ValueError):
                want_w = 0
            served = p
            if want_w > 0:
                _url, _abs = _shrink_image(p, want_w)
                if _abs:
                    served = _abs
            ext = os.path.splitext(served)[1].lower()
            try:
                st = os.stat(served)
                with open(served, "rb") as f:
                    data = f.read()
            except Exception:
                self._send(404, "image not found")
                return
            # 协商缓存：ETag=mtime-size-w，浏览器每次请求都回源校验，
            # 文件没变回 304（不重传），变了立刻拿到新图 —— F5 即见效。
            # w 必须并进 ETag：否则 300dpi 与 150dpi 会互相命中对方的缓存。
            etag = '"%d-%d-%d"' % (int(st.st_mtime), st.st_size, want_w)
            if self.headers.get("If-None-Match") == etag:
                self.send_response(304)
                self.send_header("Cache-Control", "no-cache")
                self.send_header("ETag", etag)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", exts.get(ext, "application/octet-stream"))
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-cache")
            self.send_header("ETag", etag)
            self.end_headers()
            self.wfile.write(data)
            return
        if u.path == "/docs-list":
            docs_dir = os.path.join(HERE, "docs")
            items = []
            try:
                for f in sorted(os.listdir(docs_dir)):
                    if f.lower().endswith(".md"):
                        items.append({"name": os.path.splitext(f)[0],
                                      "file": f})
            except Exception:
                pass
            self._send(200, json.dumps({"ok": True, "docs": items},
                                       ensure_ascii=False))
            return
        if u.path == "/api/log":
            q = urllib.parse.parse_qs(u.query)
            msg = q.get("msg", [""])[0][:500]
            try:
                rt = RUNTIME_DIR
                os.makedirs(rt, exist_ok=True)
                with io.open(os.path.join(rt, "ui.log"), "a",
                             encoding="utf-8") as f:
                    f.write("%s %s\n" % (time.strftime("%H:%M:%S"), msg))
            except Exception:
                pass
            self._send(200, json.dumps({"ok": True}, ensure_ascii=False))
            return
        if u.path == "/api/open-path":
            # v3.6.0「用系统程序打开」：只对本机确实存在的文件、且扩展名在
            # 白名单内（只读可看的格式 + 明确不做的文档/表格格式）调系统默认
            # 程序，避免变成任意程序启动器。
            q = urllib.parse.parse_qs(u.query)
            p = q.get("path", [""])[0]
            if not p or not os.path.isfile(p):
                self._send(404, json.dumps({"ok": False, "error": "文件不存在"},
                                           ensure_ascii=False),
                           "application/json; charset=utf-8")
                return
            _sys_ext = {
                ".docx", ".xlsx", ".xls", ".xlsb", ".ods", ".csv", ".pdf",
                ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg", ".ico",
                ".doc", ".dot", ".ppt", ".pptx", ".xlsm", ".tif", ".tiff",
                ".rtf", ".odt", ".epub",
            }
            if os.path.splitext(p)[1].lower() not in _sys_ext:
                self._send(400, json.dumps({"ok": False, "error": "该格式不允许"},
                                           ensure_ascii=False),
                           "application/json; charset=utf-8")
                return
            try:
                if hasattr(os, "startfile"):
                    os.startfile(p)
                elif sys.platform == "darwin":
                    subprocess.Popen(["open", p])
                else:
                    subprocess.Popen(["xdg-open", p])
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "error": str(e)},
                                           ensure_ascii=False),
                           "application/json; charset=utf-8")
                return
            self._send(200, json.dumps({"ok": True, "path": p.replace("\\", "/")},
                                       ensure_ascii=False),
                       "application/json; charset=utf-8")
            return
        if u.path == "/api/open-external":
            q = urllib.parse.parse_qs(u.query)
            url = q.get("url", [""])[0]
            # 仅允许本机服务的 URL，防止被用作任意程序启动器
            if url.startswith("/"):
                url = "http://127.0.0.1:%d%s" % (PORT, url)
            if url.startswith("http://127.0.0.1:%d/" % PORT)                     or url.startswith("http://localhost:%d/" % PORT):
                threading.Thread(target=lambda: webbrowser.open(url),
                                 daemon=True).start()
                self._send(200, json.dumps({"ok": True},
                                           ensure_ascii=False))
            else:
                self._send(400, json.dumps({"ok": False,
                    "error": "仅允许打开本机服务地址"}, ensure_ascii=False))
            return
        if u.path == "/api/open-dir":
            try:
                length = int(self.headers.get("Content-Length", 0))
                obj = json.loads(self.rfile.read(length).decode("utf-8")) \
                    if length else {}
                which = str(obj.get("dir", ""))
                d = {"pylibs": PYLIBS_DIR, "runs": RUNS_DIR,
                     "run_cache": RUN_CACHE_DIR}.get(which)
                if not d:
                    self._send(400, json.dumps(
                        {"ok": False, "error": "未知目录"},
                        ensure_ascii=False), "application/json; charset=utf-8")
                    return
                os.makedirs(d, exist_ok=True)
                if hasattr(os, "startfile"):
                    os.startfile(d)
                elif sys.platform == "darwin":
                    subprocess.Popen(["open", d])
                else:
                    subprocess.Popen(["xdg-open", d])
                self._send(200, json.dumps({"ok": True},
                                           ensure_ascii=False),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(200, json.dumps({"ok": False, "error": str(e)},
                                           ensure_ascii=False),
                           "application/json; charset=utf-8")
            return
        if u.path == "/doc":
            q = urllib.parse.parse_qs(u.query)
            fname = q.get("file", [""])[0]
            docs_dir = os.path.normpath(os.path.join(HERE, "docs"))
            full = os.path.normpath(os.path.join(docs_dir, fname))
            if (fname and full.startswith(docs_dir + os.sep)
                    and os.path.isfile(full)):
                try:
                    with io.open(full, "r", encoding="utf-8") as f:
                        body = f.read()
                    _LAST_DOC_DIR[0] = os.path.dirname(full)
                    self._send(200, json.dumps(
                        {"ok": True, "path": full, "content": body},
                        ensure_ascii=False))
                except Exception as e:
                    self._send(500, json.dumps({"ok": False, "error": str(e)},
                                               ensure_ascii=False))
            else:
                self._send(404, json.dumps({"ok": False,
                    "error": "文档不存在"}, ensure_ascii=False))
            return
        if u.path == "/api/annotations":
            q = urllib.parse.parse_qs(u.query)
            p = q.get("path", [""])[0]
            if not p:
                self._send(400, json.dumps({"ok": False, "error": "missing path"}, ensure_ascii=False))
                return
            try:
                data = _load_json(_annotations_path(p), [])
                if not isinstance(data, list):
                    data = []
                self._send(200, json.dumps({"ok": True, "annotations": data}, ensure_ascii=False),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False))
            return
        if u.path == "/api/templates":
            # 母版库列表：dir 给前端做「另存为 .smdm」的默认目录，
            # writable 让界面能如实说明（只读安装位时库根本写不进去）。
            try:
                self._send(200, json.dumps(
                    {"ok": True, "dir": TEMPLATES_DIR,
                     "writable": _dir_writable(TEMPLATES_DIR),
                     "items": _tpl_list()}, ensure_ascii=False))
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "error": str(e)},
                                           ensure_ascii=False))
            return
        if u.path == "/api/save-backups":
            # 打开文档时查询：是否有保存失败保留的备份（<文档>.tmp<时间戳>）
            q = urllib.parse.parse_qs(u.query)
            p = q.get("path", [""])[0]
            if not p:
                self._send(400, json.dumps({"ok": False, "error": "missing path"}, ensure_ascii=False))
                return
            out = []
            try:
                for fp in _smd_tmp_backups(os.path.abspath(p)):
                    try:
                        st = os.stat(fp)
                    except OSError:
                        continue
                    valid = False
                    try:
                        with zipfile.ZipFile(fp) as _z:
                            _z.namelist()
                        valid = True
                    except Exception:
                        pass
                    out.append({"path": fp, "name": os.path.basename(fp),
                                "mtime": int(st.st_mtime), "size": st.st_size,
                                "valid": valid})
                self._send(200, json.dumps({"ok": True, "backups": out},
                                           ensure_ascii=False),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False))
            return
        if u.path == "/api/llm-config":
            self._send(200, json.dumps({"ok": True, "config": _llm_saved_config(),
                                        "rag": _rag_saved_config()},
                                       ensure_ascii=False),
                       "application/json; charset=utf-8")
            return
        if u.path == "/api/rag-status":
            result = _probe_rag()
            with _rag_lock:
                proc_alive = _rag_process is not None and _rag_process.poll() is None
                starting = _rag_starting
                stderr = _rag_process_stderr[:500] if _rag_process_stderr else ""
            cfg = _rag_saved_config()
            self._send(200, json.dumps({"ok": True, "online": result["online"],
                                        "kbs": result["kbs"], "local_process": proc_alive,
                                        "starting": starting, "stderr": stderr,
                                        "path": cfg["path"], "kb": cfg["kb"]},
                                       ensure_ascii=False),
                       "application/json; charset=utf-8")
            return
        if u.path == "/open":
            q = urllib.parse.parse_qs(u.query)
            f = q.get("file", [""])[0]
            v = MD_SERVER_VERSION
            if f:
                target = "/shell?file=" + urllib.parse.quote(f) + "&v=%d" % v
            else:
                target = "/shell?v=%d" % v
            # 先回响应、再异步开浏览器：避免启动器等待超时后重复打开
            self._send(200, "ok")
            _url = "http://127.0.0.1:%d%s" % (PORT, target)
            threading.Timer(0.05, lambda: webbrowser.open(_url)).start()
            return
        # 根级静态兜底：工具目录内的图片/常见静态文件（防穿越，白名单扩展名）
        root = os.path.normpath(HERE)
        rel = urllib.parse.unquote(u.path.lstrip("/"))
        full = os.path.normpath(os.path.join(HERE, rel))
        static_exts = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                       ".webp": "image/webp", ".gif": "image/gif", ".svg": "image/svg+xml",
                       ".ico": "image/x-icon", ".css": "text/css", ".js": "application/javascript"}
        if (full.startswith(root + os.sep) and rel
                and os.path.splitext(full)[1].lower() in static_exts
                and os.path.isfile(full)):
            try:
                with open(full, "rb") as f:
                    data = f.read()
                self._send(200, data, static_exts[os.path.splitext(full)[1].lower()])
                return
            except Exception:
                pass
        self._send(404, "not found")

    def do_DELETE(self):
        # /api/runs?name=x —— BaseHTTPRequestHandler 按 method 分发，
        # DELETE 不进 do_POST（v2.4.4 修复：此前 404 HTML 错误页——删除
        # 按钮历史上被 confirm（WebView2 不弹、返回假）挡住从未真正执行，
        # 该路由缺陷从未暴露；二次点击确认交互上线后才首度验证暴露）
        u = urllib.parse.urlparse(self.path)
        if u.path == "/api/runs":
            try:
                qs = urllib.parse.parse_qs(u.query)
                name = (qs.get("name") or [""])[0]
                if not _lr_valid_name(name):
                    self._send(200, json.dumps(
                        {"ok": False, "error": "名称不合法"},
                        ensure_ascii=False),
                        "application/json; charset=utf-8")
                    return
                p = os.path.join(RUNS_DIR, name + ".py")
                if os.path.exists(p):
                    os.remove(p)
                self._send(200, json.dumps({"ok": True},
                                           ensure_ascii=False),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(200, json.dumps({"ok": False, "error": str(e)},
                                           ensure_ascii=False),
                           "application/json; charset=utf-8")
            return
        self._send(404, "not found")

    def do_POST(self):
        u = urllib.parse.urlparse(self.path)
        if u.path in ("/api/ping", "/api/bye"):
            # sendBeacon 走 POST（pagehide 心跳/卸载通知），路由与 GET 同一实现
            self.do_GET()
            return
        if u.path == "/api/convert" or u.path == "/api/convert-file":
            # 外部 Markdown → 本方言。两种来源同一个核心：
            #   /api/convert       body={text, config?}  粘贴进来的文本
            #   /api/convert-file  body={path, config?}  文件（与「打开」同一套路径）
            # 只做语法映射，不改解析器、不碰排版面板（见 Temp/_taskmap_mdconv.md 红线）。
            try:
                raw = self.rfile.read(int(self.headers.get("Content-Length", 0)) or 0)
                obj = json.loads(raw.decode("utf-8")) if raw else {}
                if _conv is None:
                    self._send(200, json.dumps({"ok": False, "error": "转换模块不可用"},
                                               ensure_ascii=False))
                    return
                cfg = obj.get("config") or None
                p = ""
                if u.path == "/api/convert-file":
                    p = (obj.get("path") or "").strip()
                    if not p or not os.path.isfile(p):
                        self._send(400, json.dumps({"ok": False, "error": "文件不存在"},
                                                   ensure_ascii=False))
                        return
                    text = _read_text_any(p)
                else:
                    text = obj.get("text", "")
                out = _conv.convert(text, cfg)
                res = {"ok": True, "text": out, "srcBytes": len(text), "outBytes": len(out)}
                if p:
                    res["path"] = p
                    res["name"] = os.path.basename(p)
                self._send(200, json.dumps(res, ensure_ascii=False))
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "error": str(e)},
                                           ensure_ascii=False))
            return
        if u.path == "/api/ui-settings":
            # UI 状态增量合并写入：body={key:value}，value=null 表示删除该键。
            # 值一律为字符串（localStorage 原值原样存取，前端零转换）。
            try:
                obj = json.loads(self.rfile.read(
                    int(self.headers.get("Content-Length", 0))
                ).decode("utf-8"))
                if not isinstance(obj, dict):
                    raise ValueError("body must be a JSON object")
                with _UI_LOCK:
                    d = _ui_settings_read()
                    for k, v in obj.items():
                        if v is None:
                            d.pop(k, None)
                        else:
                            d[k] = v
                    wrote = _ui_settings_write(d)
                if not wrote:
                    self._send(500, json.dumps(
                        {"ok": False, "error": "UI 状态未能写入磁盘"},
                        ensure_ascii=False))
                    return
                self._send(200, '{"ok":true}', "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "error": str(e)},
                                           ensure_ascii=False))
            return
        if u.path == "/api/meta":
            # 元数据档案：四动作一入口。
            #   read   → {meta: {zero, up, fields, authors, created, last} | null}
            #   ensure → 建档（已存在则原样返回，绝不覆盖创建者快照）
            #   update → 逐字段 diff 追加 up.md，永不改 zero.json
            #   sync   → v2.26.3：保存时的统一入口，该建档就建档、该记履历就记履历
            #            created=null 本次会话新建；created="none" 接手别人的文件
            # .smd 情形写完立即进包：只写解包目录的话，会话结束工作目录被清，
            # 档案就没了（正文能活下来是因为 /api/file 走 save_from_dir）。
            try:
                _raw = self.rfile.read(int(self.headers.get("Content-Length", 0)) or 0)
                obj = json.loads(_raw.decode("utf-8")) if _raw else {}
                p = (obj.get("path") or "").strip()
                action = (obj.get("action") or "read").strip()
                _auto_write_guard(self.headers.get("X-MD-Automation") == "1", p)
                fields = obj.get("fields") or {}
                who = (obj.get("who") or "").strip()
                if not p:
                    self._send(400, json.dumps({"ok": False, "error": "missing path"},
                                               ensure_ascii=False))
                    return
                if _meta is None:
                    self._send(200, json.dumps({"ok": False, "error": "元数据模块不可用"},
                                               ensure_ascii=False))
                    return
                adir = _meta_assets_dir(p)
                # 正文原文：溯源指纹与 stale 判断都要它（v2.26.3）。.smd 读解包
                # 目录里的真身，磁盘 .md 直接读。读不到就 None——退化成"不带指纹
                # 的老行为"，绝不让一次读失败把整个保存搞挂。
                try:
                    _docp = (os.path.join(_smd.base_dir_for(p), _smd.DOC_NAME)
                             if (_smd is not None and _smd.is_smd(p)) else p)
                    _body = _read_text_any(_docp) if os.path.isfile(_docp) else None
                except Exception:
                    _body = None
                # .smd 的 adir 是解包临时目录，里面只是副本：绝不能设只读——
                # 否则临时目录删不干净，下次解包撞只读文件直接 500。
                keep_lock = not (_smd is not None and _smd.is_smd(p))
                changed = 0
                if action == "ensure":
                    rec, _new = _meta.ensure(adir, fields, lock=keep_lock)
                elif action == "update":
                    rec, changed = _meta.update(adir, fields, lock=keep_lock, who=who)
                elif action == "sync":
                    # created 省略/为 null = 本次会话新建的文档；"none" = 接手别人的
                    # touch=true = 这次保存要留痕（字段没变也记一行「保存」）
                    # content  → 算 SM3 指纹写进履历；与上一条相同则不追加
                    rec, changed, _born = _meta.sync(
                        adir, fields or None, who=who,
                        created=obj.get("created", None),
                        lock=keep_lock, baseline=obj.get("baseline"),
                        touch=bool(obj.get("touch")), content=_body)
                else:
                    # 打开文档走的是 action=read，不是 ensure/sync。档案锁位在
                    # 迁移中会丢（安装包解压不还原属性），而内置文档这类
                    # 「只看不存」的文档永远不会走到 sync —— 补锁必须在这里
                    # 也做一次，否则打开一百次也不会把锁补回来。relock 幂等、
                    # 已锁直接返回，只改属性不动内容，read 的语义不受影响。
                    if keep_lock:
                        _meta.relock(adir)
                    rec = _meta.read(adir, content=_body)
                if action in ("ensure", "update", "sync") and _smd is not None and _smd.is_smd(p):
                    with _smd.locked(p):
                        _smd.save_from_dir(p, _smd.base_dir_for(p))
                self._send(200, json.dumps({"ok": True, "meta": rec, "changed": changed},
                                           ensure_ascii=False))
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "error": str(e)},
                                           ensure_ascii=False))
            return
        if u.path == "/api/file":
            try:
                length = int(self.headers.get("Content-Length", 0))
                raw = self.rfile.read(length)
                obj = json.loads(raw.decode("utf-8"))
                p = obj.get("path", "")
                content = obj.get("content", "")
                _auto_write_guard(self.headers.get("X-MD-Automation") == "1", p)
                if not p:
                    self._send(400, json.dumps({"ok": False, "error": "missing path"}, ensure_ascii=False))
                    return
                if _smd is not None and _smd.is_smd(p):
                    # .smd：正文写入解包目录 doc.md，增量追加进包（append 模式，
                    # 仅变化 entry；阈值触发时自动全量整理）。写前物化：手写的
                    # data URI / blob / 本机绝对路径中真实存在的图收进包内
                    # assets/，引用统一为 assets/ 契约；save_from_dir 按目录
                    # diff 自动追加新图。响应回传新正文供前端同步编辑区
                    # 整段持锁：写正文与进包必须是一个整体。分开做的话，
                    # 另一个并发保存可以在两者之间插入，把旧正文打进包。
                    with _smd.locked(p):
                        _apply_hist_keep()
                        base = _smd.base_dir_for(p)
                        if materialize_into:
                            content, _mi = materialize_into(
                                content, os.path.join(base, "assets"), "assets")
                        # 原子写 + newline=""：磁盘=包内=响应字节一致
                        _smd.write_doc(base, content)
                        _n, _compacted = _smd.save_from_dir(p, base)
                    _LAST_DOC_DIR[0] = base
                    self._send(200, json.dumps({"ok": True, "smd": True, "base": base,
                                                "content": content,
                                                "meta": _meta_of(p),
                                                "images": []}, ensure_ascii=False))
                    return
                added = []
                if materialize_images:
                    content, added = materialize_images(p, content)
                _write_text_atomic(p, content)
                _LAST_DOC_DIR[0] = os.path.dirname(p)
                self._send(200, json.dumps({"ok": True, "content": content,
                                            "meta": _meta_of(p),
                                            "images": added}, ensure_ascii=False))
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "error": _friendly_save_error(e, p)},
                                           ensure_ascii=False))
            return
        if u.path == "/api/history-restore":
            # 回滚到某一历史版本（确定性、原子）。语义：选中的历史变成当前，
            # 当前变成最新一条历史，该条目从列表移除——不是"复制一份覆盖"。
            # 前端必须已做预览 + 二次确认才发这里。
            try:
                obj = json.loads(self.rfile.read(
                    int(self.headers.get("Content-Length", 0))).decode("utf-8"))
                p = (obj.get("path") or "").strip()
                seq = obj.get("seq")
                _auto_write_guard(self.headers.get("X-MD-Automation") == "1", p)
                if not p or seq is None:
                    self._send(400, json.dumps({"ok": False, "error": "missing path/seq"},
                                               ensure_ascii=False))
                    return
                if _smd is None or not _smd.is_smd(p) or not os.path.isfile(p):
                    self._send(400, json.dumps({"ok": False,
                                                "error": "not a .smd document"},
                                               ensure_ascii=False))
                    return
                with _smd.locked(p):
                    _apply_hist_keep()
                    base = _smd.base_dir_for(p)
                    r = _smd.restore_history(p, base, int(seq))
                _LAST_DOC_DIR[0] = base
                self._send(200, json.dumps({"ok": True, "content": r["content"],
                                            "seq": r["seq"], "removed": r["removed"],
                                            "base": base, "meta": _meta_of(p)},
                                           ensure_ascii=False))
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "error": str(e)},
                                           ensure_ascii=False))
            return
        # ---------- 母版库（v2.28.0）：.smdm 的增删改查 ----------
        # 一套容器两种身份：库里的 .smdm 就是普通 .smd 包，读写全走 _smd，
        # 这里只做「库」这一层的目录管理（列举/取正文/改名/删除/导入/导出）。
        if u.path.startswith("/api/template/"):
            try:
                act = u.path[len("/api/template/"):]
                length = int(self.headers.get("Content-Length", 0))
                obj = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
                if _smd is None:
                    self._send(500, json.dumps(
                        {"ok": False, "error": "自包含容器不可用（_smd 未加载）"},
                        ensure_ascii=False))
                    return

                if act == "new":
                    p, n = _tpl_file(obj.get("name"))
                    if not p:
                        self._send(400, json.dumps(
                            {"ok": False, "error": "母版名称不合法"}, ensure_ascii=False))
                        return
                    if not os.path.isfile(p):
                        self._send(404, json.dumps(
                            {"ok": False, "error": "母版不存在：%s" % n},
                            ensure_ascii=False))
                        return
                    base = _smd.base_dir_for(p)
                    docp = os.path.join(base, _smd.DOC_NAME)
                    content = io.open(docp, encoding="utf-8").read()
                    imgs = []
                    ad = os.path.join(base, _smd.ASSETS_DIR)
                    if os.path.isdir(ad):
                        imgs = sorted(x for x in os.listdir(ad)
                                      if os.path.isfile(os.path.join(ad, x)))
                    # v2.40.0 母版排版：旧母版没有这个条目，就回 None——前端
                    # 见到 None 不覆盖任何值（逐字段 merge），不会把设置打回默认。
                    ts = None
                    tsp = os.path.join(base, _smd.TS_NAME)
                    if os.path.isfile(tsp):
                        try:
                            ts = json.loads(io.open(tsp, encoding="utf-8").read())
                        except Exception:
                            ts = None
                    self._send(200, json.dumps(
                        {"ok": True, "name": n, "path": p,
                         "content": content, "base": base, "images": imgs,
                         "typeset": ts},
                        ensure_ascii=False))
                    return

                if act == "typeset":
                    # 已是母版的文档改了排版后「保存母版」：增量写一条
                    # typeset.json（追加 entry，后写为准），不重打包。
                    p = str(obj.get("path") or "")
                    if (not p or not os.path.isfile(p)
                            or not p.lower().endswith(".smdm")):
                        self._send(400, json.dumps(
                            {"ok": False, "error": "不是母版文件"}, ensure_ascii=False))
                        return
                    ok = _smd.set_typeset(p, obj.get("typeset") or {})
                    self._send(200 if ok else 500, json.dumps(
                        {"ok": bool(ok)}, ensure_ascii=False))
                    return

                if act == "delete":
                    p, n = _tpl_file(obj.get("name"))
                    if not p or not os.path.isfile(p):
                        self._send(404, json.dumps(
                            {"ok": False, "error": "母版不存在"}, ensure_ascii=False))
                        return
                    # 不直删：挪进库内的 .trash/（带时间戳）。MSIX 库本身随
                    # 卸载消失，系统回收站反而不便定位——库内回收站更直观。
                    trash = os.path.join(TEMPLATES_DIR, ".trash")
                    os.makedirs(trash, exist_ok=True)
                    ts = time.strftime("%Y%m%d-%H%M%S")
                    dst = os.path.join(trash, "%s.%s%s" % (n, ts, TPL_EXT))
                    k = 1
                    while os.path.exists(dst):
                        dst = os.path.join(trash, "%s.%s-%d%s" % (n, ts, k, TPL_EXT))
                        k += 1
                    _replace_retry(p, dst)
                    self._send(200, json.dumps(
                        {"ok": True, "name": n, "trashed": dst}, ensure_ascii=False))
                    return

                if act == "rename":
                    old, on = _tpl_file(obj.get("name"))
                    new, nn = _tpl_file(obj.get("to"))
                    if not old or not new:
                        self._send(400, json.dumps(
                            {"ok": False, "error": "母版名称不合法"}, ensure_ascii=False))
                        return
                    if not os.path.isfile(old):
                        self._send(404, json.dumps(
                            {"ok": False, "error": "母版不存在"}, ensure_ascii=False))
                        return
                    if os.path.normcase(old) == os.path.normcase(new):
                        self._send(200, json.dumps(
                            {"ok": True, "name": on, "path": old,
                             "unchanged": True}, ensure_ascii=False))
                        return
                    if os.path.exists(new):
                        self._send(409, json.dumps(
                            {"ok": False, "error": "已存在同名母版：%s" % nn},
                            ensure_ascii=False))
                        return
                    _replace_retry(old, new)
                    self._send(200, json.dumps(
                        {"ok": True, "name": nn, "path": new, "old": old},
                        ensure_ascii=False))
                    return

                if act == "import":
                    src = os.path.abspath(str(obj.get("src") or ""))
                    if (not src or not os.path.isfile(src)
                            or not src.lower().endswith((".smdm", ".smd"))):
                        self._send(400, json.dumps(
                            {"ok": False, "error": "只能导入 .smdm / .smd 文件"},
                            ensure_ascii=False))
                        return
                    good = False
                    try:
                        with zipfile.ZipFile(src) as z:
                            good = _smd.DOC_NAME in z.namelist()
                    except Exception:
                        good = False
                    if not good:
                        self._send(400, json.dumps(
                            {"ok": False, "error": "不是有效的自包含文档（包里没有 %s）"
                                                   % _smd.DOC_NAME},
                            ensure_ascii=False))
                        return
                    n = _tpl_name(os.path.basename(src))
                    if not n:
                        self._send(400, json.dumps(
                            {"ok": False, "error": "母版名称不合法"}, ensure_ascii=False))
                        return
                    dst = os.path.join(TEMPLATES_DIR, n + TPL_EXT)
                    if os.path.exists(dst):
                        self._send(409, json.dumps(
                            {"ok": False, "error": "已存在同名母版：%s" % n},
                            ensure_ascii=False))
                        return
                    shutil.copy2(src, dst)
                    self._send(200, json.dumps(
                        {"ok": True, "name": n, "path": dst}, ensure_ascii=False))
                    return

                if act == "export":
                    p, n = _tpl_file(obj.get("name"))
                    if not p or not os.path.isfile(p):
                        self._send(404, json.dumps(
                            {"ok": False, "error": "母版不存在"}, ensure_ascii=False))
                        return
                    # 必须先判空再 abspath：abspath("") 会返回当前工作目录，
                    # 那是一个「看起来合法」的目录，导出会静默写到进程 cwd 旁边
                    # （实测落在应用目录同级），而不是用户选的目标目录。
                    raw = str(obj.get("path") or "").strip()
                    dst = os.path.abspath(raw) if raw else ""
                    if not dst:
                        dd = str(obj.get("dir") or "")
                        if not dd or not os.path.isdir(dd):
                            self._send(400, json.dumps(
                                {"ok": False, "error": "目标目录不存在"},
                                ensure_ascii=False))
                            return
                        dst = os.path.join(dd, n + TPL_EXT)
                    if not dst.lower().endswith(TPL_EXT):
                        dst += TPL_EXT
                    if not os.path.isdir(os.path.dirname(dst)):
                        self._send(400, json.dumps(
                            {"ok": False, "error": "目标目录不存在"},
                            ensure_ascii=False))
                        return
                    shutil.copy2(p, dst)
                    self._send(200, json.dumps(
                        {"ok": True, "name": n, "path": dst}, ensure_ascii=False))
                    return

                self._send(404, json.dumps(
                    {"ok": False, "error": "未知的母版操作：%s" % act},
                    ensure_ascii=False))
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "error": str(e)},
                                           ensure_ascii=False))
            return
        if u.path == "/api/save-as":
            try:
                length = int(self.headers.get("Content-Length", 0))
                obj = json.loads(self.rfile.read(length).decode("utf-8"))
                d = obj.get("dir", "").strip()
                name = (obj.get("name") or "未命名.md").strip()
                content = obj.get("content", "")
                if not d or not os.path.isdir(d):
                    self._send(400, json.dumps({"ok": False,
                        "error": "目录不存在"}, ensure_ascii=False))
                    return
                # v2.28.0：.smdm（母版）与 .smd 同一容器，走同一条打包路径
                to_smd = _smd is not None and name.lower().endswith((".smd", ".smdm"))
                if not to_smd and not name.lower().endswith(".md"):
                    name += ".md"
                path = os.path.join(d, name)
                _auto_write_guard(self.headers.get("X-MD-Automation") == "1", path)
                if to_smd:
                    # 另存为 .smd：正文进 doc.md；资产三级来源——
                    # ① base/assets（.smd 会话，引用已是包内 assets/ 契约，整目录跟随）
                    # ② src 同目录 <stem>.assets（普通文档，磁盘契约），整目录跟随
                    #    后把 "<stem>.assets/" 引用统一改写为 "assets/"
                    # ③ materialize_into：手写 data URI / blob / 本机绝对路径中
                    #    真实存在的图当场收进包内 assets/（不存在的原样保留，破图可见）
                    # 响应回传改写后正文给前端同步编辑区（否则下次 Ctrl+S 把旧引用写回包）
                    stage = _smd.base_dir_for(path) if os.path.isfile(path) else \
                        os.path.join(_smd._tmp_root(),
                                     md_sm3.hexdigest(os.path.abspath(path).lower())[:16])
                    os.makedirs(stage, exist_ok=True)
                    src = (obj.get("src") or "").strip()
                    base = (obj.get("base") or "").strip()
                    src_assets = None
                    cand = None
                    if base and os.path.isdir(os.path.join(base, "assets")):
                        src_assets = os.path.join(base, "assets")
                    elif src and os.path.isfile(src):
                        cand = os.path.join(os.path.dirname(src),
                                            os.path.splitext(os.path.basename(src))[0] + ".assets")
                        if os.path.isdir(cand):
                            src_assets = cand
                        else:
                            cand = None
                    if materialize_into:
                        content, _mi = materialize_into(
                            content, os.path.join(stage, "assets"), "assets")
                    dst_assets = os.path.join(stage, "assets")
                    if src_assets and os.path.normpath(src_assets) != os.path.normpath(dst_assets):
                        _copy_tree(src_assets, dst_assets)   # 递归：子目录图与 .mde/ 档案一起跟随
                    if cand:
                        content, _nr = _rewrite_assets_ref(
                            content, os.path.basename(cand), "assets")
                    # 原子写 + newline=""：磁盘=包内=响应字节一致
                    # v2.40.0 母版排版：只认 .smdm，且只收 dict。普通 .smd
                    # 另存为不带这个字段，包里就不会多出 typeset.json。
                    _ts = obj.get("typeset")
                    if not (name.lower().endswith(".smdm")
                            and isinstance(_ts, dict)):
                        _ts = None
                    with _smd.locked(path):
                        _smd.write_doc(stage, content)
                        _smd.pack_from_dir(path, os.path.join(stage, _smd.DOC_NAME),
                                           dst_assets, typeset=_ts)
                    _LAST_DOC_DIR[0] = stage
                    self._send(200, json.dumps({"ok": True, "path": path, "smd": True,
                                                "base": stage, "content": content,
                                                "meta": _meta_of(path),
                                                "images": []},
                                               ensure_ascii=False))
                    return
                added = []
                base = (obj.get("base") or "").strip()
                if _smd is not None and base and os.path.isdir(os.path.join(base, "assets")):
                    # .smd 会话导出普通 .md：包内 "assets/" 契约反向换算为磁盘
                    # "<stem>.assets/" 契约，图片一并落盘到目标目录
                    newstem = os.path.splitext(name)[0]
                    dst_assets = os.path.join(d, newstem + ".assets")
                    _copy_tree(os.path.join(base, "assets"), dst_assets)  # 递归：子目录与档案一起落盘
                    content, _nr = _rewrite_assets_ref(content, "assets",
                                                       newstem + ".assets")
                if materialize_images:
                    content, added = materialize_images(path, content)
                else:
                    added = []
                _write_text_atomic(path, content)
                _LAST_DOC_DIR[0] = d
                self._send(200, json.dumps({"ok": True, "path": path,
                                            "content": content,
                                            "meta": _meta_of(path),
                                            "images": added},
                                           ensure_ascii=False))
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "error": _friendly_save_error(e, path)},
                                           ensure_ascii=False))
            return
        if u.path == "/api/restore-backup":
            # 用失败备份覆盖 .smd —— 仅在前端用户点过"恢复"确认后到达这里
            try:
                length = int(self.headers.get("Content-Length", 0))
                obj = json.loads(self.rfile.read(length).decode("utf-8"))
                p = os.path.abspath(obj.get("path") or "")
                _auto_write_guard(self.headers.get("X-MD-Automation") == "1", p)
                bak = os.path.abspath(obj.get("backup") or "")
                if not p or not bak:
                    self._send(400, json.dumps({"ok": False, "error": "bad payload"}, ensure_ascii=False))
                    return
                # 安全校验：备份必须确实是该文档的 tmp（同目录同名 .tmp<时间戳>
                # 模式 + zip 有效性；防误传任意路径覆盖好包）
                ok_pat = bool(re.match(re.escape(os.path.basename(p)) + r"\.tmp\d+$",
                                       os.path.basename(bak)))
                same_dir = os.path.dirname(bak) == os.path.dirname(p)
                valid = False
                if ok_pat and same_dir and os.path.isfile(bak):
                    try:
                        with zipfile.ZipFile(bak) as _z:
                            _z.namelist()
                        valid = True
                    except Exception:
                        pass
                if valid:
                    _replace_retry(bak, p)   # 目标在不在都允许落位；base_dir_for 指纹检测会自动重解包
                    self._send(200, json.dumps({"ok": True}, ensure_ascii=False))
                else:
                    self._send(400, json.dumps({"ok": False, "error": "备份与文档不匹配或已损坏"}, ensure_ascii=False))
            except OSError as e:
                self._send(500, json.dumps({"ok": False,
                    "error": _friendly_save_error(e, obj.get("path") or "")}, ensure_ascii=False))
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False))
            return
        if u.path == "/api/paste-image":
            try:
                length = int(self.headers.get("Content-Length", 0))
                obj = json.loads(self.rfile.read(length).decode("utf-8"))
                doc_path = obj.get("docPath") or ""
                _auto_write_guard(self.headers.get("X-MD-Automation") == "1", doc_path)
                data_url = obj.get("dataUrl") or ""
                if not doc_path:
                    self._send(400, json.dumps({"ok": False,
                        "error": "文档尚未保存"}, ensure_ascii=False))
                    return
                head, _, b64 = data_url.partition(",")
                ext = ".png"
                if "jpeg" in head: ext = ".jpg"
                elif "webp" in head: ext = ".webp"
                elif "gif" in head: ext = ".gif"
                if _smd is not None and _smd.is_smd(doc_path):
                    # .smd：图片落解包工作目录的 assets/，引用为 assets/<fname>
                    base = _smd.base_dir_for(doc_path)
                    assets = os.path.join(base, "assets")
                    if not _dir_writable(assets):
                        self._send(500, json.dumps(
                            {"ok": False, "error": _DOC_RO_ERR},
                            ensure_ascii=False))
                        return
                    fname = "%s_%s%s" % (time.strftime("%Y%m%d_%H%M%S"),
                                         str(int(time.time() * 1000))[-4:], ext)
                    with open(os.path.join(assets, fname), "wb") as f:
                        f.write(base64.b64decode(b64))
                    self._send(200, json.dumps({"ok": True,
                        "rel": "assets/%s" % fname}, ensure_ascii=False))
                    return
                stem = os.path.splitext(os.path.basename(doc_path))[0]
                assets = os.path.join(os.path.dirname(doc_path), stem + ".assets")
                if not _dir_writable(assets):
                    self._send(500, json.dumps(
                        {"ok": False, "error": _DOC_RO_ERR},
                        ensure_ascii=False))
                    return
                fname = "%s_%s%s" % (time.strftime("%Y%m%d_%H%M%S"),
                                     str(int(time.time() * 1000))[-4:], ext)
                with open(os.path.join(assets, fname), "wb") as f:
                    f.write(base64.b64decode(b64))
                self._send(200, json.dumps({"ok": True,
                    "rel": "%s.assets/%s" % (stem, fname)}, ensure_ascii=False))
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "error": str(e)},
                                           ensure_ascii=False))
            return
        # ---------- 外部文件引用（v2.8）----------
        if u.path == "/api/paste-file":
            try:
                length = int(self.headers.get("Content-Length", 0))
                obj = json.loads(self.rfile.read(length).decode("utf-8"))
                doc_path = obj.get("docPath") or ""
                _auto_write_guard(self.headers.get("X-MD-Automation") == "1", doc_path)
                data_url = obj.get("dataUrl") or ""
                if not doc_path:
                    self._send(400, json.dumps({"ok": False,
                        "error": "文档尚未保存"}, ensure_ascii=False))
                    return
                ref_base = _doc_ref_base(doc_path)
                assets = _doc_assets_dir(doc_path)
                if not ref_base or not assets:
                    self._send(400, json.dumps({"ok": False,
                        "error": "文档路径无效或尚未保存"}, ensure_ascii=False))
                    return
                fname = _safe_asset_name(obj.get("name"))
                if not fname:
                    self._send(400, json.dumps({"ok": False,
                        "error": "文件名不合法"}, ensure_ascii=False))
                    return
                _head, _, b64 = data_url.partition(",")
                try:
                    blob = base64.b64decode(b64) if b64 else b""
                except Exception:
                    blob = b""
                if not blob:
                    self._send(400, json.dumps({"ok": False,
                        "error": "文件内容为空"}, ensure_ascii=False))
                    return
                if len(blob) > 20 * 1024 * 1024:
                    self._send(400, json.dumps({"ok": False,
                        "error": "文件超过 20MB 上限（当前 %.1fMB）"
                                 % (len(blob) / 1048576.0)}, ensure_ascii=False))
                    return
                if not _dir_writable(assets):
                    self._send(500, json.dumps(
                        {"ok": False, "error": _DOC_RO_ERR},
                        ensure_ascii=False))
                    return
                target = os.path.join(assets, fname)
                if not _within(target, assets):
                    self._send(400, json.dumps({"ok": False,
                        "error": "目标路径越界"}, ensure_ascii=False))
                    return
                if os.path.exists(target):
                    same = False
                    try:
                        with open(target, "rb") as f:
                            same = (f.read() == blob)
                    except Exception:
                        same = False
                    if not same:
                        # 同名不同内容：加短哈希后缀，绝不覆盖
                        stem2, ext2 = os.path.splitext(fname)
                        h = md_sm3.hexdigest(blob)[:4]
                        cand = "%s__%s%s" % (stem2, h, ext2)
                        n = 1
                        while os.path.exists(os.path.join(assets, cand)):
                            cand = "%s__%s%d%s" % (stem2, h, n, ext2)
                            n += 1
                        fname = cand
                        target = os.path.join(assets, fname)
                with open(target, "wb") as f:
                    f.write(blob)
                rel = os.path.relpath(target, ref_base).replace("\\", "/")
                self._send(200, json.dumps({"ok": True, "rel": rel,
                    "name": fname, "size": len(blob)}, ensure_ascii=False))
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "error": str(e)},
                                           ensure_ascii=False))
            return
        if u.path == "/api/open-ref":
            try:
                length = int(self.headers.get("Content-Length", 0))
                obj = json.loads(self.rfile.read(length).decode("utf-8"))
                doc_path = obj.get("docPath") or ""
                _auto_write_guard(self.headers.get("X-MD-Automation") == "1", doc_path)
                rel = str(obj.get("rel") or "").strip()
                ref_base = _doc_ref_base(doc_path)
                assets = _doc_assets_dir(doc_path)
                if not ref_base or not assets:
                    self._send(400, json.dumps({"ok": False,
                        "error": "文档路径无效或尚未保存"}, ensure_ascii=False))
                    return
                cands = []
                if _ASSET_REL_RE.match(rel):
                    cands.append(os.path.join(ref_base, rel))
                cands.append(os.path.join(assets, rel))
                target = None
                for c in cands:
                    c = os.path.normpath(c)
                    # 白名单：必须落在本文档资产目录内 —— 否则"打开"等于
                    # 双击运行任意程序（文档可以被别人发给你）
                    if _within(c, assets) and os.path.isfile(c):
                        target = c
                        break
                if not target:
                    self._send(400, json.dumps({"ok": False,
                        "error": "文件不存在或不在本文档资产目录内"},
                        ensure_ascii=False))
                    return
                if hasattr(os, "startfile"):
                    os.startfile(target)
                elif sys.platform == "darwin":
                    subprocess.Popen(["open", target])
                else:
                    subprocess.Popen(["xdg-open", target])
                self._send(200, json.dumps({"ok": True,
                    "path": target.replace("\\", "/")}, ensure_ascii=False))
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "error": str(e)},
                                           ensure_ascii=False))
            return
        # ---------- low runner（v2.4）----------
        if u.path == "/api/run":
            try:
                length = int(self.headers.get("Content-Length", 0))
                obj = json.loads(self.rfile.read(length).decode("utf-8"))
                j = _lr_run(str(obj.get("mod", "")), str(obj.get("fn", "run")),
                            obj.get("data") or {}, obj.get("mdPath") or "")
                self._send(200, json.dumps(j, ensure_ascii=False),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(200, json.dumps({"ok": False, "error": str(e)},
                                           ensure_ascii=False),
                           "application/json; charset=utf-8")
            return
        if u.path == "/api/runs":
            try:
                if self.command == "POST":
                    length = int(self.headers.get("Content-Length", 0))
                    obj = json.loads(self.rfile.read(length).decode("utf-8"))
                    name = str(obj.get("name", "")).strip()
                    code = str(obj.get("code", ""))
                    if not _lr_valid_name(name):
                        self._send(200, json.dumps(
                            {"ok": False, "error": "名称不合法（仅字母数字下划线连字符点中文）"},
                            ensure_ascii=False),
                            "application/json; charset=utf-8")
                        return
                    with open(os.path.join(RUNS_DIR, name + ".py"), "w",
                              encoding="utf-8") as f:
                        f.write(code)
                    # 保存即依赖检测（v2.5：管理界面代码区显示缺哪些包
                    # + 安装命令；便携包无 pip，装包由用户自执行）
                    deps = _lr_check_deps(code)
                    self._send(200, json.dumps(
                        {"ok": True, "deps": deps}, ensure_ascii=False),
                        "application/json; charset=utf-8")
                    return
            except Exception as e:
                self._send(200, json.dumps({"ok": False, "error": str(e)},
                                           ensure_ascii=False),
                           "application/json; charset=utf-8")
            return
        if u.path == "/api/run-llm":
            try:
                length = int(self.headers.get("Content-Length", 0))
                obj = json.loads(self.rfile.read(length).decode("utf-8")) \
                    if length else {}
                client = _llm_from_request(obj)
                prompt = str(obj.get("prompt", ""))[:4000]
                if not prompt.strip():
                    self._send(200, json.dumps(
                        {"ok": False, "error": "需求描述为空"},
                        ensure_ascii=False),
                        "application/json; charset=utf-8")
                    return
                sample = str(obj.get("sample", ""))[:2000]
                sys_msg = _LR_LLM_SYS + (
                    "\n当前文档数据点样例：\n" + sample if sample else "")
                r = client.chat([{"role": "system", "content": sys_msg},
                                 {"role": "user", "content": prompt}])
                code, name, usage = _lr_parse_llm_output(r)
                # 空数据试跑闸（v3.1.1）：生成后按 run 契约空跑一遍；
                # 崩了把报错喂回模型重写一次（最多 1 轮），再崩则保留原稿
                # 并把试跑结论随响应返回——前端明示，人工查阅仍是最后闸门。
                trial = None
                retried = False
                fn = _lr_guess_fn(code)
                if fn:
                    trial = _lr_trial(code, fn)
                    if not trial["ok"]:
                        fix = (
                            "你上一版代码空数据试跑未通过，请修复后重新输出"
                            "完整两段（```python 代码 + ```text 用法说明），"
                            "输出契约不变。\n上一版代码：\n```python\n"
                            + code + "\n```\n试跑错误：" + trial["error"])
                        try:
                            r2 = client.chat([
                                {"role": "system", "content": sys_msg},
                                {"role": "user", "content": fix}])
                            code2, name2, usage2 = _lr_parse_llm_output(r2)
                            fn2 = _lr_guess_fn(code2)
                            if fn2:
                                trial2 = _lr_trial(code2, fn2)
                                if trial2["ok"]:
                                    code, name = code2, (name2 or name)
                                    if usage2:
                                        usage = usage2
                                    trial, retried = trial2, True
                        except Exception:
                            pass   # 重写轮自身失败：保留原稿与原试跑结论
                self._send(200, json.dumps(
                    {"ok": True, "code": code, "name": name, "usage": usage,
                     "trial": trial, "retried": retried},
                    ensure_ascii=False),
                    "application/json; charset=utf-8")
            except Exception as e:
                self._send(200, json.dumps({"ok": False, "error": str(e)},
                                           ensure_ascii=False),
                           "application/json; charset=utf-8")
            return
        if u.path == "/api/export-html":
            try:
                length = int(self.headers.get("Content-Length", 0))
                obj = json.loads(self.rfile.read(length).decode("utf-8"))
                html = build_standalone_html(obj.get("mdPath") or obj.get("path") or None,
                                              obj.get("bodyHtml", ""),
                                              obj.get("tsCss", ""),
                                              obj.get("page") or None,
                                              default_font=obj.get("defaultFont"))
                # 优先写到用户"另存为"所选路径；未提供时回退可写 runtime
                # （兼容老调用；商城包安装目录只读，不能落 HERE）
                out = obj.get("path") or os.path.join(RUNTIME_DIR, "document.html")
                _auto_write_guard(self.headers.get("X-MD-Automation") == "1", obj.get("path"))
                d = os.path.dirname(out)
                if d:
                    os.makedirs(d, exist_ok=True)
                with open(out, "w", encoding="utf-8") as f:
                    f.write(html)
                self._send(200, json.dumps({"ok": True, "path": out},
                                           ensure_ascii=False))
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "error": str(e)},
                                           ensure_ascii=False))
            return
        if u.path == "/api/export-docx":
            try:
                _ensure_docx_deps()
                import docx_export
                length = int(self.headers.get("Content-Length", 0))
                obj = json.loads(self.rfile.read(length).decode("utf-8"))
                data = docx_export.build_docx(obj.get("mdPath") or obj.get("path"),
                                              obj.get("bodyHtml", ""),
                                              obj.get("tsCss", ""),
                                              obj.get("page") or None,
                                              default_font=obj.get("defaultFont"))
                # 优先写到用户"另存为"所选路径；未提供时回退可写 runtime
                # （兼容老调用；商城包安装目录只读，不能落 HERE）
                out = obj.get("path") or os.path.join(RUNTIME_DIR, "document.docx")
                _auto_write_guard(self.headers.get("X-MD-Automation") == "1", obj.get("path"))
                d = os.path.dirname(out)
                if d:
                    os.makedirs(d, exist_ok=True)
                with open(out, "wb") as f:
                    f.write(data)
                self._send(200, json.dumps({"ok": True, "path": out},
                                           ensure_ascii=False))
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "error": str(e)},
                                           ensure_ascii=False))
            return
        if u.path == "/api/export-paged":
            try:
                length = int(self.headers.get("Content-Length", 0))
                obj = json.loads(self.rfile.read(length).decode("utf-8"))
                md_path = obj.get("path") or None
                body_html = obj.get("bodyHtml", "")
                ts_css = obj.get("tsCss", "")
                page_cfg = obj.get("cfg", {}) or {}
                # truePages 两种键位都认：老调用方放顶层，新前端放 cfg 内。
                # 只在 cfg 里取过（白名单）而前端放顶层，真值就静默丢失。
                if not page_cfg.get("truePages") and isinstance(
                        obj.get("truePages"), dict):
                    page_cfg = dict(page_cfg)
                    page_cfg["truePages"] = obj["truePages"]
                # v2.30.0 出片路径：mode=native 走原生 CSS 分页（前端默认值），
                # 缺省/其他值仍走 Paged.js——保证旧调用方与既有测试行为不变。
                mode = str(obj.get("mode") or "paged").lower()
                native = (mode == "native")
                # v2.40.0 镜像出片：一次性动作参数，不进 cfg（镜像不是排版设置，
                # 不持久化、不跨文档继承）。只对 native 分支有意义。
                mirror = bool(obj.get("mirror"))
                html = build_paged_html(md_path, body_html, ts_css, page_cfg,
                                        native=native,
                                        default_font=obj.get("defaultFont"),
                                        mirror=mirror)
                # /static/ 路由两级查找（HERE → RUNTIME_DIR），产物落可写
                # runtime 即可用 /static/<name> 取回——商城包安装目录只读
                # 镜像版必须独立文件名：两次请求共用同一个文件时，镜像预览
                # 开到一半再点普通导出会拿到被覆盖的那份（时序竞争）。
                if native:
                    name = ("document.print.mirror.html" if mirror
                            else "document.print.html")
                else:
                    name = "document.paged.html"
                with open(os.path.join(RUNTIME_DIR, name), "w", encoding="utf-8") as f:
                    f.write(html)
                self._send(200, json.dumps({"ok": True, "url": "/static/" + name},
                                           ensure_ascii=False))
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "error": str(e)},
                                           ensure_ascii=False))
            return
        if u.path == "/api/export":
            try:
                length = int(self.headers.get("Content-Length", 0))
                obj = json.loads(self.rfile.read(length).decode("utf-8"))
                name = obj.get("name", "")
                content = obj.get("content", "")
                if not re.match(r"^[A-Za-z0-9._-]+\.html$", name):
                    self._send(400, json.dumps({"ok": False, "error": "bad name"}, ensure_ascii=False))
                    return
                # 落可写 runtime（/static/ 两级查找能取回；商城包 HERE 只读）
                with open(os.path.join(RUNTIME_DIR, name), "w", encoding="utf-8") as f:
                    f.write(content)
                self._send(200, json.dumps({"ok": True, "url": "/static/" + name}, ensure_ascii=False))
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False))
            return
        if u.path == "/api/annotations":
            try:
                length = int(self.headers.get("Content-Length", 0))
                obj = json.loads(self.rfile.read(length).decode("utf-8"))
                p = obj.get("path", "")
                anns = obj.get("annotations", [])
                _auto_write_guard(self.headers.get("X-MD-Automation") == "1", p)
                if not p or not isinstance(anns, list):
                    self._send(400, json.dumps({"ok": False, "error": "bad payload"}, ensure_ascii=False))
                    return
                clean = []
                for a in anns:
                    if not isinstance(a, dict):
                        continue
                    clean.append({
                        "id": str(a.get("id", ""))[:64],
                        "text": str(a.get("text", ""))[:8000],
                        "note": str(a.get("note", ""))[:8000],
                        "created": a.get("created", 0),
                        "updated": a.get("updated", int(time.time())),
                    })
                if len(clean) > 2000:
                    clean = clean[:2000]
                apath = _annotations_path(p)
                try:
                    _save_json(apath, clean)
                except PermissionError:
                    self._send(500, json.dumps(
                        {"ok": False, "error": _DOC_RO_ERR},
                        ensure_ascii=False))
                    return
                if _smd is not None and _smd.is_smd(p):
                    # .smd：批注随包分发——写解包目录后增量追加进包，
                    # 否则包内 annotations.json 停留在旧版（仅存于临时目录）
                    try:
                        _smd.save_from_dir(p, os.path.dirname(os.path.dirname(apath)))
                    except Exception as e:
                        self._send(500, json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False))
                        return
                self._send(200, json.dumps({"ok": True, "count": len(clean)}, ensure_ascii=False),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False))
            return
        if u.path == "/api/llm-config":
            try:
                length = int(self.headers.get("Content-Length", 0))
                obj = json.loads(self.rfile.read(length).decode("utf-8"))
                cfg = obj.get("config")
                if not isinstance(cfg, dict):
                    self._send(400, json.dumps({"ok": False, "error": "bad payload"}, ensure_ascii=False))
                    return
                merged = _norm_llm_config(cfg)
                settings = _load_json(SETTINGS_PATH, {})
                if not isinstance(settings, dict):
                    settings = {}
                settings["llm"] = merged
                rag_cfg = obj.get("rag")          # 同一保存动作可捎带 RAG 段
                if isinstance(rag_cfg, dict):
                    settings["rag"] = _norm_rag_config(rag_cfg)
                _save_json(SETTINGS_PATH, settings)
                self._send(200, json.dumps({"ok": True, "config": merged,
                                            "rag": settings.get("rag", _rag_saved_config())},
                                           ensure_ascii=False),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False))
            return
        # ---- LLM 动作路由：业务性失败（连不上/没模型）一律 200 + ok:false，前端统一读 error ----
        if u.path in ("/api/llm-models", "/api/llm-test", "/api/annotate", "/api/rewrite"):
            try:
                length = int(self.headers.get("Content-Length", 0))
                obj = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            except Exception as e:
                self._send(200, json.dumps({"ok": False, "error": "请求体解析失败: %s" % e},
                                           ensure_ascii=False), "application/json; charset=utf-8")
                return
            try:
                client = _llm_from_request(obj)
                if u.path == "/api/llm-models":
                    models = client.list_models()
                    self._send(200, json.dumps({"ok": True, "models": models}, ensure_ascii=False),
                               "application/json; charset=utf-8")
                    return
                if u.path == "/api/llm-test":
                    ok, msg = client.test_connection()
                    self._send(200, json.dumps({"ok": ok, "message": msg}, ensure_ascii=False),
                               "application/json; charset=utf-8")
                    return
                text = str(obj.get("text", ""))[:30000]
                if not text.strip():
                    self._send(200, json.dumps({"ok": False, "error": "选区内容为空"}, ensure_ascii=False),
                               "application/json; charset=utf-8")
                    return
                if client.backend in ("ollama", "openai") and not client.model:
                    self._send(200, json.dumps({"ok": False,
                                                "error": "该后端需先在 LLM 设置中选择模型"},
                                               ensure_ascii=False), "application/json; charset=utf-8")
                    return
                # 联网查询开启时：先搜索 → 资料拼 prompt → LLM；失败静默降级纯模型
                ws_cfg = _llm_config_from_request(obj).get("web_search") or {}
                ws_flag = "off"
                ws_ctx = ""
                if ws_cfg.get("enabled"):
                    if _ws_mod is None:
                        ws_flag = "degraded"
                    else:
                        sr = _ws_mod.WebSearch(ws_cfg).search(text[:200])
                        if sr.get("success") and sr.get("results"):
                            ws_flag = "ok"
                            ws_ctx = _ws_mod.format_results(sr["results"])
                        else:
                            ws_flag = "degraded"
                is_ann = (u.path == "/api/annotate")
                if ws_flag == "ok":
                    sysp = (_WS_SYS_EXPLAIN if is_ann else _WS_SYS_POLISH) % ws_ctx
                    result = client.chat([{"role": "system", "content": sysp},
                                          {"role": "user", "content": text}])
                else:
                    result = client.explain(text) if is_ann else client.polish(text)
                payload = {"ok": True, "web_search": ws_flag}
                payload["note" if is_ann else "text"] = result
                self._send(200, json.dumps(payload, ensure_ascii=False),
                           "application/json; charset=utf-8")
            except _LLM_ERR as e:
                self._send(200, json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False))
            return
        # ---- RAG 启停：手动管理（编辑器退出不联动停，仅按钮触发） ----
        if u.path in ("/api/rag/start", "/api/rag/stop"):
            try:
                length = int(self.headers.get("Content-Length", 0))
                obj = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            except Exception:
                obj = {}
            try:
                if u.path == "/api/rag/start":
                    path = str(obj.get("path", "")).strip()
                    if not path or not os.path.isdir(path):
                        self._send(200, json.dumps(
                            {"ok": False, "error": "rag-assistant 路径无效或不存在，请检查 AI 设置中的路径"},
                            ensure_ascii=False), "application/json; charset=utf-8")
                        return
                    ok, msg = _rag_start_async(path)
                    self._send(200, json.dumps(
                        {"ok": ok, "message": msg if ok else "", "error": "" if ok else msg},
                        ensure_ascii=False), "application/json; charset=utf-8")
                else:
                    alive = _rag_stop()
                    if alive:
                        self._send(200, json.dumps(
                            {"ok": False, "error": "RAG 带看护自动重启（停止后端口仍存活），请在其运行窗口手动退出"},
                            ensure_ascii=False), "application/json; charset=utf-8")
                    else:
                        self._send(200, json.dumps(
                            {"ok": True, "message": "RAG 服务已停止", "kbs": []},
                            ensure_ascii=False), "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False))
            return
        # ---- RAG 检索增强润色/解释：query 拿上下文 → 拼 prompt → 走 LLM ----
        if u.path in ("/api/rag/annotate", "/api/rag/rewrite"):
            try:
                length = int(self.headers.get("Content-Length", 0))
                obj = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            except Exception as e:
                self._send(200, json.dumps({"ok": False, "error": "请求体解析失败: %s" % e},
                                           ensure_ascii=False), "application/json; charset=utf-8")
                return
            try:
                if _ragc is None:
                    raise _LLM_ERR("rag_client.py 加载失败，详见 runtime/_ragc.err")
                client = _llm_from_request(obj)
                text = str(obj.get("text", ""))[:30000]
                if not text.strip():
                    self._send(200, json.dumps({"ok": False, "error": "选区内容为空"},
                                               ensure_ascii=False),
                               "application/json; charset=utf-8")
                    return
                if client.backend in ("ollama", "openai") and not client.model:
                    self._send(200, json.dumps(
                        {"ok": False, "error": "该后端需先在 LLM 设置中选择模型"},
                        ensure_ascii=False), "application/json; charset=utf-8")
                    return
                rag_cfg = _rag_from_request(obj)
                try:
                    # 检索 query 用选中文本截断（embedding 输入不宜过长）
                    hit = _ragc.RAGClient().query(rag_cfg["kb"], text[:2000], top_k=5)
                except _ragc.RAGClientError as e:
                    raise _LLM_ERR("RAG 检索失败（服务可能未启动，可在 AI 设置中启动）：%s" % e)
                if not hit.get("has_context"):
                    raise _LLM_ERR("知识库未检索到相关内容（可稍后重试，或在 AI 设置中更换知识库）")
                sysp = (_RAG_SYS_POLISH if u.path == "/api/rag/rewrite"
                        else _RAG_SYS_EXPLAIN) % (hit.get("context") or "")
                result = client.chat([{"role": "system", "content": sysp},
                                      {"role": "user", "content": text}])
                if u.path == "/api/rag/annotate":
                    self._send(200, json.dumps({"ok": True, "note": result}, ensure_ascii=False),
                               "application/json; charset=utf-8")
                else:
                    self._send(200, json.dumps({"ok": True, "text": result}, ensure_ascii=False),
                               "application/json; charset=utf-8")
            except _LLM_ERR as e:
                self._send(200, json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False))
            return
        if u.path == "/api/fig-save":
            # 图表另存为（v2.29.0）：前端先用 /api/pick-save 取到用户路径，这里只写字节。
            # 不用 <a download>：内嵌窗口是 pywebview，ALLOW_DOWNLOADS 默认 False，
            # on_download_starting 直接 args.Cancel = True —— 点「另存为 SVG」等于什么都没发生。
            try:
                length = int(self.headers.get("Content-Length", 0))
                obj = json.loads(self.rfile.read(length).decode("utf-8"))
                path = (obj.get("path") or "").strip()
                _auto_write_guard(self.headers.get("X-MD-Automation") == "1", path)
                kind = (obj.get("kind") or "").strip().lower()
                if not path:
                    self._send(400, json.dumps({"ok": False, "error": "缺少路径"},
                                               ensure_ascii=False))
                    return
                parent = os.path.dirname(path) or "."
                if not os.path.isdir(parent):
                    self._send(400, json.dumps({"ok": False, "error": "目录不存在"},
                                               ensure_ascii=False))
                    return
                if kind == "png":
                    data = base64.b64decode(
                        (obj.get("dataUrl") or "").split(",", 1)[-1])
                else:
                    data = (obj.get("text") or "").encode("utf-8")
                if not data:
                    self._send(400, json.dumps({"ok": False, "error": "内容为空"},
                                               ensure_ascii=False))
                    return
                tmp = path + ".part"
                with open(tmp, "wb") as f:
                    f.write(data)
                    f.flush()
                    os.fsync(f.fileno())
                _replace_retry(tmp, path)
                self._send(200, json.dumps({"ok": True, "path": path,
                                            "bytes": len(data)},
                                           ensure_ascii=False))
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "error": str(e)},
                                           ensure_ascii=False))
            return
        self._send(404, "not found")

    def log_message(self, *a):  # 静默
        pass


class Server(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True)
        self.httpd = ReuseTCPServer(("127.0.0.1", PORT), Handler)

    def run(self):
        self.httpd.serve_forever()

    def stop(self):
        try:
            self.httpd.shutdown()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# 系统托盘（纯 ctypes，无 pystray）
# ---------------------------------------------------------------------------
def build_tray(server):
    import ctypes
    from ctypes import wintypes

    # 部分 ctypes 分发版未导出指针宽类型，这里显式定义（Win64）
    LRESULT = ctypes.c_longlong
    UINT_PTR = ctypes.c_ulonglong

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)

    WM_TRAY = 0x0400 + 1
    WM_COMMAND = 0x0111
    WM_DESTROY = 0x0002
    WM_RBUTTONUP = 0x0205
    WM_LBUTTONUP = 0x0202

    NIF_MESSAGE = 0x1
    NIF_ICON = 0x2
    NIF_TIP = 0x4
    NIM_ADD = 0x0
    NIM_DELETE = 0x1

    user32.EnumWindows.restype = wintypes.BOOL
    _ENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = [_ENUMPROC, wintypes.LPARAM]
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.PostMessageW.argtypes = [wintypes.HWND, ctypes.c_uint,
                                    wintypes.WPARAM, wintypes.LPARAM]

    TPM_RIGHTBUTTON = 0x0002
    TPM_RETURNCMD = 0x0100

    MF_STRING = 0x0000
    IDI_APPLICATION = 32512
    ID_TRAY = 1
    ID_NEW = 1001
    ID_EXIT = 1002

    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT,
                                 wintypes.WPARAM, wintypes.LPARAM)

    class POINT(ctypes.Structure):
        _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

    class MSG(ctypes.Structure):
        _fields_ = [
            ("hwnd", wintypes.HWND), ("message", wintypes.UINT),
            ("wParam", wintypes.WPARAM), ("lParam", wintypes.LPARAM),
            ("time", wintypes.DWORD), ("pt", POINT),
        ]

    class WNDCLASSEXW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.UINT), ("style", wintypes.UINT),
            ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE),
            ("hIcon", wintypes.HICON), ("hCursor", wintypes.HANDLE),
            ("hbrBackground", wintypes.HANDLE), ("lpszMenuName", wintypes.LPCWSTR),
            ("lpszClassName", wintypes.LPCWSTR), ("hIconSm", wintypes.HICON),
        ]

    class NOTIFYICONDATAW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD), ("hWnd", wintypes.HWND),
            ("uID", wintypes.UINT), ("uFlags", wintypes.UINT),
            ("uCallbackMessage", wintypes.UINT), ("hIcon", wintypes.HICON),
            ("szTip", wintypes.WCHAR * 128), ("dwState", wintypes.DWORD),
            ("dwStateMask", wintypes.DWORD), ("szInfo", wintypes.WCHAR * 256),
            ("uVersion", wintypes.UINT), ("szInfoTitle", wintypes.WCHAR * 64),
            ("dwInfoFlags", wintypes.DWORD), ("guidItem", ctypes.c_char * 16),
            ("hBalloonIcon", wintypes.HICON),
        ]

    user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
    user32.RegisterClassExW.restype = wintypes.ATOM
    user32.CreateWindowExW.argtypes = [
        wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.DefWindowProcW.restype = LRESULT
    user32.LoadIconW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR]
    user32.LoadIconW.restype = wintypes.HICON
    user32.DestroyWindow.argtypes = [wintypes.HWND]
    user32.DestroyWindow.restype = wintypes.BOOL
    user32.PostQuitMessage.argtypes = [ctypes.c_int]
    user32.PostQuitMessage.restype = None
    user32.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
    user32.GetCursorPos.restype = wintypes.BOOL
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL
    user32.CreatePopupMenu.restype = wintypes.HMENU
    user32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, UINT_PTR, wintypes.LPCWSTR]
    user32.AppendMenuW.restype = wintypes.BOOL
    user32.TrackPopupMenu.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND, wintypes.LPCVOID]
    user32.TrackPopupMenu.restype = wintypes.BOOL
    user32.DestroyMenu.argtypes = [wintypes.HMENU]
    user32.DestroyMenu.restype = wintypes.BOOL
    user32.GetMessageW.argtypes = [ctypes.POINTER(MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
    user32.GetMessageW.restype = LRESULT
    user32.TranslateMessage.argtypes = [ctypes.POINTER(MSG)]
    user32.TranslateMessage.restype = wintypes.BOOL
    user32.DispatchMessageW.argtypes = [ctypes.POINTER(MSG)]
    user32.DispatchMessageW.restype = LRESULT
    shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
    shell32.Shell_NotifyIconW.restype = wintypes.BOOL
    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel32.GetModuleHandleW.restype = wintypes.HINSTANCE

    hinst = kernel32.GetModuleHandleW(None)
    # 资源 ID 按 Windows 约定以 (LPWSTR)(UINT_PTR)id 形式传入
    # 托盘图标：优先用工具自带 md-editor.ico，取不到才退回系统默认
    hicon = None
    _ico = os.path.join(HERE, "md-editor.ico")
    try:
        if os.path.exists(_ico):
            user32.LoadImageW.restype = wintypes.HANDLE
            user32.LoadImageW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR,
                                          ctypes.c_uint, ctypes.c_int,
                                          ctypes.c_int, ctypes.c_uint]
            hicon = user32.LoadImageW(None, _ico, 1, 16, 16, 0x10)
    except Exception:
        hicon = None
    if not hicon:
        hicon = user32.LoadIconW(0, ctypes.c_wchar_p(IDI_APPLICATION))

    class Tray:
        def __init__(self):
            self.hwnd = None
            self._wndproc = None  # 防止回调被 GC

        def wndproc(self, hwnd, msg, wparam, lparam):
            if msg == WM_TRAY and lparam == WM_LBUTTONUP:
                self.toggle_editor()
                return 0
            if msg == WM_TRAY and lparam == WM_RBUTTONUP:
                self.show_menu()
                return 0
            if msg == WM_DESTROY:
                user32.PostQuitMessage(0)
                return 0
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        def find_editor_windows(self):
            found = []
            _ENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND,
                                           wintypes.LPARAM)

            def cb(h, l):
                try:
                    if not user32.IsWindowVisible(h):
                        return True
                    n = user32.GetWindowTextLengthW(h)
                    if n > 0:
                        buf = ctypes.create_unicode_buffer(n + 1)
                        user32.GetWindowTextW(h, buf, n + 1)
                        if ("MDEditor" in buf.value
                                or "Markdown 编辑器" in buf.value):
                            found.append(h)
                except Exception:
                    pass
                return True

            try:
                user32.EnumWindows(_ENUMPROC(cb), 0)
            except Exception:
                pass
            return found

        def toggle_editor(self):
            wins = self.find_editor_windows()
            if not wins:
                webbrowser.open("http://127.0.0.1:%d/" % PORT)
                return
            h = wins[0]
            try:
                if user32.IsIconic(h):
                    user32.ShowWindow(h, 9)          # SW_RESTORE
                    user32.SetForegroundWindow(h)
                elif user32.GetForegroundWindow() == h:
                    user32.ShowWindow(h, 6)          # SW_MINIMIZE
                else:
                    user32.SetForegroundWindow(h)    # 前置已开窗口
            except Exception:
                pass

        def show_menu(self):
            hmenu = user32.CreatePopupMenu()
            user32.AppendMenuW(hmenu, MF_STRING, ID_NEW, "新建空白文档")
            user32.AppendMenuW(hmenu, MF_STRING, ID_EXIT, "退出")
            pt = POINT()
            user32.GetCursorPos(ctypes.byref(pt))
            user32.SetForegroundWindow(self.hwnd)
            cmd = user32.TrackPopupMenu(hmenu, TPM_RIGHTBUTTON | TPM_RETURNCMD,
                                       pt.x, pt.y, 0, self.hwnd, None)
            user32.DestroyMenu(hmenu)
            if cmd == ID_NEW:
                webbrowser.open("http://127.0.0.1:%d/" % PORT)
            elif cmd == ID_EXIT:
                self.quit()

        def quit(self):
            # 关闭编辑器窗口（“退出”= 整个应用都关掉）
            for h in self.find_editor_windows():
                try:
                    user32.PostMessageW(h, 0x0010, 0, 0)  # WM_CLOSE
                except Exception:
                    pass
            time.sleep(0.25)
            nid = NOTIFYICONDATAW()
            nid.cbSize = ctypes.sizeof(nid)
            nid.hWnd = self.hwnd
            nid.uID = ID_TRAY
            shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))
            try:
                server.stop()
            except Exception:
                pass
            user32.PostQuitMessage(0)

        def run(self):
            self._wndproc = WNDPROC(self.wndproc)
            cls = WNDCLASSEXW()
            cls.cbSize = ctypes.sizeof(cls)
            cls.lpfnWndProc = self._wndproc
            cls.hInstance = hinst
            cls.lpszClassName = "MDViewerTrayWnd"
            atom = user32.RegisterClassExW(ctypes.byref(cls))
            if not atom:
                raise ctypes.WinError(ctypes.get_last_error())
            self.hwnd = user32.CreateWindowExW(
                0, "MDViewerTrayWnd", None, 0, 0, 0, 0, 0,
                None, None, hinst, None)
            if not self.hwnd:
                raise ctypes.WinError(ctypes.get_last_error())
            nid = NOTIFYICONDATAW()
            nid.cbSize = ctypes.sizeof(nid)
            nid.hWnd = self.hwnd
            nid.uID = ID_TRAY
            nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
            nid.uCallbackMessage = WM_TRAY
            nid.hIcon = hicon
            nid.szTip = "Markdown 编辑器"
            if not shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid)):
                raise ctypes.WinError(ctypes.get_last_error())
            msg = MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))

    Tray().run()




# ---------------------------------------------------------------------------
# 分页导出组装（py 全权负责；前端只提交渲染好的 body 与排版 CSS）
# ---------------------------------------------------------------------------
PAGED_PAGE_BOX = {"bc": "@bottom-center", "br": "@bottom-right", "bl": "@bottom-left",
                  "tc": "@top-center", "tr": "@top-right"}

# 命名纸张的纵向高度（mm，portrait）——用于推导图片版面 max-height
PAPER_H_MM = {"A0": 1189, "A1": 841, "A2": 594, "A3": 420, "A4": 297, "A5": 210,
              "B0": 1414, "B1": 1000, "B2": 707, "B3": 500, "B4": 353, "B5": 250,
              "Letter": 279.4, "Legal": 355.6, "Ledger": 431.8}
PAPER_W_MM = {"A0": 841, "A1": 594, "A2": 420, "A3": 297, "A4": 210, "A5": 148,
              "B0": 1000, "B1": 707, "B2": 500, "B3": 353, "B4": 250, "B5": 176,
              "Letter": 215.9, "Legal": 215.9, "Ledger": 279.4}

# 分页导出基础正文样式（镜像编辑器预览 .markdown-body；固定色值——
# 导出文档里 CSS 变量未定义，不能直接搬预览样式；排版规范借鉴
# Cogito_Scribit STYLE_GUIDE 一章（表格）与十一章（版面缩放纪律））：
#   * border-box / pre pre-wrap+anywhere / code anywhere（十一章 print 硬约束）
#   * 表格 width:100% + table-layout:auto + th/td 细边框 keep-all+anywhere（1.1）
#   * thead 跨页自动重复表头 + tr/li break-inside:avoid（表格切分行不腰斩）
#   * 引用编号索引表（表头=编号|引用|出处）ref-table 固定列宽 8%/47%/45%（1.2）
# v2.10 图题/表题基础样式：与 markdown-editor.html 预览同口径。打印（paged）
# 与导出 HTML 的模板 CSS 是独立拷贝，此前一条 .mde-fig 规则都没有——
# t/b（flex-direction:column-reverse）、{N} 宽度（width:var(--figw)）、
# s 间距（calc × --figgap/--tabgap）、w 裁剪（nowrap+ellipsis）在打印件里
# 全部丢失（题注恒显示在图下方）。克隆保留 class 与内联 style（--figw 等
# 自定义属性随元素带过来），模板里有规则即可完整还原。
FIGCAP_BASE_CSS = """
.markdown-body figure.mde-fig{margin:.9em 0;max-width:100%;width:var(--figw,auto);break-inside:avoid;}
.markdown-body figure.mde-fig[data-fig-side="t"]{display:flex;flex-direction:column-reverse;align-items:flex-start;}
.markdown-body figure.mde-fig>img{max-width:100%;height:auto;margin:0;}
.markdown-body figure.mde-fig>.diagram{width:100%;max-width:100%;margin:0;}
.markdown-body figcaption.mde-figcap{width:100%;max-width:100%;overflow:hidden;font-size:.92em;line-height:1.5;}
.markdown-body figure.mde-fig[data-fig-side="b"]>figcaption{margin-top:calc(1em * var(--figgap,.3));}
.markdown-body figure.mde-fig[data-fig-side="t"]>figcaption{margin-bottom:calc(1em * var(--figgap,.3));}
/* v2.26.4 长图切片 figure 改走普通块级流（side="ts"，由 _deflex_sliced_figures
   改写）：side="t" 的 flex column-reverse 是给**单图**题注翻面用的，切片后
   figure 里有整串条带 img——column-reverse 会把条带视觉顺序整串倒过来，且
   flex 容器在 Paged.js 里不可跨页分裂（塞不进一页就溢出渗漏：大空白+叠印）。
   ts = 块级流 + 题注 DOM 前置（改写时 figcaption 移到第一条条带之前）+
   break-inside:auto（figure 本体可断页，断点落在条带之间，条带自身仍 avoid）。 */
.markdown-body figure.mde-fig[data-fig-side="ts"]{display:block;break-inside:auto;}
.markdown-body figure.mde-fig[data-fig-side="ts"]>figcaption{margin-bottom:calc(1em * var(--figgap,.3));}
.markdown-body figure.mde-fig[data-fig-mode="w"]>figcaption{white-space:nowrap;text-overflow:ellipsis;}
.markdown-body .mde-tblwrap{margin:.9em 0;}
.markdown-body .mde-tabcap{font-size:.92em;line-height:1.5;overflow:hidden;}
.markdown-body .mde-tblwrap[data-tab-side="t"]>.mde-tabcap{margin-bottom:calc(1em * var(--tabgap,.3));}
.markdown-body .mde-tblwrap[data-tab-side="b"]>.mde-tabcap{margin-top:calc(1em * var(--tabgap,.3));}
.markdown-body .mde-cnum{margin-right:.35em;}
.markdown-body .fill-col figure.mde-fig{width:auto !important;margin:0;}
/* v2.13.2 @@ blank{n} 硬控段间空白：高度由元素内联 style 给（calc(n * 行高)），
   这里只锁「不叠加」——相邻块 margin 归零，实际空白恰为 n 行，并压过排版
   面板的全局段间距。--mde-lh 是行高的单一来源，与编辑器预览同值。
   一份规则两路共用：分页导出（拼在 PAGED_BASE_CSS 之后）与 HTML 导出（__FIGCAP__）。 */
.markdown-body{--mde-lh:1.7;}
.markdown-body [data-blank]{margin:0 !important;padding:0;border:0;overflow:hidden;break-inside:avoid;}
.markdown-body *:has(+ [data-blank]){margin-bottom:0 !important;}
.markdown-body [data-blank] + *{margin-top:0 !important;}
/* v2.43.0 @@ blank{break}：就地断页。零高度 div 上挂 break-before 即足——
   原生打印引擎实测：断点在第 8 段后 → 3 页且无空白页；两个连写 → 多一页
   空白（插空白页的用法）；断点正好压在自然分页点 → 合并，不空页。
   不产生 page-region，所以页码不换体系（页码按 .page-region 逐区算）。
   **选择器只认 data-blank、不挂 .mde-blank**：HTML 导出走 inlineStylesInto
   会 removeAttribute("class")，挂 class 的规则在那条路径打不中（v2.42.0 的
   [data-fa] 同一个坑）；属性选择器在打印（保留 class）与导出（只剩 data）两路都通。
   编辑器预览里的「分页」虚线标记不在产物里：那条规则锚的是 #preview。 */
.markdown-body [data-blank="break"]{break-before:page;}
"""

def _quote_css(bd="#4a6cf7", bg="#f5f7ff", radius=None,
               margin="1em 0", color=None, first="border"):
    """引用块 CSS 声明的唯一生成入口。返回**不含选择器、不含花括号**的声明串。

    P0 阶段只有 bar 一档，所以没有 style 参数——多加一个就是提前把 P1 的形状
    焊死在 P0 上。P1 会在这里长出 style/bd/bg 三参。

    first 只控制**属性的书写顺序**，不改变任何语义：
      "border" → border-left;background;padding;margin   导出模板口径
      "margin" → margin;padding;border-left;background   分页 PAGED_BASE_CSS 口径
    留这个参数的唯一原因：P0 的验收判据是"导出件与 v2.41.0 逐字节一致"。
    CSS 属性换序虽无语义差别，但 PDF 内部字节会变、判据当场失效。
    P1 统一口径后可删。

    结尾带分号，与 P0 之前的字面量逐字节对齐（旧串都是 `...;}` 收尾）。

    color 只有预览侧用到（.markdown-body blockquote 带 color:var(--text)），
    导出两路都不传。
    """
    if first == "margin":
        parts = ["margin:%s" % margin, "padding:.4em 1em",
                 "border-left:3px solid %s" % bd, "background:%s" % bg]
    else:
        parts = ["border-left:3px solid %s" % bd, "background:%s" % bg,
                 "padding:.4em 1em", "margin:%s" % margin]
    if radius:
        parts.append("border-radius:%s" % radius)
    if color:
        parts.append("color:%s" % color)
    return ";".join(parts) + ";"


PAGED_BASE_CSS = """
*{box-sizing:border-box;}
/* font-family/font-size 必须与预览 body 基准逐字一致（--sans 链 + 15px）：
   打印侧漏任何一项浏览器都回落默认（serif=Times/16px），英文数字宽度
   变化 → 换行数变化 → 表格/段落行高爆炸，分页虚线的预览几何对照整层
   漂移（2026-11-02 校准实测：字体回落致速查表 871→1173px）。面板设置了
   字体字号档时由 tsCss !important 覆盖，互不干扰。默认字体零指定：
   纯系统回落，产品不点名任何字体（微软雅黑系方正版权），与预览 --sans
   同步维护。 */
.markdown-body{color:#222;font-family:-apple-system,BlinkMacSystemFont,sans-serif;font-size:15px;line-height:1.7;word-wrap:break-word;}
.markdown-body h1,.markdown-body h2,.markdown-body h3,.markdown-body h4,.markdown-body h5,.markdown-body h6{line-height:1.35;margin:1.4em 0 .6em;font-weight:650;}
.markdown-body h1{font-size:1.9em;border-bottom:1px solid #ddd;padding-bottom:.3em;}
.markdown-body h2{font-size:1.5em;border-bottom:1px solid #ddd;padding-bottom:.25em;}
.markdown-body h3{font-size:1.25em;}
.markdown-body h4{font-size:1.08em;}
.markdown-body p{margin:.85em 0;}
/* v2.33.0 @@ begin font：块级临时字体/字号（产物侧）。
   排版面板（tsCss）给每个元素写了 font-family/font-size 且带 !important，
   特异性 (0,1,1)；这里的 `.markdown-body .mde-font[data-ff] :is(...)` 是
   (0,3,1)，靠特异性压过去，与 tsCss 的插入顺序无关。
   :is() 里的集合与预览 TS_MAP 同源，漏一类就等于漏一类。 */
.markdown-body .mde-font[data-ff] :is(p,h1,h2,h3,h4,h5,h6,blockquote,li,table,pre,code,figcaption,td,th,.mde-tabcap){font-family:var(--mff) !important;}
.markdown-body .mde-font[data-ffw] :is(p,h1,h2,h3,h4,h5,h6,blockquote,li,table,pre,code,figcaption,td,th,.mde-tabcap){font-weight:var(--mff-w) !important;}
.markdown-body .mde-font[data-ffi] :is(p,h1,h2,h3,h4,h5,h6,blockquote,li,table,pre,code,figcaption,td,th,.mde-tabcap){font-style:italic !important;}
.markdown-body .mde-font[data-fs] :is(p,h1,h2,h3,h4,h5,h6,blockquote,li,table,pre,code,figcaption,td,th,.mde-tabcap){font-size:var(--mfs) !important;}
/* v2.41.0 块级对齐（font{… l|r|c|j}）。选择器只认 data-fa、**不挂 .mde-font**：
   打印/分页路径保留 class，而 HTML 导出走 inlineStylesInto 会 removeAttribute
   ("class")、只留 data 属性与内联 style——挂 class 的规则在那条路径上打不中。
   集合与预览同源、同样不含表格与代码：表格单元格自己的 text-align:left
   一旦被右对齐吃掉，整张表就歪。 */
.markdown-body [data-fa] :is(p,h1,h2,h3,h4,h5,h6,blockquote,li,figcaption,.mde-tabcap){text-align:var(--mfa) !important;}
.markdown-body a{color:#4a6cf7;text-decoration:none;}
.markdown-body strong{font-weight:700;}
.markdown-body em{font-style:italic;}
.markdown-body del{opacity:.6;}
.markdown-body code{font-family:Consolas,monospace;font-size:.88em;background:#f4f4f4;padding:.15em .4em;border-radius:5px;overflow-wrap:anywhere;}
.markdown-body pre{background:#f4f4f4;border:1px solid #ddd;border-radius:6px;padding:14px 16px;margin:.9em 0;white-space:pre-wrap !important;overflow-wrap:anywhere !important;}
.markdown-body pre code{background:none;padding:0;font-size:.85em;line-height:1.6;}
.markdown-body blockquote{margin:.9em 0;padding:.4em 1em;border-left:3px solid #4a6cf7;background:#f5f7ff;border-radius:0 6px 6px 0;}
.markdown-body blockquote p{margin:.4em 0;}
.markdown-body ul,.markdown-body ol{margin:.7em 0;padding-left:1.6em;}
.markdown-body li{margin:.3em 0;break-inside:avoid;}
.markdown-body li.u-solid{list-style-type:disc;}
.markdown-body li.u-hollow{list-style-type:circle;}
.markdown-body li.task{list-style:none;margin-left:-1.4em;}
.markdown-body li.task input{margin-right:.5em;vertical-align:middle;}
.markdown-body hr{border:none;border-top:1px solid #ddd;margin:1.6em 0;}
.markdown-body table{border-collapse:collapse;margin:1em 0;width:100%;table-layout:auto;font-size:.93em;break-inside:auto;}
.markdown-body thead{display:table-header-group;}
.markdown-body tr{break-inside:avoid;}
.markdown-body th,.markdown-body td{border:1px solid #bbb;padding:7px 12px;text-align:left;overflow-wrap:anywhere;}
.markdown-body th{background:#f0f2f6;font-weight:650;}
.markdown-body img{display:block;margin:0 auto;max-width:100%;max-height:__IMGMAXH__mm;break-inside:avoid;}
.markdown-body p:has(>img){margin:0;text-indent:0 !important;}
.markdown-body p:has(>img[data-img-align="center"]){text-align:center !important;}
.markdown-body p:has(>img[data-img-align="left"]){text-align:left !important;}
.markdown-body p:has(>img[data-img-align="right"]){text-align:right !important;}
.markdown-body .diagram[data-diagram-align="center"]{margin-left:auto;margin-right:auto;}
.markdown-body .diagram[data-diagram-align="right"]{margin-left:auto;}
.markdown-body .diagram[data-diagram-align="left"]{margin-right:auto;}
/* v2.29.3 代码作图容器与 svg 尺寸口径（与预览 .diagram 同一条规则）。
   此前打印模板里**一条 .diagram 基础样式都没有**，只有上面三条对齐规则：
     · graphviz 输出 width="490pt"、wavedrom width="400"，没有 max-width
       约束，纸面上按固有宽度铺开——实测 dot 图 172.9mm 溢出版心 87mm 容器；
     · mermaid 靠自身内联 max-width 缩到 281px，vega 靠 307px 固定宽；
   四张图在纸上四套尺寸，看起来「缩放规律乱」。现统一为：容器宽 =
   版心×{N}%（不写 100%），svg 宽 = 容器内容宽、高按 viewBox 等比。
   为何 !important：mermaid 把 max-width 写在 svg 的 style 上（内联），
   普通规则压不住；四引擎输出均带 viewBox，等比缩放不变形。 */
.markdown-body .diagram{margin:.9em 0;text-align:center;overflow:hidden;border:1px solid #ddd;border-radius:6px;padding:10px;background:#f8f9fb;break-inside:avoid;}
.markdown-body .diagram svg{width:100% !important;max-width:100% !important;height:auto !important;display:block;margin:0 auto;}
/* WaveDrom 的 svg 在 div#wd-N 里、vega 在 div.mde-vega-host 里，故用后代选择器 */
.markdown-body .diagram .mde-fig-acts svg{width:14px !important;height:14px !important;display:inline-block !important;}
.markdown-body .fill-row{display:flex;gap:1em;margin:.6em 0;break-inside:avoid;}
.markdown-body .fill-col{min-width:0;}
/* v2.13 @@ begin full 独占一页块：前后强制分页 + 撑满页心（__PAGECH__ =
   纸高-上下边距-1mm 舍入余量），flex 纵向按 data-full-pos 垂直定位；
   左右不定位——块内元素按排版面板既有对齐档走 */
.markdown-body .full-page{break-before:page;break-after:page;height:__PAGECH__mm;display:flex;flex-direction:column;justify-content:center;width:100%;}
.markdown-body .full-page[data-full-pos="t"]{justify-content:flex-start;}
.markdown-body .full-page[data-full-pos="b"]{justify-content:flex-end;}
/* v2.26.6 full 背景图：页盒衬底须强制打印背景色（print-color-adjust 可继承，
   否则 Chromium 打印默认 economy 丢背景，无论用户是否勾「背景图形」） */
.pagedjs_page{print-color-adjust:exact;-webkit-print-color-adjust:exact;}
.markdown-body .fill-col img{width:100% !important;height:auto;}
.markdown-body .fill-col table img{width:auto !important;max-width:100% !important;height:auto;}
.markdown-body .fill-col .diagram{width:100% !important;}
.markdown-body .fill-col .diagram svg{max-width:100%;height:auto;}
.markdown-body table.ref-table{table-layout:fixed;}
.markdown-body table.ref-table th:nth-child(1),.markdown-body table.ref-table td:nth-child(1){width:8%;}
.markdown-body table.ref-table th:nth-child(2),.markdown-body table.ref-table td:nth-child(2){width:47%;}
.markdown-body table.ref-table th:nth-child(3),.markdown-body table.ref-table td:nth-child(3){width:45%;}
"""

# ---------- 超高长图切片（导出渲染期产物，源资产 SSOT 不动） ----------
# 规则：渲染高 ≤ 版心的图整图原子一页；高 > 版心的长截图按小条带竖切
#      渲染高按【实际落地宽度】折算——分栏内的图以栏宽为基准，不按满版心。
# 续排（像表格跨页一样流入剩余空间），条带渲染高 = 版心高/3（3 条正好满页）。
# 切点吸附静默行（截图里的空白行/段间距），不切断文字行、不重叠不遗漏。
# 切片落 RUNTIME_DIR/_slice/<sha1>/（可写 runtime；商城包只读安装位也能写），同字节图幂等复用；PIL 缺失或读图失败原样保留（fail-closed）。
_SLICE_SNAP_MM = 8.0  # 切点吸附搜索窗口（半宽）


# ---------- 分栏上下文宽度（长图切片判定用） ----------
# 分栏内的图片宽度由 CSS（.fill-col img{width:100%}）决定，img 标签自身没有
# width:N% 样式；切片判定若按满版心宽计算，会把栏内小图误判成超高长图切片。
# 这里用 div 深度匹配取每个 fill-col 的实际栏宽比例，供 _slice_tall_images 乘算。
_TAG_DIV_RE = re.compile(r"<(/?)div\b[^>]*>", re.I)
_FILL_ROW_OPEN_RE = re.compile(r'<div[^>]*class="fill-row"[^>]*>', re.I)
_FILL_COL_OPEN_RE = re.compile(r'<div[^>]*class="fill-col"[^>]*>', re.I)
_COL_WIDTH_RE = re.compile(r"width:\s*([\d.]+)\s*%")


def _div_end(html, start):
    """返回从 start 处 <div 起，配对 </div> 之后的偏移；未闭合返回 len(html)。"""
    depth = 0
    for m in _TAG_DIV_RE.finditer(html, start):
        if m.group(1):
            depth -= 1
            if depth == 0:
                return m.end()
        else:
            depth += 1
    return len(html)


def _fill_col_image_widths(html):
    """{img 起始偏移: 所在 fill-col 的栏宽比例}；不在分栏内的图不出现（默认 1.0）。"""
    out = {}
    for rm in _FILL_ROW_OPEN_RE.finditer(html):
        row_end = _div_end(html, rm.start())
        for cm in _FILL_COL_OPEN_RE.finditer(html, rm.end(), row_end):
            col_end = _div_end(html, cm.start())
            pct = 1.0
            wm = _COL_WIDTH_RE.search(cm.group(0))
            if wm:
                try:
                    pct = min(max(float(wm.group(1)), 0.0), 100.0) / 100.0
                except ValueError:
                    pct = 1.0
                if pct <= 0.001:
                    pct = 1.0
            seg_start = cm.end()
            for im in re.finditer(r"<img\b", html[seg_start:col_end]):
                out[seg_start + im.start()] = pct
    return out

# ===== v2.16.0「实图输出」：按实际渲染宽度降采样 =====
# 产物体积由像素数决定，不由源编码格式决定（实测：同一张图用 PNG 或 WebP 无损
# 喂浏览器，打出的 PDF 字节级相同）。所以省体积的唯一杠杆是把像素降到
# 「该图在该版面下真正需要的像素」，而不是换容器格式。
_SHRINK_MIN_RATIO = 0.84   # 缩比大于此值不动手：小幅缩放后重编码常反而变大
                           # （实测 4180->4000 涨 31%），只做真有肉的那一批
_SHRINK_MAX_PX = 8000      # 单边上限兜底：A4 及以下任何排版吃不到更多


def _shrink_image(src_path, need_px):
    """把 src_path 降到宽 need_px，返回 (url, abs_path)。

    不需要缩 / 没收益 / 任何异常 -> (None, None)，调用方继续用原图。
    这是刻意的 fail-closed：压不动就不压，绝不因为压缩失败丢图。

    三道闸：
      ① 只缩不放 —— need_px 不小于原宽时直接返回；
      ② 缩比 <= _SHRINK_MIN_RATIO 才动手 —— 挡掉「缩 3% 编码后反而 +45%」；
      ③ 编码后字节数不小于原图就回滚 —— 保证产物只会更小。

    编码选型：带 alpha 或色数少（截图 / 线稿 / 图表）走 PNG —— JPEG 会把文字
    边缘压糊；其余走 JPEG q92 —— 照片类在 92 上肉眼无差，体积远小于 PNG。
    """
    if not need_px or need_px < 16:
        return None, None
    need_px = int(min(need_px, _SHRINK_MAX_PX))
    p = src_path
    if not p or not os.path.isfile(p) or p.lower().endswith(".svg"):
        return None, None
    try:
        from PIL import Image
    except ImportError:
        return None, None
    try:
        im = Image.open(p)
        im.load()
    except Exception:
        return None, None
    w, h = im.size
    if w <= 1 or h <= 1 or w <= need_px:
        return None, None                        # ① 只缩不放
    if need_px / float(w) > _SHRINK_MIN_RATIO:
        return None, None                        # ② 缩得太少，收益不足
    has_a = im.mode in ("RGBA", "LA") or "transparency" in im.info
    few_colors = False
    if not has_a:
        try:
            probe = im.convert("RGB").copy()
            probe.thumbnail((120, 120))
            cols = probe.getcolors(maxcolors=1 << 16)
            few_colors = bool(cols) and len(cols) < 4096
        except Exception:
            few_colors = False
    use_png = has_a or few_colors
    try:
        st = os.stat(p)
    except Exception:
        return None, None
    key = "%x-%x-%d-%s" % (int(st.st_mtime), st.st_size, need_px,
                           "p" if use_png else "j")
    out_dir = os.path.join(RUNTIME_DIR, "_out", key)
    out_path = os.path.join(out_dir, "img" + (".png" if use_png else ".jpg"))
    url = "/static/_out/%s/img%s" % (key, ".png" if use_png else ".jpg")
    if os.path.exists(out_path):
        try:
            if os.path.getsize(out_path) > 0:
                return url, out_path
        except Exception:
            pass
    th = max(1, int(round(need_px * h / float(w))))
    tmp = None
    try:
        small = im.resize((int(need_px), th), Image.LANCZOS)
        os.makedirs(out_dir, exist_ok=True)
        tmp = out_path + ".part"
        if use_png:
            small.save(tmp, "PNG", optimize=True)
        else:
            small.convert("RGB").save(tmp, "JPEG", quality=92, optimize=True)
        if os.path.getsize(tmp) >= st.st_size:   # ③ 没变小就不换
            try:
                os.remove(tmp)
            except Exception:
                pass
            return None, None
        _replace_retry(tmp, out_path)
    except Exception:
        if tmp:
            try:
                os.remove(tmp)
            except Exception:
                pass
        return None, None
    return url, out_path


def _img_target_px(mm_width, dpi):
    """把渲染宽（mm）换算成目标像素宽。dpi 为 0 表示原图输出，返回 0。"""
    try:
        if not dpi:
            return 0
        return max(16, int(round(float(mm_width) / 25.4 * float(dpi))))
    except (TypeError, ValueError):
        return 0


def _rewrite_img_width(body_html, icb_w_mm, dpi):
    """给正文里 /img 代理图补 `&w=<目标像素宽>`，交给 /img 路由按需降采样。

    只对短图实际生效：会被 _slice_tall_images 换成条带的长图，src 整条被替换，
    这里的 w 自然废弃（切片函数内部自己先缩后切）。
    """
    if not dpi:
        return body_html
    col_w_by_pos = _fill_col_image_widths(body_html)
    # 必须匹配整条标签：width:N% 写在 src 之后，只匹配到 src 的引号会读不到它
    img_re = re.compile(r'<img[^>]*>')

    def _repl(m):
        tag = m.group(0)
        sm = re.search(r'src="/img\?path=([^"]+)"', tag)
        if not sm:
            return tag
        qs = re.sub(r"&w=\d+", "", sm.group(1))
        # 预览渲染时已按栏宽带过 &w=（缩略图宽），打印要按 mm×dpi 重算，
        # 先剥掉旧值再拼，否则会沿用预览的像素宽度、白白浪费 dpi 档位。
        pm = re.search(r'width:\s*([\d.]+)\s*%', tag)
        pct = 1.0
        if pm:
            try:
                pct = min(max(float(pm.group(1)), 0.0), 100.0) / 100.0
            except ValueError:
                pct = 1.0
            if pct <= 0.001:
                pct = 1.0
        pct *= col_w_by_pos.get(m.start(), 1.0)
        need = _img_target_px(icb_w_mm * pct, dpi)
        new_src = 'src="/img?path=%s"' % (qs + ("&w=%d" % need if need else ""))
        return tag[:sm.start()] + new_src + tag[sm.end():]

    return img_re.sub(_repl, body_html)


def _slice_tall_images(body_html, icb_w_mm, img_maxh_mm, dpi=0):
    col_w_by_pos = _fill_col_image_widths(body_html)
    img_re = re.compile(r'<img[^>]*?src="(/img\?path=[^"]+)"[^>]*?>')

    def _quiet_cuts(bright, h, nominal, win):
        # 在 nominal±win 内找亮度最平稳处下刀（空白行/段间隙）；找不到用原切点
        lo, hi = max(1, nominal - win), min(h - 1, nominal + win)
        best, best_d = nominal, None
        for i in range(lo, hi + 1):
            d = abs(bright[i] - bright[i - 1])
            if best_d is None or d < best_d:
                best, best_d = i, d
        return best

    def _repl(m):
        tag = m.group(0)
        try:
            from PIL import Image
        except ImportError:
            return tag
        path = urllib.parse.unquote(
            urllib.parse.parse_qs(urllib.parse.urlparse(m.group(1)).query
                                  ).get("path", [""])[0])
        if not os.path.isfile(path):
            return tag
        try:
            im = Image.open(path)
            im.load()
        except Exception:
            return tag
        w, h = im.size
        if w <= 1 or h <= 1:
            return tag
        # 宽度参数：style="width:N%"（前端 {N} 后缀产出）→ 版面宽度的 N%。无参数满宽。
        # 切片决策一切基于调整后的真实落地尺寸：eff_w_mm 为实际渲染宽，切片几何全按它换算
        pm = re.search(r'width:\s*([\d.]+)\s*%', tag)
        pct = 1.0
        if pm:
            try:
                pct = min(max(float(pm.group(1)), 0.0), 100.0) / 100.0
            except ValueError:
                pct = 1.0
            if pct <= 0.001:
                pct = 1.0  # 宽度为 0 的样式不当真，回满宽
        # 分栏内的图：宽度还受栏宽约束，判定基准按栏宽折算
        pct *= col_w_by_pos.get(m.start(), 1.0)
        eff_w_mm = icb_w_mm * pct
        # v2.16.0 实图输出：先缩后切。一次缩放定形，条带生来就是目标像素，
        # 接缝天然连续（先切后缩会在条带边界产生半像素错位），也省一次编码。
        need_px = _img_target_px(eff_w_mm, dpi)
        if need_px and need_px < w and need_px / float(w) <= _SHRINK_MIN_RATIO:
            try:
                im = im.resize((int(need_px),
                                max(1, int(round(need_px * h / float(w))))),
                               Image.LANCZOS)
                w, h = im.size
            except Exception:
                pass
        # 调整后渲染高不超版心 → 整图原子，不切
        if eff_w_mm * h / w <= img_maxh_mm:
            return tag
        with open(path, "rb") as f:
            digest = md_sm3.hexdigest(f.read())[:12]
        # 条带像素高：渲染高 = 版心高/6（细条带续排，页面剩余留白上限 = 一条高）。
        # 1/3 版心实测留白过大（吸附后 3 条塞不进一页即剩 ~80mm 空白），故取 1/6
        strip_px = max(1, int(round(max(20.0, img_maxh_mm / 6.0) / eff_w_mm * w)))
        # 缓存键 = 内容 SM3 + 条带几何（strip_px）+ dpi —— 任一参数变更旧切片不复用
        # （v2.26.3 起全项目统一 SM3；换算法会让旧切片缓存一次性失效，重新切一遍，无别再生成）
        digest = "%s-%d-%d" % (digest, strip_px, dpi)
        n = (h + strip_px - 1) // strip_px
        gap = max(1, strip_px // 4)
        # 静默行亮度剖面：宽度压成 1px 即每行平均亮度（BILINEAR 均值）
        bright = list(im.convert("L").resize((1, h), Image.BILINEAR).getdata())
        win = max(1, int(round(_SLICE_SNAP_MM / eff_w_mm * w)))
        cuts = [0]
        for k in range(1, n):
            c = _quiet_cuts(bright, h, k * strip_px, win)
            if c <= cuts[-1] + gap:
                c = cuts[-1] + gap
            if c >= h - gap:
                break  # 剩余不足小条，并入末条
            cuts.append(c)
        cuts.append(h)
        out_dir = os.path.join(RUNTIME_DIR, "_slice", digest)
        try:
            os.makedirs(out_dir, exist_ok=True)
        except OSError:
            return tag
        am = re.search(r'alt="([^"]*)"', tag)
        alt = am.group(1) if am else ""
        # 条带继承源图宽度约束：按同一百分比显示时，条带高度与切片几何严格一致
        style = ' style="width:%s%%"' % pm.group(1).strip() if pm else ""
        tags = []
        for i in range(len(cuts) - 1):
            fp = os.path.join(out_dir, "strip-%02d.png" % (i + 1))
            if not os.path.exists(fp):  # 幂等：已切过的直接复用
                try:
                    im.crop((0, cuts[i], w, cuts[i + 1])).save(fp, "PNG")
                except Exception:
                    return tag
            tags.append('<img src="/static/_slice/%s/strip-%02d.png" alt="%s"%s>'
                        % (digest, i + 1, alt, style))
        return "".join(tags)

    return _deflex_sliced_figures(img_re.sub(_repl, body_html))


# ---------- v2.26.4 切片 figure 防翻面 ----------
# side="t" 的 flex column-reverse 只适配**单图**题注翻面；切片后 figure 里有
# 整串条带 img，column-reverse 会把条带视觉顺序整串倒过来（判例 2026-11-02
# 食品检验检测机构现状分析：页面上从下往上读原图、注脚两现、图表叠进表格），
# 且 flex 容器在 Paged.js 里不可跨页分裂——447mm 的 figure 塞不进 260mm 页心
# 就溢出渗漏（大空白 + 跨页叠印）。修法 = 改走普通块级流：side 改写为 "ts"
# （CSS：display:block;break-inside:auto），题注从 DOM 尾部移到头部（题注仍在
# 图上方，与 t 的视觉一致）。side="b" 本就是块级流，不碰；未切片的单图 figure
# 也不碰（flex 行为零变化）。
_FIG_RE = re.compile(r"<figure\b[^>]*>[\s\S]*?</figure>", re.I)
_FIGCAP_RE = re.compile(r"<figcaption\b[^>]*>[\s\S]*?</figcaption>", re.I)


def _deflex_sliced_figures(html):
    """含 ≥2 条切片条带且 side="t" 的 figure → side="ts" + figcaption 前置。"""
    def _fix(m):
        seg = m.group(0)
        if seg.count("/static/_slice/") < 2:
            return seg
        if 'data-fig-side="t"' not in seg:
            return seg                      # b 等本就是块级流；ts 不重复处理
        seg = seg.replace('data-fig-side="t"', 'data-fig-side="ts"', 1)
        cm = _FIGCAP_RE.search(seg)
        if cm:
            cap = cm.group(0)
            seg = seg[:cm.start()] + seg[cm.end():]
            open_end = seg.index(">") + 1   # 插到 <figure …> 开标签之后
            seg = seg[:open_end] + cap + seg[open_end:]
        return seg

    return _FIG_RE.sub(_fix, html)

# v2.26.8 表格预拆分（打印侧，分页前执行）。
# Paged.js 拆表三宗罪（2026-11-02 实测）：① 拆片是全新 table、列宽按片内行
# 重算（col2 551→595、行高 39→62，整表 895→1061，误差向后逐页传导）；
# ② 续页片不带表头（违反书册规范 STRUCTURE_GUIDE 6.2"thead 跨页重复表头"）；
# ③ 表头孤片（表头单独占一页、正文行在下一页）。
# 对策：分页前按"表头+行子集"把跨页表拆成片段序列——首片留原位，续片各带
# 克隆表头 + break-before:page + colgroup 钉死列宽（列宽取整表自然布局，
# 片内行高与预览逐行相等）。拆分预算与预览虚线 layoutPageHints v3.2 是
# 同一套算术（同步锚：markdown-editor.html 单元流推演循环，改一处必改
# 两处），行高在图片全部就绪后实测。
PAGED_SPLIT_TMPL = """
(function(){
  var PGH = __PGH__;
  var PGW = __PGW__;
  function startPaged(){
    if (window.PagedPolyfill && window.PagedPolyfill.preview) {
      /* v2.27.0 auto:false 的副作用修正：PagedConfig.after 只在 Paged.js
         自动启动那条路径里被调用，手动 preview() 不会触发它。而页码填充
         (__pgFill)、孤表头兜底、full 背景贴图三件事全挂在 after 上，
         于是三者一并静默失效（实测 after 内的 data-bg-done 计数恒为 0）。
         这里显式补调一次，用 __pgAfterDone 保证幂等（万一某版 polyfill
         自己也会调）。 */
      var _pr = null;
      try { _pr = window.PagedPolyfill.preview(); } catch(e) { _pr = null; }
      var _fireAfter = function(){
        if (window.__pgAfterDone) { return; }
        window.__pgAfterDone = 1;
        try {
          if (window.PagedConfig && typeof window.PagedConfig.after === 'function') {
            window.PagedConfig.after();
          }
        } catch(e) {}
      };
      if (_pr && typeof _pr.then === 'function') {
        _pr.then(function(){ setTimeout(_fireAfter, 30); });
      } else {
        setTimeout(_fireAfter, 300);
      }
      return;
    }
    setTimeout(startPaged, 30);
  }
  function imgsReady(cb){
    var ims = document.images, pend = [];
    for (var i = 0; i < ims.length; i++)
      if (!(ims[i].complete && ims[i].naturalWidth > 0)) pend.push(ims[i]);
    var fired = false;
    function go(){ if (!fired) { fired = true; cb(); } }
    /* 兜底：个别图源挂起时 8s 放行分页（拆分预算退化，不白屏） */
    setTimeout(go, 8000);
    (function chk(){
      pend = pend.filter(function(im){ return im.complete && im.naturalWidth > 0; });
      if (pend.length) { setTimeout(chk, 60); return; }
      go();
    })();
  }
  function colgroupOf(t, colW){
    var old = t.querySelector('colgroup');
    if (old) return old.cloneNode(true);
    var tw = t.getBoundingClientRect().width;
    var cg = document.createElement('colgroup');
    if (!(tw > 0) || !colW || !colW.length) return cg;
    for (var i = 0; i < colW.length; i++) {
      var c = document.createElement('col');
      c.style.width = (colW[i] / tw * 100).toFixed(4) + '%';
      cg.appendChild(c);
    }
    return cg;
  }
  /* 单元流推演：与预览虚线 layoutPageHints v3.2 同构（同步锚），但不画线、
     只推进 cutY；遇到未拆分表的跨页行即拆该表并返回 true（DOM 已变，外层
     重推）。已拆续片（data-mde-frag，自带 break-before:page）当原子单元。 */
  function onePass(pvTop){
    var root = document.getElementById('paged-content');
    if (!root) return false;
    var avoid = function(o){
      if (o.tagName === 'BLOCKQUOTE' || o.tagName === 'HR') return true;
      if (o.tagName === 'TR' || o.tagName === 'LI') return true;
      if (o.tagName === 'FIGURE' && o.getAttribute('data-fig-side') === 'ts') return false;
      if (o.tagName === 'FIGURE') return true;
      if (o.classList.contains('mde-fig') || o.classList.contains('diagram')) return true;
      if (o.classList.contains('fill-row')) return true;
      if (o.tagName === 'P' && o.children.length === 1 && o.children[0].tagName === 'IMG') return true;
      return false;
    };
    var forced = function(o){
      return o.tagName === 'H1' || o.classList.contains('full-page') ||
             o.classList.contains('page-region') ||
             /* v2.43.0 blank{break}：零高度但断页，跟 page-region 同等对待，
                否则模拟认为这里「有间隙才跳」，后续表的可用高度整体算多 */
             (o.getAttribute && o.getAttribute('data-blank') === 'break') ||
             (o.getAttribute && o.getAttribute('data-mde-frag'));
    };
    var noLast = function(o){
      return o.tagName === 'H2' || o.tagName === 'H3' ||
             o.tagName === 'H4' || o.tagName === 'HR';
    };
    var units = [];
    function drill(el, tbl){
      var t = el.tagName;
      /* 预拆分产物：div 包裹层（data-mde-frag 续片 / data-mde-orphan 整表
         推页）——break-before 必须挂在 div 上，Paged.js 对 table 元素的
         break-before 无视（实测）。包裹层当原子单元（片高≤页心，构造保证）。
         v2.29.6（A'）：data-mde-headfrag 首片壳同样原子化，avoid（放不下
         推页）但 forced=false（不必起新页）。 */
      if (el.getAttribute && el.getAttribute('data-mde-headfrag')) {
        var hw2 = el.getBoundingClientRect();
        if (hw2.height > 0)
          units.push({el: el, top: hw2.top - pvTop, h: hw2.height,
                      mt: parseFloat(getComputedStyle(el).marginTop) || 0,
                      tbl: null, avoid: true, forced: false, noLast: false});
        return;
      }
      if (el.getAttribute && (el.getAttribute('data-mde-frag') ||
                              el.getAttribute('data-mde-orphan'))) {
        var fw = el.getBoundingClientRect();
        if (fw.height > 0)
          units.push({el: el, top: fw.top - pvTop, h: fw.height, mt: 0,
                      tbl: null, avoid: true, forced: true, noLast: false});
        return;
      }
      if (t === 'TABLE') {
        if (el.getAttribute('data-mde-frag')) {
          var fr = el.getBoundingClientRect();
          if (fr.height > 0)
            units.push({el: el, top: fr.top - pvTop, h: fr.height, mt: 0,
                        tbl: null, avoid: true, forced: true, noLast: false});
          return;
        }
        var rows = el.rows;
        for (var ri = 0; ri < rows.length; ri++) drill(rows[ri], el);
        return;
      }
      if (t === 'UL' || t === 'OL' ||
          (t === 'DIV' && el.classList && el.classList.contains('ind-blk'))) {
        for (var bi = 0; bi < el.children.length; bi++) drill(el.children[bi], null);
        return;
      }
      var r = el.getBoundingClientRect();
      if (r.height <= 0 && r.width <= 0) return;
      units.push({el: el, top: r.top - pvTop, h: r.height, tbl: tbl,
                  mt: parseFloat(getComputedStyle(el).marginTop) || 0,
                  avoid: avoid(el), forced: forced(el), noLast: noLast(el)});
    }
    /* 块收集：导出 HTML 顶层是 .pblk 章级容器（预览结构原样带来），排版
       意义上的块是 pblk 内部元素——与预览虚线 layoutPageHints 同一下钻口径 */
    var kids = [];
    var topEls = root.children;
    for (var k = 0; k < topEls.length; k++) {
      var ch = topEls[k];
      if (ch.classList && ch.classList.contains('pblk')) {
        for (var k3 = 0; k3 < ch.children.length; k3++) {
          var c3 = ch.children[k3];
          if (c3.hasAttribute && c3.hasAttribute('data-mde-zone')) continue;
          kids.push(c3);
        }
      } else kids.push(ch);
    }
    for (var k4 = 0; k4 < kids.length; k4++) drill(kids[k4], null);
    if (!units.length) return false;
    var cutY = units[0].top, pgStart = cutY, lastTbl = null, tblCont = false;
    for (var k2 = 0; k2 < units.length; k2++) {
      var b = units[k2];
      var theadH = 0;
      if (b.tbl && b.tbl === lastTbl && tblCont && b.tbl.tHead)
        theadH = b.tbl.tHead.getBoundingClientRect().height;
      if (!b.tbl || b.tbl !== lastTbl) tblCont = false;
      lastTbl = b.tbl || null;
      var pgBot = cutY + PGH - theadH;
      /* v2.29.7：所有强制断页单元（frag / orphan / H1 / full-page /
         page-region）实排都必起新页，模拟必须同样无条件起新页。
         原条件只对 frag/orphan 无条件（v2.29.6 A），H1/full-page/
         page-region 仍走「有间隙才跳」——现实断页而模拟不跳，文档后续
         内容整体错开一整页 → 后续表的 fit 系统性偏小 → 首片只占页底
         一小块（实测 P23：首片 70.5mm 而页底剩 172mm）→ 续片强制断页
         → 页底大片空白（2026-11-03 主人截图实锤）。 */
      if (k2 > 0 && b.forced && b.top > cutY + 0.5) {
        cutY = b.top - b.mt; pgStart = b.top; lastTbl = null; tblCont = false;
        continue;
      }
      if (b.top + b.h <= pgBot + 0.5) continue;
      if (b.tbl && !b.tbl.getAttribute('data-mde-split'))
        return splitTable(b.tbl, pgBot, pvTop);
      if (b.avoid && b.h <= PGH + 0.5) {
        var cand = b.top, mtPush = b.mt;
        if (b.tbl && (k2 === 0 || units[k2 - 1].tbl !== b.tbl)) {
          cand = b.top - (b.tbl.tHead ?
                          b.tbl.tHead.getBoundingClientRect().height : 0);
          mtPush = parseFloat(getComputedStyle(b.tbl).marginTop) || 0;
          tblCont = false;
        } else if (b.tbl) tblCont = true;
        if (k2 > 0 && units[k2 - 1].noLast && units[k2 - 1].top > pgStart + 0.5) {
          cand = units[k2 - 1].top; mtPush = units[k2 - 1].mt;
          lastTbl = null; tblCont = false;
        }
        cutY = cand - mtPush; pgStart = cand;
      } else if (b.avoid) {
        if (b.top > cutY + 0.5) pgStart = b.top;
        cutY = b.top - b.mt;
        while (b.top + b.h > cutY + PGH + 0.5) cutY += PGH;
        cutY = b.top + b.h; pgStart = cutY;
      } else if ((b.el.tagName === 'P' || b.el.tagName === 'PRE') && b.top < pgBot - 0.5) {
        var cs = getComputedStyle(b.el);
        var lhEl = (b.el.tagName === 'PRE' && b.el.querySelector('code')) ?
                   b.el.querySelector('code') : b.el;
        var lh = parseFloat(getComputedStyle(lhEl).lineHeight);
        var pt = parseFloat(cs.paddingTop) || 0;
        var firstLine = b.top + pt + (b.el.tagName === 'PRE' ? 1 : 0);
        var cut = pgBot;
        if (lh > 0) {
          var n = Math.floor((pgBot - firstLine + 0.5) / lh);
          if (b.el.tagName === 'P') {
            var N = Math.max(1, Math.round((b.h - pt) / lh));
            if (N - n < 2) n = N - 2;
            if (n < 2) {
              var cand2 = b.top, mtPush2 = b.mt;
              if (k2 > 0 && units[k2 - 1].noLast && units[k2 - 1].top > pgStart + 0.5) {
                cand2 = units[k2 - 1].top; mtPush2 = units[k2 - 1].mt; lastTbl = null;
              }
              cutY = cand2 - mtPush2; pgStart = cand2; cut = null;
            }
          }
          if (cut !== null && n >= 1) cut = firstLine + n * lh;
        }
        if (cut !== null) { cutY = cut; pgStart = cut; }
        while (b.top + b.h > cutY + PGH + 0.5) { cutY += PGH; pgStart = cutY; }
      } else {
        var cand3 = pgBot;
        if (k2 > 0 && units[k2 - 1].noLast && units[k2 - 1].top > pgStart + 0.5) {
          cand3 = units[k2 - 1].top; lastTbl = null;
        }
        cutY = cand3; pgStart = cand3;
      }
    }
    return false;
  }
  /* v2.29.3 标题不落页尾：分页完成后定点搬标题。
     为什么不用 v2.29.2 的 break-inside:avoid 整组包裹：Paged.js 对 avoid
     元素做 rebuild 时会把「组」连同后面的内容一并顺延——实测指南 P19 还剩
     75.9mm，装 51.3mm 的组绰绰有余，但（四）（五）两张图连着被推到下一页，
     页尾空出 75.9mm（用户报「改个单标题把排版改乱了」）。而 CSS 的
     break-after:avoid 它根本不实现（源码 createBreakToken 只认
     page/always/left/right/recto/verso）。改成分页结果修正：某页最后一个
     可见块若是 h2/h3/h4，把它挪到下一页内容最前面（图本来就在下一页），
     页码随后由 __pgFill 按新位置重算。
     v2.29.3→130 修正：删「下一页装不下就不动」豁免——真实环境（执行点
     全跑、58 页）下一页被大图填满时豁免触发，孤标题复活（主人截图实锤
     P14）。新规则：标题无条件跟着内容走；把下一页挤出溢出时，把溢出页
     尾部可见块整盒继续往后顺延（级联），直到每页装得下。空白只允许留在
     被搬空的页尾，不许留在标题与它的图中间。 */
  window.__pgFixOrphanHeads = function(){
    var pgs = document.querySelectorAll('.pagedjs_page');
    if (pgs.length < 2) return 0;
    var moved = 0;
    var SEL = 'h1,h2,h3,h4,h5,h6,p,pre,table,ul,ol,blockquote,figure,.diagram';
    var areaOf = function(pg){ return pg.querySelector('.pagedjs_page_content'); };
    /* 量页：页心矩形、内容底、最后可见块（page_content 的直接子级可能是
       撑满页高的包裹层，按 children 量恒等于页底——实测 v2.29.3 第一版
       就是这个错，一页都没搬；必须按 SEL 下钻） */
    var measure = function(area){
      var ar = area.getBoundingClientRect();
      var bot = ar.top, last = null, lastB = -1;
      var cand = area.querySelectorAll(SEL);
      for (var k = 0; k < cand.length; k++) {
        var r = cand[k].getBoundingClientRect();
        if (r.height < 1) continue;
        if (r.bottom > bot) bot = r.bottom;
        if (r.bottom > lastB) { lastB = r.bottom; last = cand[k]; }
      }
      return { ar: ar, bot: bot, last: last };
    };
    /* 挑盒：唯一可见子壳（pblk/mde-color）连壳整盒搬，免留带 margin 空盒 */
    var pickBox = function(el, area){
      var box = el, par = el.parentNode;
      if (par && par !== area && par.classList &&
          (par.classList.contains('pblk') || par.classList.contains('mde-color'))) {
        var vis = 0;
        for (var q = 0; q < par.children.length; q++)
          if (par.children[q].getBoundingClientRect().height > 1) vis++;
        if (vis <= 1) box = par;
      }
      return box;
    };
    /* 级联（130 新增）：从 pi 页起逐页查溢出，溢出页尾部可见块整盒搬到
       下一页最前，推完复测本页；本页装下后继续查接收页。整页块
       （.full-page）不可顺延、末页无接收页、守卫耗尽 → 记 __pgMoveErr。 */
    var cascade = function(pi){
      var pushes = 0, it = 0, cur = pi;
      while (cur < pgs.length - 1 && pushes < 12 && it++ < 200) {
        var area = areaOf(pgs[cur]);
        if (!area) return;
        var m = measure(area);
        if (m.bot - m.ar.bottom <= 0.5) { cur++; continue; }
        if (!m.last) { window.__pgMoveErr = 'cascade:无候选 pg' + (cur + 1); return; }
        if (m.last.closest && m.last.closest('.full-page')) {
          window.__pgMoveErr = 'cascade:整页块溢出 pg' + (cur + 1); return;
        }
        var nb = areaOf(pgs[cur + 1]);
        if (!nb) return;
        nb.insertBefore(pickBox(m.last, area), nb.firstChild);
        pushes++;
      }
      if (pushes >= 12) window.__pgMoveErr = 'cascade:守卫耗尽 pg' + (cur + 1);
    };
    for (var i = 0; i < pgs.length - 1; i++) {
      for (var guard = 0; guard < 4; guard++) {
        var a = areaOf(pgs[i]), b = areaOf(pgs[i + 1]);
        if (!a || !b) break;
        var m = measure(a);
        if (!m.last || !/^H[2-4]$/.test(m.last.tagName)) break;
        /* 整页块（封面/page{noll} 区）里的标题绝不外搬 */
        if (m.last.closest && m.last.closest('.full-page')) break;
        /* 无条件搬（130 删豁免）：标题必须跟它的内容待在一起 */
        b.insertBefore(pickBox(m.last, a), b.firstChild);
        moved++;
        cascade(i + 1);
      }
    }
    return moved;
  };
  /* v2.29.5 表格残片拼页（131 新增）：v2.26.8 预拆模拟与 Paged.js 实排
     存在一行级漂移——模拟预测首片装得下、实排溢出一行，Paged.js 对首片
     原生二切（孤行落单页、续行无表头），叠加续片 break-before:page 强制
     起新页，产出「孤行页 + 200mm 空白 + 带表头残片页」怪相（2026-11-03
     主人截图实锤；前置标题+表的 G 变体最小复现 100% 触发）。分页结果
     修正：前页尾表 T1 与后页首表 T2 判定为同表续片（列数同 + 表头同文
     或 T2 缺表头）时，把 T2 的行逐行搬回 T1 直到装不下；T2 搬空连壳
     移除；T2 缺表头从 T1 克隆补上。不追求预拆精度，让漂移无害化。 */
  window.__pgFixTableFrags = function(){
    var pgs = document.querySelectorAll('.pagedjs_page');
    if (pgs.length < 2) return 0;
    var SEL = 'h1,h2,h3,h4,h5,h6,p,pre,table,ul,ol,blockquote,figure,.diagram';
    var areaOf = function(pg){ return pg.querySelector('.pagedjs_page_content'); };
    var vis = function(area){
      var out = [], cand = area.querySelectorAll(SEL);
      for (var k = 0; k < cand.length; k++) {
        var r = cand[k].getBoundingClientRect();
        if (r.height > 1) out.push(cand[k]);
      }
      return out;
    };
    var txt = function(el){ return (el.textContent || '').replace(/\\s+/g, ''); };
    var pulls = 0, touched = {};
    /* 从最后一对页往前拼：前对腾出的空间留给更前面的拉行，链式收拢 */
    for (var i = pgs.length - 2; i >= 0; i--) {
      var a = areaOf(pgs[i]), b = areaOf(pgs[i + 1]);
      if (!a || !b) continue;
      var va = vis(a), vb = vis(b);
      if (!va.length || !vb.length) continue;
      var T1 = va[va.length - 1], T2 = vb[0];
      if (!T1 || !T2 || T1.tagName !== 'TABLE' || T2.tagName !== 'TABLE') continue;
      /* 整页块（封面/page{noll} 区）里的表不动 */
      if ((T1.closest && T1.closest('.full-page')) ||
          (T2.closest && T2.closest('.full-page'))) continue;
      /* fail-closed 判据：列数一致 +（同文表头 或 T2 缺表头）；T1 缺表头
         而 T2 有表头 = 两张独立表，不拼 */
      var h1 = T1.tHead ? T1.tHead.rows[0] : T1.rows[0];
      var h2 = T2.tHead ? T2.tHead.rows[0] : T2.rows[0];
      if (!h1 || !h2 || h1.cells.length !== h2.cells.length) continue;
      if (T1.tHead && T2.tHead) { if (txt(T1.tHead) !== txt(T2.tHead)) continue; }
      else if (!T1.tHead && T2.tHead) { continue; }
      /* 拉行：T2 的 tbody 行逐行搬回 T1，直到本页装不下。
         v2.29.6 守卫：T1 可能是 Paged.js 二切残壳（thead-only、无 tbody），
         直接下标取 tBodies[last] 会崩（探针4 实锤 TypeError）——补空 tbody。 */
      if (T1 && !T1.tBodies.length) T1.appendChild(document.createElement('tbody'));
      var ar = a.getBoundingClientRect();
      var free = ar.bottom - T1.getBoundingClientRect().bottom -
                 (parseFloat(getComputedStyle(T1).marginBottom) || 0) - 0.5;
      var pairPulls = 0;
      while (T2.tBodies.length && T2.tBodies[0].rows.length) {
        var row = T2.tBodies[0].rows[0];
        var rh = row.getBoundingClientRect().height;
        if (!(rh > 1)) { T2.tBodies[0].removeChild(row); continue; }
        if (rh > free + 0.5) {
          /* v2.29.6（B）整页误拆兜底：前页被后文填满、一行都拉不动，而
             T2 页仅剩这张续片表（页浅）→ 把 T1 整盒搬到 T2 页首连成整表，
             前页留白。真漂移（G 变体一行级）前页必有空位，走不到这里。 */
          if (pairPulls === 0 && i > 0 && vb.length === 1 &&
              !(a.querySelector && a.querySelector('.full-page,.page-region')) &&
              !(b.querySelector && b.querySelector('.full-page,.page-region'))) {
            var box1 = T1, par1 = T1.parentNode;
            if (par1 && par1 !== a && par1.classList &&
                (par1.classList.contains('pblk') ||
                 par1.classList.contains('mde-color'))) {
              var vc = 0;
              for (var q = 0; q < par1.children.length; q++)
                if (par1.children[q].getBoundingClientRect().height > 1) vc++;
              if (vc <= 1) box1 = par1;
            }
            b.insertBefore(box1, b.firstChild);
            ar = b.getBoundingClientRect();
            free = ar.bottom - T1.getBoundingClientRect().bottom -
                   (parseFloat(getComputedStyle(T1).marginBottom) || 0) - 0.5;
            touched[i] = 1;
            if (rh > free + 0.5) break;   /* 新页仍装不下首行：放弃 */
            continue;
          }
          break;
        }
        if (!T1.querySelector('colgroup')) {
          var cg2 = T2.querySelector('colgroup');
          if (cg2) T1.insertBefore(cg2.cloneNode(true), T1.firstChild);
        }
        T1.tBodies[T1.tBodies.length - 1].appendChild(row);
        free -= rh; pulls++; pairPulls++;
      }
      /* T2 搬空 → 连壳（data-mde-frag）移除；还剩行但缺表头 → 从 T1 克隆 */
      var wrap2 = T2.closest ? T2.closest('[data-mde-frag],[data-mde-orphan]') : null;
      if (!T2.tBodies.length || !T2.tBodies[0].rows.length) {
        (wrap2 || T2).parentNode.removeChild(wrap2 || T2);
        touched[i + 1] = 1;
      } else if (!T2.tHead && T1.tHead) {
        var th = T1.tHead.cloneNode(true);
        var cg = T2.querySelector('colgroup');
        if (cg && cg.parentNode === T2) cg.parentNode.insertBefore(th, cg.nextSibling);
        else T2.insertBefore(th, T2.firstChild);
      }
    }
    /* 被拼空的页（内容全部上收）隐藏：页盒相互独立，打印即少一张空白纸；
       首页（封面/元数据）永不隐藏。__pgFill 在本修正之后按实际页数算号 */
    var hid = 0;
    for (var j = 1; j < pgs.length; j++) {
      if (!touched[j]) continue;
      var aj = areaOf(pgs[j]);
      if (!aj || aj.querySelector('.full-page,.page-region')) continue;
      if (!vis(aj).length) {
        pgs[j].style.display = 'none';
        pgs[j].setAttribute('data-pg-hide', '1');
        hid++;
      }
    }
    if (hid) window.__pgHiddenPages = hid;
    return pulls;
  };
  /* v2.29.7 浅页回拉（Paged.js 断页残迹自愈）：
     预拆模拟只能预测 Paged.js 的断页点，而 Paged.js 有「avoid 块连带
     顺延」缺陷——空壳/整表/续片等 avoid 块会让后续内容整体被推到下一
     页，产出「页尾大片空白 + 下一块明明放得下却不在本页」（2026-11-03
     主人截图两例：① ② 表被推到下一页、前页留约 150mm；② 语法速查表
     被预拆成 4 片、每片独占一页。实测 P23：一张表 70.5mm 独占页，页底
     剩 172mm，而下一块 P 仅 13.5mm）。
     模拟精度无法根治（Paged.js 断点不可预测），故分页后自愈：把后页
     首部原子块整块搬回前页，放得下才搬。
     守卫：① 只搬前页尾空白 ≥60mm 的页；② 标题必须与其后继块成对搬
     （避免造出页尾孤标题）；③ 跳过表格、表格续片壳（frag/orphan/
     headfrag）、整页块、page-region——跨页搬表格会造成拼缝，另由
     __pgFixTableFrags 负责；④ 必须保持阅读顺序（只搬后页的前缀块，
     首块若不可搬则整页不搬）；⑤ 同容器才搬（不跨章搬）。 */
  window.__pgPullBack = function(){
    var pgs = document.querySelectorAll('.pagedjs_page');
    if (pgs.length < 2) return 0;
    var MM = 96 / 25.4;
    var BLANK_MIN = 60;                 /* mm：页尾空白阈值 */
    var areaOf = function(pg){ return pg.querySelector('.pagedjs_page_content'); };
    /* 排版块口径与 onePass 一致：pblk（章级容器）的直接子元素才是块；
       无 pblk 时退回 markdown-body 的直接子元素。 */
    var blocksOf = function(area){
      var root = area.querySelector('.markdown-body'), out = [], k, j;
      if (!root) return [];
      var conts = [];
      for (k = 0; k < root.children.length; k++) {
        var c = root.children[k];
        if (c.classList && c.classList.contains('pblk')) {
          for (j = 0; j < c.children.length; j++) conts.push(c.children[j]);
        } else conts.push(c);
      }
      for (k = 0; k < conts.length; k++) {
        var e = conts[k], r = e.getBoundingClientRect();
        if (r.height > 1) out.push(e);
      }
      return out;
    };
    var inWrap = function(el){
      return !!(el.closest && el.closest('[data-mde-frag],[data-mde-orphan],[data-mde-headfrag]'));
    };
    var pulled = 0, hidden = 0;
    var DBG = window.__pgPullDbg = [];
    for (var pass = 0; pass < 4; pass++) {
      var passPulled = 0;
      for (var i = 0; i < pgs.length - 1; i++) {
        var a = areaOf(pgs[i]), b = areaOf(pgs[i + 1]);
        var dbg0 = {i: i, skip: ''};
        DBG.push(dbg0);
        if (!a || !b) { dbg0.skip = 'noArea'; continue; }
        if (i === 0) { dbg0.skip = 'cover'; continue; }    /* 封面不动 */
        if (a.querySelector('.full-page,.page-region') ||
            b.querySelector('.full-page,.page-region')) { dbg0.skip = 'fullpage'; continue; }
        var ua = blocksOf(a);
        if (!ua.length) { dbg0.skip = 'noBlocksA'; continue; }
        var last = ua[ua.length - 1];
        var parI = last.parentElement;
        if (!parI || parI === a) { dbg0.skip = 'noParI'; continue; }
        if (inWrap(parI)) { dbg0.skip = 'inWrapParI'; continue; }
        var ar = a.getBoundingClientRect();
        var lastBottom = last.getBoundingClientRect().bottom;
        var blank = (ar.bottom - lastBottom) / MM;
        if (blank < BLANK_MIN) { dbg0.skip = 'blank' + blank.toFixed(0); continue; }
        var blocks = blocksOf(b);
        var dbg = {i: i, blank: +blank.toFixed(1), nblk: blocks.length,
                   lastTag: last.tagName, parICls: String(parI.className || ''),
                   stop: ''};
        DBG.push(dbg);
        if (!blocks.length) { dbg.stop = 'noBlocks'; continue; }
        var moved = [];
        for (var bi = 0; bi < blocks.length; bi++) {
          var el = blocks[bi];
          /* 表格续片壳 / 含表格的块：不搬（拼缝另有 __pgFixTableFrags 负责） */
          if (inWrap(el)) { dbg.stop = 'inWrap:' + el.tagName; break; }
          if (el.tagName === 'TABLE' || el.querySelector('table')) {
            dbg.stop = 'table:' + el.tagName; break;
          }
          var pair = [el], h = el.getBoundingClientRect().height;
          var mt = parseFloat(getComputedStyle(el).marginTop) || 0;
          /* 标题必须与其后继块成对搬（否则造出页尾孤标题） */
          if (/^H[1-6]$/.test(el.tagName)) {
            if (bi + 1 >= blocks.length) { dbg.stop = 'headNoNext'; break; }
            var nx = blocks[bi + 1];
            if (nx.tagName === 'TABLE' || nx.querySelector('table') || inWrap(nx)) {
              dbg.stop = 'headNextBad'; break;
            }
            pair.push(nx);
            h += nx.getBoundingClientRect().height +
                 (parseFloat(getComputedStyle(nx).marginTop) || 0);
            bi++;
          }
          if (lastBottom + mt + h + 2 > ar.bottom) { dbg.stop = 'nofit'; break; }
          /* 同容器才搬（不跨章/不跨结构搬） */
          var parN = el.parentElement;
          if (!parN || parN === b) { dbg.stop = 'noParN'; break; }
          if (parN.tagName !== parI.tagName ||
              String(parN.className || '') !== String(parI.className || '')) {
            dbg.stop = 'parMismatch:' + parN.tagName + '.' + String(parN.className || '') +
                       ' vs ' + parI.tagName + '.' + String(parI.className || '');
            break;
          }
          dbg.stop = 'moved:' + pair.length;
          for (var pi = 0; pi < pair.length; pi++) {
            parI.appendChild(pair[pi]);
            moved.push(pair[pi]);
            pulled++;
            passPulled++;
          }
          var lr = pair[pair.length - 1].getBoundingClientRect();
          lastBottom = lr.bottom;
          if (moved.length >= 24) break;                   /* 安全上限 */
        }
        if (!moved.length) continue;
        /* 溢出回退：搬完后若本页内容超出页底，撤回搬入的块 */
        var aft = a.getBoundingClientRect();
        var over = 0, all2 = blocksOf(a);
        for (var q = 0; q < all2.length; q++) {
          var rr = all2[q].getBoundingClientRect();
          if (rr.bottom > aft.bottom + 1) over = rr.bottom - aft.bottom;
        }
        if (over > 0) {
          for (var mi = moved.length - 1; mi >= 0; mi--) {
            var node = moved[mi];
            if (node.parentNode) node.parentNode.removeChild(node);
            pulled--;
            passPulled--;
          }
          dbg.stop += '(overflow-rolled-back)';
          continue;
        }
        /* 后页被搬空 → 隐藏（与拼页同一套隐藏口径） */
        if (!blocksOf(b).length) {
          pgs[i + 1].style.display = 'none';
          pgs[i + 1].setAttribute('data-pg-hide', '1');
          hidden++;
        }
      }
      if (!passPulled) break;     /* 不动点：没有新搬移即停 */
    }
    if (pulled) window.__pgPulled = pulled;
    if (hidden) {
      window.__pgHiddenPages = (window.__pgHiddenPages || 0) + hidden;
    }
    return pulled;
  };
  function splitTable(T, pgBot, pvTop){
    T.setAttribute('data-mde-split', '1');
    try { (window.__mdeCalls = window.__mdeCalls || []).push({
      t: (T.rows[0] ? T.rows[0].textContent || '' : '').trim().slice(0, 8),
      nbody: T.tBodies.length ? T.tBodies[0].rows.length : -1,
      pgBot: Math.round(pgBot)}); } catch (e0) {}
    var bodyRows = [];
    for (var bi = 0; bi < T.tBodies.length; bi++)
      for (var ri = 0; ri < T.tBodies[bi].rows.length; ri++)
        bodyRows.push(T.tBodies[bi].rows[ri]);
    if (!bodyRows.length) return false;
    /* v2.29.7 表自身高度优先（治本）：页位置模拟与 Paged.js 实排必然有偏差
       （行高/孤行/avoid 连带顺延逐页累积，实测偏差可达半页），模拟一旦误判
       「首行放不下」就会把整表推去下一页（orphan/break-before:page），
       留下大片空白（2026-11-03 主人截图：② 表仅 51mm，页底却空 172mm）。
       表自身一页装得下时，根本不该按位置拆——钉列宽 + 整表不可拆，让
       Paged.js 把它放在放得下的位置（放不下则整表下移，留白 < 表高，
       属正常排版；且不会被原生二切丢表头）。 */
    var thAll = 0;
    for (var hi = 0; hi < bodyRows.length; hi++)
      thAll += bodyRows[hi].getBoundingClientRect().height;
    var thH = T.tHead ? T.tHead.getBoundingClientRect().height : 0;
    var tcs0 = window.getComputedStyle(T);
    var tm0 = parseFloat(tcs0.marginTop) || 0, tmb0 = parseFloat(tcs0.marginBottom) || 0;
    if (thAll + thH + tm0 + tmb0 <= PGH - 2) {
      var colW0 = [], refR0 = T.rows[0];
      for (var ci0 = 0; ci0 < refR0.cells.length; ci0++)
        colW0.push(refR0.cells[ci0].getBoundingClientRect().width);
      if (!T.querySelector('colgroup')) T.insertBefore(colgroupOf(T, colW0), T.firstChild);
      T.setAttribute('data-mde-keep', '1');
      try { window.__mdeCalls[window.__mdeCalls.length - 1].keep = 1; } catch (e1) {}
      return false;
    }
    /* 首页装得下的行数（行底 ≤ pgBot，行序单调故可顺序数） */
    var fit = 0;
    while (fit < bodyRows.length &&
           bodyRows[fit].getBoundingClientRect().bottom - pvTop <= pgBot + 0.5) fit++;
    if (!fit) {
      /* 首行就放不下：整表推新页（消灭孤表头），不拆。
         断页挂在 div 包裹层——Paged.js 只认块级元素上的 break-before */
      var ow = document.createElement('div');
      ow.setAttribute('data-mde-orphan', '1');
      ow.style.width = PGW + 'px';
      ow.style.maxWidth = PGW + 'px';
      T.parentNode.insertBefore(ow, T);
      ow.appendChild(T);
      return true;
    }
    var colW = [], refRow = T.rows[0];
    for (var ci = 0; ci < refRow.cells.length; ci++)
      colW.push(refRow.cells[ci].getBoundingClientRect().width);
    try { window.__mdeCalls[window.__mdeCalls.length - 1].fit = fit; } catch (e0) {}
    var rowH = bodyRows.map(function(r){ return r.getBoundingClientRect().height; });
    var theadH = T.tHead ? T.tHead.getBoundingClientRect().height : 0;
    /* 首片先钉列宽（移走剩余行后列宽不重排），再挪行 */
    T.insertBefore(colgroupOf(T, colW), T.firstChild);
    /* v2.27.0 片高预算必须扣掉表格自身的上下 margin：原式只减了表头高和
       1px，而 .markdown-body table 带 margin:1em 0（15px×2）。续片算出的
       片高于是贴着页心（实测 934 vs 页心 933.54，只超 0.46px），Paged.js
       一放不下就把整个 frag 留在原处、按原文档宽度（2451px）铺开——纸面上
       就是一张超宽表叠在第 2 页。margin 实测获取，不写死，字号变了也跟得上。 */
    var _tcs = window.getComputedStyle(T);
    var _mt = parseFloat(_tcs.marginTop) || 0;
    var _mb = parseFloat(_tcs.marginBottom) || 0;
    var rest = fit, prev = T, budget = PGH - theadH - _mt - _mb - 2;
    if (rest < bodyRows.length) {
      /* v2.29.6（A'）首片不可拆壳：预拆 fit 按模拟位置算，实排位置漂移时
         首片可能被 Paged.js 原生二切——表头壳与行分离（thead-only 表 +
         无表头行表，2026-11-03 探针4 实锤），拼页判据 fail-closed 直接
         拒拼。首片整盒 break-inside:avoid：放不下就整体推页，与续片同页
         相邻，拼页拉行必然成功（漂移无害化，不依赖模拟精度）。 */
      var hw = document.createElement('div');
      hw.setAttribute('data-mde-headfrag', '1');
      hw.style.width = PGW + 'px';
      hw.style.maxWidth = PGW + 'px';
      T.parentNode.insertBefore(hw, T);
      hw.appendChild(T);
      prev = hw;   /* 续片必须插在壳外（首片壳之后），不能进壳 */
    }
    while (rest < bodyRows.length) {
      var take = 0, acc = 0;
      while (rest + take < bodyRows.length &&
             acc + rowH[rest + take] <= budget + 0.5) {
        acc += rowH[rest + take]; take++;
      }
      if (!take) take = 1;   /* 单行超页心：单独成片允许溢出（退化态） */
      var frag = T.cloneNode(false);   /* 属性/类/style 随片走，无子节点 */
      frag.appendChild(colgroupOf(T, colW));
      if (T.tHead) frag.appendChild(T.tHead.cloneNode(true));
      var tb = document.createElement('tbody');
      for (var k = 0; k < take; k++) tb.appendChild(bodyRows[rest + k]);
      frag.appendChild(tb);
      /* 断页挂 div 包裹层（Paged.js 对 table 的 break-before 无视） */
      var wrap = document.createElement('div');
      wrap.setAttribute('data-mde-frag', '1');
      /* v2.27.0 包裹层钉版心宽：不带宽度时它继承原文档 markdown-body 的
         实际宽度（实测 2451px），于是 @@ table 的 width:50% 在那里算成
         2123px，纸面上就是一条横贯全页的超宽表。钉住后不论它落在页盒内
         还是残留在原文档，百分比都按版心算。 */
      wrap.style.width = PGW + 'px';
      wrap.style.maxWidth = PGW + 'px';
      wrap.appendChild(frag);
      if (prev.nextSibling) prev.parentNode.insertBefore(wrap, prev.nextSibling);
      else prev.parentNode.appendChild(wrap);
      prev = wrap;
      rest += take;
    }
    return true;
  }
  imgsReady(function(){
    /* 诊断开关（v2.29.7，默认关闭）：window.__mdeNoSplit=1 时跳过静态预拆，
       直接让 Paged.js 原生分页——用于评估「去预拆」路线（原生 thead 重复
       + 自钉 colgroup 保列宽）是否成立。正式路径不设此变量，行为不变。 */
    if (window.__mdeNoSplit) {
      try { window.__mdeSplitErr = 'nosplit'; } catch (e0) {}
      startPaged();
      return;
    }
    var splitErr = '';
    try {
      /* 关键：分页前的裸文档宽度=视口宽（不是版心），行高/列宽全部失真
         （实测首表 1264px 宽、行高 58 vs 版心下 78）。先钉版心宽再测量。 */
      var root0 = document.getElementById('paged-content');
      root0.style.width = PGW + 'px';
      root0.style.margin = '0';
      var g = 0;
      var pvTop = root0.getBoundingClientRect().top;
      while (true) {
        try {
          if (!onePass(pvTop)) break;
        } catch (e) {
          /* 单轮失败不静默：留现场（诊断锚），后续表退化交 Paged.js 自然断 */
          splitErr = String(e) + ' @g=' + g;
          break;
        }
        pvTop = root0.getBoundingClientRect().top;
        if (++g >= 300) break;
      }
    } catch (e) { splitErr = String(e) + ' @outer'; }
    if (splitErr) { try { window.__mdeSplitErr = splitErr; } catch (e2) {} }
    startPaged();
  });
})();
"""

PAGED_FILLER_TMPL = """
(function(){
  var tpl = __TPL__;
  var sel = __SEL__;
  var size = __SIZE__;
  var lastN = -1, stable = 0;
  var mo = new MutationObserver(function(){ lastN = -1; });
  mo.observe(document.body, {childList:true, subtree:true});
  /* 纯目录页判定：页内有目录且无任何正文标题锚——目录不计入页码（6.4） */
  function tocOnly(pg){
    return !!(pg.querySelector('.md-toc-wrap') && !pg.querySelector('[id^="md-h-"]'));
  }
  function pageOf(el){
    var n = el;
    while(n && !(n.classList && n.classList.contains('pagedjs_page'))) n = n.parentNode;
    return n;
  }
  /* v2.17.0 罗马数字（减法对标准写法）。1→i 4→iv 9→ix 40→xl 399→cccxcix；
     超出 1~3999 回落阿拉伯数字（罗马记法本身到此为止，不硬凑） */
  function toRoman(v, up){
    var n = Math.floor(v);
    if(!(n > 0) || n > 3999) return String(v);
    var M = [[1000,'m'],[900,'cm'],[500,'d'],[400,'cd'],[100,'c'],[90,'xc'],
             [50,'l'],[40,'xl'],[10,'x'],[9,'ix'],[5,'v'],[4,'iv'],[1,'i']];
    var s = '';
    for(var k=0;k<M.length;k++){ while(n >= M[k][0]){ s += M[k][1]; n -= M[k][0]; } }
    return up ? s.toUpperCase() : s;
  }
  /* v2.19.1 页码回填改为可重入的 window.__pgFill，由 PagedConfig.after
     （Paged.js 排版全部完成的官方回调，先于 polyfill 预置）触发，可重复
     执行、每次整表重算。旧实现把回填塞在轮询里「页数 0.9s 不变即判定
     完成并永久停机」：长文档分页途中任一重块（公式/长图切片/大表）卡过
     0.9s 就提前回填，此刻后方标题尚未落到任何页，pageOf 找不到页直接
     continue，此后再不补——目录后半条目页码截断。 */
  window.__pgFill = function(){
    var pgs = document.querySelectorAll('.pagedjs_page');
    var n = pgs.length;
    if(!n) return;
    var skip = [], shown = [], reg = [], P = 0, c = 0, i, k;
    for(i=0;i<n;i++){ skip[i] = tocOnly(pgs[i]); if(!skip[i]) P++; }
    /* v2.17.0 页区归属：起止都强制断页，一页至多属一个区，取第一个即可。
       data-pr-id 区分**区域实例**——两个相邻的 {1} 区各自从 1 起；
       Paged.js 拆页是 cloneNode(false)，属性随片段走，续页仍是同一个 id。 */
    for(i=0;i<n;i++){
      var rel = pgs[i].querySelector('.page-region[data-pn]');
      reg[i] = rel
        ? {id: rel.getAttribute('data-pr-id') || '', pn: rel.getAttribute('data-pn') || ''}
        : null;
    }
    /* 区域外的全文连续号：跳过纯目录页与所有区域页（区域页自成体系） */
    for(i=0;i<n;i++){
      if(skip[i] || reg[i]){ shown[i] = 0; continue; }
      shown[i] = ++c;
    }
    /* 每区总页数 + 区内序号：每区从 1 重编，noll 的页既不编号也不占号 */
    var tot = {}, idx = {};
    for(i=0;i<n;i++){
      if(!reg[i] || skip[i] || reg[i].pn === 'noll') continue;
      tot[reg[i].id] = (tot[reg[i].id] || 0) + 1;
    }
    for(i=0;i<n;i++){
      if(!reg[i] || skip[i] || reg[i].pn === 'noll') continue;
      idx[reg[i].id] = (idx[reg[i].id] || 0) + 1;
      reg[i].no = idx[reg[i].id];
      reg[i].all = tot[reg[i].id];
    }
    /* 该页页脚显示串：区域外=阿拉伯全文号；noll=空；区内=按档位形态 */
    function label(t){
      var r = reg[t];
      if(skip[t]) return '';
      if(!r) return String(shown[t]);
      if(r.pn === 'noll') return '';
      if(r.pn === 'i') return toRoman(r.no, false);
      if(r.pn === 'I') return toRoman(r.no, true);
      return String(r.no);
    }
    /* {N}：区内=本区总页数（形态随区）；区外=全文可编号页数，与 {P} 同值——
       这样没写页区的文档输出与 v2.16.0 逐字节一致 */
    function totalOf(t){
      var r = reg[t];
      if(r && r.pn !== 'noll' && r.all) return {v: r.all, r: r};
      return {v: P, r: null};
    }
    function fmt(o){
      if(o.r && o.r.pn === 'i') return toRoman(o.v, false);
      if(o.r && o.r.pn === 'I') return toRoman(o.v, true);
      return String(o.v);
    }
    for(i=0;i<n;i++){
      if(skip[i]) continue;
      var _r = reg[i];
      if(_r && _r.pn === 'noll') continue;   /* 区内不印：margin box 留空占位 */
      /* 外侧奇右偶左（6.4）：按**显示号**的奇偶，不是物理页序（区内重编后
         两者不同；固定位置模式 odd/even 同盒） */
      var pnum = _r ? _r.no : shown[i];
      var boxSel = (pnum % 2 === 1) ? sel.odd : sel.even;
      var el = pgs[i].querySelector(boxSel);
      if(el){
        el.textContent = tpl.replace('{p}', label(i))
                            .replace('{P}', String(P))
                            .replace('{N}', fmt(totalOf(i)));
        el.style.fontSize = size + 'pt';
        el.style.color = '#666';
      }
    }
    /* 目录条目页码：按标题锚真实落页的显示页码回填（口径与页脚严格同源，
       所以罗马区写 iii、noll 区不给页码，不会出现「页脚 iii 目录 3」）；
       点线引导 + 页码右对齐列（6.4 目录规范） */
    var links = document.querySelectorAll('.md-toc a[href^="#md-h-"]');
    for(i=0;i<links.length;i++){
      var href = links[i].getAttribute('href') || '';
      var dst = document.getElementById(decodeURIComponent(href.slice(1)));
      if(!dst) continue;
      var dpg = pageOf(dst);
      var di = -1;
      for(k=0;k<n;k++){ if(pgs[k] === dpg){ di = k; break; } }
      if(di < 0 || skip[di]) continue;
      var lb = label(di);
      if(!lb) continue;      /* 兜底：noll 区标题已不进目录（v2.19.0），理论不达 */
      /* v2.19.1 幂等回填：after 可多次触发，已填的只改文本，不重复加点线 */
      var sp = links[i].querySelector('.md-toc-pg');
      var dots = links[i].querySelector('.toc-dots');
      if(!dots){
        dots = document.createElement('span');
        dots.className = 'toc-dots';
        links[i].appendChild(dots);
      }
      if(!sp){
        sp = document.createElement('span');
        sp.className = 'md-toc-pg';
        links[i].appendChild(sp);
      }
      sp.textContent = lb;
    }
  };
  /* 兜底轮询：仅在 after 信号失效（polyfill 缺失或报错）时才会触发——
     判定窗口 0.9s 放宽到 6s（页数连续 20 轮不变），且只是先填一版，
     随后真正的 after 到达仍会整表覆盖 */
  var iv = setInterval(function(){
    var pgs = document.querySelectorAll('.pagedjs_page');
    var n = pgs.length;
    if(!n) return;
    if(n !== lastN){ lastN = n; stable = 0; return; }
    if(++stable < 20) return;
    clearInterval(iv); mo.disconnect();
    window.__pgFill();
  }, 300);
})();
"""


def _strip_tags(s):
    return re.sub(r"<[^>]+>", "", s)




def build_standalone_html(md_path, body_html, ts_css, page_cfg=None,
                          default_font=None):
    """普通 .html 导出组装（py 全权：图片路径还原 + katex css + 排版样式）。
    版心宽度按排版 page 节（纸宽−左右边距，mm），与预览栏/打印版口径一致
    （此前写死 max-width:820px，{N} 图片宽度语义随版心漂移）。"""
    katex_css = ""
    kp = os.path.join(HERE, "katex", "katex.min.css")
    if os.path.exists(kp):
        katex_css = io.open(kp, encoding="utf-8").read().replace(
            "url(fonts/", "url(/static/katex/fonts/")
    # 版心宽（mm）：纸宽−左右边距（与预览栏 applyPaperWidth 同口径）。
    # v2.16.0 起提前到这里：实图输出要按版心宽算每张图的目标像素。
    _pc = page_cfg or {}
    _paper = _pc.get("paper", "A4")
    _pwv = 0.0
    if _paper == "custom":
        try:
            _pwv = float(_pc.get("pw") or 0)
        except Exception:
            _pwv = 0
        if _pwv <= 0:
            _paper = "A4"
    if _paper == "custom":
        _w_mm = _pwv
    else:
        _w_mm = PAPER_W_MM.get(_paper, 210.0)
    try:
        _mlv = float(_pc.get("ml", 18))
        _mrv = float(_pc.get("mr", 18))
    except Exception:
        _mlv, _mrv = 18.0, 18.0
    _w_mm = max(50.0, _w_mm - _mlv - _mrv)
    _img_mode = str(_pc.get("img") or "orig")
    out_dpi = 300 if _img_mode == "300" else (150 if _img_mode == "150" else 0)

    def _proxy(m):
        tag = m.group(0)
        sm = re.search(r'src="(/img\?[^"]+)"', tag)
        if not sm:
            return tag
        # group(1) 是完整的 /img?path=...&w=N，交给 parse_qs 解析（它自带 unquote；
        # 再手动 unquote 一次会把路径里的 % 二次解码）
        p = urllib.parse.parse_qs(
            urllib.parse.urlparse(sm.group(1)).query).get("path", [""])[0]
        p = p.replace("\\", "/")
        if out_dpi:
            pm = re.search(r'width:\s*([\d.]+)\s*%', tag)
            pct = 1.0
            if pm:
                try:
                    pct = min(max(float(pm.group(1)), 0.0), 100.0) / 100.0
                except ValueError:
                    pct = 1.0
                if pct <= 0.001:
                    pct = 1.0
            _u, _abs = _shrink_image(p, _img_target_px(_w_mm * pct, out_dpi))
            if _abs:
                # 派生件落 runtime 缓存：与 _slice/ 同策略，导出的 html 引绝对路径
                # （搬机器断图是既有行为，源图本来也是 file:// 绝对路径）
                p = _abs.replace("\\", "/")
        return tag[:sm.start()] + 'src="file:///' + p + '"' + tag[sm.end():]

    body = re.sub(r'<img[^>]*?src="/img\?path=[^"]+"[^>]*>', _proxy, body_html)
    # v2.27.1 full 背景图：内联 style 里的 /img? 引用代理成 file:///（背景保原图
    # 不降采样）。原实现直接 unquote 整个 "path=..." 串当路径拼 file:///，
    # 产物是 file:////img?path=... 这种死链（导出后永不显示）；且相对路径不按
    # 文档目录解析。两处一并修正：先取出真正的 path 参数，再按 md 目录补全。
    def _abs_img(p):
        p = p.replace("\\", "/")
        if not p:
            return p
        if os.path.isabs(p) or re.match(r"^[A-Za-z]:/", p):
            return p
        if re.match(r"^(https?:|file:|data:)", p, re.I):
            return p
        if md_path:
            return os.path.dirname(md_path).replace("\\", "/") + "/" + p
        return p

    def _proxy_bg(m):
        q = urllib.parse.parse_qs(
            urllib.parse.urlparse(m.group(1)).query).get("path", [""])[0]
        p = _abs_img(q)
        if not p:
            return m.group(0)
        return "background-image:url('file:///" + p + "')"
    # 引号有三种形态：序列化后是 &quot;（前端 innerHTML 落进导出模板时必然转义），
    # 直接拼字符串时是 ' 或 "。只认裸引号会整段漏过 —— 这正是原实现从未生效的原因。
    body = re.sub(
        r"background-image:\s*url\(\s*(?:&quot;|&#39;|['\"])?\s*"
        r"(/img\?path=[^)'\"&\s]+)\s*(?:&quot;|&#39;|['\"])?\s*\)",
        _proxy_bg, body)
    if md_path:
        mdir = os.path.dirname(md_path).replace("\\", "/")
        # 排除 data:（内嵌图/栅格化图表；历史缺陷：data: 被当相对路径拼上
        # 目录前缀，成 file:///dir/data:image/png;base64,... 垃圾 src）
        body = re.sub(r'src="(?!https?:|file:|data:|/|#)([^"]+)"',
                      lambda m: 'src="file:///%s/%s"' % (mdir, m.group(1)), body)
    m1 = re.search(r"<h1[^>]*>([\s\S]*?)</h1>", body)
    title = re.sub(r"<[^>]+>", "", m1.group(1)).strip() if m1 else "未命名文档"
    ts = ts_css.replace("#preview", ".markdown-body")
    html = ('<!DOCTYPE html>\n<html lang="zh-CN"><head><meta charset="UTF-8"><title>__TITLE__</title>'
        "<style>__KATEX__</style><style>div.md-math-block{overflow-x:auto;margin:.8em 0;}"
        "span.md-math-inline{white-space:nowrap;}__TS__</style>"
        '<style>body{font-family:__DEFFONT__;width:__CONTENTW__mm;max-width:none;'
        'margin:40px auto;padding:0;'
        'line-height:1.7;color:#222;}'
        'h1,h2{border-bottom:1px solid #eee;padding-bottom:.3em;}'
        'code{background:#f4f4f4;padding:.15em .4em;border-radius:4px;font-family:Consolas,monospace;}'
        # v2.33.0 与预览/打印同口径：折行，不给横向滚动。三条通道一旦各写
        # 一套，同一段代码在导出件里要拖才能看全、在纸上却是折好的。
        'pre{background:#f4f4f4;padding:14px;border-radius:8px;white-space:pre-wrap;overflow-wrap:anywhere;}'
        'blockquote{' + _quote_css() + '}'
        'table{border-collapse:collapse;width:100%;max-width:100%;table-layout:auto;}'
        'th,td{border:1px solid #ddd;padding:7px 12px;overflow-wrap:anywhere;}'
        # v2.33.0 @@ begin font：块级临时字体/字号。导出件没有别处提供
        # .mde-font 规则，必须自带这四条，否则「预览里换了字体、导出后没换」。
        # 特异性 (0,3,1) 压得过 ts_css 的 (0,1,1)。
        '.markdown-body .mde-font[data-ff] :is(p,h1,h2,h3,h4,h5,h6,blockquote,li,table,pre,code,figcaption,td,th,.mde-tabcap){font-family:var(--mff) !important;}'
        '.markdown-body .mde-font[data-ffw] :is(p,h1,h2,h3,h4,h5,h6,blockquote,li,table,pre,code,figcaption,td,th,.mde-tabcap){font-weight:var(--mff-w) !important;}'
        '.markdown-body .mde-font[data-ffi] :is(p,h1,h2,h3,h4,h5,h6,blockquote,li,table,pre,code,figcaption,td,th,.mde-tabcap){font-style:italic !important;}'
        '.markdown-body .mde-font[data-fs] :is(p,h1,h2,h3,h4,h5,h6,blockquote,li,table,pre,code,figcaption,td,th,.mde-tabcap){font-size:var(--mfs) !important;}'
        # v2.41.0 块级对齐（font{… l|r|c|j}）。这里 class 已被剥掉，只认 data-fa。
        '.markdown-body [data-fa] :is(p,h1,h2,h3,h4,h5,h6,blockquote,li,figcaption,.mde-tabcap){text-align:var(--mfa) !important;}'
        'li.u-solid{list-style-type:disc;}li.u-hollow{list-style-type:circle;}'
        'li.task{list-style:none;}'
        'p:has(>img){text-indent:0 !important;}'
        'p:has(>img[data-img-align="center"]){text-align:center !important;}'
        'p:has(>img[data-img-align="left"]){text-align:left !important;}'
        'p:has(>img[data-img-align="right"]){text-align:right !important;}'
        '.diagram{margin:.9em 0;text-align:center;overflow:hidden;border:1px solid #ddd;border-radius:6px;padding:10px;background:#f8f9fb;}'
        '.diagram svg{width:100% !important;max-width:100% !important;height:auto !important;display:block;margin:0 auto;}'
        '.diagram .mde-fig-acts svg{width:14px !important;height:14px !important;display:inline-block !important;}'
        '.diagram[data-diagram-align="center"]{margin-left:auto;margin-right:auto;}'
        '.diagram[data-diagram-align="right"]{margin-left:auto;}'
        '.diagram[data-diagram-align="left"]{margin-right:auto;}'
        '.fill-row{display:flex;gap:1em;margin:.6em 0;}'
        '.full-page{break-before:page;break-after:page;min-height:__PGCH__mm;display:flex;flex-direction:column;justify-content:center;}'
        '.full-page[data-full-pos="t"]{justify-content:flex-start;}'
        '.full-page[data-full-pos="b"]{justify-content:flex-end;}'
        '.page-region{break-before:page;break-after:page;}'
        '.page-region:last-child{break-after:auto;}'
        '.fill-col{min-width:0;}'
        '.fill-col img{width:100% !important;height:auto;}'
        '.fill-col table img{width:auto !important;max-width:100% !important;height:auto;}'
        '.fill-col .diagram{width:100% !important;}'
        '.fill-col .diagram svg{max-width:100%;height:auto;}'
        'img,svg{max-width:100%;}svg{height:auto;}a{color:#4a6cf7;}'
        '__FIGCAP____PAPER__</style></head><body class="markdown-body __TONE__">__BODY__'
        '<button id="__copyBtn" style="position:fixed;right:18px;bottom:18px;z-index:2147483647;'
        'padding:9px 16px;border:0;border-radius:8px;background:#4a6cf7;color:#fff;'
        'font:14px/1.2 -apple-system,BlinkMacSystemFont,sans-serif;'
        'cursor:pointer;box-shadow:0 2px 10px rgba(0,0,0,.25)">一键复制</button>'
        '<script>'
        'function __inlineClone(src){'
        'var props=["font-family","font-size","font-weight","font-style","font-variant",'
        '"color","background-color","text-align","line-height","text-decoration",'
        '"letter-spacing","vertical-align","text-indent","border-top","border-bottom",'
        '"border-left","border-right","padding","margin"];'
        'var c=src.cloneNode(true);'
        'var all=[c].concat([].slice.call(c.querySelectorAll("*")));'
        'all.forEach(function(el){'
        'if(!el.style)return;'
        'var cs=getComputedStyle(el),keep=[];'
        'props.forEach(function(p){var v=cs.getPropertyValue(p);'
        'if(v&&v!=="none"&&v!=="normal"&&v!=="0px"&&v!=="rgba(0, 0, 0, 0)")keep.push(p+":"+v);});'
        'el.removeAttribute("class");el.removeAttribute("id");'
        'if(keep.length)el.style.cssText=keep.join(";");else el.removeAttribute("style");});'
        'return c;}'
        'document.getElementById("__copyBtn").addEventListener("click",function(){'
        'var btn=this,mb=document.querySelector(".markdown-body");'
        'if(!mb)return;'
        'var clone=__inlineClone(mb);'
        'var html=clone.outerHTML;'
        'var plain=mb.innerText||"";'
        'function ok(){var t=btn.textContent;btn.textContent="已复制";setTimeout(function(){btn.textContent=t;},1500);}'
        'function compat(){try{var r=document.createRange();r.selectNode(mb);'
        'var s=getSelection();s.removeAllRanges();s.addRange(r);'
        'document.execCommand("copy");s.removeAllRanges();ok();}catch(e){btn.textContent="复制失败";}}'
        'try{'
        'if(window.ClipboardItem&&navigator.clipboard&&navigator.clipboard.write){'
        'var b1=new Blob([html],{type:"text/html"});'
        'var b2=new Blob([plain],{type:"text/plain"});'
        'navigator.clipboard.write([new ClipboardItem({"text/html":b1,"text/plain":b2})]).then(ok,compat);'
        '}else{compat();}'
        '}catch(e){compat();}'
        '});'
        '</script>'
        '</body></html>')
    html = html.replace("__TITLE__", html_module.escape(title))
    html = html.replace("__KATEX__", katex_css)
    html = html.replace("__TS__", ts)
    # v2.35.1 默认字体显性传递（同 build_paged_html 注释）：探出的预览
    # 实际字体写进 body 栈；探不出（环境回退不在候选表）维持纯泛型栈。
    _dfont = str(default_font or "").strip().replace('"', "")
    html = html.replace("__DEFFONT__",
                        ('-apple-system,BlinkMacSystemFont,"%s",sans-serif' % _dfont)
                        if _dfont
                        else "-apple-system,BlinkMacSystemFont,sans-serif")
    html = html.replace("__FIGCAP__", FIGCAP_BASE_CSS)
    # v2.27.1 纸张底色：正文取色由前端 ts_css 的 .markdown-body.md-tone-* 单源
    # 提供（同一份 ts-style 也进打印），这里只补「纸」本身——导出件是独立
    # 文件，html/body 必须自己上底色，否则深色纸两侧漏白。
    _tone = "dark" if str(_pc.get("tone") or "") == "dark" else "light"
    html = html.replace("__TONE__", "md-tone-" + _tone)
    html = html.replace("__PAPER__",
                        "html,body{background-color:#1a1a1c !important;}"
                        "*{-webkit-print-color-adjust:exact;print-color-adjust:exact;}"
                        if _tone == "dark" else "")
    html = html.replace("__CONTENTW__", ("%.2f" % _w_mm).rstrip("0").rstrip("."))
    # v2.26.6 拟页块页心高：纸高−上下边距（与预览/打印同口径，替代写死 250mm）
    if _paper == "custom":
        try:
            _pgh = float(_pc.get("ph") or 0)
        except Exception:
            _pgh = 0
        if _pgh <= 0:
            _pgh = 297.0
    else:
        _pgh = PAPER_H_MM.get(_paper, 297.0)
    try:
        _mtv = float(_pc.get("mt", 25))
        _mbv = float(_pc.get("mb", 25))
    except Exception:
        _mtv, _mbv = 25.0, 25.0
    _pgch = max(30.0, _pgh - _mtv - _mbv)
    html = html.replace("__PGCH__", ("%.2f" % _pgch).rstrip("0").rstrip("."))
    html = html.replace("__BODY__", body)
    return html


# ---------------------------------------------------------------------------
# docx 导出：依赖内置（随应用分发，无需联网）
#   - python-docx / lxml / latex2mathml / Pillow 的 cp311 wheel 一并归入
#     docxdeps/，随 MarkdownEditor-app 一起打包发布；
#   - 各包许可证文本收录于 docxdeps/LICENSES/，均为 BSD/MIT 等宽松许可，
#     可闭源分发、无需开源本应用代码，仅需随包附带其许可声明。
# ---------------------------------------------------------------------------
DOCX_DEPS = os.path.join(HERE, "docxdeps")
_docx_ready = False


def _ensure_docx_deps():
    """确保 docx 导出依赖可用。依赖随应用内置（docxdeps/），无需联网下载。"""
    global _docx_ready
    if _docx_ready:
        return True
    import sys
    # 1) 运行环境已可 import -> 直接用
    try:
        import docx  # noqa: F401
        import lxml  # noqa: F401
        import latex2mathml  # noqa: F401
        import PIL  # noqa: F401
        return True
    except Exception:
        pass
    # 2) 内置 docxdeps/ 已随应用分发 -> 加入 sys.path 复用
    if (os.path.isdir(os.path.join(DOCX_DEPS, "docx"))
            and os.path.isdir(os.path.join(DOCX_DEPS, "latex2mathml"))
            and os.path.isdir(os.path.join(DOCX_DEPS, "lxml"))
            and os.path.isdir(os.path.join(DOCX_DEPS, "PIL"))):
        sys.path.insert(0, DOCX_DEPS)
        _docx_ready = True
        return True
    raise RuntimeError(
        "docx 导出依赖缺失：找不到内置 docxdeps/ 目录"
        "（应在 MarkdownEditor-app/docxdeps/ 内随应用分发）")


# ── 原生打印（v2.30.0）─────────────────────────────────────────────
# 出片路径从「Paged.js 在浏览器里 JS 分页」改为「CSS 声明分页 + 浏览器原生
# 打印引擎」。依据 2026-11-03 双路对照实测（同内容/同纸张/同 CSS）：
#   Paged.js 路径 15 页、只排出 8/21 个 h2、8/25 张表（内容被吞），且有
#   height:0 的空壳页；原生路径 57 页、21/21 h2、25/25 表、内容完整。
# Paged.js 0.4.3 不实现 break-after:avoid / orphans / widows / thead 重复，
# 这三条正是书册排版规则的骨架——此前所有几何补丁都是在对抗这个残缺引擎。
# 原生引擎已实测支持：@page 的四向 margin box（counter(page)/counter(pages)）、
# print-color-adjust:exact 强制打印背景、thead 跨页重复、标题随文、孤行控制。
# 不支持：target-counter（目录页码）、leader()——目录页码列在原生模式下留空，
# 由「点线到右缘」保持版式（后续接入两遍法再填）。
def _css_quote(s):
    """CSS content 的字符串字面量（含引号转义）"""
    return json.dumps(s or "", ensure_ascii=False)


def _pn_content(tpl, with_total=True, total_value=None):
    """页码模板 -> CSS content 表达式。**这是兜底值，不是最终值。**

    '第 {p} 页 / 共 {P} 页' -> '"第 " counter(page) " 页 / 共 " counter(pages) " 页"'

    {p}=当页页码（CSS 计数器，准）、{P}=参与编号的总页数、{N}=本区总页数。
    {p} 走独立计数器 pnout（区外连续号，目录页/noll 区页/区页都 increment 0
    跳过，语义与预览侧 PAGED_FILLER 的 shown[] 一致——见 _native_page_css）。
    {P}/{N} 这里只能先填占位（{P}=counter(pages)=物理页数；{N} 用未定义计数器
    占位），因为 CSS 的 pages 计数器减不掉不编号的前件；真值由打印页里的
    __pnFill 量出来后整段改写（见 _PN_FILL_JS）。改写失败时留在这里的兜底值
    仍是一份合法页脚——不会印出占位符，只是总页数偏大。
    with_total=False 时丢弃 {P}/{N} 段（无总页数语境，Paged.js 旧路径用）。
    **判据必须是「模板里有 {P} 或 {N}」**：只按 {P} 判会让「{p} / {N}」这种
    只写 {N} 的模板整段丢掉 N，印出「3 / 」（2026-11-04 主人实测判例）。"""
    parts = re.split(r"(\{p\}|\{P\}|\{N\})", tpl or "{p}")
    out = []
    # 第二遍（宿主已量出真值）时 total_value = 纸面真实页数：{P}/{N} 直接
    # 写成字面量，**不再依赖页内脚本改写 CSS**。此前靠 __pnFill 把
    # counter(pn-region-pages) 换成数字，脚本一旦没跑完（时序/异常）页脚
    # 就印成「1 / 0」——数字该在出片时就定死，不该寄望运行时补救。
    _tv = str(int(total_value)) if total_value else ""
    for seg in parts:
        if seg == "{p}":
            out.append("counter(pnout)")
        elif seg == "{P}":
            if with_total:
                out.append(_css_quote(_tv) if _tv else "counter(pages)")
        elif seg == "{N}":
            # {N}=本区总页数。区外与 {P} 同值；有真值就写字面量，没有则用
            # 一个未定义的自定义计数器占位（合法 CSS，脚本改写前显示 0）。
            if with_total:
                out.append(_css_quote(_tv) if _tv
                           else "counter(pn-region-pages)")
        elif seg:
            out.append(_css_quote(seg))
    return " ".join(out) if out else "counter(page)"


# 罗马 1~3999（与页内脚本 toRoman 同表同序；之外回落阿拉伯——同口径）
_ROMAN_TBL = ((1000, "m"), (900, "cm"), (500, "d"), (400, "cd"), (100, "c"),
              (90, "xc"), (50, "l"), (40, "xl"), (10, "x"), (9, "ix"),
              (5, "v"), (4, "iv"), (1, "i"))


def _pn_roman(n):
    """整数 -> 小写罗马串。区静态规则的 {N} 用（罗马区的 N 也按罗马印）。"""
    n = int(n)
    if n <= 0 or n > 3999:
        return str(n)
    out = []
    for _v, _s in _ROMAN_TBL:
        while n >= _v:
            out.append(_s)
            n -= _v
    return "".join(out)


def _pn_region_content(tpl, P, nval, pexpr):
    """区页脚 content 表达式：与页内脚本 contentFor 严格同构——
    {p}=调用方给的区计数器表达式（counter(pnregK[,roman])）、
    {P}=全文参与编号页数（字面量）、{N}=本区页数（字面量，罗马区已转罗马）。"""
    parts = re.split(r"(\{p\}|\{P\}|\{N\})", tpl or "{p}")
    out = []
    for seg in parts:
        if seg == "{p}":
            out.append(pexpr)
        elif seg == "{P}":
            out.append(_css_quote(str(P)) if P else "counter(pages)")
        elif seg == "{N}":
            out.append(_css_quote(str(nval)))
        elif seg:
            out.append(_css_quote(seg))
    return " ".join(out) if out else pexpr


_PN_FILL_JS = r"""
(function(){
  var CFG = window.__PNCFG || {};
  var CW = +CFG.cw || 0, CH = +CFG.ch || 0;
  function ready(err){
    if (err) { try { window.__pnFail = String(err); } catch(e){} }
    window.__pnReady = 1;
  }
  if (!CW || !CH) { ready('no-geom'); return; }

  function q(s){
    return '"' + String(s).replace(/\\/g, '\\\\').replace(/"/g, '\\"') + '"';
  }
  /* 罗马数字（与预览侧 PAGED_FILLER 同一张表；1~3999 之外回落阿拉伯） */
  function toRoman(v, up){
    var n = Math.floor(v);
    if(!(n > 0) || n > 3999) return String(v);
    var M = [[1000,'m'],[900,'cm'],[500,'d'],[400,'cd'],[100,'c'],[90,'xc'],
             [50,'l'],[40,'xl'],[10,'x'],[9,'ix'],[5,'v'],[4,'iv'],[1,'i']];
    var s = '';
    for(var k=0;k<M.length;k++){ while(n >= M[k][0]){ s += M[k][1]; n -= M[k][0]; } }
    return up ? s.toUpperCase() : s;
  }
  /* 模板 -> content 值。{p} 用调用方给的计数器表达式（区外 counter(pnout)、
     区内 counter(pnregK[,roman])）；{P}/{N} 由 JS 实测后以静态字符串传入，
     必须包成字符串字面量：content 不接受裸数字（`content:"共 " 3 " 页"`
     整条声明会被丢弃，实测判例），一律走 q()。 */
  function contentFor(total, regN, pExpr){
    var parts = String(CFG.tpl || '{p}').split(/(\{p\}|\{P\}|\{N\})/);
    var out = [];
    for (var i = 0; i < parts.length; i++){
      var s = parts[i];
      if (!s) continue;
      if (s === '{p}') { out.push(pExpr || 'counter(pnout)'); }
      else if (s === '{P}') { out.push(q(total)); }
      else if (s === '{N}') { out.push(q(regN)); }
      else { out.push(q(s)); }
    }
    return out.length ? out.join(' ') : (pExpr || 'counter(pnout)');
  }
  function boxRule(sel, content){
    return sel + '{content:' + content + ';font-size:' + (+CFG.size || 9)
         + 'pt;color:#666;}';
  }
  /* 一整套页脚规则；name 空 = 默认页，非空 = 页区命名页；incr = 该页的
     counter-increment 声明（页上下文，每页执行一次：默认页 pnout +1，
     目录/noll 页 pnout 0 跳号，区页 pnout 0 + 区计数器 +1）。 */
  function pageRules(name, content, incr){
    var base = name ? ('@page ' + name) : '@page';
    var css = base + '{' + (incr || '');
    if (CFG.pos === 'outer'){
      css += boxRule('@bottom-right', content) + '@bottom-left{content:none;}';
    } else {
      css += boxRule(CFG.box || '@bottom-center', content);
    }
    css += '}';
    if (CFG.pos === 'outer'){
      css += base + ':right{' + boxRule('@bottom-right', content)
           + '@bottom-left{content:none;}}';
      css += base + ':left{' + boxRule('@bottom-left', content)
           + '@bottom-right{content:none;}}';
    }
    return css;
  }

  /* 测量盒的断页规则——打印里每一条 break-*:page 都要在这里镜像成 column。
     漏一条就少一页（2026-11-04 实测：漏了 .page-region 的 break-after，
     真值 7 页量出 5 页，逐个标题错 1~2 页）。加打印规则时同步加这里。 */
  var MEAS_CSS = ''
    + '#pnmeas h1,#pnmeas .page-region,#pnmeas .full-page,#pnmeas .full-page + *,'
    + '#pnmeas .mde-blank[data-blank="break"],'
    + '#pnmeas .md-toc-wrap{break-before:column !important;}'
    + '#pnmeas .page-region,#pnmeas .md-toc-wrap{break-after:column !important;}'
    + '#pnmeas .page-region:last-child{break-after:auto !important;}'
    /* 整页块：打印走命名页（margin 0、整张纸），多列里没有命名页可用，
       按「独占一列」处理；屏幕态那套负 margin 撑到纸边的规则要清掉。 */
    + '#pnmeas .full-page{margin:0 !important;padding:0 !important;'
    + 'width:auto !important;min-height:0 !important;height:' + CH + 'px !important;'
    + 'max-height:' + CH + 'px !important;overflow:hidden !important;}'
    + '#pnmeas img{max-width:100% !important;}'
    + '#pnmeas .mde-fig-acts{display:none !important;}';
    /* 注意：不要把 h2/h3{break-after:avoid}、orphans/widows、tr/blockquote
       break-inside 镜像进来——2026-11-04 实测加了之后 65 页指南的测量从
       少 1 页变成少 2 页：多列上下文对这些规则的执行比打印分页**更激进**，
       镜像反而扩大漂移。漂移只能从分片差异个案修（见 _drift_cols 插桩）。 */

  function colOf(el, x0){
    return Math.round((el.getBoundingClientRect().left - x0) / CW) + 1;
  }

  /* 逐页归类编号——与预览侧 PAGED_FILLER 完全同语义：
     front（目录页 + 全部 noll 区页）不编号不占号；区页按区重编（区内跨页
     续算）；区外连续号跳过以上所有页。实施不走 counter-reset（挂命名页会
     把整区冻在同一号，实测判例），靠 CSS 侧 pnout/pnregK 的 increment 0/1
     完成跳号与重编；这里量出每页的「显示号」供目录条目与 {P}/{N} 使用。 */
  function measure(box){
    var x0 = box.getBoundingClientRect().left;
    var total = Math.max(1, Math.round(box.scrollWidth / CW));
    var i, k;
    /* 标题落页（目录条目的号从这儿来）。
       真值优先：CFG.truePages.headPages 是宿主从打印引擎的 PDF 文本里读出的
       「标题在纸面第几页」。测量盒只能按列宽除，表头重复/孤行/禁断块这些
       打印规则它一概不知，长表之后整体偏早（实测页脚真值 P=4 而目录写 3）。
       没有真值的标题退回估算。 */
    var head = {};
    var hs = box.querySelectorAll('[id^="md-h-"]');
    var THP = (CFG && CFG.truePages && CFG.truePages.headPages) || null;
    if (THP){
      /* 保护：估算与真值差距过大时整体不用真值。硬用会让落页越过 kind[]
         的范围，那些条目会拿到错号甚至空号，比统一估算更难排查。 */
      var mx = 0;
      for (var hq in THP){ var hv = +THP[hq]; if (hv > mx) mx = hv; }
      if (mx > total + 2) THP = null;
    }
    for (i = 0; i < hs.length; i++){
      var hp = THP ? +THP[hs[i].id] : 0;
      var hcol = hp > 0 ? hp : colOf(hs[i], x0);
      head[hs[i].id] = hcol;
      if (hcol > total) total = hcol;      /* 落页越界时扩表，别留空洞 */
    }
    /* 目录页跨度（目录可跨页；条目回填会改行宽，所以要量在回填之后） */
    var tocLo = 0, tocHi = 0;
    var tw = box.querySelector('.md-toc-wrap');
    if (tw){
      tocLo = tocHi = colOf(tw, x0);
      var tk = tw.querySelectorAll('*');
      for (k = 0; k < tk.length; k++){
        var tc = colOf(tk[k], x0);
        if (tc < tocLo) tocLo = tc;
        if (tc > tocHi) tocHi = tc;
      }
    }
    /* 页区跨度：非 noll 区要生成命名页；noll 区只记跨度（不编号不占号） */
    var regs = [], noll = [];
    var rs = box.querySelectorAll('.page-region[data-pr-id]');
    for (i = 0; i < rs.length; i++){
      var r = rs[i], pn = r.getAttribute('data-pn') || '';
      var lo = colOf(r, x0), hi = lo;
      var kids = r.querySelectorAll('*');
      for (k = 0; k < kids.length; k++){
        var c = colOf(kids[k], x0);
        if (c < lo) lo = c;
        if (c > hi) hi = c;
      }
      if (pn === 'noll') { noll.push({lo: lo, hi: hi}); }
      else {
        regs.push({id: r.getAttribute('data-pr-id') || '', pn: pn,
                   pages: Math.max(1, hi - lo + 1), lo: lo, hi: hi});
      }
    }
    var kind = [], no = [], rom = [];
    var outCnt = 0, regCnt = [], ri;
    for (i = 0; i <= total; i++){ kind[i] = 'f'; no[i] = 0; rom[i] = false; }
    for (i = 0; i < regs.length; i++) regCnt[i] = 0;
    for (i = 1; i <= total; i++){
      if (tocLo > 0 && i >= tocLo && i <= tocHi) continue;
      var inN = false;
      for (k = 0; k < noll.length; k++)
        if (i >= noll[k].lo && i <= noll[k].hi){ inN = true; break; }
      if (inN) continue;
      var inR = -1;
      for (ri = 0; ri < regs.length; ri++)
        if (i >= regs[ri].lo && i <= regs[ri].hi){ inR = ri; break; }
      if (inR >= 0){
        regCnt[inR]++;
        kind[i] = 'r' + inR; no[i] = regCnt[inR];
        rom[i] = (regs[inR].pn === 'i' || regs[inR].pn === 'I');
      } else {
        outCnt++;
        kind[i] = 'o'; no[i] = outCnt;
      }
    }
    /* {P}=参与编号的页数 = 区外页 + 非 noll 区页（目录页与 noll 页不计，
       与预览侧 P 的口径一致） */
    var P = outCnt;
    for (i = 0; i < regs.length; i++) P += regs[i].pages;
    /* 标题显示串：区外阿拉伯、区内按档位（罗马区条目写 iii）、前件不给号 */
    var headDisp = {};
    for (var id in head){
      var c = head[id], kk = kind[c];
      if (!kk || kk === 'f'){ headDisp[id] = ''; continue; }
      if (kk === 'o'){ headDisp[id] = String(no[c]); continue; }
      /* 区页：kk='rK'。regs[K] 必须存在——真值把标题页号推到测量盒范围外
         时索引会越界，越界就退回阿拉伯号，别让一个 undefined 把整段目录
         回填打断（目录页码与页脚是两件事，不能一起死）。 */
      var _ri = +('' + kk).slice(1), _rr = regs[_ri];
      headDisp[id] = (rom[c] && _rr)
                   ? toRoman(no[c], _rr.pn === 'I')
                   : String(no[c]);
    }
    return {total: total, headDisp: headDisp, regs: regs, P: Math.max(1, P)};
  }

  /* 目录条目回填：点线 + 页码（显示串与页脚严格同源：罗马区条目写 iii、
     前件条目不给号——不会出现「页脚 iii 目录 3」） */
  function fillToc(m){
    var links = document.querySelectorAll('.md-toc a[href^="#md-h-"]');
    for (var i = 0; i < links.length; i++){
      var a = links[i];
      var href = a.getAttribute('href') || '';
      var id = href.slice(1);
      try { id = decodeURIComponent(id); } catch(e){}
      var n = m.headDisp[id];
      if (!n) continue;                 /* 前件/不编号区里的标题不给页码 */
      var dots = a.querySelector('.toc-dots');
      var sp = a.querySelector('.md-toc-pg');
      if (!dots){ dots = document.createElement('span'); dots.className = 'toc-dots'; a.appendChild(dots); }
      if (!sp){ sp = document.createElement('span'); sp.className = 'md-toc-pg'; a.appendChild(sp); }
      sp.textContent = n;
    }
  }

  /* 前端那个 <style id="pnpage"> 里已经写好了默认页（counter-increment:pnout 1
     与 {p}=counter(pnout)）与目录/noll 命名页。**不新增一条默认页规则**——
     实测：后写的无名 @page 会盖掉先前所有命名页的 margin box（目录页又出
     页码、封底也出页码）。正确做法是就地改它：把 {P}/{N} 的占位计数器换成
     实测静态数字。 */
  function rewriteBase(P){
    var st = document.getElementById('pnpage');
    if (!st) return false;
    var t = st.textContent || '';
    t = t.replace(/counter\(pages\)/g, q(String(P)))
         .replace(/counter\(pn-region-pages\)/g, q(String(P)));
    st.textContent = t;
    return true;
  }

  function applyCss(m){
    var pnon = +CFG.pnon ? true : false;
    var css = '';
    /* 默认页的 {P}/{N} 占位改实测值；#pnpage 缺席时补一条完整默认规则 */
    if (pnon && !rewriteBase(m.P)){
      css += pageRules('', contentFor(m.P, m.P, 'counter(pnout)'),
                       'counter-increment:pnout 1;');
    }
    /* 每个非 noll 页区一套命名页：区计数器 pnregK 未定义即 0，区页每页 +1
       → 区内从 1/i 重编、跨页续算（increment 不存在 reset 的冻号问题）；
       区页 pnout increment 0 → 区外连续号跳过区页（与预览侧 shown[] 同义）。
       页码关掉时一条都不生成——只开目录也得跑脚本（目录要回填页码），
       但绝不因此凭空造出页脚。 */
    if (!pnon) m.regs = [];
    for (var i = 0; i < m.regs.length; i++){
      var r = m.regs[i], id = String(r.id || '');
      if (!id) continue;
      var name = 'pnr' + i, ctr = 'pnreg' + i;
      /* 探针档（第一遍）：区页 {p} 一律阿拉伯，页脚才能被零依赖探针按
         p(\\d+) 解析；第二遍恢复用户档位（罗马区写 iii）。 */
      var pExpr = (+CFG.probe) ? ('counter(' + ctr + ')')
                : r.pn === 'i' ? ('counter(' + ctr + ',lower-roman)')
                : r.pn === 'I' ? ('counter(' + ctr + ',upper-roman)')
                : ('counter(' + ctr + ')');
      /* {N} 只表示**本页区（page 包围盒）内**的页数，不是全文页数；
         形态随区档位：罗马区写 iii、阿拉伯区写 3。{p} 走 CSS 计数器自带
         罗马格式，{N} 是实测出来的静态数字，必须在这里显式转罗马——
         否则罗马区会印成「i / 1」（2026-11-04 主人实测判例）。 */
      var regN = (r.pn === 'i') ? toRoman(r.pages, false)
               : (r.pn === 'I') ? toRoman(r.pages, true)
               : String(r.pages);
      css += pageRules(name, contentFor(m.P, regN, pExpr),
                       'counter-increment:pnout 0 ' + ctr + ' 1;');
      /* 绑定规则与皮肤的 data-pn 规则同权重（0,2,0），本样式表在后 → 胜出 */
      css += '.page-region[data-pr-id="' + id.replace(/"/g, '\\"')
           + '"]{page:' + name + ';}';
    }
    var st = document.getElementById('pnfill');
    if (!st){
      st = document.createElement('style');
      st.id = 'pnfill';
      document.head.appendChild(st);
    }
    st.textContent = css;
  }

  function run(){
    var src = document.getElementById('paged-content');
    if (!src) { ready('no-content'); return; }
    var mc = document.createElement('style');
    mc.textContent = MEAS_CSS;
    document.head.appendChild(mc);
    var box = document.createElement('div');
    box.id = 'pnmeas';
    box.className = 'markdown-body ' + (document.body.className || '');
    box.style.cssText = 'position:absolute;left:0;top:0;width:' + CW + 'px;'
      + 'height:' + CH + 'px;column-width:' + CW + 'px;column-gap:0;'
      + 'column-fill:auto;overflow:visible;visibility:hidden;';
    box.innerHTML = src.innerHTML;
    document.body.appendChild(box);
    /* 三步各自裹 try：量页/回填目录/写页脚规则是三个独立交付物，任何一步
       炸掉都不许拖死另外两个。此前三段写在一条链上，中间一抛异常后面
       全不执行——症状就是「目录没有页码 + 页脚 {N} 印 0 + 区页不编号」
       同时出现，看着像三个 bug，其实是一个异常。 */
    var m = null, errs = [];
    try { m = measure(box); } catch(e){ errs.push('measure: ' + e); }
    if (m){
      try { fillToc(m); } catch(e){ errs.push('toc: ' + e); }
      /* 回填会改变目录行宽，极端情况下换行→目录多一页。把填好的目录同步进
         测量盒再量一次，变了就按新值重填（收敛即停）。 */
      try {
        var rt = document.querySelector('.md-toc-wrap');
        var ct = box.querySelector('.md-toc-wrap');
        if (rt && ct){ ct.innerHTML = rt.innerHTML; }
        var m2 = measure(box);
        if (m2.total !== m.total || m2.P !== m.P){
          fillToc(m2);
          m = m2;
        }
      } catch(e){ errs.push('remeasure: ' + e); }
      /* v2.37.0 两遍法·第二遍：真值覆盖。
         CFG.truePages 由宿主用**打印引擎**（WebView2 PrintToPdfAsync）实测后传入：
         {P: 参与编号总页数, toc: 前件页数, regions: {prId: 该区页数}}。
         测量盒只是"事前预测"，与真实分页有 1~3 页残差；有真值就一律以真值为准，
         页脚上的数字才是纸上那个数。 */
      try {
        var TP = CFG.truePages || null;
        if (TP){
          if (+TP.P > 0) m.P = +TP.P;
          if (TP.regions){
            for (var qi = 0; qi < m.regs.length; qi++){
              var tv = +TP.regions[m.regs[qi].id];
              if (tv > 0) m.regs[qi].pages = tv;
            }
          }
        }
      } catch(e){ errs.push('truepages: ' + e); }
      try { applyCss(m); } catch(e){ errs.push('css: ' + e); }
    }
    if (box.parentNode) box.parentNode.removeChild(box);
    if (mc.parentNode) mc.parentNode.removeChild(mc);
    ready(errs.length ? errs.join('; ') : null);
  }

  function boot(){
    if (document.fonts && document.fonts.ready && document.fonts.ready.then){
      document.fonts.ready.then(function(){ setTimeout(function(){
        try { run(); } catch(e){ ready(e); }
      }, 30); });
    } else {
      setTimeout(function(){ try { run(); } catch(e){ ready(e); } }, 30);
    }
  }
  if (document.readyState === 'complete') boot();
  else window.addEventListener('load', boot);
})();

"""



_PRINT_AUTO_JS = r"""
(function(){
  /* 打印页自触发（v2.38.0：打印在**真浏览器**里完成）。
     只在 URL 带 print=1 时启动——那是「打印」按钮打开的页面；同一条路由
     不带参数时就是普通预览页，什么都不做。
     2026-11-04 更正：应用内 WebView2 的打印预览没有「页眉和页脚」开关，
     所以打印版现在交给系统浏览器（Edge）。浏览器标签页里 window.close()
     无效，收尾改成顶部提示条，不再指望自动关窗。 */
  try{
    if (new URLSearchParams(location.search).get('print') !== '1') return;
  }catch(e){ return; }

  var fired = false, done = false, printed = false;

  /* 兜底提示条：脚本调 print() 若被环境拦掉（极少数策略/版本），页面
     就只是静静停着。宁可显式喊一句「按 Ctrl+P」，也不让人对着文档页
     发懵。beforeprint 一响就说明预览真的开了，不必提示。 */
  function hint(){
    if (done || printed || document.getElementById('__pnHint')) return;
    try{
      var st = document.createElement('style');
      st.textContent = '@media print{#__pnHint{display:none!important}}';
      document.head.appendChild(st);
      var d = document.createElement('div');
      d.id = '__pnHint';
      d.textContent = '浏览器没有自动打开打印预览 —— 请按 Ctrl+P 打印';
      d.style.cssText = [
        'position:fixed', 'left:50%', 'top:16px', 'transform:translateX(-50%)',
        'z-index:2147483647', 'padding:12px 20px', 'border-radius:10px',
        'background:#b42318', 'color:#fff', 'font-weight:600',
        'font:600 14px/1.5 "Segoe UI","Microsoft YaHei",sans-serif',
        'box-shadow:0 8px 28px rgba(0,0,0,.35)', 'white-space:nowrap'
      ].join(';');
      document.body.appendChild(d);
    }catch(e){}
  }

  function banner(){
    if (document.getElementById('__pnDone')) return;
    try{
      var st = document.createElement('style');
      st.textContent = '@media print{#__pnDone{display:none!important}}';
      document.head.appendChild(st);
      var d = document.createElement('div');
      d.id = '__pnDone';
      d.textContent = '打印已完成 · 可以关闭这个标签页'
                    + '（要再打一次，请回编辑器点「打印」）';
      d.style.cssText = [
        'position:fixed', 'left:50%', 'top:16px', 'transform:translateX(-50%)',
        'z-index:2147483647', 'padding:10px 18px', 'border-radius:999px',
        'background:rgba(24,24,27,.92)', 'color:#fff',
        'font:14px/1.5 "Segoe UI","Microsoft YaHei",sans-serif',
        'box-shadow:0 6px 24px rgba(0,0,0,.28)',
        'pointer-events:none', 'white-space:nowrap'
      ].join(';');
      document.body.appendChild(d);
    }catch(e){}
  }

  function finish(){
    if (done) return; done = true;
    var h = document.getElementById('__pnHint');
    if (h) h.remove();          /* 先撤兜底提示，免得两条叠在一起 */
    banner();
    /* 应用内兜底窗口（open_print 找不到浏览器时才走）由脚本创建，
       close() 有效，1.2 秒后收窗；浏览器标签页里 close() 被忽略，
       提示条留在那儿。 */
    setTimeout(function(){ try { window.close(); } catch(e){} }, 1200);
  }

  function go(){
    if (fired) return; fired = true;
    try { window.print(); } catch(e){}
    /* 预览是模态：这里的定时器在它开着时挂起，不会误收。20s 只是兜底，
       防止某些环境下 afterprint 不触发导致一直不弹提示。 */
    setTimeout(finish, 20000);
    setTimeout(hint, 4000);     /* 4 秒还没开预览就说清楚怎么办 */
  }

  window.addEventListener('beforeprint', function(){ printed = true; });
  window.addEventListener('afterprint', function(){ setTimeout(finish, 300); });

  function ready(){ return window.__pnReady === 1 || !!window.__pnFail; }
  window.addEventListener('load', function(){
    if (ready()){ setTimeout(go, 80); return; }
    var iv = setInterval(function(){
      if (ready()){ clearInterval(iv); setTimeout(go, 80); }
    }, 100);
    setTimeout(function(){ clearInterval(iv); go(); }, 6000);   /* 硬兜底 */
    setTimeout(go, 12000);                                      /* 二层兜底 */
  });
})();
"""


def _native_page_css(size_str, mt, mr, mb, ml, pn, page_cfg, icb_w=174.0,
                     paper_bg="", regions=None, mirror=False):
    """原生打印的分页契约（对齐 Cogito_Scribit/typesetting 的 PRINT_CSS）。
    规则来源：书册规范 STRUCTURE_GUIDE 6.2 + 成熟排版工程实测。

    paper_bg：纸色。必须写在 @page 上，不能只写 body——CSS 背景只画在元素
    border-box 内，而 @page 的 margin 区（页边距）不属于任何元素，所以
    body{background} 打印出来只有版心是深色（实测四角 0/4）。写在 @page
    上的背景铺满整张纸（四角 4/4），且配合 print-color-adjust:exact 后
    用户不勾「背景图形」也照常输出（不加则 bgOFF 全白，实测判例）。

    mirror（v2.40.0）：奇偶页左右边距对调，即"凹凸"装订版。**默认页（第一页，
    右页）永远按用户设定走**——实时预览参考线画的那张纸就是它，两处必须同一
    口径。左页把左右对调。三条硬约束：

    1. 左右边距相等时对调无视觉效果，照样出片，不拦（主人口径：他只配了
       左右一致，怪不了谁）。
    2. 版心宽 = 纸宽 − ml − mr，对调不改变这个和 → 分页点、页数、{P}/{N}、
       目录页码全部不变（Edge 无头实测：两侧版心宽均 135.9mm，逐毫米相同）。
       所以镜像不引入任何新的分页正确性风险，内容只是整体平移。
    3. 命名页必须补 :left/:right 变体。@page:left/:right 的 specificity
       (0,1,0) 高于单条 @page NAME (0,0,1)，不补就被级联吃掉——本项目
       已有同类判例（下方 pn-noll 注释）。mdefbgN（整页背景图）反而要
       **强制**写回 margin:0，否则整页图缩进 12mm 露白边。

    mirror=False 时本函数输出与 v2.39.1 逐字节相同（所有补丁串均为空），
    非镜像路径零风险。"""
    # v2.40.0 镜像：三个边距补丁串。非镜像时全空串 —— 后续所有插入点拼出来
    # 的 CSS 与 v2.39.1 逐字节相同（验收项，勿改成"总是写 margin"）。
    #   _mmR 右页（奇数页，含第一页）：左右对调
    #   _mmL 左页（偶数页）：按用户设定
    #   _mmN 不翻页（名单命中）：两侧都按用户设定
    # 相位口径（已定，勿再改）：**奇数页对调**。这样点镜像后第一页就会变，
    # 用户立刻能确认生效；"首页不镜像"也因此有实际效果（把第一页拉回设定）。
    # 若反过来（奇数页按设定），第一页恒不变，"首页不镜像"就成了死开关。
    _mmR = _mmL = _mmN = ""
    if mirror:
        # margin 是简写，必须四值写全——只写左右会把上下边距清成 0。
        _mmSet = "margin:%smm %smm %smm %smm;" % (mt, mr, mb, ml)
        _mmAlt = "margin:%smm %smm %smm %smm;" % (mt, ml, mb, mr)
        _mmR, _mmL, _mmN = _mmAlt, _mmSet, _mmSet
    # 不镜像名单（只存文档结构意图，勾了才生效；缺省全不勾＝全翻）。
    _nmc = {}
    if isinstance(page_cfg, dict):
        _nmv = page_cfg.get("nm")
        if isinstance(_nmv, dict):
            _nmc = _nmv
    # 与 build_paged_html 同一条读取路径：page_cfg 就是 tsCfg.page。
    # 名单命中时**两侧都要按设定**——只改 :left 不够：目录页/不编号区若从
    # 第 1 页开始就落在右页，右页仍是"对调"，勾选等于没勾（2026-11-04
    # 实测判例：目录勾上后 T 仍量到 29.9mm）。
    _noll_on = bool(mirror and _nmc.get("noll"))
    _toc_on = bool(mirror and _nmc.get("toc"))
    _noll_r = _mmN if _noll_on else _mmR
    _noll_l = _mmN if _noll_on else _mmL
    _toc_r = _mmN if _toc_on else _mmR
    _toc_l = _mmN if _toc_on else _mmL
    # 已生成的命名页名（供末尾 :first 补丁逐一压回；pnrK 在下方循环里追加）
    _named_pages = ["pn-noll", "pn-roman", "pn-roman-uc", "pn-toc"]
    css = "@page{size:%s;margin:%smm %smm %smm %smm;%s" % (
        size_str, mt, mr, mb, ml,
        ("background:%s;" % paper_bg) if paper_bg else "")
    # 第二遍的真值（宿主用打印引擎量出来的纸面页数）。有就在出片时把
    # {P}/{N} 写成字面量——页脚数字必须在 HTML 里定死，不能等页内脚本补。
    _tv = 0
    try:
        _tp = page_cfg.get("truePages") if isinstance(page_cfg, dict) else None
        if isinstance(_tp, dict):
            _tv = int(_tp.get("P") or 0)
    except Exception:
        _tv = 0
    pn_on = (pn.get("on") == "on")
    sz = pn.get("size", 9)
    if pn_on:
        tpl = pn.get("tpl") or "{p}"
        con = _pn_content(tpl, with_total=("{P}" in tpl or "{N}" in tpl),
                          total_value=_tv)
        pos = pn.get("pos", "outer")
        # v2.35.0：区外连续号走独立计数器 pnout——默认页每页 +1，目录页/
        # noll 区页/区页各自 increment 0 跳过（见下方页区命名页注释）。
        # {p} 即 counter(pnout)，见 _pn_content。
        css += "counter-increment:pnout 1;"
        if pos == "outer":
            # 书册规范 6.4：外侧——奇数页右下、偶数页左下。
            # Chromium 支持 :left/:right 分页伪类；四向 margin box 均可用。
            css += ("@bottom-right{content:%s;font-size:%spt;color:#666;}"
                    "@bottom-left{content:none;}" % (con, sz))
        else:
            box = PAGED_PAGE_BOX.get(pos, "@bottom-center")
            css += "%s{content:%s;font-size:%spt;color:#666;}" % (box, con, sz)
    css += "}"
    # 页边距由 @page 负责，body/html 不得再带任何自带边距。浏览器默认
    # body margin:8px——不清零则整篇内容下移 8px，独占页块（页心 -1mm 余量）
    # 正好被顶出 4px，触发「刚断页又溢出」→ 封面后多一张整页空白（实测判例）。
    # 宽度必须显式钉成版心宽（icb_w）：Chromium 打印态的 body 包含块按纸宽
    # 解析，只靠 @page margin 定位会让右边超出页心被裁（实测：表格右列在纸外
    # 截断）。这一条对齐 typesetting PRINT_CSS 的「内容盒治理」。
    css += ("@media print{"
            # 根元素底色会盖在 @page 之上（html 的底铺满页心），纸色由 @page
            # 给，所以 html 必须透明。body 的底色不在这里定——它要按纸色深浅
            # 二选一，由 build_paged_html 的 native 分支追加（那里才知道 _paper_bg）。
            "html{margin:0 !important;padding:0 !important;"
            "background-color:transparent !important;}"
            "body{margin:0 !important;padding:0 !important;"
            "width:%smm !important;max-width:%smm !important;}"
            "}" % (icb_w, icb_w))
    _lr_done = False
    if pn_on and pn.get("pos", "outer") == "outer":
        tpl = pn.get("tpl") or "{p}"
        con = _pn_content(tpl, with_total=("{P}" in tpl or "{N}" in tpl),
                          total_value=_tv)
        sz = pn.get("size", 9)
        # 奇页（右页）页码靠右，偶页（左页）靠左；对页各自只保留一个 box
        # v2.40.0：镜像的 margin 就地并进这两条规则，不再另起同名块——同名
        # @page 两条规则虽可层叠合并，但依赖合并行为不划算，一次写全最稳。
        css += ("@page:right{%s@bottom-right{content:%s;font-size:%spt;color:#666;}"
                "@bottom-left{content:none;}}"
                "@page:left{%s@bottom-left{content:%s;font-size:%spt;color:#666;}"
                "@bottom-right{content:none;}}"
                % (_mmR, con, sz, _mmL, con, sz))
        _lr_done = True
    # 页码关（或非外侧）时不会有上面那两条，镜像得自己补——否则奇偶页
    # 根本没有 margin 差异，勾了镜像等于没勾。
    if mirror and not _lr_done:
        css += "@page:right{%s}@page:left{%s}" % (_mmR, _mmL)

    # 分页规则：与 typesetting PRINT_CSS 逐条对齐，另加三处本工程必需项
    css += (
        # 内容盒：padding 不得撑破版心（typesetting 同理，缺则代码块/表头
        # 右侧顶出纸边被裁——实测 P9 代码块溢出 12mm）
        "*{box-sizing:border-box !important;}"
        # 表格收进版心 + 单元格可断行。
        # v2.32.0：断行口径由 break-word 改为 anywhere，与预览侧同一条规则。
        # 旧注记（2026-11-03）说 anywhere 会把窄列的 "Task" 拆成 "Tas/k"；
        # 2026-11-04 复测：8% 列（79px）下 "Task" 仍是一行放不下才折成两行，
        # 未见词内拆断——那次判例的列窄于单词本身，两种写法都会断。
        # 改 anywhere 的理由是硬事实：break-word 的断点不计入 min-content，
        # 长 URL 单元格把表格撑到 1754px、220 个连续 A 撑到 2224px（版心 986），
        # 只有 anywhere 能让 table-layout:auto 的表格恒 ≤ 100%。
        "table{width:100% !important;max-width:100% !important;"
        "table-layout:auto;}"
        "td,th{overflow-wrap:anywhere;}"
        "pre,img,figure,.mde-fig{max-width:100% !important;}"
        # 目录独立成页（目录后强制换页）
        ".md-toc-wrap{break-after:page;}"
        # 每篇独立起页；但文档首块不得因 break-before 催出空白首页
        #（实测：.full-page 的 break-before 挂在下第一个元素上 → P1 整页空白）
        "h1{break-before:page;}"
        "#paged-content>:first-child h1:first-child{break-before:auto;}"
        # 标题不落页末（原生引擎真正实现 avoid，无需 JS 搬家）
        "h2,h3,h4{break-after:avoid;}"
        # 段落防孤立行 2/2；单行 bullet 1/1（widows:2 会永久推页留白）
        "p{orphans:2;widows:2;}li{orphans:1;widows:1;}"
        # 分隔线不独占一页
        "hr{break-inside:avoid;break-after:avoid;}"
        # 纵向结构在行/单元之间拆页，横向结构整块不拆
        "table{break-inside:auto;}"
        "thead{display:table-header-group;}"     # ← 跨页自动重复表头（原生）
        "tr{break-inside:avoid;}"                # 单行不被腰斩
        "blockquote{break-inside:avoid;}"
        # 页区：两端强制断页（页码是页级属性），末块撤 break-after 防尾页空白
        ".page-region{break-before:page;break-after:page;}"
        ".page-region:last-child{break-after:auto;}"
        # 独占页块：起页靠自身 break-before，收尾靠「下一块 break-before」——
        # 不用 break-after。实测 break-after:page 与后续块的上边距叠加会让
        # 浏览器"刚断页又判定溢出"，多烧一张空白页（封面后 P2 整页空白，
        # 2026-11-03 实测）。下一块 margin 清零同理，防止 1~2px 溢出再断一次。
        ".full-page{break-before:page;}"
        ".full-page + *{break-before:page;margin-top:0 !important;}"
        "#paged-content > :first-child.full-page,"
        "#paged-content > .pblk:first-child > .full-page{break-before:auto;}"
        # 图片/图容器整块不拆
        "figure,.mde-fig,img{break-inside:avoid;}"
        # 表格标题（@@ caption）不与其表分离
        ".mde-caption{break-before:avoid;}"
    )
    # 页区页码命名页。**必须门控在 pn_on**：页码关闭时一条都不出——旧版
    # 无条件输出，页码关了罗马区照样印页脚（2026-11-04 主人实测判例）。
    # v2.35.0 计数器体系（微探针实测，Edge 156 = WebView2 运行时）：
    #   @page 里 counter-increment 每页累加；命名页的 increment 0 能盖过默认
    #   页的 1（跳号）；一条声明可推多个计数器；元素级 reset 碰不到页上下文；
    #   counter-reset 挂命名页会把该名下**每一页**冻在同一号（多页区域必炸）。
    #   所以整套体系零 reset：区外号 pnout 全局累加，目录页/noll 区页
    #   increment 0 跳过；每个区一个独立计数器 pnregK（未定义即 0，区页 +1
    #   → 自动从 1/i 重编，区内跨页续算）。JS 兜底失效时这里仍是一套合法
    #   页脚（罗马区沿全局 page 序，v2.34 行为）。
    if pn_on:
        css += (
            ".page-region[data-pn=\"noll\"]{page:pn-noll;}"
            # noll 区必须像 pn-toc 一样带 :left/:right 三件套：outer 模式下
            # 有 @page:left/@page:right 参与 @page 级联，单条 @page pn-noll
            # 的 increment 0 会被吃掉——封面页印不出页脚（content:none 仍胜）
            # 却照常 +1，正文从 2 起（2026-11-04 T3 二分实测判例）。
            "@page pn-noll{" + _noll_r + "counter-increment:pnout 0;"
            "@bottom-center{content:none;}"
            "@bottom-left{content:none;}@bottom-right{content:none;}}"
            "@page pn-noll:left{" + _noll_l + "counter-increment:pnout 0;"
            "@bottom-center{content:none;}"
            "@bottom-left{content:none;}@bottom-right{content:none;}}"
            "@page pn-noll:right{" + _noll_r + "counter-increment:pnout 0;"
            "@bottom-center{content:none;}"
            "@bottom-left{content:none;}@bottom-right{content:none;}}"
            ".page-region[data-pn=\"i\"]{page:pn-roman;}"
            ".page-region[data-pn=\"I\"]{page:pn-roman-uc;}"
            # 兜底升级（2026-11-04 主人实测判例）：旧兜底 content=counter(page)
            # 走全局物理序（物理第 65 页印成 lxv），且不压默认页的 margin box
            # ——罗马页同时叠印顺延的阿拉伯号（lxv 与 61/63 并排）。改为：
            # a) 各档专属计数器 pnroman/pnromanuc（零 reset 架构：未定义即 0，
            #    区页每页 +1 → 单罗马区从 i 起连续编号）；counter-increment
            #    换声明后默认页的 pnout+1 被盖掉（pn-noll 同判例），pnout 不再
            #    被罗马页推进。同档多个区时计数器跨区续算——零 reset 架构的
            #    已知边界，真值路径（下方 pnrK 规则）不受此限。
            # b) 其余 margin box 显式压成 none——不压则继承自默认页照印
            #    （pn-noll 三件套同判例）；:left/:right 变体必须各带全套，
            #    outer 模式下缺一个就被 @page:left/:right 级联吃掉。
            "@page pn-roman{" + _mmR + "counter-increment:pnroman 1;"
            "@bottom-center{content:counter(pnroman,lower-roman);"
            "font-size:9pt;color:#666;}"
            "@bottom-left{content:none;}@bottom-right{content:none;}}"
            "@page pn-roman:left{" + _mmL + "counter-increment:pnroman 1;"
            "@bottom-center{content:counter(pnroman,lower-roman);"
            "font-size:9pt;color:#666;}"
            "@bottom-left{content:none;}@bottom-right{content:none;}}"
            "@page pn-roman:right{" + _mmR + "counter-increment:pnroman 1;"
            "@bottom-center{content:counter(pnroman,lower-roman);"
            "font-size:9pt;color:#666;}"
            "@bottom-left{content:none;}@bottom-right{content:none;}}"
            "@page pn-roman-uc{" + _mmR + "counter-increment:pnromanuc 1;"
            "@bottom-center{content:counter(pnromanuc,upper-roman);"
            "font-size:9pt;color:#666;}"
            "@bottom-left{content:none;}@bottom-right{content:none;}}"
            "@page pn-roman-uc:left{" + _mmL + "counter-increment:pnromanuc 1;"
            "@bottom-center{content:counter(pnromanuc,upper-roman);"
            "font-size:9pt;color:#666;}"
            "@bottom-left{content:none;}@bottom-right{content:none;}}"
            "@page pn-roman-uc:right{" + _mmR + "counter-increment:pnromanuc 1;"
            "@bottom-center{content:counter(pnromanuc,upper-roman);"
            "font-size:9pt;color:#666;}"
            "@bottom-left{content:none;}@bottom-right{content:none;}}"
        )
        # v2.39.1 静态区规则：第二遍手里有真值（每区页数）时，把各区命名页
        # 规则直接烤成静态 CSS——命名/索引与页内脚本 applyCss 严格同构
        # （非 noll 区按文档顺序 pnr0/pnr1…，区计数器 pnregK），pnfill 后到
        # 只是覆盖同值规则。页内脚本失联（2026-11-04 实测：pdf_save 就绪
        # 判定竞态，fill JS 没跑完即出片）时纸面仍是「1 / 60」「i / i」，
        # 不再掉回上面的全局兜底。真值缺某区（页数 0/缺键）就跳过该区，
        # 让兜底顶上——fail-closed，不凭空造数字。
        if regions:
            _tp2 = (page_cfg.get("truePages")
                    if isinstance(page_cfg, dict) else None)
            _rgn = (_tp2 or {}).get("regions") if isinstance(_tp2, dict) else None
            if isinstance(_rgn, dict) and _rgn:
                _k = -1
                for _r in regions:
                    _rpn = str(_r.get("pn") or "")
                    if _rpn == "noll":
                        continue
                    _k += 1
                    try:
                        _rn = int(_rgn.get(str(_r.get("id") or ""), 0) or 0)
                    except Exception:
                        _rn = 0
                    if _rn <= 0:
                        continue
                    _nm = "pnr%d" % _k
                    _ct = "pnreg%d" % _k
                    _named_pages.append(_nm)
                    if _rpn == "i":
                        _pe = "counter(%s,lower-roman)" % _ct
                        _ne = _pn_roman(_rn)
                    elif _rpn == "I":
                        _pe = "counter(%s,upper-roman)" % _ct
                        _ne = _pn_roman(_rn).upper()
                    else:
                        _pe = "counter(%s)" % _ct
                        _ne = str(_rn)
                    _rc = _pn_region_content(tpl, _tv, _ne, _pe)
                    _fs = "font-size:%spt;color:#666;" % sz
                    if pn.get("pos", "outer") == "outer":
                        css += ("@page " + _nm
                                + "{" + _mmR + "counter-increment:pnout 0 " + _ct
                                + " 1;@bottom-right{content:" + _rc + ";"
                                + _fs + "}@bottom-left{content:none;}}"
                                "@page " + _nm + ":right{" + _mmR
                                + "@bottom-right{content:"
                                + _rc + ";" + _fs
                                + "}@bottom-left{content:none;}}"
                                "@page " + _nm + ":left{" + _mmL
                                + "@bottom-left{content:"
                                + _rc + ";" + _fs
                                + "}@bottom-right{content:none;}}}")
                    else:
                        _bx = PAGED_PAGE_BOX.get(pn.get("pos") or "bc",
                                                 "@bottom-center")
                        css += ("@page " + _nm
                                + "{" + _mmR + "counter-increment:pnout 0 " + _ct + " 1;"
                                + _bx + "{content:" + _rc + ";" + _fs + "}}")
                        # 页码居中/内侧时不产生 @page:left/:right 的 footer 规则，
                        # 但镜像仍有那两条全局 margin 规则，命名页必须压回去。
                        if mirror:
                            css += ("@page " + _nm + ":right{" + _mmR + "}"
                                    "@page " + _nm + ":left{" + _mmL + "}")
                    # data-pr-id 映射与上面 data-pn 映射同权重(0,2,0)，后写胜出
                    css += ('.page-region[data-pr-id="' + str(_r.get("id"))
                            + '"]{page:' + _nm + ";}")
    # v2.35.0 目录页：不印页码，且不占号（区外连续号 pnout 在目录页
    # increment 0 跳过，正文首页印 1）。
    # 2026-11-04 实测（Edge 156 = WebView2 运行时同版本号）：
    #   旧做法 counter-reset:page 0 挂命名页——单页有效，但 reset 会在该名下
    #   **每一页**重放（多页目录整体冻在 0，页区同理冻号），已废弃。
    #   named page 的样式从默认 @page 继承（纸张/页边距不变），实测版式不动。
    if pn_on and (page_cfg.get("toc") or {}).get("on") == "on":
        def _nofoot(mm):
            return ("{" + mm + "counter-increment:pnout 0;"
                    "@bottom-center{content:none;}@bottom-left{content:none;}"
                    "@bottom-right{content:none;}}")
        css += (".md-toc-wrap{page:pn-toc;}"
                "@page pn-toc" + _nofoot(_toc_r)
                + "@page pn-toc:left" + _nofoot(_toc_l)
                + "@page pn-toc:right" + _nofoot(_toc_r))
    # v2.40.0 首页不镜像：@page:first 与 @page:left/:right 同为 (0,1,0)，同
    # specificity 靠书写顺序决胜，因此必须放在本函数最末。命名页的 :first
    # 变体 specificity (0,1,1) 更高——首页恰好是目录页/编号区首页时才压得住
    # 那几页已有的 :left/:right 规则。
    if mirror and _nmc.get("first"):
        css += "@page:first{%s}" % _mmL
        for _fn in _named_pages:
            css += "@page %s:first{%s}" % (_fn, _mmL)
    return css


def _native_screen_css(tone, paper_w, paper_h, mt, mr, mb, ml):
    """屏幕态：把连续流装扮成「一张纸」，颜色随纸色。
    @page 只在打印态生效，屏幕上没有页边界——这是原生分页的固有代价：
    屏幕看版式与纸宽，分页以打印预览为准（换来的是打印结果 100% 可预测）。
    纸宽/页边距与实际打印逐项一致，屏幕上量出来的行宽就是纸上的行宽。

    v2.30.1 full 块：屏幕上用负 margin 长到纸边（背景铺满整张纸），再用等量
    padding 把内容推回版心。外盒高 = 纸高，减去上下负 margin 后占位 = 页心，
    与打印侧「一页一块」逐像素对齐。打印侧不能这么做（Chromium 会裁掉页边距
    区，实测四角 0/4），改由 @page 命名页背景接管，见 _native_fullbg。"""
    paper = "#ffffff" if tone != "dark" else "#1a1a1c"
    return (
        "@media screen{"
        "html{background:#e8eaed !important;padding:22px 0 !important;}"
        "body{width:%smm !important;max-width:%smm !important;"
        "margin:0 auto !important;background:%s !important;"
        "padding:%smm %smm %smm %smm !important;box-sizing:border-box !important;"
        "box-shadow:0 1px 2px rgba(0,0,0,.10),0 10px 30px rgba(0,0,0,.12) !important;}"
        ".markdown-body .full-page{height:%smm !important;"
        "width:auto !important;"
        "margin:%smm -%smm %smm -%smm !important;"
        "padding:%smm %smm %smm %smm !important;box-sizing:border-box !important;}"
        "}" % (paper_w, paper_w, paper, mt, mr, mb, ml,
               paper_h, mt, mr, mb, ml, mt, mr, mb, ml)
    )


# o/c/f 直接映射 object-fit：o=原始尺寸不缩放、c=撑满裁切、f=填充拉伸。
# 旧版翻成 background-size:auto/cover/100% 100%，是为 @page 背景图服务的；
# 改走 <img> 后这两张表只剩「九宫」一个用途，语义与 background-position
# 完全一致，o/c/f 那半张表一并删掉（v2.31.0）。
_FULL_FIT = {"o": "none", "c": "cover", "f": "fill"}
_FULL_BG_POS = {"lt": "left top", "ct": "center top", "rt": "right top",
                "lc": "left center", "cc": "center center", "rc": "right center",
                "lb": "left bottom", "cb": "center bottom", "rb": "right bottom"}


def _native_fullbg(body_html, paper_w, paper_h, mt, mr, mb, ml, paper_bg="",
                   mirror=False):
    """把 full 块的背景图搬成「命名页 + 真实 <img>」，铺满整张纸。

    v2.31.0 重做。前两版都错在同一个地方——指望 @page 的 background-image：

      版一：元素负 margin 撑到纸边。Chromium 打印把页边距区裁掉（四角 0/4）。
      版二：@page 命名页 background-image。勾「背景图形」时正常，**不勾就整页
            空白**（同一产物 bgOFF 实测 P1 四角全白、P2 纸色仍在）。而 Chrome/
            Edge 打印对话框里「背景图形」默认不勾——等于默认失效。更冤的是
            为了让它在 @page 上画出来，还把图转成了 base64 data URI（大图还得
            PIL 降级）——这层转换现在整条删掉，因为 <img> 根本不需要内嵌。

    现在走事实：**背景图和背景色受的是两个开关**。<img> 是元素内容，不受
    「背景图形」影响；实测同一产物 printBackground=True/False 输出字节完全相同
    （1547791 bytes 对 1547791 bytes），P1 四角都是图像内容。

    几何怎么来的：@page 命名页单独把 margin 设 0，该页内容区 = 整张纸，
    于是 .full-page 可以写死 width=纸宽、height=纸高，img 绝对定位铺满，
    再用 padding=页边距把内容推回版心。命名页只作用于挂了 page 的那几页
    （实测 P1 有、P2 无），正文页仍走带边距的 @page。

    o/c/f 与九宫不用再翻译成 background-size/position——直接对应
    object-fit(none/cover/fill) 与 object-position(九宫)，语义一一对齐。

    返回 (css, body)：css 含 @page 与 page 绑定；body 里对应 div 加了
    data-mde-pg 并插入 <img>。同一张图多处复用按 (url,fit,pos) 去重。
    """
    combos = {}
    css = []
    out = []
    last = 0
    for m in re.finditer(r'<div class="full-page"([^>]*)>', body_html):
        attrs = m.group(1)
        mi = re.search(r'data-bg-img="([^"]*)"', attrs)
        if not mi:
            continue
        url = html_module.unescape(mi.group(1))
        mo = re.search(r'data-bg-mode="([^"]*)"', attrs)
        mp = re.search(r'data-bg-pos="([^"]*)"', attrs)
        fit = _FULL_FIT.get(mo.group(1) if mo else "c", "cover")
        pos = _FULL_BG_POS.get(mp.group(1) if mp else "cc", "center center")
        key = (url, fit, pos)
        name = combos.get(key)
        if name is None:
            name = "mdefbg%d" % (len(combos) + 1)
            combos[key] = name
            # 命名页 margin 归零：这一页的内容区就是整张纸，元素才量得出
            # 纸宽/纸高。background 与基础 @page 同色，避免页内出现接缝。
            css.append('@page %s{margin:0;counter-increment:pnout 0;%s}' % (
                name, ("background:%s;" % paper_bg) if paper_bg else ""))
            if mirror:
                # v2.40.0 整页背景图**强制不镜像**（主人口径：有图就铺满，
                # 没有可选项）。@page:left/:right 的 specificity (0,1,0) 高于
                # @page NAME (0,0,1)，不补这三条，这一页的 margin:0 会被镜像
                # 规则改回页边距 → 图缩进 12mm，四边露白。:first 同补，防首页
                # 恰是整页图页时被 @page:first 拉回去。
                css.append('@page %s:left{margin:0}@page %s:right{margin:0}'
                           '@page %s:first{margin:0}' % (name, name, name))
            css.append(
                '.full-page[data-mde-pg="%s"]{page:%s;'
                'width:%smm !important;height:%smm !important;'
                'margin:0 !important;'
                'padding:%smm %smm %smm %smm !important;'
                'position:relative !important;overflow:hidden !important;'
                'box-sizing:border-box !important;}'
                % (name, name, paper_w, paper_h, mt, mr, mb, ml))
            # img 必须 print-only 生效：屏幕态的拟页块另有几何（_native_screen_css），
            # 两套同时作用会把块撑成纸宽再叠一层图。
            css.append(
                '@media print{'
                '.full-page[data-mde-pg="%s"]{background-image:none !important;}'
                '.full-page[data-mde-pg="%s"]>img.mde-pgimg{'
                'position:absolute !important;left:0 !important;top:0 !important;'
                'width:100%% !important;height:100%% !important;'
                'max-width:none !important;max-height:none !important;'
                'margin:0 !important;padding:0 !important;'
                'object-fit:%s;object-position:%s;z-index:0;}'
                '.full-page[data-mde-pg="%s"]>*:not(img.mde-pgimg){'
                'position:relative;z-index:1;}'
                '}' % (name, name, fit, pos, name))
        out.append(body_html[last:m.start()])
        out.append('<div class="full-page" data-mde-pg="%s"%s>'
                   '<img class="mde-pgimg" src="%s" alt="">'
                   % (name, attrs, html_module.escape(url, quote=True)))
        last = m.end()
    out.append(body_html[last:])
    return "".join(css), "".join(out)


def build_paged_html(md_path, body_html, ts_css, page_cfg, native=False,
                     default_font=None, mirror=False):
    """native=True 出原生打印产物。mirror=True 出镜像（奇偶左右对调）版，
    只影响 native 分支——Paged.js 回退分支不参与镜像，见 _native_page_css。"""
    paper = page_cfg.get("paper", "A4")
    pw, ph = page_cfg.get("pw", ""), page_cfg.get("ph", "")
    if paper == "custom" and pw and ph:
        size_str = "%smm %smm" % (pw, ph)
        try:
            paper_h = float(ph)
        except (TypeError, ValueError):
            paper_h = PAPER_H_MM["A4"]
    else:
        size_str = paper
        paper_h = PAPER_H_MM.get(paper, 297)
    mt = page_cfg.get("mt", 25)
    mr = page_cfg.get("mr", 18)
    mb = page_cfg.get("mb", 25)
    ml = page_cfg.get("ml", 18)
    # 图片版面预算：max-height = 纸高 − 上下边距 − 2mm 安全余量。
    # 1mm 余量曾引爆长截图事故：图 246mm + 打印版 p/img 自身边距 > 247mm 版心，
    # 图在任一页都放不下 → Paged.js 反复推页产出连续空白页、图被溢出裁掉。
    # 现打印版 img margin=0 且 p:has(>img) margin=0，2mm 余量兜底舍入误差。
    # 浏览器对 img 的 max-width/max-height 约束天然保持宽高比——
    # 宽超按宽缩、高超按高缩，图片不超出版面。
    try:
        img_maxh = max(20.0, float(paper_h) - float(mt) - float(mb) - 2.0)
    except (TypeError, ValueError):
        img_maxh = 245.0
    # v2.13 @@ begin full 页心高：纸高-上下边距-1mm 舍入余量（Paged.js
    # 元素高度恰好等于版心时会因舍入溢出推页；1mm 视觉不可察）。
    try:
        page_ch = max(50.0, float(paper_h) - float(mt) - float(mb) - 1.0)
    except (TypeError, ValueError):
        page_ch = 246.0
    # v2.26.8 表格预拆分页心预算（px，96dpi）：注意不带 full 的 1mm 余量——
    # 与预览虚线 pgH 同一口径（Math.max(30,ph-mt-mb)*mm），两边算术必须一致
    try:
        pgh_px = max(50.0, (float(paper_h) - float(mt) - float(mb)) * 96.0 / 25.4)
    except (TypeError, ValueError):
        pgh_px = 933.5
    # 版心宽（切片条带的渲染宽度基准）
    try:
        paper_w = (float(pw) if (paper == "custom" and pw)
                   else float(PAPER_W_MM.get(paper, 210.0)))
        icb_w = max(40.0, paper_w - float(mr) - float(ml))
    except (TypeError, ValueError):
        icb_w = 174.0
    # v2.26.8 版心宽 px：预拆分测量前把裸文档钉到版心宽（否则按视口宽排版，
    # 行高全部失真——实测首表 1264px 宽、行高 58 vs 版心下 78）
    pgw_px = icb_w * 96.0 / 25.4
    pn = page_cfg.get("pn", {}) or {}
    toc_cfg = page_cfg.get("toc", {}) or {}
    # v2.15.0：界面语言决定产物里的固定文案（目录标题）；正文与用户内容不受影响
    lang = page_cfg.get("lang") or "zh"
    toc_title = "Contents" if lang == "en" else "目 录"

    # @page：纸张 + 边距 + 页码 margin box（占位空白，正文文本由填充脚本写入；
    # 页码形态照抄书册规范 STRUCTURE_GUIDE 6.4：默认外侧奇右偶左、纯数字、9pt 灰）
    page_css = "@page{size:%s;margin:%smm %smm %smm %smm;" % (size_str, mt, mr, mb, ml)
    if pn.get("on") == "on":
        sz = pn.get("size", 9)
        if pn.get("pos", "outer") == "outer":
            page_css += ('@bottom-right{content:" ";font-size:%spt;}'
                         '@bottom-left{content:" ";font-size:%spt;}' % (sz, sz))
        else:
            box = PAGED_PAGE_BOX.get(pn.get("pos"), "@bottom-center")
            page_css += '%s{content:" ";font-size:%spt;}' % (box, sz)
    page_css += "}"
    # 分页规则（STRUCTURE_GUIDE 6.2 书籍标准，逐条对齐 PRINT_CSS）：
    # h1 每篇独立起页；小节标题不落页末；段落防孤立行 2/2；
    # 单行 bullet 1/1（widows 2 会永久推页留白）；hr 禁断但不加 break-before
    #（与 h2 break-after 形成保护链会整块推页留半页空白，2026-08-28 判例）；
    # 纵向结构（table/pre）允许内容单元间拆页，横向结构（blockquote）不拆
    page_css += (
        ".md-toc-wrap{break-after:page;}"
        "h1{break-before:page;}"
        "h2,h3,h4{break-after:avoid;}"
        # v2.29.3 Paged.js **不认 break-after:avoid**（源码 createBreakToken 里
        # 只处理 page/always/left/right/recto/verso，avoid 被显式排除），上面的
        # h2,h3,h4 规则只对浏览器原生打印/HTML 导出有效。分页器这侧改由
        # window.__pgFixOrphanHeads 在排版完成后把页尾孤标题搬到下一页开头
        # （v2.29.2 试过 break-inside:avoid 整组包裹，Paged.js 会把后续内容
        #  连带顺延，页尾留出 75.9mm 空白，已撤）。
        "p{orphans:2;widows:2;}li{orphans:1;widows:1;}"
        "hr{break-inside:avoid;break-after:avoid;}"
        "table{break-inside:auto;}blockquote{break-inside:avoid;}"
        # v2.26.8 表格预拆分：续片 div 包裹层强制新页、孤表头表整表推新页。
        # 断页必须挂在块级 div 上——Paged.js 的分页器对 table 元素的
        # break-before 无视（2026-11-02 实测）；片内表额外margin 清零
        "div[data-mde-frag],div[data-mde-orphan]{break-before:page;}"
        "div[data-mde-frag] table,div[data-mde-orphan] table{margin-top:0;margin-bottom:0;}"
        # v2.29.6（A'）首片不可拆壳：实排位置漂移时首片整体推页（不二切），
        # 与续片同页相邻后由拼页合并。margin 不清零（首片保留原表间距）。
        "div[data-mde-headfrag]{break-inside:avoid;}"
        # v2.29.7 单页可容的表：整表不可拆——放不下就整表下移（留白 < 表高，
        # 属正常排版），既不会被 Paged.js 原生二切丢表头，也不会因位置模拟
        # 误判被整表推页（实测偏差可达半页 → 主人截图的大片空白）
        "table[data-mde-keep]{break-inside:avoid;}"
        # v2.17.0 页区：起止两端都强制断页——页码是页级属性，一页只能有
        # 一个数字，边界落在页中必然有一方的号是错的。区域若是文末最后
        # 一块，撤掉 break-after，否则末尾会多催一张空白页。
        ".page-region{break-before:page;break-after:page;}"
        ".page-region:last-child{break-after:auto;}"
    )

    # v2.30.0 原生分页：整块替换上面的分页契约。原生路径不存在预拆片/表头壳/
    # 拼页单元（data-mde-frag 等一个都不会出现），那套规则在此既无对象也不该
    # 生效——保留 Paged.js 分支的构造只为 native=False 回退时可用。
    if native:
        # 纸色走 @page 背景（见 _native_page_css 注释）：深色纸时整张纸都深，
        # 页边距不再留白。浅色纸不写，保持浏览器默认白纸。
        _paper_bg = "#1a1a1c" if str(page_cfg.get("tone") or "") == "dark" else ""
        # 静态区规则的区清单（文档顺序，v2.39.1）：id + 编号档位。与
        # _noll_spans 扫描同款正则；解析器保证 page-region 不嵌套但内部可
        # 有任意 div。page_css 生成时真值（每区页数）若已在 page_cfg 里，
        # 各区命名页规则直接烤成静态 CSS（见 _native_page_css）。
        _pn_regs = []
        for _m in re.finditer(
                r'<div class="[^"]*\bpage-region\b[^"]*"[^>]*>',
                body_html or ""):
            _idm = re.search(r'data-pr-id="([^"]*)"', _m.group(0))
            _pnm = re.search(r'data-pn="([^"]*)"', _m.group(0))
            if _idm:
                _pn_regs.append({"id": _idm.group(1),
                                 "pn": _pnm.group(1) if _pnm else ""})
        page_css = _native_page_css(size_str, mt, mr, mb, ml, pn, page_cfg,
                                    icb_w, paper_bg=_paper_bg,
                                    regions=_pn_regs, mirror=mirror)

    # TOC + 锚点
    # v2.21.0 级别排除：排版设置「不计入目录」勾选 #/##/### 后，对应级别的
    # 标题照常渲染、只是不收集进目录、不加锚（与 noll 区同口径）。场景=封面
    # 大标题用 # 但不希望它出现在目录里，又不想为它套一个 noll 页区。
    toc_ex = {lv for lv in (1, 2, 3) if toc_cfg.get("ex%d" % lv)}
    # v2.19.0 noll 区标题不进目录：页区标了 noll 就是不编号，其内标题在目录里
    # 无页码可填（实测「封面 h1 进目录，条目光秃秃」判例）。扫描顶层 noll
    # page-region 的字符区间，区间内的 h1/h2/h3 不加锚、不收集。
    # page-region 由解析器保证不嵌套，但内部可有任意 div（full/fill/color…），
    # 所以闭合位置按 div 深度配对，不数到第一个 </div> 就收。
    _noll_spans = []
    for _m in re.finditer(r'<div class="[^"]*\bpage-region\b[^"]*"[^>]*>', body_html):
        if 'data-pn="noll"' not in _m.group(0):
            continue
        _depth, _pos = 1, _m.end()
        for _t in re.finditer(r'<div\b|</div>', body_html[_m.end():]):
            _depth += -1 if _t.group(0) == '</div>' else 1
            if _depth == 0:
                _pos = _m.end() + _t.end()
                break
        _noll_spans.append((_m.start(), _pos))

    heads = []

    def _full_spans(src):
        """v2.29.1 full 独占页块的字符区间（div 深度配对，不数到第一个 </div>）。"""
        out = []
        for _m in re.finditer(r'<div class="[^"]*\bfull-page\b[^"]*"[^>]*>', src):
            _depth, _pos = 1, _m.end()
            for _t in re.finditer(r'<div\b|</div>', src[_m.end():]):
                _depth += -1 if _t.group(0) == '</div>' else 1
                if _depth == 0:
                    _pos = _m.end() + _t.end()
                    break
            out.append((_m.start(), _pos))
        return out

    def _head(m):
        lvl = int(m.group(1))
        if lvl in toc_ex:
            return m.group(0)
        if any(s <= m.start() < e for s, e in _noll_spans):
            return m.group(0)
        inner = m.group(2)
        heads.append((lvl, inner))
        return '<h%s id="md-h-%d">%s</h%s>' % (lvl, len(heads), inner, lvl)

    body = re.sub(r"<h([123])[^>]*>([\s\S]*?)</h\1>", _head, body_html)
    toc_html = ""
    if toc_cfg.get("on") == "on" and heads:
        items = "".join(
            '<div class="toc-l%d"><a href="#md-h-%d">%s</a></div>' % (lvl, i, txt)
            for i, (lvl, txt) in enumerate(heads, 1))
        solo = "break-before:page;break-after:page;" if toc_cfg.get("solo", True) else "break-after:page;"
        toc_html = ('<div class="md-toc-wrap" style="%s"><nav class="md-toc">'
                    '<div class="md-toc-title">%s</div>%s</nav></div>') % (solo, toc_title, items)
        if toc_cfg.get("pos", "top") == "afterh1":
            # v2.29.1 目录不得侵入「独占一页」块：第一个 # 若落在 full 块里，
            # 目录必须插到该块**闭合之后**。原实现一律插在 </h1> 后面，封面
            # 独占页（@@ begin full）里的 # 会把目录塞进封面的 flex 盒，
            # 封面页变成「封面 + 目录」两堆内容（2026-11-03 判例）。
            _m = re.search(r"<h1[\s\S]*?</h1>", body)
            _cut = _m.end() if _m else None
            if _m:
                for _s, _e in _full_spans(body):
                    if _s <= _m.start() < _e:
                        _cut = _e
                        break
            if _cut is None:
                body = toc_html + body
            else:
                body = body[:_cut] + toc_html + body[_cut:]
        else:
            body = toc_html + body

    # v2.29.2 分页预览里 ⋯ 按钮会被一起克隆上纸面：@media print 只约束「真
    # 打印」，屏幕上那层 .pagedjs_page 不受它管，于是打印预览页里每张图右上
    # 都挂着一颗点不动的按钮（真打印件里没有，预览与成品不一致）。剥掉。
    body = re.sub(r'<div class="mde-fig-acts"[\s\S]*?</div>', '', body)

    # 引用编号索引表识别（STYLE_GUIDE 1.2）：表头 = 编号|引用|出处 → ref-table 固定列宽
    body = re.sub(
        r'<table>(\s*<thead>\s*<tr>\s*<th[^>]*>\s*编号\s*</th>\s*'
        r'<th[^>]*>\s*引用\s*</th>\s*<th[^>]*>\s*出处\s*</th>)',
        r'<table class="ref-table">\1', body)

    # v2.16.0 实图输出：orig（默认）/ 300 / 150 三档，只影响产物，不动源文件
    _img_mode = str(page_cfg.get("img") or "orig")
    out_dpi = 300 if _img_mode == "300" else (150 if _img_mode == "150" else 0)
    if out_dpi:
        body = _rewrite_img_width(body, icb_w, out_dpi)

    # 超高长图切片：高 > 版心的图切小条带续排（切点吸附静默行）
    body = _slice_tall_images(body, icb_w, img_maxh, out_dpi)

    # v2.27.1 full 背景图相对路径按文档目录补全。打印页是 http 页面，保持
    # /img?path= 代理形态；不补则后端按工具目录解析，文档同级 .assets 里的
    # 图一律 404（正文图有前端 fixLocalImages 兜底，背景图没有，于是
    # 「正文图能显示、背景图不能」，看起来像背景图语法被截断）。
    if md_path:
        def _abs_proxy_url(u):
            q = urllib.parse.parse_qs(
                urllib.parse.urlparse(u).query).get("path", [""])[0]
            p = q.replace("\\", "/")
            if not p or os.path.isabs(p) or re.match(r"^[A-Za-z]:/", p) \
                    or re.match(r"^(https?:|file:|data:)", p, re.I):
                return u
            p = os.path.dirname(md_path).replace("\\", "/") + "/" + p
            return "/img?path=" + urllib.parse.quote(p, safe="")

        body = re.sub(
            r"background-image:\s*url\((['\"])(/img\?path=[^)'\"]+)\1\)",
            lambda m: "background-image:url('%s')" % _abs_proxy_url(m.group(2)),
            body)
        body = re.sub(
            r'(data-bg-img=")(/img\?path=[^"]+)(")',
            lambda m: m.group(1) + _abs_proxy_url(m.group(2)) + m.group(3),
            body)

    # 图片 src 保持 /img 代理原样：打印版由系统浏览器打开的是服务端
    # http URL（/static/document.paged.html），http 页面按浏览器安全策略
    # 禁止加载 file:/// 本地资源（重写即真实图片全挂——v2.1.3 曾改反）；
    # /img 代理同源 http 可用，长图切片 /static/_slice/ 同理；图表为
    # data: 内嵌天然自包含。用户打印/存 PDF 由浏览器渲染完成后输出，
    # 图片像素已进最终产物，无需页面本身离线可开。

    # 基础正文样式（表格边框/图片版面/断行纪律）——此前缺失是表格边框
    # 在分页导出中消失的根因；置于 ts_css 之前，排版设置的 !important 仍可覆盖
    base_css = (PAGED_BASE_CSS.replace("__IMGMAXH__", ("%.2f" % img_maxh))
                .replace("__PAGECH__", ("%.2f" % page_ch))) + FIGCAP_BASE_CSS

    # v2.35.1 默认字体显性传递：全链路 CSS 不点名任何字体（版权立场，见
    # PAGED_BASE_CSS 注释），正文栈停在 sans-serif 泛型族，实际命中谁由
    # 浏览器环境决定——而无头打印实例对泛型族的解析与有头预览不同
    # （实测 en 无头回落 NSimSun、预览是系统默认无衬线），同一段 CSS
    # 两端排出不同页数。前端导出前在预览环境探测泛型族实际命中的字体
    # （FontFace local() 探存在性 + canvas 字形像素定位回退，见
    # detectDefaultFont），作为运行时事实随请求传 defaultFont；产物里
    # 点名它 = 导出与预览同字体。此规则置 base_css 尾部（在 ts_css 之
    # 前）：面板设置了字体档时 tsCss !important 照常覆盖。
    _dfont = str(default_font or "").strip().replace('"', "")
    if _dfont:
        base_css += ('\n.markdown-body{font-family:-apple-system,'
                     'BlinkMacSystemFont,"%s",sans-serif;}' % _dfont)

    # v2.27.1 纸张底色（深/浅）。正文与边框取色由前端 ts_css 里的
    # .markdown-body.md-tone-* 给出（与预览、HTML 导出同一份 ts-style，单源）；
    # 这里只负责「纸」本身：页盒与文档背景。print-color-adjust:exact 是必需的
    # ——浏览器打印默认丢弃背景色，不加则深色纸印出来仍是白的。
    _tone = "dark" if str(page_cfg.get("tone") or "") == "dark" else "light"
    tone_cls = "md-tone-" + _tone
    # 内容容器必须透明：纸的颜色与 full 背景图都挂在页盒 (.pagedjs_page) 上，
    # 而内容层带着 .markdown-body.md-tone-* 的 !important 背景色，一旦不透明
    # 就把页盒上的背景图整块盖住（浅色纸白底盖白纸看不出，深色纸 + 背景图直接
    # 消失）。注意 Paged.js 会把 #paged-content 连同 class 克隆进每一页、但**不带
    # id**，只写 #paged-content 选择器命中不了克隆体 —— 必须按类选择。
    _see_through = ("#paged-content,.pagedjs_page_content,.pagedjs_area,"
                    ".pagedjs_page .markdown-body{"
                    "background-color:transparent !important;}")
    if _tone == "dark":
        # 必须用 background-color 而非 background 简写：简写会把 background-image
        # 一并重置成 none，而 full 背景图正是给 .pagedjs_page 贴的 background-image
        # （!important 的简写会把它清掉——深色纸下背景图整个消失）。
        # 纸色只上给 .pagedjs_page：Paged.js 的结构是 page > sheet > content，
        # sheet 铺满整页且是 page 的后代，给它上不透明色就会把 page 上的背景图
        # 整块盖住（深色纸 + 背景图 = 图消失、只剩纯色）。
        # 页眉/页脚/页码走 Paged.js 的 margin box，不在正文流里，
        # 正文的 md-tone-dark 规则覆盖不到：不显式上色就会在深色纸上
        # 露出一条白底、并让页码变成看不见的深字。
        paper_css = ("html,body{background-color:#1a1a1c !important;}"
                     ".pagedjs_page{background-color:#1a1a1c !important;}"
                     ".pagedjs_sheet{background-color:transparent !important;}"
                     ".pagedjs_margin{background-color:transparent !important;}"
                     ".pagedjs_margin-content{color:#e6e6e8 !important;}"
                     + _see_through +
                     "*{-webkit-print-color-adjust:exact;print-color-adjust:exact;}")
    else:
        paper_css = _see_through

    # 资源内嵌（全部本地，离线可用）
    katex_css = ""
    kp = os.path.join(HERE, "katex", "katex.min.css")
    if os.path.exists(kp):
        katex_css = io.open(kp, encoding="utf-8").read().replace(
            "url(fonts/", "url(/static/katex/fonts/")
    paged_js = ""
    pp = os.path.join(HERE, "pagedjs", "paged.polyfill.min.js")
    if os.path.exists(pp):
        paged_js = io.open(pp, encoding="utf-8").read().replace("</script", "<\\/script")

    # 页码填充脚本（Paged.js 分页完成、DOM 稳定后填入；模板/位置/字号由配置注入。
    # 外侧模式：奇页右下、偶页左下（书册规范 6.4），sel 传 odd/even 两个选择器）
    pn_pos = pn.get("pos", "outer")
    if pn_pos == "outer":
        sel = {"odd": ".pagedjs_margin-bottom-right .pagedjs_margin-content",
               "even": ".pagedjs_margin-bottom-left .pagedjs_margin-content"}
    else:
        _s = ".pagedjs_margin-%s .pagedjs_margin-content" % PAGED_PAGE_BOX.get(
            pn_pos, "bottom-center").replace("@", "")
        sel = {"odd": _s, "even": _s}
    filler_vals = {
        "__TPL__": json.dumps(pn.get("tpl", "{p}"), ensure_ascii=False),
        "__SEL__": json.dumps(sel),
        "__SIZE__": json.dumps(str(pn.get("size", 9))),
    }
    filler = PAGED_FILLER_TMPL
    for k, v in filler_vals.items():
        filler = filler.replace(k, v)
    filler = filler.replace("</script", "<\\/script")

    # v2.26.8 表格预拆分脚本：置于 PagedConfig 之前（它异步等图片就绪后
    # 才调 PagedPolyfill.preview()，届时 PagedConfig/polyfill 早已就位）
    split_js = (PAGED_SPLIT_TMPL
                .replace("__PGH__", ("%.2f" % pgh_px))
                .replace("__PGW__", ("%.2f" % pgw_px))
                .replace("</script", "<\\/script"))

    # v2.19.1 完成信号预置：PagedConfig.after 是 polyfill 排版全部完成的官方
    # 回调（Vm=window.PagedConfig||{...} 在 polyfill 执行时读取，必须先于它
    # 定义）。after 内微延时等最终 DOM 落定后调 __pgFill 回填页码与目录。
    # v2.26.6 full 背景图页盒衬底：分页完成后把 .full-page[data-bg-img] 的
    # 背景贴到所在 .pagedjs_page（整页含边距，页面背景的本义），块上内联
    # 背景清 none 防双画——预览/HTML 导出是块衬，打印是页盒衬，同一组
    # data-bg-* 属性两种消费方式。
    # v2.26.8 auto:false：启动改由预拆分脚本在图片就绪+表格预拆后手动调
    # PagedPolyfill.preview()——图片没量准就分页，表格行高与拆分预算全错。
    # after 内的孤表头兜底：推演漂移令个别表在页底只装下表头时，Paged.js
    # 自然断产生"整页只有表头"的碎片——移除之（该页本就近满，移除无副
    # 作用；根治靠推演精度专项）。
    paged_cfg = ('window.PagedConfig={auto:false,after:function(){'
                 'return new Promise(function(res){setTimeout(function(){'
                 # v2.29.3 页尾孤标题先搬家，再回填页码（页码按搬完的位置算）
                 # 几何可用性轮询：after 触发时（preview() resolve 后 ~110ms）
                 # 页盒高度实测仍为 0，搬家一个也搬不动。等首屏页盒量出
                 # 真实高度再动（最多 6s，不挡 res）。
                 'try{(function(){var _t=0,_last=-1,_same=0;function _tk(){'
                 'var _p=document.querySelectorAll(".pagedjs_page");'
                 'if(_p.length===_last&&_p.length>1)_same++;else{_same=0;_last=_p.length;}'
                 'var _ok=_p.length>1&&_p[0].getBoundingClientRect().height>100&&_same>=3;'
                 'if(!_ok&&++_t<60){setTimeout(_tk,150);return;}'
                 'window.__pgGeom={n:_p.length,h:_p.length?_p[0].getBoundingClientRect().height:0,tries:_t,same:_same};'
                 # v2.29.5 表格残片拼页先跑（腾出的空间/空页要让孤标题搬家与
                 # 页码回填看到的是拼完后的状态），再孤标题搬家，最后页码
                 'try{window.__pgFixTableFrags&&window.__pgFixTableFrags();}catch(e){if(!window.__pgMoveErr)window.__pgMoveErr="tbl:"+String(e);}'
                 # v2.29.7 浅页回拉：把后页首部「明明放得下」的块搬回前页
                 # （Paged.js avoid 连带顺延造成的页尾大片空白），在孤标题
                 # 搬家之前跑——两者都看到搬完后的最终状态
                 'try{window.__pgPullBack&&window.__pgPullBack();}catch(e){if(!window.__pgMoveErr)window.__pgMoveErr="pull:"+String(e);}'
                 'try{window.__pgMovedHeads=window.__pgFixOrphanHeads?window.__pgFixOrphanHeads():-1;}catch(e){window.__pgMoveErr=String(e);}'
                 'try{window.__pgFill&&window.__pgFill();}catch(e){}'
                 # v2.29.3 回归修复：__pgBgOnce 独立 tick 只给 100×60ms≈6s，
                 # 而几何轮询（60×150ms=9s）+孤标题搬家把分页完成推到 6s 之后，
                 # tick 烧完时 full-page 还没进页盒 → 背景永远贴不上（实测
                 # data-bg-done=0、页盒 background=none）。几何稳定后再给一个
                 # 补贴窗口（40×120ms≈5s），与快速路径 tick 双保险。
                 'try{(function(){var _bn=0;function _btk(){window.__pgBgOnce&&window.__pgBgOnce();if(++_bn<40)setTimeout(_btk,120);}_btk();})();}catch(e){}'
                 '}_tk();})();}catch(e){}'
                 'try{window.__pgFill&&window.__pgFill();}catch(e){}'
                 'try{(function(){'
                 'var _ots=document.querySelectorAll('
                 '".pagedjs_page .markdown-body table");'
                 'for(var _i=0;_i<_ots.length;_i++){'
                 'var _t=_ots[_i];'
                 'if(_t.tHead&&_t.tBodies.length&&'
                 '_t.tBodies[0].rows.length===0&&_t.rows.length===1){'
                 '_t.parentNode.removeChild(_t);}'
                 '}})();}catch(e){}'
                 'try{(function(){'
                 'var SZ={o:"auto",c:"cover",f:"100% 100%"};'
                 'var PS={lt:"left top",ct:"center top",rt:"right top",'
                 'lc:"left center",cc:"center center",rc:"right center",'
                 'lb:"left bottom",cb:"center bottom",rb:"right bottom"};'
                 # v2.27.0 重试：after 里 80ms 的时机早于部分页盒落定，
                 # 原实现一次遍历、closest 为 null 就 continue，且永不重试
                 # （实测同一文档连跑两次：一次贴上、一次全无）。现在无条件
                 # 逐轮重试：每 60ms 一轮、最多 100 轮（约 6s，异步不挡 res()），
                 # 每轮把此刻已在页盒内的块贴上并打 data-bg-done 跳过。
                 # 不能以"本轮是否有命中"为终止条件——元素尚未进页盒时
                 # 命中数与被等待数同时为 0，会当场收工，正是原缺陷的复刻。
                 'function __pgBgOnce(){'
                 'var fls=document.querySelectorAll(".full-page[data-bg-img]");'
                 'var hit=0;'
                 'for(var i=0;i<fls.length;i++){'
                 'var el=fls[i];'
                 'if(el.getAttribute("data-bg-done")==="1")continue;'
                 'var pg=el.closest?el.closest(".pagedjs_page"):null;'
                 'if(!pg)continue;'
                 'var u=el.getAttribute("data-bg-img").replace(/"/g,"%22");'
                 'el.style.backgroundImage="none";'
                 'pg.style.backgroundImage="url(\\""+u+"\\")";'
                 'pg.style.backgroundSize=SZ[el.getAttribute("data-bg-mode")]||"cover";'
                 'pg.style.backgroundPosition=PS[el.getAttribute("data-bg-pos")]||"center center";'
                 'pg.style.backgroundRepeat="no-repeat";'
                 'el.setAttribute("data-bg-done","1");'
                 'hit++;'
                 '}'
                 'return hit;}'
                 # v2.29.3 补跑挂载：几何轮询完成后要再补一轮贴底（分页完成
                 # 晚于快速路径 tick 的 6s 预算时），必须能从 window 引到它
                 'window.__pgBgOnce=__pgBgOnce;'
                 'var __tries=0;'
                 'if(document.querySelectorAll(".full-page[data-bg-img]").length){'
                 '(function tick(){'
                 '__pgBgOnce();'
                 'if(__tries<100){__tries++;setTimeout(tick,60);}'
                 '})();}'
                 '})();}catch(e){}'
                 # v2.27.0 @@ table 列宽修补：Paged.js 拆表用 cloneNode(false)
                 # 重建续片，内联 style 留住了、colgroup 子节点却丢掉，续片
                 # 列宽退化成等分（实测 50/30/20 → 33/33/33）。表格带
                 # data-mde-cols 签名，这里按签名重建缺的 colgroup。
                 # 只在缺失时补，已有 colgroup 的（预拆分脚本造的片）不动。
                 'try{(function(){'
                 'function __pgCols(){'
                 'var tbs=document.querySelectorAll(".pagedjs_page table[data-mde-cols]");'
                 'var fixed=0;'
                 'for(var i=0;i<tbs.length;i++){'
                 'var t=tbs[i];'
                 'if(t.querySelector("colgroup"))continue;'
                 'var sp=t.getAttribute("data-mde-cols").split(",");'
                 'var cg=document.createElement("colgroup");'
                 'for(var j=0;j<sp.length;j++){'
                 'var c=document.createElement("col");'
                 'if(sp[j]&&sp[j]!=="0")c.style.width=sp[j];'
                 'cg.appendChild(c);}'
                 't.insertBefore(cg,t.firstChild);'
                 'fixed++;}'
                 'return fixed;}'
                 'var __ctries=0;'
                 '(function ctick(){'
                 '__pgCols();'
                 'if(__ctries<30){__ctries++;setTimeout(ctick,100);}'
                 '})();'
                 '})();}catch(e){}'
                 'res();},80);});}};')
    paged_cfg = paged_cfg.replace("</script", "<\\/script")

    # 目录版式（STRUCTURE_GUIDE 6.4：点线引导 + 页码右对齐列；
    # 11.4 几何纪律：页码列统一右缘、点线与页码留间距不重叠）
    toc_css = (
        ".md-toc-title{font-size:1.7em;font-weight:700;text-align:center;margin:0 0 1.4em;}"
        ".md-toc .toc-l1{font-weight:600;margin:.9em 0 .25em;}"
        ".md-toc .toc-l2{padding-left:1.6em;}"
        ".md-toc .toc-l3{padding-left:3.2em;}"
        ".md-toc a{display:flex;align-items:baseline;text-decoration:none;color:inherit;padding:.18em 0;}"
        ".md-toc .toc-dots{flex:1;min-width:1.5em;border-bottom:1px dotted #999;"
        "margin:0 6px;transform:translateY(-.25em);}"
        ".md-toc .md-toc-pg{white-space:pre;font-variant-numeric:tabular-nums;}"
    )

    m1 = re.search(r"<h1[^>]*>([\s\S]*?)</h1>", body)
    title = _strip_tags(m1.group(1)) if m1 else "未命名文档"
    title = title.strip() or "未命名文档"

    if native:
        # 原生打印产物：CSS 契约 + 内容 + **唯一一段页内页码脚本**。分页本身
        # 完全交给浏览器打印引擎，脚本只做两件事：量出每个标题落在第几页、
        # 把实测数字写进 @page 的 margin box（两遍法，零三方包）。
        # print-color-adjust:exact 是纸色/封面背景能印出来的
        # 前提（实测：同文档不加则输出纯白纸，加了背景照原样输出）。
        _npaper = paper_css
        if "print-color-adjust" not in _npaper:
            _npaper += ("*{-webkit-print-color-adjust:exact;"
                        "print-color-adjust:exact;}")
        # 纸色只能靠 @page（2026-11-04 三变体对比：给 html 上底色、去掉
        # @page background 后，正文页四角立刻回到白纸，只有版心是深的——
        # 说明 html/body 的底色在打印里只覆盖页心，页边距不属于任何元素）。
        # html 必须透明：它的底色会盖在 @page 之上，表现为「纸色对了、封面
        # 图却被一块版心矩形压住」。body 反而**保留**纸色当双保险——@page
        # 万一在某些内核上失效，至少版心还是深的，不会整张白纸；同色时接缝
        # 不可见，不构成视觉损失。
        _npaper += "@media print{html{background-color:transparent !important;}}"
        _bodyfill = _paper_bg if _paper_bg else "transparent"
        _npaper += ("@media print{body,body.markdown-body,"
                    "body.markdown-body.md-tone-dark,"
                    "body.markdown-body.md-tone-light"
                    "{background-color:%s !important;}}" % _bodyfill)
        try:
            _paper_w = icb_w + float(mr) + float(ml)
        except (TypeError, ValueError):
            _paper_w = 210.0
        # full 块：背景图搬成「命名页 + 真实 <img>」，铺满整张纸且不受打印
        # 对话框「背景图形」开关影响，见 _native_fullbg。
        _fullbg_css, body = _native_fullbg(body, _paper_w, paper_h,
                                           mt, mr, mb, ml, _paper_bg,
                                           mirror=mirror)
        # v2.35.0 页码/目录页码：唯一注入的一段脚本（体积小、只数页不排页，
        # 分页仍然完全交给浏览器打印引擎）。不做这件事的话，{P}/{N} 只能印
        # 物理页数（含目录页），目录条目也永远没有页码——CSS 的 target-counter
        # 与 leader() 在这个内核里都不支持（2026-11-04 实测）。
        # 只挂一处，失败即退出：__pnReady 置位后照旧打印，页脚退回兜底值。
        _pnjs = ""
        if pn.get("on") == "on" or toc_cfg.get("on") == "on":
            _cfg = {"cw": round(icb_w * 96.0 / 25.4, 3),
                    "ch": round(max(50.0, float(paper_h) - float(mt)
                                    - float(mb)) * 96.0 / 25.4, 3),
                    "tpl": pn.get("tpl") or "{p}",
                    "size": pn.get("size", 9),
                    "pos": pn.get("pos", "outer"),
                    # 页码关、只开目录时脚本照样要跑（目录要页码），但**一条
                    # 页脚规则都不许生成**——否则页区循环会凭空造出页脚。
                    "pnon": 1 if pn.get("on") == "on" else 0,
                    "box": PAGED_PAGE_BOX.get(pn.get("pos") or "bc",
                                              "@bottom-center")}
            # v2.37.0 两遍法第二遍：宿主用打印引擎量出的真值，原样交给页内
            # 脚本覆盖测量盒的估计（{P} 与各区 {N}）。白名单构造，这里单独挂。
            _tp = (page_cfg or {}).get("truePages")
            if isinstance(_tp, dict) and _tp:
                _cfg["truePages"] = _tp
            _pnjs = ("<script>window.__PNCFG=%s;</script><script>%s</script>"
                     % (json.dumps(_cfg, ensure_ascii=False), _PN_FILL_JS))
            # 脚本本体不含 "</script" 字面量，无需转义；**不要**把闭合标签转成
            # <\/script——那样标签不再闭合，后面的脚本会被当成文本，整段不执行
            # （2026-11-04 实测：__pnReady 永远为 undefined）。
        # 纸张几何随产物带走（v2.37.1）：宿主量页要用 Shell 的 PrintSettings
        # 重建同一张纸——PrintSettings 的 PageWidth/PageHeight 默认 Letter，
        # 会盖掉 CSS @page。写死 A4 的话，换 B5/A5/自定义纸型量出来的页数就
        # 不是纸上那个数（量的是 A4 上的分页）。这里把真实几何交出去。
        _paperjs = ("<script>window.__PNPAPER=%s;</script>"
                    % json.dumps({"w": _paper_w, "h": paper_h,
                                  "mt": mt, "mr": mr, "mb": mb, "ml": ml},
                                 ensure_ascii=False))
        # 打印窗口自触发：与页码脚本相互独立——页码关掉、只开目录时也要能打印。
        _auto_js = "<script>" + _PRINT_AUTO_JS + "</script>"
        html = (
            '<!DOCTYPE html>\n<html lang="zh-CN"><head><meta charset="UTF-8"><title>%s</title>'
            '<style id="pnpage">%s</style><style>%s</style><style>%s%s%s%s</style>'
            '</head><body class="markdown-body %s"><div id="paged-content" class="markdown-body %s">%s</div>'
            "%s</body></html>"
        ) % (
            html_module.escape(title),
            page_css,
            base_css,
            katex_css,
            toc_css,
            ts_css,
            _npaper + _native_screen_css(_tone, _paper_w, paper_h,
                                         mt, mr, mb, ml) + _fullbg_css,
            tone_cls,
            tone_cls,
            body,
            _paperjs + _pnjs + _auto_js,
        )
        return html

    html = (
        '<!DOCTYPE html>\n<html lang="zh-CN"><head><meta charset="UTF-8"><title>%s</title>'
        "<style>%s</style><style>%s</style><style>%s%s%s%s</style>"
        '</head><body class="markdown-body %s"><div id="paged-content" class="markdown-body %s">%s</div>'
        "<script>%s</script>"
        "<script>%s</script>"
        "<script>%s</script>"
        "<script>%s</script></body></html>"
    ) % (
        html_module.escape(title),
        page_css,
        base_css,
        katex_css,
        toc_css,
        ts_css,
        paper_css,
        tone_cls,
        tone_cls,
        body,
        split_js,
        paged_cfg,
        paged_js,
        filler,
    )
    return html


if HERE not in sys.path:
    sys.path.insert(0, HERE)
try:
    from md_assets import materialize_images
    from md_assets import materialize_into
except Exception:
    import traceback as _tb
    try:
        with open(os.path.join(RUNTIME_DIR, "md_assets.err"), "a",
                  encoding="utf-8") as _ef:
            _ef.write(_tb.format_exc() + "\n")
    except Exception:
        pass
    materialize_images = None
    materialize_into = None


_SHELL_FOLDERS_KEY = ("Software\\Microsoft\\Windows\\CurrentVersion\\"
                      "Explorer\\User Shell Folders")


def _shell_folder(regval, fallback=""):
    """读取 HKCU User Shell Folders 中的真实路径。
    这样能正确处理 OneDrive 重定向（例如桌面实际在 D:\\...\\OneDrive\\Desktop），
    而不是想当然地拼 C:\\Users\\<name>\\Desktop。失败则用 fallback。"""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            _SHELL_FOLDERS_KEY) as k:
            v, _ = winreg.QueryValueEx(k, regval)
            v = os.path.expandvars(v)
            if v and os.path.isdir(v):
                return v
    except Exception:
        pass
    return fallback


def _common_dirs():
    home = os.path.expanduser("~")
    cands = {
        "desktop": _shell_folder("Desktop", os.path.join(home, "Desktop")),
        "docs": _shell_folder("Personal", os.path.join(home, "Documents")),
        "downloads": _shell_folder(
            "{374DE290-123F-4565-9164-39C4925E467B}",
            os.path.join(home, "Downloads")),
        "home": home,
    }
    return {k: v for k, v in cands.items() if v and os.path.isdir(v)}


_LAST_DOC_DIR = [""]
REF_MAX_BYTES = 200 * 1024 * 1024   # v3.6.0 /api/ref 单文件上限（> 此值 413）
_LAST_PING = [time.time()]          # 最近一次页面心跳时间
_START_TIME = [time.time()]         # 服务启动时间（用于宽限期）
_BYE_AT = [0.0]                     # 所有会话均已卸载的时间（0=无待退出）
_LIVE_SESSIONS = {}                 # 活跃页面会话: token -> 最后心跳时间
                                    # （token 由前端每标签生成，见 markdown-editor.html
                                    #  sessionToken；多窗口/多标签共享本服务）


def _live_tok(qs):
    """从 query string 取会话 token；缺失/损坏时归一为固定占位（兼容旧页面）"""
    try:
        return (urllib.parse.parse_qs(qs or "").get("tok", [""])[0] or "").strip() or "_legacy"
    except Exception:
        return "_legacy"


def _keepalive_ping(tok):
    """会话心跳：登记存活并撤销"全体待退出"。闲置（切标签/最小化）绝不触发退出。"""
    now = time.time()
    _LIVE_SESSIONS[tok] = now
    _LAST_PING[0] = now
    _BYE_AT[0] = 0.0                 # 任一会话恢复心跳 => 撤销待退出（刷新/重开场景）


def _keepalive_bye(tok):
    """会话卸载：只下线本会话；仅当【最后一个】会话下线才进入待退出倒计时。"""
    _LIVE_SESSIONS.pop(tok, None)
    try:
        with io.open(os.path.join(RUNTIME_DIR, "lifecycle.log"),
                     "a", encoding="utf-8") as _f:
            _f.write("%s bye tok=%s live=%d bye_at=%s\n"
                     % (time.strftime("%H:%M:%S"), tok, len(_LIVE_SESSIONS),
                        time.strftime("%H:%M:%S", time.localtime(_BYE_AT[0]))))
    except Exception:
        pass
    if _LIVE_SESSIONS:
        _BYE_AT[0] = 0.0             # 还有其他窗口/标签活着，服务继续保活
    elif _BYE_AT[0] == 0.0:
        _BYE_AT[0] = time.time()


def _run_picker(script, tmpname):
    """在独立进程中弹选择框；结果经临时文件回传（空串=取消或不可用）。"""
    here = os.path.dirname(os.path.abspath(__file__))
    picker = os.path.join(here, script)
    if not os.path.exists(picker):
        return ""
    tmp = os.path.join(tempfile.gettempdir(), tmpname)
    try:
        if os.path.exists(tmp):
            os.remove(tmp)
    except Exception:
        pass
    exe_dir = os.path.dirname(sys.executable)
    py_exe = os.path.join(exe_dir, "python.exe")
    if not os.path.exists(py_exe):
        py_exe = sys.executable
    try:
        subprocess.run([py_exe, picker, tmp], timeout=900,
                       creationflags=0x08000000)
    except Exception:
        pass
    try:
        return io.open(tmp, encoding="utf-8").read().strip()
    except Exception:
        return ""


def _pick_file_subprocess(initdir="", mode=""):
    """原生"打开文件"框（GetOpenFileNameW，过滤 .md/.smd/.smdm）；独立子进程弹窗，
    路径经临时文件回传（与 _pick_dir_subprocess 同模式）。取消/失败返回空串。
    mode="template" 时收窄成只挑母版（导入母版库用）。"""
    here = os.path.dirname(os.path.abspath(__file__))
    picker = os.path.join(here, "_pickfile.py")
    if not os.path.exists(picker):
        return ""
    tmp = os.path.join(tempfile.gettempdir(), "mdeditor_pickfile.txt")
    try:
        if os.path.exists(tmp):
            os.remove(tmp)
    except Exception:
        pass
    exe_dir = os.path.dirname(sys.executable)
    py_exe = os.path.join(exe_dir, "python.exe")
    if not os.path.exists(py_exe):
        py_exe = sys.executable
    try:
        subprocess.run([py_exe, picker, tmp, initdir or "", mode or ""], timeout=900,
                       creationflags=0x08000000)
    except Exception:
        pass
    try:
        return io.open(tmp, encoding="utf-8").read().strip()
    except Exception:
        return ""


def _pick_save_subprocess(ext, init_dir="", title="", default_name=""):
    """原生"另存为"框（GetSaveFileNameW，过滤 <ext>）；独立子进程弹窗，
    路径经临时文件回传。取消/失败返回空串。"""
    here = os.path.dirname(os.path.abspath(__file__))
    picker = os.path.join(here, "_picksave.py")
    if not os.path.exists(picker):
        return ""
    tmp = os.path.join(tempfile.gettempdir(), "mdeditor_picksave.txt")
    try:
        if os.path.exists(tmp):
            os.remove(tmp)
    except Exception:
        pass
    exe_dir = os.path.dirname(sys.executable)
    py_exe = os.path.join(exe_dir, "python.exe")
    if not os.path.exists(py_exe):
        py_exe = sys.executable
    try:
        subprocess.run([py_exe, picker, tmp, ext, init_dir or "",
                        title or "", default_name or ""],
                       timeout=900, creationflags=0x08000000)
    except Exception:
        pass
    try:
        return io.open(tmp, encoding="utf-8").read().strip()
    except Exception:
        return ""


def _pick_dir_subprocess():
    """只使用现代文件夹选择框（IFileOpenDialog + FOS_PICKFOLDERS）。
    用户取消 -> 返回空串，不再回退（回退会二次弹老式框，用户已明确弃用）。
    现代框不可用时返回空串并写诊断日志。"""
    r = _run_picker("_pickdir_modern.py", "mdeditor_pickdir2.txt")
    if r == "@CANCEL@":
        _pickdir_log("modern: 用户取消")
        return ""
    if r:
        _pickdir_log("modern: 选中 %s" % r)
        return r
    _pickdir_log("modern: 不可用/无返回（未回退）")
    return ""


def _find_edge_chromium():
    """找本机 Edge/Chrome 可执行文件（同为 Chromium 内核，CLI 打印参数
    一致）。顺序：PATH → 常见安装位置。找不到返回 None（调用方报错，
    不猜第三套路径——fail-closed）。"""
    for name in ("msedge", "msedge.exe", "chrome", "chrome.exe"):
        w = shutil.which(name)
        if w:
            return w
    cands = (
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    )
    for c in cands:
        if os.path.isfile(c):
            return c
    return None


def _pickdir_log(msg):
    try:
        import time as _t
        with io.open(os.path.join(RUNTIME_DIR, "pickdir.log"), "a",
                     encoding="utf-8") as f:
            f.write("%s %s\n" % (_t.strftime("%H:%M:%S"), msg))
    except Exception:
        pass


def _idle_watchdog(grace=None, check=0.5):
    """只在【所有窗口/标签都确实关闭】时退出服务。

    多窗口/多标签共享本后端，会话以 token 区分（前端每标签生成，见
    markdown-editor.html sessionToken；/api/ping、/api/bye 带 ?tok=）：
    - 主判定：全部会话都收到卸载通知(/api/bye，pagehide→sendBeacon)后
      进入宽限倒计时；宽限期内出现任何新会话心跳（刷新/重开）即撤销。
    - 保活：只要还有任一会话存活（_LIVE_SESSIONS 非空），服务绝不退出
      ——关闭某个窗口不影响其它窗口（这正是多开的核心语义）。
    - 兜底：WebView2 被直接拽掉时 pagehide 跑不到、bye 发不出，该会话
      按最后心跳停滞超 orphan 宽限（默认 5 分钟）做幽灵清理；全部会话
      清光后按 max(最后心跳, 服务启动) 超 orphan 同样回收，防僵尸端口。
      后台标签页心跳节流最长约 1 分钟，5 分钟足够保守，不误杀
      最小化/切走的窗口。

    明确不做的事：**不做"空闲超时"判定**。
    切换标签页、最小化、长时间不操作都不等于关闭 —— 只要会话还在，
    服务就活着。可用环境变量 MD_EXIT_GRACE/MD_EXIT_ORPHAN_GRACE
    覆盖宽限期（便于测试）。"""
    if grace is None:
        grace = float(os.environ.get("MD_EXIT_GRACE", "8"))
    orphan = float(os.environ.get("MD_EXIT_ORPHAN_GRACE", "300"))
    _START_TIME[0] = time.time()
    if not _auto_stop_enabled():
        return

    def _do_stop(reason):
        try:
            with io.open(os.path.join(RUNTIME_DIR, "lifecycle.log"),
                         "a", encoding="utf-8") as f:
                f.write("%s %s -> stop service\n"
                        % (time.strftime("%H:%M:%S"), reason))
        except Exception:
            pass
        if _smd is not None:
            try:
                _smd.clear_tmp()   # 会话结束，清 .smd 解包缓存
            except Exception:
                pass
        os._exit(0)

    while True:
        time.sleep(check)
        now = time.time()
        # 幽灵清理：无 bye 的会话心跳停滞超过 orphan（页面/窗口被强杀）
        for t in [t for t, ts in _LIVE_SESSIONS.items() if now - ts >= orphan]:
            del _LIVE_SESSIONS[t]
        if _LIVE_SESSIONS:
            continue          # 仍有存活窗口/标签，服务保活
        bye = _BYE_AT[0]
        if not bye:
            # 兜底：从未 bye 且已无存活会话，心跳断流超 orphan 宽限。
            # 基准取「最后心跳 / 服务启动」的较大者——页面从未打开过的
            # 孤儿服务（起服务后 5 分钟无页面接入）同样回收。
            if now - max(_LAST_PING[0], _START_TIME[0]) >= orphan:
                _do_stop("heartbeat lost (page killed without bye)")
            continue
        if now - bye < grace:
            continue
        # 宽限期内又收到过心跳 => 是刷新/重开，撤销退出
        if now - _LAST_PING[0] < grace:
            continue
        _do_stop("page closed")


def _auto_stop_enabled():
    """runtime/settings.json 里的 auto_stop（默认开启）。"""
    try:
        import json as _json
        p = os.path.join(RUNTIME_DIR, "settings.json")
        d = _json.loads(io.open(p, encoding="utf-8").read())
        return bool(d.get("auto_stop", True))
    except Exception:
        return True


def main():
    if _smd is not None:
        try:
            _smd.clear_tmp()   # 启动清掉上次会话的 .smd 解包缓存（数据以 .smd 为准）
        except Exception:
            pass
    srv = Server()
    srv.start()
    atexit.register(srv.stop)
    # 空闲自动退出：页面关闭后无人使用，服务自行结束（无需手动 md_stop）
    threading.Thread(target=_idle_watchdog, daemon=True).start()
    ev = threading.Event()
    try:
        ev.wait()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
