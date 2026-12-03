(function() {
  var payloadEl = document.getElementById('hc-ledger-data');
  if (!payloadEl) return;
  var DATA = JSON.parse(payloadEl.textContent || '{}');
  var RUNS = DATA.runs || [];
  var GATES = DATA.core_gate_order || [];
  var LAYER_LABELS = DATA.layer_labels || {};
  if (!RUNS.length) return;

  var state = {
    releaseFilter: 'all',
    selectedId: RUNS[RUNS.length - 1].run_id,
    matrixWindow: RUNS.length > 18 ? 'latest12' : 'all',
    findingFilter: 'all',
    findingQuery: ''
  };

  function esc(v) {
    return String(v == null ? '' : v)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  function shortCode(rid) {
    var m = /^(HC|Q)-.*-(\d{2,3})$/.exec(rid || '');
    return m ? m[1] + '-' + m[2] : rid;
  }

  function axisCode(rid) {
    var c = shortCode(rid);
    return c.indexOf('HC-') === 0 ? c.slice(3) : c;
  }

  function relKey(r) {
    return String(r.release_tag || r.release_display || 'other').toLowerCase().replace(/é/g, 'e').replace(/\s+/g, '-');
  }

  function statusPill(st) {
    var low = String(st || '').toLowerCase();
    var cls = 'fail';
    var label = st;
    if (low === 'pass' || low === 'fixed' || low === 'live-gcp-verified' || low === 'completed' || low === 'pass_with_friction') {
      cls = low === 'pass_with_friction' ? 'warn' : 'pass';
    } else if (low === 'partial' || low === 'workaround' || low === 'minor' || low === 'verifier-blocked' || low === 'stale') {
      cls = 'warn';
    } else if (low === 'not_run' || low === 'not run' || low === 'never_run') {
      cls = 'notrun';
      if (low === 'not_run') label = 'NOT RUN';
    } else if (low.indexOf('planned') === 0) {
      cls = 'purple';
    }
    return '<span class="pill ' + cls + '">' + esc(label) + '</span>';
  }

  function renderFreshness() {
    var mount = document.getElementById('freshness-mount');
    if (!mount) return;
    var items = DATA.freshness_matrix || [];
    if (!items.length) {
      mount.innerHTML = '<p class="kpi-note">No suite freshness entries available.</p>';
      return;
    }
    mount.innerHTML = '<div class="freshness-grid">' + items.map(function(item) {
      var fr = String(item.freshness || 'NEVER_RUN').toUpperCase();
      var bCls = fr === 'FRESH' ? 'badge-fresh' : (fr === 'REGRESSED' ? 'badge-regressed' : (fr === 'STALE' ? 'badge-stale' : 'badge-never'));
      var lastRun = item.last_run_id ? ('<button class="rail-pill" data-run="' + esc(item.last_run_id) + '">' + esc(shortCode(item.last_run_id)) + '</button>') : '<span class="mono">none</span>';
      var stLbl = item.last_status && item.last_status !== 'PASS' ? ('Last (' + esc(item.last_status) + ')') : 'Last PASS';
      var pinMeta = item.last_scion_version ? ('Scion <span class="mono">' + esc(item.last_scion_version) + '</span> &middot; ' + esc(item.rounds_since_run) + ' round(s) ago') : 'Never qualified live';
      return '<div class="fresh-card">' +
        '<div class="fresh-head">' +
          '<div class="fresh-title"><span class="mono">' + esc(item.id) + '</span> &middot; ' + esc(item.short_label || item.name) + '</div>' +
          '<span class="pill ' + bCls + '">' + esc(fr) + '</span>' +
        '</div>' +
        '<div class="fresh-meta">' + esc(item.topology || '') + '</div>' +
        '<div class="fresh-meta">' + stLbl + ': ' + lastRun + ' &middot; ' + pinMeta + '</div>' +
        '<div class="fresh-meta">' + esc(item.reason || '') + '</div>' +
      '</div>';
    }).join('') + '</div>';
  }

  function filteredRuns() {
    if (state.releaseFilter === 'all') return RUNS;
    return RUNS.filter(function(r) { return relKey(r) === state.releaseFilter; });
  }

  function renderLayerSvg(findings) {
    if (!findings || !findings.length) {
      return '<p class="kpi-note">Zero friction items recorded in this round.</p>';
    }
    var map = {};
    findings.forEach(function(item) {
      var l = item.layer || 'other';
      var lbl = LAYER_LABELS[l] || l;
      if (!map[lbl]) map[lbl] = [0, 0];
      if (item.severity === 'showstopper') map[lbl][0] += 1;
      else map[lbl][1] += 1;
    });
    var rows = Object.keys(map).map(function(k) { return [k, map[k][0], map[k][1]]; });
    rows.sort(function(a, b) { return (b[1] + b[2]) - (a[1] + a[2]) || a[0].localeCompare(b[0]); });
    var maxT = rows.reduce(function(acc, r) { return Math.max(acc, r[1] + r[2]); }, 1);
    var rowH = 28, padT = 22, labelW = 152, chartW = 300;
    var svgW = labelW + chartW + 70, svgH = padT + rows.length * rowH + 10;
    var out = [
      '<svg class="trend-svg" viewBox="0 0 ' + svgW + ' ' + svgH + '" role="img" aria-label="Findings by layer">',
      '<text x="' + labelW + '" y="13" font-size="11" fill="currentColor" opacity="0.7">Showstoppers (red) vs Minor (amber)</text>'
    ];
    rows.forEach(function(r, idx) {
      var y = padT + idx * rowH;
      var sw = Math.round((r[1] / maxT) * chartW);
      var mw = Math.round((r[2] / maxT) * chartW);
      out.push('<text x="' + (labelW - 10) + '" y="' + (y + 15) + '" text-anchor="end" font-size="11.5" fill="currentColor">' + esc(r[0]) + '</text>');
      if (sw > 0) out.push('<rect x="' + labelW + '" y="' + (y + 3) + '" width="' + sw + '" height="16" rx="3" fill="#c5221f"/>');
      if (mw > 0) out.push('<rect x="' + (labelW + sw + (sw ? 2 : 0)) + '" y="' + (y + 3) + '" width="' + mw + '" height="16" rx="3" fill="#e37400"/>');
      out.push('<text x="' + (labelW + sw + mw + 10) + '" y="' + (y + 15) + '" font-size="11" font-weight="700" fill="currentColor">' + r[1] + 'S / ' + r[2] + 'M</text>');
    });
    out.push('</svg>');
    return out.join('');
  }

  function renderProofs(run) {
    var proofs = run.live_proofs || {};
    var tracks = run.tracks || {};
    var keys = Object.keys(proofs).filter(function(k) { return k !== 'kaizen_zero_token' && proofs[k] && typeof proofs[k] === 'object'; });
    if (!keys.length) return '<p class="kpi-note">No live proof payload recorded.</p>';
    var html = [];
    keys.forEach(function(key, idx) {
      var blk = proofs[key];
      var isA = key.indexOf('track_a') === 0;
      var isB = key.indexOf('track_b') === 0;
      var tMeta = isA ? tracks.track_a : (isB ? tracks.track_b : null);
      var heading = (tMeta && tMeta.name) ? tMeta.name : (blk.summary || key.replace(/_/g, ' '));
      html.push('<h3' + (idx > 0 ? ' style="margin-top:12px;"' : '') + '>' + esc(heading) + '</h3>');
      if (Array.isArray(blk.turns)) {
        blk.turns.forEach(function(t) {
          var meta = t.tool_call ? (esc(t.tool_call) + ' -> HTTP ' + esc(t.http_status || '') + (t.latency_ms != null ? ' (' + esc(t.latency_ms) + ' ms)' : '')) : '';
          html.push('<div class="proof-box"><strong>Turn:</strong> ' + esc(t.input || '') + (meta ? '<br/><span class="mono">' + meta + '</span>' : '') + '<br/>&ldquo;' + esc(t.response || '') + '&rdquo;</div>');
        });
      }
      if (blk.turn && typeof blk.turn === 'object') {
        var tn = blk.turn;
        html.push('<div class="proof-box"><strong>' + esc(tn.endpoint || 'Live Turn') + '</strong><br/>' + esc(tn.input || '') + '<br/><span class="mono">' + esc(tn.tool_call || '') + ' -> HTTP ' + esc(tn.http_status || '') + '</span><br/>&ldquo;' + esc(tn.response || '') + '&rdquo;</div>');
      }
      if (blk.security_highlight) {
        html.push('<div class="proof-box sec"><strong>Security &amp; Boundary Proof:</strong> ' + esc(blk.security_highlight) + '</div>');
      } else if (blk.iam_probes && blk.iam_probes.worker_reasoning_engine_before_fix != null) {
        var ip = blk.iam_probes;
        html.push('<div class="proof-box sec"><strong>F27 Live IAM Re-Probe:</strong> Before <span class="mono">HTTP ' + esc(ip.worker_reasoning_engine_before_fix) + '</span> -> After <span class="mono">HTTP ' + esc(ip.worker_reasoning_engine_after_fix) + '</span> (Vertex predict <span class="mono">HTTP ' + esc(ip.worker_vertex_predict_after_fix) + '</span>).</div>');
      }
    });
    return '<div class="proof-scroll">' + html.join('') + '</div>';
  }

  function renderFindingsRows(findings) {
    var q = state.findingQuery.trim().toLowerCase();
    var mode = state.findingFilter;
    var matched = findings.filter(function(item) {
      if (mode === 'showstopper' && item.severity !== 'showstopper') return false;
      if (mode === 'minor' && item.severity !== 'minor') return false;
      if (mode === 'escape' && !item.mock_escape) return false;
      if (mode === 'workaround' && item.status !== 'workaround') return false;
      if (q) {
        var hay = (item.id + ' ' + item.gate + ' ' + item.layer + ' ' + item.title + ' ' + item.resolution).toLowerCase();
        if (hay.indexOf(q) === -1) return false;
      }
      return true;
    });
    if (!matched.length) {
      return '<tr><td colspan="5" class="kpi-note" style="text-align:center;padding:16px;">No findings match the current filter.</td></tr>';
    }
    return matched.map(function(item) {
      var sev = item.severity === 'showstopper' ? '<span class="pill fail">Showstopper</span>' : '<span class="pill warn">Minor</span>';
      var escTag = item.mock_escape ? '<span class="pill fail">Mock Escape</span>' : '<span class="pill info">Direct</span>';
      var layerTxt = LAYER_LABELS[item.layer] || item.layer;
      return '<tr><td class="mono nowrap"><strong>' + esc(item.id) + '</strong></td>' +
        '<td class="nowrap">' + sev + ' ' + escTag + '</td>' +
        '<td class="mono nowrap">' + esc(item.gate) + '<br/>' + esc(layerTxt) + '</td>' +
        '<td><strong>' + esc(item.title) + '</strong><br/><span class="kpi-note">' + esc(item.resolution) + '</span></td>' +
        '<td class="nowrap">' + statusPill(item.status) + '</td></tr>';
    }).join('');
  }

  function renderRunDetail(run) {
    var isV2 = String(run.schema_version || '') === '2';
    var ev = isV2 ? (run.evolution_metrics || {}) : (run.core_v1.evolution_metrics || {});
    var fpPct = Number(ev.cold_start_first_pass_rate_pct || 0);
    var fpCnt = Number(ev.cold_start_first_pass_count || 0);
    var totalG = isV2 ? Number(ev.executed_suites_count || ev.executed_gates_count || Object.keys(run.suites || {}).length || 6) : Number(run.core_v1.gate_count || 18);
    var fric = ev.manual_friction_count || {total: 0, showstoppers: 0, minor: 0};
    var escInfo = ev.mock_to_reality_escape_rate || {count: 0, pct_of_friction: 0};
    var findings = run.findings || [];
    var wkCount = findings.filter(function(x) { return x.status === 'workaround'; }).length;
    var showPct = (fric.showstoppers / Math.max(1, fric.total)) * 100;
    var minorPct = 100 - showPct;
    var td = run.teardown || {};
    var resVal = td.residual_usd != null ? td.residual_usd : td.residual_cost_usd;
    var resCost = resVal != null ? '$' + resVal : '$0';

    var suiteMeta = DATA.permanent_suites || {};
    var suiteMap = (DATA.run_suites && DATA.run_suites[run.run_id]) || run.suites || {};
    var suiteRows = Object.keys(suiteMeta).map(function(sid) {
      var meta = suiteMeta[sid] || {};
      var sEntry = suiteMap[sid] || {status: 'NOT_RUN', reason: 'Not recorded.'};
      var detail = sEntry.reason || (Array.isArray(sEntry.checks) ? sEntry.checks.join(', ') : meta.surface || '');
      return '<tr><td class="mono nowrap"><strong>' + esc(sid) + '</strong></td>' +
        '<td><strong>' + esc(meta.short_label || sid) + '</strong><br/><span class="kpi-note">' + esc(meta.topology || '') + '</span></td>' +
        '<td>' + esc(detail) + '</td>' +
        '<td class="nowrap">' + statusPill(sEntry.status || 'NOT_RUN') + '</td></tr>';
    }).join('');
    var suitePanelHtml = '<div class="card"><h2>Capability Matrix Coverage (S1&ndash;S6)</h2>' +
      '<p class="sub" style="margin-bottom:10px;">Executed capability suites vs. explicit <span class="mono">NOT RUN</span> scope in this round.</p>' +
      '<div class="table-scroll"><table><thead><tr><th>Suite</th><th>Capability Target</th><th>Scope / Reason</th><th>Status</th></tr></thead><tbody>' + suiteRows + '</tbody></table></div></div>';

    var qualityHtml = '';
    if (run.quality_metrics && typeof run.quality_metrics === 'object') {
      var qm = run.quality_metrics;
      var wc = qm.wall_clock_min != null ? ' &middot; Wall Clock: <strong>' + esc(qm.wall_clock_min) + ' min</strong>' : '';
      var tok = qm.tokens_total != null ? ' &middot; Tokens: <strong>' + esc(qm.tokens_total) + '</strong>' : '';
      qualityHtml = '<div class="card"><h2>Phase 2 Agent Quality Benchmark</h2>' +
        '<p class="sub">Task <span class="mono">' + esc(qm.task_id) + '</span> &middot; Verdict: ' + statusPill(qm.verdict_level) +
        ' &middot; Pass@1: <strong>' + (qm.pass_at_1 ? 'YES' : 'NO') + '</strong>' +
        ' &middot; First-Pass Verdict: <strong>' + esc(qm.first_pass_verdict_rate_pct) + '%</strong>' +
        ' &middot; Review Rounds: <strong>' + esc(qm.review_rounds) + '</strong>' + wc + tok + '</p></div>';
    }

    var additiveHtml = Object.keys(run.additive_gates || {}).map(function(bKey) {
      var blk = run.additive_gates[bKey];
      var gMap = blk.gates || {};
      var rows = Object.keys(gMap).map(function(gid) {
        var g = gMap[gid];
        return '<tr><td class="mono nowrap"><strong>' + esc(gid) + '</strong></td>' +
          '<td><strong>' + esc(g.name) + '</strong>' + (g.evidence ? '<br/><span class="kpi-note">' + esc(g.evidence) + '</span>' : '') + '</td>' +
          '<td>' + esc(g.criteria || '') + '</td>' +
          '<td class="nowrap">' + statusPill(g.status) + '</td></tr>';
      }).join('');
      return '<div class="card"><h2>Additive Gates: <span class="mono">' + esc(bKey) + '</span> ' + statusPill(blk.status || 'completed') + '</h2>' +
        '<p class="sub" style="margin-bottom:10px;">' + esc(blk.topology_target || '') + '</p>' +
        '<div class="table-scroll"><table><thead><tr><th>Gate</th><th>Requirement &amp; Evidence</th><th>Pass Criteria</th><th>State</th></tr></thead><tbody>' + rows + '</tbody></table></div></div>';
    }).join('');

    var fBtns = [
      ['all', 'All (' + findings.length + ')'],
      ['showstopper', 'Showstoppers (' + fric.showstoppers + ')'],
      ['minor', 'Minor (' + fric.minor + ')'],
      ['escape', 'Mock Escapes (' + escInfo.count + ')'],
      ['workaround', 'Workarounds (' + wkCount + ')']
    ].map(function(pair) {
      return '<button class="chip-btn' + (state.findingFilter === pair[0] ? ' active' : '') + '" onclick="setFindingFilter(\'' + pair[0] + '\')">' + pair[1] + '</button>';
    }).join('');

    var mount = document.getElementById('run-detail-mount');
    mount.innerHTML =
      '<div class="run-banner">' +
        '<div><h2 style="margin-bottom:4px;">' + esc(shortCode(run.run_id)) + ' &middot; <span class="mono">' + esc(run.run_id) + '</span> ' +
        '<span class="pill info">' + esc(run.release_display) + ' ' + esc(run.release_version) + '</span> ' +
        '<span class="pill pass">Teardown ' + esc(resCost) + '</span></h2>' +
        '<p class="sub">' + esc(run.topology || '') + '</p></div>' +
        '<div class="meta-pills"><span class="pill purple">' + esc(run.completed_at_brt || run.date_brt || '') + '</span></div>' +
      '</div>' +
      '<div class="grid grid-3">' +
        '<div class="card"><div class="kpi-label">1. Cold-Start First-Pass Rate</div><div class="kpi-val">' + fpPct.toFixed(1) + '%</div>' +
        '<p class="kpi-note">' + fpCnt + '/' + totalG + (isV2 ? ' suites' : ' core_v1') + ' passed Attempt 1. Final: ' + ev.end_of_round_pass_count + '/' + totalG + ' PASS' + (ev.end_of_round_partial_count ? ', ' + ev.end_of_round_partial_count + ' PARTIAL' : '') + '.</p>' +
        '<div class="bar-track"><div class="bar-fill bar-info" style="width:' + fpPct.toFixed(1) + '%"></div></div>' +
        '<div class="bar-caption"><span>Measured: ' + fpPct.toFixed(1) + '%</span><span>Target: &gt;=90%</span></div></div>' +
        '<div class="card"><div class="kpi-label">2. Manual Friction Count</div><div class="kpi-val">' + fric.total + ' <span style="font-size:0.95rem;font-weight:600;color:var(--text-muted)">(' + fric.showstoppers + 'S / ' + fric.minor + 'M)</span></div>' +
        '<p class="kpi-note">' + fric.showstoppers + ' Showstoppers and ' + fric.minor + ' Minor items captured live (' + (fric.total - wkCount) + '/' + fric.total + ' fixed).</p>' +
        '<div class="bar-track"><div class="bar-fill bar-fail" style="width:' + showPct.toFixed(1) + '%"></div><div class="bar-fill bar-warn" style="width:' + minorPct.toFixed(1) + '%"></div></div>' +
        '<div class="bar-caption"><span>Showstoppers: ' + fric.showstoppers + '</span><span>Minor: ' + fric.minor + '</span></div></div>' +
        '<div class="card"><div class="kpi-label">3. Mock-to-Reality Escapes</div><div class="kpi-val">' + escInfo.count + ' <span style="font-size:0.95rem;font-weight:600;color:var(--text-muted)">(' + Number(escInfo.pct_of_friction || 0).toFixed(1) + '%)</span></div>' +
        '<p class="kpi-note">Defects passing offline pytest, build checks, and terraform validate before failing on live APIs.</p>' +
        '<div class="bar-track"><div class="bar-fill bar-warn" style="width:' + Number(escInfo.pct_of_friction || 0).toFixed(1) + '%"></div></div>' +
        '<div class="bar-caption"><span>Escapes: ' + escInfo.count + '</span><span>Target: 0</span></div></div>' +
      '</div>' +
      qualityHtml +
      suitePanelHtml +
      '<div class="grid grid-2">' +
        '<div class="card"><h2>Findings Distribution by Layer</h2><p class="sub" style="margin-bottom:8px;">Where live GCP qualification exposed real gaps in ' + esc(shortCode(run.run_id)) + '.</p><div class="svg-box">' + renderLayerSvg(findings) + '</div></div>' +
        '<div class="card"><h2>Live Verification Proofs</h2>' + renderProofs(run) + '</div>' +
      '</div>' +
      '<div class="card">' +
        '<div class="toolbar-row"><h2 style="margin:0;">Findings Ledger (' + findings.length + ' Empirical Items)</h2>' +
        '<input class="search-input" type="search" placeholder="Filter findings by ID, gate, or text..." value="' + esc(state.findingQuery) + '" oninput="setFindingQuery(this.value)"/></div>' +
        '<div class="filter-bar" style="margin-bottom:10px;">' + fBtns + '</div>' +
        '<div class="table-scroll"><table><thead><tr><th>ID</th><th>Class</th><th>Gate / Layer</th><th>Finding &amp; Resolution</th><th>Status</th></tr></thead>' +
        '<tbody id="findings-tbody">' + renderFindingsRows(findings) + '</tbody></table></div>' +
      '</div>' +
      additiveHtml;
  }

  function renderHeatmap(selectedRun) {
    var visibleRuns = RUNS;
    if (state.matrixWindow === 'latest8') visibleRuns = RUNS.slice(-8);
    else if (state.matrixWindow === 'latest12') visibleRuns = RUNS.slice(-12);
    else if (state.matrixWindow === 'release') {
      var rk = relKey(selectedRun);
      visibleRuns = RUNS.filter(function(r) { return relKey(r) === rk; });
    }
    var headCols = visibleRuns.map(function(r) {
      var active = r.run_id === selectedRun.run_id ? ' hc-active' : '';
      var num = axisCode(r.run_id);
      return '<th class="hc-col' + active + '" data-run="' + esc(r.run_id) + '" title="' + esc(r.run_id + ' (' + r.release_display + ' ' + r.release_version + ')') + '">' + esc(num) + '</th>';
    }).join('');
    var gateMetaSrc = selectedRun.core_v1 ? selectedRun : (RUNS.slice().reverse().find(function(r) { return r.core_v1; }) || selectedRun);
    var selGates = (gateMetaSrc.core_v1 && gateMetaSrc.core_v1.gates) || {};
    var bodyRows = GATES.map(function(gid) {
      var gmeta = selGates[gid] || {};
      var cells = visibleRuns.map(function(r) {
        var act = r.run_id === selectedRun.run_id ? ' hc-active' : '';
        if (!r.core_v1 || !r.core_v1.gates) {
          return '<td class="hc-cell' + act + '" data-run="' + esc(r.run_id) + '" title="' + esc(shortCode(r.run_id) + ' ' + gid + ': Schema v2 matrix run') + '"><span class="hm-dot hm-notrun">&middot;</span></td>';
        }
        var g = (r.core_v1.gates || {})[gid] || {};
        var fp = Boolean(g.first_pass);
        var fin = String(g.final_status || 'FAIL').toUpperCase();
        var cls = 'hm-fail', sym = '!';
        if (fp && fin === 'PASS') { cls = 'hm-pass'; sym = '&#10003;'; }
        else if (fin === 'PASS') { cls = 'hm-fric'; sym = '&#9680;'; }
        else if (fin === 'PARTIAL') { cls = 'hm-part'; sym = '&#9651;'; }
        else if (fin === 'NOT_RUN') { cls = 'hm-notrun'; sym = '&middot;'; }
        var fids = (g.friction_ids || []).join(', ');
        var tip = shortCode(r.run_id) + ' ' + gid + ': Cold ' + (fp ? 'PASS' : 'FRICTION') + ' / Final ' + fin + (fids ? ' (' + fids + ')' : '');
        return '<td class="hc-cell' + act + '" data-run="' + esc(r.run_id) + '" title="' + esc(tip) + '"><span class="hm-dot ' + cls + '">' + sym + '</span></td>';
      }).join('');
      return '<tr><td class="col-gate mono"><strong>' + esc(gid) + '</strong><br/><span class="kpi-note">L' + esc(gmeta.level) + '</span></td>' +
        '<td class="col-req"><strong>' + esc(gmeta.name || gid) + '</strong><br/><span class="kpi-note">' + esc(gmeta.evidence || '') + '</span></td>' + cells + '</tr>';
    }).join('');

    var mount = document.getElementById('heatmap-mount');
    mount.innerHTML =
      '<div class="table-scroll"><table class="heatmap"><thead><tr>' +
      '<th class="col-gate">Gate</th><th class="col-req">Requirement &amp; ' + esc(shortCode(gateMetaSrc.run_id)) + ' Evidence</th>' +
      headCols + '</tr></thead><tbody>' + bodyRows + '</tbody></table></div>';
    document.querySelectorAll('.win-btn').forEach(function(b) {
      b.classList.toggle('active', b.dataset.win === state.matrixWindow);
    });
  }

  function syncNav() {
    var list = filteredRuns();
    var sel = document.getElementById('run-select');
    sel.innerHTML = list.map(function(r) {
      return '<option value="' + esc(r.run_id) + '"' + (r.run_id === state.selectedId ? ' selected' : '') + '>' +
        esc(shortCode(r.run_id) + ' — ' + r.release_display + ' ' + r.release_version + ' (' + (r.date_brt || '') + ')') + '</option>';
    }).join('');
    var rail = document.getElementById('run-rail');
    rail.innerHTML = list.map(function(r) {
      var act = r.run_id === state.selectedId ? ' active' : '';
      return '<button class="rail-pill' + act + '" data-run="' + esc(r.run_id) + '" title="' + esc(r.run_id + ' (' + r.release_display + ')') + '">' + esc(shortCode(r.run_id)) + '</button>';
    }).join('');
    document.querySelectorAll('.rel-chip').forEach(function(b) {
      b.classList.toggle('active', b.dataset.rel === state.releaseFilter);
    });
    var idx = list.findIndex(function(r) { return r.run_id === state.selectedId; });
    document.getElementById('btn-prev').disabled = idx <= 0;
    document.getElementById('btn-next').disabled = idx < 0 || idx >= list.length - 1;
    // Scroll only the horizontal rail container so mobile viewports never pan horizontally.
    var activePill = rail.querySelector('.rail-pill.active');
    if (activePill) {
      rail.scrollLeft = Math.max(0, activePill.offsetLeft - Math.floor(rail.clientWidth / 2) + Math.floor(activePill.clientWidth / 2));
    }
  }

  function syncCharts() {
    document.querySelectorAll('.chart-pt, .chart-bar').forEach(function(el) {
      el.classList.toggle('is-selected', el.dataset.run === state.selectedId);
    });
  }

  function renderAll() {
    var run = RUNS.find(function(r) { return r.run_id === state.selectedId; }) || RUNS[RUNS.length - 1];
    state.selectedId = run.run_id;
    renderFreshness();
    syncNav();
    syncCharts();
    renderRunDetail(run);
    renderHeatmap(run);
  }

  window.selectRun = function(runId) {
    if (!RUNS.some(function(r) { return r.run_id === runId; })) return;
    state.selectedId = runId;
    state.findingFilter = 'all';
    state.findingQuery = '';
    if (state.releaseFilter !== 'all') {
      var target = RUNS.find(function(r) { return r.run_id === runId; });
      if (target && relKey(target) !== state.releaseFilter) state.releaseFilter = 'all';
    }
    renderAll();
  };

  window.stepRun = function(delta) {
    var list = filteredRuns();
    var idx = list.findIndex(function(r) { return r.run_id === state.selectedId; });
    var next = idx + delta;
    if (next >= 0 && next < list.length) window.selectRun(list[next].run_id);
  };

  window.setReleaseFilter = function(rel) {
    state.releaseFilter = rel;
    var list = filteredRuns();
    if (list.length && !list.some(function(r) { return r.run_id === state.selectedId; })) {
      state.selectedId = list[list.length - 1].run_id;
    }
    renderAll();
  };

  window.setMatrixWindow = function(win) {
    state.matrixWindow = win;
    var run = RUNS.find(function(r) { return r.run_id === state.selectedId; }) || RUNS[RUNS.length - 1];
    renderHeatmap(run);
  };

  window.setFindingFilter = function(mode) {
    state.findingFilter = mode;
    var run = RUNS.find(function(r) { return r.run_id === state.selectedId; });
    if (run) renderRunDetail(run);
  };

  window.setFindingQuery = function(q) {
    state.findingQuery = q || '';
    var run = RUNS.find(function(r) { return r.run_id === state.selectedId; });
    var tbody = document.getElementById('findings-tbody');
    if (run && tbody) tbody.innerHTML = renderFindingsRows(run.findings || []);
  };

  document.addEventListener('click', function(e) {
    var target = e.target && e.target.closest ? e.target.closest('[data-run]') : null;
    if (target) {
      var rid = target.getAttribute('data-run');
      if (rid) window.selectRun(rid);
    }
  });

  document.addEventListener('keydown', function(e) {
    var tag = (e.target && e.target.tagName || '').toLowerCase();
    if (tag === 'input' || tag === 'select' || tag === 'textarea') return;
    if (e.key === 'ArrowLeft') window.stepRun(-1);
    else if (e.key === 'ArrowRight') window.stepRun(1);
  });

  renderAll();
})();
