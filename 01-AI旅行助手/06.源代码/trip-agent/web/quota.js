/* Shows the server-enforced per-visitor AI allowance and reacts to every apiPost result. */
(() => {
  const bar = document.getElementById('quota-bar');
  if (!bar) return;
  const metrics = bar.querySelector('.quota-metrics');
  const resetEl = bar.querySelector('[data-q="reset"]');
  const hintEl = bar.querySelector('[data-q="hint"]');
  const LABELS = {day: '今日', week: '本周', month: '本月'};
  let last = null;

  function render(q) {
    if (!q || !q.limits || !q.used || !q.remaining) return;
    last = q;
    bar.hidden = false;
    bar.classList.remove('is-offline');
    bar.classList.toggle('blocked', !!q.blocked);
    metrics.innerHTML = ['day', 'week', 'month'].map(k => {
      const left = Number(q.remaining[k] ?? 0);
      return `<span class="quota-chip${left <= 0 ? ' zero' : ''}" title="${LABELS[k]}最多 ${q.limits[k]} 次，还剩 ${left} 次"><span>${LABELS[k]}</span> <b>${Number(q.used[k] ?? 0)}</b>/${Number(q.limits[k] ?? 0)}${left <= 0 ? ' · 用完' : ''}</span>`;
    }).join('');
    const hour = String(q.reset_hour ?? 12).padStart(2, '0');
    if (q.blocked) {
      resetEl.textContent = q.message || 'AI 额度已用完，等下次刷新再来。';
      hintEl.textContent = q.blocked === 'global'
        ? '今天来的人太多，全站额度暂时用完了；示例行程、地图和天气仍然可以看。'
        : `额度按每个访客单独计算；本周滚动 ${q.week_window_days ?? 7} 天、本月滚动 ${q.month_window_days ?? 30} 天，每次 AI 生成或修改计 1 次。`;
    } else {
      resetEl.textContent = `每天 ${hour}:00 刷新 · 周/月为滚动 ${q.week_window_days ?? 7}/${q.month_window_days ?? 30} 天`;
      hintEl.textContent = '每次 AI 生成或修改行程计 1 次；示例行程、地图、天气不扣次数。';
    }
    document.querySelectorAll('#generate-btn, #submit-wish').forEach(btn => {
      if (q.blocked) {
        if (!btn.disabled) { btn.dataset.quotaDisabled = '1'; btn.disabled = true; }
        btn.title = q.message || 'AI 额度已用完';
      } else if (btn.dataset.quotaDisabled) {
        delete btn.dataset.quotaDisabled;
        btn.disabled = false;
        btn.title = '';
      }
    });
  }

  function offline() {
    bar.hidden = false;
    bar.classList.add('is-offline');
    bar.classList.remove('blocked');
    metrics.innerHTML = '<span class="quota-chip zero">额度服务暂时连不上</span>';
    resetEl.textContent = '请检查网络后刷新';
    hintEl.textContent = '页面仍可浏览；连上服务后才会显示剩余次数。';
  }

  async function refresh() {
    try {
      const res = await fetch(tripUrl('/api/quota'), {
        headers: {'X-Trip-Client': tripClientId, 'X-Pinggy-No-Screen': 'true', 'Accept': 'application/json'},
        cache: 'no-store'
      });
      if (!res.ok) throw new Error('status ' + res.status);
      render(await res.json());
    } catch (_) {
      offline();
    }
  }

  window.tripQuota = {render, refresh};
  window.addEventListener('trip-quota', event => render(event.detail));
  document.addEventListener('visibilitychange', () => { if (!document.hidden) refresh(); });
  window.addEventListener('focus', refresh);
  refresh();
  setInterval(refresh, 60000);
})();
