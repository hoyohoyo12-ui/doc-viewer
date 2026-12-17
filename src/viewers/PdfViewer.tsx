import { useEffect, useRef, useState } from 'react';
// 구형 iOS 사파리·카톡 브라우저 호환을 위해 legacy 빌드 사용
import * as pdfjs from 'pdfjs-dist/legacy/build/pdf.mjs';
import type { PDFDocumentProxy } from 'pdfjs-dist';
import workerUrl from 'pdfjs-dist/legacy/build/pdf.worker.min.mjs?url';

pdfjs.GlobalWorkerOptions.workerSrc = workerUrl;
const BASE = import.meta.env.BASE_URL;

interface Props {
  file: File;
  zoom: number;
  onPages?: (n: number) => void;
}

export default function PdfViewer({ file, zoom, onPages }: Props) {
  const [doc, setDoc] = useState<PDFDocumentProxy | null>(null);
  const [sizes, setSizes] = useState<{ w: number; h: number }[]>([]);
  const [error, setError] = useState('');
  const [needPw, setNeedPw] = useState<((pw: string) => void) | null>(null);

  useEffect(() => {
    let cancelled = false;
    let loadingTask: { destroy: () => Promise<void> } | null = null;
    (async () => {
      try {
        const data = new Uint8Array(await file.arrayBuffer());
        const task = pdfjs.getDocument({
          data,
          cMapUrl: `${BASE}pdfjs/cmaps/`, // 한글 CID 폰트 PDF에 필요
          cMapPacked: true,
          standardFontDataUrl: `${BASE}pdfjs/standard_fonts/`,
        });
        loadingTask = task;
        task.onPassword = (update: (pw: string) => void) => {
          if (!cancelled) setNeedPw(() => update);
        };
        const d = await task.promise;
        if (cancelled) return;
        setNeedPw(null);
        const first = await d.getPage(1);
        const vp = first.getViewport({ scale: 1 });
        // 우선 1페이지 크기로 자리만 잡고, 실제 크기는 렌더 때 보정
        setSizes(Array.from({ length: d.numPages }, () => ({ w: vp.width, h: vp.height })));
        setDoc(d);
        onPages?.(d.numPages);
      } catch (e) {
        if (!cancelled) setError(e instanceof Error ? e.message : String(e));
      }
    })();
    return () => {
      cancelled = true;
      loadingTask?.destroy();
    };
  }, [file, onPages]);

  if (error) return <div className="msg error">PDF를 열 수 없습니다: {error}</div>;
  if (needPw)
    return (
      <form
        className="msg"
        onSubmit={(e) => {
          e.preventDefault();
          const pw = (e.currentTarget.elements.namedItem('pw') as HTMLInputElement).value;
          needPw(pw);
        }}
      >
        <p>암호가 걸린 PDF입니다.</p>
        <input name="pw" type="password" placeholder="비밀번호" autoFocus className="pw" />
        <button className="btn primary">열기</button>
      </form>
    );
  if (!doc) return <div className="msg">불러오는 중…</div>;

  return (
    <div className="pdf-pages">
      {sizes.map((s, i) => (
        <PdfPage key={i} doc={doc} index={i + 1} zoom={zoom} est={s} />
      ))}
    </div>
  );
}

function PdfPage({ doc, index, zoom, est }: { doc: PDFDocumentProxy; index: number; zoom: number; est: { w: number; h: number } }) {
  const holder = useRef<HTMLDivElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const [visible, setVisible] = useState(false);
  const [size, setSize] = useState(est);
  const [failed, setFailed] = useState('');
  const [links, setLinks] = useState<PageLink[] | null>(null);

  // 화면 근처에 왔을 때만 그린다 (수백 페이지 PDF도 가볍게)
  useEffect(() => {
    const el = holder.current;
    if (!el) return;
    const io = new IntersectionObserver(([e]) => setVisible(e.isIntersecting), { rootMargin: '800px 0px' });
    io.observe(el);
    return () => io.disconnect();
  }, []);

  useEffect(() => {
    if (!visible) return;
    let cancelled = false;
    let task: { cancel: () => void; promise: Promise<void> } | null = null;
    (async () => {
      const page = await doc.getPage(index);
      if (cancelled) return;
      const base = page.getViewport({ scale: 1 });
      setSize({ w: base.width, h: base.height });
      if (links === null) readLinks(page, base).then((l) => !cancelled && setLinks(l)).catch(() => setLinks([]));
      const avail = Math.min(window.innerWidth - 16, 1000);
      const cssScale = (avail / base.width) * zoom;
      let dpr = Math.min(window.devicePixelRatio || 1, 3);
      // 캔버스 1장 크기 제한(아이폰은 메모리 한도가 빠듯함). 확대해도 글자가 선명하도록 넉넉히.
      const isIOS = /iPhone|iPad|iPod/.test(navigator.userAgent) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
      const MAX_PIXELS = isIOS ? 8_000_000 : 16_000_000;
      const px = base.width * cssScale * dpr * base.height * cssScale * dpr;
      if (px > MAX_PIXELS) dpr *= Math.sqrt(MAX_PIXELS / px);
      const vp = page.getViewport({ scale: cssScale * dpr });
      const canvas = canvasRef.current;
      if (!canvas) return;
      canvas.width = Math.floor(vp.width);
      canvas.height = Math.floor(vp.height);
      task = page.render({ canvas, viewport: vp });
      try {
        await task.promise;
        setFailed('');
      } catch (e) {
        const err = e as { name?: string; message?: string };
        if (!cancelled && err?.name !== 'RenderingCancelledException') setFailed(err?.message ?? String(e));
      }
    })().catch((e) => !cancelled && setFailed(e instanceof Error ? e.message : String(e)));
    return () => {
      cancelled = true;
      task?.cancel();
    };
  }, [visible, doc, index, zoom]);

  const avail = Math.min(window.innerWidth - 16, 1000);
  const w = avail * zoom;
  const h = (w * size.h) / size.w;
  return (
    <div ref={holder} className="page" style={{ width: w, height: h }} data-page={index}>
      {visible && <canvas ref={canvasRef} style={{ width: w, height: h }} />}
      {links?.map((l, i) => (
        <a
          key={i}
          className="pdf-link"
          style={{ left: `${l.x * 100}%`, top: `${l.y * 100}%`, width: `${l.w * 100}%`, height: `${l.h * 100}%` }}
          href={l.url ?? '#'}
          target={l.url ? '_blank' : undefined}
          rel="noopener noreferrer"
          title={l.url ?? '문서 안 다른 쪽으로 이동'}
          onClick={(e) => {
            if (l.url) return; // 웹주소·메일·전화: 브라우저가 연다
            e.preventDefault();
            goToDest(doc, l.dest);
          }}
        />
      ))}
      {failed && <span className="page-err">{index}쪽 표시 오류: {failed}</span>}
      <span className="page-no">{index}</span>
    </div>
  );
}

// ───────── PDF 안의 링크 ─────────
interface PageLink {
  x: number; // 페이지 대비 비율(0~1) → 확대해도 위치가 그대로 맞음
  y: number;
  w: number;
  h: number;
  url?: string; // 외부 링크
  dest?: unknown; // 문서 안 이동 위치
}

const SAFE_URL = /^(https?:|mailto:|tel:)/i; // javascript: 같은 위험한 주소는 무시

async function readLinks(
  page: Awaited<ReturnType<PDFDocumentProxy['getPage']>>,
  base: ReturnType<Awaited<ReturnType<PDFDocumentProxy['getPage']>>['getViewport']>,
): Promise<PageLink[]> {
  const annots = (await page.getAnnotations({ intent: 'display' })) as Array<{
    subtype?: string;
    rect?: number[];
    url?: string;
    unsafeUrl?: string;
    dest?: unknown;
  }>;
  const out: PageLink[] = [];
  for (const a of annots) {
    if (a.subtype !== 'Link' || !a.rect) continue;
    const url = a.url ?? a.unsafeUrl;
    const external = url && SAFE_URL.test(url) ? url : undefined;
    if (!external && a.dest == null) continue;
    const [x1, y1] = base.convertToViewportPoint(a.rect[0], a.rect[1]) as number[];
    const [x2, y2] = base.convertToViewportPoint(a.rect[2], a.rect[3]) as number[];
    const left = Math.min(x1, x2);
    const top = Math.min(y1, y2);
    out.push({
      x: left / base.width,
      y: top / base.height,
      w: Math.abs(x2 - x1) / base.width,
      h: Math.abs(y2 - y1) / base.height,
      url: external,
      dest: external ? undefined : a.dest,
    });
  }
  return out;
}

async function goToDest(doc: PDFDocumentProxy, dest: unknown) {
  try {
    const explicit = typeof dest === 'string' ? await doc.getDestination(dest) : (dest as unknown[]);
    if (!Array.isArray(explicit) || explicit[0] == null) return;
    const ref = explicit[0];
    const pageIndex =
      typeof ref === 'number' ? ref : await doc.getPageIndex(ref as Parameters<PDFDocumentProxy['getPageIndex']>[0]);
    document.querySelector(`.page[data-page="${pageIndex + 1}"]`)?.scrollIntoView({ block: 'start' });
  } catch (e) {
    console.warn('PDF 링크 이동 실패', dest, e); // 이동할 곳을 못 찾으면 무시
  }
}
