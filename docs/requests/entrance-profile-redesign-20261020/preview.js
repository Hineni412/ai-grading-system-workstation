(() => {
  'use strict';
  const volumes = window.previewVolumes;
  const topics = window.previewTopics;
  const allQuestions = window.previewQuestions;
  const topicById = new Map(topics.map(topic => [topic.id, topic]));
  const selected = new Map();
  const pickIndices = new Map();
  const tierLabels = { basic: '基础', mid: '中档', hard: '提高' };
  const tierColors = { basic: '#bcd6da', mid: '#5f9aa5', hard: '#12616d' };
  const semester = document.querySelector('#semester');
  const sampleSize = document.querySelector('#sample-size');
  let questions = [];
  let years = [];
  let current = 2;

  function topicQuestions(id) {
    return questions.filter(question => question.topics.includes(id))
      .sort((a, b) => b.year - a.year || a.number - b.number);
  }

  function volumeQuestions(index) {
    return questions.filter(question => question.topics.some(id => topicById.get(id).volume === index));
  }

  function questionScope(question) {
    return [...new Set(question.topics.map(id => topicById.get(id).volume))].sort((a, b) => a - b);
  }

  function showQuestion(root, volumeIndex) {
    const topic = topicById.get(selected.get(volumeIndex));
    const list = topicQuestions(topic.id);
    const index = Math.min(pickIndices.get(volumeIndex) || 0, list.length - 1);
    pickIndices.set(volumeIndex, index);
    const question = list[index];
    const scope = questionScope(question);
    const future = scope.filter(value => value > current);
    const host = root.querySelector('.example');
    host.innerHTML = `
      <div class="example-head">
        <h4>${topic.name} · 样题</h4>
        <div class="question-nav">
          <button type="button" data-step="-1" aria-label="${volumes[volumeIndex].short}：上一道样题" ${index === 0 ? 'disabled' : ''}>上一题</button>
          <span>${index + 1} / ${list.length}</span>
          <button type="button" data-step="1" aria-label="${volumes[volumeIndex].short}：下一道样题" ${index === list.length - 1 ? 'disabled' : ''}>下一题</button>
        </div>
      </div>
      <p class="question-meta"><span>${question.source} · 第 ${question.number} 题</span><span>${tierLabels[question.tier]}</span><span>合成试题</span></p>
      <p class="question-task"><strong>怎么考</strong><span>${question.type}。${topic.task}。</span></p>
      <div class="question-text">${question.body}</div>
      <p class="question-scope">${scope.length > 1 ? '跨学期综合 · ' : '直接考查 · '}${question.topics.map(id => `${topicById.get(id).name}（${volumes[topicById.get(id).volume].short}）`).join('、')}</p>
      ${future.length ? `<p class="future-note">本题还涉及${future.map(value => volumes[value].short).join('、')}。保留完整小问供分析；不能据此认定整题适合当前练习。</p>` : ''}
      <details class="answer"><summary>查看答案与解析</summary><p>${question.answer}</p></details>`;
    host.querySelectorAll('[data-step]').forEach(button => {
      button.addEventListener('click', () => {
        const step = Number(button.dataset.step);
        pickIndices.set(volumeIndex, index + step);
        showQuestion(root, volumeIndex);
        const next = host.querySelector(`[data-step="${step}"]`);
        if (next && !next.disabled) next.focus({ preventScroll: true });
        else host.querySelector('.answer summary').focus({ preventScroll: true });
      });
    });
  }

  function buildVolume(index) {
    const root = document.querySelector('#report-template').content.firstElementChild.cloneNode(true);
    const volumeTopics = topics.filter(topic => topic.volume === index && topicQuestions(topic.id).length);
    const rows = volumeTopics.map(topic => {
      const matches = topicQuestions(topic.id);
      return { topic, matches, covered: new Set(matches.map(question => question.year)).size };
    }).sort((a, b) => b.covered - a.covered || b.matches.length - a.matches.length);
    const ownQuestions = volumeQuestions(index);
    const max = Math.max(...rows.map(row => row.matches.length), 1);
    const selectedTopic = selected.get(index);
    if (!rows.some(row => row.topic.id === selectedTopic)) selected.set(index, rows[0].topic.id);
    root.dataset.volume = index;
    root.querySelector('h3').textContent = volumes[index].label;
    root.querySelector('.volume-heading > span').textContent = `涉及 ${ownQuestions.length} 个题次 · 完整分析与样题`;
    root.querySelector('.sample-unit').textContent = `${years.length} 套示例卷`;
    root.querySelector('.year-label').textContent = years.length > 1 ? '出现年份' : '本卷出现';
    root.querySelector('.chart-rows').innerHTML = rows.map(({ topic, matches, covered }) => `
      <button type="button" class="topic-button" data-topic="${topic.id}" aria-pressed="${selected.get(index) === topic.id}"
        aria-label="${topic.name}，${matches.length} 个题次，出现在 ${covered} 套参照卷中，总计 ${years.length} 套，点击查看样题">
        <span class="topic-name">${topic.name}<span class="topic-bar"><span class="topic-track" aria-hidden="true"><i style="width:${matches.length / max * 100}%"></i></span><small>${matches.length} 题次</small></span></span>
        <span class="years">${years.map(year => `<span class="${matches.some(q => q.year === year) ? '' : 'absent'}">${String(year).slice(2)}</span>`).join('')}</span>
        <strong class="coverage">${covered}/${years.length} <small>套</small></strong>
      </button>`).join('');
    const counts = Object.fromEntries(Object.keys(tierLabels).map(tier => [tier, ownQuestions.filter(question => question.tier === tier).length]));
    root.querySelector('.difficulty-track').innerHTML = Object.entries(counts)
      .filter(([, count]) => count > 0)
      .map(([tier, count]) => `<span style="width:${count / ownQuestions.length * 100}%;background:${tierColors[tier]}" title="${tierLabels[tier]} ${count} 题次"></span>`).join('');
    root.querySelector('.difficulty-labels').textContent = Object.entries(counts)
      .map(([tier, count]) => `${tierLabels[tier]} ${count} 题次`).join('　／　') + `（本册内去重，共 ${ownQuestions.length} 题次）`;
    root.querySelectorAll('[data-topic]').forEach(button => {
      button.addEventListener('click', () => {
        selected.set(index, button.dataset.topic);
        pickIndices.set(index, 0);
        root.querySelectorAll('[data-topic]').forEach(item => item.setAttribute('aria-pressed', String(item === button)));
        showQuestion(root, index);
      });
    });
    showQuestion(root, index);
    return root;
  }

  function render() {
    current = Number(semester.value);
    years = Number(sampleSize.value) === 1 ? [2026] : [2024, 2025, 2026];
    questions = allQuestions.filter(question => years.includes(question.year));
    const scoped = questions.filter(question => question.topics.some(id => topicById.get(id).volume <= current));
    selected.clear();
    pickIndices.clear();
    document.querySelector('#report-title').textContent = `${volumes[current].short} · 中考考情`;
    document.querySelector('#report-scope').textContent = `分析范围：七上至${volumes[current].short}　·　${years.length} 套参照卷　·　纳入 ${scoped.length} / ${questions.length} 个参考题次（示例）`;
    document.querySelector('#sample-note').textContent = years.length === 1
      ? '目前只有 1 套示例卷：下方展示本卷考查内容，不作历年高频或趋势判断。'
      : '下方仅描述这 3 套示例卷的出现情况，不代表未来必考；年份列为 2024—2026 年。';
    document.querySelector('#source-list').innerHTML = [...years].reverse().map(year => `<li>${year} 年布局示例卷 · ${questions.filter(question => question.year === year).length} 个参考题次</li>`).join('');
    document.querySelector('#current-heading').textContent = `${volumes[current].label} · 先看本学期`;
    document.querySelector('#earlier-subtitle').textContent = `${volumes.slice(0, current).map(volume => volume.short).join('、')}都参加分析。以下按最近学期在前排列，保留各册图表与完整样题。`;
    document.querySelector('#current-report').replaceChildren(buildVolume(current));
    document.querySelector('#earlier-reports').replaceChildren(...Array.from({ length: current }, (_, index) => buildVolume(current - index - 1)));
  }

  semester.addEventListener('change', render);
  sampleSize.addEventListener('change', render);
  render();
})();
