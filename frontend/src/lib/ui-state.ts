/**
 * One place that decides what a data panel shows.
 *
 * The operator dashboard used to render `data ?? []`, so a FastAPI outage
 * looked exactly like "no orders today" and the stat tiles showed confident
 * zeros. These helpers keep the four states apart (loading, error, empty,
 * ready) and make "filtered to nothing" distinct from "nothing exists".
 *
 * Dependency-free on purpose: it is unit-tested without a browser.
 */

export type PanelState = 'loading' | 'error' | 'empty' | 'filtered-empty' | 'ready';

export interface PanelQuery {
  isLoading: boolean;
  isError: boolean;
  /** Items returned by the API, before any client-side filter. */
  totalCount: number | undefined;
  /** Items left after the client-side filter. */
  visibleCount: number | undefined;
}

export function resolvePanelState(query: PanelQuery): PanelState {
  // An error wins over stale data: a panel never claims "live" data it could not refresh.
  if (query.isError) return 'error';
  if (query.isLoading || query.totalCount === undefined) return 'loading';
  if (query.totalCount === 0) return 'empty';
  if ((query.visibleCount ?? query.totalCount) === 0) return 'filtered-empty';
  return 'ready';
}

/** What a stat tile displays. Never a fabricated zero while loading or offline. */
export type StatDisplay =
  | { kind: 'loading' }
  | { kind: 'unavailable' }
  | { kind: 'value'; text: string };

export function formatStat(
  query: { isLoading: boolean; isError: boolean },
  value: number | null | undefined,
  format: (value: number) => string = value => String(Math.round(value)),
): StatDisplay {
  if (query.isError) return { kind: 'unavailable' };
  if (query.isLoading) return { kind: 'loading' };
  if (value === null || value === undefined || !Number.isFinite(value)) {
    return { kind: 'unavailable' };
  }
  return { kind: 'value', text: format(value) };
}

interface ErrorLike {
  message?: unknown;
  data?: { httpStatus?: unknown; code?: unknown } | null;
}

/**
 * Turn a tRPC / fetch error into one plain sentence for operators.
 * Internal details (stack traces, upstream URLs, SQL) never reach the UI.
 */
export function describeQueryError(error: unknown): string {
  const candidate = (error ?? {}) as ErrorLike;
  const status = typeof candidate.data?.httpStatus === 'number' ? candidate.data.httpStatus : undefined;
  const code = typeof candidate.data?.code === 'string' ? candidate.data.code : undefined;
  const message = typeof candidate.message === 'string' ? candidate.message : '';

  if (status === 401 || status === 403 || code === 'UNAUTHORIZED' || code === 'FORBIDDEN') {
    return 'You are not allowed to view this data. Sign in again or check your role.';
  }
  if (status === 404 || code === 'NOT_FOUND') {
    return 'The dispatch API does not expose this resource.';
  }
  if (status === 429 || code === 'TOO_MANY_REQUESTS') {
    return 'The dispatch API is rate limiting requests. Try again shortly.';
  }
  if (status === 400 || code === 'BAD_REQUEST') {
    return 'The request was rejected as invalid.';
  }
  if (/fetch failed|failed to fetch|econnrefused|networkerror|network request failed/i.test(message)) {
    return 'The dispatch API is unreachable. Start the local stack (FastAPI + PostGIS) and retry.';
  }
  if (status !== undefined && status >= 500) {
    return 'The dispatch API returned an error. Check that FastAPI and PostGIS are running, then retry.';
  }
  return 'The data could not be loaded. Check that the local API is running, then retry.';
}

/**
 * Retry policy for the dashboard's queries: retry once on transient
 * failures so an offline API shows its error in about a second, and never
 * retry a client error (4xx), which would only repeat the same rejection.
 */
export function shouldRetryQuery(failureCount: number, error: unknown): boolean {
  const status = (error as ErrorLike | null)?.data?.httpStatus;
  if (typeof status === 'number' && status >= 400 && status < 500 && status !== 408 && status !== 429) {
    return false;
  }
  return failureCount < 1;
}

/** Initials for an avatar; falls back to "?" rather than inventing a name. */
export function initialsOf(name: string | null | undefined): string {
  const parts = (name ?? '').trim().split(/\s+/).filter(Boolean);
  if (parts.length === 0) return '?';
  return parts.slice(0, 2).map(part => part.charAt(0).toUpperCase()).join('');
}
