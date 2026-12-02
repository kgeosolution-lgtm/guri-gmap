// 태풍 자료 풀기. 브라우저(화면)와 Node(미리 만들기 도구)가 같이 쓴다. (2026-12-02 실제 응답으로 확인한 모양)
//
// 1) 한 해 태풍 목록 'typhoon/list' (지상기상연보, JSON)
//    response.body.items.item[0].ann.info[] = {typ_seq, typ_name, typ_en, tm_st, tm_ed, typ_ps, typ_ws, eff}
//    eff 는 설명이 없어 2022년 값으로 짐작했다: 1 = 상륙(힌남노), 2 = 영향(에어리·송다·트라세·난마돌), 4 = 영향 없음.
//    연보가 아직 안 나온 해(올해)는 목록이 비어 온다 → 태풍 번호를 1번부터 차례로 물어 경로만 모은다(이름 없음).
// 2) 태풍 한 개의 경로 'typhoon/track' (쉼표 구분 글자 표, 없는 번호는 빈 응답, 결측 -999)
//    열: FT,YY,TYP,SEQ,TMD,TYP_TM,FT_TM,LAT,LON,DIR,SP,PS,WS,RAD15,RAD25,RAD,ED15,ER15,LOC,ED25,ER25
(function (root) {
  const iso = s => { const m = String(s || '').match(/^(\d{4})(\d{2})(\d{2})(\d{2})(\d{2})?/); return m ? `${m[1]}-${m[2]}-${m[3]}T${m[4]}:${m[5] || '00'}:00Z` : null; };
  const num = s => { const n = parseFloat(s); return Number.isFinite(n) && n > -900 ? n : null; };
  const pos = s => { const n = num(s); return n > 0 ? n : null; };

  function toPoints(text) {
    const seen = new Set(), out = [];
    for (const line of String(text).split(/\r?\n/)) {
      if (!line || line.startsWith('#')) continue;
      const v = line.split(',');
      if (v.length < 16) continue;
      const fc = v[0].trim() === '1', t = iso(fc ? v[6] : v[5]), lat = num(v[7]), lon = num(v[8]);
      if (!t || lat == null || lon == null) continue;
      const k = (fc ? 'f' : 'a') + t; if (seen.has(k)) continue; seen.add(k);
      out.push({ t, lat, lon, dir: v[9].trim(), sp: num(v[10]), ps: num(v[11]), ws: num(v[12]), r15: pos(v[13]), r25: pos(v[14]), rad: pos(v[15]), fc });
    }
    out.sort((a, b) => (a.fc - b.fc) || a.t.localeCompare(b.t));
    const lastA = out.filter(p => !p.fc).pop();   // 예측 점은 마지막 분석 시각 뒤의 것만
    return out.filter(p => !p.fc || !lastA || p.t > lastA.t);
  }

  function toList(text, yy) {
    let j; try { j = JSON.parse(text); } catch (e) { return []; }
    const find = o => Array.isArray(o) && o[0] && o[0].typ_seq != null ? o : (o && typeof o === 'object' ? Object.values(o).map(find).find(Boolean) : null);
    return (find(j) || []).map(r => ({
      yy: +yy, typ: +r.typ_seq, name: r.typ_name || '', nameEn: r.typ_en || '',
      landfall: String(r.eff) === '1', eff: ['1', '2'].includes(String(r.eff)),
      listPs: num(r.typ_ps), listWs: num(r.typ_ws),
    })).filter(t => t.typ > 0).sort((a, b) => a.typ - b.typ);
  }

  function finish(t, points, failed) {
    const a = points.filter(p => !p.fc), last = a[a.length - 1];
    const now = !!last && Date.now() - new Date(last.t).getTime() < 18 * 3600e3;   // 마지막 분석이 18시간 안이면 진행 중
    return { ...t, start: a[0] ? a[0].t : null, end: last ? last.t : null, now, failed, points: now ? points : a };
  }

  // 한 해 태풍 묶음. get(name, params) 는 글자 응답을 돌려주는 함수(실패하면 던진다). onStep(받은 수, 전체) 는 진행 알림.
  async function composeSeason(yy, get, onStep) {
    const YY = String(yy);
    const list = toList(await get('typhoon/list', { year: YY }), YY);
    if (!list.length) {
      // 연보가 없는 해: 번호를 차례로 묻는다. 빈 응답이 두 번 이어지면 끝.
      const out = []; let empty = 0;
      for (let typ = 1; typ <= 60 && empty < 2; typ++) {
        let pts = [];
        try { pts = toPoints(await get('typhoon/track', { YY, typ: String(typ) })); } catch (e) { if (e.status === 401 || e.status === 403) throw e; break; }
        if (!pts.length) { empty++; continue; }
        empty = 0;
        out.push(finish({ yy: +YY, typ, name: '', nameEn: '', landfall: false, eff: null, listPs: null, listWs: null }, pts, false));
        if (onStep) onStep(out.length, null);
      }
      return out;
    }
    const out = new Array(list.length); let next = 0, done = 0;
    const worker = async () => {
      while (next < list.length) {
        const i = next++, t = list[i]; let pts = [], failed = false;
        try { pts = toPoints(await get('typhoon/track', { YY, typ: String(t.typ) })); } catch (e) { if (e.status === 401 || e.status === 403) throw e; failed = true; }
        out[i] = finish(t, pts, failed);
        if (onStep) onStep(++done, list.length);
      }
    };
    await Promise.all([worker(), worker(), worker()]);   // 기상청이 느려 3개씩 나눠 묻는다
    return out;
  }

  root.KmaTyphoon = { toPoints, toList, composeSeason };
})(typeof globalThis !== 'undefined' ? globalThis : this);
