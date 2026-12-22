/**
 * FIR-41 第 6 项：手机布局回归。用真实 Chromium 打开实际 V4 页面，接口用 tests/v6/r67_make_docs.py
 * （真实行情 fixture + Python Core）生成的 doc 打桩，在 320 / 390 / 768 / 1280 宽度下检查：
 *   - 首页、个股分析（W底 002436、头肩 002594）、自选股、市场扫描：页面不出现横向滚动（文档宽 = 视口宽）
 *   - 页面脚本无报错；回测开关点得动
 *   CPU_THROTTLE=N 时用 CDP 把 CPU 降速 N 倍（CI 用 4，模拟手机；慢速下才暴露过 ?code= 两次自动分析导致的过期绘图报错）
 * 另做源码检查：多列卡片网格（三列，或间距 ≥12px 的两列）必须带 m-stack 类，窄屏才会变单列。
 *
 * 运行：node tests/v6/test_mobile_layout.js（需要 playwright-core@1.56.1 及其 Chromium：
 *       npx playwright install chromium；或用 CHROME_PATH 指定其他 Chromium / Chrome）
 */
'use strict';
const assert = require('assert');
const fs = require('fs');
const http = require('http');
const path = require('path');
const { execFileSync } = require('child_process');

const ROOT = path.resolve(__dirname, '..', '..');
const PAGE = process.env.V4_PAGE || path.join(ROOT, 'v6', 'app-builder', 'client', 'public', 'v4', 'index.html');
const HTML = fs.readFileSync(PAGE, 'utf8');

let passed = 0, failed = 0;
async function test(name, fn) {
  try { await fn(); passed++; console.log('  ✓ ' + name); }
  catch (e) { failed++; console.log('  ✗ ' + name + '\n      ' + (e && e.stack ? e.stack.split('\n').slice(0, 6).join('\n      ') : e)); annotate(name, e); }
}

/** 默认用 Playwright 自带、与 playwright-core 版本匹配的 Chromium；CHROME_PATH 可指定其他浏览器 */
function launchOptions() {
  return process.env.CHROME_PATH ? { executablePath: process.env.CHROME_PATH } : {};
}

/** 在 GitHub Actions 里把失败写成注解，便于从 API 直接看到原因 */
function annotate(title, err) {
  if (!process.env.GITHUB_ACTIONS) return;
  const msg = String(err && err.stack ? err.stack.split('\n').slice(0, 6).join(' | ') : err).replace(/\r?\n/g, ' | ');
  console.log(`::error title=${title.replace(/[,:\n]/g, ' ')}::${msg}`);
}

(async () => {
  console.log('源码约束');
  await test('多列卡片网格都带 m-stack（三列，或间距 ≥12px 的两列）；窄屏样式存在', () => {
    const bad = [];
    const re = /<div([^>]*)style="([^"]*grid-template-columns:\s*([^;"]+)[^"]*)"/g;
    let m;
    while ((m = re.exec(HTML))) {
      const cols = m[3].trim();
      const gap = Number((m[2].match(/gap:\s*(\d+)px/) || [])[1] || 0);
      const isCardGrid = /^1fr 1fr 1fr$/.test(cols) || (/^1fr 1fr$/.test(cols) && gap >= 12);
      if (isCardGrid && !/class="[^"]*\bm-stack\b/.test(m[1])) {
        bad.push(`第 ${HTML.slice(0, m.index).split('\n').length} 行：${cols} gap ${gap}px 没有 m-stack`);
      }
    }
    assert.deepStrictEqual(bad, [], bad.join('\n'));
    assert.ok(/@media \(max-width: 640px\)[\s\S]*?\.m-stack \{ grid-template-columns: 1fr !important; \}/.test(HTML), '缺少窄屏单列样式');
    assert.ok(!/minmax\(\s*(280|300)px/.test(HTML), '固定最小宽度的自适应网格在窄屏会溢出，请用 minmax(min(Npx, 100%), 1fr)');
  });

  const DOCS = JSON.parse(execFileSync(process.env.PYTHON || 'python3', [path.join(ROOT, 'tests', 'v6', 'r67_make_docs.py')],
    { encoding: 'utf8', maxBuffer: 64 * 1024 * 1024 }));
  const { chromium } = require('playwright-core');
  const server = http.createServer((req, res) => {
    const u = new URL(req.url, 'http://x');
    const send = (code, body, type = 'application/json') => { res.writeHead(code, { 'Content-Type': type }); res.end(typeof body === 'string' ? body : JSON.stringify(body)); };
    if (u.pathname.endsWith('/v4/index.html')) return send(200, HTML, 'text/html; charset=utf-8');
    const api = u.pathname.replace(/^.*\/api/, '');
    if (api === '/health') {
      return send(200, { status: 'ok', python_available: true, core_installed: true, core_analyzer: 'real_core',
        watchlist_store: { kind: 'postgres', ready: true, error: null } });
    }
    let m;
    if ((m = api.match(/^\/analyze\/(\d{6})/))) return send(200, m[1] === '002594' ? DOCS.hs_002594 : (m[1] === '002959' ? DOCS.hs_002959 : DOCS.base_002436));
    if (api.endsWith('/supported-codes')) return send(200, { us: ['AAPL', 'NVDA', 'BRK.B'] });
    if (api.startsWith('/watchlist')) return send(200, { items: ['002436', 'AAPL', '600519'], tombstones: [], count: 3, rev: 3, storage: 'postgres' });
    return send(404, { message: 'stub' });
  });
  await new Promise((r) => server.listen(0, '127.0.0.1', r));
  const base = `http://127.0.0.1:${server.address().port}/app/app_test/v4/index.html`;
  const browser = await chromium.launch(launchOptions());

  const width = (page) => page.evaluate(() => ({ vw: document.documentElement.clientWidth, sw: document.documentElement.scrollWidth }));
  const offenders = (page) => page.evaluate(() => {
    const vw = document.documentElement.clientWidth;
    return [...document.querySelectorAll('body *')].filter((el) => el.getBoundingClientRect().right > vw + 1)
      .slice(0, 5).map((el) => `${el.tagName.toLowerCase()}${el.id ? '#' + el.id : ''} ${(el.innerText || '').trim().slice(0, 30)}`);
  });

  try {
    for (const w of [320, 390, 768, 1280]) {
      console.log(`宽度 ${w}px`);
      const ctx = await browser.newContext({ viewport: { width: w, height: 844 }, isMobile: w < 700, hasTouch: w < 700 });
      const page = await ctx.newPage();
      const errors = [];
      let current = '打开页面';
      page.on('pageerror', (e) => errors.push(`[${current}] ${String(e)}${e && e.stack ? ' @ ' + e.stack.split('\n').slice(1, 3).join(' ').trim() : ''}`));
      if (process.env.CPU_THROTTLE) {
        const cdp = await ctx.newCDPSession(page);
        await cdp.send('Emulation.setCPUThrottlingRate', { rate: Number(process.env.CPU_THROTTLE) });
      }
      const views = [
        ['首页', async () => { await page.goto(base); await page.waitForTimeout(500); }],
        ['个股分析 002436（W底）', async () => {
          await page.goto(base + '?code=002436');
          await page.waitForFunction(() => document.querySelector('#chart60, canvas') && /结果指纹|Python Core/.test(document.body.innerText), null, { timeout: 15000 });
          await page.waitForTimeout(800);
        }],
        ['个股分析 002594（头肩）', async () => {
          await page.goto(base + '?code=002594');
          await page.waitForFunction(() => document.querySelector('canvas') && /002594/.test(document.body.innerText), null, { timeout: 15000 });
          await page.waitForTimeout(800);
        }],
        ['自选股', async () => { await page.goto(base); await page.waitForTimeout(300); await page.evaluate(() => switchTab('watchlist')); await page.waitForTimeout(500); }],
        ['市场扫描', async () => { await page.evaluate(() => switchTab('scanner')); await page.waitForTimeout(300); }],
      ];
      for (const [label, go] of views) {
        await test(`${label}：无横向滚动`, async () => {
          current = label;
          await go();
          const { vw, sw } = await width(page);
          assert.ok(sw <= vw, `文档宽 ${sw} > 视口 ${vw}：${(await offenders(page)).join(' | ')}`);
        });
      }
      await test('选中背离 → 放大 → 回到全图：仍保留背离选中与主导形态价位', async () => {
        current = '背离放大回全图';
        await page.goto(base + '?code=002959');
        // 等主图就绪且渲染 epoch 稳定，避开 ?code= 第二次自动分析的 loading 替换窗口
        await page.waitForFunction(() => {
          const cf = document.getElementById('chartFull'), c6 = document.getElementById('chart60');
          const ok = !!(cf && cf.__ctx && cf.__view && c6 && c6.__ctx && c6.__view);
          const epoch = (typeof _analysisRenderEpoch === 'undefined') ? 0 : _analysisRenderEpoch;
          if (!ok) { window.__fir41Settled = null; return false; }
          if (!window.__fir41Settled || window.__fir41Settled.epoch !== epoch) { window.__fir41Settled = { epoch, since: Date.now() }; return false; }
          return Date.now() - window.__fir41Settled.since >= 900;
        }, null, { timeout: 30000, polling: 100 });
        const result = await page.evaluate(() => {
          const ok = selectDivergence('bottom');
          applySelection(true);
          zoomToPattern('chartFull');
          const zoomed = {
            mode: CHART_SEL.mode,
            lines: (chartFull.__ctx.markers.lines || []).length,
            segs: (chartFull.__ctx.markers.segments || []).map(s => s.label),
            body: document.body.innerText,
          };
          const btn = [...document.querySelectorAll('button')].find(b => (b.getAttribute('onclick') || '').includes("resetZoom('chartFull')"));
          if (btn) btn.click();
          return {
            ok,
            zoomed,
            after: {
              mode: CHART_SEL.mode,
              lines: (chartFull.__ctx.markers.lines || []).length,
              segs: (chartFull.__ctx.markers.segments || []).map(s => s.label),
              body: document.body.innerText,
            },
          };
        });
        assert.ok(result.ok, '002959 应能选中底背离');
        assert.strictEqual(result.zoomed.mode, 'divergence');
        assert.strictEqual(result.after.mode, 'divergence', '回到全图后应保留背离选中状态');
        assert.ok(result.zoomed.lines >= 2, `放大后背离视图应保留目标/止损，实际 ${result.zoomed.lines}`);
        assert.deepStrictEqual(result.after.lines, result.zoomed.lines, '回到全图后目标/止损数量不应变化');
        assert.deepStrictEqual(result.after.segs, result.zoomed.segs, '回到全图后颈线段不应丢失');
        assert.ok(/颈线[^\n]*34\.76/.test(result.after.body), '回到全图后顶部应仍显示颈线 34.76');
      });
      await test('FIR-53 技术辅助四图（002436）：图形/标签在画布内且不溢出', async () => {
        current = 'FIR-53 002436 四图';
        await page.goto(base + '?code=002436');
        // ?code= 可能触发两次自动分析（300ms/800ms），等待四图就绪且渲染 epoch 连续 900ms 未变化
        await page.waitForFunction(() => {
          const ok = ['Macd', 'Vol', 'Rsi', 'Boll'].every((s) => {
            const c = document.getElementById('techChart' + s);
            return c && c.__tech && c.__tech.W > 0;
          });
          const epoch = (typeof _analysisRenderEpoch === 'undefined') ? 0 : _analysisRenderEpoch;
          if (!ok) { window.__fir53Settled = null; return false; }
          if (!window.__fir53Settled || window.__fir53Settled.epoch !== epoch) { window.__fir53Settled = { epoch, since: Date.now() }; return false; }
          return Date.now() - window.__fir53Settled.since >= 900;
        }, null, { timeout: 30000, polling: 100 });
        const res = await page.evaluate(() => {
          const keys = ['Macd', 'Vol', 'Rsi', 'Boll'];
          return {
            vw: document.documentElement.clientWidth,
            sw: document.documentElement.scrollWidth,
            charts: keys.map((s) => {
              const c = document.getElementById('techChart' + s);
              const t = c.__tech;
              const r = c.getBoundingClientRect();
              const card = c.closest('[data-tech-card]');
              const cr = card ? card.getBoundingClientRect() : null;
              return {
                s, W: t.W, H: t.H, rectW: r.width, rectH: r.height, right: r.right,
                cardRight: cr ? cr.right : null,
                labels: t.labels.map((l) => l.text),
                bad: t.labels.filter((l) => l.x < 0 || l.y < 0 || l.x + l.w > t.W + 0.01 || l.y + l.h > t.H + 0.01).map((l) => l.text),
              };
            }),
          };
        });
        assert.ok(res.sw <= res.vw, `002436 技术图导致横向滚动：${res.sw} > ${res.vw}`);
        for (const c of res.charts) {
          assert.ok(c.rectW > 200 && c.rectH > 100 && c.W > 200, `${c.s} 小图尺寸异常 rectW=${c.rectW} W=${c.W}`);
          assert.deepStrictEqual(c.bad, [], `${c.s} 标签越界：${c.bad.join(' | ')}`);
          assert.ok(c.cardRight == null || c.right <= c.cardRight + 1, `${c.s} canvas 超出卡片右边界`);
        }
        const byKey = Object.fromEntries(res.charts.map((c) => [c.s, c]));
        assert.ok(byKey.Boll.labels.some((x) => x.includes('收窄')), `002436 BOLL 应标收窄：${byKey.Boll.labels.join(' | ')}`);
        assert.ok(byKey.Rsi.labels.some((x) => x.includes('观察日')), `002436 RSI 应标观察日：${byKey.Rsi.labels.join(' | ')}`);
      });
      await test('FIR-53 技术辅助四图（002959）：点图放大、数据同批、返回原卡片', async () => {
        current = 'FIR-53 002959 放大返回';
        await page.goto(base + '?code=002959');
        await page.waitForFunction(() => {
          const c = document.getElementById('techChartMacd');
          const ok = !!(c && c.__tech && c.__tech.W > 0 && c.__tech.labels.some((l) => /底背/.test(l.text)));
          const epoch = (typeof _analysisRenderEpoch === 'undefined') ? 0 : _analysisRenderEpoch;
          if (!ok) { window.__fir53Settled = null; return false; }
          if (!window.__fir53Settled || window.__fir53Settled.epoch !== epoch) { window.__fir53Settled = { epoch, since: Date.now() }; return false; }
          return Date.now() - window.__fir53Settled.since >= 900;
        }, null, { timeout: 30000, polling: 100 });
        const before = await page.evaluate(() => {
          const t = document.getElementById('techChartMacd').__tech;
          return { startIdx: t.startIdx, endIdx: t.endIdx, labels: t.labels.map((l) => l.text) };
        });
        assert.ok(before.labels.some((x) => x.includes('底背1') && x.includes('11-13') && x.includes('32.35')), before.labels.join(' | '));
        assert.ok(before.labels.some((x) => x.includes('底背2') && x.includes('11-23') && x.includes('31.61')), before.labels.join(' | '));
        const loc = page.locator('#techChartMacd');
        await loc.scrollIntoViewIfNeeded();
        const box = await loc.boundingBox();
        assert.ok(box && box.width > 200 && box.height > 100, `MACD 小图不可见/尺寸异常 ${JSON.stringify(box)}`);
        if (w < 700) await loc.tap({ position: { x: box.width * 0.6, y: box.height * 0.5 } });
        else await loc.click({ position: { x: box.width * 0.6, y: box.height * 0.5 } });
        await page.waitForFunction(() => getComputedStyle(document.getElementById('techZoomOverlay')).display !== 'none', null, { timeout: 5000 });
        const zoom = await page.evaluate(() => {
          const o = document.getElementById('techZoomOverlay');
          const c = document.getElementById('techZoomCanvas');
          const m = document.getElementById('techChartMacd').__tech;
          const t = c.__tech;
          const r = c.getBoundingClientRect();
          return {
            vw: document.documentElement.clientWidth, sw: document.documentElement.scrollWidth,
            overlayRight: o.getBoundingClientRect().right, overlayLeft: o.getBoundingClientRect().left,
            zoomed: t.zoomed, W: t.W, H: t.H, rectW: r.width, rectH: r.height,
            miniH: document.getElementById('techChartMacd').getBoundingClientRect().height,
            miniModelH: document.getElementById('techChartMacd').__tech.H,
            sameStart: t.startIdx === m.startIdx, sameEnd: t.endIdx === m.endIdx,
            labels: t.labels.map((l) => l.text),
            bad: t.labels.filter((l) => l.x < 0 || l.y < 0 || l.x + l.w > t.W + 0.01 || l.y + l.h > t.H + 0.01).map((l) => l.text),
            title: document.getElementById('techZoomTitle').textContent,
            sub: document.getElementById('techZoomSub').textContent,
            readout: document.getElementById('techZoomReadout').textContent,
            bodyOverflow: document.body.style.overflow,
          };
        });
        assert.strictEqual(zoom.zoomed, true, '放大层应绘制为放大模式');
        assert.ok(zoom.sameStart && zoom.sameEnd, '放大图必须与小图同一批 bar/同一日期轴');
        assert.ok(zoom.H > 300 && zoom.rectW > 200, `放大图尺寸异常 W=${zoom.W} H=${zoom.H} rectW=${zoom.rectW}`);
        assert.ok(zoom.H > zoom.miniModelH * 1.5 && zoom.rectH > zoom.miniH * 1.5, `放大图应明显大于卡片小图：zoomH=${zoom.rectH} miniH=${zoom.miniH}`);
        assert.ok(zoom.title.includes('MACD') && zoom.sub.includes('2026-12-10'), `${zoom.title} / ${zoom.sub}`);
        assert.deepStrictEqual(zoom.bad, [], `放大图标签越界：${zoom.bad.join(' | ')}`);
        assert.ok(zoom.labels.some((x) => x.includes('背离低点1') && x.includes('32.35')), zoom.labels.join(' | '));
        assert.ok(zoom.labels.some((x) => x.includes('背离低点2') && x.includes('31.61')), zoom.labels.join(' | '));
        assert.ok(zoom.vw && zoom.overlayLeft >= -1 && zoom.overlayRight <= zoom.vw + 1, `放大层超出视口：${zoom.overlayLeft}~${zoom.overlayRight} vw=${zoom.vw}`);
        assert.ok(zoom.sw <= zoom.vw, `放大层导致横向滚动：${zoom.sw} > ${zoom.vw}`);
        assert.strictEqual(zoom.bodyOverflow, 'hidden', '放大时应锁定背景滚动');
        assert.ok(/\d{4}-\d{2}-\d{2}/.test(zoom.readout), `放大层应默认显示点选日读数：${zoom.readout}`);
        await page.click('#techZoomClose');
        await page.waitForFunction(() => getComputedStyle(document.getElementById('techZoomOverlay')).display === 'none', null, { timeout: 5000 });
        const back = await page.evaluate(() => {
          const card = document.getElementById('techBoxMacd');
          const c = document.getElementById('techChartMacd');
          return {
            cardVisible: !!card && card.getBoundingClientRect().height > 100,
            canvasVisible: !!c && c.getBoundingClientRect().height > 100,
            bodyOverflow: document.body.style.overflow,
            zoomDisplay: getComputedStyle(document.getElementById('techZoomOverlay')).display,
          };
        });
        assert.ok(back.cardVisible && back.canvasVisible, '关闭放大后应回到原卡片并显示小图');
        assert.strictEqual(back.bodyOverflow, '', '关闭放大后应恢复页面滚动');
        assert.strictEqual(back.zoomDisplay, 'none');
      });
      if (w === 390) {
        await test('FIR-53 个股页入口：末根 RSI/KDJ/BOLL 缺值不阻断分析页，保留日K与缺失说明', async () => {
          current = 'FIR-53 缺值个股页入口';
          const bad = JSON.parse(JSON.stringify(DOCS.base_002436));
          const series = bad.core.indicators.series;
          const last = series.rsi.length - 1;
          ['rsi', 'kdj_k', 'kdj_d', 'kdj_j', 'boll_up', 'boll_mid', 'boll_low', 'boll_width'].forEach((k) => { series[k][last] = null; });
          const routePattern = '**/api/analyze/002436*';
          await page.route(routePattern, (route) => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(bad) }));
          try {
            await page.goto(base + '?code=002436');
            await page.waitForFunction(() => {
              const r = document.getElementById('techChartRsi'), b = document.getElementById('techChartBoll');
              const sr = document.getElementById('techStatusRsi'), sb = document.getElementById('techStatusBoll');
              const ok = !!(r && r.__tech && r.__tech.W > 0 && b && b.__tech && b.__tech.W > 0
                && sr && /RSI\/KDJ 指标序列缺失/.test(sr.textContent || '')
                && sb && /布林带指标序列缺失/.test(sb.textContent || ''));
              const epoch = (typeof _analysisRenderEpoch === 'undefined') ? 0 : _analysisRenderEpoch;
              if (!ok) { window.__fir53Settled = null; return false; }
              if (!window.__fir53Settled || window.__fir53Settled.epoch !== epoch) { window.__fir53Settled = { epoch, since: Date.now() }; return false; }
              return Date.now() - window.__fir53Settled.since >= 900;
            }, null, { timeout: 30000, polling: 100 });
            const res = await page.evaluate(() => {
              const area = document.getElementById('resultArea');
              const rc = document.getElementById('techChartRsi'), bc = document.getElementById('techChartBoll');
              return {
                body: area ? area.innerText : '',
                error: /数据获取失败/.test(area ? area.innerText : ''),
                rsiEnd: rc.__tech.endIdx, rsiStart: rc.__tech.startIdx,
                bollEnd: bc.__tech.endIdx, bollStart: bc.__tech.startIdx,
                rsiLabels: rc.__tech.labels.map((l) => l.text),
                bollLabels: bc.__tech.labels.map((l) => l.text),
              };
            });
            assert.ok(!res.error, '缺值不应导致数据获取失败页面');
            assert.ok(res.body.includes('指标缺失（观察）'), '结论区应说明指标缺失');
            assert.ok(res.rsiEnd > res.rsiStart && res.bollEnd > res.bollStart, '缺值后仍应绘出日K窗口');
            assert.ok(!res.rsiLabels.some((x) => /RSI上穿|KDJ金叉/.test(x)), '缺值不应残留事件标注');
            assert.ok(!res.bollLabels.some((x) => /收窄/.test(x)), '缺值不应残留收口高亮标签');
          } finally {
            await page.unroute(routePattern);
          }
        });
      }
      await test('自选股混合清单标签同时渲染 A 股与美股', async () => {
        current = '自选股标签';
        await page.evaluate(() => switchTab('watchlist'));
        await page.waitForTimeout(300);
        const tags = await page.$eval('#watchlistTags', (el) => el.innerText || el.textContent || '');
        assert.ok(tags.includes('600519'), `标签缺 A 股 600519：${tags}`);
        assert.ok(tags.includes('AAPL'), `标签缺美股 AAPL：${tags}`);
      });
      await test('回测开关点得动（隐藏的 checkbox 不占位但仍可切换）', async () => {
        current = '回测开关';
        await page.goto(base);
        await page.waitForTimeout(300);
        await page.evaluate(() => switchTab('analyze'));
        await page.click('#backtestSlider');
        assert.strictEqual(await page.$eval('#backtestMode', (el) => el.checked), true);
        assert.notStrictEqual(await page.$eval('#backtestDate', (el) => getComputedStyle(el).display), 'none', '打开回测后日期框应显示');
      });
      await test('页面脚本无报错', () => assert.deepStrictEqual(errors, []));
      await ctx.close();
    }
  } finally {
    await browser.close();
    server.close();
  }
  console.log(`\n${passed} passed, ${failed} failed`);
  process.exit(failed ? 1 : 0);
})().catch((e) => { console.error(e); annotate('mobile layout test crashed', e); process.exit(1); });
