# FedE – Proactive Conversational AI for Customer Experience

**Team:** Purple Route 31 | **Digithon Phase 2**

An AI-powered customer support assistant for FedEx that replaces traditional IVR with natural language conversations via text, voice, and barcode scanning.

**Live demo:** https://fedex-agentic-ai-platform.vercel.app (Angular frontend served statically; the FastAPI backend runs as a Vercel serverless function under `/api`, with a per-instance demo SQLite database re-seeded on cold start).

> **Agentic core:** when an OpenAI key is configured, `/ask` and `/voice` run a
> real **tool-calling agent** (`backend/app/agents/planner_agent.py`) that plans
> and *executes* actions — "reschedule FX100001 to Dec 1" actually reschedules
> the shipment. Without a key it degrades gracefully to an offline keyword
> router that still tracks shipments. See [SECURITY.md](SECURITY.md) for the
> Secure-by-Design posture (OAuth2 auth + authorization, CORS, rate limiting,
> SAST/CodeQL, mic consent).

## Authentication (Secure by Design)

Mutating endpoints (`/reschedule`, `/redirect`, `/cancel`, `/shipment`,
`/notifications/*`) require an OAuth2 bearer token; public tracking does not.

```bash
# Get a token (form-encoded, OAuth2 password flow)
curl -X POST http://127.0.0.1:8000/auth/token \
  -d "username=cust001&password=cust001-demo"
# -> {"access_token":"<jwt>","token_type":"bearer","role":"customer"}

# Use it
curl -X POST http://127.0.0.1:8000/reschedule \
  -H "Authorization: Bearer <jwt>" -H "Content-Type: application/json" \
  -d '{"tracking_id":"FX100001","new_date":"2026-12-10"}'
```

Demo users (dev only): `agent / fedex-agent-demo`, `cust001 / cust001-demo`,
`cust002 / cust002-demo`, `cust003 / cust003-demo`. A customer may only act on
their own shipments; an agent may act on any. To run a pure-UI demo without
auth, set `REQUIRE_AUTH=false` in `.env`.

Run the security-focused test suite:

```bash
cd backend && pytest -q          # 26 tests: auth, authorization, agentic loop, rules
bandit -r app -ll                # static application security testing (SAST)
```

## Prerequisites

- **Python 3.10+** (tested with 3.13)
- **Node.js 18+** (tested with 22.18.0) & **npm 10+**
- **Angular CLI** (installed automatically via npx)
- No Docker required for local dev

## Quick Start

### Backend

```bash
# 1. Navigate to backend
cd backend

# 2. Install dependencies
pip install -r requirements.txt

# 3. Set up environment variables
#    Copy the example and edit as needed
cp ../.env.example ../.env
#    Or on Windows:
copy ..\.env.example ..\.env

# 4. Seed the database (first time only)
python seed_data.py

# 5. Start the server
python -m uvicorn app.main:app --reload --port 8000
```

The backend runs at **http://127.0.0.1:8000**

Interactive API docs (Swagger UI): **http://127.0.0.1:8000/docs**

### Frontend

```bash
# 1. Navigate to frontend (in a separate terminal)
cd frontend

# 2. Install dependencies
npm install

# 3. Start the Angular dev server
npx ng serve --port 4200
```

The frontend runs at **http://localhost:4200**

> **Note:** Both backend and frontend must be running simultaneously. The Angular app communicates with the backend at `http://127.0.0.1:8000`.

## Environment Variables (.env)

Create a `.env` file in the project root (`fedex_agentic_ai_platform/.env`):

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `DATABASE_URL` | No | `sqlite:///./fedex.db` | Database connection string |
| `OPENAI_API_KEY` | No* | _(empty)_ | OpenAI API key for AI features |

\* Only required for `/ask` (general AI queries), `/voice` endpoints. All other APIs work without it.

## API Endpoints

### Health Check
```
GET /health
```
Returns `{"status": "ok"}` if the server is running.

### Track Shipment
```
GET /track/{tracking_id}
```
**Example:** `GET /track/FX100001`

**Response:**
```json
{
  "tracking_id": "FX100001",
  "status": "in_transit",
  "location": "Memphis, TN",
  "eta": "2026-06-02",
  "customer_id": "CUST001",
  "origin": "Los Angeles, CA",
  "destination": "New York, NY"
}
```

### AI Query
```
POST /ask
Content-Type: application/json

{"query": "Where is my package FX100002?"}
```
Detects intent (track, weather, reschedule, redirect, cancel, hold, notification, general) and routes accordingly. In agentic mode the planner can chain nine tools: track_shipment, reschedule_delivery, redirect_package, cancel_shipment, list_customer_shipments, get_customer_notifications, check_weather_impact, suggest_delivery_dates, and hold_at_location.

### Weather Impact (public, powered by Open-Meteo, no API key needed)
```
GET /weather/{tracking_id}
```
Geocodes the shipment destination, fetches the forecast around the ETA, and classifies delivery risk (low, moderate, high). High risk on an active shipment proactively creates a deduplicated `weather_alert` notification for the customer.

### Delivery Options (public)
```
GET /delivery-options/{tracking_id}
```
A 7-day risk outlook at the destination plus the earliest low-risk date, so the agent (or the UI's one-tap outlook strip) can reschedule around bad weather.

### Hold at Location (authenticated + authorized)
```
POST /hold
Content-Type: application/json

{"tracking_id": "FX100002", "location": "optional pickup point"}
```
Holds the package for pickup at a FedEx facility instead of delivering it.

### Create Shipment
```
POST /shipment
Content-Type: application/json

{
  "tracking_id": "FX400001",
  "status": "created",
  "location": "Phoenix, AZ",
  "eta": "2026-06-15",
  "customer_id": "CUST003",
  "origin": "Phoenix, AZ",
  "destination": "Las Vegas, NV"
}
```

### Reschedule Delivery
```
POST /reschedule
Content-Type: application/json

{"tracking_id": "FX100001", "new_date": "2026-06-10"}
```
Updates ETA and auto-creates a notification for the customer.

### Redirect Package
```
POST /redirect
Content-Type: application/json

{"tracking_id": "FX100004", "new_address": "123 Main St, Austin, TX"}
```
Updates destination and auto-creates a notification.

### Cancel Shipment
```
POST /cancel
Content-Type: application/json

{"tracking_id": "FX100005", "reason": "Changed my mind"}
```

### Get Notifications
```
GET /notifications/{customer_id}
```
**Example:** `GET /notifications/CUST001`

Returns all proactive notifications (delays, ETA updates, cancellations) for a customer.

### Mark Notification as Read
```
PATCH /notifications/{notification_id}/read
```

### Scan a shipping label
```
POST /scan            (signed in)
Content-Type: multipart/form-data

file: <JPEG, PNG or WebP photo of the label, up to 4 MB>

-> {"tracking_number": "FX100001", "method": "barcode" | "ocr" | "vision"}
```
Three readers are tried in order: the barcode (`pyzbar`, needs zbar), the
printed text (Tesseract OCR, needs the `tesseract` binary), then the AI vision
reader when the first two find nothing (`OCR_VISION_FALLBACK=true`, needs an
Anthropic key). Missing libraries are skipped. Only a string shaped like a
tracking number is returned; the photo and any other text on it are discarded.
In the app, use the scan button next to the microphone in Ask FedE.

### Voice Chat
```
POST /voice
Content-Type: multipart/form-data

file: <audio file (.wav)>
```
Requires `OPENAI_API_KEY` in `.env`. Pipeline: Speech-to-Text → AI → Text-to-Speech.

## Sample Test Data

After running `python seed_data.py`:

| Tracking ID | Status | Customer ID |
|-------------|--------|-------------|
| FX100001 | in_transit | CUST001 |
| FX100002 | out_for_delivery | CUST001 |
| FX100003 | delivered | CUST002 |
| FX100004 | delayed | CUST002 |
| FX100005 | created | CUST003 |

## Testing with PowerShell

```powershell
# Health check
Invoke-RestMethod -Uri "http://127.0.0.1:8000/health"

# Track shipment
Invoke-RestMethod -Uri "http://127.0.0.1:8000/track/FX100001"

# AI query
Invoke-RestMethod -Uri "http://127.0.0.1:8000/ask" -Method POST `
  -Body '{"query":"Where is my package FX100002?"}' `
  -ContentType "application/json"

# Reschedule
Invoke-RestMethod -Uri "http://127.0.0.1:8000/reschedule" -Method POST `
  -Body '{"tracking_id":"FX100001","new_date":"2026-06-10"}' `
  -ContentType "application/json"

# Get notifications
Invoke-RestMethod -Uri "http://127.0.0.1:8000/notifications/CUST001"
```

## Testing with curl

```bash
# Health check
curl http://127.0.0.1:8000/health

# Track shipment
curl http://127.0.0.1:8000/track/FX100001

# AI query
curl -X POST http://127.0.0.1:8000/ask \
  -H "Content-Type: application/json" \
  -d '{"query":"Where is my package FX100002?"}'

# Reschedule
curl -X POST http://127.0.0.1:8000/reschedule \
  -H "Content-Type: application/json" \
  -d '{"tracking_id":"FX100001","new_date":"2026-06-10"}'

# Get notifications
curl http://127.0.0.1:8000/notifications/CUST001
```

## Frontend UI Components

The Angular frontend is a landing page, a sign-in page, and a signed-in app with a left rail of three views (four for FedEx agents):

### 1. Shipments
- The customer's packages as one-tap chips (agents can type any tracking number)
- Countdown to the planned delivery date, weather risk at the destination, and the animated journey map with the checkpoint timeline
- **Change this delivery** panel: Reschedule (date), Hold for pickup, Redirect (address), Cancel. Redirect and Cancel ask for confirmation before they run, mirroring the agent's own autonomy tiers.

### 2. Ask FedE (agentic chat)
- Natural-language chat with multi-turn memory; the "Speak to FedE" button opens the voice panel
- Each reply lists what FedE did (tracked, checked weather, rescheduled, ...) above the answer
- Inline tracking cards, the journey map, weather risk cards, and a tap-to-reschedule outlook strip

### 3. Updates
- Alerts FedE raised for the customer (delays, weather, new delivery dates), with mark-as-read
- Deliveries FedE is watching (commitments) and their status
- The record of every action FedE took on the customer's behalf
- Agents can look up any customer ID

### 4. Operations (FedEx agents only)
- Totals across the fleet, deliveries at risk, fleet by status, the recent-actions record
- "Check every shipment now" runs the fleet watch on demand

### 5. Voice Sidebar (FedE Voice Assistant)
Click the orange **"Speak to FedE"** button in the rail to open the voice panel.

**Architecture (from `feature/ui-homepage`):**
- Sidebar slides in from the right with a FedE avatar greeting
- **Hybrid STT engine:** Automatically detects if OpenAI Whisper is available
  - **With API key:** Records audio via `MediaRecorder` → sends to `POST /voice` → backend transcribes with **OpenAI Whisper** (most accurate)
  - **Without API key:** Falls back to **browser SpeechRecognition** → sends text to `POST /ask` (free, no key needed)
- Auto-detects mode on first interaction — no manual configuration
- Responses spoken aloud via browser `speechSynthesis` (TTS — free, no API key)
- Displays conversation as chat bubbles (user messages + FedE responses)
- Tracking results rendered as detail cards with status badges
- Microphone toggle button (mic/stop icon) with recording waveform animation
- Barge-in support: click mic while FedE is speaking to interrupt and ask a new question
- Click backdrop or close button to dismiss

**Voice Flow:**
1. Click **Speak** → sidebar opens → FedE greets: *"Hey, I am FedE. What can I help you with?"*
2. Microphone activates automatically after greeting
3. Speak your query (e.g., *"Where is my package FX100001?"*)
4. Click stop (or auto-detect with Whisper) → processes query → shows result + speaks it
5. Tap mic again for follow-up questions

## Testing the UI

Open **http://localhost:4200** in your browser (both backend and frontend must be running).

### Test Data for Each View

After running `python seed_data.py`, sign in as `cust001` / `cust001-demo` (or `agent` / `fedex-agent-demo`) and try:

#### Shipments
| Input | Expected Result |
|-------|----------------|
| `FX100001` | In transit, Memphis, TN, with the journey map and countdown |
| `FX100002` | Out for delivery, Chicago, IL |
| `FX100003` | Delivered, Dallas, TX (the change panel is closed) |
| `FX100004` | Delayed, Denver, CO |
| Reschedule `FX100001` to a future date | Green confirmation, chip and countdown update |
| Cancel `FX100005` | A confirmation step appears before the cancel runs |

#### Ask FedE
| Input Message | Expected Behavior |
|---------------|-------------------|
| `Where are my packages?` | Lists the signed-in customer's shipments |
| `Reschedule FX100001 to 2026-12-05` | Reschedules it and shows the action above the reply |
| `Will weather delay FX100001?` | Weather risk card and a clear-day outlook strip |
| `Hold FX100006 for pickup` | Hold requested at the nearest FedEx location |

#### Updates
| Account | Expected |
|---------|----------|
| `cust001` | Alerts for FX100001 and FX100002, plus every action taken in Ask FedE or Shipments |
| `cust002` | A delay alert for FX100004 |
| `agent` | Look up any customer ID |

> **Tip:** After changing a delivery, open Updates: the alert and the action record are created automatically.

### What Works Without an OpenAI API Key

| Feature | Works? |
|---------|--------|
| Track shipment | ✅ Yes |
| Ask FedE — tracking queries (e.g. "Where is FX100001?") | ✅ Yes |
| Ask FedE — general AI questions | ❌ Requires API key |
| Reschedule / Redirect / Cancel | ✅ Yes |
| Notifications | ✅ Yes |
| Voice chat — OpenAI Whisper STT (`/voice`) | ❌ Requires API key (most accurate) |
| Voice chat — Browser STT fallback | ✅ Yes (auto-fallback, less accurate with numbers) |
| Label scan (`/scan`): barcode, OCR, AI vision | ✅ Each reader is optional; whichever is installed is used |

## Project Structure

```
fedex_agentic_ai_platform/
├── .env                  ← Environment variables
├── .env.example          ← Template for .env
├── API.md                ← Detailed API documentation
├── docker-compose.yml    ← Docker setup (optional)
├── backend/
│   ├── Dockerfile
│   ├── requirements.txt
│   ├── seed_data.py      ← Sample data loader
│   └── app/
│       ├── main.py       ← FastAPI entry point
│       ├── api/
│       │   └── routes.py ← All API endpoints
│       ├── agents/
│       │   ├── planner_agent.py   ← Entry point: read, plan and act, hand over, close the turn
│       │   ├── tool_loop.py       ← Model tool-calling loop and the platform's gates
│       │   ├── agent_tools.py     ← Tool registry (schema, autonomy tier, verify) + governance pipeline
│       │   ├── prompts.py         ← System prompt (cacheable part + per-turn context)
│       │   ├── integrity.py       ← A claimed change must be backed by a tool call
│       │   ├── confirmations.py   ← Customer's own "yes" for high-impact actions
│       │   ├── handoff.py         ← Escalation to a person
│       │   ├── offline_router.py  ← Deterministic path when no AI provider answers
│       │   ├── watch_agent.py     ← Proactive fleet watch
│       │   └── voice_agent.py     ← Voice in, same planner as text
│       ├── services/
│       │   ├── shipment_ops.py    ← Business rules + the single authorization point
│       │   ├── llm_service.py     ← Anthropic and Groq providers, one interface
│       │   ├── label_reader.py    ← Label scan: barcode, OCR, AI vision
│       │   ├── understanding.py   ← Intent, mood, urgency, confidence, escalation policy
│       │   └── speech_service.py  ← Whisper speech to text
│       ├── db/
│       │   ├── database.py ← DB connection (SQLite/PostgreSQL)
│       │   ├── models.py   ← Shipment & Notification tables
│       │   └── crud.py     ← Database operations
│       ├── schemas/
│       │   └── request_schema.py ← Request/response validation
│       └── core/
│           ├── config.py     ← Environment config
│           ├── security.py   ← JWT, password hashing, sign-in lockout, roles
│           ├── middleware.py ← Security headers, size cap, rate limits
│           ├── uploads.py    ← Upload size and type checks
│           ├── guardrails.py ← PII masking, prompt-injection screen
│           ├── crypto.py     ← Field encryption at rest
│           └── logger.py     ← Logging setup
└── frontend/
    ├── package.json
    ├── angular.json
    ├── tsconfig.json
    └── src/
        └── app/
            ├── app.ts               ← Root component (tab navigation)
            ├── app.html             ← Main layout template
            ├── app.css              ← FedEx-themed styles (purple/orange)
            ├── app.config.ts        ← Angular providers (HttpClient)
            ├── services/
            │   └── api.service.ts   ← Backend API integration service
            └── components/
                ├── tracking/
                │   ├── tracking.ts  ← Track shipment component
                │   ├── tracking.html
                │   └── tracking.css
                ├── chat/
                │   ├── chat.ts      ← AI chat component
                │   ├── chat.html
                │   └── chat.css
                ├── actions/
                │   ├── actions.ts   ← Reschedule/Redirect/Cancel
                │   ├── actions.html
                │   └── actions.css
                └── notifications/
                │   ├── notifications.ts   ← Customer notifications
                │   ├── notifications.html
                │   └── notifications.css
                └── voice-sidebar/
                    ├── voice-sidebar.ts   ← Voice assistant (hybrid Whisper/browser STT)
                    ├── voice-sidebar.html ← Sidebar template with chat bubbles
                    └── voice-sidebar.css  ← Slide-in panel & waveform styles
```

## Tech Stack

| Layer | Technology |
|-------|-----------|
| Framework | FastAPI (Python) |
| Database | SQLite (local) / PostgreSQL (Docker) |
| ORM | SQLAlchemy |
| AI | OpenAI APIs (GPT-4o-mini, Whisper) |
| Voice STT | OpenAI Whisper (primary) / Browser SpeechRecognition (fallback) |
| Voice TTS | Browser speechSynthesis (free) |
| Validation | Pydantic |
| Server | Uvicorn |

## Notes

- The SQLite database file (`fedex.db`) is auto-created in the `backend/` folder on first run.
- `/scan` reads barcodes with zbar (on Windows, install from https://sourceforge.net/projects/zbar/) and printed labels with Tesseract (`brew install tesseract` on macOS). Without either, it uses the AI vision reader if an Anthropic key is set.
- `/voice` endpoint uses OpenAI Whisper for speech-to-text. Without an API key, the voice sidebar automatically falls back to browser SpeechRecognition (less accurate with alphanumeric IDs like FX100001).
- General `/ask` queries (non-tracking) require a valid `OPENAI_API_KEY`. Tracking, reschedule, redirect, cancel, and notification APIs work without it.
- Logs are written to `backend/logs/app.log`.
