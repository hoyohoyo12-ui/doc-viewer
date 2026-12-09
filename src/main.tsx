import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import './index.css'
import App from './App.tsx'
import { isNative } from './lib/native'

// 크롬의 '앱 설치' 창 이벤트는 화면이 뜨기 전에 올 수 있어 미리 받아둔다
window.addEventListener('beforeinstallprompt', (e) => {
  e.preventDefault()
  window.__installPrompt = e as never
  window.dispatchEvent(new Event('installpromptready'))
})

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <App />
  </StrictMode>,
)

// 웹(설치형 PWA)일 때만 오프라인용 서비스워커 등록. 안드로이드 앱은 파일이 앱 안에 들어있어 불필요.
if (!isNative && 'serviceWorker' in navigator) {
  import('virtual:pwa-register').then(({ registerSW }) => registerSW({ immediate: true }))
}
