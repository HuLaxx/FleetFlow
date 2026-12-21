'use client';

import { Package, Truck, Route, Clock } from 'lucide-react';
import { motion } from 'framer-motion';
import { trpc } from '@/lib/trpc';
import { formatStat, type StatDisplay } from '@/lib/ui-state';

const tiles = {
    orders: { color: 'from-emerald-500 to-emerald-400', icon: Package },
    drivers: { color: 'from-teal-600 to-teal-500', icon: Truck },
    routes: { color: 'from-green-600 to-green-500', icon: Route },
    avgDelivery: { color: 'from-stone-500 to-stone-400', icon: Clock },
};

function StatValue({ display }: { display: StatDisplay }) {
    if (display.kind === 'loading') {
        return (
            <>
                <span aria-hidden="true" className="ff-skeleton block h-8 w-14 rounded bg-stone-800" />
                <span className="sr-only">Loading</span>
            </>
        );
    }
    if (display.kind === 'unavailable') {
        return (
            <>
                <span aria-hidden="true" className="text-2xl font-bold text-stone-400">—</span>
                <span className="sr-only">Unavailable</span>
            </>
        );
    }
    return <span className="text-2xl font-bold text-stone-100">{display.text}</span>;
}

export function StatsCards() {
    const orders = trpc.orders.getStats.useQuery();
    const drivers = trpc.drivers.getStats.useQuery();
    const routes = trpc.routes.getStats.useQuery();

    // Values come only from the API. While loading they render a skeleton and
    // when the API fails they render "—" plus "Unavailable": never a made-up 0.
    const stats = [
        {
            name: 'Active Orders',
            display: formatStat(orders, orders.data?.total_active),
            note: orders.isError ? 'Unavailable' : 'from API',
            ...tiles.orders,
        },
        {
            name: 'Active Drivers',
            display: formatStat(drivers, drivers.data?.active_count),
            note: drivers.isError
                ? 'Unavailable'
                : drivers.data?.availability_percentage !== undefined
                    ? `${Math.round(drivers.data.availability_percentage)}% available`
                    : 'from API',
            ...tiles.drivers,
        },
        {
            name: 'Routes In Progress',
            display: formatStat(routes, routes.data?.routes_in_progress),
            note: routes.isError ? 'Unavailable' : 'from API',
            ...tiles.routes,
        },
        {
            name: 'Avg. Stop Time',
            display: formatStat(routes, routes.data?.avg_stop_time_minutes, value => `${Math.round(value)}m`),
            note: routes.isError ? 'Unavailable' : 'from API',
            ...tiles.avgDelivery,
        },
    ];

    return (
        <section aria-label="Key figures" data-testid="dashboard-stats" className="grid grid-cols-2 gap-4">
            {stats.map((stat, index) => (
                <motion.div
                    key={stat.name}
                    data-testid="dashboard-stat"
                    data-state={stat.display.kind}
                    initial={{ opacity: 0, y: 20 }}
                    animate={{ opacity: 1, y: 0 }}
                    transition={{ delay: index * 0.1 }}
                    className="rounded-xl border border-stone-800 bg-stone-900 p-4 shadow-sm transition-colors hover:border-emerald-500/20"
                >
                    <div className="flex items-start justify-between">
                        <div aria-hidden="true" className={`rounded-lg bg-gradient-to-br p-2 shadow-lg shadow-black/20 ${stat.color}`}>
                            <stat.icon className="h-4 w-4 text-stone-900" />
                        </div>
                        <span aria-hidden="true" className={stat.note === 'Unavailable' ? 'text-xs text-amber-300' : 'text-xs text-stone-400'}>
                            {stat.note}
                        </span>
                    </div>
                    <p className="mt-3 min-h-8">
                        <StatValue display={stat.display} />
                    </p>
                    <p className="mt-1 text-xs text-stone-400">{stat.name}</p>
                </motion.div>
            ))}
        </section>
    );
}
