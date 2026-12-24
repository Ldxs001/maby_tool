/* md-parser.test.cjs — 抽取版解释器回归测试（Node CommonJS）
 * 覆盖 MDEditor 全部方言语法：基础排版 + low runner（数据点 / 执行点 / 标记）+ 上下标。
 * 运行：node md-parser.test.cjs
 *
 * 说明：
 *   1. 公式 $...$ 与图表真实出图由 UI 层（extractMath / renderDiagrams）处理，
 *      本解释器（parseMarkdown）只产出结构化 HTML：公式原样保留、图表出占位。
 *   2. 独立调用 parseMarkdown 时，行内语法按 CommonMark 反斜杠转义（\, → ,）。
 *   3. 已知缺陷（未纳入断言，详见文件末 KNOWN BUGS）：未闭合数据点会死循环。
 */
const P = require('./md-parser.js');
const { parseMarkdown, parseInline } = P;

let pass = 0, fail = 0;
function t(name, fn) {
  let ok = false, note = '';
  try { ok = fn() === true; } catch (e) { ok = false; note = '  ← ' + e.message; }
  console.log((ok ? 'PASS' : 'FAIL') + '  ' + name + (ok ? '' : note));
  ok ? pass++ : fail++;
}
function section(title) { console.log(''); console.log('— ' + title + ' —'); }

/* ===== 属性取值 / 解码 ===== */
function attrOf(html, name) {
  const m = html.match(new RegExp(name + '="([^"]*)"'));
  return m ? m[1] : null;
}
function dec(s) {
  return s.replace(/&quot;/g, '"').replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&amp;/g, '&');
}
/* data-dp-val → {ch, val}；无该属性（fail-closed）→ null */
function dpOf(html) {
  const raw = attrOf(html, 'data-dp-val');
  return raw === null ? null : JSON.parse(dec(raw));
}
function j(v) { return JSON.stringify(v); }

/* ============================================================
 * 一、基础排版方言（v2.0 起）
 * ============================================================ */
const baseSrc = [
  '# 标题', '',
  '**粗** 与 *斜* 与 ~~删~~ 与 `code` 与 [链接](http://x.com)', '',
  '+ 实心项', '- 空心项', '* 这不是列表（斜体）*', '',
  '- [x] 已办任务', '- [ ] 未办任务', '',
  '1. 一', '2. 二', '3. 三', '',
  '```python', 'def f(): return 1', '```', '',
  '```mermaid {40c}', 'graph TD; A-->B', '```', '',
  '```dot', 'digraph G { a->b }', '```', '',
  '```vega', '{"$schema":"https://vega.github.io/schema/vega/v5.json"}', '```', '',
  '| 左 | 右 | 中 |', '| :-- | --: | :--: |', '| a | b | c |', '',
  '![图](a.png){30c}', '',
  '@@ begin fill {50|50}', '![左](l.png){50}', '', '![右](r.png){50}', '@@ end fill', '',
  '<<<', '被缩进包围的内容', '<<<', '',
  '行内公式 $E=mc^2$ 与块级 $$ \\sum_i x_i $$ 由 UI 层处理。'
].join('\n');
const bh = parseMarkdown(baseSrc);

section('一、基础排版方言');
t('标题 <h1>', () => /<h1>标题<\/h1>/.test(bh));
t('粗体 <strong>', () => /<strong>粗<\/strong>/.test(bh));
t('斜体 <em>', () => /<em>斜<\/em>/.test(bh));
t('删除 <del>', () => /<del>删<\/del>/.test(bh));
t('行内代码 <code>', () => /<code>code<\/code>/.test(bh));
t('链接 target=_blank', () => /<a href="http:\/\/x\.com"[^>]*target="_blank"/.test(bh));
t('列表 + 实心 u-solid', () => /class="u-solid"/.test(bh));
t('列表 - 空心 u-hollow', () => /class="u-hollow"/.test(bh));
t('星号不作列表（纯斜体）', () => !/<li[^>]*>\* 这不是列表/.test(bh) && /<em> 这不是列表（斜体）<\/em>/.test(bh));
t('任务列表 checked', () => /<li class="task"><input type="checkbox" disabled checked>/.test(bh));
t('任务列表 unchecked', () => /<li class="task"><input type="checkbox" disabled>/.test(bh));
t('有序接力 <ol>', () => /<ol/.test(bh));
t('代码块 lang-python', () => /<pre><code class="lang-python">/.test(bh));
t('图表 mermaid 占位', () => /data-diagram="mermaid"/.test(bh));
t('图表 mermaid 宽度40%', () => /style="width:40%"/.test(bh));
t('图表 mermaid 对齐 center', () => /data-diagram-align="center"/.test(bh));
t('图表 dot 占位', () => /data-diagram="dot"/.test(bh));
t('图表 vega 占位', () => /data-diagram="vega"/.test(bh));
t('图表 data-code 编码', () => /data-code="/.test(bh));
t('表格 th 居中', () => /<th style="text-align:center">中<\/th>/.test(bh));
t('表格 td 右对齐', () => /<td style="text-align:right">b<\/td>/.test(bh));
t('表格 td 左对齐', () => /<td style="text-align:left">a<\/td>/.test(bh));
t('图片 {30c} 宽度30%', () => /width:30%/.test(bh) && /<img src="a\.png"/.test(bh));
t('图片 {30c} 居中', () => /margin-left:auto !important;margin-right:auto !important/.test(bh));
t('分栏 fill-row', () => /class="fill-row"/.test(bh));
t('分栏 fill-col 50%', () => /class="fill-col" style="width:50%"/.test(bh));
t('缩进块 ind-blk', () => /class="ind-blk" style="margin-left:/.test(bh));
t('行内公式原样保留', () => bh.includes('$E=mc^2$'));

/* ============================================================
 * 二、low runner 数据点（v2.6 六形式 + 四种池名 + fail-closed）
 *    产出：<span class="mde-dp" data-dp data-dp-alias data-dp-val>
 *    data-dp-val = {"ch":"kv"|"vals", "val": …}
 * ============================================================ */
section('二、数据点 · 六形式');

t('形式1 单值文本（无逗号无 ==）→ vals 字符串', () => {
  const h = parseInline('@@ MDE_{本月累计增长}');
  const v = dpOf(h);
  return v.ch === 'vals' && v.val === '本月累计增长' && h.includes('>本月累计增长</span>');
});

t('形式2 单键值对 → kv 对象 + 只显示值', () => {
  const h = parseInline('@@ MDE_{a == 3}');
  const v = dpOf(h);
  return v.ch === 'kv' && j(v.val) === '{"a":"3"}' && h.includes('>3</span>');
});

t('形式3 纯值向量 → vals 数组', () => {
  const v = dpOf(parseInline('@@ MDE_{1,2,3}'));
  return v.ch === 'vals' && j(v.val) === '["1","2","3"]';
});

t('形式4 键值对向量 → kv 多对', () => {
  const h = parseInline('@@ MDE_{a == 1,b == 2}');
  const v = dpOf(h);
  return v.ch === 'kv' && j(v.val) === '{"a":"1","b":"2"}' && h.includes('>1、2</span>');
});

t('行进抽取 ((v)) → vals 数组 + 显示去标记', () => {
  const h = parseInline('@@ MDE_{同比 ((12.5%)) 环比 ((3.1%))}');
  const v = dpOf(h);
  return v.ch === 'vals' && j(v.val) === '["12.5%","3.1%"]'
    && h.includes('>同比 12.5% 环比 3.1%</span>');
});

t('行进抽取 ((k == v)) → kv 对象', () => {
  const h = parseInline('@@ MDE_{本月 ((收入 == 120)) 万元}');
  const v = dpOf(h);
  return v.ch === 'kv' && j(v.val) === '{"收入":"120"}' && h.includes('>120</span>');
});

t('形式5 表格 :2 坐标裁剪 → 二维（屏幕仍显示整张原表）', () => {
  const h = parseMarkdown([
    '@@ MDE_:2(2x2){', '| 名称 | 数值 |', '| --- | --- |',
    '| 甲 | 1 |', '| 乙 | 2 |', '}'
  ].join('\n'));
  const v = dpOf(h);
  const cells = ['名称', '数值', '甲', '乙'];
  return v.ch === 'vals'
    && j(v.val) === '[["1"],["2"]]'          // 数据只给裁剪区
    && /^<div class="mde-dp mde-dp-block"/.test(h)
    && h.includes('<table>')
    && cells.every(c => h.includes('>' + c + '<'))   // 显示整张原表
    && !h.includes('[数据表');               // 不再造尺寸标签
});

t('形式5 表格 :2() 全表 → 含表头三行', () => {
  const h = parseMarkdown([
    '@@ MDE_:2(){', '| 名称 | 数值 |', '| --- | --- |',
    '| 甲 | 1 |', '| 乙 | 2 |', '}'
  ].join('\n'));
  const v = dpOf(h);
  return j(v.val) === '[["名称","数值"],["甲","1"],["乙","2"]]'
    && (h.match(/<tr>/g) || []).length === 3;
});

const t3html = parseMarkdown([
  '@@ MDE_:3(){', '| a | b |', '| - | - |', '| 1 | 2 |', '',
  '| c | d |', '| - | - |', '| 3 | 4 |', '}'
].join('\n'));

t('形式6 表格 :3 多表 → 三层数据', () => {
  const v = dpOf(t3html);
  return v.ch === 'vals'
    && j(v.val) === '[[["a","b"],["1","2"]],[["c","d"],["3","4"]]]';
});

t('[BUG-3] 形式6 :3 → 渲染成两张真表格', () => {
  const n = (t3html.match(/<table>/g) || []).length;
  return n === 2 && !t3html.includes('[数据块');
});

t('表格型显性/隐性只差一个下划线：显性出表格、隐性整块不渲染', () => {
  const body = ['| a | b |', '| - | - |', '| 1 | 2 |'];
  const on = parseMarkdown(['@@ MDE_:2(){'].concat(body, ['}']).join('\n'));
  const off = parseMarkdown(['@@ MDE__:2(){'].concat(body, ['}']).join('\n'));
  const dp = k => (k.match(/data-dp-val="[^"]*"/) || [''])[0];
  return on.includes('<table>') && on.includes('mde-dp-block')
    && !off.includes('<table>')                     // 隐性不产出任何可见内容
    && off.includes('mde-dp-hidden')
    && dp(on) === dp(off);                          // 两者交给 run 的数据完全相同
});

t('表格型缺分隔行也渲染成表格（结构行自动补，可见字符不动）', () => {
  const h = parseMarkdown(['@@ MDE_:2(){', '| 项目 | 一月 |', '| 收入 | 100 |', '}'].join('\n'));
  return h.includes('<table>') && h.includes('<th>项目</th>') && h.includes('<td>收入</td>')
    && !h.includes('| 项目 | 一月 |');            // 竖线不残留在屏幕上
});

t('表格型是块级元素：不套在 <p> 里（否则 HTML 会提前闭合 p）', () => {
  const h = parseMarkdown(['@@ MDE_:2(){', '| a | b |', '| - | - |', '| 1 | 2 |', '}'].join('\n'));
  return /^<div class="mde-dp mde-dp-block"/.test(h) && !/<p><div/.test(h);
});

t('跨行数据点（形式1 长文本）', () => {
  const h = parseMarkdown([
    '@@ MDE_{2024 年营收 ((12.3 亿))，', '全年同比 ((+8%))}'
  ].join('\n'));
  const v = dpOf(h);
  return v && v.ch === 'vals' && j(v.val) === '["12.3 亿","+8%"]' && /^<p><span class="mde-dp"/.test(h);
});

section('三、数据点 · 四种池名 / fail-closed');

t('公共显性 @@ MDE_{} → 可见', () => {
  const h = parseInline('@@ MDE_{a == 3}');
  return /class="mde-dp"/.test(h) && !/mde-dp-hidden/.test(h) && !/display:none/.test(h);
});

t('公共隐性 @@ MDE__{} → display:none', () => {
  const h = parseInline('@@ MDE__{a == 3}');
  return /class="mde-dp mde-dp-hidden" style="display:none"/.test(h) && h.includes('></span>');
});

t('别名显性 @@ MDE_甲{} → data-dp-alias=甲', () => {
  const h = parseInline('@@ MDE_甲{a == 3}');
  return attrOf(h, 'data-dp-alias') === '甲' && !/mde-dp-hidden/.test(h);
});

t('别名隐性 @@ MDE__甲{} → 隐性 + 别名', () => {
  const h = parseInline('@@ MDE__甲{a == 3}');
  return attrOf(h, 'data-dp-alias') === '甲' && /mde-dp-hidden/.test(h);
});

t('data-dp 存原文（URI 编码）', () => {
  const h = parseInline('@@ MDE_{a == 3}');
  return attrOf(h, 'data-dp') === encodeURIComponent('a == 3');
});

t('[BUG-2] fail-closed 直写与行进混用 → 原文不动', () => {
  const h = parseInline('@@ MDE_{a, ((b))}');
  return h === '@@ MDE_{a, ((b))}' && !h.includes('mde-dp');
});

t('[BUG-2] fail-closed 键值向量有段缺 == → 原文不动', () => {
  const h = parseInline('@@ MDE_{a == 1,b}');
  return h === '@@ MDE_{a == 1,b}' && !h.includes('mde-dp');
});

t('[BUG-2] fail-closed 行进未闭合 (( → 原文不动', () => {
  const h = parseInline('@@ MDE_{同比 ((12.5%}');
  return !h.includes('mde-dp') && h.includes('@@ MDE_{同比');
});

/* ============================================================
 * 四、执行点（import / from … import / is 别名 / {global 标记}）
 *    产出：<span class="mde-run" data-run-mod data-run-fn data-run-alias
 *          data-run-global data-run-orig>
 * ============================================================ */
section('四、执行点');

t('公共 import：模块 / 函数默认 run / 无别名', () => {
  const h = parseInline('@@ MDE import stats');
  return /class="mde-run"/.test(h)
    && attrOf(h, 'data-run-mod') === 'stats'
    && attrOf(h, 'data-run-fn') === 'run'
    && attrOf(h, 'data-run-alias') === '';
});

t('from … import …：模块与函数分开取', () => {
  const h = parseInline('@@ MDE from 数据源 import 汇总');
  return attrOf(h, 'data-run-mod') === '数据源' && attrOf(h, 'data-run-fn') === '汇总';
});

t('is 别名 → data-run-alias', () => {
  const h = parseInline('@@ MDE from stats import run is 甲');
  return attrOf(h, 'data-run-alias') === '甲';
});

t('可见执行点占位 …', () => {
  const h = parseInline('@@ MDE import stats');
  return h.includes('>…</span>') && !/mde-run-global/.test(h);
});

t('{global p} → mde-run-global + 无占位 + 不写内联 display:none', () => {
  const h = parseInline('@@ MDE import stats {global p}');
  return /mde-run-global/.test(h)
    && attrOf(h, 'data-run-global') === 'p'
    && !h.includes('>…</span>')
    && !/style="display:none"/.test(h);
});

t('data-run-orig 存原文（URI 编码）', () => {
  const h = parseInline('@@ MDE import stats');
  return attrOf(h, 'data-run-orig') === encodeURIComponent('@@ MDE import stats');
});

/* ============================================================
 * 五、'''标记（配合 {global p} 使用）
 *    产出：<span class="mde-mark" data-mark="p">'''p</span>
 * ============================================================ */
section('五、三引号标记');

t('行内 \'\'\'名称 → mde-mark', () => {
  const h = parseInline('\'\'\'p 的实例内容');
  return /class="mde-mark" data-mark="p"/.test(h) && h.includes('\'\'\'p');
});

t('中文标记名', () => {
  const h = parseInline('\'\'\'第一段');
  return attrOf(h, 'data-mark') === '第一段';
});

t('代码围栏内 \'\'\' 不转标记', () => {
  const h = parseMarkdown(['```text', '\'\'\'p 原样', '```'].join('\n'));
  return h.includes('\'\'\'p 原样') && !h.includes('mde-mark');
});

/* ============================================================
 * 六、上下标（v2.6.10，LaTeX 写法但不加 $）
 *    ^{任意内容} → <sup>、_{任意内容} → <sub>
 * ============================================================ */
section('六、上下标');

t('上标 ^{1}', () => parseInline('a^{1}') === 'a<sup>1</sup>');
t('上标 ^{[1]}（引用编号）', () => parseInline('引用^{[1]}') === '引用<sup>[1]</sup>');
t('上标 ^{世界之光}（中文）', () => parseInline('x^{世界之光}') === 'x<sup>世界之光</sup>');
t('下标 _{2}', () => parseInline('H_{2}O') === 'H<sub>2</sub>O');
t('上下标连写', () => parseInline('v_{max}^{2}') === 'v<sub>max</sub><sup>2</sup>');
t('a^b 不带花括号 → 原位', () => parseInline('a^b') === 'a^b');
t('^{未闭合 → 原位', () => parseInline('a^{b') === 'a^{b');
t('\\^{1} 转义 → 字面', () => parseInline('\\^{1}') === '^{1}');
t('多个下标不被 _.._ 斜体吃掉', () => parseInline('x_{a} 与 y_{b}') === 'x<sub>a</sub> 与 y<sub>b</sub>');
t('行内代码内 ^{1} 不解析', () => parseInline('`x^{1}`') === '<code>x^{1}</code>');
t('正文段落内生效', () => parseMarkdown('速度 v_{max}^{2}，单位 m/s^{2}').includes('<sub>max</sub><sup>2</sup>'));
t('表格单元格内生效', () => parseMarkdown('| 量 |\n| --- |\n| m^{2} |').includes('<th>量</th>') &&
  parseMarkdown('| 量 |\n| --- |\n| m^{2} |').includes('<td>m<sup>2</sup></td>'));

/* ============================================================
 * 六B、下划线（v2.41.0，++ 定界）
 *    普通形态 ++文字++ → <u class="uline">；重复形态 ++{y x n}++，
 *    y 受控集只有 0（空字符 U+00A0）/ □（方框），n 限 1–200，越界/未知
 *    单元一律原文保留（fail-closed）。
 * ============================================================ */
section('六B、下划线');

t('普通 ++文字++ → u.uline', () => parseInline('++重点++') === '<u class="uline">重点</u>');
t('内容可含加粗（强调在先）', () => parseInline('++**粗**++') === '<u class="uline"><strong>粗</strong></u>');
t('内容可含删除线', () => parseInline('++~~删~~++') === '<u class="uline"><del>删</del></u>');
t('+++x+++ → +<u>x</u>+（fail-open 无害）', () => parseInline('+++x+++') === '+<u class="uline">x</u>+');
t('重复形态：0=空字符（NBSP × n）', () => parseInline('++{0 x 3}++') === '<u class="uline">\u00A0\u00A0\u00A0</u>');
t('重复形态：□=方框 × n', () => parseInline('++{□ x 3}++') === '<u class="uline">□□□</u>');
t('重复形态：全角 × 分隔符', () => parseInline('++{0×3}++') === '<u class="uline">\u00A0\u00A0\u00A0</u>');
t('重复形态：无空格紧凑写法 0x9', () => parseInline('++{0x9}++') === '<u class="uline">' + '\u00A0'.repeat(9) + '</u>');
t('重复形态：未知单元 → 原文保留', () => parseInline('++{a x 3}++') === '++{a x 3}++');
t('重复形态：_ 不是单元 → 原文保留', () => parseInline('++{_ x 3}++') === '++{_ x 3}++');
t('重复形态：n=0 → 原文保留', () => parseInline('++{0 x 0}++') === '++{0 x 0}++');
t('重复形态：n=201 越界 → 原文保留', () => parseInline('++{0 x 201}++') === '++{0 x 201}++');
t('重复形态：n=200 上界可用', () => parseInline('++{□ x 200}++').startsWith('<u class="uline">□'));
t('重复形态展开不参与斜体', () => parseInline('++{0 x 3}++') === '<u class="uline">\u00A0\u00A0\u00A0</u>');
t('普通形态内容不含 +（++a+b++ 字面）', () => parseInline('++a+b++') === '++a+b++');
t('两段各自成对', () => parseInline('++a++ 与 ++b++') === '<u class="uline">a</u> 与 <u class="uline">b</u>');
t('行内代码内 ++ 不解析', () => parseInline('`++x++`') === '<code>++x++</code>');
t('正文段落内生效', () => parseMarkdown('填写 ++{0 x 5}++ 完成').includes('<u class="uline">' + '\u00A0'.repeat(5) + '</u>'));

/* ============================================================
 * 七、导出面（供外部调用 / 改造）
 * ============================================================ */
section('七、导出面');
t('9 个导出函数齐备', () => ['parseMarkdown', 'parseInline', 'parseList', 'parseTable',
  'parseFenceLang', 'splitRow', 'escapeHtml', 'escAttr', 'sanitizeUrl'
].every(k => typeof P[k] === 'function'));
t('parseMarkdown(src, 0, {indents}) 第三参生效（列表档叠加到下一个容器）', () => {
  const s = ['<<<', '+ 项', '<<<', '<<<', '内层', '<<<'].join('\n');
  const a = parseMarkdown(s);
  const b = parseMarkdown(s, 0, { indents: { p: 0, quote: 0, li: 40 } });
  return a.split('margin-left:40px').length === 1 && b.includes('margin-left:40px');
});

/* ============================================================
 * 八、未闭合数据点 fail-closed（BUG-1 回归：不许死循环）
 *    条件：行首 @@ MDE…{ 且该行之后全文再无 }。修复前 parseMarkdown 在本段
 *    无限空转（浏览器 = 打开文件即卡死）；修复后该行按普通文本渲染。
 *    注意：这些断言本身就是防呆——若退回死循环，测试会挂住而不是 FAIL，
 *    所以外跑请带超时：timeout 60 node md-parser.test.cjs
 * ============================================================ */
section('八、未闭合数据点 fail-closed');

t('未闭合数据点：原文保留、不卡死', () =>
  parseMarkdown('@@ MDE_{a == 3') === '<p>@@ MDE_{a == 3</p>');

t('未闭合表格型：原文保留、不卡死', () => {
  const h = parseMarkdown(['@@ MDE_:2(2x2){', '| a | b |'].join('\n'));
  return h.startsWith('<p>@@ MDE_:2(2x2){</p>') && h.includes('| a | b |');
});

t('未闭合后接正文：正文不被吞', () => {
  const h = parseMarkdown(['@@ MDE_{a == 3', '', '正文', '第二段'].join('\n'));
  return h.includes('@@ MDE_{a == 3') && h.includes('正文') && h.includes('第二段');
});

t('未闭合在文档中间、下文另有 } → 不丢正文', () => {
  const h = parseMarkdown(['@@ MDE_{a == 3', '', '@@ MDE_{b == 4}', '', '正文'].join('\n'));
  return h.includes('正文');
});

section('九、颜色语法 @@ color（v2.9）');

t('行内简写 r → #e53935', () =>
  parseInline('@@ color r{红}') === '<span class="mde-color" style="color:#e53935">红</span>');

t('行内简写 b → #1e88e5', () =>
  parseInline('@@ color b{蓝}').includes('color:#1e88e5'));

t('简写不分大小写（R）', () =>
  parseInline('@@ color R{红}').includes('color:#e53935'));

t('六位 HEX 原样输出', () =>
  parseInline('@@ color 99b3c1{灰}').includes('color:#99b3c1'));

t('三位 HEX 展开成六位', () =>
  parseInline('@@ color f00{红}').includes('color:#ff0000'));

t('八位 HEX 保留末两位透明度', () =>
  parseInline('@@ color 99b3c180{半}').includes('color:#99b3c180'));

t('色值非法 → 原文保留（fail-closed）', () =>
  parseInline('@@ color zz{内容}') === '@@ color zz{内容}');

t('行内未闭合 → 原文保留', () =>
  parseInline('@@ color r{没闭合') === '@@ color r{没闭合');

t('内容含 ^{2}：配对计数不错切、上标生效', () =>
  parseInline('@@ color r{价 x^{2}}') ===
  '<span class="mde-color" style="color:#e53935">价 x<sup>2</sup></span>');

t('内容含 \\}：字面花括号不提前闭合', () => {
  const h = parseInline('@@ color r{a\\}b}');
  return h.startsWith('<span') && h.includes('a}b') && h.endsWith('</span>');
});

t('行内代码里的 @@ color 不上色', () =>
  parseInline('`@@ color r{x}`') === '<code>@@ color r{x}</code>');

t('同段两个实例各自上色', () => {
  const h = parseInline('@@ color r{a} @@ color b{b}');
  return h.includes('color:#e53935') && h.includes('color:#1e88e5');
});

t('块级基本：div 包两段', () =>
  parseMarkdown('@@ begin color r\n第一段\n\n第二段\n@@ end color') ===
  '<div class="mde-color" style="color:#e53935"><p>第一段</p><p>第二段</p></div>');

t('块级花括号写法 {x}', () =>
  parseMarkdown('@@ begin color {99b3c1}\n灰\n@@ end color').includes('color:#99b3c1'));

t('块内行内覆盖：span 盖在 div 内', () => {
  const h = parseMarkdown('@@ begin color r\n甲@@ color b{乙}丙\n@@ end color');
  return h.includes('<div class="mde-color" style="color:#e53935">') &&
    h.includes('<span class="mde-color" style="color:#1e88e5">乙</span>');
});

t('块内可放标题与列表', () => {
  const h = parseMarkdown('@@ begin color b\n### 标题\n\n- 项\n@@ end color');
  return h.includes('<h3>标题</h3>') && h.includes('<li');
});

t('块级未闭合：标记与正文都保留、不吞', () => {
  const h = parseMarkdown('@@ begin color r\n没收尾\n\n后面正文');
  return h.includes('@@ begin color r') && h.includes('后面正文');
});

t('块级色值非法：标记行原文、结束行不露出', () => {
  const h = parseMarkdown('@@ begin color zz\n内容\n@@ end color');
  return h.includes('@@ begin color zz') && !h.includes('@@ end color') && h.includes('内容');
});

/* ============================================================
 * 十、元数据冲突扫描的围栏豁免（v3.0.1）
 *    front matter（文首 ---...---）被认出后，冲突扫描逐行找 @@ meta。
 *    修复前裸扫全文：``` 代码块里的 @@ meta 是展示用法的字面文本，
 *    却被当成真锚点误触冲突（手册在代码块里演示锚点写法即现实场景）。
 *    修法与 _scanBeginBlock v2.35.1 围栏豁免同一手法：开 N 收 N、
 *    未闭合吃到文末、扫描自 front matter 闭合行之后起。
 *    <<< 与 @@ begin/end 内层保持参与判定：两者走递归渲染，
 *    递归里 _fmRows=null，其中的 @@ meta 会真的再渲染一个元数据区。
 * ============================================================ */
section('十、元数据冲突扫描的围栏豁免（v3.0.1）');

const FM = '---\ntitle: 实操手册\n---\n\n';
const conflictOf = h => /mde-fm-conflict|元数据冲突/.test(h);
const fmZoneOf = h => /mde-fm(?!-conflict)/.test(h) && h.includes('title');

t('front matter 正常渲染（无 meta）', () => {
  const h = parseMarkdown(FM + '# 正文\n\n一段话。\n');
  return fmZoneOf(h) && !conflictOf(h);
});

t('正文真 @@ meta → 冲突条、front matter 不渲染', () => {
  const h = parseMarkdown(FM + '@@ meta\n\n# 正文\n');
  return conflictOf(h) && !fmZoneOf(h);
});

t('``` 代码块里的 @@ meta 示例 → 不冲突（v3.0.1 修复点）', () => {
  const h = parseMarkdown(FM + '# 用法\n\n```text\n@@ meta\n```\n\n正文。\n');
  return !conflictOf(h) && fmZoneOf(h);
});

t('未闭合 ``` 之后整篇按围栏内容 → 其中的 @@ meta 也不触发冲突', () => {
  const h = parseMarkdown(FM + '```text\n未闭合\n@@ meta\n后续全是代码内容\n');
  return !conflictOf(h) && fmZoneOf(h);
});

t('围栏配对开 N 收 N：内层个数不同的行不干扰收尾判定', () => {
  const h = parseMarkdown(FM + '````\n```text\n@@ meta\n```\n````\n\n正文。\n');
  return !conflictOf(h) && fmZoneOf(h);
});

t('front matter 块内的字面 @@ meta 行 → 不触发冲突（扫描自闭合行后起）', () => {
  const h = parseMarkdown('---\n@@ meta\ntitle: 手册\n---\n\n正文。\n');
  return fmZoneOf(h) && !conflictOf(h);
});

t('缩进代码块里的 @@ meta → 不冲突', () => {
  const h = parseMarkdown(FM + '# 用法\n\n    @@ meta\n\n正文。\n');
  return !conflictOf(h) && fmZoneOf(h);
});

t('<<< 包围块里的 @@ meta → 保持冲突判定（内层递归会渲染元数据区）', () => {
  const h = parseMarkdown(FM + '# 用法\n\n<<<\n@@ meta\n<<<\n\n正文。\n');
  return conflictOf(h);
});

/* ============================================================
 * 十一、front matter 列表聚合（v3.1.0）
 *    `key:` 空值后紧随的 `- item` 行聚合成一行（各项以中文逗号连接），
 *    对齐真实世界 front matter 的列表写法（tags/categories）。规矩：
 *    只认「键行值为空 + 紧随的 - 行」；键行已有值的，其后的 - 行按原文
 *    露出（零吞字不猜意图）；第一条不合 - 形态的行即停。
 * ============================================================ */
section('十一、front matter 列表聚合（v3.1.0）');

function fmRowsOf(h) {
  const out = {};
  for (const m of h.matchAll(/<span class="mde-fm-k">([^<]*)<\/span><span class="mde-fm-v">([^<]*)<\/span>/g)) out[m[1]] = m[2];
  return out;
}
function fmRawOf(h) {
  return [...h.matchAll(/mde-fm-raw"><span class="mde-fm-v">([^<]*)<\/span>/g)].map(m => m[1]);
}

t('空值键 + 紧随 - 行 → 聚合成中文逗号串', () => {
  const r = fmRowsOf(parseMarkdown('---\ntags:\n- 狗狗\n- 呛咳\n---\n\n正文'));
  return r.tags === '狗狗，呛咳';
});

t('项自带成对引号 → 同标量规矩剥离', () => {
  const r = fmRowsOf(parseMarkdown('---\ntags:\n- "宠物急救"\n---\n\n正文'));
  return r.tags === '宠物急救';
});

t('键行已有值 → 其后的 - 行按原文露出，不聚合', () => {
  const h = parseMarkdown('---\ntags: 已有值\n- 不是列表项\n---\n\n正文');
  const r = fmRowsOf(h);
  return r.tags === '已有值' && fmRawOf(h).includes('- 不是列表项');
});

t('第一条不合 - 形态的行即停：后续 - 行是新原文行', () => {
  const h = parseMarkdown('---\ntags:\n- 甲\nother: 值\n- 乙\n---\n\n正文');
  const r = fmRowsOf(h);
  return r.tags === '甲' && r.other === '值' && fmRawOf(h).includes('- 乙');
});

t('空值键后没有 - 行 → 保持空值', () => {
  const r = fmRowsOf(parseMarkdown('---\ncategories:\ndraft: false\n---\n\n正文'));
  return r.categories === '' && r.draft === 'false';
});

t('列表前的不合键值行仍是原文行（零吞字不变）', () => {
  const h = parseMarkdown('---\n自由文本行\ntags:\n- 狗狗\n---\n\n正文');
  const r = fmRowsOf(h);
  return r.tags === '狗狗' && fmRawOf(h).includes('自由文本行');
});

t('博客样例全链：标量 + 双列表一次到位（v3.1.0 目标场景）', () => {
  const src = ['---', 'title: "小狗呛着了怎么办？"', 'date: 2026-11-24',
    'categories:', '- 宠物护理', '- 宠物急救', 'tags:', '- 狗狗', '- 呛咳',
    'draft: false', '---', '', '# 正文'].join('\n');
  const h = parseMarkdown(src);
  const r = fmRowsOf(h);
  return r.title === '小狗呛着了怎么办？' && r.date === '2026-11-24' &&
    r.categories === '宠物护理，宠物急救' && r.tags === '狗狗，呛咳' &&
    r.draft === 'false' && !conflictOf(h) && h.includes('<h1');
});

t('列表聚合不改变冲突判定：front matter + 正文真 @@ meta 仍冲突', () => {
  const h = parseMarkdown('---\ntags:\n- 狗狗\n---\n\n@@ meta\n\n正文');
  return conflictOf(h);
});

/* ===== 表格合并单元格 {r1,c1:r2,c2}（v3.3.0） ===== */
section('表格合并单元格');

t('合并：rowspan（示例写法 合并16联{3,1:4,1}）', () => {
  const md = [
    '| 项目 | 试剂盒 | 反应液 |',
    '| -- | -- | -- |',
    '| 12联 | 12联试剂盒 | 26 |',
    '| 合并16联{3,1:4,1} | 百日咳试剂盒 | 38 |',
    '|  | 肠道、柯萨奇 | 37 |'
  ].join('\n');
  const h = parseMarkdown(md);
  return h.includes('<td rowspan="2">合并16联</td>')
    && h.indexOf('{3,1:4,1}') < 0
    && (h.match(/<td[\s>]/g) || []).length === 8;
});

t('合并：colspan，标记写在非左上空格（任意格可写）', () => {
  const md = [
    '| 项目 | 甲 | 乙 | 丙 |',
    '| --- | --- | --- | --- |',
    '| 合计 | {2,1:2,3} |  |  |'
  ].join('\n');
  const h = parseMarkdown(md);
  return h.includes('<td colspan="3">合计</td>') && h.indexOf('{2,1:2,3}') < 0;
});

t('合并：表头横向 colspan=2', () => {
  const md = ['| 表头{1,1:1,2} |  | 第三列 |', '| --- | --- | --- |', '| a | b | c |'].join('\n');
  const h = parseMarkdown(md);
  return h.includes('<th colspan="2">表头</th>') && (h.match(/<th[\s>]/g) || []).length === 2;
});

t('合并 fail-closed：越界 → 参数原样显示、无 span、D409', () => {
  const md = ['| H1 | H2 |', '| --- | --- |', '| x{9,9:10,10} | y |'].join('\n');
  const d = [];
  const h = parseMarkdown(md, 0, {diag: d});
  const hit = d.filter(x => x.code === 'D409');
  return h.includes('x{9,9:10,10}') && !/colspan|rowspan/.test(h)
    && hit.length === 1 && hit[0].msg.indexOf('超出') >= 0;
});

t('合并 fail-closed：非左上格有字 / 跨表头边界 → D409 且不合并', () => {
  const md = ['| A | B |', '| --- | --- |', '| x{1,1:2,1} | y |'].join('\n');
  const d = [];
  const h = parseMarkdown(md, 0, {diag: d});
  return !/colspan|rowspan/.test(h) && d.filter(x => x.code === 'D409').length === 1
    && d.filter(x => x.code === 'D409')[0].msg.indexOf('跨表头') >= 0;
});

t('合并：无指令表格输出逐字节不变（老表格零回归）', () => {
  const md = ['| 左 | 中 | 右 |', '| :-- | :--: | --: |', '| a | b | c |'].join('\n');
  const want = '<table><thead><tr><th style="text-align:left">左</th>'
    + '<th style="text-align:center">中</th><th style="text-align:right">右</th></tr></thead>'
    + '<tbody><tr><td style="text-align:left">a</td><td style="text-align:center">b</td>'
    + '<td style="text-align:right">c</td></tr></tbody></table>';
  return parseMarkdown(md) === want;
});

t('对齐 v3.4.0：垂直 -t- / -m- / -b- 与组合输出 vertical-align', () => {
  const md = ['| 列A | 列B | 列C | 列D |', '| :-t- | -m- | :-b-: | --- |', '| a | b | c | d |'].join('\n');
  const h = parseMarkdown(md);
  return /<th style="text-align:left;vertical-align:top">列A<\/th>/.test(h)
    && /<th style="vertical-align:middle">列B<\/th>/.test(h)
    && /<th style="text-align:center;vertical-align:bottom">列C<\/th>/.test(h)
    && /<th>列D<\/th>/.test(h)
    && /<td style="text-align:center;vertical-align:bottom">c<\/td>/.test(h);
});

t('对齐 v3.4.0：无冒号的 - / --- 仍成表（无对齐、无 style）', () => {
  const a = parseMarkdown(['| A | B |', '| - | --- |', '| 1 | 2 |'].join('\n'));
  const b = parseMarkdown(['| A | B |', '| -- | ---- |', '| 1 | 2 |'].join('\n'));
  return a === b && a.indexOf('style=') < 0 && /<table>/.test(a);
});

t('对齐 v3.4.0：旧写法 :--- / ---: / :---: / :- → D410 且不成表', () => {
  let ok = 0;
  for (const sep of ['| :--- | ---: | :---: |', '| :- | -: | :-: |', '| -t-- | -tm- | -- |']) {
    const d = [];
    const h = parseMarkdown(['| 甲 | 乙 | 丙 |', sep, '| 1 | 2 | 3 |'].join('\n'), 0, {diag: d});
    if (!/<table>/.test(h) && d.filter(x => x.code === 'D410').length === 1) ok++;
  }
  return ok === 3;
});

t('对齐 v3.4.0：同一行混合合法列（-t- 与 --- 并存）', () => {
  const d = [];
  const h = parseMarkdown(['| 甲 | 乙 |', '| -t- | --- |', '| 1 | 2 |'].join('\n'), 0, {diag: d});
  return /<th style="vertical-align:top">甲<\/th>/.test(h) && /<th>乙<\/th>/.test(h) && d.length === 0;
});

t('对齐 v3.4.0：合并单元格沿用锚点列垂直对齐', () => {
  const d = [];
  const h = parseMarkdown(['| 项目 | 值 |', '| -m- | --- |', '| 合计{2,1:3,1} | 9 |', '|  | 10 |'].join('\n'), 0, {diag: d});
  return /<td rowspan="2" style="vertical-align:middle">合计<\/td>/.test(h) && d.length === 0;
});

console.log('');
console.log('合计 ' + (pass + fail) + ' 条：PASS ' + pass + ' / FAIL ' + fail);
console.log(pass && !fail ? '✅ ALL CORE CHECKS PASS' : '❌ SOME CHECKS FAILED');

/* ============================================================
 * 历史缺陷留档（v2.6.11 已修，断言见「八」段）
 *
 * BUG-1 未闭合数据点死循环 —— 行首 @@ MDE…{ 且该行之后全文再无 } 时，
 *   段落兜底分支在守卫处 break、para 为空却不推进 i，回到同一行无限空转
 *   （浏览器 = 打开文件即卡死）。修法：兜底处 if(!para.length){para.push(lines[i]);i++;}
 * BUG-2 fail-closed 原文被上下标吃掉 —— return m 没进占位符，_ {…} 变 <sub>。
 *   修法：toks.push(escapeHtml(m)) 后再返回占位符。
 * BUG-3 :3 标签恒不出现 —— tbl.dim 是字符串 '3'，写成 ===3 恒 false。
 *   修法：String(tbl.dim)==='3'。
 * ============================================================ */

process.exit(fail ? 1 : 0);
