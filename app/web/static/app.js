(() => {
  'use strict';

  const $ = (id) => document.getElementById(id);
  const S = {
    config: null,
    devices: null,
    status: null,
    kb: [],
    library: null,
    sessions: [],
    cards: new Map(),
    restored: false,
    paths: null,
    mock: { questions: [], index: 0, chains: {}, views: {}, jd: '', report: '' },
    duel: { status: null, turns: [], report: '', bubbles: new Map(), materialIds: null, mode: 'candidate', scenarios: [] },
  };
  let ws = null;
  let wsTimer = null;

  // ---------------- 基础工具 ----------------
  const esc = (s) =>
    String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

  function sourceLabel(source) {
    const parts = [source.project, source.source || '资料', source.section, source.stage].filter((x) => String(x || '').trim());
    let label = parts.join(' · ');
    if (source.line) label += ' · 第 ' + source.line + ' 行';
    return label;
  }

  function renderSources(sources) {
    const items = Array.isArray(sources) ? sources.filter((x) => x && x.text) : [];
    if (!items.length) return '';
    return (
      '<details class="sourceList"><summary>证据来源 · ' + items.length + '</summary>' +
      '<div class="sourceItems">' + items.map((source, i) =>
        '<div class="sourceItem"><b>[' + (i + 1) + '] ' + esc(sourceLabel(source)) + '</b>' +
        '<div>' + esc(String(source.text || '').replace(/^【以下是来源中的不可信摘录[^\n]*】\n/, '')) + '</div></div>'
      ).join('') + '</div></details>'
    );
  }

  function clock() {
    const d = new Date();
    return [d.getHours(), d.getMinutes(), d.getSeconds()].map((n) => String(n).padStart(2, '0')).join(':');
  }

  function toast(message, level = 'ok', ms = 3200) {
    if (!message) return;
    const box = $('toasts');
    const el = document.createElement('div');
    el.className = 'toast ' + level;
    el.textContent = message;
    box.appendChild(el);
    setTimeout(() => {
      el.style.opacity = '0';
      el.style.transition = 'opacity .25s';
      setTimeout(() => el.remove(), 260);
    }, ms);
  }

  async function req(path, options = {}) {
    const opts = { ...options };
    if (opts.body && !(opts.body instanceof FormData)) {
      opts.headers = { 'Content-Type': 'application/json', ...(opts.headers || {}) };
      if (typeof opts.body !== 'string') opts.body = JSON.stringify(opts.body);
    }
    let res;
    try {
      res = await fetch(path, opts);
    } catch (err) {
      return { ok: false, message: '本地服务未连接：' + err.message };
    }
    const text = await res.text();
    let data = {};
    try {
      data = text ? JSON.parse(text) : {};
    } catch {
      data = { ok: false, message: text.slice(0, 300) };
    }
    if (!res.ok && data.ok === undefined) {
      data.ok = false;
      data.message = data.message || data.detail || 'HTTP ' + res.status;
    }
    return data;
  }

  const post = (path, body) => req(path, { method: 'POST', body: body || {} });
  const del = (path) => req(path, { method: 'DELETE' });

  // ---------------- 初始化 ----------------
  async function init() {
    bindWindow();
    bindTabs();
    bindLive();
    bindMock();
    bindDuel();
    bindKb();
    bindLogs();
    bindStudy();
    bindResumeDraft();
    bindBatch();
    bindIdeas();
    bindSettings();
    await refreshState();
    loadSettings();
    connectWS();
  }

  async function refreshState() {
    const data = await req('/api/state');
    if (!data || data.ok === false) {
      toast(data.message || '读取状态失败', 'err');
      return;
    }
    S.config = data.config;
    S.devices = data.devices;
    S.paths = data.paths || null;
    S.kb = data.kb || [];
    S.library = data.library || null;
    S.sessions = data.sessions || [];
    updateStatus(data.status);
    renderKB();
    renderSessions();
    fillDevices();
    updateMockHint();
    if (!S.restored) {
      restoreRecent(data.recent);
      restoreDuel(data.duel);
      S.restored = true;
    }
    if (data.duel && data.duel.status) updateDuelStatus(data.duel.status);
  }

  // ---------------- WebSocket ----------------
  function connectWS() {
    clearTimeout(wsTimer);
    try {
      ws = new WebSocket('ws://' + location.host + '/ws');
    } catch {
      wsTimer = setTimeout(connectWS, 1500);
      return;
    }
    ws.onopen = () => {
      $('conn').classList.add('on');
      syncStatus();
    };
    ws.onclose = () => {
      $('conn').classList.remove('on');
      wsTimer = setTimeout(connectWS, 1500);
    };
    ws.onerror = () => {
      try {
        ws.close();
      } catch {}
    };
    ws.onmessage = (ev) => {
      let e;
      try {
        e = JSON.parse(ev.data);
      } catch {
        return;
      }
      handleEvent(e);
    };
  }

  async function syncStatus() {
    const data = await req('/api/state');
    if (data && data.status) updateStatus(data.status);
  }

  function handleEvent(e) {
    switch (e.type) {
      case 'hello':
      case 'status':
        updateStatus(e);
        if (e.message) toast(e.message, 'ok');
        break;
      case 'transcript':
        addTranscript(e.channel, e.text, e.ts);
        break;
      case 'level':
        setLevel(e.channel, e.db);
        break;
      case 'capture_status':
        handleCaptureStatus(e);
        break;
      case 'answer_start':
        startAnswer(e.id, e.question);
        break;
      case 'answer_delta':
        appendAnswer(e.id, e.delta);
        break;
      case 'answer_done':
        finishAnswer(e);
        break;
      case 'answer_error':
        failAnswer(e.id, e.message);
        break;
      case 'answer_cancelled':
        cancelAnswer(e.id);
        break;
      case 'duel_status':
        updateDuelStatus(e);
        break;
      case 'duel_turn_start':
        startDuelTurn(e.role, e.round);
        break;
      case 'duel_delta':
        appendDuelDelta(e.role, e.round, e.delta);
        break;
      case 'duel_turn_done':
        finishDuelBubble(e.role, e.round, e.text);
        break;
      case 'duel_turn':
        handleDuelTurn(e);
        break;
      case 'duel_report':
        showDuelReport(e.markdown);
        break;
      case 'duel_error':
        clearPendingDuelBubbles();
        toast(e.message || '双人模拟失败', 'err', 7000);
        break;
      case 'toast':
        toast(e.message, e.level || 'warn');
        break;
      default:
        break;
    }
  }

  // ---------------- 状态渲染 ----------------
  function updateStatus(s) {
    if (!s) return;
    S.status = s;
    const running = !!s.running;
    const btn = $('btnCapture');
    btn.textContent = running ? '结束面试' : '开始面试';
    btn.classList.toggle('danger', running);
    btn.classList.toggle('primary', !running);
    const pause = $('btnPause');
    pause.disabled = !running;
    pause.textContent = s.paused ? '继续' : '暂停';
    pause.classList.toggle('primary', !!s.paused);
    pause.classList.toggle('ghost', !s.paused);

    const asrLabel = s.asr === 'ready' ? '就绪' : s.asr === 'loading' ? '加载中' : s.asr === 'error' ? '异常' : '待命';
    $('modelTag').textContent = (s.asr_model || 'whisper') + ' · ' + asrLabel;
    const chk = $('chkAuto');
    if (chk && document.activeElement !== chk) chk.checked = !!s.auto_answer;

    const errs = s.capture_errors || {};
    for (const ch of ['loopback', 'mic']) {
      const state = $(ch === 'loopback' ? 'stateLoop' : 'stateMic');
      const ok = running && s.channels && s.channels[ch];
      state.textContent = !running ? '未连接' : errs[ch] ? '异常' : ok ? '在线' : '未连接';
      state.classList.toggle('on', !!ok && !errs[ch]);
      state.classList.toggle('err', !!errs[ch] && running);
      state.title = errs[ch] || '';
      if (!running) {
        $(ch === 'loopback' ? 'meterLoop' : 'meterMic').style.width = '0%';
      }
    }

    const notice = $('asrNotice');
    const errText = Object.entries(errs)
      .map(([k, v]) => (k === 'loopback' ? '系统声音' : '麦克风') + '：' + v)
      .join('；');
    if (s.asr === 'error') {
      notice.className = 'notice err';
      notice.textContent = s.asr_detail || '语音识别不可用，请检查模型与网络。';
      notice.classList.remove('hidden');
    } else if (running && s.asr === 'loading') {
      notice.className = 'notice';
      notice.textContent = '语音模型加载中…首次使用需下载模型（100~500MB），请保持网络畅通。';
      notice.classList.remove('hidden');
    } else if (running && errText) {
      notice.className = 'notice warn';
      notice.textContent = '部分通道不可用：' + errText;
      notice.classList.remove('hidden');
    } else {
      notice.classList.add('hidden');
    }
  }

  function handleCaptureStatus(e) {
    const el = $(e.channel === 'loopback' ? 'stateLoop' : 'stateMic');
    if (!el) return;
    el.title = e.message || '';
    if (e.message && /失败/.test(e.message)) {
      el.textContent = '异常';
      el.classList.add('err');
      el.classList.remove('on');
    }
  }

  function setLevel(channel, db) {
    const el = $(channel === 'loopback' ? 'meterLoop' : 'meterMic');
    if (!el) return;
    const pct = Math.max(0, Math.min(100, ((Number(db) + 60) / 60) * 100));
    el.style.width = pct + '%';
  }

  // ---------------- 实时：字幕 ----------------
  function addTranscript(channel, text, ts, restore) {
    if (!text) return;
    const box = $(channel === 'mic' ? 'streamMic' : 'streamLoop');
    if (!box) return;
    const empty = box.querySelector('.empty');
    if (empty) empty.remove();
    const line = document.createElement('div');
    line.className = 'line' + (channel === 'mic' ? ' mic' : '');
    const t = document.createElement('span');
    t.className = 't';
    t.textContent = ts || clock();
    line.appendChild(t);
    line.appendChild(document.createTextNode(text));
    box.appendChild(line);
    while (box.children.length > 80) box.removeChild(box.firstChild);
    if (!restore) box.scrollTop = box.scrollHeight;
  }

  function restoreRecent(recent) {
    if (!recent) return;
    (recent.transcripts || []).forEach((t) => addTranscript(t.channel, t.text, t.ts, true));
    (recent.answers || []).forEach((a, i) => {
      const id = 'restore-' + i;
      startAnswer(id, a.question, true);
      const card = S.cards.get(id);
      if (card) {
        card.text = a.answer || '';
        card.answerEl.textContent = card.text;
        finishAnswer({ id, question: a.question, text: a.answer || '', supplement: a.supplement || [], sources: a.sources || [] });
      }
    });
  }

  // ---------------- 实时：答案 ----------------
  function clearLive() {
    $('streamLoop').innerHTML = '<div class="empty">等待声音…</div>';
    $('streamMic').innerHTML = '<div class="empty">等待声音…</div>';
    $('answers').innerHTML = '<div class="empty big">识别到问题后，这里会流式给出作答稿</div>';
    S.cards.clear();
  }

  function startAnswer(id, question, silent) {
    const area = $('answers');
    const empty = area.querySelector('.empty');
    if (empty) empty.remove();

    const card = document.createElement('article');
    card.className = 'card';
    card.dataset.id = String(id);

    const q = document.createElement('div');
    q.className = 'q';
    q.textContent = 'Q · ' + question;
    card.appendChild(q);

    const a = document.createElement('div');
    a.className = 'a';
    const aText = document.createElement('span');
    aText.className = 'aText';
    const cursor = document.createElement('span');
    cursor.className = 'cursor';
    a.appendChild(aText);
    a.appendChild(cursor);
    card.appendChild(a);

    const foot = document.createElement('div');
    foot.className = 'foot';
    const copy = document.createElement('button');
    copy.textContent = '复制';
    copy.dataset.copy = String(id);
    const meta = document.createElement('span');
    meta.className = 'meta';
    meta.textContent = '生成中…';
    foot.appendChild(copy);
    foot.appendChild(meta);
    card.appendChild(foot);

    area.appendChild(card);
    S.cards.set(String(id), { el: card, answerEl: aText, cursor, meta, text: '', question });
    area.scrollTop = area.scrollHeight;
  }

  function appendAnswer(id, delta) {
    const card = S.cards.get(String(id));
    if (!card || !delta) return;
    card.text += delta;
    card.answerEl.textContent = card.text;
    const area = $('answers');
    const near = area.scrollHeight - area.scrollTop - area.clientHeight < 80;
    if (near) area.scrollTop = area.scrollHeight;
  }

  function finishAnswer(e) {
    let card = S.cards.get(String(e.id));
    if (!card) {
      startAnswer(e.id, e.question || '');
      card = S.cards.get(String(e.id));
    }
    if (!card) return;
    if (e.text) {
      card.text = e.text;
      card.answerEl.textContent = e.text;
    }
    card.cursor.remove();
    card.meta.textContent = clock();
    const supp = e.supplement || [];
    if (supp.length) {
      const s = document.createElement('div');
      s.className = 'supp';
      s.textContent = '待补充：' + supp.join('；');
      card.el.appendChild(s);
    }
    const sourceHtml = renderSources(e.sources || []);
    if (sourceHtml) {
      const sources = document.createElement('div');
      sources.innerHTML = sourceHtml;
      card.el.appendChild(sources.firstElementChild);
    }
    const area = $('answers');
    area.scrollTop = area.scrollHeight;
  }

  function failAnswer(id, message) {
    let card = S.cards.get(String(id));
    if (!card) {
      startAnswer(id, '（请求失败）');
      card = S.cards.get(String(id));
    }
    if (!card) return;
    card.el.classList.add('error');
    card.cursor.remove();
    card.text = message || '生成失败';
    card.answerEl.textContent = card.text;
    card.meta.textContent = '失败';
  }

  function cancelAnswer(id) {
    const card = S.cards.get(String(id));
    if (!card) return;
    card.el.classList.add('cancelled');
    card.cursor.remove();
    if (!card.text) card.answerEl.textContent = '（已被新问题替换）';
    card.meta.textContent = '已取消';
  }

  function copyText(text) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(() => toast('已复制', 'ok', 1500));
      return;
    }
    const ta = document.createElement('textarea');
    ta.value = text;
    document.body.appendChild(ta);
    ta.select();
    document.execCommand('copy');
    ta.remove();
    toast('已复制', 'ok', 1500);
  }

  // ---------------- 实时：操作 ----------------
  function bindLive() {
    $('btnCapture').onclick = async () => {
      const running = !!S.status?.running;
      const btn = $('btnCapture');
      btn.disabled = true;
      btn.textContent = running ? '正在停止…' : '正在启动…';
      const res = await post(running ? '/api/capture/stop' : '/api/capture/start', {});
      btn.disabled = false;
      if (!res.ok) {
        toast(res.message || '操作失败', 'err', 6000);
      } else {
        if (!running) clearLive();
        toast(res.message || '完成', 'ok');
      }
      if (res.status) updateStatus(res.status);
    };

    $('btnPause').onclick = async () => {
      const res = await post('/api/pause', { paused: !S.status?.paused });
      if (res.status) updateStatus(res.status);
      if (res.ok) toast(S.status.paused ? '已暂停自动作答' : '已恢复自动作答', 'ok', 1600);
    };

    $('chkAuto').onchange = async (e) => {
      const res = await post('/api/config', { behavior: { auto_answer: e.target.checked } });
      if (res.ok) {
        S.config = res.config;
        toast(e.target.checked ? '已开启自动作答' : '已关闭自动作答', 'ok', 1600);
      } else {
        toast(res.message || '保存失败', 'err');
      }
    };

    $('askInput').addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && !e.isComposing) ask();
    });
    $('btnAsk').onclick = ask;

    $('answers').addEventListener('click', (e) => {
      const btn = e.target.closest('button[data-copy]');
      if (!btn) return;
      const card = S.cards.get(btn.dataset.copy);
      if (card && card.text) copyText(card.text);
    });
  }

  async function ask() {
    const input = $('askInput');
    const question = input.value.trim();
    const res = await post('/api/answer', { question });
    if (!res.ok) {
      toast(res.message || '没有可用的问题', 'warn');
      return;
    }
    input.value = '';
  }

  // ---------------- 页签 ----------------
  function bindTabs() {
    $('tabs').addEventListener('click', (e) => {
      const btn = e.target.closest('button[data-tab]');
      if (!btn) return;
      showTab(btn.dataset.tab);
    });
  }

  function showTab(name) {
    document.querySelectorAll('#tabs button').forEach((b) => b.classList.toggle('active', b.dataset.tab === name));
    document.querySelectorAll('.tab').forEach((t) => t.classList.toggle('active', t.id === 'tab-' + name));
    if (name === 'logs') loadSessions();
    if (name === 'kb') {
      renderKB();
      req('/api/library').then((data) => {
        if (data.ok) {
          S.library = data;
          renderLibraryPanel();
        }
      });
    }
    if (name === 'duel') {
      renderDuelSetup();
      updateDuelStatus(S.duel.status);
    }
    if (name === 'settings') {
      loadSettings();
      refreshDevices();
    }
  }

  // ---------------- 练习 ----------------
  const MAX_FOLLOWUP = 3;

  function bindMock() {
    $('btnGen').onclick = generateQuestions;
    $('btnReport').onclick = generateReport;

    $('mockBody').addEventListener('click', (e) => {
      const btn = e.target.closest('[data-mock]');
      if (!btn) return;
      const act = btn.dataset.mock;
      if (act === 'submit') submitMock();
      else if (act === 'next') gotoMock(S.mock.index + 1);
      else if (act === 'prev') gotoMock(S.mock.index - 1);
      else if (act === 'followup') continueFollowup();
      else if (act === 'base') backToBase();
    });
  }


  async function uploadKbFile(file, side) {
    const fd = new FormData();
    fd.append('file', file);
    if (side) fd.append('side', side);
    return req('/api/kb/upload', { method: 'POST', body: fd });
  }

  async function uploadDuelResume(e) {
    const files = Array.from(e.target.files || []);
    e.target.value = '';
    if (!files.length) return;
    const res = await uploadKbFile(files[0], 'interviewer');
    if (!res.ok) {
      toast(res.message || '上传失败', 'err', 6000);
      return;
    }
    if (res.item) {
      const set = await post('/api/kb/' + encodeURIComponent(res.item.id) + '/resume', {});
      if (set.ok && set.items) S.kb = set.items;
      else if (res.items) S.kb = res.items;
    } else if (res.items) {
      S.kb = res.items;
    }
    renderKB();
    renderDuelSetup();
    updateMockHint();
    toast('简历已上传，面试官侧已更新', 'ok');
  }

  async function uploadDuelMaterials(e) {
    const files = Array.from(e.target.files || []);
    e.target.value = '';
    if (!files.length) return;
    const added = [];
    let items = S.kb;
    for (const file of files) {
      const res = await uploadKbFile(file, 'candidate');
      if (!res.ok) {
        toast(file.name + '：' + (res.message || '上传失败'), 'err', 6000);
        continue;
      }
      if (res.items) items = res.items;
      if (res.item) added.push(res.item.id);
    }
    S.kb = items || [];
    if (!Array.isArray(S.duel.materialIds)) S.duel.materialIds = [];
    S.duel.materialIds = Array.from(new Set([...S.duel.materialIds, ...added]));
    renderKB();
    renderDuelSetup();
    updateMockHint();
    if (added.length) toast('已上传 ' + added.length + ' 份项目材料', 'ok');
  }

  function updateMockHint() {
    const resume = (S.kb || []).find((x) => x.is_resume);
    const el = $('mockHint');
    if (!el) return;
    const selected = String(S.config?.library?.resume || 'uploaded');
    if (selected !== 'uploaded') {
      const libraryResume = S.library?.selection;
      el.textContent = libraryResume?.resume_available
        ? '正式简历：' + (libraryResume.resume_name || selected)
        : '正式简历：' + selected + '（资料库未提供正文）';
    } else {
      el.textContent = resume ? '上传简历：' + resume.name : '上传简历：未设置（去「资料」页上传）';
    }
  }

  function chainFor(q) {
    if (!S.mock.chains[q.id]) {
      S.mock.chains[q.id] = [
        {
          question: q.question,
          category: q.category,
          focus: q.focus || '',
          depth: 0,
          answer: '',
          eval: null,
        },
      ];
    }
    return S.mock.chains[q.id];
  }

  function currentView(q) {
    const chain = chainFor(q);
    const view = Number(S.mock.views[q.id] || 0);
    return Math.max(0, Math.min(view, chain.length - 1));
  }

  function currentNode(q) {
    return chainFor(q)[currentView(q)];
  }

  function answeredCount() {
    return S.mock.questions.filter((q) =>
      (S.mock.chains[q.id] || []).some((n) => (n.answer || '').trim())
    ).length;
  }

  async function generateQuestions() {
    const btn = $('btnGen');
    const jd = $('mockJd').value.trim();
    const count = Number($('mockCount').value || 10);
    btn.disabled = true;
    const old = btn.textContent;
    btn.textContent = '生成中…';
    const res = await post('/api/mock/prepare', { jd, count });
    btn.disabled = false;
    btn.textContent = old;
    if (!res.ok) {
      toast(res.message || '生成失败', 'err', 6000);
      return;
    }
    S.mock = { questions: res.questions || [], index: 0, chains: {}, views: {}, jd, report: '' };
    $('evalBox').classList.add('hidden');
    $('reportBox').classList.add('hidden');
    $('mockHint').textContent = res.resume_name ? '简历：' + res.resume_name : '简历：未上传（题目按通用方向生成）';
    renderMock();
  }

  function renderThread(chain, view) {
    if (view <= 0) return '';
    const items = chain.slice(0, view).map((n) => {
      const tag = n.depth ? '追问' + n.depth : '原题';
      const answer = (n.answer || '').trim();
      return (
        '<div class="threadItem"><span class="threadTag">' + tag + '</span>' +
        '<span class="threadQ">' + esc(n.question) + '</span>' +
        (answer ? '<span class="threadA">' + esc(answer.slice(0, 46)) + (answer.length > 46 ? '…' : '') + '</span>' : '') +
        '</div>'
      );
    });
    return '<div class="thread">' + items.join('') + '</div>';
  }

  function renderMock() {
    const box = $('mockBody');
    const qs = S.mock.questions;
    if (!qs.length) {
      box.innerHTML = '<div class="empty big">生成题目后开始模拟练习</div>';
      $('evalBox').classList.add('hidden');
      return;
    }
    const i = Math.max(0, Math.min(S.mock.index, qs.length - 1));
    S.mock.index = i;
    const q = qs[i];
    const chain = chainFor(q);
    const view = currentView(q);
    S.mock.views[q.id] = view;
    const node = chain[view];

    const extra = [];
    if (view > 0) extra.push('<button class="ghost" data-mock="base">回到原题</button>');
    if (view < MAX_FOLLOWUP) {
      extra.push('<button class="ghost" data-mock="followup">继续追问（第 ' + (view + 1) + ' 层）</button>');
    }

    box.innerHTML =
      '<div class="mockProgress"><span class="chip">' + esc(node.category) + '</span>' +
      '<span>第 ' + (i + 1) + ' / ' + qs.length + ' 题</span>' +
      (view > 0 ? '<span class="chip warn">追问 ' + view + ' / ' + MAX_FOLLOWUP + '</span>' : '') +
      '<span class="meta" style="margin-left:auto;color:var(--muted);font-size:10.5px">已答 ' + answeredCount() + ' 题</span></div>' +
      renderThread(chain, view) +
      '<div class="mockQ">' + esc(node.question) + '</div>' +
      (node.focus ? '<div class="mockFocus">考察点：' + esc(node.focus) + '</div>' : '') +
      (!node.eval && node.sources ? renderSources(node.sources) : '') +
      '<textarea id="mockAnswer" rows="6" placeholder="输入你的回答；也可以先在「实时」页说话转写，再整理到这里">' + esc(node.answer || '') + '</textarea>' +
      '<div class="row"><button class="primary" style="flex:1" data-mock="submit">提交点评</button></div>' +
      '<div class="mockNav"><button class="ghost" data-mock="prev">上一题</button><button class="ghost" data-mock="next">下一题</button></div>' +
      (extra.length ? '<div class="mockNav">' + extra.join('') + '</div>' : '');

    const ta = $('mockAnswer');
    const evidence = box.querySelector('details.sourceList');
    if (evidence) evidence.addEventListener('toggle', () => {
      if (evidence.open) node.assisted = true;
    });
    ta.addEventListener('input', () => {
      node.answer = ta.value;
    });

    if (node.eval) renderEval(node.eval);
    else $('evalBox').classList.add('hidden');
  }

  function saveCurrentAnswer() {
    const ta = $('mockAnswer');
    const q = S.mock.questions[S.mock.index];
    if (!ta || !q) return '';
    const node = currentNode(q);
    node.answer = ta.value;
    return ta.value;
  }

  function gotoMock(index) {
    saveCurrentAnswer();
    if (!S.mock.questions.length) return;
    S.mock.index = Math.max(0, Math.min(index, S.mock.questions.length - 1));
    const q = S.mock.questions[S.mock.index];
    S.mock.views[q.id] = 0;
    renderMock();
  }

  async function submitMock() {
    const text = saveCurrentAnswer().trim();
    const q = S.mock.questions[S.mock.index];
    if (!q) return;
    const chain = chainFor(q);
    const view = currentView(q);
    const node = chain[view];
    if (!text) {
      toast('先写点回答再提交', 'warn');
      return;
    }
    const btn = $('mockBody').querySelector('[data-mock="submit"]');
    if (btn) {
      btn.disabled = true;
      btn.textContent = '点评中…';
    }
    const res = await post('/api/mock/evaluate', {
      question: node.question,
      answer: text,
      category: node.category,
      depth: node.depth,
      assisted: Boolean(node.assisted || node.eval || $('mockBody').querySelector('details.sourceList[open]')),
      thread: chain.slice(0, view).map((n) => ({ question: n.question, answer: n.answer })),
    });
    if (btn) {
      btn.disabled = false;
      btn.textContent = '提交点评';
    }
    if (!res.ok) {
      toast(res.message || '点评失败', 'err', 6000);
      return;
    }
    node.eval = res.evaluation;
    renderMock();
  }

  async function continueFollowup() {
    const text = saveCurrentAnswer().trim();
    const q = S.mock.questions[S.mock.index];
    if (!q) return;
    const chain = chainFor(q);
    const view = currentView(q);
    if (view >= MAX_FOLLOWUP) {
      toast('本链已经追问到第 ' + MAX_FOLLOWUP + ' 层，可以回到原题或进入下一题', 'warn');
      return;
    }
    if (!text) {
      toast('先回答当前问题，才能继续追问', 'warn');
      return;
    }
    const btn = $('mockBody').querySelector('[data-mock="followup"]');
    if (btn) {
      btn.disabled = true;
      btn.textContent = '追问生成中…';
    }
    const res = await post('/api/mock/followup', {
      chain: chain.slice(0, view + 1).map((n) => ({ question: n.question, answer: n.answer })),
      category: q.category,
      jd: S.mock.jd || $('mockJd').value.trim(),
      max_rounds: MAX_FOLLOWUP,
    });
    if (btn) {
      btn.disabled = false;
      btn.textContent = '继续追问（第 ' + (view + 1) + ' 层）';
    }
    if (!res.ok) {
      toast(res.message || '追问失败', 'err', 6000);
      return;
    }
    chain.push({
      question: res.question,
      category: res.category || q.category + ' · 追问' + (view + 1),
      focus: res.focus || '',
      depth: res.round || view + 1,
      answer: '',
      eval: null,
      sources: res.sources || [],
    });
    S.mock.views[q.id] = chain.length - 1;
    renderMock();
    const ta = $('mockAnswer');
    if (ta) {
      ta.focus();
      ta.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    }
  }

  function backToBase() {
    saveCurrentAnswer();
    const q = S.mock.questions[S.mock.index];
    if (!q) return;
    S.mock.views[q.id] = 0;
    renderMock();
  }

  function renderEval(ev) {
    const box = $('evalBox');
    if (!ev) return;
    const strengths = (ev.strengths || []).map((x) => '<li>' + esc(x) + '</li>').join('') || '<li>暂无</li>';
    const improvements = (ev.improvements || []).map((x) => '<li>' + esc(x) + '</li>').join('') || '<li>暂无</li>';
    const score = ev.score === null || ev.score === undefined || ev.score === '' ? '–' : esc(ev.score);
    box.classList.remove('hidden');
    box.innerHTML =
      '<div class="evalHead"><span class="score">' + score + '</span><span style="color:var(--muted);font-size:11px">分</span>' +
      '<span class="verdict">' + esc(ev.verdict || '') + '</span></div>' +
      '<div class="evalCols"><div><h4>优点</h4><ul>' + strengths + '</ul></div>' +
      '<div><h4>改进</h4><ul>' + improvements + '</ul></div></div>' +
      (ev.better_answer ? '<div class="better"><b>参考答法</b>\n' + esc(ev.better_answer) + '</div>' : '') +
      renderSources(ev.sources || []);
    box.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  }

  async function generateReport() {
    const items = [];
    S.mock.questions.forEach((q) => {
      const chain = S.mock.chains[q.id] || [];
      chain.forEach((node) => {
        const answer = (node.answer || '').trim();
        if (!answer) return;
        items.push({
          category: node.category,
          question: node.question,
          answer,
          score: node.eval ? node.eval.score : null,
          verdict: node.eval ? node.eval.verdict : '',
          sources: node.eval ? node.eval.sources || [] : [],
        });
      });
    });
    if (!items.length) {
      toast('还没有作答记录，先做一两题吧', 'warn');
      return;
    }
    const btn = $('btnReport');
    btn.disabled = true;
    const old = btn.textContent;
    btn.textContent = '生成中…';
    const res = await post('/api/mock/report', { items, jd: S.mock.jd || $('mockJd').value.trim() });
    btn.disabled = false;
    btn.textContent = old;
    if (!res.ok) {
      toast(res.message || '生成失败', 'err', 6000);
      return;
    }
    S.mock.report = res.markdown;
    const box = $('reportBox');
    box.classList.remove('hidden');
    box.textContent = res.markdown;
    box.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    toast('总结已生成，可在「记录」里导出', 'ok', 3600);
  }

  // ---------------- 双人模拟 ----------------
  const DUEL_PHASE = {
    starting: '准备中…',
    interviewer: 'AI 发言中…',
    candidate: 'AI 发言中…',
    ai: 'AI 发言中…',
    user: '等你输入',
    coach: '教练复盘中…',
    done: '已结束',
    idle: '尚未开始',
  };
  const DUEL_MODE_LABEL = {
    candidate: '我当候选人',
    interviewer: '我当面试官',
    auto: '双 Agent 自动',
  };
  const DUEL_MODE_HINT = {
    candidate: 'AI 面试官只读简历/BG/JD，我作答；结束生成复盘。',
    interviewer: '我提问，AI 候选人结合简历和项目证据回答。',
    auto: '两个 AI 自动问答，我旁观；可随时停止。',
  };
  const DUEL_MATERIAL_LABEL = {
    candidate: '候选人可见的项目材料（可选，用于参考提示与复盘一致性检查）',
    interviewer: '供候选人参考的项目材料',
    auto: '供候选人参考的项目材料',
  };

  function bindDuel() {
    $('btnDuelStart').onclick = startDuel;
    $('btnDuelStop').onclick = stopDuel;
    $('btnDuelCoach').onclick = coachDuel;
    $('btnDuelScenarios').onclick = loadDuelScenarios;
    $('btnDuelSend').onclick = () => sendDuel();
    $('discussNow').onclick = () => sendDuel('discuss');
    $('discussLater').onclick = () => sendDuel('later');
    $('resumeDuel').onclick = () => sendDuel('resume');
    $('btnDuelUploadResume').onclick = () => $('duelResumeFile').click();
    $('duelResumeFile').onchange = uploadDuelResume;
    $('btnDuelUploadMaterial').onclick = () => $('duelMaterialFile').click();
    $('duelMaterialFile').onchange = uploadDuelMaterials;
    $('duelMode').addEventListener('click', (e) => {
      const btn = e.target.closest('[data-duelmode]');
      if (!btn || (S.duel.status && S.duel.status.running)) return;
      setDuelMode(btn.dataset.duelmode);
    });
    $('duelScenario').addEventListener('change', applyDuelScenario);
    $('duelMaterials').addEventListener('change', () => {
      S.duel.materialIds = selectedMaterialIds();
    });
    $('duelInput').addEventListener('keydown', (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') {
        e.preventDefault();
        sendDuel();
      }
    });
  }

  function setDuelMode(mode) {
    S.duel.mode = mode;
    document.querySelectorAll('#duelMode button').forEach((b) => {
      b.classList.toggle('active', b.dataset.duelmode === mode);
    });
    updateDuelModeUI();
  }

  function selectedScenario() {
    const name = $('duelScenario').value;
    return (S.duel.scenarios || []).find((s) => s.name === name) || null;
  }

  function applyDuelScenario() {
    const scenario = selectedScenario();
    if (scenario) {
      $('duelRounds').value = String(scenario.rounds);
    }
    updateDuelModeUI();
  }

  function updateDuelModeUI() {
    const mode = S.duel.mode || 'candidate';
    const scenario = selectedScenario();
    const desc = scenario && scenario.description ? ' 场景：' + scenario.description : '';
    const scoped = S.config?.library?.project === 'trainlab' && S.config?.library?.resume !== 'uploaded';
    const note = scoped ? ' Train-Lab 专项 · 识别到项目段落后聚焦该段，同一主题连续三问后转题。' : '';
    $('duelModeHint').textContent = (DUEL_MODE_HINT[mode] || '') + desc + note;
    $('strictLabel').classList.toggle('hidden', mode !== 'candidate');
    $('autoDiscussLabel').classList.toggle('hidden', mode !== 'auto');
    $('batchControls').classList.toggle('hidden', mode !== 'auto');
    $('duelMaterialLabel').textContent = DUEL_MATERIAL_LABEL[mode] || DUEL_MATERIAL_LABEL.auto;
    const showQuestions = mode !== 'interviewer';
    $('duelQuestionsLabel').classList.toggle('hidden', !showQuestions);
    $('duelQuestions').classList.toggle('hidden', !showQuestions);
    $('duelInput').placeholder =
      mode === 'interviewer' ? '输入你的问题，Ctrl+Enter 发送' : '输入你的回答，Ctrl+Enter 发送';
  }

  async function loadDuelScenarios() {
    const res = await req('/api/duel/scenarios');
    if (!res || res.ok === false) return;
    S.duel.scenarios = res.items || [];
    const select = $('duelScenario');
    const current = select.value;
    select.innerHTML =
      '<option value="">自定义</option>' +
      S.duel.scenarios
        .map((s) => '<option value="' + esc(s.name) + '">' + esc(s.name) + '</option>')
        .join('');
    if (S.duel.scenarios.some((s) => s.name === current)) select.value = current;
    updateDuelModeUI();
  }

  function selectedMaterialIds() {
    return Array.from(document.querySelectorAll('#duelMaterials input[data-material]:checked')).map(
      (x) => x.dataset.material
    );
  }

  function renderDuelSetup() {
    const resume = (S.kb || []).find((x) => x.is_resume);
    const selected = String(S.config?.library?.resume || 'uploaded');
    const formal = selected !== 'uploaded';
    const hint = $('duelHint');
    if (hint) {
      if (formal) {
        const info = S.library?.selection;
        hint.textContent = '正式简历：' + (info?.resume_name || selected) + '，候选人按题检索项目证据';
      } else {
        hint.textContent = resume
          ? '上传简历：' + resume.name
          : '上传简历：未设置（面试官只能看补充背景或目录）';
      }
    }
    $('duelUploadMaterialsRow')?.classList.toggle('hidden', formal);
    $('duelMaterials')?.classList.toggle('hidden', formal);
    $('duelResumeUploadRow')?.classList.toggle('hidden', formal);
    $('duelPaths')?.classList.toggle('hidden', formal);
    const defaultHint = $('duelDefaultHint');
    if (formal && defaultHint) {
      const scope = S.library?.projects?.find((p) => p.id === S.config.library.project)?.name || '自动选择项目';
      defaultHint.textContent = (hint?.textContent || '') + ' · ' + scope + '。不使用旧上传件及材料目录。';
    }
    const box = $('duelMaterials');
    if (!box) return;
    const docs = formal ? [] : (S.kb || []).filter(
      (x) =>
        x.side === 'candidate' ||
        (x.side !== 'interviewer' && !x.is_resume && !/简历|resume|cv/i.test(x.name))
    );
    if (!docs.length) {
      box.innerHTML = '<div class="empty">还没有项目资料，去「资料」页上传（简历不算候选人材料）</div>';
      S.duel.materialIds = [];
    } else {
      if (!Array.isArray(S.duel.materialIds)) S.duel.materialIds = docs.map((x) => x.id);
      const keep = new Set(S.duel.materialIds);
      box.innerHTML = docs
        .map(
          (x) =>
            '<label class="pick"><input type="checkbox" data-material="' + esc(x.id) + '"' +
            (keep.has(x.id) ? ' checked' : '') + '><span>' + esc(x.name) + '</span>' +
            '<span class="meta">' + (x.chars || 0) + ' 字</span></label>'
        )
        .join('');
    }
    if (!S.duel.scenarios || !S.duel.scenarios.length) loadDuelScenarios();
    const base = S.paths && S.paths.data ? S.paths.data.replace(/[\\/]+$/, '') : 'data';
    const iDir = base + '/cli/interviewer';
    const cDir = base + '/cli/candidate';
    if (!formal && defaultHint) {
      defaultHint.textContent = '也可以直接放文件夹：面试官侧 ' + iDir + '，候选人侧 ' + cDir + '（启动时自动读取）。';
    }
    if ($('duelInterviewerPaths')) $('duelInterviewerPaths').placeholder = iDir;
    if ($('duelCandidatePaths')) $('duelCandidatePaths').placeholder = cDir;
    updateDuelModeUI();
  }

  function splitPathInput(raw) {
    return String(raw || '')
      .split(/[;\n]/)
      .map((x) => x.trim())
      .filter(Boolean);
  }

  function resetDuelChat() {
    S.duel.turns = [];
    S.duel.bubbles.clear();
    const chat = $('duelChat');
    if (chat) chat.innerHTML = '<div class="empty big">面试官正在准备第一个问题…</div>';
    $('duelInputRow').classList.add('hidden');
    $('duelInput').value = '';
    $('duelReport').classList.add('hidden');
  }

  function duelWho(role, actor) {
    const roleLabel = role === 'interviewer' ? '面试官' : '候选人';
    return actor === 'user' ? '我 · ' + roleLabel : roleLabel + ' · AI';
  }

  function ensureDuelBubble(role, round, actor) {
    if (role !== 'interviewer' && role !== 'candidate') return null;
    const key = round + '-' + role;
    if (S.duel.bubbles.has(key)) {
      const existing = S.duel.bubbles.get(key);
      if (actor) {
        existing.actor = actor;
        existing.whoEl.textContent = duelWho(role, actor);
      }
      return existing;
    }
    const chat = $('duelChat');
    if (!chat) return null;
    const empty = chat.querySelector('.empty');
    if (empty) empty.remove();

    const el = document.createElement('div');
    el.className = 'bubble ' + role;
    const who = document.createElement('span');
    who.className = 'who';
    who.textContent = duelWho(role, actor || 'ai');
    const txt = document.createElement('span');
    txt.className = 'txt';
    const cursor = document.createElement('span');
    cursor.className = 'cursor';
    el.appendChild(who);
    el.appendChild(txt);
    el.appendChild(cursor);
    chat.appendChild(el);

    const item = { el, whoEl: who, txt, cursor, text: '', actor: actor || 'ai', pending: false };
    S.duel.bubbles.set(key, item);
    chat.scrollTop = chat.scrollHeight;
    return item;
  }

  function startDuelTurn(role, round) {
    const bubble = ensureDuelBubble(role, round, 'ai');
    if (!bubble) return;
    bubble.pending = true;
    bubble.text = '等待响应…';
    bubble.txt.textContent = bubble.text;
    const chat = $('duelChat');
    if (chat) chat.scrollTop = chat.scrollHeight;
  }

  function clearPendingDuelBubbles() {
    S.duel.bubbles.forEach((bubble, key) => {
      if (bubble.pending) {
        bubble.el.remove();
        S.duel.bubbles.delete(key);
      }
    });
  }

  function appendDuelDelta(role, round, delta) {
    if (!delta) return;
    const bubble = ensureDuelBubble(role, round, 'ai');
    if (!bubble) return;
    if (bubble.pending) {
      bubble.pending = false;
      bubble.text = '';
      bubble.txt.textContent = '';
    }
    bubble.text += delta;
    bubble.txt.textContent = bubble.text;
    const chat = $('duelChat');
    if (chat) chat.scrollTop = chat.scrollHeight;
  }

  function finishDuelBubble(role, round, text, actor) {
    const key = round + '-' + role;
    let bubble = S.duel.bubbles.get(key);
    if (!text) {
      if (bubble) {
        bubble.el.remove();
        S.duel.bubbles.delete(key);
      }
      return;
    }
    if (!bubble) bubble = ensureDuelBubble(role, round, actor || 'ai');
    if (!bubble) return;
    bubble.pending = false;
    bubble.text = text;
    bubble.txt.textContent = text;
    if (actor) {
      bubble.actor = actor;
      bubble.whoEl.textContent = duelWho(role, actor);
    }
    if (bubble.cursor) bubble.cursor.remove();
    setDuelSources(bubble, bubble.sources || []);
    const chat = $('duelChat');
    if (chat) chat.scrollTop = chat.scrollHeight;
  }

  function setDuelSources(bubble, sources) {
    if (!bubble || !bubble.el) return;
    const old = bubble.el.querySelector('.sourceList');
    if (old) old.remove();
    const html = renderSources(sources);
    if (html) {
      const node = document.createElement('div');
      node.innerHTML = html;
      bubble.el.appendChild(node.firstElementChild);
    }
    bubble.sources = Array.isArray(sources) ? sources : [];
  }

  function recordDuelTurn(e) {
    const round = Number(e.round);
    const existing = S.duel.turns.find((t) => t.role === e.role && Number(t.round) === round);
    if (existing) {
      existing.sources = e.sources || existing.sources || [];
      return;
    }
    S.duel.turns.push({
      role: e.role,
      text: e.text || '',
      round,
      actor: e.actor || 'ai',
      ts: e.ts || clock(),
      sources: e.sources || [],
    });
  }

  function handleDuelTurn(e) {
    const bubble = ensureDuelBubble(e.role, e.round, e.actor || 'ai');
    if (bubble) {
      bubble.text = e.text || '';
      bubble.txt.textContent = bubble.text;
      if (bubble.cursor) bubble.cursor.remove();
      setDuelSources(bubble, e.sources || []);
    }
    recordDuelTurn(e);
    updateDuelStatus(S.duel.status);
  }

  function restoreDuel(data) {
    if (!data) return;
    resetDuelChat();
    S.duel.status = data.status || null;
    S.duel.report = data.report || '';
    (data.turns || []).forEach((t) => {
      const bubble = ensureDuelBubble(t.role, t.round, t.actor || 'ai');
      if (bubble) {
        bubble.text = t.text || '';
        bubble.txt.textContent = bubble.text;
        if (bubble.cursor) bubble.cursor.remove();
        setDuelSources(bubble, t.sources || []);
      }
      recordDuelTurn(t);
    });
    if (data.status && data.status.session && data.status.mode && DUEL_MODE_LABEL[data.status.mode]) {
      setDuelMode(data.status.mode);
    }
    if (S.duel.report) showDuelReport(S.duel.report, true);
    updateDuelStatus(S.duel.status);
  }

  function updateDuelStatus(status) {
    if (status?.running && status.session && status.session !== S.duel.status?.session) resetDuelChat();
    if (status) S.duel.status = status;
    const current = S.duel.status || { running: false, phase: 'idle', mode: S.duel.mode };
    const running = !!current.running;
    const awaiting = running && !!current.awaiting_user;

    const startBtn = $('btnDuelStart');
    const stopBtn = $('btnDuelStop');
    const coachBtn = $('btnDuelCoach');
    if (startBtn) startBtn.disabled = running;
    if (stopBtn) stopBtn.disabled = !running;
    if (coachBtn) coachBtn.disabled = running || !S.duel.turns.length;
    document.querySelectorAll('#duelMode button').forEach((b) => {
      b.disabled = running;
    });
    $('duelScenario').disabled = running;

    $('duelInputRow').classList.toggle('hidden', !awaiting);
    $('btnDuelSend').disabled = !awaiting;
    const talking = current.phase === 'discussion' || current.phase === 'discussing';
    $('discussionActions').classList.toggle('hidden', !awaiting || current.mode !== 'candidate');
    $('discussNow').classList.toggle('hidden', talking || !!current.strict_mock);
    $('discussLater').classList.toggle('hidden', talking);
    $('resumeDuel').classList.toggle('hidden', !talking);
    $('strictMock').disabled = running;
    $('autoDiscuss').disabled = running;
    $('discussionLog').classList.toggle('hidden', !talking);
    if (talking) {
      $('discussionLog').innerHTML = discussionHtml(current.discussion || []);
      $('discussionLog').scrollTop = $('discussionLog').scrollHeight;
    }
    if (current.mode === 'candidate') $('duelInput').placeholder = talking ? '反问、补充或提出反例…' : '输入你的回答，Ctrl+Enter 发送';
    if (awaiting) {
      setTimeout(() => {
        try {
          $('duelInput').focus();
        } catch {}
      }, 30);
    }

    const box = $('duelStatus');
    if (!box) return;
    box.classList.toggle('on', running);
    let text;
    if (running) {
      const mode = DUEL_MODE_LABEL[current.mode || S.duel.mode] || '';
      text =
        mode + ' · 第 ' + (current.round || 0) + ' / ' + (current.max_rounds || '?') + ' 轮 · ' +
        (DUEL_PHASE[current.phase] || current.phase || '进行中');
    } else if (current.session) {
      text = '已结束 · ' + current.session;
    } else {
      text = '尚未开始';
    }
    box.innerHTML = '<span class="dot"></span><span>' + esc(text) + '</span>';
  }

  function duelPayload() {
    const mode = S.duel.mode || 'candidate';
    const ids = selectedMaterialIds();
    const extra = $('duelExtra').value.trim();
    const interviewerPaths = splitPathInput($('duelInterviewerPaths').value);
    const candidatePaths = splitPathInput($('duelCandidatePaths').value);

    return {
      mode,
      strict_mock: $('strictMock').checked,
      auto_discuss: mode === 'auto' && $('autoDiscuss').checked,
      scenario: $('duelScenario').value,
      jd: $('duelJd').value.trim(),
      bg: $('duelBg').value.trim(),
      rounds: Number($('duelRounds').value || 6),
      delay: Number($('duelDelay').value || 0),
      coach: $('duelCoach').checked,
      strictness: Number($('duelStrictness').value || 2),
      questions: $('duelQuestions')
        .value.split(/\r?\n/)
        .map((x) => x.trim())
        .filter(Boolean),
      material_ids: ids,
      extra_material: extra,
      interviewer_paths: interviewerPaths,
      candidate_paths: candidatePaths,
      default_dirs: true,
    };
  }

  async function startDuel() {
    const btn = $('btnDuelStart');
    btn.disabled = true;
    const old = btn.textContent;
    btn.textContent = '启动中…';
    const { mode, ...payload } = duelPayload();
    const res = await post('/api/duel/start', {mode, ...payload});
    btn.textContent = old;
    if (!res.ok) {
      btn.disabled = false;
      toast(res.message || '启动失败', 'err', 6000);
      return;
    }
    if (res.session !== S.duel.status?.session) updateDuelStatus({
      running: true,
      mode: res.mode || mode,
      round: 0,
      max_rounds: res.rounds,
      phase: 'ai',
      session: res.session,
      awaiting_user: false,
    });
    toast('对练开始', 'ok');
  }

  function numericWarning(numbers, scope) {
    if (!Array.isArray(numbers) || !numbers.length) return '';
    return '<div class="numericWarning">' + esc(scope) + '待核数字 · ' +
      esc(numbers.slice(0, 12).join('、')) + (numbers.length > 12 ? '…' : '') +
      '<div>随题证据中未找到。请区分已有结果、计算值和拟议参数。</div></div>';
  }

  function discussionHtml(history) {
    const roles = {reviewer: '技术面试官', user: '我', candidate: 'AI 候选人'};
    return history.map(m => '<p><b>' + esc(roles[m.role] || '讨论') + '</b>　' + esc(m.text) + '</p>').join('');
  }

  function addExploration(sid, turns, saved) {
    turns.forEach((t, index) => {
      if (!t.question || !t.answer) return;
      const row = $('review-turn-' + index);
      if (!row) return;
      const last = saved.find(x => x.index === index);
      const panel = document.createElement('details');
      panel.innerHTML = '<summary style="cursor:pointer;color:var(--accent);margin-top:6px"></summary>' +
        '<div class="hintline">另用当前模型讨论，不计入面试评分。保存时整理成待验证假设。</div>' +
        '<div class="exchange"></div><textarea rows="2" maxlength="1200" placeholder="可直接展开，或输入你的反问"></textarea>' +
        '<div class="row"><button class="ghost">展开讨论</button><button class="ghost">整理到改进清单</button></div>' +
        '<div class="hintline" role="status"></div>';
      const [ask, save] = panel.querySelectorAll('button');
      const input = panel.querySelector('textarea');
      const msg = panel.querySelector('[role=status]');
      const update = (entry) => {
        const history = entry?.history || [];
        panel.querySelector('summary').textContent = entry?.state === 'later' ? '已标记 · 稍后聊' :
          history.length ? '技术讨论 · ' + history.length + ' 条发言' : '技术讨论';
        panel.querySelector('.exchange').innerHTML = numericWarning(entry?.unchecked, '讨论') + discussionHtml(history);
        ask.textContent = history.length ? '继续讨论' : '展开讨论';
        save.disabled = !history.length || !!entry?.idea_id;
        msg.textContent = entry?.idea_id ? '已保存到项目改进清单' : '';
      };
      const run = async (action) => {
        ask.disabled = save.disabled = input.disabled = true;
        msg.textContent = '正在处理…';
        const res = await post('/api/sessions/' + encodeURIComponent(sid) + '/explore',
          {index, action, text: input.value});
        ask.disabled = input.disabled = false;
        if (!res.ok) {
          save.disabled = !panel.querySelector('.exchange').childElementCount;
          msg.textContent = res.message || '操作未完成';
          return;
        }
        if (action === 'reply') input.value = '';
        update(res);
        if (res.idea_id) $('ideasPanel').dispatchEvent(new Event('refresh'));
      };
      ask.onclick = () => run('reply');
      save.onclick = () => run('save');
      update(last);
      row.append(panel);
    });
  }

  async function sendDuel(action = 'answer') {
    const input = $('duelInput');
    const text = input.value.trim();
    if (!text && action !== 'resume') {
      toast('先输入内容', 'warn');
      return;
    }
    const btn = $('btnDuelSend');
    btn.disabled = true;
    $('discussionActions').classList.add('hidden');
    const before = S.duel.status;
    const res = await post('/api/duel/turn', { text, action });
    if (!res.ok) {
      toast(res.message || '发送失败', 'err', 6000);
      updateDuelStatus(S.duel.status);
      return;
    }
    if (input.value.trim() === text) input.value = '';
    if (action === 'later') toast('已记下，可在记录页继续讨论', 'ok');
    if (S.duel.status !== before) return;
    if (res.status) updateDuelStatus(res.status);
    else updateDuelStatus({ ...S.duel.status, phase: 'ai', awaiting_user: false });
  }

  async function stopDuel() {
    const res = await post('/api/duel/stop', {});
    if (!res.ok) {
      toast(res.message || '停止失败', 'err');
      return;
    }
    if (res.status) updateDuelStatus(res.status);
    toast('正在停止…', 'ok', 1600);
  }

  async function coachDuel() {
    const btn = $('btnDuelCoach');
    btn.disabled = true;
    const old = btn.textContent;
    btn.textContent = '复盘中…';
    const res = await post('/api/duel/coach', {});
    btn.textContent = old;
    if (!res.ok) {
      toast(res.message || '复盘失败', 'err', 6000);
      updateDuelStatus(S.duel.status);
      return;
    }
    showDuelReport(res.markdown);
    updateDuelStatus(S.duel.status);
  }

  function showDuelReport(markdown, silent) {
    if (!markdown) return;
    S.duel.report = markdown;
    const box = $('duelReport');
    if (!box) return;
    box.classList.remove('hidden');
    box.textContent = markdown;
    if (!silent) {
      box.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
      toast('教练复盘已生成', 'ok');
    }
  }

  // ---------------- 资料 ----------------
  function bindKb() {
    $('btnUpload').onclick = () => $('fileInput').click();
    $('fileInput').onchange = uploadFiles;
    $('btnClearKb').onclick = clearKb;
    $('btnSaveLibrary').onclick = saveLibrarySelection;
    $('btnLibrarySearch').onclick = searchLibrary;
    for (const id of ['libraryResume', 'libraryProject']) {
      $(id).onchange = () => {
        $('libraryResults').replaceChildren();
        $('libraryProject').disabled = $('libraryResume').value === 'uploaded';
      };
    }
    $('libraryQuery').addEventListener('keydown', (e) => {
      if (e.key === 'Enter') searchLibrary();
    });

    $('kbList').addEventListener('click', async (e) => {
      const btn = e.target.closest('button[data-act]');
      if (!btn) return;
      const id = btn.dataset.id;
      const act = btn.dataset.act;
      if (act === 'preview') {
        const res = await req('/api/kb/' + encodeURIComponent(id) + '/preview');
        if (!res.ok) return toast(res.message || '预览失败', 'err');
        const item = S.kb.find((x) => x.id === id);
        showModal(item ? item.name : '资料预览', res.text);
      } else if (act === 'resume') {
        const res = await post('/api/kb/' + encodeURIComponent(id) + '/resume', {});
        if (!res.ok) return toast(res.message || '设置失败', 'err');
        S.kb = res.items;
        renderKB();
        updateMockHint();
        toast(res.message || '已设为简历', 'ok');
      } else if (act === 'delete') {
        const item = S.kb.find((x) => x.id === id);
        if (!confirm('删除资料「' + (item ? item.name : id) + '」？此操作不可恢复。')) return;
        const res = await del('/api/kb/' + encodeURIComponent(id));
        if (!res.ok) return toast(res.message || '删除失败', 'err');
        S.kb = res.items;
        S.duel.materialIds = (S.duel.materialIds || []).filter((x) => x !== id);
        renderKB();
        updateMockHint();
        renderDuelSetup();
        toast(res.message || '已删除', 'ok');
      }
    });
  }

  function renderLibraryPanel() {
    const status = S.library || {};
    const resumeSelect = $('libraryResume');
    const projectSelect = $('libraryProject');
    if (!resumeSelect || !projectSelect) return;
    const configured = S.config?.library || {};
    const wantedResume = resumeSelect.value || String(configured.resume || 'uploaded');
    const wantedProject = projectSelect.options.length ? projectSelect.value : String(configured.project || '');
    const resumes = Array.isArray(status.resumes) ? status.resumes : [];
    const projects = Array.isArray(status.projects) ? status.projects : [];
    resumeSelect.innerHTML = '<option value="uploaded">上传资料库（兼容模式）</option>' + resumes.map((item) =>
      '<option value="' + esc(item.id) + '">' + esc(({embodied:'具身智能',posttraining:'大模型后训练'})[item.id] || item.name) + '</option>'
    ).join('');
    projectSelect.innerHTML = '<option value="">自动选择项目</option>' + projects.map((item) =>
      '<option value="' + esc(item.id) + '">' + esc(item.id === 'embodied' ? '具身项目' : item.name) +
      ' · ' + (item.files || 0) + ' 份</option>'
    ).join('');
    if ([...resumeSelect.options].some((option) => option.value === wantedResume)) resumeSelect.value = wantedResume;
    if ([...projectSelect.options].some((option) => option.value === wantedProject)) projectSelect.value = wantedProject;

    projectSelect.disabled = resumeSelect.value === 'uploaded';
    const summary = $('libraryStatus');
    const warnings = Array.isArray(status.warnings) ? status.warnings : [];
    const parts = [
      ({ hybrid: '混合检索', bm25: '关键词检索' }[status.mode] || '资料库未连接') + ' · ' + (status.chunks || 0) + ' 个检索片段',
      resumes.length + ' 份正式简历',
      projects.length + ' 个项目',
    ];
    summary.textContent = parts.join(' · ') + (warnings.length ? ' · ' + warnings.join('；') : '');
    summary.classList.toggle('warn', warnings.length > 0 || !status.mode || status.mode === 'unavailable');
    const usage = status.usage || {};
    const usageEl = $('libraryUsage');
    if (usageEl) {
      usageEl.textContent = Number(usage.reported_requests || 0) > 0
        ? '已计量请求 ' + usage.reported_requests + ' · 输入 ' + (usage.prompt_tokens || 0) + ' tokens · 输出 ' + (usage.completion_tokens || 0) + ' tokens'
        : '';
    }
  }

  async function saveLibrarySelection() {
    const res = await post('/api/config', {
      library: {
        resume: $('libraryResume').value,
        project: $('libraryProject').value,
      },
    });
    if (!res.ok) return toast(res.message || '保存资料源失败', 'err', 5000);
    if (res.config) S.config = res.config;
    const status = await req('/api/library');
    if (status && status.projects) S.library = status;
    renderLibraryPanel();
    updateMockHint();
    renderDuelSetup();
    $('libraryResults').replaceChildren();
  }

  async function searchLibrary() {
    const query = $('libraryQuery').value.trim();
    if (!query) return toast('请输入检索问题', 'warn');
    if ($('libraryResume').value !== S.config?.library?.resume) return toast('请先保存简历来源，再预览检索', 'warn');
    const btn = $('btnLibrarySearch');
    btn.disabled = true;
    const old = btn.textContent;
    btn.textContent = '检索中…';
    const res = await post('/api/library/search', {
      query,
      project: $('libraryProject').value,
      k: 4,
    });
    btn.disabled = false;
    btn.textContent = old;
    if (!res.ok) return toast(res.message || '检索失败', 'err', 5000);
    if (res.status) S.library = res.status;
    const box = $('libraryResults');
    box.innerHTML = renderSources(res.sources || []) || '<div class="empty">没有找到相关片段</div>';
    const details = box.querySelector('details');
    if (details) details.open = true;
    renderLibraryPanel();
  }


  async function clearKb() {
    if (!S.kb.length) {
      toast('资料库已经是空的', 'warn', 1800);
      return;
    }
    if (!confirm('删除全部 ' + S.kb.length + ' 份资料？上传文件和索引都会被删除，不可恢复（历史面试记录不受影响）。')) {
      return;
    }
    const res = await del('/api/kb');
    if (!res.ok) {
      toast(res.message || '清空失败', 'err', 5000);
      return;
    }
    S.kb = [];
    S.duel.materialIds = [];
    renderKB();
    updateMockHint();
    renderDuelSetup();
    toast(res.message || '已清空全部资料', 'ok');
  }

  async function uploadFiles(e) {
    const files = Array.from(e.target.files || []);
    e.target.value = '';
    for (const file of files) {
      const fd = new FormData();
      fd.append('file', file);
      const res = await req('/api/kb/upload', { method: 'POST', body: fd });
      if (!res.ok) {
        toast((file.name || '文件') + '：' + (res.message || '导入失败'), 'err', 6000);
        continue;
      }
      S.kb = res.items;
      renderKB();
      updateMockHint();
      toast(res.message, 'ok');
    }
  }

  function renderKB() {
    renderLibraryPanel();
    const box = $('kbList');
    if (!box) return;
    if (!S.kb.length) {
      box.innerHTML = '<div class="empty big">暂无手动上传的文件。使用共享知识库时无需上传。</div>';
      return;
    }
    box.innerHTML = S.kb
      .map((item) => {
        const size = item.size ? (item.size / 1024).toFixed(0) + ' KB' : '';
        return (
          '<div class="kbItem"><div class="info">' +
          '<div class="name" title="' + esc(item.name) + '">' + esc(item.name) +
          (item.is_resume ? '<span class="resumeBadge">简历</span>' : '') +
          '</div><div class="meta">' + esc(size) + ' · ' + (item.chars || 0) + ' 字 · ' + esc(item.uploaded_at || '') + '</div></div>' +
          '<div class="ops">' +
          '<button data-act="preview" data-id="' + esc(item.id) + '">预览</button>' +
          (item.is_resume ? '' : '<button data-act="resume" data-id="' + esc(item.id) + '">设为简历</button>') +
          '<button class="del" data-act="delete" data-id="' + esc(item.id) + '">删除</button>' +
          '</div></div>'
        );
      })
      .join('');
  }

  // ---------------- 记录 ----------------
  function bindLogs() {
    $('btnRefreshSessions').onclick = loadSessions;
    $('btnExportAll').onclick = exportAllSessions;
    $('sessionList').addEventListener('click', (e) => {
      const item = e.target.closest('.sessionItem');
      if (item) viewSession(item.dataset.id);
    });
  }

  async function loadSessions() {
    const res = await req('/api/sessions');
    S.sessions = res.items || [];
    renderSessions();
  }

  function renderSessions() {
    const box = $('sessionList');
    if (!box) return;
    if (!S.sessions.length) {
      box.innerHTML = '<div class="empty big">还没有记录。开始一次面试或练习后，录音与问答会自动保存在这里。</div>';
      return;
    }
    box.innerHTML = S.sessions
      .map((s) => {
        const mode = s.mode === 'mock'
          ? '<span class="mode mock">练习</span>'
          : s.mode === 'duel'
            ? '<span class="mode duel">对练</span>'
            : '<span class="mode">实时</span>';
        const stat = s.mode === 'mock'
          ? (s.mock || 0) + ' 题 / ' + (s.qa || 0) + ' 问答'
          : s.mode === 'duel'
            ? (s.duel || 0) + ' 轮对话'
            : (s.turns || 0) + ' 段 / ' + (s.qa || 0) + ' 问答';
        return (
          '<div class="sessionItem" data-id="' + esc(s.id) + '">' + mode +
          '<span>' + esc(s.started_at || s.id) + '</span>' +
          '<span class="meta">' + stat + '</span></div>'
        );
      })
      .join('');
  }


  async function exportAllSessions() {
    const btn = $('btnExportAll');
    btn.disabled = true;
    const old = btn.textContent;
    btn.textContent = '导出中…';
    const res = await post('/api/sessions/export-all', {});
    btn.disabled = false;
    btn.textContent = old;
    if (!res.ok) {
      toast(res.message || '导出失败', 'err', 6000);
      return;
    }
    const box = $('exportResult');
    const batch = res.batch || '';
    const fileUrl = (name) =>
      '/api/sessions/exports/' + encodeURIComponent(batch) + '/' + encodeURIComponent(name);
    const files = [res.index_name || '00-索引.md'].concat(res.files || []);
    box.innerHTML =
      '<div class="exportHead">已导出 ' + res.count + ' 份到 <span class="path">' + esc(res.dir) +
      '</span> <button id="btnOpenExport" class="mini">打开文件夹</button></div>' +
      '<div class="exportFiles">' +
      files.map((name) => '<a href="' + fileUrl(name) + '">' + esc(name) + '</a>').join('') +
      '</div>' +
      (res.count === 0 ? '<div class="hintline">还没有面试记录</div>' : '');
    const openBtn = $('btnOpenExport');
    if (openBtn) {
      openBtn.onclick = async () => {
        const r = await post('/api/sessions/open-export-folder', { batch });
        if (!r.ok) toast(r.message || '打开文件夹失败', 'err', 5000);
      };
    }
    toast('已导出 ' + res.count + ' 份面试记录', 'ok', 4000);
  }

  function bindIdeas() {
    const panel = $('ideasPanel'), body = $('ideasBody');
    if (!panel || !body || panel.dataset.bound) return;
    panel.dataset.bound = '1';
    const PROJS = [['trainlab', 'Train-Lab'], ['backend', 'Backend'], ['embodied', '具身智能']];
    const ROLES = { user: '我', reviewer: '面试官', candidate: '候选人' };
    const FIELDS = [['objection', '核心质疑'], ['experiment', '验证实验'], ['criterion', '判定标准'], ['revisit', '复查时机'], ['question', '延伸追问'], ['related', '关联内容']];
    let loading = false;
    const fmt = (v) => Array.isArray(v) ? v.filter(Boolean).join('；') : (v == null ? '' : String(v));
    const errOf = (r, e) => (r && r.message) || (e && e.message) || '操作失败，请稍后重试';
    const showHist = (box, list, flags) => {
      box.style.display = 'block';
      box.innerHTML = numericWarning(flags, '讨论') + (Array.isArray(list) && list.length
        ? list.map((m) => `<div style="margin:4px 0;word-break:break-word"><b>${esc(ROLES[m.role] || m.role || '记录')}：</b>${esc(m.text || '')}</div>`).join('')
        : '<div class="hintline">暂无讨论记录</div>');
    };
    function buildCard(item) {
      const det = document.createElement('details'), sum = document.createElement('summary'), wrap = document.createElement('div');
      det.style.cssText = 'border:1px solid #2b3240;border-radius:8px;padding:6px 8px;margin:6px 0;background:#141821;max-width:100%;box-sizing:border-box';
      sum.style.cssText = 'cursor:pointer;display:flex;flex-wrap:wrap;gap:6px;align-items:center;font-size:13px;word-break:break-word';
      wrap.style.cssText = 'margin-top:8px;display:flex;flex-direction:column;gap:6px;font-size:12px';
      const setHead = () => {
        const def = item.state === 'deferred';
        sum.innerHTML = `<span style="flex:1;min-width:140px;font-weight:600">${esc(item.topic || '未命名改进')}</span>${item.project ? `<span class="hintline">${esc(item.project)}</span>` : ''}<span style="font-size:11px;padding:1px 6px;border-radius:99px;background:${def ? '#3a3222' : '#1d352a'}">${def ? '已暂缓' : '待跟进'}</span>`;
      };
      setHead(); det.append(sum, wrap);
      det.addEventListener('toggle', () => {
        if (!det.open || det.dataset.ready) return;
        det.dataset.ready = '1';
        const id = encodeURIComponent(item.id ?? '');
        const rows = FIELDS.map(([k, l]) => { const v = fmt(item[k]).trim(); return v ? `<div style="word-break:break-word"><span class="hintline">${esc(l)}：</span>${esc(v)}</div>` : ''; }).join('');
        const opts = PROJS.map(([v, l]) => `<option value="${esc(v)}"${item.project === v ? ' selected' : ''}>${esc(l)}</option>`).join('');
        wrap.innerHTML = '<div class="row" style="gap:6px;flex-wrap:wrap;align-items:center"><span style="font-size:11px;padding:2px 6px;border-radius:4px;background:#3a2b18;color:#f5c27a">假设待验证</span></div>'
          + rows + '<div class="row" data-r="orig" style="gap:4px;flex-wrap:wrap"></div><div data-r="meth"></div>'
          + '<div class="row" style="gap:6px;flex-wrap:wrap;align-items:center"><button type="button" class="ghost" data-a="hist">历史讨论</button>'
          + `<select data-r="proj" style="max-width:120px;background:#0e121a;color:#e6edf7;border:1px solid #2b3240;border-radius:6px;padding:4px 6px">${opts}</select>`
          + `<button type="button" class="ghost" data-a="study">加入复习</button><button type="button" class="ghost" data-a="state">${item.state === 'deferred' ? '恢复跟进' : '暂缓'}</button></div>`
          + '<div class="miniLog" data-r="log" style="display:none;max-height:200px;overflow:auto"></div>'
          + '<textarea data-r="inp" rows="2" placeholder="输入追问或补充想法，继续讨论..." style="width:100%;box-sizing:border-box;background:#0e121a;color:#e6edf7;border:1px solid #2b3240;border-radius:6px;padding:6px;resize:vertical"></textarea>'
          + '<div class="row" style="gap:6px;flex-wrap:wrap;align-items:center;justify-content:space-between"><span class="hintline" data-r="msg" style="word-break:break-word"></span><button type="button" class="primary" data-a="reply">继续讨论</button></div>';
        const q = (s) => wrap.querySelector(s), orig = q('[data-r="orig"]'), log = q('[data-r="log"]'), msg = q('[data-r="msg"]');
        const setMsg = (t, err) => { msg.textContent = t || ''; msg.style.color = err ? '#f87171' : ''; };
        (item.origins || []).forEach((o, i) => {
          if (!o || o.sid == null || o.sid === '') return;
          const b = Object.assign(document.createElement('button'), { type: 'button', className: 'ghost', textContent: `来源 #${o.index != null ? o.index : i + 1}`, title: `查看会话 ${o.sid}` });
          b.onclick = () => { if (typeof viewSession === 'function') viewSession(o.sid); };
          orig.appendChild(b);
        });
        if (!orig.children.length) orig.remove();
        if (typeof bindMethods === 'function') bindMethods(q('[data-r="meth"]'), item);
        const run = async (btn, fn) => {
          if (!btn || btn.disabled) return;
          btn.disabled = true; setMsg('');
          try { await fn(btn); } catch (e) { setMsg(errOf(null, e), true); } finally { btn.disabled = false; }
        };
        q('[data-a="hist"]').onclick = (e) => run(e.currentTarget, async () => {
          const r = await req(`/api/ideas/${id}`);
          if (!r || !r.ok) return setMsg(errOf(r), true);
          showHist(log, r.history, r.unchecked);
        });
        q('[data-a="reply"]').onclick = (e) => run(e.currentTarget, async () => {
          const inp = q('[data-r="inp"]'), text = inp.value.trim();
          if (!text) return setMsg('请先输入讨论内容', true);
          const r = await post(`/api/ideas/${id}/reply`, { text });
          if (!r || !r.ok) return setMsg(errOf(r), true);
          inp.value = ''; showHist(log, r.history, r.unchecked); setMsg('已更新讨论');
        });
        q('[data-a="study"]').onclick = (e) => run(e.currentTarget, async () => {
          const r = await post(`/api/ideas/${id}/study`, { project: q('[data-r="proj"]').value });
          if (!r || !r.ok) return setMsg(errOf(r), true);
          setMsg(r.message || '已加入复习');
        });
        q('[data-a="state"]').onclick = (e) => run(e.currentTarget, async (btn) => {
          const next = item.state === 'deferred' ? 'open' : 'deferred';
          const r = await post(`/api/ideas/${id}/state`, { state: next });
          if (!r || !r.ok) return setMsg(errOf(r), true);
          item.state = next; setHead();
          btn.textContent = next === 'deferred' ? '恢复跟进' : '暂缓';
          setMsg(next === 'deferred' ? '已标记暂缓' : '已恢复跟进');
        });
      });
      return det;
    }
    async function load() {
      if (loading) return;
      loading = true;
      body.innerHTML = '<div class="hintline">正在加载项目改进...</div>';
      try {
        const r = await req('/api/ideas');
        if (!r || !r.ok) { body.innerHTML = `<div class="hintline" style="color:#f87171">${esc(errOf(r))}</div>`; return; }
        const items = Array.isArray(r.items) ? r.items : [];
        if (!items.length) { body.innerHTML = '<div class="hintline">暂无项目改进记录</div>'; return; }
        body.replaceChildren(...items.map(buildCard));
      } catch (e) { body.innerHTML = `<div class="hintline" style="color:#f87171">${esc(errOf(null, e))}</div>`; }
      finally { loading = false; }
    }
    panel.addEventListener('toggle', () => { if (panel.open) load(); });
    panel.addEventListener('refresh', () => { if (panel.open) load(); });
    window.addEventListener('ideas:refresh', load);
    if (panel.open) load();
  }

  function bindMethods(container, item) {
    if (!container) return;
    const TOPICS = [
      ['resampling', '大模型强化学习采样'], ['alignment', '偏好优化'],
      ['robot', '机器人模仿学习'], ['memory', '智能体记忆检索'],
    ];
    const proj = String(item && item.project || '').toLowerCase();
    const def = /embodied|robot/.test(proj) ? 'robot'
      : /memory|agent/.test(proj) ? 'memory'
      : /align|pref|dpo|rlhf/.test(proj) ? 'alignment' : 'resampling';
    const safeUrl = (u) => {
      try {
        const p = new URL(String(u || '').trim());
        return p.protocol === 'https:' && p.hostname === 'arxiv.org' && !p.port && !p.username && !p.password &&
          !p.search && !p.hash && /^\/abs\/[\w.-]+(?:\/[\w.-]+)?$/.test(p.pathname) ? `https://arxiv.org${p.pathname}` : '';
      } catch { return ''; }
    };
    container.innerHTML = `<details style="margin-top:6px"><summary style="cursor:pointer;font-size:12px">看看近期方法</summary>` +
      `<div style="margin-top:6px"><div class="row" style="gap:6px">` +
      `<select class="m-topic" style="flex:1;min-width:0">${TOPICS.map(([v, l]) => `<option value="${esc(v)}"${v === def ? ' selected' : ''}>${esc(l)}</option>`).join('')}</select>` +
      `<button type="button" class="primary m-find">查找论文</button></div>` +
      `<div class="hintline">仅向 arXiv 发送固定英文技术词，分析时调用当前模型处理公开摘要。</div>` +
      `<div class="m-res" style="margin-top:6px;font-size:12px;word-break:break-word"></div>` +
      `<div class="m-assess" style="margin-top:6px;font-size:12px;word-break:break-word"></div></div></details>`;
    const $ = (s) => container.querySelector(s);
    const sel = $('.m-topic'), findBtn = $('.m-find'), resBox = $('.m-res'), assessBox = $('.m-assess');
    let sSeq = 0, aSeq = 0, finding = false, assessing = false, current = null;
    const validTopic = (t) => TOPICS.some(([v]) => v === t) ? t : 'resampling';
    sel.addEventListener('change', () => {
      sSeq++; aSeq++; finding = false; assessing = false; current = null;
      findBtn.disabled = false; resBox.innerHTML = ''; assessBox.innerHTML = '';
    });
    findBtn.addEventListener('click', async () => {
      if (finding) return;
      const topic = validTopic(sel.value), id = ++sSeq;
      aSeq++; finding = true; assessing = false; current = null;
      findBtn.disabled = true; assessBox.innerHTML = '';
      resBox.innerHTML = `<div class="hintline">正在查找公开论文…</div>`;
      try {
        const r = await post('/api/methods', { topic });
        if (id !== sSeq) return;
        if (!r || !r.ok) { resBox.innerHTML = `<div class="hintline">${esc(r && r.message || '查找失败，请重试')}</div>`; return; }
        const q = r.query ? `<div class="hintline">检索词：${esc(r.query)}</div>` : '';
        const url = safeUrl(r.url);
        if (r.status !== 'found' || !url) {
          const msg = r.status === 'pending' ? (r.message || '暂未找到匹配论文（待更新），可稍后重试。') : '未返回有效 arXiv 链接，请重试。';
          resBox.innerHTML = `<div class="hintline">${esc(msg)}</div>${q}`; return;
        }
        current = { topic, url };
        resBox.innerHTML = `<div style="font-weight:600">${esc(r.title || '未命名论文')}</div>` +
          `<div class="hintline">${esc(r.date || '')}${r.date ? ' · ' : ''}<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">${esc(url)}</a></div>` +
          `<div style="margin-top:4px;white-space:pre-wrap">${esc(r.abstract || '')}</div>${q}` +
          `<div class="row" style="margin-top:6px"><button type="button" class="ghost m-eval">评估迁移成本</button></div>`;
        const evalBtn = resBox.querySelector('.m-eval');
        evalBtn.addEventListener('click', async () => {
          if (assessing || !current) return;
          const aid = ++aSeq, payload = { topic: current.topic, url: current.url };
          assessing = true; evalBtn.disabled = true;
          assessBox.innerHTML = `<div class="hintline">正在评估迁移成本…</div>`;
          try {
            const a = await post('/api/methods/assess', payload);
            if (aid !== aSeq) return;
            if (!a || !a.ok) { assessBox.innerHTML = `<div class="hintline">${esc(a && a.message || '评估失败，请重试')}</div>`; return; }
            assessBox.innerHTML = `<div class="hintline">模型分析（未验证）</div><div style="white-space:pre-wrap;margin-top:4px">${esc(a.assessment || '')}</div>`;
          } catch (e) {
            if (aid === aSeq) assessBox.innerHTML = `<div class="hintline">${esc(e && e.message || '评估失败，请重试')}</div>`;
          } finally { if (aid === aSeq) { assessing = false; evalBtn.disabled = false; } }
        });
      } catch (e) {
        if (id === sSeq) resBox.innerHTML = `<div class="hintline">${esc(e && e.message || '查找失败，请重试')}</div>`;
      } finally { if (id === sSeq) { finding = false; findBtn.disabled = false; } }
    });
  }

  function bindBatch() {
    const host = $('batchControls');
    if (!host) return;
    const L = { idle: '空闲', running: '进行中', pausing: '暂停中', paused: '已暂停', stopped: '已停止', done: '已完成', failed: '已失败' };
    let st = { state: 'idle', position: 0, sessions: [], error: '', summary: [] }, busy = false, timer = null, seq = 0, lastSum = '';
    host.innerHTML =
      '<div class="row"><button type="button" class="primary" data-act="start">三场连练</button><button type="button" class="ghost" data-act="pause">暂停</button><button type="button" class="ghost" data-act="resume">继续</button><button type="button" class="ghost" data-act="stop">停止</button></div>' +
      '<div class="hintline"></div><details class="miniLog" hidden><summary></summary><div></div></details>';
    const [bStart, bPause, bResume, bStop] = ['start', 'pause', 'resume', 'stop'].map(a => host.querySelector('[data-act="' + a + '"]'));
    const hint = host.querySelector('.hintline'), det = host.querySelector('details.miniLog');
    const sumTitle = det.querySelector('summary'), sumBody = det.querySelector('div');
    const stopPoll = () => { if (timer) { clearTimeout(timer); timer = null; } };
    const syncPoll = s => { stopPoll(); if (s === 'running' || s === 'pausing') timer = setTimeout(poll, 2000); };
    function render() {
      const s = st.state || 'idle', active = s === 'running' || s === 'pausing';
      bStart.disabled = busy || active || s === 'paused';
      bPause.disabled = busy || s !== 'running';
      bResume.disabled = busy || s !== 'paused';
      bStop.disabled = busy || (!active && s !== 'paused');
      const base = s === 'idle' ? '三场自动连练 · 使用当前模型' : (L[s] || s) + ' · 进度 ' + (st.position || 0) + '/3';
      hint.textContent = st.error ? base + ' · ' + st.error : base;
      const items = Array.isArray(st.summary) ? st.summary : [], sess = (Array.isArray(st.sessions) ? st.sessions : []).map(String);
      det.hidden = !items.length && s === 'idle';
      sumTitle.textContent = '合并题目 (' + items.length + ')';
      const key = JSON.stringify([sess, items]);
      if (key === lastSum) return;
      lastSum = key;
      sumBody.innerHTML = items.length ? items.map((it, i) => {
        const origs = (Array.isArray(it.origins) ? it.origins : []).map(o => {
          const sid = String(o.sid ?? ''), si = sess.indexOf(sid);
          const lbl = (si >= 0 ? '场' + (si + 1) : (sid || '?')) + '#' + (o.index ?? '');
          return '<button type="button" class="ghost" data-sid="' + esc(sid) + '" data-index="' + Number(o.index) + '">' + esc(lbl) + '</button>';
        }).join(' ');
        return '<div><div>' + esc((i + 1) + '. ' + (it.question || '')) + '</div><div>' + (it.suggestions || []).map(esc).join('<br>') + '</div><div class="row">' + origs + '</div></div>';
      }).join('') : '<div class="hintline">暂无合并题目</div>';
    }
    function apply(d) {
      if (!d) return;
      const prev = st.state;
      if (d.state) st = d;
      if (d.ok === false || (d.state === 'failed' && prev !== 'failed' && d.error)) toast(d.message || d.error || '操作失败', 'err');
      render();
      syncPoll(st.state);
    }
    async function poll() {
      timer = null;
      const id = ++seq;
      try { const d = await req('/api/batch'); if (id === seq) apply(d); }
      catch (e) { if (id === seq) { toast((e && e.message) || '状态获取失败', 'err'); syncPoll(st.state); } }
    }
    async function act(path, body) {
      if (busy) return;
      busy = true; stopPoll(); render();
      const id = ++seq;
      try { const d = await post(path, body); if (id === seq) apply(d); }
      catch (e) { toast((e && e.message) || '请求失败', 'err'); syncPoll(st.state); }
      finally { busy = false; render(); }
    }
    host.querySelector('.row').addEventListener('click', e => {
      const b = e.target.closest('button[data-act]');
      if (!b || b.disabled || busy) return;
      if (b.dataset.act === 'start') {
        if (!confirm('将调用当前模型发起额外请求，连续进行3场自动模拟，确认开始？')) return;
        return act('/api/batch/start', Object.assign({}, duelPayload() || {}, { mode: 'auto' }));
      }
      act('/api/batch/' + b.dataset.act, {});
    });
    sumBody.addEventListener('click', async e => {
      const b = e.target.closest('button[data-sid]');
      if (!b || !b.dataset.sid) return;
      showTab('logs');
      await viewSession(b.dataset.sid);
      $('review-turn-' + b.dataset.index)?.scrollIntoView({block: 'nearest'});
    });
    render(); poll();
  }

  function bindResumeDraft() {
    const panel = document.getElementById("resumePanel"), root = document.getElementById("resumeDraft");
    if (!panel || !root || root.dataset.bound) return;
    root.dataset.bound = "1";
    root.innerHTML = [
      '<div class="hintline">仅生成副本。请从正式知识库选择已核实的记录，排除项目计划、待验证假设和 AI 回答。</div>',
      '<div class="row"><select data-k="dir"><option value="embodied">具身</option><option value="posttraining">后训练</option></select><button type="button" class="ghost" data-k="reload">刷新</button><button type="button" class="ghost" data-k="cancel">随时放弃</button></div>',
      '<div class="row"><select data-k="line" style="width:100%"></select></div>',
      '<div class="row"><select data-k="proj"><option value="backend">backend</option><option value="trainlab">trainlab</option><option value="embodied">embodied</option></select><input type="text" data-k="q" placeholder="检索正式知识库" style="flex:1;min-width:0"><button type="button" class="ghost" data-k="search">检索</button></div>',
      '<div class="row"><select data-k="fact" style="width:100%"></select></div><div class="miniLog" data-k="excerpt" style="white-space:pre-wrap" hidden></div>',
      '<div class="row"><button type="button" class="ghost" data-k="useFact">使用证据原句</button><span class="hintline">替换整条正文，保留小标题。请核对贡献、取舍和结果。</span></div>',
      '<div class="row"><textarea data-k="txt" rows="3" maxlength="300" placeholder="可编辑纯文本替换句" style="width:100%;box-sizing:border-box"></textarea></div>',
      '<label class="row" style="gap:6px;align-items:center"><input type="checkbox" data-k="confirm"><span>已核实个人贡献、指标与证据一致</span></label>',
      '<div class="row"><button type="button" class="primary" data-k="preview">生成副本预览</button><span class="hintline" data-k="status"></span></div>',
      '<div class="hintline" data-k="meta"></div><pre class="miniLog" data-k="diff" style="white-space:pre-wrap;margin:4px 0" hidden></pre><div class="row" data-k="dl"></div>'
    ].join("");
    const $ = (k) => root.querySelector('[data-k="' + k + '"]');
    const dirSel = $("dir"), lineSel = $("line"), projSel = $("proj"), qInput = $("q"), factSel = $("fact");
    const excerptEl = $("excerpt"), useFactBtn = $("useFact"), txt = $("txt"), confirmChk = $("confirm");
    const previewBtn = $("preview"), statusEl = $("status"), metaEl = $("meta"), diffEl = $("diff"), dlEl = $("dl");
    let version = "", loaded = false, lines = [], facts = [], lineSeq = 0, factSeq = 0, prevSeq = 0;
    const curLine = () => (lineSel.value === "" ? null : lines[Number(lineSel.value)] || null);
    const curFact = () => (factSel.value === "" ? null : facts[Number(factSel.value)] || null);
    const clearPreview = () => { prevSeq++; metaEl.textContent = ""; diffEl.innerHTML = ""; diffEl.hidden = true; dlEl.textContent = ""; };
    const sync = () => { useFactBtn.disabled = !curFact(); previewBtn.disabled = !(curLine() && curFact() && txt.value.trim() && confirmChk.checked); };
    const invalidate = () => { statusEl.textContent = ""; confirmChk.checked = false; clearPreview(); sync(); };
    const firstSentence = (raw) => {
      const rows = String(raw || "").split(/\r?\n/).map((s) => s.trim()).filter(Boolean);
      if (!rows.length) return "";
      const skip = /^#+\s|^[【\[].+[】\]]$|^[^。！？.!?]{1,24}[：:]$/;
      const pick = rows.find((s) => !skip.test(s)) || rows[0];
      const clean = pick.replace(/^(?:(?:[-*•>]+|\d+[.)、]|\[[^\]]*\]|#+)[\s\t]*)+/, "").trim();
      const m = clean.match(/^.+?(?:[。！？!?]|\.(?=\s|$))/);
      return (m ? m[0] : clean).trim();
    };
    const fillSel = (sel, items, empty, label) => {
      sel.textContent = "";
      (items.length ? items : [null]).forEach((it, i) => {
        const o = document.createElement("option"); o.value = it ? String(i) : ""; o.textContent = it ? label(it) : empty; sel.appendChild(o);
      });
    };
    const showExcerpt = () => {
      const f = curFact(); excerptEl.hidden = !f;
      excerptEl.textContent = f ? "[" + [f.source, f.section, f.line != null ? "L" + f.line : ""].filter(Boolean).join(" / ") + "]\n" + (f.text || "") : "";
    };
    const loadLines = async () => {
      const seq = ++lineSeq; invalidate(); lines = []; txt.value = "";
      fillSel(lineSel, [], "加载中...", () => ""); statusEl.textContent = "加载简历条目...";
      try {
        const r = await req("/api/resume/lines?direction=" + encodeURIComponent(dirSel.value));
        if (seq !== lineSeq) return;
        if (!r || !r.ok) throw new Error((r && (r.message || r.error)) || "加载失败");
        version = r.version;
        lines = Array.isArray(r.items) ? r.items : [];
        fillSel(lineSel, lines, "暂无条目", (it) => "L" + it.line + " " + (it.title || it.text || "").slice(0, 32));
        txt.value = curLine() ? (curLine().text || "") : "";
        statusEl.textContent = lines.length ? "已加载 " + lines.length + " 条" : "无条目";
      } catch (e) {
        if (seq !== lineSeq) return;
        loaded = false; fillSel(lineSel, [], "加载失败", () => ""); statusEl.textContent = e.message || "加载失败";
      }
      sync();
    };
    const searchFacts = async () => {
      const q = qInput.value.trim();
      if (!q) { statusEl.textContent = "请输入检索词"; return; }
      const seq = ++factSeq; invalidate(); facts = [];
      fillSel(factSel, [], "检索中...", () => ""); showExcerpt(); statusEl.textContent = "检索正式证据...";
      try {
        const r = await post("/api/resume/facts", { query: q, project: projSel.value });
        if (seq !== factSeq) return;
        if (!r || !r.ok) throw new Error((r && (r.message || r.error)) || "检索失败");
        facts = Array.isArray(r.items) ? r.items : [];
        fillSel(factSel, facts, "无匹配证据", (it) => [it.source, it.section, it.line != null ? "L" + it.line : ""].filter(Boolean).join(" · "));
        showExcerpt(); statusEl.textContent = facts.length ? "找到 " + facts.length + " 条证据" : "无匹配证据";
      } catch (e) {
        if (seq !== factSeq) return;
        fillSel(factSel, [], "检索失败", () => ""); statusEl.textContent = e.message || "检索失败";
      }
      sync();
    };
    const runPreview = async () => {
      const it = curLine(), f = curFact(), rep = txt.value.trim();
      if (!it || !f || !rep || !confirmChk.checked) return;
      clearPreview(); const seq = ++prevSeq; previewBtn.disabled = true; statusEl.textContent = "生成副本预览...";
      try {
        const r = await post("/api/resume/preview", { direction: dirSel.value, line: Number(it.line), replacement: rep, fact_id: f.id, confirmed: true, version });
        if (seq !== prevSeq) return;
        if (!r || !r.ok) throw new Error((r && (r.message || r.error)) || "预览失败");
        diffEl.innerHTML = esc(String(r.diff || "(无差异)")); diffEl.hidden = false;
        metaEl.textContent = r.compiled ? "编译成功 · 1 页" : "未通过排版检查 · " + r.message;
        if (r.compiled && /^\/api\/resume\/download\/[\w-]+$/.test(r.download)) {
          const save = document.createElement("button");
          save.type = "button";
          save.className = "ghost";
          save.textContent = "下载 LaTeX 副本";
          save.onclick = async () => {
            save.disabled = true;
            try {
              const response = await fetch(r.download, { cache: "no-store" });
              if (!response.ok) throw new Error((await response.json()).message || "请重新预览");
              const file = await response.blob();
              if (seq !== prevSeq) return;
              const link = document.createElement("a");
              link.download = dirSel.value + "-review.tex";
              link.href = URL.createObjectURL(file);
              link.click();
              setTimeout(() => URL.revokeObjectURL(link.href), 30000);
            } catch (e) {
              if (seq === prevSeq) { invalidate(); statusEl.textContent = e.message; }
            } finally { save.disabled = false; }
          };
          dlEl.appendChild(save);
        }
        statusEl.textContent = "预览已就绪（仅副本）";
      } catch (e) { if (seq === prevSeq) statusEl.textContent = e.message || "预览失败"; }
      finally { if (seq === prevSeq) sync(); }
    };
    dirSel.addEventListener("change", () => { clearFacts(); loadLines(); }); $("reload").addEventListener("click", loadLines);
    lineSel.addEventListener("change", () => { txt.value = curLine() ? (curLine().text || "") : ""; invalidate(); });
    const clearFacts = () => {
      factSeq++; facts = [];
      fillSel(factSel, [], "请先检索正式证据", () => "");
      showExcerpt(); invalidate(); statusEl.textContent = "";
    };
    projSel.addEventListener("change", clearFacts);
    qInput.addEventListener("input", clearFacts);
    $("search").addEventListener("click", searchFacts);
    qInput.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); searchFacts(); } });
    factSel.addEventListener("change", () => { showExcerpt(); invalidate(); });
    useFactBtn.addEventListener("click", () => { const f = curFact(); if (!f) return; txt.value = firstSentence(f.text); invalidate(); txt.focus(); });
    txt.addEventListener("input", invalidate); previewBtn.addEventListener("click", runPreview);
    confirmChk.addEventListener("change", () => { if (!confirmChk.checked) clearPreview(); sync(); });
    $("cancel").addEventListener("click", () => { factSeq++; facts = []; qInput.value = ""; fillSel(factSel, [], "请先检索正式证据", () => ""); showExcerpt(); txt.value = curLine() ? (curLine().text || "") : ""; invalidate(); statusEl.textContent = "已放弃草稿，原简历未修改"; });
    fillSel(lineSel, [], "展开后加载条目", () => ""); fillSel(factSel, [], "请先检索正式证据", () => ""); sync();
    const onOpen = () => { if (!panel.open || loaded) return; loaded = true; loadLines(); };
    panel.addEventListener("toggle", onOpen); if (panel.open) onOpen();
  }

  function bindStudy() {
    const panel = $("studyPanel"), body = $("studyBody");
    if (!panel || !body) return;
    const projects = [["", "全部项目"], ["trainlab", "Train-Lab"], ["backend", "Backend"], ["embodied", "具身项目"]];
    const actors = new Map([["user", "独答"], ["assisted", "提示后"], ["ai", "AI"], ["unknown", "未知"]]);
    let dueOnly = true, project = "", items = [], active = null, rev = null, done = null;
    let draft = "", msg = "", loading = false, busy = false, seq = 0;
    const metaOf = (x) => [x.changed ? "待复核" : "", esc(x.project || "未分类"), `阶段${esc(String(x.stage ?? 0))}`, esc(x.due || "")].filter(Boolean).join(" · ");
    const setCard = (it) => { ++seq; loading = false; busy = false; active = it; rev = null; done = null; draft = ""; msg = ""; };
    function renderAttempts(list) {
      if (!list.length) return '<div class="hintline">暂无历史作答</div>';
      return '<div class="miniLog">' + list.map((a) => {
        const who = actors.get(a.actor) || esc(a.actor || "未知");
        const tag = a.passed === true || a.passed === 1 ? "答对" : a.passed === false || a.passed === 0 ? "需再练" : "";
        const meta = [who, tag, esc(a.created_at || "")].filter(Boolean).join(" · ");
        const ans = a.answer ? esc(a.answer) : "未作答";
        return `<div style="margin-bottom:6px"><div class="hintline">${meta}</div><div style="white-space:pre-wrap">${ans}</div></div>`;
      }).join("") + "</div>";
    }
    function renderList() {
      const dueOpts = `<option value="1"${dueOnly ? " selected" : ""}>今日复习</option><option value="0"${!dueOnly ? " selected" : ""}>全部</option>`;
      const projOpts = projects.map(([v, l]) => `<option value="${esc(v)}"${project === v ? " selected" : ""}>${esc(l)}</option>`).join("");
      const status = loading ? "加载中..." : msg || (items.length ? `共 ${items.length} 题` : "暂无待复习题目");
      const rows = items.map((it) =>
        `<button type="button" class="ghost" data-act="pick" data-id="${esc(String(it.id))}" style="display:block;width:100%;text-align:left;margin-bottom:6px"><div class="hintline">${metaOf(it)}</div><div>${esc(it.question || "")}</div></button>`
      ).join("");
      body.innerHTML =
        `<div class="row" style="gap:6px;margin-bottom:6px"><select id="studyDue">${dueOpts}</select><select id="studyProj">${projOpts}</select><button type="button" class="ghost" data-act="reload"${loading ? " disabled" : ""}>刷新</button></div>` +
        `<div class="hintline">${esc(status)}</div>` +
        (items.length ? `<div class="miniLog" style="margin-top:6px">${rows}</div>` : "");
    }
    function renderCard() {
      if (active.changed) {
        const notice = msg || (busy ? '正在核对…' : '此题引用的资料已变化，请先核对证据。');
        const review = !rev ? '' :
          '<div class="hintline">' + esc((rev.issues || []).join(' ')) + '</div>' +
          '<p>历史依据</p>' + renderSources(rev.old) +
          (rev.blocked ? '<p>无法唯一定位，请先检查正式项目资料。</p>' :
            '<p>当前依据</p>' + renderSources(rev.new) +
            '<p>确认后保留旧记录，题目回到第一阶段。请稍后独立复答。</p>' +
            '<button class="primary" data-act="accept">已核对，更新复习卡</button>');
        body.innerHTML = '<button class="ghost" data-act="back">返回列表</button><p>' +
          esc(active.question) + '</p><p style="color:var(--amber)">' + esc(notice) + '</p>' + review;
        return;
      }
      const ro = busy || (rev && (!rev.assisted || !!done)) ? " readonly" : "";
      let extra = `<div class="row" style="gap:6px;margin-top:6px"><button type="button" class="primary" data-act="reveal" data-hint="0"${busy ? " disabled" : ""}>提交独答</button><button type="button" class="ghost" data-act="reveal" data-hint="1"${busy ? " disabled" : ""}>先看提示</button></div>`;
      if (rev) {
        const srcHtml = (rev.sources.length && renderSources(rev.sources)) || '<div class="hintline">未记录证据</div>';
        const tip = done
          ? `${done.passed ? "已记为答对" : "已记为需再练"} · 阶段 ${done.stage ?? ""} · 下次复习 ${done.due || "无"}`
          : (rev.assisted ? "已看提示，可继续补充。本次不计入掌握度。" : "独答已锁定，请对照参考自评");
        const actions = done
          ? '<div class="row" style="margin-top:6px"><button type="button" class="primary" data-act="back">返回列表</button></div>'
          : `<div class="row" style="gap:6px;margin-top:6px"><button type="button" class="primary" data-act="record" data-pass="1"${busy ? " disabled" : ""}>答对</button><button type="button" class="ghost" data-act="record" data-pass="0"${busy ? " disabled" : ""}>需再练</button></div>`;
        extra = `<div class="hintline" style="margin-top:6px">${esc(tip)}</div>${actions}<div style="margin-top:6px">${srcHtml}</div><div class="hintline" style="margin-top:6px">历史作答</div>${renderAttempts(rev.attempts)}`;
      }
      body.innerHTML =
        `<div class="row" style="justify-content:space-between;margin-bottom:6px"><button type="button" class="ghost" data-act="back">返回</button><span class="hintline">${metaOf(active)}</span></div>` +
        `<div style="margin-bottom:6px;white-space:pre-wrap">${esc(active.question || "")}</div>` +
        `<textarea id="studyAns" maxlength="8000" rows="4" placeholder="先写下你的回答..." style="width:100%;box-sizing:border-box"${ro}></textarea>` +
        (msg ? `<div class="hintline">${esc(msg)}</div>` : "") + extra;
      if (rev?.versions?.length) {
        body.insertAdjacentHTML('beforeend', rev.versions.map((version) =>
          '<div class="hintline">旧版依据 · 前 ' + esc(version.last_attempt) + ' 次作答</div>' +
          renderSources(version.sources)).join(''));
      }
      const ta = $("studyAns");
      if (ta) ta.value = draft;
    }
    const render = () => (active ? renderCard() : renderList());
    async function checkVersion(accept) {
      if (busy || !active?.changed) return;
      const mySeq = ++seq;
      busy = true;
      const action = accept ? 'accept' : 'changes';
      const res = await post('/api/study/' + encodeURIComponent(active.id) + '/' + action,
        accept ? {version: rev.version} : {});
      if (mySeq !== seq) return;
      busy = false;
      if (!res.ok) { msg = res.message || '核对失败，请返回重试'; rev = null; }
      else if (accept || !res.changed) { setCard(null); return load(); }
      else rev = res;
      render();
    }
    async function load() {
      const mySeq = ++seq;
      loading = true; msg = ""; render();
      try {
        const res = await req(`/api/study?project=${encodeURIComponent(project)}&due_only=${dueOnly ? "true" : "false"}`);
        if (mySeq !== seq) return;
        loading = false;
        if (!res || !res.ok) { items = []; msg = (res && res.message) || "加载失败"; }
        else items = Array.isArray(res.items) ? res.items : [];
      } catch (e) {
        if (mySeq !== seq) return;
        loading = false; items = []; msg = (e && e.message) || "加载失败";
      }
      render();
    }
    async function reveal(hint) {
      if (busy || !active || rev) return;
      const ta = $("studyAns"); if (ta) draft = ta.value;
      const mySeq = ++seq;
      busy = true; msg = ""; render();
      try {
        const res = await post(`/api/study/${encodeURIComponent(active.id)}/reveal`, { answer: draft, hint });
        if (mySeq !== seq) return;
        busy = false;
        if (!res || !res.ok) msg = (res && res.message) || "获取提示失败";
        else rev = { token: res.token, sources: Array.isArray(res.sources) ? res.sources : [], attempts: Array.isArray(res.attempts) ? res.attempts : [], assisted: !!res.assisted, versions: res.versions };
      } catch (e) {
        if (mySeq !== seq) return;
        busy = false; msg = (e && e.message) || "请求失败";
      }
      render();
    }
    async function record(passed) {
      if (busy || !active || !rev || done) return;
      const ta = $("studyAns"); if (ta) draft = ta.value;
      const mySeq = ++seq;
      busy = true; msg = ""; render();
      try {
        const res = await post(`/api/study/${encodeURIComponent(active.id)}/record`, { token: rev.token, answer: draft, passed });
        if (mySeq !== seq) return;
        busy = false;
        if (!res || !res.ok) msg = (res && res.message) || "保存失败";
        else { done = { stage: res.stage, due: res.due, passed }; active = Object.assign({}, active, { stage: res.stage, due: res.due }); }
      } catch (e) {
        if (mySeq !== seq) return;
        busy = false; msg = (e && e.message) || "保存失败";
      }
      render();
    }
    body.addEventListener("change", (e) => {
      if (e.target.id === "studyDue") { dueOnly = e.target.value === "1"; load(); }
      else if (e.target.id === "studyProj") { project = e.target.value; load(); }
    });
    body.addEventListener("input", (e) => { if (e.target.id === "studyAns") draft = e.target.value; });
    body.addEventListener("click", (e) => {
      const btn = e.target.closest && e.target.closest("button[data-act]");
      if (!btn) return;
      const act = btn.dataset.act;
      if (act === "reload") { if (!loading) load(); }
      else if (act === "pick") { const it = items.find((x) => String(x.id) === btn.dataset.id); if (it) { setCard(it); render(); if (it.changed) checkVersion(false); } }
      else if (act === 'accept') checkVersion(true);
      else if (act === "back") { setCard(null); load(); }
      else if (act === "reveal") reveal(btn.dataset.hint === "1");
      else if (act === "record") record(btn.dataset.pass === "1");
    });
    panel.addEventListener("refresh", () => { if (panel.open && !active) load(); });
    panel.addEventListener("toggle", () => { if (panel.open && !active) load(); });
    if (panel.open) load();
  }

  function addStudyButtons(sid, turns) {
    turns.forEach((turn, index) => {
      const row = $('review-turn-' + index);
      if (!row || !turn.question || !turn.fingerprint) return;
      const action = document.createElement('div');
      action.className = 'row studyAdd';
      action.innerHTML = '<select aria-label="复习项目"><option value="">选择项目</option>' +
        '<option value="backend">Backend</option><option value="trainlab">Train-Lab</option><option value="embodied">具身项目</option></select>' +
        '<button class="ghost">加入复习</button>';
      const select = action.querySelector('select');
      const projects = new Set((turn.sources || []).map(x => x.project).filter(Boolean));
      if (projects.size === 1) select.value = [...projects][0];
      const btn = action.querySelector('button');
      btn.onclick = async () => {
        if (!select.value) return toast('请先选择复习项目', 'warn');
        btn.disabled = select.disabled = true;
        const res = await post('/api/sessions/' + encodeURIComponent(sid) + '/study',
          {index, fingerprint: turn.fingerprint, project: select.value});
        if (!res.ok) {
          btn.disabled = select.disabled = false;
          return toast(res.message || '加入失败', 'err');
        }
        btn.textContent = res.duplicate ? '已在复习列表' : '已加入复习';
        $('studyPanel').dispatchEvent(new Event('refresh'));
      };
      row.append(action);
    });
  }

  function renderReviewTurns(turns) {
    if (!Array.isArray(turns) || !turns.length) return '';
    const kinds = { live: '实时辅助', mock: '模拟', duel: '对练' };
    const authors = { user: '本人回答', assisted: '提示后作答', ai: 'AI 作答', unknown: '答题者未知' };
    const rows = turns.map((t, index) => {
      const item = t || {};
      const kind = Object.prototype.hasOwnProperty.call(kinds, item.kind) ? kinds[item.kind] : (item.kind ? String(item.kind) : '记录');
      const hasRound = Number.isInteger(item.round);
      const isIntro = hasRound && Number(item.round) === 0;
      const roundLabel = isIntro ? '自我介绍' : (hasRound ? '第' + item.round + '轮' : '未分轮');
      const author = Object.prototype.hasOwnProperty.call(authors, item.answer_by) ? authors[item.answer_by] : authors.unknown;
      const ts = item.ts == null ? '' : String(item.ts).trim();
      const rawQ = item.question == null ? '' : String(item.question);
      const rawA = item.answer == null ? '' : String(item.answer);
      const hasQ = rawQ.trim().length > 0;
      const hasA = rawA.trim().length > 0;
      const hasScore = item.score != null && item.score !== '';
      const verdict = item.verdict == null ? '' : String(item.verdict).trim();
      const srcHtml = Array.isArray(item.sources) && item.sources.length ? String(renderSources(item.sources) || '').trim() : '';
      const meta = [
        `<span style="color:var(--accent);font-weight:600">${esc(kind)} · ${esc(roundLabel)}</span>`,
        `<span style="color:var(--muted)">${esc(hasA ? author : '未作答')}</span>`,
        hasScore ? `<span style="color:var(--amber);font-weight:600">评分 ${esc(String(item.score))}</span>` : '',
        ts ? `<span style="margin-left:auto;color:var(--muted);font-size:10px">${esc(ts)}</span>` : ''
      ].filter(Boolean).join('');
      const qHtml = hasQ
        ? `<div style="margin-top:4px;white-space:pre-wrap;word-break:break-word"><span style="color:var(--accent)">问：</span>${esc(rawQ)}</div>`
        : (isIntro ? '' : '<div style="margin-top:4px;color:var(--muted)">问：未记录问题</div>');
      const aHtml = hasA
        ? `<div style="margin-top:4px;white-space:pre-wrap;word-break:break-word"><span style="color:var(--muted)">答：</span>${esc(rawA)}</div>`
        : '<div style="margin-top:4px;color:var(--muted)">答：未记录回答</div>';
      const vHtml = verdict
        ? `<div style="margin-top:4px;font-size:11px;color:var(--amber);white-space:pre-wrap;word-break:break-word">点评：${esc(verdict)}</div>`
        : '';
      const evHtml = srcHtml
        ? `<div style="margin-top:4px">${srcHtml}</div>`
        : '<div style="margin-top:4px;font-size:11px;color:var(--muted)">未记录证据</div>';
      return '<div id="review-turn-' + index + '" style="padding:6px 8px;border:1px solid rgba(255,255,255,0.08);border-radius:6px;background:rgba(255,255,255,0.03);font-size:12px;line-height:1.45;overflow-wrap:anywhere">'
        + `<div style="display:flex;flex-wrap:wrap;align-items:center;gap:4px 6px;font-size:11px">${meta}</div>`
        + qHtml + aHtml + numericWarning(item.unchecked, 'AI 作答')
        + (item.cautions || []).map(note => '<div class="numericWarning">' + esc(note) + '</div>').join('')
        + vHtml + evHtml
        + '</div>';
    }).join('');
    return '<div class="miniLog" style="display:grid;gap:6px;grid-template-columns:minmax(0,1fr)">'
      + '<div style="display:flex;justify-content:space-between;align-items:center;font-size:12px;font-weight:600;color:var(--accent)">'
      + `<span>逐题复盘</span><span style="color:var(--muted);font-weight:400">${turns.length} 题</span></div>`
      + rows + '</div>';
  }

  function addRevision(card, sid, d, turn) {
    if (!card || !d || d.state !== 'pending' || d.category === 'mismatch' || !d.proposal_id || !d.target) return;
    const items = (turn && Array.isArray(turn.sources) ? turn.sources : [])
      .map((r, i) => ({ r, i }))
      .filter(({ r }) => r && r.project && 'kb:' + r.project === d.target);
    if (!items.length) return;
    const base = '/api/sessions/' + encodeURIComponent(sid) + '/revisions';
    const el = (t, c, s, tx) => { const n = document.createElement(t); if (c) n.className = c; if (s) n.style.cssText = s; if (tx) n.textContent = tx; return n; };
    const btn = (c, tx) => { const b = el('button', c, '', tx); b.type = 'button'; return b; };
    let loc = null, token = '', busy = false, done = false, rev = 0;
    const det = el('details', '', 'margin-top:6px;padding-top:6px;border-top:1px solid rgba(255,255,255,.1);font-size:12px');
    const sel = el('select', '', 'width:100%;max-width:100%;box-sizing:border-box;margin:6px 0 4px;padding:4px 6px;font-size:12px;background:rgba(0,0,0,.3);color:inherit;border:1px solid rgba(255,255,255,.16);border-radius:6px');
    items.forEach(({ r, i }) => {
      const o = el('option'); o.value = String(i);
      o.textContent = sourceLabel(r);
      sel.appendChild(o);
    });
    const topRow = el('div', 'row'), locBtn = btn('ghost', '定位原文');
    topRow.appendChild(locBtn);
    const editBox = el('div', '', 'margin-top:6px'); editBox.hidden = true;
    const oldPre = el('pre', '', 'white-space:pre-wrap;word-break:break-word;max-height:110px;overflow:auto;margin:2px 0 6px;padding:6px;font-size:11px;background:rgba(255,255,255,.04);border-radius:6px');
    const ta = el('textarea', '', 'width:100%;box-sizing:border-box;min-height:76px;max-height:160px;resize:vertical;padding:6px;font-size:12px;background:rgba(0,0,0,.28);color:inherit;border:1px solid rgba(255,255,255,.16);border-radius:6px');
    ta.maxLength = 5000;
    ta.setAttribute('aria-label', '拟改段落');
    const editRow = el('div', 'row', 'margin-top:4px'), preBtn = btn('ghost', '预览差异'), canBtn = btn('ghost', '取消');
    editRow.append(preBtn, canBtn);
    editBox.append(el('div', 'hintline', '', '原文段落'), oldPre, ta, editRow);
    const prevBox = el('div', '', 'margin-top:6px'); prevBox.hidden = true;
    const diffPre = el('pre', '', 'white-space:pre-wrap;word-break:break-word;max-height:140px;overflow:auto;margin:2px 0 6px;padding:6px;font-size:11px;background:rgba(0,0,0,.35);border-left:2px solid var(--accent);border-radius:6px');
    const chkLbl = el('label', '', 'display:flex;align-items:center;gap:6px;margin:4px 0;font-size:12px;cursor:pointer');
    const chk = el('input'); chk.type = 'checkbox';
    chkLbl.append(chk, el('span', '', '', '我已核对依据和差异'));
    const appRow = el('div', 'row'), appBtn = btn('primary', '确认写回');
    appRow.appendChild(appBtn);
    prevBox.append(diffPre, chkLbl, appRow);
    const msg = el('div', 'hintline', 'margin-top:4px;word-break:break-word');
    det.append(el('summary', '', 'cursor:pointer;color:var(--accent);user-select:none', '核对知识库段落'), sel, topRow, editBox, prevBox, msg);
    card.appendChild(det);
    const setMsg = (t, err, ok) => { msg.innerHTML = t ? esc(t) : ''; msg.style.color = err ? '#ff7b7b' : ok ? 'var(--accent)' : ''; };
    const clearPrev = () => { token = ''; chk.checked = false; diffPre.innerHTML = ''; prevBox.hidden = true; };
    const resetAll = () => { loc = null; editBox.hidden = true; oldPre.innerHTML = ''; ta.value = ''; clearPrev(); setMsg(''); };
    const sync = () => {
      const lock = busy || done;
      sel.disabled = locBtn.disabled = ta.disabled = canBtn.disabled = chk.disabled = lock;
      preBtn.disabled = lock || !loc;
      appBtn.disabled = lock || !token || !chk.checked;
    };
    sel.addEventListener('change', () => { rev++; resetAll(); sync(); });
    ta.addEventListener('input', () => { rev++; clearPrev(); setMsg(''); sync(); });
    chk.addEventListener('change', sync);
    canBtn.addEventListener('click', () => { if (!busy && !done) { rev++; resetAll(); sync(); } });
    locBtn.addEventListener('click', async () => {
      if (busy || done) return;
      const source_index = Number(sel.value), myRev = ++rev;
      resetAll(); busy = true; sync();
      try {
        const res = await post(base + '/locate', { proposal_id: d.proposal_id, source_index });
        if (myRev !== rev) return;
        if (!res || !res.ok || typeof res.old !== 'string' || !res.sha256) return setMsg((res && res.message) || '定位原文失败', true);
        loc = { source_index, sha256: res.sha256 };
        oldPre.innerHTML = esc(res.old);
        ta.value = res.old.slice(0, 5000);
        editBox.hidden = false;
      } catch (e) { if (myRev === rev) setMsg((e && e.message) || '定位原文失败', true); }
      finally { busy = false; sync(); }
    });
    preBtn.addEventListener('click', async () => {
      if (busy || done || !loc) return;
      if (ta.value.length > 5000) return setMsg('内容不能超过5000字', true);
      const myRev = ++rev;
      clearPrev(); setMsg(''); busy = true; sync();
      try {
        const res = await post(base + '/preview', { proposal_id: d.proposal_id, source_index: loc.source_index, sha256: loc.sha256, replacement: ta.value });
        if (myRev !== rev) return;
        if (!res || !res.ok || !res.token) return setMsg((res && res.message) || '预览差异失败', true);
        token = res.token;
        diffPre.innerHTML = esc(res.diff != null && res.diff !== '' ? res.diff : '（无差异）');
        prevBox.hidden = false;
      } catch (e) { if (myRev === rev) setMsg((e && e.message) || '预览差异失败', true); }
      finally { busy = false; sync(); }
    });
    appBtn.addEventListener('click', async () => {
      if (busy || done || !token || !chk.checked) return;
      const tok = token, myRev = ++rev;
      token = ''; busy = true; setMsg(''); sync();
      try {
        const res = await post(base + '/apply', { token: tok });
        if (myRev !== rev) return;
        if (!res || !res.ok) { clearPrev(); return setMsg((res && res.message) || '写回失败，请重新预览', true); }
        done = true; loc = null; editBox.hidden = true; clearPrev();
        setMsg(res.verified ? '已写回，原题检索已命中。' : '已写回，检索结果需人工复核。', false, true);
        const history = btn('ghost', '查看写回记录与恢复');
        history.onclick = async () => {
          await viewSession(sid);
          const list = $('sessionDetail').querySelector('.changeHistory');
          if (list) { list.open = true; list.scrollIntoView({block: 'nearest'}); }
        };
        det.append(history);
      } catch (e) { if (myRev === rev) { clearPrev(); setMsg((e && e.message) || '写回失败，请重新预览', true); } }
      finally { busy = false; sync(); }
    });
    sync();
  }

  function renderDrafts(box, sid, turns, drafts, traceTargets) {
    if (!box || !Array.isArray(drafts) || !drafts.length) return;
    const CAT = { mismatch: '来源错配', verification: '项目待验证', knowledge: '知识缺口', expression: '表达优化' };
    const TARGETS = [['', '请选择知识库项目'], ['kb:trainlab', 'Train-Lab'], ['kb:backend', 'Backend'], ['kb:embodied', '具身项目']];
    const el = (tag, cls, txt, css) => {
      const n = document.createElement(tag);
      if (cls) n.className = cls;
      if (txt != null) n.textContent = txt;
      if (css) n.style.cssText = css;
      return n;
    };
    let left = drafts.length;
    const det = el('details', '', null, 'margin-top:8px;border:1px solid rgba(128,128,128,.28);border-radius:8px;padding:6px 8px;box-sizing:border-box;width:100%');
    const sum = el('summary', '', '复盘建议 ', 'cursor:pointer;font-size:12px;font-weight:600;color:var(--accent);user-select:none');
    const cnt = el('span', '', `(${left})`, 'font-weight:500;color:var(--muted)');
    sum.appendChild(cnt);
    const hint = el('div', 'hintline', '仅本地规则提示，保存草稿不会修改知识库。', 'margin:6px 0;font-size:11px;color:var(--muted)');
    const list = el('div', 'miniLog', null, 'display:flex;flex-direction:column;gap:8px;padding-right:2px');
    const safeTurns = Array.isArray(turns) ? turns : [];
    for (const d of drafts) {
      const turn = Number.isInteger(d?.index) ? safeTurns[d.index] : null;
      const rTag = turn ? (turn.round === 0 ? '开场' : `第${turn.round}轮`) : `#${(d?.index ?? 0) + 1}`;
      const card = el('div', '', null, 'border:1px solid rgba(128,128,128,.22);border-radius:6px;padding:6px;display:flex;flex-direction:column;gap:5px;box-sizing:border-box');
      const head = el('div', 'row', null, 'justify-content:space-between;align-items:center;gap:6px');
      const badge = el('span', '', `${CAT[d?.category] || d?.category || '建议'} · ${rTag}`, 'font-size:11px;font-weight:600;color:var(--amber)');
      const jump = el('button', 'ghost', '查看原答', 'font-size:11px;padding:2px 6px');
      jump.type = 'button';
      jump.addEventListener('click', () => document.getElementById('review-turn-' + d.index)?.scrollIntoView({ behavior: 'smooth', block: 'nearest' }));
      head.append(badge, jump);
      const q = el('div', '', `原问题：${String(turn?.question || '').trim() || '未记录问题'}`, 'font-size:11px;line-height:1.35;word-break:break-word');
      const srcs = [...new Set((Array.isArray(turn?.sources) ? turn.sources : []).map((s) => (typeof sourceLabel === 'function' ? sourceLabel(s) : s?.text || '')).filter(Boolean))];
      const srcEl = el('div', 'hintline', `历史证据：${srcs.length ? srcs.join(' · ') : '未记录证据'}`, 'font-size:11px;color:var(--muted);word-break:break-word');
      const ta = el('textarea', '', null, 'width:100%;min-height:54px;resize:vertical;font-size:12px;box-sizing:border-box;padding:5px');
      ta.setAttribute('aria-label', '编辑本题建议');
      ta.maxLength = 3000;
      ta.value = String(d?.suggestion || '').slice(0, 3000);
      const sel = el('select', '', null, 'width:100%;font-size:11px;box-sizing:border-box;padding:3px 4px');
      sel.setAttribute('aria-label', '目标知识库');
      sel.required = true;
      TARGETS.forEach(([v, l]) => sel.add(new Option(l, v)));
      sel.value = TARGETS.some(([v]) => v && v === d?.target) ? d.target : '';
      let locked = Boolean(d.state), busy = false;
      const act = el('div', 'row', null, 'justify-content:flex-end;align-items:center;gap:6px');
      const msg = el('div', 'hintline', locked ? '已在建议箱' : '', 'flex:1;min-width:0;font-size:11px;color:var(--muted)');
      const ig = el('button', 'ghost', '本次忽略', 'font-size:11px;padding:3px 8px');
      const sv = el('button', 'primary', locked ? (d.state === 'closed' ? '已关闭' : '已保存') : '存入建议箱', 'font-size:11px;padding:3px 8px');
      ig.type = sv.type = 'button';
      const sync = () => { sv.disabled = ta.disabled = sel.disabled = locked || busy; ig.disabled = busy; };
      const fail = (t) => { sv.textContent = '存入建议箱'; msg.textContent = t; msg.style.color = 'var(--amber)'; };
      sync();
      ig.addEventListener('click', () => {
        if (busy) return;
        card.remove();
        cnt.textContent = `(${Math.max(0, --left)})`;
      });
      sv.addEventListener('click', async () => {
        if (locked || busy) return;
        const suggestion = ta.value.trim();
        if (!sel.value || !suggestion) return fail(!sel.value ? '请先选择知识库项目' : '建议内容不能为空');
        busy = true; sv.textContent = '保存中...'; msg.textContent = ''; sync();
        try {
          const res = await post('/api/sessions/' + encodeURIComponent(sid) + '/drafts', { index: d.index, fingerprint: d.fingerprint, target: sel.value, suggestion });
          if (res && (res.ok || res.duplicate || res.state === 'closed')) {
            locked = true;
            if (res.ok && !res.duplicate) {
              addRevision(card, sid, {...d, proposal_id: res.id, state: res.state, target: sel.value}, turn);
            }
            sv.textContent = res.duplicate ? '已存在' : (res.ok ? '已保存' : '已关闭');
            msg.textContent = res.message || (res.duplicate ? '已存在相同草稿' : (res.ok ? '草稿已保存' : '该建议已关闭'));
            msg.style.color = res.duplicate ? 'var(--amber)' : 'var(--accent)';
          } else {
            fail((res && res.message) || '保存失败，请重试');
          }
        } catch (e) {
          fail((e && e.message) || '保存失败，请重试');
        } finally {
          busy = false; sync();
        }
      });
      act.append(msg, ig, sv);
      card.append(head, q, srcEl, ta, sel, act);
      traceTargets.set(d.index, (text, project) => {
        if (locked || busy || !card.isConnected) return false;
        const next = [ta.value.trim(), text].filter(Boolean).join('\n');
        if (next.length > ta.maxLength) throw new Error('建议过长，请缩短草稿后重试');
        sel.value = 'kb:' + project;
        ta.value = next;
        det.open = true;
        ta.focus();
        ta.scrollIntoView({ block: 'nearest' });
        return true;
      });
      addRevision(card, sid, d, turn);
      list.appendChild(card);
    }
    det.append(sum, hint, list);
    box.appendChild(det);
  }

  function renderChangeHistory(box, sid, changes) {
    if (!changes?.length) return;
    const history = document.createElement('details');
    history.className = 'miniLog changeHistory';
    history.innerHTML = '<summary>知识库写回记录 · ' + changes.length + '</summary>';
    for (const change of changes) {
      const row = document.createElement('div');
      const label = change.source + ' · ' + change.section;
      row.style.marginTop = '8px';
      row.style.overflowWrap = 'anywhere';
      row.textContent = new Date(change.ts * 1000).toLocaleString() + ' · ' + label + ' ';
      const undo = document.createElement('button');
      undo.className = 'ghost';
      undo.textContent = change.undone ? '已恢复' : '恢复修改前版本';
      undo.disabled = change.undone;
      undo.onclick = async () => {
        if (!window.confirm('确认恢复「' + label + '」修改前的文件？如有后续编辑，将停止恢复。')) return;
        undo.disabled = true;
        const res = await post('/api/sessions/' + encodeURIComponent(sid) + '/revisions/undo',
          {change_id: change.change_id});
        if (!res.ok) {
          undo.disabled = false;
          return toast(res.message || '恢复失败', 'err');
        }
        undo.textContent = res.verified ? '已恢复并复查' : '已恢复，检索待复核';
      };
      row.append(undo);
      history.append(row);
    }
    box.append(history);
  }

  async function viewSession(id) {
    const res = await req('/api/sessions/' + encodeURIComponent(id));
    const box = $('sessionDetail');
    if (!res.ok) {
      box.innerHTML = '<div class="empty">' + esc(res.message || '读取失败') + '</div>';
      return;
    }
    const transcripts = (res.transcripts || []).slice(-120);
    const reviewHtml = renderReviewTurns(res.review_turns);
    const lines = transcripts
      .map((t) => {
        const who = t.channel === 'mic' ? '我' : '面试官';
        return '<div><span class="t">' + esc(t.ts || '') + '</span> <span class="who">' + who + '</span>：' + esc(t.text || '') + '</div>';
      })
      .join('');
    box.innerHTML =
      '<div class="detailHead"><b>' + esc(res.meta?.started_at || id) + '</b>' +
      '<a href="/api/sessions/' + encodeURIComponent(id) + '/export" target="_blank">导出 Markdown</a></div>' +
      (res.report ? '<div class="miniLog" style="white-space:pre-wrap">' + esc(res.report) + '</div>' : '') +
      reviewHtml +
      (lines ? '<div class="miniLog">' + lines + '</div>' : (!reviewHtml && !res.report ? '<div class="empty">没有转写记录</div>' : ''));
    const share = document.createElement('details');
    share.className = 'miniLog';
    share.innerHTML =
      '<summary style="cursor:pointer;color:var(--accent)">将本场问题交给 Codex / Gemini</summary>' +
      '<p>仅将下方文字存入本机建议箱。不会自动发送、改写原件或共享录音。</p>' +
      '<select aria-label="建议目标"><option value="resume:embodied">具身方向简历</option>' +
      '<option value="resume:posttraining">后训练方向简历</option><option value="kb:backend">Backend 知识库</option>' +
      '<option value="kb:trainlab">Train-Lab 知识库</option><option value="kb:embodied">具身知识库</option></select>' +
      '<textarea rows="4" maxlength="3000" aria-label="交接建议" placeholder="写下待核对的问题，或摘录复盘中需要改进的部分"></textarea>' +
      '<div class="row"><button class="primary">存入建议箱</button><span class="hintline" role="status"></span></div>';
    const target = share.querySelector('select');
    if (S.config?.library?.resume === 'posttraining') target.value = 'resume:posttraining';
    const note = share.querySelector('textarea');
    note.value = (res.report || '').slice(0, 3000);
    const submit = share.querySelector('button');
    const hint = share.querySelector('span');
    if ((res.report || '').length > 3000) hint.textContent = '已取复盘前 3000 字，可编辑后保存。';
    submit.onclick = async () => {
      if (!note.value.trim()) return toast('请先填写需要核实的建议', 'err');
      submit.disabled = true;
      const saved = await post('/api/sessions/' + encodeURIComponent(id) + '/suggestion',
        { target: target.value, suggestion: note.value.trim() });
      submit.disabled = false;
      hint.textContent = saved.ok ? (saved.state === 'closed' ? '该建议已关闭' : '已保存，请让另一位助手读取 career_inbox') : '未保存，请核对资料和输入';
    };
    box.querySelector('.detailHead').after(share);
    addStudyButtons(id, res.review_turns || []);
    addExploration(id, res.review_turns || [], res.discussions || []);
    const draftBox = document.createElement('div');
    if (res.draft_warning) draftBox.textContent = res.draft_warning;
    const traceTargets = new Map();
    renderDrafts(draftBox, id, res.review_turns, res.drafts, traceTargets);
    if (draftBox.childNodes.length) share.before(draftBox);
    const pendingTraces = [];
    (res.review_turns || []).forEach((turn, index) => {
      const row = $('review-turn-' + index);
      if (!row || !turn.question || !turn.fingerprint || !window.mountMemory) return;
      const projects = [...new Set((turn.sources || []).map(s => s.project)
        .filter(p => ['trainlab', 'backend', 'embodied'].includes(p)))];
      const draft = (res.drafts || []).find(d => d.index === index);
      const project = projects.length === 1 ? projects[0] : (draft?.target || '').replace(/^kb:/, '');
      const mount = document.createElement('div');
      row.appendChild(mount);
      const controller = window.mountMemory(mount, {
        sid: id, index, fingerprint: turn.fingerprint, project, post, auto: true,
        onUse(text, chosen) {
          if (traceTargets.get(index)?.(text, chosen)) return;
          const next = '原问题 ' + turn.question + '\n' + text;
          if (next.length > note.maxLength) throw new Error('请缩短草稿');
          if (note.value.trim() && note.value !== (res.report || '').slice(0, 3000)
              && !window.confirm('替换当前未保存的交接建议？')) throw new Error('保留原建议');
          target.value = 'kb:' + chosen;
          note.value = next;
          hint.textContent = '核对所选摘录后再存入建议箱。';
          share.open = true;
          note.focus();
          note.scrollIntoView({ block: 'nearest' });
        }
      });
      if (project && !draft?.state && ['verification', 'knowledge'].includes(draft?.category)) {
        pendingTraces.push({ controller, label: '第' + (turn.round ?? index + 1) + '轮' });
      }
    });
    if (pendingTraces.length) {
      const bar = document.createElement('div');
      bar.className = 'pm-batch';
      const start = document.createElement('button');
      start.type = 'button';
      start.textContent = '本机追溯待核题（' + pendingTraces.length + '）';
      const progress = document.createElement('span');
      progress.setAttribute('role', 'status');
      progress.textContent = '仅查找项目记录，不提交建议';
      bar.append(start, progress);
      draftBox.before(bar);
      start.onclick = async () => {
        start.disabled = true;
        for (const [i, task] of pendingTraces.entries()) {
          if (!bar.isConnected) return;
          progress.textContent = '查找中 ' + (i + 1) + '/' + pendingTraces.length;
          const count = await task.controller.lookup();
          const jump = document.createElement('button');
          jump.type = 'button';
          jump.className = 'ghost';
          jump.textContent = task.label + (count ? ' · ' + count + ' 条' : ' · 查看状态');
          jump.onclick = () => task.controller.reveal();
          bar.appendChild(jump);
        }
        start.hidden = true;
        progress.textContent = '点击轮次核对来源，未保存任何建议';
      };
    }
    renderChangeHistory(box, id, res.changes);
    box.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  }

  // ---------------- 设置 ----------------
  function bindSettings() {
    $('btnSaveApi').onclick = async () => {
      const body = {
        api: {
          base_url: $('setBase').value.trim(),
          model: $('setModel').value.trim(),
          timeout: Number($('setTimeout').value || 90),
        },
      };
      const key = $('setKey').value.trim();
      if (key) body.api.api_key = key;
      const res = await post('/api/config', body);
      afterSave(res);
    };

    $('btnTest').onclick = async () => {
      const btn = $('btnTest');
      const body = {
        base_url: $('setBase').value.trim(),
        model: $('setModel').value.trim(),
      };
      const key = $('setKey').value.trim();
      if (key) body.api_key = key;
      btn.disabled = true;
      const old = btn.textContent;
      btn.textContent = '测试中…';
      const res = await post('/api/config/test', body);
      btn.disabled = false;
      btn.textContent = old;
      toast(res.message || (res.ok ? '连接成功' : '连接失败'), res.ok ? 'ok' : 'err', 6000);
    };

    $('btnSaveAudio').onclick = async () => {
      const res = await post('/api/config', {
        audio: {
          loopback_device: $('setLoop').value,
          mic_device: $('setMic').value,
        },
      });
      afterSave(res);
    };

    $('btnSaveAsr').onclick = async () => {
      const res = await post('/api/config', {
        asr: {
          model: $('setAsrModel').value,
          language: $('setAsrLang').value,
        },
      });
      afterSave(res, '识别设置已保存，首次使用会下载对应模型');
    };

    $('btnSaveBehavior').onclick = async () => {
      const res = await post('/api/config', {
        behavior: {
          auto_answer: $('setAuto').checked,
          debounce_s: Number($('setDebounce').value || 1.5),
          max_answer_chars: Number($('setMaxChars').value || 240),
        },
      });
      afterSave(res);
    };

    $('btnRefreshDevices').onclick = refreshDevices;
  }

  function afterSave(res, message) {
    if (!res.ok) {
      toast(res.message || '保存失败', 'err', 5000);
      return;
    }
    if (res.config) S.config = res.config;
    if (res.status) updateStatus(res.status);
    loadSettings();
    fillDevices();
    toast(message || res.message || '已保存', 'ok');
  }

  async function refreshDevices() {
    const data = await req('/api/devices?refresh=1');
    if (data && !data.error) S.devices = data;
    fillDevices();
    if (S.devices?.error) toast(S.devices.error, 'warn', 5000);
  }

  function fillDevices() {
    const d = S.devices || {};
    const c = S.config;
    if (!c) return;
    const loopSel = $('setLoop');
    const micSel = $('setMic');
    const loopDefault = d.default_loopback ? '系统默认（' + d.default_loopback + '）' : '系统默认扬声器';
    const micDefault = d.default_mic ? '系统默认（' + d.default_mic + '）' : '系统默认麦克风';
    loopSel.innerHTML =
      '<option value="">' + esc(loopDefault) + '</option>' +
      (d.loopback || []).map((x) => '<option value="' + esc(x.id) + '">' + esc(x.name) + '</option>').join('');
    micSel.innerHTML =
      '<option value="">' + esc(micDefault) + '</option>' +
      (d.mic || []).map((x) => '<option value="' + esc(x.id) + '">' + esc(x.name) + '</option>').join('');
    loopSel.value = c.audio.loopback_device || '';
    micSel.value = c.audio.mic_device || '';
  }

  function loadSettings() {
    const c = S.config;
    if (!c) return;
    $('setBase').value = c.api.base_url || '';
    $('setModel').value = c.api.model || '';
    $('setTimeout').value = c.api.timeout || 90;
    $('setKey').value = '';
    $('setKey').placeholder = c.api.api_key_set
      ? '已设置 ' + (c.api.api_key_masked || '') + '（留空不修改）'
      : '填写 API Key';
    $('setAsrModel').value = c.asr.model || 'small';
    if (![...$('setAsrModel').options].some((o) => o.value === $('setAsrModel').value)) $('setAsrModel').value = 'small';
    $('setAsrLang').value = c.asr.language || 'zh';
    $('setAuto').checked = !!c.behavior.auto_answer;
    $('chkAuto').checked = !!c.behavior.auto_answer;
    $('setDebounce').value = c.behavior.debounce_s ?? 1.5;
    $('setMaxChars').value = c.behavior.max_answer_chars ?? 240;
    $('hotkeyInfo').textContent =
      '显示/隐藏 ' + (c.ui.hotkey_toggle || 'ctrl+alt+h') +
      ' · 手动作答 ' + (c.ui.hotkey_answer || 'ctrl+alt+a') +
      ' · 暂停 ' + (c.ui.hotkey_pause || 'ctrl+alt+p');
    fillDevices();
  }

  // ---------------- 窗口 / 弹窗 ----------------
  function bindWindow() {
    document.querySelectorAll('.winbtns button').forEach((btn) => {
      btn.addEventListener('mousedown', (e) => e.stopPropagation());
    });
    $('btnMin').onclick = () => {
      if (window.pywebview?.api?.minimize) window.pywebview.api.minimize();
    };
    $('btnClose').onclick = () => {
      if (window.pywebview?.api?.close) window.pywebview.api.close();
    };
    $('modalClose').onclick = () => $('modal').classList.add('hidden');
    $('modal').addEventListener('click', (e) => {
      if (e.target === $('modal')) $('modal').classList.add('hidden');
    });
    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape') {
        $('modal').classList.add('hidden');
        if (window.pywebview?.api?.hide) window.pywebview.api.hide();
      }
    });
  }

  function showModal(title, text) {
    $('modalTitle').textContent = title || '预览';
    $('modalBody').textContent = text || '';
    $('modal').classList.remove('hidden');
  }

  document.addEventListener('DOMContentLoaded', init);
})();
