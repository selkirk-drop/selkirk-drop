# DROP: Selkirk delivery platform (full stack)

A restaurant ordering, dispatch and payout system for Selkirk, Manitoba and the area within 40 km.
One Python backend (FastAPI), one PostgreSQL/PostGIS database, and plain web pages that install on a phone.

Read **MANUAL_CHECKLIST.md** for everything that needs a person, an account, a signature or money.

## Presentation materials
- **Clickable demo** (sample data, no setup): https://claude.ai/artifact/1U1MbH2ukSTuU2wMofJJ1E . A copy is in `demo/DROP_clickable_demo.html`; double-click it to open, or host it anywhere.
- **Pitch deck** (7 slides): https://claude.ai/artifact/Gfqgnch8vgah3fNwgsu1H4 . Open it and use the download option for PowerPoint or PDF. Fill in your contact details on the last slide.
- **30-second ad:** `marketing/drop_ad_30s.mp4` (no sound) and `marketing/drop_ad_script.md`.

## What is in this folder
| Path | What it is |
|---|---|
| `main.py` | The whole backend: login, geofence, pricing, orders, dispatch, payouts, alerts |
| `schema.sql`, `migrate.py`, `migrations/` | The database, and the tool that sets it up and upgrades it |
| `seed_demo.sql` | One demo restaurant, driver and menu for testing. **Never load in production.** |
| `web/` | The pages people use: `index.html` (customer and driver), `merchant.html` (restaurant), `admin.html` (you), `terms.html` and `privacy.html` (**drafts for your lawyer**), plus icons and the phone-install files |
| `Dockerfile`, `docker-compose.yml` | Run the database, API and web pages together on one machine |
| `menus/` | A draft McDonald's Selkirk menu (CSV) and notes on where each price came from |
| `demo/`, `marketing/` | Presentation demo; the ad and its script |
| `tools/make_vapid_keys.py` | Makes the two keys needed for push notifications |
| `tests/integration_test.py` | End-to-end test of the API with Stripe faked (169 checks) |
| `.env.example`, `requirements.txt` | Settings template and Python packages |
| `MANUAL_CHECKLIST.md` | Everything you must do by hand, with expected costs |

## Option A: run everything with Docker (easiest)
1. Install Docker. Copy `.env.example` to `.env` and fill it in (Stripe **test** keys; long random `JWT_SECRET` and `ADMIN_KEY`, e.g. `python -c "import secrets;print(secrets.token_hex(32))"`). Leave email and Twilio blank for now.
2. Set a database password: `export DB_PASSWORD=choose-one` (or put `DB_PASSWORD=...` in a file named `.env`).
3. `docker compose up -d --build`. The database sets itself up. Pages are at http://localhost:8080 and the API at http://localhost:8000 (check http://localhost:8000/health).
4. Load the demo data once: `docker compose exec -T db psql -U postgres -d drop < seed_demo.sql`

## Option B: run the pieces yourself
1. PostgreSQL with PostGIS (Docker: `docker run -d -p 5432:5432 -e POSTGRES_PASSWORD=pw -e POSTGRES_DB=drop postgis/postgis:16-3.4`).
2. `pip install -r requirements.txt`, then `DATABASE_URL=postgresql://postgres:pw@localhost:5432/drop python migrate.py`, then `psql` the demo data: `psql postgresql://postgres:pw@localhost:5432/drop -f seed_demo.sql`
3. Copy `.env.example` to `.env`, fill it in, then `uvicorn main:app --env-file .env --port 8000`
4. In the `web/` folder: `python -m http.server 8080`, then open http://localhost:8080/index.html

## Then, for either option
- **Create logins** (demo restaurant is ID 1, demo driver is ID 1) or use `admin.html` after unlocking with your admin key:
  `curl -X POST localhost:8000/admin/accounts -H "X-Admin-Key: YOUR_ADMIN_KEY" -H "Content-Type: application/json" -d '{"email":"owner@cafe.ca","password":"longpassword","role":"merchant","ref_id":1}'` (repeat with `"role":"driver"`). Customers sign up on the page.
- **Payments in test mode:** install the Stripe CLI, run `stripe listen --forward-to localhost:8000/webhooks/stripe`, put the signing secret in `.env` as `STRIPE_WEBHOOK_SECRET`. Test card 4242 4242 4242 4242.
- **Page settings:** `web/index.html`, `web/merchant.html` and `web/admin.html` each start with `const API = "http://localhost:8000";`. Change it to your real backend address when you deploy. `web/index.html` also has `MAPBOX_TOKEN`.

## Where to change the money settings
- Delivery base and per-km fee, extended-zone fee, service fee % and small-order fee: the `service_area` table (one row).
- Driver base pay and the Bizz Bucks value: `DRIVER_BASE_PAY_CENTS` and `POINT_VALUE_CENTS` near the top of `main.py`.
- Commission: per restaurant, in `admin.html`.

## Changing the database after you go live
Never edit `schema.sql` against a live database. Add a numbered file to `migrations/` (see the README inside) and run `python migrate.py`; the Docker setup does this on every start.

## Running the tests
Against an empty database whose name contains "test": see the header of `tests/integration_test.py`.

## Your first admin login
1. Unlock `web/admin.html` once with the shared `ADMIN_KEY` (open "Use the shared admin key instead").
2. **Add admin** (your name), then **Create login** with role Admin, that ID, your email and a password.
3. From then on sign in with your email and password. Keep the admin key for emergencies. Every change an admin makes is listed in the action log at the bottom of the admin page.

## Push notifications
Run `python tools/make_vapid_keys.py`, add the three lines to `.env`, restart. Drivers, restaurants and customers tap "Turn on notifications" once per device (on an iPhone, add the page to the Home Screen first).
