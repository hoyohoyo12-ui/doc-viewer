import { useEffect, useState } from 'react';
import { isNative } from './lib/native';

/**
 * 홈 화면 '앱 설치' 안내.
 * - 카톡·네이버 등 앱 안의 브라우저: 설치가 불가능 → 크롬/사파리로 여는 버튼
 * - 안드로이드 크롬: 설치 버튼 (브라우저의 설치 창을 직접 띄움)
 * - 아이폰 사파리: '공유 → 홈 화면에 추가' 안내
 * - 이미 설치해서 앱으로 실행 중이면 아무것도 안 보임
 */
interface InstallPromptEvent extends Event {
  prompt: () => Promise<void>;
  userChoice: Promise<{ outcome: 'accepted' | 'dismissed' }>;
}
declare global {
  interface Window {
    __installPrompt?: InstallPromptEvent | null;
  }
}

const ua = navigator.userAgent;
const isIOS = /iPhone|iPad|iPod/.test(ua) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
const isAndroid = /Android/.test(ua);
const isKakao = /KAKAOTALK/i.test(ua);
const isInApp = isKakao || /NAVER\(inapp|Instagram|FBAN|FBAV|Line\/|DaumApps|everytimeApp|; wv\)/i.test(ua);
const isSamsung = /SamsungBrowser/i.test(ua);
const isStandalone = () =>
  window.matchMedia('(display-mode: standalone)').matches || (navigator as { standalone?: boolean }).standalone === true;

function openExternal() {
  const url = location.href;
  if (isKakao) {
    // 카카오톡 공식 스킴: 외부 기본 브라우저로 열기
    location.href = `kakaotalk://web/openExternal?url=${encodeURIComponent(url)}`;
  } else if (isAndroid) {
    location.href = `intent://${url.replace(/^https?:\/\//, '')}#Intent;scheme=https;package=com.android.chrome;end`;
  } else {
    navigator.clipboard?.writeText(url);
    alert('주소를 복사했어요. 사파리를 열고 주소창에 붙여넣어 주세요.');
  }
}

export default function InstallGuide() {
  const [prompt, setPrompt] = useState<InstallPromptEvent | null>(window.__installPrompt ?? null);
  const [installed, setInstalled] = useState(isNative || isStandalone());
  const [hidden, setHidden] = useState(() => {
    try {
      return localStorage.getItem('installGuideHidden') === '1';
    } catch {
      return false;
    }
  });

  useEffect(() => {
    const onPrompt = () => setPrompt(window.__installPrompt ?? null);
    const onInstalled = () => setInstalled(true);
    window.addEventListener('installpromptready', onPrompt);
    window.addEventListener('appinstalled', onInstalled);
    return () => {
      window.removeEventListener('installpromptready', onPrompt);
      window.removeEventListener('appinstalled', onInstalled);
    };
  }, []);

  if (installed) return null;

  // 1) 카톡 등 앱 안의 브라우저 → 설치 불가, 항상 표시(닫기 없음)
  if (isInApp)
    return (
      <div className="install warn">
        <strong>⚠️ {isKakao ? '카카오톡' : '앱'} 안에서는 앱 설치가 안 돼요</strong>
        <p>{isIOS ? '사파리로' : '크롬으로'} 열면 홈 화면에 설치할 수 있어요.</p>
        <button className="btn primary" onClick={openExternal}>
          {isIOS ? '사파리로 열기' : '크롬으로 열기'}
        </button>
        {isIOS && <small>안 열리면: 오른쪽 아래 ⋯ (또는 공유) → 'Safari로 열기'</small>}
      </div>
    );

  if (hidden) return null;
  const close = () => {
    setHidden(true);
    try {
      localStorage.setItem('installGuideHidden', '1');
    } catch {
      /* noop */
    }
  };

  // 2) 크롬 등: 설치 창을 바로 띄울 수 있음
  if (prompt)
    return (
      <div className="install">
        <button className="x" onClick={close} aria-label="닫기">×</button>
        <strong>📲 홈 화면에 앱으로 설치</strong>
        <p>설치하면 아이콘으로 바로 열리고, 카톡 '공유'에서도 문서뷰어를 고를 수 있어요.</p>
        <button
          className="btn primary"
          onClick={async () => {
            await prompt.prompt();
            const { outcome } = await prompt.userChoice;
            if (outcome === 'accepted') setInstalled(true);
            window.__installPrompt = null;
            setPrompt(null);
          }}
        >
          앱 설치하기
        </button>
      </div>
    );

  // 3) 설치 버튼을 못 띄우는 경우 → 메뉴 안내
  return (
    <div className="install">
      <button className="x" onClick={close} aria-label="닫기">×</button>
      <strong>📲 홈 화면에 앱으로 설치하는 법</strong>
      {isIOS ? (
        <p>
          아래쪽 <b>공유 버튼(□↑)</b> → <b>홈 화면에 추가</b>
        </p>
      ) : isSamsung ? (
        <p>
          아래쪽 <b>☰ 메뉴</b> → <b>현재 페이지 추가</b> → <b>홈 화면</b>
        </p>
      ) : (
        <p>
          오른쪽 위 <b>⋮ 메뉴</b> → <b>홈 화면에 추가</b> → <b>설치</b>
        </p>
      )}
    </div>
  );
}
