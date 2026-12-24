// 生成只读查看器表格夹具：sample.xlsx / sample.xls / sample.xlsb / sample.ods / sample.csv
// 用随包分发的 SheetJS（viewers/xlsx.full.min.js）写文件，保证与查看器同版本同口径。
const fs = require('fs');
const path = require('path');
const XLSX = require('./viewers/xlsx.full.min.js');
const OUT = path.join(__dirname, '_test_ro_fixtures');
if (!fs.existsSync(OUT)) fs.mkdirSync(OUT, { recursive: true });

function writeBook(wb, bookType, name) {
  // 这份是浏览器构建：没有 fs 绑定，自己取 buffer 落盘
  const buf = XLSX.write(wb, { type: 'buffer', bookType: bookType });
  fs.writeFileSync(path.join(OUT, name), Buffer.from(buf));
}

// 表 1：合并单元格 A1:B1 标题 + 数据（值 / 公式 / 数字）
const aoa1 = [
  ['标题合并', null, '备注'],
  ['名称', '数量', '单价'],
  ['苹果', 12, 3.5],
  ['香蕉', 7, 2],
];
const ws1 = XLSX.utils.aoa_to_sheet(aoa1);
ws1['!merges'] = [{ s: { r: 0, c: 0 }, e: { r: 0, c: 1 } }];
ws1['!cols'] = [{ wch: 14 }, { wch: 8 }, { wch: 10 }];
// 加一个公式单元格：显示计算值（w）而不是公式串
ws1['C5'] = { t: 'n', f: 'SUM(B3:B4)', v: 19, w: '19' };
ws1['!ref'] = 'A1:C5';

// 表 2：简短两列
const aoa2 = [
  ['第二表', '值'],
  ['A', 1],
  ['B', 2],
];
const ws2 = XLSX.utils.aoa_to_sheet(aoa2);

const wb = XLSX.utils.book_new();
XLSX.utils.book_append_sheet(wb, ws1, '数据');
XLSX.utils.book_append_sheet(wb, ws2, '第二表');

writeBook(wb, 'xlsx', 'sample.xlsx');
writeBook(wb, 'biff8', 'sample.xls');
writeBook(wb, 'xlsb', 'sample.xlsb');
writeBook(wb, 'ods', 'sample.ods');

// CSV：分号分隔 + 引号内含分号 + UTF-8 BOM
const csv = '\uFEFF名称;备注\r\n苹果;"含分号; 的备注"\r\n香蕉;普通\r\n';
require('fs').writeFileSync(path.join(OUT, 'sample.csv'), csv, 'utf8');
console.log('sheets ->', OUT);
