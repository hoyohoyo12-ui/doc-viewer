"""자체 테스트: 합성 지도 이미지로 색인·검색이 정상인지 확인한다. (python selftest.py)"""
import os, tempfile
import cv2, numpy as np
from core import Index
from ocr import Ocr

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

    # ---- OCR 보조 비교: 배경은 같고 '노선 라벨의 거리(숫자)'만 다른 두 문서를 구분하는가
    ocr = Ocr()
    if not ocr.available:
        print("OCR 보조 비교 -> SKIP (Tesseract 미설치:", ocr.reason + ")")
        raise SystemExit(0 if ok else 1)

    def labeled(nums):
        im = fake_map(5)
        for k, (x, y) in enumerate([(300, 250), (1150, 600), (600, 1100)]):
            cv2.rectangle(im, (x, y), (x + 420, y + 70), (32, 18, 122), -1)             # 자주색 머리띠
            cv2.putText(im, f"ROUTE {k + 1}", (x + 25, y + 50), cv2.FONT_HERSHEY_SIMPLEX, 1.4, (255, 255, 255), 3)
            cv2.rectangle(im, (x, y + 70), (x + 420, y + 140), (255, 255, 255), -1)      # 흰 칸
            cv2.putText(im, f"L={nums[k]}km", (x + 40, y + 120), cv2.FONT_HERSHEY_SIMPLEX, 1.5, (20, 20, 20), 3)
        return im
    d2 = os.path.join(d, "ocr"); os.makedirs(d2)
    cv2.imencode(".png", labeled(["2.79", "7.02", "5.59"]))[1].tofile(os.path.join(d2, "A.png"))
    cv2.imencode(".png", labeled(["3.41", "8.76", "6.13"]))[1].tofile(os.path.join(d2, "B.png"))
    ix2 = Index(os.path.join(d, "o.db"), [d2], ocr); ix2.scan()
    r = ix2.search(shoot(labeled(["2.79", "7.02", "5.59"])))
    lv = {os.path.basename(x["path"]): x["level"] for x in r["results"]}
    good = lv.get("A.png") == "found" and lv.get("B.png") == "maybe"      # B는 그림은 같지만 글자가 달라 강등
    print("글자 비교 ->", lv, "OK" if good else "FAIL"); ok &= good
    raise SystemExit(0 if ok else 1)
