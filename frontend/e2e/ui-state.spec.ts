import { test, expect } from '@playwright/test';
import {
  describeQueryError, formatStat, initialsOf, resolvePanelState, shouldRetryQuery,
} from '../src/lib/ui-state';

// Pure unit tests (no browser): the rules every data panel follows.

test('panel state keeps loading, error, empty, filtered-empty and ready apart', () => {
  const base = { isLoading: false, isError: false };
  expect(resolvePanelState({ ...base, isLoading: true, totalCount: undefined, visibleCount: undefined })).toBe('loading');
  expect(resolvePanelState({ ...base, totalCount: undefined, visibleCount: undefined })).toBe('loading');
  expect(resolvePanelState({ ...base, isError: true, totalCount: undefined, visibleCount: undefined })).toBe('error');
  expect(resolvePanelState({ ...base, totalCount: 0, visibleCount: 0 })).toBe('empty');
  expect(resolvePanelState({ ...base, totalCount: 5, visibleCount: 0 })).toBe('filtered-empty');
  expect(resolvePanelState({ ...base, totalCount: 5, visibleCount: 2 })).toBe('ready');
  expect(resolvePanelState({ ...base, totalCount: 5, visibleCount: undefined })).toBe('ready');
});

test('an error wins over stale data, so an outage is never shown as live data', () => {
  expect(resolvePanelState({ isLoading: false, isError: true, totalCount: 12, visibleCount: 12 })).toBe('error');
});

test('stat tiles never render a fabricated zero while loading or offline', () => {
  expect(formatStat({ isLoading: true, isError: false }, undefined)).toEqual({ kind: 'loading' });
  expect(formatStat({ isLoading: false, isError: true }, 0)).toEqual({ kind: 'unavailable' });
  expect(formatStat({ isLoading: false, isError: false }, undefined)).toEqual({ kind: 'unavailable' });
  expect(formatStat({ isLoading: false, isError: false }, Number.NaN)).toEqual({ kind: 'unavailable' });
  expect(formatStat({ isLoading: false, isError: false }, 0)).toEqual({ kind: 'value', text: '0' });
  expect(formatStat({ isLoading: false, isError: false }, 7.6, v => `${Math.round(v)}m`)).toEqual({ kind: 'value', text: '8m' });
});

test('query errors become one plain sentence without leaking internals', () => {
  const network = describeQueryError({ message: 'fetch failed', data: { httpStatus: 500, code: 'INTERNAL_SERVER_ERROR' } });
  expect(network).toMatch(/unreachable/);
  expect(describeQueryError({ message: 'x', data: { httpStatus: 401 } })).toMatch(/not allowed/);
  expect(describeQueryError({ message: 'x', data: { code: 'FORBIDDEN' } })).toMatch(/not allowed/);
  expect(describeQueryError({ message: 'x', data: { httpStatus: 404 } })).toMatch(/does not expose/);
  expect(describeQueryError({ message: 'x', data: { httpStatus: 429 } })).toMatch(/rate limiting/);
  expect(describeQueryError({ message: 'x', data: { httpStatus: 400 } })).toMatch(/invalid/);
  expect(describeQueryError({ message: 'x', data: { httpStatus: 502 } })).toMatch(/returned an error/);
  const leaky = describeQueryError({ message: 'relation "orders" does not exist at /srv/app/db.py:42' });
  expect(leaky).not.toContain('relation');
  expect(leaky).not.toContain('/srv');
  for (const odd of [undefined, null, 'boom', 42, { data: null }]) {
    expect(describeQueryError(odd)).toMatch(/could not be loaded/);
  }
});

test('retry policy: one retry for transient failures, none for client errors', () => {
  expect(shouldRetryQuery(0, new Error('fetch failed'))).toBe(true);
  expect(shouldRetryQuery(1, new Error('fetch failed'))).toBe(false);
  expect(shouldRetryQuery(0, { data: { httpStatus: 503 } })).toBe(true);
  expect(shouldRetryQuery(0, { data: { httpStatus: 404 } })).toBe(false);
  expect(shouldRetryQuery(0, { data: { httpStatus: 401 } })).toBe(false);
  expect(shouldRetryQuery(0, { data: { httpStatus: 429 } })).toBe(true);
  expect(shouldRetryQuery(0, { data: { httpStatus: 408 } })).toBe(true);
});

test('initials never invent a name', () => {
  expect(initialsOf('Ada Lovelace')).toBe('AL');
  expect(initialsOf('  mary   ann  smith ')).toBe('MA');
  expect(initialsOf('')).toBe('?');
  expect(initialsOf(null)).toBe('?');
});
