export interface ShowSummary {
  id: number;
  movie_id: number;
  theater_name: string;
  screen_name: string;
  show_time: string;
  base_price_paise: number;
  total_seats: number;
  available_seats: number;
}

export interface Movie {
  id: number;
  title: string;
  slug: string;
  language: string;
  genre: string;
  duration_mins: number;
  certificate: string;
  rating: number;
  release_year: number;
  synopsis: string;
  poster_url?: string | null;
  backdrop_url?: string | null;
  accent_color?: string | null;
  shows: ShowSummary[];
}

export interface Seat {
  id: number;
  show_id: number;
  row_label: string;
  seat_number: number;
  seat_code: string;
  tier: "CLASSIC" | "PRIME" | "VIP" | string;
  price_paise: number;
  status: "AVAILABLE" | "HELD" | "PENDING" | "CONFIRMED" | string;
  hold_expires_at?: string | null;
}

export interface ShowSeatsResponse {
  show: ShowSummary;
  movie_title: string;
  movie_slug: string;
  seats: Seat[];
  available_count: number;
  held_count: number;
  booked_count: number;
}

export interface BookingSeatDetail {
  booking_id: string;
  seat_id: number;
  seat_code: string;
  tier: string;
  price_paise: number;
  status: string;
}

export interface Booking {
  id: string;
  booking_code: string;
  group_id: string;
  show_id: number;
  movie_title: string;
  theater_name: string;
  screen_name: string;
  show_time: string;
  status: "HELD" | "PENDING" | "CONFIRMED" | "FAILED" | "EXPIRED" | string;
  amount_paise: number;
  currency: string;
  razorpay_order_id: string | null;
  razorpay_key_id: string | null;
  hold_expires_at: string;
  seats: BookingSeatDetail[];
  created_at: string;
}

export interface PaymentVerifyResponse {
  verified: boolean;
  booking_id: string;
  booking_code: string;
  status: string;
  razorpay_order_id: string;
  razorpay_payment_id: string;
  amount_paise: number;
}

export interface AgentToolCall {
  tool: string;
  arguments: Record<string, unknown>;
  outcome: string;
}

export interface AgentBookResponse {
  reply: string;
  model: string;
  tool_calls: AgentToolCall[];
  booking: Booking | null;
  request_id?: string | null;
}

export interface HealthStatus {
  status: "healthy" | "degraded" | "unhealthy" | string;
  version: string;
  git_sha: string;
  uptime_seconds: number;
  checks: Record<string, { status: string; latency_ms: number; detail: string }>;
}
