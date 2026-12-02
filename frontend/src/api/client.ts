/** 统一的 /api 请求封装：JSON、Cookie、401 处理、中文错误信息。 */

type Method = 'GET' | 'POST' | 'PATCH' | 'PUT' | 'DELETE';

export interface RequestOptions {
  method?: Method;
  body?: unknown;
  headers?: Record<string, string>;
  signal?: AbortSignal;
  /** optional 用于登录/会话探测等允许 401 的接口，不触发全局回登录。 */
  auth?: 'required' | 'optional';
}

let unauthorizedHandler: (() => void) | null = null;

/** AuthProvider 注册：任意受保护接口返回 401 时通知前端回到登录页。 */
export function setUnauthorizedHandler(handler: (() => void) | null): void {
  unauthorizedHandler = handler;
}

export class ApiError extends Error {
  readonly status: number;
  readonly detail: string;
  readonly invalidIds: number[] | null;
  readonly payload: unknown;

  constructor(status: number, detail: string, payload: unknown = null, invalidIds: number[] | null = null) {
    super(detail);
    this.name = 'ApiError';
    this.status = status;
    this.detail = detail;
    this.invalidIds = invalidIds;
    this.payload = payload;
  }
}

export function isAbortError(error: unknown): boolean {
  return error instanceof DOMException && error.name === 'AbortError';
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null;
}

async function parseErrorResponse(response: Response): Promise<ApiError> {
  let detail = `请求失败（HTTP ${response.status}）`;
  let payload: unknown = null;
  let invalidIds: number[] | null = null;
  try {
    payload = await response.json();
  } catch {
    payload = null;
  }
  if (isRecord(payload)) {
    if (typeof payload.detail === 'string' && payload.detail.trim()) {
      detail = payload.detail;
    } else if (Array.isArray(payload.detail)) {
      detail = '请求参数不合法，请检查输入内容';
    }
    if (Array.isArray(payload.invalid_ids)) {
      invalidIds = payload.invalid_ids.filter((value): value is number => typeof value === 'number');
    }
  }
  if (response.status === 429 && !isRecord(payload)) {
    detail = '请求过于频繁，请稍后再试';
  }
  return new ApiError(response.status, detail, payload, invalidIds);
}

export async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const { method = 'GET', body, headers, signal, auth = 'required' } = options;
  const requestHeaders: Record<string, string> = { Accept: 'application/json', ...headers };
  const init: RequestInit = { method, credentials: 'same-origin', signal, headers: requestHeaders };
  if (body !== undefined) {
    requestHeaders['Content-Type'] = 'application/json';
    init.body = JSON.stringify(body);
  }

  let response: Response;
  try {
    response = await fetch(`/api${path}`, init);
  } catch (error) {
    if (isAbortError(error)) throw error;
    throw new ApiError(0, '无法连接后端服务，请检查服务状态或网络连接');
  }

  if (response.status === 401 && auth === 'required') {
    unauthorizedHandler?.();
  }

  if (!response.ok) {
    throw await parseErrorResponse(response);
  }

  if (response.status === 204) {
    return undefined as T;
  }
  const text = await response.text();
  if (!text) {
    return undefined as T;
  }
  try {
    return JSON.parse(text) as T;
  } catch {
    throw new ApiError(response.status, '后端返回了无法解析的数据', text);
  }
}

export function toQuery(params: Record<string, string | number | boolean | null | undefined>): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === null || value === '') continue;
    search.set(key, String(value));
  }
  const query = search.toString();
  return query ? `?${query}` : '';
}

/** 把任意异常转成适合展示给用户的中文文案。 */
export function errorMessage(error: unknown, fallback = '操作失败，请稍后重试'): string {
  if (error instanceof ApiError) {
    if (error.status === 0) return error.detail;
    return error.detail || fallback;
  }
  if (error instanceof Error && error.message) return error.message;
  return fallback;
}
