'use client';

import { useId, useState } from 'react';
import { motion, AnimatePresence } from 'framer-motion';
import { Clock, MapPin, AlertTriangle, RefreshCw } from 'lucide-react';
import { cn } from '@/lib/utils';
import { useOrderUpdates } from '@/hooks/use-websocket';
import { trpc } from '@/lib/trpc';
import { describeQueryError, resolvePanelState } from '@/lib/ui-state';
import { EmptyState, ErrorState, LoadingState } from '@/components/ui/async-state';

const statusConfig = {
    pending: { label: 'Pending', borderColor: 'border-stone-500', badge: 'bg-stone-700 text-stone-200' },
    assigned: { label: 'Assigned', borderColor: 'border-teal-600', badge: 'bg-teal-900/40 text-teal-300' },
    in_transit: { label: 'In Transit', borderColor: 'border-emerald-600', badge: 'bg-emerald-900/40 text-emerald-300' },
    delayed: { label: 'Delayed', borderColor: 'border-red-800', badge: 'bg-red-900/40 text-red-300' },
    delivered: { label: 'Delivered', borderColor: 'border-green-600', badge: 'bg-green-900/40 text-green-300' },
} as const;

const filters = [
    { key: 'pending', label: 'Pending', color: 'text-stone-200' },
    { key: 'in_transit', label: 'In Transit', color: 'text-emerald-400' },
    { key: 'delayed', label: 'Delayed', color: 'text-teal-300' },
    { key: 'delivered', label: 'Delivered', color: 'text-green-400' },
] as const;

type FilterKey = (typeof filters)[number]['key'];

export function OrdersPanel() {
    const [filter, setFilter] = useState<FilterKey | null>(null);
    const headingId = useId();

    // Orders come from FastAPI/PostgreSQL through tRPC.
    const query = trpc.orders.getAll.useQuery({ limit: 50 });

    // Listen for real-time order updates
    useOrderUpdates();

    const orders = query.data;
    const filteredOrders = filter && orders ? orders.filter(o => o.status === filter) : orders;
    const state = resolvePanelState({
        isLoading: query.isLoading,
        isError: query.isError,
        totalCount: orders?.length,
        visibleCount: filteredOrders?.length,
    });
    const counts = Object.fromEntries(
        filters.map(f => [f.key, orders ? orders.filter(o => o.status === f.key).length : undefined]),
    ) as Record<FilterKey, number | undefined>;
    const activeLabel = filters.find(f => f.key === filter)?.label;

    return (
        <section
            aria-labelledby={headingId}
            aria-busy={state === 'loading'}
            data-testid="orders-panel"
            data-state={state}
            className="flex min-h-[320px] flex-1 flex-col overflow-hidden rounded-xl border border-stone-800 bg-stone-900"
        >
            <div className="border-b border-stone-800 p-4">
                <div className="mb-3 flex items-center justify-between">
                    <h2 id={headingId} className="text-lg font-semibold text-stone-100">Today&apos;s Orders</h2>
                    <button
                        type="button"
                        onClick={() => void query.refetch()}
                        disabled={query.isFetching}
                        aria-label="Refresh orders"
                        className="rounded-md p-1.5 text-stone-300 transition-colors hover:bg-stone-800 hover:text-emerald-400 disabled:cursor-wait"
                    >
                        <RefreshCw aria-hidden="true" className={cn('h-4 w-4', query.isFetching && 'animate-spin motion-reduce:animate-none')} />
                    </button>
                </div>

                <div role="group" aria-label="Filter orders by status" className="grid grid-cols-4 gap-2">
                    {filters.map(f => {
                        const pressed = filter === f.key;
                        return (
                            <button
                                key={f.key}
                                type="button"
                                aria-pressed={pressed}
                                disabled={state === 'loading' || state === 'error'}
                                onClick={() => setFilter(pressed ? null : f.key)}
                                className={cn(
                                    'rounded-lg border border-transparent bg-stone-800/50 p-2 text-center transition-colors hover:border-stone-700 hover:bg-stone-800 disabled:cursor-not-allowed disabled:opacity-60',
                                    pressed && 'border-emerald-500/60 bg-stone-800',
                                )}
                            >
                                <span className={cn('block text-lg font-bold', f.color)}>{counts[f.key] ?? '—'}</span>
                                <span className="block text-[10px] uppercase text-stone-300">{f.label}</span>
                            </button>
                        );
                    })}
                </div>
            </div>

            <div className="flex-1 overflow-y-auto p-2">
                {state === 'loading' && <LoadingState label="Loading orders" testId="orders-loading" />}
                {state === 'error' && (
                    <ErrorState
                        testId="orders-error"
                        title="Orders could not be loaded"
                        message={describeQueryError(query.error)}
                        onRetry={() => void query.refetch()}
                        retrying={query.isFetching}
                    />
                )}
                {state === 'empty' && (
                    <EmptyState
                        testId="orders-empty"
                        title="No orders for today"
                        message="The API returned no orders. Create orders through the API or load the seeded sample data."
                    />
                )}
                {state === 'filtered-empty' && (
                    <EmptyState
                        testId="orders-filtered-empty"
                        filtered
                        title={`No ${activeLabel?.toLowerCase()} orders`}
                        message="Other statuses still have orders."
                        action={
                            <button
                                type="button"
                                onClick={() => setFilter(null)}
                                className="mt-1 rounded-md border border-stone-600 px-3 py-1 text-xs font-semibold text-stone-100 hover:border-emerald-400"
                            >
                                Clear filter
                            </button>
                        }
                    />
                )}
                {state === 'ready' && filteredOrders && (
                    <ul aria-label={activeLabel ? `${activeLabel} orders` : 'All orders'} className="space-y-2">
                        <AnimatePresence initial={false}>
                            {filteredOrders.map((order, index) => {
                                const config = statusConfig[order.status as keyof typeof statusConfig];
                                return (
                                    <motion.li
                                        key={order.id}
                                        data-testid="order-row"
                                        initial={{ opacity: 0, y: 10 }}
                                        animate={{ opacity: 1, y: 0 }}
                                        exit={{ opacity: 0, y: -10 }}
                                        transition={{ delay: Math.min(index, 10) * 0.03 }}
                                        className={cn('rounded-lg border-l-2 bg-stone-800/40 p-3', config?.borderColor ?? 'border-transparent')}
                                    >
                                        <div className="flex items-start justify-between gap-2">
                                            <div className="min-w-0 flex-1">
                                                <div className="flex items-center gap-2">
                                                    <span className="font-mono text-sm font-medium text-stone-100">
                                                        {order.order_number || `ORD-${order.id.slice(0, 8)}`}
                                                    </span>
                                                    {(order.priority ?? 0) > 2 && (
                                                        <span className={cn(
                                                            'rounded px-1.5 py-0.5 text-[10px] font-semibold uppercase',
                                                            (order.priority ?? 0) >= 4 ? 'bg-teal-500/15 text-teal-300' : 'bg-emerald-500/15 text-emerald-300',
                                                        )}>
                                                            {(order.priority ?? 0) >= 4 ? 'Urgent' : 'High'}
                                                        </span>
                                                    )}
                                                </div>
                                                <p className="mt-1 truncate text-xs text-stone-300">{order.customer?.name || 'Unknown customer'}</p>
                                            </div>
                                            <span className={cn('rounded-full px-2 py-0.5 text-[10px] font-medium uppercase', config?.badge ?? 'bg-stone-700 text-stone-200')}>
                                                {config?.label || order.status}
                                            </span>
                                        </div>

                                        <div className="mt-2 flex items-center gap-4 text-xs text-stone-400">
                                            <span className="flex min-w-0 items-center gap-1">
                                                <MapPin aria-hidden="true" className="h-3 w-3 shrink-0" />
                                                <span className="max-w-[160px] truncate">{order.delivery_address || 'Address unavailable'}</span>
                                            </span>
                                            <span className="flex items-center gap-1">
                                                <Clock aria-hidden="true" className="h-3 w-3 shrink-0" />
                                                <span>{order.time_window || 'Not scheduled'}</span>
                                            </span>
                                        </div>

                                        {order.status === 'delayed' && (
                                            <p className="mt-2 flex items-center gap-1 text-xs text-amber-300">
                                                <AlertTriangle aria-hidden="true" className="h-3 w-3" />
                                                Behind schedule
                                            </p>
                                        )}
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
