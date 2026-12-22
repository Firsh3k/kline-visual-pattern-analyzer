/**
 * FIR-53 技术辅助卡片日K/指标图 —— 直接跑实际部署的 V4 页面脚本。
 * 夹具由 tests/v6/r67_make_docs.py 用真实行情 fixture + Python Core 生成（含指定分析截止日）。
 *
 * 覆盖：
 *   1. 四张图是否位于各自技术辅助结论卡片内；窗口默认近60根、历史不足按实际、早期锚点自动扩展
 *   2. 冻结行情关键点位/指标读数与同分析 bar、Core 指标序列一致（MACD/量价/RSI+KDJ/BOLL）
 *   3. 顶/底背离共存可切换；量价区间信号（缩量止跌、放量滞涨）；RSI 超卖/上穿30、KDJ 金叉
 *   4. 悬停/点选读数；卡片小图 → 页内放大 → 返回卡片；放大图与小图同一批 bar/同一日期轴
 *   5. 回测截止日图与结论一致；换股不残留旧图/旧标签/旧选中；缺失指标/短历史有明确状态
 *   6. 320/390/桌面宽度标签不越界
 *
 * 运行：node tests/v6/test_v4_tech_charts.js
 */
'use strict';
const assert = require('assert');
const { execFileSync } = require('child_process');
const path = require('path');
const { loadPage, ROOT } = require('./v4_page_harness');

const EXPORTS = [
  'docToV4Data', 'renderAnalysis', 'coreIndicatorsFromDoc',
  'detectMACDDivergence', 'detectVolumeDivergence', 'detectRSIKDJ', 'detectBollinger',
  'buildDivergenceMarkers', 'buildTechSpecs', 'buildTechMacdSpec', 'drawTechChart',
  'techReadout', 'openTechZoom', 'closeTechZoom', 'setTechMacdSide', 'redrawTechCharts', '_pointDetailHtml'
];
const CANVAS_IDS = ['chartFull', 'chart60', 'techChartMacd', 'techChartVol', 'techChartRsi', 'techChartBoll', 'techZoomCanvas'];
const SUFFIX = { macd: 'Macd', vol: 'Vol', rsi: 'Rsi', boll: 'Boll' };
const PY = process.env.PYTHON || 'python3';
const DOCS = JSON.parse(execFileSync(PY, [path.join(ROOT, 'tests', 'v6', 'r67_make_docs.py')],
  { encoding: 'utf8', maxBuffer: 64 * 1024 * 1024 }));

let passed = 0, failed = 0;
async function test(name, fn) {
  try { await fn(); passed++; console.log('  ✓ ' + name); }
  catch (e) { failed++; console.log('  ✗ ' + name + '\n      ' + (e && e.message ? e.message.split('\n').join('\n      ') : e)); }
}
const clone = o => JSON.parse(JSON.stringify(o));

async function render(doc, opts = {}) {
  const p = loadPage({ exports: EXPORTS, canvasIds: CANVAS_IDS });
  if (opts.div) p.sandbox.detectMACDDivergence = () => opts.div;
  if (opts.vol) p.sandbox.detectVolumeDivergence = () => opts.vol;
  const d = opts.doc || doc;
  const data = opts.data || p.x.docToV4Data(d);
  p.x.renderAnalysis({ name: (d && d.name) || (opts.offlineName || '测试'), code: (d && d.code) || '000001', data }, null,
    opts.backtestInfo || null, d ? { doc: d } : null, opts.renderOpts || undefined);
  // 必须在 200ms 健康检查（测试未桩 fetch 会覆盖结果区）前抓住本次渲染的 HTML
  const renderedHtml = String(p.sandbox.document.getElementById('resultArea').innerHTML);
  for (const fn of p.timeouts.splice(0)) await fn();
  return { p, data, doc: d, renderedHtml };
}
function tech(p, key) {
  const suf = SUFFIX[key];
  return {
    canvas: p.sandbox.document.getElementById('techChart' + suf),
    labelsEl: p.sandbox.document.getElementById('techLegend' + suf),
    readout: p.sandbox.document.getElementById('techReadout' + suf),
    status: p.sandbox.document.getElementById('techStatus' + suf),
    title: p.sandbox.document.getElementById('techTitle' + suf),
    actions: p.sandbox.document.getElementById('techActions' + suf)
  };
}
function labels(p, key) { const t = tech(p, key).canvas.__tech; return t ? t.labels.map(l => l.text) : []; }
function assertInside(t, tag) {
  assert.ok(t && t.W > 0 && t.H > 0, `${tag} 未绘制`);
  t.labels.forEach(l => {
    assert.ok(l.w > 0 && l.h > 0, `${tag} 标签宽高无效: ${l.text}`);
    assert.ok(l.x >= 0 && l.y >= 0 && l.x + l.w <= t.W + 0.01 && l.y + l.h <= t.H + 0.01,
      `${tag} 标签越界/截断: "${l.text}" rect=${JSON.stringify(l)} W=${t.W} H=${t.H}`);
  });
}

(async () => {
  console.log('FIR-53 技术辅助日K/指标图（V4 页面）');

  await test('四张图位于各自技术辅助结论卡片内（结论/说明之后）', async () => {
    const { renderedHtml: fullHtml } = await render(DOCS.hs_002959);
    const techStart = fullHtml.indexOf('<!-- 技术辅助：只描述观察结果');
    assert.ok(techStart >= 0, '页面缺少技术辅助区块');
    const html = fullHtml.slice(techStart);
    const order = ['MACD 背离（技术辅助）', 'techBoxMacd', '量价背离（技术辅助）', 'techBoxVol',
      'RSI + KDJ（技术辅助）', 'techBoxRsi', '布林带（BOLL · 技术辅助）', 'techBoxBoll'];
    const idxs = order.map(s => html.indexOf(s));
    idxs.forEach((i, k) => assert.ok(i >= 0, `页面缺少 ${order[k]}`));
    for (let k = 0; k < idxs.length - 1; k++) assert.ok(idxs[k] < idxs[k + 1], `顺序错误：${order[k]} 应在 ${order[k + 1]} 之前`);
    // MACD 卡片里图在背离点说明/结论之后
    const macdStart = html.indexOf('MACD 背离（技术辅助）'), macdEnd = html.indexOf('量价背离（技术辅助）');
    const card = html.slice(macdStart, macdEnd);
    assert.ok(card.indexOf('techBoxMacd') > card.indexOf('底背离点：'), '图应在 MACD 结论/点位说明之后');
    assert.ok(card.indexOf('id="techChartMacd"') > card.indexOf('techBoxMacd'), '应含紧凑日K/指标 canvas');
    assert.ok(card.includes('class="tech-canvas"'), 'canvas 使用紧凑小图样式');
  });

  await test('002959 底背离：两处锚点日期/价格/DIF/MACD柱与同分析序列一致，默认近60根', async () => {
    const { p, data, doc } = await render(DOCS.hs_002959);
    const ind = p.x.coreIndicatorsFromDoc(doc);
    const div = p.x.detectMACDDivergence(data, ind);
    assert.strictEqual(div.bottomDivergence, 82, '底背离分值应保持原口径 82');
    const t = tech(p, 'macd');
    const ts = t.canvas.__tech;
    assert.strictEqual(ts.startIdx, 190, '默认近60根');
    assert.strictEqual(ts.endIdx, 250);
    assert.ok(t.title.textContent.includes('近60根') && t.title.textContent.includes('截止 2026-12-10'));
    const l = labels(p, 'macd');
    const p1 = div.bottomPoints[0], p2 = div.bottomPoints[1];
    assert.strictEqual(p1.idx, 230); assert.strictEqual(p2.idx, 236);
    assert.strictEqual(data[p1.idx].date, '2026-11-13');
    assert.strictEqual(data[p2.idx].date, '2026-11-23');
    [p1, p2].forEach((pt, i) => {
      const dt = String(data[pt.idx].date).slice(5);
      const expectPrice = `${Number(pt.price).toFixed(2)}`;
      assert.ok(l.some(x => x.includes(`底背${i + 1}`) && x.includes(dt) && x.includes(expectPrice)),
        `缺价格锚点标签 ${i + 1}：${l.join(' | ')}`);
      const bar = data[pt.idx];
      assert.ok(Math.abs(pt.price - bar.low) < 1e-9, `背离低点应取当日 low`);
      assert.ok(l.some(x => x === `DIF ${pt.dif.toFixed(2)}`), `缺 DIF 读数 ${pt.dif}`);
      assert.ok(l.some(x => x === `MACD柱 ${pt.macd.toFixed(2)}`), `缺 MACD柱 读数 ${pt.macd}`);
    });
    // 点选/悬停读数与同 bar / 指标序列一致
    const ro = p.x.techReadout('macd', p1.idx);
    [data[p1.idx].open.toFixed(2), data[p1.idx].high.toFixed(2), data[p1.idx].low.toFixed(2),
      data[p1.idx].close.toFixed(2), String(Math.round(data[p1.idx].volume)),
      p1.dif.toFixed(4), ind.dea[p1.idx].toFixed(4), p1.macd.toFixed(4)].forEach(v => {
        assert.ok(ro.includes(v), `读数缺少 ${v}: ${ro}`);
      });
    // 模拟悬停更新 DOM 读数
    const x = ts.padL + (p1.idx - ts.startIdx + 0.5) * ts.plotW / (ts.endIdx - ts.startIdx);
    t.canvas.onpointermove({ clientX: x });
    assert.ok(t.readout.textContent.includes('2026-11-13') && t.readout.textContent.includes(p1.dif.toFixed(4)), '悬停必须更新日期与指标读数');
  });

  await test('MACD 顶/底背离共存：可切换显示对应一对点；早于近60根的锚点自动扩展', async () => {
    const doc = DOCS.hs_002959;
    const pre = await render(doc);
    const ind = pre.p.x.coreIndicatorsFromDoc(doc);
    const data = pre.data;
    // 真实指标序列中的早期顶背离锚点：idx 15(2025-12-22) → 46(2026-02-05)，仅 MACD柱未跟随
    assert.ok(data[46].high > data[15].high * 1.01 && ind.macd[46] < ind.macd[15] && !(ind.dif[46] < ind.dif[15]));
    const realBottom = pre.p.x.detectMACDDivergence(data, ind).bottomPoints;
    const div = {
      topDivergence: 35, bottomDivergence: 82,
      topPoints: [
        { idx: 15, price: data[15].high, dif: ind.dif[15], macd: ind.macd[15] },
        { idx: 46, price: data[46].high, dif: ind.dif[46], macd: ind.macd[46] }
      ],
      bottomPoints: realBottom, detail: '顶底同时存在（测试夹具：复用真实指标锚点）'
    };
    const { p } = await render(doc, { div });
    const ts = tech(p, 'macd').canvas.__tech;
    assert.strictEqual(ts.startIdx, 13, '应向前扩展覆盖 idx 15 的早期锚点（留 2 根上下文）');
    assert.ok(tech(p, 'macd').title.textContent.includes('自动扩展'), '标题需标明自动扩展');
    let l = labels(p, 'macd');
    assert.ok(l.some(x => x.includes('顶背1') && x.includes('12-22') && x.includes('42.77')), '顶背离1标签');
    assert.ok(l.some(x => x.includes('顶背2') && x.includes('02-05') && x.includes('44.40')), '顶背离2标签');
    assert.ok(l.includes(`MACD柱 ${ind.macd[15].toFixed(2)}`) && l.includes(`MACD柱 ${ind.macd[46].toFixed(2)}`), '仅 MACD柱 背离应只标柱');
    assert.ok(!l.some(x => x.includes('底背')), '默认顶背离不应混入底背离标签');
    assert.ok(tech(p, 'macd').actions.innerHTML.includes('顶背离') && tech(p, 'macd').actions.innerHTML.includes('底背离'), '两侧都存在时应可切换');
    // 切到底背离
    p.x.setTechMacdSide('bottom');
    l = labels(p, 'macd');
    assert.ok(l.some(x => x.includes('底背1') && x.includes('11-13') && x.includes('32.35')));
    assert.ok(l.some(x => x.includes('底背2') && x.includes('11-23') && x.includes('31.61')));
    assert.ok(!l.some(x => x.includes('顶背')), '切到底背离后不残留顶背离标签');
    // 放大后仍可切换，且放大图与小图同一批 bar
    p.x.openTechZoom('macd');
    const zc = p.sandbox.document.getElementById('techZoomCanvas');
    assert.strictEqual(zc.__tech.startIdx, ts.startIdx); assert.strictEqual(zc.__tech.endIdx, ts.endIdx);
    assert.strictEqual(zc.__tech.zoomed, true);
    assert.ok(zc.__tech.labels.some(x => x.text.includes('背离低点2') && x.text.includes('11-23') && x.text.includes('31.61')), '放大层应显示底背离点');
    p.x.setTechMacdSide('top');
    assert.ok(zc.__tech.labels.some(x => x.text.includes('背离高点2') && x.text.includes('02-05') && x.text.includes('44.40')), '放大层切换后应显示顶背离点');
    p.x.setTechMacdSide('bottom');
  });

  await test('量价：002594 as_of 2026-08-24 底部量价背离 + 缩量止跌，区间/观察日与判定索引一致', async () => {
    const doc = DOCS.vol_002594_asof_20260824;
    const { p, data } = await render(doc);
    const ind = p.x.coreIndicatorsFromDoc(doc);
    const vd = p.x.detectVolumeDivergence(data, ind);
    assert.strictEqual(vd.bottomVolumeDivergence, 42);
    assert.strictEqual(vd.shrinkStop, 55);
    assert.strictEqual(data[vd.compareIdx].date, '2026-08-17');
    assert.strictEqual(data[vd.observeIdx].date, '2026-08-24');
    assert.ok(data[vd.low20Idx].date === '2026-08-19' && data[vd.low20Idx].low === 88.44);
    const l = labels(p, 'vol');
    assert.ok(l.some(x => x.includes('20日低') && x.includes('08-19') && x.includes('88.44')), `底部量价背离应标近20日低点：${l}`);
    assert.ok(l.some(x => x.includes('缩量止跌') && x.includes('08-17~08-24') && x.includes('+0.9%')), `应标比较区间：${l}`);
    assert.ok(l.some(x => x.includes('观察日 08-24')));
    const ro = p.x.techReadout('vol', vd.observeIdx);
    assert.ok(ro.includes(ind.vma5[vd.observeIdx].toFixed(2)) && ro.includes(ind.vma20[vd.observeIdx].toFixed(2)), '读数应含 VMA5/VMA20');
  });

  await test('量价：002436 as_of 2026-07-15 仅底部量价背离，标最近20日低点并保留窗口', async () => {
    const doc = DOCS.vol_002436_asof_20260715;
    const { p, data } = await render(doc);
    const ind = p.x.coreIndicatorsFromDoc(doc);
    const vd = p.x.detectVolumeDivergence(data, ind);
    assert.strictEqual(vd.bottomVolumeDivergence, 32);
    assert.strictEqual(vd.shrinkStop, 0);
    assert.strictEqual(data[vd.low20Idx].date, '2026-07-14');
    assert.strictEqual(data[vd.low20Idx].low, 38.05);
    const l = labels(p, 'vol');
    assert.ok(l.some(x => x.includes('20日低') && x.includes('07-14') && x.includes('38.05')), l.join(' | '));
    assert.ok(!l.some(x => x.includes('缩量止跌') || x.includes('放量滞涨')), '无区间信号时不应画区间标签');
    const ts = tech(p, 'vol').canvas.__tech;
    assert.strictEqual(ts.startIdx, 133); assert.strictEqual(ts.endIdx, 193);
    // RSI 同截止日为超卖（复用到 RSI 卡片）
    const rk = p.x.detectRSIKDJ(data, ind);
    assert.strictEqual(rk.rsiEvent, 'oversold');
    const rl = labels(p, 'rsi');
    assert.ok(rl.some(x => x.includes('RSI超卖') && x.includes('27.8')), rl.join(' | '));
  });

  await test('量价：放量滞涨受控判断（复用区间标注通道）', async () => {
    const doc = DOCS.vol_002594_asof_20260824;
    const pre = await render(doc);
    const data = pre.data;
    const last = data.length - 1;
    const hiIdx = pre.p.x.detectVolumeDivergence(data, pre.p.x.coreIndicatorsFromDoc(doc)).high20Idx;
    const volMock = {
      topVolumeDivergence: 0, bottomVolumeDivergence: 0, volumeStagnation: 60, shrinkStop: 0,
      detail: '放量滞涨（受控）', observeIdx: last, compareIdx: last - 5, high20Idx: hiIdx, low20Idx: null,
      v5StartIdx: last - 4, v20StartIdx: last - 19, recentHigh: data[hiIdx].high, recentLow: 0, priceChange5: 0.012
    };
    const { p } = await render(doc, { vol: volMock });
    const l = labels(p, 'vol');
    assert.ok(l.some(x => x.includes('放量滞涨') && x.includes('08-17~08-24') && x.includes('+1.2%')), l.join(' | '));
    assert.ok(l.some(x => x.includes('观察日 08-24')));
  });

  await test('RSI+KDJ：002594 as_of 2026-09-14 上穿30 + KDJ金叉，标注日期与指标读数一致', async () => {
    const doc = DOCS.rsi_002594_asof_20260914;
    const { p, data } = await render(doc);
    const ind = p.x.coreIndicatorsFromDoc(doc);
    const rk = p.x.detectRSIKDJ(data, ind);
    assert.strictEqual(rk.rsi, '30.5'); assert.strictEqual(rk.k, '22.2'); assert.strictEqual(rk.d, '16.3');
    assert.strictEqual(rk.rsiCross, 'up30'); assert.strictEqual(rk.kdjCross, 'golden');
    assert.ok(ind.rsi[rk.prevIdx] < 30 && ind.rsi[rk.observeIdx] >= 30);
    assert.ok(ind.kdj_k[rk.prevIdx] <= ind.kdj_d[rk.prevIdx] && ind.kdj_k[rk.observeIdx] > ind.kdj_d[rk.observeIdx]);
    const l = labels(p, 'rsi');
    assert.ok(l.some(x => x.includes('RSI上穿30') && x.includes('30.5')), l.join(' | '));
    assert.ok(l.some(x => x.includes('KDJ金叉') && x.includes('09-14') && x.includes('K22.2')), l.join(' | '));
    assert.ok(l.some(x => x.includes('观察日 09-14')));
    const ro = p.x.techReadout('rsi', rk.observeIdx);
    [data[rk.observeIdx].date, ind.rsi[rk.observeIdx].toFixed(2), ind.kdj_k[rk.observeIdx].toFixed(2),
      ind.kdj_d[rk.observeIdx].toFixed(2), ind.kdj_j[rk.observeIdx].toFixed(2)].forEach(v => assert.ok(ro.includes(v), `RSI 读数缺 ${v}: ${ro}`));
  });

  await test('布林带：002436 as_of 2026-10-13 收口区段与上下中轨价格一致', async () => {
    const doc = DOCS.base_002436;
    const { p, data } = await render(doc);
    const ind = p.x.coreIndicatorsFromDoc(doc);
    const bl = p.x.detectBollinger(data, ind);
    assert.strictEqual(bl.isSqueeze, true); assert.strictEqual(bl.width, '24.81'); assert.strictEqual(bl.widthPercentile, '8');
    assert.deepStrictEqual(JSON.parse(JSON.stringify(bl.squeezeZone)), { startIdx: 246, endIdx: 249 });
    assert.strictEqual(data[246].date, '2026-10-08'); assert.strictEqual(data[249].date, '2026-10-13');
    assert.strictEqual(bl.up, '46.03'); assert.strictEqual(bl.mid, '40.95'); assert.strictEqual(bl.low, '35.87');
    const l = labels(p, 'boll');
    assert.ok(l.some(x => x.includes('上46.03')) && l.some(x => x.includes('中40.95')) && l.some(x => x.includes('下35.87')), l.join(' | '));
    assert.ok(l.some(x => x.includes('收窄') && x.includes('10-08~10-13') && x.includes('4日')), l.join(' | '));
    const ro = p.x.techReadout('boll', 249);
    ['46.03', '40.95', '35.87', '24.81', data[249].close.toFixed(2), String(Math.round(data[249].volume))].forEach(v => assert.ok(ro.includes(v), `BOLL 读数缺 ${v}: ${ro}`));
  });

  await test('布林带：002594 as_of 2026-09-29 跌破下轨，标注收盘与下轨位置', async () => {
    const doc = DOCS.hs_002594;
    const { p, data } = await render(doc);
    const ind = p.x.coreIndicatorsFromDoc(doc);
    const bl = p.x.detectBollinger(data, ind);
    assert.strictEqual(bl.breakDown, true); assert.strictEqual(bl.isSqueeze, false);
    assert.strictEqual(bl.low, '82.13'); assert.strictEqual(data[data.length - 1].close, 82.02);
    const l = labels(p, 'boll');
    assert.ok(l.includes('收82.02<下轨82.13'), l.join(' | '));
    assert.ok(l.some(x => x.includes('观察日 09-29')), l.join(' | '));
  });

  await test('卡片小图 → 在本页放大 → 返回卡片；放大图复用同一批 bar 与日期轴', async () => {
    const { p, data } = await render(DOCS.rsi_002594_asof_20260914);
    const mini = tech(p, 'rsi').canvas;
    const mt = mini.__tech;
    const target = mt.startIdx + 20;
    const x = mt.padL + (target - mt.startIdx + 0.5) * mt.plotW / (mt.endIdx - mt.startIdx);
    mini.onclick({ clientX: x });
    const overlay = p.sandbox.document.getElementById('techZoomOverlay');
    assert.strictEqual(overlay.style.display, 'flex', '点击小图应在本页打开放大层');
    assert.strictEqual(p.sandbox.document.body.style.overflow, 'hidden');
    assert.ok(p.sandbox.document.getElementById('techZoomTitle').textContent.includes('RSI + KDJ'));
    assert.ok(p.sandbox.document.getElementById('techZoomSub').textContent.includes('2026-09-14'));
    const zc = p.sandbox.document.getElementById('techZoomCanvas');
    assert.strictEqual(zc.__tech.zoomed, true);
    assert.strictEqual(zc.__tech.startIdx, mt.startIdx); assert.strictEqual(zc.__tech.endIdx, mt.endIdx);
    assert.ok(zc.__tech.labels.some(l => l.text.includes('KDJ金叉') && l.text.includes('K22.2')), '放大图应有更完整标签');
    assert.equal(zc.__tech.H > mt.H, true, '放大图应更高');
    assert.ok(p.sandbox.document.getElementById('techZoomReadout').textContent.includes(data[target].date), '打开时默认读数停在点选日');
    // 放大层悬停另一日
    const target2 = mt.endIdx - 3;
    const x2 = zc.__tech.padL + (target2 - zc.__tech.startIdx + 0.5) * zc.__tech.plotW / (zc.__tech.endIdx - zc.__tech.startIdx);
    zc.onpointermove({ clientX: x2 });
    assert.ok(p.sandbox.document.getElementById('techZoomReadout').textContent.includes(data[target2].date));
    // 返回卡片
    p.x.closeTechZoom();
    assert.strictEqual(overlay.style.display, 'none');
    assert.strictEqual(p.sandbox.document.body.style.overflow, '');
    assert.ok(p.sandbox.document.getElementById('techBoxRsi'), '返回后原卡片仍在');
    // 返回后再次点另外一张卡片可正常打开
    p.sandbox.openTechZoom('boll');
    assert.ok(p.sandbox.document.getElementById('techZoomTitle').textContent.includes('布林带'));
    p.x.closeTechZoom();
  });

  await test('回测截止日：四张图末根 K / 标题与卡片数据截止日一致', async () => {
    const doc = DOCS.bt_002436_asof_20260930;
    const bt = { date: doc.as_of, btClose: 40.94, latestClose: 42.0, latestDate: '2026-10-13', returnPct: 2.59,
      maxPrice: 43, maxPct: '5.00', minPrice: 39, minPct: '-4.00' };
    const { p, data } = await render(doc, { backtestInfo: bt });
    assert.strictEqual(data[data.length - 1].date, doc.as_of);
    assert.strictEqual(doc.as_of, '2026-09-30');
    for (const key of ['macd', 'vol', 'rsi', 'boll']) {
      const t = tech(p, key);
      assert.ok(t.title.textContent.includes('回测截止 2026-09-30'), `${key} 标题应显示回测截止日：${t.title.textContent}`);
      assert.strictEqual(t.canvas.__tech.endIdx, data.length);
      const ro = p.x.techReadout(key, data.length - 1);
      assert.ok(ro.startsWith('2026-09-30 '), `${key} 末根读数应为回测截止日：${ro}`);
      assert.ok(!ro.includes('2026-10-13'), '不得混入截止日之后的行情');
    }
  });

  await test('换股后不残留旧图/旧标签/旧选中/放大层', async () => {
    const first = await render(DOCS.hs_002959);
    first.p.x.openTechZoom('macd');
    assert.strictEqual(first.p.sandbox.document.getElementById('techZoomOverlay').style.display, 'flex');
    const p = first.p;
    const data2 = p.x.docToV4Data(DOCS.base_002436);
    p.x.renderAnalysis({ name: DOCS.base_002436.name, code: DOCS.base_002436.code, data: data2 }, null, null, { doc: DOCS.base_002436 });
    const newHtml = String(p.sandbox.document.getElementById('resultArea').innerHTML);
    for (const fn of p.timeouts.splice(0)) await fn();
    assert.strictEqual(p.sandbox.document.getElementById('techZoomOverlay').style.display, 'none', '换股应关闭旧放大层');
    assert.strictEqual(labels(p, 'macd').length, 0, '新股票无背离时不应残留旧标签');
    for (const key of ['macd', 'vol', 'rsi', 'boll']) {
      const ts = tech(p, key).canvas.__tech;
      assert.strictEqual(ts.endIdx, 250);
      assert.ok(tech(p, key).readout.textContent.includes('2026-10-13'), `${key} 读数应切到新股票末日`);
      assert.ok(tech(p, key).title.textContent.includes('2026-10-13'));
    }
    assert.ok(newHtml.includes('未检测到明显背离'));
    // 新股票仍可继续操作（打开放大）
    p.sandbox.openTechZoom('macd');
    assert.strictEqual(p.sandbox.document.getElementById('techZoomOverlay').style.display, 'flex');
    p.x.closeTechZoom();
  });

  await test('历史不足 60 根按实际展示；RSI/BOLL 历史不足与指标缺失显示明确状态', async () => {
    const pre = await render(DOCS.base_002436);
    const all = pre.p.x.docToV4Data(DOCS.base_002436);
    const short = all.slice(-40).map(x => ({ ...x }));
    const { p } = await render(null, { data: short, doc: null, offlineName: '短历史' });
    for (const key of ['macd', 'vol', 'rsi', 'boll']) {
      const ts = tech(p, key).canvas.__tech;
      assert.strictEqual(ts.startIdx, 0, `${key} 短历史从 0 开始`);
      assert.strictEqual(ts.endIdx, 40);
      assert.ok(tech(p, key).title.textContent.includes('近40根'), `${key} 标题应为近40根`);
      assert.ok(!tech(p, key).title.textContent.includes('自动扩展'));
    }
    const ten = all.slice(-10).map(x => ({ ...x }));
    const r2 = await render(null, { data: ten, doc: null, offlineName: '更短历史' });
    assert.ok(tech(r2.p, 'rsi').status.textContent.includes('历史不足 14 根'));
    assert.ok(tech(r2.p, 'boll').status.textContent.includes('历史不足 20 根'));
    assert.ok(tech(r2.p, 'vol').status.textContent.includes('均量数据缺失'));
    // 指标序列缺失：MACD 全 null（复用 doc 克隆）
    const bad = clone(DOCS.hs_002959);
    const series = bad.core.indicators.series;
    series.dif = series.dif.map(() => null);
    series.dea = series.dea.map(() => null);
    series.macd = series.macd.map(() => null);
    const r3 = await render(bad);
    assert.ok(tech(r3.p, 'macd').status.textContent.includes('MACD 指标序列缺失'), tech(r3.p, 'macd').status.textContent);
    assert.strictEqual(labels(r3.p, 'macd').length, 0);
    assert.ok(tech(r3.p, 'macd').canvas.__tech, '缺指标仍应绘出日K并保持页面可用');
    // 均量序列缺失
    const badVol = clone(DOCS.base_002436);
    badVol.core.indicators.series.vma5 = badVol.core.indicators.series.vma5.map(() => null);
    badVol.core.indicators.series.vma20 = badVol.core.indicators.series.vma20.map(() => null);
    const r4 = await render(badVol);
    assert.ok(tech(r4.p, 'vol').status.textContent.includes('均量数据缺失'), tech(r4.p, 'vol').status.textContent);
    assert.ok(tech(r4.p, 'vol').canvas.__tech, '缺均量线仍应绘出成交量柱');
  });

  await test('缺值保护：RSI/KDJ/BOLL 末根任一字段为 null，结论生成不抛错且保留日K与缺失说明', async () => {
    for (const field of ['rsi', 'kdj_k', 'kdj_d', 'kdj_j']) {
      const bad = clone(DOCS.rsi_002594_asof_20260914);
      const series = bad.core.indicators.series;
      series[field][series[field].length - 1] = null;
      const { p, data } = await render(bad);
      const ind = p.x.coreIndicatorsFromDoc(bad);
      const rk = p.x.detectRSIKDJ(data, ind);
      assert.strictEqual(rk.missing, true, `${field} 缺值应标记 missing`);
      assert.strictEqual(rk.rsi, '—');
      const st = tech(p, 'rsi');
      assert.ok(st.status.textContent.includes('RSI/KDJ 指标序列缺失'), `${field}: ${st.status.textContent}`);
      assert.ok(st.canvas.__tech && st.canvas.__tech.W > 0, `${field} 缺值仍应绘出日K`);
      assert.ok(!String(p.sandbox.document.getElementById('resultArea').innerHTML).includes('NaN'), `${field} 不应渲染 NaN`);
    }
    for (const field of ['boll_up', 'boll_mid', 'boll_low', 'boll_width']) {
      const bad = clone(DOCS.base_002436);
      const series = bad.core.indicators.series;
      series[field][series[field].length - 1] = null;
      const { p, data } = await render(bad);
      const ind = p.x.coreIndicatorsFromDoc(bad);
      const bl = p.x.detectBollinger(data, ind);
      assert.strictEqual(bl.missing, true, `${field} 缺值应标记 missing`);
      assert.strictEqual(bl.low, '—');
      const st = tech(p, 'boll');
      assert.ok(st.status.textContent.includes('布林带指标序列缺失'), `${field}: ${st.status.textContent}`);
      assert.ok(st.canvas.__tech && st.canvas.__tech.W > 0, `${field} 缺值仍应绘出日K`);
      assert.strictEqual(st.canvas.__tech.squeezeZone, undefined, '缺值不得残留收口高亮');
      assert.ok(!String(p.sandbox.document.getElementById('resultArea').innerHTML).includes('NaN'), `${field} 不应渲染 NaN`);
    }
  });

  await test('缺值保护：KDJ 前一日 K 或 D 缺失不得推断金叉/死叉', async () => {
    const base = await render(DOCS.rsi_002594_asof_20260914);
    const last = base.data.length - 1;
    const cases = [
      { name: '前一日 K 缺失（金叉场景）', prev: { k: null, d: 40 }, cur: { rsi: 25, k: 35, d: 30, j: 45 }, forbidden: '超卖区回升（观察）', expectSignal: '弱势区域（观察）' },
      { name: '前一日 D 缺失（金叉场景）', prev: { k: 20, d: null }, cur: { rsi: 25, k: 35, d: 30, j: 45 }, forbidden: '超卖区回升（观察）', expectSignal: '弱势区域（观察）' },
      { name: '前一日 K 缺失（死叉场景）', prev: { k: null, d: 70 }, cur: { rsi: 75, k: 60, d: 80, j: 30 }, forbidden: '超买区转弱（观察）', expectSignal: '中性（观察）' },
      { name: '前一日 D 缺失（死叉场景）', prev: { k: 85, d: null }, cur: { rsi: 75, k: 60, d: 80, j: 30 }, forbidden: '超买区转弱（观察）', expectSignal: '中性（观察）' }
    ];
    for (const c of cases) {
      const bad = clone(DOCS.rsi_002594_asof_20260914);
      const sr = bad.core.indicators.series;
      sr.kdj_k[last - 1] = c.prev.k; sr.kdj_d[last - 1] = c.prev.d;
      sr.rsi[last] = c.cur.rsi; sr.kdj_k[last] = c.cur.k; sr.kdj_d[last] = c.cur.d; sr.kdj_j[last] = c.cur.j;
      const { p, data } = await render(bad);
      const ind = p.x.coreIndicatorsFromDoc(bad);
      const rk = p.x.detectRSIKDJ(data, ind);
      assert.strictEqual(rk.missing, false, `${c.name}: 末根有效不应判 missing`);
      assert.strictEqual(rk.kdjGolden, false, `${c.name}: 不得误报金叉`);
      assert.strictEqual(rk.kdjDeath, false, `${c.name}: 不得误报死叉`);
      assert.strictEqual(rk.kdjCross, null, `${c.name}: 不得生成 KDJ 交叉标记`);
      assert.strictEqual(rk.signal, c.expectSignal, `${c.name}: 结论不应因缺值改变`);
      assert.ok(!rk.detail.includes('KDJ金叉') && !rk.detail.includes('KDJ死叉'), `${c.name}: 说明不得写交叉`);
      assert.strictEqual(rk.bottomSignal || rk.topSignal, false, `${c.name}: 不应误报超卖回升/超买转弱`);
      const l = labels(p, 'rsi');
      assert.ok(!l.some(x => x.includes('KDJ金叉') || x.includes('KDJ死叉')), `${c.name}: 图上不得标交叉：${l.join(' | ')}`);
      assert.ok(!labels(p, 'rsi').some(x => x.includes(c.forbidden)), `${c.name}: 不得出现 ${c.forbidden}`);
    }
    // 有效前后值仍可正常识别交叉
    const baseInd = base.p.x.coreIndicatorsFromDoc(DOCS.rsi_002594_asof_20260914);
    const real = base.p.x.detectRSIKDJ(base.data, baseInd);
    assert.strictEqual(real.kdjCross, 'golden', '有效前后值仍应识别 KDJ 金叉');
  });

  await test('缺值保护：MACD 背离仅使用两端锚点均有效的指标', async () => {
    const pre = await render(DOCS.hs_002959);
    const baseInd = pre.p.x.coreIndicatorsFromDoc(DOCS.hs_002959);
    const baseDiv = pre.p.x.detectMACDDivergence(pre.data, baseInd);
    assert.strictEqual(baseDiv.bottomDivergence, 82, '基准 002959 底背离分值不变');
    const l1 = baseDiv.bottomPoints[0].idx, l2 = baseDiv.bottomPoints[1].idx;
    const run = async (mut) => {
      const d = clone(DOCS.hs_002959);
      mut(d.core.indicators.series);
      const r = await render(d);
      return { div: r.p.x.detectMACDDivergence(r.data, r.p.x.coreIndicatorsFromDoc(d)), p: r.p, doc: d };
    };
    for (const which of ['first', 'second']) {
      const r = await run(s => {
        s.dif[which === 'first' ? l1 : l2] = null;
        s.macd[l2] = s.macd[l1]; // MACD 柱相同，不应靠缺值 DIF 触发底背离
      });
      assert.strictEqual(r.div.bottomDivergence, 0, `底背离：${which} 锚点 DIF 缺失不得误报`);
      assert.deepStrictEqual(JSON.parse(JSON.stringify(r.div.bottomPoints)), [], `${which} 锚点缺值不应返回背离点`);
      assert.ok(!r.div.detail.includes('底背离'), '缺值不应写底背离说明');
      assert.ok(!labels(r.p, 'macd').some(x => x.includes('底背')), '图上不应标底背离');
    }
    const rNullMacd = await run(s => { s.macd[l2] = null; s.dif[l2] = s.dif[l1]; });
    assert.strictEqual(rNullMacd.div.bottomDivergence, 0, '另一端 MACD 缺失且 DIF 相同，不得误报底背离');
    // DIF 缺失但两端 MACD 柱有效背离：MACD 柱仍可独立参与，且分值有限
    const rMacdOnly = await run(s => { s.dif[l2] = null; });
    assert.ok(rMacdOnly.div.bottomDivergence >= 30 && Number.isFinite(rMacdOnly.div.bottomDivergence), '仅 MACD 柱有效背离应可判定且无 NaN');
    assert.strictEqual(rMacdOnly.div.bottomPoints.length, 2, '有效 MACD 柱背离应保留两锚点');
    // 顶背离受控数据：两高点价格新高、DIF 未新高、MACD 柱相同；任一锚点 DIF 缺失均不得误报
    const mkTop = (mut) => {
      const data = Array.from({ length: 60 }, (_, i) => ({
        date: `2026-01-${String(i + 1).padStart(2, '0')}`, open: 10, low: 9, close: 10, volume: 100,
        high: i < 25 ? 10 - Math.abs(i - 10) * 0.2 : 10 - Math.abs(i - 40) * 0.2
      }));
      data[10].high = 11; data[40].high = 12;
      const ind = { dif: Array(60).fill(0), dea: Array(60).fill(0), macd: Array(60).fill(0) };
      ind.dif[10] = 0.5; ind.dif[40] = 0.4; ind.macd[10] = 0.2; ind.macd[40] = 0.2;
      mut(ind);
      return pre.p.x.detectMACDDivergence(data, ind);
    };
    assert.ok(mkTop(() => {}).topDivergence > 0, '受控有效顶背离基准应识别');
    ['first', 'second'].forEach(which => {
      const div = mkTop(ind => { ind.dif[which === 'first' ? 10 : 40] = null; });
      assert.strictEqual(div.topDivergence, 0, `顶背离：${which} 锚点 DIF 缺失不得误报`);
      assert.deepStrictEqual(JSON.parse(JSON.stringify(div.topPoints)), [], '顶背离缺值不应返回锚点');
    });
    assert.ok(mkTop(ind => { ind.macd[40] = 0.1; }).topDivergence > 0, '两端 MACD 柱有效背离仍可识别');
  });

  await test('MACD 背离展示：图表/卡片/详情复用生效指标，缺失显示 ——', async () => {
    const pre = await render(DOCS.hs_002959);
    const ind = pre.p.x.coreIndicatorsFromDoc(DOCS.hs_002959);
    const baseDiv = pre.p.x.detectMACDDivergence(pre.data, ind);
    const l1 = baseDiv.bottomPoints[0].idx, l2 = baseDiv.bottomPoints[1].idx;
    const cardPointLine = html => {
      const at = html.indexOf('底背离点：');
      assert.ok(at >= 0, '卡片缺少底背离点说明');
      return html.slice(at, html.indexOf('</div>', at));
    };

    // 场景一：第二个锚点 DIF 缺失，MACD 柱仍独立触发有效背离
    const d1 = clone(DOCS.hs_002959);
    d1.core.indicators.series.dif[l2] = null;
    const r1 = await render(d1);
    const div1 = r1.p.x.detectMACDDivergence(r1.data, r1.p.x.coreIndicatorsFromDoc(d1));
    assert.ok(div1.bottomDivergence > 0, 'DIF 缺失但 MACD 柱有效时应保留底背离');
    assert.deepStrictEqual(JSON.parse(JSON.stringify(div1.bottomMarks)), ['macd'], '判定生效指标应只有 MACD 柱');
    const dm1 = r1.p.x.buildDivergenceMarkers(div1, r1.data);
    dm1.groups.bottom.points.forEach(pt => {
      assert.deepStrictEqual(JSON.parse(JSON.stringify(pt.marks)), ['macd'], '图上只应把 MACD 柱标为背离来源');
      assert.ok(pt.desc.includes('MACD柱未跟随') && !pt.desc.includes('DIF'), `说明不得提到缺失 DIF：${pt.desc}`);
    });
    const line1 = cardPointLine(r1.renderedHtml);
    assert.ok(line1.includes('DIF—'), `卡片缺失 DIF 应显示 —：${line1}`);
    assert.ok(!line1.includes('DIF0.00'), `卡片不得把缺失 DIF 显示为 0.00：${line1}`);
    assert.ok(line1.includes(`MACD${ind.macd[l2].toFixed(2)}`), `卡片应展示生效 MACD 柱：${line1}`);
    const l1Labels = labels(r1.p, 'macd');
    assert.ok(l1Labels.includes(`MACD柱 ${ind.macd[l2].toFixed(2)}`), `图上应标 MACD 柱读数：${l1Labels.join(' | ')}`);
    assert.ok(!l1Labels.some(x => x.startsWith('DIF ')), `图上不得标缺失 DIF：${l1Labels.join(' | ')}`);
    const detail1 = r1.p.x._pointDetailHtml(dm1.groups.bottom.points[1]);
    assert.ok(detail1.includes('当日 DIF：<b>—</b>'), `详情 DIF 缺失应显示 —：${detail1}`);
    assert.ok(detail1.includes(`MACD柱：<b>${ind.macd[l2].toFixed(4)}</b>`), `详情应展示生效 MACD 柱：${detail1}`);
    const ro1 = r1.p.x.techReadout('macd', l2);
    assert.ok(ro1.includes('DIF —') && ro1.includes(`MACD柱 ${ind.macd[l2].toFixed(4)}`), `读数缺值应显示 —：${ro1}`);

    // 场景二：第二个锚点 MACD 柱缺失，DIF 仍有效触发底背离
    const d2 = clone(DOCS.hs_002959);
    d2.core.indicators.series.macd[l2] = null;
    const r2 = await render(d2);
    const div2 = r2.p.x.detectMACDDivergence(r2.data, r2.p.x.coreIndicatorsFromDoc(d2));
    assert.strictEqual(div2.bottomDivergence, 82, 'DIF 有效时正常底背离分值保持 82');
    assert.deepStrictEqual(JSON.parse(JSON.stringify(div2.bottomMarks)), ['dif'], '判定生效指标应只有 DIF');
    const dm2 = r2.p.x.buildDivergenceMarkers(div2, r2.data);
    dm2.groups.bottom.points.forEach(pt => {
      assert.deepStrictEqual(JSON.parse(JSON.stringify(pt.marks)), ['dif'], '图上只应把 DIF 标为背离来源');
      assert.ok(pt.desc.includes('DIF未跟随') && !pt.desc.includes('MACD柱'), `说明不得提到缺失 MACD 柱：${pt.desc}`);
    });
    const line2 = cardPointLine(r2.renderedHtml);
    assert.ok(line2.includes(`DIF${ind.dif[l2].toFixed(2)}`), `卡片应展示生效 DIF：${line2}`);
    assert.ok(line2.includes('MACD—'), `卡片缺失 MACD 柱应显示 —：${line2}`);
    assert.ok(!line2.includes('MACD0.00'), `卡片不得把缺失 MACD 柱显示为 0.00：${line2}`);
    const l2Labels = labels(r2.p, 'macd');
    assert.ok(l2Labels.includes(`DIF ${ind.dif[l2].toFixed(2)}`), `图上应标 DIF 读数：${l2Labels.join(' | ')}`);
    assert.ok(!l2Labels.some(x => x.startsWith('MACD柱 ')), `图上不得标缺失 MACD 柱：${l2Labels.join(' | ')}`);
    const detail2 = r2.p.x._pointDetailHtml(dm2.groups.bottom.points[1]);
    assert.ok(detail2.includes(`DIF：<b>${ind.dif[l2].toFixed(4)}</b>`), `详情应展示生效 DIF：${detail2}`);
    assert.ok(detail2.includes('MACD柱：<b>—</b>'), `详情 MACD 柱缺失应显示 —：${detail2}`);
    const ro2 = r2.p.x.techReadout('macd', l2);
    assert.ok(ro2.includes(`DIF ${ind.dif[l2].toFixed(4)}`) && ro2.includes('MACD柱 —'), `读数缺值应显示 —：${ro2}`);
  });

  await test('窄卡片触点坐标：205px 显示宽 / 220px 绘图宽时，点击首尾 K 线日期与 OHLC 正确', async () => {
    const { p, data } = await render(DOCS.hs_002959);
    const c = tech(p, 'macd').canvas;
    c.getBoundingClientRect = () => ({ width: 205, height: 212, left: 0, top: 0 });
    p.x.redrawTechCharts();
    const t = c.__tech;
    assert.strictEqual(t.W, 220, '卡片 205px 时画布按最小 220px 绘制');
    assert.strictEqual(t.endIdx, 250);
    assert.strictEqual(data[t.endIdx - 1].date, '2026-12-10');
    const check = (idx) => {
      const cur = c.__tech;
      const internalX = cur.padL + (idx - cur.startIdx + 0.5) * cur.plotW / (cur.endIdx - cur.startIdx);
      const clientX = internalX * 205 / cur.W;
      c.onclick({ clientX });
      const ro = tech(p, 'macd').readout.textContent;
      p.x.closeTechZoom();
      const d = data[idx];
      const head = `${d.date} 开${d.open.toFixed(2)} 高${d.high.toFixed(2)} 低${d.low.toFixed(2)} 收${d.close.toFixed(2)}`;
      assert.ok(ro.startsWith(head), `第 ${idx} 根读数应为 ${head}，实际 ${ro}`);
    };
    check(t.startIdx);
    check(t.endIdx - 1);
  });

  await test('BOLL 收口区段严格 <25% 分位：恰好等于 25% 分位的前一日不高亮', async () => {
    const pre = await render(DOCS.base_002436);
    const n = 20;
    const data = Array.from({ length: n }, (_, i) => ({ date: `2026-01-${String(i + 1).padStart(2, '0')}`, open: 10, high: 11, low: 9, close: 10, volume: 100 }));
    // 排序后 [1,2,3,4,6,10,12..25]：末日 6 为 20% 分位（收口），前一日 10 恰好 25% 分位（不属于 <25%）
    const widths = [1, 2, 3, 4, ...Array.from({ length: 14 }, (_, i) => 12 + i), 10, 6];
    assert.strictEqual(widths.length, n);
    const ind = { boll_up: Array(n).fill(11), boll_mid: Array(n).fill(10), boll_low: Array(n).fill(9), boll_width: widths };
    const bl = pre.p.x.detectBollinger(data, ind);
    assert.strictEqual(bl.isSqueeze, true);
    assert.strictEqual(bl.widthPercentile, '20');
    assert.strictEqual(bl.widthThreshold, 10);
    assert.deepStrictEqual(JSON.parse(JSON.stringify(bl.squeezeZone)), { startIdx: 19, endIdx: 19 }, '等于 25% 分位的前一日不得纳入收口区段');
  });

  await test('回测取数失败（backtestInfo 为空）时，四图标题仍保留本次请求的回测截止日', async () => {
    const doc = DOCS.bt_002436_asof_20260930;
    const { p, data } = await render(doc, { renderOpts: { backtestDate: doc.as_of } });
    assert.strictEqual(data[data.length - 1].date, '2026-09-30');
    for (const key of ['macd', 'vol', 'rsi', 'boll']) {
      const t = tech(p, key);
      assert.ok(t.title.textContent.includes('回测截止 2026-09-30'), `${key} 标题应保留回测标识：${t.title.textContent}`);
      assert.strictEqual(t.canvas.__tech.endIdx, data.length);
      assert.ok(p.x.techReadout(key, data.length - 1).startsWith('2026-09-30 '));
    }
  });

  await test('320 / 390 / 桌面宽度：标签全部在画布内、不被右边缘截断', async () => {
    const { p } = await render(DOCS.hs_002959);
    for (const width of [272, 342, 800]) {
      for (const key of ['macd', 'vol', 'rsi', 'boll']) {
        const c = tech(p, key).canvas;
        c.getBoundingClientRect = () => ({ width, height: 320, left: 0, top: 0 });
      }
      const zc = p.sandbox.document.getElementById('techZoomCanvas');
      zc.getBoundingClientRect = () => ({ width: Math.min(1100, width + 24), height: 480, left: 0, top: 0 });
      p.x.redrawTechCharts();
      for (const key of ['macd', 'vol', 'rsi', 'boll']) {
        const ts = tech(p, key).canvas.__tech;
        assert.strictEqual(ts.W, Math.max(220, Math.round(width)), `${key} 重绘宽度`);
        assertInside(ts, `${width}px ${key}`);
      }
    }
  });

  console.log(`\n${passed} passed, ${failed} failed`);
  if (failed) process.exit(1);
})();