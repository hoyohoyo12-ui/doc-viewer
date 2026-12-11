"""자체 테스트: 합성 지도 이미지로 색인·검색이 정상인지 확인한다. (python selftest.py)"""
import os, tempfile
import cv2, numpy as np
from core import Index

def fake_map(seed):
    r = np.random.default_rng(seed)
    im = np.full((1400, 2000, 3), (225, 235, 240), np.uint8)
    for _ in range(260):
        pts = np.cumsum(r.integers(-90, 90, (r.integers(4, 12), 2)), 0) + r.integers(0, 2000, 2)
        cv2.polylines(im, [pts.astype(np.int32)], False, (90, 170, 230), int(r.integers(2, 6)))
    for _ in range(40):
        cv2.putText(im, f"Zone{int(r.integers(10,99))}", tuple(int(v) for v in r.integers(50, 1800, 2)),
                    cv2.FONT_HERSHEY_SIMPLEX, 1.2, (60, 60, 60), 2)
    return im

def shoot(im):
    """비스듬히 + 어둡게 + 흐리게 + 압축 = 폰으로 인쇄물을 찍은 상태 흉내"""
    h, w = im.shape[:2]
    M = cv2.getPerspectiveTransform(np.float32([[0,0],[w,0],[w,h],[0,h]]),
                                    np.float32([[90,60],[w-40,10],[w-70,h-50],[30,h-80]]))
    o = cv2.warpPerspective(im, M, (w, h), borderValue=(170, 170, 170))
    o = (255 * ((o / 255.0) ** 1.6)).astype(np.uint8)
    o = cv2.GaussianBlur(o, (0, 0), 1.3)
    return cv2.imencode(".jpg", cv2.resize(o, (1500, 1050)), [cv2.IMWRITE_JPEG_QUALITY, 55])[1].tobytes()

with tempfile.TemporaryDirectory() as d:
    share = os.path.join(d, "공유 폴더"); os.makedirs(share)
    for s in (1, 2, 3):
        cv2.imencode(".png", fake_map(s))[1].tofile(os.path.join(share, f"지도_{s}.png"))
    ix = Index(os.path.join(d, "t.db"), [share]); ix.scan()
    ok = True
    r = ix.search(shoot(fake_map(2)));  hit = r["results"][0] if r["results"] else None
    good = r["verdict"] == "found" and hit and hit["path"].endswith("지도_2.png")
    print("있는 사진 ->", r["verdict"], hit and hit["inliers"], "OK" if good else "FAIL"); ok &= bool(good)
    r = ix.search(shoot(fake_map(99)))
    good = r["verdict"] == "none"
    print("없는 사진 ->", r["verdict"], "OK" if good else "FAIL"); ok &= good
    raise SystemExit(0 if ok else 1)
