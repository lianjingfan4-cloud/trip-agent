/* Trip Agent · 一句话旅行 Demo. No framework, no build step. */
const $ = id => document.getElementById(id);
const esc = value => String(value ?? '').replace(/[&<>"']/g, char => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
const money = value => '¥' + Math.round(Number(value) || 0).toLocaleString('zh-CN');
const KEY = 'trip-agent-v1';
const BUDGET_COLORS = {activities:'#c26a3d', meals:'#d9a441', lodging:'#4f7f6b', transport:'#5c7f9e'};
const BUDGET_LABELS = {activities:'景点体验', meals:'餐饮', lodging:'住宿', transport:'交通'};
const WEATHER_NAMES = code => code == null ? '天气未知' : code === 0 ? '晴' : code <= 3 ? '多云' : code <= 48 ? '雾' : code <= 67 ? '雨' : code <= 77 ? '雪' : code <= 82 ? '阵雨' : code <= 86 ? '阵雪' : code <= 99 ? '雷雨' : '天气未知';
const WEATHER_ICONS = code => code == null ? '◌' : code === 0 ? '☀️' : code <= 3 ? '⛅' : code <= 48 ? '🌫️' : code <= 67 ? '🌧️' : code <= 77 ? '❄️' : code <= 82 ? '🌦️' : code <= 86 ? '🌨️' : '⛈️';
const state = {health:false, offline:false, model:'', provider:'模型服务', parsed:null, trip:null, dayIndex:0, demo:false, demoReason:'', loading:false};
let progressTimer = null;
let loadingStarted = 0;

/* ------------------------------------------------------------------ dates */
function addDays(iso, count) {
  const d = new Date(`${iso}T00:00:00Z`);
  d.setUTCDate(d.getUTCDate() + count);
  return d.toISOString().slice(0, 10);
}
function dateLabel(iso) {
  if (!iso) return '';
  return `${Number(iso.slice(5, 7))}月${Number(iso.slice(8, 10))}日`;
}
function dateRange(trip) {
  if (!trip.start_date) return '';
  return `${trip.start_date} 至 ${trip.end_date} · ${trip.duration} 天`;
}

/* ------------------------------------------------------------------ generic helpers */
function toast(text) {
  const node = $('toast');
  node.textContent = text;
  node.classList.add('show');
  clearTimeout(toast._timer);
  toast._timer = setTimeout(() => node.classList.remove('show'), 3200);
}
function download(name, content, type) {
  const url = URL.createObjectURL(new Blob([content], {type: `${type};charset=utf-8`}));
  const a = document.createElement('a'); a.href = url; a.download = name; a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
function setLoading(isLoading) {
  state.loading = isLoading;
  $('use-profile').disabled = isLoading;
  $('wish').readOnly = isLoading;
  $('examples').querySelectorAll('button').forEach(button => { button.disabled = isLoading; });
  document.body.classList.toggle('is-loading', isLoading);
  const button = $('submit-wish');
  button.disabled = isLoading;
  button.innerHTML = isLoading ? '<span>正在规划…</span><i aria-hidden="true">···</i>' : '<span>生成我的行程</span><i aria-hidden="true">→</i>';
}
function startProgress() {
  $('progress').hidden = false;
  loadingStarted = Date.now();
  $('sample-only').disabled = true;
  clearInterval(progressTimer);
  $('progress-title').textContent = '准备行程…';
  $('progress-time').textContent = '用时 0s';
  progressTimer = setInterval(() => {
    const seconds = Math.floor((Date.now() - loadingStarted) / 1000);
    $('progress-time').textContent = `用时 ${seconds}s`;
  }, 1000);
}
function stopProgress() { $('sample-only').disabled = false; clearInterval(progressTimer); $('progress').hidden = true; }

/* ------------------------------------------------------------------ health / sample */
function paintHealth() {
  $('profile-option').hidden = !state.health || !activeTripProfile();
  if ($('profile-option').hidden) $('use-profile').checked = false;
  const pill = $('ai-status');
  pill.classList.remove('ai-checking','ai-ready','ai-offline');
  if (state.health) {
    pill.classList.add('ai-ready');
    pill.title = '已配置 ' + state.provider + ' 密钥，在线生成会产生费用';
    pill.innerHTML = '<i aria-hidden="true"></i><span>' + esc(state.model) + ' · 已配置</span>';
  } else {
    pill.classList.add('ai-offline');
    pill.title = state.offline ? '暂时连不上行程服务，稍后再试' : '未检测到 ' + state.provider + ' 密钥，将展示本地演示样例';
    pill.innerHTML = '<i aria-hidden="true"></i><span>' + (state.offline ? '服务未连接' : '演示样例模式') + '</span>';
  }
}
async function loadHealth() {
  let offline = false;
  try {
  const response = await fetch(tripUrl('/api/health'), {cache:'no-store', headers:{'X-Pinggy-No-Screen':'true'}});
    const data = await response.json();
    state.health = !!data.ready; state.model = data.model || ''; state.provider = data.provider || '模型服务';
  } catch { state.health = false; offline = true; }
  state.offline = offline && !state.health;
  paintHealth();
}
/* ------------------------------------------------------------------ cost helpers */
function dayTotal(day) {
  return (Number(day.transport_cost) || 0)
    + (day.activities || []).reduce((sum, item) => sum + (Number(item.cost) || 0), 0)
    + (day.meals || []).reduce((sum, item) => sum + (Number(item.cost) || 0), 0)
    + (Number(day.lodging && day.lodging.cost) || 0)
    + (day.travel_legs || []).reduce((sum, leg) => sum + (Number(leg.cost) || 0), 0);
}
function costCategories(trip) {
  const result = {activities:0, meals:0, lodging:0, transport:0};
  for (const day of trip.days || []) {
    result.activities += (day.activities || []).reduce((sum, item) => sum + (Number(item.cost) || 0), 0);
    result.meals += (day.meals || []).reduce((sum, item) => sum + (Number(item.cost) || 0), 0);
    result.lodging += Number(day.lodging && day.lodging.cost) || 0;
    result.transport += (Number(day.transport_cost) || 0) + (day.travel_legs || []).reduce((sum, leg) => sum + (Number(leg.cost) || 0), 0);
  }
  return result;
}
function totalCost(trip) { return Object.values(costCategories(trip)).reduce((a,b) => a + b, 0); }
/* ------------------------------------------------------------------ result rendering */
function budgetDonutHtml(trip) {
  const cats = costCategories(trip);
  const total = Math.max(1, Object.values(cats).reduce((a,b) => a + b, 0));
  let cursor = 0;
  const stops = [];
  for (const key of ['activities','meals','lodging','transport']) {
    const pct = cats[key] / total * 100;
    if (pct > 0) stops.push(`${BUDGET_COLORS[key]} ${cursor.toFixed(2)}% ${(cursor + pct).toFixed(2)}%`);
    cursor += pct;
  }
  const gradient = `conic-gradient(${stops.length ? stops.join(',') : '#dbe6ee 0 100%'})`;
  const legend = ['activities','meals','lodging','transport'].map(key => `<div class="legend-row"><i style="background:${BUDGET_COLORS[key]}"></i><span>${BUDGET_LABELS[key]}</span><b>${money(cats[key])}</b><small>${Math.round(cats[key] / total * 100)}%</small></div>`).join('');
  return `<div class="budget-flex"><div class="donut" style="background:${gradient}"><div class="donut-center"><small>预计花费</small><strong>${money(total)}</strong></div></div><div class="legend">${legend}</div></div>`;
}
function checksHtml(trip) {
  const items = Array.isArray(trip.checks && trip.checks.items) ? trip.checks.items : [];
  if (!items.length) return '<p class="trip-note">这份行程没有附带结构化检查结果。</p>';
  return `<ul class="check-list">${items.map(item => {
    const good = item.status === 'passed';
    return `<li class="check-item ${good ? 'pass' : 'unverified'}"><span class="check-mark">${good ? '✓' : '!'}</span><div><strong>${esc(item.label)}</strong><small>${esc(item.detail || '')}</small></div></li>`;
  }).join('')}</ul>`;
}
function weatherHtml(trip) {
  const days = trip.weather && trip.weather.days ? trip.weather.days : {};
  const keys = Object.keys(days).sort();
  if (!keys.length) return `<p class="weather-note">${esc(trip.weather_error || '暂无天气预报：目的地未找到、服务不可用或日期超出未来 16 天。')}</p>`;
  return `<ul class="weather-list">${keys.map(key => { const w = days[key]; return `<li><span class="w-icon">${WEATHER_ICONS(w.code)}</span><span class="w-date">${dateLabel(key)}</span><span class="w-temp">${esc(w.low ?? "—")}–${esc(w.high ?? "—")}°C</span><span>${esc(trip.weather_guide?.[key]?.label || WEATHER_NAMES(w.code))}</span><span class="w-rain">降水 ${esc(w.rain ?? '—')}%</span></li>`; }).join('')}</ul><p class="weather-note">Open-Meteo 预报 · 出行前请复查</p>`;
}
function activityRows(day, destination) {
  return (day.activities || []).map(item => {
    const query = encodeURIComponent(`${destination} ${item.place}`);
    return `<div class="activity">
      <div class="activity-time">${esc(item.time)}</div>
      <div class="activity-rail"><span class="activity-dot"></span></div>
      <div class="activity-body">
        <div class="activity-title"><h4>${esc(item.place)}</h4><span class="activity-price">${money(item.cost || 0)}</span></div>
        <p>${esc(item.description || '')}</p>
        <div class="activity-meta"><span class="chip">${esc(item.category || '体验')}</span><span>约 ${esc(item.duration_minutes ?? '—')} 分钟</span>${item.kind === 'free_time' ? '' : `<a class="place-link" target="_blank" rel="noopener noreferrer" href="https://www.openstreetmap.org/search?query=${query}">地图 ↗</a>`}</div>
      </div>
    </div>`;
  }).join('');
}
function essentialsHtml(day) {
  const meals = (day.meals || []).map(meal => `<li><b>${esc(meal.meal_type)} ${esc(meal.time)}</b> · ${esc(meal.place)} <span class="sub">${money(meal.cost)}</span><br><span class="sub">${esc(meal.description)}</span>${TripFacts.poi(meal)}</li>`).join('') || '<li>当天未安排餐饮</li>';
  const lodging = day.lodging ? `<p><b>${esc(day.lodging.name)}</b></p><p class="sub">${esc(day.lodging.area)} · ${esc(day.lodging.description || '')} · ${money(day.lodging.cost)}</p>${TripFacts.poi(day.lodging)}` : '<p>返程日，无过夜住宿。</p>';
  const legs = (day.travel_legs || []).map(leg => `<li><b>${esc(leg.phase)} · ${esc(leg.mode)}</b><br>${esc(leg.from)} → ${esc(leg.to)} <span class="sub">${money(leg.cost)} · 约 ${esc(leg.duration_minutes)} 分钟</span>${TripFacts.fare(leg)}</li>`).join('');
  return `<div class="essentials">
    <div class="essential"><h5>🍜 餐饮</h5><ul>${meals}</ul></div>
    <div class="essential"><h5>🏨 住宿</h5>${lodging}</div>
    <div class="essential"><h5>🚉 交通</h5><ul><li><b>市内</b> · ${esc(day.transport_plan || '按当日行程选择')} <span class="sub">${money(day.transport_cost)}</span></li>${legs}</ul></div>
  </div>`;
}
function renderDay() {
  const trip = state.trip;
  if (!trip) return;
  const day = trip.days[state.dayIndex] || trip.days[0];
  const total = dayTotal(day);
  $('day-content').innerHTML = `
    <div class="day-head">
      <div><span class="day-kicker">DAY ${day.day} · ${dateLabel(addDays(trip.start_date, day.day - 1))}</span><h3>${esc(day.title || `第 ${day.day} 天`)}</h3></div>
      <span class="day-cost">当天约<b>${money(total)}</b></span>
    </div>
    <div class="timeline">${activityRows(day, trip.destination)}</div>
    ${day.weather_backup ? `<p class="trip-note">天气备选 · ${esc(day.weather_backup)}</p>` : ''}
    ${essentialsHtml(day)}
    ${TripFacts.walks(day)}
  `;
  TripFacts.mount($('day-content'), trip, day, apiPost);
  TripMap.mount($('day-content').querySelector('.timeline'), trip, day);
  document.querySelectorAll('.day-tab').forEach((tab, idx) => tab.classList.toggle('active', idx === state.dayIndex));
}
function renderParsed(parsed) {
  const chip = (label) => `<span class="parsed-chip">${esc(label)}</span>`;
  $('parsed').hidden = false;
  $('parsed').innerHTML = `<span class="parsed-title">✦ 我先听懂了你说的</span>${chip(`${parsed.origin} → ${parsed.destination}`)}${chip(`${parsed.days} 天`)}${chip(`${parsed.partySize} 人`)}${chip(`预算 ${money(parsed.budget)}`)}${chip(parsed.preferences)}${parsed.assumptions && parsed.assumptions.length ? `<p class="parsed-note">默认假设：${esc(parsed.assumptions.join('；'))}。如果不对，可以补一句“从杭州出发”或“预算8000”。</p>` : ''}`;
}
function renderResult(trip, parsed) {
  state.trip = trip; state.dayIndex = 0;
  const total = totalCost(trip);
  const remaining = Number(trip.budget) - total;
  const perPerson = Math.round(total / Math.max(1, trip.party_size));
  const dateText = `${dateLabel(trip.start_date)} → ${dateLabel(trip.end_date)}`;
  const prefText = trip.preferences && trip.preferences !== '随心探索' ? trip.preferences : '';
  const dayTabs = trip.days.map((d, i) => `<button type="button" class="day-tab${i === 0 ? ' active' : ''}" data-day="${i}"><small>DAY ${d.day}</small><strong>${esc(d.title || `${d.day}`)}</strong></button>`).join('');
  const notice = state.demo
    ? `<div class="notice demo"><span>◌</span><div><strong>当前展示的是演示样例</strong> · ${esc(state.demoReason || '配置 ' + state.provider + ' 密钥后可在线生成行程。')}</div></div>`
    : `<div class="notice live"><span>✓</span><div><strong>真实模型生成</strong> · ${esc(trip.model)} · ${trip.calls} 次模型调用 · ${Number(trip.elapsed_s).toFixed(1)} 秒。可进入完整工作台继续修改。</div></div>`;
  $('result').innerHTML = `<article class="trip-result">
    <header class="result-head">
      <div>
        <div class="kicker">YOUR TRIP · AT A GLANCE</div>
        <h2>${esc(trip.origin)} <span class="arrow">→</span> ${esc(trip.destination)}</h2>
        <div class="result-meta"><span>${esc(dateText)}</span><span class="meta-dot"></span><span>${esc(trip.party_size)} 人</span>${prefText ? `<span class="meta-dot"></span><span>${esc(prefText)}</span>` : ''}</div>
      </div>
      <span class="source-badge ${state.demo ? 'demo' : 'live'}"><i></i>${state.demo ? '演示样例 · 未调用大模型' : esc(trip.model) + ' 在线生成'}</span>
    </header>
    ${notice}
    <p class="summary-line">${esc(trip.summary || '')}</p>
    <p class="trip-note">${esc(trip.data_note || '')}</p>
    <div class="stat-grid">
      <div class="stat-card accent"><small>全程总预算</small><strong>${money(trip.budget)}</strong></div>
      <div class="stat-card"><small>预计花费（全员）</small><strong>${money(total)}</strong></div>
      <div class="stat-card"><small>${remaining < 0 ? '超出预算' : '预算结余'}</small><strong class="${remaining < 0 ? 'over' : 'ok'}">${money(Math.abs(remaining))}</strong></div>
      <div class="stat-card"><small>人均预计</small><strong>${money(perPerson)}</strong></div>
    </div>
    <div class="result-grid">
      <section class="itinerary-panel card">
        <div class="day-tabs" role="tablist" aria-label="按天查看行程">${dayTabs}</div>
        <div id="day-content"></div>
        <p class="trip-footnote">部分票价有官方依据，详见来源面板。班次、房源及临时营业情况待核实，可点击地图搜索地点。</p>
      </section>
      <aside class="side-panel">
        <section class="card"><h3><span class="mini-ico">¥</span>钱花在哪里</h3>${budgetDonutHtml(trip)}</section>
        <section class="card"><h3><span class="mini-ico">✓</span>系统核对</h3>${checksHtml(trip)}</section>
        <section class="card"><h3><span class="mini-ico">☁</span>旅行天气</h3><div id="weather-box"><p class="weather-note">正在查看目的地天气…</p></div></section>
        <section class="card action-card">
          <h3><span class="mini-ico">↗</span>把这份计划用起来</h3>
          <button type="button" class="action-btn primary" data-action="workbench">进入完整工作台 · 继续修改 →</button>
          <div class="action-row"><button type="button" class="action-btn soft" data-action="markdown">↓ Markdown</button><button type="button" class="action-btn soft" data-action="json">↓ JSON</button></div>
          <div class="action-row"><button type="button" class="action-btn soft" data-action="copy">复制分享文案</button><button type="button" class="action-btn soft" data-action="link">复制分享链接</button></div>
        </section>
      </aside>
    </div>
  </article>`;
  renderDay();
  document.querySelectorAll('.day-tab').forEach(tab => tab.addEventListener('click', () => { state.dayIndex = Number(tab.dataset.day); renderDay(); }));
  $('result').querySelectorAll('[data-action]').forEach(button => button.addEventListener('click', () => handleAction(button.dataset.action)));
  if (trip.weather) $('weather-box').innerHTML = weatherHtml(trip);
  else loadWeather(trip);
}
async function loadWeather(trip) {
  const box = $('weather-box');
  if (!box) return;
  try {
    const data = await apiPost('/api/weather/forecast', {destination:trip.destination, start_date:trip.start_date, end_date:trip.end_date});
    if (state.trip !== trip) return;
    trip.weather = data;
    trip.weather_guide = data.guidance;
    trip.weather_checked_at = Date.now();
    const still = $('weather-box');
    if (still) still.innerHTML = data.status === 'location_not_found' ? '<p class="weather-note">未找到目的地天气位置，请核对城市名称。</p>' : weatherHtml(trip);
  } catch {
    if (state.trip !== trip) return;
    trip.weather_error = '天气暂时无法读取（可能网络或服务繁忙），不影响行程展示。';
    const still = $('weather-box');
    if (still) still.innerHTML = '<p class="weather-note">天气暂时无法读取，不影响行程展示。</p>';
  }
}

/* ------------------------------------------------------------------ actions */
function tripMarkdown(trip) {
  const lines = [`# ${trip.origin} → ${trip.destination} ${trip.duration} 日行程`, '', `日期：${trip.start_date} 至 ${trip.end_date} · ${trip.party_size} 人 · 预算 ${money(trip.budget)} · 预计 ${money(totalCost(trip))}`, '', trip.summary || '', '', trip.data_note || ''];
  for (const day of trip.days) {
    lines.push('', `## Day ${day.day} · ${day.title}`, '');
    for (const a of day.activities) lines.push(`- ${a.time} **${a.place}**：${a.description}（${money(a.cost)}，约 ${a.duration_minutes} 分钟）`);
    if (day.meals && day.meals.length) { lines.push('', '餐饮：'); for (const m of day.meals) lines.push(`- ${m.time} ${m.meal_type} · ${m.place}：${m.description}（${money(m.cost)}）`); }
    if (day.lodging) lines.push('', `住宿：${day.lodging.name}（${day.lodging.area}）· ${money(day.lodging.cost)}`);
    lines.push('', `市内交通：${day.transport_plan}（${money(day.transport_cost)}）`);
    if (day.weather_backup) lines.push(`- 天气备选 · ${day.weather_backup}`);
    for (const leg of day.travel_legs || []) lines.push(`- ${leg.phase}：${leg.from} → ${leg.to} · ${leg.mode}（${money(leg.cost)}，约 ${leg.duration_minutes} 分钟）`);
  }
  return lines.join('\n') + TripFacts.markdown(trip);
}
function saveToWorkbench(trip) {
  try {
    const list = JSON.parse(localStorage.getItem(KEY) || '[]');
    const arr = Array.isArray(list) ? list.filter(item => item && item.id !== trip.id) : [];
    arr.unshift(trip);
    localStorage.setItem(KEY, JSON.stringify(arr.slice(0, 30)));
    return true;
  } catch { toast('浏览器存储空间不足，无法保存到完整工作台'); return false; }
}
function handleAction(action) {
  const trip = state.trip;
  if (!trip) return;
  if (action === 'markdown') return download(`${trip.destination}-一句话行程.md`, tripMarkdown(trip), 'text/markdown');
  if (action === 'json') return download(`${trip.destination}-一句话行程.json`, JSON.stringify({...trip, previous:undefined, trace:undefined, checks:undefined}, null, 2), 'application/json');
  if (action === 'copy') {
    const text = tripMarkdown(trip);
    if (navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(text).then(() => toast('行程文案已复制，可以直接发给同行的人')).catch(() => toast('复制失败，请使用 Markdown 下载'));
    else toast('当前浏览器不支持一键复制，请使用 Markdown 下载');
    return;
  }
  if (action === 'link') {
    const link = `${location.origin}${location.pathname}?wish=${encodeURIComponent(state.parsed ? state.parsed.raw : '')}`;
    if (navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(link).then(() => toast('分享链接已复制：对方打开后会看到同一句话')).catch(() => toast(link));
    else toast(link);
    return;
  }
  if (action === 'workbench') {
    if (!saveToWorkbench(trip)) return;
    toast('已保存到完整工作台，正在打开…');
    setTimeout(() => { location.href = 'index.html#itinerary'; }, 250);
  }
}

/* ------------------------------------------------------------------ generate flow */
function showError(message) {
  $('workspace').hidden = false;
  $('error-banner').hidden = false;
  $('error-banner').scrollIntoView({block:'center'});
  $('error-banner').innerHTML = `<strong>还差一点点</strong>${esc(message)}`;
}
function clearError() { $('error-banner').hidden = true; $('error-banner').textContent = ''; }
function validateParsed(parsed) {
  if (!parsed || parsed.error) return parsed && parsed.error ? parsed.error : '没听懂这句话';
  return '';
}
async function runWish(rawText, localOnly = false) {
  if (state.loading) return;
  clearError();
  const text = String(rawText || '').trim();
  $('workspace').hidden = false;
  if (!text) return showError('先写一句旅行愿望吧，比如“从上海去成都玩3天，2个人，预算5000”。');
  const parsed = parseWish(text);
  const error = validateParsed(parsed);
  if (error) {
    showError(error);
    $('error-banner').scrollIntoView({block:'nearest'});
    return;
  }
  state.parsed = parsed;
  state.demoReason = '';
  $('result').innerHTML = '';
  $('parsed').hidden = true;
  $('workspace').hidden = false;
  renderParsed(parsed);
  setLoading(true);
  startProgress();
  $('workspace').scrollIntoView({behavior:'smooth', block:'start'});
  let trip;
  try {
    if (!localOnly) await loadHealth();
    state.demo = localOnly || !state.health;
    const profile = !state.demo && $('use-profile').checked ? activeTripProfile() : null;
    const request = {
      origin:parsed.origin, destination:parsed.destination,
      start_date:parsed.start_date, end_date:parsed.end_date, duration:parsed.days,
      party_size:parsed.partySize, budget:parsed.budget, preferences:parsed.preferences,
      custom_requirements:parsed.custom_requirements
    };
    const path = state.demo ? '/api/trips/example' : '/api/trips/generate';
    const result = await TripFacts.request(apiPost, path, request, $('progress-title'), profile);
    state.demoReason = state.demo ? '使用有来源的地点和预算示例，未调用模型，不读取或保存旅行记忆。' : '';
    trip = {
      ...request, ...runFields(result), id:crypto.randomUUID(), source:state.demo ? 'demo' : result.source || 'online',
      days:result.days, complete_plan:true, previous:null, protected_days:[], keep_cost:false, conversation:[],
      data_note:(result.data_note || '部分景点公布票价见来源面板。食宿交通按全员合计，交通报价见明细，实际房源与余票请另行核对。')
                + (result.memory_warning || '')
    };
    trip.estimated_total = totalCost(trip);
  } catch (err) {
    showError(err.message || '规划失败，请修改需求后重试。');
    return;
  } finally {
    stopProgress();
    setLoading(false);
  }
  renderResult(trip, parsed);
  $('workspace').scrollIntoView({behavior:'smooth', block:'start'});
}

/* ------------------------------------------------------------------ wiring */
async function init() {
  loadHealth();
  const textarea = $('wish');
  const counter = $('char-count');
  const updateCount = () => { counter.textContent = `${textarea.value.length} / 300`; };
  textarea.addEventListener('input', updateCount);
  textarea.addEventListener('keydown', event => { if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) { event.preventDefault(); $('wish-form').requestSubmit(); } });
  $('wish-form').addEventListener('submit', event => { event.preventDefault(); runWish(textarea.value); });
  $('examples').querySelectorAll('[data-wish]').forEach(button => button.addEventListener('click', () => {
    textarea.value = button.dataset.wish;
    updateCount();
    clearError();
    textarea.focus();
  }));
  $('sample-only').addEventListener('click', () => {
    if (!textarea.value.trim()) textarea.value = $('examples').querySelector('[data-wish]').dataset.wish;
    updateCount();
    runWish(textarea.value, true);
  });
  const query = new URLSearchParams(location.search);
  const shared = query.get('wish');
  if (shared) { textarea.value = shared.slice(0, 300); updateCount(); textarea.focus(); }
  updateCount();
  // reflect health state once loaded; also allow clicking the status pill to retry health check
  $('ai-status').addEventListener('click', () => loadHealth());
  document.title = 'Trip Agent · 一句话旅行 Demo';
}
init();
