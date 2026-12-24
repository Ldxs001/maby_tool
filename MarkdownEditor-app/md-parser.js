/*! md-parser.js — MDEditor 自研 Markdown 方言解释器（独立抽取版）
 * 来源：MarkdownEditor-app/markdown-editor.html
 *       标记 PARSER_START … PARSER_END 之间（逐字抽取，行号以标记定位）
 * 抽取脚本：_extract_parser.py（重抽后必跑 _test_parser_sync.py 校验）
 * 许可：同项目根 LICENSE（见 MarkdownEditor-app/LICENSE）
 *
 * 用法：
 *   // 浏览器：<script src="md-parser.js"></script> 后
 *   MDParser.parseMarkdown("# 标题\n\n正文");
 *   // Node / CommonJS
 *   const { parseMarkdown } = require('./md-parser.js');
 *   parseMarkdown(src);
 *   // ESM
 *   import { parseMarkdown } from './md-parser.js';
 *
 * 相对原文件：仅外包 UMD 壳，core 段逐字复制未改动（v2.22.0 起 html core
 *   已含 parseMarkdown(src,_lv,opts,_base) 签名、opts.indents 兜底与语法
 *   诊断埋点；opts.diag 传数组即可收集 {line,code,msg,sev} 诊断）。
 * 其余解析逻辑逐字复制，未改动。改 html 解析器段后必须重新抽取本文件。
 */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else if (typeof define === 'function' && define.amd) define(factory);
  else { root.MDParser = factory(); }
}(typeof self !== 'undefined' ? self : this, function () {
  'use strict';
  /* ===== 以下自 markdown-editor.html PARSER_START … PARSER_END 原样抽取 ===== */

/*PARSER_START*/
/* v2.17.0 页区实例序号：给 @@ begin page{…} 出的 .page-region 发唯一 id，
   填充脚本靠它区分「同一个区的续页」与「另一个区」（两个相邻 {1} 区各自
   从 1 起）。只增不复位——同一次渲染内唯一即可，多处递归解析也不会撞号。 */
var _pgRegSeq=0;
/* v2.26.6 full 背景参数解析：{[tmb]:![](图) [o|c|f] [九宫]}。
   返回 {pos:'t'|'m'|'b', bg:null|{img,mode,pos}}；参数非法返回 null（fail-closed，
   标记行按原文露出）。':' 是新旧文法判别器：无 ':' 只认老单字符 t/m/b（逐字
   兼容 v2.13）。mode 短写 o=原始尺寸 c=撑满(cover) f=填充(100% 100%)，长名
   同义；九宫两字母 l/c/r × t/m/b（背景图在页上的位置，与内容位置 t/m/b 分属
   两个槽位，勿混）。图片走正文图片同一条 /img?path= 管线。 */
var FULL_BG_SIZE={o:'auto',c:'cover',f:'100% 100%'};
var FULL_BG_POS={lt:'left top',ct:'center top',rt:'right top',
  lc:'left center',cc:'center center',rc:'right center',
  lb:'left bottom',cb:'center bottom',rb:'right bottom'};
function _fullParseParam(raw){
  if(raw===null||raw===undefined){return {pos:'m',bg:null};}
  var s=String(raw);
  var ci=s.indexOf(':');
  if(ci<0){
    var t0=s.trim();
    if(!t0){return {pos:'m',bg:null};}
    if(!/^[tmb]$/.test(t0)){return null;}
    return {pos:t0,bg:null};
  }
  var lp=s.slice(0,ci).trim(),rp=s.slice(ci+1).trim();
  if(lp&&!/^[tmb]$/.test(lp)){return null;}
  /* v2.27.0 两种写法并存：
     ① 完整图片语法 m:![](C:/a/b.png) [o|c|f] [九宫]
     ② 裸路径       m:C:/a/b.png      [o|c|f] [九宫]
     裸路径必须先于参数剥离判定，且剥离后剩余段必须仍像路径（含 \ / .），
     否则 "c" 这种文件名会被误当成 cover 参数剥空。 */
  var m=rp.match(/^!\[[^\]]*\]\(([^()]*)\)(?:[ \t]+([^ \t]+))?(?:[ \t]+([^ \t]+))?[ \t]*$/);
  var imgPath=null,tokMode=null,tokPos=null;
  if(m&&m[1]){
    imgPath=m[1];tokMode=m[2]||null;tokPos=m[3]||null;
  }else{
    var toks=rp.split(/[ \t]+/);
    if(toks.length>1&&FULL_BG_POS[toks[toks.length-1]]){
      tokPos=toks.pop();
    }
    if(toks.length>1&&/^(o|origin|c|cover|f|fill)$/i.test(toks[toks.length-1])){
      var restPath=toks.slice(0,-1).join(' ');
      if(/[\\/.]/.test(restPath)){tokMode=toks.pop();}
    }
    imgPath=toks.join(' ').replace(/^["']|["']$/g,'');
    if(!imgPath){return null;}
  }
  var mode='c',pos='cc';
  if(tokMode){
    if(/^(o|origin)$/i.test(tokMode)){mode='o';}
    else if(/^(c|cover)$/i.test(tokMode)){mode='c';}
    else if(/^(f|fill)$/i.test(tokMode)){mode='f';}
    else{return null;}
  }
  if(tokPos){
    if(FULL_BG_POS[tokPos]){pos=tokPos;}
    else{return null;}
  }
  return {pos:(lp||'m'),bg:{img:imgPath,mode:mode,pos:pos}};
}
/* full 背景属性 + 内联样式：预览/HTML 导出走块衬（同一份内联样式随克隆走）；
   打印/分页由 Paged.js 后处理读 data-bg-* 贴到页盒（整页含边距），块内联背景
   在后处理里清 none 防双画。 */
function _fullBgHtml(bg){
  if(!bg){return '';}
  var url='/img?path='+encodeURIComponent(bg.img).replace(/'/g,'%27');
  return ' data-bg-img="'+url+'" data-bg-mode="'+bg.mode+'" data-bg-pos="'+bg.pos+'"'+
    ' style="background-image:url(\''+url+'\');background-size:'+FULL_BG_SIZE[bg.mode]+
    ';background-position:'+FULL_BG_POS[bg.pos]+';background-repeat:no-repeat;"';
}
/* ── v2.27.0 @@ table{表参:列宽方案} ──────────────────────────────
   新增的独立指令，与 @@ caption 同一个记账方式（只作用于紧随其后的那一个
   表格），但位置相反：table 行在前、caption 行在后，两者可只写其一。

     @@ table{50l:r(50|30|20)}          表宽 50% 左对齐；三列依次 50/30/20
     @@ table{50l:s(1x30,5x10)}         表宽 50% 左对齐；第 1 列 30%、第 5 列 10%，其余自适应
     @@ caption{c t s0.3} 表 1 标题
     | 表头 | … |
     |------|…|

   表参 = [1..100 的数字][l|c|r]，两段都可省；列宽方案二选一：
     r(...)  全列方案：按列序每列一项，项数必须 = 表格列数，合计必须 = 100
     s(...)  指定列方案：第 N 列占表宽 P%；未列出的列自适应；生效列合计 ≤ 85
   两条硬规矩：任何非法形态 fail-closed（整行按原文露出、表格按原样渲染，
   不猜不补）；r 与 s 同时出现、或出现其他形态，同样整体作废。
   为什么 s 的上限是 85：表宽可以小到 30%~50%，留白不足时自适应列会被压成
   一条缝。按版心 657.6px 折算，15% ≈ 98.6px ≈ 6 个中文字；表宽一半时
   仍有约 3 字，是"还用得了"的下限。1% 在窄表上只剩 3px，等于删列。 */
function _tabSpec(raw){
  if(raw===null||raw===undefined){return null;}
  var s=String(raw).trim();
  if(!s){return null;}
  var w=100,align='',plan=null;
  var ci=s.indexOf(':');
  var head=s,body=null;
  if(ci>=0){head=s.slice(0,ci).trim();body=s.slice(ci+1).trim();}
  /* 省略表参、直接写方案：{r(50|30|20)} */
  if(body===null&&/^[rs]\(/.test(head)){body=head;head='';}
  if(head){
    var hm=head.match(/^(\d{1,3})?([lcr])?$/);
    if(!hm||(!hm[1]&&!hm[2])){return null;}
    if(hm[1]){
      w=parseInt(hm[1],10);
      if(!(w>=1&&w<=100)){return null;}
    }
    if(hm[2]){align=hm[2];}
  }
  if(body!==null){
    var rm=body.match(/^r\(([^()]*)\)$/);
    var sm=body.match(/^s\(([^()]*)\)$/);
    if(rm&&sm){return null;}
    if(rm){
      var parts=rm[1].split('|'),cols=[];
      for(var i=0;i<parts.length;i++){
        var t=parts[i].trim();
        if(!/^\d+(\.\d+)?$/.test(t)){return null;}
        cols.push(parseFloat(t));
      }
      if(!cols.length){return null;}
      plan={mode:'r',cols:cols};
    }else if(sm){
      var segs=sm[1].split(','),map=[];
      for(var j=0;j<segs.length;j++){
        var t2=segs[j].trim();
        if(!t2){continue;}
        var mm=t2.match(/^(\d+)x(\d+(?:\.\d+)?)$/);
        if(!mm){return null;}
        var c=parseInt(mm[1],10),pv=parseFloat(mm[2]);
        if(c<1||!(pv>0&&pv<=100)){return null;}
        map.push({col:c,pct:pv});
      }
      if(!map.length){return null;}
      plan={mode:'s',map:map};
    }else{
      return null;
    }
  }
  return {w:w,align:align,plan:plan};
}
/* 把 spec 落成具体列宽。返回 null = 这一处作废（列数不符/合计不合规），
   调用方负责原文露出。越界的 s 列直接忽略，不计入合计。
   r 走 table-layout:fixed（全列都有宽度，fixed 才能逐像素兑现）；
   s 保持 auto——未列出的列要按内容自适应，fixed 会把它们等分掉。 */
function _tabCols(spec,ncol){
  if(!spec||!ncol){return null;}
  /* v2.28.0 「占多宽、靠哪边」与「表格自身排版」分家：
     box  = width + margin（这块表占的横向地盘）
     style = table-layout 等真正属于 <table> 的属性
     有题注时 box 挂到 .mde-tblwrap 上、<table> 填满包裹层——题注才会与表同宽
     同边。之前 box 写在 <table> 上、wrap 恒占版心，实测 50l 的题注中心偏 +164px、
     60r 偏 −132px；居中时两中心恰好重合，才一直没被发现。 */
  var out={fixed:false,widths:[],style:'',box:''};
  if(spec.w!==100){out.box+='width:'+spec.w+'%;';}
  if(spec.align==='l'){out.box+='margin-left:0;margin-right:auto;';}
  else if(spec.align==='r'){out.box+='margin-left:auto;margin-right:0;';}
  else if(spec.align==='c'){out.box+='margin-left:auto;margin-right:auto;';}
  if(!spec.plan){return out;}
  if(spec.plan.mode==='r'){
    if(spec.plan.cols.length!==ncol){return null;}
    var sum=0;
    for(var i=0;i<spec.plan.cols.length;i++){sum+=spec.plan.cols[i];}
    if(Math.abs(sum-100)>0.01){return null;}
    out.fixed=true;
    out.widths=spec.plan.cols.slice();
    out.style+='table-layout:fixed;';
    return out;
  }
  var map={},sum2=0;
  for(var j=0;j<spec.plan.map.length;j++){
    var it=spec.plan.map[j];
    if(it.col>ncol){continue;}
    map[it.col]=it.pct;
    sum2+=it.pct;
  }
  if(sum2>85.01){return null;}
  for(var k=1;k<=ncol;k++){out.widths.push(map[k]||0);}
  return out;
}
function escapeHtml(s){
  return s.replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
}
function escAttr(s){
  return s.replace(/&/g,'&amp;').replace(/"/g,'&quot;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
}
function sanitizeUrl(u){
  var t=u.trim();
  if(/^(javascript|vbscript):/i.test(t)) return '#';
  if(/^data:/.test(t) && !/^data:image\//i.test(t)) return '#';
  return t;
}
/* mdeParseBody（v2.6 六形式，规范见 docs/low runner 数据形式规范.md）：
   body → {ok, disp, dispSimple, ch, val, kvSingle, singleKey, singleVal}
   ch='kv'   val=object（多对；单对时 kvSingle 带字段）——并入桶 kv
   ch='vals' val=str / list / 嵌套list —— 入桶 vals
   ok=false → fail-closed（调用方按普通文本渲染，不产数据点 span）
   规则：
   - 含 (( )) → 行文抽取：句中 ((v)) 纯值 / ((k == v)) 键值（不可混用、
     须闭合非空）；显示 = 去掉 (( )) 标记的干净句子
   - 无 (( )) 含 == → 键值：按半角 , 分段——单段 = 单键值对（值内逗号
     是文本，向后兼容）；多段 = 键值向量（每段必须含 ==，否则 fail）
   - 无 (( )) 无 == → 纯值：含 , = 向量（list）；否则单值 str（现有行为）
   - 表格型 :N(rxc) 不走此函数（块级收集分支，body 多行） */
function mdeParseBody(body){
  var b=String(body);
  if(b.indexOf('((')>=0||b.indexOf('))')>=0){
    var items=[];
    var rx=/\(\(([^()]*?)\)\)/g,mm;
    var prose=b.replace(/\(\(([^()]*?)\)\)/g,'');
    while((mm=rx.exec(b))){
      if(!mm[1].trim()){return {ok:false};}
      items.push(mm[1]);
    }
    /* 成对括号提取后若正文残留 ( 或 ) 单边（未闭合标记）→ fail */
    if(prose.indexOf('((')>=0||prose.indexOf('))')>=0){return {ok:false};}
    if(!items.length){return {ok:false};}
    /* 直写与行文混用 → fail：行文形式的 (( )) 外是散文（用户例子全是
       全角，），散文出现半角 ,（直写向量分隔符）或 ==（直写键值符）
       即混写（'a, ((b))' / 'x == 1 ((b))'） */
    if(prose.indexOf(',')>=0||prose.indexOf('==')>=0){return {ok:false};}
    var hasKV=items.some(function(it){return it.indexOf('==')>=0;});
    var hasPure=items.some(function(it){return it.indexOf('==')<0;});
    if(hasKV&&hasPure){return {ok:false};}   /* ((v)) 与 ((k==v)) 混用 */
    var disp=b.replace(/\(\(([^()]*?)\)\)/g,'$1');
    if(hasKV){
      var o={};
      for(var i=0;i<items.length;i++){
        var eq=items[i].indexOf('==');
        if(eq<0){return {ok:false};}
        var k=items[i].slice(0,eq).trim(),v=items[i].slice(eq+2).trim();
        if(!k){return {ok:false};}
        o[k]=v;
      }
      var vs=[];for(var kk in o){vs.push(o[kk]);}
      return {ok:true,disp:disp,ch:'kv',val:o,dispSimple:vs.join('、')};
    }
    return {ok:true,disp:disp,ch:'vals',val:items.map(function(s){return s.trim();})};
  }
  if(b.indexOf('==')>=0){
    var parts=b.split(',');
    if(parts.length===1){
      var e1=b.indexOf('==');
      var k1=b.slice(0,e1).trim();
      if(!k1){return {ok:true,disp:b,ch:'vals',val:b};}
      return {ok:true,disp:b.slice(e1+2).trim(),ch:'kv',val:{},kvSingle:true,
        singleKey:k1,singleVal:b.slice(e1+2).trim()};
    }
    var o2={};
    for(var j=0;j<parts.length;j++){
      var e2=parts[j].indexOf('==');
      if(e2<0){return {ok:false};}
      var k2=parts[j].slice(0,e2).trim();
      if(!k2){return {ok:false};}
      o2[k2]=parts[j].slice(e2+2).trim();
    }
    var vs2=[];for(var kk2 in o2){vs2.push(o2[kk2]);}
    return {ok:true,disp:vs2.join('、'),ch:'kv',val:o2};
  }
  if(b.indexOf(',')>=0){
    return {ok:true,disp:b,ch:'vals',val:b.split(',').map(function(s){return s.trim();})};
  }
  return {ok:true,disp:b,ch:'vals',val:b};
}
/* mdeParseTable（v2.6 表格型 :N(rxc)，规范见 docs/low runner 数据形式规范.md）：
   dim='2'|'3'，coord='(2x2)' 或 '()'（空括号=全表），body=表格行文本。
   → {ok,dim,r,c,l,val}；val=二维 [[...]]（:2）/ 三层 [[[...]]]（:3）。
   规则：分隔行（|-|-| 类：仅 |:-与空白构成）是结构行——不计行号、
   不进输出（第 1 行=表头行、第 2 行=第一条数据行）；坐标 1-based，
   数据区 = 第 r 行第 c 列起取到表尾；空单元格=""；\|=字面竖线；
   :3 表格间空行分隔、张数=实际表数；:2 出现空行多表 → fail；
   非表格行/坐标越界/括号缺失 → fail（fail-closed 整块按普通文本） */
function mdeParseTable(dim,coord,body){
  if(!dim||!coord){return {ok:false};}
  var cm=coord.match(/^\(\s*(?:(\d+)\s*[xX×]\s*(\d+)\s*)?\)$/);
  if(!cm){return {ok:false};}
  var r0=cm[1]?parseInt(cm[1],10):1,c0=cm[2]?parseInt(cm[2],10):1;
  if(r0<1||c0<1){return {ok:false};}
  function _isSep(ln){
    return /^[|:\-\s]+$/.test(ln)&&/[-:]/.test(ln)&&ln.indexOf('|')>=0;
  }
  function _splitCells(ln){
    var s=ln.replace(/\\\|/g,'\x00P\x00');
    s=s.replace(/^\s*\|/,'').replace(/\|\s*$/,'');
    var cells=s.split('|').map(function(x){return x.replace(/\x00P\x00/g,'|').trim();});
    return cells;
  }
  /* 分表（空行切分） */
  var blocks=[],cur=[];
  var bl=String(body).split('\n');
  for(var i=0;i<=bl.length;i++){
    var ln=(i<bl.length)?bl[i]:'';
    if(ln.trim()===''||i===bl.length){
      if(cur.length){blocks.push(cur);cur=[];}
    }else{
      if(ln.indexOf('|')<0){return {ok:false};}   /* 非表格行 */
      cur.push(ln);
    }
  }
  if(!blocks.length){return {ok:false};}
  if(dim==='2'&&blocks.length>1){return {ok:false};}   /* 多表是 :3 专属 */
  var out=[],maxR=0,maxC=0;
  for(var bi=0;bi<blocks.length;bi++){
    var rows=[],nrows=0;
    for(var ri=0;ri<blocks[bi].length;ri++){
      var ln2=blocks[bi][ri];
      if(_isSep(ln2)){continue;}   /* 结构行：不计行号不进输出 */
      nrows++;
      rows.push(_splitCells(ln2));
    }
    if(!nrows){return {ok:false};}
    var width=0;
    for(var w=0;w<rows.length;w++){width=Math.max(width,rows[w].length);}
    if(r0>nrows||c0>width){return {ok:false};}   /* 坐标越界 */
    var crop=[];
    for(var rr=r0-1;rr<rows.length;rr++){
      var line=[];
      for(var cc=c0-1;cc<width;cc++){
        line.push((rows[rr][cc]!==undefined)?rows[rr][cc]:'');
      }
      crop.push(line);
    }
    out.push(crop);
    maxR=Math.max(maxR,crop.length);
    maxC=Math.max(maxC,crop[0]?crop[0].length:0);
  }
  /* :2 = 二维 [[行],[行]]（单表去包裹）；:3 = 三层 [[[行],[行]]]（表列表） */
  var val=(dim==='2')?out[0]:out;
  return {ok:true,dim:dim,r:maxR,c:maxC,l:out.length,val:val};
}
/* 显性表格数据点的屏幕呈现（v2.6.12）：body 里的表格原文直接交给块级
   渲染器，渲染成真正的表格——与行内形式「显性 = 看得见内容」同一口径，
   不再造 [数据表 R×C] 这类不可读标签。分表边界与 mdeParseTable 同口径
   （空行分块）；某块缺分隔行（只写数据行也合法）时补一行结构行，
   否则 markdown 不认它是表格、整块会退化成段落文字。补的只是 |---|
   结构行，可见字符一个不动 */
function _dpTableSrc(body){
  var lines=String(body).split('\n'),out=[],cur=[];
  function isSep(ln){return /^[|:\-\s]+$/.test(ln)&&/[-:]/.test(ln)&&ln.indexOf('|')>=0;}
  function flush(){
    if(!cur.length){return;}
    var k;
    if(cur.some(isSep)){
      for(k=0;k<cur.length;k++){out.push(cur[k]);}
    }else{
      var nc=splitRow(cur[0]).length||1;
      out.push(cur[0]);
      out.push('|'+new Array(nc+1).join(' --- |'));
      for(k=1;k<cur.length;k++){out.push(cur[k]);}
    }
    cur=[];
  }
  for(var i=0;i<lines.length;i++){
    if(lines[i].trim()===''){flush();out.push('');}
    else{cur.push(lines[i]);}
  }
  flush();
  return out.join('\n');
}
/* MDE 数据点 span（low runner）：data-dp 存 body 原文（URI 编码），
   data-dp-val 存结构化值 JSON（v2.6 三通道：kv/vals）；fail-closed 时
   调用方不产本 span（按普通文本渲染）。隐性 display:none 不占位 */
/* 外部引用值 → 「打开」按钮的判定（v2.8）：值须是不含换行的相对路径，
   形如 <名>.assets/文件 或 assets/文件。**允许空格**——文档名带空格
   （如「MDEditor 实操手册.assets/x.csv」）是常见情形，早先按 \s 一律
   排除，导致这类文档永远不出按钮。存在性与目录白名单由服务端判定 */
function _dpRefPath(val){
  var v=String(val==null?'':val).trim();
  if(!v||/[\r\n\t]/.test(v))return '';
  if(/^(https?:|data:|file:|\/|[A-Za-z]:)/.test(v))return '';
  if(!/(^|\/)([^\/]+\.assets|assets)\/[^\/]+$/.test(v))return '';
  return v;
}
/* v2.9 @@ color 色值解析（行内与块级共用，口径只此一处）：
   简写 11 个（r/g/b/y/o/p/c/m/k/w/a，不分大小写）→ 固定 hex；
   3 / 6 / 8 位十六进制（规定不带 #，误写 # 也容忍）；8 位末两位为透明度，
   按 CSS #RRGGBBAA 渲染（浏览器原生支持）。
   其余一律返回 ''——调用方 fail-closed 保留原文，不猜颜色。 */
var MDE_COLOR_ABBR={r:'#e53935',g:'#43a047',b:'#1e88e5',y:'#f9a825',
  o:'#fb8c00',p:'#8e24aa',c:'#00acc1',m:'#d81b60',k:'#000000',
  w:'#ffffff',a:'#757575'};
function _colorVal(s){
  s=String(s==null?'':s).trim().replace(/^#+/,'').toLowerCase();
  if(!s)return '';
  if(s.length===1)return MDE_COLOR_ABBR[s]||'';
  if(/^[0-9a-f]{3}$/.test(s))return '#'+s[0]+s[0]+s[1]+s[1]+s[2]+s[2];
  if(/^[0-9a-f]{6}$/.test(s)||/^[0-9a-f]{8}$/.test(s))return '#'+s;
  return '';
}

/* ---- v2.42.0 P2 引用块行末 {…} 参数 ----------------------------------
   文法与 _fontParseParam 同族：全角空格归一、引号只包样式名、裸 token 按
   **形状**分类、顺序不限、无占位符、三项全空 return null（fail-closed）。
   样式白名单必须先于颜色判——将来某个档名若恰好是合法 HEX，不能因为改个
   名字就静默改语义。两个颜色形状完全相同，只能靠出现顺序区分：先边框后底色。
   与图片后缀的分工不靠猜 token 含义，见 _imgOwnsTrailingBrace。 ---------- */
var _Q_STYLES='bar box round quote';
function _quoteParseParam(raw){
  var s=String(raw==null?'':raw).replace(/\u3000/g,' ').trim();
  if(!s)return null;
  var style='',cols=[],rest=s;
  var qi=s.match(/"([^"]+)"|\u201c([^\u201d]+)\u201d/);
  if(qi){
    var qv=(qi[1]!==undefined?qi[1]:qi[2]).trim();
    if(_Q_STYLES.split(' ').indexOf(qv)<0)return null;   /* 引号只许包样式名 */
    style=qv;
    rest=(s.slice(0,qi.index)+' '+s.slice(qi.index+qi[0].length)).trim();
  }
  var toks=rest?rest.split(/\s+/):[];
  for(var i=0;i<toks.length;i++){
    var t=toks[i];if(!t)continue;
    if(_Q_STYLES.split(' ').indexOf(t)>=0){
      if(style)return null;                                /* 两个样式 → 非法 */
      style=t;
    }else{
      var c=_colorVal(t);
      if(!c||cols.length>=2)return null;                  /* 第三个颜色无语义 */
      cols.push(c);
    }
  }
  if(!style&&!cols.length)return null;
  return {style:style,bd:cols[0]||'',bg:cols[1]||''};
}
/* 「这串花括号像是引用参数吗」——只用来决定要不要报 D217。
   别家方言的行末花括号（@@ color r{红}、x^{2}、@@ MDE_{k == v}）不是
   写错的引用参数，不该被诊断刷屏。判据按形状：含样式名，或全部 token
   都是合法颜色。不按「{ 前面那个字符」这种痕迹猜。 */
function _qLooksLikeParam(raw){
  var s=String(raw==null?'':raw).replace(/\u3000/g,' ').trim();
  if(!s)return false;
  var toks=s.split(/\s+/),anyColor=false;
  for(var i=0;i<toks.length;i++){
    var t=toks[i].replace(/^["\u201c]+|["\u201d]+$/g,'');
    if(_Q_STYLES.split(' ').indexOf(t)>=0)return true;
    if(_colorVal(t))anyColor=true;else return false;
  }
  return anyColor;
}
/* 找出行末那个 {...} 的左花括号下标；不配对 / 不以 } 收尾 → -1。
   从右往左配平：{c}{b a} 会返回第二个 {，正是引用参数的位置。 */
function _qTrailingBrace(line){
  var t=line.replace(/\s+$/,'');
  if(t.charAt(t.length-1)!=='}')return -1;
  var d=0;
  for(var i=t.length-1;i>=0;i--){
    var c=t.charAt(i);
    if(c==='}')d++;
    else if(c==='{'){d--;if(d===0)return i;}
  }
  return -1;
}
/* 结构判据（方案 §4.3②）：行末 { 是否已被图片后缀认领。
   问的是「最后一个图片匹配延伸到哪」，不是「{ 前是不是 )」——后者会把
   原文(he said){b a} 这种正文误判成不归引用。必须用共享的 RE_IMG；
   g 正则 lastIndex 有状态，每次扫描前重置。末尾是 > 不是 >=：
   {c}{b a} 边界相等，用 >= 会把引用参数判成图片的（实测踩过）。 */
function _imgOwnsTrailingBrace(line,bracePos){
  RE_IMG.lastIndex=0;
  var m,last=null;
  while((m=RE_IMG.exec(line))!==null){
    last=m;
    if(RE_IMG.lastIndex===m.index)RE_IMG.lastIndex++;
  }
  return !!(last&&last[0].indexOf('{')>=0
            &&(last.index+last[0].length)>bracePos);
}
/* ---- v2.33.0 @@ begin font{"字体名" 字号} 的参数解析 ----
   v2.41.0 加对齐，三种参数都在同一个花括号里，顺序不限：
     font{"Microsoft YaHei Light" 12pt}   引号包名（名里有空格时用这个）
     font{楷体 10.5}                      裸名，最后一个 token 是字号
     font{"Microsoft YaHei Light" r 10.5} 名 + 对齐 + 字号
     font{楷体 c 10.5}                    裸名 + 对齐 + 字号
     font{r}                              只给对齐 = 一个纯对齐块
   对齐字母 l/c/r/j（left/center/right/justify），大小写都收。
   **认对齐的条件很窄**：token 必须恰好是一个字母、且值在 lcrj 里，并且
   只能有一个。字体名一般是中文字或含空格的英文名，撞不上；真有名就叫 c
   的字体，用引号写（"c"）即不会进这条分支——引号名在剥对齐之前就摘走了。
   字号只认 pt（无单位即 pt），与排版面板同一把尺；px/em 一律判非法——
   面板不产出这两档，放进来只会让「预览与打印同尺寸」失去唯一口径。
   三项至少要有一项，否则视为非法（fail-closed，原样露出），与 page/full
   的参数纪律一致。返回 {ff, fs, al}，ff 是**字面名**（还没映射到 family），
   映射放在 mdeFontOpen 里做——那一步要查本机字体表，表可能还没加载。 */
var _FONT_AL={l:'left',c:'center',r:'right',j:'justify'};
function _fontParseParam(raw){
  var s=String(raw==null?'':raw).replace(/\u3000/g,' ').trim();
  if(!s)return null;
  var ff='',fs='',al='',rest=s;
  var qi=s.match(/"([^"]+)"|\u201c([^\u201d]+)\u201d/);
  if(qi){
    ff=(qi[1]!==undefined?qi[1]:qi[2]).trim();
    rest=(s.slice(0,qi.index)+' '+s.slice(qi.index+qi[0].length)).trim();
  }
  var toks=rest?rest.split(/\s+/):[];
  var keep=[];
  for(var i=0;i<toks.length;i++){
    var mt=/^(\d+(?:\.\d+)?)(pt)?$/i.exec(toks[i]);
    if(mt&&!fs){
      var n=parseFloat(mt[1]);
      if(!(n>=6&&n<=72))return null;      /* 与面板 min/max 同步 */
      fs=String(n);
    }else if(!al&&/^[lcrj]$/i.test(toks[i])){
      al=toks[i].toLowerCase();
    }else{
      keep.push(toks[i]);
    }
  }
  if(!ff)ff=keep.join(' ').trim();
  else if(keep.length)return null;        /* 有引号名又有多余裸词 → 非法 */
  if(!ff&&!fs&&!al)return null;
  return {ff:ff,fs:fs,al:al};
}
/* 字面名 → 本机真实面。先比显示名（full），再比 family——主人可能是照着
   下拉里的名字手写的，也可能是照着「微软雅黑」这类族名写的。
   查不到就原样当 family 用（不加字重），不拦——用户机器上没装那个字体时，
   浏览器本来就会回落，这与直接写 CSS 的行为一致。 */
function _fontLookup(nm){
  if(!nm)return null;
  var want=String(nm).trim().toLowerCase();
  var arr=window._sysFaces||[];
  for(var i=0;i<arr.length;i++){
    if(arr[i]&&typeof arr[i]==='object'&&String(arr[i].n||'').toLowerCase()===want)return arr[i];
  }
  for(var j=0;j<arr.length;j++){
    if(arr[j]&&typeof arr[j]==='object'&&String(arr[j].f||'').toLowerCase()===want)return arr[j];
  }
  return null;
}
/* 生成 .mde-font 容器。内联两套值：
     --mff/--mfs/--mff-w  → 预览与打印的 :is() 规则（!important，压过
                             ts-style 给 p/h1… 各自设的字体字号）
     font-family/…/font-size → docx 与导出 HTML 的解析入口
   两套必须同时写：docx 读不了 CSS 变量，而只写真实属性又压不过
   ts-style 的 !important（内联无 !important，特异性输给它）。 */
function mdeFontOpen(p){
  var face=p.ff?_fontLookup(p.ff):null;
  var fam=face?face.f:(p.ff||'');
  var w=face?(face.w||''):'';
  var it=face?(face.i?1:0):0;
  var at='',vars='',css='';
  if(p.ff){
    var q="'"+String(fam).replace(/'/g,"\\'")+"',sans-serif";
    vars+='--mff:'+q+';';
    css+='font-family:'+q+';';
    at+=' data-ff="1"';
    if(w){vars+='--mff-w:'+w+';';css+='font-weight:'+w+';';at+=' data-ffw="1"';}
    if(it){css+='font-style:italic;';at+=' data-ffi="1"';}
  }
  if(p.fs){
    vars+='--mfs:'+p.fs+'pt;';
    css+='font-size:'+p.fs+'pt;';
    at+=' data-fs="1"';
  }
  /* v2.41.0 对齐：容器上写 text-align（text-align 是继承属性，块内全生效），
     同时给 --mfa 让 :is() 规则用 !important 压过别处来的对齐声明。
     data-fa 只是标记，取值在 --mfa 里（一个容器只有一个对齐）。 */
  if(p.al){
    vars+='--mfa:'+_FONT_AL[p.al]+';';
    css+='text-align:'+_FONT_AL[p.al]+';';
    at+=' data-fa="1"';
  }
  return '<div class="mde-font"'+at+' style="'+vars+css+'">';
}
function mdeDpSpan(body,hidden,alias,parsed){
  var pr=parsed||mdeParseBody(body);
  var disp='';
  if(!hidden){
    disp=pr.ok?(pr.dispSimple!==undefined?pr.dispSimple:pr.disp):(body.indexOf('==')>=0?body.slice(body.indexOf('==')+2).trim():body);
  }
  var valAttr='';
  if(pr.ok){
    var v=pr.kvSingle?function(){var s={};s[pr.singleKey]=pr.singleVal;return s;}():pr.val;
    valAttr=' data-dp-val="'+escAttr(JSON.stringify({ch:pr.ch,val:v}))+'"';
  }
  /* 显性外部引用：挂「打开」按钮（隐性没有渲染位置，故不加） */
  var refBtn='';
  if(!hidden){
    var rp=_dpRefPath(disp);
    if(rp){
      refBtn='<button class="mde-ref-open" type="button" data-ref="'+escAttr(rp)+
        '" title="用系统关联程序打开这份副本">打开</button>';
    }
  }
  return '<span class="mde-dp'+(hidden?' mde-dp-hidden" style="display:none"':'"')+
    ' data-dp="'+encodeURIComponent(body)+'"'+
    ' data-dp-alias="'+escAttr(alias||'')+'"'+valAttr+'>'+escapeHtml(disp)+refBtn+'</span>';
}

/* 图题 / 表题参数组解析（v2.10.0）：一套 token 表同时服务两者。
   l/c/r = 水平对齐　t/b = 题注在图/表之上·之下　w/n = 按宽度裁剪·按宽度换行
   s<n> = 间距，单位是题注字号的 n 倍（字是 t 就落到下间距，b 落到上间距）。
   空格（或逗号）分隔、顺序自由；认不出的 token 忽略。
   参数组整体不闭合时正则不匹配 → 语法原文可见（fail-closed 在语法层）。 */
function _figCap(s){
  var o={al:'',side:'',mode:'',gap:''};
  if(!s)return o;
  var t=String(s).split(/[\s,]+/);
  for(var i=0;i<t.length;i++){
    var x=t[i];
    if(!x)continue;
    var ms=/^s([\d.]+)$/.exec(x);
    if(ms){o.gap=ms[1];continue;}
    if(x==='l'||x==='c'||x==='r'){o.al=x;continue;}
    if(x==='t'||x==='b'){o.side=x;continue;}
    if(x==='w'||x==='n'){o.mode=x;continue;}
  }
  return o;
}
function _alCss(a){return a==='c'?'center':(a==='r'?'right':'left');}
/* 独占段的「图片 + 题注」→ <figure>（<p> 不能合法包含 figure）。
   判据：去掉 figcaption 后段落里只剩一个带 data-fig 的 <img>。 */
function _asFigure(h){
  if(h.indexOf('data-fig="1"')<0)return null;
  var noCap=h.replace(/<figcaption[\s\S]*?<\/figcaption>/g,'');
  if(!/^\s*<img\b[^>]*>\s*$/.test(noCap))return null;
  var m=/data-fig-side="([tb])"/.exec(h);
  var g=/data-fig-gap="([\d.]*)"/.exec(h);
  var w=/data-fig-w="([^"]*)"/.exec(h);
  var md=/data-fig-mode="([wn]?)"/.exec(h);
  var pct=(w&&w[1]&&w[1]!=='auto')?w[1]:'';
  var gap=(g&&g[1])?g[1]:'0.3';
  var sty='--figw:'+(pct?pct+'%':'auto')+';--figgap:'+gap;
  /* v2.11.3 水平对齐上移到 figure：带题注时 {N} 宽度归 figure、img 拿
     width:100% 填满——img 自身 margin:auto 恒等于 0，前缀 l/c/r 对图失效
     （只剩题注还在响应）。对齐从 img 的 data-img-align 读出后落到 figure
     内联 margin（c=双边 auto、r=左 auto 右 0、l=默认不写），img 内联与
     data-img-align 原样保留（docx/打印导出仍按它取对齐）。CSS 侧
     .markdown-body figure.mde-fig{margin:.9em 0} 是 shorthand，内联长手
     属性只覆盖左/右，垂直间距不受影响；fill-col 的 margin:0 !important
     优先级更高，拼版场景照旧。 */
  var al=/data-img-align="(center|left|right)"/.exec(h);
  if(al){
    if(al[1]==='center')sty+=';margin-left:auto;margin-right:auto';
    else if(al[1]==='right')sty+=';margin-left:auto;margin-right:0';
  }
  return '<figure class="mde-fig" data-fig-side="'+(m?m[1]:'b')
    +'" data-fig-gap="'+gap
    +'" data-fig-w="'+(w?w[1]:'auto')
    +'" data-fig-mode="'+(md?md[1]:'')+'" style="'+sty+'">'+h+'</figure>';
}
/* v2.13.2 统一块级规则：「块级语法必须独占一行」（前面可以有缩进/列表内缩进，
   但整行除该语法外不得夹带别的文字）→ 按块渲染，而不是并进段落/列表项的
   行内文本流。反过来，想让它退化成行内文字，多打一个空行即可。
   这里给两个判据，列表延续行与主循环共用（两条路径必须同一口径，否则
   「图片在正文里块级、在列表里行内」这种割裂会重现）：
   _isBlockImgLine  整行只有一个图片语法（含可选 "题注" 与 {参数组}）
   _isHrLine        分隔线：去空格后 ≥3 个同一字符，且该字符限 - * _
                    （CommonMark 口径。历史实现不限制字符集，任何同字符
                     ≥3 的行都变横线——占位符 xxxx、省略号。。。都中招；
                     v2.13.2 收紧，附图/列表共用同一判据） */
function _isBlockImgLine(line){
  var s=String(line).replace(/^[ ]+/,'').replace(/[ ]+$/,'');
  if(s.charAt(0)!=='!')return false;
  return /^!\[[^\]]*\]\([^)]+?(?:\s+"[^"]*")?\)(?:\s*\{[^{}\n]*\})?$/.test(s);
}
function _isHrLine(line){
  var s=String(line).replace(/[ ]/g,'');
  if(s.length<3)return false;
  var c0=s.charAt(0);
  if(c0!=='-'&&c0!=='*'&&c0!=='_')return false;
  for(var z=0;z<s.length;z++){if(s.charAt(z)!==c0)return false;}
  return true;
}
/* v2.10.0 表格题注包裹：题注与表格装进同一个 div，先后由 t/b 定。
   这里按 side 直接拼 DOM 顺序（不用 flex —— 表格变成 flex item 会被
   压宽），docx 侧再按 data-tab-side 独立决定段落先后，两边一致。 */
function _wrapTabCap(tbl,c,box){
  var o=_figCap(c.tok);
  var side=o.side||'t';
  var gap=o.gap||'0.3';
  var capSty=o.al?(' style="text-align:'+_alCss(o.al)+' !important"'):'';
  var capEl='<div class="mde-tabcap" data-tab-cap="1"'+capSty+'>'
    +parseInline(c.txt)+'</div>';
  /* box = 宽度与对齐（原写在 <table> 上，v2.28.0 搬到包裹层）。题注因此与表
     同宽、同边——图片那边 figure/figcaption 天然就是这个关系。 */
  return '<div class="mde-tblwrap" data-tab-wrap="1" data-tab-side="'+side
    +'" data-tab-gap="'+gap+'" style="--tabgap:'+gap+';'+(box||'')+'">'
    +(side==='b'?tbl+capEl:capEl+tbl)+'</div>';
}
/* 围栏行判定：行首连续反引号 ≧3 才算围栏，返回其个数（否则 0）。
   个数参与配对——开 N 个，收尾行个数必须 ≧N。于是「外层 4 包内层 3」成立
   （内层那行 3 个 < 4，不构成收尾，按内容原样保留），想嵌多深就多写几个。 */
function _fenceLen(line){
  var m=/^(`{3,})/.exec(line);
  return m?m[1].length:0;
}
/* v2.25.0 反引号「整串读 + 按长度配对」，取代原来的「看见下一个反引号就抓」。
   连续反引号串先整串读出来记长度 N，再决定身份：
     N=1  行内代码定界，找下一个 N=1 收尾
     N=2  自闭合（一个开、一个闭，内容为空），不需要搭档
     N≧3  定界，找下一个「长度恰好等于 N」的串收尾；找不到则整串按字面文字
   整串读是关键：``` 不会再被拆成 `` + `，于是行中间的 ``` 只是三个普通字符，
   既进不了代码块身份、也抢不走后面 $…$ 的开引号。
   返回已配对区间 [{a,an,b}]：a=开串起点、an=长度、b=收串起点（自闭合时 b=-1），
   按 a 升序且互不重叠。未配对的串不出现在结果里，调用方按原样保留即可。 */
function _tickScan(text){
  var re=/`+/g,m,toks=[];
  while((m=re.exec(text)))toks.push({i:m.index,n:m[0].length});
  var used={},pairs=[],k,q,j,n;
  for(k=0;k<toks.length;k++){
    if(used[k])continue;
    n=toks[k].n;
    if(n===2){used[k]=1;pairs.push({a:toks[k].i,an:2,b:-1});continue;}
    j=-1;
    for(q=k+1;q<toks.length;q++){if(toks[q].n===n){j=q;break;}}
    if(j<0)continue;            /* 配不上 → 整串字面，且不消耗后面的串 */
    used[j]=1;
    pairs.push({a:toks[k].i,an:n,b:toks[j].i});
    k=j;
  }
  return pairs;
}
/* v2.42.0 P2：图片后缀正则提为共享常量。块层判「行末 {…} 归谁」与内联层
   真正做替换，必须是同一个正则对象——各抄一份就是新的分叉点：只要两边差
   一个字符，就会出现「预览归图、导出归引用」。g 标志带 lastIndex 状态，
   _imgOwnsTrailingBrace 每次扫描前必须重置为 0。 */
var RE_IMG=/!\[([^\]]*)\]\(([^)]+?)(?:\s+"([^"]*)")?\)(?:\s*\{([1-9]\d{0,2})?([clr])?(?::([^{}\n]*))?\})?/g;
function parseInline(text,noMde){
  var codes=[];
  /* 反斜杠转义的反引号（\`）不参与配对：先换私用区字符，配对完还原成字面反引号。
     否则 `- 时间 · 键：\`旧\` → \`新`` 这种写法里的 \` 会被当成定界符，
     整串配对从第一个 \` 起就错位（实测：@@C 占位漏出、后半段掉出代码）。
     必须放在 _tickScan 之前——后面统一的 \X 转义在配对之后才跑，来不及。 */
  var _escTick=text.indexOf('\\`')>=0;
  if(_escTick)text=text.replace(/\\`/g,'\uE005');
  var _tks=_tickScan(text);
  if(_tks.length){
    var _tb='',_tl=0,_ti,_tp;
    for(_ti=0;_ti<_tks.length;_ti++){
      _tp=_tks[_ti];
      _tb+=text.slice(_tl,_tp.a)+'@@C'
        +(codes.push(_tp.b<0?'':text.slice(_tp.a+_tp.an,_tp.b))-1)+'@@';
      _tl=_tp.b<0?(_tp.a+_tp.an):(_tp.b+_tp.an);
    }
    text=_tb+text.slice(_tl);
  }
  if(_escTick){
    text=text.replace(/\uE005/g,'`');
    for(var _ci=0;_ci<codes.length;_ci++)codes[_ci]=codes[_ci].replace(/\uE005/g,'`');
  }
  /* 反斜杠转义（CommonMark 口径）：\X（X 为 ASCII 标点）→ 占位符，行内语法全部
     处理完再还原为字面 X。文档里展示 \!\[示例\](路径) 这类语法原文必须走这里，
     否则 \! 原样漏出、且 \[..\](..) 仍会被链接正则吃成真 <a>。
     在代码段提取之后做：代码段内反斜杠保持字面，双保险不冲突。 */
  var escs=[];
  text=text.replace(/\\([!"#$%&'()*+,\-./:;<=>?@[\\\]^_`{|}~])/g,function(m,c){escs.push(c);return '\x00E'+(escs.length-1)+'\x00';});
  /* MDE 数据点/执行点（low runner，v2.4→v2.6）：必须在 escapeHtml 之前——
     body 需存原文（含 <>& 已转义就还原不回来了）。
     @@ MDE_{a == 3}        显性公共池（显示 == 后的值，无 == 显示原文）
     @@ MDE__{...}          隐性公共池（不渲染，只为执行点提供数据）
     @@ MDE_甲{a == 3}      显性别名池（v2.4.5：只喂 is 甲 的执行点）
     @@ MDE__甲{...}        隐性别名池
     v2.6 六形式：{文本}/{k==v}/{a,b,c}/{k==v,k==v}/行文((...))抽取——
     解析失败（混用/未闭合/键值段无==）fail-closed：原文保留不产 span。
     @@ MDE import dark [is zzz] [{global p}] / from X import fn [is xxx] [{global p}]
     执行点；{global p} = 全局标记（'''p 实例全文收集进 marks，run 返回
     等长列表逐个替换）；执行点自身渲染不可见。
     行内体不含 {} 与换行；跨行数据点/表格型由块级收集处理（见 parseMarkdown） */
  var toks=[];
  /* noMde：执行点结果上下文专用开关（v2.7）。结果文本里的 @@ MDE… 与 '''
     只当普通文字——否则 run 返回的一段文件内容会在预览区反向生成数据点、
     被 _collectBuckets 收进池子，等于"一个 run 的输出能改另一个 run 的输入"。
     正文渲染不传此参数，行为零变化。 */
  if(!noMde){
  text=text.replace(/@@ MDE(_{1,2})([\w\u4e00-\u9fff.-]*)\{([^\n{}]*)\}/g,function(m,u,alias,body){
    var pr=mdeParseBody(body);
    /* fail-closed：原文保留，但必须先进占位符——否则 body 里的 _{…}
       会被下面 v2.6.10 的下标正则吃成 <sub>（@@ MDE_{a, ((b))} → @@ MDE<sub>…</sub>），
       ** / ~~ 同理。占位后原文不受任何后续行内规则影响 */
    if(!pr.ok){toks.push(escapeHtml(m));return '\x00T'+(toks.length-1)+'\x00';}
    toks.push(mdeDpSpan(body,u==='__',alias,pr));
    return '\x00T'+(toks.length-1)+'\x00';
  });
  text=text.replace(/@@ MDE\s+(?:from\s+([\w\u4e00-\u9fff.-]+?)\s+import\s+([\w\u4e00-\u9fff-]+)|import\s+([\w\u4e00-\u9fff.-]+))(?:\s+is\s+([\w\u4e00-\u9fff.-]+))?(?:\s*\{global\s+([\w\u4e00-\u9fff]+)\})?/g,function(m,f,fn,imp,alias,gmark){
    /* global 执行点不可见性走 CSS 类（.mde-run-global{display:none}、
       [data-done=err]/[data-pending] 时可见）——不写内联 style：内联
       display:none 优先级高于一切 CSS，失败态红字会被永久藏住 */
    toks.push('<span class="mde-run'+(gmark?' mde-run-global':'"')+'" data-run-mod="'+escAttr(f||imp)+'" data-run-fn="'+escAttr(fn||'run')+'" data-run-alias="'+escAttr(alias||'')+'"'+(gmark?' data-run-global="'+escAttr(gmark)+'"':'')+' data-run-orig="'+encodeURIComponent(m)+'">'+(gmark?'':'…')+'</span>');
    return '\x00T'+(toks.length-1)+'\x00';
  });
  /* '''标记（v2.6 全局执行）：'''名称 实例 → mde-mark span（runPass
     按 global 声明收集/替换；未声明未替换的保持原文）。行内代码已被
     @@C 占位保护、代码块走块级分支，不经过这里 */
  text=text.replace(/'''([\w\u4e00-\u9fff-]+)/g,function(m,name){
    toks.push('<span class="mde-mark" data-mark="'+escAttr(name)+'">'+escapeHtml(m)+'</span>');
    return '\x00T'+(toks.length-1)+'\x00';
  });
  }
  text=escapeHtml(text);
  /* v2.9 @@ color x{内容}：行内文字着色，色值口径见 _colorVal。
     位置在 escapeHtml 之后：内容此时已转义，插入的 <span> 不会被二次转义，
     且后面的上下标/加粗/斜体/链接规则仍会作用于内容（@@ color r{价 x^{2}}
     出来的是真上标）。
     花括号用配对计数而非 [^}]*：内容可含 ^{2} / _{1} 这类内嵌花括号，
     深度归零处才是闭合点，否则会在第一个 } 处错切。
     到行尾仍未闭合 → 原文保留；内容不跨行；不支持自嵌套（内层按字面露出）。
     noMde 时整条不生效——run 结果文本不该反向生成语法（与 @@ MDE / ''' 同口径）。 */
  if(!noMde){
  /* 用 exec 游标而非 String.replace：replace 的匹配区间只能到 { 为止，
     内容与闭合 } 落在区间外，返回值里再带内容就会重复一遍。这里手动
     拼接——已定界的一段拼进 _cOut，未定的部分原样留在 text 尾部。 */
  var _cRe=/@@\s*color\s+([\w#]{1,8})\s*\{/g,_cPos=0,_cOut='',_cM;
  while((_cM=_cRe.exec(text))!==null){
    var _cSt=_cM.index+_cM[0].length,_cD=1,_cQ=_cSt;
    while(_cQ<text.length){
      var _cCh=text.charAt(_cQ);
      if(_cCh==='\n')break;
      if(_cCh==='{')_cD++;
      else if(_cCh==='}'){_cD--;if(_cD===0)break;}
      _cQ++;
    }
    /* 未闭合（到行尾/文末没归零）或色值非法 → 不做替换，游标继续往后找 */
    var _cCol=(_cQ<text.length&&text.charAt(_cQ)==='}')?_colorVal(_cM[1]):'';
    if(!_cCol)continue;
    _cOut+=text.slice(_cPos,_cM.index)+
      '<span class="mde-color" style="color:'+_cCol+'">'+text.slice(_cSt,_cQ)+'</span>';
    _cPos=_cQ+1;
    _cRe.lastIndex=_cPos;
  }
  if(_cPos>0)text=_cOut+text.slice(_cPos);
  }
  /* v2.41.0 下划线·重复形态：++{y x n}++ → y 重复 n 次并整体加下划线。
     y 受控集只有两种：0=空字符（U+00A0，一个正文字宽的空白）、□=方框（U+25A1）。
     n 限 1–200（防一次展开上万节点卡死预览）；单元不在集合内、次数越界、
     正则不匹配 → 整段原文保留（fail-closed，与 @@ color 未闭合同口径）。
     位置必须在 ^{}/_{} 上下标规则之前：整段进 toks 占位，展开结果不受
     任何后续行内规则影响；A 形态是纯字面展开，不参与强调/链接。 */
  text=text.replace(/\+\+\{(.)\s*[x×*]\s*(\d+)\}\+\+/g,function(m,u,n){
    n=parseInt(n,10);
    if((u==='0'||u==='□')&&n>=1&&n<=200){
      var rep=(u==='0')?'\u00A0':'□',out='';
      for(var qi=0;qi<n;qi++)out+=rep;
      toks.push('<u class="uline">'+out+'</u>');
    }else{
      /* fail-closed 也要占位：原文若留在 text 里，后面 B 普通形态的
         ++..++ 正则会把它捡走（++{a x 3}++ → <u>{a x 3}</u>），等于
         非法写法被静默放行。占位后任何规则都碰不到它。 */
      toks.push(m);
    }
    return '\x00T'+(toks.length-1)+'\x00';
  });
  /* v2.6.10：LaTeX 风格上下标，正文直接写、不加 $：
     ^{任意内容} → <sup>、_{任意内容} → <sub>（^{[1]}、^{1}、^{世界之光} 均可）。
     放在 escapeHtml 之后：花括号里的内容此时已转义，带不进 HTML；再经 toks
     占位，后续强调/斜体/链接规则不会碰到里面的字符（否则 _{a} 与 _{b} 之间
     会被 _.._ 斜体规则吃掉）。只认紧跟 { 的写法，缺右花括号、a^b 一律原样；
     要显示字面 ^{1} 写 \^{1}（反斜杠转义在上面已兜住）。 */
  text=text.replace(/\^\{([^{}\n]+)\}/g,function(m,c){
    toks.push('<sup>'+c+'</sup>');
    return '\x00T'+(toks.length-1)+'\x00';
  });
  text=text.replace(/_\{([^{}\n]+)\}/g,function(m,c){
    toks.push('<sub>'+c+'</sub>');
    return '\x00T'+(toks.length-1)+'\x00';
  });
  /* 生成的标签先进占位符：后续强调/加粗等行内语法绝不能触碰属性值
     （否则下划线文件名 20261015_181923_3419.png 会被 _.._ 改写成 <em>，图片必 404）。
     链接只占位开标签，链接文字仍参与行内格式化。 */

  /* 图片宽度+对齐参数：![alt](src){30} / {30c} / {c} → 版面宽度 30% 等比缩放
     + 可选对齐 c=居中 l=左 r=右（单图覆盖排版面板全局图片档）。
     [1-9]\d{0,2} 捕获，>100 钳到 100；对齐后缀独立可选（仅 {c} 也合法）；
     非法整体不进参数组（后缀原样留在正文可见，fail-closed）。
     参数组在 `)` 之外，保存时的路径改写只动括号内路径，天然不触碰后缀。 */
  text=text.replace(RE_IMG,function(m,alt,src,title,wpct,algn,captoks){
    /* 对齐内联进 img 自身 style（display:block + margin auto）而非
       p 的 text-align——ts-style 面板档 !important 按源序后置会盖掉
       主 CSS 的 p:has() 选择器规则；img 自身 margin 与 p text-align
       优先级链独立，语法级天然覆盖全局档 */
    var decls=[];
    /* v2.10.0 有题注（"title" 非空）时宽度归 <figure>，img 填满它——
       否则 figure 宽 N% 里 img 再宽 N%，图只剩 N%×N%。无题注维持原
       语义：{N} 直接落在 img 上 */
    var hasCap=!!title;
    var fc=hasCap?_figCap(captoks):null;
    if(wpct)decls.push(hasCap?'width:100%':'width:'+Math.min(parseInt(wpct,10),100)+'%');
    /* !important：面板全局档规则带 !important（同级按源序），内联不带
       important 会被盖（CSS 规范：作者 important > 内联普通）。
       三值全写覆盖而非叠加——全局档 center 会写 margin-left/right auto，
       语法级只写一侧会被合成为"两边 auto"=居中 */
    if(algn==='c')decls.push('display:block !important;margin-left:auto !important;margin-right:auto !important');
    else if(algn==='r')decls.push('display:block !important;margin-left:auto !important;margin-right:0 !important');
    else if(algn==='l')decls.push('display:block !important;margin-right:auto !important;margin-left:0 !important');
    var st=decls.length?(' style="'+decls.join(';')+'"'):'';
    var a=algn?(' data-img-align="'+(algn==='c'?'center':algn==='l'?'left':'right')+'"'):'';
    /* 题注参数桥接成 data-fig-*（class 会在导出内联样式流程被剥掉，
       figure 容器由块级层按这些属性重建）；题注文字取 "title" */
    var figA=hasCap?(' data-fig="1"'
      +' data-fig-side="'+(fc.side||'b')
      +'" data-fig-gap="'+(fc.gap||'0.3')
      +'" data-fig-mode="'+(fc.mode||'')
      +'" data-fig-w="'+(wpct?Math.min(parseInt(wpct,10),100):'auto')+'"'):'';
    var inner='<img src="'+escAttr(src)+'" alt="'+escAttr(alt)+'"'
      +(title?' title="'+escAttr(title)+'"':'')+st+a+figA+'>';
    if(hasCap){
      /* 题注在框内的对齐：单独给了 l/c/r 就用，否则跟随图的水平位置
         （图居中→题注居中，与出版惯例一致） */
      var cal=fc.al||algn;
      inner+='<figcaption class="mde-figcap"'
        +(cal?' style="text-align:'+_alCss(cal)+' !important"':'')+'>'
        +escapeHtml(title)+'</figcaption>';
    }
    toks.push(inner);
    return '\x00T'+(toks.length-1)+'\x00';
  });
  text=text.replace(/\[([^\]]+)\]\(([^)]+?)(?:\s+"([^"]*)")?\)/g,function(m,txt,href,title){
    toks.push('<a href="'+escAttr(sanitizeUrl(href))+'"'+(title?' title="'+escAttr(title)+'"':'')+' target="_blank" rel="noopener">');
    return '\x00T'+(toks.length-1)+'\x00'+txt+'</a>';
  });
  text=text.replace(/\*\*([^*]+)\*\*/g,'<strong>$1</strong>').replace(/__([^_]+)__/g,'<strong>$1</strong>');
  text=text.replace(/\*([^*]+)\*/g,'<em>$1</em>').replace(/_([^_]+)_/g,'<em>$1</em>');
  text=text.replace(/~~([^~]+)~~/g,'<del>$1</del>');
  /* v2.41.0 下划线·普通形态：++文字++ → <u class="uline">。必须放在强调规则
     之后：内容里的 **x** / ~~x~~ / *x* 先完成转换，下划线包住成品
     （++**粗**++ 出来的是带下划线的粗体）。A 重复形态的产物已进占位符，
     不会被这里碰到。内容不含 + 且不跨行；+++x+++ 从第 2 个 + 起匹配
     （+<u>x</u>+），fail-open 无害，不特判。 */
  text=text.replace(/\+\+([^+\n]+)\+\+/g,'<u class="uline">$1</u>');
  text=text.replace(/@@C([0-9]+)@@/g,function(m,i){return '<code>'+escapeHtml(codes[+i])+'</code>';});
  text=text.replace(/\x00T(\d+)\x00/g,function(m,i){return toks[+i];});
  /* 转义还原放最后：逐字符 escapeHtml（如 \< → &lt;），只作用于还原出的单个字符，
     不触碰 toks 已注入的标签。 */
  text=text.replace(/\x00E([0-9]+)\x00/g,function(m,i){return escapeHtml(escs[+i]);});
  return text;
}
 function parseList(lines,start,indent,seq){
  /* seq：本编号区域内已出现的有序项数（跨列表接力，由外层块循环维护）。
     显示编号完全由渲染器决定——区域内第 N 个有序项显示 N，输入的
     数字仅是语法标记不参与显示；无序项不占编号。
     v2.13 断续规则：编号区域只被空行打断——无空行一律延续，不管什么
     内容：普通文本行并入当前项（<br> 连接，与段落渲染同法）；标题/
     围栏/表格/引用/<<<//@@ 块等硬块物理打断列表但不清编号（外层只在
     空行分支清零，编号跨块延续）。嵌套子列表是独立编号区域（seq 从
     0 起）。 */
  var items=[];
  var i=start;
  var cur=null;
  var listOrdered=null;
  while(i<lines.length){
    var line=lines[i];
    if(/^[ ]*$/.test(line)){break;}
    var m=line.match(/^([ ]*)([-+]|[0-9]+\.)([ ]+)(.*)$/);
    if(!m){
      /* v2.13 延续行：非标记非空行并入当前项；硬块起步行除外（物理
         打断，编号区域由外层延续）；无当前项不吞。
         v2.13.2 整行块级：图片独占一行 / 分隔线 → 不再并进 <br> 文本流，
         作为块直接挂在当前项内（图片走 _asFigure 重建 figure，{N c/l/r}
         与题注参数在列表内同样生效——此前缩进/列表内一律退化成行内图，
         宽度位丢失，这是「图片紧贴列表时 {} 失效」的根因）。 */
      if(cur===null){break;}
      /* 硬块白名单先判：<<< 去空格后是三个同字符，会被 _isHrLine 当分隔线，
         顺序颠倒就会把包围块吞成 li 内的两条横线（实测过） */
      if(_fenceLen(line)||/^(#{1,6})[ ]+/.test(line)||/^[ ]*>/.test(line)||
         /^[ ]{0,3}<<</.test(line)||/^[ ]{0,3}@@\s*(begin|end|blank|caption|meta)\b/.test(line)||
         /^@@ MDE(_{1,2})?[\w\u4e00-\u9fff.-]*(:[23])?(\([^()]*\))?\{/.test(line)||
         (line.indexOf('|')>=0&&i+1<lines.length&&_tabSepOk(lines[i+1]))){
        break;
      }
      if(_isBlockImgLine(line)){cur.parts.push({b:'fig',v:line});i++;continue;}
      if(_isHrLine(line)){cur.parts.push({b:'hr',v:line});i++;continue;}
      cur.parts.push({b:'t',v:line});
      i++;
      continue;
    }
    var li=m[1].length;
    if(li<indent){break;}
    if(li>indent){
      if(cur!==null){
        var r=parseList(lines,i,li,0);
        cur.children+=r[0];
        i=r[1];
        continue;
      } else {break;}
    }
    var ordered=/[0-9]+\./.test(m[2]);
    /* 标记语义（本工具方言）：无序 + = 实心点（disc）、- = 空心圈（circle），样式跟标记符走、
       与缩进无关（缩进只管层级归并）；星号不作列表标记（专注行内斜体与加粗强调）。 */
    if(listOrdered===null){
      listOrdered=ordered;
    } else if(ordered!==listOrdered){
      break;
    }
    cur={raw:m[4],ordered:ordered,mark:m[2],children:'',parts:[]};
    items.push(cur);
    i++;
  }
  if(items.length===0){return ['',i,seq];}
  var html='';
  if(listOrdered){
    seq+=items.length;
    /* 接力编号：本列表首项 = 区域内第 seq-items.length+1 个有序项 */
    var first=seq-items.length+1;
    html='<ol'+(first>1?(' start="'+first+'"'):'')+'>';
  } else {
    html='<ul>';
  }
  for(var k=0;k<items.length;k++){
    var it=items[k];
    /* v2.13.2 项内续接：parts 按源序混排「文本续行 / 整行图片 / 分隔线」。
       文本行之间用 <br> 连接（单回车=换行）；块级元素前不加 <br>（块自带
       间距，多一个 <br> 就是凭空多一行）；块之后的文本同样不加。 */
    var tail='',prevBlk=false;
    for(var pz=0;pz<it.parts.length;pz++){
      var pt=it.parts[pz];
      if(pt.b==='fig'){
        var _fh=_asFigure(parseInline(pt.v));
        tail+=(_fh||('<p>'+parseInline(pt.v)+'</p>'));
        prevBlk=true;
      }else if(pt.b==='hr'){
        tail+='<hr>';prevBlk=true;
      }else{
        tail+=(prevBlk?'':'<br>')+parseInline(pt.v);
        prevBlk=false;
      }
    }
    var contHtml=tail;
    var tm=it.raw.match(/^\[([ xX])\][ ]+(.*)$/);
    if(tm){
      var checked=tm[1].toLowerCase()==='x';
      html+='<li class="task"><input type="checkbox" disabled'+(checked?' checked':'')+'> '+parseInline(tm[2])+contHtml+it.children+'</li>';
    } else {
      /* 仅无序项带 marker 样式类（+ 实心 / - 空心）；有序项无 class */
      var icls=it.ordered?'':(it.mark==='-'?' class="u-hollow"':' class="u-solid"');
      html+='<li'+icls+'>'+parseInline(it.raw)+contHtml+it.children+'</li>';
    }
  }
  html+=listOrdered?'</ol>':'</ul>';
  return [html,i,seq];
}
function splitRow(r){
  /* GFM：表格单元格内 \| 恒为字面竖线（行内代码内也不例外），先占位再切分后还原 */
  var PH='\x01';
  r=r.replace(/\\\|/g,PH);
  var arr=r.split('|').map(function(s){return s.trim().replace(new RegExp(PH,'g'),'|');});
  if(arr.length>0 && arr[0]===''){arr.shift();}
  if(arr.length>0 && arr[arr.length-1]===''){arr.pop();}
  return arr;
}
/* v3.4.0 表格分隔行判定（规范见 docs/MDEditor 实操手册.md「表格 · 列对齐」）：
     null          不是分隔行形状（普通行，不进表也不告警）
     {ok:false}    形似分隔行但单元违规 → 调用方落 D410、整表按原文显示
     {ok:true,aligns:[{h,v},...]}  合法；h: ''|left|center|right，v: ''|top|middle|bottom
   单元规则：无冒号无字母 = 任意 >=1 个 '-'（兼容存量与 GFM 粘贴，无对齐）；
   有冒号或字母 = 必须恰好两横，字母只能是单个 t/m/b 夹在两横之间，冒号只能首尾。
   带对齐写法只剩：:-- --: :--: -t- -m- -b- 以及两者的组合（如 :-m-:）。 */
function _tabSepCheck(line){
  if(typeof line!=='string' || line.indexOf('|')<0 || line.indexOf('-')<0){return null;}
  if(!/^[ ]*\|?[ \|:\-tmb]+\|?[ ]*$/.test(line)){return null;}
  var cells=splitRow(line),k,c,m,al=[];
  if(!cells.length){return null;}
  /* 每格都得含 '-'：挡住"普通数据行里正好出现 t/m/b 单字母"被误判成分隔行 */
  for(k=0;k<cells.length;k++){
    if(!cells[k] || cells[k].indexOf('-')<0){return null;}
  }
  for(k=0;k<cells.length;k++){
    c=cells[k];
    if(/^-+$/.test(c)){al.push({h:'',v:''});continue;}
    m=/^(:?)-([tmb])?-(:?)$/.exec(c);
    if(!m){return {ok:false};}
    al.push({
      h:(m[1]&&m[3])?'center':(m[1]?'left':(m[3]?'right':'')),
      v:m[2]==='t'?'top':(m[2]==='m'?'middle':(m[2]==='b'?'bottom':''))
    });
  }
  return {ok:true,aligns:al};
}
/* 只问"是不是合法分隔行"（不给诊断的识别点用） */
function _tabSepOk(line){var r=_tabSepCheck(line);return !!(r&&r.ok);}
/* 单元格对齐内联样式：没有任何对齐时不输出；无垂直时输出与 v3.3.0 逐字节相同
   （ style="text-align:x" ），写了垂直才追加 vertical-align。 */
function _tabAlignAttr(a){
  if(!a){return '';}
  var p=[];
  if(a.h){p.push('text-align:'+a.h);}
  if(a.v){p.push('vertical-align:'+a.v);}
  return p.length?' style="'+p.join(';')+'"':'';
}
/* v3.3.0 合并单元格 {r1,c1:r2,c2}（规范见 docs/MDEditor 实操手册.md「表格」）：
   坐标行先列后、1-based、第 1 行=表头行（分隔行不计），与 :N(rxc) 同一口径；
   标记写在区域内任意一格文本末尾，内容归矩形左上角格；除左上格外区域内的格
   去掉标记后必须为空；不得跨表头与数据体边界。任一非法 → 整表不合并（参数
   原文保留、走旧渲染），并给 D409 诊断。返回：
     null                没有合并指令
     {ok:false}          有指令但不合法（已调用 dg 落诊断）
     {ok:true, rows}     每格 {cs,rs,text}，被覆盖格为 null */
function _tabMergePlan(rawRows,ncols,dg){
  var RE=/\{\s*(\d+)\s*,\s*(\d+)\s*:\s*(\d+)\s*,\s*(\d+)\s*\}\s*$/;
  var nrows=rawRows.length,i,r,c,k;
  var cells=[],insts=[];
  for(r=0;r<nrows;r++){
    var row=[];
    for(c=0;c<ncols;c++){
      var txt=rawRows[r].cells[c]||'';
      var m=RE.exec(txt);
      if(m){
        var o={r1:+m[1],c1:+m[2],r2:+m[3],c2:+m[4],line:rawRows[r].line,mr:r+1,mc:c+1};
        row.push({text:txt.slice(0,m.index),inst:o});
        insts.push(o);
      } else {
        row.push({text:txt,inst:null});
      }
    }
    cells.push(row);
  }
  if(!insts.length){return null;}
  function bad(line,msg){
    if(dg){dg(line,'D409',msg);}
    return {ok:false};
  }
  for(k=0;k<insts.length;k++){
    var g=insts[k];
    g.ar1=Math.min(g.r1,g.r2);g.ar2=Math.max(g.r1,g.r2);
    g.ac1=Math.min(g.c1,g.c2);g.ac2=Math.max(g.c1,g.c2);
    if(g.r1<1||g.c1<1||g.r2<1||g.c2<1){return bad(g.line,'合并单元格坐标从 1 起，写作 {行,列:行,列}');}
    if(g.ar2>nrows||g.ac2>ncols){return bad(g.line,'合并区域超出表格范围');}
    if(g.ar1===g.ar2&&g.ac1===g.ac2){return bad(g.line,'合并区域至少包含两格');}
    /* 表头（第 1 行）与数据体分属 thead/tbody 两个行组：rowspan 跨组行为不一致，禁止 */
    if(g.ar1===1&&g.ar2>1){return bad(g.line,'合并区域不得跨表头与数据行');}
    if(g.mr<g.ar1||g.mr>g.ar2||g.mc<g.ac1||g.mc>g.ac2){return bad(g.line,'合并标记必须写在区域之内');}
  }
  var occ=[];
  for(r=0;r<nrows;r++){occ.push([]);for(c=0;c<ncols;c++){occ[r].push(-1);}}
  for(k=0;k<insts.length;k++){
    g=insts[k];
    for(r=g.ar1;r<=g.ar2;r++){
      for(c=g.ac1;c<=g.ac2;c++){
        if(occ[r-1][c-1]!==-1){return bad(g.line,'合并区域重叠（同一区域只允许一个标记）');}
        occ[r-1][c-1]=k;
      }
    }
  }
  /* 非左上格去掉自身标记后必须为空：防静默丢字 */
  for(k=0;k<insts.length;k++){
    g=insts[k];
    for(r=g.ar1;r<=g.ar2;r++){
      for(c=g.ac1;c<=g.ac2;c++){
        var cell=cells[r-1][c-1];
        if(cell.inst&&cell.inst!==g){return bad(cell.inst.line,'合并区域重叠（同一区域只允许一个标记）');}
        if(r===g.ar1&&c===g.ac1){continue;}
        if((cell.text||'').trim()!==''){return bad(g.line,'合并区域内非左上角单元格必须为空');}
      }
    }
  }
  var rows=[];
  for(r=0;r<nrows;r++){
    var outrow=[];
    for(c=0;c<ncols;c++){
      outrow.push(occ[r][c]===-1?{cs:1,rs:1,text:cells[r][c].text}:null);
    }
    rows.push(outrow);
  }
  for(k=0;k<insts.length;k++){
    g=insts[k];
    rows[g.ar1-1][g.ac1-1]={cs:g.ac2-g.ac1+1,rs:g.ar2-g.ar1+1,text:cells[g.ar1-1][g.ac1-1].text};
  }
  return {ok:true,rows:rows};
}
function parseTable(lines,start,spec,wrap,dg){
  var head=splitRow(lines[start]);
  /* v2.27.0 @@ table：先算列宽（列数校验在这一步，不符返回 null 交调用方
     原文露出），再照旧拼行列 */
  var calc=null;
  if(spec){
    calc=_tabCols(spec,head.length);
    if(!calc){return null;}
  }
  var sep=splitRow(lines[start+1]);
  /* v3.4.0 列对齐：水平（冒号）+ 垂直（两横间的 t/m/b），由 _tabSepCheck 统一判；
     调用方已保证分隔行合法；直接调用时遇非法形态退回无对齐（不抛错） */
  var sepChk=_tabSepCheck(lines[start+1]);
  var aligns=(sepChk&&sepChk.ok)?sepChk.aligns:sep.map(function(){return {h:'',v:''};});
  var i=start+2;
  var rawRows=[{cells:head,line:start}];
  while(i<lines.length && lines[i].indexOf('|')>=0 && !/^[ ]*$/.test(lines[i])){
    var cells=splitRow(lines[i]);
    /* 列数对齐表头：超出合并进本行前一列（用 | 接回，内容不丢），不足补空格 */
    if(cells.length>head.length){
      cells=cells.slice(0,head.length-1).concat([cells.slice(head.length-1).join('|')]);
    }
    while(cells.length<head.length){cells.push('');}
    rawRows.push({cells:cells,line:i});
    i++;
  }
  /* v3.3.0 合并单元格：无指令或非法（已落 D409）→ 走旧拼装，输出逐字节不变 */
  var mg=_tabMergePlan(rawRows,head.length,dg);
  var body='',thead='';
  if(mg&&mg.ok){
    var ncolsNow=head.length;
    var mk=function(r){
      var s='';
      for(var c=0;c<ncolsNow;c++){
        var q=mg.rows[r][c];
        if(!q){continue;}
        s+='<'+(r===0?'th':'td')+(q.cs>1?' colspan="'+q.cs+'"':'')+(q.rs>1?' rowspan="'+q.rs+'"':'')
          +_tabAlignAttr(aligns[c])+'>'+parseInline(q.text)+'</'+(r===0?'th':'td')+'>';
      }
      return s;
    };
    thead='<thead><tr>'+mk(0)+'</tr></thead>';
    for(var rr=1;rr<rawRows.length;rr++){body+='<tr>'+mk(rr)+'</tr>';}
  } else {
    for(var rb=1;rb<rawRows.length;rb++){
      body+='<tr>'+rawRows[rb].cells.map(function(c,ci){
        return '<td'+_tabAlignAttr(aligns[ci])+'>'+parseInline(c)+'</td>';
      }).join('')+'</tr>';
    }
    thead='<thead><tr>'+rawRows[0].cells.map(function(c,ci){
      return '<th'+_tabAlignAttr(aligns[ci])+'>'+parseInline(c)+'</th>';
    }).join('')+'</tr></thead>';
  }
  var tStyle='',colHtml='',tAttr='';
  if(calc){
    /* 会被题注包裹（wrap=true）时，横向地盘归包裹层：表填满它，题注才与表同宽。
       无题注时保持旧行为——宽度与对齐直接写在表上。 */
    var own=(wrap?'width:100%;margin-left:0;margin-right:0;':calc.box)+calc.style;
    if(own){tStyle=' style="'+own+'"';}
    if(calc.widths.length){
      colHtml='<colgroup>'+calc.widths.map(function(x){
        return x?('<col style="width:'+x+'%">'):'<col>';
      }).join('')+'</colgroup>';
      /* 列宽签名跟着表格属性走：Paged.js 拆表时用 cloneNode(false) 重建
         续片——内联 style 会留存，colgroup 子节点却丢了，续片列宽退化成
         等分（实测 50/30/20 → 33/33/33）。分页后钩子据此属性补齐。 */
      tAttr=' data-mde-cols="'+calc.widths.map(function(x){
        return x?(x+'%'):'0';
      }).join(',')+'"';
    }
  }
  return ['<table'+tStyle+tAttr+'>'+colHtml+thead+'<tbody>'+body+'</tbody></table>',i,
          calc?calc.box:''];
}
/* 围栏语言行解析：```lang {N} —— N=版面百分比，与图片 {N} 同一规矩（空白可选、>100 钳 100）。
   非法形态（{0}/非数字/多余词）→ 整体视为 lang 原样返回、width=0（fail-closed：字面可见不吞错）。
   v2.10.0 图题：```mermaid "图 1　流程"{40l:c t s0.5} —— "…" 为题注（有题注才包装 figure），
   参数组用 : 分段（前图参 / 后题参），与图片 {图参:题参} 完全同一套口径。无 "…" 时
   维持旧正则（含题注引号则整行走新解析），旧文档零变化。 */
function parseFenceLang(raw){
  /* 新形态先行：lang + 可选 "题注" + 可选 {参数}。认出 " 才按图题口径走 */
  var m2=raw.match(/^([A-Za-z][\w-]*)\s*"([^"\n]*)"\s*(?:\{([^{}\n]*)\})?\s*$/);
  if(m2){
    var o={lang:m2[1],width:0,align:'',title:m2[2],cap:null};
    var seg=(m2[3]||'').split(':');
    /* 图参段：数字 + 对齐单字符（同旧口径；非法 token 忽略——图表侧口径比图片宽，
       题注照常生效，不在围栏行上做字面回显） */
    var pm=seg[0].match(/^\s*([1-9]\d{0,2})?\s*([clr])?\s*$/);
    if(pm){
      if(pm[1])o.width=Math.min(100,parseInt(pm[1],10));
      if(pm[2])o.align=(pm[2]==='c')?'center':(pm[2]==='r')?'right':'left';
    }
    o.cap=_figCap(seg[1]||'');
    return o;
  }
  /* 宽度+对齐参数：```mermaid {30} / mermaid{30} / {30c} / {c}（图 {N} 同规矩）。
     对齐进 data-diagram-align（渲染后应用容器）。lang 与 { 可无空格直连 */
  var m=raw.match(/^([A-Za-z][\w-]*)(?:\s*\{([1-9]\d{0,2})?([clr])?\})?\s*$/);
  if(!m)return {lang:raw.trim(),width:0,align:''};
  return {lang:m[1],
    width:m[2]?Math.min(100,parseInt(m[2],10)):0,
    align:m[3]?(m[3]==='c'?'center':m[3]==='l'?'left':'right'):''};
}
/* ---- v2.18.0 @@ begin 容器的层级与嵌套裁决（四族共用） ----
   主链 rank：page 1 < full 2 < fill 3（外→内）。color 不占主链（透明，
   挂在哪层都不改变层级），所以它「随便组合、放哪都行」。
   规矩一（层级）：主链家族只在 rank > 已进入的最内层级（_lv）时才能开启。
   同族进入后 rank == _lv，必然被拒——「自己套自己」就此自动禁止。实测套
   自己会让外层被内层的 end 提前关掉、内层 begin 与末尾 end 直接印在纸面
   （full 套 full：p2 印 @@ begin full{b}、p3 印 @@ end full，只出 1 个
   full-page）；color 不需要自嵌套，行内 @@ color r{文字} 本来就是就近覆盖。
   规矩二（并写顺序）：begin 并写 = 展开成嵌套（v2.19.0），书写顺序即嵌套
   顺序，锁死 page→full→color 只为唯一写法（不锁则 full page 与 page full
   逐字节相同，同一份文档两种写法，diff 出噪音、报错也没法指名）；与规矩一
   的层级同构。end 同为集合并写：@@ end X 只关 X，@@ end X Y 同关多个，
   关剩的继续收内容（详见并写分支头注释）。 */
var _LV={page:1,full:2,fill:3};      /* 嵌套层级（外→内），color 不参与 */
/* v2.33.0 加 font：字重/字号决定度量（断行、页数），比纯上色的 color
   更「靠内」，故排在 color 之前：page → full → font → color。 */
var _MGORD={page:0,full:1,font:2,color:3};  /* 并写书写顺序，必须单调递增 */
/* 从 @@ begin 之后那段文字里按出现顺序取家族名。只用于判断「是不是自己套
   自己」，不做参数校验（各家族的参数仍由各自分支严格匹配）。 */
function _beginFams(rest){
  var o=[],re=/(page|full|font|color|fill)\b/g,m;
  while((m=re.exec(rest))!==null){o.push(m[1]);}
  return o;
}
/* 收集 begin/end 之间的内容。teams = 本块已经声明的家族数组。
   所有 begin 行都压栈（fams=家族数组，z=是否与 teams 交集——交集即「自己
   套自己」或同族混入，整对零宽露出）；end 行只弹「栈顶家族含其名」的栈，
   零宽与否跟随栈顶配对的 begin——这样 teams 之外的内层块（如并写
   full+color 里嵌的 fill）也计入深度，fill 里再写 end full 不会提前关掉
   外层块。栈空时遇到 teams 内的 end → 收尾。返回 {inner, closed, next}。 */
function _scanBeginBlock(lines,startIdx,teams){
  var inner=[],stack=[],closed=false,k=startIdx;
  while(k<lines.length){
    var ln=lines[k];
    /* v2.35.1 围栏豁免：``` 代码块里的 @@ begin/end 是**展示用法的字面文本**，
       不得参与块配对——否则代码块里写 @@ end page 会把真实页区提前闭合、
       写 @@ begin page 会假入栈吞掉真正的闭合。配对规矩与主循环同一套
       （开 N 个反引号，个数恰为 N 的行收尾；未闭合时其后所有行都按内容
       处理，与主循环 D103 口径一致）。 */
    if(_fenceLen(ln)>=3){
      var _sfe=k+1;
      while(_sfe<lines.length&&_fenceLen(lines[_sfe])!==_fenceLen(ln))_sfe++;
      var _sfeEnd=_sfe<lines.length?_sfe+1:lines.length;
      while(k<_sfeEnd){inner.push(lines[k]);k++;}
      continue;
    }
    var bm=/^[ ]{0,3}@@\s*begin\s+([\s\S]*)$/.exec(ln);
    if(bm){
      var fams=_beginFams(bm[1]),dup=false;
      for(var q=0;q<fams.length;q++){
        if(teams.indexOf(fams[q])>=0){dup=true;break;}
      }
      if(fams.length){
        stack.push({f:fams,z:dup});
        inner.push(dup?('\u200b'+ln):ln);k++;continue;
      }
    }
    var em=/^[ ]{0,3}@@\s*end\s+([A-Za-z]+)[ \t]*$/.exec(ln);
    if(em){
      if(stack.length){
        var top=stack[stack.length-1],zw=top.z;
        if(top.f.indexOf(em[1])>=0){stack.pop();}
        inner.push(zw?('\u200b'+ln):ln);k++;continue;
      }
      if(teams.indexOf(em[1])>=0){closed=true;k++;break;}
    }
    inner.push(ln);k++;
  }
  return {inner:inner,closed:closed,next:k};
}
/* v2.26.0 <<< 分层配对的「跳过一整棵子树」：从 from 起找个数恰为 M 的收口行。
   块内遇到更大个数 K>M 递归跳过（它自己的子树），遇到更小个数 K<M 直接作废
   ——按「不对等就不收口」的规矩，本层没等到自己的收尾，开符要降级成文本。
   返回收口行下标，找不到返回 -1。 */
function _findIndentClose(lines,from,M){
  var j=from;
  while(j<lines.length){
    var m=/^[ ]{0,3}(<{3,})[ ]*$/.exec(lines[j]);
    if(m){
      var K=m[1].length;
      if(K===M)return j;
      if(K>M){
        var c=_findIndentClose(lines,j+1,K);
        if(c<0)return -1;
        j=c+1;continue;
      }
      return -1;
    }
    j++;
  }
  return -1;
}
function parseMarkdown(src,_lv,opts,_base,_lv3){
  _lv=_lv|0;
  _base=_base||0;
  _lv3=_lv3|0;   /* v2.26.0 当前所在的 <<< 层级：0＝最外层（只认 3 个），N＝已进到第 N 个符号的块里 */
  var lines=src.replace(/\r\n/g,'\n').replace(/\r/g,'\n').split('\n');
  var html='';
  var i=0;
  /* v2.22.0 语法诊断：opts.diag 非空才收集（渲染路径不传 → 输出逐字节不变）。
     fail-closed 降级点在降级同时上报 {line,code,msg,sev}；lint=渲染同源，永不双标。
     行号=文档绝对行（1-based），_base 由递归调用点按下层内容首行绝对行号下传。 */
  var _dg=(opts&&opts.diag)||null;
  function _dgE(rel,code,msg,sev){
    if(_dg)_dg.push({line:_base+rel+1,code:code,msg:msg,sev:sev||'err'});
  }
  /* v2.22.0 同族嵌套检测：_scanBeginBlock 把嵌套的同族 begin/end 对整对加
     \u200b 前缀（渲染=字面露出），此前静默。结果里有零宽行即报 warn。 */
  function _dgZw(inner){
    if(!_dg)return;
    for(var _zi=0;_zi<inner.length;_zi++){
      if(inner[_zi].charCodeAt(0)===0x200b){
        _dgE(i+1+_zi,'D204','同族嵌套：内层 begin/end 对被零宽处理（fill/full/page/color 不支持嵌套自身）','warn');
        return;
      }
    }
  }
  var olSeq=0;   /* 编号区域接力计数：v2.13 起只被空行打断（见 parseList 注释） */
  /* <<< 缩进包围块 · 当前位置状态机（v2.1；档位 v2.2.1 起为 px，正文字号基准）：
     只流容器级缩进（px）——空行/标题/围栏/hr/表格清零；顶层段落=正文首行缩进档、
     列表=列表档、引用=引用档；<<< 冻结当前值为块内左边界（块内封闭不更新），
     闭合时 += 块内容器级子块叠加（列表/引用档，取 max）。段内 text-indent 永不进链。 */
  var IPX=(opts&&opts.indents)||(typeof window!=='undefined'&&window.__IND_PX__)||{p:0,quote:0,li:0};
  var curInd=0;
  var pendCap=null;   /* v2.10.0 @@ caption 暂存：只作用于紧随其后的那一个表格 */
  var pendTab=null;   /* v2.27.0 @@ table 暂存：作用于紧随其后的表格，
                         中间可隔一行 @@ caption（table 在前、caption 在后） */
  var _dgHit=false;
  /* ── v2.23.0 元数据：两条互斥通道 ────────────────────────────────
     通道 A（兼容模式）：文首 --- … --- 的 YAML 平铺键值，值就在正文里。
     通道 B（自有模式）：正文一行 @@ meta 作位置锚点，值**不进正文**，只存在
       档案文件（<stem>.assets/.mde/zero.json + up.md），打开文档时随正文取
       回并落在 window.__MDE_META__；总开关 window.__MDE_META_ON__。
       渲染函数是同步的，所以只能读已经取回的值，不能在渲染途中去后端读文件。
     两条同时成立＝冲突：都不渲染，只出一条提示条（不替人挑）。
     元数据区一律带 data-mde-zone，三个导出出口按此属性整块剔除——
     元数据只在预览区看得见。 */
  var MDE_META_KEYS=[['title','代称'],['author','作者'],['date','日期'],['tags','标签'],['note','备注']];
  function _fmEsc(s){return escapeHtml(String(s==null?'':s));}
  function _mdeMetaOn(){
    try{return !(typeof window!=='undefined'&&window.__MDE_META_ON__===false);}catch(e){return true;}
  }
  /* 元数据区的行标签要跟界面语言走。解析器跑在独立作用域里，看不到 UI 段的
     I18N_EN；md-parser.js 又是独立发行版，本就不该反过来依赖宿主界面——
     所以这里自带一份最小的元数据标签表。语言开关由 UI 段写到 window.__MDE_LANG__。 */
  var _FM_LBL_EN={'元数据':'Metadata','作者':'Author','创建':'Created',
                  '最近修改':'Last edited','代称':'Alias','标题':'Title','日期':'Date',
                  '标签':'Tags','备注':'Note','指纹':'Fingerprint',
                  '注意':'Alert','未记录改动：正文与最后一次记录不符':
                  'Unrecorded change: the text no longer matches the last entry'};
  function _fmTxt(s){
    try{
      if(typeof window!=='undefined'&&window.__MDE_LANG__==='en'){
        var v=_FM_LBL_EN[s];
        if(v)return v;
      }
    }catch(e){}
    return s;
  }
  /* v2.26.3：作者 / 创建 / 最近修改这三行是**档案的元信息**，由后端合成好送过来
     （read() 的 authors / created / last），前端不再自己拼——两边各算一套必然分叉。
     head 是可选的置顶行数组（通道 a 不传，通道 b 传作者与创建）。 */
  function _fmZone(rows,zone,last,head,fp,warn){
    var h='<div class="mde-fm" data-mde-zone="'+zone+'"><div class="mde-fm-h">'+_fmEsc(_fmTxt('元数据'))+'</div>';
    if(head){
      for(var q=0;q<head.length;q++){
        h+='<div class="mde-fm-row"><span class="mde-fm-k">'+_fmEsc(head[q].k)+'</span>'
          +'<span class="mde-fm-v">'+_fmEsc(head[q].v)+'</span></div>';
      }
    }
    if(last){
      h+='<div class="mde-fm-row mde-fm-last"><span class="mde-fm-k">'+_fmEsc(_fmTxt('最近修改'))+'</span>'
        +'<span class="mde-fm-v">'+_fmEsc(last)+'</span></div>';
    }
    if(fp&&fp.short){
      /* SM3 指纹：只显示前 8 位（人看），悬停看全长（可核对）。存进 up.md 的
         永远是全长——截断存档等于自动把校验降级成 64 位哈希，不值。 */
      h+='<div class="mde-fm-row mde-fm-fp" title="'+_fmEsc(fp.full||'')+'"><span class="mde-fm-k">'
        +_fmEsc(_fmTxt('指纹'))+'</span><span class="mde-fm-v">sm3 '+_fmEsc(fp.short)+'</span></div>';
    }
    if(warn){
      /* stale=true：磁盘正文与 up 末条指纹对不上 → 有一次没被记录的改动
         （外部工具改过，或者改完没保存就关了）。红字，不静默。 */
      h+='<div class="mde-fm-row mde-fm-warn"><span class="mde-fm-k">'+_fmEsc(_fmTxt('注意'))+'</span>'
        +'<span class="mde-fm-v">'+_fmEsc(_fmTxt('未记录改动：正文与最后一次记录不符'))+'</span></div>';
    }
    for(var k=0;k<rows.length;k++){
      if(rows[k].k===null){                 /* 不合 key: value 的行按原文行露出，零吞字 */
        h+='<div class="mde-fm-row mde-fm-raw"><span class="mde-fm-v">'+_fmEsc(rows[k].v)+'</span></div>';
        continue;
      }
      h+='<div class="mde-fm-row"><span class="mde-fm-k">'+_fmEsc(rows[k].k)+'</span>'
        +'<span class="mde-fm-v">'+_fmEsc(rows[k].v)+'</span></div>';
    }
    return h+'</div>';
  }
  /* ISO 时间戳 → 人看的 `YYYY-MM-DD HH:MM`。`none` 原样保留：那是
     「不知道建档时间」的显式标记，不能给它编一个日期。 */
  function _fmStamp(s){
    s=String(s==null?'':s).replace(/^\s+|\s+$/g,'');
    if(!s)return '';
    if(s==='none')return 'none';
    var m=/^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2})/.exec(s);
    return m?(m[1]+' '+m[2]):s;
  }
  /* 档案元数据 → 渲染行。没有档案就返回 null（没数据就没区域，不占位）。
     v2.26.3 起区块结构固定为：
       作者（创建者 + 全部操作者，至少 default）
       创建（zero.created；接手别人的文件是 none）
       最近修改（up 最后一条的时间；up 空就不出）
       代称 / 日期 / 标签 / 备注（有值才出）
     继承的真相（主人 2026-11-02 定）：标签与代称的显示**只看履历**——
     up（含 zero 建档）里最后一次被记录的值就是显示值（"覆盖显示"）；当前
     作者保存时没记这两个字段，合成的 fields 自然保持前值（"继承之前"）；
     从没人记过就留空。排版设置里那两个框只是**输入口**：save 之前绝不把
     设置值显示出来，save 之后它进了履历，走的就是同一条履历规则。
     同步只记非空值（metaCfgFields 丢空），所以履历里的值一旦写上就不会
     被"改回空"抹掉——继承链天然成立，不需要额外的兜底逻辑。 */
  function _metaFromWindow(){
    try{
      var m=(typeof window!=='undefined')?window.__MDE_META__:null;
      if(!m||typeof m!=='object')return null;
      /* 渲染取的是**当前值**：服务端 read() 已经把 zero.fields 与 up 里的
         变更叠加成 fields。只读 zero 会把「改过的」值漏掉，等于回到建档那一刻
         ——这正是主人定的 zero+up 合成渲染（2026-10-31）。 */
      var f=(m.fields&&typeof m.fields==='object')?m.fields:((m.zero&&m.zero.fields)||{});
      var head=[];
      var au=(m.authors&&m.authors.length)?m.authors:[(f.author||'').toString()||'default'];
      head.push({k:_fmTxt('作者'),v:au.join('，')});
      var cr=_fmStamp(m.created||(m.zero&&m.zero.created)||'');
      head.push({k:_fmTxt('创建'),v:cr||'none'});
      var rows=[];
      for(var q=0;q<MDE_META_KEYS.length;q++){
        if(MDE_META_KEYS[q][0]==='author')continue;   /* 作者已在作者链里，不重复出 */
        var vv=f[MDE_META_KEYS[q][0]];
        if(vv===undefined||vv===null||String(vv).replace(/^\s+|\s+$/g,'')==='')continue;
        rows.push({k:_fmTxt(MDE_META_KEYS[q][1]),v:String(vv)});
      }
      var last=(m.last!=null&&String(m.last)!=='')?String(m.last):'';
      /* 兜底：老版本后端不返回 last，就从 up 最后一条自己取（只取时间，
         不带字段名——「最近修改」只回答"什么时候"）。 */
      if(!last&&m.up&&m.up.length){
        var _t=m.up[m.up.length-1];
        last=(_t&&_t.at)?String(_t.at):'';
      }
      /* 溯源三件套（v2.26.3）：SM3 指纹（老档案没有 → null，不出行）、
         stale（true = 磁盘正文与末条对不上；null = 无从判断，不出告警）。
         stale===false 和 ===null 都不画告警行——"正常"和"不知道"都不吵。 */
      var _h=(m.hash!=null&&String(m.hash).length===64)?String(m.hash):'';
      return {rows:rows,head:head,last:last||null,
              fp:_h?{full:_h,short:_h.slice(0,8)}:null,
              warn:(m.stale===true)};
    }catch(e){return null;}
  }
  /* 前置消费：四条判据全中才认
       ① 首行恰为 ---（允许尾随空白，允许一个 BOM）
       ② 有闭合 ---，且两者之间没有任何空行
       ③ 闭合前至少一行 key:（防"---／第一章／---"这种装饰横线组被吞）
       ④ 必须在文首（本函数只在顶层且 _base===0 时尝试）
     任一不中 → 整段不认，走原有 hr + 段落路径，一字不吞，报 D301。 */
  var _fmRows=null,_metaLineSeen=false,_fmConflict=false;
  if(_lv===0&&_base===0&&lines.length){
    var _fmL0=lines[0];
    if(_fmL0.charCodeAt(0)===0xFEFF)_fmL0=_fmL0.slice(1);
    if(/^---[ \t]*$/.test(_fmL0)){
      var _fmCl=-1,_fmBlank=-1;
      for(var _fmK=1;_fmK<lines.length;_fmK++){
        if(/^---[ \t]*$/.test(lines[_fmK])){_fmCl=_fmK;break;}
        if(/^\s*$/.test(lines[_fmK])){_fmBlank=_fmK;break;}
      }
      if(_fmCl>0){
        var _fmRw=[],_fmKv=false;
        /* v3.1.0 列表聚合：`key:` 空值后**紧随**的 `- item` 行聚合成一行显示
           （值 = 各项以中文逗号连接），对齐真实世界 front matter 的列表写法
           （tags/categories，如博客导出稿）。规矩：
           ① 只认「键行值为空 + 紧随的 - 行」——键行已有值的，其后的 - 行按
              原文露出（不猜意图）；
           ② 项与标量同一条引号剥离规矩（成对引号两端各剥一次）；
           ③ 第一条不合 `- ` 形态的行即停——后续再出现的 - 行是新的原文行，
              不并回上一个键；
           ④ 聚合只在显示层：正文一个字不动（回写通道 v3.1.0 起移除，
              front matter 是手写形式，面板只读，见 applyMeta 旧址）。 */
        for(var _fmM=1;_fmM<_fmCl;){
          var _fmLn=lines[_fmM];
          var _fmMv=/^([A-Za-z_][A-Za-z0-9_\-. ]*?)[ \t]*:[ \t]*(.*)$/.exec(_fmLn);
          if(_fmMv){
            _fmKv=true;
            var _fmV=_fmMv[2].replace(/[ \t]+$/,'');
            if(_fmV.length>=2&&((_fmV.charAt(0)==='"'&&_fmV.charAt(_fmV.length-1)==='"')||
                                (_fmV.charAt(0)==="'"&&_fmV.charAt(_fmV.length-1)==="'")))_fmV=_fmV.slice(1,-1);
            if(_fmV===''){
              var _fmIts=[],_fmN=_fmM+1;
              while(_fmN<_fmCl){
                var _fmIm=/^[ \t]*-[ \t]*(.*)$/.exec(lines[_fmN]);
                if(!_fmIm)break;
                var _fmIv=_fmIm[1].replace(/[ \t]+$/,'');
                if(_fmIv.length>=2&&((_fmIv.charAt(0)==='"'&&_fmIv.charAt(_fmIv.length-1)==='"')||
                                     (_fmIv.charAt(0)==="'"&&_fmIv.charAt(_fmIv.length-1)==="'")))_fmIv=_fmIv.slice(1,-1);
                _fmIts.push(_fmIv);
                _fmN++;
              }
              if(_fmIts.length){_fmRw.push({k:_fmMv[1],v:_fmIts.join('，')});_fmM=_fmN;continue;}
            }
            _fmRw.push({k:_fmMv[1],v:_fmV});
            _fmM++;continue;
          }else if(_fmLn.replace(/\s/g,'')!==''){
            _fmRw.push({k:null,v:_fmLn});     /* 不合键值的行按原文行输出，零吞字 */
          }
          _fmM++;
        }
        if(_fmKv){_fmRows=_fmRw;i=_fmCl+1;}
        else _dgE(0,'D501','front matter 内没有 key: value 行，未按元数据区渲染（已按普通文本走）','warn');
      }else if(_fmBlank>0){
        _dgE(0,'D501','front matter 内含空行，未按元数据区渲染（已按普通文本走）','warn');
      }
    }
  }
  if(_fmRows){
    /* v3.0.1 冲突扫描的围栏豁免（与 _scanBeginBlock v2.35.1 的 @@ begin/end
       围栏豁免同一手法）：``` 代码块里的 @@ meta 是**展示用法的字面文本**，
       不参与冲突判定——手册在代码块里演示锚点写法即误报场景（文档删净了
       真锚点、文首加了 front matter，代码块示例照样触发冲突条）。
       配对规矩与主循环同一套：开 N 个反引号、个数恰为 N 的行收尾、
       未闭合时其后所有行都按围栏内容处理（与主循环 D103 口径一致）。
       <<< 包围块与 @@ begin/end 的内层**保持参与判定**：两者走递归渲染
       （递归调用里 _fmRows=null、_fmConflict=false，其中的 @@ meta 会真的
       再渲染一个元数据区），与 front matter 并存即真冲突。
       扫描自 front matter 闭合行之后起：块内行已被前置消费，永远不是锚点
       （旧版从第 0 行扫起，front matter 内的字面 @@ meta 行同样误触）。 */
    for(var _fmZ=_fmCl+1;_fmZ<lines.length;){
      var _fmFL=_fenceLen(lines[_fmZ]);
      if(_fmFL>=3){
        var _fmFe=_fmZ+1;
        while(_fmFe<lines.length&&_fenceLen(lines[_fmFe])!==_fmFL)_fmFe++;
        _fmZ=_fmFe<lines.length?_fmFe+1:lines.length;  /* 收尾行也是围栏内容；未闭合吃到文末 */
        continue;
      }
      if(/^[ ]{0,3}@@\s*meta[ \t]*$/.test(lines[_fmZ])){_metaLineSeen=true;break;}
      _fmZ++;
    }
    _fmConflict=_metaLineSeen;
    if(_fmConflict){
      html+='<div class="mde-fm mde-fm-conflict" data-mde-zone="x">'
        +'<div class="mde-fm-h">元数据冲突</div>'
        +'<div class="mde-fm-row"><span class="mde-fm-v">本文档同时存在首行 YAML front matter 与 '
        +'<code>@@ meta</code>。二者只能选其一——删掉首行的 <code>---</code> 块，或删掉 <code>@@ meta</code> 行。'
        +'两者都未渲染。</span></div></div>';
    }else if(_mdeMetaOn()){
      html+=_fmZone(_fmRows,'a',null);
    }
  }
  var _metaSeen=false;
  while(i<lines.length){
    var line=lines[i];
    _dgHit=false;
    /* v2.27.0 @@ table{表参:列宽方案}：表格宽度与列宽分配，参数见 _tabSpec。
       位置契约：本行在 @@ caption 的上一行（table → caption → 表格），
       也可以直接接表格（table → 表格）。紧贴的下一行既不是表格也不是
       @@ caption 时，整行按原文露出（fail-closed，不猜意图、不吞字）。 */
    var _tabM=/^[ ]{0,3}@@\s*table\b[ \t]*(?:\{([^{}\n]*)\})?[ \t]*$/.exec(line);
    if(_tabM){
      var _tabSp=_tabSpec(_tabM[1]);
      var _tn1=lines[i+1]||'',_tn2=lines[i+2]||'';
      var _isTabLine=(_tn1.indexOf('|')>=0
        &&_tabSepOk(_tn2));
      if(_tabSp&&(_isTabLine||/^[ ]{0,3}@@\s*caption\b/.test(_tn1))){
        _tabSp.raw=line;
        pendTab={spec:_tabSp,at:i+1};
        i++;continue;
      }
      _dgE(i,'D407','@@ table 未生效：参数非法，或其后既不是表格也不是 @@ caption');
      html+='<p>'+parseInline(line)+'</p>';
      i++;continue;
    }
    /* v2.10.0 表格题注：@@ caption{l c t n s0.3} 表 1　标题
       必须先于竖线/表格/段落判断消费掉，否则整行会被当普通段落渲染。
       只认「下一行起就是表格」这一种位置——后面不是表格则整行按普通
       文本露出（fail-closed 可见，不静默吞掉用户的字）。 */
    var _capM=/^[ ]{0,3}@@\s*caption\b[ \t]*(?:\{([^{}\n]*)\})?[ \t]*(.*)$/.exec(line);
    if(_capM){
      var _t1=lines[i+1]||'',_t2=lines[i+2]||'';
      if(_t1.indexOf('|')>=0&&_tabSepOk(_t2)){
        /* 上一行若是 @@ table，把规格一并转交（table 在前、caption 在后） */
        var _capSpec=(pendTab&&pendTab.at===i)?pendTab.spec:null;
        pendCap={tok:_capM[1]||'',txt:(_capM[2]||'').trim(),at:i+1,spec:_capSpec};
        pendTab=null;
        i++;continue;
      }
      /* @@ table 后面跟了个没接上表格的 caption：table 行原文露出 */
      if(pendTab&&pendTab.at===i){
        if(pendTab.spec&&pendTab.spec.raw){
          html+='<p>'+parseInline(pendTab.spec.raw)+'</p>';
        }
        pendTab=null;
      }
    }
    /* v2.13.2 @@ blank{n}：硬控段间空白。n = 正文行数（1 = 一个正文行高，
       可小数，0.1~50 钳制），输出一个只吃高度的空 div。
       两条规矩：
       ① 必须独占一行——紧贴文字时正则不匹配，整行按普通文本露出
          （fail-closed：不猜意图、不吞字）；
       ② 与前后块的段间距**不叠加**——相邻 margin 由 CSS 清零
          （.mde-blank 规则），实际空白恰为 n 行，也压过排版面板的全局
          段间距。高度写内联 style（克隆到分页导出/HTML 导出时随元素带走），
          calc 里乘 --mde-lh 保证行高口径与正文一致。 */
    /* v2.43.0 @@ blank{break}：就地断页，不改页码体系。
       与 @@ begin page 的分工：page 区是「起新页 + 分区 + 换页码体系」
       （noll/1/i/I），断页只是它的副作用；这里只做断页一件事——不产生
       page-region，页码自然连续（页码按 .page-region[data-pr-id] 逐区算，
       没有区就沿用外层，不靠 counter-reset）。
       实现在零高度 div 上挂 break-before:page（原生打印引擎实测有效：
       断点在第 8 段后 → 3 页、无空白页；两个连写 → 多一页空白，符合
       「插空白页」的用法）。
       **静默合并**：后面紧跟 page/full 的 begin 时本行不产出——那个块自己
       就起新页，再断一次会空出一页（实测 break 后接 page 区 = 4 页含 1
       空白页）。用户明确要「允许 break 后面接 page」，所以按合并处理，
       不报诊断。 */
    var _bm=/^[ ]{0,3}@@\s*blank[ \t]*\{(break|[\d.]+)\}[ \t]*$/.exec(line);
    if(_bm){
      if(_bm[1]==='break'){
        var _bkNx=i+1;
        while(_bkNx<lines.length&&!/[^ \t]/.test(lines[_bkNx]))_bkNx++;
        var _bkMerge=_bkNx<lines.length&&
          /^[ ]{0,3}@@\s*begin\s+(page|full)\b/.test(lines[_bkNx]);
        if(!_bkMerge){
          html+='<div class="mde-blank" data-blank="break"></div>';
        }
        i++;curInd=0;continue;
      }
      var _bn=parseFloat(_bm[1]);
      if(!isNaN(_bn)&&_bn>0){
        _bn=Math.min(_bn,50);
        html+='<div class="mde-blank" data-blank="'+_bn+'" style="height:calc('+_bn+' * var(--mde-lh,1.7) * 1em)"></div>';
        i++;curInd=0;continue;
      }
      /* n=0 / 非正数：不生效，落到普通段落按原文露出 */
    }
    /* v2.23.0 @@ meta：自有模式元数据区的位置锚点。行级、无参、必须独占一行
       （不独占则落到段落兜底报 D406 并按原文露出，与 @@ blank 同口径）。
       数据来自档案文件（window.__MDE_META__）；无数据 / 总开关关闭时静默
       无输出——**不占位、不出提示条**（没数据就没区域）。冲突时的提示条
       已由前置消费在文首出过，这里只跳过该行，不重复渲染。
       重复出现只认第一处，其余报 D302 并跳过（指令「后写无效」的通用语义）。 */
    if(/^[ ]{0,3}@@\s*meta[ \t]*$/.test(line)){
      if(_metaSeen){
        _dgE(i,'D502','重复的 @@ meta 已忽略（只有第一处生效）','warn');
      }else{
        _metaSeen=true;
        if(!_fmConflict&&!_fmRows&&_mdeMetaOn()){
          var _mz=_metaFromWindow();
          if(_mz)html+=_fmZone(_mz.rows,'b',_mz.last,_mz.head,_mz.fp,_mz.warn);
        }
      }
      i++;curInd=0;continue;
    }
    var _fL=_fenceLen(line);
    /* 反引号侧：最外围不限个数，≥3 即成围栏，开 N 个只由 N 个收尾。
       与 <<< 的差别是必然的，不是规则不统一：
         <<< 的数字是「层级编号」（3=最外层，4=第 1 层…），所以最外层锚定 3、
             向内只能递增，读源码即知深度；
         反引号的数字是「转义手段」，只表示比内容里最长的反引号串更长，不表示层。
       所以围栏不能锁死 3——要在一个代码块里展示三个反引号本身，只能写 4 包 3
       （3 包 3 会被内容里的 3 提前收尾，无解）。锁死 3 等于封死这条需求。
       统一的是核心判据「开 N 收 N」，不是 N 的取值。 */
    if(_fL>=3){
      var _fenceAt=i;
      var rawLang=line.slice(_fL).trim();
       var fl=parseFenceLang(rawLang);   /* 图表围栏支持 ```mermaid {30} 版面百分比宽度 + c/l/r 对齐；v2.10.0 再加 "题注"{图参:题参} */
       var lang=fl.lang, fW=fl.width, fA=fl.align;
      i++;
      var code='';
      /* 收尾条件按个数「严格相等」：只有行首反引号个数恰等于开头的才收尾。
         v2.26.0 起与 <<< 同一套（先小后大）——内层写更多，就不会被外层当收尾，
         于是「3 包 4」成立；内层写得比外层少时它只是内容，行为与旧版一致。 */
      while(i<lines.length && _fenceLen(lines[i])!==_fL){code+=lines[i]+'\n';i++;}
      if(i>=lines.length)_dgE(_fenceAt,'D103','代码围栏未闭合：文末缺收尾 ```','warn');
      i++;
      code=code.replace(/\n$/,'');
      if(lang==='mermaid'||lang==='dot'||lang==='graphviz'||lang==='viz'||lang==='wavedrom'||lang==='wavejson'||lang==='vega'||lang==='vega-lite'||lang==='vegalite'){
        /* 图容器：源码存 data-code（URI 编码），mountDiagrams 懒加载渲染。
           mermaid→mermaid；dot/graphviz/viz→Graphviz (viz-js WASM)；
           wavedrom/wavejson→WaveDrom 波形图（严格 JSON）；vega/vega-lite/vegalite→Vega-Lite（严格 JSON） */
        var kind='mermaid';
        if(lang==='dot'||lang==='graphviz'||lang==='viz')kind='dot';
        else if(lang==='wavedrom'||lang==='wavejson')kind='wavedrom';
        else if(lang==='vega'||lang==='vega-lite'||lang==='vegalite')kind='vega';
        var dHtml='<div class="diagram" data-diagram="'+kind+'"'+(fA?' data-diagram-align="'+fA+'"':'')+(fW?' style="width:'+fW+'%"':'')+' data-code="'+encodeURIComponent(code)+'"><div class="diagram-pending">图表渲染中…</div></div>';
        /* v2.10.0 图题：围栏带 "题注" 时包成与图片同款 <figure.mde-fig>——
           宽度 {N} 归 figure（diagram 撑满 figure），题参 t/b/w/n/s<n> 与图片
           完全同一套；题注对齐未单独给时跟随图的对齐（fA→l/c/r 映射）。
           无 "题注" 时维持原样输出，旧文档零变化。 */
        if(fl.title){
          var fc=fl.cap||{};
          var _fa2=(fA==='center')?'c':(fA==='right')?'r':(fA==='left')?'l':'';
          var cal=fc.al||_fa2;
          var capSty=cal?(' style="text-align:'+_alCss(cal)+' !important"'):'';
          html+='<figure class="mde-fig" data-fig-side="'+(fc.side||'b')
            +'" data-fig-gap="'+(fc.gap||'0.3')
            +'" data-fig-mode="'+(fc.mode||'')
            +'" data-fig-w="'+(fW?fW:'auto')
            +'" data-fig-chart="1" style="--figw:'+(fW?(fW+'%'):'auto')+';--figgap:'+(fc.gap||'0.3')+'">'
            +'<div class="diagram" data-diagram="'+kind+'"'
            +(fA?' data-diagram-align="'+fA+'"':'')
            +' style="width:100%" data-code="'+encodeURIComponent(code)+'"><div class="diagram-pending">图表渲染中…</div></div>'
            +'<figcaption class="mde-figcap"'+capSty+'>'+escapeHtml(fl.title)+'</figcaption></figure>';
        }else{
          html+=dHtml;
        }
      }else{
        html+='<pre><code'+(rawLang?' class="lang-'+rawLang+'"':'')+'>'+escapeHtml(code).replace(/</g,'&lt;')+'</code></pre>';
      }
      curInd=0;
      continue;
    }
    if(/^[ ]*$/.test(line)){i++;olSeq=0;curInd=0;continue;}
    var hm=line.match(/^(#{1,6})[ ]+(.*)$/);
    if(hm){
      var lvl=hm[1].length;
      html+='<h'+lvl+'>'+parseInline(hm[2].trim())+'</h'+lvl+'>';
      i++;curInd=0;continue;
    }
    /* <<< 缩进包围块（v2.26.0 按个数分层：最外层恒 3 个，嵌套只能递增）。
       必须在 hr 判定之前：<<< 去空格后为三连字符，会被 hr 规则吃掉。
       起点仍冻结 curInd（继承上一段的容器级缩进，空行打断归零），块内递归渲染。
       配对规矩与 ``` 同一套（先小后大）：
         最外层只认 3 个；进了块只能写更大的个数（3 里 4、4 里 5…，跳级也认）；
         严格相等才收口——个数不对等一律不收，未闭合的开符按文本露出（不兜底）。
       闭合后 curInd = 块边界 + 块内容器级子块叠加（列表/引用档取 max）。 */
    var _im=/^[ ]{0,3}(<{3,})[ ]*$/.exec(line);
    if(_im){
      var _iN=_im[1].length;
      var _iOk=(_lv3===0)?(_iN===3):(_iN>_lv3);
      if(!_iOk){
        if(_lv3===0)_dgE(i,'D104','最外层缩进包围块只能是 <<<（3 个）：写了 '+_iN+' 个，本行按普通文本渲染','warn');
        html+='<p>'+parseInline(line)+'</p>';
        i++;curInd=0;continue;
      }
      var inner=[],closed=false,j=i+1;
      while(j<lines.length){
        var _jm=/^[ ]{0,3}(<{3,})[ ]*$/.exec(lines[j]);
        if(_jm){
          var _jN=_jm[1].length;
          if(_jN===_iN){closed=true;j++;break;}
          if(_jN>_iN){
            /* 更大的个数＝内层子树，整棵跳过（内层自己配自己的对） */
            var _c=_findIndentClose(lines,j+1,_jN);
            if(_c>=0){for(var _q=j;_q<=_c;_q++)inner.push(lines[_q]);j=_c+1;continue;}
            /* 内层没闭合 → 按「不兜底」当文本。加零宽前缀挡住下层递归再认它
               （与 _scanBeginBlock 同一手法），否则内层会重试一次、多报一条 D101 */
            inner.push('\u200b'+lines[j]);j++;continue;
          }
          inner.push(lines[j]);j++;continue;   /* 更小的个数不是本层的收口 */
        }
        inner.push(lines[j]);j++;
      }
      if(!closed){
        _dgE(i,'D101','<<< 未闭合：到文末没有同个数的收尾（开闭个数必须相等）');
        html+='<p>'+parseInline(line)+'</p>';
        i++;curInd=0;continue;
      }
      var hasList=false,hasQuote=false;
      for(var q=0;q<inner.length;q++){
        if(/^[ ]*([-+]|[0-9]+\.)[ ]+/.test(inner[q]))hasList=true;
        else if(/^[ ]*>/.test(inner[q]))hasQuote=true;
      }
      /* div margin 只冻结当前值；块内列表/引用的缩进由自身 CSS 档位生效（否则与
         overlay 双算）。叠加值只更新 curInd 供下一个包围继承
         （块内列表视觉 = 边界 + 列表档）。px 直写不依赖 ind-blk 字号——
         em 时基准随容器字号漂移（继承链 15px 环境下 2em 渲染 30px，
         与正文首行 37.3px 不齐）。 */
      var left=curInd;
      html+='<div class="ind-blk" style="margin-left:'+left+'px">'+parseMarkdown(inner.join('\n'),_lv,opts,_base+i+1,_iN)+'</div>';
      curInd=left+Math.max(hasList?IPX.li:0,hasQuote?IPX.quote:0);
      i=j;
      continue;
    }
    /* v2.22.0 <<< 须独占一行：行尾带内容不构成包围块（fail-closed 按普通文本） */
    if(/^[ ]{0,3}<{3,}/.test(line)){
      _dgE(i,'D102','<<< 须独占一行：行尾还有内容，本行按普通文本渲染','warn');
    }
    /* @@ fill 分栏（v2.3 图片语法，v2.13 泛化为文字/图片任意组合）：
       @@ begin fill{a|b[|c[|d]]} 或 @@ begin fill（无参 = 栏数等分，2~4 栏）
       … @@ end fill。带参：比例为版面宽度百分比（50|50 各半，与图 {50}
       同口径），各值 1-100、和须=100、段数=栏数。空行分栏（连续非空行
       属同栏）——空行在进入解析器前就被分栏消费，栏内天然无空行，
       「空行打断」规则在栏内不触发；每栏整段走完整 markdown 渲染
       （文字/图片/表格/围栏任意组合）。栏内 {N} 失效（CSS fill-col
       覆盖：width:auto/max-width:100%），图片宽度全权由栏比例决定；
       分栏进 <<< 继承链（容器级 margin-left）。编号区域不清零（空行
       才打断，此处空行已被分栏消费）。
       带参段数≠栏数 / 非法值 / 未闭合 → fail-closed（标记与内容按普通
       文本渲染）。 */
    var fm=line.match(/^[ ]{0,3}@@\s*begin\s+fill\s*(?:\{([\d|]+)\})?\s*$/);
    if(fm){
      if(!(_LV.fill>_lv)){
        _dgE(i,'D201','fill 不能在这里再开：fill 套 fill，或 full/page 区里开 fill（主链层级 page＞full＞fill）');
        /* v2.18.0 越界/同族：fill 是主链最内层（rank 3），_lv>=3 时不可再开
           （fill 套 fill、full/page 区里的 fill——full 2、page 1 都推不进
           _lv=3 的位置）。标记行按原文露出，i++ 推进，内容与结束行交主循环
           照常渲染——end 行走孤 end 兜底按原文露出，begin/end 对称可见
           （fail-closed 不吞字；不做块扫描，否则配对的 end 会被当闭合吃掉）。 */
        html+='<p>'+parseInline(line)+'</p>';
        i++;
        continue;
      }
      var _fr=_scanBeginBlock(lines,i+1,['fill']);
      var finner=_fr.inner,fclosed=_fr.closed,fj=_fr.next;
      if(!fclosed){_dgE(i,'D203','fill 未闭合：到文末没有 @@ end fill，整块按普通文本渲染');_dgHit=true;}
      _dgZw(finner);
      if(fclosed){
        /* 空行分栏：连续非空行属同栏（栏内可放文字行/图片行/围栏） */
        var cols=[],cur=[],colAt=[],cAt=0;
        for(var c=0;c<finner.length;c++){
          if(/^[ ]*$/.test(finner[c])){
            if(cur.length){cols.push(cur.join('\n'));colAt.push(cAt);cur=[];}
            cAt=c+1;
          }else{if(!cur.length)cAt=c;cur.push(finner[c]);}
        }
        if(cur.length){cols.push(cur.join('\n'));colAt.push(cAt);}
        var ratios=[],okFill=false;
        if(fm[1]!==undefined){
          var parts=fm[1].split('|');
          okFill=parts.length>=2&&parts.length<=4&&parts.length===cols.length;
          var sumR=0;
          if(okFill){
            for(var r=0;r<parts.length;r++){
              var rv=parseInt(parts[r],10);
              if(isNaN(rv)||rv<1||rv>100){okFill=false;break;}
              ratios.push(rv);sumR+=rv;
            }
            if(sumR!==100)okFill=false;
          }
        }else{
          /* v2.13 无参：2~4 栏等分（100 除不尽的余数给末栏） */
          okFill=cols.length>=2&&cols.length<=4;
          if(okFill){
            var base=Math.floor(100/cols.length),rem=100-base*cols.length;
            for(var r2=0;r2<cols.length;r2++){ratios.push(r2===cols.length-1?base+rem:base);}
          }
        }
        if(okFill){
          /* v2.13.3 包围块不吃兄弟块缩进：curInd 此时可能是「上一个块」遗留的
             列表/引用/正文档（列表分支会写 curInd=IPX.li），紧贴列表的
             @@ begin fill 会因此凭空左缩进一档——实测「只有紧跟列表的那一个
             缩进，下一个包围就恢复」（因为 fill 结束写了 curInd=0）。
             fill 是容器级块：外层 <<< 的缩进由 .ind-blk 的 margin 承担，
             内层 fill 相对容器左边界即 0，故不写 margin-left。 */
          var fh='<div class="fill-row">';
          for(var ci=0;ci<cols.length;ci++){
            fh+='<div class="fill-col" style="width:'+ratios[ci]+'%">'+parseMarkdown(cols[ci],_LV.fill,opts,_base+i+1+colAt[ci],_lv3)+'</div>';
          }
          fh+='</div>';
          html+=fh;
          i=fj;curInd=0;
          continue;
        }
      }
      /* fail-closed：整块（含标记行）按普通文本渲染 */
      if(fclosed){
        if(_dg){
          var _rsn='';
          if(fm[1]!==undefined){
            var _pp=fm[1].split('|');
            if(_pp.length!==cols.length)_rsn='比例段数 '+_pp.length+' ≠ 栏数 '+cols.length;
            else{
              var _ssum=0,_badv=false;
              for(var _pr=0;_pr<_pp.length;_pr++){
                var _pv=parseInt(_pp[_pr],10);
                if(isNaN(_pv)||_pv<1||_pv>100){_badv=true;break;}
                _ssum+=_pv;
              }
              if(_badv)_rsn='比例值须为 1~100 的整数';
              else if(_ssum!==100)_rsn='比例之和须为 100（当前 '+_ssum+'）';
            }
          }else if(cols.length<2||cols.length>4)_rsn='无参 fill 须 2~4 栏（当前 '+cols.length+' 栏）';
          _dgE(i,'D202','fill 参数不匹配'+(_rsn?('：'+_rsn):''));
        }
        html+='<p>'+parseInline(line)+'</p>';
        var ftxt=finner.join('\n');
        if(ftxt.trim()){html+=parseMarkdown(ftxt,_lv,opts,_base+i+1,_lv3);}
        i=fj;curInd=0;
        continue;
      }
    }
    /* v2.9 @@ begin color x / @@ begin color {x} … @@ end color：块级整块着色。
       与行内 @@ color 分工——块级管「整段/整节」，内容按完整 markdown 渲染
       （标题/列表/引用/图片/表格/公式都走正常分支），内部可再用行内
       @@ color 做局部覆盖（span 内联色 > 父 div 继承色，CSS 就近）。
       色值口径与行内共用 _colorVal（不另立一套）。
       容器用 div 不用 span：里面装的是 p/ul/h3/table，行内元素包块级是非法嵌套。
       不嵌套、不跨缩进层（内层 parseMarkdown 独立递归，与 @@ begin fill 同口径）；
       curInd 不清零——颜色块不改变缩进语义，清了会打断后续 <<< 继承。
       未闭合 / 色值非法 → 标记行按原文、内容照常渲染，结束行不露出。 */
    var cm=line.match(/^[ ]{0,3}@@\s*begin\s+color\s+(?:\{([^}]*)\}|([\w#]+))\s*$/);
    if(cm){
      var cval=_colorVal(cm[1]!==undefined?cm[1]:cm[2]);
      var _cr=_scanBeginBlock(lines,i+1,['color']);
      var cinner=_cr.inner,cclosed=_cr.closed,cj=_cr.next;
      if(!cclosed){_dgE(i,'D212','color 未闭合：缺 @@ end color，内容照常渲染');_dgHit=true;}
      _dgZw(cinner);
      if(cval&&cclosed){
        /* v2.13.3 同 fill：不继承兄弟块缩进（紧贴列表时会被带出一档），
           容器缩进由外层 .ind-blk 承担。color 不占主链（v2.18.0）：层级
           状态 _lv 原样下传，color 块里的主链层级不变；块内再写
           @@ begin color 由 _scanBeginBlock 整对零宽露出（禁同族，
           行内 @@ color 就是就近覆盖，块级自嵌套无意义）。 */
        html+='<div class="mde-color" style="color:'+cval+'">'+
          parseMarkdown(cinner.join('\n'),_lv,opts,_base+i+1,_lv3)+'</div>';
        i=cj;
        continue;
      }
      if(cclosed){
        if(!cval)_dgE(i,'D211','color 色值非法：{X} 须为颜色名或 #rgb / #rrggbb');
        html+='<p>'+parseInline(line)+'</p>';
        var ctxt=cinner.join('\n');
        if(ctxt.trim()){html+=parseMarkdown(ctxt,_lv,opts,_base+i+1,_lv3);}
        i=cj;
        continue;
      }
    }
    /* v2.33.0 @@ begin font{"字体名" 对齐 字号} … @@ end font：块级临时改
       字体/字号/对齐。与 @@ begin color 同构（div 容器 + 内容按完整 markdown
       渲染），但**必须**靠高特异性规则才生效：ts-style 给 p/h1…/li 各自写了
       font-family 与 font-size 且带 !important，纯继承一个都改不动。所以容器
       把值写进 CSS 变量，由 #preview .mde-font[data-ff] :is(...) 这类规则压过去。
       字号只收 pt，与排版面板同一把尺；字体名可带引号也可裸写（裸写时第一个
       数字 token 视为字号、单字母 l/c/r/j 视为对齐，见 _fontParseParam）。
       不嵌套、不跨缩进层（与 fill/color 同口径）。 */
    var fm=line.match(/^[ ]{0,3}@@\s*begin\s+font\s*\{([^{}]*)\}[ \t]*$/);
    if(fm){
      var fpar=_fontParseParam(fm[1]);
      var fr2=_scanBeginBlock(lines,i+1,['font']);
      var finner=fr2.inner,fclosed=fr2.closed,fj=fr2.next;
      if(!fclosed){_dgE(i,'D216','font 未闭合：缺 @@ end font，内容照常渲染');_dgHit=true;}
      _dgZw(finner);
      if(fpar&&fclosed){
        html+=mdeFontOpen(fpar)+
          parseMarkdown(finner.join('\n'),_lv,opts,_base+i+1,_lv3)+'</div>';
        i=fj;
        continue;
      }
      if(fclosed){
        if(!fpar)_dgE(i,'D215','font 参数非法：{...} 须为 {"字体名" 对齐 字号}，字号 6–72pt，对齐 l/c/r/j');
        html+='<p>'+parseInline(line)+'</p>';
        var ftxt=finner.join('\n');
        if(ftxt.trim()){html+=parseMarkdown(ftxt,_lv,opts,_base+i+1,_lv3);}
        i=fj;
        continue;
      }
    }
    /* v2.13 @@ begin full{t|m|b} / @@ begin full（缺省 m）… @@ end full：
       独占一页块。t=居上 m=居中 b=居下（页内垂直位置，分页导出生效）；
       v2.26.6 背景图：full{[tmb]:![](图) [o|c|f] [九宫]}——解析见
       _fullParseParam，预览拟页块 + HTML 导出块衬 + 分页导出页盒衬底
       （docx 出背景，出骨架：独占一页 + 上中下）。
       左右不参数化——块内元素按排版面板既有对齐档走。内容按完整
       markdown 渲染（可嵌 fill/图表/表格/列表，空行在其中保留普通
       打断语义）。预览无页概念但按拟页块渲染（v2.26.6）；分页导出
       由 .full-page CSS 撑满页心并按 data-full-pos 垂直定位。
       curInd 不清零、不写 margin-left（页级块与缩进链解耦，继承语义
       与 color 块同口径）；编号区域不清零（空行才打断）。
       参数非法（_fullParseParam null）或未闭合 → 标记行按原文、内容照常
       渲染（fail-closed，结束行按文本露出）。 */
    var um=line.match(/^[ ]{0,3}@@\s*begin\s+full\s*(?:\{([^}\n]*)\})?\s*$/);
    var _fp=um?_fullParseParam(um[1]):null;
    if(um&&_fp){
      if(!(_LV.full>_lv)){
        _dgE(i,'D221','full 不能在这里再开：full 套 full，或 fill 区里开 full（主链层级 page＞full＞fill）');
        /* v2.18.0 越界/同族：full 是主链中层（rank 2），_lv>=2 时不可再开
           （full 套 full、fill 里的 full）。标记行按原文露出，i++ 推进，
           内容与结束行交主循环照常渲染——end 行走孤 end 兜底按原文露出，
           begin/end 对称可见（fail-closed 不吞字；不做块扫描，否则配对的
           end 会被当闭合吃掉、只露 begin 不露 end）。 */
        html+='<p>'+parseInline(line)+'</p>';
        i++;
        continue;
      }
      var _ur=_scanBeginBlock(lines,i+1,['full']);
      var uinner=_ur.inner,uclosed=_ur.closed,uj=_ur.next;
      _dgZw(uinner);
      if(uclosed){
        html+='<div class="full-page" data-full-pos="'+_fp.pos+'"'+_fullBgHtml(_fp.bg)+'>'+
          parseMarkdown(uinner.join('\n'),_LV.full,opts,_base+i+1,_lv3)+'</div>';
        i=uj;
        continue;
      }
      /* 未闭合 fail-closed：标记行按原文，内容照常渲染 */
      _dgE(i,'D222','full 未闭合：缺 @@ end full，内容照常渲染');
      html+='<p>'+parseInline(line)+'</p>';
      i++;
      continue;
    }
    /* v2.17.0 @@ begin page{noll|1|i|I} … @@ end page：页区。
       一个区域内的页共用一个页码体系，只作用于分页导出（打印/PDF）：
         noll  区内不印页码（margin box 留空占位，版面高度不变）
         1     阿拉伯数字，本区从 1 重编
         i / I 小写 / 大写罗马，本区从 i / I 重编
       起止两端都强制断页——页码是页级属性，一页只能有一个数字，所以
       一页只属一个区（边界落在页中必然有一方的号是错的）。
       页码不在这里算：输出 data-pn 交给分页填充脚本按页回写，因为
       "第几页"只有 Paged.js 排完版才知道。data-pr-id 区分**不同区域实例**
       （两个相邻的 {1} 区各自从 1 起），由模块级 _pgRegSeq 单调递增生成，
       永不复位——同一次渲染里唯一即可，多渲染几次值变大无害。
       嵌套不支持：内层 begin/end 两行都原样保留为正文（对称，不吞内容）。
       参数非法或未闭合 → 标记行按原文、内容照常渲染（fail-closed）。 */
    var pgm=line.match(/^[ ]{0,3}@@\s*begin\s+page\s*\{([^{}\n]*)\}[ \t]*$/);
    if(pgm){
      var _pgn=(pgm[1]||'').trim();
      if(_pgn==='noll'||_pgn==='1'||_pgn==='i'||_pgn==='I'){
        if(!(_LV.page>_lv)){
          _dgE(i,'D231','page 不能在这里再开：页区套页区，或 full/fill 区里开 page（主链层级 page＞full＞fill）');
          /* v2.18.0 越界/同族：page 是主链最外层（rank 1），_lv>=1 时不可
             再开（页区套页区、full/fill 里的 page）。标记行按原文露出，
             i++ 推进，内容与结束行交主循环照常渲染——end 行走孤 end 兜底
             按原文露出，begin/end 对称可见（fail-closed 不吞字）。 */
          html+='<p>'+parseInline(line)+'</p>';
          i++;
          continue;
        }
        var _pgr=_scanBeginBlock(lines,i+1,['page']);
        var pginner=_pgr.inner,pgclosed=_pgr.closed,pgj=_pgr.next;
        _dgZw(pginner);
        if(pgclosed){
          _pgRegSeq++;
          html+='<div class="page-region" data-pn="'+_pgn+'" data-pr-id="pr'+_pgRegSeq+'">'+
            parseMarkdown(pginner.join('\n'),_LV.page,opts,_base+i+1,_lv3)+'</div>';
          i=pgj;
          continue;
        }
        _dgE(i,'D233','page 未闭合：缺 @@ end page，内容照常渲染');
        html+='<p>'+parseInline(line)+'</p>';
        i++;
        continue;
      }
      /* 参数非法：不接管，落到下面普通段落按原文露出 */
      _dgE(i,'D232','page 参数非法：{...} 里须为 noll / 1 / i / I');_dgHit=true;
    }
    /* v2.19.0 并写（end 集合语义）：@@ begin page{noll|1|i|I} full{t|m|b} color{X} …
       begin 并写 = 展开成嵌套：page 压 full 压 color，一层一个 div，容器
       只开一次只关一次——Paged.js 的断页属性只在开/关点各生效一次，无
       双重断页。封面「单独一页 + 不写页码」仍是一行声明。
         page  → class page-region + data-pn / data-pr-id（断页 + 页码体系）
         full  → class full-page + data-full-pos（撑满页心 + 垂直定位）
         color → class mde-color + 内联 color（继承色）
       fill 不参与并写：flex 横向分栏与 full 纵向居中冲突，要「整页+分栏」
       用嵌套。begin 书写顺序仍锁死 page→full→color（_MGORD，唯一写法）。
       **end 集合语义（v2.19.0，替代 v2.18 的「任一 end 关整块」）**：
         @@ end color      → 只关 color，page/full 继续收内容
         @@ end page color → 同时关 page 和 color，full 继续收内容
         @@ end full       → 只关 full
       end 成员书写顺序不校验（同时移除，与顺序无关）；成员须**当前开着**，
       end 了没开的家族整块 fail-closed。集合清空 → 块闭合。
       渲染：end 事件把内容切段，按各段开集合流式嵌套——
         @@ begin page full color … @@ end color … @@ end page … @@ end full
       →  <div page><div full><div color>段1</div>段2</div>段3</div>
       DOM 层级由 begin 声明序决定，与 end 书写顺序无关。
       嵌套块（fill/内层 color…）照旧进内容递归渲染：per-family 深度计数
       保证内层 begin/end 只在自己那层配对——并写声明的 color 深度 1，内层
       再 begin color 升 2，内层 end color 降回 1 不关外层，再来一个 end
       color 归零才关外层。end 行纯内层闭合（不涉 openSet 成员）→ 行进
       内容；涉及外层成员 → 是分段点，行不进内容（混写内外层的 end 行会让
       内层块未闭合、由递归 fail-closed——混写本就不该鼓励）。
       家族数 < 2 不进本分支：单家族由上面四个分支先命中，输出逐字节不变。 */
    var _mgt=line.match(/^[ ]{0,3}@@\s*begin\s+([\s\S]*?)[ \t]*$/);
    if(_mgt){
      var _mgs=_mgt[1],_mgpos=0,_mgl=[],_mgbad=false,_mgm;
      var _mgone=/[ \t]*(page|full|font|color)\b[ \t]*(\{[^{}\n]*\})?/g;
      while((_mgm=_mgone.exec(_mgs))!==null){
        if(_mgm.index!==_mgpos){_mgbad=true;break;}
        var _mga=null;
        if(_mgm[2]){_mga=_mgm[2].slice(1,-1);}
        else if(_mgm[1]==='color'){
          /* color 允许裸词色值（@@ begin color r）。裸词只能给 color——
             否则 @@ begin full color r 里的 color 会被当成 full 的参数 */
          var _raw=/^[ \t]*([\w#]+)/.exec(_mgs.slice(_mgone.lastIndex));
          if(_raw&&!/^(page|full|font|color)$/.test(_raw[1])){
            _mga=_raw[1];_mgone.lastIndex+=_raw[0].length;
          }
        }
        _mgl.push({f:_mgm[1],a:_mga});
        _mgpos=_mgone.lastIndex;
      }
      if(!_mgbad&&/[^ \t]/.test(_mgs.slice(_mgpos))){_mgbad=true;}
      if(!_mgbad&&_mgl.length>=2){
        var _mgA={},_mgOk=true,_mgOrd=-1;
        for(var _mi=0;_mi<_mgl.length;_mi++){
          var _mf=_mgl[_mi].f,_ma=_mgl[_mi].a;
          if(_mgA[_mf]!==undefined){_mgOk=false;break;}   /* 同族重复 */
          if(_MGORD[_mf]<=_mgOrd){_mgOk=false;break;}     /* 顺序锁死 page→full→color */
          _mgOrd=_MGORD[_mf];
          if(_mf==='page'){
            if(!(_ma==='noll'||_ma==='1'||_ma==='i'||_ma==='I')){_mgOk=false;break;}
            _mgA.page=_ma;
          }else if(_mf==='full'){
            /* v2.26.6 full 参数支持背景文法（与 solo 同一 _fullParseParam）；
               非法 → 并写整体不成立（D241），fail-closed */
            var _mfp2=_fullParseParam(_ma);
            if(!_mfp2){_mgOk=false;break;}
            _mgA.full=_mfp2.pos;
            if(_mfp2.bg){_mgA.fullBg=_mfp2.bg;}
          }else if(_mf==='font'){
            /* v2.33.0 并写里的 font：参数与 solo 同一 _fontParseParam，
               非法 → 整组不成立（与 full 同纪律，不半生效） */
            var _mfp3=_fontParseParam(_ma);
            if(!_mfp3){_mgOk=false;break;}
            _mgA.font=_mfp3;
          }else{
            var _mcv=_colorVal(_ma);
            if(!_mcv){_mgOk=false;break;}
            _mgA.color=_mcv;
          }
        }
        if(_mgOk){
          /* 分段扫描：per-family 深度计数 + openSet */
          var _mgSegs=[],_mgBuf=[],_mgOpen={},_mgDepth={page:0,full:0,font:0,fill:0,color:0},_mgOpenN=_mgl.length,_mgOk2=true,_mgK2=i+1,_mgSegAt=i+1;
          for(var _md=0;_md<_mgl.length;_md++){_mgOpen[_mgl[_md].f]=true;_mgDepth[_mgl[_md].f]=1;}
          while(_mgK2<lines.length){
            var _mln=lines[_mgK2];
            /* v2.35.1 围栏豁免（与 _scanBeginBlock 同口径）：``` 里的
               @@ begin/end 文本不参与分段配对，整段围栏按内容收进当前段 */
            if(_fenceLen(_mln)>=3){
              var _mgfe=_mgK2+1;
              while(_mgfe<lines.length&&_fenceLen(lines[_mgfe])!==_fenceLen(_mln))_mgfe++;
              var _mgfeEnd=_mgfe<lines.length?_mgfe+1:lines.length;
              while(_mgK2<_mgfeEnd){_mgBuf.push(lines[_mgK2]);_mgK2++;}
              continue;
            }
            var _mgBm=_mln.match(/^[ ]{0,3}@@\s*begin\s+([\s\S]*)$/);
            if(_mgBm){
              /* begin 行：行内家族词各 +1（并写 begin 行含多个家族词；
                 参数花括号与裸词色值不会混进——page{noll} 的 { 断词界） */
              var _mgWd=_mgBm[1].match(/(?:^|[^\w])(page|full|font|fill|color)\b/g);
              if(_mgWd){for(var _mw=0;_mw<_mgWd.length;_mw++){_mgDepth[_mgWd[_mw].replace(/^[^\w]+/,'')]++;}}
              _mgBuf.push(_mln);_mgK2++;continue;
            }
            var _mgEm=_mln.match(/^[ ]{0,3}@@\s*end\s+((?:page|full|font|fill|color)(?:[ \t]+(?:page|full|font|fill|color))*)[ \t]*$/);
            if(_mgEm){
              var _mgFs=_mgEm[1].split(/[ \t]+/),_mgClose=[];
              for(var _mf2=0;_mf2<_mgFs.length;_mf2++){
                var _fn=_mgFs[_mf2];
                _mgDepth[_fn]=(_mgDepth[_fn]||0)-1;
                if(_mgDepth[_fn]<0){_mgOk2=false;break;}   /* end 了没开的 */
                if(_mgDepth[_fn]===0&&_mgOpen[_fn]){_mgClose.push(_fn);}   /* 外层成员归零 → 分段 */
              }
              if(!_mgOk2){break;}
              if(_mgClose.length){
                /* 分段点：本段收尾，成员移出集合；end 行是结构行不进内容 */
                var _oarr=[];
                for(var _oq=0;_oq<_mgl.length;_oq++){if(_mgOpen[_mgl[_oq].f])_oarr.push(_mgl[_oq].f);}
                _mgSegs.push({c:_mgBuf,o:_oarr,at:_mgSegAt});
                _mgBuf=[];
                for(var _mc2=0;_mc2<_mgClose.length;_mc2++){delete _mgOpen[_mgClose[_mc2]];}
                _mgOpenN-=_mgClose.length;
                _mgK2++;
                _mgSegAt=_mgK2;
                if(_mgOpenN===0){break;}   /* 集合清空 → 块闭合 */
              }else{
                _mgBuf.push(_mln);_mgK2++;   /* 纯内层闭合：行进内容交递归 */
              }
              continue;
            }
            _mgBuf.push(_mln);_mgK2++;
          }
          if(_mgOk2&&_mgOpenN===0&&_mgSegs.length){
            /* 流式嵌套输出：集合单调递减（end 只移除），每段关多开的层、
               不开新层；page div 只在首段打开（pr-id 只分配一次） */
            var _mgHtml='',_mgPrev=[];
            var _mgLv=(_mgA.full!==undefined)?_LV.full:_LV.page;
            for(var _ms=0;_ms<_mgSegs.length;_ms++){
              /* 中间空段跳过：end 拆行（end page 换行 end color）会切出
                 无内容的中间段，按段重开容器会产出空 div（full-page 空
                 容器引发多余断页）。跳过后下一段直接对上一实段收放层，
                 DOM 与合并 end 写法逐字节一致；末段不跳（空末段=空容器
                 仍渲染，保住「整块空白页」用途）。 */
              if(_ms<_mgSegs.length-1&&!_mgSegs[_ms].c.length){continue;}
              var _so=_mgSegs[_ms].o,_keep=0;
              while(_keep<_mgPrev.length&&_keep<_so.length&&_mgPrev[_keep]===_so[_keep]){_keep++;}
              for(var _cl2=_mgPrev.length-1;_cl2>=_keep;_cl2--){_mgHtml+='</div>';}
              for(var _op=_keep;_op<_so.length;_op++){
                if(_so[_op]==='page'){
                  _pgRegSeq++;
                  _mgHtml+='<div class="page-region" data-pn="'+_mgA.page+'" data-pr-id="pr'+_pgRegSeq+'">';
                }else if(_so[_op]==='full'){
                  _mgHtml+='<div class="full-page" data-full-pos="'+_mgA.full+'"'+_fullBgHtml(_mgA.fullBg)+'>';
                }else if(_so[_op]==='font'){
                  _mgHtml+=mdeFontOpen(_mgA.font);
                }else{
                  _mgHtml+='<div class="mde-color" style="color:'+_mgA.color+'">';
                }
              }
              if(_mgSegs[_ms].c.length){_mgHtml+=parseMarkdown(_mgSegs[_ms].c.join('\n'),_mgLv,opts,_base+_mgSegs[_ms].at,_lv3);}
              _mgPrev=_so;
            }
            for(var _cl3=_mgPrev.length-1;_cl3>=0;_cl3--){_mgHtml+='</div>';}
            html+=_mgHtml;
            i=_mgK2;
            continue;
          }
          if(!_mgOk2){_dgE(_mgK2,'D242','并写块：@@ end 关闭了未打开的家族');_dgHit=true;}
          else{_dgE(i,'D243','并写块未闭合：文末仍有开着的 page/full/font/color 层');_dgHit=true;}
        }else{
          _dgE(i,'D241','并写 begin 不成立：家族顺序须 page→full→font→color、同族不重复、参数合法');_dgHit=true;
        }
      }
      /* 不成立（单家族 / 参数非法 / 顺序错 / end 未开家族 / 未闭合）→ 落到下面普通段落按原文露出 */
    }
     /* MDE 跨行数据点（@@ MDE_{ 或 :N(rxc){ 后行内未闭合 → 收集到 }）：
        ① 普通跨行 = 长文本（形式 1，解析含 (( )) 行文/向量等形式）
        ② :N(rxc){ = 表格型（v2.6）：行内含 | 的行=表格行，空行=分表
           （:3 专属），坐标裁剪见 mdeParseTable */
     var mdeOpen=line.match(/@@ MDE(_{1,2})([\w\u4e00-\u9fff.-]*)(?::([23]))?(\([^()]*\))?\{/);
     if(mdeOpen && line.indexOf('}',mdeOpen.index)<0){
       var dchunks=[line],dclosed=false,dj=i+1;
       while(dj<lines.length){
         dchunks.push(lines[dj]);
         if(lines[dj].indexOf('}')>=0){dclosed=true;dj++;break;}
         dj++;
       }
       if(!dclosed){_dgE(i,'D301','@@ MDE 数据点未闭合：到文末没有 }');_dgHit=true;}
       if(dclosed){
         var dfull=dchunks.join('\n');
         var dmm=dfull.match(/@@ MDE(_{1,2})([\w\u4e00-\u9fff.-]*)(?::([23]))?(\([^()]*\))?\{([\s\S]*?)\}/);
         if(dmm){
           var dpre=dfull.slice(0,dmm.index),dpost=dfull.slice(dmm.index+dmm[0].length);
           var dout='';
           var dsp=null,dspBlock=false;
           if(dmm[3]){   /* 表格型 */
             var tbl=mdeParseTable(dmm[3],dmm[4],dmm[5]);
             if(tbl.ok){
               var dattrs=' data-dp="'+encodeURIComponent(dmm[5])+'"'+
                 ' data-dp-alias="'+escAttr(dmm[2]||'')+'"'+
                 ' data-dp-val="'+escAttr(JSON.stringify({ch:'vals',val:tbl.val}))+'"';
               if(dmm[1]==='__'){
                 /* 隐性：整块不渲染，只留一个不占位的收集壳（导出时按
                    .mde-dp-hidden 整块剔除） */
                 dsp='<span class="mde-dp mde-dp-hidden" style="display:none"'+dattrs+'></span>';
               }else{
                 /* 显性（v2.6.12）：表格原文照原样渲染成真表格。行列裁剪
                    (RxC) 只作用于 data-dp-val，屏幕显示整张原表 */
                 dsp='<div class="mde-dp mde-dp-block"'+dattrs+'>'+parseMarkdown(_dpTableSrc(dmm[5]),_lv,null,0,_lv3)+'</div>';
                 dspBlock=true;
               }
             }
           }else{
             var dpr=mdeParseBody(dmm[5]);
             if(dpr.ok){dsp=mdeDpSpan(dmm[5],dmm[1]==='__',dmm[2],dpr);}
           }
           if(dsp!==null){
             if(dspBlock){
               /* 表格是块级元素，塞进 <p> 会被 HTML 解析器提前把 p 闭合，
                  生成串与真实 DOM 对不上——前后残留文本各自成段 */
               if(dpre.trim()){html+='<p>'+parseInline(dpre)+'</p>';}
               html+=dsp;
               if(dpost.trim()){html+='<p>'+parseInline(dpost)+'</p>';}
             }else{
               if(dpre.trim())dout+=parseInline(dpre);
               dout+=dsp;
               if(dpost.trim())dout+=parseInline(dpost);
               html+='<p>'+dout+'</p>';
             }
             i=dj;curInd=0;
             continue;
           }
           /* fail-closed：整块按普通段落（含标记行原文） */
           _dgE(i,'D302','@@ MDE 数据点内容不合规范：(( )) 混用／键值段缺 ==／表格行列或坐标错——按普通文本渲染');
           html+='<p>'+parseInline(dfull.replace(/\n/g,' '))+'</p>';
           i=dj;curInd=0;
           continue;
         }
       }
     }
    /* v2.13.2 分隔线与列表内共用同一判据（_isHrLine），两条路径不得分叉 */
    if(_isHrLine(line)){html+='<hr>';i++;curInd=0;continue;}
    if(/^[ ]*>/.test(line)){
      var _qAt=i;
      var quote=[];
      while(i<lines.length && /^[ ]*>/.test(lines[i])){quote.push(lines[i].replace(/^[ ]*>[ ]?/,''));i++;}
      /* v2.42.0 P2：行末 {…} 临时覆盖。剥的是**整个块**的最后一个非空行，
         不是某一行——参数属于块。此时 quote[] 已去掉 > 前缀，正则不必处理 >。
         失败一律不剥（原串留在正文），不静默吃掉用户写的东西。 */
      var _qAttr='',_qLi=-1;
      for(var _qi=quote.length-1;_qi>=0;_qi--){
        if(!quote[_qi].trim())continue;
        _qLi=_qi;break;
      }
      if(_qLi>=0){
        var _qLine=quote[_qLi],_qBp=_qTrailingBrace(_qLine);
        if(_qBp>=0 && !_imgOwnsTrailingBrace(_qLine,_qBp)){
          var _qClose=_qLine.replace(/\s+$/,'').length-1;
          var _qRaw=_qLine.slice(_qBp+1,_qClose);
          var _qp=_quoteParseParam(_qRaw);
          if(_qp){
            quote[_qLi]=_qLine.slice(0,_qBp)+_qLine.slice(_qClose+1);
            if(!quote[_qLi].trim())quote.splice(_qLi,1);
            if(_qp.style)_qAttr+=' data-qstyle="'+_qp.style+'"';
            if(_qp.bd)_qAttr+=' data-qbd="'+_qp.bd+'"';
            if(_qp.bg)_qAttr+=' data-qbg="'+_qp.bg+'"';
          }else if(_qLooksLikeParam(_qRaw)){
            _dgE(_qAt+_qLi,'D217','引用参数无效：{样式 边框色 底色}，样式取 bar|box|round|quote，颜色见色卡；本块按原样渲染','warn');
          }
        }
      }
      if(!quote.join('').trim())_dgE(_qAt,'D218','引用块只剩参数，已按空引用处理','warn');
      html+='<blockquote'+_qAttr+'>'+parseMarkdown(quote.join('\n'),_lv,opts,_base+_qAt,_lv3)+'</blockquote>';
      curInd=IPX.quote;
      continue;
    }
    /* v3.4.0 表格识别走 _tabSepCheck：合法才成表；形似分隔行但单元违规 → D410 + 整表按原文显示 */
    var _sepNext=null;
    if(line.indexOf('|')>=0 && i+1<lines.length){
      _sepNext=_tabSepCheck(lines[i+1]);
      if(_sepNext&&!_sepNext.ok){
        _dgE(i+1,'D410','表格分隔行写法不合规：带对齐只能写 :-- / --: / :--: / -t- / -m- / -b-，字母夹在两横之间；整表按原文显示');
      }
    }
    if(_sepNext&&_sepNext.ok){
      /* v2.27.0 本表吃到的 @@ table 规格（可能经 @@ caption 转交） */
      var _hereSpec=null;
      var _willWrap=!!(pendCap&&pendCap.at===i);   /* 有题注才有 wrap */
      if(pendCap&&pendCap.at===i){_hereSpec=pendCap.spec||null;}
      else if(pendTab&&pendTab.at===i){_hereSpec=pendTab.spec||null;}
      var t=parseTable(lines,i,_hereSpec,_willWrap,_dgE);
      if(!t){
        /* 列数与 r 项数不符、合计≠100、生效列合计>85 —— 整组作废：
           规格行按原文露出，表格按原样渲染（fail-closed，不猜不补） */
        _dgE(i,'D408','@@ table 未生效：列数与表格不符，或百分比合计不合规');
        if(_hereSpec&&_hereSpec.raw){html+='<p>'+parseInline(_hereSpec.raw)+'</p>';}
        t=parseTable(lines,i,null,_willWrap,_dgE);
      }
      var _tb=t[0];
      if(pendCap&&pendCap.at===i){_tb=_wrapTabCap(_tb,pendCap,t[2]);}
      pendCap=null;pendTab=null;
      html+=_tb;i=t[1];curInd=0;continue;
    }
    if(/^[ ]*([-+]|[0-9]+\.)[ ]+/.test(line)){
      var ind=/^([ ]*)([-+]|[0-9]+\.)/.exec(line)[1].length;
      var lst=parseList(lines,i,ind,olSeq);
      html+=lst[0];i=lst[1];olSeq=lst[2];curInd=IPX.li;continue;
    }
    var para=[];
    while(i<lines.length && !/^[ ]*$/.test(lines[i]) && !_fenceLen(lines[i]) && !/^(#{1,6})[ ]+/.test(lines[i]) && !/^[ ]*>/.test(lines[i]) && !/^[ ]*([-+]|[0-9]+\.)[ ]+/.test(lines[i]) && !/^[ ]{0,3}<{3,}[ ]*$/.test(lines[i])
      /* v2.13.2 @@ 家族块（begin/end/caption/blank/meta）紧贴上一行文字时同样终断
         段落——否则"必须独占一行"的块被段落收集器整条吞进 <p>，标记原样
         露出（@@ blank{1} 紧贴正文即中此招）。行内 @@ color / @@ MDE 不在此列
         （它们是真行内语法，本来就可以混在文字里）。 */
      && !/^[ ]{0,3}@@\s*(begin|end|caption|blank|meta)\b/.test(lines[i])
      && !(lines[i].indexOf('|')>=0 && i+1<lines.length && _tabSepOk(lines[i+1]))
      /* v2.6：未闭合的 MDE 表格起始行（@@ MDE_x:2(2x2){ 后无 }）终断
         段落收集——否则连续数据点行把表格语法吞进段落漏成明文 */
      && !(/^@@ MDE(_{1,2})?[\w\u4e00-\u9fff.-]*(:[23])?(\([^()]*\))?\{/.test(lines[i]) && lines[i].indexOf('}')<0)){
      para.push(lines[i]);i++;
    }
    /* 上面守卫可能在首行就把本行判死（未闭合的 @@ MDE…{ 起始行）→ para 为空且 i
       未推进；若照旧输出空 <p> 并回到循环，就会永远停在同一行（主线程死锁 = 打开
       文件即卡死，文末未闭合数据点必中）。这里保证每轮至少吃掉一行，该行按普通
       文本 fail-closed 渲染。 */
    if(!para.length){
      para.push(lines[i]);i++;
      /* v2.22.0 行尾兜底：@@ 方言前缀行没被任何分支接管＝未生效（fail-closed
         按普通文本渲染）。分支内已上报过的行（_dgHit）不重复报。 */
      if(!_dgHit&&/^[ ]{0,3}@@/.test(para[0])){
        var _dgT=(para[0].match(/^[ ]{0,3}@@\s*(begin|end|caption|blank|meta|MDE)/)||[])[1]||'';
        if(_dgT==='end')_dgE(i-1,'D401','孤 @@ end：前面没有打开的对应 begin 块（检查家族名与配对）');
        else if(_dgT==='begin')_dgE(i-1,'D402','@@ begin 未生效：家族名／参数／嵌套位置有误（fill 分栏／full 独占页／page 页区／color 着色）');
        else if(_dgT==='caption')_dgE(i-1,'D403','@@ caption 未生效：其后必须紧跟表格（下一行表体、再下一行分隔行）');
        else if(_dgT==='blank')_dgE(i-1,'D404','@@ blank 未生效：须独占一行，写 break（就地断页）或正数 n（0.1~50 行空白）');
        else if(_dgT==='meta')_dgE(i-1,'D406','@@ meta 未生效：须独占一行、不带任何参数');
        else _dgE(i-1,'D405','以 @@ 开头但不是有效方言指令，按普通文本渲染','warn');
      }
    }
    var _pd=parseInline(para.join('\n'));
    var _fg=_asFigure(_pd);
    html+=_fg?_fg:('<p>'+_pd.replace(/\n/g,'<br>')+'</p>');
    curInd=IPX.p;
  }
  return html;
}
/*PARSER_END*/
  /* ===== 抽取结束 ===== */
  return {
    parseMarkdown: parseMarkdown,
    parseInline: parseInline,
    parseList: parseList,
    parseTable: parseTable,
    parseFenceLang: parseFenceLang,
    splitRow: splitRow,
    escapeHtml: escapeHtml,
    escAttr: escAttr,
    sanitizeUrl: sanitizeUrl
  };
}));
