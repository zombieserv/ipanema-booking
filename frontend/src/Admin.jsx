import { useEffect, useState } from 'react'
import { api, Auth, formatDate, formatTime } from './shared.jsx'

const WEEKDAYS = ['Понедельник', 'Вторник', 'Среда', 'Четверг', 'Пятница', 'Суббота', 'Воскресенье']
const WEBHOOK = { pending: 'отправляется', sent: 'отправлен', failed: 'не доставлен' }

export function AdminPage({ me, setMe }) {
  const [registering, setRegistering] = useState(true)

  if (me?.is_admin) {
    return (
      <>
        <h1>{me.business || 'Мой календарь'}</h1>
        <div className={me.slug ? 'columns' : 'narrow'}>
          <Schedule me={me} setMe={setMe} />
          {me.slug && <div><ShareLink slug={me.slug} /><Bookings /></div>}
        </div>
      </>
    )
  }
  return (
    <div className="narrow">
      <h1>Онлайн-запись для вашего бизнеса</h1>
      <section className="glass">
      <div className="segments">
        <button aria-pressed={registering} onClick={() => setRegistering(true)}>Регистрация</button>
        <button aria-pressed={!registering} onClick={() => setRegistering(false)}>Вход</button>
      </div>
      {me && <p>Вы вошли как клиент. Чтобы принимать записи, зарегистрируйте бизнес.</p>}
      <Auth key={registering} withName={registering} asAdmin={registering} onDone={setMe} />
      </section>
    </div>
  )
}

function ShareLink({ slug }) {
  const [copied, setCopied] = useState(false)
  const url = `${location.origin}/b/${slug}`
  return (
    <section className="glass">
      <h2>Ссылка для клиентов</h2>
      <p><a href={url} target="_blank" rel="noreferrer">{url}</a></p>
      <button className="quiet" onClick={() => navigator.clipboard?.writeText(url).then(() => setCopied(true))}>
        {copied ? 'Скопировано' : 'Скопировать'}
      </button>
    </section>
  )
}

function Schedule({ me, setMe }) {
  // После первого сохранения пояс не меняется, иначе сдвинулись бы готовые записи
  const tz = me.slug ? me.tz : Intl.DateTimeFormat().resolvedOptions().timeZone
  const [days, setDays] = useState(() =>
    WEEKDAYS.map((_, weekday) => {
      const saved = me.days.find((d) => d.weekday === weekday)
      return { weekday, start: '09:00', end: '18:00', ...saved, on: me.slug ? !!saved : weekday < 5 }
    }),
  )
  const [group, setGroup] = useState(me.capacity > 1)
  const [capacity, setCapacity] = useState(me.capacity > 1 ? me.capacity : 10)
  const [status, setStatus] = useState({})

  const change = (weekday, patch) => {
    setStatus({})
    setDays(days.map((d) => (d.weekday === weekday ? { ...d, ...patch } : d)))
  }

  async function save(e) {
    e.preventDefault()
    const active = days.filter((d) => d.on).map(({ weekday, start, end }) => ({ weekday, start, end }))
    if (!active.length) return setStatus({ error: 'Выберите хотя бы один рабочий день' })
    try {
      setMe(await api('PUT', '/schedule', {
        days: active,
        capacity: group ? Number(capacity) : 1,
        tz,
      }))
      setStatus({ ok: true })
    } catch (err) {
      setStatus({ error: err.message })
    }
  }

  return (
    <section className="glass">
      <div>
        <h2>Расписание</h2>
        <small className="muted">Часовой пояс: {tz}</small>
      </div>
      <form onSubmit={save}>
        {days.map((d) => (
          <div className="day" key={d.weekday}>
            <label className="inline">
              <input type="checkbox" className="switch" checked={d.on} onChange={(e) => change(d.weekday, { on: e.target.checked })} />
              {WEEKDAYS[d.weekday]}
            </label>
            {d.on ? (
              <span>
                <input type="time" required aria-label={`${WEEKDAYS[d.weekday]}, начало`}
                  value={d.start} onChange={(e) => change(d.weekday, { start: e.target.value })} />
                {' – '}
                <input type="time" required aria-label={`${WEEKDAYS[d.weekday]}, конец`}
                  value={d.end} onChange={(e) => change(d.weekday, { end: e.target.value })} />
              </span>
            ) : <span className="muted">выходной</span>}
          </div>
        ))}
        <fieldset>
          <legend>Формат записи (60 минут)</legend>
          <div className="segments">
          <label>
            <input type="radio" name="format" checked={!group} onChange={() => { setGroup(false); setStatus({}) }} />
            Индивидуальный
          </label>
          <label>
            <input type="radio" name="format" checked={group} onChange={() => { setGroup(true); setStatus({}) }} />
            Групповой
          </label>
          </div>
          {group && (
            <label>
              Максимум участников
              <input type="number" min="2" max="1000" required value={capacity}
                onChange={(e) => { setCapacity(e.target.value); setStatus({}) }} />
            </label>
          )}
        </fieldset>
        <button>{me.slug ? 'Сохранить' : 'Сохранить и получить ссылку'}</button>
        {status.ok && <p className="ok" role="status">Расписание сохранено</p>}
        {status.error && <p className="error" role="alert">{status.error}</p>}
      </form>
    </section>
  )
}

function Bookings() {
  const [items, setItems] = useState([])
  const [error, setError] = useState('')
  const load = () => api('GET', '/admin/bookings').then(
    (data) => { setItems(data); setError('') },
    (e) => setError(e.message),
  )
  useEffect(() => { load() }, [])

  return (
    <section className="glass">
      <div className="row">
        <h2>Ближайшие записи</h2>
        <button className="quiet" onClick={load}>Обновить</button>
      </div>
      {error && <p className="error" role="alert">{error}</p>}
      {!items.length && !error && <p className="muted">Записей пока нет</p>}
      <ul>
        {items.map((b) => (
          <li key={b.id}>
            <span><b>{formatDate(b.start)}, {formatTime(b.start)}</b><br />{b.name}, {b.phone}</span>
            <details>
              <summary>webhook {WEBHOOK[b.webhook]}</summary>
              <pre>{JSON.stringify(b.payload, null, 2)}</pre>
            </details>
          </li>
        ))}
      </ul>
    </section>
  )
}
