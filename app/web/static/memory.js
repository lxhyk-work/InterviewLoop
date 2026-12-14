(function (global) {
  'use strict';

  var PROJECTS = [
    { value: '', label: '请选择项目' },
    { value: 'trainlab', label: 'Train-Lab · 代码强化学习' },
    { value: 'backend', label: 'Backend · 后端系统' },
    { value: 'embodied', label: 'Embodied · 具身智能' }
  ];

  var PROJECT_LABELS = {
    trainlab: 'Train-Lab',
    backend: 'Backend',
    embodied: 'Embodied'
  };

  var KIND_META = {
    user: {
      badge: '用户原话',
      draftTag: '用户原话',
      qual: '',
      cls: 'pm-kind-user'
    },
    assistant: {
      badge: 'AI 历史回答',
      draftTag: 'AI 历史回答·需核实',
      qual: '非定论，需核实',
      cls: 'pm-kind-assistant'
    },
    tool: {
      badge: '工具输出',
      draftTag: '工具输出',
      qual: '',
      cls: 'pm-kind-tool'
    },
    code: {
      badge: '文件 · 代码',
      draftTag: '代码文件',
      qual: '',
      cls: 'pm-kind-code'
    },
    log: {
      badge: '文件 · 日志',
      draftTag: '日志文件',
      qual: '',
      cls: 'pm-kind-log'
    },
    report: {
      badge: '文件 · 报告',
      draftTag: '报告文件',
      qual: '',
      cls: 'pm-kind-report'
    }
  };

  var MAX_SELECT = 3;
  var uidSeq = 0;

  function normalizeProject(value) {
    if (typeof value !== 'string') return '';
    return Object.prototype.hasOwnProperty.call(PROJECT_LABELS, value) ? value : '';
  }

  function getKindMeta(kind) {
    if (typeof kind === 'string' && Object.prototype.hasOwnProperty.call(KIND_META, kind)) {
      return KIND_META[kind];
    }
    return {
      badge: '项目记录',
      draftTag: '项目记录',
      qual: '',
      cls: 'pm-kind-tool'
    };
  }

  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function clearNode(node) {
    while (node.firstChild) node.removeChild(node.firstChild);
  }

  function condenseText(text, maxLen) {
    var clean = String(text || '').replace(/\s+/g, ' ').trim();
    if (!clean) return '（无正文摘录）';
    if (clean.length <= maxLen) return clean;
    return clean.slice(0, maxLen - 1) + '…';
  }

  function buildDraft(project, hits, selectedIndexes) {
    var projName = PROJECT_LABELS[project] || project || '当前项目';
    var hasAssistant = false;
    var lines = ['【待核实｜项目记录追溯：' + projName + '】'];

    for (var i = 0; i < selectedIndexes.length; i++) {
      var hit = hits[selectedIndexes[i]];
      if (!hit) continue;
      if (hit.kind === 'assistant') hasAssistant = true;
      var meta = getKindMeta(hit.kind);
      var ref = String(hit.ref || '未提供引用');
      var snippet = condenseText(hit.text, 420);
      lines.push((i + 1) + '. [' + meta.draftTag + ' | ' + ref + '] ' + snippet);
    }

    lines.push(
      hasAssistant
        ? '包含 AI 历史回答，需核对原始记录后再采纳。'
        : '注：以上为本机检索线索，请结合当前问题核实后再采纳，当前为待确认草稿。'
    );
    return lines.join('\n');
  }

  function defaultPost(url, payload) {
    return fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    }).then(function (res) {
      if (!res.ok) throw new Error('HTTP ' + res.status);
      return res.json();
    });
  }

  function copyToClipboard(text) {
    if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
      return navigator.clipboard.writeText(text);
    }
    return new Promise(function (resolve, reject) {
      var ta = document.createElement('textarea');
      ta.value = text;
      ta.setAttribute('readonly', 'readonly');
      ta.style.position = 'fixed';
      ta.style.opacity = '0';
      ta.style.pointerEvents = 'none';
      document.body.appendChild(ta);
      ta.select();
      try {
        var ok = document.execCommand('copy');
        document.body.removeChild(ta);
        if (ok) resolve();
        else reject(new Error('copy_failed'));
      } catch (err) {
        document.body.removeChild(ta);
        reject(err);
      }
    });
  }

  function mountMemory(box, options) {
    if (!box || box.nodeType !== 1) return null;

    if (typeof box._pmDestroy === 'function') {
      box._pmDestroy();
    }

    var opts = options && typeof options === 'object' ? options : {};
    var postFn = typeof opts.post === 'function' ? opts.post : defaultPost;
    var onUseFn = typeof opts.onUse === 'function' ? opts.onUse : null;
    var sid = opts.sid == null ? '' : String(opts.sid);
    var uid = 'pm-' + (++uidSeq);

    var state = {
      project: normalizeProject(opts.project),
      loading: false,
      requestSeq: 0,
      autoTriggered: false,
      hasSearched: false,
      destroyed: false,
      hits: [],
      cardRefs: [],
      selected: [],
      draftDirty: false
    };

    clearNode(box);

    var details = el('details', 'pm-box');
    var summary = el('summary', 'pm-summary');
    var summaryTitle = el('span', 'pm-summary-title', '追溯项目记录');
    var summaryMeta = el('span', 'pm-summary-meta');
    summary.appendChild(summaryTitle);
    summary.appendChild(summaryMeta);
    details.appendChild(summary);

    var body = el('div', 'pm-body');
    details.appendChild(body);

    var bar = el('div', 'pm-bar');
    var selectId = uid + '-project';
    var selectLabel = el('label', 'pm-sr-only', '选择项目');
    selectLabel.htmlFor = selectId;

    var select = el('select', 'pm-select');
    select.id = selectId;
    select.setAttribute('aria-label', '选择项目');
    for (var p = 0; p < PROJECTS.length; p++) {
      var optEl = document.createElement('option');
      optEl.value = PROJECTS[p].value;
      optEl.textContent = PROJECTS[p].label;
      select.appendChild(optEl);
    }
    select.value = state.project;

    var searchBtn = el('button', 'pm-btn pm-btn-primary', '查找证据');
    searchBtn.type = 'button';

    bar.appendChild(selectLabel);
    bar.appendChild(select);
    bar.appendChild(searchBtn);
    body.appendChild(bar);

    var privacy = el('div', 'pm-privacy', '本机检索，不调用模型');
    body.appendChild(privacy);

    var statusEl = el('div', 'pm-status');
    statusEl.setAttribute('aria-live', 'polite');
    body.appendChild(statusEl);

    var warningsEl = el('ul', 'pm-warnings');
    warningsEl.setAttribute('aria-label', '检索提醒');
    body.appendChild(warningsEl);

    var statsEl = el('div', 'pm-stats');
    body.appendChild(statsEl);

    var listHead = el('div', 'pm-list-head');
    listHead.hidden = true;
    var countText = el('span', '');
    var clearSelBtn = el('button', 'pm-btn pm-btn-ghost', '清空勾选');
    clearSelBtn.type = 'button';
    listHead.appendChild(countText);
    listHead.appendChild(clearSelBtn);
    body.appendChild(listHead);

    var listEl = el('div', 'pm-list');
    listEl.setAttribute('role', 'group');
    listEl.setAttribute('aria-label', '项目证据候选列表');
    body.appendChild(listEl);

    var draftWrap = el('div', 'pm-draft');
    draftWrap.hidden = true;

    var draftHead = el('div', 'pm-draft-head');
    var draftId = uid + '-draft';
    var draftLabel = el('label', 'pm-draft-label', '复盘草稿（可编辑）');
    draftLabel.htmlFor = draftId;
    var pendingPill = el('span', 'pm-pending-pill', '待核实 · 未保存');
    draftHead.appendChild(draftLabel);
    draftHead.appendChild(pendingPill);

    var draftArea = el('textarea', 'pm-textarea');
    draftArea.id = draftId;
    draftArea.rows = 4;

    var draftFoot = el('div', 'pm-draft-foot');
    var draftNote = el('span', 'pm-draft-note', '仅生成待确认草稿，不自动保存');
    var actions = el('div', 'pm-actions');

    var regenBtn = el('button', 'pm-btn pm-btn-ghost', '同步勾选');
    regenBtn.type = 'button';
    regenBtn.hidden = true;

    var useBtn = el('button', 'pm-btn pm-btn-primary', onUseFn ? '带入复盘建议' : '复制草稿');
    useBtn.type = 'button';

    actions.appendChild(regenBtn);
    actions.appendChild(useBtn);
    draftFoot.appendChild(draftNote);
    draftFoot.appendChild(actions);

    draftWrap.appendChild(draftHead);
    draftWrap.appendChild(draftArea);
    draftWrap.appendChild(draftFoot);
    body.appendChild(draftWrap);

    box.appendChild(details);

    function setStatus(text, tone) {
      statusEl.textContent = text || '';
      statusEl.className = 'pm-status' + (tone === 'err' ? ' pm-status-err' : tone === 'ok' ? ' pm-status-ok' : '');
      if (tone === 'err') statusEl.setAttribute('role', 'alert');
      else statusEl.removeAttribute('role');
    }

    function updateSummaryMeta() {
      var parts = [];
      if (state.project && PROJECT_LABELS[state.project]) {
        parts.push(PROJECT_LABELS[state.project]);
      }
      if (state.loading) {
        parts.push('检索中…');
      } else if (state.hits.length > 0) {
        parts.push(state.hits.length + ' 条记录');
      }
      summaryMeta.textContent = parts.join(' · ');
    }

    function renderWarnings(warnings) {
      clearNode(warningsEl);
      if (!Array.isArray(warnings) || warnings.length === 0) return;
      for (var i = 0; i < warnings.length; i++) {
        var msg = String(warnings[i] || '').trim();
        if (!msg) continue;
        warningsEl.appendChild(el('li', 'pm-warning-item', '提示：' + msg));
      }
    }

    function renderStats(stats) {
      clearNode(statsEl);
      if (!stats || typeof stats !== 'object') return;
      var updated = Number(stats.updated) || 0;
      var unchanged = Number(stats.unchanged) || 0;
      var removed = Number(stats.removed) || 0;
      var failed = Number(stats.failed) || 0;

      statsEl.appendChild(el('span', '', '索引：更新 ' + updated));
      statsEl.appendChild(el('span', '', '未变 ' + unchanged));
      statsEl.appendChild(el('span', '', '移除 ' + removed));
      if (failed > 0) {
        statsEl.appendChild(el('span', 'pm-stat-fail', '失败 ' + failed));
      }
    }

    function syncDraft(force) {
      var count = state.selected.length;
      if (count === 0) {
        draftWrap.hidden = true;
        state.draftDirty = false;
        draftArea.value = '';
        regenBtn.hidden = true;
        draftNote.textContent = '仅生成待确认草稿，不自动保存';
        return;
      }

      draftWrap.hidden = false;
      if (force || !state.draftDirty) {
        draftArea.value = buildDraft(state.project, state.hits, state.selected);
        state.draftDirty = false;
        regenBtn.hidden = true;
        draftNote.textContent = '仅生成待确认草稿，不自动保存';
      } else {
        regenBtn.hidden = false;
        draftNote.textContent = '草稿已手动修改，可点“同步勾选”重新生成';
      }
      useBtn.disabled = !draftArea.value.trim();
    }

    function updateSelectionUI() {
      var total = state.hits.length;
      if (total === 0) {
        listHead.hidden = true;
        return;
      }

      var selCount = state.selected.length;
      var limitReached = selCount >= MAX_SELECT;
      listHead.hidden = false;
      countText.textContent = '已选 ' + selCount + '/' + MAX_SELECT + ' 条证据（勾选 1–' + MAX_SELECT + ' 条生成草稿）';
      clearSelBtn.hidden = selCount === 0;

      for (var i = 0; i < state.cardRefs.length; i++) {
        var ref = state.cardRefs[i];
        var isSelected = state.selected.indexOf(ref.hitIndex) >= 0;
        var isDisabled = !isSelected && limitReached;
        ref.check.checked = isSelected;
        ref.check.disabled = isDisabled;
        ref.card.className = 'pm-card' + (isSelected ? ' pm-card-selected' : '') + (isDisabled ? ' pm-card-disabled' : '');
      }
    }

    function toggleHit(idx) {
      var pos = state.selected.indexOf(idx);
      if (pos >= 0) {
        state.selected.splice(pos, 1);
      } else {
        if (state.selected.length >= MAX_SELECT) {
          setStatus('最多选择 ' + MAX_SELECT + ' 条证据，请先取消一条再选。', '');
          updateSelectionUI();
          return;
        }
        state.selected.push(idx);
      }
      updateSelectionUI();
      syncDraft(false);
    }

    function renderHits() {
      clearNode(listEl);
      state.cardRefs = [];
      var total = state.hits.length;
      if (total === 0) {
        listHead.hidden = true;
        return;
      }

      for (var i = 0; i < total; i++) {
        (function (hitIndex) {
          var hit = state.hits[hitIndex] || {};
          var meta = getKindMeta(hit.kind);
          var card = el('div', 'pm-card');

          var top = el('div', 'pm-card-top');
          var check = document.createElement('input');
          check.type = 'checkbox';
          check.id = uid + '-hit-' + hitIndex;
          check.className = 'pm-check';
          check.setAttribute('aria-label', '选择证据 ' + (hitIndex + 1) + '：' + meta.badge + ' ' + String(hit.ref || ''));

          var badge = el('span', 'pm-badge ' + meta.cls, meta.badge);
          top.appendChild(check);
          top.appendChild(badge);

          if (meta.qual) {
            top.appendChild(el('span', 'pm-qual', meta.qual));
          }

          var refText = String(hit.ref || '');
          if (refText) {
            top.appendChild(el('span', 'pm-ref', refText));
          }

          var snippet = el('p', 'pm-snippet', String(hit.text || '').trim() || '（无内容）');

          card.appendChild(top);
          card.appendChild(snippet);

          check.addEventListener('change', function () {
            toggleHit(hitIndex);
          });

          card.addEventListener('click', function (ev) {
            if (ev.target === check || check.disabled) return;
            var sel = global.getSelection ? global.getSelection() : null;
            if (sel && String(sel).trim()) return;
            toggleHit(hitIndex);
          });

          state.cardRefs.push({ hitIndex: hitIndex, card: card, check: check });
          listEl.appendChild(card);
        })(i);
      }

      updateSelectionUI();
    }

    function resetResults() {
      state.hits = [];
      state.cardRefs = [];
      state.selected = [];
      state.draftDirty = false;
      clearNode(warningsEl);
      clearNode(statsEl);
      clearNode(listEl);
      listHead.hidden = true;
      draftWrap.hidden = true;
      draftArea.value = '';
      regenBtn.hidden = true;
    }

    function setLoading(flag) {
      state.loading = flag;
      searchBtn.disabled = flag;
      searchBtn.textContent = flag ? '检索中…' : '查找证据';
      body.setAttribute('aria-busy', flag ? 'true' : 'false');
      updateSummaryMeta();
    }

    function runSearch() {
      if (state.destroyed) return Promise.resolve();
      var project = state.project;
      if (!project) {
        setStatus('请先选择项目，再点击“查找证据”。', 'err');
        select.focus();
        return Promise.resolve();
      }

      var seq = ++state.requestSeq;
      state.hasSearched = true;
      resetResults();
      setLoading(true);
      setStatus('正在本机检索项目记录…', '');

      var url = '/api/sessions/' + encodeURIComponent(sid) + '/trace';
      var payload = {
        index: opts.index,
        fingerprint: opts.fingerprint,
        project: project
      };

      return Promise.resolve()
        .then(function () {
          return postFn(url, payload);
        })
        .then(function (res) {
          if (state.destroyed || seq !== state.requestSeq || state.project !== project) {
            return;
          }
          setLoading(false);

          if (!res || typeof res !== 'object') {
            setStatus('检索返回格式异常，请重试。', 'err');
            return;
          }

          renderWarnings(res.warnings);
          renderStats(res.stats);

          if (!res.ok) {
            setStatus(res.message ? String(res.message) : '检索未成功，请稍后重试。', 'err');
            return;
          }

          var hits = Array.isArray(res.hits) ? res.hits : [];
          state.hits = hits;
          updateSummaryMeta();

          if (hits.length === 0) {
            setStatus(res.message ? String(res.message) : '未检索到匹配的项目记录。', '');
          } else {
            setStatus(res.message ? String(res.message) : '找到 ' + hits.length + ' 条相关记录，可勾选 1–' + MAX_SELECT + ' 条整理草稿。', '');
            renderHits();
          }
        })
        .catch(function (err) {
          if (state.destroyed || seq !== state.requestSeq || state.project !== project) {
            return;
          }
          setLoading(false);
          var detail = err && err.message ? '：' + err.message : '';
          setStatus('检索失败' + detail, 'err');
        });
    }

    select.addEventListener('change', function () {
      state.project = normalizeProject(select.value);
      state.requestSeq++;
      setLoading(false);
      resetResults();
      if (state.project) {
        setStatus('已切换至 ' + PROJECT_LABELS[state.project] + '，点击“查找证据”开始检索。', '');
      } else {
        setStatus('', '');
      }
      updateSummaryMeta();
    });

    searchBtn.addEventListener('click', function () {
      runSearch();
    });

    clearSelBtn.addEventListener('click', function () {
      state.selected = [];
      updateSelectionUI();
      syncDraft(true);
      setStatus('已清空勾选。', '');
    });

    draftArea.addEventListener('input', function () {
      state.draftDirty = true;
      regenBtn.hidden = false;
      useBtn.disabled = !draftArea.value.trim();
      draftNote.textContent = '草稿已手动修改，未自动保存';
    });

    regenBtn.addEventListener('click', function () {
      syncDraft(true);
      setStatus('已按当前勾选重新生成草稿。', '');
    });

    useBtn.addEventListener('click', function () {
      var text = draftArea.value.trim();
      if (!text) return;

      var seq = state.requestSeq;
      if (onUseFn) {
        var currentProject = state.project;
        useBtn.disabled = true;
        Promise.resolve()
          .then(function () {
            return onUseFn(text, currentProject);
          })
          .then(function () {
            if (state.destroyed || seq !== state.requestSeq) return;
            useBtn.disabled = !draftArea.value.trim();
            setStatus('已带入复盘建议表单（未自动保存，请复核）。', 'ok');
          })
          .catch(function (err) {
            if (state.destroyed || seq !== state.requestSeq) return;
            useBtn.disabled = !draftArea.value.trim();
            var detail = err && err.message ? '：' + err.message : '';
            setStatus('带入失败' + detail, 'err');
          });
      } else {
        copyToClipboard(text)
          .then(function () {
            if (state.destroyed || seq !== state.requestSeq) return;
            setStatus('已复制草稿到剪贴板（未自动保存）。', 'ok');
          })
          .catch(function () {
            if (state.destroyed || seq !== state.requestSeq) return;
            draftArea.focus();
            draftArea.select();
            setStatus('自动复制受限，已全选草稿，请按 Ctrl+C 复制。', 'err');
          });
      }
    });

    details.addEventListener('toggle', function () {
      if (details.open && !state.autoTriggered) {
        state.autoTriggered = true;
        if (opts.auto && state.project && !state.hasSearched) {
          runSearch();
        }
      }
    });

    function destroy() {
      state.destroyed = true;
      state.requestSeq++;
      if (box._pmDestroy === destroy) {
        delete box._pmDestroy;
      }
      clearNode(box);
    }

    box._pmDestroy = destroy;
    updateSummaryMeta();

    return {
      // Batch queries must never clear a pending selection or an edited draft.
      lookup: async function () {
        if (state.destroyed || state.loading || !state.project) return null;
        if (!state.hasSearched) await runSearch();
        return state.hits.length;
      },
      reveal: function () {
        details.open = true;
        summary.scrollIntoView({ block: 'nearest' });
      },
      destroy: destroy
    };
  }

  global.mountMemory = mountMemory;
})(window);
