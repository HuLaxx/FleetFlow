'use client';

import { useId, useState } from 'react';
import { motion, AnimatePresence } from 'framer-motion';
import { MapPin, Star } from 'lucide-react';
import { cn } from '@/lib/utils';
import { useDriverUpdates } from '@/hooks/use-websocket';
import { trpc } from '@/lib/trpc';
import { describeQueryError, initialsOf, resolvePanelState } from '@/lib/ui-state';
import { EmptyState, ErrorState, LoadingState } from '@/components/ui/async-state';

const statusConfig = {
    available: { label: 'Available', color: 'bg-teal-500', textColor: 'text-teal-300' },
    on_route: { label: 'On Route', color: 'bg-emerald-500', textColor: 'text-emerald-300' },
    on_break: { label: 'On Break', color: 'bg-stone-400', textColor: 'text-stone-300' },
    offline: { label: 'Offline', color: 'bg-stone-600', textColor: 'text-stone-400' },
} as const;

type DriverStatus = keyof typeof statusConfig;

export function DriversList() {
    const [selectedStatus, setSelectedStatus] = useState<DriverStatus | null>(null);
    const headingId = useId();

    // Drivers come from FastAPI/PostgreSQL through tRPC.
    const query = trpc.drivers.getAll.useQuery({ limit: 20 });

    // Listen for real-time driver status updates
    useDriverUpdates();

    const drivers = query.data;
    const filteredDrivers = selectedStatus && drivers ? drivers.filter(d => d.status === selectedStatus) : drivers;
    const state = resolvePanelState({
        isLoading: query.isLoading,
        isError: query.isError,
        totalCount: drivers?.length,
        visibleCount: filteredDrivers?.length,
    });
    const activeLabel = selectedStatus ? statusConfig[selectedStatus].label : undefined;

    return (
        <section
            aria-labelledby={headingId}
            aria-busy={state === 'loading'}
            data-testid="drivers-panel"
            data-state={state}
            className="flex h-full min-h-[320px] flex-col rounded-xl border border-stone-800 bg-stone-900"
        >
            <div className="border-b border-stone-800 p-4">
                <div className="mb-3 flex items-center justify-between">
                    <h2 id={headingId} className="text-lg font-semibold text-stone-100">Drivers</h2>
                    <span className="text-xs text-stone-400">
                        {drivers ? `${drivers.length} total` : state === 'error' ? 'Unavailable' : 'Loading…'}
                    </span>
                </div>

                <div role="group" aria-label="Filter drivers by status" className="flex flex-wrap gap-2">
                    {(Object.entries(statusConfig) as [DriverStatus, (typeof statusConfig)[DriverStatus]][]).map(([key, config]) => {
                        const pressed = selectedStatus === key;
                        return (
                            <button
                                key={key}
                                type="button"
                                aria-pressed={pressed}
                                disabled={state === 'loading' || state === 'error'}
                                onClick={() => setSelectedStatus(pressed ? null : key)}
                                className={cn(
                                    'rounded-md px-2 py-1 text-xs transition-colors disabled:cursor-not-allowed disabled:opacity-60',
                                    pressed ? `${config.color} font-medium text-stone-950` : 'bg-stone-800 text-stone-300 hover:bg-stone-700',
                                )}
                            >
                                {config.label}
                            </button>
                        );
                    })}
                </div>
            </div>

            <div className="flex-1 overflow-y-auto p-2">
                {state === 'loading' && <LoadingState label="Loading drivers" testId="drivers-loading" />}
                {state === 'error' && (
                    <ErrorState
                        testId="drivers-error"
                        title="Drivers could not be loaded"
                        message={describeQueryError(query.error)}
                        onRetry={() => void query.refetch()}
                        retrying={query.isFetching}
                    />
                )}
                {state === 'empty' && (
                    <EmptyState
                        testId="drivers-empty"
                        title="No drivers registered"
                        message="The API returned no drivers. Add drivers through the API or load the seeded sample data."
                    />
                )}
                {state === 'filtered-empty' && (
                    <EmptyState
                        testId="drivers-filtered-empty"
                        filtered
                        title={`No drivers ${activeLabel?.toLowerCase()}`}
                        action={
                            <button
                                type="button"
                                onClick={() => setSelectedStatus(null)}
                                className="mt-1 rounded-md border border-stone-600 px-3 py-1 text-xs font-semibold text-stone-100 hover:border-emerald-400"
                            >
                                Show all drivers
                            </button>
                        }
                    />
                )}
                {state === 'ready' && filteredDrivers && (
                    <ul aria-label={activeLabel ? `${activeLabel} drivers` : 'All drivers'} className="space-y-2">
                        <AnimatePresence initial={false}>
                            {filteredDrivers.map((driver, index) => {
                                const config = statusConfig[driver.status as DriverStatus];
                                const name = driver.name || `Driver #${driver.employee_id}`;
                                return (
                                    <motion.li
                                        key={driver.id}
                                        data-testid="driver-row"
                                        initial={{ opacity: 0, x: 20 }}
                                        animate={{ opacity: 1, x: 0 }}
                                        exit={{ opacity: 0, x: -20 }}
                                        transition={{ delay: Math.min(index, 10) * 0.05 }}
                                        className="rounded-lg border border-transparent bg-stone-800/40 p-3"
                                    >
                                        <div className="flex items-start gap-3">
                                            <div className="relative" aria-hidden="true">
                                                <div className="flex h-10 w-10 items-center justify-center rounded-full bg-gradient-to-br from-emerald-600 to-emerald-500 text-sm font-semibold text-stone-950 shadow-md">
                                                    {initialsOf(driver.name)}
                                                </div>
                                                <div className={cn('absolute -bottom-0.5 -right-0.5 h-3 w-3 rounded-full border-2 border-stone-900', config?.color || 'bg-stone-500')} />
                                            </div>

                                            <div className="min-w-0 flex-1">
                                                <div className="flex items-center justify-between gap-2">
                                                    <p className="truncate text-sm font-medium text-stone-100">{name}</p>
                                                    <p className="flex items-center gap-1 text-xs text-stone-300">
                                                        <Star aria-hidden="true" className="h-3 w-3 fill-emerald-500 text-emerald-500" />
                                                        <span>{driver.rating == null ? 'Unrated' : <><span className="sr-only">Rating </span>{Number(driver.rating).toFixed(1)}</>}</span>
                                                    </p>
                                                </div>

                                                <p className="mt-0.5 text-xs text-stone-400">
                                                    {driver.vehicle?.vehicle_number || 'No vehicle assigned'}
                                                </p>

                                                <div className="mt-2 flex items-center gap-3">
                                                    <span className="flex min-w-0 items-center gap-1 text-xs text-stone-300">
                                                        <MapPin aria-hidden="true" className="h-3 w-3 shrink-0" />
                                                        <span className="truncate">{driver.depot?.name || 'No depot'}</span>
                                                    </span>
                                                    <span className={cn('rounded-full px-2 py-0.5 text-xs', config?.textColor || 'text-stone-300')}>
                                                        {config?.label || driver.status}
                                                    </span>
                                                </div>
                                            </div>
                                        </div>
                                    </motion.li>
                                );
                            })}
                        </AnimatePresence>
                    </ul>
                )}
            </div>
        </section>
    );
}
