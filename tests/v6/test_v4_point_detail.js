/**
 * FIR-50 形态点位详情 —— 直接跑【实际部署的】V4 页面脚本
 * （v6/app-builder/client/public/v4/index.html），doc 由 tests/v6/r67_make_docs.py
 * 用真实行情 fixture 经 Python core 生成。
 *
 * 验收（对应需求）：
 *   A. 点位日期/价格与接口及对应 K 线一致（含头肩底 5 点、W底/ M头 3 点）
 *   B. 点击图上点位 → 显示准确日期/价格；图下清单可点
 *   C. 放大该形态 → 覆盖第一个到最后一个关键点并留白；回到全图可恢复
 *   D. 切换股票后旧标注不残留
 *   E. 原有形态、分数、确认状态不变（前端不改算法）
 *   F. MACD 背离标注为“技术辅助”，并带当日 DIF/MACD
 *
 * 运行：node tests/v6/test_v4_point_detail.js
 */
'use strict';
const assert = require('assert');
const { execFileSync } = require('child_process');
const path = require('path');
const { loadPage, recordingCanvas, ROOT } = require('./v4_page_harness');

const EXPORTS = ['docToV4Data', 'renderAnalysis', 'pyToV4Match', 'buildChartMarkers', 'drawKline',
  'zoomToPattern', 'resetZoom', 'showPointDetail', 'renderPointList', 'attachChartClicks',
  'latestInstance', 'pickDominant', 'selectPattern', 'selectDivergence', 'buildDivergenceMarkers',
  'buildPatternMarkers', 'coreIndicatorsFromDoc', 'resetZoom', 'buildMatchesFromDoc'];

const PY = process.env.PYTHON || 'python3';
const DOCS = JSON.parse(execFileSync(PY, [path.join(ROOT, 'tests', 'v6', 'r67_make_docs.py')],
  { encoding: 'utf8', maxBuffer: 64 * 1024 * 1024 }));

let passed = 0, failed = 0;
async function test(name, fn) {
  try { await fn(); passed++; console.log('  ✓ ' + name); }
  catch (e) { failed++; console.log('  ✗ ' + name + '\n      ' + (e && e.message ? e.message.split('\n').join('\n      ') : e)); }
}

function page() { return loadPage({ exports: EXPORTS, canvasIds: ['chartFull', 'chart60'] }); }

function pageWithRecordingCanvas() { return loadPage({ exports: EXPORTS, canvasIds: ['chartFull', 'chart60'] }); }

/** 渲染一个 doc 并执行页面挂起的 setTimeout（图表绘制在 setTimeout 里） */
async function render(doc) {
  const p = page();
  const data = p.x.docToV4Data(doc);
  p.x.renderAnalysis({ name: doc.name, code: doc.code, data }, null, null, { doc });
  for (const fn of p.timeouts.splice(0)) await fn();
  return { p, data };
}

/** 取某个形态的“最新实例”转换结果（与页面渲染走同一条通道） */
function matchOf(p, doc, pid) {
  const { inst, sig } = p.x.latestInstance(doc, pid);
  return { inst, sig, m: p.x.pyToV4Match(inst, sig) };
}

(async () => {
  console.log('FIR-50 形态点位详情（V4 页面）');

  // ---------- A. 点位与接口 / K 线一致 ----------
  await test('头肩底 5 个关键点：点名/日期/价格与 Core 完全一致，且落在对应 K 线上', () => {
    const p = page();
    const doc = DOCS.hs_002594;
    const data = p.x.docToV4Data(doc);
    const { inst, m } = matchOf(p, doc, 'hs_bottom');
    const kps = inst.key_points;
    assert.strictEqual(kps.length, 5, '头肩底应有 5 个关键点');
    assert.deepStrictEqual(Array.from(kps, k => k.name), ['左肩', '头', '右肩', '左颈线点', '右颈线点']);
    assert.deepStrictEqual(Array.from(m.markers.points, x => x.label), ['左肩', '头', '右肩', '左颈线点', '右颈线点'], '点名必须原样透传');
    // 主图短标签：长点名收敛，避免铺满文字
    assert.deepStrictEqual(Array.from(m.markers.points, x => x.short), ['左肩', '头部', '右肩', '左颈', '右颈']);
    m.markers.points.forEach((pt, i) => {
      assert.strictEqual(pt.date, kps[i].date, `第 ${i} 个点日期不一致`);
      assert.strictEqual(pt.price, kps[i].price, `第 ${i} 个点价格不一致`);
      assert.strictEqual(pt.desc, kps[i].description, '点位说明应原样透传');
      assert.strictEqual(pt.kind, 'pattern');
      assert.strictEqual(data[pt.idx].date, pt.date, '点位 idx 必须指向同一日期的 K 线');
      const bar = data[pt.idx];
      assert.ok(pt.price >= Math.min(bar.low, bar.high) - 1e-9 && pt.price <= Math.max(bar.low, bar.high) + 1e-9,
        `第 ${i} 个点价格 ${pt.price} 不在当日 K 线 [${bar.low}, ${bar.high}] 内`);
    });
  });

  await test('W底 / M头 各 3 个关键点：日期价格与 Core 一致', () => {
    const p = page();
    const doc = DOCS.base_002436;
    const data = p.x.docToV4Data(doc);
    for (const [pid, expectNames] of [['w_bottom', ['左底', '右底', '颈线点']], ['m_top', ['左顶', '右顶', '颈线点']]]) {
      const { inst, m } = matchOf(p, doc, pid);
      assert.deepStrictEqual(Array.from(m.markers.points, x => x.label), expectNames, `${pid} 点名`);
      m.markers.points.forEach((pt, i) => {
        assert.strictEqual(pt.date, inst.key_points[i].date, `${pid} 第 ${i} 点日期`);
        assert.strictEqual(pt.price, inst.key_points[i].price, `${pid} 第 ${i} 点价格`);
        assert.strictEqual(data[pt.idx].date, pt.date, `${pid} 点位日期与 K 线不一致`);
      });
    }
  });

  // ---------- B/C/D. 页面渲染、点击、放大、切换 ----------
  await test('页面渲染后：图上点位、图下清单、命中区三者一致', async () => {
    const doc = DOCS.base_002436;
    const { p } = await render(doc);
    const cf = p.sandbox.document.getElementById('chartFull');
    const list = p.sandbox.document.getElementById('pointList');
    assert.ok(cf.__ctx && cf.__ctx.markers && cf.__ctx.markers.points.length > 0, '主图应带标注点');
    const pts = Array.from(cf.__ctx.markers.points).sort((a, b) => a.idx - b.idx);
    const listed = Array.from(list.__pts);
    assert.strictEqual(listed.length, pts.length, '清单条数应与图上点一致');
    pts.forEach((pt, i) => {
      assert.strictEqual(listed[i].label, pt.label);
      assert.strictEqual(listed[i].date, pt.date);
      assert.strictEqual(listed[i].price, pt.price);
    });
    // 清单 HTML 里必须出现准确日期与价格（不是只写点名）
    const html = list.innerHTML;
    pts.forEach(pt => {
      assert.ok(html.includes(pt.date), `清单缺少日期 ${pt.date}`);
      assert.ok(html.includes(Number(pt.price).toFixed(2)), `清单缺少价格 ${pt.price}`);
    });
    // 命中区只覆盖可见点，且数量与图上可见点一致
    const visible = pts.filter(pt => pt.idx >= cf.__ctx.startIdx && pt.idx < cf.__ctx.endIdx);
    assert.strictEqual(cf.__ctx.hits.length, visible.length, '命中区应与可见点一一对应');
    cf.__ctx.hits.forEach(h => assert.ok(h.r >= 12, '手机可点半径应足够大'));
  });

  await test('点击图上点位：弹出完整日期 / 价格 / 说明', async () => {
    const { p } = await render(DOCS.base_002436);
    const doc = p.sandbox.document.getElementById('chartFull');
    const detail = p.sandbox.document.getElementById('pointDetail');
    assert.strictEqual(detail.style.display || 'none', 'none', '未点击前不应显示详情');
    const hit = doc.__ctx.hits[0];
    doc.onclick({ clientX: hit.x, clientY: hit.y });
    assert.strictEqual(detail.style.display, 'block', '点击后应显示详情');
    assert.ok(detail.innerHTML.includes(hit.pt.date), '详情应含准确日期');
    assert.ok(detail.innerHTML.includes(Number(hit.pt.price).toFixed(2)), '详情应含准确价格');
    if (hit.pt.desc) assert.ok(detail.innerHTML.includes(hit.pt.desc), '详情应含点位说明');
    // 点击后主图高亮该点（同一 idx）
    assert.strictEqual(p.sandbox.document.getElementById('chartFull').__view.highlightIdx, hit.pt.idx);
  });

  await test('放大该形态：覆盖第一个到最后一个关键点并留白；回到全图可恢复', async () => {
    const { p } = await render(DOCS.base_002436);
    const cf = p.sandbox.document.getElementById('chartFull');
    const n = cf.__ctx.n;
    const pts = cf.__ctx.markers.points.filter(x => x.kind === 'pattern');
    const lo0 = Math.min(...pts.map(x => x.idx)), hi0 = Math.max(...pts.map(x => x.idx));
    p.x.zoomToPattern('chartFull');
    const v = cf.__view;
    assert.ok(v.startIdx <= lo0, `放大后左边界 ${v.startIdx} 应覆盖第一个关键点 ${lo0}`);
    assert.ok(v.endIdx > hi0, `放大后右边界 ${v.endIdx} 应覆盖最后一个关键点 ${hi0}`);
    assert.ok(lo0 - v.startIdx >= 1 && v.endIdx - 1 - hi0 >= 1, '形态前后应留出 K 线');
    assert.ok(v.endIdx - v.startIdx < n, '放大后应比全图窄');
    const hint = p.sandbox.document.getElementById('chartRangeHint').textContent;
    assert.ok(/聚焦第\s*\d+–\d+\s*根/.test(hint), '应提示当前聚焦区间：' + hint);
    p.x.resetZoom('chartFull');
    assert.strictEqual(cf.__view.startIdx, 0);
    assert.strictEqual(cf.__view.endIdx, n);
    assert.ok(/显示全部/.test(p.sandbox.document.getElementById('chartRangeHint').textContent));
  });

  await test('切换股票后：旧点位与旧详情不残留', async () => {
    const p = page();
    const a = DOCS.base_002436, b = DOCS.hs_002594;
    p.x.renderAnalysis({ name: a.name, code: a.code, data: p.x.docToV4Data(a) }, null, null, { doc: a });
    for (const fn of p.timeouts.splice(0)) await fn();
    const cf = p.sandbox.document.getElementById('chartFull');
    const oldDates = Array.from(cf.__ctx.markers.points, x => x.date);

    p.x.renderAnalysis({ name: b.name, code: b.code, data: p.x.docToV4Data(b) }, null, null, { doc: b });
    for (const fn of p.timeouts.splice(0)) await fn();
    assert.strictEqual(cf.__view.startIdx, 0, '换股票后视图应重置为全图');
    assert.strictEqual(cf.__view.highlightIdx, null, '换股票后不应保留高亮');
    const newDates = Array.from(cf.__ctx.markers.points, x => x.date);
    const bDates = new Set(b.bars.map(row => row[0]));
    newDates.forEach(d => assert.ok(bDates.has(d), `新标注日期 ${d} 不属于新股票 K 线`));
    const leftovers = oldDates.filter(d => newDates.includes(d) && !bDates.has(d));
    assert.deepStrictEqual(leftovers, [], '不应残留上一只股票的点位');
    // 清单同步为新股票的点（按日期升序比对）
    const list = p.sandbox.document.getElementById('pointList');
    const listedDates = Array.from(list.__pts, x => x.date);
    assert.strictEqual(listedDates.length, newDates.length);
    assert.deepStrictEqual(listedDates.slice().sort(), newDates.slice().sort(), '清单点位应全部来自新股票');
  });

  // ---------- E. 原有结论不变 ----------
  await test('形态分数 / 阶段 / 确认状态与 Core 一致（前端未改算法）', () => {
    const p = page();
    let checked = 0;
    for (const doc of [DOCS.base_002436, DOCS.hs_002594]) {
    for (const pid of ['w_bottom', 'm_top', 'hs_bottom', 'hs_top', 'ma_bull', 'ma_bear', 'platform_break', 'platform_break_down']) {
      const chosen = p.x.latestInstance(doc, pid);
      if (!chosen) continue;   // 该形态在本 doc 里没有实例
      checked++;
      const { inst, sig, m } = matchOf(p, doc, pid);
      assert.strictEqual(m.score, inst.score, `${pid} 分数被改动`);
      assert.strictEqual(m.__stage, inst.stage, `${pid} 阶段被改动`);
      assert.strictEqual(m.__confirmed, sig.confirmed, `${pid} 确认状态被改动`);
      assert.strictEqual(m.__dir, inst.direction, `${pid} 方向被改动`);
      // 关键点原始字段（idx/price/label）保持
      (inst.key_points || []).forEach((kp, i) => {
        assert.strictEqual(m.markers.points[i].idx, kp.index);
        assert.strictEqual(m.markers.points[i].price, Number(kp.price));
        assert.strictEqual(m.markers.points[i].label, kp.name);
      });
    }
    }
    assert.ok(checked >= 6, '应至少校验到 6 个形态实例，实际 ' + checked);
  });

  // ---------- F. MACD 背离 = 技术辅助 ----------
  await test('MACD 底背离：标注为技术辅助，带当日 DIF/MACD，并连出同两天的价格低点', () => {
    const p = page();
    const doc = DOCS.base_002436;
    const data = p.x.docToV4Data(doc);
    const macdDiv = {
      bottomDivergence: 42, topDivergence: 0, topPoints: [],
      bottomPoints: [
        { idx: 40, price: data[40].low, dif: -0.85, macd: -0.62 },
        { idx: 88, price: data[88].low * 0.97, dif: -0.51, macd: -0.40 },
      ],
      detail: '底背离'
    };
    const markers = p.x.buildChartMarkers(null, null, false, null, macdDiv, data);
    const divPts = markers.points.filter(x => x.kind === 'divergence');
    assert.strictEqual(divPts.length, 2, '两个背离点都要标');
    assert.deepStrictEqual(Array.from(divPts, x => x.short), ['底背1', '底背2']);
    divPts.forEach((pt, i) => {
      assert.strictEqual(pt.date, data[macdDiv.bottomPoints[i].idx].date, '背离点日期取对应 K 线');
      assert.strictEqual(pt.dif, macdDiv.bottomPoints[i].dif);
      assert.strictEqual(pt.macd, macdDiv.bottomPoints[i].macd);
      assert.ok(pt.desc.includes('技术辅助'), '必须标明技术辅助');
    });
    // 价格更低 + DIF/MACD 都未创新低 → 描述点明“价格创新低但 DIF、MACD柱未跟随”
    assert.ok(divPts[0].desc.includes('价格创新低'));
    assert.ok(divPts[0].desc.includes('DIF') && divPts[0].desc.includes('MACD柱'));
    // 两个低点之间要有连线（复用现有线段绘制，虚线）
    const seg = Array.from(markers.segments).find(s => s.kind === 'divergence');
    assert.ok(seg && seg.dashed === true, '两个背离低点之间应连虚线');
    assert.strictEqual(seg.idx1, 40);
    assert.strictEqual(seg.idx2, 88);
  });

  await test('MACD 背离：主图与指标带都能画出来（drawKline 不抛错且命中区含背离点）', async () => {
    const { p, data } = await render(DOCS.base_002436);
    void data;
    const cf = p.sandbox.document.getElementById('chartFull');
    const withDiv = p.x.buildChartMarkers(null, null, false, null, {
      topPoints: [], bottomPoints: [{ idx: 40, price: 10, dif: -0.8, macd: -0.6 }, { idx: 88, price: 9.5, dif: -0.5, macd: -0.4 }]
    }, p.x.docToV4Data(DOCS.base_002436));
    const ind = cf.__ctx.ind;
    p.x.drawKline(cf, p.x.docToV4Data(DOCS.base_002436), ind, 0, cf.__ctx.n, true, withDiv);
    assert.ok(cf.height / (p.sandbox.devicePixelRatio || 1) > 320, '有 MACD 时应加高画布，画出指标带');
    const divHits = cf.__ctx.hits.filter(h => h.pt.kind === 'divergence');
    assert.strictEqual(divHits.length, 2, '背离点也应可点');
  });


  // ---------- P2-a. 选中哪张形态卡片，清单与放大就跟随哪张 ----------
  await test('P2-a 点其他形态卡片（M顶）：清单与放大范围跟随所选，不再锁死主导形态', async () => {
    const { p } = await render(DOCS.base_002436);
    const cf = p.sandbox.document.getElementById('chartFull');
    const list = p.sandbox.document.getElementById('pointList');
    const mtop = DOCS.base_002436.core.patterns.m_top[0];
    // 默认是主导形态（W底），先确认基线
    assert.ok(Array.from(list.__pts, x => x.label).includes('左底'), '默认应显示主导的 W底 点位');

    p.x.selectPattern('m_top', 'bear');
    // 清单按 K 线索引升序，期望值也要按索引排（颈线点在左右顶之间）
    const expected = mtop.key_points.slice().sort((a, b) => a.index - b.index);
    const names = Array.from(list.__pts, x => x.label);
    assert.deepStrictEqual(names, expected.map(k => k.name), '清单应切到 M顶 的点位');
    const dates = Array.from(list.__pts, x => x.date);
    assert.deepStrictEqual(dates, expected.map(k => k.date), '清单日期应为 M顶 关键点日期');
    // 放大范围只跟所选（M顶），不是 W底
    p.x.zoomToPattern('chartFull');
    const lo = Math.min(...mtop.key_points.map(k => k.index));
    const hi = Math.max(...mtop.key_points.map(k => k.index));
    const v = cf.__view;
    assert.ok(v.startIdx <= lo && v.endIdx > hi, '放大应覆盖 M顶 全部关键点');
    const wb = DOCS.base_002436.core.patterns.w_bottom[0].key_points;
    const wbLo = Math.min(...wb.map(k => k.index));
    assert.ok(!(v.startIdx <= wbLo && v.startIdx > lo - 8), '放大范围不应仍停在 W底');
  });

  await test('P2-a 点背离点：清单与放大切到背离，两个背离点不会被形态区间裁掉', async () => {
    const p = page();
    const doc = DOCS.base_002436;
    const data = p.x.docToV4Data(doc);
    // 构造一段真实数据上的背离（far apart，且落在 W底 区间之外），替换页面取数判定
    const div = {
      topDivergence: 0, bottomDivergence: 45, topPoints: [], detail: '底背离',
      bottomPoints: [
        { idx: 120, price: data[120].low, dif: -0.80, macd: -0.55 },
        { idx: 200, price: data[200].low * 0.96, dif: -0.35, macd: -0.30 },
      ],
    };
    p.sandbox.detectMACDDivergence = () => div;
    p.x.renderAnalysis({ name: doc.name, code: doc.code, data }, null, null, { doc });
    for (const fn of p.timeouts.splice(0)) await fn();

    const cf = p.sandbox.document.getElementById('chartFull');
    const list = p.sandbox.document.getElementById('pointList');
    const divHits = Array.from(cf.__ctx.hits).filter(h => h.pt.kind === 'divergence');
    assert.strictEqual(divHits.length, 2, '两个背离点都应画在图上并可点');

    cf.onclick({ clientX: divHits[0].x, clientY: divHits[0].y });
    const kinds = Array.from(list.__pts, x => x.kind);
    assert.deepStrictEqual(kinds, ['divergence', 'divergence'], '点背离后清单应只剩背离两点');
    assert.deepStrictEqual(Array.from(list.__pts, x => x.idx), [120, 200]);

    p.x.zoomToPattern('chartFull');
    const v = cf.__view;
    assert.ok(v.startIdx <= 120, `放大左界 ${v.startIdx} 应覆盖第一个背离点 120`);
    assert.ok(v.endIdx > 200, `放大右界 ${v.endIdx} 应覆盖第二个背离点 200`);
  });

  // ---------- P2-b. 哪条指标触发，就画在哪条上 ----------
  await test('P2-b 仅 MACD 柱背离：标记落在柱上，说明只写 MACD柱', () => {
    const p = page();
    const data = p.x.docToV4Data(DOCS.base_002436);
    // price 更低；DIF 跟着创新低（未背离）；MACD 柱未创新低（触发）
    const onlyMacd = {
      topPoints: [],
      bottomPoints: [
        { idx: 60, price: data[60].low, dif: -0.50, macd: -0.90 },
        { idx: 130, price: data[130].low * 0.97, dif: -0.95, macd: -0.40 },
      ],
    };
    const dm = p.x.buildDivergenceMarkers(onlyMacd, data);
    assert.strictEqual(dm.points.length, 2);
    dm.points.forEach(pt => assert.deepStrictEqual(Array.from(pt.marks), ['macd'], '应只标记 MACD 柱'));
    dm.points.forEach(pt => {
      assert.ok(pt.desc.includes('MACD柱'), '说明应写 MACD柱');
      assert.ok(!pt.desc.includes('DIF'), '说明不应误写 DIF：' + pt.desc);
    });
    // 画到指标带上：只应有 macd 标记，且取的是 MACD 柱值而不是 DIF
    const cv = p.recordingCanvas();
    p.x.drawKline(cv, data, p.x.coreIndicatorsFromDoc(DOCS.base_002436), 0, data.length, false, dm);
    const marks = cv.__macdMarks || [];
    assert.strictEqual(marks.length, 2, '两个背离点在指标带上各一个标记');
    marks.forEach(m => assert.strictEqual(m.indicator, 'macd', '仅柱背离不应画在 DIF 上'));
    assert.strictEqual(marks[0].value, onlyMacd.bottomPoints[0].macd);
    assert.strictEqual(marks[1].value, onlyMacd.bottomPoints[1].macd);
  });

  await test('P2-b 仅 DIF 背离：标记落在 DIF 上，说明只写 DIF', () => {
    const p = page();
    const data = p.x.docToV4Data(DOCS.base_002436);
    const onlyDif = {
      topPoints: [],
      bottomPoints: [
        { idx: 60, price: data[60].low, dif: -0.50, macd: -0.40 },
        { idx: 130, price: data[130].low * 0.97, dif: -0.40, macd: -0.95 },
      ],
    };
    const dm = p.x.buildDivergenceMarkers(onlyDif, data);
    dm.points.forEach(pt => assert.deepStrictEqual(Array.from(pt.marks), ['dif']));
    dm.points.forEach(pt => {
      assert.ok(pt.desc.includes('DIF'));
      assert.ok(!pt.desc.includes('MACD柱'), '说明不应误写 MACD柱：' + pt.desc);
    });
    const cv = p.recordingCanvas();
    p.x.drawKline(cv, data, p.x.coreIndicatorsFromDoc(DOCS.base_002436), 0, data.length, false, dm);
    (cv.__macdMarks || []).forEach(m => assert.strictEqual(m.indicator, 'dif'));
  });

  await test('P2-b 两条都背离：DIF 与 MACD柱 都标，且位置不同', () => {
    const p = page();
    const data = p.x.docToV4Data(DOCS.base_002436);
    const both = {
      topPoints: [],
      bottomPoints: [
        { idx: 60, price: data[60].low, dif: -0.90, macd: -1.20 },
        { idx: 130, price: data[130].low * 0.97, dif: -0.40, macd: -0.55 },
      ],
    };
    const dm = p.x.buildDivergenceMarkers(both, data);
    dm.points.forEach(pt => assert.deepStrictEqual(Array.from(pt.marks), ['dif', 'macd']));
    dm.points.forEach(pt => assert.ok(pt.desc.includes('DIF') && pt.desc.includes('MACD柱')));
    const cv = p.recordingCanvas();
    p.x.drawKline(cv, data, p.x.coreIndicatorsFromDoc(DOCS.base_002436), 0, data.length, false, dm);
    const marks = cv.__macdMarks || [];
    assert.strictEqual(marks.length, 4, '两个点 × 两条指标 = 4 个标记');
    const first = Array.from(marks).filter(m => m.idx === 60);
    assert.deepStrictEqual(Array.from(first, m => m.indicator).sort(), ['dif', 'macd']);
    assert.notStrictEqual(first[0].y, first[1].y, 'DIF 与 MACD柱 的标记位置应不同，避免视觉误导');
  });


  // ---------- 多宽度下的可读性：标签不互相遮挡 ----------
  await test('标签不遮挡：桌面 800 与手机 360 宽下，头肩底 5 个标签互不重叠', () => {
    const p = page();
    const doc = DOCS.hs_002594;
    const data = p.x.docToV4Data(doc);
    const ind = p.x.coreIndicatorsFromDoc(doc);
    const { m } = matchOf(p, doc, 'hs_bottom');
    for (const width of [800, 360]) {
      const cv = recordingCanvas();
      cv.getBoundingClientRect = () => ({ width, height: 398, left: 0, top: 0 });
      p.x.drawKline(cv, data, ind, 0, data.length, false,
        { points: m.markers.points, segments: [], lines: [] });
      const rects = Array.from(cv.__labelRects || []);
      assert.strictEqual(rects.length, 5, `宽 ${width}：5 个关键点都应有标签`);
      for (let i = 0; i < rects.length; i++) {
        for (let j = i + 1; j < rects.length; j++) {
          const a = rects[i], b = rects[j];
          const xOverlap = Math.abs(a.x - b.x) < (a.w + b.w) / 2 - 0.5;
          const yOverlap = Math.abs(a.y - b.y) < (a.h + b.h) / 2 - 0.5;
          assert.ok(!(xOverlap && yOverlap), `宽 ${width}：标签「${a.text}」与「${b.text}」重叠`);
        }
      }
      // 标签也不能压住圆圈（手机上点位挤在一起时最容易出现）
      const pts = Array.from(cv.__ctx.hits);
      rects.forEach(r => pts.forEach(h => {
        const covers = Math.abs(r.x - h.x) < (r.w + 24) / 2 - 0.5 && Math.abs(r.y - h.y) < (r.h + 24) / 2 - 0.5;
        assert.ok(!covers, `宽 ${width}：标签「${r.text}」压住了 ${h.pt.label} 的点位圆圈`);
      }));
    }
  });

  await test('手机 329 宽（390 屏减左右留白）：W底 3 个挨得极近的标签也不压点、不互压', () => {
    const p = page();
    const doc = DOCS.base_002436;
    const data = p.x.docToV4Data(doc);
    const { m } = matchOf(p, doc, 'w_bottom');
    const cv = recordingCanvas();
    cv.getBoundingClientRect = () => ({ width: 329, height: 398, left: 0, top: 0 });
    p.x.drawKline(cv, data, p.x.coreIndicatorsFromDoc(doc), 0, data.length, false,
      { points: m.markers.points, segments: [], lines: [] });
    const rects = Array.from(cv.__labelRects || []);
    assert.strictEqual(rects.length, 3);
    const pts = Array.from(cv.__ctx.hits);
    rects.forEach(r => pts.forEach(h => {
      const covers = Math.abs(r.x - h.x) < (r.w + 24) / 2 - 0.5 && Math.abs(r.y - h.y) < (r.h + 24) / 2 - 0.5;
      assert.ok(!covers, `手机宽：标签「${r.text}」压住了 ${h.pt.label} 的圆圈`);
    }));
    for (let i = 0; i < rects.length; i++) {
      for (let j = i + 1; j < rects.length; j++) {
        const a = rects[i], b = rects[j];
        assert.ok(!(Math.abs(a.x - b.x) < (a.w + b.w) / 2 - 0.5 && Math.abs(a.y - b.y) < (a.h + b.h) / 2 - 0.5),
          `手机宽：标签「${a.text}」与「${b.text}」重叠`);
      }
    }
  });


  // ---------- P2-c. 顶背离与底背离同时存在：按组选中，不混在一起 ----------
  await test('P2-c 顶/底背离同时存在：点底背离只选底组（标题、清单、放大都不带顶组）', async () => {
    const p = page();
    const doc = DOCS.base_002436;
    const data = p.x.docToV4Data(doc);
    const div = {
      topDivergence: 40, bottomDivergence: 45, detail: '顶底背离',
      topPoints: [
        { idx: 30, price: data[30].high, dif: 0.90, macd: 0.65 },
        { idx: 55, price: data[55].high * 1.02, dif: 0.40, macd: 0.35 },
      ],
      bottomPoints: [
        { idx: 150, price: data[150].low, dif: -0.90, macd: -0.70 },
        { idx: 225, price: data[225].low * 0.95, dif: -0.35, macd: -0.30 },
      ],
    };
    p.sandbox.detectMACDDivergence = () => div;
    p.x.renderAnalysis({ name: doc.name, code: doc.code, data }, null, null, { doc });
    for (const fn of p.timeouts.splice(0)) await fn();

    const cf = p.sandbox.document.getElementById('chartFull');
    const list = p.sandbox.document.getElementById('pointList');
    const title = p.sandbox.document.getElementById('pointListTitle');
    const divHits = () => Array.from(cf.__ctx.hits).filter(h => h.pt.kind === 'divergence');
    assert.strictEqual(divHits().length, 4, '顶底各两点都应画在图上');

    // 点底背离（idx 150）
    let hit = divHits().find(h => h.pt.idx === 150);
    cf.onclick({ clientX: hit.x, clientY: hit.y });
    assert.ok(String(title.textContent).includes('底背离'), '标题应为底背离，实际：' + title.textContent);
    assert.ok(!String(title.textContent).includes('顶背离'), '标题不应混入顶背离');
    assert.deepStrictEqual(Array.from(list.__pts, x => x.idx), [150, 225], '清单只列底背离两点');
    assert.ok(Array.from(cf.__ctx.markers.segments).some(s => /颈线/.test(String(s.label || ''))),
      '选中底背离后仍应保留主导形态的颈线线段');
    assert.ok(Array.from(cf.__ctx.markers.lines).some(l => l.label === '目标'),
      '选中底背离后仍应保留目标水平线');
    assert.ok(cf.__ctx.markers.necklineRef, '选中底背离后应带颈线参考兜底数据');
    p.x.zoomToPattern('chartFull');
    let v = cf.__view;
    assert.ok(v.startIdx <= 150 && v.endIdx > 225, '放大应覆盖底背离两点');
    assert.ok(v.startIdx > 55, `放大不应把顶背离（30/55）框进来，实际起点 ${v.startIdx}`);
    assert.ok(cf.calls.some(c => c.op === 'fillText' && /颈线/.test(String(c.args[0]))),
      '放大底背离后仍应显示颈线数值');

    // 回全图后再点顶背离（idx 30）→ 切到顶组
    cf.calls.length = 0;
    p.x.resetZoom('chartFull');
    assert.strictEqual(cf.__view.startIdx, 0, '回全图后起点归零');
    assert.ok(cf.calls.some(c => c.op === 'fillText' && /颈线/.test(String(c.args[0]))),
      '回到全图后仍应显示颈线数值');
    hit = divHits().find(h => h.pt.idx === 30);
    cf.onclick({ clientX: hit.x, clientY: hit.y });
    assert.ok(String(title.textContent).includes('顶背离'), '标题应切到顶背离，实际：' + title.textContent);
    assert.deepStrictEqual(Array.from(list.__pts, x => x.idx), [30, 55], '清单只列顶背离两点');
    p.x.zoomToPattern('chartFull');
    v = cf.__view;
    assert.ok(v.startIdx <= 30 && v.endIdx > 55, '放大应覆盖顶背离两点');
    assert.ok(v.endIdx <= 150, `放大不应把底背离（150/225）框进来，实际终点 ${v.endIdx}`);
  });

  // ---------- P2-d. 头肩底背离放大：颈线线段在视图外时保留右颈线点水平参考线 ----------
  await test('P2-d 头肩底背离放大：颈线线段不在视图时保留右颈线点水平参考线', async () => {
    const p = page();
    const doc = JSON.parse(JSON.stringify(DOCS.hs_002594));
    // 该 fixture 的顶部主导是平台形态；本用例只验证“背离背景固定取主导头肩底”的绘制，
    // 因此显式把主导改成 hs_bottom，避免把平台形态的颈线带入。
    doc.signals.dominant.overall = { pattern_id: 'hs_bottom', direction: 'bull', confirmed: true };
    doc.signals.dominant.bull = 'hs_bottom';
    doc.signals.dominant.structure.bull = { pattern_id: 'hs_bottom', direction: 'bull', confirmed: true };
    const data = p.x.docToV4Data(doc);
    const div = {
      topDivergence: 0, bottomDivergence: 45, detail: '底背离',
      topPoints: [],
      bottomPoints: [
        { idx: 75, price: data[75].low, dif: -0.80, macd: -0.60 },
        { idx: 90, price: data[90].low * 0.97, dif: -0.50, macd: -0.40 },
      ],
    };
    p.sandbox.detectMACDDivergence = () => div;
    p.x.renderAnalysis({ name: doc.name, code: doc.code, data }, null, null, { doc });
    for (const fn of p.timeouts.splice(0)) await fn();

    const cf = p.sandbox.document.getElementById('chartFull');
    p.x.selectPattern('hs_bottom', 'bull');
    assert.ok(p.x.selectDivergence('bottom'), '应能选中底背离');
    p.x.zoomToPattern('chartFull');
    assert.ok(cf.__view.startIdx > 50, `放大应落在右颈线点（idx 50）之后，实际起点 ${cf.__view.startIdx}`);
    assert.ok(cf.__ctx.markers.necklineRef, '头肩底背离视图应带右颈线点参考数据');
    assert.ok(cf.calls.some(c => c.op === 'fillText' && String(c.args[0]).includes('颈线（右颈线点）')),
      '颈线线段在视图外时应显示右颈线点水平参考线');

    cf.calls.length = 0;
    p.x.resetZoom('chartFull');
    assert.ok(cf.calls.some(c => c.op === 'fillText' && /颈线/.test(String(c.args[0]))),
      '回到全图后仍应显示颈线数值');

    // P2：320 / 390px 下标签必须完整落在画布内（参考线标签较长，不能靠固定 66px 外置）
    for (const widthPx of [320, 390]) {
      cf.getBoundingClientRect = () => ({ width: widthPx, height: 320, left: 0, top: 0 });
      cf.calls.length = 0;
      p.x.zoomToPattern('chartFull');
      const labels = cf.calls.filter(c => c.op === 'fillText' && String(c.args[0]).includes('颈线（右颈线点）'));
      assert.ok(labels.length, `${widthPx}px 应绘制右颈线点参考标签`);
      labels.forEach(call => {
        const text = String(call.args[0]);
        const measured = cf.calls.filter(c => c.op === 'measureText' && c.args[0] === text).map(c => c.width).pop();
        assert.ok(measured > 0, `${widthPx}px 标签「${text}」应有实测宽度`);
        assert.ok(call.args[1] <= widthPx, `${widthPx}px 标签「${text}」右边界越出画布`);
        assert.ok(call.args[1] - measured >= 0, `${widthPx}px 标签「${text}」左边界越出画布`);
      });

      cf.calls.length = 0;
      p.x.resetZoom('chartFull');
      const fullLabels = cf.calls.filter(c => c.op === 'fillText' && /颈线/.test(String(c.args[0])));
      assert.ok(fullLabels.length, `${widthPx}px 回全图后应绘制颈线标签`);
      fullLabels.forEach(call => {
        const text = String(call.args[0]);
        const measured = cf.calls.filter(c => c.op === 'measureText' && c.args[0] === text).map(c => c.width).pop();
        assert.ok(measured > 0 && call.args[1] <= widthPx && call.args[1] - measured >= 0,
          `${widthPx}px 回全图标签「${text}」越出画布`);
      });
    }
  });

  // ---------- P1. 已突破头肩底：参考线必须用 Core 右颈线点，而不是线段终点 ----------
  await test('P1 002959 已突破头肩底：参考线使用右颈线点 34.76，不是线段终点 32.31', async () => {
    const p = page();
    const doc = DOCS.hs_002959;
    const data = p.x.docToV4Data(doc);
    const div = {
      topDivergence: 0, bottomDivergence: 45, detail: '底背离',
      topPoints: [],
      bottomPoints: [
        { idx: 244, price: data[244].low, dif: -0.80, macd: -0.60 },
        { idx: 248, price: data[248].low * 0.97, dif: -0.50, macd: -0.40 },
      ],
    };
    p.sandbox.detectMACDDivergence = () => div;
    p.x.renderAnalysis({ name: doc.name, code: doc.code, data }, null, null, { doc });
    for (const fn of p.timeouts.splice(0)) await fn();

    const cf = p.sandbox.document.getElementById('chartFull');
    assert.ok(p.x.selectDivergence('bottom'), '应能选中底背离');
    const neck = Array.from(cf.__ctx.markers.segments).find(s => s.label === '颈线');
    assert.ok(neck, '应保留头肩底颈线线段');
    assert.strictEqual(neck.price2, 32.31, '线段终点按 Core 延伸到突破日为 32.31');
    assert.strictEqual(cf.__ctx.markers.necklineRef.price, 34.76, '参考线必须用 Core 右颈线点 34.76，不能用线段终点');
    // 直接画一个完全落在颈线段终点之后的区间，验证参考线实际显示 34.76。
    cf.calls.length = 0;
    p.x.drawKline(cf, data, null, 234, 250, false, cf.__ctx.markers);
    assert.ok(cf.calls.some(c => c.op === 'fillText' && String(c.args[0]).includes('颈线（右颈线点） 34.76')),
      '页面应显示右颈线点参考价 34.76');
  });

  // ---------- P2. 先点其它形态再点背离：背景仍取主导形态，不跟随上次点选 ----------
  await test('P2 先点 M 顶再点底背离：颈线/目标/止损仍取主导 W 底', async () => {
    const p = page();
    const doc = DOCS.base_002436;
    const data = p.x.docToV4Data(doc);
    const div = {
      topDivergence: 0, bottomDivergence: 45, detail: '底背离',
      topPoints: [],
      bottomPoints: [
        { idx: 150, price: data[150].low, dif: -0.90, macd: -0.70 },
        { idx: 225, price: data[225].low * 0.95, dif: -0.35, macd: -0.30 },
      ],
    };
    p.sandbox.detectMACDDivergence = () => div;
    p.x.renderAnalysis({ name: doc.name, code: doc.code, data }, null, null, { doc });
    for (const fn of p.timeouts.splice(0)) await fn();

    const cf = p.sandbox.document.getElementById('chartFull');
    const built = p.x.buildMatchesFromDoc(doc);
    const wNeck = built.matches.w_bottom.__py.neckline_price;
    const mNeck = built.bearMatches.m_top.__py.neckline_price;
    assert.notStrictEqual(wNeck, mNeck, '测试前提：W 底与 M 顶颈线不同');

    p.x.selectPattern('m_top', 'bear');
    assert.strictEqual(cf.__ctx.markers.necklineRef, null,
      '形态视图不应有背离参考线');
    assert.ok(cf.__ctx.markers.lines.some(l => l.label === '目标' && l.price === built.bearMatches.m_top.__py.target_price),
      '先点 M 顶后应显示 M 顶目标线');

    assert.ok(p.x.selectDivergence('bottom'), '应能选中底背离');
    assert.strictEqual(cf.__ctx.markers.necklineRef.price, wNeck,
      `背离背景应回到主导 W 底颈线 ${wNeck}，不能保留 M 顶颈线 ${mNeck}`);
    assert.ok(cf.__ctx.markers.lines.some(l => l.label === '目标' && l.price === built.matches.w_bottom.__py.target_price),
      '背离背景目标线应取主导 W 底');
  });

  // ---------- 标签宽度必须是有限正数（防止 NaN 造成假通过） ----------
  await test('标签宽度：measureText 返回有限正数，标签矩形宽度有效且不小于文字宽度', () => {
    const p = page();
    const doc = DOCS.hs_002594;
    const data = p.x.docToV4Data(doc);
    const ind = p.x.coreIndicatorsFromDoc(doc);
    const { m } = matchOf(p, doc, 'hs_bottom');
    const cv = recordingCanvas();
    p.x.drawKline(cv, data, ind, 0, data.length, false,
      { points: m.markers.points, segments: [], lines: [] });

    const measures = cv.calls.filter(c => c.op === 'measureText');
    assert.ok(measures.length >= 5, '每个关键点都应量一次文字宽度');
    measures.forEach(c => {
      assert.ok(Number.isFinite(c.width) && c.width > 0, `measureText 宽度无效：${c.width}（文字「${c.args[0]}」）`);
    });
    const rects = Array.from(cv.__labelRects || []);
    assert.strictEqual(rects.length, 5);
    rects.forEach(r => {
      assert.ok(Number.isFinite(r.w) && r.w > 0, `标签宽度应为有限正数，实际 ${r.w}`);
      assert.ok(r.w >= String(r.text).length * 8, `标签框 ${r.w} 应容得下文字「${r.text}」`);
    });
  });

  // ---------- DIF 与 MACD 柱同值：大小图形叠放，两个都看得见 ----------
  await test('P2-b DIF 与 MACD 柱同值：大空心圆套小方块，落点仍在真实数值上', () => {
    const p = page();
    const data = p.x.docToV4Data(DOCS.base_002436);
    const same = {
      topPoints: [],
      bottomPoints: [
        { idx: 60, price: data[60].low, dif: -0.90, macd: -0.90 },
        { idx: 130, price: data[130].low * 0.97, dif: -0.40, macd: -0.40 },
      ],
    };
    const dm = p.x.buildDivergenceMarkers(same, data);
    dm.points.forEach(pt => assert.deepStrictEqual(Array.from(pt.marks), ['dif', 'macd'], '两条都未跟随'));

    const cv = recordingCanvas();
    p.x.drawKline(cv, data, p.x.coreIndicatorsFromDoc(DOCS.base_002436), 0, data.length, false, dm);
    const marks = Array.from(cv.__macdMarks || []);
    assert.strictEqual(marks.length, 4, '两个点 × 两条指标 = 4 个标记');

    for (const idx of [60, 130]) {
      const pair = marks.filter(m => m.idx === idx);
      assert.strictEqual(pair.length, 2);
      const cir = pair.find(m => m.indicator === 'dif'), sq = pair.find(m => m.indicator === 'macd');
      assert.strictEqual(cir.shape.kind, 'circle');
      assert.strictEqual(sq.shape.kind, 'square');
      assert.strictEqual(cir.y, sq.y, '同值时两者同一高度，落点未被挪动');
      assert.strictEqual(cir.value, sq.value, '标记值等于真实 DIF / 柱值');
      assert.ok(cir.shape.r > sq.shape.r * Math.SQRT2 + 0.5,
        `空心圆半径 ${cir.shape.r} 应罩住方块四角（半对角 ${(sq.shape.r * Math.SQRT2).toFixed(2)}）`);
    }
  });

  console.log(`\n${passed} passed, ${failed} failed`);
  process.exit(failed ? 1 : 0);
})();
