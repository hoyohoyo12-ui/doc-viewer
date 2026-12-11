"""글자 인식(OCR) 보조 비교.

그림(배경 지도)이 같아도 '표시된 노선/거리'가 다른 문서를 구분하기 위한 보조 수단.
Tesseract(오프라인, 무료)를 사용한다. 설치돼 있지 않으면 OCR 없이 기존 방식으로 동작한다.

읽는 방법
  1) 이미지 전체를 한 번 읽는다(지명 등 일반 글자).
  2) 진하고 채도 높은 색의 '라벨 상자'(예: 붉은 노선 표지)를 색으로 찾아 잘라내 3배 확대 후 따로 읽는다.
     작은 글자는 전체 이미지에서는 놓치지만 이렇게 하면 잘 읽힌다.
  3) 한글은 글자 하나씩 따로 읽히는 일이 많아서, 같은 줄의 글자를 이어 붙여 단어를 복원한다.

비교 방법(compare)
  질의 사진에서 믿을 만하게 읽힌 '숫자(2.79 같은 소수)'와 '한글 단어'가 후보 문서에도 있는지 확인한다.
  - 한 번 읽은 결과는 신뢰도가 들쭉날쭉하므로, 라벨 영역은 전처리를 달리해 여러 번 읽고
    '신뢰도 75 이상' 이거나 '서로 다른 읽기 2회 이상에서 같은 값' 일 때만 증거로 인정한다.
  - 한글은 라벨 영역에서 읽은 것을 주 증거로 쓴다. 배경 지도 지명의 오인식이 진짜 문서를 강등하지 않도록
    이미지 전체에서 읽은 한글은 아주 높은 신뢰도(85)일 때만, 아주 작은 가중치로 반영한다.
  - 후보 문서에 없는 증거의 가중치 합이 기준 이상이면 '글자 불일치'. 숫자는 구분력이 커서 가중치가 크다.
"""
from __future__ import annotations

import os
import re
import shutil
import unicodedata
from dataclasses import dataclass, field
from difflib import SequenceMatcher

import cv2
import numpy as np

try:
    import pytesseract
except ImportError:  # pragma: no cover
    pytesseract = None

OCR_VERSION = 2          # OCR 방식을 바꾸면 올려서 색인된 글자를 다시 읽게 한다
OCR_LONG_SIDE = 2400     # OCR 전에 맞추는 긴 변 크기(px). 원본 색인과 질의 사진을 같은 크기로 비교
LABEL_ZOOM = 3           # 라벨 상자 확대 배율
MAX_LABELS = 8           # 사진 1장에서 따로 읽을 라벨 상자 최대 개수

DOC_MIN_CONF = 30        # 원본 문서: 느슨하게 많이 저장(있는 글자를 놓치지 않기 위해)
SURE_CONF = 75           # 질의 사진: 이 신뢰도 이상이면 1회 읽기만으로도 증거
AGREE_CONF = 50          # 질의 사진: 서로 다른 읽기 2회 이상 일치하면 이 신뢰도 이상도 증거
GLOBAL_HAN_CONF = 85     # 이미지 전체에서 읽은 한글은 이 신뢰도 이상만 증거
W_NUM = 2.0              # 후보 문서에 없는 숫자 1개의 가중치
W_HAN_LABEL = 0.5        # 후보 문서에 없는 라벨 속 한글 단어 1개의 가중치
W_HAN_GLOBAL = 0.15      # 후보 문서에 없는, 이미지 전체에서 읽은 한글 단어 1개의 가중치
MISMATCH_SCORE = 2.0     # 불일치 가중치 합이 이 값 이상이면 '글자 불일치'
MIN_EVIDENCE = 1.5       # 증거 가중치 합이 이보다 작으면 판단 보류(예: 라벨이 안 찍힌 부분 사진)

WIN_PATHS = [
    r"C:\Program Files\Tesseract-OCR\tesseract.exe",
    r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
]

_KEEP = re.compile(r"[^0-9a-z가-힣.~=:+\-]")
HANGUL_RUN = re.compile(r"[가-힣]{2,}")
NUMBER = re.compile(r"(?<!\d)\d{1,3}\.\d{2,3}(?!\d)")   # 소수 2자리 이상만(중간에 잘린 8.7 방지)


def norm(s: str) -> str:
    """OCR 토큰 정규화: 전각/반각 통일, 소문자, 숫자 사이 쉼표는 소수점으로, 잡문자 제거."""
    s = unicodedata.normalize("NFKC", s).lower()
    s = s.replace("∼", "~").replace("〜", "~")
    s = re.sub(r"(?<=\d),(?=\d)", ".", s)
    return _KEEP.sub("", s).strip(".-=:~+")


# ------------------------------------------------------------------ 비교 쪽

@dataclass
class TextProfile:
    """후보 문서의 글자 요약(비교용)."""
    runs: set[str] = field(default_factory=set)      # 한글 단어들
    han_joined: str = ""                              # 한글 단어를 이어 붙인 문자열(부분 문자열 검사용)
    nums: set[str] = field(default_factory=set)       # 소수 숫자들


def build_profile(text: str | None) -> TextProfile | None:
    if text is None:
        return None
    runs, nums = set(), set()
    for tok in text.split():
        runs.update(HANGUL_RUN.findall(tok))
        nums.update(NUMBER.findall(tok))
    return TextProfile(runs, "".join(sorted(runs)), nums)


def _han_in(run: str, prof: TextProfile) -> bool:
    """한글 단어가 후보 문서에 있는지. OCR의 한 글자 오인식(고서->고셔)과 군더더기 글자(오수->오수삐)는 같은 단어로 본다."""
    if run in prof.runs or run in prof.han_joined:
        return True
    for r in prof.runs:
        if len(r) == len(run):
            if sum(a != b for a, b in zip(r, run)) <= 1:
                return True
        elif abs(len(r) - len(run)) == 1 and (r in run or run in r):
            return True
        elif abs(len(r) - len(run)) <= 1 and SequenceMatcher(None, run, r).ratio() >= 0.66:
            return True
    return False


def _accepted(confs: list[float], sure: float = SURE_CONF) -> bool:
    return max(confs) >= sure or (len(confs) >= 2 and max(confs) >= AGREE_CONF)


def compare(q_tokens: list[tuple], prof: TextProfile | None) -> dict:
    """질의 사진 토큰 vs 후보 문서. status: ok / mismatch / na(판단 보류).

    q_tokens: [(정규화 토큰, 신뢰도, 출처 'g'(이미지 전체)/'l'(라벨), 읽기 번호)]
    """
    if prof is None:
        return {"status": "na", "evidence": 0.0, "unmatched": [], "score": 0.0}
    reads: dict[tuple[str, str], dict[int, float]] = {}     # 항목 -> {읽기 번호: 최고 신뢰도}
    for tok, conf, src, pass_id in q_tokens:
        found = [("num", n) for n in NUMBER.findall(tok)]
        found += [("han_l" if src == "l" else "han_g", r) for r in HANGUL_RUN.findall(tok)]
        for key in found:
            d = reads.setdefault(key, {})
            d[pass_id] = max(conf, d.get(pass_id, 0.0))
    items: list[tuple[str, str, float]] = []                # (종류, 값, 가중치)
    for (kind, val), per_pass in reads.items():
        confs = list(per_pass.values())
        if kind == "num" and _accepted(confs):
            items.append((kind, val, W_NUM))
        elif kind == "han_l" and _accepted(confs):
            items.append((kind, val, W_HAN_LABEL))
        elif kind == "han_g" and max(confs) >= GLOBAL_HAN_CONF and ("han_l", val) not in reads:
            items.append((kind, val, W_HAN_GLOBAL))
    evidence = sum(w for *_, w in items)
    if evidence < MIN_EVIDENCE:
        return {"status": "na", "evidence": round(evidence, 2), "unmatched": [], "score": 0.0}
    unmatched, score = [], 0.0
    for kind, val, w in items:
        missing = (val not in prof.nums) if kind == "num" else (not _han_in(val, prof))
        if missing:
            unmatched.append(val)
            score += w
    status = "mismatch" if score >= MISMATCH_SCORE else "ok"
    return {"status": status, "evidence": round(evidence, 2), "unmatched": unmatched[:8], "score": round(score, 2)}


# ------------------------------------------------------------------ 읽는 쪽

class Ocr:
    def __init__(self, cmd: str | None = None, lang: str = "kor+eng"):
        self.available = False
        self.reason = ""
        self.lang = lang
        if pytesseract is None:
            self.reason = "pytesseract 라이브러리가 없습니다 (pip install pytesseract)"
            return
        path = cmd or shutil.which("tesseract") or next((p for p in WIN_PATHS if os.path.isfile(p)), None)
        if not path:
            self.reason = "Tesseract 프로그램을 찾을 수 없습니다 (README의 설치 안내 참고)"
            return
        pytesseract.pytesseract.tesseract_cmd = path
        try:
            langs = pytesseract.get_languages(config="")
        except Exception as exc:  # noqa: BLE001
            self.reason = f"Tesseract 실행 실패: {exc}"
            return
        if "kor" not in langs:
            self.lang = "eng"
            self.reason = "한글 언어 데이터(kor)가 없어 영문/숫자만 비교합니다"
        self.available = True

    # --- 낮은 수준
    def _run(self, img: np.ndarray, psm: int) -> list[tuple[str, float]]:
        d = pytesseract.image_to_data(img, lang=self.lang, config=f"--psm {psm}",
                                      output_type=pytesseract.Output.DICT)
        out: list[tuple[str, float]] = []
        lines: dict[tuple, list] = {}
        for i, w in enumerate(d["text"]):
            w = w.strip()
            try:
                conf = float(d["conf"][i])
            except (TypeError, ValueError):
                continue
            if not w or conf < 0:
                continue
            out.append((w, conf))
            key = (d["block_num"][i], d["par_num"][i], d["line_num"][i])
            lines.setdefault(key, []).append((d["left"][i], w, conf))
        for items in lines.values():      # 같은 줄 이어 붙이기(한글 '동','상' -> '동상')
            if len(items) > 1:
                items.sort()
                out.append(("".join(w for _, w, _ in items), sum(c for *_, c in items) / len(items)))
        return out

    @staticmethod
    def _fit(bgr: np.ndarray) -> np.ndarray:
        h, w = bgr.shape[:2]
        s = OCR_LONG_SIDE / max(h, w)
        if abs(s - 1) < 0.02:
            return bgr
        return cv2.resize(bgr, None, fx=s, fy=s, interpolation=cv2.INTER_CUBIC if s > 1 else cv2.INTER_AREA)

    @staticmethod
    def _label_boxes(bgr: np.ndarray) -> list[tuple[int, int, int, int]]:
        """진하고 채도 높은 색의 큰 덩어리(라벨 상자) 위치를 찾는다."""
        h, w = bgr.shape[:2]
        hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
        v = hsv[..., 2].astype(np.float32)
        # 사진이 어두워도 같은 기준이 되도록 '밝기 배율'만 맞춘다(기준점을 빼면 어두운 자주색 라벨이 0으로 눌린다)
        gain = min(2.0, 255.0 / max(float(np.percentile(v, 98)), 1.0))
        hsv[..., 2] = np.clip(v * gain, 0, 255).astype(np.uint8)
        mask = ((hsv[..., 1] > 110) & (hsv[..., 2] > 20) & (hsv[..., 2] < 150)).astype(np.uint8) * 255
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))
        cnts, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        min_area = 0.0008 * h * w
        boxes = [b for b in (cv2.boundingRect(c) for c in cnts if cv2.contourArea(c) > min_area)
                 if b[2] >= 60 and b[3] <= 3 * b[2]]       # 사진 가장자리의 가늘고 긴 띠 등은 제외
        boxes.sort(key=lambda b: -b[2] * b[3])
        return boxes[:MAX_LABELS]

    # --- 공개
    def read(self, bgr: np.ndarray) -> list[tuple[str, float, str, int]]:
        """사진 1장 -> [(정규화 토큰, 신뢰도, 출처 'g'/'l', 읽기 번호)]"""
        img = self._fit(bgr)
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        raw: list[tuple[str, float, str, int]] = []
        pass_id = 0

        def add(tokens, src):
            nonlocal pass_id
            pass_id += 1
            raw.extend((w, c, src, pass_id) for w, c in tokens)

        add(self._run(gray, 11), "g")
        H, W = gray.shape
        clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(4, 4))
        for x, y, bw, bh in self._label_boxes(img):
            # 라벨은 자주색 머리띠 + 아래 흰 칸(거리 표기)으로 이뤄져서, 아래쪽 여백을 넉넉히 준다
            x0, x1 = max(0, x - int(bw * 0.15)), min(W, x + bw + int(bw * 0.15))
            y0, y1 = max(0, y - int(bh * 0.25)), min(H, y + bh + int(bh * 1.5))
            crop = cv2.resize(gray[y0:y1, x0:x1], None, fx=LABEL_ZOOM, fy=LABEL_ZOOM,
                              interpolation=cv2.INTER_CUBIC)
            enh = clahe.apply(crop)
            otsu = cv2.threshold(cv2.GaussianBlur(crop, (0, 0), 1.0), 0, 255,
                                 cv2.THRESH_BINARY | cv2.THRESH_OTSU)[1]
            # 전처리를 달리한 여러 번의 읽기: 단독 읽기는 불안정해도 일치하는 값은 믿을 만하다
            for variant, psm in ((crop, 6), (enh, 6), (otsu, 6), (enh, 11)):
                add(self._run(variant, psm), "l")
        out = []
        for w, c, src, pid in raw:
            n = norm(w)
            if n:
                out.append((n, c, src, pid))
        return out

    def doc_text(self, bgr: np.ndarray) -> str:
        """원본 문서의 글자를 색인 저장용 문자열로(공백 구분, 중복 제거)."""
        seen: dict[str, None] = {}
        for n, c, _src, _pid in self.read(bgr):
            if c >= DOC_MIN_CONF and len(n) >= 2:
                seen[n] = None
        return " ".join(seen)
