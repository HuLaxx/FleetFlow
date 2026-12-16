'use client';

import { useState, useEffect } from 'react';
import { useIsFetching } from '@tanstack/react-query';
import { RefreshCw, Sparkles } from 'lucide-react';
import { OptimizeRoutesDialog } from './optimize-routes-dialog';
import { trpc } from '@/lib/trpc';
import { useApiHealth } from '@/hooks/use-api-health';
import { cn } from '@/lib/utils';

const healthCopy = {
    checking: { label: 'Checking API…', dot: 'bg-stone-400', text: 'text-stone-300' },
    online: { label: 'API online', dot: 'bg-emerald-400', text: 'text-emerald-300' },
    offline: { label: 'API offline', dot: 'bg-amber-400', text: 'text-amber-300' },
} as const;

/**
 * Operator toolbar. Every control does what it says: status is the real
 * /api/health probe (it used to be a hard-coded "System Online"), refresh
 * re-fetches every dashboard query, and controls without a backing feature
 * (search, notifications, date picker) were removed rather than faked.
 */
export function Header() {
    const [currentTime, setCurrentTime] = useState<Date | null>(null);
    const [showOptimizeDialog, setShowOptimizeDialog] = useState(false);
    const utils = trpc.useUtils();
    const fetching = useIsFetching() > 0;
    const health = healthCopy[useApiHealth()];

    useEffect(() => {
        const frame = requestAnimationFrame(() => setCurrentTime(new Date()));
        const timer = setInterval(() => setCurrentTime(new Date()), 1000);
        return () => { cancelAnimationFrame(frame); clearInterval(timer); };
    }, []);

    return (
        <>
            <div className="flex flex-wrap items-center justify-between gap-3 border-b border-stone-800 bg-stone-900 px-4 py-3 md:px-6">
                <div className="flex flex-wrap items-center gap-4">
                    <h1 className="text-base font-semibold text-stone-100">Operations dashboard</h1>
                    <div role="status" aria-live="polite" data-testid="dashboard-api-health" className="flex items-center gap-2">
                        <span aria-hidden="true" className={cn('h-2 w-2 rounded-full', health.dot)} />
                        <span className={cn('text-sm', health.text)}>{health.label}</span>
                    </div>
                    <span aria-hidden="true" className="hidden h-4 w-px bg-stone-700 sm:block" />
                    <p className="hidden items-center gap-2 text-sm text-stone-400 sm:flex">
                        <time className="font-mono text-emerald-400" dateTime={currentTime?.toISOString()}>
                            {currentTime ? currentTime.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit', second: '2-digit' }) : '--:--:--'}
                        </time>
                        <span aria-hidden="true" className="text-stone-500">|</span>
                        <span>
                            {currentTime ? currentTime.toLocaleDateString('en-GB', { weekday: 'short', day: 'numeric', month: 'short' }) : '---'}
                        </span>
                    </p>
                </div>

                <div className="flex items-center gap-3">
                    <button
                        type="button"
                        onClick={() => void utils.invalidate()}
                        disabled={fetching}
                        aria-label="Refresh dashboard data"
                        data-testid="dashboard-refresh"
                        className="rounded-lg p-2 text-stone-300 transition-colors hover:bg-stone-800 hover:text-emerald-400 disabled:cursor-wait"
                    >
                        <RefreshCw aria-hidden="true" className={cn('h-5 w-5', fetching && 'animate-spin motion-reduce:animate-none')} />
                    </button>

                    <button
                        type="button"
                        aria-haspopup="dialog"
                        onClick={() => setShowOptimizeDialog(true)}
                        className="flex h-10 items-center gap-2 rounded-lg border border-emerald-500/20 bg-gradient-to-r from-emerald-600 to-emerald-500 px-4 text-sm font-semibold text-stone-950 shadow-lg shadow-emerald-900/30 transition-transform hover:scale-105 motion-reduce:hover:scale-100"
                    >
                        <Sparkles aria-hidden="true" className="h-4 w-4" />
                        Run Optimization
                    </button>
                </div>
            </div>

            <OptimizeRoutesDialog
                isOpen={showOptimizeDialog}
                onClose={() => setShowOptimizeDialog(false)}
            />
        </>
    );
}
