// 태풍 탭. 서버(/api/typhoon/season?YY=연도)가 주는 한 해 태풍 묶음을 지도·목록·그래프로 보여 준다.
// 한 태풍의 모양: {yy, typ, name, nameEn, start, end, eff, now, points:[{t, lat, lon, ps, ws, r15, r25, dir, sp, fc}]}
//   t: 시각(UTC, ISO), ps: 중심기압(hPa), ws: 최대풍속(m/s), r15/r25: 강풍·폭풍 반경(km), fc: 예측이면 true
(() => {
  const $ = s => document.querySelector(s);
  const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  const FIRST_YEAR = 2001;
  const seasons = new Map();   // 연도 → 태풍 배열(다 받은 해)
  const partial = new Map();   // 연도 → 일부만 받은 태풍 배열
  const shown = new Map();     // 'yy-typ' → 지도에 올린 태풍
  let selected = null, view, layer, simLayer, G = {};

  const wsColor = ws => ws == null ? '#8aa0b8' : ws < 17 ? '#8aa0b8' : ws < 25 ? '#4aa3df' : ws < 33 ? '#f2c230' : ws < 44 ? '#f08a24' : ws < 54 ? '#e0452f' : '#9b1fb5';
  const grade = ws => ws == null ? null : ws < 17 ? 0 : ws < 25 ? 1 : ws < 33 ? 2 : ws < 44 ? 3 : ws < 54 ? 4 : 5;
  const gradeName = ws => { const g = grade(ws); return g == null ? '-' : g === 0 ? '열대저압부' : '강도 ' + g; };
  const kst = t => { const d = new Date(new Date(t).getTime() + 9 * 3600e3); return `${d.getUTCMonth() + 1}/${d.getUTCDate()} ${String(d.getUTCHours()).padStart(2, '0')}시`; };
  const ymd = t => t ? new Date(new Date(t).getTime() + 9 * 3600e3).toISOString().slice(0, 10) : '';
  const key = t => `${t.yy}-${t.typ}`;
  const past = t => t.points.filter(p => !p.fc);

  // 중계에 묻기: 글자 응답을 돌려준다. (로컬 서버와 운영 서버가 같은 주소 모양을 쓴다)
  async function relay(name, params) {
    const r = await fetch('relay.ashx?' + new URLSearchParams({ name, ...params }));
    if (!r.ok) { const j = await r.json().catch(() => ({})); throw Object.assign(new Error(j.error || ('오류 ' + r.status)), { status: r.status }); }
    lastFetched = r.headers.get('X-Fetched-At') || lastFetched;
    return r.text();
  }
  let lastFetched = null;
  function notice(msg) { const n = $('#notice'); n.hidden = !msg; n.textContent = msg || ''; }
  function stamp(at, how) { $('#stamp').textContent = at ? '자료 기준 ' + new Date(at).toLocaleString('ko-KR') + (how ? ' · ' + how : '') : ''; }

  // 한 해 자료: 미리 만들어 둔 파일(data/typhoon/season_연도.json)이 있으면 그것을, 없으면 중계로 하나씩 받아 묶는다.
  // staticOnly 면 파일이 없을 때 기다리지 않고 null.
  async function loadSeason(yy, staticOnly = false, onStep) {
    if (seasons.has(yy)) return seasons.get(yy);
    const f = await fetch(`data/typhoon/season_${yy}.json`).catch(() => null);
    if (f && f.ok) {
      const j = await f.json();
      seasons.set(yy, j.data);
      if (!staticOnly) stamp(j.builtAt, '미리 받아 둔 자료');
      return j.data;
    }
    if (staticOnly) return null;
    const data = await KmaTyphoon.composeSeason(yy, relay, onStep);
    // 일부 경로를 못 받았으면 기억해 두지 않고, 다음에 다시 묻는다
    if (data.some(t => t.failed)) partial.set(yy, data); else seasons.set(yy, data);
    stamp(lastFetched, '기상청에서 바로 받음');
    return data;
  }

  // ── 목록 ──
  function stats(t) {
    const p = past(t), ps = p.map(x => x.ps).filter(v => v > 0), ws = p.map(x => x.ws).filter(v => v > 0);
    return { minPs: ps.length ? Math.min(...ps) : t.listPs ?? null, maxWs: ws.length ? Math.max(...ws) : t.listWs ?? null };
  }
  const title = t => `${t.typ}호 ${esc(t.name || '(이름 자료 없음)')}`;
  const yearData = yy => seasons.get(yy) || partial.get(yy) || [];
  function drawList(yy) {
    const all = yearData(yy), eff = $('#effOnly').checked;
    const v = all.filter(t => !eff || t.eff), miss = all.filter(t => !t.points.length).length;
    $('#listInfo').textContent = `${yy}년 태풍 ${all.length}개` + (all.some(t => t.eff == null) ? ' · 연보가 아직 없어 이름·영향 여부는 비어 있습니다' : ` · 우리나라 영향 ${all.filter(t => t.eff).length}개(상륙 ${all.filter(t => t.landfall).length})`) + (miss ? ` · 경로 ${miss}개는 기상청에서 받지 못함` : '');
    $('#list').innerHTML = v.map(t => {
      const s = stats(t), ok = t.points.length > 0;
      return `<li ${ok ? `data-k="${key(t)}"` : 'style="cursor:default;opacity:.6"'} class="${shown.has(key(t)) ? 'on' : ''}"><b>${title(t)}</b>` +
        `<span>${t.now ? '<span class="badge now">진행 중</span>' : ''}${t.landfall ? '<span class="badge eff">상륙</span>' : t.eff ? '<span class="badge eff">영향</span>' : ''}</span>` +
        `<small>${ok ? `${ymd(t.start)} ~ ${ymd(t.end)}` : '경로를 아직 못 받음'} · 최저 ${s.minPs ?? '-'}hPa · 최대 ${s.maxWs ?? '-'}m/s</small></li>`;
    }).join('') || '<li style="cursor:default">해당하는 태풍이 없습니다.</li>';
  }

  // ── 지도 ──
  function addTrack(t, target, opt = {}) {
    const gs = [];
    const line = (pts, dash) => pts.length > 1 && gs.push(new G.Graphic({
      geometry: { type: 'polyline', paths: [pts.map(p => [p.lon, p.lat])], spatialReference: { wkid: 4326 } },
      symbol: { type: 'simple-line', color: opt.color || '#1d2b3a', width: opt.width || 2, style: dash ? 'short-dash' : 'solid' },
    }));
    const a = past(t), f = t.points.filter(p => p.fc);
    line(a, opt.dash);
    if (f.length && a.length) line([a[a.length - 1], ...f], true);
    if (!opt.plain) for (const p of t.points) gs.push(new G.Graphic({
      geometry: { type: 'point', longitude: p.lon, latitude: p.lat },
      symbol: { type: 'simple-marker', size: p.fc ? 7 : 9, color: p.fc ? [255, 255, 255, .9] : wsColor(p.ws), outline: { color: p.fc ? wsColor(p.ws) : '#fff', width: p.fc ? 2 : 1 } },
      attributes: { title: `${t.yy}년 ${t.typ}호 ${t.name}`, 시각: kst(p.t) + (p.fc ? ' (예측)' : ''), 중심기압: p.ps ? p.ps + ' hPa' : '-', 최대풍속: p.ws ? p.ws + ' m/s (' + gradeName(p.ws) + ')' : '-', 강풍반경: p.r15 ? p.r15 + ' km' : '-', 이동: (p.dir || '-') + ' ' + (p.sp ? p.sp + ' km/h' : '') },
      popupTemplate: { title: '{title}', content: [{ type: 'fields', fieldInfos: ['시각', '중심기압', '최대풍속', '강풍반경', '이동'].map(n => ({ fieldName: n })) }] },
    }));
    // 마지막 지나온 지점의 강풍 반경
    const last = a[a.length - 1];
    const ring = (p, km, color, style, width = 1.5) => km > 0 && gs.push(new G.Graphic({
      geometry: new G.Circle({ center: [p.lon, p.lat], radius: km, radiusUnit: 'kilometers', geodesic: true }),
      symbol: { type: 'simple-fill', color: [0, 0, 0, 0], outline: { color, width, style } },
    }));
    if (!opt.plain && last) { ring(last, last.r15, '#e0a800', 'solid', 2); ring(last, last.r25, '#d62f1f', 'solid', 2); }
    // 예측 지점마다 '중심이 올 범위'(70% 확률 반경)를 점선 원으로
    if (!opt.plain) for (const p of f) ring(p, p.rad, [70, 80, 95, .75], 'short-dash', 1);
    target.addMany(gs);
    return gs;
  }
  function toggle(t) {
    const k = key(t);
    if (shown.has(k)) { layer.removeMany(shown.get(k).gs); shown.delete(k); if (selected === t) selected = [...shown.values()].pop()?.t || null; }
    else { shown.set(k, { t, gs: addTrack(t, layer) }); selected = t; zoomTo(t); }
    simLayer.removeAll();
    drawList(+$('#year').value); drawDetail();
  }
  function zoomTo(t) {
    const xs = t.points.map(p => p.lon), ys = t.points.map(p => p.lat);
    if (xs.length) view.goTo(new G.Extent({ xmin: Math.min(...xs), xmax: Math.max(...xs), ymin: Math.min(...ys), ymax: Math.max(...ys), spatialReference: { wkid: 4326 } }).expand(1.4)).catch(() => {});
  }

  // ── 옆 칸: 요약·그래프 ──
  function chart(t) {
    const p = past(t).filter(x => x.ps > 0);
    if (p.length < 2) return '';
    const W = 300, H = 150, L = 34, R = 30, T = 10, B = 20;
    const t0 = +new Date(p[0].t), t1 = +new Date(p[p.length - 1].t);
    const ps = p.map(x => x.ps), ws = p.map(x => x.ws || 0);
    const pMin = Math.floor(Math.min(...ps) / 10) * 10, pMax = Math.ceil(Math.max(...ps) / 10) * 10 || pMin + 10, wMax = Math.max(10, Math.ceil(Math.max(...ws) / 10) * 10);
    const x = v => L + (W - L - R) * ((+new Date(v) - t0) / (t1 - t0 || 1));
    const yp = v => T + (H - T - B) * ((v - pMin) / (pMax - pMin || 1));   // 기압은 낮을수록 위
    const yw = v => H - B - (H - T - B) * (v / wMax);
    const path = f => p.map((q, i) => (i ? 'L' : 'M') + x(q.t).toFixed(1) + ' ' + f(q).toFixed(1)).join('');
    return `<svg class="chart" viewBox="0 0 ${W} ${H}" role="img" aria-label="중심기압과 최대풍속 변화">
      <line x1="${L}" y1="${H - B}" x2="${W - R}" y2="${H - B}" stroke="#c9d0da"/>
      <path d="${path(q => yp(q.ps))}" fill="none" stroke="#0b6bcb" stroke-width="2"/>
      <path d="${path(q => yw(q.ws || 0))}" fill="none" stroke="#e0452f" stroke-width="2"/>
      <text x="2" y="${T + 8}" style="fill:#0b6bcb">${pMin}hPa</text><text x="2" y="${H - B}" style="fill:#0b6bcb">${pMax}</text>
      <text x="${W - R + 3}" y="${T + 8}" style="fill:#e0452f">${wMax}m/s</text><text x="${W - R + 3}" y="${H - B}" style="fill:#e0452f">0</text>
      <text x="${L}" y="${H - 5}">${kst(p[0].t)}</text><text x="${W - R}" y="${H - 5}" text-anchor="end">${kst(p[p.length - 1].t)}</text>
    </svg><p class="muted">파랑 중심기압(낮을수록 강함) · 빨강 최대풍속</p>`;
  }
  function summary(t) {
    const a = past(t), last = a[a.length - 1], s = stats(t); if (!last) return '';
    if (t.now) return `지금 ${gradeName(last.ws)}, 중심기압 ${last.ps ?? '-'}hPa, ${last.dir || ''} 방향 시속 ${last.sp ?? '-'}km 로 이동 중 (${kst(last.t)} 기준).`;
    const days = Math.max(1, Math.round((new Date(last.t) - new Date(a[0].t)) / 864e5));
    return `${days}일 동안 활동했고 가장 셀 때 ${gradeName(s.maxWs)}(최대풍속 ${s.maxWs ?? '-'}m/s, 중심기압 ${s.minPs ?? '-'}hPa)까지 발달했습니다.${t.eff ? ' 우리나라에 영향을 준 태풍입니다.' : ''}`;
  }
  function drawDetail() {
    const t = selected;
    if (!t) { $('#detail').innerHTML = '<p class="muted">왼쪽 목록에서 태풍을 고르면 경로와 세기 변화가 나옵니다.</p>'; $('#similar').innerHTML = ''; return; }
    const s = stats(t), a = past(t), last = a[a.length - 1];
    $('#detail').innerHTML = `<h2>${t.yy}년 ${t.typ}호 ${esc(t.name)}</h2><p class="muted">${esc(t.nameEn || '')} ${t.landfall ? '· 우리나라 상륙' : t.eff ? '· 우리나라 영향' : ''} ${t.now ? '· 진행 중' : ''}</p>
      <dl class="kv"><dt>기간</dt><dd>${ymd(t.start)} ~ ${ymd(t.end)}</dd><dt>최저 중심기압</dt><dd>${s.minPs ?? '-'} hPa</dd><dt>최대풍속</dt><dd>${s.maxWs ?? '-'} m/s</dd>
      <dt>${t.now ? '지금 위치' : '마지막 위치'}</dt><dd>${last ? `${last.lat.toFixed(1)}°N ${last.lon.toFixed(1)}°E (${kst(last.t)})` : '-'}</dd></dl>
      <p class="sum">${esc(summary(t))}</p>${chart(t)}<button class="act" id="btnSim">닮은 과거 태풍 찾기</button> <span class="muted">최근 10년 경로와 비교</span>`;
    $('#similar').innerHTML = '';
    $('#btnSim').onclick = findSimilar;
  }

  // ── 닮은 태풍: 경로를 같은 개수의 점으로 다시 나눠, 점끼리 떨어진 거리의 평균(km)이 작은 순 ──
  const rad = d => d * Math.PI / 180;
  const dist = (a, b) => { const h = Math.sin(rad(b.lat - a.lat) / 2) ** 2 + Math.cos(rad(a.lat)) * Math.cos(rad(b.lat)) * Math.sin(rad(b.lon - a.lon) / 2) ** 2; return 12742 * Math.asin(Math.sqrt(h)); };
  function resample(pts, n = 16) {
    if (pts.length < 2) return null;
    const cum = [0]; for (let i = 1; i < pts.length; i++) cum.push(cum[i - 1] + dist(pts[i - 1], pts[i]));
    const total = cum[cum.length - 1]; if (total < 300) return null;
    const out = []; let j = 0;
    for (let i = 0; i < n; i++) { const d = total * i / (n - 1); while (j < cum.length - 2 && cum[j + 1] < d) j++; const f = (d - cum[j]) / ((cum[j + 1] - cum[j]) || 1); out.push({ lat: pts[j].lat + (pts[j + 1].lat - pts[j].lat) * f, lon: pts[j].lon + (pts[j + 1].lon - pts[j].lon) * f }); }
    return out;
  }
  async function findSimilar() {
    const t = selected, btn = $('#btnSim'); if (!t) return;
    btn.disabled = true; btn.textContent = '과거 경로를 불러오는 중…';
    try {
      const me = resample(past(t)); if (!me) throw new Error('경로가 너무 짧아 비교할 수 없습니다.');
      const end = new Date().getFullYear(), cands = [], used = [], notYet = [];
      for (let y = end; y > end - 10 && y >= FIRST_YEAR; y--) {
        btn.textContent = `${y}년 불러오는 중…`;
        const ss = seasons.get(y) || partial.get(y) || await loadSeason(y, true).catch(() => null);
        if (!ss) { notYet.push(y); continue; }
        used.push(y);
        for (const o of ss) {
          if (key(o) === key(t)) continue;
          const r = resample(past(o)); if (!r) continue;
          cands.push({ o, d: me.reduce((s, p, i) => s + dist(p, r[i]), 0) / me.length });
        }
      }
      cands.sort((a, b) => a.d - b.d);
      const top = cands.slice(0, 5);
      $('#similar').innerHTML = `<h3>경로가 닮은 태풍 (${cands.length}개 중)</h3><ol>${top.map((c, i) => `<li data-i="${i}">${c.o.yy}년 ${c.o.typ}호 ${esc(c.o.name)} <span class="muted">평균 ${Math.round(c.d)}km 차이 · 최저 ${stats(c.o).minPs ?? '-'}hPa${c.o.eff ? ' · 영향' : ''}</span></li>`).join('')}</ol><p class="muted">누르면 회색 점선으로 겹쳐 보입니다. 경로 모양만 비교한 것이며 세기·시기는 반영하지 않았습니다.<br>비교한 해: ${used.length ? Math.min(...used) + '~' + Math.max(...used) : '없음'}${notYet.length ? ' · 자료를 아직 준비하지 못한 해: ' + notYet.sort().join(', ') : ''}</p>`;
      $('#similar ol').onclick = ev => { const li = ev.target.closest('li'); if (!li) return; simLayer.removeAll(); document.querySelectorAll('#similar li').forEach(x => x.classList.toggle('on', x === li)); addTrack(top[+li.dataset.i].o, simLayer, { color: '#6b7685', dash: true, plain: true, width: 2.5 }); };
    } catch (e) { $('#similar').innerHTML = `<p class="muted">${esc(e.message)}</p>`; }
    btn.disabled = false; btn.textContent = '닮은 과거 태풍 찾기';
  }

  // ── 시작 ──
  async function showYear(yy) {
    const wait = msg => { $('#list').innerHTML = '<li style="cursor:default">' + msg + '</li>'; };
    wait('불러오는 중…'); $('#listInfo').textContent = '';
    try {
      await loadSeason(yy, false, (n, total) => wait(`기상청에서 받는 중… ${n}${total ? ' / ' + total : '개'} (기상청 응답이 느려 몇 분 걸릴 수 있습니다)`));
      if (+$('#year').value !== yy) return;   // 그사이 다른 해를 골랐으면 그리지 않는다
      notice(''); drawList(yy);
    }
    catch (e) { $('#list').innerHTML = ''; $('#listInfo').textContent = ''; notice('자료를 불러오지 못했습니다: ' + e.message); }
  }
  require(['esri/Map', 'esri/views/MapView', 'esri/Graphic', 'esri/layers/GraphicsLayer', 'esri/geometry/Circle', 'esri/geometry/Extent'], (Map, MapView, Graphic, GraphicsLayer, Circle, Extent) => {
    G = { Graphic, Circle, Extent };
    simLayer = new GraphicsLayer(); layer = new GraphicsLayer();
    view = new MapView({ container: 'map', map: new Map({ basemap: 'oceans', layers: [simLayer, layer] }), center: [132, 26], zoom: 4, popup: { dockEnabled: false } });
    const now = new Date().getFullYear(), sel = $('#year');
    for (let y = now; y >= FIRST_YEAR; y--) sel.add(new Option(y + '년', y));
    sel.onchange = () => showYear(+sel.value);
    $('#effOnly').onchange = () => drawList(+sel.value);
    $('#list').onclick = ev => { const li = ev.target.closest('li[data-k]'); if (!li) return; const t = yearData(+sel.value).find(x => key(x) === li.dataset.k); if (t) toggle(t); };
    // 처음에는 자료가 준비된(미리 만든 파일이 있는) 가장 최근 해를 연다. 없으면 올해.
    (async () => {
      let y0 = now;
      for (let y = now; y > now - 8; y--) {
        const ok = await fetch(`data/typhoon/season_${y}.json`, { method: 'HEAD' }).then(r => r.ok).catch(() => false);
        if (ok) { y0 = y; break; }
      }
      sel.value = y0; showYear(y0);
    })();
  });
})();
