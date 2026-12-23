/* Local parsing only. Out-of-range inputs should never trigger a paid request. */
const KNOWN_CITIES = ['成都','高密','上海','北京','杭州','西安','重庆','广州','深圳','南京','苏州','厦门','三亚','大理','丽江','青岛','长沙','武汉','香港','澳门','东京','大阪','京都','首尔','曼谷','新加坡','巴黎','伦敦','纽约','悉尼','冰岛','西藏','新疆','云南','海南'];
const PREFERENCE_RULES = [
  [/美食|好吃|小吃|吃货|吃吃喝喝/, '美食'],
  [/自然风光|风景|山水|海边|海岛|雪山|湖/, '自然风光'],
  [/博物馆|展览|历史|文化/, '博物馆'],
  [/citywalk|city walk|城市漫步|逛街|压马路/i, 'Citywalk'],
  [/亲子|带娃|孩子|小朋友/, '亲子'],
  [/慢节奏|悠闲|放松|不赶|慢游|发呆/, '慢节奏'],
  [/购物|买买买|商场/, '购物'],
  [/摄影|拍照|出片/, '摄影'],
  [/咖啡/, '咖啡']
];
function cnNumber(text) {
  if (/^\d+$/.test(text)) return Number(text);
  const digits = {零:0,一:1,二:2,两:2,三:3,四:4,五:5,六:6,七:7,八:8,九:9};
  if (text === '十') return 10;
  if (text.includes('十')) {
    const [left, right] = text.split('十');
    return (left ? digits[left] || 0 : 1) * 10 + (right ? digits[right] || 0 : 0);
  }
  let value = 0;
  for (const ch of text) value = value * 10 + (digits[ch] ?? 0);
  return value || 0;
}
function shiftDate(iso, count) {
  const value = new Date(iso + 'T00:00:00Z');
  if (!Number.isFinite(value.getTime()) || value.toISOString().slice(0,10) !== iso) return null;
  value.setUTCDate(value.getUTCDate() + count);
  return value.toISOString().slice(0,10);
}
function wishDates(text, today) {
  const dates = [];
  const pattern = /(?:(\d{4})\s*(?:年|-)\s*)?(\d{1,2})\s*(?:月|-)\s*(\d{1,2})\s*(?:日|号)?/g;
  let previousEnd = 0;
  for (const match of text.matchAll(pattern)) {
    if (match[0].includes('-') && !match[1]) continue;
    if (dates.length && !/^\s*(?:至|到|~|～|—|-|出发[，,]\s*)\s*$/.test(text.slice(previousEnd, match.index))) break;
    const base = dates[0] || today;
    let year = Number(match[1] || base.slice(0,4));
    const md = match[2].padStart(2,'0') + '-' + match[3].padStart(2,'0');
    if (!match[1] && year + '-' + md < base) year++;
    const date = year + '-' + md;
    if (!shiftDate(date, 0)) return {error:'日期不存在，请核对月份和日期。'};
    dates.push(date);
    previousEnd = match.index + match[0].length;
    if (dates.length === 2) break;
  }
  const start = dates[0] || shiftDate(today, 7);
  if (start < today || start > shiftDate(today, 365)) return {error:'出发日期应在今天至一年内。'};
  const end = dates[1];
  if (end && end < start) return {error:'结束日期不能早于出发日期。'};
  const span = end ? Math.round((Date.parse(end) - Date.parse(start)) / 86400000) + 1 : null;
  return {start, span, assumed:!dates.length};
}

function parseWish(rawText, today = new Date().toLocaleDateString('sv-SE', {timeZone:'Asia/Shanghai'})) {
  const raw = String(rawText || '').trim();
  const text = raw.normalize('NFKC').replace(
    /(\d{1,2})(月|-)(\d{1,2})[号日]?\s*(到|至|~|—)\s*(\d{1,2})[号日]?(?![\d月天-])/g,
    (_, month, sep, start, link, end) => month + sep + start + link + month + '月' + end + '日'
  );
  if (!text) return {error: '先告诉我你的旅行愿望吧，比如“从上海去成都玩3天，2个人，预算5000”。'};
  const dates = wishDates(text, today);
  if (dates.error) return dates;
  const working = text.replace(/(?:\d{4}\s*年\s*)?\d{1,2}\s*月\s*\d{1,2}\s*[日号]?|\d{4}-\d{1,2}-\d{1,2}/g, ' ');
  let origin = '';
  let originDefault = false;
  let destination = '';
  const fromMatch = text.match(/从\s*([\u4e00-\u9fa5]{2,8}?)\s*(?:出发|去|到|飞|坐|乘|前往|动身)/);
  if (fromMatch) origin = fromMatch[1];
  if (!origin) {
    const imMatch = text.match(/(?:我在|人在|坐标|目前在)\s*([\u4e00-\u9fa5]{2,6})/);
    if (imMatch) origin = imMatch[1];
  }
  const cityHits = [];
  for (const city of KNOWN_CITIES) {
    let index = text.indexOf(city);
    while (index >= 0) { cityHits.push({city, index}); index = text.indexOf(city, index + 1); }
  }
  cityHits.sort((a, b) => a.index - b.index);
  if (!origin && cityHits.length > 1) {
    const first = cityHits[0], next = cityHits[1];
    const between = text.slice(first.index + first.city.length, next.index);
    if (/^\s*(?:出发|出发去|前往|到|去|飞|飞往|→|->|往返|至)\s*$/.test(between)) {
      origin = first.city;
      destination = next.city;
    }
  }
  if (origin) {
    origin = KNOWN_CITIES.find(city => origin.includes(city)) || origin;
  }
  const otherHits = cityHits.filter(hit => hit.city !== origin);
  if (!destination && otherHits.length) destination = otherHits[0].city;
  if (!destination) {
    const toMatch = text.match(/(?:想去|想去的地方是|目的地|去|到|前往|飞往|飞)\s*([\u4e00-\u9fa5]{2,10}?)(?=\d|玩|旅游|旅行|逛|待|呆|住|自由行|，|,|。|！|!|\s|$)/);
    if (toMatch && !/^(哪|哪里|哪儿|什么地方)$/.test(toMatch[1])) destination = toMatch[1];
  }
  if (!destination && origin && (/同城|本地游/.test(text) || cityHits.filter(hit => hit.city === origin).length > 1)) destination = origin;
  if (!destination) return {error: '没听出你想去哪里。可以试试：“我想从上海去成都玩3天，2个人，预算5000”。'};
  if (!origin) {
    originDefault = true;
    origin = destination === '上海' ? '北京' : '上海';
  }
  if (/[-负]\s*\d+\s*(?:天|日|晚|个?人|元)|预算\s*[-负]/.test(working)) return {error:'天数、人数和预算不可为负数。'};
  const dayMatch = working.match(/(?<![第\d])(\d+|[零一二两三四五六七八九十]+)\s*(天|日|晚)/);
  const dayCount = dayMatch ? cnNumber(dayMatch[1]) + (dayMatch[2] === '晚' ? 1 : 0) : null;
  if (dates.span && dayCount != null && dates.span !== dayCount) {
    return {error:'日期范围与旅行天数不一致，请核对起止日期和天数。'};
  }
  const flexible = /周末/.test(text) ? 2 : /一周|一个星期/.test(text) ? 7 : null;
  const days = dates.span ?? dayCount ?? flexible ?? 3;
  if (days < 1 || days > 10) return {error:'目前支持 1–10 天，请调整旅行天数。'};
  const partyMatch = working.match(/(\d+|[零一二两三四五六七八九十]+)\s*个?\s*人/);
  const party = partyMatch ? cnNumber(partyMatch[1]) : 2;
  if (party < 1 || party > 12) return {error:'目前支持 1–12 人，请核对出行人数。'};
  const unit = {'万':10000,'w':10000,'W':10000,'千':1000,'k':1000,'K':1000,'百':100};
  const amount = working.replace(/(\d)[,，](?=\d{3}(?:\D|$))/g,'$1');
  const match = amount.match(/(?:总预算|预算|总花费|花费|费用|人均)[^\d，,。；;]{0,6}?(\d+(?:\.\d+)?|[零一二两三四五六七八九十]+)\s*(万|千|百|[wWkK])?/)
    || amount.match(/(\d+(?:\.\d+)?)\s*(万|千|百|[wWkK])?\s*(?:元|块)?\s*(?:的)?\s*(?:总)?(?:预算|花费|费用)/)
    || amount.match(/(\d+(?:\.\d+)?)\s*(万|千|[wWkK])?\s*(?:元|块)(?:钱)?/);
  if (!match && /预算|总花费/.test(text)) return {error:'请把预算写成明确的金额，例如“预算5000”。'};
  let budget = 5000;
  if (match) {
    const value = /^\d/.test(match[1]) ? Number(match[1]) : cnNumber(match[1]);
    budget = Math.round(value * (unit[match[2]] || 1) * (match[0].includes('人均') ? party : 1));
  }
  if (budget < 100 || budget > 100000) return {error:'全员总预算应为 100–100000 元，请核对金额。'};
  const preferences = [...new Set(PREFERENCE_RULES.filter(([pattern]) => pattern.test(text)).map(([, label]) => label))].join('、') || '随心探索';
  const start = dates.start;
  const assumptions = [];
  if (originDefault) assumptions.push('没说出发地，先按 ' + origin + ' 出发');
  if (dates.assumed) assumptions.push('没说具体日期，先按 ' + start + ' 出发');
  if (!dates.span && !dayMatch && !flexible) assumptions.push('没说天数，先按 3 天安排');
  if (!partyMatch) assumptions.push('没说人数，先按 2 人安排');
  if (!match) assumptions.push('没说预算，先按 5,000 元算');
  return {raw, origin, destination, days, partySize:party, budget, preferences,
    custom_requirements:raw.slice(0, 300), start_date:start, end_date:shiftDate(start, days-1),
    assumptions, originDefault, dateAssumed:dates.assumed, budgetAssumed:!match};
}

if (typeof module !== 'undefined') module.exports = {parseWish, shiftDate};
