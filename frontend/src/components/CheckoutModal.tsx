import { useEffect, useState } from "react";
import { Clock, CreditCard, ShieldCheck, X } from "lucide-react";
import { api } from "../api/client";
import type { Booking, Seat } from "../types";

interface CheckoutModalProps {
  showId: number;
  movieTitle: string;
  selectedSeats: Seat[];
  existingBooking: Booking | null;
  onClose: () => void;
  onBookingCreated: (booking: Booking) => void;
  onConfirmed: (booking: Booking) => void;
}

declare global {
  interface Window {
    Razorpay?: new (options: Record<string, unknown>) => { open: () => void };
  }
}

function loadRazorpayScript(): Promise<boolean> {
  if (window.Razorpay) return Promise.resolve(true);
  return new Promise((resolve) => {
    const script = document.createElement("script");
    script.src = "https://checkout.razorpay.com/v1/checkout.js";
    script.onload = () => resolve(true);
    script.onerror = () => resolve(false);
    document.body.appendChild(script);
  });
}

export function CheckoutModal({
  showId,
  movieTitle,
  selectedSeats,
  existingBooking,
  onClose,
  onBookingCreated,
  onConfirmed,
}: CheckoutModalProps) {
  const [name, setName] = useState("Arjun Vijay");
  const [email, setEmail] = useState("arjun@donttrust.app");
  const [phone, setPhone] = useState("+919876543210");
  const [booking, setBooking] = useState<Booking | null>(existingBooking);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [secondsLeft, setSecondsLeft] = useState<number>(300);

  useEffect(() => {
    setBooking(existingBooking);
  }, [existingBooking]);

  useEffect(() => {
    if (!booking?.hold_expires_at) return;
    const tick = () => {
      const diff = Math.max(
        0,
        Math.floor((new Date(booking.hold_expires_at).getTime() - Date.now()) / 1000)
      );
      setSecondsLeft(diff);
    };
    tick();
    const timer = window.setInterval(tick, 1000);
    return () => window.clearInterval(timer);
  }, [booking?.hold_expires_at]);

  const totalPaise = booking
    ? booking.amount_paise
    : selectedSeats.reduce((acc, s) => acc + s.price_paise, 0);

  async function handleHoldSeats(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const created = await api.createBooking({
        show_id: showId,
        seat_ids: selectedSeats.map((s) => s.id),
        customer_name: name,
        customer_email: email,
        customer_phone: phone,
      });
      setBooking(created);
      onBookingCreated(created);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to hold seats");
    } finally {
      setBusy(false);
    }
  }

  async function handleRazorpayPay() {
    if (!booking?.razorpay_order_id) return;
    setBusy(true);
    setError(null);

    try {
      const loaded = await loadRazorpayScript();
      const keyId =
        booking.razorpay_key_id ||
        (import.meta.env.VITE_RAZORPAY_KEY_ID as string | undefined) ||
        "";

      if (!loaded || !window.Razorpay || keyId.includes("placeholder")) {
        setError(
          "Configure a live Razorpay test key (rzp_test_...) in .env to open the Razorpay Checkout modal, or complete payment verification via API / webhooks."
        );
        setBusy(false);
        return;
      }

      const rzp = new window.Razorpay({
        key: keyId,
        amount: booking.amount_paise,
        currency: booking.currency || "INR",
        name: "dont trust Cinemas",
        description: `${booking.movie_title} (${booking.booking_code})`,
        order_id: booking.razorpay_order_id,
        prefill: { name, email, contact: phone },
        theme: { color: "#f59e0b" },
        handler: async (response: {
          razorpay_order_id: string;
          razorpay_payment_id: string;
          razorpay_signature: string;
        }) => {
          try {
            await api.verifyPayment(response);
            const updated = await api.getBooking(booking.id);
            onConfirmed(updated);
          } catch (err) {
            setError(err instanceof Error ? err.message : "Payment verification failed");
          } finally {
            setBusy(false);
          }
        },
        modal: {
          ondismiss: () => setBusy(false),
        },
      });
      rzp.open();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unable to launch Razorpay checkout");
      setBusy(false);
    }
  }

  const mm = String(Math.floor(secondsLeft / 60)).padStart(2, "0");
  const ss = String(secondsLeft % 60).padStart(2, "0");

  return (
    <div className="modal-backdrop">
      <div className="modal-panel">
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12 }}>
          <div style={{ display: "flex", alignItems: "center", gap: 12 }}>
            <div className="brand-mark" style={{ width: 40, height: 40 }}>
              <img src="/logo.webp" alt="dont trust" className="brand-logo-img" />
            </div>
            <div>
              <h3 style={{ fontFamily: "var(--font-display)", margin: 0, fontSize: "1.35rem" }}>
                {booking ? "Complete Razorpay Payment" : "Reserve Your Seats"}
              </h3>
              <div style={{ color: "var(--text-secondary)", fontSize: "0.86rem", marginTop: 4 }}>
                {booking ? booking.movie_title : movieTitle} ·{" "}
                {booking
                  ? booking.seats.map((s) => s.seat_code).join(", ")
                  : selectedSeats.map((s) => s.seat_code).join(", ")}
              </div>
            </div>
          </div>

          <button className="btn btn-ghost" type="button" onClick={onClose} style={{ padding: 8 }}>
            <X size={18} />
          </button>
        </div>

        {error && (
          <div className="alert-banner" style={{ marginTop: 14, marginBottom: 0 }}>
            {error}
          </div>
        )}

        {!booking ? (
          <form onSubmit={handleHoldSeats} className="form-grid">
            <div>
              <label className="field-label">Full Name</label>
              <input
                className="text-input"
                value={name}
                onChange={(e) => setName(e.target.value)}
                required
              />
            </div>
            <div>
              <label className="field-label">Email Address</label>
              <input
                className="text-input"
                type="email"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                required
              />
            </div>
            <div>
              <label className="field-label">Phone Number</label>
              <input
                className="text-input"
                value={phone}
                onChange={(e) => setPhone(e.target.value)}
                required
              />
            </div>

            <div
              style={{
                display: "flex",
                justifyContent: "space-between",
                alignItems: "center",
                paddingTop: 10,
                borderTop: "1px solid var(--border-subtle)",
              }}
            >
              <div>
                <div style={{ fontSize: "0.78rem", color: "var(--text-secondary)" }}>
                  Total Payable
                </div>
                <div style={{ fontFamily: "var(--font-display)", fontSize: "1.3rem", fontWeight: 700 }}>
                  ₹{(totalPaise / 100).toFixed(2)}
                </div>
              </div>
              <button className="btn btn-primary" type="submit" disabled={busy}>
                <ShieldCheck size={17} />
                <span>{busy ? "Locking Seats..." : "Hold Seats & Create Order"}</span>
              </button>
            </div>
          </form>
        ) : (
          <div style={{ marginTop: 18, display: "grid", gap: 14 }}>
            <div
              style={{
                display: "flex",
                justifyContent: "space-between",
                alignItems: "center",
                padding: "12px 14px",
                borderRadius: 14,
                background: "rgba(245, 158, 11, 0.1)",
                border: "1px solid rgba(245, 158, 11, 0.35)",
              }}
            >
              <span style={{ display: "inline-flex", alignItems: "center", gap: 8, fontSize: "0.86rem" }}>
                <Clock size={16} color="#fbbf24" />
                Seat Hold Expires In
              </span>
              <span style={{ fontFamily: "var(--font-mono)", fontWeight: 700, color: "#fde68a" }}>
                {mm}:{ss}
              </span>
            </div>

            <div
              style={{
                padding: "14px",
                borderRadius: 14,
                background: "rgba(255,255,255,0.03)",
                border: "1px solid var(--border-subtle)",
                fontFamily: "var(--font-mono)",
                fontSize: "0.8rem",
                display: "grid",
                gap: 6,
              }}
            >
              <div>Booking Code: {booking.booking_code}</div>
              <div>Razorpay Order: {booking.razorpay_order_id}</div>
              <div>Amount: ₹{(booking.amount_paise / 100).toFixed(2)} (Test Mode)</div>
            </div>

            <div style={{ display: "flex", gap: 10, justifyContent: "flex-end", flexWrap: "wrap" }}>
              <button
                className="btn btn-ghost"
                type="button"
                onClick={async () => {
                  const latest = await api.getBooking(booking.id);
                  if (latest.status === "CONFIRMED") {
                    onConfirmed(latest);
                  } else {
                    setBooking(latest);
                  }
                }}
              >
                Check Status ({booking.status})
              </button>
              <button
                className="btn btn-primary"
                type="button"
                onClick={handleRazorpayPay}
                disabled={busy || secondsLeft === 0}
              >
                <CreditCard size={17} />
                <span>{busy ? "Opening Razorpay..." : "Pay with Razorpay (Test)"}</span>
              </button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
