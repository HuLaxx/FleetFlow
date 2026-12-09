'use client';

import { AlertTriangle, Inbox, RotateCw, SearchX } from 'lucide-react';
import type { ReactNode } from 'react';
import { cn } from '@/lib/utils';

/**
 * Shared loading / empty / error surfaces for data panels.
 *
 * - Loading is announced once through a polite live region and drawn as a
 *   skeleton that matches the shape of the content (no layout jump).
 * - Errors use role="alert", say what failed in plain words and offer a retry.
 * - Empty and "filtered to nothing" are different messages with different actions.
 */

export function LoadingState({
  label,
  rows = 4,
  className,
  testId,
}: {
  label: string;
  rows?: number;
  className?: string;
  testId?: string;
}) {
  return (
    <div
      role="status"
      aria-live="polite"
      aria-busy="true"
      data-testid={testId}
      data-state="loading"
      className={cn('flex flex-col gap-2 p-2', className)}
    >
      <span className="sr-only">{label}</span>
      {Array.from({ length: rows }, (_, index) => (
        <div
          key={index}
          aria-hidden="true"
          className="ff-skeleton h-16 rounded-lg bg-stone-800/60"
          style={{ animationDelay: `${index * 120}ms` }}
        />
      ))}
    </div>
  );
}

export function ErrorState({
  title,
  message,
  onRetry,
  retrying = false,
  className,
  testId,
}: {
  title: string;
  message: string;
  onRetry?: () => void;
  retrying?: boolean;
  className?: string;
  testId?: string;
}) {
  return (
    <div
      role="alert"
      data-testid={testId}
      data-state="error"
      className={cn(
        'm-2 flex flex-col items-start gap-3 rounded-lg border border-amber-700/50 bg-amber-950/30 p-4 text-sm',
        className,
      )}
    >
      <div className="flex items-center gap-2 font-semibold text-amber-200">
        <AlertTriangle className="h-4 w-4 shrink-0" aria-hidden="true" />
        {title}
      </div>
      <p className="text-amber-100/90">{message}</p>
      {onRetry && (
        <button
          type="button"
          onClick={onRetry}
          disabled={retrying}
          className="inline-flex items-center gap-2 rounded-md border border-amber-500/60 px-3 py-1.5 text-xs font-semibold text-amber-100 transition-colors hover:bg-amber-500/15 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-amber-300 disabled:cursor-wait disabled:opacity-60"
        >
          <RotateCw className={cn('h-3.5 w-3.5', retrying && 'animate-spin motion-reduce:animate-none')} aria-hidden="true" />
          {retrying ? 'Retrying…' : 'Try again'}
        </button>
      )}
    </div>
  );
}

export function EmptyState({
  title,
  message,
  filtered = false,
  action,
  className,
  testId,
}: {
  title: string;
  message?: string;
  filtered?: boolean;
  action?: ReactNode;
  className?: string;
  testId?: string;
}) {
  const Icon = filtered ? SearchX : Inbox;
  return (
    <div
      data-testid={testId}
      data-state={filtered ? 'filtered-empty' : 'empty'}
      className={cn(
        'm-2 flex flex-col items-center gap-2 rounded-lg border border-dashed border-stone-700 p-6 text-center text-sm',
        className,
      )}
    >
      <Icon className="h-5 w-5 text-stone-400" aria-hidden="true" />
      <p className="font-medium text-stone-200">{title}</p>
      {message && <p className="max-w-xs text-xs text-stone-400">{message}</p>}
      {action}
    </div>
  );
}
