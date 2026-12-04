import {
  Controller, Get, Post, Put, Delete, Body, Param, Query,
  BadRequestException, NotFoundException, HttpException, ServiceUnavailableException,
} from '@nestjs/common';
import {
  assertAsOf,
  assertAdjustment,
  assertSupportedCode,
  marketOfCode,
} from './stock-analysis.pure';
import { StockAnalysisService } from './stock-analysis.service';
import { collectDeployInfo } from './deploy-info';

@Controller('api')
export class StockAnalysisController {
  constructor(private readonly service: StockAnalysisService) {}

  @Get('health')
  async health() {
    const pythonInfo = this.service.getPythonInfo();
    const coreStatus = this.service.getCoreStatus();
    const runMode = this.service.getRunMode();

    return {
      status: 'ok',
      architecture: 'NestJS + Python (形态识别 Source of Truth)',
      runMode,
      python_available: pythonInfo.available,
      python_version: pythonInfo.version,
      python_path: pythonInfo.path,
      core_installed: coreStatus.installed,
      core_analyzer: coreStatus.analyzer,
      core_source: coreStatus.source,
      core_install_error: coreStatus.installError,
      core_sha256: coreStatus.coreSha256,
      analyzer_sha256: coreStatus.analyzerSha256,
      engine_commit: coreStatus.engineCommit,
      watchlist_store: await this.service.checkWatchlist(),
      custom_sectors_store: await this.service.checkCustomSectors(),
      // FIR-41 第 5 项：实际 cwd、页面 sha256、内嵌引擎包 / 板块清单 sha256（scripts/v6_verify_deploy.py 比对）
      deploy: collectDeployInfo(process.cwd(), this.service.getEngineStatus(), this.service.getSectorCatalogStatus()),
      timestamp: new Date().toISOString(),
    };
  }

  @Get('analyze/:code')
  async analyze(
    @Param('code') code: string,
    @Query('asOf') asOf?: string,
    @Query('adjustment') adjustment?: string,
  ) {
    let checkedCode: string;
    try {
      checkedCode = assertSupportedCode(code);
    } catch (error) {
      throw toBadRequest(error, '股票代码不合法');
    }
    let checkedAsOf: string | undefined;
    try {
      checkedAsOf = assertAsOf(asOf, new Date(), marketOfCode(checkedCode));  // R67-3：未来 / 不存在日期在取行情前拒绝（美股按美东今天）
    } catch (error) {
      throw new BadRequestException(error instanceof Error ? error.message : 'asOf 不合法');
    }
    let checkedAdjustment: 'qfq' | 'none';
    try {
      checkedAdjustment = assertAdjustment(adjustment);  // 仅 qfq / none；非法值 400，不静默丢弃
    } catch (error) {
      throw toBadRequest(error, 'adjustment 不合法');
    }
    try {
      return await this.service.analyzeStock(checkedCode, checkedAsOf, checkedAdjustment);
    } catch (error) {
      throw toBadRequest(error, '分析失败');
    }
  }

  /** 当前已登记可取数的代码清单（BFF 预校验用；与 Python US_EXCHANGE_MAP 同源）。 */
  @Get('supported-codes')
  supportedCodes() {
    return this.service.getSupportedCodes();
  }

  @Get('market-env')
  async marketEnv() {
    return this.service.getMarketEnv();
  }

  /** FIR-41：自选股（服务端数据库，全站共用一份）。存储不可用 → 503，不在浏览器兜底。 */
  @Get('watchlist')
  getWatchlist() {
    return watchlistCall(() => this.service.getWatchlist());
  }

  @Delete('watchlist')
  clearWatchlist() {
    return watchlistCall(() => this.service.clearWatchlist());
  }

  /** 浏览器一次性迁入本机旧清单与删除记录：{ codes: string[], tombstones: [{code, deletedAt}] } */
  @Post('watchlist/import')
  importWatchlist(@Body() body: unknown) {
    return watchlistCall(() => this.service.importWatchlist(body));
  }

  @Post('watchlist/analyze')
  async analyzeWatchlist() {
    try {
      return await this.service.analyzeWatchlist();
    } catch (error) {
      throw new BadRequestException(
        error instanceof Error ? error.message : '批量分析失败'
      );
    }
  }

  @Post('watchlist/:code')
  addWatchlist(@Param('code') code: string) {
    return watchlistCall(() => this.service.addToWatchlist(code));
  }

  @Delete('watchlist/:code')
  removeWatchlist(@Param('code') code: string) {
    return watchlistCall(() => this.service.removeFromWatchlist(code));
  }

  @Post('scan')
  async scan(@Body() body: { codes: string[]; min_score?: number; only_bull?: boolean }) {
    if (!body.codes || !Array.isArray(body.codes) || body.codes.length === 0) {
      throw new BadRequestException('股票代码列表不能为空');
    }
    try {
      return await this.service.scanStocks(
        body.codes,
        body.min_score ?? 0,
        body.only_bull ?? false
      );
    } catch (error) {
      throw toBadRequest(error, '扫描失败');
    }
  }

  /** FIR-41：提交扫描后台任务，立即返回 job_id；前端轮询 GET scan/jobs/:id */
  @Post('scan/jobs')
  createScanJob(@Body() body: { codes?: string[]; sectors?: string[]; min_score?: number; only_bull?: boolean }) {
    try {
      return this.service.createScanJob(body?.codes, {
        minScore: body?.min_score ?? 0,
        onlyBull: body?.only_bull ?? false,
      }, body?.sectors);
    } catch (error) {
      if ((error as { statusCode?: number })?.statusCode === 503) {
        throw new ServiceUnavailableException((error as Error).message);
      }
      throw toBadRequest(error, '提交扫描失败');
    }
  }

  @Get('scan/jobs/:id')
  getScanJob(@Param('id') id: string) {
    const job = this.service.getScanJob(id);
    if (!job) {
      throw new NotFoundException('扫描任务不存在或已过期（服务重启会清空任务），请重新扫描');
    }
    return job;
  }

  @Delete('scan/jobs/:id')
  cancelScanJob(@Param('id') id: string) {
    if (!this.service.cancelScanJob(id)) {
      throw new NotFoundException('扫描任务不存在或已过期');
    }
    return this.service.getScanJob(id);
  }

  // ---- FIR-41 第 4 项：自定义板块（服务端，全站共用；错误码与自选股一致：400 / 503） ----
  @Get('custom-sectors')
  getCustomSectors() {
    return watchlistCall(() => this.service.getCustomSectors(), '自定义板块');
  }

  /** 浏览器一次性迁入本机旧的自定义板块：{ sectors: {名称: 代码[]}, tombstones?: [{name, deletedAt}] } */
  @Post('custom-sectors/import')
  importCustomSectors(@Body() body: unknown) {
    return watchlistCall(() => this.service.importCustomSectors(body), '自定义板块');
  }

  @Put('custom-sectors/:name')
  putCustomSector(@Param('name') name: string, @Body() body: unknown) {
    return watchlistCall(() => this.service.putCustomSector(name, body), '自定义板块');
  }

  @Delete('custom-sectors/:name')
  removeCustomSector(@Param('name') name: string) {
    return watchlistCall(() => this.service.removeCustomSector(name), '自定义板块');
  }

  /** FIR-41 第 4 项：扫描范围——板块清单、来源、数据日期、核对状态 */
  @Get('sectors')
  sectors() {
    try {
      return this.service.listSectors();
    } catch (error) {
      throw new ServiceUnavailableException(error instanceof Error ? error.message : '板块清单不可用');
    }
  }

  @Post('sector/:code/scan')
  async sectorScan(@Param('code') code: string) {
    try {
      return await this.service.scanSector(code);
    } catch (error) {
      throw new BadRequestException(
        error instanceof Error ? error.message : '板块扫描失败'
      );
    }
  }

  @Get('sync/config')
  syncConfig() {
    return this.service.getSyncConfig();
  }

  @Post('sync/pull')
  syncPull() {
    const result = this.service.syncPull();
    throw new BadRequestException(result.error);
  }
}

function errorCodeOf(err: unknown): string | undefined {
  return (err as any)?.errorCode;
}

/** 400 映射：保留纯口径层的机器错误码（INVALID_CODE / UNSUPPORTED_CODE），消息文案随错误原样回传。 */
function toBadRequest(error: unknown, fallback: string): BadRequestException {
  const msg = error instanceof Error ? error.message : fallback;
  const code = errorCodeOf(error);
  return code
    ? new BadRequestException({ message: msg, error: code, statusCode: 400 })
    : new BadRequestException(msg);
}

/** 自选股接口统一错误映射：400 输入错误 / 503 存储不可用 / 其它 500 */
async function watchlistCall<T>(fn: () => Promise<T>, label = '自选股'): Promise<T> {
  try {
    return await fn();
  } catch (error) {
    const status = (error as any)?.statusCode;
    const msg = error instanceof Error ? error.message : String(error);
    if (status === 400) throw toBadRequest(error, msg);
    if (status === 503) throw new ServiceUnavailableException(msg);
    throw new HttpException(`${label}存储出错：${msg}`, 500);
  }
}
