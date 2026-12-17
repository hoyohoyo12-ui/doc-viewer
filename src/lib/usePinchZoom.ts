import { useEffect, useRef } from 'react';

export const MIN_ZOOM = 0.5;
export const MAX_ZOOM = 5;
const clamp = (z: number) => Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, +z.toFixed(2)));

/**
 * 두 손가락 벌리기(핀치) / 두 번 톡톡(더블탭)으로 확대·축소.
 * - 손가락을 움직이는 동안은 CSS로 즉시 늘려 보여주고(빠름),
 * - 손을 떼면 실제 배율로 다시 선명하게 그린다.
 * - 손가락 사이 지점이 그대로 화면의 같은 자리에 오도록 스크롤을 맞춘다.
 */
export function usePinchZoom(
  scroller: React.RefObject<HTMLElement | null>,
  zoom: number,
  setZoom: (z: number) => void,
  active: unknown, // 문서가 열릴 때마다 다시 연결하기 위한 값(열린 파일)
) {
  const zoomRef = useRef(zoom);
  zoomRef.current = zoom;
  const pending = useRef<{ k: number; cx: number; cy: number; x0: number; y0: number; top: number } | null>(null);

  // 배율이 바뀌어 다시 그려진 직후, 손가락 위치 기준으로 스크롤 보정
  useEffect(() => {
    const p = pending.current;
    const el = scroller.current;
    if (!p || !el) return;
    pending.current = null;
    requestAnimationFrame(() => {
      el.scrollLeft = (p.x0 + p.cx) * p.k - p.cx;
      window.scrollTo({ top: p.top + (p.y0 + p.cy - p.top) * p.k - p.cy });
    });
  }, [zoom, scroller]);

  useEffect(() => {
    const el = scroller.current;
    if (!el) return;
    let startDist = 0;
    let scale = 1;
    let mid = { x: 0, y: 0 };
    let content: HTMLElement | null = null;
    let lastTap = 0;
    let lastPos = { x: 0, y: 0 };

    const dist = (t: TouchList) => Math.hypot(t[0].clientX - t[1].clientX, t[0].clientY - t[1].clientY);

    const commit = (k: number, cx: number, cy: number) => {
      const next = clamp(zoomRef.current * k);
      const realK = next / zoomRef.current;
      if (Math.abs(realK - 1) < 0.01) return;
      // 화면 좌표(cx, cy)에 있던 문서 지점이 그대로 그 자리에 오도록 기억
      const rect = el.getBoundingClientRect();
      pending.current = {
        k: realK,
        cx: cx - rect.left,
        cy,
        x0: el.scrollLeft,
        y0: window.scrollY,
        top: rect.top + window.scrollY, // 문서 영역 시작 위치(페이지 기준)
      };
      setZoom(next);
    };

    const onStart = (e: TouchEvent) => {
      if (e.touches.length === 2) {
        startDist = dist(e.touches);
        scale = 1;
        mid = {
          x: (e.touches[0].clientX + e.touches[1].clientX) / 2,
          y: (e.touches[0].clientY + e.touches[1].clientY) / 2,
        };
        content = el.firstElementChild as HTMLElement | null;
        if (content) {
          const r = content.getBoundingClientRect();
          content.style.transformOrigin = `${mid.x - r.left}px ${mid.y - r.top}px`;
          content.style.willChange = 'transform';
        }
      } else if (e.touches.length === 1) {
        // 더블탭: 100% ↔ 250%
        const now = Date.now();
        const t0 = e.touches[0];
        // 링크를 누른 경우는 확대하지 않음 (링크가 열려야 함)
        if ((e.target as Element | null)?.closest?.('a')) {
          lastTap = 0;
          return;
        }
        const near = Math.hypot(t0.clientX - lastPos.x, t0.clientY - lastPos.y) < 40; // 같은 자리를 두 번
        lastPos = { x: t0.clientX, y: t0.clientY };
        if (now - lastTap < 300 && near) {
          e.preventDefault();
          const t = e.touches[0];
          const target = zoomRef.current > 1.1 ? 1 : 2.5;
          commit(target / zoomRef.current, t.clientX, t.clientY);
          lastTap = 0;
        } else lastTap = now;
      }
    };

    const onMove = (e: TouchEvent) => {
      if (e.touches.length !== 2 || !startDist) return;
      e.preventDefault(); // 브라우저 전체 화면 확대 대신 문서만 확대
      const z = zoomRef.current;
      scale = Math.min(MAX_ZOOM / z, Math.max(MIN_ZOOM / z, dist(e.touches) / startDist));
      if (content) content.style.transform = `scale(${scale})`;
    };

    const onEnd = (e: TouchEvent) => {
      if (!startDist || e.touches.length > 0) return;
      startDist = 0;
      if (content) {
        content.style.transform = '';
        content.style.transformOrigin = '';
        content.style.willChange = '';
      }
      commit(scale, mid.x, mid.y);
    };

    el.addEventListener('touchstart', onStart, { passive: false });
    el.addEventListener('touchmove', onMove, { passive: false });
    el.addEventListener('touchend', onEnd);
    el.addEventListener('touchcancel', onEnd);

    // PC: Ctrl + 마우스 휠로 확대·축소
    const onWheel = (e: WheelEvent) => {
      if (!e.ctrlKey) return;
      e.preventDefault();
      commit(e.deltaY < 0 ? 1.15 : 1 / 1.15, e.clientX, e.clientY);
    };
    el.addEventListener('wheel', onWheel, { passive: false });

    return () => {
      el.removeEventListener('touchstart', onStart);
      el.removeEventListener('touchmove', onMove);
      el.removeEventListener('touchend', onEnd);
      el.removeEventListener('touchcancel', onEnd);
      el.removeEventListener('wheel', onWheel);
    };
  }, [scroller, setZoom, active]);
}
