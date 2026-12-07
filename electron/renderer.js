const api = window.pointCutter;
const byId = (id) => document.getElementById(id);
const controls = ['source-pick', 'output-pick', 'load', 'run'].map(byId);
const filterInputs = ['duration-min', 'duration-max', 'hits-min', 'hits-max'].map(byId);
const sides = new Map([['red', '红方'], ['blue', '蓝方']]);
const inferredFrom = new Map([
  ['game_end_inferred', '计分牌在局末清零，根据清零前比分和胜分规则推断。'],
  ['serve_change_inferred', '比分个位被画面边缘截断，根据发球指示变化推断。'],
]);
let hasSource = false;

function setStatus(message, error = false) {
  const status = byId('status');
  status.textContent = message;
  status.classList.toggle('error', error);
}

function setPath(id, value) {
  byId(id).textContent = value;
  byId(id).title = value;
}

function startTime(seconds) {
  const tenths = Math.round(Number(seconds) * 10);
  const minutes = Math.floor(tenths / 600);
  const remaining = (tenths % 600) / 10;
  return `${String(minutes).padStart(2, '0')}:${remaining.toFixed(1).padStart(4, '0')}`;
}

function duration(seconds) {
  return `${Number(seconds).toFixed(2)} 秒`;
}

function scorerLabel(point, includeAction = false) {
  const side = sides.get(point.winner);
  if (!side) return '未判定';
  return side + (includeAction ? '得分' : '') + (inferredFrom.has(point.boundary) ? '（推断）' : '');
}

function selectPoint(point, button, autoplay) {
  byId('rows').querySelector('[aria-current="true"]')?.removeAttribute('aria-current');
  button.setAttribute('aria-current', 'true');
  const player = byId('player');
  player.hidden = false;
  byId('player-empty').hidden = true;
  byId('playback-info').hidden = false;
  byId('current').textContent = button.textContent;
  const hitLabel = Number.isInteger(point.racket_hits) ? `${point.racket_hits} 板` : '板数未知';
  byId('timing').textContent = `原片 ${startTime(point.start_sec)} · ${duration(point.duration_sec)} · ${hitLabel} · ${scorerLabel(point, true)}`;
  player.src = point.url;
  if (autoplay) player.play().catch(() => {});
}

function inRange(value, min, max) {
  if (min === '' && max === '') return true;
  if (value === '') return false;
  return (min === '' || Number(value) >= Number(min))
    && (max === '' || Number(value) <= Number(max));
}

function filterResults() {
  const [minDuration, maxDuration, minHits, maxHits] = filterInputs.map((input) => input.value);
  const rows = [...byId('rows').rows];
  let matching = 0;
  for (const row of rows) {
    row.hidden = !inRange(row.dataset.seconds, minDuration, maxDuration)
      || !inRange(row.dataset.hits, minHits, maxHits);
    if (!row.hidden) matching++;
  }
  byId('matches').textContent = `${matching} / ${rows.length} 球`;
  byId('list-empty').textContent = '没有符合筛选条件的片段。';
  byId('list-empty').hidden = matching !== 0;
  byId('clear').disabled = filterInputs.every((input) => input.value === '');
}

function showResults(result) {
  const body = byId('rows');
  const rows = document.createDocumentFragment();
  let firstButton;
  for (const point of result.points) {
    const row = document.createElement('tr');
    const button = document.createElement('button');
    button.className = 'clip-button';
    button.textContent = `第 ${point.game} 局 · 第 ${point.point} 球`;
    button.addEventListener('click', () => selectPoint(point, button, true));
    row.insertCell().append(button);
    row.insertCell().textContent = startTime(point.start_sec);
    row.insertCell().textContent = duration(point.duration_sec);
    row.insertCell().textContent = point.racket_hits ?? '—';
    const scorer = row.insertCell();
    scorer.className = sides.has(point.winner) ? `scorer-${point.winner}` : 'scorer-unknown';
    scorer.textContent = scorerLabel(point);
    if (sides.has(point.winner)) {
      scorer.title = inferredFrom.get(point.boundary) || '计分牌显示该方加分。';
    }
    row.dataset.seconds = Number(point.duration_sec).toFixed(2);
    row.dataset.hits = point.racket_hits ?? '';
    rows.append(row);
    firstButton ??= button;
  }
  body.replaceChildren(rows);
  byId('summary').textContent = `${result.points.length} 球 · ${result.source}`;
  byId('summary').hidden = false;
  byId('result-actions').hidden = false;
  byId('filters').hidden = false;
  filterResults();
  selectPoint(result.points[0], firstButton, false);
}

function bind(id, callback) {
  byId(id).addEventListener('click', async () => {
    try {
      await callback();
    } catch (error) {
      setStatus(error.message.replace(/^Error invoking remote method '[^']+': Error: /, ''), true);
    }
  });
}

bind('source-pick', async () => {
  const selected = await api.chooseInput();
  if (!selected) return;
  hasSource = true;
  setPath('source', selected.source);
  setPath('output', selected.output);
  byId('run').disabled = false;
  setStatus('可以开始切分');
});
bind('output-pick', async () => {
  const directory = await api.chooseOutput();
  if (directory) setPath('output', directory);
});
bind('run', async () => {
  controls.forEach((button) => { button.disabled = true; });
  byId('run').textContent = '正在切分…';
  setStatus('正在定位计分牌');
  try {
    const result = await api.run();
    showResults(result);
    setStatus(`已导出 ${result.points.length} 个片段`);
  } finally {
    controls.forEach((button) => { button.disabled = false; });
    byId('run').disabled = !hasSource;
    byId('run').textContent = '开始切分';
  }
});
bind('load', async () => {
  const result = await api.load();
  if (result) {
    showResults(result);
    setStatus(`已打开 ${result.points.length} 个片段`);
  }
});
bind('folder', async () => {
  const error = await api.reveal();
  if (error) throw new Error(error);
});
bind('report', async () => {
  const error = await api.report();
  if (error) throw new Error(error);
});
filterInputs.forEach((input) => input.addEventListener('input', filterResults));
byId('clear').addEventListener('click', () => {
  filterInputs.forEach((input) => { input.value = ''; });
  filterResults();
});
api.onProgress((message) => setStatus(message));
