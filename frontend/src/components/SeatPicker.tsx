import { ArrowLeft, RefreshCw, ShieldCheck } from "lucide-react";
import type { Movie, Seat, ShowSeatsResponse, ShowSummary } from "../types";

interface SeatPickerProps {
  movie: Movie;
  show: ShowSummary;
  seatData: ShowSeatsResponse | null;
  selectedIds: number[];
  loading: boolean;
  onToggleSeat: (seatId: number) => void;
  onBack: () => void;
  onRefresh: () => void;
  onProceed: () => void;
}

const ROW_ORDER = ["A", "B", "C", "D", "E"];

export function SeatPicker({
  movie,
  show,
  seatData,
  selectedIds,
  loading,
  onToggleSeat,
  onBack,
  onRefresh,
  onProceed,
}: SeatPickerProps) {
  const seats = seatData?.seats || [];
  const selectedSet = new Set(selectedIds);
  const selectedSeats = seats.filter((s) => selectedSet.has(s.id));
  const totalPaise = selectedSeats.reduce((acc, s) => acc + s.price_paise, 0);

  const byRow: Record<string, Seat[]> = {};
  for (const row of ROW_ORDER) {
    byRow[row] = seats
      .filter((s) => s.row_label === row)
      .sort((a, b) => a.seat_number - b.seat_number);
  }

  return (
    <div>
      <div className="section-head">
        <div>
          <button className="btn btn-ghost" type="button" onClick={onBack} style={{ marginBottom: 12 }}>
            <ArrowLeft size={16} />
            <span>All Movies</span>
          </button>
          <h2 className="section-title">
            {movie.title} — {show.screen_name}
          </h2>
          <div style={{ color: "var(--text-secondary)", fontSize: "0.9rem", marginTop: 4 }}>
            {show.theater_name} ·{" "}
            {new Date(show.show_time).toLocaleString(undefined, {
              weekday: "short",
              month: "short",
              day: "numeric",
              hour: "2-digit",
              minute: "2-digit",
            })}
          </div>
        </div>

        <button className="btn btn-ghost" type="button" onClick={onRefresh} disabled={loading}>
          <RefreshCw size={15} />
          <span>Refresh Seats</span>
        </button>
      </div>

      <div className="seat-picker-card">
        {loading && !seatData ? (
          <div style={{ textAlign: "center", padding: 48 }}>Loading 50-seat theatre layout...</div>
        ) : (
          <>
            <div className="screen-arc-wrap">
              <div className="screen-arc" />
              <div className="screen-label">SCREEN THIS WAY · DOLBY ATMOS</div>
            </div>

            <div className="seat-grid-rows">
              {ROW_ORDER.map((rowLabel) => {
                const rowSeats = byRow[rowLabel] || [];
                const tier = rowSeats[0]?.tier || "";
                const priceInr = rowSeats[0] ? Math.round(rowSeats[0].price_paise / 100) : 0;
                const leftHalf = rowSeats.slice(0, 5);
                const rightHalf = rowSeats.slice(5, 10);

                return (
                  <div className="seat-row" key={rowLabel}>
                    <div className="row-tag">
                      <div>Row {rowLabel}</div>
                      <div style={{ fontSize: "0.66rem", color: "var(--text-muted)" }}>
                        {tier} ₹{priceInr}
                      </div>
                    </div>

                    <div className="seat-group">
                      {leftHalf.map((seat) => renderSeatButton(seat, selectedSet, onToggleSeat))}
                    </div>

                    <div className="aisle-gap" />

                    <div className="seat-group">
                      {rightHalf.map((seat) => renderSeatButton(seat, selectedSet, onToggleSeat))}
                    </div>
                  </div>
                );
              })}
            </div>

            <div className="seat-legend">
              <div className="legend-item">
                <span
                  className="legend-box"
                  style={{
                    background: "rgba(16, 185, 129, 0.14)",
                    border: "1px solid rgba(16, 185, 129, 0.5)",
                  }}
                />
                <span>Available ({seatData?.available_count ?? 0})</span>
              </div>
              <div className="legend-item">
                <span
                  className="legend-box"
                  style={{ background: "linear-gradient(135deg, #f59e0b, #ea580c)" }}
                />
                <span>Selected ({selectedSeats.length})</span>
              </div>
              <div className="legend-item">
                <span
                  className="legend-box"
                  style={{
                    background: "rgba(251, 191, 36, 0.14)",
                    border: "1px solid rgba(251, 191, 36, 0.4)",
                  }}
                />
                <span>Held ({seatData?.held_count ?? 0})</span>
              </div>
              <div className="legend-item">
                <span
                  className="legend-box"
                  style={{
                    background: "rgba(255, 255, 255, 0.06)",
                    border: "1px solid rgba(255, 255, 255, 0.14)",
                  }}
                />
                <span>Booked ({seatData?.booked_count ?? 0})</span>
              </div>
            </div>

            <div className="checkout-bar">
              <div>
                <div style={{ fontSize: "0.84rem", color: "var(--text-secondary)" }}>
                  {selectedSeats.length > 0
                    ? `Selected: ${selectedSeats.map((s) => s.seat_code).join(", ")}`
                    : "Click any green seat to reserve (5-minute hold)"}
                </div>
                <div style={{ fontFamily: "var(--font-display)", fontSize: "1.35rem", fontWeight: 700 }}>
                  Total: ₹{(totalPaise / 100).toFixed(2)}
                </div>
              </div>

              <button
                className="btn btn-primary"
                type="button"
                disabled={selectedSeats.length === 0}
                onClick={onProceed}
              >
                <ShieldCheck size={17} />
                <span>Proceed to Checkout ({selectedSeats.length})</span>
              </button>
            </div>
          </>
        )}
      </div>
    </div>
  );
}

function renderSeatButton(
  seat: Seat,
  selectedSet: Set<number>,
  onToggleSeat: (seatId: number) => void
) {
  const isSelected = selectedSet.has(seat.id);
  const isAvailable = seat.status === "AVAILABLE";
  const isHeld = seat.status === "HELD" || seat.status === "PENDING";

  let cls = "seat-btn";
  if (isSelected) cls += " selected";
  else if (isHeld) cls += " held";
  else if (!isAvailable) cls += " booked";

  return (
    <button
      key={seat.id}
      type="button"
      className={cls}
      disabled={!isAvailable}
      onClick={() => onToggleSeat(seat.id)}
      title={`${seat.seat_code} · ${seat.tier} · ₹${(seat.price_paise / 100).toFixed(0)} (${seat.status})`}
    >
      {seat.seat_code}
    </button>
  );
}
