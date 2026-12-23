/* The profile identifier is local to this browser origin. Never add it to a trip. */
const tripMemory = (() => {
  const identityKey = 'trip-agent-profile-id';
  const enabledKey = 'trip-agent-memory-on';
  const dialog = $('memory-dialog');
  const toggle = $('memory-enabled');
  const sources = {generate:'新建行程', revision:'已确认的修改', manual:'手动保存'};
  const pending = new WeakMap();
  let profile, busy = false;

  function identity(create = false) {
    let id = localStorage.getItem(identityKey);
    if (!id && create) {
      id = crypto.randomUUID().replaceAll('-', '');
      localStorage.setItem(identityKey, id);
    }
    return id;
  }

  const active = activeTripProfile;

  function options() {
    const key = $('memory-key').value;
    const values = [...profile.fields[key].options];
    const saved = profile.items[key]?.value;
    if (saved && !values.includes(saved)) values.push(saved);
    $('memory-value').replaceChildren(...values.map(v => new Option(v, v)));
    if (saved) $('memory-value').value = saved;
  }

  function draw() {
    const selectedKey = $('memory-key').value;
    const fields = Object.entries(profile.fields);
    $('memory-key').replaceChildren(...fields.map(([key, field]) => new Option(field.label, key)));
    if (profile.fields[selectedKey]) $('memory-key').value = selectedKey;
    options();
    const items = Object.entries(profile.items);
    $('memory-items').replaceChildren();
    if (!items.length) $('memory-items').textContent = '暂时没有保存的偏好。';
    for (const [key, item] of items) {
      const row = document.createElement('div');
      row.className = 'memory-item';
      const text = document.createElement('div');
      const label = profile.fields[key].label;
      text.textContent = label + ' · ' + item.value;
      const note = document.createElement('small');
      note.textContent = sources[item.source] + ' · ' + new Date(item.updated_at).toLocaleDateString('zh-CN');
      text.append(note);
      const edit = document.createElement('button');
      edit.type = 'button';
      edit.textContent = '更正';
      edit.setAttribute('aria-label', '更正' + label);
      edit.onclick = () => { $('memory-key').value = key; options(); $('memory-value').focus(); };
      const remove = document.createElement('button');
      remove.type = 'button';
      remove.textContent = '忘记';
      remove.setAttribute('aria-label', '忘记' + label);
      remove.onclick = () => manage('update', {key, value:null}, '已忘记这条偏好');
      const actions = document.createElement('div');
      actions.append(edit, remove);
      row.append(text, actions);
      $('memory-items').append(row);
    }
  }

  function request(op, data, token) {
    return apiPost('/api/memory/' + op, data, null, token);
  }

  async function manage(op = 'profile', data = {}, message = '') {
    if (busy) return;
    busy = true;
    const controls = dialog.querySelectorAll('form button, #memory-items button, #memory-clear');
    controls.forEach(button => button.disabled = true);
    $('memory-status').textContent = '正在读取本机记忆…';
    try {
      const id = identity(true);
      profile = await request(op, {version:profile?.version, ...data}, id);
      if (op === 'learn') $('memory-text').value = '';
      draw();
      $('memory-status').textContent = message;
    } catch (error) {
      $('memory-status').textContent = error.message;
      // Refresh after a conflict without replaying a stale change.
      try { profile = await request('profile', {}, identity()); draw(); }
      catch { profile = null; $('memory-items').replaceChildren(); }
    } finally {
      dialog.querySelectorAll('form button, #memory-items button').forEach(b => b.disabled = !profile);
      $('memory-clear').disabled = !profile;
      busy = false;
    }
  }

  function sync() {
    toggle.checked = !!active();
    $('memory-state').textContent = toggle.checked
      ? '已启用 · 本浏览器下次规划时会读取偏好。'
      : '已暂停 · 仍可管理偏好，规划时不会读取或学习。';
  }

  toggle.onchange = () => {
    try {
      if (toggle.checked) identity(true);
      localStorage.setItem(enabledKey, toggle.checked ? '1' : '0');
      toast(toggle.checked ? '已启用跨会话记忆' : '已暂停记忆，已保存的偏好仍可管理');
    } catch { toast('浏览器无法保存记忆设置'); }
    sync();
  };
  $('memory-open').onclick = () => {
    sync();
    dialog.showModal();
    manage();
  };
  $('memory-close').onclick = () => dialog.close();
  $('memory-key').onchange = options;
  $('memory-text-form').onsubmit = event => {
    event.preventDefault();
    manage('learn', {text:$('memory-text').value.trim()}, '已保存识别出的偏好，请核对下方列表');
  };
  $('memory-edit').onsubmit = event => {
    event.preventDefault();
    manage('update', {key:$('memory-key').value, value:$('memory-value').value}, '偏好已保存');
  };
  $('memory-clear').onclick = () => {
    if (confirm('清空此浏览器对应的全部旅行记忆？已保存的行程和表单标签不受影响。')) {
      manage('clear', {}, '记忆已清空');
    }
  };
  window.addEventListener('storage', sync);
  sync();

  function preview(card, proposal) {
    if (!proposal) return null;
    const label = document.createElement('label');
    label.className = 'memory-choice';
    const option = document.createElement('input');
    option.type = 'checkbox';
    option.checked = !!active();
    const items = Object.entries(proposal.items).map(([name, value]) => name + ' · ' + value);
    label.append(option, '同时记住 ' + items.join('、'));
    card.querySelector('.preview-actions').before(label);
    return option;
  }

  async function confirmChange(trip, proposal, instruction, token) {
    if (!token || token !== active()) return '记忆已暂停，本次偏好未保存';
    const previous = trip.previous;
    const job = request('confirm', {version:proposal.version, text:instruction}, token);
    pending.set(trip, job);
    try {
      const result = await job;
      if (previous === trip.previous && result.version !== proposal.version) {
        trip.memory_undo = result.version;
        persistTripState();
      }
      if (dialog.open) manage();
      return '长期偏好已更新';
    } catch (error) { return '偏好未保存，' + error.message; }
    finally { pending.delete(trip); }
  }

  async function undo(trip) {
    if (pending.has(trip)) await pending.get(trip).catch(() => {});
    if (!trip.memory_undo) return;
    const token = active();
    if (!token) return toast('已撤销行程，记忆已暂停，请在管理记忆中核对偏好');
    try {
      await request('undo', {version:trip.memory_undo}, token);
      if (dialog.open) manage();
      toast('已撤销行程及这次保存的偏好');
    } catch (error) { toast('已撤销行程，记忆未回退。' + error.message); }
  }
  return {active, preview, confirmChange, undo, refresh:() => { if (dialog.open) manage(); }};
})();
