# DROP: everything needed to run it live

## 1. AI, LLMs and agents: none
DROP does not use any LLM, AI model, AI API or AI agent. I searched the code to confirm. Everything it does (pricing, dispatch, busy mode, payouts, alerts) is ordinary deterministic code and database queries. You do not need an AI account or API key to run it.

Optional ideas for later, none needed: reading a restaurant's menu from a photo or PDF, a customer-support chat assistant, fraud scoring, delivery-time prediction, demand forecasting.

## 2. How it fits together
- **Browser pages** (`web/`): plain HTML and JavaScript, no framework. Installable on a phone.
- **One API server** (`main.py`, Python, FastAPI): 82 endpoints and 5 background jobs that run inside it (driver dispatch, restaurant timeouts, restaurant text/call escalation, stuck-order alerts, busy mode).
- **One database** (PostgreSQL with PostGIS): 26 tables, including the geofence and fee calculations.
- **Outside services** (section 5): payments, texts and calls, maps, email, hosting.

## 3. Every file in the project
| File | What it does |
|---|---|
| `main.py` | The whole backend (about 1,800 lines) |
| `schema.sql` | The database: 26 tables, geofence, fee and points functions |
| `migrate.py`, `migrations/` | Sets up a new database and applies future changes |
| `seed_demo.sql` | Demo restaurant, driver and menu for testing. Never use in production |
| `web/index.html` | Customer app and driver app |
| `web/merchant.html` | Restaurant tablet page and menu manager |
| `web/admin.html` | Your dashboard |
| `web/terms.html`, `web/privacy.html` | Draft legal pages for your lawyer |
| `web/sw.js`, `web/manifest.json`, `web/icon-192.png`, `web/icon-512.png`, `web/logo.png` | Phone install, notifications and your logo |
| `Dockerfile`, `docker-compose.yml`, `.dockerignore` | Runs the database, API and web pages together |
| `requirements.txt` | The Python packages |
| `.env.example` | Template for your settings and secrets |
| `.gitignore` | Keeps secrets out of version control |
| `tools/make_vapid_keys.py` | Makes the keys for push notifications |
| `tests/integration_test.py` | 169 automated checks |
| `menus/` | Draft McDonald's menu and options (CSV), notes, and the franchisee questions |
| `demo/DROP_clickable_demo.html` | Clickable presentation demo with sample data |
| `marketing/` | The 30-second ad and its script |
| `README.md`, `MANUAL_CHECKLIST.md`, `SYSTEM_INVENTORY.md` | Guides |

## 4. Software it runs on
| Software | Role | Licence (to my knowledge; confirm before relying on it) |
|---|---|---|
| Python 3.12 | Language for the server | PSF (open) |
| FastAPI | Web framework for the API | MIT |
| Uvicorn | Runs the API | BSD |
| asyncpg | Database driver | Apache 2.0 |
| Pydantic | Checks incoming data | MIT |
| PyJWT | Login tokens | MIT |
| httpx | Calls Twilio | BSD |
| python-dotenv | Reads the `.env` file | BSD |
| stripe (Python) | Card payments from the server | MIT |
| pywebpush | Sends push notifications | MPL 2.0 |
| cryptography | Only the key-making tool | Apache 2.0 / BSD |
| PostgreSQL 16 | The database | PostgreSQL licence (open) |
| PostGIS 3.4 | Distance and geofence maths in the database | GPL 2+ (used as a database extension) |
| Docker and Docker Compose | Runs everything on one machine | Apache 2.0 |
| nginx | Serves the web pages | BSD |
| Stripe.js (loaded from Stripe) | Card form in the browser | **Proprietary**, hosted by Stripe |
| Mapbox GL JS 3.4 (loaded from Mapbox) | Live delivery map | **Not open source.** Needs a Mapbox token and their terms. MapLibre GL is an open-source alternative if that matters later |

Browsers need nothing installed. Phones need a recent browser; push on an iPhone needs the page added to the Home Screen (iOS 16.4 or later).

Used only while building, not to run it: `psql` (for the tests), Node.js (syntax checks), ffmpeg and Pillow (the video ad).

## 5. Outside services you must sign up for
| Service | Why | Needed to launch? |
|---|---|---|
| **Stripe** | Card payments and webhooks | Yes |
| **Hosting** (a cloud server, or a managed database plus a host) | Runs the API, database and pages | Yes |
| **Domain name and HTTPS certificate** | Public address; phones require HTTPS | Yes |
| **Email service (SMTP)** | Email confirmation, password reset, receipts | Yes (customers cannot order without confirming email) |
| **Mapbox** | Maps and address suggestions and lookup | Yes |
| **Twilio** | Texts to restaurants, drivers and you; phone call escalation | Strongly advised |
| **Uptime and error monitoring** | Hear about problems first | Advised |
| Google Maps | Driver navigation uses a plain link, so no key | No |
| Browser push services | Free, used through the keys you generate | Optional |

## 6. Your 21 settings (`.env`)
`DATABASE_URL`, `STRIPE_SECRET_KEY`, `STRIPE_PUBLISHABLE_KEY`, `STRIPE_WEBHOOK_SECRET`, `JWT_SECRET`, `ADMIN_KEY`, `ALLOWED_ORIGINS`, `APP_URL`, `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASS`, `MAIL_FROM`, `TWILIO_SID`, `TWILIO_TOKEN`, `TWILIO_FROM`, `ADMIN_PHONE`, `ADMIN_EMAIL`, `VAPID_PUBLIC_KEY`, `VAPID_PRIVATE_KEY`, `VAPID_SUBJECT`, plus `REQUIRE_VERIFIED_EMAIL`. Also set `API` and `MAPBOX_TOKEN` at the top of the web pages.

## 7. What Uber Eats, DoorDash and Skip have that DROP does not
DROP has the core: ordering, geofence pricing, dispatch, payouts, loyalty, busy mode, admin tools. The big three also have:
- **Tax calculation.** Still missing, waiting on your accountant.
- **Native iPhone and Android apps**, and live location while the phone is locked.
- **Smarter dispatch:** delivery-time estimates, route optimization, batching several orders per driver.
- **Growth features:** promo codes, subscriptions, a search and discovery page, advertising for restaurants.
- **Risk and safety:** fraud detection, driver background-check and document verification, call masking, in-app chat.
- **POS integrations** with restaurant systems.
- **Automated payouts** (DROP is manual e-Transfer for now), multi-city operation, French translation.
- **People and money:** support staff, insurance, legal, marketing, and the thing that matters most: restaurants, drivers and customers in the same town.
