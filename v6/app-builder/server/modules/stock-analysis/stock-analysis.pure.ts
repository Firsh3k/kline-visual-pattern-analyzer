/**
 * BFF 纯函数（无 Nest 依赖，CI 用 tests/v6/test_bff_pure.js 直接测试）。
 *
 * R67-1：扫描 / 自选股列表的“确认 / 主导”全部透传 Python core 信号层（summary.dominant、
 *        summary.patterns_latest[pid].confirmed），BFF 不再按阶段名或分数另立择优规则。
 * R67-3：asOf 与 Python core.analysis.parse_as_of 同一口径：YYYY-MM-DD、真实存在、不晚于"该市场时区今天"
 *        （A 股北京时间 / 美股美东时间）。北京已跨日而美东未跨日时，美股未来日期按美东今天拒绝。
 */

import { US_REGISTERED_TICKERS } from './us-exchange-map.data';
export { US_REGISTERED_TICKERS, US_EXCHANGE_MAP_SOURCE_SHA256 } from './us-exchange-map.data';

export const SIGNAL_RULE_VERSION = 'signals-1';

export class InvalidRequestError extends Error {
  readonly statusCode = 400;
  readonly errorCode: string = 'INVALID_CODE';
}

/** 格式合法但标的不在当前已登记可取数清单内（未登记美股）。与格式错误分开报错，便于页面 / 导入反馈 / API 区分。HTTP 400。 */
export class UnsupportedCodeError extends InvalidRequestError {
  readonly errorCode = 'UNSUPPORTED_CODE';
}

/** Asia/Shanghai 当前日期 YYYY-MM-DD（与 core.analysis.today_cn 一致） */
export function todayShanghai(now: Date = new Date()): string {
  const cn = new Date(now.getTime() + 8 * 3600 * 1000);
  return cn.toISOString().slice(0, 10);
}

/** America/New_York 当前日期 YYYY-MM-DD（与 core.analysis.today_us 一致，含夏令时）。
 *  用 IANA 时区换算，避免固定偏移在夏令时出错；en-CA 输出 ISO YYYY-MM-DD。 */
export function todayNewYork(now: Date = new Date()): string {
  return new Intl.DateTimeFormat('en-CA', { timeZone: 'America/New_York', year: 'numeric', month: '2-digit', day: '2-digit' }).format(now);
}

const CN_CODE = /^\d{6}$/;
const US_CODE = /^[A-Z]{1,6}(\.[A-Z])?$/;

/**
 * 归一化代码：去首尾空格；美股转大写；A 股保留前导零。
 * `aapl` / `AAPL` / ` AAPL ` 归一为同一条 `AAPL`。
 */
export function normalizeCode(code: unknown): string {
  const c = String(code ?? '').trim();
  return /^[A-Za-z]/.test(c) ? c.toUpperCase() : c;
}

/** 代码归属市场：美股字母代码 → 'us'，A 股 6 位数字 → 'cn'（与 assertCode 口径对齐）。 */
export function marketOfCode(code: string): 'us' | 'cn' {
  return /^[A-Z]/.test(normalizeCode(code)) ? 'us' : 'cn';
}

/** asOf 校验；undefined / 空串 = 最新。非法直接抛 InvalidRequestError（不取行情）。
 *  market='us' 按美东今天校验，'cn'（默认）按北京时间今天校验。 */
export function assertAsOf(asOf: string | undefined | null, now: Date = new Date(), market: 'us' | 'cn' = 'cn'): string | undefined {
  if (asOf === undefined || asOf === null || asOf === '') return undefined;
  if (typeof asOf !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(asOf)) {
    throw new InvalidRequestError(`asOf 必须为 YYYY-MM-DD：${JSON.stringify(asOf)}`);
  }
  const d = new Date(`${asOf}T00:00:00Z`);
  if (Number.isNaN(d.getTime()) || d.toISOString().slice(0, 10) !== asOf) {
    throw new InvalidRequestError(`asOf 日期不存在：${asOf}`);
  }
  const today = market === 'us' ? todayNewYork(now) : todayShanghai(now);
  const tzLabel = market === 'us' ? '美东时间' : '北京时间';
  if (asOf > today) {
    throw new InvalidRequestError(`asOf ${asOf} 晚于今天（${today}，${tzLabel}），不能分析未来日期`);
  }
  return asOf;
}

/** 复权口径校验；undefined / 空串 = 默认 qfq；只接受 qfq / none，其它值抛 InvalidRequestError（不静默丢弃）。 */
export function assertAdjustment(adjustment: string | undefined | null): 'qfq' | 'none' {
  if (adjustment === undefined || adjustment === null || adjustment === '') return 'qfq';
  if (adjustment === 'qfq' || adjustment === 'none') return adjustment;
  throw new InvalidRequestError(`adjustment 只能是 qfq 或 none：${JSON.stringify(adjustment)}`);
}

/**
 * 证券代码校验：A 股 6 位数字；美股 1-6 位字母（可带点后缀，如 BRK.B）。
 * 与 Python core.market_data.market 识别口径对齐；非法抛 InvalidRequestError（fail-closed）。
 */
export function assertCode(code: unknown): string {
  const c = normalizeCode(code);
  if (!c) {
    throw new InvalidRequestError('股票代码不能为空');
  }
  if (!CN_CODE.test(c) && !US_CODE.test(c)) {
    throw new InvalidRequestError('股票代码格式不合法：A 股需 6 位数字（如 600519）；美股需 1-6 位字母（可带 .X 后缀，如 AAPL、BRK.B）');
  }
  return c;
}

/** 美股是否在当前已登记可取数清单内（与 Python US_EXCHANGE_MAP 同源；A 股恒为 true）。 */
export function isRegisteredCode(code: string): boolean {
  const c = normalizeCode(code);
  if (!CN_CODE.test(c)) return US_REGISTERED_TICKERS.includes(c);
  return true;
}

/**
 * 格式校验 + 可取数登记校验。格式非法抛 InvalidRequestError；格式合法但未登记抛 UnsupportedCodeError。
 * 页面 / 导入反馈 / 直调 API 三处都以本函数为准，后端 API 是最终校验。
 */
export function assertSupportedCode(code: unknown): string {
  const c = assertCode(code);
  if (marketOfCode(c) === 'us' && !US_REGISTERED_TICKERS.includes(c)) {
    throw new UnsupportedCodeError(`美股标的 ${c} 未在当前已登记交易所清单内，暂不支持（A 股 6 位数字不受此限）`);
  }
  return c;
}

/** 把代码清单按每批 ≤max 拆分（>200 只「分析全部」分批用）；返回归一化、去重后的批次，保持首次出现顺序。 */
export function chunkCodes(codes: string[], max: number): string[][] {
  const seen = new Set<string>();
  const ordered: string[] = [];
  for (const raw of codes || []) {
    const c = assertCode(raw);
    if (!seen.has(c)) { seen.add(c); ordered.push(c); }
  }
  const batches: string[][] = [];
  for (let i = 0; i < ordered.length; i += max) batches.push(ordered.slice(i, i + max));
  return batches.length ? batches : [[]];
}

/**
 * 扫描列表项：字段全部来自 Python core 的 summary（与个股页同一份 doc.signals）。
 * bull_top / bear_top = Python 给出的该方向主导【已确认】形态；没有已确认形态即为 null。
 * summary 缺少信号层或版本不符 → 抛错（该只股票记为失败，不降级展示）。
 */
export function buildBatchItem(doc: Record<string, any>): Record<string, unknown> {
  const summary = doc?.summary;
  if (!summary || typeof summary !== 'object') throw new Error('Python 返回缺少 summary');
  if (summary.signal_rule_version !== SIGNAL_RULE_VERSION) {
    throw new Error(`信号规则版本不符（期望 ${SIGNAL_RULE_VERSION}，实际 ${summary.signal_rule_version ?? '缺失'}）`);
  }
  const latest = summary.patterns_latest;
  const dominant = summary.dominant;
  if (!latest || typeof latest !== 'object' || !dominant || typeof dominant !== 'object') {
    throw new Error('Python summary 缺少 patterns_latest / dominant');
  }

  const patterns: Record<string, any> = {};
  for (const [pid, p] of Object.entries(latest as Record<string, any>)) {
    if (typeof p.confirmed !== 'boolean' || typeof p.active !== 'boolean') {
      throw new Error(`Python summary.patterns_latest.${pid} 缺少 confirmed / active`);
    }
    patterns[pid] = {
      pid,
      name: p.pattern_name,
      direction: p.direction,
      category: p.category,
      stage: p.stage,
      score: p.score,
      confidence: p.confidence,
      active: p.active,
      confirmed: p.confirmed,
      reasons: p.reasons ?? [],
      last_key_date: p.last_key_date,
      bars_since: p.bars_since,
    };
  }

  const topOf = (pid: string | null | undefined) => {
    if (pid === null || pid === undefined) return null;
    const p = patterns[pid];
    if (!p || p.confirmed !== true) throw new Error(`Python dominant 指向的 ${pid} 不是已确认形态`);
    return { pid, name: p.name, stage: p.stage, score: p.score, last_key_date: p.last_key_date, confirmed: true };
  };

  const pct = typeof summary.change_pct === 'number' ? summary.change_pct.toFixed(2) : '0.00';
  const code = String(doc.code ?? summary.code ?? '');
  return {
    code,
    market: marketOfCode(code),
    name: String(doc.name ?? summary.name ?? ''),
    as_of: String(doc.as_of ?? summary.as_of ?? ''),
    price: summary.close ?? null,
    pct,
    pct_num: summary.change_pct ?? 0,
    patterns,
    bull_top: topOf(dominant.bull),
    bear_top: topOf(dominant.bear),
    dominant: dominant.overall ?? null,
    signal_rule_version: summary.signal_rule_version,
    engine: 'real_core',
    adjustment: doc.input?.adjustment ?? 'qfq',
    stale: doc.calendar?.stale ?? summary.stale ?? false,
    session_state: doc.session_state ?? summary.session_state ?? null,
    data_hash: summary.data_hash ?? null,
    result_sha256: summary.result_sha256 ?? null,
  };
}
