const $=id=>document.getElementById(id),KEY='trip-agent-v1';
const esc=x=>String(x??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const money=x=>'¥'+Number(x||0).toLocaleString('zh-CN'),copy=x=>JSON.parse(JSON.stringify(x));
let trips=(()=>{try{let x=JSON.parse(localStorage.getItem(KEY)||'[]');return Array.isArray(x)?x:[]}catch{return[]}})(),current=trips[0]||null,selected=0,timer;
function toast(s){let e=$('toast');e.textContent=s;e.classList.add('show');clearTimeout(timer);timer=setTimeout(()=>e.classList.remove('show'),3700)}
function total(t){t.estimated_total=t.days.reduce((n,d)=>n+(Number(d.transport_cost)||0)+d.activities.reduce((m,a)=>m+(Number(a.cost)||0),0)+(d.meals||[]).reduce((m,a)=>m+(Number(a.cost)||0),0)+(Number(d.lodging?.cost)||0)+(d.travel_legs||[]).reduce((m,a)=>m+(Number(a.cost)||0),0),0);return t}
function save(t){trips=trips.filter(x=>x.id!==t.id);trips.unshift(t);trips=trips.slice(0,30);current=t;try{localStorage.setItem(KEY,JSON.stringify(trips))}catch{toast('浏览器存储空间不足')}renderList();renderTrip()}
function renderList(){$('trip-list').innerHTML=trips.length?trips.map(t=>`<button class="trip-item ${current?.id===t.id?'active':''}" data-id="${esc(t.id)}"><strong>${esc(t.destination)} · ${t.duration} 日游</strong><small>预计 ${money(t.estimated_total)} · 本地保存</small></button>`).join(''):'<div class="empty-small">还没有保存的行程。<br>写下第一句想去哪儿，它就会出现在这里。</div>';document.querySelectorAll('.trip-item').forEach(b=>b.onclick=()=>{current=trips.find(t=>t.id===b.dataset.id);selected=0;renderList();renderTrip();$('itinerary').scrollIntoView({behavior:'smooth'})})}
function renderTrip(){if(!current)return;let t=current,d=t.days[selected]||t.days[0];$('main-panel').innerHTML=`<div class="trip-view"><div class="trip-head"><div><span class="section-kicker">YOUR JOURNEY · 行程手记</span><h3>${esc(t.destination)} · ${t.duration} 日旅行</h3><p>偏好：${esc(t.preferences||'随心探索')} · 行程详情</p></div><div class="trip-head-actions"><button class="action-btn" id="md">↓ Markdown</button><button class="action-btn" id="json">↓ JSON</button><button class="action-btn" id="undo">↶ 撤销</button></div></div><div class="stats"><div class="stat"><small>全程总预算</small><strong>${money(t.budget)}</strong></div><div class="stat"><small>行程费用估算</small><strong class="${t.estimated_total>t.budget?'over':''}">${money(t.estimated_total)}</strong></div><div class="stat"><small>剩余预算</small><strong class="${t.budget-t.estimated_total<0?'over':''}">${money(t.budget-t.estimated_total)}</strong></div></div><div class="note">${esc(t.data_note)} 数据保存在当前浏览器。</div><div class="day-tabs">${t.days.map((x,i)=>`<button class="day-tab ${i===selected?'active':''}" data-day="${i}">DAY ${x.day}</button>`).join('')}</div><h4 class="day-title">Day ${d.day} · ${esc(d.title)}</h4><div class="timeline">${d.activities.map((a,i)=>`<div class="activity"><time>${esc(a.time)}</time><div><strong>${esc(a.place)}</strong><p>${esc(a.description)}${a.kind === 'free_time' ? '' : ` · <a class="map-link" target="_blank" rel="noopener noreferrer" href="https://www.openstreetmap.org/search?query=${encodeURIComponent(t.destination+' '+a.place)}">地图 ↗</a>`} <button class="edit-link" data-edit="${i}">编辑</button></p></div><span class="activity-cost">${money(a.cost)}</span></div>`).join('')}</div><div class="assistant-box"><h4>✦ 想怎么改，告诉旅伴</h4><p>试着说“第二天晚点出发”“减少步行”或“降低预算”；也可以直接编辑某一项活动。</p><form id="revise-form" class="revise-row"><input id="instruction" placeholder="例如：第二天不想早起，安排轻松一点" maxlength="300" required><button type="submit">调整行程 ↗</button></form><div class="prompt-chips"><button data-prompt="第二天晚点出发，安排轻松一点">第二天晚点出发</button><button data-prompt="减少步行和活动">减少步行</button><button data-prompt="降低预算">降低预算</button><button data-prompt="第一天增加博物馆">增加博物馆</button></div></div></div>`;document.querySelectorAll('.day-tab').forEach(b=>b.onclick=()=>{selected=Number(b.dataset.day);renderTrip()});document.querySelectorAll('[data-prompt]').forEach(b=>b.onclick=()=>{$('instruction').value=b.dataset.prompt;$('instruction').focus()});document.querySelectorAll('[data-edit]').forEach(b=>b.onclick=()=>editActivity(Number(b.dataset.edit)));$('revise-form').onsubmit=revise;$('md').onclick=()=>download(t.destination+'-行程.md',markdown(t),'text/markdown');$('json').onclick=()=>download(t.destination+'-行程.json',JSON.stringify({...t,previous:undefined,memory_undo:undefined,checks:undefined,trace:undefined},null,2),'application/json');$('undo').onclick=()=>{if(!t.previous)return toast('没有可撤销的修改');let old=t.previous;old.previous=null;save(old);toast('已撤销上次修改');tripMemory.undo(t)}}
function editActivity(i) {
  const trip = current, day = trip.days[selected], activity = day.activities[i];
  if (trip.protected_days?.includes(selected + 1)) return toast('请先解除当天保护');
  const place = prompt('地点名称', activity.place)?.trim();
  if (place == null) return;
  if (!place || place.length > 90) return toast('地点应为 1–90 个字');
  if (day.activities.some((item, j) => j !== i && item.place === place)) return toast('当天已有该地点');
  const time = prompt('开始时间（HH:MM）', activity.time);
  if (time === null) return;
  if (!/^([01]\d|2[0-3]):[0-5]\d$/.test(time)) return toast('时间格式应为 HH:MM');
  const minutes = v => Number(v.slice(0,2)) * 60 + Number(v.slice(3));
  const from = minutes(time), to = from + (activity.duration_minutes || 60);
  if (to > 1440 || day.activities.some((a,j) => j !== i && minutes(a.time) < to &&
      minutes(a.time) + (a.duration_minutes || 60) > from)) return toast('该时段与其他活动冲突或跨天');
  if (day.meals?.some(m => minutes(m.time) < to && minutes(m.time) + 60 > from)) return toast('与用餐时间冲突，每餐预留 60 分钟');
  const raw = prompt('预计费用（元）', activity.cost);
  if (raw === null) return;
  const cost = Number(raw);
  if (!raw.trim() || !Number.isInteger(cost) || cost < 0 || cost > 100000) return toast('请输入 0–100000 的整数费用');
  if (total(copy(trip)).estimated_total + cost - activity.cost > trip.budget ||
      (trip.keep_cost && cost > activity.cost)) return toast('修改超出费用限制');
  if (place === '自由安排（不指定景点）' && (trip.sparse_policy !== 'relaxed' || cost !== 0)) {
    return toast('自由活动须先确认留白，且活动费用应为零');
  }
  const old = copy(trip);
  old.previous = null;
  if (place !== activity.place) {
    activity.description = '手动修改的地点，请自行核对详情。';
    delete trip.route_cache?.[day.day];
    delete activity.place_id;
    delete activity.kind;
  }
  if (place === '自由安排（不指定景点）') activity.kind = 'free_time';
  Object.assign(activity, {place, time, cost});
  day.activities.sort((x,y) => x.time.localeCompare(y.time));
  delete old.memory_undo;
  delete trip.memory_undo;
  trip.previous = old;
  trip.trace = [];
  delete trip.checks;
  delete trip.evidence;
  delete day.transfers;
  delete trip.route_cache?.[day.day];
  delete trip.summary;
  delete trip.usage;
  delete trip.elapsed_s;
  delete trip.calls;
  delete day.weather_backup;
  delete trip.outdoor_places?.[day.day];
  trip.data_note = '已手动编辑，请重新核对时间与费用。';
  save(total(trip));
  toast('活动已更新');
}
let revise;
function markdown(t){
  const lines=[`# ${t.origin?`${t.origin} → `:''}${t.destination} ${t.duration} 日行程`,'',`全程总预算：${money(t.budget)} · 全员费用估算：${money(t.estimated_total)}`,'',t.data_note,''];
  for(const d of t.days){
    lines.push(`## Day ${d.day}${t.start_date?' · '+new Date(Date.parse(t.start_date+'T00:00:00Z')+(d.day-1)*86400000).toISOString().slice(0,10):''} · ${d.title}`,'');
    const guide = t.weather_guide?.[dayDate(t, d.day)];
    if (guide) lines.push('**天气参考** · ' + guide.label + '。' + guide.advice, '');
    if (d.weather_backup) lines.push('**天气备选** · ' + d.weather_backup, '');
    lines.push('### 景点与活动',...d.activities.map(a=>`- ${a.time} **${a.place}** · ${a.description}（估算 ${money(a.cost)}）`),'');
    if(d.meals?.length) lines.push('### 餐饮',...d.meals.map(m=>`- ${m.time} ${m.meal_type} · ${m.place}：${m.description}（估算 ${money(m.cost)}）`),'');
    if(d.lodging) lines.push('### 住宿',`- ${d.lodging.name} · ${d.lodging.area}：${d.lodging.description}（估算 ${money(d.lodging.cost)}）`,'');
    lines.push('### 交通',`- 市内：${d.transport_plan||'按当日行程选择'}（估算 ${money(d.transport_cost)}）`,...(d.travel_legs||[]).map(l=>`- ${l.phase}：${l.from} → ${l.to} · ${l.mode}，${l.description}（估算 ${money(l.cost)}，约 ${l.duration_minutes} 分钟）`),'');
  }
  return lines.join('\n') + TripFacts.markdown(t);
}
function download(name,content,type){let url=URL.createObjectURL(new Blob([content],{type:type+';charset=utf-8'})),a=document.createElement('a');a.href=url;a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(url),1000)}
$('new-trip-btn').onclick=()=>{$('planner').scrollIntoView({behavior:'smooth'});$('origin').focus()};
renderList();
