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
const { loadPage, ROOT } = require('./v4_page_harness');

const EXPORTS = ['docToV4Data', 'renderAnalysis', 'pyToV4Match', 'buildChartMarkers', 'drawKline',
  'zoomToPattern', 'resetZoom', 'showPointDetail', 'renderPointList', 'attachChartClicks',
  'latestInstance', 'pickDominant'];

const PY = process.env.PYTHON || 'python3';
const DOCS = JSON.parse(execFileSync(PY, [path.join(ROOT, 'tests', 'v6', 'r67_make_docs.py')],
  { encoding: 'utf8', maxBuffer: 64 * 1024 * 1024 }));

let passed = 0, failed = 0;
async function test(name, fn) {
  try { await fn(); passed++; console.log('  ✓ ' + name); }
  catch (e) { failed++; console.log('  ✗ ' + name + '\n      ' + (e && e.message ? e.message.split('\n').join('\n      ') : e)); }
}

function page() { return loadPage({ exports: EXPORTS, canvasIds: ['chartFull', 'chart60'] }); }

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

  console.log(`\n${passed} passed, ${failed} failed`);
  process.exit(failed ? 1 : 0);
})();
