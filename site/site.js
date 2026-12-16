/* panemog interactive showcase: grid simulator, floating popups, pony splash & Atari SFX. */
(function () {
  'use strict';
  var d = document;
  var SFX = window.AtariSFX || {
    unlock: function () {},
    setEnabled: function () { return false; },
    isEnabled: function () { return false; },
    tick: function () {},
    hoverTick: function () {},
    clickClear: function () {},
    doneChime: function () {},
    waitingAlert: function () {},
    rightClickClear: function () {},
    balanceSnap: function () {},
    popupOpen: function () {},
    popupClose: function () {},
    wisprDictate: function () {},
    splashIntro: function () {}
  };

  function escHtml(s) {
    return String(s || '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  /* ---------- code copy buttons ---------- */
  function copyText(text) {
    if (navigator.clipboard && window.isSecureContext) {
      return navigator.clipboard.writeText(text);
    }
    return new Promise(function (resolve, reject) {
      var ta = d.createElement('textarea');
      ta.value = text;
      ta.setAttribute('readonly', '');
      ta.style.position = 'fixed';
      ta.style.top = '-100px';
      d.body.appendChild(ta);
      ta.select();
      try { d.execCommand('copy') ? resolve() : reject(); } catch (e) { reject(e); }
      d.body.removeChild(ta);
    });
  }

  Array.prototype.forEach.call(d.querySelectorAll('figure.code'), function (fig) {
    var bar = fig.querySelector('.code-bar');
    var code = fig.querySelector('code');
    if (!bar || !code) { return; }
    var btn = d.createElement('button');
    btn.type = 'button';
    btn.className = 'copy';
    btn.textContent = 'copy';
    btn.setAttribute('aria-label', 'Copy snippet');
    var timer;
    btn.addEventListener('click', function () {
      SFX.tick();
      var text = code.textContent.replace(/\n+$/, '');
      copyText(text).then(function () { flash('copied', true); }, function () { flash('failed', false); });
    });
    function flash(label, ok) {
      btn.textContent = label;
      btn.classList.toggle('done', ok);
      clearTimeout(timer);
      timer = setTimeout(function () { btn.textContent = 'copy'; btn.classList.remove('done'); }, 1600);
    }
    bar.appendChild(btn);
  });

  /* ---------- interactive zellij grid simulator ---------- */
  var gridEl = d.getElementById('zgrid-frame');
  var overlayEl = d.getElementById('zgrid-overlay');
  var cmdEl = d.getElementById('sim-cli-cmd');
  var compactEl = d.getElementById('zgrid-compact-stats');
  var tabLabelEl = d.getElementById('zgrid-tab-label');

  if (gridEl) {
    var AGENT_META = {
      opencode: { emoji: '🟣', ascii: 'OC' },
      cursor: { emoji: '🔷', ascii: 'CUR' },
      grok: { emoji: '⚡', ascii: 'GRK' },
      agy: { emoji: '\ud83d\udd35', ascii: 'AGY' },
      claude: { emoji: '\ud83d\udfe0', ascii: 'CC' },
      codex: { emoji: '\ud83d\udfe2', ascii: 'CDX' }
    };
    var STATUS_GLYPH = { working: '\u25cf', idle: '\u2713', done: '\u2713', waiting: '!', fresh: '\u25cb' };

    var PRESETS = {
      '3x2': {
        cols: 3,
        cmd: 'mog --agents agy:3,claude:3 --cols 3',
        panes: [
          { id: 0, agent: 'agy', status: 'working', title: 'stripe webhook fix', branch: 'feat-pay*', age: '42s', prompt: '> retry idempotency key', detail: 'editing webhooks.py' },
          { id: 1, agent: 'agy', status: 'done', title: 'oauth token cache', branch: '', age: '1m', prompt: '> tests passed (14/14)', detail: 'cool white READY until you click' },
          { id: 2, agent: 'agy', status: 'working', title: 'sql index audit', branch: '', age: '3m', prompt: '> EXPLAIN ANALYZE', detail: 'scanning orders_idx' },
          { id: 3, agent: 'claude', status: 'idle', title: 'pharmacist call mvp', branch: '', age: '6m \u23f3', prompt: '> bridge verified', detail: 'stalled idle (click to toggle)' },
          { id: 4, agent: 'claude', status: 'waiting', title: 'approve bash', branch: 'fix-ci*', age: '18s', prompt: '? run pytest -q', detail: 'warm white WAIT ! (flashes until answered)' },
          { id: 5, agent: 'claude', status: 'fresh', title: 'new session', branch: '', age: '-', prompt: '/clear', detail: 'right-click any pane for /clear' }
        ]
      },
      '5up': {
        cols: 3,
        cmd: 'mog --agents agy:2,claude:3 --cols 3',
        panes: [
          { id: 0, agent: 'agy', status: 'working', title: 'stripe webhook fix', branch: 'feat-pay*', age: '42s', prompt: '> retry idempotency key', detail: 'top row (33%)' },
          { id: 1, agent: 'agy', status: 'done', title: 'oauth token cache', branch: '', age: '1m', prompt: '> tests passed (14/14)', detail: 'cool white READY (50%)' },
          { id: 2, agent: 'claude', status: 'idle', title: 'pharmacist call mvp', branch: '', age: '6m', prompt: '> bridge verified', detail: 'top row (33%)' },
          { id: 3, agent: 'claude', status: 'waiting', title: 'approve bash', branch: '', age: '18s', prompt: '? run pytest -q', detail: 'warm white WAIT ! (33%)' },
          { id: 4, agent: 'claude', status: 'working', title: 'zellij layout kdl', branch: '', age: '12s', prompt: '> updating layout.py', detail: 'bottom row (50%)' }
        ]
      },
      '2x2': {
        cols: 2,
        cmd: 'mog --agents agy:2,claude:2 --cols 2',
        panes: [
          { id: 0, agent: 'agy', status: 'working', title: 'stripe webhook fix', branch: 'feat-pay*', age: '42s', prompt: '> retry idempotency key', detail: 'editing webhooks.py' },
          { id: 1, agent: 'agy', status: 'done', title: 'oauth token cache', branch: '', age: '1m', prompt: '> tests passed (14/14)', detail: 'cool white READY' },
          { id: 2, agent: 'claude', status: 'waiting', title: 'approve bash', branch: '', age: '18s', prompt: '? run pytest -q', detail: 'waiting for permission' },
          { id: 3, agent: 'claude', status: 'working', title: 'zellij layout kdl', branch: '', age: '9s', prompt: '> updating layout.py', detail: 'running unit tests' }
        ]
      },
      'mix': {
        cols: 3,
        cmd: 'mog --agents agy:2,claude:2,codex:2 --cols 3',
        panes: [
          { id: 0, agent: 'agy', status: 'working', title: 'stripe webhook fix', branch: 'feat-pay*', age: '42s', prompt: '> retry idempotency key', detail: 'editing webhooks.py' },
          { id: 1, agent: 'agy', status: 'done', title: 'oauth token cache', branch: '', age: '1m', prompt: '> tests passed (14/14)', detail: 'cool white READY' },
          { id: 2, agent: 'claude', status: 'working', title: 'zellij layout kdl', branch: '', age: '15s', prompt: '> updating layout.py', detail: 'running unit tests' },
          { id: 3, agent: 'claude', status: 'waiting', title: 'approve bash', branch: 'fix-ci*', age: '18s', prompt: '? run pytest -q', detail: 'waiting for permission' },
          { id: 4, agent: 'codex', status: 'idle', title: 'docker build cache', branch: '', age: '4m', prompt: '> image pushed', detail: 'awaiting prompt' },
          { id: 5, agent: 'codex', status: 'working', title: 'grpc retry loop', branch: 'wt-grpc*', age: '29s', prompt: '> patching client.go', detail: 'running go test' }
        ]
      }
    };

    var WISPR_SAMPLES = [
      { prompt: '> add rate limit to /v1/calls', title: 'api rate limiter' },
      { prompt: '> fix safari audio worklet crash', title: 'safari audio fix' },
      { prompt: '> add homebrew tap and nix flake', title: 'brew and nix flake' },
      { prompt: '> keep done white until click', title: 'click-only white cue' }
    ];

    var currentLayout = '3x2';
    var badgeStyle = 'emoji';
    var tintOn = false;
    var hoverFocusOn = true;
    var flashOn = false;
    var focusedIdx = 0;
    var zoomedIdx = null;
    var activePopup = null; // 'top' | 'inbox' | 'focus' | 'splash' | null
    var focusQuery = '';
    var panesState = PRESETS['3x2'].panes.map(function (p) { return Object.assign({}, p); });
    var wisprCursor = 0;
    var wisprTimers = [];
    var splashTimers = [];
    var nextPaneId = 12;
    var jumpResult = d.getElementById('jump-result');
    var setupCommand = d.getElementById('setup-command');
    var gridLink;

    // Only a fixed grammar reaches the simulator. Rebuild shell commands from
    // validated pane data, never by pasting the fragment into a command.
    function sharedLayout(hash) {
      if (hash.length > 160) { return null; }
      var match = /^#agents=([a-z0-9:,]+)&cols=([1-6])$/.exec(hash);
      if (!match) { return null; }
      var parts = match[1].split(',');
      var agents = [];
      for (var i = 0; i < parts.length; i++) {
        var group = /^([a-z]+):([1-9]|1[0-2])$/.exec(parts[i]);
        if (!group || !Object.prototype.hasOwnProperty.call(AGENT_META, group[1])) { return null; }
        var count = Number(group[2]);
        if (agents.length + count > 12) { return null; }
        while (count--) { agents.push(group[1]); }
      }
      var sample = PRESETS['3x2'].panes;
      var panes = agents.map(function (agent, index) {
        var template = index === Math.min(4, agents.length - 1) ? sample[4] : sample[index % 4];
        return Object.assign({}, template, { id: index, agent: agent });
      });
      return { cols: Number(match[2]), panes: panes };
    }

    function gridSpec() {
      var groups = [];
      panesState.forEach(function (pane) {
        var last = groups[groups.length - 1];
        if (last && last.name === pane.agent) { last.count++; }
        else { groups.push({ name: pane.agent, count: 1 }); }
      });
      return groups.map(function (group) { return group.name + ':' + group.count; }).join(',');
    }

    function updateSetup() {
      var spec = gridSpec();
      var cols = Math.min(panesState.length, PRESETS[currentLayout].cols);
      setupCommand.textContent = d.getElementById('auto-command').textContent + ' --agents ' + spec + ' --cols ' + cols;
      gridLink = window.location.origin + '/play#agents=' + spec + '&cols=' + cols;
    }

    function resetLayout(layout) {
      clearTimers(wisprTimers);
      closePopup(true);
      zoomedIdx = null;
      focusedIdx = 0;
      currentLayout = layout;
      var preset = PRESETS[layout];
      panesState = preset.panes.map(function (p) { return Object.assign({}, p); });
      d.querySelectorAll('[data-sim-layout]').forEach(function (b) {
        b.setAttribute('aria-pressed', String(b.getAttribute('data-sim-layout') === layout));
      });
      if (jumpResult) {
        jumpResult.textContent = 'Press N or tap mog next to jump straight to the WAIT prompt.';
        d.getElementById('copy-status').textContent = '';
      }
      setCmdText('mog --agents ' + gridSpec() + ' --cols ' + preset.cols);
      renderGrid();
    }

    function loadGridLink() {
      var layout = sharedLayout(window.location.hash);
      d.getElementById('link-warning').hidden = !window.location.hash || !!layout;
      if (layout) { PRESETS.shared = layout; }
      resetLayout(layout ? 'shared' : '3x2');
    }

    if (setupCommand) {
      window.addEventListener('hashchange', loadGridLink);
      d.getElementById('replay').addEventListener('click', function () { resetLayout(currentLayout); });
      ['copy-grid', 'copy-auto', 'copy-link'].forEach(function (id) {
        var button = d.getElementById(id);
        var label = button.textContent;
        var timer;
        button.addEventListener('click', function () {
          var value = id === 'copy-link' ? gridLink :
            (id === 'copy-grid' ? setupCommand : d.getElementById('auto-command')).textContent;
          var status = d.getElementById('copy-status');
          copyText(value).then(function () {
            button.textContent = 'Copied!';
            status.textContent = id === 'copy-link' ? 'Grid link copied.' : 'Setup command copied.';
            clearTimeout(timer);
            timer = setTimeout(function () { button.textContent = label; status.textContent = ''; }, 1800);
          }, function () {
            status.textContent = 'Copy manually: ' + value;
            status.scrollIntoView({ block: 'nearest' });
          });
        });
      });
    }

    function clearTimers(list) {
      while (list.length) { clearTimeout(list.pop()); }
    }

    function computeRowGroups(count) {
      // Match config.parse_agents_spec when --cols is passed.
      var cols = PRESETS[currentLayout].cols;
      var rows = [];
      for (var i = 0; i < count; i += cols) { rows.push(Math.min(cols, count - i)); }
      return rows;
    }

    function setCmdText(text) {
      if (cmdEl) { cmdEl.textContent = '$ ' + text; }
    }

    function formatTitle(pane, isFlashFrame) {
      if (pane.status === 'fresh') {
        return '<span class="zpane-glyph">\u25cb</span>' +
          '<span class="zpane-title">' + escHtml(pane.title || 'new session') + '</span>';
      }
      if (pane.status === 'waiting' && isFlashFrame) {
        var waitPrefix = badgeStyle === 'emoji' ? '\ud83d\udd34 WAIT !' : (badgeStyle === 'name' ? 'WAIT !' : '[!!] WAIT !');
        return '<span class="zpane-glyph">' + waitPrefix + '</span>' +
          '<span class="zpane-title">' + escHtml(pane.title) + '</span>';
      }
      if (pane.status === 'done' && isFlashFrame) {
        var readyPrefix = badgeStyle === 'emoji' ? '\ud83d\udfe1 READY \u00b7' : (badgeStyle === 'name' ? 'READY' : '[OK] READY');
        return '<span class="zpane-glyph">' + readyPrefix + '</span>' +
          '<span class="zpane-title">' + escHtml(pane.title) + '</span>';
      }
      var meta = AGENT_META[pane.agent] || AGENT_META.claude;
      var glyph = STATUS_GLYPH[pane.status] || '\u25cf';
      var badgeHtml = '';
      if (badgeStyle === 'emoji') {
        badgeHtml = '<span class="zpane-badge">' + meta.emoji + '</span>';
      } else if (badgeStyle === 'name') {
        badgeHtml = '<span class="zpane-badge zname">' + escHtml(pane.agent) + '</span>';
      } else if (badgeStyle === 'ascii') {
        badgeHtml = '<span class="zpane-badge">[' + meta.ascii + ']</span>';
      }
      var branchHtml = pane.branch ? '<span class="zpane-branch">[' + escHtml(pane.branch) + ']</span>' : '';
      return badgeHtml +
        '<span class="zpane-glyph">' + glyph + '</span>' +
        '<span class="zpane-title">' + escHtml(pane.title) + '</span>' +
        branchHtml +
        '<span class="zpane-age">' + escHtml(pane.age || '-') + '</span>';
    }

    function makePaneEl(pane, idx, isZoomed) {
      var btn = d.createElement('button');
      btn.type = 'button';
      var isFlashing = (pane.status === 'waiting' || pane.status === 'done') && flashOn;
      var cls = 'zpane';
      if (isFlashing) { cls += ' flashing'; }
      if (idx === focusedIdx) { cls += ' is-focused'; }
      if (isZoomed) { cls += ' zoomed'; }
      btn.className = cls;
      btn.setAttribute('data-agent', pane.agent);
      btn.setAttribute('data-status', pane.status);
      btn.setAttribute('data-pane-idx', String(idx));
      btn.setAttribute('aria-label', pane.agent + ' pane ' + (idx + 1) + ', ' + pane.status + ', ' + pane.title);
      var hintRight = pane.status === 'done' ? 'click to ack \u00b7 right-click /clear' : (isZoomed ? 'click to exit zoom' : 'right-click /clear');
      btn.innerHTML =
        '<div class="zpane-head">' + formatTitle(pane, isFlashing) + '</div>' +
        '<div class="zpane-body">' +
          '<div class="prompt">' + escHtml(pane.prompt) + '</div>' +
          '<div class="detail">' + escHtml(pane.detail) + '</div>' +
          '<div class="state-tag"><span>state: ' + escHtml(pane.status) + '</span><span>' + hintRight + '</span></div>' +
        '</div>';

      btn.addEventListener('mouseenter', function () {
        if (!hoverFocusOn || activePopup || zoomedIdx !== null) { return; }
        if (focusedIdx !== idx) {
          focusedIdx = idx;
          SFX.hoverTick();
          // Hover focuses the pane cleanly, never clears white `done` highlight!
          Array.prototype.forEach.call(gridEl.querySelectorAll('.zpane'), function (el) {
            el.classList.toggle('is-focused', parseInt(el.getAttribute('data-pane-idx'), 10) === idx);
          });
          setCmdText('mog mouse  # hovered pane ' + (idx + 1) + ' (' + pane.title + ') -> focused, white done stays lit');
        }
      });

      btn.addEventListener('click', function () {
        focusedIdx = idx;
        if (zoomedIdx !== null) {
          zoomedIdx = null;
          SFX.popupClose();
          setCmdText('mog zoom  # restored tiled grid');
          renderGrid();
          return;
        }
        if (pane.status === 'done') {
          // Clicking white done pane snaps it back to dark idle cleanly.
          pane.status = 'idle';
          pane.detail = 'acknowledged by click (snapped back to dark)';
          SFX.clickClear();
          setCmdText('click ack -> pane ' + (idx + 1) + ' cleared to native dark');
        } else if (pane.status === 'working') {
          pane.status = 'done';
          pane.age = '1s';
          pane.detail = 'cool white READY until clicked (hover safe)';
          SFX.doneChime();
          setCmdText('turn finished -> unfocused pane ' + (idx + 1) + ' lit cool white');
        } else if (pane.status === 'waiting') {
          pane.status = 'working';
          pane.age = '1s';
          pane.prompt = '> running pytest -q';
          pane.detail = 'approved prompt, resumed turn';
          if (jumpResult) {
            jumpResult.textContent = 'Pane ' + (idx + 1) + ' is working again. ';
            var setupLink = d.createElement('button');
            setupLink.type = 'button';
            setupLink.className = 'sim-btn primary';
            setupLink.textContent = 'Get this grid';
            setupLink.addEventListener('click', function () {
              d.getElementById('setup').scrollIntoView({ block: 'center' });
              d.getElementById('copy-grid').focus({ preventScroll: true });
            });
            jumpResult.appendChild(setupLink);
          }
          SFX.tick();
          setCmdText('approved waiting prompt -> pane ' + (idx + 1) + ' working');
        } else {
          pane.status = 'waiting';
          if (jumpResult) {
            jumpResult.textContent = 'Press N or tap mog next to jump to a WAIT prompt.';
          }
          pane.age = '2s';
          if (pane.status === 'waiting' && pane.title === 'new session') { pane.title = 'approve bash'; }
          pane.prompt = '? run pytest -q';
          pane.detail = 'warm white WAIT ! (flashes until answered)';
          SFX.waitingAlert();
          setCmdText('permission prompt -> pane ' + (idx + 1) + ' flashing warm white');
        }
        renderGrid();
      });

      btn.addEventListener('contextmenu', function (e) {
        e.preventDefault();
        focusedIdx = idx;
        pane.status = 'fresh';
        pane.title = 'new session';
        pane.age = '-';
        pane.prompt = '/clear';
        pane.detail = 'right-click /clear -> hollow circle reset';
        SFX.rightClickClear();
        setCmdText('right-click -> mog clear-at sent /clear + Enter to pane ' + (idx + 1));
        renderGrid();
      });

      return btn;
    }

    function renderGrid() {
      if (setupCommand) { updateSetup(); }
      gridEl.setAttribute('data-tint', tintOn ? 'on' : 'off');
      var counts = { working: 0, done: 0, waiting: 0, idle: 0, fresh: 0 };
      gridEl.innerHTML = '';

      if (zoomedIdx !== null && panesState[zoomedIdx]) {
        gridEl.className = 'zgrid-frame cols-1';
        var zPane = panesState[zoomedIdx];
        counts[zPane.status] = 1;
        gridEl.appendChild(makePaneEl(zPane, zoomedIdx, true));
      } else {
        var rowGroups = computeRowGroups(panesState.length);
        if (rowGroups.length > 1 || rowGroups[0] > 3) {
          gridEl.className = 'zgrid-frame rows-mode';
          var cursor = 0;
          rowGroups.forEach(function (rowCols) {
            var rowEl = d.createElement('div');
            rowEl.className = 'zgrid-row cols-' + rowCols;
            for (var i = 0; i < rowCols && cursor < panesState.length; i++) {
              var pane = panesState[cursor];
              counts[pane.status] = (counts[pane.status] || 0) + 1;
              rowEl.appendChild(makePaneEl(pane, cursor, false));
              cursor += 1;
            }
            gridEl.appendChild(rowEl);
          });
        } else {
          var singleCols = Math.max(1, Math.min(3, panesState.length));
          gridEl.className = 'zgrid-frame cols-' + singleCols;
          panesState.forEach(function (pane, idx) {
            counts[pane.status] = (counts[pane.status] || 0) + 1;
            gridEl.appendChild(makePaneEl(pane, idx, false));
          });
        }
      }

      if (jumpResult) {
        var waiting = panesState.filter(function (pane) { return pane.status === 'waiting'; }).length;
        d.getElementById('challenge-title').textContent = waiting === 1 ? 'One agent needs permission.' :
          (waiting ? waiting + ' agents need permission.' : 'No agents waiting for permission.');
      }
      if (tabLabelEl) {
        tabLabelEl.textContent = 'Zellij (panemog) | Tab #1' + (zoomedIdx !== null ? ' [FULLSCREEN]' : '');
      }
      if (compactEl) {
        compactEl.textContent =
          counts.working + ' working | ' +
          counts.waiting + ' waiting | ' +
          counts.done + ' ready | ' +
          counts.idle + ' idle';
      }
    }

    var div3dRaf = null;
    function closePopup(silent) {
      clearTimers(splashTimers);
      if (div3dRaf !== null) { cancelAnimationFrame(div3dRaf); div3dRaf = null; }
      if (activePopup && !silent) { SFX.popupClose(); }
      activePopup = null;
      if (overlayEl) {
        overlayEl.hidden = true;
        overlayEl.innerHTML = '';
      }
    }

    function renderDivergePopup() {
      var nodes = [
        { id: 'root', pid: null, slot: '', title: 'Storage Arch', lane: 'main', topic: 'Local Store', status: 'split', x: 0, y: -2.4, z: 0 },
        { id: 'A', pid: 'root', slot: 'A', title: 'SQLite Cache', lane: 'main', topic: 'Local Store', status: 'split', x: -2.6, y: -1.1, z: -0.9 },
        { id: 'B', pid: 'root', slot: 'B', title: 'Redis Streams', lane: 'tangent', topic: 'Edge Sync', status: 'active', x: 2.6, y: -1.1, z: 0.9 },
        { id: 'AA', pid: 'A', slot: 'A', title: 'WAL + FTS5', lane: 'main', topic: 'Query Engine', status: 'active', x: -3.9, y: 0.3, z: -1.6 },
        { id: 'AB', pid: 'A', slot: 'B', title: 'LMDB ZeroCopy', lane: 'main', topic: 'Local Store', status: 'waiting_split', x: -1.2, y: 0.3, z: 0.3, pendingA: 'MMap Read', pendingB: 'Slab Pool' },
        { id: 'BA', pid: 'B', slot: 'A', title: 'CRDT Delta', lane: 'dead_end', topic: 'Wire Proto', status: 'pruned', x: 1.5, y: 0.3, z: 1.9 },
        { id: 'BB', pid: 'B', slot: 'B', title: 'PubSub Fanout', lane: 'tangent', topic: 'Edge Sync', status: 'active', x: 3.7, y: 0.3, z: -0.3 },
        { id: 'ABA', pid: 'AB', slot: 'A', title: 'DuckDB Parquet', lane: 'main', topic: 'Query Engine', status: 'crowned', x: -2.1, y: 1.7, z: -0.9 },
        { id: 'ABB', pid: 'AB', slot: 'B', title: 'Adaptive TTL', lane: 'tangent', topic: 'Edge Sync', status: 'active', x: 0.1, y: 1.7, z: 1.3 },
        { id: 'ABAB', pid: 'ABA', slot: 'B', title: 'Vector Hybrid', lane: 'main', topic: 'Query Engine', status: 'active', x: -3.0, y: 2.8, z: -1.7 }
      ];
      var selectedId = 'AB';
      var hoveredId = '';
      var mergeAnchor = '';
      var tangentMode = 'all';
      var cam = { yaw: 0.55, pitch: 0.30, dist: 11.4 };
      var statusNote = 'Drag to orbit, wheel to zoom, click any card to inspect.';

      overlayEl.innerHTML =
        '<div class="div3d-wrap" role="dialog" aria-label="mog diverge 3D Teletext viewer">' +
          '<div class="div3d-bar">' +
            '<span>PANEMOG // DIVERGENCE [L3: TELETEXT 3D] &middot; gated mode (max_depth=3, max_live=6)</span>' +
            '<button type="button" class="zfloat-close" id="div3d-close">Esc / close</button>' +
          '</div>' +
          '<div class="div3d-tools">' +
            '<button type="button" class="div3d-btn" id="div3d-split">[y] Fork A/B</button>' +
            '<button type="button" class="div3d-btn" id="div3d-tang">[t] Tangents: all</button>' +
            '<button type="button" class="div3d-btn" id="div3d-merge">[b] Merge Pair</button>' +
            '<button type="button" class="div3d-btn" id="div3d-reset">[r] Reset Orbit</button>' +
            '<button type="button" class="div3d-btn warn" id="div3d-stop">[K] Stop Run</button>' +
          '</div>' +
          '<canvas class="div3d-canvas" id="div3d-canvas" width="860" height="420"></canvas>' +
          '<div class="div3d-foot"><span id="div3d-status">' + escHtml(statusNote) + '</span><span>drag: orbit | wheel: zoom | click: focus</span></div>' +
        '</div>';
      overlayEl.hidden = false;

      var canvas = d.getElementById('div3d-canvas');
      var ctx = canvas.getContext('2d');
      var statusEl = d.getElementById('div3d-status');
      var tangBtn = d.getElementById('div3d-tang');
      var rects = [];

      function byId(id) {
        for (var i = 0; i < nodes.length; i++) { if (nodes[i].id === id) { return nodes[i]; } }
        return null;
      }
      function projectPt(px, py, pz) {
        var cy = Math.cos(cam.yaw), sy = Math.sin(cam.yaw);
        var cp = Math.cos(cam.pitch), sp = Math.sin(cam.pitch);
        var x1 = px * cy - pz * sy;
        var z1 = px * sy + pz * cy;
        var y2 = py * cp - z1 * sp;
        var z2 = py * sp + z1 * cp + cam.dist;
        if (z2 <= 1.2) { return null; }
        var scale = 520 / z2;
        return { sx: 315 + x1 * scale * 1.15, sy: 205 + y2 * scale * 0.92, z: z2 };
      }
      function paletteFor(n) {
        if (n.status === 'crowned') { return { hdr: '#ffec48', hfg: '#000', bd: '#ffec48', sh: '#901878' }; }
        if (n.id === hoveredId || n.id === selectedId) { return { hdr: '#00dcf8', hfg: '#000', bd: '#00ecff', sh: '#007c94' }; }
        if (n.lane === 'dead_end' || n.status === 'pruned') { return { hdr: '#c2121e', hfg: '#fff', bd: '#ec283a', sh: '#7c121a' }; }
        if (n.lane === 'tangent') {
          return tangentMode === 'dim'
            ? { hdr: '#3c1844', hfg: '#baa0cc', bd: '#643072', sh: '#26102c' }
            : { hdr: '#c418b8', hfg: '#fff', bd: '#f044e4', sh: '#7c1474' };
        }
        return { hdr: '#009ec4', hfg: '#fff', bd: '#00d4f0', sh: '#007898' };
      }
      function drawScene() {
        if (!ctx || activePopup !== 'diverge') { return; }
        ctx.fillStyle = '#000';
        ctx.fillRect(0, 0, 860, 420);

        // Floor perspective grid
        ctx.strokeStyle = '#128a2e';
        ctx.lineWidth = 1;
        var gv = [-5, -2.5, 0, 2.5, 5];
        for (var gi = 0; gi < gv.length; gi++) {
          var a1 = projectPt(gv[gi], 3.3, -5), a2 = projectPt(gv[gi], 3.3, 5);
          if (a1 && a2) { ctx.beginPath(); ctx.moveTo(a1.sx, a1.sy); ctx.lineTo(a2.sx, a2.sy); ctx.stroke(); }
          var b1 = projectPt(-5, 3.3, gv[gi]), b2 = projectPt(5, 3.3, gv[gi]);
          if (b1 && b2) { ctx.beginPath(); ctx.moveTo(b1.sx, b1.sy); ctx.lineTo(b2.sx, b2.sy); ctx.stroke(); }
        }

        // Project visible nodes & draw wireframe edges
        var projMap = {};
        var visNodes = [];
        for (var i = 0; i < nodes.length; i++) {
          var n = nodes[i];
          if (tangentMode === 'hide' && (n.lane === 'tangent' || n.lane === 'dead_end') && n.id !== selectedId && n.id !== 'root') { continue; }
          var pr = projectPt(n.x, n.y, n.z);
          if (pr) { projMap[n.id] = pr; visNodes.push(n); }
        }
        for (var j = 0; j < visNodes.length; j++) {
          var cn = visNodes[j];
          var srcs = cn.mergedFrom ? cn.mergedFrom : (cn.pid ? [cn.pid] : []);
          for (var si = 0; si < srcs.length; si++) {
            var p0 = projMap[srcs[si]], p1 = projMap[cn.id];
            if (!p0 || !p1) { continue; }
            var onCrown = (cn.id === 'ABA' || cn.id === 'AB' || cn.id === 'A');
            ctx.strokeStyle = cn.lane === 'dead_end' ? '#ff3040' : (onCrown ? '#ffe430' : (cn.lane === 'tangent' ? '#c820b8' : '#00d4f0'));
            ctx.lineWidth = onCrown ? 2.2 : 1.3;
            ctx.beginPath();
            ctx.moveTo(p0.sx, p0.sy);
            ctx.lineTo(p1.sx, p1.sy);
            ctx.stroke();
          }
        }

        // Back-to-front Teletext EGA node cards
        visNodes.sort(function (a, b) { return projMap[b.id].z - projMap[a.id].z; });
        rects = [];
        ctx.font = '12px "BigBlueTerm437", monospace';
        for (var k = 0; k < visNodes.length; k++) {
          var nd = visNodes[k];
          var pt = projMap[nd.id];
          var bw = 114, bh = 42;
          var x = Math.max(8, Math.min(620 - bw, Math.round(pt.sx - bw / 2)));
          var y = Math.max(10, Math.min(408 - bh, Math.round(pt.sy - bh / 2)));
          var pal = paletteFor(nd);
          ctx.fillStyle = pal.sh;
          ctx.fillRect(x + 4, y + 4, bw, bh);
          ctx.fillStyle = '#000';
          ctx.fillRect(x, y, bw, bh);
          ctx.fillStyle = pal.hdr;
          ctx.fillRect(x, y, bw, 16);
          ctx.strokeStyle = pal.bd;
          ctx.lineWidth = 1.5;
          ctx.strokeRect(x, y, bw, bh);
          ctx.fillStyle = pal.hfg;
          ctx.fillText('[' + nd.id + '] ' + (nd.status === 'crowned' ? '* WIN' : (nd.lane === 'dead_end' ? '! DEAD' : nd.slot || 'M')), x + 6, y + 12);
          ctx.fillStyle = '#fff';
          ctx.fillText(nd.title.slice(0, 15), x + 6, y + 32);
          rects.push({ id: nd.id, x: x, y: y, w: bw, h: bh });
        }

        // Docked Inspector panel on right
        var fn = byId(hoveredId || selectedId) || nodes[0];
        ctx.fillStyle = '#000';
        ctx.fillRect(634, 12, 214, 214);
        ctx.fillStyle = '#009ec4';
        ctx.fillRect(634, 12, 214, 20);
        ctx.strokeStyle = '#00ccec';
        ctx.strokeRect(634, 12, 214, 214);
        ctx.fillStyle = '#fff';
        ctx.fillText('INSPECTOR [' + fn.id + ']', 642, 26);
        ctx.fillStyle = '#9ce4f8';
        ctx.fillText(fn.status + ' | ' + fn.lane, 642, 48);
        ctx.fillStyle = '#fff';
        ctx.fillText(fn.title, 642, 68);
        ctx.fillStyle = '#36ec44';
        ctx.fillText('topic: ' + fn.topic, 642, 88);
        if (fn.pendingA && fn.pendingB) {
          ctx.fillStyle = '#ffe430';
          ctx.fillText('Next [y]:', 642, 118);
          ctx.fillStyle = '#d4d7dd';
          ctx.fillText('A: ' + fn.pendingA, 642, 136);
          ctx.fillText('B: ' + fn.pendingB, 642, 154);
        } else {
          ctx.fillStyle = '#9ce4f8';
          ctx.fillText('Click [y] Forge or', 642, 126);
          ctx.fillText('[b] Merge on any leaf', 642, 144);
        }
        ctx.fillStyle = '#00dcf8';
        ctx.fillText('yaw=' + Math.round((cam.yaw * 180 / Math.PI) % 360) + ' zoom=' + cam.dist.toFixed(1), 642, 208);

        if (statusEl) { statusEl.textContent = statusNote; }
      }

      var dragging = false, dragTotal = 0, lx = 0, ly = 0;
      canvas.addEventListener('pointerdown', function (e) {
        dragging = true; dragTotal = 0; lx = e.clientX; ly = e.clientY;
        canvas.setPointerCapture(e.pointerId);
      });
      canvas.addEventListener('pointermove', function (e) {
        var r = canvas.getBoundingClientRect();
        var cx = (e.clientX - r.left) * (860 / r.width);
        var cy = (e.clientY - r.top) * (420 / r.height);
        if (dragging) {
          var dx = e.clientX - lx, dy = e.clientY - ly;
          lx = e.clientX; ly = e.clientY;
          dragTotal += Math.abs(dx) + Math.abs(dy);
          cam.yaw += dx * 0.012;
          cam.pitch = Math.max(-1.2, Math.min(1.2, cam.pitch + dy * 0.01));
          drawScene();
          return;
        }
        var hit = '';
        for (var hi = rects.length - 1; hi >= 0; hi--) {
          var rc = rects[hi];
          if (cx >= rc.x && cx <= rc.x + rc.w && cy >= rc.y && cy <= rc.y + rc.h) { hit = rc.id; break; }
        }
        if (hit !== hoveredId) { hoveredId = hit; drawScene(); }
      });
      canvas.addEventListener('pointerup', function (e) {
        if (!dragging) { return; }
        dragging = false;
        if (dragTotal < 5) {
          var r = canvas.getBoundingClientRect();
          var cx = (e.clientX - r.left) * (860 / r.width);
          var cy = (e.clientY - r.top) * (420 / r.height);
          for (var hi = rects.length - 1; hi >= 0; hi--) {
            var rc = rects[hi];
            if (cx >= rc.x && cx <= rc.x + rc.w && cy >= rc.y && cy <= rc.y + rc.h) {
              selectedId = rc.id;
              SFX.tick();
              statusNote = 'Focused [' + rc.id + '] (' + (byId(rc.id) ? byId(rc.id).title : '') + ')';
              drawScene();
              break;
            }
          }
        }
      });
      canvas.addEventListener('wheel', function (e) {
        e.preventDefault();
        cam.dist = Math.max(5.5, Math.min(22, cam.dist * (e.deltaY > 0 ? 1.08 : 0.92)));
        drawScene();
      }, { passive: false });

      d.getElementById('div3d-close').addEventListener('click', function () { closePopup(); });
      d.getElementById('div3d-reset').addEventListener('click', function () {
        cam = { yaw: 0.55, pitch: 0.30, dist: 11.4 };
        SFX.tick();
        statusNote = 'Camera reset.';
        drawScene();
      });
      tangBtn.addEventListener('click', function () {
        tangentMode = tangentMode === 'all' ? 'dim' : (tangentMode === 'dim' ? 'hide' : 'all');
        tangBtn.textContent = '[t] Tangents: ' + tangentMode;
        SFX.tick();
        drawScene();
      });
      d.getElementById('div3d-split').addEventListener('click', function () {
        var par = byId(selectedId);
        if (!par || nodes.length >= 16) { SFX.tick(1.5, 0.04, 0.14); statusNote = 'Select a leaf (under cap) to fork A/B.'; drawScene(); return; }
        if (byId(par.id + 'A') || byId(par.id + 'B')) { statusNote = '[' + par.id + '] already forked.'; drawScene(); return; }
        par.status = 'split';
        nodes.push({ id: par.id + 'A', pid: par.id, slot: 'A', title: par.pendingA || 'Path A Fork', lane: 'main', topic: par.topic, status: 'active', x: par.x - 1.1, y: par.y + 1.1, z: par.z - 0.8 });
        nodes.push({ id: par.id + 'B', pid: par.id, slot: 'B', title: par.pendingB || 'Path B Fork', lane: 'tangent', topic: 'Explore', status: 'active', x: par.x + 1.1, y: par.y + 1.1, z: par.z + 0.8 });
        SFX.balanceSnap();
        statusNote = 'Forked [' + par.id + '] -> ' + par.id + 'A + ' + par.id + 'B';
        drawScene();
      });
      d.getElementById('div3d-merge').addEventListener('click', function () {
        if (!mergeAnchor) {
          mergeAnchor = selectedId;
          SFX.tick();
          statusNote = 'Merge anchor [' + mergeAnchor + '] set; select another card & press Merge.';
          drawScene();
          return;
        }
        if (mergeAnchor === selectedId) { mergeAnchor = ''; statusNote = 'Merge cancelled.'; drawScene(); return; }
        var na = byId(mergeAnchor), nb = byId(selectedId);
        var mid = 'M1';
        if (na && nb && !byId(mid)) {
          nodes.push({ id: mid, pid: na.id, mergedFrom: [na.id, nb.id], slot: 'M', title: 'Synth ' + na.id + '+' + nb.id, lane: 'main', topic: 'Synthesis', status: 'active', x: (na.x + nb.x) / 2, y: Math.max(na.y, nb.y) + 1.0, z: (na.z + nb.z) / 2 });
          selectedId = mid;
          SFX.doneChime();
          statusNote = 'Merged [' + na.id + ' + ' + nb.id + '] -> [' + mid + ']';
        }
        mergeAnchor = '';
        drawScene();
      });
      d.getElementById('div3d-stop').addEventListener('click', function () {
        SFX.rightClickClear();
        closePopup(true);
        setCmdText('mog diverge stop --all  # emergency killswitch stopped session safely');
      });

      drawScene();
    }

    function renderInboxPopup() {
      var items = [];
      panesState.forEach(function (p, i) {
        if (p.status === 'waiting' || p.status === 'done' || p.status === 'idle') {
          items.push({ pane: p, idx: i });
        }
      });
      var rowsHtml = '';
      if (!items.length) {
        rowsHtml = '<div class="zfloat-row"><span class="zfloat-row-main">All clear: zero panes cooked or waiting.</span></div>';
      } else {
        items.forEach(function (it) {
          var badge = it.pane.status === 'waiting' ? 'WAIT !' : (it.pane.status === 'done' ? 'READY' : 'IDLE');
          rowsHtml +=
            '<div class="zfloat-row" data-inbox-idx="' + it.idx + '">' +
              '<div class="zfloat-row-main">' +
                '<strong>[' + badge + '] #' + (it.idx + 1) + ' ' + escHtml(it.pane.title) + '</strong>' +
                '<div class="zfloat-row-sub">' + escHtml(it.pane.agent) + ' &middot; ' + escHtml(it.pane.prompt) + '</div>' +
              '</div>' +
              '<div class="zfloat-row-btns">' +
                '<button type="button" class="sim-btn" data-inbox-act="y" data-idx="' + it.idx + '">[y]</button>' +
                '<button type="button" class="sim-btn" data-inbox-act="n" data-idx="' + it.idx + '">[n]</button>' +
                '<button type="button" class="sim-btn" data-inbox-act="c" data-idx="' + it.idx + '">[/clear]</button>' +
                '<button type="button" class="sim-btn" data-inbox-act="zoom" data-idx="' + it.idx + '">focus+zoom</button>' +
              '</div>' +
            '</div>';
        });
      }
      overlayEl.innerHTML =
        '<div class="zfloat" role="dialog" aria-label="mog inbox floating popup">' +
          '<div class="zfloat-bar"><span>mog inbox | Alt+Shift+i</span><button type="button" class="zfloat-close" id="zfloat-x">Esc / close</button></div>' +
          '<div class="zfloat-body">' + rowsHtml + '</div>' +
          '<div class="zfloat-foot">Slap y, n, or /clear right from the popup instead of hunting tabs like an unc</div>' +
        '</div>';
      overlayEl.hidden = false;
      d.getElementById('zfloat-x').addEventListener('click', function () { closePopup(); });
      Array.prototype.forEach.call(overlayEl.querySelectorAll('[data-inbox-act]'), function (b) {
        b.addEventListener('click', function () {
          var idx = parseInt(b.getAttribute('data-idx'), 10);
          var act = b.getAttribute('data-inbox-act');
          var p = panesState[idx];
          if (!p) { return; }
          if (act === 'y' || act === 'n') {
            p.status = 'working';
            p.prompt = '> sent "' + act + '" from mog inbox';
            p.detail = 'resumed turn inline';
            SFX.tick();
            renderGrid();
            renderInboxPopup();
          } else if (act === 'c') {
            p.status = 'fresh';
            p.title = 'new session';
            p.age = '-';
            p.prompt = '/clear';
            p.detail = 'cleared from mog inbox';
            SFX.rightClickClear();
            renderGrid();
            renderInboxPopup();
          } else if (act === 'zoom') {
            focusedIdx = idx;
            zoomedIdx = idx;
            if (p.status === 'done') { p.status = 'idle'; }
            SFX.balanceSnap();
            closePopup(true);
            setCmdText('mog inbox -> focus + fullscreen zoom on pane ' + (idx + 1));
            renderGrid();
          }
        });
      });
    }

    function renderTopPopup() {
      var rowsHtml = '';
      panesState.forEach(function (p, i) {
        var mark = i === focusedIdx ? '* ' : '  ';
        rowsHtml +=
          '<div class="zfloat-row">' +
            '<div class="zfloat-row-main">' +
              '<strong>' + mark + (i + 1) + '. [' + escHtml(p.status.toUpperCase()) + '] ' + escHtml(p.title) + '</strong>' +
              '<div class="zfloat-row-sub">' + escHtml(p.agent) + (p.branch ? ' &middot; [' + escHtml(p.branch) + ']' : '') + ' &middot; age ' + escHtml(p.age || '-') + '</div>' +
            '</div>' +
            '<div class="zfloat-row-btns">' +
              '<button type="button" class="sim-btn" data-top-act="focus" data-idx="' + i + '">focus</button>' +
              '<button type="button" class="sim-btn" data-top-act="zoom" data-idx="' + i + '">[z] zoom</button>' +
              '<button type="button" class="sim-btn" data-top-act="clear" data-idx="' + i + '">[c] /clear</button>' +
              '<button type="button" class="sim-btn" data-top-act="close" data-idx="' + i + '">[x] close</button>' +
            '</div>' +
          '</div>';
      });
      overlayEl.innerHTML =
        '<div class="zfloat" role="dialog" aria-label="mog top dashboard popup">' +
          '<div class="zfloat-bar"><span>mog top | Alt+Shift+t</span><button type="button" class="zfloat-close" id="zfloat-x">Esc / close</button></div>' +
          '<div class="zfloat-body">' + rowsHtml + '</div>' +
          '<div class="zfloat-foot">[Enter] focus  [z] zoom  [p] peek  [c] clear  [x] close  [i] inbox  [b] bal  [q] quit</div>' +
        '</div>';
      overlayEl.hidden = false;
      d.getElementById('zfloat-x').addEventListener('click', function () { closePopup(); });
      Array.prototype.forEach.call(overlayEl.querySelectorAll('[data-top-act]'), function (b) {
        b.addEventListener('click', function () {
          var idx = parseInt(b.getAttribute('data-idx'), 10);
          var act = b.getAttribute('data-top-act');
          var p = panesState[idx];
          if (!p) { return; }
          if (act === 'focus') {
            focusedIdx = idx;
            if (p.status === 'done') { p.status = 'idle'; SFX.clickClear(); } else { SFX.tick(); }
            closePopup(true);
            renderGrid();
          } else if (act === 'zoom') {
            focusedIdx = idx;
            zoomedIdx = idx;
            if (p.status === 'done') { p.status = 'idle'; }
            SFX.balanceSnap();
            closePopup(true);
            renderGrid();
          } else if (act === 'clear') {
            p.status = 'fresh';
            p.title = 'new session';
            p.prompt = '/clear';
            SFX.rightClickClear();
            renderGrid();
            renderTopPopup();
          } else if (act === 'close' && panesState.length > 1) {
            panesState.splice(idx, 1);
            focusedIdx = Math.min(focusedIdx, panesState.length - 1);
            SFX.balanceSnap();
            renderGrid();
            renderTopPopup();
          }
        });
      });
    }

    function renderFocusPopup() {
      var q = focusQuery.trim().toLowerCase();
      var matches = [];
      panesState.forEach(function (p, i) {
        var hay = (p.agent + ' ' + p.title + ' ' + p.branch + ' ' + p.status).toLowerCase();
        if (!q || hay.indexOf(q) !== -1) { matches.push({ pane: p, idx: i }); }
      });
      var rowsHtml = matches.map(function (m) {
        return '<div class="zfloat-row">' +
          '<div class="zfloat-row-main"><strong>#' + (m.idx + 1) + ' ' + escHtml(m.pane.title) + '</strong>' +
          '<div class="zfloat-row-sub">' + escHtml(m.pane.agent) + ' &middot; ' + escHtml(m.pane.status) + '</div></div>' +
          '<div class="zfloat-row-btns">' +
            '<button type="button" class="sim-btn" data-foc-idx="' + m.idx + '" data-foc-zoom="0">jump</button>' +
            '<button type="button" class="sim-btn" data-foc-idx="' + m.idx + '" data-foc-zoom="1">jump + zoom</button>' +
          '</div>' +
        '</div>';
      }).join('') || '<div class="zfloat-row"><span class="zfloat-row-main">No matching panes.</span></div>';

      overlayEl.innerHTML =
        '<div class="zfloat" role="dialog" aria-label="mog focus fuzzy popup">' +
          '<div class="zfloat-bar"><span>mog focus / mog zoom | Alt+Shift+f</span><button type="button" class="zfloat-close" id="zfloat-x">Esc / close</button></div>' +
          '<div class="zfloat-body">' +
            '<input type="search" class="zfloat-input" id="zfocus-q" placeholder="fuzzy filter by title, agent, branch..." value="' + escHtml(focusQuery) + '">' +
            rowsHtml +
          '</div>' +
        '</div>';
      overlayEl.hidden = false;
      d.getElementById('zfloat-x').addEventListener('click', function () { closePopup(); });
      var inp = d.getElementById('zfocus-q');
      if (inp) {
        inp.focus();
        inp.setSelectionRange(inp.value.length, inp.value.length);
        inp.addEventListener('input', function () {
          focusQuery = inp.value;
          SFX.tick(3.2, 0.018, 0.09);
          renderFocusPopup();
        });
      }
      Array.prototype.forEach.call(overlayEl.querySelectorAll('[data-foc-idx]'), function (b) {
        b.addEventListener('click', function () {
          var idx = parseInt(b.getAttribute('data-foc-idx'), 10);
          var z = b.getAttribute('data-foc-zoom') === '1';
          focusedIdx = idx;
          zoomedIdx = z ? idx : null;
          if (panesState[idx] && panesState[idx].status === 'done') { panesState[idx].status = 'idle'; }
          SFX.balanceSnap();
          closePopup(true);
          setCmdText(z ? ('mog zoom "' + panesState[idx].title + '"') : ('mog focus "' + panesState[idx].title + '"'));
          renderGrid();
        });
      });
    }

    function openPopup(kind) {
      if (activePopup === kind) { closePopup(); return; }
      closePopup(true);
      activePopup = kind;
      SFX.popupOpen();
      if (kind === 'inbox') { setCmdText('mog inbox  # floating triage popup (Alt+Shift+i)'); renderInboxPopup(); }
      else if (kind === 'top') { setCmdText('mog top  # live floating mission control (Alt+Shift+t)'); renderTopPopup(); }
      else if (kind === 'focus') { focusQuery = ''; setCmdText('mog focus  # fuzzy pane jump + zoom (Alt+Shift+f)'); renderFocusPopup(); }
      else if (kind === 'diverge') { setCmdText('mog diverge 3d --demo  # Teletext BBS 3D branch explorer'); renderDivergePopup(); }
    }

    var poniesPromise = null;
    function loadPonies() {
      if (window.PANEMOG_PONIES) { return Promise.resolve(window.PANEMOG_PONIES); }
      if (!poniesPromise) {
        poniesPromise = new Promise(function (resolve, reject) {
          var s = d.createElement('script');
          s.src = '/ponies.js';
          s.onload = function () { resolve(window.PANEMOG_PONIES); };
          s.onerror = reject;
          d.head.appendChild(s);
        });
      }
      return poniesPromise;
    }

    function playSplashIntro() {
      clearTimers(splashTimers);
      closePopup(true);
      activePopup = 'splash';
      setCmdText('mog splash  # welcome to panemog. i love you.');
      SFX.splashIntro();

      overlayEl.innerHTML =
        '<div class="zsplash" id="zsplash-box" title="Click or press Esc to skip">' +
          '<pre class="zpony" id="zsplash-pre" aria-label="A pony says: welcome to panemog. i love you."></pre>' +
          '<div class="zpony-hint">click or press Esc to stop larping and panemaxx</div>' +
        '</div>';
      overlayEl.hidden = false;
      d.getElementById('zsplash-box').addEventListener('click', function () { closePopup(); renderGrid(); });

      loadPonies().then(function (data) {
        var preEl = d.getElementById('zsplash-pre');
        if (!preEl || activePopup !== 'splash' || !data) { return; }
        if (!d.getElementById('zpony-css')) {
          var st = d.createElement('style');
          st.id = 'zpony-css';
          st.textContent = data.css;
          d.head.appendChild(st);
        }
        var pony = data.ponies[Math.floor(Math.random() * data.ponies.length)];
        var rows = pony.rows;
        var reduce = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
        var steps = reduce ? 1 : 14;
        for (var s = 1; s <= steps; s++) {
          (function (step) {
            splashTimers.push(setTimeout(function () {
              if (activePopup !== 'splash') { return; }
              var n = Math.max(1, Math.round(rows.length * step / steps));
              preEl.innerHTML = rows.slice(0, n).join('\n');
            }, step * 45));
          })(s);
        }
      }).catch(function () {
        var preEl = d.getElementById('zsplash-pre');
        if (preEl) { preEl.textContent = 'welcome to panemog. i love you.'; }
      });

      splashTimers.push(setTimeout(function () {
        if (activePopup === 'splash') { closePopup(true); renderGrid(); setCmdText('mog  # grid ready'); }
      }, 3400));
    }

    function tickFlash() {
      flashOn = !flashOn;
      Array.prototype.forEach.call(gridEl.querySelectorAll('.zpane[data-status="waiting"], .zpane[data-status="done"]'), function (el) {
        var idx = parseInt(el.getAttribute('data-pane-idx'), 10);
        var pane = panesState[idx];
        if (!pane) { return; }
        el.classList.toggle('flashing', flashOn);
        var head = el.querySelector('.zpane-head');
        if (head) { head.innerHTML = formatTitle(pane, flashOn); }
      });
    }
    if (window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
      flashOn = true;
    } else {
      setInterval(tickFlash, 700);
    }

    Array.prototype.forEach.call(d.querySelectorAll('[data-sim-layout]'), function (btn) {
      btn.addEventListener('click', function () {
        SFX.balanceSnap();
        resetLayout(btn.getAttribute('data-sim-layout'));
      });
    });

    Array.prototype.forEach.call(d.querySelectorAll('[data-sim-badge]'), function (btn) {
      btn.addEventListener('click', function () {
        SFX.tick();
        badgeStyle = btn.getAttribute('data-sim-badge');
        Array.prototype.forEach.call(d.querySelectorAll('[data-sim-badge]'), function (b) {
          b.setAttribute('aria-pressed', b === btn ? 'true' : 'false');
        });
        renderGrid();
      });
    });

    var tintBtn = d.getElementById('sim-tint-btn');
    if (tintBtn) {
      tintBtn.addEventListener('click', function () {
        SFX.tick();
        tintOn = !tintOn;
        tintBtn.setAttribute('aria-pressed', tintOn ? 'true' : 'false');
        tintBtn.textContent = 'tint: ' + (tintOn ? 'on' : 'off');
        renderGrid();
      });
    }

    var hoverBtn = d.getElementById('sim-hover-btn');
    if (hoverBtn) {
      hoverBtn.addEventListener('click', function () {
        SFX.tick();
        hoverFocusOn = !hoverFocusOn;
        hoverBtn.setAttribute('aria-pressed', hoverFocusOn ? 'true' : 'false');
        hoverBtn.textContent = 'hover focus: ' + (hoverFocusOn ? 'on' : 'off');
      });
    }

    var sfxBtn = d.getElementById('sim-sfx-btn');
    if (sfxBtn) {
      sfxBtn.addEventListener('click', function () {
        var next = !SFX.isEnabled();
        SFX.setEnabled(next);
        sfxBtn.setAttribute('aria-pressed', next ? 'true' : 'false');
        sfxBtn.textContent = 'atari sfx: ' + (next ? 'on' : 'off');
        if (next) { SFX.popupOpen(); }
      });
    }

    Array.prototype.forEach.call(d.querySelectorAll('[data-popup]'), function (b) {
      b.addEventListener('click', function () { openPopup(b.getAttribute('data-popup')); });
    });

    var splashBtn = d.getElementById('sim-splash-btn');
    if (splashBtn) { splashBtn.addEventListener('click', playSplashIntro); }

    var nextBtn = d.getElementById('sim-next-btn');
    if (nextBtn) {
      nextBtn.addEventListener('click', function () {
        closePopup(true);
        var order = ['waiting', 'done', 'idle'];
        var picked = -1;
        for (var o = 0; o < order.length && picked === -1; o++) {
          for (var offset = 1; offset <= panesState.length; offset++) {
            var idx = (focusedIdx + offset) % panesState.length;
            if (panesState[idx].status === order[o]) { picked = idx; break; }
          }
        }
        if (picked !== -1) {
          focusedIdx = picked;
          zoomedIdx = null;
          if (jumpResult) {
            jumpResult.textContent = 'Pane ' + (picked + 1) + ' (' + panesState[picked].agent + ') ' +
              (panesState[picked].status === 'waiting' ? 'needs permission. Click the pane to approve the simulated request.' : 'is ' + panesState[picked].status + '.');
          }
          if (panesState[picked].status === 'done') { panesState[picked].status = 'idle'; SFX.clickClear(); }
          else { SFX.waitingAlert(); }
          setCmdText('mog next -> jumped to pane ' + (picked + 1) + ' (' + panesState[picked].title + ')');
          renderGrid();
          if (jumpResult) { gridEl.querySelector('.is-focused').focus(); }
        } else if (jumpResult) { jumpResult.textContent = 'No agent needs you. Reset to try again.'; }
      });
    }

    var wisprBtn = d.getElementById('sim-wispr-btn');
    if (wisprBtn) {
      wisprBtn.addEventListener('click', function () {
        clearTimers(wisprTimers);
        closePopup(true);
        var sample = WISPR_SAMPLES[wisprCursor % WISPR_SAMPLES.length];
        var targetIdx = focusedIdx < panesState.length ? focusedIdx : 0;
        var target = panesState[targetIdx];
        wisprCursor += 1;
        focusedIdx = targetIdx;
        target.status = 'working';
        target.age = '0s';
        target.prompt = '[Wispr Flow pasted + auto-Enter] ' + sample.prompt;
        target.detail = 'summarizing prompt in background...';
        SFX.wisprDictate();
        setCmdText('mog mouse -> Wispr Flow auto-Enter into hovered pane ' + (targetIdx + 1));
        renderGrid();
        wisprTimers.push(setTimeout(function () {
          target.title = sample.title;
          target.detail = 'worker updated title (~420ms)';
          renderGrid();
        }, 480));
        wisprTimers.push(setTimeout(function () {
          // Focus moved elsewhere -> pane finishes unfocused & lights cool white!
          var other = (targetIdx + 1) % panesState.length;
          focusedIdx = other;
          target.status = 'done';
          target.age = '1s';
          target.detail = 'finished while unfocused -> cool white until clicked';
          SFX.doneChime();
          setCmdText('pane ' + (targetIdx + 1) + ' finished -> cool white READY (click to clear)');
          renderGrid();
        }, 1250));
      });
    }

    var addBtn = d.getElementById('sim-add-btn');
    if (addBtn) {
      addBtn.addEventListener('click', function () {
        closePopup(true);
        if (panesState.length >= 12) { SFX.tick(1.5, 0.04, 0.14); setCmdText('max 12 panes in web preview'); return; }
        nextPaneId += 1;
        var n = nextPaneId;
        panesState.push({
          id: n,
          agent: panesState.length % 3 === 0 ? 'codex' : (panesState.length % 2 === 0 ? 'agy' : 'claude'),
          status: 'fresh',
          title: 'new session',
          branch: 'wt-' + n + '*',
          age: '-',
          prompt: 'git worktree .panemog-wt/' + n,
          detail: 'mog wt feat-' + n + ' -> auto-balanced'
        });
        SFX.balanceSnap();
        setCmdText('mog wt feat-' + n + '  # added worktree pane + balanced to ' + computeRowGroups(panesState.length).join('+'));
        renderGrid();
      });
    }

    var closeBtn = d.getElementById('sim-close-btn');
    if (closeBtn) {
      closeBtn.addEventListener('click', function () {
        closePopup(true);
        if (panesState.length <= 2) { SFX.tick(1.5, 0.04, 0.14); return; }
        var idx = panesState.findIndex(function (p) { return p.status === 'fresh' || p.status === 'idle'; });
        if (idx === -1) { idx = panesState.length - 1; }
        panesState.splice(idx, 1);
        focusedIdx = Math.min(focusedIdx, panesState.length - 1);
        zoomedIdx = null;
        SFX.balanceSnap();
        setCmdText('mog close --fresh  # closed pane & rebalanced -> ' + computeRowGroups(panesState.length).join('+'));
        renderGrid();
      });
    }

    var balBtn = d.getElementById('sim-balance-btn');
    if (balBtn) {
      balBtn.addEventListener('click', function () {
        closePopup(true);
        zoomedIdx = null;
        SFX.balanceSnap();
        setCmdText('mog balance -> ' + panesState.length + ' panes snapped to ' + computeRowGroups(panesState.length).join(' + '));
        renderGrid();
      });
    }

    d.addEventListener('keydown', function (e) {
      var tag = (e.target && e.target.tagName) ? e.target.tagName.toLowerCase() : '';
      if (tag === 'input' || tag === 'textarea') {
        if (e.key === 'Escape') { closePopup(); }
        return;
      }
      if (e.metaKey || e.ctrlKey || e.altKey) { return; }
      var simBox = d.querySelector('.sim');
      if (simBox && simBox.getAttribute('data-mode') === 'story') { return; }
      if (e.key === 'Escape') {
        if (activePopup) { closePopup(); }
        else if (zoomedIdx !== null) { zoomedIdx = null; SFX.popupClose(); renderGrid(); }
        return;
      }
      if (e.key === 't') { openPopup('top'); }
      else if (e.key === 'i') { openPopup('inbox'); }
      else if (e.key === 'f') { openPopup('focus'); }
      else if (e.key === 'd') { openPopup('diverge'); }
      else if (e.key.toLowerCase() === 'n' && nextBtn) { nextBtn.click(); }
      else if (e.key === 's') { playSplashIntro(); }
    });

    /* ---------- guided walkthrough (default view) ---------- */
    var simEl = d.querySelector('.sim');
    var storyTextEl = d.getElementById('story-text');
    var storyStepEl = d.getElementById('story-step');
    var storyPlayBtn = d.getElementById('story-play');
    var storyPrevBtn = d.getElementById('story-prev');
    var storyNextBtn = d.getElementById('story-next');
    var storyFreeBtn = d.getElementById('story-free');
    var storyBackBtn = d.getElementById('story-back');
    var reduceMotion = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;

    var STORY_PANES = [
      { id: 0, agent: 'claude', status: 'working', title: 'stripe webhook fix', branch: '', age: '42s', prompt: '> retry on duplicate events', detail: 'editing webhooks.py' },
      { id: 1, agent: 'claude', status: 'working', title: 'oauth token cache', branch: '', age: '1m', prompt: '> running the test suite', detail: '9 of 14 tests passed' },
      { id: 2, agent: 'codex', status: 'working', title: 'slow query audit', branch: '', age: '3m', prompt: '> EXPLAIN ANALYZE orders', detail: 'reading query plans' },
      { id: 3, agent: 'codex', status: 'working', title: 'signup form copy', branch: '', age: '2m', prompt: '> rewriting error messages', detail: 'editing SignupForm.tsx' },
      { id: 4, agent: 'claude', status: 'working', title: 'flaky ci test', branch: '', age: '18s', prompt: '> reading ci logs', detail: 'test_payments times out' },
      { id: 5, agent: 'agy', status: 'working', title: 'docs for v2 api', branch: '', age: '4m', prompt: '> writing endpoint docs', detail: 'docs/api/v2.md' }
    ];
    function setPane(i, fields) { panesState[i] = Object.assign({}, panesState[i], fields); }
    var STORY = [
      { text: 'Six coding agents, one real terminal. Zero NPC tabs all named "claude".', cmd: 'mog',
        apply: function () { panesState = STORY_PANES.map(function (p) { return Object.assign({}, p); }); focusedIdx = 3; } },
      { text: 'An agent finishes and blasts whitepilled READY mode so you catch it out of the corner of your eye.', cmd: 'mog',
        apply: function () { setPane(1, { status: 'done', prompt: '> all 14 tests passed', detail: 'finished in 3m' }); } },
      { text: 'Another pane is cooked on a y/n prompt. It screams WAIT until you stop stalling and answer.', cmd: 'mog',
        apply: function () { setPane(4, { status: 'waiting', prompt: '? run pytest -q  [y/n]', detail: 'waiting for you' }); } },
      { text: 'Hit mog next to yank focus straight to the waiting pane. High-IQ routing, zero Alt-Tabbing.', cmd: 'mog next',
        apply: function () { focusedIdx = 4; } },
      { text: 'Approve it and it gets back to shipping while you hold frame on the entire 6-up grid.', cmd: 'y',
        apply: function () { setPane(4, { status: 'working', prompt: '> running pytest -q', detail: 'fix confirmed, 31 passed' }); } }
    ];
    var storyIdx = 0;
    var storyTimer = null;
    var storyPlaying = false;
    var STORY_MS = 4200;

    function showStory(i) {
      storyIdx = i;
      if (storyTextEl) { storyTextEl.textContent = STORY[i].text; }
      if (storyStepEl) { storyStepEl.textContent = (i + 1) + ' of ' + STORY.length; }
      setCmdText(STORY[i].cmd);
      renderGrid();
    }
    function goStory(i) {
      // replay from the start so every step shows the right state
      var target = (i + STORY.length) % STORY.length;
      for (var k = 0; k <= target; k++) { STORY[k].apply(); }
      showStory(target);
    }
    function schedule() {
      clearTimeout(storyTimer);
      if (storyPlaying) { storyTimer = setTimeout(function () { goStory(storyIdx + 1); schedule(); }, STORY_MS); }
    }
    function setPlaying(on) {
      storyPlaying = on;
      if (storyPlayBtn) { storyPlayBtn.textContent = on ? 'pause' : 'play'; storyPlayBtn.setAttribute('aria-pressed', on ? 'true' : 'false'); }
      schedule();
    }
    function enterStory() {
      if (simEl) { simEl.setAttribute('data-mode', 'story'); }
      badgeStyle = 'name';
      closePopup(true);
      zoomedIdx = null;
      currentLayout = '3x2';
      goStory(0);
      setPlaying(!reduceMotion);
    }
    function enterFree() {
      setPlaying(false);
      if (simEl) { simEl.setAttribute('data-mode', 'free'); }
      badgeStyle = 'emoji';
      Array.prototype.forEach.call(d.querySelectorAll('[data-sim-badge]'), function (b) {
        b.setAttribute('aria-pressed', b.getAttribute('data-sim-badge') === 'emoji' ? 'true' : 'false');
      });
      panesState = PRESETS['3x2'].panes.map(function (p) { return Object.assign({}, p); });
      focusedIdx = 0;
      setCmdText(PRESETS['3x2'].cmd);
      renderGrid();
    }
    if (storyPlayBtn) { storyPlayBtn.addEventListener('click', function () { setPlaying(!storyPlaying); }); }
    if (storyPrevBtn) { storyPrevBtn.addEventListener('click', function () { setPlaying(false); goStory(storyIdx - 1); }); }
    if (storyNextBtn) { storyNextBtn.addEventListener('click', function () { setPlaying(false); goStory(storyIdx + 1); }); }
    if (storyFreeBtn) { storyFreeBtn.addEventListener('click', enterFree); }
    if (storyBackBtn) { storyBackBtn.addEventListener('click', enterStory); }
    // touching the grid during the walkthrough pauses it instead of fighting the user
    gridEl.addEventListener('pointerdown', function () {
      if (simEl && simEl.getAttribute('data-mode') === 'story') { setPlaying(false); }
    }, true);
    if ('IntersectionObserver' in window && simEl) {
      var wasPlaying = false;
      new IntersectionObserver(function (entries) {
        if (!simEl || simEl.getAttribute('data-mode') !== 'story') { return; }
        if (!entries[0].isIntersecting && storyPlaying) { wasPlaying = true; setPlaying(false); }
        else if (entries[0].isIntersecting && wasPlaying) { wasPlaying = false; setPlaying(true); }
      }).observe(simEl);
    }

    if (setupCommand) { loadGridLink(); }
    else if (simEl && simEl.getAttribute('data-start') === 'free') { enterFree(); } else { enterStory(); }
  }

  /* ---------- mobile menu ---------- */
  var menu = d.querySelector('details.menu');
  if (menu) {
    d.addEventListener('keydown', function (e) {
      if (e.key === 'Escape' && menu.open) { menu.open = false; menu.querySelector('summary').focus(); }
    });
    d.addEventListener('click', function (e) {
      if (menu.open && !menu.contains(e.target)) { menu.open = false; }
    });
  }

  /* ---------- hero install copy ---------- */
  Array.prototype.forEach.call(d.querySelectorAll('[data-copy]'), function (btn) {
    btn.addEventListener('click', function () {
      var src = d.getElementById(btn.getAttribute('data-copy'));
      if (!src || !navigator.clipboard) { return; }
      navigator.clipboard.writeText(src.textContent).then(function () {
        btn.textContent = 'copied';
        btn.classList.add('done');
        setTimeout(function () { btn.textContent = 'copy'; btn.classList.remove('done'); }, 1400);
      });
    });
  });

  /* ---------- statusline scroll ruler ---------- */
  var ruler = d.getElementById('ruler');
  if (ruler) {
    var ticking = false;
    var update = function () {
      ticking = false;
      var el = d.documentElement;
      var max = el.scrollHeight - window.innerHeight;
      var y = window.pageYOffset || el.scrollTop;
      var label;
      if (max <= 4) { label = 'All'; }
      else if (y <= 2) { label = 'Top'; }
      else if (y >= max - 2) { label = 'Bot'; }
      else { label = Math.round(y / max * 100) + '%'; }
      ruler.textContent = label;
    };
    window.addEventListener('scroll', function () {
      if (!ticking) { ticking = true; window.requestAnimationFrame(update); }
    }, { passive: true });
    window.addEventListener('resize', update);
    update();
  }

  // Phone: start the sideways-scrolling capture centered on the lit panes.
  var shotFrame = d.querySelector('.shot-frame, .fig-frame');
  if (shotFrame && shotFrame.scrollWidth > shotFrame.clientWidth) {
    shotFrame.scrollLeft = (shotFrame.scrollWidth - shotFrame.clientWidth) / 2;
  }
})();
