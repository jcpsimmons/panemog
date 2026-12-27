/* panemog home page: the playable grid and the two drawn loops. */
(function () {
  'use strict';
  var d = document;
  var still = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  function $(id) { return d.getElementById(id); }
  function esc(s) { return s.replace(/&/g, '&amp;').replace(/</g, '&lt;'); }
  function track(name) { if (window.va) { window.va('event', { name: name }); } }
  function whileVisible(el, step) {
    // Runs step() while el is on screen. step returns the wait in ms before the next call.
    var seen = false, timer = 0;
    function run() { timer = 0; if (seen && !d.hidden) { timer = setTimeout(run, step()); } }
    function wake() { if (seen && !timer && !d.hidden) { run(); } }
    new IntersectionObserver(function (e) { seen = e[e.length - 1].isIntersecting; wake(); }).observe(el);
    d.addEventListener('visibilitychange', wake);
  }

  /* ---------- the game ---------- */
  var COLORS = { claude: '#ff9f1a', codex: '#3fd45f', agy: '#3f8cff' };
  var JOBS = [
    { agent: 'claude', title: 'stripe webhook fix', ask: 'why the double charges', cmd: 'pytest -q tests/webhooks',
      log: ['Read webhooks.py', 'Retries re-run the charge', 'Edit webhooks.py +14 -3', 'Adding a duplicate test', 'Run pytest, 12 passed', 'Read billing/refunds.py'] },
    { agent: 'claude', title: 'oauth token cache', ask: 'cache the oauth tokens', cmd: 'redis-cli flushdb',
      log: ['Read auth/oauth.py', 'Edit auth/cache.py +38 -6', 'Run pytest, 14 passed', 'Read auth/session.py', 'Checking token expiry', 'Edit auth/oauth.py +4 -1'] },
    { agent: 'codex', title: 'slow query audit', ask: 'why is /orders slow', cmd: 'psql -f 0042_index.sql',
      log: ['EXPLAIN ANALYZE orders', 'Seq scan, 2.4M rows', 'Writing 0042_index.sql', 'Testing on a copy', 'Down to 9 ms', 'Checking the other joins'] },
    { agent: 'codex', title: 'signup form copy', ask: 'errors in plain english', cmd: 'npm test -- -u',
      log: ['Read SignupForm.tsx', '11 messages to rewrite', 'Edit errors.ts +22 -22', 'Updating snapshots', 'Read i18n/en.json', 'Edit i18n/en.json +11 -11'] },
    { agent: 'claude', title: 'flaky ci test', ask: 'fix the CI timeout', cmd: 'gh run rerun --failed',
      log: ['Read ci.yml', 'It waits on a live call', 'Swapped in the mock', 'Run pytest, 31 passed', 'Read conftest.py', 'Looping it 50 times'] },
    { agent: 'agy', title: 'docs for v2 api', ask: 'document the v2 api', cmd: 'rm -rf docs/v1',
      log: ['Reading routes/v2', 'Writing docs/v2.md', 'GET /v2/orders', 'POST /v2/orders', 'Adding examples', 'Checking the links'] }
  ];
  var game = $('game'), panesEl = $('game-panes'), tabsEl = $('game-tabs'), say = $('game-say');
  var score = $('game-score'), bars = $('game-bars'), actions = $('game-actions'), nextBtn = $('game-next');
  var mode = 'grid', blocked = 4, left = 3, since = 0, times = [], openTab = 0, gridTime = 0, over = false, waitTimer = 0;
  var small = window.matchMedia('(max-width: 560px)');
  var lines = JOBS.map(function (j, i) { return { at: 2 + (i % 3), got: j.log.slice(0, 2 + (i % 3)) }; });

  function body(i) {
    var job = JOBS[i], stuck = i === blocked;
    var keep = mode === 'tabs' ? 14 : small.matches ? (stuck ? 1 : 4) : (stuck ? 3 : 7);
    var out = '<b>> ' + esc(job.ask) + '</b>\n' + lines[i].got.slice(-keep).map(function (l) { return '<u>•</u> ' + esc(l); }).join('\n');
    if (stuck) { out += '\n<em>Allow this command?</em>\n  <b>' + esc(job.cmd) + '</b>\n  1. Yes\n  2. No'; }
    return out;
  }
  function paint(i) {
    var el = panesEl.children[mode === 'tabs' ? 0 : i];
    if (!el || (mode === 'tabs' && i !== openTab)) { return; }
    var stuck = i === blocked;
    el.classList.toggle('wait', stuck && mode === 'grid');
    el.querySelector('.bd').innerHTML = body(i);
    if (mode === 'grid') {
      el.querySelector('.hd').innerHTML = '<i style="background:' + COLORS[JOBS[i].agent] + '"></i>' + (stuck ? '! ' : '● ') + JOBS[i].title;
      el.setAttribute('aria-label', JOBS[i].title + (stuck ? ', waiting for you' : ', working'));
    }
  }
  function build() {
    game.dataset.mode = mode;
    panesEl.innerHTML = '';
    (mode === 'grid' ? JOBS : [0]).forEach(function (_, i) {
      var b = d.createElement('button');
      b.type = 'button';
      b.className = 'pane';
      b.innerHTML = mode === 'grid' ? '<span class="hd"></span><span class="bd"></span>' : '<span class="bd" style="height:100%"></span>';
      b.addEventListener('click', function () { hit(mode === 'grid' ? i : openTab, b); });
      panesEl.appendChild(b);
    });
    tabsEl.hidden = mode === 'grid';
    tabsEl.innerHTML = '';
    if (mode === 'tabs') {
      JOBS.forEach(function (_, i) {
        var t = d.createElement('button');
        t.type = 'button';
        t.textContent = 'claude';
        t.setAttribute('aria-label', 'Tab ' + (i + 1) + ', claude');
        t.addEventListener('click', function () { show(i); });
        tabsEl.appendChild(t);
      });
      show(0);
    } else { JOBS.forEach(function (_, i) { paint(i); }); }
  }
  function show(i) {
    openTab = i;
    Array.prototype.forEach.call(tabsEl.children, function (t, k) { t.setAttribute('aria-pressed', String(k === i)); });
    paint(i);
  }
  function block(i) { blocked = i; since = performance.now(); if (mode === 'grid') { paint(i); } else { paint(openTab); } }
  function other(not) { var i; do { i = Math.floor(Math.random() * 6); } while (i === not); return i; }
  function hit(i, el) {
    if (over || blocked < 0) { return; }
    if (i !== blocked) {
      el.classList.add('miss');
      setTimeout(function () { el.classList.remove('miss'); }, 200);
      return;
    }
    var took = (performance.now() - since) / 1000;
    lines[i].got.push('Run ' + JOBS[i].cmd);
    blocked = -1;
    paint(i);
    if (mode === 'tabs') { finish(took); return; }
    if (left < 3) { times.push(took); } else { track('game_start'); }  // the first click starts the clock
    left -= 1;
    if (!left) { finish(times.reduce(function (a, b) { return a + b; }, 0) / times.length); return; }
    nextBtn.hidden = false;
    say.textContent = left + ' more. Go.';
    waitTimer = setTimeout(function () { block(other(i)); }, 500 + Math.random() * 700);
  }
  function bar(label, secs, max, cls) {
    return '<div class="bar ' + cls + '">' + label + '<span><i style="width:' + Math.max(2, Math.round(secs / max * 78)) + '%"></i>' + secs.toFixed(1) + 's</span></div>';
  }
  function action(label, cls, fn) {
    var b = d.createElement('button');
    b.type = 'button';
    b.className = 'btn ' + cls;
    b.textContent = label;
    b.addEventListener('click', fn);
    actions.appendChild(b);
    return b;
  }
  function finish(secs) {
    over = true;
    nextBtn.hidden = true;
    actions.innerHTML = '';
    score.hidden = false;
    panesEl.hidden = tabsEl.hidden = true;
    var go;
    if (mode === 'grid') {
      gridTime = secs;
      say.textContent = secs.toFixed(1) + ' seconds a prompt.';
      bars.innerHTML = bar('panemog', secs, Math.max(secs, 5), '');
      go = action('Now do it in six tabs', 'btn-primary', startTabs);
      track('game_grid_done');
    } else {
      var max = Math.max(secs, gridTime);
      say.textContent = secs > gridTime ? (secs / gridTime).toFixed(1) + 'x slower. Six tabs is cope.' : 'Lucky tab. Run it back.';
      bars.innerHTML = bar('panemog', gridTime, max, '') + bar('six tabs', secs, max, 'old');
      go = action('Copy the install line', 'btn-primary', function () { copy($('install-top').textContent, go); });
      action('Again', 'btn-ghost', startGrid);
      track('game_tabs_done');
    }
    go.focus({ preventScroll: true });
  }
  function reset(m) {
    clearTimeout(waitTimer);
    mode = m; over = false; blocked = -1; score.hidden = true; panesEl.hidden = false;
  }
  function startTabs() {
    reset('tabs');
    say.textContent = 'One tab is stuck. Find it, then click the prompt.';
    build();
    block(1 + Math.floor(Math.random() * 5));
  }
  function startGrid() {
    reset('grid');
    left = 3; times = [];
    say.textContent = 'One agent is stuck. Click it.';
    build();
    block(other(-1));
  }
  function copy(text, btn) {
    var was = btn.textContent;
    navigator.clipboard.writeText(text.trim()).then(function () {
      btn.textContent = 'Copied';
      track('install_copy');
      setTimeout(function () { btn.textContent = was; }, 1400);
    });
  }
  nextBtn.addEventListener('click', function () { if (blocked >= 0) { hit(blocked, panesEl.children[blocked]); } });
  d.addEventListener('keydown', function (e) {
    if (e.ctrlKey || e.metaKey || e.altKey || over) { return; }
    var box = game.getBoundingClientRect();
    if (box.bottom < 0 || box.top > window.innerHeight) { return; }
    if (mode === 'grid' && (e.key === 'n' || e.key === 'N')) { if (blocked >= 0) { hit(blocked, panesEl.children[blocked]); } }
    if (mode === 'tabs' && e.key >= '1' && e.key <= '6') { show(Number(e.key) - 1); }
  });
  small.addEventListener('change', function () { JOBS.forEach(function (_, i) { paint(i); }); });
  if (small.matches) { blocked = 1; }  // keep it on the first screen of a phone
  build();
  var turn = 0;
  if (!still) {
    whileVisible(panesEl, function () {
      var i = turn++ % 6;
      if (i !== blocked) {
        lines[i].got.push(JOBS[i].log[lines[i].at++ % JOBS[i].log.length]);
        if (lines[i].got.length > 30) { lines[i].got.splice(0, 15); }
        paint(i);
      }
      return 260;
    });
  }

  /* ---------- drawn loops: each is a list of [html, ms] frames ---------- */
  function span(c, t) { return '<span class="' + c + '">' + esc(t) + '</span>'; }
  function play(id, make) {
    var el = $(id), frames = make(), i = 0;
    el.innerHTML = frames[frames.still][0];
    if (still) { return; }
    whileVisible(el, function () { var f = frames[i++ % frames.length]; el.innerHTML = f[0]; return f[1]; });
  }

  play('demo-send', function () {
    var AGENTS = [['claude', ''], ['codex', ''], ['agy', ''], ['claude', '@gpu-box']];
    var TASKS = [
      ['the login test is flaky, fix it', 0, 'opus  high'],
      ['train the tokenizer on the new set', 3, 'opus  high'],
      ['cut a trailer from the demo clips', 1, 'gpt-6.3-astra']
    ];
    function tree(lit, detail) {
      return AGENTS.map(function (a, i) {
        var stem = (i ? '   ' : ' •─') + (i === 0 ? '┬' : i === 3 ? '└' : '├');
        var name = a[0] + a[1];
        return span('w', stem) + (i === lit ? span(a[0], '━━━━► ' + name + (detail ? '  ' + detail : '')) : span('d', '────  ' + name));
      }).join('\n');
    }
    var out = [];
    TASKS.forEach(function (t) {
      var n, head = span('w', '> ' + t[0]) + '\n\n';
      for (n = 0; n <= t[0].length; n += 2) { out.push([span('w', '> ' + t[0].slice(0, n) + '█'), 45]); }
      for (n = 0; n < 11; n++) { out.push([head + tree(n % 4), 110]); }
      out.push([head + tree(t[1], t[2]), 1500]);
      if (out.still === undefined) { out.still = out.length - 1; }
      var a = AGENTS[t[1]];
      out.push([span(a[0], '• ' + a[0] + a[1]) + span('d', '  ' + t[2]) + '\n\n' + span('w', '> ' + t[0]) + '\n\n• Reading the repo...', 1600]);
    });
    return out;
  });

  play('demo-answer', function () {
    var ROWS = [
      ['claude', 'flaky ci test', '4m', 'gh run rerun --failed'],
      ['codex', 'slow query audit', '2m', 'psql -f 0042_index.sql'],
      ['claude', 'stripe webhook fix', '51s', 'pytest -q tests/webhooks'],
      ['agy', 'docs for v2 api', '12s', 'npm run build']
    ];
    function pad(s, n) { while (s.length < n) { s += ' '; } return s; }
    function draw(from, pressed) {
      var rows = ROWS.slice(from).map(function (r, i) {
        var line = (i ? '  ' : '> ') + '! ' + pad(r[1], 20) + pad(r[2], 5);
        return (i ? span(r[0], line) : span(pressed ? 'w' : 'k', line + (pressed ? ' y √' : ''))) + (i ? '' : '\n' + span('w', '    ' + r[3]));
      });
      var top = span('w', 'mog inbox') + span('d', '  ' + (ROWS.length - from) + ' waiting');
      return top + '\n\n' + (rows.length ? rows.join('\n') : span('codex', 'Nobody is waiting on you.'));
    }
    var out = [];
    ROWS.forEach(function (_, i) { out.push([draw(i, false), i ? 750 : 1500], [draw(i, true), 380]); });
    out.push([draw(4), 2200]);
    out.still = 0;
    return out;
  });

  /* ---------- delete the UI ---------- */
  (function () {
    var gui = $('gui');
    var PARTS = [
      ['titlebar', 'Title bar', '<span>Agent App</span>'],
      ['side', 'Sidebar', '<b>+ New thread</b><span>Fix webhooks</span><span>Cache tokens</span><span>Slow query</span><span>Settings</span>'],
      ['crumbs', 'Breadcrumbs', '<span>payments / main / Fix webhooks</span>'],
      ['bubbles', 'Chat bubbles', '<span>fix the CI timeout</span><span>I can help with that! Let me take a look at your workflow.</span>'],
      ['diff', 'Changes panel', '<span>Changes</span><span>ci.yml +2</span><span>test.py +9</span><span>Commit</span>'],
      ['composer', 'Message box', '<span>Ask anything...</span><b>Send</b>']
    ];
    function start(focus) {
      var left = PARTS.length;
      gui.innerHTML = '';
      var term = d.createElement('div');
      term.className = 'term';
      term.innerHTML = JOBS.map(function (j, i) {
        return '<div><i>' + (i === 4 ? '! ' : '● ') + j.title + '</i>' + (i === 4 ? 'Allow this command?\n  ' + esc(j.cmd) + '\n  1. Yes\n  2. No'
          : '> ' + esc(j.ask) + '\n' + j.log.slice(0, 4).map(function (l) { return '• ' + esc(l); }).join('\n')) + '</div>';
      }).join('');
      gui.appendChild(term);
      PARTS.forEach(function (p) {
        var b = d.createElement('button');
        b.type = 'button';
        b.className = p[0];
        b.setAttribute('aria-label', 'Delete the ' + p[1].toLowerCase());
        b.innerHTML = p[2];
        b.addEventListener('click', function () {
          var next = b.nextElementSibling || gui.querySelector('button');
          b.remove();
          left -= 1;
          if (left) { if (next && next.focus) { next.focus({ preventScroll: true }); } return; }
          track('ui_deleted');
          var again = d.createElement('button');
          again.type = 'button';
          again.className = 'back';
          again.textContent = 'Put the UI back';
          again.addEventListener('click', function () { start(true); });
          gui.appendChild(again);
        });
        gui.appendChild(b);
      });
      if (focus) { gui.querySelector('button').focus({ preventScroll: true }); }
    }
    start(false);
  }());

  // Videos wait until they are close, then stop when off screen.
  Array.prototype.forEach.call(d.querySelectorAll('video.screen'), function (v) {
    if (still) { v.removeAttribute('autoplay'); v.controls = true; return; }
    new IntersectionObserver(function (e) {
      if (e[e.length - 1].isIntersecting) { v.play().catch(function () {}); } else { v.pause(); }
    }).observe(v);
  });
}());
