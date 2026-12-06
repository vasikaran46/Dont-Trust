import { Sparkles, Ticket } from "lucide-react";
import type { HealthStatus } from "../types";

interface HeaderProps {
  health: HealthStatus | null;
  onGoHome: () => void;
  onOpenAgent: () => void;
}

export function Header({ health, onGoHome, onOpenAgent }: HeaderProps) {
  const status = health?.status ?? "healthy";

  return (
    <header className="top-header">
      <div className="container header-inner">
        <button className="brand" onClick={onGoHome} type="button">
          <div className="brand-mark">
            <img src="/logo.webp" alt="dont trust logo" className="brand-logo-img" />
          </div>
          <div>
            <div className="brand-title">dont trust</div>
            <div className="brand-sub">Chennai Cinema Booking</div>
          </div>
        </button>

        <div className="header-actions">
          <div className="health-pill" title="Live /health telemetry">
            <span className={`health-dot ${status}`} />
            <span>
              {status.toUpperCase()} {health?.version ? `· v${health.version}` : ""}
            </span>
          </div>

          <button className="btn btn-ghost" onClick={onGoHome} type="button">
            <Ticket size={16} />
            <span>Shows</span>
          </button>

          <button className="btn btn-agent" onClick={onOpenAgent} type="button">
            <Sparkles size={16} />
            <span>AI Booking Agent</span>
          </button>
        </div>
      </div>
    </header>
  );
}
