/* 环游 · 换光
   Reads the same keys as the site's js/look.js (`nova-palette`, `nova-style`) so a visitor who has
   already chosen a site palette finds 环游 in that same light. With no stored site look, falls back
   to the journal's warm paper / copper. A local `trip-light` choice (随站 / 纸 / 夜 / 雾) can
   override it without touching the site's own keys. Runs in <head>, before CSS paints. */
(function () {
  'use strict';
  var root = document.documentElement;

  /* 60 site palettes: id -> [bg, fg, a1, a2, a3, name] — mirrored from me/js/look.js. */
  var SITE = {
    aurora:['#05060f','#eaf2ff','#6ff3ff','#a98bff','#ff5fc8','极光'],
    acid:['#060805','#f0ffe8','#c8ff2e','#2bff9b','#16e0ff','酸柠'],
    magenta:['#0a050a','#ffe8f6','#ff2ea6','#b02bff','#ff7bd5','洋红'],
    cyber:['#03070a','#e6ffee','#24e8ff','#ff2ea6','#c8ff2e','赛博'],
    lava:['#0a0504','#fff0e6','#ff5a1f','#ffcf3d','#ff2d55','熔岩'],
    toxic:['#04080a','#e8fffb','#3dffa2','#00d4ff','#c6ff00','毒绿'],
    ultra:['#070513','#efe9ff','#7b5cff','#ff4fd8','#46e6ff','紫外'],
    ember:['#0b0603','#ffeedd','#ff8a1f','#ff3d6e','#ffd166','赤焰'],
    ice:['#021018','#e9fbff','#61f4ff','#4d8dff','#d16bff','冰爆'],
    bubble:['#120610','#ffeaf7','#ff4fa3','#ff9f45','#a45cff','泡泡糖'],
    matrix:['#020a04','#d9ffe3','#00ff85','#9dff00','#00e0d0','矩阵'],
    cobalt:['#020814','#e6f2ff','#2f7bff','#00e5ff','#9d7bff','钴蓝'],
    'mist-sage':['#e8e9e3','#2e332f','#8ea58d','#b6a894','#6d8279','雾苔'],
    'dust-rose':['#ece3e3','#382f30','#b1838a','#9b8e86','#7c6a6b','灰玫瑰'],
    terracotta:['#eee3d8','#3a2e27','#b1765c','#9a8a6e','#6f7a72','陶土'],
    'fog-blue':['#e5e9ec','#2b3238','#8499ab','#a7b5bd','#5e7080','雾蓝'],
    oat:['#f0eadf','#35312a','#bfa781','#99a288','#7a6e5d','燕麦'],
    'muted-violet':['#e8e4ea','#322c38','#9b8eaa','#b8a7b4','#6c6275','灰紫'],
    moss:['#e6e8df','#2e332b','#8c9971','#a7a48d','#5e6a51','苔绿'],
    ochre:['#ece1d4','#3b2e25','#a8724e','#bfa182','#796955','赭石'],
    slate:['#e3e6e6','#2a2f31','#7e8d91','#a2adad','#5a696d','石板'],
    'sand-gold':['#efe8d9','#36302a','#bda268','#a3987c','#7d7156','沙金'],
    'pale-clay':['#ede4e0','#382e2b','#ad8b7e','#a49c8e','#796b63','粉陶'],
    'silver-mist':['#e7eaea','#2b3031','#8f9da0','#b3bdbc','#667676','银雾'],
    peach:['#fdf5f0','#4a3730','#f0a487','#f3c9a8','#c98f7e','蜜桃'],
    mint:['#f0faf6','#2f4540','#7fd8bb','#a8e3cd','#5aa79a','薄荷'],
    lilac:['#f7f3fb','#3c3348','#b79ce0','#d3c2ef','#8f7bb5','丁香'],
    sky:['#f0f7fc','#2f3d4a','#8cc6ea','#b7dbf2','#6b93b8','天青'],
    butter:['#fdfaf0','#473f2e','#efcf7a','#f3e3b0','#b89a55','奶油'],
    coral:['#fff4f2','#4a3230','#f59b91','#f7c2b6','#c4746c','珊瑚'],
    seafoam:['#f1faf8','#2f4544','#9fe0d8','#c3ece7','#64a8a3','海沫'],
    rose:['#fdf2f5','#48313a','#efa1b8','#f5c6d4','#bf7d93','蔷薇'],
    lime:['#f7fbf0','#3a4330','#c3dd86','#dcecad','#8ba45f','嫩芽'],
    cotton:['#fbf6fb','#423a46','#d9b6dc','#ebd3ea','#a98bac','棉糖'],
    'ice-blue':['#f4f9fb','#33424a','#a7d3e0','#c9e6ee','#6f9aa8','冰蓝'],
    apricot:['#fdf7f1','#493a2e','#eebd93','#f4dcc0','#b98f68','杏'],
    xuan:['#efe7d9','#16130f','#c03a24','#2f4b46','#8b7f68','宣纸'],
    celadon:['#e9efe9','#1b2620','#4f8a72','#9db8a8','#2f5c4c','青瓷'],
    indigo:['#e8ecf2','#151c26','#2f4f8f','#6f86b5','#1f3a6b','靛蓝'],
    'ochre-ink':['#f0e8da','#221c14','#9c5b2a','#6b5a3e','#c0392b','赭墨'],
    moon:['#eef2f4','#171d22','#5a7d94','#9fb4c0','#34556b','月白'],
    cinnabar:['#f2e9e2','#1e1512','#b52d1f','#8a6a4a','#d4763a','朱砂'],
    pine:['#e9ebe6','#141814','#365046','#6f8375','#8a9a72','松烟'],
    gamboge:['#f5edda','#241d10','#c99218','#7a6a3e','#a34a1c','藤黄'],
    dai:['#e7eaee','#12161c','#3b4a63','#6d7e96','#24303f','黛青'],
    lotus:['#f2ebee','#241a20','#8f5570','#b08f9e','#5f3b4e','藕荷'],
    crab:['#f0e9e0','#1d1812','#a35a3a','#7b6a52','#4a5d52','蟹壳'],
    jade:['#e9ecea','#131714','#2f4b46','#4f7a6a','#9aa88f','墨玉'],
    midnight:['#05070f','#e6ecff','#4b6bff','#6f8cff','#b9c7ff','午夜'],
    emerald:['#03110d','#dcfff2','#2fbf8f','#57e3b8','#b8f5dd','翡翠'],
    burgundy:['#0e0507','#ffe8ea','#b0334a','#e05a6e','#ffb3bd','酒红'],
    plum:['#0b0510','#f6e9ff','#8b4fd8','#b47cf0','#e3c9ff','李子'],
    graphite:['#0a0b0c','#eceff1','#8a99a6','#b8c4cd','#e3eaef','石墨'],
    copper:['#0d0705','#ffefe2','#c47a3e','#e8a86a','#ffd8b0','铜'],
    'teal-noir':['#030c0e','#d9f7f7','#2a8f8f','#57c4c0','#b0efe9','墨青'],
    royal:['#040713','#e8f0ff','#2a5bd7','#5586f0','#a9c4ff','宝蓝'],
    'moss-noir':['#070b06','#eafbe0','#5f8f3a','#8fbf5c','#cbe8a8','深苔'],
    rosewood:['#0c0608','#ffeef0','#8f3f52','#b96a7c','#e8b6bf','紫檀'],
    steel:['#07080a','#eef2f5','#5f7f9f','#8fb0c9','#cfe3ef','冷钢'],
    'ink-noir':['#08090a','#f0f0ee','#b9b2a6','#8a8378','#e5ddcd','焦墨']
  };

  /* The journal's own three lights. 纸 is the fallback when the site has no stored palette. */
  var THEMES = {
    paper: { bg:'#efe7d9', fg:'#1c1712', a1:'#a3542c', a2:'#2f4b46', a3:'#b3915f', name:'纸' },
    night: { bg:'#14110e', fg:'#f0e8db', a1:'#d79a63', a2:'#a5bfb1', a3:'#e8c795', name:'夜' },
    mist:  { bg:'#e5eaeb', fg:'#1b2729', a1:'#8f5a39', a2:'#3f6b68', a3:'#a6b3b0', name:'雾' }
  };

  var STYLE_MAP = {
    print:    { display:'var(--t-serif)', weight:500, tracking:'.015em', radius:'3px' },
    cinematic:{ display:'var(--t-serif)', weight:500, tracking:'.05em',  radius:'8px' },
    cyber:    { display:'var(--t-mono)',  weight:500, tracking:'-.01em', radius:'2px' },
    soft:     { display:'var(--t-sans)',  weight:700, tracking:'-.01em', radius:'22px' },
    ocean:    { display:'var(--t-serif)', weight:500, tracking:'.03em',  radius:'10px' },
    glass:    { display:'var(--t-serif)', weight:600, tracking:'.005em', radius:'16px' },
    poster:   { display:'var(--t-sans)',  weight:800, tracking:'-.02em', radius:'2px' },
    ink:      { display:'var(--t-serif)', weight:600, tracking:'.03em',  radius:'3px' },
    hand:     { display:'var(--t-serif)', weight:500, tracking:'.02em',  radius:'12px' }
  };
  var STYLE_DEFAULT = { display:'var(--t-serif)', weight:600, tracking:'.01em', radius:'14px' };

  /* ---------- colour math ---------- */
  function h2r(hex) {
    var h = hex.replace('#', '');
    if (h.length === 3) h = h[0]+h[0]+h[1]+h[1]+h[2]+h[2];
    var n = parseInt(h, 16);
    return { r:(n>>16)&255, g:(n>>8)&255, b:n&255 };
  }
  function toHex(c) {
    function f(v) { return Math.round(Math.max(0, Math.min(255, v))).toString(16).padStart(2, '0'); }
    return '#' + f(c.r) + f(c.g) + f(c.b);
  }
  function mix(a, b, t) {
    var x = h2r(a), y = h2r(b);
    return toHex({ r:x.r+(y.r-x.r)*t, g:x.g+(y.g-x.g)*t, b:x.b+(y.b-x.b)*t });
  }
  function rgba(hex, a) {
    var c = h2r(hex);
    return 'rgba(' + c.r + ',' + c.g + ',' + c.b + ',' + a + ')';
  }
  function lum(hex) {
    var c = h2r(hex);
    function s(v) { v /= 255; return v <= 0.03928 ? v/12.92 : Math.pow((v+0.055)/1.055, 2.4); }
    return 0.2126*s(c.r) + 0.7152*s(c.g) + 0.0722*s(c.b);
  }
  function contrast(a, b) {
    var l1 = lum(a), l2 = lum(b);
    return (Math.max(l1,l2)+0.05) / (Math.min(l1,l2)+0.05);
  }
  function ensureText(color, bg, fg, min) {
    var c = color, i = 0;
    while (contrast(c, bg) < min && i < 14) { c = mix(c, fg, 0.14); i++; }
    return c;
  }

  /* ---------- apply a light ---------- */
  function apply(c, meta) {
    var bg = c.bg, fg = c.fg, a1 = c.a1, a2 = c.a2, a3 = c.a3;
    var light = lum(bg) > 0.4;
    var mode = light ? 'light' : 'dark';
    var onA1 = '#fffaf2';
    if (contrast(fg, a1) > contrast(onA1, a1)) onA1 = fg;
    if (contrast('#17130e', a1) > contrast(onA1, a1)) onA1 = '#17130e';
    var a1Ink = ensureText(light ? mix(a1, fg, 0.28) : mix(a1, '#ffffff', 0.22), bg, fg, 4.7);
    var dimMix = light ? 0.30 : 0.34;
    var cardMix = light ? 0.62 : 0.065;
    var strongMix = light ? 0.84 : 0.10;
    var inputMix = light ? 0.82 : 0.085;
    var warm = a2 || a1;
    var vars = {
      '--t-bg': bg,
      '--t-fg': fg,
      '--t-a1': a1,
      '--t-a2': a2,
      '--t-a3': a3,
      '--t-a1-ink': a1Ink,
      '--t-on-a1': onA1,
      '--t-fg-dim': mix(fg, bg, dimMix),
      '--t-fg-faint': mix(fg, bg, light ? 0.50 : 0.50),
      '--t-line': rgba(fg, light ? 0.15 : 0.17),
      '--t-line-strong': rgba(fg, light ? 0.32 : 0.30),
      '--t-card': mix(bg, light ? '#fffaf2' : fg, cardMix),
      '--t-card-strong': mix(bg, light ? '#fffdf7' : fg, strongMix),
      '--t-input': mix(bg, light ? '#fffefa' : fg, inputMix),
      '--t-a1-soft': rgba(a1, light ? 0.10 : 0.16),
      '--t-a2-soft': rgba(warm, light ? 0.09 : 0.14),
      '--t-glow': rgba(a1, light ? 0.12 : 0.18),
      '--t-glow-2': rgba(warm, light ? 0.10 : 0.12),
      '--t-shadow': light
        ? '0 30px 70px -46px ' + rgba(mix(bg, '#000000', 0.6), 0.5)
        : '0 34px 80px -44px rgba(0,0,0,.72)',
      '--t-soft-shadow': light
        ? '0 14px 34px -24px ' + rgba(mix(bg, '#000000', 0.6), 0.42)
        : '0 16px 36px -24px rgba(0,0,0,.6)',
      '--t-ok': light ? '#2f6b55' : '#83c2a7',
      '--t-ok-soft': light ? 'rgba(47,107,85,.10)' : 'rgba(131,194,167,.14)',
      '--t-danger': light ? '#a83a2a' : '#ef8a76',
      '--t-danger-soft': light ? 'rgba(168,58,42,.09)' : 'rgba(239,138,118,.13)',
      '--t-warn': light ? '#8c5e1d' : '#dbaa6b',
      '--t-warn-soft': light ? 'rgba(140,94,29,.10)' : 'rgba(219,170,107,.13)',
      '--t-map-bg': light ? '#e9e3d6' : '#1c2524',
      '--t-selection': rgba(a1, 0.22)
    };
    Object.keys(vars).forEach(function (k) { root.style.setProperty(k, vars[k]); });
    root.dataset.tripMode = mode;
    root.dataset.tripTheme = meta.theme;
    root.dataset.tripSource = meta.source;
    root.dataset.tripPalette = meta.palette || '';
    root.style.colorScheme = mode;
  }

  function applyStyle(styleId) {
    var s = STYLE_MAP[styleId] || STYLE_DEFAULT;
    root.style.setProperty('--t-display', s.display);
    root.style.setProperty('--t-display-weight', s.weight);
    root.style.setProperty('--t-display-tracking', s.tracking);
    root.style.setProperty('--t-radius', s.radius);
    root.dataset.tripStyle = styleId || 'journal';
  }

  function read(key) {
    try { return localStorage.getItem(key); } catch (e) { return null; }
  }
  function write(key, val) {
    try { localStorage.setItem(key, val); } catch (e) {}
  }

  function resolve(pref) {
    var siteId = read('nova-palette');
    var siteStyle = read('nova-style');
    if (pref === 'auto') {
      if (siteId && SITE[siteId]) {
        var s = SITE[siteId];
        return {
          colors:{ bg:s[0], fg:s[1], a1:s[2], a2:s[3], a3:s[4] },
          meta:{ theme:'site', source:'site', palette:siteId, name:s[5], label:'随站 · ' + s[5] },
          style: siteStyle || 'journal'
        };
      }
      return { colors:THEMES.paper, meta:{ theme:'paper', source:'preset', name:'纸', label:'纸' }, style: siteStyle || 'journal' };
    }
    var t = THEMES[pref] || THEMES.paper;
    return { colors:t, meta:{ theme:pref, source:'preset', name:t.name, label:t.name }, style: siteStyle || 'journal' };
  }

  function setPreference(pref, save) {
    if (['auto','paper','night','mist'].indexOf(pref) < 0) pref = 'auto';
    var r = resolve(pref);
    apply(r.colors, r.meta);
    applyStyle(r.style);
    state.pref = pref;
    state.resolved = r;
    if (save) write('trip-light', pref);
    syncUI();
    try { window.dispatchEvent(new CustomEvent('triplookchange', { detail: state })); } catch (e) {}
  }

  var state = { pref: 'auto', resolved: null, styles: ['auto','paper','night','mist'] };
  var params = new URLSearchParams(location.search);
  var queryLight = params.get('light');
  var stored = read('trip-light');
  state.pref = ['auto','paper','night','mist'].indexOf(queryLight) >= 0 ? queryLight : (['auto','paper','night','mist'].indexOf(stored) >= 0 ? stored : 'auto');
  var boot = resolve(state.pref);
  apply(boot.colors, boot.meta);
  applyStyle(boot.style);
  state.resolved = boot;

  /* ---------- panel UI (DOM ready) ---------- */
  function syncUI() {
    var label = document.getElementById('light-now');
    var btn = document.getElementById('light-toggle');
    if (label) label.textContent = state.resolved.meta.label;
    if (btn) btn.setAttribute('title', '当前：' + state.resolved.meta.label + ' · 点击换光');
    var note = document.getElementById('light-note');
    if (note) {
      note.textContent = state.pref === 'auto'
        ? (state.resolved.meta.source === 'site'
            ? '随站：沿用你为网站选的颜色（' + state.resolved.meta.name + '）；没有站内配色时回到纸色。'
            : '随站：还没有站内配色记录，先用纸色与铜色。')
        : '已为环游单独选「' + state.resolved.meta.name + '」；不会改动网站其它页面的配色。';
    }
    document.querySelectorAll('#light-pop [data-light]').forEach(function (b) {
      b.setAttribute('aria-pressed', String(b.dataset.light === state.pref));
    });
  }

  function initUI() {
    var btn = document.getElementById('light-toggle');
    var pop = document.getElementById('light-pop');
    if (!btn || !pop) { return; }
    function close() { pop.hidden = true; btn.setAttribute('aria-expanded', 'false'); }
    function open() { pop.hidden = false; btn.setAttribute('aria-expanded', 'true'); syncUI(); }
    btn.addEventListener('click', function (e) {
      e.stopPropagation();
      if (pop.hidden) open(); else close();
    });
    pop.addEventListener('click', function (e) {
      var b = e.target.closest('[data-light]');
      if (!b) return;
      setPreference(b.dataset.light, true);
      close();
    });
    document.addEventListener('click', function (e) {
      if (pop.hidden) return;
      if (!e.target.closest('#light-pop') && !e.target.closest('#light-toggle')) close();
    });
    document.addEventListener('keydown', function (e) { if (e.key === 'Escape' && !pop.hidden) { close(); btn.focus(); } });
    syncUI();
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', initUI);
  else initUI();

  window.TripLook = {
    state: state,
    set: function (pref) { setPreference(pref, true); },
    resolve: resolve,
    palettes: SITE
  };
})();
