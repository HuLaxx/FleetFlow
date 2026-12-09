import Link from 'next/link';
import { SiteHeader } from '@/components/site/site-header';
import { SiteFooter } from '@/components/site/site-footer';

/** 404 for unknown routes: says what happened and offers the real destinations. */
export default function NotFound() {
  return (
    <div className="ff-v2 flex min-h-screen flex-col text-stone-100">
      <SiteHeader />
      <main
        id="main-content"
        tabIndex={-1}
        data-testid="not-found"
        className="mx-auto flex w-full max-w-3xl flex-1 flex-col justify-center gap-6 px-6 pb-20 pt-40"
      >
        <p className="font-mono text-xs uppercase tracking-[.24em] text-[#9dceb2]">404 · Route not found</p>
        <h1 className="text-[clamp(2.2rem,5vw,3.6rem)] font-semibold leading-[1.02] tracking-[-.05em] text-[#eaf2ed]">
          This stop is not on any route.
        </h1>
        <p className="max-w-xl text-base leading-relaxed text-stone-300">
          The page you asked for does not exist or has moved. These are the pages that do.
        </p>
        <nav aria-label="Suggested pages">
          <ul className="flex flex-wrap gap-3">
            <li>
              <Link href="/" className="inline-flex rounded-full bg-emerald-500 px-5 py-2.5 text-sm font-semibold text-stone-950 hover:bg-emerald-400">
                Back to home
              </Link>
            </li>
            <li>
              <Link href="/demo" className="inline-flex rounded-full border border-stone-600 px-5 py-2.5 text-sm font-semibold text-stone-100 hover:border-emerald-400">
                Open the Dispatch Lab
              </Link>
            </li>
            <li>
              <Link href="/architecture" className="inline-flex rounded-full border border-stone-600 px-5 py-2.5 text-sm font-semibold text-stone-100 hover:border-emerald-400">
                Read the architecture
              </Link>
            </li>
          </ul>
        </nav>
      </main>
      <SiteFooter />
    </div>
  );
}
