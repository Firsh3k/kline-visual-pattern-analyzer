/**
 * FIR-51 统一形态结论与辅助观察 —— 直接跑实际 V4 页面脚本
 *
 * 验收（对应需求 P1/P2）：
 *   1. 全页唯一主导结论 = signals.dominant.overall
 *   2. 实盘与回测同口径；后续涨跌单列，持平不计入涨跌
 *   3. 按实际形态解释确认依据（颈线 / 平台 / 均线趋势参考）
 *   4. 辅助模块只描述观察，不输出买卖指令
 *   5. 形态价位与通用价位分开
 *   6. 点选其他形态 / 背离时顶部结论不变
 *   7. 无形态时顶部为“暂无形态”，不回落 W 底
 *   8. 渲染前后 doc.signals / core 不被前端改写
 *
 * 运行：node tests/v6/test_v4_unified_conclusion.js
 */
'use strict';
const assert = require('assert');
const { execFileSync } = require('child_process');
const path = require('path');
const { loadPage, ROOT } = require('./v4_page_harness');

const EXPORTS = ['docToV4Data', 'renderAnalysis', 'pyToV4Match', 'selectPattern', 'selectDivergence',
  'zoomToPattern', 'resetZoom', 'buildDivergenceMarkers', 'classifyReturn', 'conclusionOf',
  'confirmationEvidence', 'pickDominant', 'buildMatchesFromDoc'];

const PY = process.env.PYTHON || 'python3';
const DOCS = JSON.parse(execFileSync(PY, [path.join(ROOT, 'tests', 'v6', 'r67_make_docs.py')],
  { encoding: 'utf8', maxBuffer: 64 * 1024 * 1024 }));

let passed = 0, failed = 0;
async function test(name, fn) {
  try { await fn(); passed++; console.log('  ✓ ' + name); }
  catch (e) { failed++; console.log('  ✗ ' + name + '\n      ' + (e && e.message ? e.message.split('\n').join('\n      ') : e)); }
}

function page() { return loadPage({ exports: EXPORTS, canvasIds: ['chartFull', 'chart60'] }); }
function clone(o) { return JSON.parse(JSON.stringify(o)); }
function strip(html) { return String(html).replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' '); }

function topText(html) {
  const s = String(html);
  const a = s.indexOf('主导形态');
  const b = s.indexOf('形态价位', a);
  assert.ok(a >= 0 && b > a, '页面应包含顶部主导结论与价位区');
  return strip(s.slice(a, b));
}

async function render(doc, backtestInfo = null, div = null) {
  const p = page();
  if (div) p.sandbox.detectMACDDivergence = () => div;
  const data = p.x.docToV4Data(doc);
  p.x.renderAnalysis({ name: doc.name, code: doc.code, data }, null, backtestInfo, { doc });
  // 先抓住渲染结果：后续 200ms 健康检查/自检会因测试未桩 fetch 覆盖结果区，但那不属于本次渲染。
  const rendered = p.sandbox.document.getElementById('resultArea').innerHTML;
  for (const fn of p.timeouts.splice(0)) await fn();
  const html = () => rendered;
  return { p, data, html };
}

function backtestOf(doc, pct) {
  return {
    date: doc.as_of,
    btClose: 100,
    latestClose: 100,
    latestDate: '2026-10-10',
    returnPct: pct,
    maxPrice: 110, maxPct: '10.00',
    minPrice: 90, minPct: '-10.00',
    afterData: [], fullData: [],
  };
}

/** 多空同时确认，Core 选空头为主导（前端不得按“多头优先”改写） */
function dualConfirmedDoc() {
  const d = clone(DOCS.w_post_break_confirmed);
  const m = d.signals.latest.m_top;
  m.confirmed = true;
  m.active = true;
  m.score = 90;
  m.reasons = [];
  d.signals.dominant.bull = 'w_bottom';
  d.signals.dominant.bear = 'm_top';
  d.signals.dominant.overall = { pattern_id: 'm_top', direction: 'bear', confirmed: true };
  d.signals.dominant.structure.bear = { pattern_id: 'm_top', direction: 'bear', confirmed: true };
  return d;
}

/** 没有任何形态实例（overall = null），验证不回落 W 底 */
function noShapeDoc() {
  const d = clone(DOCS.base_002436);
  d.signals.dominant.overall = null;
  d.signals.dominant.bull = null;
  d.signals.dominant.bear = null;
  return d;
}

/** 把主导切到均线多头排列，验证“趋势参考，不构成形态确认” */
function maTrendDoc() {
  const d = clone(DOCS.base_002436);
  d.signals.dominant.overall = { pattern_id: 'ma_bear', direction: 'bear', confirmed: false };
  d.signals.dominant.structure.bear = { pattern_id: 'ma_bear', direction: 'bear', confirmed: false };
  return d;
}

(async () => {
  console.log('FIR-51 统一形态结论与辅助观察（V4 页面）');

  await test('未确认形态：顶部统一为“未确认·观察”，全页无买卖指令', async () => {
    const { html } = await render(DOCS.base_002436);
    const raw = html();
    const top = topText(raw);
    assert.ok(top.includes('未确认·观察'), '顶部结论应为未确认·观察：' + top.slice(0, 80));
    assert.ok(top.includes('W底/双底'), '未确认时仍显示 Core 选出的最近形态');
    assert.ok(!/买入|卖出|可按计划操作/.test(strip(raw)), '全页不应出现买卖指令或“可按计划操作”');
    assert.ok(strip(raw).includes('仅观察：当前无已确认形态'), '无确认时风险分只能提示观察');
  });

  await test('已确认 W 底：顶部与回测指向同一形态、同一结论', async () => {
    const doc = DOCS.w_post_break_confirmed;
    const { html } = await render(doc, backtestOf(doc, '3.20'));
    const raw = html();
    const top = topText(raw);
    assert.ok(top.includes('已确认多头形态'), '顶部应为已确认多头形态');
    assert.ok(top.includes('W底/双底'), '顶部应显示 W 底');
    const t = strip(raw);
    assert.ok(t.includes('回测日主导形态：W底/双底 · 已确认多头形态'), '回测应与顶部同形态同结论');
    assert.ok(t.includes('后续实际（统计至 2026-10-10）'), '后续涨跌必须写统计截止日');
    assert.ok(t.includes('上涨 +3.20%'), '后续实际涨跌单列');
  });

  await test('多空都确认且 Core 选空头：顶部 / 阶段 / 回测全部是 M 头，不出现“回测多头”', async () => {
    const doc = dualConfirmedDoc();
    const { html } = await render(doc, backtestOf(doc, '-1.50'));
    const raw = html();
    const top = topText(raw);
    assert.ok(top.includes('已确认空头形态'), '顶部应为已确认空头形态');
    assert.ok(top.includes('M头') || top.includes('M 头'), '顶部应显示 Core 选出的 M 头');
    assert.ok(top.includes('同时存在反向已确认形态'), '多空同时确认时应提示反向形态');
    const t = strip(raw);
    assert.ok(t.includes('当前阶段 · Python Core 已确认空头形态'), '阶段徽章应与顶部一致');
    assert.ok(t.includes('回测日主导形态：M头') && t.includes('已确认空头形态'), '回测应与顶部同为空头');
    assert.ok(!t.includes('回测日主导形态：W底'), '回测不得按多头优先改写');
    assert.ok(t.includes('多空均有已确认形态') && t.includes('顶部主导为 已确认空头形态'), '多空双确认说明不得再突出多头');
  });

  await test('无任何形态：顶部为“暂无形态”，不默认挂 W 底结论', async () => {
    const { html } = await render(noShapeDoc());
    const top = topText(html());
    assert.ok(top.includes('暂无形态'), '顶部应为暂无形态');
    assert.ok(!top.includes('W底'), '无形态时顶部不得出现 W 底');
    assert.ok(!/买入|卖出/.test(top), '无形态时顶部不得出现买卖词');
  });

  await test('引擎返回形态已失效：对应卡片明确标出“已失效”', async () => {
    const d = clone(DOCS.base_002436);
    const s = d.signals.latest.w_bottom;
    s.stage = 'failed_break';
    d.core.patterns.w_bottom[s.instance_index].stage = 'failed_break';
    const t = strip((await render(d)).html());
    assert.ok(t.includes('已失效'), '失效形态卡片应标出已失效');
    assert.ok(t.includes('突破失败'), '应显示 Core 的失效阶段');
  });

  await test('确认依据按实际形态取 Core 证据：颈线 / 平台 / 均线各一例', async () => {
    const w = topText((await render(DOCS.base_002436)).html());
    assert.ok(w.includes('颈线（Core）') && w.includes('突破判定线'), 'W 底应展示颈线与突破判定线：' + w.slice(0, 120));

    const plat = topText((await render(DOCS.hs_002594)).html());
    assert.ok(plat.includes('平台判定线') && plat.includes('量能证据'), '平台形态应展示平台判定线与量能证据');

    const ma = topText((await render(maTrendDoc())).html());
    assert.ok(ma.includes('趋势参考，不构成形态确认'), '均线排列必须明确仅为趋势参考');
  });

  await test('确认依据：回到颈线内侧 true / false / 空值文案正确', async () => {
    const p = page();
    const { matches } = p.x.buildMatchesFromDoc(DOCS.base_002436);
    const detail = matches.w_bottom;
    const ev = detail.__py.evidence;
    const row = () => p.x.confirmationEvidence(detail).rows.find(r => r.label === '回到颈线内侧');

    ev.back_inside_neckline = false;
    ev.days_back_inside = 0;
    assert.strictEqual(row().value, '否', 'false 不能显示为“是”');

    ev.back_inside_neckline = true;
    ev.days_back_inside = 2;
    assert.strictEqual(row().value, '是（连续 2 日）');

    ev.back_inside_neckline = null;
    ev.days_back_inside = null;
    assert.strictEqual(row().value, '未提供');
  });

  await test('未记录突破事件：只保留今日判定线，省略收盘位置（含收盘在线外）', async () => {
    const p = page();
    const make = (pattern_id, neckline_price, current_line) => ({
      __category: 'price_pattern',
      __py: {
        pattern_id, neckline_price,
        evidence: {
          breakout_line: current_line, current_line, breakout_occurred: false,
          close_beyond_breakout_line: false, back_inside_neckline: null,
          days_back_inside: null, volume_confirmed: false,
        },
      },
    });
    // 002594 冻结行情；以及右肩后收盘一直在颈线外、Core 未记录突破事件的场景。
    for (const d of [make('hs_bottom', 96.44, 93.69), make('hs_bottom', 100, 96.96)]) {
      const rows = p.x.confirmationEvidence(d).rows;
      const label = name => rows.filter(r => r.label === name);
      assert.strictEqual(label('突破判定线（突破日）').length, 0, '未突破不应出现突破日判定线');
      assert.strictEqual(label('今日判定线').length, 1);
      assert.strictEqual(label('今日判定线')[0].value, Number(d.__py.evidence.current_line).toFixed(2));
      assert.strictEqual(label('收盘位置').length, 0, '未记录突破事件时不得判断收盘在内侧/外侧');
      assert.ok(label('突破')[0].value.includes('尚未发生'));
    }
  });

  await test('RSI+KDJ 只描述观察结果，不出现“底部买入 / 顶部卖出”', async () => {
    const { html } = await render(DOCS.base_002436);
    const raw = html();
    assert.ok(!raw.includes('底部买入'), '不得出现底部买入');
    assert.ok(!raw.includes('顶部卖出'), '不得出现顶部卖出');
    assert.ok(strip(raw).includes('RSI + KDJ（技术辅助）'), 'RSI/KDJ 应标注技术辅助');
  });

  await test('点背离 / 其他形态：viewingHint 跟随，顶部主导结论不变', async () => {
    const doc = DOCS.base_002436;
    const p0 = page();
    const data = p0.x.docToV4Data(doc);
    const div = {
      topDivergence: 0, bottomDivergence: 45, topPoints: [], detail: '底背离',
      bottomPoints: [
        { idx: 40, price: data[40].low, dif: -0.85, macd: -0.62 },
        { idx: 88, price: data[88].low * 0.97, dif: -0.51, macd: -0.40 },
      ],
    };
    const { p, html } = await render(doc, null, div);
    const before = topText(html());
    const raw = html();
    assert.ok(raw.includes('底背离点：'), 'MACD 辅助卡应列出背离点');
    assert.ok(raw.includes(data[40].date.slice(0, 10)) && raw.includes('DIF'), '背离点应带日期与 DIF/MACD');
    assert.ok(p.x.selectDivergence('bottom'), '应能选中底背离');
    const hint = p.sandbox.document.getElementById('viewingHint');
    assert.ok(String(hint.textContent).includes('底背离'), '提示应显示当前查看底背离：' + hint.textContent);
    assert.strictEqual(topText(html()), before, '点背离后顶部主导结论必须不变');

    p.x.selectPattern('m_top', 'bear');
    assert.ok(String(hint.textContent).includes('M头'), '提示应切换到 M 头：' + hint.textContent);
    assert.strictEqual(topText(html()), before, '点其他形态后顶部主导结论必须不变');
  });

  await test('回测持平：单独标注“持平”，不计入上涨或下跌', async () => {
    const doc = DOCS.w_post_break_confirmed;
    const { html } = await render(doc, backtestOf(doc, '0.00'));
    const t = strip(html());
    assert.ok(t.includes('持平 0.00%'), '持平必须单独展示：' + t.slice(t.indexOf('后续实际'), t.indexOf('后续实际') + 80));
    assert.ok(!t.includes('上涨 +0.00%') && !t.includes('下跌 0.00%'), '持平不得归入上涨或下跌');
  });

  await test('渲染前后 doc.signals / core 形态、分数、阶段、确认状态不被前端改写', async () => {
    const doc = DOCS.base_002436;
    const beforeSignals = JSON.stringify(doc.signals);
    const beforeCore = JSON.stringify(doc.core.patterns);
    await render(doc);
    assert.strictEqual(JSON.stringify(doc.signals), beforeSignals, 'signals 不应被改写');
    assert.strictEqual(JSON.stringify(doc.core.patterns), beforeCore, 'core.patterns 不应被改写');
  });

  await test('FIR-50 点位详情 → 放大 → 回全图：桌面 800 与手机 360 各一次', async () => {
    for (const width of [800, 360]) {
      const { p } = await render(DOCS.base_002436);
      for (const id of ['chartFull', 'chart60']) {
        const c = p.sandbox.document.getElementById(id);
        c.getBoundingClientRect = () => ({ width, height: 320, left: 0, top: 0 });
      }
      const cf = p.sandbox.document.getElementById('chartFull');
      const detail = p.sandbox.document.getElementById('pointDetail');
      const hit = cf.__ctx.hits[0];
      assert.ok(hit, `${width}px 应有点位命中区`);
      cf.onclick({ clientX: hit.x, clientY: hit.y });
      assert.strictEqual(detail.style.display, 'block', `${width}px 点击点位应显示详情`);
      assert.ok(detail.innerHTML.includes(Number(hit.pt.price).toFixed(2)), `${width}px 详情应含准确价格`);
      p.x.zoomToPattern('chartFull');
      const v = cf.__view;
      assert.ok(v && v.startIdx >= 0 && v.endIdx > v.startIdx, `${width}px 放大视图应有效`);
      p.x.resetZoom('chartFull');
      assert.strictEqual(cf.__view.startIdx, 0, `${width}px 回全图起点应归零`);
      assert.ok(cf.__view.endIdx >= 200, `${width}px 回全图应覆盖全部 K 线`);
    }
  });

  console.log(`\n${passed} passed, ${failed} failed`);
  process.exit(failed ? 1 : 0);
})();
