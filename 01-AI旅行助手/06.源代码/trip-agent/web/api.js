// Public deployment can point the page at a separate API origin (e.g. the GitHub Pages frontend
// talking to the quota-enforcing backend). Empty means same-origin, as in local preview.
const TRIP_API_BASE = String(window.TRIP_API_BASE || '').replace(/\/+$/, '');
function tripUrl(path) {
  return /^https?:\/\//i.test(path) ? path : TRIP_API_BASE + path;
}
function notifyTripQuota(quota) {
  if (!quota) return;
  try { window.dispatchEvent(new CustomEvent('trip-quota', {detail: quota})); } catch (_) {}
}

// The rate-limit identifier is independent of the opt-in memory identifier.
const tripClientId = (() => {
  const key = 'trip-agent-client-v1';
  try {
    const id = localStorage.getItem(key);
    if (/^[A-Za-z0-9_-]{8,64}$/.test(id || '')) return id;
    const next = crypto.randomUUID();
    localStorage.setItem(key, next);
    return next;
  } catch { return crypto.randomUUID(); }
})();

function activeTripProfile() {
  try {
    if (localStorage.getItem('trip-agent-memory-on') !== '1') return null;
    const id = localStorage.getItem('trip-agent-profile-id');
    return /^[a-f0-9]{32}$/.test(id || '') ? id : null;
  } catch { return null; }
}

function apiError(data) {
  const error = new Error(typeof data === 'string' ? data : data?.error || '请求失败，请重试');
  if (data && typeof data === 'object') error.details = data;
  return error;
}

async function apiPost(path, body, progress, profile = null) {
  let response;
  try {
    const headers = {'X-Trip-Client':tripClientId, 'X-Pinggy-No-Screen': 'true', 'Content-Type': 'application/json', 'Accept': progress ? 'application/x-ndjson' : 'application/json'};
    if (profile && (path.startsWith('/api/memory/') || path.startsWith('/api/trips/'))) {
      headers['X-Trip-Profile'] = profile;
    }
    response = await fetch(tripUrl(path), {
      method: 'POST',
      headers,
      body: JSON.stringify(body),
      signal: AbortSignal.timeout(progress ? 330000 : 125000)
    });
  } catch (error) {
    if (error.name === 'TimeoutError') throw new Error('请求超时，请检查协作记录后重试。');
    if (window.tripQuota) setTimeout(() => window.tripQuota.refresh(), 400);
    throw new Error('暂时连不上行程服务，请检查网络，或稍后再试。');
  }
  if (!response.headers.get('Content-Type')?.includes('ndjson')) {
    const result = await response.json();
    if (result && result.quota) notifyTripQuota(result.quota);
    if (!response.ok) throw apiError(result);
    return result;
  }
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = '';
  while (true) {
    const {value, done} = await reader.read();
    if (done) throw new Error('响应中断，行程未保存，请重试。');
    buffer += value;
    const lines = buffer.split('\n');
    buffer = lines.pop();
    for (const line of lines) {
      const {type, data} = JSON.parse(line);
      if (type === 'error') {
        if (data && data.quota) notifyTripQuota(data.quota);
        throw apiError(data);
      }
      if (type === 'result') {
        if (data && data.quota) notifyTripQuota(data.quota);
        return data;
      }
      progress.hidden = false;
      progress.textContent = data.name + ' · ' + data.message;
    }
  }
}

function runFields(result) {
  return {
    trace:result.trace, model:result.model, calls:result.calls,
    checks:result.checks, elapsed_s:result.elapsed_s, usage:result.usage,
    evidence:result.evidence, sparse_policy:result.sparse_policy || 'strict',
    amap_usage:result.amap_usage, fare_usage:result.fare_usage, summary:result.summary,
    weather:result.weather, weather_guide:result.weather_guide, outdoor_places:result.outdoor_places,
    weather_checked_at:Date.now(), weather_error:''
  };
}
