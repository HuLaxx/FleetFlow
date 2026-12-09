'use client';

import { useEffect } from 'react';
import Link from 'next/link';
import { AlertTriangle, RotateCw } from 'lucide-react';

/**
 * Route-level error boundary. A render error in one page shows this panel
 * (inside the root layout) instead of a blank screen. Only the opaque digest
 * is shown; the message and stack stay in the server and browser logs.
 */
export default function RouteError({ error, reset }: { error: Error & { digest?: string }; reset: () => void }) {
  useEffect(() => {
    console.error('FleetFlow route error', error);
  }, [error]);

  return (
    <main
      id="main-content"
      tabIndex={-1}
      data-testid="route-error"
      className="ff-v2 mx-auto flex min-h-[70svh] w-full max-w-2xl flex-col justify-center gap-5 px-6 py-24 text-stone-100"
    >
      <div role="alert" className="flex flex-col gap-4">
        <p className="flex items-center gap-2 font-mono text-xs uppercase tracking-[.24em] text-amber-300">
          <AlertTriangle aria-hidden="true" className="h-4 w-4" /> Something went wrong
        </p>
        <h1 className="text-[clamp(2rem,4.5vw,3.2rem)] font-semibold leading-[1.05] tracking-[-.05em] text-[#eaf2ed]">
          This view failed to render.
        </h1>
        <p className="text-base leading-relaxed text-stone-300">
          The rest of FleetFlow still works. Try the view again, or go back to the home page.
          {error.digest ? <> Reference: <code className="font-mono text-stone-200">{error.digest}</code></> : null}
        </p>
      </div>
      <div className="flex flex-wrap gap-3">
        <button
          type="button"
          onClick={reset}
          className="inline-flex items-center gap-2 rounded-full bg-emerald-500 px-5 py-2.5 text-sm font-semibold text-stone-950 hover:bg-emerald-400"
        >
          <RotateCw aria-hidden="true" className="h-4 w-4" /> Try again
        </button>
        <Link href="/" className="inline-flex rounded-full border border-stone-600 px-5 py-2.5 text-sm font-semibold text-stone-100 hover:border-emerald-400">
          Back to home
        </Link>
      </div>
    </main>
  );
}
