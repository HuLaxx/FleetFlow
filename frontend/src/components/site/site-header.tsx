'use client';

import Link from 'next/link';
import { usePathname } from 'next/navigation';
import { useState, useEffect } from 'react';
import { Menu, X, Github, Truck, ExternalLink } from 'lucide-react';

const navLinks = [
    { href: '/', label: 'Home' },
    { href: '/portfolio', label: 'Portfolio' },
    { href: '/architecture', label: 'Architecture' },
    { href: '/tech-stack', label: 'Tech Stack' },
    { href: '/tracking', label: 'GPS Console' },
    { href: '/demo', label: 'Seeded Demo', highlight: true },
];

export function SiteHeader() {
    const [mobileMenuOpen, setMobileMenuOpen] = useState(false);
    const [scrolled, setScrolled] = useState(false);
    const pathname = usePathname();

    // Scroll listener to toggle glassmorphism effect
    useEffect(() => {
        const handleScroll = () => {
            setScrolled(window.scrollY > 20);
        };
        window.addEventListener('scroll', handleScroll);
        return () => window.removeEventListener('scroll', handleScroll);
    }, []);

    return (
        <>
        <a href="#main-content" className="ff-skip-link">Skip to main content</a>
        <header
            className={`fixed top-4 left-0 right-0 z-50 transition-all duration-300 px-4 flex justify-center`}
        >
            <div
                className={`w-full max-w-6xl transition-all duration-300 rounded-2xl border ${scrolled
                    ? 'bg-[#0b171b] md:bg-stone-950/90 backdrop-blur-xl border-[#31534a] md:border-stone-800 shadow-xl shadow-black/20 py-1'
                    : 'bg-[#0b171b] md:bg-transparent border-[#31534a] md:border-transparent py-2'
                    }`}
            >
                <div className="px-6 flex items-center justify-between h-14">
                    {/* Logo Section */}
                    <div className="flex items-center gap-4">
                        <Link href="/" aria-label="FleetFlow home" className="flex items-center gap-3 group">
                            <div aria-hidden="true" className="w-9 h-9 rounded-xl bg-gradient-to-br from-stone-800 to-stone-900 flex items-center justify-center shadow-lg shadow-black/20 group-hover:shadow-emerald-900/20 group-hover:scale-105 transition-all border border-white/5">
                                <Truck className="w-5 h-5 text-emerald-500" />
                            </div>
                            <div className="flex flex-col">
                                <span className="text-lg font-bold bg-gradient-to-r from-emerald-200 to-emerald-500 bg-clip-text text-transparent">
                                    FleetFlow
                                </span>
                            </div>
                        </Link>

                        {/* Credit (Desktop only) */}
                        <div className="hidden lg:flex items-center gap-3">
                            <span aria-hidden="true" className="text-stone-700">|</span>
                            <a
                                href="https://hulax.vercel.app"
                                target="_blank"
                                rel="noreferrer"
                                className="group flex flex-col items-center gap-0 text-center leading-tight"
                            >
                                <span className="hulax-credit-label text-[0.55rem] text-emerald-100/60 transition-all group-hover:text-emerald-100/80">
                                    A Project By
                                </span>
                                <span className="hulax-credit hulax-credit-gradient text-[0.85rem] transition-all group-hover:font-semibold">
                                    HuLaX
                                </span>
                                <span className="sr-only"> (opens in a new tab)</span>
                            </a>
                        </div>
                    </div>

                    {/* Desktop Navigation */}
                    <nav aria-label="Main" className="hidden md:flex items-center gap-1">
                        {navLinks.map((link) => {
                            const isActive = pathname === link.href;

                            // Highlighted 'Call to Action' button style
                            if (link.highlight) {
                                return (
                                    <Link
                                        key={link.href}
                                        href={link.href}
                                        aria-current={isActive ? 'page' : undefined}
                                        className="ml-2 flex items-center gap-2 px-5 py-2 text-sm font-medium bg-gradient-to-r from-emerald-600 to-emerald-500 text-stone-900 rounded-full hover:from-emerald-500 hover:to-emerald-400 transition-all shadow-lg shadow-emerald-500/20 hover:shadow-emerald-500/40"
                                    >
                                        {link.label}
                                        <ExternalLink aria-hidden="true" className="w-3 h-3 text-stone-900/70" />
                                    </Link>
                                );
                            }

                            // Standard Nav Link style
                            return (
                                <Link
                                    key={link.href}
                                    href={link.href}
                                    aria-current={isActive ? 'page' : undefined}
                                    className={`px-4 py-2 text-sm transition-all rounded-full hover:bg-stone-800/50 ${isActive
                                        ? 'text-emerald-500 font-medium'
                                        : 'text-stone-400 hover:text-emerald-200'
                                        }`}
                                >
                                    {link.label}
                                </Link>
                            );
                        })}
                    </nav>

                    {/* Desktop Actions (Socials) */}
                    <div className="hidden md:flex items-center gap-3">
                        <a
                            href="https://github.com/HuLaxx/FleetFlow"
                            target="_blank"
                            rel="noopener noreferrer"
                            className="flex items-center gap-2 px-3 py-2 text-sm text-stone-400 hover:text-stone-100 transition-colors rounded-full hover:bg-stone-800/50"
                        >
                            <Github aria-hidden="true" className="w-4 h-4" />
                            <span>GitHub<span className="sr-only"> (opens in a new tab)</span></span>
                        </a>
                    </div>

                    {/* Mobile Menu Toggle */}
                    <button
                        type="button"
                        onClick={() => setMobileMenuOpen(!mobileMenuOpen)}
                        aria-expanded={mobileMenuOpen}
                        aria-controls="ff-mobile-menu"
                        aria-label={mobileMenuOpen ? 'Close menu' : 'Open menu'}
                        className="md:hidden p-2 text-stone-400 hover:text-stone-100 hover:bg-stone-800 rounded-lg transition-colors"
                    >
                        {mobileMenuOpen ? <X aria-hidden="true" className="w-6 h-6" /> : <Menu aria-hidden="true" className="w-6 h-6" />}
                    </button>
                </div>

                {/* Mobile Dropdown Menu */}
                {mobileMenuOpen && (
                    <div id="ff-mobile-menu" className="md:hidden px-4 pb-4 pt-2 border-t border-stone-800">
                        <nav aria-label="Main (mobile)" className="flex flex-col gap-1">
                            {navLinks.map((link) => (
                                <Link
                                    key={link.href}
                                    href={link.href}
                                    onClick={() => setMobileMenuOpen(false)}
                                    aria-current={pathname === link.href ? 'page' : undefined}
                                    className={`px-4 py-3 text-sm rounded-lg transition-colors ${pathname === link.href
                                        ? 'text-emerald-400 bg-emerald-900/10'
                                        : 'text-stone-400 hover:text-stone-100 hover:bg-stone-800/50'
                                        }`}
                                >
                                    {link.label}
                                </Link>
                            ))}
                            <a
                                href="https://github.com/HuLaxx/FleetFlow"
                                target="_blank"
                                rel="noopener noreferrer"
                                className="flex items-center gap-2 px-4 py-3 text-sm text-stone-400 hover:text-stone-100"
                            >
                                <Github aria-hidden="true" className="w-4 h-4" />
                                GitHub<span className="sr-only"> (opens in a new tab)</span>
                            </a>
                        </nav>
                    </div>
                )}
            </div>
        </header>
        </>
    );
}
