'use client';

import { useQuery } from '@tanstack/react-query';

export type ApiHealth = 'checking' | 'online' | 'offline';

async function fetchHealth(): Promise<ApiHealth> {
  const response = await fetch('/api/health', { cache: 'no-store' });
  if (!response.ok) return 'offline';
  const body = (await response.json().catch(() => ({}))) as { status?: unknown };
  return body.status === 'unhealthy' || body.status === 'unreachable' ? 'offline' : 'online';
}

/**
 * Real reachability of the FastAPI backend through the Next.js /api/health proxy.
 * Shared through React Query so every component that shows API status agrees,
 * and polled every 15 s. A failed probe reads as "offline", never as "online".
 */
export function useApiHealth(): ApiHealth {
  const { data, isPending, isError } = useQuery({
    queryKey: ['fleetflow', 'api-health'],
    queryFn: fetchHealth,
    refetchInterval: 15_000,
    staleTime: 10_000,
    retry: false,
  });
  if (isError) return 'offline';
  if (isPending || !data) return 'checking';
  return data;
}
