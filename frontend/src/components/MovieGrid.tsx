import { Clock, MapPin, Sparkles, Star, Ticket } from "lucide-react";
import type { Movie, ShowSummary } from "../types";

interface MovieGridProps {
  movies: Movie[];
  loading: boolean;
  onSelectShow: (movie: Movie, show: ShowSummary) => void;
  onOpenAgent: () => void;
}

const POSTER_THEMES: Record<string, { gradient: string; pattern: string }> = {
  amaran: {
    gradient: "linear-gradient(135deg, #27150a 0%, #92400e 48%, #f59e0b 100%)",
    pattern: "radial-gradient(circle at 85% 20%, rgba(254, 243, 199, 0.28), transparent 45%)",
  },
  maharaja: {
    gradient: "linear-gradient(135deg, #1b0b12 0%, #881337 52%, #e11d48 100%)",
    pattern: "radial-gradient(circle at 80% 25%, rgba(255, 228, 230, 0.25), transparent 45%)",
  },
  "lubber-pandhu": {
    gradient: "linear-gradient(135deg, #06211a 0%, #065f46 52%, #10b981 100%)",
    pattern: "radial-gradient(circle at 80% 20%, rgba(209, 250, 229, 0.26), transparent 45%)",
  },
  leo: {
    gradient: "linear-gradient(135deg, #1d100b 0%, #9a3412 52%, #f97316 100%)",
    pattern: "radial-gradient(circle at 85% 25%, rgba(255, 237, 213, 0.26), transparent 45%)",
  },
  jailer: {
    gradient: "linear-gradient(135deg, #101428 0%, #854d0e 52%, #eab308 100%)",
    pattern: "radial-gradient(circle at 80% 20%, rgba(254, 249, 195, 0.25), transparent 45%)",
  },
};

function formatShowTime(iso: string): string {
  const dt = new Date(iso);
  return dt.toLocaleString(undefined, {
    weekday: "short",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export function MovieGrid({ movies, loading, onSelectShow, onOpenAgent }: MovieGridProps) {
  const totalShows = movies.reduce((acc, m) => acc + m.shows.length, 0);
  const totalOpenSeats = movies.reduce(
    (acc, m) => acc + m.shows.reduce((sAcc, s) => sAcc + s.available_seats, 0),
    0
  );

  return (
    <div>
      <section className="hero-banner">
        <div>
          <div className="hero-badge">
            <Sparkles size={13} />
            <span>Kollywood Premiere Experience</span>
          </div>
          <h1 className="hero-title">Book Tamil Blockbusters in Dolby Atmos &amp; IMAX</h1>
          <p className="hero-subtitle">
            Pick your showtime, lock seats for 5 minutes with live availability, check out with
            Razorpay test payments, or let our AI Booking Concierge reserve seats in natural language.
          </p>
          <div style={{ display: "flex", gap: "12px", flexWrap: "wrap" }}>
            <button
              className="btn btn-primary"
              type="button"
              onClick={() => {
                const first = movies[0];
                if (first && first.shows[0]) {
                  onSelectShow(first, first.shows[0]);
                }
              }}
              disabled={!movies.length}
            >
              <Ticket size={17} />
              <span>Quick Pick First Show</span>
            </button>
            <button className="btn btn-agent" type="button" onClick={onOpenAgent}>
              <Sparkles size={17} />
              <span>Ask AI Agent to Book</span>
            </button>
          </div>
        </div>

        <div className="hero-right-col">
          <div className="hero-brand-card">
            <div className="hero-logo-medallion">
              <img src="/logo.webp" alt="dont trust emblem" />
            </div>
            <div>
              <div style={{ fontFamily: "var(--font-display)", fontWeight: 800, fontSize: "1.15rem" }}>
                dont trust Cinemas
              </div>
              <div style={{ fontSize: "0.82rem", color: "var(--text-secondary)", marginTop: 2 }}>
                Verified 5-minute seat holds · Test-mode Razorpay · AI Concierge
              </div>
            </div>
          </div>

          <div className="hero-metrics-strip">
            <div className="hero-stat">
              <div className="hero-stat-value">{movies.length || 5}</div>
              <div className="hero-stat-label">Now Showing</div>
            </div>
            <div className="hero-stat">
              <div className="hero-stat-value">{totalShows || 15}</div>
              <div className="hero-stat-label">Daily Shows</div>
            </div>
            <div className="hero-stat">
              <div className="hero-stat-value">{totalOpenSeats}</div>
              <div className="hero-stat-label">Open Seats</div>
            </div>
          </div>
        </div>
      </section>

      <div className="section-head">
        <div>
          <h2 className="section-title">Now Showing in Chennai</h2>
          <span style={{ fontSize: "0.86rem", color: "var(--text-secondary)" }}>
            Select any showtime below to open the 50-seat theatre layout
          </span>
        </div>
      </div>

      {loading ? (
        <div className="seat-picker-card" style={{ textAlign: "center", padding: "48px" }}>
          Loading movies and live showtimes...
        </div>
      ) : (
        <div className="movies-grid">
          {movies.map((movie) => {
            const theme = POSTER_THEMES[movie.slug] || POSTER_THEMES.amaran;
            return (
              <article className="movie-card" key={movie.id}>
                <div
                  className="poster-frame"
                  style={{ backgroundImage: `${theme.pattern}, ${theme.gradient}` }}
                >
                  <div className="poster-top-tags">
                    <span className="pill-badge">
                      {movie.language} · {movie.certificate}
                    </span>
                    <span className="pill-badge" style={{ color: "#fde68a" }}>
                      <Star size={12} fill="#f59e0b" color="#f59e0b" />
                      {movie.rating.toFixed(1)}
                    </span>
                  </div>

                  <div className="poster-title-block">
                    <h3 className="poster-title">{movie.title}</h3>
                    <div className="poster-meta">
                      {movie.genre} · {movie.duration_mins}m · {movie.release_year}
                    </div>
                  </div>
                </div>

                <div className="movie-body">
                  <p className="movie-synopsis">{movie.synopsis}</p>

                  <div className="showtimes-list">
                    {movie.shows.map((show) => (
                      <button
                        key={show.id}
                        className="showtime-btn"
                        type="button"
                        onClick={() => onSelectShow(movie, show)}
                      >
                        <div className="showtime-left">
                          <span className="showtime-time">
                            <Clock
                              size={13}
                              style={{ display: "inline", marginRight: 5, verticalAlign: "-2px" }}
                            />
                            {formatShowTime(show.show_time)}
                          </span>
                          <span className="showtime-venue">
                            <MapPin
                              size={12}
                              style={{ display: "inline", marginRight: 4, verticalAlign: "-2px" }}
                            />
                            {show.theater_name} · {show.screen_name}
                          </span>
                        </div>
                        <span className="showtime-seats">{show.available_seats} left</span>
                      </button>
                    ))}
                  </div>
                </div>
              </article>
            );
          })}
        </div>
      )}
    </div>
  );
}
