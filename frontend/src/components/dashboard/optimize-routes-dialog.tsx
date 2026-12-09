'use client';

import { useEffect, useId, useRef, useState } from 'react';
import { motion, AnimatePresence } from 'framer-motion';
import { Sparkles, MapPin, Calendar, Loader2, CheckCircle, XCircle } from 'lucide-react';
import { trpc } from '@/lib/trpc';
import { describeQueryError } from '@/lib/ui-state';

interface OptimizeRoutesDialogProps {
    isOpen: boolean;
    onClose: () => void;
}

const FOCUSABLE = 'button:not([disabled]), input:not([disabled]), select:not([disabled]), [href], [tabindex]:not([tabindex="-1"])';

export function OptimizeRoutesDialog({ isOpen, onClose }: OptimizeRoutesDialogProps) {
    const [selectedDate, setSelectedDate] = useState(() => {
        const now = new Date();
        return new Date(now.getTime() - now.getTimezoneOffset() * 60_000).toISOString().slice(0, 10);
    });
    const [selectedDepot, setSelectedDepot] = useState<string>('');
    const titleId = useId();
    const descriptionId = useId();
    const dateId = useId();
    const depotId = useId();
    const depotHelpId = useId();
    const panelRef = useRef<HTMLDivElement>(null);
    // The parent re-renders every second (clock), so keep the latest onClose in a
    // ref instead of re-running the focus effect and stealing focus each tick.
    const onCloseRef = useRef(onClose);
    useEffect(() => {
        onCloseRef.current = onClose;
    }, [onClose]);

    // Discover real depot IDs from the backend. No fabricated UUIDs.
    const { data: depots = [], isLoading: depotsLoading, isError: depotsError } = trpc.depots.getAll.useQuery(undefined, { enabled: isOpen, retry: false });

    const optimizeMutation = trpc.optimization.optimizeRoutes.useMutation();

    // Modal behaviour: focus moves into the dialog, Tab stays inside it,
    // Escape closes it, and focus returns to the control that opened it.
    useEffect(() => {
        if (!isOpen) return;
        const opener = document.activeElement as HTMLElement | null;
        const panel = panelRef.current;
        panel?.querySelector<HTMLElement>(FOCUSABLE)?.focus();

        const onKeyDown = (event: KeyboardEvent) => {
            if (event.key === 'Escape') {
                event.stopPropagation();
                onCloseRef.current();
                return;
            }
            if (event.key !== 'Tab' || !panel) return;
            const items = Array.from(panel.querySelectorAll<HTMLElement>(FOCUSABLE));
            if (items.length === 0) return;
            const first = items[0];
            const last = items[items.length - 1];
            if (event.shiftKey && document.activeElement === first) {
                event.preventDefault();
                last.focus();
            } else if (!event.shiftKey && document.activeElement === last) {
                event.preventDefault();
                first.focus();
            }
        };
        document.addEventListener('keydown', onKeyDown);
        return () => {
            document.removeEventListener('keydown', onKeyDown);
            opener?.focus?.();
        };
    }, [isOpen]);

    const handleOptimize = () => {
        if (!selectedDepot) return;
        // Errors are rendered from mutation state below; nothing is swallowed.
        optimizeMutation.mutate({ date: selectedDate, depot_id: selectedDepot });
    };

    if (!isOpen) return null;

    return (
        <AnimatePresence>
            <motion.div
                initial={{ opacity: 0 }}
                animate={{ opacity: 1 }}
                exit={{ opacity: 0 }}
                className="fixed inset-0 bg-black/60 backdrop-blur-sm z-50 flex items-center justify-center p-4"
                onClick={onClose}
            >
                <motion.div
                    ref={panelRef}
                    role="dialog"
                    aria-modal="true"
                    aria-labelledby={titleId}
                    aria-describedby={descriptionId}
                    data-testid="optimize-dialog"
                    initial={{ scale: 0.95, opacity: 0 }}
                    animate={{ scale: 1, opacity: 1 }}
                    exit={{ scale: 0.95, opacity: 0 }}
                    className="bg-stone-900 border border-stone-800 rounded-2xl shadow-2xl max-w-md w-full overflow-hidden"
                    onClick={(e) => e.stopPropagation()}
                >
                    {/* Header */}
                    <div className="bg-gradient-to-r from-emerald-800 to-teal-800 p-6">
                        <div className="flex items-center gap-3">
                            <div className="p-2 bg-white/20 rounded-lg" aria-hidden="true">
                                <Sparkles className="w-6 h-6 text-white" />
                            </div>
                            <div>
                                <h2 id={titleId} className="text-xl font-bold text-white">Optimize Routes</h2>
                                <p id={descriptionId} className="text-sm text-white/90">Review a backend-generated route proposal</p>
                            </div>
                        </div>
                    </div>

                    {/* Content */}
                    <div className="p-6 space-y-4">
                        <div>
                            <label htmlFor={dateId} className="block text-sm font-medium text-stone-300 mb-2">
                                <Calendar className="w-4 h-4 inline mr-1" aria-hidden="true" />
                                Delivery Date
                            </label>
                            <input
                                id={dateId}
                                type="date"
                                value={selectedDate}
                                onChange={(e) => setSelectedDate(e.target.value)}
                                className="w-full px-4 py-2 bg-stone-800 border border-stone-700 rounded-lg text-stone-100 focus:border-emerald-500 transition-colors"
                            />
                        </div>

                        <div>
                            <label htmlFor={depotId} className="block text-sm font-medium text-stone-300 mb-2">
                                <MapPin className="w-4 h-4 inline mr-1" aria-hidden="true" />
                                Depot
                            </label>
                            <select
                                id={depotId}
                                value={selectedDepot}
                                aria-describedby={depotHelpId}
                                disabled={depotsLoading || depotsError || depots.length === 0}
                                onChange={(e) => setSelectedDepot(e.target.value)}
                                className="w-full px-4 py-2 bg-stone-800 border border-stone-700 rounded-lg text-stone-100 focus:border-emerald-500 transition-colors"
                            >
                                <option value="">{depotsLoading ? 'Loading depots…' : 'Select an active depot…'}</option>
                                {depots.map(depot => (
                                    <option key={depot.id} value={depot.id}>
                                        {depot.name}
                                    </option>
                                ))}
                            </select>
                            <div id={depotHelpId} aria-live="polite">
                                {depotsError && <p data-testid="optimize-depots-error" className="mt-2 text-xs text-amber-300">The API is not reachable. Start the connected backend, or use the independent Dispatch Lab.</p>}
                                {!depotsLoading && !depotsError && !depots.length && <p className="mt-2 text-xs text-amber-300">No active depots were returned by the backend.</p>}
                            </div>
                        </div>

                        {optimizeMutation.isSuccess && (
                            <div role="status" className="p-4 bg-emerald-900/20 border border-emerald-700/30 rounded-lg">
                                <div className="flex items-start gap-3">
                                    <CheckCircle className="w-5 h-5 text-emerald-500 flex-shrink-0 mt-0.5" aria-hidden="true" />
                                    <div className="flex-1">
                                        <h3 className="font-semibold text-emerald-400 mb-2">Route Proposal Ready</h3>
                                        <dl className="space-y-1 text-sm text-stone-300">
                                            <div className="flex justify-between">
                                                <dt>Routes Proposed:</dt>
                                                <dd className="font-mono text-emerald-400">{optimizeMutation.data?.routes?.length ?? 0}</dd>
                                            </div>
                                            <div className="flex justify-between">
                                                <dt>Stops Scheduled:</dt>
                                                <dd className="font-mono text-emerald-400">{optimizeMutation.data?.metrics?.total_orders_scheduled ?? 0}</dd>
                                            </div>
                                            <div className="flex justify-between items-center">
                                                <dt>Total Distance:</dt>
                                                <dd className="font-mono text-emerald-400">{optimizeMutation.data?.metrics?.total_distance_km?.toFixed(1) ?? '—'} km</dd>
                                            </div>
                                        </dl>
                                        <p className="text-xs text-emerald-200/80 mt-3">This endpoint returns route proposals. It does not commit an approved dispatch.</p>
                                    </div>
                                </div>
                            </div>
                        )}

                        {optimizeMutation.isError && (
                            <div role="alert" className="p-4 bg-red-900/20 border border-red-700/30 rounded-lg">
                                <div className="flex items-start gap-3">
                                    <XCircle className="w-5 h-5 text-red-400 flex-shrink-0 mt-0.5" aria-hidden="true" />
                                    <div>
                                        <h3 className="font-semibold text-red-300 mb-1">Optimization Failed</h3>
                                        <p className="text-sm text-stone-300">{describeQueryError(optimizeMutation.error)}</p>
                                    </div>
                                </div>
                            </div>
                        )}
                    </div>

                    {/* Actions */}
                    <div className="p-6 pt-0 flex gap-3">
                        <button
                            type="button"
                            onClick={onClose}
                            className="flex-1 px-4 py-2 bg-stone-800 hover:bg-stone-700 text-stone-200 rounded-lg transition-colors"
                            disabled={optimizeMutation.isPending}
                        >
                            {optimizeMutation.isSuccess ? 'Close' : 'Cancel'}
                        </button>
                        <button
                            type="button"
                            onClick={handleOptimize}
                            disabled={optimizeMutation.isPending || depotsLoading || depotsError || !selectedDepot}
                            className="flex-1 px-4 py-2 bg-gradient-to-r from-emerald-700 to-teal-700 hover:from-emerald-600 hover:to-teal-600 text-white rounded-lg transition-all disabled:opacity-60 disabled:cursor-not-allowed flex items-center justify-center gap-2 font-medium"
                        >
                            {optimizeMutation.isPending ? (
                                <>
                                    <Loader2 className="w-4 h-4 animate-spin motion-reduce:animate-none" aria-hidden="true" />
                                    Optimizing…
                                </>
                            ) : (
                                <>
                                    <Sparkles className="w-4 h-4" aria-hidden="true" />
                                    Optimize Routes
                                </>
                            )}
                        </button>
                    </div>
                </motion.div>
            </motion.div>
        </AnimatePresence>
    );
}
