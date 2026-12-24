import { useEffect, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { AdminPage } from './Admin.jsx'
import { BookingPage, MyPage } from './Client.jsx'
import { api, setSky } from './shared.jsx'
import '@fontsource-variable/onest'
import './style.css'

function App() {
  const [me, setMe] = useState() // undefined: загрузка, null: не авторизован
  const [error, setError] = useState('')
  useEffect(() => {
    api('GET', '/me').then(setMe, (e) => setError(e.message))
  }, [])

  const logout = () => api('POST', '/logout').then(() => setMe(null), (e) => setError(e.message))
  const slug = location.pathname.match(/^\/b\/([^/]+)/)?.[1]
  const Page = slug ? BookingPage : location.pathname === '/my' ? MyPage : AdminPage

  return (
    <>
      <header>
        <nav>
          <a href="/" aria-current={Page === AdminPage ? 'page' : undefined}>Для бизнеса</a>
          <a href="/my" aria-current={Page === MyPage ? 'page' : undefined}>Мои записи</a>
        </nav>
        {me && (
          <span className="who">
            {me.first_name} {me.last_name} <button className="link" onClick={logout}>Выйти</button>
          </span>
        )}
      </header>
      <main>
        {error && <p className="error" role="alert">{error}</p>}
        {me !== undefined && <Page me={me} setMe={setMe} slug={slug} />}
      </main>
      {Page === AdminPage && (
        <footer>
          <a href="https://docs.google.com/document/d/14LwyYhjMcn0_U4AUUocQ9sXx9K6HlNpLl5V1xIxYUgM/edit?tab=t.0#heading=h.bnfcl7l4b62t" target="_blank" rel="noreferrer">Техническое задание</a>
          <a href="https://github.com/zombieserv/ipanema-booking" target="_blank" rel="noreferrer">Исходный код на GitHub</a>
        </footer>
      )}
    </>
  )
}

setSky(new Date().getHours())
document.body.classList.toggle('sun', location.pathname.startsWith('/b/'))
createRoot(document.getElementById('root')).render(<App />)
