import { useState } from 'react'

export async function api(method, path, body) {
  let res
  try {
    res = await fetch('/api' + path, {
      method,
      headers: body && { 'Content-Type': 'application/json' },
      body: body && JSON.stringify(body),
    })
  } catch {
    throw new Error('Нет связи с сервером')
  }
  const data = await res.json().catch(() => null)
  if (res.ok) return data
  const detail = data?.detail
  // 422 от FastAPI приходит списком ошибок
  const message = Array.isArray(detail) ? detail[0].msg.replace('Value error, ', '') : detail
  throw new Error(message || 'Ошибка сервера')
}

// Сервер отдаёт локальное время бизнеса без смещения, поэтому показываем его как есть.
export const formatDate = (s) =>
  new Date(s).toLocaleDateString('ru', { weekday: 'short', day: 'numeric', month: 'long' })
export const setSky = (hour) =>
  document.documentElement.style.setProperty('--t', Math.min(1, Math.max(0, (hour - 7) / 13)))
export const formatTime = (s) => s.slice(11, 16)

/** Телефон, затем код. withName добавляет имя и фамилию, asAdmin ещё и название бизнеса. */
export function Auth({ withName, asAdmin, submitLabel = 'Продолжить', onDone }) {
  const [form, setForm] = useState({ first_name: '', last_name: '', phone: '', business: '' })
  const [code, setCode] = useState(null) // null: код ещё не запрошен
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  const field = (name, label, props) => (
    <label>
      {label}
      <input
        value={form[name]}
        onChange={(e) => setForm({ ...form, [name]: e.target.value })}
        maxLength={100}
        {...props}
      />
    </label>
  )

  async function submit(e) {
    e.preventDefault()
    if (code === null) return setCode('')
    setBusy(true)
    setError('')
    try {
      await onDone(await api('POST', '/auth', { ...form, code, as_admin: !!asAdmin }))
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <form onSubmit={submit}>
      {code === null ? (
        <>
          {withName && field('first_name', 'Имя', { required: true, autoComplete: 'given-name' })}
          {withName && field('last_name', 'Фамилия', { required: true, autoComplete: 'family-name' })}
          {field('phone', 'Телефон', {
            required: true, type: 'tel', autoComplete: 'tel', placeholder: '+7 700 000 00 00',
          })}
          {asAdmin && field('business', 'Название бизнеса (необязательно)', { autoComplete: 'organization' })}
          <button>Получить код</button>
        </>
      ) : (
        <>
          <label>
            Код подтверждения для {form.phone}
            <input
              value={code} onChange={(e) => setCode(e.target.value)} autoFocus required
              inputMode="numeric" autoComplete="one-time-code" maxLength={4}
            />
          </label>
          <small>Тестовый режим: код 0000</small>
          <button disabled={busy}>{submitLabel}</button>
          <button type="button" className="link" onClick={() => { setCode(null); setError('') }}>
            Изменить данные
          </button>
        </>
      )}
      {error && <p className="error" role="alert">{error}</p>}
    </form>
  )
}
