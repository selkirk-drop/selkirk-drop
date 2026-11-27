# DROP: manual checklist

Everything below needs a human, an account, a signature or a decision. The code can't do it for you.

## 1. Business and legal
- [ ] **Register as a sole proprietor.** Your figures: name search $45, name reservation $60, business licence $200 to $250. Confirm the licence fee and which licence applies with the City of Selkirk and Manitoba's Companies Office. Open a separate business bank account so DROP money never mixes with personal money.
- [ ] **GST:** you are not required to register until your taxable revenue passes $30,000. Ask your accountant what counts toward that figure (DROP's own fees and commission, versus the food money that passes through to restaurants) and plan to register promptly as you approach it. Manitoba's provincial sales tax (PST) is a separate registration; ask whether it applies to DROP's fees.
- [ ] Lawyer: terms of service, privacy policy (PIPEDA), restaurant agreement, driver agreement. Then replace the draft text in `web/terms.html` and `web/privacy.html`; the sign-up page links to both and requires customers to accept them.
- [ ] **Driver agreement (independent contractors).** Have a lawyer draft it. A contract that says "independent contractor" helps but does not decide the question by itself: in Canada the real working relationship is what counts (who controls the work, who supplies the vehicle and tools, who carries the risk). Keep the real setup consistent with the contract: drivers choose when to work, can decline offers with no penalty, use their own vehicle and phone, and handle their own taxes and insurance. Check Workers Compensation Board of Manitoba rules for contractors.
- [ ] Insurance: commercial general liability for DROP; confirm each driver's own auto policy covers delivery use (ask Manitoba Public Insurance or their insurer).
- [ ] **A sole proprietor is personally liable.** There is no separate company between you and a claim, for example a delivery accident or a food-safety complaint. Ask an insurance broker what coverage a delivery platform needs. You can incorporate later if the business grows; the software does not care.
- [ ] Confirm the municipal business licence rules for Selkirk and surrounding RMs in the 30 to 40 km area.
- [ ] Decide the rules for refunds, missing items and late orders, and who handles them.
- [ ] Ask the lawyer to check how fees are shown at checkout. DROP shows the full breakdown before the customer pays; Canada's Competition Bureau has taken action against "drip pricing" by a delivery platform.
- [ ] Check that the logo and the name "DROP" are available to use and trademark.
- [ ] Review the ad (`marketing/drop_ad_30s.mp4`) for claims you must be able to back up (100% of tips to drivers, fee shown before payment).

## 2. Accounts and keys (put every secret in environment variables, never in the code)
- [ ] **Stripe:** create the account, finish business verification, copy the publishable and secret keys, register a webhook to `https://YOUR-DOMAIN/webhooks/stripe` for the event `payment_intent.amount_capturable_updated`, copy the signing secret.
- [ ] **Mapbox:** create a public token and paste it into `MAPBOX_TOKEN` in `index.html`.
- [ ] **Twilio:** create the account, buy a number, put the SID, token and number in the environment (Canadian numbers may need sender registration).
- [ ] Generate `JWT_SECRET` and `ADMIN_KEY` (long random strings). Keep `ADMIN_KEY` for first setup and emergencies only; day to day you and anyone you add sign in to `admin.html` with their own email and password, and every change they make is logged.
- [ ] **Push notifications:** run `python tools/make_vapid_keys.py` once and put the three lines it prints (`VAPID_PUBLIC_KEY`, `VAPID_PRIVATE_KEY`, `VAPID_SUBJECT`) in your settings. Drivers, restaurants and customers then tap "Turn on notifications" once per device. On an iPhone or iPad the page must first be added to the Home Screen (needs iOS 16.4 or later).
- [ ] **Email is now required for customers:** new customers must confirm their email before they can order, so your email sender (below) must work before launch. `REQUIRE_VERIFIED_EMAIL=0` turns this off, for testing only.
- [ ] The Mapbox token also powers the address suggestions at checkout.
- [ ] **Email sender** for password resets (any SMTP service): set `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASS`, `MAIL_FROM`, and `APP_URL`. Set up SPF/DKIM on your domain so the emails don't land in spam.
- [ ] Optional: Google Maps key if you later want in-app routing (the driver Navigate button works without one).
- [ ] Set `ADMIN_PHONE` and `ADMIN_EMAIL` so you get a text and email when an order gets stuck (no driver, restaurant silent, food not picked up).

## 3. Hosting
- [ ] Buy the domain and point DNS at your host.
- [ ] Managed Postgres with PostGIS enabled; automated backups on.
- [ ] Host the FastAPI app (any Python host) and the static pages; HTTPS on both. Set `API` in `index.html` and `merchant.html` to the real backend URL, and `ALLOWED_ORIGINS` to your site's URL.
- [ ] Set up the production database with `python migrate.py` (it applies `schema.sql` once, then any files in `migrations/`). Do NOT load `seed_demo.sql` in production.
- [ ] Easiest all-in-one hosting: a small cloud server running `docker compose up -d --build` (see README). Put HTTPS in front of it (a reverse proxy such as Caddy handles certificates).
- [ ] Sign up for an uptime monitor pointed at `/health` and an error-tracking service so you hear about problems before customers do.
- [ ] Practise restoring a database backup once before launch.
- [ ] Run the backend with a process manager so it restarts on failure (the dispatch, timeout and escalation workers live inside it).

## 4. Real data to enter
- [ ] Check the Selkirk centre coordinates in `service_area`.
- [ ] Review the fee settings in `service_area` (delivery base and per-km, extended-zone fee, service fee %, small-order fee) and `DRIVER_BASE_PAY_CENTS` and `POINT_VALUE_CENTS` in `main.py`. Defaults follow the DoorDash-minus-20% model above.
- [ ] Add each restaurant (name, exact map location, phone in +1XXXXXXXXXX format) in `admin.html`. If one company runs several locations, add the owner first and give each location that owner's ID.
- [ ] Add each driver (with a mobile number, so they get a text when an offer arrives).
- [ ] **Create your own admin login first** (using the admin key once): in `admin.html` unlock with the key, Add admin (your name), then Create login with role Admin and that ID. From then on sign in with your email and password. Add anyone else who needs access the same way.
- [ ] Use `admin.html` to add restaurants and drivers and create their logins.
- [ ] Store the shared admin key somewhere safe and use it only in an emergency. Anyone with it can cancel orders and create accounts.

## 5. People and operations
- [ ] Sign up the first restaurants in person; set up a tablet for each (open `merchant.html`, install to home screen, turn the volume up).
- [ ] **Your driver team:** you plus about 22 drivers expected at launch. Each needs a signed driver agreement, a valid licence, vehicle insurance that covers delivery, and a mobile number (for offer texts). Check licences and run background checks.
- [ ] Create a support phone number or email and decide who answers it.
- [ ] Write the plan for what staff do when no driver accepts an order (the system retries but cannot conjure drivers).

## 6. Testing before launch
- [ ] Run `tests/integration_test.py` against a test database (instructions are in the file's header). Rerun it after any change.
- [ ] Full test order in Stripe test mode on real phones: customer, restaurant tablet and driver, all at once.
- [ ] Test an address in each zone (inside 30 km, 30 to 40 km, beyond 40 km) and check the fees.
- [ ] Test a rejected order, a timed-out order and an abandoned checkout, and confirm the card hold is released and Bizz Bucks are refunded.
- [ ] Let an order sit unanswered and confirm the SMS (about 1 min) and call (about 2 min) arrive.
- [ ] Have someone independent do a basic security review.
- [ ] Switch Stripe from test keys to live keys last.

## 6b. What is built, and what is still open
**Built:** item options (sizes, drink choices, "no pickles") with an import file, restaurant opening hours, menu photos, drafts that stay hidden until each price is confirmed, per-item serving hours (breakfast), an "I have arrived" step, delivery photos, ratings, saved addresses with address suggestions, reorder and a fuller order history, individual admin logins with a log of every change, email confirmation before a customer can order, push notifications (new offers for drivers, new orders for restaurants, order updates for customers), system-wide busy mode, restaurant order caps and pause, owners with several locations, bulk menu import, automatic cancel-and-refund when no driver accepts (default 20 minutes, `NO_DRIVER_CANCEL_MIN` in `main.py`), partial refunds, driver problem reports, reassigning a driver, and emailed receipts.

**Still open:**
- **Taxes (needs your accountant first).** Nothing calculates GST or PST yet, and this is now the biggest gap. Two separate questions for your accountant: (1) DROP's own registration, which you say is not needed until $30,000 of revenue; (2) tax on the restaurant's food. Even if DROP is not registered, a restaurant such as McDonald's is, and it must charge GST and PST on food, so checkout will need to collect it for them. Ask: what is taxed (food, delivery fee, service fee, tip), who collects and remits it, and what must appear on receipts. Send me the answers and I will add it.
- **Driver location with a locked phone.** Push notifications now wake a driver for a new offer, but sharing live location still needs the driver page open. A native app is the real fix.
- **POS integration** (Square first, if your restaurants use it).
- **Size upgrades and combo-specific prices.** The options system supports them, but I have no prices. The franchisee supplies them (see the McDonald's steps below).
- **Not yet tested on real devices:** push notifications, photo capture, address suggestions and every page layout. Plan a full test with real phones.
- **Decide:** the no-driver rule is set to cancel and refund at 20 minutes and to re-ask drivers who declined after 3 minutes. Change `NO_DRIVER_CANCEL_MIN` and `REOFFER_AFTER_MIN` in `main.py` if you want different timing.

### McDonald's Selkirk menu (draft, needs the franchisee)
The two locations: **McDonald's (WM Selkirk)**, 1016 Manitoba Ave. (inside the Walmart), and **McDonald's (Selkirk)**, 172 Main Street. `menus/mcdonalds_selkirk_menu.csv` holds 77 items, all imported as hidden drafts. Only 19 have a price, and those came from DoorDash, Uber Eats and Skip pages, not in-store menus. The other 58 are at $0.00 and need a price. Prices differ between the two locations (the 10-piece McNuggets was $11.19 at Manitoba Ave. and $10.89 on Main Street), so each location needs its own check. Read `menus/mcdonalds_selkirk_notes.md` for every price source and what could not be confirmed.
- [ ] **Send the franchisee the question list** in `menus/franchisee_questions.md` (it has a draft email). It covers permission to use a third-party platform, **official menu photos and logo rules**, per-location prices, sizes, hours, kitchen capacity and payouts. Keep the written answers.
- [ ] **Quickest way to finish:** open the DoorDash link in your own browser, copy the menu text (or take screenshots of each section) and send it to me. I will turn it into the file with the exact names and prices. Those are still DoorDash prices, so the franchisee confirms them.
- [ ] Get the real price list from the franchisee (ideally a POS export or the in-store menu for each location) and whether the two locations charge the same.
- [ ] Get the real breakfast times and the lunch start. The file uses breakfast 06:00 to 11:00 (a guess) and lunch and dinner 11:00 to 21:30 (from DoorDash's menu hours for Manitoba Ave.). Hours in the file are the same every day.
- [ ] Get the restaurant phone numbers and exact map coordinates (latitude and longitude) for both addresses.
- [ ] Have the franchisee remove items they do not sell and add any missing ones (add a line to the CSV or use the Add item form).
- [ ] After the menu is imported, paste `menus/mcdonalds_selkirk_options.csv` into the **Options** box. It adds "Make it your way" (no pickles and so on), a drink choice for meals, and dipping sauces for McNuggets. Size upgrades and prices for extras are not in the file; the franchisee supplies them and they are added as lines in the same format.
- [ ] Take or upload a photo for each popular item (the Photo button on each menu item).
- [ ] The owner confirms each price in `merchant.html` (or fixes the CSV and re-imports it with `live` in the status column), then uses "Copy this menu to another location" and checks prices at the second location.
- [ ] Place a test order and compare the total with the in-store price.

## 6d. Busy mode and order caps (built)
- **System-wide busy mode** turns on when MORE than 10 orders are in progress (waiting for the restaurant, being made, waiting for a driver, or out for delivery). It turns off when the count falls to 7 or fewer, so it does not flicker. Change `BUSY_ON_ABOVE` and `BUSY_OFF_AT_OR_BELOW` in `main.py`.
- **Customers** see a banner and a note at checkout, before they pay, that we are busy and delays are likely.
- **Drivers** see a banner in the app. Drivers who are offline get one text (at most every 30 minutes) asking them to go online.
- **Restaurants** see a banner on the tablet and hear three beeps when it starts.
- **Wording:** the driver message says demand is high and now is a good time to be online and earn more, plus "Drive safe." I avoided "hurry up" on purpose. Telling contractors to rush can be used as evidence that you control how they work, and it encourages unsafe driving. Edit `BUSY_MESSAGES` in `main.py` if you want different wording, and ask your lawyer first.
- **Override:** `admin.html` has Auto, Force on and Force off, for example before a known event.
- **Restaurant order cap:** in `admin.html`, set how many open orders a restaurant can hold (waiting, being made, or waiting for pickup). At the cap, customers see it as busy and new orders are refused until it drops. Restaurants can also tap Pause 10 or 30 minutes. Suggestion: set each McDonald's location's cap after you watch real lunch and dinner rushes.

## 7. Expected costs (CAD unless noted)

Figures marked **(researched)** come from published pricing checked in October 2026. Figures marked **(estimate)** are my planning ranges, not quotes. Get real quotes before you commit.

### One-time
| Item | Cost |
|---|---|
| Sole proprietorship setup: name search $45 + name reservation $60 + business licence $200 to $250 | **$305 to $355** (your figures; confirm the licence fee with the City of Selkirk) |
| Lawyer: terms of service, privacy policy, restaurant and driver agreements | $2,000 to $6,000 (estimate) |
| Accountant setup: GST/PST, payroll or contractor setup, bookkeeping | $300 to $1,000 (estimate) |
| Domain name | $20 to $40 per year (estimate) |
| Tablets for restaurants (basic Android tablet plus stand), per restaurant | $150 to $300 (estimate) |
| Driver criminal record checks, per driver | $25 to $60 (estimate) |
| Printed flyers, window decals, signage | $300 to $1,000 (estimate) |
| Independent security review (optional but advised) | $0 if self-reviewed; $2,000 to $5,000 for a professional test (estimate) |
| Launch promotions: first-order credits and a guaranteed minimum for early drivers | $1,000 to $3,000 (estimate). This is often the biggest early cost. |

### Recurring
| Item | Cost |
|---|---|
| App server + managed Postgres with PostGIS + static page hosting | $30 to $100 per month at launch size (estimate) |
| Email sending for password resets and alerts | $0 to $20 per month (estimate) |
| Twilio: phone number plus texts and calls to restaurants and you | under $10 per month early on. Third-party figures put texts at about $0.0075 per segment plus carrier fees and calls at about $0.013 per minute (USD); confirm on Twilio's Canada page. |
| Mapbox maps and address search | $0 up to 50,000 map loads and 100,000 temporary address lookups per month, then $5 per 1,000 loads and $0.75 per 1,000 lookups (researched) |
| Mapbox permanent geocoding (see warning below) | $5 per 1,000 lookups, no free tier (researched). About $5 to $15 per month at 1,000 to 3,000 lookups. |
| Stripe card processing | 2.9% + $0.30 per domestic card payment, no monthly fee; international cards cost about 0.8% more; $15 per dispute (researched) |
| Insurance: general liability plus delivery-related coverage | $1,500 to $5,000 per year, very variable (estimate; get broker quotes) |
| Bookkeeping | $100 to $300 per month (estimate) |
| Support phone line | $20 to $40 per month (estimate) |

**Realistic startup range:** roughly $5,000 to $15,000 before your first order, plus $300 to $700 per month in running costs before any per-order costs. Most of the range is legal, insurance and promotions.

> **Mapbox warning:** DROP stores each customer's delivery coordinates. Mapbox's terms treat stored geocoding results as "permanent geocoding," which is billed separately. Before launch, confirm with Mapbox which endpoint you must use for stored addresses (the address search in `index.html` currently uses the temporary one) and switch it, or use a geocoder whose terms allow storage.

### Pricing model: DoorDash minus 20%
Every DROP fee is built **20% below DoorDash's**: restaurant commission, customer service fee, small-order fee and delivery fee. Restaurants set their own food prices and driver pay is fixed ($5.00 base plus tips), so fees alone cannot make the whole order exactly 20% cheaper. If you meant a different rule, such as a flat 20% off the customer's total, tell me.

| | DoorDash Canada (researched) | DROP now |
|---|---|---|
| Restaurant commission, delivery, Basic / Plus / Premier | 20% / 25% / 29% | **16%** default (20% and 23.2% are the Plus and Premier equivalents) |
| Restaurant free trial | 7 days (Basic), 30 days (Plus, Premier) | You choose per restaurant (commission-free months) |
| Customer service fee | A variable percentage of the food price; DoorDash's own help pages for other countries cite about 15% | **12%** of food |
| Small order fee | $2.00 under a $12 subtotal (from DoorDash's Canadian merchant terms) | **$1.60** under $12 |
| Customer delivery fee | Varies by restaurant and distance | $3.19 + $0.40 per km, plus $5.00 for addresses 30 to 40 km out (the earlier placeholders cut by 20%) |
| Driver pay | Base pay plus tips | $5.00 base + 100% of tips |

DoorDash's delivery fee has no single published figure, so the DROP delivery fee is my best match, not an exact one. All of these are editable (`service_area` table and `DRIVER_BASE_PAY_CENTS` in `main.py`). DoorDash's own numbers change, so recheck them before launch.

### What one order earns (example)
Food $25.00, 5 km, $4.00 tip. Delivery fee $3.19 + 5 x $0.40 = $5.19. Service fee 12% = $3.00. Customer pays $37.19. Card fees about $1.38. Driver gets $5.00 + $4.00 = $9.00.

| Commission on food | Restaurant receives | DROP keeps |
|---|---|---|
| 0% (promo period) | $25.00 | about $1.81 |
| 16% (default) | $21.00 | about $5.81 |
| 20% | $20.00 | about $6.81 |

A Bizz Bucks discount comes out of DROP's share. At about $6 per order, covering $500 to $1,500 per month of running costs takes roughly 85 to 260 orders per month. This is thinner than the previous 10% model, so watch it closely and check these figures against your real costs.

### How payouts work (manual e-Transfer)
- **Restaurants: weekly.** Every Monday, `admin.html` shows what each restaurant is owed for the previous Monday-to-Sunday (food price minus commission). You e-Transfer it, then tap Mark paid.
- **Drivers: they choose daily or weekly** in the driver screen. Daily drivers are owed yesterday's deliveries the next day; weekly drivers are owed last week's on Monday. Pay = $5.00 base + 100% of tips.
- **Where to send:** the report shows each person's login email. Confirm their e-Transfer email before the first payment.
- **Safe to click:** Mark paid only covers orders delivered before the cutoff shown in the report, so you can't mark something paid that you haven't seen. All cutoffs use Winnipeg time.
- **Your records:** "Download CSV" gives your bookkeeper the list.
- Put the payout schedule (restaurants weekly, drivers daily or weekly) in the restaurant and driver agreements.

## Optional later (not built)
- Native apps (needs Apple and Google developer accounts); the installable web app works without them.
- Automated payouts to restaurants and drivers (Stripe Connect), once manual weekly payouts become too much work.
