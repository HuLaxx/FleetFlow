"use client";

import { AlertTriangle, ArrowRight, Github } from "lucide-react";
import { useApiHealth } from "@/hooks/use-api-health";

export function DemoNotice() {
  // Shared, polled /api/health probe: "checking" renders as offline styling
  // so the notice never claims the API is reachable before it has been verified.
  const isLive = useApiHealth() === "online";

  return (
    <div
      role="status"
      aria-live="polite"
      data-testid="demo-api-status"
      className={`bg-gradient-to-r ${
        isLive
          ? "from-emerald-900/40 via-emerald-800/30 to-emerald-900/40 border-emerald-500/40"
          : "from-amber-900/30 via-stone-900/40 to-amber-900/20 border-amber-500/40"
      } border rounded-2xl p-5`}
    >
      <div className="flex flex-col md:flex-row md:items-center gap-4">
        <div className="flex items-center gap-3">
          <div
            className={`w-10 h-10 rounded-xl ${
              isLive ? "bg-emerald-500/20" : "bg-amber-500/20"
            } flex items-center justify-center`}
          >
            {isLive ? (
              <span className="h-3 w-3 rounded-full bg-emerald-400 animate-pulse" />
            ) : (
              <AlertTriangle className="w-5 h-5 text-amber-400" />
            )}
          </div>
          <div>
            <h2 className={`${isLive ? "text-emerald-200" : "text-amber-200"} font-bold`}>
              {isLive ? "Seeded Demo · API reachable" : "Seeded Demo · API offline"}
            </h2>
            <p className={`${isLive ? "text-emerald-300/70" : "text-amber-300/70"} text-xs`}>
              {isLive ? "API health is reachable; this map still uses fixtures" : "Sample vehicles, routes and stops; not real GPS"}
            </p>
          </div>
        </div>

        <div className="flex-1 md:text-center">
          <p className={`${isLive ? "text-emerald-100/80" : "text-amber-100/80"} text-sm`}>
            {isLive ? (
              <>
                API reachable does not verify{" "}
                <span className="text-emerald-300 font-semibold">Kafka or WebSocket delivery</span>
              </>
            ) : (
              <>
                Seeded display only. Local stack requires{" "}
                <span className="text-amber-300 font-semibold">PostGIS + Kafka + API</span>
              </>
            )}
          </p>
        </div>

        <a
          href="https://github.com/HuLaxx/FleetFlow"
          target="_blank"
          rel="noopener noreferrer"
          className={`inline-flex items-center gap-2 px-4 py-2.5 ${
            isLive
              ? "bg-emerald-500/20 hover:bg-emerald-500/30 border-emerald-500/50"
              : "bg-amber-500/20 hover:bg-amber-500/30 border-amber-500/50"
          } border rounded-xl ${isLive ? "text-emerald-100" : "text-amber-100"} font-medium text-sm transition-all hover:scale-[1.02]`}
        >
          <Github className="w-4 h-4" />
          {isLive ? "View Source" : "Clone & Run Locally"}
          <ArrowRight className="w-3 h-3" />
        </a>
      </div>
    </div>
  );
}
