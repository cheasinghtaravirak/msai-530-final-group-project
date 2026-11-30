// Thin fetch wrapper: adds the JWT, parses the standard error format
// {"error": {"code", "message", "details"}} and reports 401s to the auth layer.

export class ApiError extends Error {
  constructor(
    public status: number,
    public code: string,
    message: string,
    public details?: unknown,
  ) {
    super(message);
  }
}

/** A request that got no answer or a 5xx may still have been applied. A 4xx means it was not. */
export function outcomeUnknown(error: unknown): boolean {
  return !(error instanceof ApiError) || error.status === 0 || error.status >= 500;
}

let accessToken: string | null = null;
let onUnauthorized: (() => void) | null = null;

export function setAccessToken(token: string | null) {
  accessToken = token;
}

export function setUnauthorizedHandler(handler: (() => void) | null) {
  onUnauthorized = handler;
}

type RequestOptions = Omit<RequestInit, "body"> & { json?: unknown };

/** Call the API through the gateway. `path` starts with the service, e.g. "/admin/branches". */
export async function api<T>(path: string, options: RequestOptions = {}): Promise<T> {
  return (await apiResponse<T>(path, options)).body;
}

export async function apiResponse<T>(path: string, options: RequestOptions = {}): Promise<{ status: number; body: T }> {
  const response = await send(path, options);
  const text = await response.text();
  const body = text ? safeJson(text) : null;
  if (!response.ok) throw apiError(response, body);
  return { status: response.status, body: body as T };
}

/** POST `json` and call `onEvent` with each line of an NDJSON reply as it arrives. */
export async function apiStream<E>(path: string, json: unknown, onEvent: (event: E) => void): Promise<void> {
  const response = await send(path, { method: "POST", json });
  if (!response.ok) {
    const text = await response.text();
    throw apiError(response, text ? safeJson(text) : null);
  }
  if (!response.body) throw new ApiError(0, "BAD_RESPONSE", "The server sent no reply");
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffered = "";
  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buffered += value;
      const lines = buffered.split("\n");
      buffered = lines.pop() ?? "";
      for (const line of lines) if (line.trim()) onEvent(JSON.parse(line) as E);
    }
  } catch (error) {
    if (error instanceof SyntaxError)
      throw new ApiError(0, "BAD_RESPONSE", "The server sent a reply it could not read");
    throw new ApiError(0, "NETWORK_ERROR", "The connection dropped before the answer arrived");
  }
  if (buffered.trim()) onEvent(JSON.parse(buffered) as E);
}

async function send(path: string, { json, headers, ...init }: RequestOptions): Promise<Response> {
  const finalHeaders = new Headers(headers);
  if (json !== undefined) finalHeaders.set("Content-Type", "application/json");
  if (accessToken) finalHeaders.set("Authorization", `Bearer ${accessToken}`);
  try {
    return await fetch(`/api${path}`, {
      ...init,
      headers: finalHeaders,
      body: json !== undefined ? JSON.stringify(json) : undefined,
    });
  } catch {
    throw new ApiError(0, "NETWORK_ERROR", "Cannot reach the server");
  }
}

function apiError(response: Response, body: unknown): ApiError {
  if (response.status === 401 && accessToken) onUnauthorized?.();
  const err = (body as { error?: { code?: string; message?: string; details?: unknown } } | null)?.error;
  return new ApiError(
    response.status,
    err?.code ?? `HTTP_${response.status}`,
    (err?.code === "VALIDATION_ERROR" && fieldMessage(err.details)) ||
      (err?.message ?? (response.status >= 500 ? "Service unavailable" : response.statusText)),
    err?.details,
  );
}

/** "Invalid input" tells the user nothing; the first field error does, e.g. "Email: A user with this email already exists". */
function fieldMessage(details: unknown): string | null {
  if (!details || typeof details !== "object") return null;
  for (const [field, errors] of Object.entries(details)) {
    if (!Array.isArray(errors) || typeof errors[0] !== "string") continue;
    if (field === "non_field_errors") return errors[0];
    const label = field.replace(/_/g, " ");
    return `${label[0].toUpperCase()}${label.slice(1)}: ${errors[0]}`;
  }
  return null;
}

function safeJson(text: string): unknown {
  try {
    return JSON.parse(text);
  } catch {
    return { error: { code: "BAD_RESPONSE", message: text.slice(0, 200) } };
  }
}
