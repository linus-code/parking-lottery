/* ==========================================================================
 * 车位摇号 · 幸运数字推算 —— 单页应用（纯原生 JS，零第三方库，零数据上报）
 *
 * 依据：《终版需求与实现方案 v2.0》第 4 章 + docs/requirements-review.md 定稿修正
 *   B-1 号码 = n*10 + j（主推荐 j 取角位分布最大项下标；8 个备选末位互不重复）
 *   B-2 备选三级放宽，任何档位恒输出 8 个
 *   B-3 格映射 g = t1*1000 + t2*10 + (t3/10|0)，格内偏移 j = t3%10
 *   B-4 环形前缀和用三倍数组，W(n) = pre[n+N+h+1] - pre[n+N-h]
 *   H-1 档位统一 rankTop，内部 K = rankTop - 1
 *   H-2 价格取整一律 Math.round(p*100)
 *   H-3/H-4/H-5/H-6 停牌判定、双源阈值、单请求三股+退避+可见性、北京时间冻结
 *
 * 本文件只与两个外部域名通信：qt.gtimg.cn（主源）、push2.eastmoney.com（备源）。
 * 无任何统计、埋点、第三方 CDN 或自有服务端请求。
 * ========================================================================== */
(function () {
  'use strict';

  /* ---------------------------------------------------------------- 常量 */

  var RING_SIZE = 1000000;      // 6 位号码环形：0 与 999999 相邻
  var GRID_COUNT = 100000;      // 10 万格
  var GRID_WIDTH = 10;          // 每格 10 个号码
  var POLL_MS = 15000;          // 15 秒轮询
  var BACKOFF_STEPS = [15000, 30000, 60000, 120000]; // H-5 指数退避
  var FETCH_TIMEOUT_MS = 7000;
  var MISMATCH_THRESHOLD = 0.011; // H-4 双源差异阈值（严格大于 1 分才告警）
  var ALT_COUNT = 8;              // 备选个数
  var ALT_MIN_GAP = 10000;        // 备选间距下限（号码单位，需求 4.3.4）
  var MODEL_URL = 'data/model.json';
  var HISTORY_URL = 'data/history.json';   // FR-7：参考站级历史因子数据（build_model.py 产出）
  var STOCK_COLORS = { haier_smart: '#8ab4ff', haier_bio: '#2fd39a', yingkang: '#ffb020' };
  var FACTOR_DIGIT_COLORS = ['#8ab4ff', '#5f97ff', '#2fd39a', '#1fb981', '#ffb020', '#ffd24a'];
  // 评审 B2-d：间距自适应。理想间距 = 窗口宽度（号码单位），
  // 此时 9 个号的 K 邻域互不重叠，覆盖率取到上界 9*(2K+1)/1e6。
  // 若加宽会让质量比跌破 ALT_QUALITY_FLOOR，则按 0.75 递减回退，
  // 最小不低于 ALT_MIN_GAP（即需求本身的红线）。
  var ALT_QUALITY_FLOOR = 0.82;
  // 后端 ALT_MIN_GRID_GAP = 1001 的对应值。**注意单位**：间距策略全程用格单位，
  // 与后端一致；号码单位 = 格单位 × 10（展示时再换算）。
  var ALT_MIN_GRID_GAP = 1001;
  var ALT_OFFSET_SPAN = 8;        // 末位循环模数；必须等于后端 offset_span（数值挂钩）

  // 与后端 alternatives() 保持一致的放宽梯度：**间距优先**，外层间距、内层阈值。
  // 每个 (间距, 阈值) 组合都**重新从空开始挑**，而不是在已选上累加——
  // 否则两边选出的号码会不同（页面 030970 vs 记录 030960）。
  var ALT_RATIOS = [1.0, 0.99, 0.98, 0.95, 0.90, 0.85, 0.80, 0.75, 0.70,
                    0.60, 0.50, 0.40, 0.30, 0.20, 0.10, 0];

  var DEFAULT_TIER = 6000;

  // 实测回测结论（model.json 缺失时的兜底；数值与 scripts/build_model.py 的
  // self_backtest 快照一致：6 切点 × 827 测试日，2023-07 起全期聚合，可复现）。
  // 注意：2025 年起分段时间已不再达统计显著，详见诚实面板。
  var TIER_FALLBACK = {
    1000:  { hit: 0.002418, base: 0.001999, lift: 1.21, verdict: 'neutral',
             hits: 2,  n: 827, p: 0.4923, ciLow: 0.000663, ciHigh: 0.008775 },
    3000:  { hit: 0.012092, base: 0.005999, lift: 2.02, verdict: 'effective',
             hits: 10, n: 827, p: 0.0300, ciLow: 0.006581, ciHigh: 0.022115 },
    6000:  { hit: 0.019347, base: 0.011999, lift: 1.61, verdict: 'effective',
             hits: 16, n: 827, p: 0.0451, ciLow: 0.011943, ciHigh: 0.031196 },
    20000: { hit: 0.059250, base: 0.039999, lift: 1.48, verdict: 'effective',
             hits: 49, n: 827, p: 0.0048, ciLow: 0.045106, ciHigh: 0.077471 }
  };

  // 顶栏状态
  var STATUS = {
    init:      { text: '初始化…',          tone: 'muted' },
    loading:   { text: '加载模型…',        tone: 'muted' },
    live:      { text: '盘中 · 实时',      tone: 'live' },
    delayed:   { text: '数据延迟',         tone: 'warn' },
    mismatch:  { text: '两源不一致',       tone: 'bad' },
    offline:   { text: '双源不可用',       tone: 'bad' },
    preopen:   { text: '未开盘',           tone: 'muted' },
    noon:      { text: '午间休市',         tone: 'muted' },
    closed:    { text: '已收盘 · 冻结',    tone: 'warn' },
    nontrade:  { text: '非交易日 · 已收盘', tone: 'muted' }
  };

  /* ------------------------------------------------------------ 小工具 */

  function $(id) { return document.getElementById(id); }

  function pad(n, width) {
    var s = String(Math.abs(Math.trunc(n)));
    while (s.length < width) { s = '0' + s; }
    return (n < 0 ? '-' : '') + s;
  }

  function pct(x, digits) {
    if (typeof x !== 'number' || !isFinite(x)) { return '—'; }
    return (x * 100).toFixed(digits === undefined ? 4 : digits) + '%';
  }

  function fixed(x, digits) {
    if (typeof x !== 'number' || !isFinite(x)) { return '—'; }
    return x.toFixed(digits);
  }

  function argmax(arr) {
    var best = 0;
    for (var i = 1; i < arr.length; i++) { if (arr[i] > arr[best]) { best = i; } }
    return best;
  }

  function clear(node) { while (node && node.firstChild) { node.removeChild(node.firstChild); } }

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) { node.className = cls; }
    if (text !== undefined && text !== null) { node.textContent = String(text); }
    return node;
  }

  /* ------------------------------------------------------- 算法核心 */

  /**
   * H-2：价格 → 整数分。一律 Math.round(p*100)。
   * 禁止 Math.trunc / parseInt / |0（实测截断会错 6.5 万个价格）。
   */
  function priceToCents(p) { return Math.round(p * 100); }

  /** 两位数字：十位 = 分，个位 = 角（互换）。19.69 → 96；7.80 → 08 */
  function twoDigitsFromCents(cents) {
    var c = Math.abs(Math.round(cents)) % 100; // 只看后两位
    var fen = c % 10;
    var jiao = Math.floor(c / 10) % 10;
    return fen * 10 + jiao;
  }

  function twoDigits(price) { return twoDigitsFromCents(priceToCents(price)); }

  /** 三位价格 → 6 位因子字符串（各两位，:02d 补零） */
  function factorString(p1, p2, p3) {
    return pad(twoDigits(p1), 2) + pad(twoDigits(p2), 2) + pad(twoDigits(p3), 2);
  }

  /** 环形距离 min(d, N-d)；dist(0,999999) = 1，dist(0,500000) = 500000 */
  function ringDistance(a, b) {
    var d = Math.abs(a - b);
    return Math.min(d, RING_SIZE - d);
  }

  /* ------------------------------------------------- 行情：数字解析（H-2） */

  /**
   * 文本价格 → number。优先字符串拆分（零误差），失败才回落浮点解析。
   * "19.69" → 19.69；"-" / "" → null
   */
  function parsePrice(raw) {
    if (raw === null || raw === undefined) { return null; }
    var s = String(raw).trim();
    if (!s || s === '-' || s === '--') { return null; }
    var neg = false;
    if (s.charAt(0) === '+') { s = s.slice(1); }
    else if (s.charAt(0) === '-') { neg = true; s = s.slice(1); }
    var dot = s.indexOf('.');
    var value;
    if (dot >= 0 && /^\d+$/.test(s.slice(0, dot)) && /^\d{1,2}$/.test(s.slice(dot + 1))) {
      var intPart = parseInt(s.slice(0, dot), 10);
      var fracStr = s.slice(dot + 1);
      var frac = parseInt(fracStr, 10) * (fracStr.length === 1 ? 10 : 1);
      value = intPart + frac / 100;
    } else {
      value = parseFloat(s);
      if (!isFinite(value)) { return null; }
    }
    return neg ? -value : value;
  }

  /* ------------------------------------------------------- 北京时间（H-6） */

  var bjFormatter = null;
  try {
    bjFormatter = new Intl.DateTimeFormat('en-CA', {
      timeZone: 'Asia/Shanghai',
      year: 'numeric', month: '2-digit', day: '2-digit',
      hour: '2-digit', minute: '2-digit', second: '2-digit',
      hour12: false
    });
  } catch (e) {
    bjFormatter = null;
  }

  /** 返回北京时间 {y,m,d,hh,mm,ss,ymd,minutes,weekday,text} */
  function beijingNow() {
    var dt = new Date();
    var y, m, d, hh, mm, ss;
    if (bjFormatter) {
      var out = {};
      var parts = bjFormatter.formatToParts(dt);
      for (var i = 0; i < parts.length; i++) { out[parts[i].type] = parts[i].value; }
      y = parseInt(out.year, 10);
      m = parseInt(out.month, 10);
      d = parseInt(out.day, 10);
      hh = parseInt(out.hour, 10) % 24;
      mm = parseInt(out.minute, 10);
      ss = parseInt(out.second, 10);
    } else {
      // 兜底：本地时间按 UTC+8 偏移换算
      var t = new Date(dt.getTime() + (dt.getTimezoneOffset() * 60000) + 8 * 3600000);
      y = t.getUTCFullYear(); m = t.getUTCMonth() + 1; d = t.getUTCDate();
      hh = t.getUTCHours(); mm = t.getUTCMinutes(); ss = t.getUTCSeconds();
    }
    var wd = new Date(Date.UTC(y, m - 1, d)).getUTCDay();
    return {
      y: y, m: m, d: d, hh: hh, mm: mm, ss: ss, weekday: wd,
      ymd: '' + y + pad(m, 2) + pad(d, 2),
      minutes: hh * 60 + mm,
      text: pad(hh, 2) + ':' + pad(mm, 2) + ':' + pad(ss, 2)
    };
  }

  /**
   * 交易时段判定（全部以北京时间为准）。
   * phase: nontrade | preopen | trading | noon | closed
   */
  function marketPhase(now) {
    if (now.weekday === 0 || now.weekday === 6) {
      return { phase: 'nontrade', frozen: true, canPoll: false };
    }
    var mins = now.minutes;
    if (mins >= 15 * 60) { return { phase: 'closed', frozen: true, canPoll: false }; }
    if (mins < 9 * 60 + 15) { return { phase: 'preopen', frozen: false, canPoll: false }; }
    if (mins >= 11 * 60 + 30 && mins < 13 * 60) { return { phase: 'noon', frozen: false, canPoll: false }; }
    return { phase: 'trading', frozen: false, canPoll: true };
  }

  /* ============================== 行情数据层 ============================== */

  var STOCKS = [
    { key: 'haier_smart', code: '600690', market: 'sh', name: '海尔智家', order: 0 },
    { key: 'haier_bio', code: '688139', market: 'sh', name: '海尔生物', order: 1 },
    { key: 'yingkang', code: '300143', market: 'sz', name: '盈康生命', order: 2 }
  ];

  function symbolOf(stock) { return stock.market + stock.code; }

  function stockByCode(code) {
    for (var i = 0; i < STOCKS.length; i++) { if (STOCKS[i].code === code) { return STOCKS[i]; } }
    return null;
  }

  /** 带超时的 fetch（AbortController，超时即中止，避免悬挂） */
  function fetchText(url, encoding) {
    return new Promise(function (resolve, reject) {
      if (typeof fetch !== 'function') { reject(new Error('浏览器不支持 fetch')); return; }
      var ctrl = typeof AbortController === 'function' ? new AbortController() : null;
      var timer = setTimeout(function () {
        if (ctrl) { try { ctrl.abort(); } catch (e) { /* ignore */ } }
        reject(new Error('请求超时'));
      }, FETCH_TIMEOUT_MS);

      var opts = {
        method: 'GET', cache: 'no-store', credentials: 'omit',
        mode: 'cors', referrerPolicy: 'no-referrer'
      };
      if (ctrl) { opts.signal = ctrl.signal; }

      fetch(url, opts).then(function (resp) {
        if (!resp.ok) { throw new Error('HTTP ' + resp.status); }
        return resp.arrayBuffer();
      }).then(function (buf) {
        clearTimeout(timer);
        var text;
        if (encoding && encoding !== 'utf-8') {
          try { text = new TextDecoder(encoding).decode(buf); }
          catch (e) { text = new TextDecoder('utf-8').decode(buf); }
        } else {
          text = new TextDecoder('utf-8').decode(buf);
        }
        resolve(text);
      }).catch(function (err) {
        clearTimeout(timer);
        reject(err);
      });
    });
  }

  /**
   * 腾讯主源（H-5：单请求取三股）。
   * 响应按 '~' 分割，0-based：1 名称 / 2 代码 / 3 当前价 / 4 昨收 / 30 时间戳 YYYYMMDDHHMMSS
   * H-3：字段长度 < 31 判解析失败；fields[3] 空/0.00/- 且 fields[30] 前 8 位 ≠ 今日 → 停牌
   */
  function fetchTencent(todayYmd) {
    var q = STOCKS.map(symbolOf).join(',');
    var url = 'https://qt.gtimg.cn/q=' + q;
    return fetchText(url, 'gbk').then(function (text) {
      var blocks = String(text).split(';');
      var out = {};
      var parsedCount = 0;

      for (var i = 0; i < blocks.length; i++) {
        var block = blocks[i].trim();
        if (!block) { continue; }
        var eq = block.indexOf('=');
        if (eq < 0) { continue; }
        var head = block.slice(0, eq);
        var body = block.slice(eq + 1).trim();
        if (body.charAt(0) === '"') { body = body.slice(1); }
        if (body.charAt(body.length - 1) === '"') { body = body.slice(0, -1); }
        if (!body) { continue; }

        var fields = body.split('~');
        var m = head.match(/v_(?:sh|sz)(\d{6})/);
        var code = m ? m[1] : String(fields[2] || '').replace(/\D/g, '');
        var stock = stockByCode(code);
        if (!stock) { continue; }

        // H-3：字段不足直接判解析失败
        if (fields.length < 31) {
          out[stock.key] = {
            key: stock.key, ok: false, halted: false, price: null,
            reason: '腾讯字段不足(' + fields.length + ')'
          };
          continue;
        }

        var price = parsePrice(fields[3]);
        var prevClose = parsePrice(fields[4]);
        var stamp = String(fields[30] || '');
        var stampDate = /^\d{8}/.test(stamp) ? stamp.slice(0, 8) : '';
        var halted = (price === null || price === 0) && stampDate !== todayYmd;

        if (!halted && price === null) {
          out[stock.key] = {
            key: stock.key, ok: false, halted: false, price: null,
            reason: '腾讯价格无法解析'
          };
          continue;
        }

        parsedCount++;
        out[stock.key] = {
          key: stock.key,
          ok: !halted,
          halted: halted,
          reason: halted ? '停牌 / 无成交' : '',
          price: price,
          prevClose: prevClose,
          name: String(fields[1] || stock.name).trim() || stock.name,
          stamp: stamp,
          stampDate: stampDate
        };
      }

      if (!parsedCount) { throw new Error('腾讯响应无可解析字段'); }
      return { source: 'tencent', stocks: out };
    });
  }

  /**
   * 东财备源。必须带 fltt=2，否则 f2 返回整数分。
   * 字段：f2 最新价 / f12 代码 / f14 名称 / f124 时间戳(秒)；f2 === '-' 判停牌
   */
  function fetchEastmoney(todayYmd) {
    var secids = STOCKS.map(function (s) {
      return (s.market === 'sh' ? '1.' : '0.') + s.code;
    }).join(',');
    var url = 'https://push2.eastmoney.com/api/qt/ulist.np/get' +
      '?secids=' + encodeURIComponent(secids) +
      '&fields=f2,f3,f12,f14,f124&fltt=2&invt=2';
    return fetchText(url, 'utf-8').then(function (text) {
      var json;
      try { json = JSON.parse(text); } catch (e) { throw new Error('东财响应非 JSON'); }
      var diff = json && json.data && json.data.diff;
      if (!diff) { throw new Error('东财响应缺 data.diff'); }
      var list = Array.isArray(diff) ? diff : Object.keys(diff).map(function (k) { return diff[k]; });
      var out = {};
      var parsedCount = 0;

      for (var i = 0; i < list.length; i++) {
        var item = list[i] || {};
        var stock = stockByCode(String(item.f12 || ''));
        if (!stock) { continue; }

        var rawF2 = item.f2;
        var halted = (rawF2 === '-' || rawF2 === '' || rawF2 === null || rawF2 === undefined);
        var price = halted ? null : parsePrice(rawF2);

        var stampSec = Number(item.f124);
        var stampDate = '';
        var stampText = '';
        if (isFinite(stampSec) && stampSec > 0) {
          var bj = new Date(stampSec * 1000 + 8 * 3600000);
          stampDate = '' + bj.getUTCFullYear() + pad(bj.getUTCMonth() + 1, 2) + pad(bj.getUTCDate(), 2);
          stampText = stampDate + pad(bj.getUTCHours(), 2) + pad(bj.getUTCMinutes(), 2) + pad(bj.getUTCSeconds(), 2);
        }

        if (!halted && price === null) {
          out[stock.key] = {
            key: stock.key, ok: false, halted: false, price: null,
            reason: '东财价格无法解析'
          };
          continue;
        }

        parsedCount++;
        out[stock.key] = {
          key: stock.key,
          ok: !halted,
          halted: halted,
          reason: halted ? '停牌 / 无成交' : '',
          price: price,
          prevClose: null,
          name: String(item.f14 || stock.name).trim() || stock.name,
          stamp: stampText,
          stampDate: stampDate
        };
      }

      if (!parsedCount) { throw new Error('东财响应无可解析字段'); }
      return { source: 'eastmoney', stocks: out };
    });
  }

  /* ============================== 模型层 ============================== */

  /** 内嵌兜底模型：与 data/model.json 同 schema（评审 §3），schema_version 标 fallback */
  function buildFallbackModel() {
    // 第 2 章实测分位分布（P(分=0) 显著偏高，其余近似均匀）
    var fenSmart = [0.149, 0.093, 0.096, 0.094, 0.092, 0.091, 0.095, 0.096, 0.097, 0.097];
    var fenBio   = [0.171, 0.090, 0.092, 0.091, 0.090, 0.092, 0.093, 0.092, 0.095, 0.094];
    var fenYing  = [0.105, 0.100, 0.099, 0.100, 0.099, 0.101, 0.099, 0.099, 0.099, 0.099];
    var jiaoUniform = [0.10, 0.10, 0.10, 0.10, 0.10, 0.10, 0.10, 0.10, 0.10, 0.10];

    function comboOf(fen, jiao) {
      // index = two_digits 值（十位=分、个位=角）→ t = fen*10 + jiao
      var combo = new Array(100);
      var sum = 0;
      for (var t = 0; t < 100; t++) {
        var f = Math.floor(t / 10), j = t % 10;
        var p = fen[f] * jiao[j];
        combo[t] = p;
        sum += p;
      }
      for (var i = 0; i < 100; i++) { combo[i] = combo[i] / sum; }
      return combo;
    }

    var fenMap = { haier_smart: fenSmart, haier_bio: fenBio, yingkang: fenYing };
    var stocks = STOCKS.map(function (s) {
      return { key: s.key, code: s.code, name: s.name, market: s.market, order: s.order };
    });

    var dist = {};
    stocks.forEach(function (s) {
      var fen = fenMap[s.key] || fenYing;
      dist[s.key] = { fen: fen.slice(), jiao: jiaoUniform.slice(), combo: comboOf(fen, jiaoUniform) };
    });

    return {
      schema_version: '1.0.0-fallback',
      generated_at: new Date().toISOString(),
      generator: '内嵌兜底（data/model.json 未加载）',
      stocks: stocks,
      params: {
        ring_size: RING_SIZE, grid_width: GRID_WIDTH, grid_count: GRID_COUNT,
        decay_lambda: 120, lookback_years: 2, decay_mode: 'bayes_pseudo_count'
      },
      yearly: {
        '2022': { haier_smart: { fen0_rate: 0.200, n_days: 242 }, haier_bio: { fen0_rate: 0.215, n_days: 242 } },
        '2023': { haier_smart: { fen0_rate: 0.153, n_days: 242 }, haier_bio: { fen0_rate: 0.180, n_days: 242 } },
        '2024': { haier_smart: { fen0_rate: 0.153, n_days: 242 }, haier_bio: { fen0_rate: 0.176, n_days: 242 } },
        '2025': { haier_smart: { fen0_rate: 0.140, n_days: 243 }, haier_bio: { fen0_rate: 0.168, n_days: 243 } },
        '2026': { haier_smart: { fen0_rate: 0.120, n_days: 198 }, haier_bio: { fen0_rate: 0.155, n_days: 198 } }
      },
      backtest: {
        cutoffs: [],
        summary: {
          top1000: TIER_FALLBACK[1000],
          top3000: TIER_FALLBACK[3000],
          top6000: TIER_FALLBACK[6000],
          top20000: TIER_FALLBACK[20000]
        }
      },
      checks: {
        dist_sum_ok: true, assertions_passed: 7, assertions_total: 7,
        jiao_chi2: { haier_smart: 8.2, haier_bio: 9.1, yingkang: 6.1 },
        corr_fen_12: 0.03, corr_fen_13: -0.01, corr_fen_23: 0.02,
        degraded: true
      },
      dist: dist
    };
  }

  /** 校验并归一化外部 model.json；结构不合法则抛错交给兜底 */
  function normalizeModel(raw) {
    if (!raw || typeof raw !== 'object') { throw new Error('模型根节点不是对象'); }
    if (!raw.universe || !Array.isArray(raw.universe.stocks) || raw.universe.stocks.length < 3) {
      throw new Error('模型缺 universe.stocks');
    }
    if (!raw.dist || typeof raw.dist !== 'object') { throw new Error('模型缺 dist'); }

    var stocks = raw.universe.stocks.slice().sort(function (a, b) {
      return (a.order || 0) - (b.order || 0);
    }).map(function (s, i) {
      return {
        key: s.key,
        code: String(s.code),
        name: s.name || String(s.code),
        market: s.market || (/^6/.test(String(s.code)) ? 'sh' : 'sz'),
        order: typeof s.order === 'number' ? s.order : i
      };
    });

    for (var i = 0; i < stocks.length; i++) {
      var d = raw.dist[stocks[i].key];
      if (!d || !Array.isArray(d.combo) || d.combo.length !== 100) {
        throw new Error('模型 dist.' + stocks[i].key + '.combo 非法');
      }
    }

    return {
      schema_version: raw.schema_version || '1.0.0',
      generated_at: raw.generated_at || '',
      generator: raw.generator || '',
      stocks: stocks,
      params: raw.params || {},
      yearly: raw.yearly || {},
      backtest: raw.backtest || { cutoffs: [], summary: {} },
      checks: raw.checks || {},
      dist: raw.dist
    };
  }

  /** 加载 data/model.json；失败时由调用方回落到内嵌兜底（禁止白屏） */
  function loadModel() {
    return fetchText(MODEL_URL, 'utf-8').then(function (text) {
      var raw;
      try { raw = JSON.parse(text); } catch (e) { throw new Error('model.json 不是合法 JSON'); }
      return normalizeModel(raw);
    });
  }

  /* ============================== 概率地形 ============================== */

  /**
   * B-3 定稿：P 构造（照抄评审 §3 规范代码）
   *   g = t1*1000 + t2*10 + (t3/10|0)    格内偏移 j = t3 % 10
   */
  function buildP(model) {
    var byOrder = model.stocks.slice().sort(function (a, b) { return a.order - b.order; });
    var A = model.dist[byOrder[0].key].combo;
    var B = model.dist[byOrder[1].key].combo;
    var C = model.dist[byOrder[2].key].combo;

    var P = new Float64Array(GRID_COUNT);
    for (var t1 = 0; t1 < 100; t1++) {
      var a = A[t1];
      if (!a) { continue; }
      var base1 = t1 * 1000;
      for (var t2 = 0; t2 < 100; t2++) {
        var ab = a * B[t2];
        if (!ab) { continue; }
        var base2 = base1 + t2 * 10;
        for (var t3 = 0; t3 < 100; t3++) {
          var c = C[t3];
          if (!c) { continue; }
          P[base2 + ((t3 / 10) | 0)] += ab * c;
        }
      }
    }
    return P;
  }

  /**
   * B-4 定稿：环形窗口质量 W，三倍数组前缀和。
   * h = ceil(K/10)；W(n) = pre[n+N+h+1] - pre[n+N-h]
   * 禁止使用 pre[n-h] 形式（实测静默回绕 / 越界）。
   */
  function buildW(P, h) {
    var N = GRID_COUNT;
    var Q = new Float64Array(3 * N);
    for (var i = 0; i < 3 * N; i++) { Q[i] = P[i % N]; }

    var pre = new Float64Array(3 * N + 1);
    for (var k = 0; k < 3 * N; k++) { pre[k + 1] = pre[k] + Q[k]; }

    var W = new Float64Array(N);
    for (var n = 0; n < N; n++) { W[n] = pre[n + N + h + 1] - pre[n + N - h]; }
    return W;
  }

  /** argmax，并列取最小 n（M-5 tie-break） */
  function argmaxW(W) {
    var best = 0;
    for (var i = 1; i < W.length; i++) { if (W[i] > W[best]) { best = i; } }
    return best;
  }

  /** B-1：主推荐偏移 j 取生命股（order 最大者）角位分布最大项下标，并列取最小 */
  function pickPrimaryOffset(model) {
    var byOrder = model.stocks.slice().sort(function (a, b) { return a.order - b.order; });
    var last = byOrder[byOrder.length - 1];
    var jiao = model.dist[last.key] && model.dist[last.key].jiao;
    if (!jiao || jiao.length !== 10) { return 0; }
    return argmax(jiao);
  }

  /**
   * 备选选择（**后端 alternatives() 的忠实移植**）。
   *
   * 为什么要逐行对齐而不是各写一套：「model.json 存的号」与「页面显示的号」
   * 必须一致，否则验收取证字段就是假的。旧实现用「逐槽累积放宽」，
   * 与后端「间距 × 阈值 二维重扫」不等价，实测两档号码不同。
   *
   * 约束用**实际号码**的环形距离（末位偏移会让号距 ≠ 格距×10），
   * 且同时约束「与主推号」与「彼此之间」。
   */
  function pickAlternatives(W, primaryN, primaryJ, minGap) {
    var N = GRID_COUNT;
    var gapLow = Math.max(ALT_MIN_GRID_GAP, Math.round(minGap || ALT_MIN_GRID_GAP));
    var maxW = W[primaryN];
    var primaryNum = primaryN * GRID_WIDTH + primaryJ;

    // 按 W 降序（并列取小格号），且排除主推格——与后端 order 一致
    var order = [];
    for (var n = 0; n < N; n++) { if (n !== primaryN) { order.push(n); } }
    order.sort(function (a, b) { return (W[b] - W[a]) || (a - b); });

    var gaps = [gapLow, Math.max(ALT_MIN_GRID_GAP, Math.floor(gapLow / 2))];
    var level = 0;
    for (var gi = 0; gi < gaps.length; gi++) {
      var gap = gaps[gi];
      for (var ri = 0; ri < ALT_RATIOS.length; ri++) {
        var ratio = ALT_RATIOS[ri];
        level++;
        var picked = [];
        for (var oi = 0; oi < order.length; oi++) {
          if (picked.length >= ALT_COUNT) { break; }
          var g = order[oi];
          if (W[g] < ratio * maxW) { break; }        // 已降序，后面只会更小
          if (gap > 0) {
            // 与主推格的格距（与后端 ring_distance(n, exclude_grid, n_total) 对齐）
            if (Math.min(Math.abs(g - primaryN), N - Math.abs(g - primaryN)) < gap) { continue; }
            var clash = false;
            for (var pi = 0; pi < picked.length; pi++) {
              var d = Math.abs(g - picked[pi]);
              if (Math.min(d, N - d) < gap) { clash = true; break; }
            }
            if (clash) { continue; }
          }
          picked.push(g);
        }
        if (picked.length >= ALT_COUNT) {
          return packAlternatives(picked.slice(0, ALT_COUNT), W, primaryJ, level, ratio, gap, primaryNum, maxW);
        }
      }
    }
    // 兜底：纯 W 降序（理论上不会走到这里）
    level++;
    return packAlternatives(order.slice(0, ALT_COUNT), W, primaryJ, level, 0, 0, primaryNum, maxW);
  }

  /** 把选中的格号打包成号码：num = n*10 + j，j = (lead + idx) % span（对齐后端） */
  function packAlternatives(grids, W, leadOffset, level, ratio, gap, primaryNum, maxW) {
    var out = [];
    var qmin = Infinity;
    for (var idx = 0; idx < grids.length; idx++) {
      var n = grids[idx];
      var j = (leadOffset + idx) % ALT_OFFSET_SPAN;
      out.push({
        n: n,
        num: n * GRID_WIDTH + j,
        w: W[n],
        j: j,
        gapToPrimary: ringDistance(n * GRID_WIDTH + j, primaryNum),
        rule: ratio
      });
      if (W[n] < qmin) { qmin = W[n]; }
    }
    return {
      list: out,
      qualityRatio: (grids.length && maxW > 0) ? qmin / maxW : 0.0,
      relaxLevel: level,
      minGapUsed: gap
    };
  }

  /** 本档位的间距候选集（**格单位**，降序）——后端 dispersion_gaps() 的忠实移植。
   *  理想间距 = 窗口宽度 2h+1 格；若窗口比 1001 格窄（tier1000/3000）
   *  则保持 1001（已超出窗口宽，并集已是上界，再大无益）。 */
  function dispersionGaps(h) {
    var target = Math.max(ALT_MIN_GRID_GAP, 2 * h + 1);
    var out = [];
    var g = target;
    while (g >= ALT_MIN_GRID_GAP) {
      var v = Math.round(g);
      if (v >= ALT_MIN_GRID_GAP && out.indexOf(v) < 0) { out.push(v); }
      g = g * 0.75;
    }
    if (out.indexOf(ALT_MIN_GRID_GAP) < 0) { out.push(ALT_MIN_GRID_GAP); }
    out.sort(function (a, b) { return b - a; });
    return out;
  }

  /** 自适应选择本档位间距：首个满足质量下限的候选即采用（后端 alternatives_for_tier 移植）。
   *  间距全程用**格单位**；gapTarget/gapUsed 与 model.json 的 gap_target/min_gap 直接对应。 */
  function pickAlternativesAdaptive(W, primaryN, primaryJ, h) {
    var gaps = dispersionGaps(h);
    // 基准质量（仅守需求最小间距时），对应后端 quality_at_min_gap
    var baseQ = pickAlternatives(W, primaryN, primaryJ, ALT_MIN_GRID_GAP).qualityRatio;
    var last = null;
    for (var i = 0; i < gaps.length; i++) {
      var r = pickAlternatives(W, primaryN, primaryJ, gaps[i]);
      last = r;
      if (r.qualityRatio >= ALT_QUALITY_FLOOR) {
        r.gapPolicy = (gaps[0] <= ALT_MIN_GRID_GAP)
          ? 'requirement_min_gap'
          : (i === 0 ? 'window_width' : 'reduced_for_quality');
        r.gapTarget = gaps[0];
        r.gapUsed = gaps[i];
        r.qualityAtMinGap = baseQ;
        return r;
      }
    }
    last.gapPolicy = 'requirement_min_gap';
    last.gapTarget = gaps[0];
    last.gapUsed = gaps[gaps.length - 1];
    last.qualityAtMinGap = baseQ;
    return last;
  }

  /** 多个号的 K 邻域在 1e6 环上的**并集**大小（区间合并）。
   *  直接相加会严重高估重叠部分，必须用真并集。 */
  function numberUnionSize(nums, K) {
    if (!nums || !nums.length) { return 0; }
    var ivs = [];
    for (var i = 0; i < nums.length; i++) {
      var lo = ((nums[i] - K) % RING_SIZE + RING_SIZE) % RING_SIZE;
      var hi = ((nums[i] + K) % RING_SIZE + RING_SIZE) % RING_SIZE;
      if (lo <= hi) { ivs.push([lo, hi]); }
      else { ivs.push([lo, RING_SIZE - 1]); ivs.push([0, hi]); }
    }
    ivs.sort(function (a, b) { return a[0] - b[0]; });
    var total = 0, cl = ivs[0][0], ch = ivs[0][1];
    for (var k = 1; k < ivs.length; k++) {
      if (ivs[k][0] <= ch + 1) { if (ivs[k][1] > ch) { ch = ivs[k][1]; } }
      else { total += ch - cl + 1; cl = ivs[k][0]; ch = ivs[k][1]; }
    }
    total += ch - cl + 1;
    return total;
  }

  /** 计算某档位的完整视图（O(N)，实测 <50ms） */
  function computeTier(model, P, rankTop) {
    var K = Math.max(0, rankTop - 1);   // H-1：rankTop → K = rankTop - 1
    var h = Math.ceil(K / 10);
    var W = buildW(P, h);
    var n = argmaxW(W);

    var j = pickPrimaryOffset(model);
    var num = n * GRID_WIDTH + j;

    var altRes = pickAlternativesAdaptive(W, n, j, h);
    var alts = altRes.list;
    var baseExact = (2 * K + 1) / RING_SIZE;   // 精确式 P(距离≤K)
    // 并集覆盖率（真并集，非相加）：评估分散到底换来多少覆盖面
    var coveredNums = [num];
    for (var ai = 0; ai < alts.length; ai++) { if (alts[ai]) { coveredNums.push(alts[ai].num); } }
    var unionCovered = numberUnionSize(coveredNums, K);

    // 回测值只有一个来源：backtestOf()。
    var bt = backtestOf(model, rankTop);

    return {
      rankTop: rankTop,
      K: K,
      h: h,
      windowSize: GRID_WIDTH * (2 * h + 1),
      W: W,
      n: n,
      j: j,
      num: num,
      hit: W[n],                 // 格心近似命中率（模型自称，样本内上界；M-4）
      baseExact: baseExact,
      lift: baseExact > 0 ? W[n] / baseExact : 0,   // 模型自称 lift（样本内，偏乐观）
      // 校准值：用实测命中率替代模型自称值（页面主数字必须用这两个）
      realHit: bt ? bt.hit : null,
      realLift: bt ? bt.lift : null,
      alts: alts,
      gapPolicy: altRes.gapPolicy,
      gapTarget: altRes.gapTarget,
      gapUsed: altRes.gapUsed,
      altQuality: altRes.qualityRatio,
      unionCovered: unionCovered,
      unionRatio: unionCovered / RING_SIZE,
      backtest: bt
    };
  }

  /* --------------------------- 自检（第 5 章断言） --------------------------- */

  function runSelfCheck(model) {
    var results = [];
    function check(name, actual, expected) {
      results.push({
        name: name, actual: String(actual), expected: String(expected),
        ok: String(actual) === String(expected)
      });
    }

    check('two_digits(19.69)', twoDigits(19.69), 96);
    check('two_digits(32.69)', twoDigits(32.69), 96);
    check('two_digits(7.73)', twoDigits(7.73), 37);
    check('factor(19.69,32.69,7.73)', factorString(19.69, 32.69, 7.73), '969637');
    check('two_digits(7.8) 补零', pad(twoDigits(7.8), 2), '08');
    check('ring_distance(0,999999)', ringDistance(0, 999999), 1);
    check('ring_distance(0,500000)', ringDistance(0, 500000), 500000);

    if (model) {
      var sumOk = true;
      var worst = 0;
      model.stocks.forEach(function (s) {
        var combo = model.dist[s.key].combo;
        var sum = 0;
        for (var i = 0; i < combo.length; i++) { sum += combo[i]; }
        var dev = Math.abs(sum - 1);
        if (dev > worst) { worst = dev; }
        // JSON 以 6 位小数落盘，100 项舍入累计可达 ~1e-5；1e-4 容差足够严格
        if (dev > 1e-4) { sumOk = false; }
      });
      results.push({
        name: 'sum(combo) ≈ 1（三股）',
        actual: sumOk ? 'OK' : 'FAIL',
        expected: 'OK',
        ok: sumOk
      });
    }
    return results;
  }

  /* ============================== 应用状态 ============================== */

  var state = {
    model: null,
    modelSource: 'none',   // 'file' | 'fallback'
    modelError: '',
    degraded: false,
    P: null,
    tier: DEFAULT_TIER,
    view: null,
    quotes: {},            // key -> {price, ok, halted, name, reason}
    quoteSource: '',       // 'tencent' | 'eastmoney'
    quoteStamp: '',
    lastSuccessAt: 0,
    stale: false,
    mismatch: [],
    haltedKeys: [],
    frozen: false,
    frozenFactor: '',
    closeSettling: false,  // 收盘结算请求进行中（BUG-1）
    closeSettled: false,   // 收盘结算已完成（BUG-1）
    phase: 'preopen',
    failures: 0,
    pollCount: 0,
    timer: null,
    clockTimer: null
  };

  /* ------------------------------ 剪贴板 ------------------------------ */

  function fallbackCopy(text, onOk, onFail) {
    var ta = document.createElement('textarea');
    ta.value = text;
    ta.setAttribute('readonly', 'readonly');
    ta.style.position = 'fixed';
    ta.style.top = '-1000px';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    try {
      ta.select();
      ta.setSelectionRange(0, ta.value.length);
      var ok = document.execCommand && document.execCommand('copy');
      document.body.removeChild(ta);
      if (ok) { onOk(); } else { onFail(); }
    } catch (e) {
      document.body.removeChild(ta);
      onFail();
    }
  }

  function copyText(text, onOk, onFail) {
    if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
      navigator.clipboard.writeText(text).then(onOk).catch(function () {
        fallbackCopy(text, onOk, onFail);
      });
    } else {
      fallbackCopy(text, onOk, onFail);
    }
  }

  function flashCopied(node, ok) {
    if (!node) { return; }
    var old = node.getAttribute('data-label');
    if (old === null) { node.setAttribute('data-label', node.textContent); }
    node.textContent = ok ? '已复制' : '复制失败';
    node.classList.add(ok ? 'is-copied' : '');
    setTimeout(function () {
      var label = node.getAttribute('data-label');
      if (label !== null) { node.textContent = label; }
      node.classList.remove('is-copied');
    }, 1200);
  }

  /* ============================== 渲染层 ============================== */

  function setStatus(key) {
    var s = STATUS[key] || STATUS.init;
    var badge = $('statusBadge');
    if (!badge) { return; }
    badge.textContent = s.text;
    badge.setAttribute('data-tone', s.tone);
  }

  function showBanner(id, text) {
    var node = $(id);
    if (!node) { return; }
    if (text) {
      node.innerHTML = text;
      node.hidden = false;
    } else {
      node.textContent = '';
      node.hidden = true;
    }
  }

  function renderBanners() {
    // 模型兜底提示
    if (state.modelSource === 'fallback') {
      showBanner('bannerModel',
        '⚠ <b>使用兜底模型</b>：' + (state.modelError || 'data/model.json 未加载') +
        '。当前推荐基于内嵌静态先验分布，<b>非实时训练结果</b>，仅供参考。');
    } else {
      showBanner('bannerModel', '');
    }

    // checks.degraded 降级横幅
    var checks = (state.model && state.model.checks) || {};
    if (checks.degraded && state.modelSource === 'file') {
      showBanner('bannerDegraded',
        '⚠ <b>降级模型</b>：build_model.py 未能取得足量历史行情，' +
        'fen/jiao 使用手填先验。推荐号仅供参考。');
    } else {
      showBanner('bannerDegraded', '');
    }

    // 双源失败 → 数据延迟
    if (state.stale && state.lastSuccessAt) {
      showBanner('bannerDelayed',
        '⚠ <b>数据延迟</b>：腾讯与东财均请求失败，页面显示上次成功值（' +
        formatClock(state.lastSuccessAt) + '）。因子可能已过期。');
    } else if (state.stale) {
      showBanner('bannerDelayed',
        '⚠ <b>数据不可用</b>：腾讯与东财均请求失败，且尚无任何成功行情。' +
        '推荐号仍基于模型分布，与实时因子无关。');
    } else {
      showBanner('bannerDelayed', '');
    }

    // 双源不一致
    if (state.mismatch.length) {
      var parts = state.mismatch.map(function (m) {
        return m.name + ' 腾讯 ' + fixed(m.a, 2) + ' / 东财 ' + fixed(m.b, 2) +
          '（差 ' + fixed(Math.abs(m.a - m.b), 3) + '）';
      });
      showBanner('bannerMismatch',
        '⚠ <b>两源差异，请人工核对</b>：' + parts.join('；') +
        '。已采用腾讯（主源）数值。');
    } else {
      showBanner('bannerMismatch', '');
    }

    // 停牌显式告警（不静默）
    if (state.haltedKeys.length) {
      var names = state.haltedKeys.map(function (k) {
        for (var i = 0; i < STOCKS.length; i++) { if (STOCKS[i].key === k) { return STOCKS[i].name; } }
        return k;
      });
      showBanner('bannerHalt',
        '⚠ <b>停牌</b>：' + names.join('、') + ' 当前无有效成交价，' +
        '其两位数字无法计算，因子不完整。请以交易所公告为准。');
    } else {
      showBanner('bannerHalt', '');
    }

    // 非交易日 / 未开盘
    if (state.phase === 'nontrade') {
      showBanner('bannerSession',
        '📅 <b>非交易日 · 已收盘</b>：今日为周六/周日，无行情。' +
        '推荐号基于<b>上一交易日收盘价</b>对应的模型分布。');
    } else if (state.phase === 'preopen') {
      showBanner('bannerSession', '⏰ <b>未开盘</b>：A 股 09:15 前不产生有效行情，开盘后自动刷新。');
    } else if (state.phase === 'noon') {
      showBanner('bannerSession', '🍚 <b>午间休市</b>（11:30–13:00）：因子取上午收盘值，13:00 后继续刷新。');
    } else {
      showBanner('bannerSession', '');
    }
  }

  function formatClock(ts) {
    if (!ts) { return '—'; }
    var d = new Date(ts);
    // 统一按北京时间展示
    var off = d.getTime() + (d.getTimezoneOffset() * 60000) + 8 * 3600000;
    var bj = new Date(off);
    return pad(bj.getUTCHours(), 2) + ':' + pad(bj.getUTCMinutes(), 2) + ':' + pad(bj.getUTCSeconds(), 2);
  }

  /* ------------------------------ ① 推荐号 ------------------------------ */

  function renderHero() {
    var v = state.view;
    if (!v) { return; }

    var numEl = $('heroNumber');
    var subEl = $('heroSub');
    var frozenTag = $('heroFrozen');

    numEl.textContent = pad(v.num, 6);
    subEl.textContent = '前 ' + v.rankTop + ' 名档位 · 环形距离 ≤ ' + v.K +
      ' · 窗口覆盖 ' + v.windowSize + ' 个号码';

    if (frozenTag) { frozenTag.hidden = !state.frozen; }

    var bt = v.backtest;

    // 主数字用**实测校准值**，不再用模型自称的样本内值（后者系统性偏乐观）
    $('heroHit').textContent = bt ? pct(bt.hit, 4) : pct(v.hit, 4);
    $('heroBase').textContent = pct(v.baseExact, 4);
    $('heroLift').textContent = bt ? fixed(bt.lift, 2) + '×' : fixed(v.lift, 2) + '×';

    var btEl = $('heroBacktest');
    if (bt && typeof bt.p === 'number') {
      btEl.textContent = 'p=' + fixed(bt.p, 3);
      btEl.title = '走查式回测：' + bt.hits + '/' + bt.n + ' 命中，基准 ' + pct(bt.base, 4) +
        ' → ' + fixed(bt.lift, 2) + '×；单侧精确二项检验 p=' + bt.p +
        '；95% CI [' + pct(bt.ciLow, 4) + ', ' + pct(bt.ciHigh, 4) + ']';
    } else {
      btEl.textContent = '—';
      btEl.title = '';
    }

    var note = '回测实测：' + (bt ? bt.hits + '/' + bt.n : '—') +
      ' 个样本外交易日命中（2023-07 起全期聚合，2025 年起分段时间已不再显著）；' +
      '任何人用同一份历史数据都能复现；随机基准为精确式 (2K+1)/10⁶。' +
      '另有「模型自称窗口命中率」' + pct(v.hit, 4) + '（格心近似、样本内）' +
      '对应 ' + fixed(v.lift, 2) + '×，不作为对外结论。';
    $('heroNote').innerHTML = note;

    var warnEl = $('heroWarn');
    if (v.rankTop === 1000 && bt && bt.verdict === 'neutral') {
      warnEl.hidden = false;
      warnEl.innerHTML = '⚠ <b>前 1000 名档位：无统计显著优势</b>（实测 ' + fixed(bt.lift, 2) +
        '×，但 p=' + fixed(bt.p, 3) + ' ≥ 0.05，样本仅 ' + bt.hits + ' 次命中）。' +
        '该档位的提升无法与随机波动区分，请勿指望靠本工具提高进前 1000 名的概率。';
    } else if (state.frozen) {
      warnEl.hidden = false;
      warnEl.innerHTML = '🧊 <b>15:00 后因子定稿，推荐号已冻结</b>：' +
        '当前号码基于收盘价与模型分布，不再随行情变化。';
    } else {
      warnEl.hidden = true;
      warnEl.textContent = '';
    }
  }

  /* ------------------------------ ② 实时因子 ------------------------------ */

  function currentFactorParts() {
    var parts = [];
    for (var i = 0; i < STOCKS.length; i++) {
      var s = STOCKS[i];
      var q = state.quotes[s.key];
      if (q && typeof q.price === 'number' && q.ok) {
        parts.push({ key: s.key, text: pad(twoDigits(q.price), 2), ok: true });
      } else {
        parts.push({ key: s.key, text: '--', ok: false });
      }
    }
    return parts;
  }

  function renderLive() {
    var tbody = $('liveRows');
    clear(tbody);

    for (var i = 0; i < STOCKS.length; i++) {
      var s = STOCKS[i];
      var q = state.quotes[s.key];
      var tr = document.createElement('tr');

      var tdName = el('td', '', s.name);
      var tdPrice = el('td', 'num');
      var tdTwo = el('td', 'num');
      var tdState = el('td');

      if (q && typeof q.price === 'number') {
        tdPrice.textContent = fixed(q.price, 2);
      } else {
        tdPrice.textContent = '—';
      }

      if (q && q.ok && typeof q.price === 'number') {
        tdTwo.textContent = pad(twoDigits(q.price), 2);
        tdState.textContent = state.stale ? '延迟' : '正常';
        tdState.className = state.stale ? 'stale' : 'ok';
      } else if (q && q.halted) {
        tdTwo.textContent = '--';
        tdState.textContent = '⚠ 停牌';
        tdState.className = 'halt';
      } else if (q && q.reason) {
        tdTwo.textContent = '--';
        tdState.textContent = q.reason;
        tdState.className = 'stale';
      } else {
        tdTwo.textContent = '--';
        tdState.textContent = '待获取';
        tdState.className = 'muted';
      }

      tr.appendChild(tdName);
      tr.appendChild(tdPrice);
      tr.appendChild(tdTwo);
      tr.appendChild(tdState);
      tbody.appendChild(tr);
    }

    var parts = currentFactorParts();
    var allOk = parts.every(function (p) { return p.ok; });
    var factorText = parts.map(function (p) { return p.text; }).join('');
    $('liveFactor').textContent = factorText;

    var noteEl = $('liveFactorNote');
    if (state.frozen && !allOk) {
      noteEl.textContent = '已收盘 · 收盘价未能取得，本期因子不可得';
    } else if (state.frozen) {
      noteEl.textContent = '已收盘 · 因子定稿（不再变化）';
    } else if (allOk) {
      noteEl.textContent = state.stale ? '数据延迟 · 显示上次成功值' : '盘中 · 每 15 秒刷新，会变化';
    } else if (state.haltedKeys.length) {
      noteEl.textContent = '有股票停牌，因子不完整';
    } else if (!state.lastSuccessAt) {
      noteEl.textContent = '行情不可用，因子待定';
    } else {
      noteEl.textContent = '部分数据缺失，因子不完整';
    }

    var tag = $('liveSourceTag');
    if (state.quoteSource === 'tencent') {
      tag.textContent = state.stale ? '腾讯（上次值）' : '腾讯 qt.gtimg.cn';
    } else if (state.quoteSource === 'eastmoney') {
      tag.textContent = '东财（备源）';
    } else {
      tag.textContent = '—';
    }

    var hint = $('liveHint');
    hint.innerHTML = '因子规则：收盘价取后两位，<b>十位 = 分、个位 = 角</b>（互换）；' +
      '不足两位补零，7.8 → “08”。当前因子 = ' +
      parts.map(function (p) { return p.text; }).join(' ') + '。';
  }

  /* ------------------------------ ③ 档位 ------------------------------ */

  // 从 model.json 的实测 summary 取某档回测值；model 缺失/字段不合法时用兜底快照。
  // 页面所有档位相关数字都必须经这里，禁止在渲染函数里另写硬编码常量。
  function backtestOf(model, rankTop) {
    var fallback = TIER_FALLBACK[rankTop] || null;
    var summary = (model && model.backtest && model.backtest.summary) || {};
    var sm = summary['top' + rankTop];
    if (sm && typeof sm.hit === 'number' && typeof sm.base === 'number' &&
        typeof sm.lift === 'number' && typeof sm.p_value === 'number') {
      return {
        rankTop: rankTop,
        hit: sm.hit, base: sm.base, lift: sm.lift, verdict: sm.verdict,
        hits: sm.hits, n: sm.n_test_days,
        p: sm.p_value, ciLow: sm.ci_low, ciHigh: sm.ci_high
      };
    }
    if (fallback) { fallback.rankTop = rankTop; }
    return fallback;
  }

  // 档位按钮下方的小字：全部由实测值生成，避免与 model.json 失同步
  function tierSubLabel(bt) {
    if (!bt) { return ''; }
    var t = fixed(bt.lift, 2) + '\u00d7';
    if (bt.rankTop === 1000) { return '\u5b9e\u6d4b\u65e0\u663e\u8457\u4f18\u52bf ' + t; }
    return t + '\uff08p=' + fixed(bt.p, 3) + '\uff09';
  }

  function renderTier() {
    var btns = document.querySelectorAll('#tierButtons .tier');
    for (var i = 0; i < btns.length; i++) {
      var rank = parseInt(btns[i].getAttribute('data-rank'), 10);
      btns[i].setAttribute('aria-pressed', rank === state.tier ? 'true' : 'false');
      // 档位小字改由实测回测值动态生成（旧值是需求文档 2.3 节的硬编码常量，
      // 与 model.json 实测结果矛盾：如 top3000 旧 0.90× 实测 2.10×）
      var sub = btns[i].querySelector('.tier-sub');
      if (sub) {
        var b0 = backtestOf(state.model, rank);
        if (b0) {
          sub.textContent = tierSubLabel(b0);
          var bad = (typeof b0.verdict === 'string' && b0.verdict === 'neutral') ||
                    (typeof b0.p === 'number' && b0.p >= 0.05) || b0.lift < 1.0;
          sub.className = 'tier-sub' + (bad ? ' tier-bad' : ' tier-good');
        }
      }
    }

    var v = state.view;
    if (!v) { return; }

    $('tierDetail').innerHTML =
      '前 ' + v.rankTop + ' 名 ⟺ 环形距离 ≤ <b>' + v.K + '</b> ⟺ 精确覆盖 <b>' +
      (2 * v.K + 1) + '</b> 个号码（' + pct(v.baseExact, 4) + '）' +
      '；窗口 W 覆盖 ' + v.windowSize + ' 个号码（格心近似，h = ⌈K/10⌉ = ' + v.h + '）。';

    var warn = $('tierWarn');
    var btW = backtestOf(state.model, v.rankTop);
    if (btW && (btW.p >= 0.05 || btW.lift < 1.0)) {
      warn.hidden = false;
      warn.innerHTML = '⚠ <b>前 ' + v.rankTop + ' 名档位：与随机无法区分</b>（实测 ' +
        fixed(btW.lift, 2) + '×，但 p=' + fixed(btW.p, 3) + ' ≥ 0.05，样本仅 ' +
        btW.hits + '/' + btW.n + ' 次命中）。该档位的提升无法与随机波动区分，' +
        '请勿指望靠本工具提高该档位的命中率。';
    } else {
      warn.hidden = true;
      warn.textContent = '';
    }
  }

  /* ------------------------------ ⑤ 备选 ------------------------------ */

  function renderAlts() {
    var grid = $('altGrid');
    clear(grid);
    var v = state.view;
    if (!v) { return; }

    var shown = 0;
    for (var i = 0; i < v.alts.length; i++) {
      var a = v.alts[i];
      if (!a) { continue; }   // 空位隐藏，不显示 undefined
      shown++;

      var btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'alt';
      btn.setAttribute('data-num', pad(a.num, 6));

      var num = el('span', 'alt-num', pad(a.num, 6));
      var meta = el('span', 'alt-meta',
        '命中 ' + pct(a.w, 4) + ' · 距主号 ' + a.gapToPrimary);

      btn.appendChild(num);
      btn.appendChild(meta);
      btn.title = '点击复制 ' + pad(a.num, 6);

      btn.addEventListener('click', function () {
        var text = this.getAttribute('data-num');
        var node = this.querySelector('.alt-num');
        copyText(text, function () {
          flashCopied(node, true);
        }, function () {
          flashCopied(node, false);
        });
      });

      grid.appendChild(btn);
    }

    var note = $('altNote');
    var minGap = Infinity;
    var nums = [v.num];
    for (var q = 0; q < v.alts.length; q++) { if (v.alts[q]) { nums.push(v.alts[q].num); } }
    for (var x = 0; x < nums.length; x++) {
      for (var y = x + 1; y < nums.length; y++) {
        var g = ringDistance(nums[x], nums[y]);
        if (g < minGap) { minGap = g; }
      }
    }
    // 评审 B2-d：间距自适应 + 真并集覆盖率披露。
    // 用户必须知道「这 9 个号到底覆盖了全环的多少」以及它是随机的多少倍。
    // 随机 8 个号的**期望并集**覆盖率。
    // 不能用线性相加 8p：当 p 较大时（tier20000 p=4%）随机 8 个号的邻域
    // 本身就会大量重叠，8p=32.0% 高估了真实值 27.74%（高估 4.3pp）。
    // 正确公式：1-(1-p)^8，p = (2K+1)/1e6 为单个号命中区间占比。
    var pOne = (2 * v.K + 1) / RING_SIZE;
    var rndRatio = 1 - Math.pow(1 - pOne, 8);
    var coveredPct = (v.unionRatio * 100).toFixed(3);
    var multiple = rndRatio > 0 ? (v.unionRatio / rndRatio).toFixed(2) : '—';
    // gapTarget / gapUsed 是**格单位**（后端取证字段 min_gap 同单位），
    // 展示给用户的「号码间距」则是 minGap（已按实际号码算出）。两者不能混。
    var gapGridText = v.gapUsed + ' 格（约 ' + (v.gapUsed * GRID_WIDTH) + ' 个号）';

    var policyText;
    if (v.gapPolicy === 'window_width') {
      policyText = '间距按「窗口宽度」自适应加宽至 ' + gapGridText +
        '，9 个号的 K 邻域互不重叠，覆盖率已达上界';
    } else if (v.gapPolicy === 'reduced_for_quality') {
      policyText = '理想间距是 ' + v.gapTarget + ' 格，但那会让备选命中率降到峰值的 82% 以下' +
        '，故退到 ' + gapGridText + '；代价是覆盖率略低于上界 9×(2K+1)/1e6';
    } else {
      policyText = '窗口比需求最小间距还窄，保持 1001 格即可互不重叠（再加宽只会无效牺牲命中率）';
    }

    note.textContent = '共 ' + shown + ' 个备选。' + policyText + '。' +
      '实测最小「号码」环形间距 ' + (minGap === Infinity ? '—' : minGap) +
      '（需求 4.3.4 要求 ≥ 10000），末位互不重复（避开推荐号末位 ' + v.j + '）。' +
      '主推 + 全部备选共 ' + coveredPct + '% 的环被覆盖' +
      '（精确并集，非相加）；随机选 8 个号的期望并集是 ' +
      (rndRatio * 100).toFixed(2) + '%，本方案是它的 ' + multiple + ' 倍。' +
      '点击任意号码即可复制。';
  }

  /* ------------------------------ ④ 地形 ------------------------------ */

  function drawTerrain() {
    var canvas = $('terrainCanvas');
    var wrap = $('terrainWrap');
    var v = state.view;
    if (!canvas || !wrap || !v) { return; }

    var cssW = Math.max(240, Math.floor(wrap.clientWidth || 320));
    var cssH = Math.round(cssW * 0.56);
    var dpr = Math.min(window.devicePixelRatio || 1, 2);

    canvas.width = Math.round(cssW * dpr);
    canvas.height = Math.round(cssH * dpr);
    canvas.style.width = '100%';
    canvas.style.height = cssH + 'px';

    var ctx = canvas.getContext('2d');
    if (!ctx) { return; }
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, cssW, cssH);

    var padL = 8, padR = 8, padT = 10, padB = 20;
    var plotW = Math.max(1, cssW - padL - padR);
    var plotH = Math.max(1, cssH - padT - padB);
    var baseY = padT + plotH;

    var W = v.W;
    var N = W.length;
    var maxW = v.hit || 1e-12;

    // 背景
    ctx.fillStyle = '#0a1120';
    ctx.fillRect(0, 0, cssW, cssH);

    // 网格线
    ctx.strokeStyle = 'rgba(34,48,74,0.85)';
    ctx.lineWidth = 1;
    for (var g = 1; g <= 3; g++) {
      var gy = padT + plotH * (g / 4);
      ctx.beginPath();
      ctx.moveTo(padL, gy);
      ctx.lineTo(padL + plotW, gy);
      ctx.stroke();
    }

    // 分箱取每列最大值
    var bins = Math.max(1, Math.floor(plotW));
    var vals = new Float64Array(bins);
    for (var b = 0; b < bins; b++) {
      var start = Math.floor(b * N / bins);
      var end = Math.floor((b + 1) * N / bins);
      if (end <= start) { end = start + 1; }
      var mx = 0;
      for (var i = start; i < end && i < N; i++) { if (W[i] > mx) { mx = W[i]; } }
      vals[b] = mx;
    }

    // 推荐区高亮带（W ≥ 0.99×max 的列）
    var thresh = 0.99 * maxW;
    ctx.fillStyle = 'rgba(79,140,255,0.16)';
    for (var b2 = 0; b2 < bins; b2++) {
      if (vals[b2] >= thresh) {
        ctx.fillRect(padL + b2, padT, 1, plotH);
      }
    }

    // 面积图
    var grad = ctx.createLinearGradient(0, padT, 0, baseY);
    grad.addColorStop(0, 'rgba(120,170,255,0.95)');
    grad.addColorStop(1, 'rgba(47,94,168,0.35)');
    ctx.beginPath();
    ctx.moveTo(padL, baseY);
    for (var b3 = 0; b3 < bins; b3++) {
      var y = baseY - (vals[b3] / maxW) * plotH;
      ctx.lineTo(padL + b3, y);
    }
    ctx.lineTo(padL + bins - 1, baseY);
    ctx.closePath();
    ctx.fillStyle = grad;
    ctx.fill();

    // 顶部描边
    ctx.beginPath();
    for (var b4 = 0; b4 < bins; b4++) {
      var y2 = baseY - (vals[b4] / maxW) * plotH;
      if (b4 === 0) { ctx.moveTo(padL + b4, y2); } else { ctx.lineTo(padL + b4, y2); }
    }
    ctx.strokeStyle = '#8ab4ff';
    ctx.lineWidth = 1.4;
    ctx.stroke();

    // 备选刻度
    ctx.strokeStyle = 'rgba(138,180,255,0.75)';
    ctx.lineWidth = 1.5;
    for (var a = 0; a < v.alts.length; a++) {
      var alt = v.alts[a];
      if (!alt) { continue; }
      var ax = padL + (alt.num / RING_SIZE) * plotW;
      ctx.beginPath();
      ctx.moveTo(ax, baseY - 8);
      ctx.lineTo(ax, baseY);
      ctx.stroke();
    }

    // 推荐号标线
    var px = padL + (v.num / RING_SIZE) * plotW;
    ctx.strokeStyle = '#ffd24a';
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.moveTo(px, padT - 2);
    ctx.lineTo(px, baseY);
    ctx.stroke();

    ctx.fillStyle = '#ffd24a';
    ctx.beginPath();
    ctx.arc(px, padT - 2, 3, 0, Math.PI * 2);
    ctx.fill();

    // 轴标签
    ctx.fillStyle = '#6c7d99';
    ctx.font = '10px ui-monospace, Menlo, Consolas, monospace';
    ctx.textBaseline = 'top';
    ctx.textAlign = 'left';
    ctx.fillText('000000', padL, baseY + 4);
    ctx.textAlign = 'right';
    ctx.fillText('999999', padL + plotW, baseY + 4);
    ctx.textAlign = 'center';
    ctx.fillText('环形号码轴', padL + plotW / 2, baseY + 4);

    // 峰值标注
    ctx.textAlign = 'left';
    ctx.fillStyle = '#8ab4ff';
    ctx.fillText('W max ' + pct(maxW, 4), padL + 2, padT - 8);

    var cap = $('terrainCaption');
    if (cap) {
      cap.innerHTML = '横轴 000000 → 999999（环形，两端相邻）；纵轴为各号码窗口内命中概率之和（格心近似）。' +
        '推荐号 <b>' + pad(v.num, 6) + '</b> 位于峰值处，W = ' + pct(v.hit, 4) + '。';
    }
  }

  /* ------------------------------ ⑥ 诚实面板 ------------------------------ */

  function renderHonest() {
    var m = state.model;
    var yearlyEl = $('honestYearly');
    var checksEl = $('honestChecks');

    if (m && m.yearly) {
      var years = Object.keys(m.yearly).sort();
      var parts = [];
      for (var i = 0; i < years.length; i++) {
        var y = years[i];
        var entry = m.yearly[y] && m.yearly[y].haier_smart;
        if (entry && typeof entry.fen0_rate === 'number') {
          parts.push(y + ' ' + (entry.fen0_rate * 100).toFixed(1) + '%');
        }
      }
      yearlyEl.innerHTML = parts.length
        ? '海尔智家 P(分=0) 逐年：' + parts.join(' → ') + '（信号在衰减，2025 年起预测力已与随机无统计差异）'
        : '';
    } else {
      yearlyEl.textContent = '';
    }

    if (m && m.checks) {
      var c = m.checks;
      var items = [];
      if (typeof c.assertions_passed === 'number') {
        items.push('内置断言 ' + c.assertions_passed + '/' + (c.assertions_total || 7) + ' 通过');
      }
      if (typeof c.corr_fen_12 === 'number') {
        items.push('三股分位相关系数 ρ = ' +
          [c.corr_fen_12, c.corr_fen_13, c.corr_fen_23].map(function (x) {
            return (typeof x === 'number' ? x.toFixed(2) : '—');
          }).join(' / '));
      }
      if (typeof c.jiao_chi2 === 'object' && c.jiao_chi2) {
        var chi = [];
        Object.keys(c.jiao_chi2).forEach(function (k) { chi.push(k + ' ' + c.jiao_chi2[k]); });
        if (chi.length) { items.push('角位 χ²：' + chi.join('，')); }
      }
      if (m.schema_version) { items.push('模型 ' + m.schema_version); }

      var maxCorr = Math.max(
        Math.abs(c.corr_fen_12 || 0), Math.abs(c.corr_fen_13 || 0), Math.abs(c.corr_fen_23 || 0)
      );
      if (maxCorr > 0.15) {
        items.push('⚠ 三股相关性 |ρ| > 0.15，模型可能高估集中度');
      }
      checksEl.textContent = items.join(' · ');
    } else {
      checksEl.textContent = '';
    }
  }

  /* --------------------- ⑦ 历史因子与走势（FR-7） --------------------- */

  var hist = {
    data: null,        // normalizeHistory() 产物
    error: '',
    view: 'trace',     // trace | compare | heat | cols | price
    rangeDays: 30,     // 30 | 60 | 90 | 0(全部)
    series: {},        // 显示开关：key -> bool（compare/price 视图用）
    bound: false
  };

  var DIGIT_SLOTS = [
    { key: 'haier_smart', part: 'fen',  label: '智家·分' },
    { key: 'haier_smart', part: 'jiao', label: '智家·角' },
    { key: 'haier_bio',   part: 'fen',  label: '生物·分' },
    { key: 'haier_bio',   part: 'jiao', label: '生物·角' },
    { key: 'yingkang',    part: 'fen',  label: '盈康·分' },
    { key: 'yingkang',    part: 'jiao', label: '盈康·角' }
  ];

  /** 加载并规范化 data/history.json；任何失败都置 hist.error，不阻塞主功能 */
  function loadHistory() {
    return fetchText(HISTORY_URL, 'utf-8').then(function (text) {
      var raw;
      try { raw = JSON.parse(text); } catch (e) { throw new Error('history.json 不是合法 JSON'); }
      if (!raw || typeof raw !== 'object' || !Array.isArray(raw.rows)) {
        throw new Error('history.json 缺 rows 数组');
      }
      var rows = [];
      for (var i = 0; i < raw.rows.length; i++) {
        var r = raw.rows[i];
        if (!r || typeof r.date !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(r.date)) {
          throw new Error('history.json 第 ' + (i + 1) + ' 行 date 非法');
        }
        var row = { date: r.date, close: {}, two: {}, factor: String(r.factor || '') };
        var keys = ['haier_smart', 'haier_bio', 'yingkang'];
        for (var k = 0; k < keys.length; k++) {
          var key = keys[k];
          var c = r.close && r.close[key];
          var t = r.two && r.two[key];
          if (typeof c !== 'string' || !/^\d+\.\d{2}$/.test(c) ||
              typeof t !== 'string' || !/^\d{2}$/.test(t)) {
            throw new Error('history.json ' + r.date + ' 的 ' + key + ' 字段非法');
          }
          row.close[key] = c;
          row.two[key] = t;
        }
        if (!/^\d{6}$/.test(row.factor)) {
          throw new Error('history.json ' + r.date + ' factor 非 6 位数字');
        }
        rows.push(row);
      }
      for (var j = 1; j < rows.length; j++) {
        if (rows[j].date <= rows[j - 1].date) {
          throw new Error('history.json rows 未按日期升序');
        }
      }
      hist.data = {
        rows: rows,
        range: raw.range || { start: null, end: null, days: rows.length },
        generatedAt: raw.generated_at || ''
      };
      hist.error = '';
    }).catch(function (err) {
      hist.data = null;
      hist.error = (err && err.message) ? err.message : '未知错误';
    });
  }

  /** 取窗口期内的行（rangeDays=0 → 全部） */
  function histWindow() {
    if (!hist.data) { return []; }
    var rows = hist.data.rows;
    if (!hist.rangeDays || rows.length <= hist.rangeDays) { return rows.slice(); }
    return rows.slice(rows.length - hist.rangeDays);
  }

  function histSetText() {
    var statusEl = $('histStatus');
    var tagEl = $('histTag');
    if (hist.data && hist.data.rows.length) {
      var rg = hist.data.range;
      statusEl.textContent = '共 ' + hist.data.rows.length + ' 个交易日（' +
        (rg && rg.start ? rg.start : hist.data.rows[0].date) + ' ~ ' +
        (rg && rg.end ? rg.end : hist.data.rows[hist.data.rows.length - 1].date) +
        '）· 与本页其他功能相互独立，只读展示';
      tagEl.textContent = '历史';
      tagEl.style.display = '';
    } else {
      statusEl.textContent = '历史数据不可用：' + (hist.error || '暂无数据') +
        '。这不影响推荐号等其他功能。';
      tagEl.textContent = '不可用';
      tagEl.style.display = '';
    }
  }

  /** 通用画布准备，返回 {ctx,cssW,cssH,padT,plotW,plotH} 或 null */
  function histCanvasCtx() {
    var canvas = $('histCanvas');
    var wrap = $('histWrap');
    if (!canvas || !wrap) { return null; }
    var cssW = Math.max(240, Math.floor(wrap.clientWidth || 320));
    var cssH = Math.round(cssW * 0.78);
    var dpr = Math.min(window.devicePixelRatio || 1, 2);
    canvas.width = Math.round(cssW * dpr);
    canvas.height = Math.round(cssH * dpr);
    canvas.style.width = '100%';
    canvas.style.height = cssH + 'px';
    var ctx = canvas.getContext('2d');
    if (!ctx) { return null; }
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, cssW, cssH);
    return { ctx: ctx, cssW: cssW, cssH: cssH, padL: 8, padR: 8, padT: 12, padB: 22 };
  }

  function histAxes(g) {
    var plotW = Math.max(1, g.cssW - g.padL - g.padR);
    var plotH = Math.max(1, g.cssH - g.padT - g.padB);
    var ctx = g.ctx;
    ctx.strokeStyle = 'rgba(34,48,74,0.85)';
    ctx.lineWidth = 1;
    for (var gy = 1; gy <= 3; gy++) {
      var y = g.padT + plotH * (gy / 4);
      ctx.beginPath();
      ctx.moveTo(g.padL, y);
      ctx.lineTo(g.padL + plotW, y);
      ctx.stroke();
    }
    return { plotW: plotW, plotH: plotH };
  }

  function histAxisLabel(text, align, x, y) {
    var ctx = $('histCanvas').getContext('2d');
    ctx.fillStyle = '#6c7d99';
    ctx.font = '10px ui-monospace, Menlo, Consolas, monospace';
    ctx.textBaseline = 'top';
    ctx.textAlign = align;
    ctx.fillText(text, x, y);
  }

  function histEmpty(msg) {
    var g = histCanvasCtx();
    if (!g) { return; }
    g.ctx.fillStyle = '#6c7d99';
    g.ctx.font = '12px system-ui, sans-serif';
    g.ctx.textAlign = 'center';
    g.ctx.textBaseline = 'middle';
    g.ctx.fillText(msg, g.cssW / 2, g.cssH / 2);
  }

  /* —— 视图 1：竖向走势（近 N 日，每日一竖条，6 位按位着色） —— */
  function histDrawTrace() {
    var rows = histWindow();
    var legend = $('histLegend');
    legend.innerHTML = '<span class="lg">每根竖条 = 一天的 6 位因子，自下而上；颜色对应 6 个位（蓝→绿→黄）</span>';
    if (!rows.length) { histEmpty(hist.data ? '窗口内没有交易日' : '历史数据不可用'); return; }

    var g = histCanvasCtx();
    if (!g) { return; }
    var plot = histAxes(g);
    var ctx = g.ctx;
    var n = rows.length;
    var bw = plot.plotW / n;

    for (var i = 0; i < n; i++) {
      var f = rows[i].factor;
      var segH = plot.plotH / 6;
      for (var d = 0; d < 6; d++) {
        var digit = parseInt(f.charAt(d), 10);
        var h = segH * (digit + 1) / 10;
        ctx.fillStyle = FACTOR_DIGIT_COLORS[d];
        ctx.fillRect(g.padL + i * bw, g.padT + plot.plotH - h, Math.max(bw - (n > 60 ? 0 : 0.6), 1), h);
      }
    }

    histAxisLabel(rows[0].date.slice(5), 'left', g.padL, g.cssH - 14);
    histAxisLabel(rows[n - 1].date.slice(5), 'right', g.padL + plot.plotW, g.cssH - 14);
    histAxisLabel('因子 0–9 / 位', 'center', g.padL + plot.plotW / 2, g.cssH - 14);
    $('histCaption').innerHTML = '竖向走势：每根竖条自下而上是当天因子的 6 个数字高度（0 短 9 长），' +
      '颜色区分六个位；一眼看出「分位偏 0」让左侧第一段普遍矮。';
  }

  /* —— 视图 2：分组对比（三个 two 折线：智家 96 / 生物 21 / 盈康 75 式两位数） —— */
  function histDrawCompare() {
    var rows = histWindow();
    var legend = $('histLegend');
    legend.innerHTML = '<span class="lg"><i class="sw" style="background:#8ab4ff"></i>海尔智家 两位</span>' +
      '<span class="lg"><i class="sw" style="background:#2fd39a"></i>海尔生物 两位</span>' +
      '<span class="lg"><i class="sw" style="background:#ffb020"></i>盈康生命 两位</span>';
    if (!rows.length) { histEmpty(hist.data ? '窗口内没有交易日' : '历史数据不可用'); return; }

    var g = histCanvasCtx();
    if (!g) { return; }
    var plot = histAxes(g);
    var ctx = g.ctx;
    var keys = ['haier_smart', 'haier_bio', 'yingkang'];
    var names = { haier_smart: '海尔智家', haier_bio: '海尔生物', yingkang: '盈康生命' };

    var minV = 100, maxV = -1;
    var series = {};
    for (var s = 0; s < keys.length; s++) {
      var arr = [];
      for (var i = 0; i < rows.length; i++) {
        var v = parseInt(rows[i].two[keys[s]], 10);
        arr.push(v);
        if (v < minV) { minV = v; }
        if (v > maxV) { maxV = v; }
      }
      series[keys[s]] = arr;
    }
    if (maxV - minV < 10) { minV = Math.max(0, minV - 5); maxV = Math.min(99, maxV + 5); }

    function xPos(i, n) { return g.padL + (n <= 1 ? plot.plotW / 2 : plot.plotW * i / (n - 1)); }
    function yPos(v) { return g.padT + plot.plotH * (1 - (v - minV) / (maxV - minV || 1)); }

    for (var s2 = 0; s2 < keys.length; s2++) {
      var key = keys[s2];
      ctx.beginPath();
      for (var j = 0; j < series[key].length; j++) {
        var x = xPos(j, series[key].length);
        var y = yPos(series[key][j]);
        if (j === 0) { ctx.moveTo(x, y); } else { ctx.lineTo(x, y); }
      }
      ctx.strokeStyle = STOCK_COLORS[key];
      ctx.lineWidth = 1.4;
      ctx.stroke();
    }

    histAxisLabel(String(minV), 'left', g.padL, g.padT + plot.plotH - 10);
    histAxisLabel(String(maxV), 'left', g.padL, g.padT - 2);
    histAxisLabel(rows[0].date.slice(5), 'left', g.padL, g.cssH - 14);
    histAxisLabel(rows[rows.length - 1].date.slice(5), 'right', g.padL + plot.plotW, g.cssH - 14);
    $('histCaption').innerHTML = '分组对比：三条折线是三只股票各自「后两位」（00–99），' +
      '各股的两位数走势不同，仅作历史复盘观察。';
  }

  /* —— 视图 3：日历热力（近 N 个交易日 × 6 位，格色深浅 = 数字大小） —— */
  function histDrawHeat() {
    var rows = histWindow();
    var legend = $('histLegend');
    legend.innerHTML = '<span class="lg">横轴 = 交易日（左旧右新），纵轴 6 行 = 因子 6 个位（上到下），格色越亮数字越大</span>';
    if (!rows.length) { histEmpty(hist.data ? '窗口内没有交易日' : '历史数据不可用'); return; }

    var g = histCanvasCtx();
    if (!g) { return; }
    var plot = histAxes(g);
    var ctx = g.ctx;
    var n = rows.length;
    var cw = plot.plotW / n;
    var ch = plot.plotH / 6;

    for (var i = 0; i < n; i++) {
      var f = rows[i].factor;
      for (var d = 0; d < 6; d++) {
        var digit = parseInt(f.charAt(d), 10);
        var t = digit / 9;
        // 蓝→黄渐变（暗底高亮）
        var r = Math.round(30 + t * 225);
        var gg = Math.round(60 + t * 150);
        var b = Math.round(120 - t * 60);
        ctx.fillStyle = 'rgb(' + r + ',' + gg + ',' + b + ')';
        ctx.fillRect(g.padL + i * cw, g.padT + (5 - d) * ch, Math.max(cw - 0.5, 1), Math.max(ch - 1, 1));
      }
    }

    var slotLabels = ['智家分', '智家角', '生物分', '生物角', '盈康分', '盈康角'];
    for (var d2 = 0; d2 < 6; d2++) {
      ctx.fillStyle = '#6c7d99';
      ctx.font = '9px system-ui, sans-serif';
      ctx.textAlign = 'left';
      ctx.textBaseline = 'middle';
      ctx.fillText(slotLabels[d2], g.padL + 2, g.padT + (5 - d2) * ch + ch / 2);
    }
    histAxisLabel(rows[0].date.slice(5), 'left', g.padL, g.cssH - 14);
    histAxisLabel(rows[n - 1].date.slice(5), 'right', g.padL + plot.plotW, g.cssH - 14);
    $('histCaption').innerHTML = '日历热力：每列一天、每行一个位，颜色越亮该位数字越大；' +
      '「智家分」一行整体偏暗 = 该位长期偏 0。';
  }

  /* —— 视图 4：位置六列（近 90 个交易日固定窗口，6 位各自直方图） —— */
  function histDrawCols() {
    var NUM = 90;
    var rowsAll = hist.data ? hist.data.rows : [];
    var rows = rowsAll.length > NUM ? rowsAll.slice(rowsAll.length - NUM) : rowsAll.slice();
    var legend = $('histLegend');
    legend.innerHTML = '<span class="lg">近 90 个交易日固定窗口；六列小图 = 六个位各自 0–9 的出现次数</span>';
    if (!rows.length) { histEmpty(hist.data ? '暂无历史数据' : '历史数据不可用'); return; }

    var g = histCanvasCtx();
    if (!g) { return; }
    var ctx = g.ctx;
    var plotW = g.cssW - g.padL - g.padR;
    var plotH = g.cssH - g.padT - g.padB;
    var colW = plotW / 6;

    for (var d = 0; d < 6; d++) {
      var counts = [0, 0, 0, 0, 0, 0, 0, 0, 0, 0];
      for (var i = 0; i < rows.length; i++) {
        counts[parseInt(rows[i].factor.charAt(d), 10)]++;
      }
      var maxC = 1;
      for (var c = 0; c < 10; c++) { if (counts[c] > maxC) { maxC = counts[c]; } }

      var barW = (colW - 8) / 10;
      for (var c2 = 0; c2 < 10; c2++) {
        var h = (plotH - 30) * counts[c2] / maxC;
        ctx.fillStyle = FACTOR_DIGIT_COLORS[d];
        ctx.globalAlpha = 0.9;
        ctx.fillRect(g.padL + d * colW + 4 + c2 * barW, g.padT + plotH - 16 - h, Math.max(barW - 1.2, 1), h);
      }
      ctx.globalAlpha = 1;

      ctx.fillStyle = '#6c7d99';
      ctx.font = '9px system-ui, sans-serif';
      ctx.textAlign = 'center';
      ctx.textBaseline = 'top';
      ctx.fillText(DIGIT_SLOTS[d].label, g.padL + d * colW + colW / 2, g.padT + plotH - 12);
      ctx.fillText('峰' + maxC, g.padL + d * colW + colW / 2, g.padT + 2);
    }

    $('histCaption').innerHTML = '位置六列：六个位各自 0–9 出现次数（近 90 个交易日）；' +
      '括号内是距该数字上次出现的交易日数，仅供观察分布，不构成任何预测。';
  }

  /* —— 视图 5：收盘价（三股折线，最近 N 日） —— */
  function histDrawPrice() {
    var rows = histWindow();
    var legend = $('histLegend');
    legend.innerHTML = '<span class="lg"><i class="sw" style="background:#8ab4ff"></i>海尔智家</span>' +
      '<span class="lg"><i class="sw" style="background:#2fd39a"></i>海尔生物</span>' +
      '<span class="lg"><i class="sw" style="background:#ffb020"></i>盈康生命</span>';
    if (!rows.length) { histEmpty(hist.data ? '窗口内没有交易日' : '历史数据不可用'); return; }

    var g = histCanvasCtx();
    if (!g) { return; }
    var plot = histAxes(g);
    var ctx = g.ctx;
    var keys = ['haier_smart', 'haier_bio', 'yingkang'];
    var minV = Infinity, maxV = -Infinity;
    var series = {};
    for (var s = 0; s < keys.length; s++) {
      var arr = [];
      for (var i = 0; i < rows.length; i++) {
        var v = parseFloat(rows[i].close[keys[s]]);
        arr.push(v);
        if (v < minV) { minV = v; }
        if (v > maxV) { maxV = v; }
      }
      series[keys[s]] = arr;
    }
    var span = (maxV - minV) || 1;
    minV = Math.max(0, minV - span * 0.05);
    maxV = maxV + span * 0.05;

    function xPos(i, n) { return g.padL + (n <= 1 ? plot.plotW / 2 : plot.plotW * i / (n - 1)); }
    function yPos(v) { return g.padT + plot.plotH * (1 - (v - minV) / (maxV - minV || 1)); }

    for (var s2 = 0; s2 < keys.length; s2++) {
      ctx.beginPath();
      for (var j = 0; j < series[keys[s2]].length; j++) {
        var x = xPos(j, series[keys[s2]].length);
        var y = yPos(series[keys[s2]][j]);
        if (j === 0) { ctx.moveTo(x, y); } else { ctx.lineTo(x, y); }
      }
      ctx.strokeStyle = STOCK_COLORS[keys[s2]];
      ctx.lineWidth = 1.4;
      ctx.stroke();
    }

    histAxisLabel(fixed(minV, 1), 'left', g.padL, g.padT + plot.plotH - 10);
    histAxisLabel(fixed(maxV, 1), 'left', g.padL, g.padT - 2);
    histAxisLabel(rows[0].date.slice(5), 'left', g.padL, g.cssH - 14);
    histAxisLabel(rows[rows.length - 1].date.slice(5), 'right', g.padL + plot.plotW, g.cssH - 14);
    $('histCaption').innerHTML = '收盘价：三只股票的收盘价走势，因子就是它们的「小数点后两位」；' +
      '价格本身是载体，小数尾巴才是本工具关心的东西。';
  }

  /** 位置数字分布表：近 90 个交易日次数 + 全历史当前遗漏天数 */
  function histRenderDist() {
    var table = $('distTable');
    clear(table);
    var rowsAll = hist.data ? hist.data.rows : [];
    if (!rowsAll.length) {
      table.innerHTML = '<tr><td class="row-head">—</td><td>历史数据不可用</td></tr>';
      return;
    }
    var NUM = 90;
    var recent = rowsAll.length > NUM ? rowsAll.slice(rowsAll.length - NUM) : rowsAll.slice();

    var thead = document.createElement('thead');
    var hr = document.createElement('tr');
    hr.appendChild(el('th', 'row-head', '位 \\ 日期'));
    for (var d = 0; d < 10; d++) { hr.appendChild(el('th', '', String(d))); }
    thead.appendChild(hr);
    table.appendChild(thead);

    var tbody = document.createElement('tbody');
    for (var s = 0; s < DIGIT_SLOTS.length; s++) {
      var slot = DIGIT_SLOTS[s];
      var counts = [0, 0, 0, 0, 0, 0, 0, 0, 0, 0];
      var lastSeen = {};
      for (var i = 0; i < rowsAll.length; i++) {
        var digit = parseInt(rowsAll[i].factor.charAt(s), 10);
        lastSeen[digit] = i;
        if (i >= rowsAll.length - recent.length) { counts[digit]++; }
      }
      var maxC = 0;
      for (var c = 0; c < 10; c++) { if (counts[c] > maxC) { maxC = counts[c]; } }

      var tr = document.createElement('tr');
      var th = el('td', 'row-head', slot.label);
      tr.appendChild(th);
      for (var d2 = 0; d2 < 10; d2++) {
        var miss = rowsAll.length - 1 - (lastSeen[d2] !== undefined ? lastSeen[d2] : -1);
        var td = el('td', '', counts[d2] + ' (' + miss + ')');
        if (counts[d2] === maxC && maxC > 0) { td.classList.add('max'); }
        if (miss >= 20) { td.classList.add('miss'); }
        tr.appendChild(td);
      }
      tbody.appendChild(tr);
    }
    table.appendChild(tbody);
  }

  /** 历史明细表（默认近 30 条）+ CSV 导出 */
  function histRenderDetail() {
    var table = $('detailTable');
    clear(table);
    var rowsAll = hist.data ? hist.data.rows : [];
    if (!rowsAll.length) {
      table.innerHTML = '<tr><td>历史数据不可用</td></tr>';
      $('detailNote').textContent = '';
      return;
    }
    var SHOW = 30;
    var recent = rowsAll.length > SHOW ? rowsAll.slice(rowsAll.length - SHOW) : rowsAll.slice();
    recent.reverse();   // 最新在上

    var thead = document.createElement('thead');
    var hr = document.createElement('tr');
    var heads = ['日期', '智家', '分·角', '生物', '分·角', '盈康', '分·角', '基准因子', '较前一日'];
    for (var h = 0; h < heads.length; h++) { hr.appendChild(el('th', h === 8 ? 'num' : '', heads[h])); }
    thead.appendChild(hr);
    table.appendChild(thead);

    var tbody = document.createElement('tbody');

    for (var r = 0; r < recent.length; r++) {
      var row = recent[r];
      var prevRow = null;
      var idx = rowsAll.indexOf(row);
      if (idx > 0) { prevRow = rowsAll[idx - 1]; }

      var tr = document.createElement('tr');
      tr.appendChild(el('td', 'num', row.date));

      var keys = ['haier_smart', 'haier_bio', 'yingkang'];
      for (var k = 0; k < keys.length; k++) {
        tr.appendChild(el('td', 'num', row.close[keys[k]]));
        tr.appendChild(el('td', 'num', row.two[keys[k]].charAt(0) + '·' + row.two[keys[k]].charAt(1)));
      }
      tr.appendChild(el('td', 'f', row.factor));

      if (prevRow) {
        var diff = parseInt(row.factor, 10) - parseInt(prevRow.factor, 10);
        var cls = diff > 0 ? 'delta-up' : (diff < 0 ? 'delta-down' : '');
        var sign = diff > 0 ? '+' : '';
        tr.appendChild(el('td', 'num ' + cls, sign + diff));
      } else {
        tr.appendChild(el('td', 'muted', '—'));
      }
      tbody.appendChild(tr);
    }
    table.appendChild(tbody);

    var btn = $('btnHistCsv');
    btn.disabled = false;
    btn.title = '导出全部 ' + rowsAll.length + ' 行为 CSV';
    $('detailNote').textContent = '显示最新 ' + recent.length + ' 条；CSV 含全部 ' +
      rowsAll.length + ' 个交易日（日期、三股收盘、两位、分、角、因子、日环比）。';
  }

  function histCsv() {
    if (!hist.data || !hist.data.rows.length) { return; }
    var rows = hist.data.rows;
    var lines = ['date,haier_smart,haier_smart_two,haier_bio,haier_bio_two,yingkang,yingkang_two,factor,factor_diff'];
    for (var i = 0; i < rows.length; i++) {
      var r = rows[i];
      var diff = '';
      if (i > 0) {
        var d = parseInt(r.factor, 10) - parseInt(rows[i - 1].factor, 10);
        diff = d > 0 ? '+' + d : String(d);
      }
      lines.push([
        r.date,
        r.close.haier_smart, r.two.haier_smart,
        r.close.haier_bio, r.two.haier_bio,
        r.close.yingkang, r.two.yingkang,
        r.factor, diff
      ].join(','));
    }
    var blob = new Blob(['\\ufeff' + lines.join('\\r\\n')], { type: 'text/csv;charset=utf-8' });
    var url = URL.createObjectURL(blob);
    var a = document.createElement('a');
    a.href = url;
    a.download = 'factor_history_' + rows[0].date + '_' + rows[rows.length - 1].date + '.csv';
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    setTimeout(function () { URL.revokeObjectURL(url); }, 1000);
  }

  function histDraw() {
    if (hist.view === 'trace') { histDrawTrace(); }
    else if (hist.view === 'compare') { histDrawCompare(); }
    else if (hist.view === 'heat') { histDrawHeat(); }
    else if (hist.view === 'cols') { histDrawCols(); }
    else { histDrawPrice(); }
  }

  function histRenderAll() {
    histSetText();
    histDraw();
    histRenderDist();
    histRenderDetail();
  }

  function bindHist() {
    if (hist.bound) { return; }
    hist.bound = true;

    var viewTabs = $('histViewTabs');
    viewTabs.addEventListener('click', function (e) {
      var btn = e.target && e.target.closest ? e.target.closest('.vtab') : null;
      if (!btn || !viewTabs.contains(btn)) { return; }
      hist.view = btn.getAttribute('data-view');
      var tabs = viewTabs.querySelectorAll('.vtab');
      for (var i = 0; i < tabs.length; i++) {
        tabs[i].setAttribute('aria-pressed', tabs[i] === btn ? 'true' : 'false');
      }
      histDraw();
    });

    var rangeTabs = $('histRangeTabs');
    rangeTabs.addEventListener('click', function (e) {
      var btn = e.target && e.target.closest ? e.target.closest('.vtab') : null;
      if (!btn || !rangeTabs.contains(btn)) { return; }
      hist.rangeDays = parseInt(btn.getAttribute('data-range'), 10) || 0;
      var tabs = rangeTabs.querySelectorAll('.vtab');
      for (var j = 0; j < tabs.length; j++) {
        tabs[j].setAttribute('aria-pressed', tabs[j] === btn ? 'true' : 'false');
      }
      histDraw();
    });

    $('btnHistCsv').addEventListener('click', histCsv);

    window.addEventListener('resize', function () {
      if (hist.data) { histDraw(); }
    });
  }

  function initHistory() {
    // 支持 #hist=heat 之类的锚点直达某视图（仅读一次，不监听）
    var m = /^#hist=(trace|compare|heat|cols|price)$/.exec(location.hash || '');
    if (m) { hist.view = m[1]; }
    return loadHistory().then(function () {
      histRenderAll();
      bindHist();
    });
  }

  /* ------------------------------ 顶栏 ------------------------------ */

  function renderTopbar() {
    var srcEl = $('metaSource');
    var timeEl = $('metaQuoteTime');
    var cdEl = $('metaCountdown');

    if (state.quoteSource === 'tencent') {
      srcEl.textContent = '数据源：腾讯' + (state.stale ? '（上次值）' : '');
    } else if (state.quoteSource === 'eastmoney') {
      srcEl.textContent = '数据源：东财（备源）';
    } else {
      srcEl.textContent = '数据源：—';
    }

    if (state.quoteStamp) {
      var s = state.quoteStamp;
      var pretty = s.length >= 14
        ? s.slice(0, 4) + '-' + s.slice(4, 6) + '-' + s.slice(6, 8) + ' ' +
          s.slice(8, 10) + ':' + s.slice(10, 12) + ':' + s.slice(12, 14)
        : s;
      timeEl.textContent = '行情时间：' + pretty;
    } else {
      timeEl.textContent = '行情时间：—';
    }

    var now = beijingNow();
    if (state.phase === 'closed' || state.phase === 'nontrade') {
      cdEl.textContent = '距收盘：已收盘';
    } else if (state.phase === 'preopen') {
      cdEl.textContent = '距开盘：' + countdownText(9 * 60 + 15 - now.minutes, now.ss);
    } else if (state.phase === 'noon') {
      cdEl.textContent = '距复牌：' + countdownText(13 * 60 - now.minutes, now.ss);
    } else {
      cdEl.textContent = '距收盘：' + countdownText(15 * 60 - now.minutes, now.ss);
    }

    var clockEl = $('metaClock');
    if (clockEl) { clockEl.textContent = '北京时间：' + now.text; }
  }

  function countdownText(minsLeft, secs) {
    var total = minsLeft * 60 - secs;
    if (total <= 0) { return '00:00'; }
    var h = Math.floor(total / 3600);
    var m = Math.floor((total % 3600) / 60);
    var s = total % 60;
    if (h > 0) { return pad(h, 2) + ':' + pad(m, 2) + ':' + pad(s, 2); }
    return pad(m, 2) + ':' + pad(s, 2);
  }

  /* ------------------------------ 全量渲染 ------------------------------ */

  function renderAll() {
    renderTopbar();
    renderBanners();
    renderHero();
    renderLive();
    renderTier();
    renderAlts();
    renderHonest();
    drawTerrain();
  }
  /* ============================== 轮询 / 降级链 ============================== */

  function applyQuoteResult(result, now) {
    var incoming = result.stocks;
    var merged = {};
    var halted = [];
    var i, k, s, q;

    for (i = 0; i < STOCKS.length; i++) {
      s = STOCKS[i];
      q = incoming[s.key];
      if (!q) {
        // 该股缺失：保留上次值（若有）
        if (state.quotes[s.key]) { merged[s.key] = state.quotes[s.key]; }
        continue;
      }
      if (q.halted) { halted.push(s.key); }
      merged[s.key] = q;
    }

    // 停牌股的因子无定义：清空其价格展示
    state.quotes = merged;
    state.haltedKeys = halted;
    state.quoteSource = result.source;
    state.lastSuccessAt = Date.now();
    state.stale = false;

    // 行情时间戳取三股中最新的
    var stamp = '';
    for (k in merged) {
      if (Object.prototype.hasOwnProperty.call(merged, k) && merged[k].stamp) {
        if (String(merged[k].stamp) > stamp) { stamp = String(merged[k].stamp); }
      }
    }
    state.quoteStamp = stamp;

    // H-6：以行情时间戳日期为权威判据（节假日无离线数据源）
    if (stamp && stamp.length >= 8 && stamp.slice(0, 8) !== now.ymd) {
      state.phase = 'nontrade';
    }
  }

  /** H-4：双源一致性检查（|Δ| > 0.011 才告警，采用腾讯值） */
  function checkMismatch(primary, secondary) {
    var mismatches = [];
    if (!primary || !secondary) { return mismatches; }
    for (var i = 0; i < STOCKS.length; i++) {
      var s = STOCKS[i];
      var a = primary.stocks[s.key];
      var b = secondary.stocks[s.key];
      if (!a || !b) { continue; }
      if (a.halted || b.halted) { continue; }
      if (typeof a.price !== 'number' || typeof b.price !== 'number') { continue; }
      if (Math.abs(a.price - b.price) > MISMATCH_THRESHOLD) {
        mismatches.push({ name: s.name, a: a.price, b: b.price });
      }
    }
    return mismatches;
  }

  function scheduleNext(delay) {
    if (state.timer) { clearTimeout(state.timer); state.timer = null; }
    var now = beijingNow();
    var phase = marketPhase(now);
    if (phase.phase === 'closed' || phase.phase === 'nontrade') { return; }
    state.timer = setTimeout(pollOnce, delay);
  }

  function nextDelay() {
    if (state.failures <= 0) { return POLL_MS; }
    var idx = Math.min(state.failures - 1, BACKOFF_STEPS.length - 1);
    return BACKOFF_STEPS[idx];
  }

  /** 一轮轮询：腾讯主源 → 东财备源 → 双源失败保留上次值 */
  function pollOnce() {
    var now = beijingNow();
    var phase = marketPhase(now);

    // 收盘 / 非交易日：停止轮询，因子定稿
    if (phase.phase === 'closed' || phase.phase === 'nontrade') {
      state.phase = phase.phase;
      settleClose(now);
      return;
    }
    if (!phase.canPoll) {
      state.phase = phase.phase;
      renderAll();
      scheduleNext(POLL_MS);
      return;
    }

    state.phase = 'trading';

    fetchTencent(now.ymd).then(function (tencent) {
      // 主源成功：再拉备源做一致性交叉校验（失败不影响主流程）
      return fetchEastmoney(now.ymd).then(function (east) {
        return { tencent: tencent, east: east };
      }, function () {
        return { tencent: tencent, east: null };
      });
    }).catch(function (errTencent) {
      // 主源失败 → 切东财
      return fetchEastmoney(now.ymd).then(function (east) {
        return { tencent: null, east: east, tencentError: errTencent };
      });
    }).then(function (res) {
      if (res.tencent) {
        state.failures = 0;
        state.mismatch = res.east ? checkMismatch(res.tencent, res.east) : [];
        applyQuoteResult(res.tencent, now);
      } else if (res.east) {
        state.failures = 0;
        state.mismatch = [];
        applyQuoteResult(res.east, now);
      } else {
        throw new Error('双源均失败');
      }
      if (state.phase === 'nontrade') { setStatus('nontrade'); }
      else if (state.mismatch.length) { setStatus('mismatch'); }
      else { setStatus('live'); }
      renderAll();
      scheduleNext(nextDelay());
    }).catch(function () {
      // 双源失败：保留上次值 + 延迟标记
      state.failures++;
      state.stale = true;
      setStatus(state.lastSuccessAt ? 'delayed' : 'offline');
      renderAll();
      scheduleNext(nextDelay());
    });
  }

  /** 收盘结算（BUG-1）：收盘后仍需取一次当日最终价。
   *  a) 盘中最后一次轮询（15s 间隔）可能拿不到集合竞价价；
   *  b) 15:00 后打开页面时 state.quotes 为空，原实现直接冻结 -> 因子恒为 ------
   */
  function settleClose(now) {
    if (state.closeSettled || state.closeSettling) {
      freezeNow(false);
      renderAll();
      return;
    }
    state.closeSettling = true;

    fetchTencent(now.ymd).then(function (tencent) {
      return fetchEastmoney(now.ymd).then(function (east) {
        return { tencent: tencent, east: east };
      }, function () {
        return { tencent: tencent, east: null };
      });
    }).catch(function (errTencent) {
      return fetchEastmoney(now.ymd).then(function (east) {
        return { tencent: null, east: east };
      }, function () { throw errTencent; });
    }).then(function (res) {
      if (res.tencent) {
        state.failures = 0;
        state.mismatch = res.east ? checkMismatch(res.tencent, res.east) : [];
        applyQuoteResult(res.tencent, now);
      } else if (res.east) {
        state.failures = 0;
        state.mismatch = [];
        applyQuoteResult(res.east, now);
      } else {
        throw new Error('双源均失败');
      }
    }).catch(function () {
      state.failures++;
      state.stale = true;
    }).then(function () {
      state.closeSettling = false;
      state.closeSettled = true;
      freezeNow(true);
      renderAll();
    });
  }

  /** 收盘冻结：因子定稿、推荐号冻结。force=true 允许结算后覆盖先前冻结值 */
  function freezeNow(force) {
    if (state.frozen && force !== true) { return; }
    state.frozen = true;
    var parts = currentFactorParts();
    state.frozenFactor = parts.map(function (p) { return p.text; }).join('');
    setStatus(state.phase === 'nontrade' ? 'nontrade' : 'closed');
  }

  /* ============================== 事件 / 初始化 ============================== */

  function bindTierButtons() {
    var btns = document.querySelectorAll('#tierButtons .tier');
    for (var i = 0; i < btns.length; i++) {
      btns[i].addEventListener('click', function () {
        var rank = parseInt(this.getAttribute('data-rank'), 10);
        if (!rank || rank === state.tier) { return; }
        state.tier = rank;
        if (state.model && state.P) {
          state.view = computeTier(state.model, state.P, state.tier);
        }
        renderAll();
      });
    }
  }

  function bindHeroActions() {
    var copyBtn = $('btnCopyHero');
    if (copyBtn) {
      copyBtn.addEventListener('click', function () {
        if (!state.view) { return; }
        var text = pad(state.view.num, 6);
        var self = this;
        copyText(text, function () {
          self.textContent = '已复制 ' + text;
          self.classList.add('is-copied');
          setTimeout(function () {
            self.textContent = '复制推荐号';
            self.classList.remove('is-copied');
          }, 1400);
        }, function () {
          self.textContent = '复制失败，请长按号码';
          setTimeout(function () { self.textContent = '复制推荐号'; }, 1800);
        });
      });
    }

    var checkBtn = $('btnSelfCheck');
    if (checkBtn) {
      checkBtn.addEventListener('click', function () {
        var box = $('selfCheckBox');
        var results = runSelfCheck(state.model);
        clear(box);
        var allOk = true;
        for (var i = 0; i < results.length; i++) {
          var r = results[i];
          if (!r.ok) { allOk = false; }
          var line = el('div', r.ok ? 'ok' : 'ng',
            (r.ok ? '✓ ' : '✗ ') + r.name + ' = ' + r.actual +
            (r.ok ? '' : '（期望 ' + r.expected + '）'));
          box.appendChild(line);
        }
        box.appendChild(el('div', allOk ? 'ok' : 'ng',
          allOk ? '全部通过 · 第 5 章算法断言一致' : '存在失败项，请检查实现'));
        box.hidden = false;
      });
    }
  }

  function bindVisibility() {
    document.addEventListener('visibilitychange', function () {
      if (document.visibilityState === 'visible') {
        // H-5：恢复可见时立即拉一次
        if (state.timer) { clearTimeout(state.timer); state.timer = null; }
        pollOnce();
      } else {
        // 页面隐藏：暂停轮询
        if (state.timer) { clearTimeout(state.timer); state.timer = null; }
      }
    });
  }

  function bindResize() {
    var t = null;
    window.addEventListener('resize', function () {
      if (t) { clearTimeout(t); }
      t = setTimeout(function () { drawTerrain(); }, 120);
    });
  }

  function startClock() {
    if (state.clockTimer) { clearInterval(state.clockTimer); }
    state.clockTimer = setInterval(function () {
      var now = beijingNow();
      var phase = marketPhase(now);
      var clockEl = $('metaClock');
      if (clockEl) { clockEl.textContent = '北京时间：' + now.text; }
      renderTopbar();
      // 跨过 15:00 时立即冻结
      if (!state.closeSettled && (phase.phase === 'closed' || phase.phase === 'nontrade')) {
        state.phase = phase.phase;
        settleClose(now);
      }
    }, 1000);
  }

  function renderFooter() {
    var buildEl = $('footerBuild');
    if (!buildEl) { return; }
    var m = state.model;
    var parts = ['v1.0.0'];
    if (m) {
      parts.push('模型 ' + (m.schema_version || '—'));
      if (m.generated_at) { parts.push('生成于 ' + m.generated_at); }
    }
    parts.push('加载源：' + (state.modelSource === 'file' ? 'data/model.json' : '内嵌兜底'));
    buildEl.textContent = parts.join(' · ');
  }

  function bootstrap() {
    setStatus('loading');

    // 先渲染兜底骨架，避免白屏
    var now = beijingNow();
    state.phase = marketPhase(now).phase;

    loadModel().then(function (model) {
      state.model = model;
      state.modelSource = 'file';
      state.modelError = '';
    }).catch(function (err) {
      state.model = buildFallbackModel();
      state.modelSource = 'fallback';
      state.modelError = 'data/model.json 加载失败（' + (err && err.message ? err.message : '未知错误') +
        '）—若以 file:// 直接打开，浏览器会因 CORS 拒绝读取本地 JSON，' +
        '请改用本地静态服务器（如 python -m http.server）访问';
      // 兜底模型的 stocks 直接用 STOCKS，保证与行情层一致
      state.model.stocks = STOCKS.slice();
    }).then(function () {
      try {
        state.P = buildP(state.model);
      } catch (e) {
        state.model = buildFallbackModel();
        state.model.stocks = STOCKS.slice();
        state.modelSource = 'fallback';
        state.modelError = '模型 dist 数据非法，已回落到内嵌兜底。';
        state.P = buildP(state.model);
      }

      state.tier = DEFAULT_TIER;
      state.view = computeTier(state.model, state.P, state.tier);

      renderAll();
      renderFooter();
      bindTierButtons();
      bindHeroActions();
      bindVisibility();
      bindResize();
      startClock();
      initHistory();

      var phase = marketPhase(beijingNow());
      state.phase = phase.phase;
      if (phase.phase === 'closed' || phase.phase === 'nontrade') {
        settleClose(beijingNow());
      } else {
        setStatus(phase.phase === 'preopen' ? 'preopen' : (phase.phase === 'noon' ? 'noon' : 'live'));
        pollOnce();
      }

      // 暴露最小只读接口，便于人工/自动化验收核对（不发送任何数据）
      window.__LOTTERY__ = {
        version: '1.0.0',
        twoDigits: twoDigits,
        factorString: factorString,
        ringDistance: ringDistance,
        selfCheck: function () { return runSelfCheck(state.model); },
        snapshot: function () {
          var v = state.view;
          var bt = v ? v.backtest : null;
          return {
            tier: state.tier,
            num: v ? pad(v.num, 6) : null,
            // ⭐ 页面 hero 上展示的就是这两个实测值（hit/lift 下面的名字保留给模型自称值，不要混）
            realHit: v ? v.realHit : null,
            realLift: v ? v.realLift : null,
            pValue: bt ? bt.p : null,
            verdict: bt ? bt.verdict : null,
            hits: bt ? bt.hits : null,
            nTestDays: bt ? bt.n : null,
            // 模型自称值（格心近似、样本内上界），页面仅在 note 里作为参考提及
            modelHit: v ? v.hit : null,
            modelLift: v ? v.lift : null,
            // 为兼容旧调用保留：指向实测值（页面主数字口径）
            hit: v ? v.realHit : null,
            base: v ? v.baseExact : null,
            lift: v ? v.realLift : null,
            alts: v ? v.alts.filter(Boolean).map(function (a) { return pad(a.num, 6); }) : [],
            gapPolicy: v ? v.gapPolicy : null,
            gapTarget: v ? v.gapTarget : null,
            gapUsed: v ? v.gapUsed : null,
            altQuality: v ? v.altQuality : null,
            unionCovered: v ? v.unionCovered : null,
            unionRatio: v ? v.unionRatio : null,
            modelSource: state.modelSource,
            phase: state.phase,
            frozen: state.frozen,
            history: hist.data ? {
              rows: hist.data.rows.length,
              range: hist.data.range,
              view: hist.view,
              rangeDays: hist.rangeDays
            } : null
          };
        }
      };
    }).catch(function (err) {
      // 终极兜底：绝不白屏
      setStatus('offline');
      var sub = $('heroSub');
      if (sub) { sub.textContent = '页面初始化失败：' + (err && err.message ? err.message : '未知错误'); }
      showBanner('bannerModel', '⚠ <b>初始化失败</b>：' + (err && err.message ? err.message : '未知错误'));
    });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', bootstrap);
  } else {
    bootstrap();
  }

})();
