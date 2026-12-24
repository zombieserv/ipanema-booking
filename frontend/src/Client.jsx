import { useEffect, useState } from 'react'
import { api, Auth, formatDate, formatTime, setSky } from './shared.jsx'

const dayPart = (day, options) => new Date(day + 'T00:00').toLocaleDateString('ru', options)

export function BookingPage({ me, setMe, slug }) {
  const [calendar, setCalendar] = useState()
  const [day, setDay] = useState()
  const [slot, setSlot] = useState()
  const [done, setDone] = useState()
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  const load = () => api('GET', `/calendar/${slug}`).then(setCalendar)
  useEffect(() => { load().catch((e) => setError(e.message)) }, [])

  async function book() {
    setBusy(true)
    setError('')
    try {
      await api('POST', `/calendar/${slug}/bookings`, { start: slot })
      setDone(slot)
    } catch (err) {
      setError(err.message)
      setSlot()
    } finally {
      setBusy(false)
      load().catch(() => {}) // обновляем число мест; ошибка записи важнее
    }
  }

  // Солнце на фоне следует за выбранным временем
  useEffect(() => { setSky(slot ? Number(slot.slice(11, 13)) : new Date().getHours()) }, [slot])

  if (!calendar) return error ? <p className="error" role="alert">{error}</p> : <p>Загрузка…</p>

  const title = <h1>{calendar.business || calendar.name}</h1>
  if (done) {
    return (
      <div className="narrow">
        {title}
        <section className="glass">
          <p className="ok" role="status">Вы записаны</p>
          <p className="when">{formatDate(done)}, {formatTime(done)}</p>
          <div className="row">
            <a href="/my">Мои записи</a>
            <button className="quiet" onClick={() => { setDone(); setSlot() }}>Записаться ещё</button>
          </div>
        </section>
      </div>
    )
  }

  const byDay = Object.groupBy(calendar.slots, (s) => s.start.slice(0, 10))
  const selected = byDay[day] ? day : Object.keys(byDay)[0]
  return (
    <div className="booking">
      {title}
      <p className="muted">
        {calendar.business && <>{calendar.name}. </>}Длительность 60 минут, часовой пояс {calendar.tz}
      </p>
      <section className="glass">
      {error && <p className="error" role="alert">{error}</p>}
      {!selected && <p>Свободного времени пока нет</p>}
      <div className="days">
        {Object.keys(byDay).map((d) => (
          <button key={d} aria-pressed={d === selected} onClick={() => { setDay(d); setSlot() }}>
            <small>{dayPart(d, { weekday: 'short' })}</small>
            <b>{Number(d.slice(8))}</b>
            <small>{dayPart(d, { month: 'short' })}</small>
          </button>
        ))}
      </div>
      <div className="slots">
        {(byDay[selected] ?? []).map((s) => (
          <button key={s.start} disabled={!s.free} aria-pressed={s.start === slot}
            onClick={() => { setSlot(s.start); setError('') }}>
            {formatTime(s.start)}
            {calendar.capacity > 1 && <small>мест: {s.free}</small>}
          </button>
        ))}
      </div>
      {slot && (
        <div className="confirm">
          <h2>{formatDate(slot)}, {formatTime(slot)}</h2>
          {me ? (
            <>
              <p>{me.first_name} {me.last_name}, {me.phone}</p>
              <button disabled={busy} onClick={book}>Записаться</button>
            </>
          ) : (
            <Auth withName submitLabel="Записаться" onDone={async (user) => { await book(); setMe(user) }} />
          )}
        </div>
      )}
      </section>
    </div>
  )
}

export function MyPage({ me, setMe }) {
  const [items, setItems] = useState()
  const [error, setError] = useState('')
  const load = () => api('GET', '/my/bookings').then(setItems, (e) => setError(e.message))
  useEffect(() => { if (me) load() }, [me])

  if (!me) return (
    <div className="narrow">
      <h1>Мои записи</h1>
      <section className="glass"><Auth submitLabel="Войти" onDone={setMe} /></section>
    </div>
  )

  async function cancel(id) {
    setError('')
    try {
      await api('DELETE', `/my/bookings/${id}`)
    } catch (err) {
      setError(err.message)
    }
    load()
  }

  return (
    <div className="booking">
      <h1>Мои записи</h1>
      <section className="glass">
      {error && <p className="error" role="alert">{error}</p>}
      {items?.length === 0 && <p className="muted">Записей пока нет</p>}
      <ul>
        {items?.map((b) => (
          <li key={b.id} className={b.cancelled || b.past ? 'muted' : ''}>
            <span>
              <b>{formatDate(b.start)}, {formatTime(b.start)}</b><br />
              <a href={`/b/${b.slug}`}>{b.business || b.name}</a>
            </span>
            {b.cancelled ? 'Отменена' : b.past ? 'Прошла' : <button className="quiet" onClick={() => cancel(b.id)}>Отменить</button>}
          </li>
        ))}
      </ul>
      </section>
    </div>
  )
}
