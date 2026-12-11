"""사진 대조 검색 - 웹 서버 (FastAPI).

폰 브라우저로 접속 -> 사진 촬영/선택 -> 업로드 -> 공유폴더 색인과 대조 -> 결과 표시.
사내 전용: 사설 IP 대역(10.x / 172.16~31.x / 192.168.x / 127.x)이 아닌 접속은 거부한다.
"""
from __future__ import annotations

import ipaddress
import json
import os
import threading
from pathlib import Path

import cv2
import numpy as np
import uvicorn
from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response

from core import Index, IMAGE_EXTS
from ocr import Ocr

BASE = Path(__file__).resolve().parent
CONFIG_PATH = Path(os.environ.get("PHOTO_FINDER_CONFIG", BASE / "config.json"))
MAX_UPLOAD = 40 * 1024 * 1024   # 40MB

DEFAULT_CONFIG = {
    "folders": [],
    "host": "0.0.0.0",
    "port": 8000,
    "db_path": str(BASE / "index.db"),
    "allowed_networks": ["127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"],
    "rescan_minutes": 30,
    "ocr": True,            # 글자(OCR) 보조 비교 사용(Tesseract 필요, 없으면 자동으로 꺼짐)
    "tesseract_cmd": None,  # Tesseract 실행 파일 경로(자동 탐색 실패 시에만 지정)
}


def load_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    if CONFIG_PATH.exists():
        cfg.update(json.loads(CONFIG_PATH.read_text(encoding="utf-8")))
    return cfg


cfg = load_config()
ALLOWED = [ipaddress.ip_network(n) for n in cfg["allowed_networks"]]
ocr = Ocr(cfg.get("tesseract_cmd")) if cfg.get("ocr", True) else None
index = Index(cfg["db_path"], cfg["folders"], ocr)
app = FastAPI(title="사진 대조 검색", docs_url=None, redoc_url=None, openapi_url=None)


@app.middleware("http")
async def internal_only(request: Request, call_next):
    host = request.client.host if request.client else ""
    try:
        ip = ipaddress.ip_address(host)
        ok = any(ip in net for net in ALLOWED)
    except ValueError:
        ok = False
    if not ok:
        return JSONResponse({"detail": "사내망에서만 접속할 수 있습니다."}, status_code=403)
    return await call_next(request)


def _scan_bg():
    threading.Thread(target=index.scan, daemon=True).start()


def _periodic():
    minutes = cfg.get("rescan_minutes") or 0
    if minutes > 0:
        t = threading.Timer(minutes * 60, lambda: (_scan_bg(), _periodic()))
        t.daemon = True
        t.start()


@app.on_event("startup")
def _startup():
    _scan_bg()
    _periodic()


@app.get("/", response_class=HTMLResponse)
def home():
    return PAGE


@app.get("/status")
def status():
    st = index.scan_state
    ocr_info = {"enabled": index.ocr_on, "note": (ocr.reason if ocr else "설정에서 꺼져 있음")}
    return {"indexed": len(index.entries), "folders": index.folders, "ocr": ocr_info, **st}


@app.post("/reindex")
def reindex():
    if index.scan_state["running"]:
        return {"started": False}
    _scan_bg()
    return {"started": True}


@app.post("/search")
async def search(photo: UploadFile = File(...)):
    data = await photo.read(MAX_UPLOAD + 1)
    if len(data) > MAX_UPLOAD:
        raise HTTPException(413, "사진 용량이 너무 큽니다(최대 40MB).")
    if not data:
        raise HTTPException(400, "빈 파일입니다.")
    # CPU 작업이라 스레드풀에서 실행(서버가 멈추지 않게)
    from starlette.concurrency import run_in_threadpool
    return await run_in_threadpool(index.search, data)


def _entry(id_: int):
    for e in index.entries:
        if e.id == id_:
            return e
    raise HTTPException(404, "색인에 없는 사진입니다.")


@app.get("/thumb/{id_}")
def thumb(id_: int):
    e = _entry(id_)
    try:
        arr = np.fromfile(e.path, np.uint8)
        img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    except OSError:
        img = None
    if img is None:
        raise HTTPException(404, "원본을 읽을 수 없습니다.")
    h, w = img.shape[:2]
    s = 480 / max(h, w)
    if s < 1:
        img = cv2.resize(img, (int(w * s), int(h * s)), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 80])
    return Response(buf.tobytes(), media_type="image/jpeg")


@app.get("/file/{id_}")
def original(id_: int):
    e = _entry(id_)          # 경로를 직접 받지 않고 색인 id만 받는다(경로 조작 방지)
    if not os.path.isfile(e.path) or os.path.splitext(e.path)[1].lower() not in IMAGE_EXTS:
        raise HTTPException(404, "원본을 읽을 수 없습니다.")
    return FileResponse(e.path)


PAGE = """<!doctype html>
<html lang="ko"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>사진 대조 검색</title>
<style>
 :root{--bg:#f4f6f8;--card:#fff;--ink:#1c2733;--mute:#6b7785;--ok:#0a7d3b;--warn:#b26a00;--bad:#b3261e;--pri:#1a5fb4}
 *{box-sizing:border-box} body{margin:0;font-family:system-ui,"Malgun Gothic",sans-serif;background:var(--bg);color:var(--ink)}
 header{padding:16px 18px;background:var(--pri);color:#fff} header h1{margin:0;font-size:19px}
 header p{margin:4px 0 0;font-size:13px;opacity:.85}
 main{max-width:640px;margin:0 auto;padding:14px}
 .card{background:var(--card);border-radius:12px;padding:14px;margin-bottom:12px;box-shadow:0 1px 3px #0001}
 .btns{display:grid;grid-template-columns:1fr 1fr;gap:10px}
 .btn{display:block;text-align:center;padding:16px 8px;border-radius:10px;background:var(--pri);color:#fff;font-size:16px;font-weight:600;cursor:pointer}
 .btn.alt{background:#fff;color:var(--pri);border:2px solid var(--pri)}
 input[type=file]{display:none}
 #preview{max-width:100%;border-radius:8px;display:none;margin-top:10px}
 .verdict{font-size:20px;font-weight:700;margin:0 0 6px}
 .found{color:var(--ok)} .maybe{color:var(--warn)} .none,.blurry,.error{color:var(--bad)}
 .res{display:flex;gap:10px;padding:10px 0;border-top:1px solid #e6eaee}
 .res img{width:110px;height:84px;object-fit:cover;border-radius:6px;background:#dde}
 .res .p{font-size:12.5px;word-break:break-all;color:var(--mute)} .res b{font-size:14px}
 .tag{display:inline-block;font-size:12px;padding:1px 8px;border-radius:99px;color:#fff}
 .t-found{background:var(--ok)} .t-maybe{background:var(--warn)} .t-weak{background:#8a949e}
 a{color:var(--pri)} small{color:var(--mute)}
 #stat{font-size:12.5px;color:var(--mute)}
 .spin{display:none;margin-top:10px;color:var(--mute)}
 .txt{font-size:12.5px;margin-top:3px} .txt.ok{color:var(--ok)} .txt.mismatch{color:var(--bad)}
</style></head><body>
<header><h1>사진 대조 검색</h1><p>사내 공유폴더에 같은 사진이 있는지 찾아줍니다 (사내망 전용)</p></header>
<main>
 <div class="card">
  <div class="btns">
   <label class="btn">📷 촬영<input id="cam" type="file" accept="image/*" capture="environment"></label>
   <label class="btn alt">🖼 앨범 선택<input id="gal" type="file" accept="image/*"></label>
  </div>
  <img id="preview" alt="">
  <div class="spin" id="spin">⏳ 대조 중입니다...</div>
 </div>
 <div class="card" id="out" style="display:none"></div>
 <div class="card"><div id="stat">상태 확인 중...</div>
  <button id="re" style="margin-top:8px;padding:8px 12px">공유폴더 다시 스캔</button></div>
</main>
<script>
const $=id=>document.getElementById(id);
const label={found:'✅ 같은 사진이 있습니다',maybe:'🟡 비슷한 사진이 있습니다 (확인 필요)',none:'❌ 일치하는 사진이 없습니다',blurry:'⚠️ 사진에서 특징을 찾지 못했습니다 (흐림/단색) - 다시 찍어주세요',error:'오류'};
const tag={found:['t-found','일치'],maybe:['t-maybe','유사'],weak:['t-weak','낮은 유사도']};
function esc(s){return s.replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))}
async function send(file){
  if(!file)return;
  $('preview').src=URL.createObjectURL(file);$('preview').style.display='block';
  $('spin').style.display='block';$('out').style.display='none';
  const fd=new FormData();fd.append('photo',file);
  try{
    const r=await fetch('/search',{method:'POST',body:fd});
    if(!r.ok)throw new Error((await r.json()).detail||r.status);
    show(await r.json());
  }catch(e){show({verdict:'error',message:String(e.message||e),results:[]})}
  $('spin').style.display='none';
}
function txt(r){
  const t=r.text; if(!t)return '';
  if(t.status==='ok')return `<div class="txt ok">🔤 글자(노선명·거리)도 일치</div>`;
  if(t.status==='mismatch')return `<div class="txt mismatch">⚠️ 그림은 비슷하나 <b>글자가 다릅니다</b>: ${esc(t.unmatched.join(', '))} 이(가) 이 문서에 없음</div>`;
  return '';
}
function show(d){
  let h=`<p class="verdict ${d.verdict}">${label[d.verdict]||''}</p>`;
  if(d.message)h+=`<p>${esc(d.message)}</p>`;
  if(d.verdict==='none'&&d.results.length)h+='<small>아래는 일치도가 낮은 참고 후보입니다.</small>';
  for(const r of d.results){
    const [c,t]=tag[r.level]||tag.weak;
    h+=`<div class="res"><img src="/thumb/${r.id}" alt="">
     <div><span class="tag ${c}">${r.exact?'동일 파일':t}</span> <b>${r.exact?'':'일치점 '+r.inliers+'개'}</b>
     <div class="p">${esc(r.path)}</div>${txt(r)}<a href="/file/${r.id}" target="_blank">원본 열기</a></div></div>`;
  }
  if(d.text_note)h+=`<div class="txt mismatch">${esc(d.text_note)}</div>`;
  if(d.elapsed_ms!==undefined)h+=`<small>검색 ${d.elapsed_ms}ms · 색인 ${d.indexed}장 · 특징점 ${d.query_features}개</small>`;
  $('out').innerHTML=h;$('out').style.display='block';
}
$('cam').onchange=e=>send(e.target.files[0]);$('gal').onchange=e=>send(e.target.files[0]);
async function stat(){
  try{const s=await(await fetch('/status')).json();
   let t=`색인된 사진 ${s.indexed}장`+(s.running?` · 스캔 중 ${s.done}/${s.total}`:(s.last?` · 마지막 스캔 ${s.last}`:''));
   t+=s.ocr&&s.ocr.enabled?' · 글자 비교 켜짐':` · 글자 비교 꺼짐${s.ocr&&s.ocr.note?' ('+esc(s.ocr.note)+')':''}`;
   if(s.errors&&s.errors.length)t+=`<br>⚠️ ${esc(s.errors[0])}`+(s.errors.length>1?` 외 ${s.errors.length-1}건`:'');
   $('stat').innerHTML=t;
  }catch(e){}
}
$('re').onclick=async()=>{await fetch('/reindex',{method:'POST'});stat()};
stat();setInterval(stat,3000);
</script></body></html>
"""

if __name__ == "__main__":
    uvicorn.run(app, host=cfg["host"], port=cfg["port"])
