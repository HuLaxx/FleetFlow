'use client';

import dynamic from 'next/dynamic';
import { SiteHeader } from '@/components/site/site-header';
import { SiteFooter } from '@/components/site/site-footer';
import { Sidebar } from '@/components/dashboard/sidebar';
import { Header } from '@/components/dashboard/header';
import { StatsCards } from '@/components/dashboard/stats-cards';
import { DriversList } from '@/components/dashboard/drivers-list';
import { OrdersPanel } from '@/components/dashboard/orders-panel';
import { DemoNotice } from '@/components/site/demo-notice';
import { LoadingState } from '@/components/ui/async-state';

// Dynamic import for map (no SSR - uses WebGL)
const FleetMap = dynamic(() => import('@/components/map/fleet-map'), {
    ssr: false,
    loading: () => <LoadingState label="Loading map" rows={1} className="h-full [&>div]:h-full" />,
});

export default function LiveDashboardPage() {
    return (
        <div className="ff-v2 flex min-h-screen flex-col">
            <SiteHeader />

            <main id="main-content" tabIndex={-1} className="flex flex-1 flex-col gap-6 pb-12 pt-24 md:pt-28">
                <div className="px-4 md:px-6">
                    <DemoNotice />
                </div>

                {/* Stacks on phones and tablets; three columns from 1280 px. */}
                <div className="flex flex-1 lg:min-h-[calc(100vh-128px)]">
                    <Sidebar />

                    <div className="flex min-w-0 flex-1 flex-col">
                        <Header />

                        <div className="flex-1 p-4 md:p-6">
                            <div className="grid h-full grid-cols-1 gap-6 xl:grid-cols-12">
                                <div className="flex flex-col gap-6 xl:col-span-3">
                                    <StatsCards />
                                    <OrdersPanel />
                                </div>

                                <section
                                    aria-label="Fleet map"
                                    className="h-[420px] overflow-hidden rounded-xl border border-stone-800 bg-stone-900 xl:col-span-6 xl:h-auto"
                                >
                                    <FleetMap />
                                </section>

                                <div className="xl:col-span-3">
                                    <DriversList />
                                </div>
                            </div>
                        </div>
                    </div>
                </div>
            </main>

            <SiteFooter />
        </div>
    );
}
