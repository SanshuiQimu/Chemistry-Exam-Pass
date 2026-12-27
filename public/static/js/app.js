(function () {
  'use strict';

  function csrfToken() {
    var m = document.querySelector('meta[name="csrf-token"]');
    return m ? m.getAttribute('content') : '';
  }

  window.chemFetch = async function (url, opts) {
    opts = opts || {};
    var headers = Object.assign({ 'X-CSRFToken': csrfToken(), 'X-Requested-With': 'XMLHttpRequest' }, opts.headers || {});
    if (opts.json !== undefined) {
      headers['Content-Type'] = 'application/json';
      opts.body = JSON.stringify(opts.json);
      delete opts.json;
    }
    opts.headers = headers;
    var resp = await fetch(url, opts);
    if (resp.status === 401) {
      var data401 = await resp.json().catch(function () { return {}; });
      window.location.href = data401.activate_url || ('/activate?next=' + encodeURIComponent(window.location.pathname));
      throw new Error('请先激活本设备');
    }
    var data = await resp.json().catch(function () { return { ok: false, error: '服务器响应格式异常（HTTP ' + resp.status + '）' }; });
    if (!resp.ok && !data.error) data.error = '请求失败（HTTP ' + resp.status + '）';
    return data;
  };

  window.typesetMath = function (el) {
    if (window.MathJax && window.MathJax.typesetPromise) {
      window.MathJax.typesetPromise(el ? [el] : undefined).catch(function () {});
    }
  };

  window.showToast = function (message, type) {
    var area = document.getElementById('toast-area');
    if (!area) { alert(message); return; }
    var color = type === 'danger' ? 'danger' : (type === 'warning' ? 'warning' : 'success');
    var div = document.createElement('div');
    div.className = 'toast align-items-center text-white bg-' + color + ' border-0 show mb-2';
    div.setAttribute('role', 'alert');
    div.innerHTML = '<div class="d-flex"><div class="toast-body"></div><button type="button" class="btn-close btn-close-white me-2 m-auto" data-bs-dismiss="toast"></button></div>';
    div.querySelector('.toast-body').textContent = message;
    area.appendChild(div);
    setTimeout(function () { div.remove(); }, 4200);
  };

  function toggleAnswerPanel() {
    var p = document.getElementById('answer-panel');
    var b = document.getElementById('btn-toggle-answer');
    if (!p || !b) return;
    var hidden = p.classList.toggle('d-none');
    b.innerHTML = hidden ? '查看参考答案' : '收起参考答案';
    b.classList.toggle('btn-success', !hidden);
    b.classList.toggle('btn-outline-success', hidden);
    if (!hidden) typesetMath(p);
  }

  function toggleAnalysisPanel() {
    var p = document.getElementById('analysis-panel');
    var b = document.getElementById('btn-toggle-analysis');
    if (!p || !b) return;
    var hidden = p.classList.toggle('d-none');
    b.innerHTML = hidden ? '查看详细解析' : '收起详细解析';
    b.classList.toggle('btn-primary', !hidden);
    b.classList.toggle('btn-outline-primary', hidden);
    if (!hidden) typesetMath(p);
  }

  async function toggleFavorite(qid, btn) {
    var data = await chemFetch('/questions/' + qid + '/favorite', { method: 'POST', json: {} });
    if (!data.ok) { showToast(data.error || '收藏操作失败', 'danger'); return; }
    document.querySelectorAll('[data-action="favorite"][data-qid="' + qid + '"], #btn-toggle-fav[data-qid="' + qid + '"]').forEach(function (b) {
      b.classList.toggle('btn-chem-orange', data.is_favorite);
      b.classList.toggle('btn-outline-warning', !data.is_favorite);
      if (b.id === 'btn-toggle-fav') b.textContent = data.is_favorite ? '★ 已收藏（点击取消）' : '☆ 收藏本题';
      else b.innerHTML = data.is_favorite ? '★ 已收藏' : '☆ 收藏';
    });
  }

  async function builderAdd(qid, btn) {
    var data = await chemFetch('/api/builder/add', { method: 'POST', json: { qid: qid } });
    if (!data.ok) { showToast(data.error || '加入失败', 'warning'); return; }
    showToast(data.message || '已加入组卷篮', 'success');
    updateBasketUI(data.basket_html, data.count);
  }

  function updateBasketUI(html, count) {
    var container = document.getElementById('basket-container');
    if (container && html) container.innerHTML = html;
    document.querySelectorAll('.basket-count-text').forEach(function (el) { el.textContent = count !== undefined ? count : countFromHtml(); });
    document.querySelectorAll('.basket-count-badge').forEach(function (el) { el.textContent = count !== undefined ? count : countFromHtml(); });
  }
  function countFromHtml() {
    var c = document.getElementById('basket-container');
    return c ? c.querySelectorAll('.basket-item-row').length : 0;
  }

  async function builderAction(action, index, score) {
    var payload = { action: action };
    if (index !== undefined && index !== null) payload.index = index;
    if (score !== undefined) payload.score = score;
    var data = await chemFetch('/api/builder/action', { method: 'POST', json: payload });
    if (!data.ok) { showToast(data.error || '操作失败', 'warning'); return; }
    updateBasketUI(data.basket_html, data.count);
  }

  async function openReplaceModal(pid, itemId, qtype, grade) {
    var modalEl = document.getElementById('replaceModal');
    if (!modalEl) return;
    modalEl.dataset.itemId = itemId;
    modalEl.dataset.pid = pid;
    document.getElementById('replace-type').value = qtype || '';
    document.getElementById('replace-grade').value = grade || '';
    document.getElementById('replace-q').value = '';
    var modal = bootstrap.Modal.getOrCreateInstance(modalEl);
    modal.show();
    await loadCandidates(pid);
  }

  async function loadCandidates(pid) {
    var list = document.getElementById('candidate-list');
    list.innerHTML = '<div class="text-muted p-3">正在搜索候选试题…</div>';
    var params = new URLSearchParams({
      question_type: document.getElementById('replace-type').value || '',
      grade: document.getElementById('replace-grade').value || '',
      difficulty: document.getElementById('replace-diff').value || '',
      q: document.getElementById('replace-q').value || '',
      exclude_ids: (window.paperQuestionIds || []).join(',')
    });
    var r = await fetch('/api/questions/candidates?' + params.toString(), { headers: { 'X-Requested-With': 'XMLHttpRequest' } });
    var data = await r.json();
    if (!data.ok || !data.items.length) {
      list.innerHTML = '<div class="alert alert-light border m-2">未找到更多候选题，可清空题型或关键词筛选后重试。</div>';
      return;
    }
    var modalEl = document.getElementById('replaceModal');
    var oldId = parseInt(modalEl.dataset.oldQid || '0', 10);
    list.innerHTML = data.items.map(function (it) {
      return '<label class="d-block border rounded p-2 mb-2 candidate-item" style="cursor:pointer">' +
        '<input type="radio" name="replace_candidate" value="' + it.id + '" class="me-2">' +
        '<strong class="text-primary">' + it.question_id + '</strong> <span class="badge bg-light text-dark">' + it.question_type + '</span> ' +
        '<span class="badge bg-light text-dark">' + it.difficulty + '</span>' +
        '<div class="small mt-1 text-dark"></div>' +
        '</label>';
    }).join('');
    Array.prototype.forEach.call(list.querySelectorAll('.candidate-item'), function (lab, idx) {
      lab.querySelector('.text-dark').textContent = data.items[idx].preview;
    });
  }

  document.addEventListener('click', function (e) {
    var btn = e.target.closest('[data-action]');
    if (!btn) {
      if (e.target.closest('#btn-toggle-answer')) toggleAnswerPanel();
      if (e.target.closest('#btn-toggle-analysis')) toggleAnalysisPanel();
      if (e.target.closest('#btn-toggle-fav')) {
        var fbtn = e.target.closest('#btn-toggle-fav');
        toggleFavorite(fbtn.dataset.qid, fbtn);
      }
      var ins = e.target.closest('[data-insert-target]');
      if (ins) {
        var ta = document.getElementById(ins.dataset.insertTarget);
        if (ta) {
          var txt = ins.dataset.insertText || '';
          var start = ta.selectionStart || 0, end = ta.selectionEnd || 0;
          ta.value = ta.value.slice(0, start) + txt + ta.value.slice(end);
          ta.focus();
          ta.selectionStart = ta.selectionEnd = start + txt.length;
        }
      }
      var moveQ = e.target.closest('[data-print-window]');
      if (moveQ) window.print();
      return;
    }
    var act = btn.dataset.action;
    if (act === 'basket-add') {
      e.preventDefault();
      builderAdd(btn.dataset.qid, btn);
    } else if (act === 'favorite') {
      e.preventDefault();
      toggleFavorite(btn.dataset.qid, btn);
    } else if (act === 'basket-remove' || act === 'basket-up' || act === 'basket-down' || act === 'basket-sort' || act === 'basket-clear') {
      e.preventDefault();
      var idx = btn.dataset.index !== undefined ? parseInt(btn.dataset.index, 10) : null;
      var map = { 'basket-remove': 'remove', 'basket-up': 'up', 'basket-down': 'down', 'basket-sort': 'sort_by_type', 'basket-clear': 'clear' };
      if (act === 'basket-clear' && !confirm('确定清空组卷篮中的全部试题吗？')) return;
      builderAction(map[act], idx);
    }
  });

  document.addEventListener('change', function (e) {
    var inp = e.target.closest('.basket-score-input');
    if (inp) {
      builderAction('score', parseInt(inp.dataset.index, 10), parseFloat(inp.value));
    }
  });

  // 化学快捷输入工具条
  window.initChemToolbar = function (container) {
    (container || document).querySelectorAll('.chem-toolbar[data-target]').forEach(function (bar) {
      bar.querySelectorAll('button[data-snippet]').forEach(function (b) {
        b.addEventListener('click', function (ev) {
          ev.preventDefault();
          var ta = document.getElementById(bar.dataset.target);
          if (!ta) return;
          var snippet = b.dataset.snippet;
          var start = ta.selectionStart || 0, end = ta.selectionEnd || 0;
          ta.value = ta.value.slice(0, start) + snippet + ta.value.slice(end);
          ta.focus();
          ta.selectionStart = ta.selectionEnd = start + snippet.length;
        });
      });
    });
  };
  document.addEventListener('DOMContentLoaded', function () {
    initChemToolbar();

    // 题目详情单题在线练习
    var practiceBtn = document.getElementById('btn-practice-submit');
    if (practiceBtn) {
      async function doPractice(selfCorrect) {
        var qid = practiceBtn.dataset.qid;
        var ans = '';
        document.querySelectorAll('input[name="practice_opt"]:checked').forEach(function (c) { ans += c.value; });
        var ta = document.getElementById('practice-answer');
        if (ta && !ans) ans = ta.value;
        if (!ans.trim() && selfCorrect === undefined) { showToast('请先填写或选择你的答案', 'warning'); return; }
        var payload = { answer: ans };
        if (selfCorrect !== undefined) { payload.self_correct = selfCorrect ? 1 : 0; payload.answer = practiceBtn.dataset.lastAns || ans; }
        else practiceBtn.dataset.lastAns = ans;
        practiceBtn.disabled = true;
        try {
          var d = await chemFetch('/questions/' + qid + '/practice', { method: 'POST', json: payload });
          if (!d.ok) { showToast(d.error || '提交失败', 'danger'); return; }
          var box = document.getElementById('practice-result');
          box.classList.remove('d-none');
          var head = '';
          if (d.needs_self_check) head = '<div class="alert alert-info mb-2">主观题请对照下方参考答案自评（本次未自动计入错题本）：</div>';
          else head = d.correct ? '<div class="alert alert-success mb-2"><strong>回答正确！</strong> 本题得分：' + d.score + ' / ' + d.max_score + '</div>' : '<div class="alert alert-danger mb-2"><strong>回答错误（或需核对）</strong>，已自动记入错题本（若判断需调整可在错题本操作）。</div>';
          box.innerHTML = head +
            '<h6 class="text-success fw-bold mt-2">参考答案</h6><div class="answer-body border rounded p-2 bg-white">' + d.answer_html + '</div>' +
            '<h6 class="text-primary fw-bold mt-3">详细解析</h6><div class="analysis-body border rounded p-2 bg-white">' + d.analysis_html + '</div>' +
            (d.needs_self_check ? '<div class="mt-3"><button type="button" class="btn btn-success btn-sm me-2" id="self-right">我答对了</button><button type="button" class="btn btn-danger btn-sm" id="self-wrong">我答错了</button></div>' : '');
          typesetMath(box);
          if (d.needs_self_check) {
            document.getElementById('self-right').onclick = function () { doPractice(true); };
            document.getElementById('self-wrong').onclick = function () { doPractice(false); };
          } else {
            practiceBtn.textContent = '再次练习提交';
          }
        } finally { practiceBtn.disabled = false; }
      }
      practiceBtn.addEventListener('click', function () { doPractice(undefined); });
    }

    // 手动组卷预览弹窗
    var previewBtn = document.getElementById('btn-builder-preview');
    if (previewBtn) {
      previewBtn.addEventListener('click', async function () {
        var ver = document.getElementById('builder-preview-version').value;
        var title = document.getElementById('builder-title') ? document.getElementById('builder-title').value : '未保存组卷预览';
        var data = await chemFetch('/api/builder/preview?version=' + encodeURIComponent(ver) + '&title=' + encodeURIComponent(title), { method: 'GET' });
        if (!data.ok) { showToast('预览生成失败', 'danger'); return; }
        document.getElementById('builderPreviewBody').innerHTML = data.html;
        typesetMath(document.getElementById('builderPreviewBody'));
        bootstrap.Modal.getOrCreateInstance(document.getElementById('builderPreviewModal')).show();
      });
    }

    // 智能组卷动态联动
    var tcInputs = document.querySelectorAll('.type-count-input');
    if (tcInputs.length) {
      var updateTotals = function () {
        var totalN = 0, totalScore = 0, diffSum = 0;
        document.querySelectorAll('.type-count-input').forEach(function (inp) {
          var n = parseInt(inp.value || '0', 10) || 0;
          totalN += n;
          var scInp = document.querySelector('.type-score-input[data-qt="' + inp.dataset.qt + '"]');
          var sc = scInp ? (parseFloat(scInp.value || '0') || 0) : 0;
          totalScore += n * sc;
        });
        document.querySelectorAll('.diff-ratio-input').forEach(function (inp) { diffSum += parseFloat(inp.value || '0') || 0; });
        var elN = document.getElementById('smart-calc-count'), elS = document.getElementById('smart-calc-score'), elD = document.getElementById('smart-calc-diff');
        if (elN) elN.textContent = totalN;
        if (elS) elS.textContent = totalScore.toFixed(1).replace(/\.0$/, '');
        if (elD) { elD.textContent = diffSum + '%'; elD.className = diffSum === 100 ? 'text-success fw-bold' : 'text-warning fw-bold'; }
      };
      document.querySelectorAll('.type-count-input, .type-score-input, .diff-ratio-input').forEach(function (i) { i.addEventListener('input', updateTotals); });
      var presetBtn = document.getElementById('btn-fill-preset');
      if (presetBtn) {
        presetBtn.addEventListener('click', function () {
          var preset = { '单项选择题': [14, 3], '不定项选择题': [0, 3], '填空题': [2, 6], '实验题': [2, 12], '推断题': [0, 8], '工艺流程题': [1, 12], '计算题': [0, 12], '综合题': [0, 12] };
          // 用户提示词示例：选择题14道 + 填空4道 + 实验2道 + 综合2道
          document.querySelectorAll('.type-count-input').forEach(function (inp) {
            var map = { '单项选择题': 14, '填空题': 4, '实验题': 2, '综合题': 2 };
            inp.value = map[inp.dataset.qt] !== undefined ? map[inp.dataset.qt] : 0;
          });
          var scoreMap = { '单项选择题': 3, '填空题': 6, '实验题': 12, '综合题': 12 };
          document.querySelectorAll('.type-score-input').forEach(function (inp) { inp.value = scoreMap[inp.dataset.qt] || 3; });
          var dmap = { '基础': 30, '中等': 50, '较难': 20, '高考压轴': 0 };
          document.querySelectorAll('.diff-ratio-input').forEach(function (inp) { inp.value = dmap[inp.dataset.diff] || 0; });
          var totalInp = document.querySelector('input[name="total_score"]'); if (totalInp) totalInp.value = 100;
          var nInp = document.querySelector('input[name="total_questions"]'); if (nInp) nInp.value = 22;
          updateTotals();
          showToast('已填入示例配比：选择14+填空4+实验2+综合2，难度 30%/50%/20%。目标总分由系统自动按题型与难度折算为 100 分。', 'success');
        });
      }
      updateTotals();
    }

    // 试卷替换弹窗
    window.openReplace = openReplaceModal;
    var searchCandBtn = document.getElementById('btn-candidate-search');
    if (searchCandBtn) {
      searchCandBtn.addEventListener('click', function () {
        var m = document.getElementById('replaceModal');
        loadCandidates(parseInt(m.dataset.pid, 10));
      });
      var confirmReplace = document.getElementById('btn-confirm-replace');
      confirmReplace.addEventListener('click', async function () {
        var m = document.getElementById('replaceModal');
        var chosen = document.querySelector('input[name="replace_candidate"]:checked');
        if (!chosen) { showToast('请先选择一道替换试题', 'warning'); return; }
        var data = await chemFetch('/papers/' + m.dataset.pid + '/replace', { method: 'POST', json: { paper_question_id: parseInt(m.dataset.itemId, 10), new_question_id: parseInt(chosen.value, 10), keep_score: document.getElementById('replace-keep-score').checked } });
        if (!data.ok) { showToast(data.error || '替换失败', 'danger'); return; }
        showToast('替换成功，正在刷新试卷…', 'success');
        setTimeout(function () { window.location.reload(); }, 600);
      });
    }

    // 主观题自评
    document.querySelectorAll('[data-self-grade]').forEach(function (btn) {
      btn.addEventListener('click', async function () {
        var rid = btn.dataset.rid, qpk = btn.dataset.qpk, correct = btn.dataset.correct;
        var d = await chemFetch('/exam-records/' + rid + '/self-grade', { method: 'POST', json: { question_pk: parseInt(qpk, 10), correct: correct } });
        if (!d.ok) { showToast(d.error || '自评失败', 'danger'); return; }
        showToast('自评结果已保存，错题本已同步更新。', 'success');
        setTimeout(function () { window.location.reload(); }, 500);
      });
    });

    // 导入任务实时控制与 Serverless 单步推进
    var taskRoot = document.getElementById('task-detail-root');
    if (taskRoot) {
      var tid = parseInt(taskRoot.dataset.taskId, 10);
      var stepRunning = false;
      var stepTimer = null;
      var pollTimer = null;

      function renderTaskState(t) {
        var pct = document.getElementById('task-progress-bar');
        if (pct) { pct.style.width = t.percent + '%'; pct.textContent = t.percent + '%'; }
        var map = { total: t.total, processed: t.processed, success: t.success, failed: t.failed, duplicates: t.duplicates };
        Object.keys(map).forEach(function (k) { var el = document.getElementById('task-count-' + k); if (el) el.textContent = map[k]; });
        var st = document.getElementById('task-status-text');
        if (st) st.textContent = t.status;
        var cur = document.getElementById('task-current-item');
        if (cur) cur.textContent = t.current_item || '';
        var log = document.getElementById('task-error-log');
        if (log) log.textContent = t.error_log || '（暂无错误日志）';
      }

      async function taskAction(action, extra) {
        var payload = Object.assign({ action: action }, extra || {});
        return await chemFetch('/importer/tasks/' + tid + '/action', { method: 'POST', json: payload });
      }

      async function runStepsLoop() {
        if (stepRunning) return;
        stepRunning = true;
        try {
          while (true) {
            var d = await taskAction('step', { batch_size: 1 });
            if (!d.ok) { showToast(d.error || '单步执行失败', 'danger'); break; }
            renderTaskState(d.task);
            if (d.done) {
              showToast('导入任务处理结束（当前状态：' + d.task.status + '），刷新以查看最新条目。', 'success');
              setTimeout(function () { window.location.reload(); }, 1000);
              break;
            }
          }
        } finally { stepRunning = false; }
      }

      document.querySelectorAll('[data-task-action]').forEach(function (btn) {
        btn.addEventListener('click', async function () {
          var act = btn.dataset.taskAction;
          var d = await taskAction(act);
          if (!d.ok) { showToast(d.error || '操作失败', 'danger'); return; }
          renderTaskState(d.task);
          if (d.message) showToast(d.message, 'info');
          if (act === 'step' || d.need_step || (act === 'resume' && taskRoot.dataset.serverless === '1')) {
            runStepsLoop();
          } else if (act === 'retry') {
            showToast('失败项已重置，点击“开始/继续运行”执行。', 'info');
          } else if (act === 'cancel' || act === 'pause') {
            setTimeout(function () { window.location.reload(); }, 600);
          }
        });
      });

      var manualStepBtn = document.getElementById('btn-manual-step-loop');
      if (manualStepBtn) manualStepBtn.addEventListener('click', runStepsLoop);

      if (taskRoot.dataset.autorun === '1') runStepsLoop();

      pollTimer = setInterval(async function () {
        try {
          var r = await fetch('/importer/tasks/' + tid + '/status', { headers: { 'X-Requested-With': 'XMLHttpRequest' } });
          var d = await r.json();
          if (d.ok) {
            renderTaskState(d.task);
            if (['completed', 'cancelled', 'failed'].includes(d.task.status)) clearInterval(pollTimer);
          }
        } catch (err) {}
      }, 3000);
    }

    // 任务列表自动刷新（有进行中任务时）
    var listAuto = document.getElementById('tasks-autorefresh');
    if (listAuto) {
      setInterval(function () {
        if (document.visibilityState === 'visible') window.location.reload();
      }, 8000);
    }

    // 激活码明文查看
    var revealCodeBtn = document.getElementById('btn-reveal-code');
    if (revealCodeBtn) {
      revealCodeBtn.addEventListener('click', async function () {
        var target = document.getElementById('my-code-plain');
        if (target.dataset.shown === '1') { target.textContent = target.dataset.masked; target.dataset.shown = '0'; return; }
        var d = await chemFetch('/api/me/activation-code', { method: 'GET' });
        if (d.ok) { target.dataset.masked = target.textContent; target.textContent = d.code; target.dataset.shown = '1'; typesetMath(); }
      });
    }
    document.querySelectorAll('[data-copy-text]').forEach(function (b) {
      b.addEventListener('click', function () {
        var txt = b.dataset.copyText;
        if (navigator.clipboard && navigator.clipboard.writeText) {
          navigator.clipboard.writeText(txt).then(function () { showToast('已复制：' + txt, 'success'); });
        } else { showToast('请手动复制：' + txt, 'info'); }
      });
    });

    // 在线考试倒计时
    var examForm = document.getElementById('online-exam-form');
    if (examForm) {
      var totalSec = parseInt(examForm.dataset.durationSec || '3600', 10);
      var startTs = Date.now();
      var timerEl = document.getElementById('exam-timer');
      function tick() {
        var elapsed = Math.floor((Date.now() - startTs) / 1000);
        var remain = Math.max(0, totalSec - elapsed);
        var mm = String(Math.floor(remain / 60)).padStart(2, '0');
        var ss = String(remain % 60).padStart(2, '0');
        if (timerEl) timerEl.textContent = mm + ':' + ss + '（已用 ' + Math.floor(elapsed / 60) + ' 分钟）';
        var durInp = document.getElementById('duration-seconds-input');
        if (durInp) durInp.value = elapsed;
      }
      setInterval(tick, 1000); tick();
      examForm.addEventListener('submit', function (e) {
        if (!confirm('确认交卷吗？交卷后客观题将自动批改。')) e.preventDefault();
      });
    }

    // 打印页自动触发打印
    if (document.body.dataset.autoprint === '1') {
      setTimeout(function () { window.print(); }, 800);
    }
  });
})();
