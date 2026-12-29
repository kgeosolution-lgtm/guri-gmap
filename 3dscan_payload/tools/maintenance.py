"""
kgeoScan 유지보수 (서버에서 워커 venv 파이썬으로 실행; 설정의 Portal 계정 사용)
  python -I maintenance.py --actions <actions.json>   배포 워크플로가 호출 (파일의 작업을 순서대로 실행)
  python -I maintenance.py cleanup-orphans             scan_points 가 참조하지 않는 REST 업로드 흔적(Scene Package) 삭제
  python -I maintenance.py delete-scan <objectid>      점 + Scene 서비스 + SLPK 아이템 + 서빙 GLB 삭제
  python -I maintenance.py list                         현재 스캔 목록
  python -I maintenance.py add-fields                   scan_points 에 scan_type, thumb_url, splat_url 필드 추가 (없을 때만)
  python -I maintenance.py backfill-thumbs              썸네일 없는 스캔에 zip 에서 썸네일 생성·등록
  python -I maintenance.py set-scan-type [home]         scan_type 이 비어 있는 스캔을 채움
  python -I maintenance.py queue-splat <job_id>         완료된 Stray 작업을 GPU 스플랫 대기열에 넣음 (큐 파일 splat_status=pending)
  python -I maintenance.py backfill-splats              서빙 폴더에 <job>.splat 이 있는데 splat_url 이 빈 스캔을 등록
  python -I maintenance.py backfill-links               기록 종류·작업 번호·장소·VR·평면도·굴착 주소 필드 채우기 (2026-11-16)
  python -I maintenance.py backfill-places              장소 이름(동 단위, 역지오코딩) 채우기 (2026-11-16)
  actions 전용: {"op": "move-to-folder", "extra": [아이템 id...], "folder": "kgeoscan"}  스캔 Portal 아이템을 한 폴더로 모음
               {"op": "redo-ortho", "job_id": "..."}  끝난 면 촬영 작업의 정사영상을 현재 orthophoto.py 로 다시 만듦
               {"op": "rebuild-glb", "jobs": "all" | [job...]}  Stray 스캔을 현재 워커로 다시 처리하도록 대기열에 넣음 (GLB 만 교체)

actions.json 예:  {"actions": [{"op": "cleanup-orphans"}, {"op": "delete-scan", "objectid": 41}], "once_id": "2026-10-26-1"}
  once_id 가 같은 파일은 다시 실행하지 않는다 (<data_root>\\maintenance_done.txt 에 기록).
"""
import json
import os
import sys
import time
import urllib.parse
import urllib.request

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
HERE = os.path.dirname(os.path.abspath(__file__))
CFG = json.load(open(os.environ.get("KGEOSCAN_CONFIG", r"D:\kgeoHub\config\kgeoscan.json"), "r", encoding="utf-8"))
PORTAL, USER = CFG["portal_url"], CFG["portal_user"]


def http_json(url, data=None, timeout=120):
    req = urllib.request.Request(url, data=urllib.parse.urlencode(data).encode("utf-8") if data is not None else None)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        out = json.loads(r.read().decode("utf-8"))
    if isinstance(out, dict) and "error" in out:
        raise RuntimeError(f"ArcGIS 오류: {out['error']}")
    return out


def token(referer):
    return http_json(PORTAL + "/sharing/rest/generateToken",
                     {"username": USER, "password": CFG["portal_password"], "referer": referer, "expiration": 60, "f": "json"})["token"]


def features(stoken):
    out = http_json(CFG["points_layer_url"] + "/query",
                    {"where": "1=1", "outFields": "*", "returnGeometry": "false", "f": "json", "token": stoken})
    return [f["attributes"] for f in out.get("features", [])]


def my_items(ptoken, q):
    out = http_json(PORTAL + "/sharing/rest/search", {"q": f"owner:{USER} AND ({q})", "num": 100, "f": "json", "token": ptoken})
    return out.get("results", [])


def delete_item(ptoken, iid):
    try:
        http_json(f"{PORTAL}/sharing/rest/content/users/{USER}/items/{iid}/delete", {"f": "json", "token": ptoken})
        print(f"  삭제: 아이템 {iid}")
        return True
    except Exception as e:
        print(f"  삭제 실패: 아이템 {iid} - {e}")
        return False


def move_to_folder(extra_ids=(), name=None):
    """스캔 관련 Portal 아이템을 사용자 폴더(기본 'kgeoscan')로 모은다: scan_points 가 가리키는 SLPK·Scene 아이템,
    'kgeoScan' 태그 아이템, extra_ids(점 레이어·웹맵 등). 다른 사람 소유이거나 이미 폴더에 있으면 건너뛴다. id·주소는 바뀌지 않는다"""
    name = name or CFG.get("portal_folder", "kgeoscan")
    ptoken, stoken = token(PORTAL), token(CFG["server_url"])
    info = http_json(f"{PORTAL}/sharing/rest/content/users/{USER}", {"f": "json", "num": 1, "token": ptoken})
    fid = next((f["id"] for f in info.get("folders", []) if f.get("title") == name), None)
    if not fid:
        fid = http_json(f"{PORTAL}/sharing/rest/content/users/{USER}/createFolder", {"title": name, "f": "json", "token": ptoken})["folder"]["id"]
        print(f"폴더 생성: '{name}' ({fid})")
    ids = set(i for i in extra_ids if i)
    for a in features(stoken):
        ids |= {a.get("slpk_item_id"), a.get("scene_item_id")}
    start = 1
    while start > 0:
        out = http_json(PORTAL + "/sharing/rest/search", {"q": f'owner:{USER} AND tags:"kgeoScan"', "num": 100, "start": start, "f": "json", "token": ptoken})
        ids |= {r["id"] for r in out.get("results", [])}
        start = out.get("nextStart", -1)
    ids.discard(None)
    ids.discard("")
    todo = []
    for iid in sorted(ids):
        try:
            it = http_json(f"{PORTAL}/sharing/rest/content/items/{iid}", {"f": "json", "token": ptoken})
        except Exception as e:
            print(f"  없음/조회 실패 {iid}: {e}")
            continue
        if it.get("owner") != USER:
            print(f"  건너뜀(소유자 {it.get('owner')}): {iid} {it.get('type')} '{it.get('title')}'")
        elif it.get("ownerFolder") == fid:
            print(f"  이미 폴더에 있음: {iid} {it.get('type')} '{it.get('title')}'")
        else:
            todo.append(iid)
            print(f"  이동 대상: {iid} {it.get('type')} '{it.get('title')}' (현재 폴더 {it.get('ownerFolder') or '루트'})")
    moved = 0
    for k in range(0, len(todo), 50):
        out = http_json(f"{PORTAL}/sharing/rest/content/users/{USER}/moveItems",
                        {"items": ",".join(todo[k:k + 50]), "folder": fid, "f": "json", "token": ptoken})
        for r in out.get("results", []):
            if r.get("success"):
                moved += 1
            else:
                print(f"  이동 실패: {r}")
    print(f"move-to-folder: '{name}' ({fid}) 로 {moved}/{len(todo)}개 이동, 대상 후보 {len(ids)}개")


def redo_ortho(job_id):
    """끝난 면 촬영 작업의 정사영상을 지금의 orthophoto.py 로 다시 만든다: zip 을 임시로 다시 풀어 out/mesh.ply 와 함께 돌리고
    서빙 폴더의 <job>_ortho.* 를 덮어쓴다 (ortho_url 은 그대로)"""
    import shutil
    import subprocess
    import tempfile
    import zipfile
    sys.path.insert(0, HERE)
    import pipeline as pl
    job_dir = os.path.join(CFG["data_root"], job_id)
    meta = json.load(open(os.path.join(job_dir, "job.json"), "r", encoding="utf-8"))
    out_dir = os.path.join(job_dir, "out")
    mesh = os.path.join(out_dir, "mesh_full.ply")
    if not os.path.exists(mesh):
        mesh = os.path.join(out_dir, "mesh.ply")
    area, g = meta.get("area") or {}, meta.get("georef") or {}
    tmp = tempfile.mkdtemp(prefix="ortho_", dir=job_dir)
    try:
        with zipfile.ZipFile(meta["scan_zip"]) as z:
            for n in z.namelist():
                if n.startswith(("/", "\\")) or ".." in n.replace("\\", "/").split("/"):
                    raise RuntimeError(f"zip 경로 이상: {n}")
            z.extractall(tmp)
        data = next(root for root, _, files in os.walk(tmp) if "odometry.csv" in files)
        cmd = [CFG["worker_python"], "-I", os.path.join(CFG["worker_dir"], "orthophoto.py"), "--data", data, "--mesh", mesh,
               "--out", os.path.join(out_dir, "ortho"), "--surface", area.get("surface", "auto"),
               "--lon", str(g["lon"]), "--lat", str(g["lat"]), "--heading", str(g.get("heading", 0.0))]
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        print("\n".join(proc.stdout.strip().splitlines()[-6:]))
        if proc.returncode != 0:
            raise RuntimeError("orthophoto.py 실패: " + proc.stderr.strip()[-600:])
        print(f"redo-ortho {job_id}: {pl.step_ortho(out_dir, job_id)}")
        try:                                               # 위험요소 목록·장소 기록·변화 비교도 새 결과로
            print(f"redo-ortho {job_id} hazards: {pl.step_hazards(meta, out_dir, job_id)}")
        except Exception as e:
            print(f"redo-ortho {job_id} hazards skipped: {e}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def rebuild_glb(jobs="all"):
    """끝난 Stray 스캔을 지금의 워커(면 방향 맞추기·먼 거리 신뢰도 규칙)로 다시 처리하도록 대기열에 넣는다.
    처리는 대기열 처리기 → pipeline.py(kind=rebuild_glb)가 한 건씩 한다 (배포 작업 안에서 돌리면 러너가 끝날 때 프로세스가 정리된다).
    대기열 이름 rb_<job>.json, 진행은 find_job.py?recent 로 보인다."""
    if jobs == "all":
        stoken = token(CFG["server_url"])
        jobs = [os.path.splitext(os.path.basename(a.get("glb_url") or ""))[0] for a in features(stoken)]
    n = 0
    for job_id in [j for j in jobs if j]:
        job_dir = os.path.join(CFG["data_root"], job_id)
        meta_p = os.path.join(job_dir, "job.json")
        if not os.path.exists(meta_p):
            print(f"  {job_id}: job.json 없음 — 건너뜀")
            continue
        meta = json.load(open(meta_p, "r", encoding="utf-8"))
        if meta.get("mode") != "stray" or not os.path.exists(meta.get("scan_zip") or ""):
            print(f"  {job_id}: Stray zip 아님({meta.get('mode')}) — 건너뜀")
            continue
        qp = os.path.join(CFG["jobs_dir"], f"rb_{job_id}.json")
        json.dump({"job_id": f"rb_{job_id}", "kind": "rebuild_glb", "target": job_id, "title": f"GLB 재처리 {meta.get('title')}",
                   "job_dir": job_dir, "mode": "stray", "status": "pending", "step": 0, "message": "대기 중",
                   "created_at": time.strftime("%Y-%m-%d %H:%M:%S")}, open(qp, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
        n += 1
        print(f"  대기열: rb_{job_id} ({meta.get('title')}, {'면 촬영' if meta.get('area') else '물체' if meta.get('object') else '일반'})")
    print(f"rebuild-glb: {n}개 대기열에 넣음")


def cleanup_orphans():
    ptoken, stoken = token(PORTAL), token(CFG["server_url"])
    feats = features(stoken)
    referenced = {a.get("slpk_item_id") for a in feats} | {a.get("scene_item_id") for a in feats}
    titles = {a.get("scan_title") for a in feats}
    removed = 0
    for it in my_items(ptoken, 'type:"Scene Package"'):
        kw = it.get("typeKeywords") or []
        # 파이프라인이 REST addItem 으로 올렸던 흔적: 'ArcGIS Pro' 키워드가 없고, 어느 점도 참조하지 않으며, 제목이 스캔 제목과 같은 것
        if it["id"] in referenced or "ArcGIS Pro" in kw or it.get("title") not in titles:
            continue
        print(f"고아 Scene Package: {it['id']} '{it.get('title')}' name={it.get('name')}")
        removed += delete_item(ptoken, it["id"])
    print(f"cleanup-orphans: {removed}개 삭제")


def fix_slpk_refs():
    """같은 이름의 Scene Package 가 둘이면 'ArcGIS Pro'(SharePackage 로 올린 것)를 남기고 scan_points 참조를 그쪽으로 고친 뒤 나머지 삭제"""
    ptoken, stoken = token(PORTAL), token(CFG["server_url"])
    feats = features(stoken)
    items = my_items(ptoken, 'type:"Scene Package"')
    by_name = {}
    for it in items:
        by_name.setdefault(it.get("name"), []).append(it)
    for name, group in by_name.items():
        if len(group) < 2:
            continue
        keep = next((g for g in group if "ArcGIS Pro" in (g.get("typeKeywords") or [])), group[0])
        print(f"중복 SLPK {name}: {len(group)}개 → 유지 {keep['id']}")
        for a in feats:
            if a.get("slpk_item_id") in {g["id"] for g in group} and a.get("slpk_item_id") != keep["id"]:
                upd = http_json(CFG["points_layer_url"] + "/updateFeatures",
                                {"features": json.dumps([{"attributes": {"objectid": a["objectid"], "slpk_item_id": keep["id"]}}]),
                                 "f": "json", "token": stoken})
                print(f"  OID {a['objectid']} slpk_item_id → {keep['id']}: {upd.get('updateResults')}")
        for g in group:
            if g["id"] != keep["id"]:
                delete_item(ptoken, g["id"])


def delete_scan(objectid=None, title=None):
    ptoken, stoken = token(PORTAL), token(CFG["server_url"])
    feats = features(stoken)
    if objectid is not None:
        feat = next((a for a in feats if int(a.get("objectid", -1)) == int(objectid)), None)
    else:
        feat = next((a for a in feats if a.get("scan_title") == title), None)
    if not feat:
        print(f"delete-scan: 대상 없음 (oid={objectid}, title={title})")
        return
    objectid = feat["objectid"]
    print(f"delete-scan: OID {objectid} '{feat.get('scan_title')}'")
    for iid in (feat.get("scene_item_id"), feat.get("slpk_item_id")):
        if iid:
            delete_item(ptoken, iid)
    glb = feat.get("glb_url") or ""
    if glb:
        base = os.path.splitext(os.path.basename(glb))[0]
        for name in (os.path.basename(glb), base + ".jpg", base + ".splat", base + ".splat.json", base + ".spz", base + ".spz.json",
                     base + "_full.splat", base + "_full.splat.json",    # 서빙 GLB + 썸네일 + 스플랫(물체 모드는 자르기 전 _full 도)
                     base + "_ortho.json", base + "_ortho.jpg", base + "_ortho.png", base + "_ortho.jgw", base + "_ortho.prj",
                     base + "_ortho_h.bin", base + "_ortho_h.jpg",
                     base + "_ortho_cracks.json", base + "_ortho_cracks.dxf",
                     base + "_hazards.json", base + "_changes.json"):  # 정사영상 + 높이 지도 + 균열 분석 + 위험요소·변화
            p = os.path.join(CFG["glb_serve_dir"], name)
            if os.path.exists(p):
                os.remove(p)
                print(f"  삭제: {p}")
        sd = os.path.join(CFG["data_root"], "sites")       # 관리 대상(장소)의 점검 이력에서도 뺀다
        for n in (os.listdir(sd) if os.path.isdir(sd) else []):
            if not n.endswith(".json"):
                continue
            sp = os.path.join(sd, n)
            s = json.load(open(sp, "r", encoding="utf-8"))
            keep = [x for x in s.get("scans", []) if x.get("job_id") != base]
            if len(keep) != len(s.get("scans", [])):
                s["scans"] = keep
                with open(sp, "w", encoding="utf-8") as f:
                    json.dump(s, f, ensure_ascii=False, indent=2)
                print(f"  장소 {s.get('site_id')} 이력에서 {base} 뺌")
    out = http_json(CFG["points_layer_url"] + "/deleteFeatures", {"objectIds": str(objectid), "f": "json", "token": stoken})
    print("  점 삭제:", out.get("deleteResults"))


NEW_FIELDS = [
    {"name": "scan_type", "type": "esriFieldTypeString", "alias": "스캔 유형", "length": 20, "nullable": True, "editable": True},
    {"name": "thumb_url", "type": "esriFieldTypeString", "alias": "썸네일 URL", "length": 300, "nullable": True, "editable": True},
    {"name": "splat_url", "type": "esriFieldTypeString", "alias": "스플랫 URL", "length": 300, "nullable": True, "editable": True},
    {"name": "ortho_url", "type": "esriFieldTypeString", "alias": "정사영상 URL", "length": 300, "nullable": True, "editable": True},
    # 2026-11-16 디자인 개편: 사이트가 핀 색·VR 투어·평면도·굴착 기록을 파일 찔러 보기 없이 알도록
    {"name": "rec_kind", "type": "esriFieldTypeString", "alias": "기록 종류", "length": 20, "nullable": True, "editable": True},
    {"name": "job_id", "type": "esriFieldTypeString", "alias": "작업 번호", "length": 16, "nullable": True, "editable": True},
    {"name": "site_id", "type": "esriFieldTypeString", "alias": "관리 대상(장소)", "length": 64, "nullable": True, "editable": True},
    {"name": "pano_url", "type": "esriFieldTypeString", "alias": "VR 투어 URL", "length": 300, "nullable": True, "editable": True},
    {"name": "floorplan_url", "type": "esriFieldTypeString", "alias": "평면도 URL", "length": 300, "nullable": True, "editable": True},
    {"name": "utility_url", "type": "esriFieldTypeString", "alias": "굴착 기록 URL", "length": 300, "nullable": True, "editable": True},
    {"name": "place_name", "type": "esriFieldTypeString", "alias": "장소(동 단위)", "length": 100, "nullable": True, "editable": True},
]


def layer_fields(stoken):
    info = http_json(CFG["points_layer_url"], {"f": "json", "token": stoken})
    return {f.get("name", "").lower() for f in info.get("fields", [])}


def add_fields():
    """호스티드 피처 레이어 관리자 REST(addToDefinition)로 새 필드를 추가한다. 이미 있으면 건너뜀."""
    stoken = token(CFG["server_url"])
    have = layer_fields(stoken)
    missing = [f for f in NEW_FIELDS if f["name"].lower() not in have]
    if not missing:
        print("add-fields: 필드가 모두 있음")
        return
    admin = CFG["points_layer_url"].replace("/rest/services/", "/rest/admin/services/")
    out = http_json(admin + "/addToDefinition", {"addToDefinition": json.dumps({"fields": missing}), "f": "json", "token": stoken})
    print(f"add-fields: {[f['name'] for f in missing]} → {out}")


def rec_kind_for(meta, pano_url=""):
    """pipeline.rec_kind_for 와 같은 규칙: vr | trench | photo3d | lidar"""
    if meta.get("mode") == "pano":
        return "vr"
    if (meta.get("trench") or {}).get("mode"):
        return "trench"
    if meta.get("mode") in ("video", "photos"):
        return "photo3d"
    return "lidar"


def backfill_links():
    """기존 점의 rec_kind·job_id·site_id·pano_url·floorplan_url·utility_url 을 채운다 (작업 폴더·큐·서빙 폴더를 보고).
    값이 이미 같으면 건너뛴다. 산출물 파일이 없으면 그 주소 필드는 비운다."""
    import re
    stoken = token(CFG["server_url"])
    have = layer_fields(stoken)
    if "rec_kind" not in have:
        print("backfill-links: rec_kind 필드가 없음 (add-fields 먼저)")
        return
    serve, url = CFG["glb_serve_dir"], CFG["glb_serve_url"].rstrip("/")
    jobs_dir = CFG.get("jobs_dir") or os.path.join(CFG["data_root"], "jobs")
    changed = seen = 0
    for a in features(stoken):
        job = None
        for k in ("glb_url", "thumb_url", "splat_url", "ortho_url"):
            m = re.search(r"/([0-9a-f]{8})(?:\.glb|\.jpg|\.splat|\.spz|_ortho\.json)(?:\?.*)?$", a.get(k) or "", re.I)
            if m:
                job = m.group(1)
                break
        if not job:
            print(f"  OID {a.get('objectid')}: 작업 번호를 찾지 못함 → 건너뜀")
            continue
        meta, qd = {}, {}
        for path, dest in ((os.path.join(CFG["data_root"], job, "job.json"), meta), (os.path.join(jobs_dir, job + ".json"), qd)):
            try:
                if os.path.exists(path):
                    dest.update(json.load(open(path, "r", encoding="utf-8")))
            except Exception as e:
                print(f"  {job}: {os.path.basename(path)} 읽기 실패 {e}")
        pano = f"{url}/{job}_pano/tour.json" if os.path.exists(os.path.join(serve, f"{job}_pano", "tour.json")) else None
        plan = f"{url}/{job}_floorplan.json" if os.path.exists(os.path.join(serve, f"{job}_floorplan.json")) else None
        util = f"{url}/{job}_utilities.json" if os.path.exists(os.path.join(serve, f"{job}_utilities.json")) else None
        kind = rec_kind_for(meta, pano or "") if meta else ("lidar" if a.get("glb_url") else "photo3d" if a.get("splat_url") else "vr")
        want = {"rec_kind": kind, "job_id": job, "site_id": meta.get("site_id") or qd.get("site_id"),
                "pano_url": pano, "floorplan_url": plan, "utility_url": util}
        upd = {k: v for k, v in want.items() if k in have and (a.get(k) or None) != v}
        seen += 1
        if upd:
            res = update_attrs(stoken, a["objectid"], upd)
            ok = bool(res and res[0].get("success"))
            changed += ok
            print(f"  OID {a['objectid']} {job} {kind}: {sorted(upd)} {'갱신' if ok else '실패 ' + str(res)}")
    print(f"backfill-links: {seen}개 중 {changed}개 갱신")


SIDO_SHORT = {"서울특별시": "서울", "부산광역시": "부산", "대구광역시": "대구", "인천광역시": "인천", "광주광역시": "광주",
              "대전광역시": "대전", "울산광역시": "울산", "세종특별자치시": "세종", "경기도": "경기", "강원도": "강원",
              "강원특별자치도": "강원", "충청북도": "충북", "충청남도": "충남", "전라북도": "전북", "전북특별자치도": "전북",
              "전라남도": "전남", "경상북도": "경북", "경상남도": "경남", "제주특별자치도": "제주"}


def format_place(a):
    """pipeline.format_place 와 같은 규칙 — 동(읍·면)까지만 (번지는 남기지 않는다)"""
    out = []
    for k in ("Region", "City", "District", "Neighborhood"):
        p = (a.get(k) or "").strip()
        p = SIDO_SHORT.get(p, p) if k == "Region" else p
        if p and p not in out:
            out.append(p)
    return " ".join(out)[:100]


def backfill_places():
    """place_name 이 비어 있는 점에 동 단위 장소 이름을 채운다 (서버 주소 찾기 역지오코딩)"""
    stoken = token(CFG["server_url"])
    if "place_name" not in layer_fields(stoken):
        print("backfill-places: place_name 필드가 없음 (add-fields 먼저)")
        return
    url = CFG.get("reverse_geocode_url") or "https://kgeodata.com/server/rest/services/Locator_EsriKR_v06/GeocodeServer/reverseGeocode"
    out = http_json(CFG["points_layer_url"] + "/query", {"where": "1=1", "outFields": "objectid,place_name", "returnGeometry": "true",
                                                         "outSR": "4326", "f": "json", "token": stoken})
    done = 0
    for f in out.get("features", []):
        a, g = f.get("attributes", {}), f.get("geometry") or {}
        if a.get("place_name") or "x" not in g:
            continue
        try:
            r = http_json(url, {"location": f"{g['x']:.7f},{g['y']:.7f}", "f": "json"}, timeout=20)
            name = format_place(r.get("address") or {})
        except Exception as e:
            print(f"  OID {a.get('objectid')}: 역지오코딩 실패 {e}")
            continue
        if name:
            res = update_attrs(stoken, a["objectid"], {"place_name": name})
            done += bool(res and res[0].get("success"))
            print(f"  OID {a['objectid']}: {name}")
    print(f"backfill-places: {done}개 채움")


def update_attrs(stoken, objectid, attrs):
    upd = http_json(CFG["points_layer_url"] + "/updateFeatures",
                    {"features": json.dumps([{"attributes": dict(attrs, objectid=objectid)}]), "f": "json", "token": stoken})
    return upd.get("updateResults")


def backfill_thumbs():
    """thumb_url 이 비어 있는 스캔: 원본 zip → 업로드한 GLB → 서빙 중인 GLB 순으로 썸네일을 만들어 서빙 폴더에 두고 필드를 채운다."""
    import subprocess
    stoken = token(CFG["server_url"])
    if "thumb_url" not in layer_fields(stoken):
        print("backfill-thumbs: thumb_url 필드가 없음 (add-fields 먼저)")
        return
    done = 0
    for a in features(stoken):
        if a.get("thumb_url") or not a.get("glb_url"):
            continue
        job_id = os.path.splitext(os.path.basename(a["glb_url"]))[0]
        job_dir = os.path.join(CFG["data_root"], job_id)
        meta_path = os.path.join(job_dir, "job.json")
        served_glb = os.path.join(CFG["glb_serve_dir"], job_id + ".glb")
        has_job = os.path.exists(meta_path)
        meta = json.load(open(meta_path, "r", encoding="utf-8")) if has_job else {}
        zip_path = meta.get("scan_zip") or ""
        # 작업 폴더가 없는 옛 기록(2026-03)은 서빙 폴더에 바로 그린다 (빈 작업 폴더를 새로 만들지 않는다)
        thumb = os.path.join(job_dir, "out", "thumb.jpg") if has_job else os.path.join(CFG["glb_serve_dir"], job_id + ".jpg")
        if not os.path.exists(thumb):
            glb_path = meta.get("glb_path") or ""
            if not (glb_path and os.path.exists(glb_path)):
                glb_path = served_glb
            if zip_path and os.path.exists(zip_path):
                cmd = [CFG["worker_python"], "-I", os.path.join(CFG["worker_dir"], "thumbnail.py"), "--zip", zip_path, "--out", thumb]
            elif glb_path and os.path.exists(glb_path):    # LAS + GLB 업로드: 메시를 그려서 만든다 (2026-12-30)
                cmd = [CFG["worker_python"], "-I", os.path.join(CFG["worker_dir"], "thumb_glb.py"), "--glb", glb_path, "--out", thumb]
            else:
                print(f"  OID {a.get('objectid')}: zip·GLB 없음 → 건너뜀")
                continue
            os.makedirs(os.path.dirname(thumb), exist_ok=True)
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
            if proc.returncode != 0 or not os.path.exists(thumb):
                print(f"  OID {a.get('objectid')}: 썸네일 생성 실패: {(proc.stderr or proc.stdout)[-300:]}")
                continue
        os.makedirs(CFG["glb_serve_dir"], exist_ok=True)
        import shutil
        if has_job:
            shutil.copy2(thumb, os.path.join(CFG["glb_serve_dir"], job_id + ".jpg"))
        url = f"{CFG['glb_serve_url']}/{job_id}.jpg"
        print(f"  OID {a.get('objectid')} '{a.get('scan_title')}' thumb_url → {url}: {update_attrs(stoken, a['objectid'], {'thumb_url': url})}")
        done += 1
    print(f"backfill-thumbs: {done}개 등록")


def set_scan_type(value="home"):
    stoken = token(CFG["server_url"])
    if "scan_type" not in layer_fields(stoken):
        print("set-scan-type: scan_type 필드가 없음 (add-fields 먼저)")
        return
    n = 0
    for a in features(stoken):
        if not a.get("scan_type"):
            update_attrs(stoken, a["objectid"], {"scan_type": value})
            n += 1
    print(f"set-scan-type: {n}개 → {value}")


def tail_job_logs(job_id, lines=60):
    """작업 폴더의 로그 끝부분을 출력 (배포 로그에서 읽기 위함)"""
    job_id = "".join(c for c in str(job_id) if c in "0123456789abcdef")[:8]
    out = os.path.join(CFG["data_root"], job_id, "out")
    for name in ("worker_stdout.log", "worker.log", "pipeline_error.log"):
        p = os.path.join(out, name)
        if os.path.exists(p):
            txt = open(p, encoding="utf-8", errors="replace").read().splitlines()
            print(f"--- {job_id}/{name} (last {lines} of {len(txt)})")
            for line in txt[-lines:]:
                print("  " + line)
        else:
            print(f"--- {job_id}/{name}: 없음")


def list_scans():
    for a in sorted(features(token(CFG["server_url"])), key=lambda a: a.get("objectid", 0)):
        print(f"  OID {a.get('objectid'):>4}  [{a.get('scan_type') or '-'}] {a.get('scan_title')}  scene={a.get('scene_item_id')}  "
              f"slpk={a.get('slpk_item_id')}  glb={a.get('glb_url')}  thumb={'O' if a.get('thumb_url') else '-'}  splat={'O' if a.get('splat_url') else '-'}")


def _queue_file(job_id):
    p = os.path.join(CFG["jobs_dir"], str(job_id) + ".json")
    return (p, json.load(open(p, "r", encoding="utf-8"))) if os.path.exists(p) else (p, None)


def queue_splat(job_id, force=False):
    """완료된 Stray 작업의 큐 파일에 splat_status=pending 을 써서 GPU 워커가 가져가게 한다."""
    p, q = _queue_file(job_id)
    if not q:
        print(f"queue-splat: 큐 파일 없음 ({job_id})"); return
    if q.get("status") != "done" or q.get("mode") != "stray":
        print(f"queue-splat: {job_id} 는 완료된 Stray 작업이 아님 (status={q.get('status')}, mode={q.get('mode')})"); return
    if q.get("splat_status") in ("pending", "processing") and not force:
        print(f"queue-splat: {job_id} 이미 {q.get('splat_status')}"); return
    q.update(splat_status="pending", splat_message="스플랫 대기 중 (maintenance)", updated_at=time.strftime("%Y-%m-%d %H:%M:%S"))
    with open(p, "w", encoding="utf-8") as f:
        json.dump(q, f, ensure_ascii=False, indent=2)
    print(f"queue-splat: {job_id} '{q.get('title')}' → pending")


def set_visibility(job_id, visibility, edit_key_sha256=None):
    """기존 기록의 공개 범위를 바꾼다 (docs/share_contract.md 1절). 관리 키가 없던 기록은 해시만 받아 넣는다(원문은 서버에 오지 않음).
    끝난 작업이면 큐를 kind=visibility_sync 로 돌려 지도(scan_points) 등록·삭제를 맞춘다 — edit.py 의 queue_sync 와 같은 방식."""
    if visibility not in ("public", "link", "private"):
        print(f"set-visibility: 잘못된 값 {visibility}"); return
    p, q = _queue_file(job_id)
    if not q:
        print(f"set-visibility: 큐 파일 없음 ({job_id})"); return
    mp = os.path.join(q.get("job_dir") or os.path.join(CFG["data_root"], job_id), "job.json")
    meta = json.load(open(mp, "r", encoding="utf-8")) if os.path.exists(mp) else {}
    fields = {"visibility": visibility}
    if edit_key_sha256 and not meta.get("edit_key_sha256"):
        h = str(edit_key_sha256).lower()
        if len(h) == 64 and all(c in "0123456789abcdef" for c in h):
            fields["edit_key_sha256"] = h
    if os.path.exists(mp):
        meta.update(fields)
        with open(mp, "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False, indent=2)
    q["visibility"] = visibility
    if q.get("status") == "done":
        q.update(kind="visibility_sync", status="pending", resume_status="done", resume_step=q.get("step", 7),
                 resume_message=q.get("message") or "처리 완료")
    else:
        q["visibility_sync_pending"] = True
    q["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    with open(p, "w", encoding="utf-8") as f:
        json.dump(q, f, ensure_ascii=False, indent=2)
    print(f"set-visibility: {job_id} '{q.get('title')}' → {visibility}" + (" (관리 키 해시 넣음)" if "edit_key_sha256" in fields else ""))


def backfill_splats():
    """서빙 폴더에 <job>.splat(.spz) 이 있는데 scan_points.splat_url 이 비어 있는 스캔: 필드를 채우고 큐 파일도 맞춘다."""
    stoken = token(CFG["server_url"])
    if "splat_url" not in layer_fields(stoken):
        print("backfill-splats: splat_url 필드가 없음 (add-fields 먼저)"); return
    n = 0
    for a in features(stoken):
        if a.get("splat_url") or not a.get("glb_url"):
            continue
        job_id = os.path.splitext(os.path.basename(a["glb_url"]))[0]
        for ext in (".splat", ".spz", ".ksplat"):
            if os.path.exists(os.path.join(CFG["glb_serve_dir"], job_id + ext)):
                url = f"{CFG['glb_serve_url']}/{job_id}{ext}"
                print(f"  OID {a.get('objectid')} '{a.get('scan_title')}' splat_url → {url}: {update_attrs(stoken, a['objectid'], {'splat_url': url})}")
                p, q = _queue_file(job_id)
                if q:
                    q.update(splat_status="done", splat_url=url, splat_registered=True, updated_at=time.strftime("%Y-%m-%d %H:%M:%S"))
                    with open(p, "w", encoding="utf-8") as f:
                        json.dump(q, f, ensure_ascii=False, indent=2)
                n += 1
                break
    print(f"backfill-splats: {n}개 등록")


def build_fonts(source="NGII_GRAY_2026", name="ngii"):
    """지도 글꼴(pbf)을 미리 gzip 으로 압축해 사이트 폴더 fonts\\<name>\\<글꼴>\\<범위>.pbf 에 둔다 (2026-11-16).
    ArcGIS Web Adaptor 가 내보내는 이진 응답은 IIS 동적 압축이 먹지 않아(iis_tune -Fonts 두 번 실패) 첫 화면에 약 6MB 가 그대로 갔다.
    viewer.js 가 지도 글꼴 요청 주소를 이 사본으로 바꾼다 (esriConfig.request.interceptors).
    파일 내용은 gzip 이고 fonts\\web.config 가 Content-Encoding: gzip 을 붙인다. NGII_GRAY_2026 과 NGII_Hybrid 는 글꼴 파일이 같다"""
    import gzip
    import urllib.error
    site = os.path.dirname(CFG["glb_serve_dir"].rstrip("\\/"))
    base = CFG["server_url"] + f"/rest/services/Hosted/{source}/VectorTileServer"
    style = http_json(base + "/resources/styles/root.json")
    stacks = set()
    for lyr in style.get("layers", []):
        tf = (lyr.get("layout") or {}).get("text-font")
        if isinstance(tf, list) and tf and all(isinstance(x, str) for x in tf):
            stacks.add(",".join(tf))
    root = os.path.join(site, "fonts", name)
    for stack in sorted(stacks):
        out_dir = os.path.join(root, stack)
        os.makedirs(out_dir, exist_ok=True)
        n, raw, packed = 0, 0, 0
        for start in range(0, 65536, 256):
            rng = f"{start}-{start + 255}"
            url = base + "/resources/fonts/" + urllib.parse.quote(stack) + "/" + rng + ".pbf"
            try:
                with urllib.request.urlopen(url, timeout=60) as r:
                    data = r.read()
                    if (r.headers.get("Content-Encoding") or "").lower() == "gzip":
                        data = gzip.decompress(data)
            except urllib.error.HTTPError as e:
                if e.code != 404:
                    raise
                data = b""                                    # 그 범위에 글자가 없다 → 빈 글꼴 (지도는 그 글자를 건너뜀)
            gz = gzip.compress(data, compresslevel=9, mtime=0)
            dst = os.path.join(out_dir, rng + ".pbf")
            with open(dst + ".tmp", "wb") as f:
                f.write(gz)
            os.replace(dst + ".tmp", dst)
            n, raw, packed = n + 1, raw + len(data), packed + len(gz)
        print(f"build-fonts: {name}/{stack} {n}개 {raw / 1e6:.1f}MB -> {packed / 1e6:.1f}MB")
    info = {"source": source, "stacks": sorted(stacks), "built": time.strftime("%Y-%m-%dT%H:%M:%S")}
    with open(os.path.join(root, "ready.json"), "wb") as f:   # 이 폴더는 모두 gzip 으로 나가므로 이것도 gzip 으로 쓴다
        f.write(gzip.compress(json.dumps(info, ensure_ascii=False).encode("utf-8"), mtime=0))
    print(f"build-fonts: ready {sorted(stacks)}")


def build_mobile_glb(force=False):
    """서빙 폴더의 <job>.glb 마다 폰용 <job>_m.glb 를 만든다 (없거나 원본보다 오래됐을 때, 2026-11-16)"""
    import subprocess
    d = CFG["glb_serve_dir"]
    tool = os.path.join(CFG.get("worker_dir") or os.path.join(HERE, "worker"), "glb_mobile.py")
    py = CFG.get("worker_python") or sys.executable
    n = skip = fail = 0
    for name in sorted(os.listdir(d)):
        if not name.lower().endswith(".glb") or name.lower().endswith("_m.glb"):
            continue
        src = os.path.join(d, name)
        dst = src[:-4] + "_m.glb"
        if not force and os.path.exists(dst) and os.path.getmtime(dst) >= os.path.getmtime(src):
            skip += 1
            continue
        r = subprocess.run([py, "-I", tool, src, dst], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600)
        last = (r.stdout or r.stderr or "").strip().splitlines()
        print("  " + (last[-1] if last else f"exit {r.returncode}"))
        if r.returncode == 0 and os.path.exists(dst):
            n += 1
        else:
            fail += 1
    print(f"build-mobile-glb: 만듦 {n}, 이미 있음 {skip}, 못 만듦 {fail}")


def build_spz(force=False):
    """서빙 폴더의 <job>.splat·<job>_full.splat 마다 작은 판 .spz 를 만든다 (없거나 오래됐을 때, 2026-11-16)"""
    import subprocess
    d = CFG["glb_serve_dir"]
    tool = os.path.join(CFG.get("worker_dir") or os.path.join(HERE, "worker"), "splat_to_spz.py")
    py = CFG.get("worker_python") or sys.executable
    n = skip = fail = 0
    for name in sorted(os.listdir(d)):
        if not name.lower().endswith(".splat"):
            continue
        src = os.path.join(d, name)
        dst = src[:-6] + ".spz"
        if not force and os.path.exists(dst) and os.path.getmtime(dst) >= os.path.getmtime(src):
            skip += 1
            continue
        r = subprocess.run([py, "-I", tool, src, dst], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600)
        last = (r.stdout or r.stderr or "").strip().splitlines()
        print("  " + (last[-1] if last else f"exit {r.returncode}"))
        if r.returncode == 0 and os.path.exists(dst):
            n += 1
        else:
            fail += 1
    print(f"build-spz: 만듦 {n}, 이미 있음 {skip}, 못 만듦 {fail}")


def main():
    if len(sys.argv) >= 3 and sys.argv[1] == "--actions":
        spec = json.load(open(sys.argv[2], "r", encoding="utf-8"))
        once = spec.get("once_id")
        done_file = os.path.join(CFG["data_root"], "maintenance_done.txt")
        done = open(done_file, encoding="utf-8").read().split() if os.path.exists(done_file) else []
        if once and once in done:
            print(f"maintenance: {once} 는 이미 실행됨, 건너뜀")
            return
        for act in spec.get("actions", []):
            op = act.get("op")
            try:
                if op == "cleanup-orphans":
                    cleanup_orphans()
                elif op == "fix-slpk-refs":
                    fix_slpk_refs()
                elif op == "delete-scan":
                    delete_scan(act.get("objectid"), act.get("title"))
                elif op == "list":
                    list_scans()
                elif op == "tail-log":
                    tail_job_logs(act.get("job_id", ""), int(act.get("lines", 60)))
                elif op == "add-fields":
                    add_fields()
                elif op == "backfill-thumbs":
                    backfill_thumbs()
                elif op == "set-scan-type":
                    set_scan_type(act.get("value", "home"))
                elif op == "queue-splat":
                    queue_splat(act.get("job_id"), bool(act.get("force")))
                elif op == "backfill-splats":
                    backfill_splats()
                elif op == "backfill-links":
                    backfill_links()
                elif op == "backfill-places":
                    backfill_places()
                elif op == "move-to-folder":
                    move_to_folder(act.get("extra", []), act.get("folder"))
                elif op == "redo-ortho":
                    redo_ortho(act.get("job_id"))
                elif op == "rebuild-glb":
                    rebuild_glb(act.get("jobs", "all"))
                elif op == "set-visibility":
                    set_visibility(act.get("job_id"), act.get("visibility"), act.get("edit_key_sha256"))
                elif op == "build-fonts":
                    build_fonts(act.get("source", "NGII_GRAY_2026"), act.get("name", "ngii"))
                elif op == "build-mobile-glb":
                    build_mobile_glb(bool(act.get("force")))
                elif op == "build-spz":
                    build_spz(bool(act.get("force")))
                else:
                    print(f"알 수 없는 작업: {op}")
            except Exception as e:
                print(f"작업 실패 {op}: {e}")
        if once:
            with open(done_file, "a", encoding="utf-8") as f:
                f.write(once + "\n")
        return
    cmd = sys.argv[1] if len(sys.argv) > 1 else "list"
    if cmd == "cleanup-orphans":
        cleanup_orphans()
    elif cmd == "fix-slpk-refs":
        fix_slpk_refs()
    elif cmd == "delete-scan":
        delete_scan(sys.argv[2])
    elif cmd == "add-fields":
        add_fields()
    elif cmd == "backfill-thumbs":
        backfill_thumbs()
    elif cmd == "set-scan-type":
        set_scan_type(sys.argv[2] if len(sys.argv) > 2 else "home")
    elif cmd == "queue-splat":
        queue_splat(sys.argv[2], "--force" in sys.argv)
    elif cmd == "backfill-splats":
        backfill_splats()
    elif cmd == "backfill-links":
        backfill_links()
    elif cmd == "backfill-places":
        backfill_places()
    elif cmd == "build-fonts":
        build_fonts(*(sys.argv[2:4]))
    else:
        list_scans()


if __name__ == "__main__":
    main()
