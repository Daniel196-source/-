(function () {
  'use strict';

  var state = { data: null, mode: 'absolute' };
  var $ = function (id) { return document.getElementById(id); };

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  function num(v, digits) {
    if (v == null || !isFinite(v)) return '—';
    return Number(v).toLocaleString('zh-CN', { minimumFractionDigits: digits == null ? 2 : digits, maximumFractionDigits: digits == null ? 2 : digits });
  }
  function pct(v) {
    if (v == null || !isFinite(v)) return '—';
    return (v > 0 ? '+' : '') + Number(v).toFixed(2) + '%';
  }
  function toneClass(v) { return v > 0 ? 'up' : (v < 0 ? 'down' : 'flat'); }
  function amount(v, scale) {
    if (v == null || !isFinite(v)) return '—';
    var y = v / scale;
    if (Math.abs(y) >= 10000) return (y / 10000).toFixed(2) + '万亿';
    if (Math.abs(y) >= 1000) return y.toFixed(0);
    return y.toFixed(2);
  }
  function shortLabel(s) {
    s = String(s || '');
    return s.replace('自然年', '').replace('年报', '年').replace('一季报', 'Q1').replace('中报', 'Q2').replace('三季报', 'Q3');
  }
  function marketName(m) { return { A: 'A 股', US: '美股', HK: '港股' }[m] || m; }

  // ---------------- 行情 ----------------
  function renderQuote(q, meta) {
    if (!q) { $('quoteGrid').innerHTML = '<div class="empty">行情数据暂不可用</div>'; $('rangeBox').innerHTML = ''; $('quoteMeta').textContent = meta; return; }
    $('quoteMeta').textContent = (q.status || '') + ' · 时点 ' + (q.source_time || '') + ' · 来源 ' + (q.source || '');
    var volUnit = q.currency === 'CNY' ? '（手）' : '（股）';
    var amtUnit = q.currency === 'CNY' ? '（万元）' : q.currency === 'USD' ? '（美元）' : '（港元）';
    var items = [
      ['今开', num(q.open)], ['昨收', num(q.prev_close)], ['最高', num(q.high)], ['最低', num(q.low)],
      ['振幅', q.amplitude == null ? '—' : q.amplitude.toFixed(2) + '%'],
      ['成交量' + volUnit, q.volume == null ? '—' : num(q.volume, 0)],
      ['成交额' + amtUnit, q.amount == null ? '—' : num(q.amount, 0)],
      ['换手率', q.turnover_rate == null ? '—' : q.turnover_rate.toFixed(2) + '%'],
      ['市盈率 TTM', num(q.pe)], ['市净率', num(q.pb)],
      ['总市值', q.total_cap_text || '—'], ['流通市值', q.float_cap_text || '—']
    ];
    $('quoteGrid').innerHTML = items.map(function (it) {
      return '<div class="metric"><div class="label">' + esc(it[0]) + '</div><div class="value">' + esc(it[1]) + '</div></div>';
    }).join('');
    if (q.high52 && q.low52 && q.range_position != null) {
      $('rangeBox').innerHTML =
        '<div class="range-title"><span>52 周价格区间</span><span>当前位于 ' + q.range_position + '% 分位</span></div>' +
        '<div class="range-track"><div class="range-marker" style="left:calc(' + q.range_position + '% - 2px)"></div></div>' +
        '<div class="range-labels"><span>低 ' + num(q.low52) + '</span><span>高 ' + num(q.high52) + '</span></div>';
    } else {
      $('rangeBox').innerHTML = '';
    }
  }

  // ---------------- 要点 ----------------
  function renderHighlights(list) {
    var colors = { up: 'var(--up)', down: 'var(--down)', flat: '#9aa8b6' };
    $('highlightList').innerHTML = (list || []).map(function (h) {
      return '<div class="hl-item"><span class="hl-tag">' + esc(h.tag) + '</span>' +
        '<span class="hl-dot" style="background:' + (colors[h.tone] || colors.flat) + '"></span>' +
        '<span>' + esc(h.text) + '</span></div>';
    }).join('');
  }

  // ---------------- 财报图表（纯 SVG，无外部依赖） ----------------
  function renderChart(periods, mode, scale, unit) {
    var box = $('chart');
    if (!periods || !periods.length) { box.innerHTML = '<div class="empty">财报数据暂不可用</div>'; return; }
    var W = 920, H = 330, ml = 72, mr = 26, mt = 30, mb = 56;
    var pw = W - ml - mr, ph = H - mt - mb;
    var n = periods.length, group = pw / n;
    var s = [];
    s.push('<svg viewBox="0 0 ' + W + ' ' + H + '" role="img" aria-label="财报趋势图">');

    if (mode === 'absolute') {
      var rev = periods.map(function (p) { return p.revenue == null ? null : p.revenue / scale; });
      var net = periods.map(function (p) { return p.net_profit == null ? null : p.net_profit / scale; });
      var all = rev.concat(net).filter(function (v) { return v != null && isFinite(v); });
      var yMax = Math.max.apply(null, all.concat([1])) * 1.15;
      var step = niceStep(yMax / 4);
      yMax = Math.ceil(yMax / step) * step;
      for (var i = 0; i <= 4; i++) {
        var y = mt + ph - (i / 4) * ph;
        s.push('<line x1="' + ml + '" y1="' + y + '" x2="' + (W - mr) + '" y2="' + y + '" stroke="#e8eef5" stroke-width="1"/>');
        s.push('<text x="' + (ml - 10) + '" y="' + (y + 4) + '" text-anchor="end" font-size="11" fill="#6b7c8f">' + fmtAxis(i / 4 * yMax) + '</text>');
      }
      var bw = Math.min(24, group * 0.3);
      periods.forEach(function (p, i) {
        var cx = ml + group * (i + 0.5);
        [['revenue', '#1f4e79', -bw - 2], ['net_profit', '#8ab6dc', 2]].forEach(function (ser) {
          var v = p[ser[0]];
          if (v == null || !isFinite(v)) return;
          var h = Math.max(1, (v / scale) / yMax * ph);
          var x = cx + ser[2], y = mt + ph - h;
          var tip = p.label + '｜' + (ser[0] === 'revenue' ? '营收' : '净利润') + ' ' + amount(v, scale) + unit +
            '｜同比 ' + pct(ser[0] === 'revenue' ? p.revenue_yoy : p.net_yoy);
          s.push('<rect x="' + x + '" y="' + y + '" width="' + bw + '" height="' + h + '" rx="2" fill="' + ser[1] + '"><title>' + esc(tip) + '</title></rect>');
        });
        s.push('<text x="' + cx + '" y="' + (mt + ph + 20) + '" text-anchor="middle" font-size="11" fill="#52657a">' + esc(shortLabel(p.label)) + '</text>');
        s.push('<text x="' + cx + '" y="' + (mt + ph + 36) + '" text-anchor="middle" font-size="10" fill="#9aa8b6">' + esc((p.end || '').slice(0, 7)) + '</text>');
      });
      s.push(legend(W - mr - 190, 10, [['营收', '#1f4e79'], ['归母净利润', '#8ab6dc']]));
      var ut = '单位：' + unit;
      s.push('<text x="' + ml + '" y="16" font-size="11" fill="#9aa8b6">' + esc(ut) + '</text>');
    } else {
      var series = [
        { key: 'revenue_yoy', color: '#1f4e79', name: '营收同比' },
        { key: 'net_yoy', color: '#d6383c', name: '净利润同比' }
      ];
      var vals = [];
      periods.forEach(function (p) { series.forEach(function (se) { if (p[se.key] != null) vals.push(p[se.key]); }); });
      if (!vals.length) { box.innerHTML = '<div class="empty">暂无同比增速数据</div>'; return; }
      var vmin = Math.min(0, Math.min.apply(null, vals)), vmax = Math.max(0, Math.max.apply(null, vals));
      var pad = Math.max(5, (vmax - vmin) * 0.12);
      vmin -= pad; vmax += pad;
      function gy(v) { return mt + ph - ((v - vmin) / (vmax - vmin)) * ph; }
      for (var j = 0; j <= 4; j++) {
        var val = vmin + (vmax - vmin) * j / 4, y = gy(val);
        s.push('<line x1="' + ml + '" y1="' + y + '" x2="' + (W - mr) + '" y2="' + y + '" stroke="' + (Math.abs(val) < 0.001 ? '#adbaca' : '#e8eef5') + '" stroke-width="' + (Math.abs(val) < 0.001 ? 1.5 : 1) + '"/>');
        s.push('<text x="' + (ml - 10) + '" y="' + (y + 4) + '" text-anchor="end" font-size="11" fill="#6b7c8f">' + val.toFixed(0) + '%</text>');
      }
      series.forEach(function (se) {
        var pts = [];
        periods.forEach(function (p, i) {
          if (p[se.key] == null) return;
          pts.push([ml + group * (i + 0.5), gy(p[se.key]), p]);
        });
        if (pts.length > 1) {
          s.push('<polyline fill="none" stroke="' + se.color + '" stroke-width="2.5" stroke-linejoin="round" points="' +
            pts.map(function (t) { return t[0] + ',' + t[1]; }).join(' ') + '"/>');
        }
        pts.forEach(function (t) {
          s.push('<circle cx="' + t[0] + '" cy="' + t[1] + '" r="4.5" fill="#fff" stroke="' + se.color + '" stroke-width="2"><title>' +
            esc(t[2].label + '｜' + se.name + ' ' + pct(t[2][se.key])) + '</title></circle>');
        });
      });
      periods.forEach(function (p, i) {
        var cx = ml + group * (i + 0.5);
        s.push('<text x="' + cx + '" y="' + (mt + ph + 20) + '" text-anchor="middle" font-size="11" fill="#52657a">' + esc(shortLabel(p.label)) + '</text>');
        s.push('<text x="' + cx + '" y="' + (mt + ph + 36) + '" text-anchor="middle" font-size="10" fill="#9aa8b6">' + esc((p.end || '').slice(0, 7)) + '</text>');
      });
      s.push(legend(W - mr - 190, 10, series.map(function (x) { return [x.name, x.color]; })));
    }
    s.push('</svg>');
    box.innerHTML = s.join('');
  }
  function niceStep(raw) {
    var exp = Math.pow(10, Math.floor(Math.log10(Math.max(raw, 0.0001))));
    var f = raw / exp;
    return (f <= 1 ? 1 : f <= 2 ? 2 : f <= 5 ? 5 : 10) * exp;
  }
  function fmtAxis(v) {
    if (v >= 10000) return (v / 10000).toFixed(1) + '万';
    if (v >= 100) return v.toFixed(0);
    if (v >= 1) return v.toFixed(1);
    return v.toFixed(2);
  }
  function legend(x, y, items) {
    var out = '<g>';
    items.forEach(function (it, i) {
      var px = x + i * 92;
      out += '<rect x="' + px + '" y="' + y + '" width="10" height="10" rx="2" fill="' + it[1] + '"/>' +
        '<text x="' + (px + 15) + '" y="' + (y + 10) + '" font-size="11" fill="#52657a">' + esc(it[0]) + '</text>';
    });
    return out + '</g>';
  }

  // ---------------- 财报表格 ----------------
  function renderFin(fin) {
    if (!fin || !fin.periods || !fin.periods.length) {
      $('finMeta').textContent = '财报数据暂不可用';
      $('finTable').style.display = 'none';
      renderChart(null);
      $('finNote').textContent = (state.data.errors.financials || '');
      return;
    }
    $('finTable').style.display = '';
    $('finMeta').textContent = fin.basis + ' · 单位 ' + fin.unit + ' · 来源 ' + fin.source;
    $('finNote').textContent = fin.note + ' 披露日期以各公司公告为准。';
    renderChart(fin.periods, state.mode, fin.scale, fin.unit);

    var hasRoe = fin.periods.some(function (p) { return p.roe != null; });
    var head = ['报告期', '截止日', '营收', '营收同比', '净利润', '净利同比', '毛利率', '净利率'];
    if (hasRoe) head.push('ROE');
    $('finHead').innerHTML = head.map(function (h) { return '<th>' + esc(h) + '</th>'; }).join('');
    $('finBody').innerHTML = fin.periods.map(function (p) {
      var row = [
        '<td>' + esc(p.label) + '</td>', '<td>' + esc(p.end) + '</td>',
        '<td>' + amount(p.revenue, fin.scale) + '</td>',
        '<td class="' + toneClass(p.revenue_yoy) + '">' + pct(p.revenue_yoy) + '</td>',
        '<td>' + amount(p.net_profit, fin.scale) + '</td>',
        '<td class="' + toneClass(p.net_yoy) + '">' + pct(p.net_yoy) + '</td>',
        '<td>' + (p.gross_margin == null ? '—' : p.gross_margin.toFixed(2) + '%') + '</td>',
        '<td>' + (p.net_margin == null ? '—' : p.net_margin.toFixed(2) + '%') + '</td>'
      ];
      if (hasRoe) row.push('<td>' + (p.roe == null ? '—' : p.roe.toFixed(2) + '%') + '</td>');
      return '<tr>' + row.join('') + '</tr>';
    }).join('');
  }

  // ---------------- 公告 ----------------
  function renderAnn(ann) {
    if (!ann || !ann.items || !ann.items.length) {
      $('annMeta').textContent = '近 30 天披露数据暂不可用';
      $('annList').innerHTML = '<div class="empty">' + esc((state.data.errors.announcements || '未获取到披露记录')) + '</div>';
      $('annNote').textContent = '';
      return;
    }
    var market = state.data.info.market;
    var threshold = market === 'US' ? 50 : 4;
    $('annMeta').textContent = ann.window + ' · 共 ' + ann.total + ' 条 · 来源 ' + ann.source;
    var note = ann.note || '';
    if (ann.routine_count) note += ' 另有 ' + ann.routine_count + ' 条内部人交易等例行备案未列入。';
    $('annNote').textContent = note;

    function paint() {
      var only = $('majorOnly').checked;
      var rows = ann.items.filter(function (it) { return !only || it.importance >= threshold; });
      if (!rows.length) { $('annList').innerHTML = '<div class="empty">当前筛选条件下没有记录</div>'; return; }
      $('annList').innerHTML = rows.map(function (it) {
        var major = it.importance >= threshold;
        var title = it.url ? '<a class="ann-title" href="' + esc(it.url) + '" target="_blank" rel="noopener">' + esc(it.title) + '</a>'
          : '<span class="ann-title">' + esc(it.title) + '</span>';
        return '<div class="ann-item"><div class="ann-date">' + esc(it.date) + '</div><div class="ann-body">' + title +
          (it.category ? '<div class="ann-cat">' + esc(it.category) + '</div>' : '') + '</div>' +
          '<span class="ann-flag ' + (major ? '' : 'normal') + '">' + (major ? '重大' : '一般') + '</span></div>';
      }).join('');
    }
    $('majorOnly').onchange = paint;
    paint();
  }

  // ---------------- 主流程 ----------------
  function render(data) {
    state.data = data;
    if (!data.ok) {
      $('result').classList.add('hidden');
      $('errorBox').textContent = data.error || '查询失败';
      $('errorBox').classList.remove('hidden');
      return;
    }
    $('errorBox').classList.add('hidden');
    var q = data.quote, info = data.info;
    $('sName').textContent = q ? q.name : (info.name || info.symbol);
    $('sCode').textContent = info.symbol;
    $('sMarket').textContent = marketName(info.market);
    $('sPrice').textContent = q && q.price != null ? num(q.price) + ' ' + q.currency : '—';
    $('sChange').textContent = q ? (num(q.change) + '  ' + pct(q.change_pct)) : '—';
    $('sChange').className = 'change ' + toneClass(q ? q.change_pct : 0);
    $('sPrice').className = 'price ' + toneClass(q ? q.change_pct : 0);
    $('sStatus').textContent = q ? q.status + ' · ' + (q.currency === 'CNY' ? '人民币' : q.currency === 'USD' ? '美元' : '港元') : '行情暂不可用';
    $('sTime').textContent = q ? q.source_time : '—';
    $('sFetch').textContent = data.fetched_at;

    renderHighlights(data.highlights);
    renderQuote(q, data.errors.quote || '');
    renderFin(data.financials);
    renderAnn(data.announcements);
    $('result').classList.remove('hidden');
  }

  function query(code) {
    code = String(code || '').trim();
    if (!code) return;
    $('loading').classList.remove('hidden');
    $('errorBox').classList.add('hidden');
    $('searchBtn').disabled = true;
    fetch('/api/stock?code=' + encodeURIComponent(code), { headers: { Accept: 'application/json' } })
      .then(function (r) { return r.json().catch(function () { throw new Error('服务返回了非 JSON 内容'); }); })
      .then(render)
      .catch(function (e) {
        $('result').classList.add('hidden');
        $('errorBox').textContent = '请求失败：' + e.message;
        $('errorBox').classList.remove('hidden');
      })
      .finally(function () {
        $('loading').classList.add('hidden');
        $('searchBtn').disabled = false;
      });
  }

  $('searchForm').addEventListener('submit', function (e) { e.preventDefault(); query($('codeInput').value); });
  document.querySelectorAll('.chip').forEach(function (btn) {
    btn.addEventListener('click', function () { $('codeInput').value = btn.dataset.code; query(btn.dataset.code); });
  });
  $('chartToggle').addEventListener('click', function (e) {
    var btn = e.target.closest('button');
    if (!btn || !state.data || !state.data.financials) return;
    state.mode = btn.dataset.mode;
    Array.prototype.forEach.call(this.querySelectorAll('button'), function (b) { b.classList.toggle('active', b === btn); });
    var f = state.data.financials;
    renderChart(f.periods, state.mode, f.scale, f.unit);
  });
  var initial = new URLSearchParams(window.location.search).get('code');
  if (initial) { $('codeInput').value = initial; query(initial); }
  else { query('600519'); }
})();
