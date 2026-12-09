'use client';

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { httpBatchLink } from '@trpc/client';
import { createTRPCReact } from '@trpc/react-query';
import { useState } from 'react';
import superjson from 'superjson';
import { MotionConfig } from 'framer-motion';
import { shouldRetryQuery } from './ui-state';
import type { AppRouter } from '@/server/root';

/**
 * tRPC React Query client
 */
export const trpc = createTRPCReact<AppRouter>();

/**
 * Get base URL for tRPC endpoint
 */
function getBaseUrl() {
    if (typeof window !== 'undefined') {
        // Browser should use relative path
        return '';
    }
    // Server should use absolute URL
    if (process.env.VERCEL_URL) {
        return `https://${process.env.VERCEL_URL}`;
    }
    return `http://localhost:${process.env.PORT ?? 3000}`;
}

/**
 * tRPC Provider component
 */
export function TRPCProvider({ children }: { children: React.ReactNode }) {
    const [queryClient] = useState(
        () =>
            new QueryClient({
                defaultOptions: {
                    queries: {
                        staleTime: 1000 * 60 * 5, // 5 minutes
                        refetchOnWindowFocus: false,
                        // One quick retry, none for 4xx: an offline API shows its
                        // error state in about a second instead of after ~7 s.
                        retry: shouldRetryQuery,
                        retryDelay: 750,
                    },
                },
            })
    );

    const [trpcClient] = useState(() =>
        trpc.createClient({
            links: [
                httpBatchLink({
                    url: `${getBaseUrl()}/api/trpc`,
                    transformer: superjson,
                    headers() {
                        return {
                            // Add headers here if needed
                        };
                    },
                }),
            ],
        })
    );

    return (
        <trpc.Provider client={trpcClient} queryClient={queryClient}>
            <QueryClientProvider client={queryClient}>
                {/* Framer Motion honours the OS "reduce motion" setting site-wide. */}
                <MotionConfig reducedMotion="user">{children}</MotionConfig>
            </QueryClientProvider>
        </trpc.Provider>
    );
}
