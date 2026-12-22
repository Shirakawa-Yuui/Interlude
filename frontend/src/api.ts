export class ApiError extends Error {
  status: number
  detail: any
  constructor(message: string, status: number, detail: any = null) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.detail = detail
  }
}

type QueryValue = string | number | boolean | null | undefined

export function qs(params: Record<string, QueryValue>): string {
  const sp = new URLSearchParams()
  for (const [k, v] of Object.entries(params)) {
    if (v === undefined || v === null || v === '') continue
    sp.set(k, String(v))
  }
  const out = sp.toString()
  return out ? `?${out}` : ''
}

async function request<T>(path: string, options: RequestInit = {}): Promise<T> {
  const headers = new Headers(options.headers || {})
  if (options.body && !headers.has('Content-Type')) headers.set('Content-Type', 'application/json')
  let res: Response
  try {
    res = await fetch(path, { ...options, headers })
  } catch (e: any) {
    throw new ApiError(e?.message || '无法连接本地服务', 0)
  }
  if (!res.ok) {
    let message = `请求失败（${res.status}）`
    let detail: any = null
    try {
      const data = await res.json()
      detail = data?.detail ?? null
      if (typeof data?.detail === 'string') message = data.detail
      else if (Array.isArray(data?.detail)) message = data.detail.map((d: any) => d.msg || JSON.stringify(d)).join('；')
      else if (typeof data?.detail?.message === 'string') message = data.detail.message
      else if (data?.detail) message = JSON.stringify(data.detail)
    } catch {
      try {
        const text = await res.text()
        if (text) message = text.slice(0, 200)
      } catch {}
    }
    throw new ApiError(message, res.status, detail)
  }
  if (res.status === 204) return undefined as T
  const ct = res.headers.get('content-type') || ''
  if (ct.includes('application/json')) return (await res.json()) as T
  return (await res.text()) as unknown as T
}

export const api = {
  get<T>(path: string, params?: Record<string, QueryValue>): Promise<T> {
    return request<T>(path + (params ? qs(params) : ''))
  },
  post<T>(path: string, body?: unknown): Promise<T> {
    return request<T>(path, { method: 'POST', body: body === undefined ? undefined : JSON.stringify(body) })
  },
  put<T>(path: string, body?: unknown): Promise<T> {
    return request<T>(path, { method: 'PUT', body: body === undefined ? undefined : JSON.stringify(body) })
  },
  patch<T>(path: string, body: unknown): Promise<T> {
    return request<T>(path, { method: 'PATCH', body: JSON.stringify(body) })
  },
  delete<T>(path: string, params?: Record<string, QueryValue>): Promise<T> {
    return request<T>(path + (params ? qs(params) : ''), { method: 'DELETE' })
  },
  downloadUrl(path: string, params?: Record<string, QueryValue>): string {
    return path + (params ? qs(params) : '')
  },
}

export function errorMessage(e: unknown): string {
  if (e instanceof Error) return e.message
  return '操作失败'
}
