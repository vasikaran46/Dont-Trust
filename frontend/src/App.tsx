import { useCallback, useEffect, useState } from "react";
import { api } from "./api/client";
import { AgentChatDrawer } from "./components/AgentChatDrawer";
import { BookingTicket } from "./components/BookingTicket";
import { CheckoutModal } from "./components/CheckoutModal";
import { Header } from "./components/Header";
import { MovieGrid } from "./components/MovieGrid";
import { SeatPicker } from "./components/SeatPicker";
import type { Booking, HealthStatus, Movie, ShowSeatsResponse, ShowSummary } from "./types";

type ViewState = "movies" | "seats" | "ticket";

export function App() {
  const [view, setView] = useState<ViewState>("movies");
  const [health, setHealth] = useState<HealthStatus | null>(null);
  const [movies, setMovies] = useState<Movie[]>([]);
  const [loadingMovies, setLoadingMovies] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [activeMovie, setActiveMovie] = useState<Movie | null>(null);
  const [activeShow, setActiveShow] = useState<ShowSummary | null>(null);
  const [seatData, setSeatData] = useState<ShowSeatsResponse | null>(null);
  const [loadingSeats, setLoadingSeats] = useState(false);
  const [selectedSeatIds, setSelectedSeatIds] = useState<number[]>([]);

  const [checkoutOpen, setCheckoutOpen] = useState(false);
  const [pendingBooking, setPendingBooking] = useState<Booking | null>(null);
  const [confirmedBooking, setConfirmedBooking] = useState<Booking | null>(null);
  const [agentOpen, setAgentOpen] = useState(false);

  const loadMoviesAndHealth = useCallback(async () => {
    try {
      setError(null);
      setLoadingMovies(true);
      const [m, h] = await Promise.all([
        api.getMovies(),
        api.getHealth().catch(() => null),
      ]);
      setMovies(m);
      if (h) setHealth(h);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load movies");
    } finally {
      setLoadingMovies(false);
    }
  }, []);

  useEffect(() => {
    loadMoviesAndHealth();
  }, [loadMoviesAndHealth]);

  const loadSeats = useCallback(async (showId: number) => {
    try {
      setError(null);
      setLoadingSeats(true);
      const data = await api.getShowSeats(showId);
      setSeatData(data);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load seat map");
    } finally {
      setLoadingSeats(false);
    }
  }, []);

  function handleSelectShow(movie: Movie, show: ShowSummary) {
    setActiveMovie(movie);
    setActiveShow(show);
    setSelectedSeatIds([]);
    setPendingBooking(null);
    setView("seats");
    loadSeats(show.id);
  }

  function handleToggleSeat(seatId: number) {
    setSelectedSeatIds((prev) =>
      prev.includes(seatId) ? prev.filter((id) => id !== seatId) : [...prev, seatId]
    );
  }

  function handleGoHome() {
    setView("movies");
    setSelectedSeatIds([]);
    setPendingBooking(null);
    loadMoviesAndHealth();
  }

  const selectedSeats = (seatData?.seats || []).filter((s) =>
    selectedSeatIds.includes(s.id)
  );

  return (
    <div className="app-shell">
      <Header
        health={health}
        onGoHome={handleGoHome}
        onOpenAgent={() => setAgentOpen(true)}
      />

      <main className="main-content">
        <div className="container">
          {error && <div className="alert-banner">{error}</div>}

          {view === "movies" && (
            <MovieGrid
              movies={movies}
              loading={loadingMovies}
              onSelectShow={handleSelectShow}
              onOpenAgent={() => setAgentOpen(true)}
            />
          )}

          {view === "seats" && activeMovie && activeShow && (
            <SeatPicker
              movie={activeMovie}
              show={activeShow}
              seatData={seatData}
              selectedIds={selectedSeatIds}
              loading={loadingSeats}
              onToggleSeat={handleToggleSeat}
              onBack={handleGoHome}
              onRefresh={() => loadSeats(activeShow.id)}
              onProceed={() => {
                setPendingBooking(null);
                setCheckoutOpen(true);
              }}
            />
          )}

          {view === "ticket" && confirmedBooking && (
            <BookingTicket
              booking={confirmedBooking}
              onRefresh={async () => {
                const fresh = await api.getBooking(confirmedBooking.id);
                setConfirmedBooking(fresh);
              }}
              onBookAnother={handleGoHome}
            />
          )}
        </div>
      </main>

      {checkoutOpen && (pendingBooking || (activeMovie && activeShow)) && (
        <CheckoutModal
          showId={pendingBooking?.show_id ?? activeShow!.id}
          movieTitle={pendingBooking?.movie_title ?? activeMovie!.title}
          selectedSeats={selectedSeats}
          existingBooking={pendingBooking}
          onClose={() => {
            setCheckoutOpen(false);
            if (activeShow) loadSeats(activeShow.id);
          }}
          onBookingCreated={(b) => {
            setPendingBooking(b);
            if (activeShow) loadSeats(activeShow.id);
          }}
          onConfirmed={(b) => {
            setCheckoutOpen(false);
            setPendingBooking(null);
            setConfirmedBooking(b);
            setView("ticket");
          }}
        />
      )}

      <AgentChatDrawer
        open={agentOpen}
        onClose={() => setAgentOpen(false)}
        onPayBooking={(b) => {
          setAgentOpen(false);
          setPendingBooking(b);
          setCheckoutOpen(true);
        }}
      />

      <footer className="site-footer">
        <div className="container footer-inner">
          <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
            <div className="brand-mark" style={{ width: 32, height: 32, borderRadius: 9 }}>
              <img src="/logo.webp" alt="dont trust logo" className="brand-logo-img" style={{ borderRadius: 7 }} />
            </div>
            <div>
              <span style={{ fontFamily: "var(--font-display)", fontWeight: 700 }}>dont trust</span>
              <span style={{ color: "var(--text-secondary)", fontSize: "0.82rem", marginLeft: 10 }}>
                Chennai Cinema Booking · Razorpay Test Mode
              </span>
            </div>
          </div>
          <div style={{ fontSize: "0.78rem", color: "var(--text-muted)", fontFamily: "var(--font-mono)" }}>
            Sentinel Target App · {health?.version ? `v${health.version}` : "v1.0.0"}
          </div>
        </div>
      </footer>
    </div>
  );
}

export default App;
