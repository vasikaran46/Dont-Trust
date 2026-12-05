# dont trust (`dont-trust`)

Movie ticket booking application and observability target for **Sentinel** (AI incident-response system). Runs natively on Windows without Docker using `uv`, Node/Vite, Supabase PostgreSQL, Razorpay Test Mode, Adaption Labs LLM tool calling, and native Prometheus + Alertmanager + Grafana binaries.

---

## 1. Quick Start (One-Command Local Run)

### Prerequisites
- Python `3.11+` (`uv` recommended)
- Node.js `20+` & `npm`
- A Supabase PostgreSQL URI, Razorpay **TEST MODE** keys (`rzp_test_*`), and Adaption Labs key (`pt_live_*`)

### Setup
1. Copy `.env.example` to `.env` and fill in your credentials:
   ```powershell
   Copy-Item .env.example .env
   ```
2. Install Python dependencies (if `.venv` is not already created):
   ```powershell
   uv venv .venv
   uv pip install --python .venv\Scripts\python.exe -r backend\requirements.txt
   ```
3. Install frontend dependencies:
   ```powershell
   Set-Location frontend; npm install; Set-Location ..
   ```
4. Install native Windows Prometheus, Alertmanager, and Grafana binaries (one time, no Docker needed):
   ```powershell
   .\scripts\install_monitoring.ps1
   ```
5. Start the entire stack in **one command**:
   ```powershell
   .\scripts\start_all.ps1
   ```
   *(Pass `-WithTraffic` to start the continuous traffic generator simultaneously, or stop everything cleanly with `.\scripts\stop_all.ps1`.)*

---

## 2. Service Ports

| Service | URL | Purpose |
| :--- | :--- | :--- |
| **Backend API** | `http://localhost:8000` | FastAPI business API, `/health`, `/metrics`, `/logs`, `/recent`, `/chaos/*`, `/admin/*` |
| **API Swagger Docs** | `http://localhost:8000/docs` | Interactive OpenAPI explorer |
| **Frontend UI** | `http://localhost:5173` | React + Vite booking interface + AI Concierge chat |
| **Prometheus** | `http://localhost:9090` | Scrapes `/metrics` every 5s & evaluates `alerts.yml` |
| **Grafana** | `http://localhost:3000` | Auto-provisioned `dont trust — Sentinel Observability` dashboard |
| **Alertmanager** | `http://localhost:9093` | Delivers alert webhooks to `SENTINEL_WEBHOOK_URL` |

---

## 3. Demo & Verification Walkthrough

1. **Browse & Book**: Open `http://localhost:5173`, pick any of the 5 seeded Tamil blockbusters (*Amaran*, *Maharaja*, *Lubber Pandhu*, *Leo*, *Jailer*), select seats on the 50-seat layout, and reserve or use the **AI Booking Agent** chat drawer (`POST /agent/book`).
2. **Generate Baseline Traffic**:
   ```powershell
   .\.venv\Scripts\python.exe traffic_gen\traffic_generator.py --rps 1.0
   # Or run a burst:
   .\.venv\Scripts\python.exe traffic_gen\traffic_generator.py --burst --burst-count 40
   ```
3. **Run the Automated `bad_release` End-to-End Demo**:
   ```powershell
   .\.venv\Scripts\python.exe scripts\e2e_bad_release_demo.py
   ```
   This injects `bad_release` (`1.1.0-bad`), simulates a captured payment webhook failure, verifies `invariant_paid_but_pending_bookings` and Prometheus alert conditions firing, runs `/admin/rollback` (`reconcile: true`), and confirms recovery.
4. **Run the Full Test Suite**:
   ```powershell
   .\.venv\Scripts\python.exe -m pytest backend\tests\ -v
   ```

---

## 4. Documentation Reference
- [`docs/endpoints.md`](docs/endpoints.md) — Complete HTTP contracts for business, observability, chaos, and admin APIs
- [`docs/chaos-scenarios.md`](docs/chaos-scenarios.md) — Ground truth symptoms, Grafana panels, alert rules, and remediation for all 19 chaos scenarios
- [`docs/invariants.sql`](docs/invariants.sql) — Read-only SQL invariant queries for the `sentinel_ro` Postgres role
