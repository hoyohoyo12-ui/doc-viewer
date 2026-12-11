"""사진 대조 검색 - 핵심 모듈 (지문 생성 / 색인 / 매칭).

동작 원리
  1) 색인: 공유폴더의 사진마다 SIFT 특징점(= 사진의 '지문')을 뽑아 SQLite DB에 저장한다.
     원본 파일은 읽기만 하며 절대 수정하지 않는다.
  2) 검색: 업로드된 사진에서 같은 방식으로 특징점을 뽑아, 색인된 사진들과
     특징점끼리 짝을 맞춘다(비율 테스트 + RANSAC 호모그래피).
     비스듬히 찍은 사진(원근 왜곡), 밝기 차이, 일부만 찍힌 경우에도 매칭된다.
  3) (선택) OCR 보조: 그림이 같아도 표시된 노선/거리 글자가 다른 문서를 구분한다.
     가장 비슷한 후보를 기준으로 질의 사진을 똑바로 펴서 글자를 읽고, 후보 문서의 글자와 대조한다.
     글자가 다르면 판정을 한 단계 낮춘다(같은 사진 -> 비슷함).
"""
from __future__ import annotations

import hashlib
import os
import sqlite3
import threading
import time
from dataclasses import dataclass
from typing import Callable

import cv2
import numpy as np

from ocr import OCR_LONG_SIDE, OCR_VERSION, Ocr, TextProfile, build_profile, compare

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".bmp", ".tif", ".tiff", ".webp"}

MAX_SIDE = 1200        # 특징점 추출 전 긴 변 기준 축소 크기(px)
N_FEATURES = 3000      # 사진 1장당 최대 특징점 수
RATIO = 0.75           # Lowe 비율 테스트: 작을수록 엄격
RANSAC_THRESH = 5.0    # 호모그래피 오차 허용(px)
MIN_FEATURES = 40      # 이보다 적으면 '특징 부족(흐림/단색)'으로 판단

# 일치 판정 기준(RANSAC을 통과한 '일치 특징점 수')
LEVEL_STRONG = 40      # 같은 사진으로 확정
LEVEL_WEAK = 18        # 비슷함 - 사람이 확인 필요
LEVEL_SHOW = 10        # 후보 목록에 표시할 최소값


@dataclass
class Entry:
    id: int
    path: str
    sha: str
    w: int
    h: int
    pts: np.ndarray    # (N,2) float32
    des: np.ndarray    # (N,128) float32
    profile: TextProfile | None = None   # OCR 글자 요약(OCR 미실행이면 None)


@dataclass
class Features:
    pts: np.ndarray
    des: np.ndarray
    w: int
    h: int
    scale: float       # 원본 -> 특징점 좌표계 축소 배율(<=1)


# ---------------------------------------------------------------- 이미지 처리

def decode_bgr(data: bytes) -> np.ndarray | None:
    """바이트 -> 컬러(BGR) 이미지. EXIF 회전은 OpenCV가 자동 적용한다."""
    arr = np.frombuffer(data, np.uint8)
    return cv2.imdecode(arr, cv2.IMREAD_COLOR)


def extract(bgr: np.ndarray) -> Features:
    """컬러 이미지 -> 특징점(지문). 특징점이 없으면 pts가 빈 배열."""
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    h, w = gray.shape[:2]
    scale = min(1.0, MAX_SIDE / max(h, w))
    if scale < 1.0:
        gray = cv2.resize(gray, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)
    h, w = gray.shape[:2]
    # 조명 반사·그림자 완화(국소 대비 보정)
    gray = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(gray)
    sift = cv2.SIFT_create(nfeatures=N_FEATURES)
    kps, des = sift.detectAndCompute(gray, None)
    if des is None or len(kps) == 0:
        return Features(np.zeros((0, 2), np.float32), np.zeros((0, 128), np.uint8), w, h, scale)
    pts = np.float32([k.pt for k in kps])
    des_u8 = np.clip(np.rint(des), 0, 255).astype(np.uint8)   # 저장 용량 1/4
    return Features(pts, des_u8, w, h, scale)


def _sane(H: np.ndarray, qw: int, qh: int, dw: int, dh: int) -> bool:
    """호모그래피가 터무니없는 모양(찌그러짐/뒤집힘)이면 거부."""
    corners = np.float32([[0, 0], [qw, 0], [qw, qh], [0, qh]]).reshape(-1, 1, 2)
    try:
        proj = cv2.perspectiveTransform(corners, H).reshape(-1, 2)
    except cv2.error:
        return False
    if not np.isfinite(proj).all():
        return False
    if not cv2.isContourConvex(proj.astype(np.float32).reshape(-1, 1, 2)):
        return False
    area = abs(cv2.contourArea(proj.astype(np.float32)))
    ratio = area / float(dw * dh)
    return 0.01 <= ratio <= 20.0


def count_inliers(q: Features, e: Entry) -> tuple[int, np.ndarray | None]:
    """질의 사진과 색인 사진 1장 사이의 (일치 특징점 수, 호모그래피 H). 질의 좌표 -> 색인 사진 좌표."""
    q_pts, q_des = q.pts, q.des
    if len(q_pts) < 8 or len(e.pts) < 8:
        return 0, None
    bf = cv2.BFMatcher(cv2.NORM_L2)
    knn = bf.knnMatch(q_des.astype(np.float32), e.des, k=2)
    good = [m for m, n in (p for p in knn if len(p) == 2) if m.distance < RATIO * n.distance]
    if len(good) < 8:
        return 0, None
    src = q_pts[[m.queryIdx for m in good]].reshape(-1, 1, 2)
    dst = e.pts[[m.trainIdx for m in good]].reshape(-1, 1, 2)
    H, mask = cv2.findHomography(src, dst, cv2.RANSAC, RANSAC_THRESH)
    if H is None or mask is None:
        return 0, None
    if not _sane(H, q.w, q.h, e.w, e.h):
        return 0, None
    return int(mask.sum()), H


def _match_histogram(src: np.ndarray, ref: np.ndarray, valid: np.ndarray) -> np.ndarray:
    """src의 채널별 밝기 분포를 ref에 맞춘다(어둡게/밝게 찍힌 사진 보정). valid=True 픽셀만 통계에 사용."""
    out = src.copy()
    ref_small = ref if max(ref.shape[:2]) <= 1200 else cv2.resize(ref, None, fx=1200 / max(ref.shape[:2]),
                                                                  fy=1200 / max(ref.shape[:2]), interpolation=cv2.INTER_AREA)
    for c in range(3):
        sh = np.bincount(src[..., c][valid].ravel(), minlength=256).astype(np.float64)
        rh = np.bincount(ref_small[..., c].ravel(), minlength=256).astype(np.float64)
        if sh.sum() == 0 or rh.sum() == 0:
            continue
        lut = np.interp(np.cumsum(sh) / sh.sum(), np.cumsum(rh) / rh.sum(), np.arange(256)).astype(np.uint8)
        out[..., c] = lut[src[..., c]]
    return out


def rectify(bgr: np.ndarray, H: np.ndarray, q_scale: float, e: Entry,
            ref_bgr: np.ndarray | None = None) -> np.ndarray:
    """질의 원본 사진을 후보 문서의 정면 좌표계로 펴서(원근 보정) OCR에 알맞은 크기로 만든다.
    ref_bgr(후보 문서 이미지)를 주면 밝기 분포도 맞춘다."""
    k = OCR_LONG_SIDE / max(e.w, e.h)
    M = np.diag([k, k, 1.0]) @ H @ np.diag([q_scale, q_scale, 1.0])
    size = (int(round(e.w * k)), int(round(e.h * k)))
    out = cv2.warpPerspective(bgr, M, size, flags=cv2.INTER_CUBIC, borderValue=(255, 255, 255))
    if ref_bgr is not None:
        valid = cv2.warpPerspective(np.full(bgr.shape[:2], 255, np.uint8), M, size, flags=cv2.INTER_NEAREST) > 0
        out = _match_histogram(out, ref_bgr, valid)
        out[~valid] = 255
    return out


LEVEL_RANK = {"found": 0, "maybe": 1, "weak": 2}


def level_of(inliers: int, exact: bool) -> str:
    if exact or inliers >= LEVEL_STRONG:
        return "found"
    if inliers >= LEVEL_WEAK:
        return "maybe"
    return "weak"


# ----------------------------------------------------------------- 색인 / DB

class Index:
    def __init__(self, db_path: str, folders: list[str], ocr: Ocr | None = None):
        self.db_path = db_path
        self.folders = [os.path.normpath(f) for f in folders]
        self.ocr = ocr
        self._lock = threading.Lock()
        self._db = sqlite3.connect(db_path, check_same_thread=False)
        self._db.execute(
            """CREATE TABLE IF NOT EXISTS images(
                 id INTEGER PRIMARY KEY AUTOINCREMENT,
                 path TEXT UNIQUE NOT NULL,
                 mtime_ns INTEGER, size INTEGER, sha TEXT,
                 w INTEGER, h INTEGER, pts BLOB, des BLOB)"""
        )
        cols = {r[1] for r in self._db.execute("PRAGMA table_info(images)")}
        for name, typ in (("ocr_text", "TEXT"), ("ocr_ver", "INTEGER")):   # 구버전 DB 자동 업그레이드
            if name not in cols:
                self._db.execute(f"ALTER TABLE images ADD COLUMN {name} {typ}")
        self._db.commit()
        self.entries: list[Entry] = []
        self.scan_state = {"running": False, "done": 0, "total": 0, "last": None, "errors": []}
        self._load()

    @property
    def ocr_on(self) -> bool:
        return bool(self.ocr and self.ocr.available)

    # --- 메모리 적재
    def _load(self):
        entries = []
        with self._lock:
            rows = self._db.execute("SELECT id,path,sha,w,h,pts,des,ocr_text FROM images").fetchall()
        for id_, path, sha, w, h, pts, des, text in rows:
            if pts is None or des is None:
                continue
            p = np.frombuffer(pts, np.float32).reshape(-1, 2)
            d = np.frombuffer(des, np.uint8).reshape(-1, 128).astype(np.float32)
            entries.append(Entry(id_, path, sha, w, h, p, d, build_profile(text)))
        self.entries = entries

    # --- 폴더 스캔(증가 색인)
    def _iter_files(self, root: str):
        for dirpath, _dirs, files in os.walk(root):
            for name in files:
                if os.path.splitext(name)[1].lower() in IMAGE_EXTS:
                    yield os.path.join(dirpath, name)

    def scan(self, on_progress: Callable[[int, int], None] | None = None) -> dict:
        st = self.scan_state
        if st["running"]:
            return {"skipped": True}
        st.update(running=True, done=0, total=0, errors=[])
        added = updated = removed = ocr_done = 0
        try:
            ok_roots, found = [], []
            for root in self.folders:
                if not os.path.isdir(root):
                    st["errors"].append(f"폴더에 접근할 수 없음: {root}")
                    continue          # 접근 불가 폴더는 삭제 처리도 하지 않는다(공유폴더 일시 끊김 대비)
                ok_roots.append(root)
                found.extend(self._iter_files(root))
            st["total"] = len(found)

            with self._lock:
                known = {r[0]: (r[1], r[2], r[3]) for r in
                         self._db.execute("SELECT path,mtime_ns,size,ocr_ver FROM images")}

            for i, path in enumerate(found, 1):
                st["done"] = i
                try:
                    stt = os.stat(path)
                    prev = known.get(path)
                    changed = prev is None or prev[:2] != (stt.st_mtime_ns, stt.st_size)
                    need_ocr = self.ocr_on and (changed or prev[2] != OCR_VERSION)
                    if not changed and not need_ocr:
                        continue
                    data = np.fromfile(path, np.uint8).tobytes()   # 한글/UNC 경로도 안전
                    bgr = decode_bgr(data)
                    if bgr is None:
                        raise ValueError("이미지로 읽을 수 없음")
                    if changed:
                        f = extract(bgr)
                        sha = hashlib.sha256(data).hexdigest()
                        with self._lock:
                            self._db.execute(
                                """INSERT INTO images(path,mtime_ns,size,sha,w,h,pts,des,ocr_text,ocr_ver)
                                   VALUES(?,?,?,?,?,?,?,?,NULL,NULL)
                                   ON CONFLICT(path) DO UPDATE SET mtime_ns=excluded.mtime_ns,size=excluded.size,
                                   sha=excluded.sha,w=excluded.w,h=excluded.h,pts=excluded.pts,des=excluded.des,
                                   ocr_text=NULL,ocr_ver=NULL""",
                                (path, stt.st_mtime_ns, stt.st_size, sha, f.w, f.h, f.pts.tobytes(), f.des.tobytes()),
                            )
                            self._db.commit()
                        added += 0 if prev else 1
                        updated += 1 if prev else 0
                    if need_ocr:
                        text = self.ocr.doc_text(bgr)
                        with self._lock:
                            self._db.execute("UPDATE images SET ocr_text=?, ocr_ver=? WHERE path=?",
                                             (text, OCR_VERSION, path))
                            self._db.commit()
                        ocr_done += 1
                except Exception as exc:  # noqa: BLE001 - 파일 1개 실패가 전체를 막지 않게
                    st["errors"].append(f"{path}: {exc}")
                if on_progress:
                    on_progress(i, len(found))

            # 사라진 파일 정리(접근 가능했던 폴더 아래 것만)
            alive = set(found)
            with self._lock:
                for path in list(known):
                    if path in alive:
                        continue
                    if any(os.path.normpath(path).startswith(r + os.sep) for r in ok_roots):
                        self._db.execute("DELETE FROM images WHERE path=?", (path,))
                        removed += 1
                self._db.commit()
            self._load()
        finally:
            st.update(running=False, last=time.strftime("%Y-%m-%d %H:%M:%S"))
        return {"added": added, "updated": updated, "removed": removed, "ocr": ocr_done,
                "errors": len(st["errors"])}

    # --- 검색
    def search(self, data: bytes, top: int = 5) -> dict:
        t0 = time.time()
        bgr = decode_bgr(data)
        if bgr is None:
            return {"verdict": "error", "message": "이미지를 읽을 수 없습니다.", "results": []}
        sha = hashlib.sha256(data).hexdigest()
        q = extract(bgr)

        # 1단계: 그림(특징점) 대조
        results = []
        for e in self.entries:
            exact = e.sha == sha
            inl, H = count_inliers(q, e) if len(q.pts) >= MIN_FEATURES or exact else (0, None)
            if exact or inl >= LEVEL_SHOW:
                results.append({"id": e.id, "path": e.path, "inliers": inl, "exact": exact,
                                "level": level_of(inl, exact), "_e": e, "_H": H})

        # 2단계: 글자(OCR) 보조 대조 - 그림은 닮았는데 글자가 다른 문서를 걸러낸다
        text_note = None
        if self.ocr_on:
            cands = [r for r in results if not r["exact"] and r["inliers"] >= LEVEL_WEAK and r["_H"] is not None]
            if cands:
                best = max(cands, key=lambda r: r["inliers"])
                try:
                    ref = None
                    try:                      # 후보 문서 원본을 읽어 밝기 분포를 맞춘다(실패해도 계속 진행)
                        ref = decode_bgr(np.fromfile(best["_e"].path, np.uint8).tobytes())
                    except OSError:
                        pass
                    rect = rectify(bgr, best["_H"], q.scale, best["_e"], ref)
                    q_tokens = self.ocr.read(rect)
                    for r in cands:
                        r["text"] = compare(q_tokens, r["_e"].profile)
                        if r["text"]["status"] == "mismatch":
                            r["image_level"] = r["level"]
                            r["level"] = {"found": "maybe", "maybe": "weak"}.get(r["level"], r["level"])
                except Exception as exc:  # noqa: BLE001 - OCR 실패해도 그림 대조 결과는 돌려준다
                    text_note = f"글자 비교 실패: {exc}"
        for r in results:
            r.pop("_e", None)
            r.pop("_H", None)

        results.sort(key=lambda r: (not r["exact"], LEVEL_RANK[r["level"]], -r["inliers"]))
        results = results[:top]

        if results and results[0]["level"] == "found":
            verdict = "found"
        elif results and results[0]["level"] == "maybe":
            verdict = "maybe"
        elif len(q.pts) < MIN_FEATURES:
            verdict = "blurry"
        else:
            verdict = "none"
        out = {
            "verdict": verdict,
            "results": results,
            "query_features": int(len(q.pts)),
            "indexed": len(self.entries),
            "ocr": self.ocr_on,
            "elapsed_ms": int((time.time() - t0) * 1000),
        }
        if text_note:
            out["text_note"] = text_note
        return out
