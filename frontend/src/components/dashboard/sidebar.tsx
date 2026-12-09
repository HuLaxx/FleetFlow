'use client';

import Link from 'next/link';
import { usePathname } from 'next/navigation';
import { LayoutDashboard, Map, Radio, Zap, ArrowLeft, Network } from 'lucide-react';
import { cn } from '@/lib/utils';

// Every entry goes to a page that exists. (Eight entries used to point at /demo.)
const navigation = [
    { name: 'Operations dashboard', href: '/demo/live', icon: LayoutDashboard },
    { name: 'Dispatch Lab', href: '/demo', icon: Map },
    { name: 'GPS console', href: '/tracking', icon: Radio },
    { name: 'Architecture', href: '/architecture', icon: Network },
    { name: 'Tech stack', href: '/tech-stack', icon: Zap },
];

export function Sidebar() {
    const pathname = usePathname();

    return (
        <aside className="hidden w-64 flex-col border-r border-stone-800 bg-stone-900 lg:flex">
            <div className="border-b border-stone-800 px-3 py-3">
                <Link
                    href="/"
                    className="group flex items-center gap-2 rounded-lg border border-transparent bg-stone-800 px-3 py-2.5 text-sm font-medium text-stone-200 transition-colors hover:border-emerald-500/20 hover:bg-stone-700 hover:text-emerald-300"
                >
                    <ArrowLeft aria-hidden="true" className="h-4 w-4 transition-transform group-hover:-translate-x-0.5 motion-reduce:transition-none" />
                    Back to home
                </Link>
            </div>

            <nav aria-label="Dashboard" className="flex-1 space-y-1 px-3 py-2">
                {navigation.map(item => {
                    const isActive = pathname === item.href;
                    return (
                        <Link
                            key={item.href}
                            href={item.href}
                            aria-current={isActive ? 'page' : undefined}
                            className={cn(
                                'flex items-center gap-3 rounded-lg px-3 py-2 text-sm font-medium transition-colors',
                                isActive
                                    ? 'border border-emerald-500/30 bg-emerald-900/40 text-emerald-300'
                                    : 'text-stone-300 hover:bg-stone-800 hover:text-stone-100',
                            )}
                        >
                            <item.icon aria-hidden="true" className="h-5 w-5" />
                            {item.name}
                        </Link>
                    );
                })}
            </nav>

            <p className="border-t border-stone-800 px-6 py-4 text-xs text-stone-400">
                Local stack view: data appears when FastAPI and PostGIS are running.
            </p>
        </aside>
    );
}
