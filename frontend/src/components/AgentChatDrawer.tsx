import { useState } from "react";
import { CreditCard, Send, Wrench, X } from "lucide-react";
import { api } from "../api/client";
import type { AgentToolCall, Booking } from "../types";

interface AgentChatDrawerProps {
  open: boolean;
  onClose: () => void;
  onPayBooking: (booking: Booking) => void;
}

interface ChatMessage {
  role: "user" | "assistant";
  text: string;
  toolCalls?: AgentToolCall[];
  booking?: Booking | null;
}

const QUICK_PROMPTS = [
  "What Tamil movies are playing?",
  "Book 2 Prime seats for Amaran",
  "Book 1 VIP seat for Maharaja",
];

export function AgentChatDrawer({ open, onClose, onPayBooking }: AgentChatDrawerProps) {
  const [input, setInput] = useState("");
  const [sending, setSending] = useState(false);
  const [messages, setMessages] = useState<ChatMessage[]>([
    {
      role: "assistant",
      text: "Hi! I am Kani, your dont trust AI booking concierge powered by Adaption Labs. Ask me about Tamil movie showtimes or tell me which seats to hold!",
    },
  ]);

  if (!open) return null;

  async function sendMessage(text: string) {
    const trimmed = text.trim();
    if (!trimmed || sending) return;

    setMessages((prev) => [...prev, { role: "user", text: trimmed }]);
    setInput("");
    setSending(true);

    try {
      const res = await api.bookWithAgent({ message: trimmed });
      setMessages((prev) => [
        ...prev,
        {
          role: "assistant",
          text: res.reply,
          toolCalls: res.tool_calls,
          booking: res.booking,
        },
      ]);
    } catch (err) {
      setMessages((prev) => [
        ...prev,
        {
          role: "assistant",
          text: `Error: ${err instanceof Error ? err.message : "Agent request failed"}`,
        },
      ]);
    } finally {
      setSending(false);
    }
  }

  return (
    <div className="drawer-backdrop">
      <div className="drawer-panel">
        <div
          style={{
            padding: "18px 20px",
            borderBottom: "1px solid var(--border-subtle)",
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
          }}
        >
          <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
            <div className="brand-mark" style={{ width: 38, height: 38 }}>
              <img src="/logo.webp" alt="dont trust AI" className="brand-logo-img" />
            </div>
            <div>
              <div style={{ fontFamily: "var(--font-display)", fontWeight: 700 }}>
                AI Booking Agent
              </div>
              <div style={{ fontSize: "0.74rem", color: "var(--text-secondary)" }}>
                Tool-calling over shared booking API
              </div>
            </div>
          </div>

          <button className="btn btn-ghost" type="button" onClick={onClose} style={{ padding: 7 }}>
            <X size={18} />
          </button>
        </div>

        <div className="drawer-messages">
          {messages.map((m, idx) => (
            <div key={idx} className={`chat-bubble ${m.role}`}>
              <div>{m.text}</div>

              {m.toolCalls && m.toolCalls.length > 0 && (
                <div style={{ display: "flex", gap: 6, flexWrap: "wrap", marginTop: 8 }}>
                  {m.toolCalls.map((tc, tIdx) => (
                    <span className="tool-chip" key={tIdx}>
                      <Wrench size={10} />
                      {tc.tool}
                    </span>
                  ))}
                </div>
              )}

              {m.booking && (
                <div
                  style={{
                    marginTop: 10,
                    padding: 10,
                    borderRadius: 12,
                    background: "rgba(245, 158, 11, 0.12)",
                    border: "1px solid rgba(245, 158, 11, 0.35)",
                  }}
                >
                  <div style={{ fontFamily: "var(--font-mono)", fontSize: "0.76rem" }}>
                    {m.booking.booking_code} · ₹{(m.booking.amount_paise / 100).toFixed(2)}
                  </div>
                  <button
                    className="btn btn-primary"
                    type="button"
                    style={{ marginTop: 8, width: "100%", padding: "8px 12px", fontSize: "0.82rem" }}
                    onClick={() => onPayBooking(m.booking!)}
                  >
                    <CreditCard size={14} />
                    <span>Complete Payment</span>
                  </button>
                </div>
              )}
            </div>
          ))}
        </div>

        <div style={{ padding: "10px 16px", display: "flex", gap: 6, flexWrap: "wrap" }}>
          {QUICK_PROMPTS.map((q) => (
            <button
              key={q}
              type="button"
              className="btn btn-ghost"
              style={{ fontSize: "0.74rem", padding: "6px 10px" }}
              onClick={() => sendMessage(q)}
              disabled={sending}
            >
              {q}
            </button>
          ))}
        </div>

        <form
          onSubmit={(e) => {
            e.preventDefault();
            sendMessage(input);
          }}
          style={{
            padding: "12px 16px 18px",
            borderTop: "1px solid var(--border-subtle)",
            display: "flex",
            gap: 8,
          }}
        >
          <input
            className="text-input"
            placeholder="Ask AI agent to book seats..."
            value={input}
            onChange={(e) => setInput(e.target.value)}
            disabled={sending}
          />
          <button className="btn btn-primary" type="submit" disabled={sending || !input.trim()}>
            <Send size={16} />
          </button>
        </form>
      </div>
    </div>
  );
}
