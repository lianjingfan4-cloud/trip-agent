/* Shared UI for supervised plans and the deterministic sample. */
const baseRenderTrip = renderTrip;
const cleanSummary = value => String(value || '').replace(/[。！？!?.]+$/u, '');
const weatherPending = new Set();
const addDays = (iso, days) => { const d = new Date(`${iso}T00:00:00Z`); d.setUTCDate(d.getUTCDate() + days); return d.toISOString().slice(0, 10); };
const dayDate = (trip, day) => trip.start_date ? addDays(trip.start_date, day - 1) : '';
const dateLabel = iso => iso ? `${Number(iso.slice(5, 7))}月${Number(iso.slice(8, 10))}日` : '';

function updateWeatherCard(trip) {
  const card = document.querySelector('.weather-card');
  if (!card || !trip.start_date) return;
  const day = trip.days[selected] || trip.days[0];
  const date = dayDate(trip, day.day);
  const value = trip.weather?.days?.[date];
  const guide = trip.weather_guide?.[date];
  const add = (tag, text, className = '') => {
    const node = document.createElement(tag);
    node.className = className;
    node.textContent = text;
    card.append(node);
    return node;
  };
  card.replaceChildren();
  if (!value || !guide || guide.level === 'unknown') {
    card.dataset.kind = 'unavailable';
    const reason = {unavailable:'天气服务暂时不可用', location_not_found:'未找到目的地天气位置', out_of_range:'该日超出预报范围'};
    add('strong', dateLabel(date) + ' · ' + (reason[trip.weather?.status] || '暂无逐日预报'));
    add('span', trip.weather_error || (!trip.weather_checked_at ? '正在查询天气…' : '请在出发前复查预报。'));
  } else {
    card.dataset.kind = guide.level;
    add('strong', dateLabel(date) + ' · ' + guide.label);
    if (value.low != null || value.high != null) add('span', (value.low ?? '—') + ' 至 ' + (value.high ?? '—') + ' °C');
    if (value.rain != null) add('span', '降水概率 ' + value.rain + '%');
    if (value.wind != null) add('span', '最大风速 ' + value.wind + ' km/h');
    add('small', guide.level === 'alert'
      ? 'Open-Meteo · 风险等级由系统估算，官方预警请查当地气象部门'
      : 'Open-Meteo · 出发前请复查');
    const impacts = trip.outdoor_places?.[day.day];
    const extra = guide.factors.filter(f => f !== guide.label);
    add('p', (extra.length ? extra.join('、') + '。' : '') + guide.advice, 'weather-advice');
    if (guide.factors.length && impacts?.length) add('p', '易受影响的活动 · ' + impacts.join('、'));
    if (trip.weather_error) add('p', '刷新失败，以上为上次预报。');
    if (guide.factors.length && trip.complete_plan && trip.source !== 'demo' && !trip.weather_error) {
      const locked = trip.protected_days?.includes(day.day);
      const button = add('button', locked ? '当天已保护' : '填入当天的天气调整要求', 'weather-adjust');
      button.type = 'button';
      button.disabled = !!locked;
      button.onclick = () => {
        const input = $('instruction');
        if (input.value.trim()) return toast('输入框已有调整要求，请先提交或清空');
        input.value = '第' + day.day + '天请根据最新天气调整受影响的活动和交通，给出就近的室内备选，保留其他安排。';
        input.focus();
        input.scrollIntoView({behavior:'smooth', block:'center'});
      };
    }
  }
  if (day.weather_backup) add('p', '规划时的备选 · ' + day.weather_backup, 'weather-backup');
}

async function ensureWeather(trip) {
  const freshUntil = !trip.weather_error && trip.weather?.expires_at
    ? trip.weather.expires_at * 1000
    : (trip.weather_checked_at || 0) + (trip.weather_error ? 60000 : 1800000);
  if (!trip.start_date || weatherPending.has(trip.id) || (trip.weather_guide && Date.now() < freshUntil)) return;
  if (trip.end_date < new Date().toLocaleDateString('sv-SE', {timeZone:'Asia/Shanghai'})) return;
  const previous = trip.weather;
  weatherPending.add(trip.id);
  try {
    const {guidance, ...forecast} = await apiPost('/api/weather/forecast', {destination:trip.destination, start_date:trip.start_date, end_date:trip.end_date});
    if (previous !== trip.weather) return;
    trip.weather = forecast;
    trip.weather_guide = guidance;
    trip.weather_error = '';
  } catch (error) {
    if (previous !== trip.weather) return;
    trip.weather_error = `天气暂时无法读取：${error.message}`;
  } finally {
    trip.weather_checked_at = Date.now();
    weatherPending.delete(trip.id);
    persistTripState();
    if (current === trip) updateWeatherCard(trip);
  }
}

function checkBadges(checks) {
  return (checks?.items || []).map(item => {
    const ok = item.status === 'passed';
    return `<span class="trust-check ${ok ? 'check-pass' : 'check-warn'}" title="${esc(item.detail)}">${ok ? '✓' : '△'} ${esc(item.label)}</span>`;
  }).join('');
}

function checkNotes(checks) {
  return (checks?.items || []).filter(x => x.status !== 'passed' && x.detail)
    .map(x => `<p class="preview-caveat">${esc(x.detail)}</p>`).join('');
}

function fieldText(day, field) {
  switch (field) {
    case 'transfers': return TripFacts.walkText(day) || '无';
    case 'transport_cost': return money(day.transport_cost);
    case 'activities': return day.activities.map(a => `${a.time} ${a.place}（${a.category}） · ${a.duration_minutes} 分钟 · ${money(a.cost)}\n${a.description}`).join('\n');
    case 'meals': return day.meals.map(m => `${m.time} ${m.meal_type} ${m.place} · ${money(m.cost)}\n${m.description}`).join('\n');
    case 'lodging': {
      const h = day.lodging;
      return h ? `${h.area} · ${h.name} · ${money(h.cost)}\n${h.description}` : '无';
    }
    case 'travel_legs': return day.travel_legs.map(l => `${l.phase} ${l.mode} ${l.from} → ${l.to} · ${l.duration_minutes} 分钟 · ${money(l.cost)}\n${l.description}`).join('\n') || '无';
    default: return day[field] || '无';
  }
}

function fieldDiff(before, result) {
  return (result.changes || []).map(({day, fields}) => {
    const original = before.days[day - 1], next = result.days[day - 1];
    const rows = fields.map(({field,label}) => `<div class="preview-field"><h6>${esc(label)}</h6>
      <div class="preview-columns">
        <div><strong>原计划</strong><p class="preview-diff-text">${esc(fieldText(original, field))}</p></div>
        <div><strong>修改建议</strong><p class="preview-diff-text">${esc(fieldText(next, field))}</p></div>
      </div></div>`).join('');
    return `<div class="preview-day"><h5>第 ${day} 天 · ${esc(next.title)} <small>${fields.length} 项变更</small></h5>${rows}</div>`;
  }).join('');
}

function describeRun(result) {
  const details = document.createElement('details');
  details.className = 'team-report';
  const title = document.createElement('summary');
  title.textContent = result.model === 'demo' ? '查看示例流程 · 本地规则，未调用模型' :
    '查看协作记录 · ' + result.model + ' · ' + result.calls + ' 次模型请求';
  if (result.model !== 'demo') {
    if (Number.isFinite(result.elapsed_s)) title.textContent += ' · ' + result.elapsed_s.toFixed(1) + ' 秒';
    const u = result.usage;
    if (u?.reported_calls) {
      title.textContent += ' · ' + (u.input_tokens + u.output_tokens).toLocaleString() + ' tokens';
      if (u.reported_calls < result.calls) title.textContent += '（部分请求）';
    }
    if (u?.retries) title.textContent += ' · ' + u.retries + ' 次重试';
    const amap = result.amap_usage;
    if (result.fare_usage?.requests) title.textContent += ' · 票务查询 ' + result.fare_usage.requests + ' 次';
    if (amap?.transit) title.textContent += ' · 高德跨城 ' + amap.transit + ' 次';
    if (amap?.search || amap?.walk) {
      title.textContent += ' · 高德地点 ' + amap.search + ' 次，步行 ' + amap.walk + ' 次';
      if (amap.cache_hits) title.textContent += '，缓存命中 ' + amap.cache_hits + ' 次';
    }
  }
  details.append(title);
  for (const item of (result.trace || []).filter(step => step.status !== 'active')) {
    const row = document.createElement('div');
    row.className = 'agent-' + item.status;
    const name = document.createElement('strong');
    name.textContent = item.name;
    const content = document.createElement('span');
    content.textContent = item.message;
    row.append(name, content);
    details.append(row);
  }
  return details;
}

renderTrip = function () {
  if (current?.data_note) current.data_note = current.data_note.replace(/。{2,}/g, '。');
  baseRenderTrip();
  if (!current) return;
  const label = document.querySelector('.trip-head p');
  if (!current.complete_plan) {
    const form = $('revise-form');
    form.hidden = true;
    form.style.display = 'none';
    document.querySelector('.prompt-chips').style.display = 'none';
    document.querySelector('.assistant-box p').textContent = '早期行程缺少食宿与往返数据，请手动编辑活动或新建完整行程。';
  }
  if (label) label.textContent = `偏好：${current.preferences || '随心探索'} · ${current.source === 'demo' ? '本地规则示例' : current.model || '历史行程'}`;
  if (current.start_date) {
    label?.insertAdjacentHTML('afterend', `<p class="trip-meta">${current.origin ? `${esc(current.origin)} → ${esc(current.destination)} · ` : ''}${esc(current.start_date)} 至 ${esc(current.end_date)} · ${esc(current.party_size || 1)} 人</p>`);
    document.querySelectorAll('.day-tab').forEach((button, i) => button.insertAdjacentHTML('beforeend', `<small>${esc(dateLabel(dayDate(current, i + 1)))}</small>`));
    document.querySelector('.day-title').insertAdjacentHTML('afterend', '<div class="weather-card" role="status">正在查看天气预报…</div>');
    updateWeatherCard(current);
    ensureWeather(current);
  }
  if (!current.complete_plan) {
    document.querySelectorAll('.stats .stat small').forEach((node, index) => {
      node.textContent = ['活动交通预算', '活动交通估算', '剩余预算'][index];
    });
  }
  renderCostsAndEssentials(current);
  const timeline = document.querySelector('.timeline');
  if (timeline && current.complete_plan) {
    TripFacts.mount(timeline.parentElement, current, current.days[selected] || current.days[0], apiPost, persistTripState);
  }
  if (current.checks?.items?.length) {
    const status = document.createElement('section');
    status.className = 'plan-checks';
    status.innerHTML = '<div class="trust-checks"><span class="trust-title">系统核对</span>' +
      checkBadges(current.checks) + '</div>' + checkNotes(current.checks);
    document.querySelector('.note').after(status);
  }
  const help = document.querySelector('.assistant-box p');
  if (help && current.complete_plan && current.source !== 'demo') help.textContent = '告诉助手想调整哪一天、希望保留什么，以及预算或节奏要求。仅更新相关日期，可撤销上次修改。';
  if (current.trace?.length) document.querySelector('.note').after(describeRun(current));
  if (current.complete_plan) renderCopilotControls(current);
};

function persistTripState() {
  try { localStorage.setItem(KEY, JSON.stringify(trips)); }
  catch { toast('浏览器存储空间不足'); }
}

function mountFareEditor(row, trip, day, leg) {
  const kind = leg.fare?.kind || (/高铁|动车|火车/.test(leg.mode) ? 'rail' : /航班|机票|飞机/.test(leg.mode) ? 'flight' : '');
  if (!kind || trip.source === 'demo') return;
  const details = document.createElement('details');
  details.className = 'fare-editor';
  details.innerHTML = `<summary>录入已查票价</summary><form>
    <label>单程每人（元）<input type="number" required min="0.01" max="100000" step="0.01" placeholder="含税实付单价" inputmode="decimal"></label>
    <output aria-live="polite"></output><button type="submit">计入预算</button></form>`;
  const input = details.querySelector('input');
  const hint = details.querySelector('output');
  const subtotal = () => Math.ceil(Math.round(input.valueAsNumber * 100) * trip.party_size / 100);
  input.oninput = () => {
    hint.textContent = input.validity.valid
      ? `${trip.party_size} 人合计 ${money(subtotal())}，不足一元向上取整`
      : '请填写有效单价，最多两位小数';
  };
  if (leg.fare?.status === 'manual') {
    input.value = leg.fare.high;
    input.oninput();
  }
  details.querySelector('form').onsubmit = event => {
    event.preventDefault();
    if (trip !== current || !details.isConnected || !input.validity.valid) return;
    if (trip.protected_days?.includes(day.day)) return toast('请先解除当天保护');
    const cost = subtotal();
    if (cost > 100000 || total(copy(trip)).estimated_total + cost - leg.cost > trip.budget ||
        (trip.keep_cost && cost > leg.cost)) return toast('修改超出费用限制');
    const old = copy(trip);
    old.previous = null;
    delete old.memory_undo;
    delete trip.memory_undo;
    trip.previous = old;
    leg.cost = cost;
    leg.description = '按录入的单程票价计算。班次、时间与余票待核实。';
    leg.fare = {
      provider:'user', status:'manual', kind, date:dayDate(trip,day.day),
      departure:leg.from, arrival:leg.to, low:input.valueAsNumber, high:input.valueAsNumber,
      total:cost, party_size:trip.party_size, checked_at:new Date().toISOString()
    };
    delete trip.checks;
    delete trip.summary;
    trip.trace = [];
    total(trip);
    if (trip.evidence?.budget) {
      const b = trip.evidence.budget;
      b.total = trip.estimated_total;
      b.estimated_remainder = b.total - (b.published_ticket_total || 0);
    }
    save(trip);
    toast(`已更新${leg.phase}票价，全程估算 ${money(trip.estimated_total)}`);
  };
  row.append(details);
}

function renderCostsAndEssentials(trip) {
  if (!trip.complete_plan) return;
  const totals = trip.days.reduce((sum, day) => {
    sum.activities += day.activities.reduce((n, item) => n + item.cost, 0);
    sum.meals += (day.meals || []).reduce((n, item) => n + item.cost, 0);
    sum.lodging += day.lodging?.cost || 0;
    sum.transport += day.transport_cost + (day.travel_legs || []).reduce((n, item) => n + item.cost, 0);
    return sum;
  }, {activities:0, meals:0, lodging:0, transport:0});
  document.querySelector('.stats').insertAdjacentHTML('afterend', `<div class="expense-breakdown"><span>费用构成 · ${esc(trip.party_size)} 人合计</span><b>景点体验 ${money(totals.activities)}</b><b>餐饮 ${money(totals.meals)}</b><b>住宿 ${money(totals.lodging)}</b><b>交通 ${money(totals.transport)}</b></div>`);
  const day = trip.days[selected] || trip.days[0];
  const mealRows = (day.meals || []).map(meal => `<div class="essential-row"><span>${esc(meal.time)} · ${esc(meal.meal_type)}</span><strong>${esc(meal.place)}</strong><small>${esc(meal.description)}</small>${TripFacts.poi(meal)}<b>${money(meal.cost)}</b></div>`).join('') || '<p>当天未安排餐饮。</p>';
  const lodging = day.lodging ? `<div class="essential-row"><strong>${esc(day.lodging.name)}</strong><span>${esc(day.lodging.area)}</span><small>${esc(day.lodging.description)}</small>${TripFacts.poi(day.lodging)}<b>${money(day.lodging.cost)}</b></div>` : '<p>返程日，无过夜住宿。</p>';
  const legs = (day.travel_legs || []).map(leg => `<div class="essential-row"><span>${esc(leg.phase)} · ${esc(leg.mode)}</span><strong>${esc(leg.from)} → ${esc(leg.to)}</strong><small>${esc(leg.description)} · 参考约 ${esc(leg.duration_minutes)} 分钟</small>${TripFacts.fare(leg)}<b>${money(leg.cost)}</b></div>`).join('');
  const card = document.createElement('section');
  card.className = 'trip-essentials';
  card.innerHTML = `<div class="essentials-heading"><span class="section-kicker">STAY · EAT · MOVE</span><h4>当天生活与交通安排</h4><p>按全员合计。餐厅人均仅作参考，住宿金额为预算，票价来源见对应行程。</p></div><div class="essential-grid"><article><h5>🍜 餐饮</h5>${mealRows}</article><article><h5>⌂ 住宿</h5>${lodging}</article><article><h5>↗ 交通</h5><div class="essential-row"><span>市内交通</span><strong>${esc(day.transport_plan || '按当日行程选择')}</strong><b>${money(day.transport_cost)}</b></div>${legs}</article></div>${TripFacts.walks(day)}`;
  const rows = card.querySelectorAll('article:last-child .essential-row');
  (day.travel_legs || []).forEach((leg,i) => mountFareEditor(rows[i + 1], trip, day, leg));
  document.querySelector('.timeline').after(card);
}

function renderCopilotControls(trip) {
  const box = document.querySelector('.assistant-box');
  box.querySelector('h4').textContent = '✦ 环游旅伴 · 修改手记';
  const chips = box.querySelector('.prompt-chips');
  const guards = document.createElement('div');
  guards.className = 'copilot-guards';
  guards.innerHTML = `<div class="guard-heading"><strong>规划约束</strong><span>检查保护日期、预算和活动时间</span></div><div class="guard-days"><span>保护日期</span>${trip.days.map(day => `<button type="button" class="guard-day ${trip.protected_days?.includes(day.day) ? 'active' : ''}" data-lock-day="${day.day}" aria-pressed="${trip.protected_days?.includes(day.day) ? 'true' : 'false'}">第 ${day.day} 天</button>`).join('')}</div><label class="guard-cost"><input type="checkbox" id="keep-cost" ${trip.keep_cost ? 'checked' : ''}> 全程费用估算不增加</label>`;
  chips.after(guards);
  guards.querySelectorAll('[data-lock-day]').forEach(button => {
    button.onclick = () => {
      const day = Number(button.dataset.lockDay);
      const locked = new Set(trip.protected_days || []);
      if (locked.has(day)) locked.delete(day); else locked.add(day);
      if (locked.size === trip.duration) return toast('至少保留一天可供调整');
      trip.protected_days = [...locked].sort((a,b) => a-b);
      updateWeatherCard(trip);
      button.classList.toggle('active', locked.has(day));
      button.setAttribute('aria-pressed', String(locked.has(day)));
      persistTripState();
    };
  });
  guards.querySelector('#keep-cost').onchange = event => {
    trip.keep_cost = event.target.checked;
    persistTripState();
  };
  const history = document.createElement('div');
  history.className = 'copilot-history';
  const entries = (trip.conversation || []).slice(-6);
  history.innerHTML = `<div class="copilot-history-title">对话记录 <span>${(trip.conversation || []).length / 2 || 0} 轮</span></div>${entries.length ? entries.map(entry => `<div class="copilot-message ${entry.role === 'user' ? 'from-user' : 'from-agent'}"><span>${entry.role === 'user' ? '你' : '环游旅伴'}</span><p>${esc(entry.text)}</p></div>`).join('') : '<p class="history-empty">生成行程后，在这里提出修改要求，修改建议将先显示供你确认。</p>'}`;
  guards.after(history);
};

function selectedPreferences() { return [...document.querySelectorAll('[data-preference][aria-pressed="true"]')].map(button => button.dataset.preference).join('、'); }
function setPreferences(values) { document.querySelectorAll('[data-preference]').forEach(button => { const active = values.includes(button.dataset.preference); button.setAttribute('aria-pressed', String(active)); }); }
document.querySelectorAll('[data-preference]').forEach(button => button.onclick = () => button.setAttribute('aria-pressed', String(button.getAttribute('aria-pressed') !== 'true')));
const today = new Date().toLocaleDateString('sv-SE', {timeZone:'Asia/Shanghai'});
$('start-date').min = today;
$('end-date').min = today;
$('start-date').max = addDays(today, 365);
$('end-date').max = addDays(today, 374);
$('start-date').value = addDays(today, 7);
$('end-date').value = addDays(today, 9);
$('start-date').onchange = () => { $('end-date').min = $('start-date').value; if ($('end-date').value < $('start-date').value) $('end-date').value = addDays($('start-date').value, 2); };
document.querySelectorAll('[data-preset]').forEach(button => button.onclick = () => {
  $('destination').value = button.dataset.preset;
  setPreferences({成都:['美食','Citywalk','慢节奏'],高密:['慢节奏','摄影']}[button.dataset.preset] || []);
  if (button.dataset.preset === '高密') {
    $('end-date').value = addDays($('start-date').value || today, 1);
  }
  $('destination').focus();
});

$('plan-form').onsubmit = async event => {
  event.preventDefault();
  const origin = $('origin').value.trim();
  const destination = $('destination').value.trim();
  const start_date = $('start-date').value;
  const end_date = $('end-date').value;
  const duration = Math.round((Date.parse(`${end_date}T00:00:00Z`) - Date.parse(`${start_date}T00:00:00Z`)) / 86400000) + 1;
  const party_size = Number($('party-size').value);
  const budget = Number($('budget').value);
  const preferences = selectedPreferences();
  const custom_requirements = $('custom-requirements').value.trim();
  if (!origin) return toast('请输入出发城市');
  if (!destination) return toast('请输入目的地');
  if (!start_date || !end_date || start_date < today || !Number.isInteger(duration) || duration < 1 || duration > 10) return toast('请选择未来 1–10 天的日期范围');
  if (!Number.isInteger(party_size) || party_size < 1 || party_size > 12) return toast('人数应为 1–12 人');
  if (!Number.isInteger(budget) || budget < 100 || budget > 100000) return toast('预算应为 100–100000 元');
  const input = {origin, destination, start_date, end_date, duration, party_size, budget, preferences, custom_requirements};
  await createTrip(false, input);
};

async function createTrip(demo, input = {}) {
  const buttons = [$('generate-btn'), $('showcase-trip-btn'), $('sample-trip-btn')].filter(Boolean);
  if (buttons.some(b => b.disabled)) return;
  const button = demo ? $('showcase-trip-btn') : $('generate-btn');
  const label = button.innerHTML;
  buttons.forEach(b => b.disabled = true);
  button.textContent = demo ? '正在打开示例…' : '团队正在规划…';
  const progress = $('plan-progress');
  progress.hidden = false;
  progress.textContent = demo ? '加载成都示例' : '准备协作规划';
  try {
    const result = await TripFacts.request(apiPost, demo ? '/api/demo/generate' : '/api/trips/generate', input, progress, demo ? null : tripMemory.active());
    if (!demo) tripMemory.refresh();
    const trip = total({
      id:crypto.randomUUID(), ...(demo ? result.trip : input), ...runFields(result),
      source: demo ? 'demo' : result.source || 'online', previous:null, days:result.days,
      complete_plan:true, protected_days:[], keep_cost:false, conversation:[],
      data_note: cleanSummary(result.summary) + '。公布票价见来源面板，食宿和交通按全员估算。余票、房源和开放情况需出行前核实。'
    });
    selected = 0;
    save(trip);
    progress.hidden = true;
    $('itinerary').scrollIntoView({behavior:'smooth'});
    toast(demo ? '已打开成都示例，未调用模型' : '新行程已保存在当前浏览器' + (result.memory_warning ? '。' + result.memory_warning : ''));
  } catch (error) {
    progress.textContent = error.message;
    toast(error.message);
  } finally {
    buttons.forEach(b => b.disabled = false);
    button.innerHTML = label;
  }
}

$('showcase-trip-btn').onclick = () => createTrip(true);
if ($('sample-trip-btn')) $('sample-trip-btn').onclick = () => createTrip(true);
const prefKey = 'trip-agent-preferences';
function remember() {
  try {
    if ($('remember-prefs').checked) localStorage.setItem(prefKey, selectedPreferences());
    else localStorage.removeItem(prefKey);
  } catch { toast('浏览器无法保存偏好'); }
}
try {
  const prefs = localStorage.getItem(prefKey);
  if (prefs !== null) { $('remember-prefs').checked = true; setPreferences(prefs.split('、')); }
} catch {}
$('remember-prefs').onchange = remember;
$('plan-form').addEventListener('click', event => {
  if (event.target.closest('[data-preference],[data-preset]')) remember();
});

revise = async function (event) {
  event.preventDefault();
  if (!current.complete_plan) return toast('旧行程仅支持手动编辑，请重新生成完整计划。');
  const instruction = $('instruction').value.trim();
  if (!instruction) return toast('请输入调整要求');
  const button = $('revise-form').querySelector('button[type="submit"]');
  button.disabled = true;
  button.textContent = '正在调整…';
  const progress = document.createElement('div');
  progress.className = 'team-progress';
  progress.setAttribute('role','status');
  $('revise-form').after(progress);
  const before = copy(current);
  const profile = before.source === 'demo' ? null : tripMemory.active();
  try {
    const result = await apiPost(before.source === 'demo' ? '/api/demo/revise' : '/api/trips/revise', {
      trip: {origin: before.origin, destination: before.destination, start_date: before.start_date, duration: before.duration, party_size: before.party_size || 1, budget: before.budget, complete_plan: !!before.complete_plan, sparse_policy:before.sparse_policy || 'strict', days: before.days, preferences:before.preferences, custom_requirements:before.custom_requirements},
      conversation:before.conversation || [],
      instruction, protected_days: before.protected_days || [], keep_cost: !!before.keep_cost
    }, progress, profile);
    if (current?.id !== before.id || !button.isConnected) return toast('行程已切换，请重新提交调整');
    showRevisionPreview(before, result, instruction, button, profile);
  } catch (error) {
    toast(error.message || '调整失败，请重试');
    button.disabled = false;
    button.textContent = '调整行程 ↗';
  } finally { progress.remove(); }
};

function showRevisionPreview(before, result, instruction, submitButton, profile) {
  document.querySelector('.revision-preview')?.remove();
  const oldCost = total(copy(before)).estimated_total;
  const newCost = total({days:result.days}).estimated_total;
  const delta = newCost - oldCost;
  const card = document.createElement('section');
  card.className = 'revision-preview';
  const costText = delta === 0 ? '不变' : (delta > 0 ? '增加 ' : '减少 ') + money(Math.abs(delta));
  card.innerHTML = `<div class="preview-top"><span class="section-kicker">REVIEW AI CHANGES</span>
    <h4>先看改动，再决定是否应用</h4><p>${esc(result.summary)}</p></div>
    <div class="preview-checks">${checkBadges(result.checks)}
      <span class="trust-check check-cost">估算费用${costText}</span></div>
    ${checkNotes(result.checks)}${fieldDiff(before, result)}
    <div class="preview-actions"><button type="button" class="preview-dismiss">放弃建议</button>
      <button type="button" class="preview-apply">应用修改</button></div>`;
  card.querySelector('.preview-actions').before(describeRun(result));
  const remember = tripMemory.preview(card, result.memory_preview);
  document.querySelector('.assistant-box').append(card);
  card.scrollIntoView({behavior:'smooth', block:'center'});
  const close = () => {card.remove(); submitButton.disabled=false; submitButton.textContent='调整行程 ↗';};
  card.querySelector('.preview-dismiss').onclick = () => {close(); toast('已放弃这次建议，原行程保持不变');};
  card.querySelector('.preview-apply').onclick = async () => {
    if (current?.id !== before.id || JSON.stringify(current.days) !== JSON.stringify(before.days) ||
        JSON.stringify(current.protected_days || []) !== JSON.stringify(before.protected_days || []) ||
        !!current.keep_cost !== !!before.keep_cost) {
      close(); return toast('行程或约束已变化，请重新生成建议');
    }
    const old = copy(before); old.previous = null;
    delete old.memory_undo;
    delete current.memory_undo;
    Object.assign(current, runFields(result));
    current.days = result.days;
    current.route_cache = {};
    selected = result.changed_days[0] - 1;
    if (current.source !== 'demo') current.source = result.source || 'online';
    current.previous = old;
    current.data_note = `行程调整：${cleanSummary(result.summary)}。公布票价见来源面板，其余按 ${current.party_size || 1} 人合计估算。房源、余票、班次及开放时间待核实。`;
    current.conversation = [...(current.conversation || []), {role:'user', text:instruction}, {role:'agent', text:result.summary}].slice(-12);
    save(total(current));
    toast(`已应用第 ${result.changed_days.join('、')} 天的修改，可撤销`);
    if (remember?.checked) {
      const applied = current;
      const status = await tripMemory.confirmChange(applied, result.memory_preview, instruction, profile);
      if (current === applied) toast('已应用修改。' + status);
    }
  };
}

async function checkProvider() {
  const tag = document.querySelector('.nav-tag');
  try {
  const state = await (await fetch(tripUrl('/api/health'), {cache:'no-store', headers:{'X-Pinggy-No-Screen':'true'}})).json();
    const dot = document.createElement('i');
    dot.className = 'status-dot' + (state.ready ? '' : ' status-off');
    tag.replaceChildren(dot, state.ready ? state.model + ' · 已配置' : '本地示例可用');
    document.querySelector('.form-footnote').textContent = state.ready
      ? (state.provider || '在线服务') + ' · 多次模型调用按量计费 · ' + (state.amap ? '高德地点查询已配置' : state.amap_status === 'invalid_format' ? '高德密钥格式需检查' : '地点待核实') + (state.railway === 'amap' ? ' · 高德铁路参考价' : state.railway ? ' · 火车票查询已配置' : ' · 铁路票价待查') + (state.flight ? ' · 机票查询已配置' : '')
      : '生成新行程需配置 ' + (state.provider || '在线服务') + ' 密钥，可先尝试完整示例。';
  } catch {
    tag.textContent = '离线 · 本机行程仍可看';
    const foot = document.querySelector('.form-footnote');
    if (foot) foot.textContent = '在线服务暂时连不上；已保存在本机的行程仍可查看，稍后可再试在线生成。';
  }
}
checkProvider();
window.addEventListener('focus', checkProvider);
