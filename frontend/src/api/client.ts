import type {
  AgentBookResponse,
  Booking,
  HealthStatus,
  Movie,
  PaymentVerifyResponse,
  ShowSeatsResponse,
} from "../types";

export const API_BASE_URL =
  (import.meta.env.VITE_API_BASE_URL as string | undefined)?.replace(/\/$/, "") ||
  "http://localhost:8000";

async function requestJson<T>(path: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(`${API_BASE_URL}${path}`, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...(init?.headers || {}),
    },
  });

  const text = await resp.text();
  let parsed: unknown = null;
  try {
    parsed = text ? JSON.parse(text) : null;
  } catch {
    parsed = { detail: text };
  }

  if (!resp.ok) {
    const errObj = parsed as { detail?: string; error?: string } | null;
    throw new Error(errObj?.detail || errObj?.error || `Request failed (${resp.status})`);
  }
  return parsed as T;
}

export const api = {
  getHealth(): Promise<HealthStatus> {
    return requestJson<HealthStatus>("/health");
  },

  getMovies(language?: string): Promise<Movie[]> {
    const q = language ? `?language=${encodeURIComponent(language)}` : "";
    return requestJson<Movie[]>(`/movies${q}`);
  },

  getShowSeats(showId: number): Promise<ShowSeatsResponse> {
    return requestJson<ShowSeatsResponse>(`/shows/${showId}/seats`);
  },

  createBooking(payload: {
    show_id: number;
    seat_ids: number[];
    customer_name: string;
    customer_email: string;
    customer_phone: string;
  }): Promise<Booking> {
    return requestJson<Booking>("/bookings", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  getBooking(bookingId: string): Promise<Booking> {
    return requestJson<Booking>(`/bookings/${encodeURIComponent(bookingId)}`);
  },

  verifyPayment(payload: {
    razorpay_order_id: string;
    razorpay_payment_id: string;
    razorpay_signature: string;
  }): Promise<PaymentVerifyResponse> {
    return requestJson<PaymentVerifyResponse>("/payments/verify", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  bookWithAgent(payload: {
    message: string;
    customer_name?: string;
    customer_email?: string;
    customer_phone?: string;
  }): Promise<AgentBookResponse> {
    return requestJson<AgentBookResponse>("/agent/book", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },
};
