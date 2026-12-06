import { CheckCircle2, RefreshCw, Ticket } from "lucide-react";
import type { Booking } from "../types";

interface BookingTicketProps {
  booking: Booking;
  onRefresh: () => void;
  onBookAnother: () => void;
}

export function BookingTicket({ booking, onRefresh, onBookAnother }: BookingTicketProps) {
  const isConfirmed = booking.status === "CONFIRMED";

  return (
    <div className="ticket-stub">
      <div className="ticket-top">
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start" }}>
          <div>
            <div
              style={{
                display: "inline-flex",
                alignItems: "center",
                gap: 6,
                padding: "4px 10px",
                borderRadius: 999,
                fontSize: "0.75rem",
                fontWeight: 700,
                background: isConfirmed ? "rgba(16, 185, 129, 0.18)" : "rgba(251, 191, 36, 0.18)",
                color: isConfirmed ? "#6ee7b7" : "#fde68a",
                border: `1px solid ${isConfirmed ? "rgba(16,185,129,0.4)" : "rgba(251,191,36,0.4)"}`,
              }}
            >
              <CheckCircle2 size={14} />
              <span>{booking.status}</span>
            </div>
            <h2
              style={{
                fontFamily: "var(--font-display)",
                fontSize: "1.9rem",
                margin: "12px 0 4px",
              }}
            >
              {booking.movie_title}
            </h2>
            <div style={{ color: "var(--text-secondary)", fontSize: "0.9rem" }}>
              {booking.theater_name} · {booking.screen_name}
            </div>
          </div>

          <div style={{ display: "flex", alignItems: "center", gap: 12 }}>
            <div style={{ textAlign: "right", fontFamily: "var(--font-mono)" }}>
              <div style={{ fontSize: "0.72rem", color: "var(--text-secondary)" }}>BOOKING CODE</div>
              <div style={{ fontSize: "1.2rem", fontWeight: 700, color: "#fde68a" }}>
                {booking.booking_code}
              </div>
            </div>
            <div className="ticket-seal">
              <img src="/logo.webp" alt="dont trust seal" />
            </div>
          </div>
        </div>
      </div>

      <div className="ticket-perforation" />

      <div className="ticket-bottom">
        <div
          style={{
            display: "grid",
            gridTemplateColumns: "repeat(2, minmax(0, 1fr))",
            gap: 16,
            marginBottom: 22,
          }}
        >
          <div>
            <div style={{ fontSize: "0.75rem", color: "var(--text-secondary)" }}>SHOWTIME</div>
            <div style={{ fontWeight: 600, marginTop: 4 }}>
              {new Date(booking.show_time).toLocaleString(undefined, {
                weekday: "short",
                month: "short",
                day: "numeric",
                hour: "2-digit",
                minute: "2-digit",
              })}
            </div>
          </div>
          <div>
            <div style={{ fontSize: "0.75rem", color: "var(--text-secondary)" }}>SEATS</div>
            <div style={{ fontFamily: "var(--font-mono)", fontWeight: 700, marginTop: 4 }}>
              {booking.seats.map((s) => `${s.seat_code} (${s.tier})`).join(", ")}
            </div>
          </div>
          <div>
            <div style={{ fontSize: "0.75rem", color: "var(--text-secondary)" }}>TOTAL AMOUNT</div>
            <div style={{ fontFamily: "var(--font-display)", fontWeight: 700, fontSize: "1.2rem", marginTop: 4 }}>
              ₹{(booking.amount_paise / 100).toFixed(2)}
            </div>
          </div>
          <div>
            <div style={{ fontSize: "0.75rem", color: "var(--text-secondary)" }}>RAZORPAY ORDER</div>
            <div style={{ fontFamily: "var(--font-mono)", fontSize: "0.82rem", marginTop: 4 }}>
              {booking.razorpay_order_id || "—"}
            </div>
          </div>
        </div>

        <div style={{ display: "flex", gap: 12, justifyContent: "flex-end", flexWrap: "wrap" }}>
          <button className="btn btn-ghost" type="button" onClick={onRefresh}>
            <RefreshCw size={15} />
            <span>Refresh Ticket</span>
          </button>
          <button className="btn btn-primary" type="button" onClick={onBookAnother}>
            <Ticket size={16} />
            <span>Book Another Show</span>
          </button>
        </div>
      </div>
    </div>
  );
}
