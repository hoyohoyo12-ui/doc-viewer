"""사진 대조 검색 - 핵심 모듈 (지문 생성 / 색인 / 매칭).

동작 원리
  1) 색인: 공유폴더의 사진마다 SIFT 특징점(= 사진의 '지문')을 뽑아 SQLite DB에 저장한다.
     원본 파일은 읽기만 하며 절대 수정하지 않는다.
  2) 검색: 업로드된 사진에서 같은 방식으로 특징점을 뽑아, 색인된 사진들과
     특징점끼리 짝을 맞춘다(비율 테스트 + RANSAC 호모그래피).
     비스듬히 찍은 사진(원근 왜곡), 밝기 차이, 일부만 찍힌 경우에도 매칭된다.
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


# ---------------------------------------------------------------- 이미지 처리

def decode_gray(data: bytes) -> np.ndarray | None:
    """바이트 -> 회색조 이미지. EXIF 회전은 OpenCV가 자동 적용한다."""
    arr = np.frombuffer(data, np.uint8)
    return cv2.imdecode(arr, cv2.IMREAD_GRAYSCALE)


def extract(gray: np.ndarray):
    """회색조 이미지 -> (pts, des, w, h). 특징점이 없으면 pts가 빈 배열."""
    h, w = gray.shape[:2]
    scale = MAX_SIDE / max(h, w)
    if scale < 1.0:
        gray = cv2.resize(gray, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)
    h, w = gray.shape[:2]
    # 조명 반사·그림자 완화(국소 대비 보정)
    gray = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(gray)
    sift = cv2.SIFT_create(nfeatures=N_FEATURES)
    kps, des = sift.detectAndCompute(gray, None)
    if des is None or len(kps) == 0:
        return np.zeros((0, 2), np.float32), np.zeros((0, 128), np.uint8), w, h
    pts = np.float32([k.pt for k in kps])
    des_u8 = np.clip(np.rint(des), 0, 255).astype(np.uint8)   # 저장 용량 1/4
    return pts, des_u8, w, h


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


def count_inliers(q_pts, q_des, qw, qh, e: Entry) -> int:
    """질의 사진과 색인 사진 1장 사이의 '일치 특징점 수'."""
    if len(q_pts) < 8 or len(e.pts) < 8:
        return 0
    bf = cv2.BFMatcher(cv2.NORM_L2)
    knn = bf.knnMatch(q_des.astype(np.float32), e.des, k=2)
    good = [m for m, n in (p for p in knn if len(p) == 2) if m.distance < RATIO * n.distance]
    if len(good) < 8:
        return 0
    src = q_pts[[m.queryIdx for m in good]].reshape(-1, 1, 2)
    dst = e.pts[[m.trainIdx for m in good]].reshape(-1, 1, 2)
    H, mask = cv2.findHomography(src, dst, cv2.RANSAC, RANSAC_THRESH)
    if H is None or mask is None:
        return 0
    if not _sane(H, qw, qh, e.w, e.h):
        return 0
    return int(mask.sum())


def level_of(inliers: int, exact: bool) -> str:
    if exact or inliers >= LEVEL_STRONG:
        return "found"
    if inliers >= LEVEL_WEAK:
        return "maybe"
    return "weak"


# ----------------------------------------------------------------- 색인 / DB

class Index:
    def __init__(self, db_path: str, folders: list[str]):
        self.db_path = db_path
        self.folders = [os.path.normpath(f) for f in folders]
        self._lock = threading.Lock()
        self._db = sqlite3.connect(db_path, check_same_thread=False)
        self._db.execute(
            """CREATE TABLE IF NOT EXISTS images(
                 id INTEGER PRIMARY KEY AUTOINCREMENT,
                 path TEXT UNIQUE NOT NULL,
                 mtime_ns INTEGER, size INTEGER, sha TEXT,
                 w INTEGER, h INTEGER, pts BLOB, des BLOB)"""
        )
        self._db.commit()
        self.entries: list[Entry] = []
        self.scan_state = {"running": False, "done": 0, "total": 0, "last": None, "errors": []}
        self._load()

    # --- 메모리 적재
    def _load(self):
        entries = []
        with self._lock:
            rows = self._db.execute("SELECT id,path,sha,w,h,pts,des FROM images").fetchall()
        for id_, path, sha, w, h, pts, des in rows:
            if pts is None or des is None:
                continue
            p = np.frombuffer(pts, np.float32).reshape(-1, 2)
            d = np.frombuffer(des, np.uint8).reshape(-1, 128).astype(np.float32)
            entries.append(Entry(id_, path, sha, w, h, p, d))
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
        added = updated = removed = 0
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
                known = {r[0]: (r[1], r[2]) for r in self._db.execute("SELECT path,mtime_ns,size FROM images")}

            for i, path in enumerate(found, 1):
                st["done"] = i
                try:
                    stt = os.stat(path)
                    prev = known.get(path)
                    if prev == (stt.st_mtime_ns, stt.st_size):
                        continue
                    data = np.fromfile(path, np.uint8).tobytes()   # 한글/UNC 경로도 안전
                    gray = decode_gray(data)
                    if gray is None:
                        raise ValueError("이미지로 읽을 수 없음")
                    pts, des, w, h = extract(gray)
                    sha = hashlib.sha256(data).hexdigest()
                    with self._lock:
                        self._db.execute(
                            """INSERT INTO images(path,mtime_ns,size,sha,w,h,pts,des) VALUES(?,?,?,?,?,?,?,?)
                               ON CONFLICT(path) DO UPDATE SET mtime_ns=excluded.mtime_ns,size=excluded.size,
                               sha=excluded.sha,w=excluded.w,h=excluded.h,pts=excluded.pts,des=excluded.des""",
                            (path, stt.st_mtime_ns, stt.st_size, sha, w, h, pts.tobytes(), des.tobytes()),
                        )
                        self._db.commit()
                    added += 0 if prev else 1
                    updated += 1 if prev else 0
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
        return {"added": added, "updated": updated, "removed": removed, "errors": len(st["errors"])}

    # --- 검색
    def search(self, data: bytes, top: int = 5) -> dict:
        t0 = time.time()
        gray = decode_gray(data)
        if gray is None:
            return {"verdict": "error", "message": "이미지를 읽을 수 없습니다.", "results": []}
        sha = hashlib.sha256(data).hexdigest()
        q_pts, q_des, qw, qh = extract(gray)

        results = []
        for e in self.entries:
            exact = e.sha == sha
            inl = count_inliers(q_pts, q_des, qw, qh, e) if len(q_pts) >= MIN_FEATURES or exact else 0
            if exact or inl >= LEVEL_SHOW:
                results.append({"id": e.id, "path": e.path, "inliers": inl,
                                "exact": exact, "level": level_of(inl, exact)})
        results.sort(key=lambda r: (not r["exact"], -r["inliers"]))
        results = results[:top]

        if results and results[0]["level"] == "found":
            verdict = "found"
        elif results and results[0]["level"] == "maybe":
            verdict = "maybe"
        elif len(q_pts) < MIN_FEATURES:
            verdict = "blurry"
        else:
            verdict = "none"
        return {
            "verdict": verdict,
            "results": results,
            "query_features": int(len(q_pts)),
            "indexed": len(self.entries),
            "elapsed_ms": int((time.time() - t0) * 1000),
        }
