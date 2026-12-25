/* Shared by the workbench and one-sentence result. No map requests before a click. */
(()=>{
  const cache = new Map();
  let active = null;

  function stops(trip, day, all) {
    const items = day.activities.filter(a => a.kind !== 'free_time').map(a => {
      const record = trip.evidence?.activities?.find(p => p.day === day.day && p.name === a.place);
      const id = record?.place_id || a.place_id || '';
      return {place:a.place, time:a.time, role:'sights', place_id:/^(amap|osm):/.test(id) ? id : ''};
    });
    if (all) {
      (day.meals || []).filter(m => m.poi?.id && m.place === m.poi.name).forEach(m => {
        items.push({place:m.place, role:'food', time:m.time, place_id:m.poi.id});
      });
      items.sort((a,b) => a.time.localeCompare(b.time));
      if (day.lodging?.poi?.id && day.lodging.name === day.lodging.poi.name) {
        items.push({place:day.lodging.name, time:'过夜', role:'hotel', place_id:day.lodging.poi.id});
      }
    }
    return items;
  }

  function cleanup() {
    if (active) active.remove();
    active = null;
  }

  // Move overlapping labels only. Popups, road geometry and navigation keep the real coordinates.
  function separatePins(map, markers) {
    const occupied = [];
    const size = map.getSize();
    markers.forEach(marker => {
      const el = marker.getElement();
      const point = map.latLngToContainerPoint(marker.getLatLng());
      const crowded = (x,y) => occupied.some(p => Math.hypot(x-p.x,y-p.y) < 33);
      let dx = 0, dy = 0;
      if (crowded(point.x,point.y)) {
        search: for (const radius of [36, 52, 72, 92]) {
          for (let n = 0; n < 16; n++) {
            const angle = n * Math.PI / 8;
            const x = point.x + Math.round(radius * Math.cos(angle));
            const y = point.y + Math.round(radius * Math.sin(angle));
            if (x < 17 || x > size.x-17 || y < 17 || y > size.y-17 || (x < 60 && y < 100) || crowded(x,y)) continue;
            dx = x - point.x;
            dy = y - point.y;
            break search;
          }
        }
      }
      occupied.push({x:point.x + dx, y:point.y + dy});
      el.querySelector('.route-pin').style.transform = `translate(${dx}px,${dy}px)`;
      const stem = el.querySelector('.route-stem');
      stem.hidden = !dx && !dy;
      stem.style.width = Math.hypot(dx,dy) + 'px';
      stem.style.transform = `rotate(${Math.atan2(dy,dx)}rad)`;
    });
  }

  function draw(card, route, items) {
    const canvas = card.querySelector('.route-canvas');
    const status = card.querySelector('.route-summary');
    const help = card.querySelector('.route-disclaimer');
    const legend = card.querySelector('.route-stops');
    const amap = route.system === 'GCJ-02';
    canvas.classList.toggle('route-amap',amap);
    const map = active = L.map(canvas, {scrollWheelZoom:false, zoomSnap:0, zoomControl:true});
    canvas.classList.remove('schematic');
    const coords = route.points.map(p => [p.lat,p.lon]);
    const bounds = L.latLngBounds(coords);
    const noTiles = () => {
      if (!card.isConnected || active !== map) return;
      canvas.classList.add('schematic');
      help.textContent = '底图暂时不可用，当前仅展示坐标与路线示意。请展开下方地点，核对导航。';
    };
    if (amap) {
      const f = route.frame;
      const center = map.project(f.center,f.zoom);
      const nw = map.unproject(center.subtract([f.width/2, f.height/2]), f.zoom);
      const se = map.unproject(center.add([f.width/2, f.height/2]), f.zoom);
      const imageBounds = L.latLngBounds(nw,se);
      map.fitBounds(imageBounds);
      map.setMinZoom(map.getZoom());
      map.setMaxZoom(f.zoom + 2);
      map.setMaxBounds(imageBounds.pad(.65));
      if (route.backdrop?.startsWith('data:image/png;base64,')) {
        L.imageOverlay(route.backdrop,imageBounds,{attribution:'高德地图'}).on('error',noTiles).addTo(map);
      } else noTiles();
    } else {
      let tiles = 0;
      L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
        maxZoom:18,
        attribution:'&copy; <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener noreferrer">OpenStreetMap</a> contributors'
      }).on('tileload', () => tiles++).on('load', () => { if (!tiles) noTiles(); }).addTo(map);
      if (route.kind === 'walking' && route.path?.length) bounds.extend(L.latLngBounds(route.path));
      map.fitBounds(bounds,{padding:[32,32], maxZoom:coords.length > 1 ? 17 : 15});
    }
    const segments = route.segments || [{kind:route.kind,path:route.path}];
    const look = getComputedStyle(document.documentElement);
    const walkColor = look.getPropertyValue('--t-a1').trim() || '#a3542c';
    const seqColor = look.getPropertyValue('--t-fg-dim').trim() || '#6a5d4f';
    segments.forEach(s => {
      if (s.path?.length < 2) return;
      const walking = s.kind === 'walking';
      L.polyline(s.path,{color:walking ? walkColor : seqColor,weight:walking ? 4.5 : 3,
        opacity:.9,dashArray:walking ? null : '7,7'}).addTo(map);
    });
    legend.replaceChildren();
    const markers = [];
    route.points.forEach((p,i) => {
      const stop = items[p.index ?? i];
      const coord = coords[i];
      const kind = {food:'餐饮',hotel:'住宿',sights:'游览'}[stop.role] || '地点';
      const label = `${stop.time} · ${kind}`;
      const icon = L.divIcon({className:'route-pin-wrap', html:`<i hidden class="route-stem"></i><span class="route-pin route-${stop.role}">${i+1}</span>`, iconSize:[30,30],iconAnchor:[15,15]});
      const marker = L.marker(coord,{icon,title:p.name}).addTo(map);
      marker.getElement().setAttribute('aria-label', `${i+1} ${label} ${p.name}`);
      markers.push(marker);
      const popup = document.createElement('div');
      const heading = document.createElement('strong');
      heading.textContent = `${i+1}. ${p.name}`;
      popup.append(heading,document.createElement('br'),label);
      if (amap) {
        const link = document.createElement('a');
        link.href = 'https://uri.amap.com/marker?' + new URLSearchParams({position:`${p.lon},${p.lat}`,name:p.name});
        link.textContent = '高德地图 ↗';
        link.target = '_blank';
        link.rel = 'noopener noreferrer';
        popup.append(document.createElement('br'),link);
      }
      marker.bindPopup(popup,{maxWidth:Math.min(245,Math.max(140,canvas.clientWidth-90)),
        autoPanPaddingTopLeft:[48,12],autoPanPaddingBottomRight:[15,24]});
      const li = document.createElement('li');
      const chip = document.createElement('button');
      chip.type = 'button';
      chip.className = `route-${stop.role}`;
      chip.textContent = `${i+1}　${stop.time}　${p.name}`;
      chip.onclick = () => {map.panTo(coord,{animate:false}); marker.openPopup();};
      li.append(chip);
      const segment = route.segments?.[i];
      if (segment) {
        const text = document.createElement('small');
        text.textContent = segment.kind === 'walking'
          ? `步行 ${segment.meters} 米 · 约 ${Math.ceil(segment.seconds/60)} 分钟` : '仅示意顺序 · 请另查接驳';
        li.append(text);
      }
      legend.append(li);
    });
    separatePins(map,markers);
    map.on('zoomend resize moveend', () => { if (active === map) separatePins(map,markers); });
    const distance = route.kind === 'walking' ? ` · 步行约 ${route.distance_km} 公里、${route.duration_min} 分钟` : '';
    const summary = route.points.length === 1 ? '单个地点，无需连线' :
      route.kind === 'walking' ? '沿实际步行道路绘制' : '实线为步行道路，虚线只表示顺序';
    status.textContent = `${route.points.length} 个地点${distance} · ${summary} · ${amap ? '高德地图' : route.source === 'OpenStreetMap' ? 'OpenStreetMap / OSRM' : '人工坐标 / OSRM'}`;
    if (route.skipped?.length) status.textContent += `。未能定位并已跳过 ${route.skipped.join('、')}`;
    requestAnimationFrame(() => { if (active === map) map.invalidateSize(); });
  }

  function mount(timeline, trip, day) {
    cleanup();
    if (!timeline || !day) return;
    const card = document.createElement('section');
    card.className = 'route-card';
    const dayNum = Number(day.day);
    const base = stops(trip,day,false);
    const full = stops(trip,day,true);
    const hasExtras = full.length > base.length;
    card.innerHTML = `<div class="route-heading"><div><span class="section-kicker">DAY ${dayNum} / ROUTE MAP</span><h4>当天路线地图</h4><p>按时间查看游览顺序和步行路线。</p></div><button class="route-open" aria-expanded="false" type="button">查看地图 ↗</button></div>
      <div class="route-body" hidden>
        <div class="route-mode" ${hasExtras && base.length ? '' : 'hidden'}><button type="button" aria-pressed="true">只看景点</button><button type="button" aria-pressed="false">含餐饮住宿</button></div>
        <div class="route-summary" role="status"></div>
        <div class="route-canvas" aria-label="第 ${dayNum} 天路线地图" hidden></div>
        <ol class="route-stops"></ol>
      </div><p class="route-disclaimer">仅绘制有坐标的地点。步行路线供参考，跨区出行请核对公共交通。</p>`;
    timeline.after(card);
    const open = card.querySelector('.route-open');
    const body = card.querySelector('.route-body');
    const summary = card.querySelector('.route-summary');
    const canvas = card.querySelector('.route-canvas');
    const help = card.querySelector('.route-disclaimer');
    const defaultHelp = help.textContent;
    const controls = [...card.querySelectorAll('.route-mode button')];
    let all = !base.length;
    if (!full.length) {
      open.disabled = true;
      open.textContent = '自由活动，无固定路线';
      return;
    }
    async function load() {
      cleanup();
      body.hidden = false;
      canvas.hidden = true;
      open.setAttribute('aria-expanded','true');
      open.disabled = true;
      open.textContent = '绘制中…';
      summary.textContent = '正在定位地点并核对步行路线…';
      help.textContent = defaultHelp;
      card.querySelector('.route-stops').replaceChildren();
      controls.forEach((b,i) => {b.disabled = true; b.setAttribute('aria-pressed', String(i === Number(all)));});
      const items = all ? full : base;
      const data = {destination:trip.destination,demo:trip.source==='demo',
        activities:items.map(({place,role,place_id}) => ({place,role,place_id}))};
      const key = JSON.stringify(data);
      try {
        if (!window.L) throw new Error('地图组件未加载，请刷新页面');
        let route = cache.get(key);
        if (!route || route.expires_at <= Date.now()/1000) {
          route = await apiPost('/api/map/day',data);
          if (cache.size >= 12) cache.delete(cache.keys().next().value);
          cache.set(key,route);
        }
        if (!card.isConnected) return;
        canvas.hidden = false;
        draw(card,route,items);
        open.textContent = '收起地图 ↑';
      } catch (e) {
        if (!card.isConnected) return;
        cleanup();
        canvas.hidden = true;
        summary.textContent = e.message || '地图加载失败';
        open.textContent = '重试地图 ↗';
      } finally {
        open.disabled=false;
        controls.forEach(b => b.disabled=false);
      }
    }
    controls.forEach((button,i) => button.onclick = () => {
      if (all === !!i && active) return;
      all = !!i;
      load();
    });
    open.onclick = () => {
      if (!active) return load();
      body.hidden = !body.hidden;
      open.setAttribute('aria-expanded',String(!body.hidden));
      open.textContent = body.hidden ? '显示地图 ↗' : '收起地图 ↑';
      if (!body.hidden) requestAnimationFrame(() => active?.invalidateSize());
    };
  }
  window.TripMap = {mount};
  if (typeof renderTrip === 'function') {
    const baseRender = renderTrip;
    renderTrip = function () {
      baseRender();
      if (current) mount(document.querySelector('#main-panel .timeline'),current,current.days[selected] || current.days[0]);
      else cleanup();
    };
    renderTrip();
  }
})();
