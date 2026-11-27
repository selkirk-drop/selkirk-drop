-- DROP: PostgreSQL 15+ / PostGIS 3+
CREATE EXTENSION IF NOT EXISTS postgis;

-- ───────────── Service area (single row, editable without redeploy) ─────────────
CREATE TABLE service_area (
  id                 smallint PRIMARY KEY DEFAULT 1 CHECK (id = 1),
  center             geography(Point,4326) NOT NULL,
  core_radius_m      int NOT NULL DEFAULT 30000,   -- normal delivery
  extended_radius_m  int NOT NULL DEFAULT 40000,   -- delivery with surcharge
  extended_fee_cents int NOT NULL DEFAULT 500,     -- the "X amount" - set your number
  base_fee_cents     int NOT NULL DEFAULT 319,     -- delivery fee = base + per km (20% under the earlier placeholders)
  per_km_fee_cents   int NOT NULL DEFAULT 40,
  service_fee_pct    double precision NOT NULL DEFAULT 12,   -- DoorDash-style % of food; 15% reference minus 20%
  small_order_fee_cents       int NOT NULL DEFAULT 160,        -- DoorDash $2.00 reference minus 20%
  small_order_threshold_cents int NOT NULL DEFAULT 1200        -- applies when food subtotal is under $12
);
-- Selkirk, MB approx centre (lng, lat). Verify and adjust.
INSERT INTO service_area (center)
VALUES (ST_SetSRID(ST_MakePoint(-96.8839, 50.1439), 4326)::geography);

-- ───────────── People & places ─────────────
CREATE TABLE users (
  id bigserial PRIMARY KEY,
  email text UNIQUE NOT NULL,
  name text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE owners (                      -- a company or franchisee with one or more locations
  id bigserial PRIMARY KEY,
  name text NOT NULL
);

CREATE TABLE merchants (
  id bigserial PRIMARY KEY,
  name text NOT NULL,
  location geography(Point,4326) NOT NULL,
  is_open boolean NOT NULL DEFAULT true,
  phone text,                                   -- E.164 e.g. +12045551234, used for SMS/call alerts
  owner_id bigint REFERENCES owners,
  max_active_orders int CHECK (max_active_orders IS NULL OR max_active_orders > 0),   -- optional cap on orders the kitchen has open
  paused_until timestamptz,                     -- restaurant pressed Pause; hidden from new orders until then
  commission_pct double precision NOT NULL DEFAULT 16 CHECK (commission_pct BETWEEN 0 AND 100),
  commission_free_until date                    -- no commission on orders up to this date (launch promo)
);
CREATE INDEX merchants_gix ON merchants USING gist (location);

CREATE TYPE driver_status AS ENUM ('offline','available','offered','on_delivery');
CREATE TABLE drivers (
  id bigserial PRIMARY KEY,
  name text NOT NULL,
  status driver_status NOT NULL DEFAULT 'offline',
  location geography(Point,4326),
  location_updated_at timestamptz,
  payout_frequency text NOT NULL DEFAULT 'weekly' CHECK (payout_frequency IN ('daily','weekly')),
  phone text                                   -- E.164, used to text the driver when an offer arrives
);
CREATE INDEX drivers_gix ON drivers USING gist (location);
CREATE INDEX drivers_status_ix ON drivers (status);

-- ───────────── Geofence + fee, computed natively in the DB ─────────────
-- zone: 'core' | 'extended' | 'outside'
CREATE OR REPLACE FUNCTION check_zone(p_lng double precision, p_lat double precision)
RETURNS TABLE (zone text, distance_m double precision, zone_fee_cents int)
LANGUAGE sql STABLE AS $$
  SELECT
    CASE WHEN d <= a.core_radius_m     THEN 'core'
         WHEN d <= a.extended_radius_m THEN 'extended'
         ELSE 'outside' END,
    d,
    CASE WHEN d <= a.core_radius_m     THEN 0
         WHEN d <= a.extended_radius_m THEN a.extended_fee_cents
         ELSE NULL END
  FROM service_area a,
  LATERAL (SELECT ST_Distance(a.center,
           ST_SetSRID(ST_MakePoint(p_lng,p_lat),4326)::geography) AS d) x
$$;

-- delivery fee = base + per-km (merchant → customer) + zone surcharge
CREATE OR REPLACE FUNCTION delivery_fee_cents(
  p_merchant_id bigint, p_lng double precision, p_lat double precision)
RETURNS int LANGUAGE sql STABLE AS $$
  SELECT (a.base_fee_cents
        + ceil(ST_Distance(m.location,
            ST_SetSRID(ST_MakePoint(p_lng,p_lat),4326)::geography)/1000.0)::int
          * a.per_km_fee_cents
        + COALESCE((SELECT zone_fee_cents FROM check_zone(p_lng,p_lat)),0))
  FROM service_area a, merchants m WHERE m.id = p_merchant_id
$$;

-- ───────────── Orders ─────────────
CREATE TYPE order_status AS ENUM
 ('awaiting_payment','pending_merchant','dispatching','assigned','picked_up','delivered','cancelled');

CREATE TABLE orders (
  id bigserial PRIMARY KEY,
  user_id bigint NOT NULL REFERENCES users,
  merchant_id bigint NOT NULL REFERENCES merchants,
  driver_id bigint REFERENCES drivers,
  status order_status NOT NULL DEFAULT 'awaiting_payment',
  dropoff geography(Point,4326) NOT NULL,
  dropoff_address text NOT NULL,
  zone text NOT NULL,
  subtotal_cents int NOT NULL CHECK (subtotal_cents >= 0),
  delivery_fee_cents int NOT NULL CHECK (delivery_fee_cents >= 0),
  tip_cents int NOT NULL DEFAULT 0 CHECK (tip_cents >= 0),
  driver_base_pay_cents int NOT NULL,           -- shown to driver upfront
  stripe_payment_intent text UNIQUE,
  ready_at timestamptz,                         -- restaurant tapped "food is ready"
  points_redeemed int NOT NULL DEFAULT 0,       -- Bizz Bucks spent on this order
  discount_cents int NOT NULL DEFAULT 0,        -- food discount paid for by DROP, not the restaurant
  customer_phone text NOT NULL DEFAULT '',      -- shown to the driver only after they accept
  delivery_instructions text NOT NULL DEFAULT '',
  kitchen_notes text NOT NULL DEFAULT '',       -- shown to the restaurant, e.g. 'no onions'
  service_fee_cents int NOT NULL DEFAULT 0,
  small_order_fee_cents int NOT NULL DEFAULT 0,
  delivered_at timestamptz,
  arrived_at timestamptz,                       -- driver tapped 'I have arrived'
  delivery_photo bytea,                         -- proof of delivery
  delivery_photo_type text,
  dispatching_at timestamptz,                   -- when the restaurant accepted; drives the no-driver timeout
  issue text,                                   -- problem reported by the driver, e.g. 'no_show: nobody answers'
  issue_at timestamptz,
  commission_cents int NOT NULL DEFAULT 0,      -- DROP's cut of the food, fixed when the order is placed
  merchant_paid_at timestamptz,                 -- set when you have paid the restaurant for this order
  admin_alert_at timestamptz,                   -- operator was told this order is stuck
  alert_sms_at timestamptz,                     -- restaurant escalation markers
  alert_call_at timestamptz,
  paid_at timestamptz,                          -- set when the card hold succeeds; starts the restaurant timer
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX orders_status_ix ON orders (status);

-- ───────────── Dispatch: one row per offer, 120s window ─────────────
CREATE TYPE offer_status AS ENUM ('pending','accepted','declined','expired');
CREATE TABLE dispatch_offers (
  id bigserial PRIMARY KEY,
  order_id bigint NOT NULL REFERENCES orders,
  driver_id bigint NOT NULL REFERENCES drivers,
  status offer_status NOT NULL DEFAULT 'pending',
  pickup_distance_m int NOT NULL,
  payout_base_cents int NOT NULL,               -- exact payout, snapshot at offer time
  payout_tip_cents int NOT NULL,                -- 100% of tip
  offered_at timestamptz NOT NULL DEFAULT now(),
  expires_at timestamptz NOT NULL DEFAULT now() + interval '120 seconds',
  UNIQUE (order_id, driver_id)                  -- never re-offer to same driver
);
-- Only one live offer per order
CREATE UNIQUE INDEX one_pending_offer_per_order
  ON dispatch_offers (order_id) WHERE status = 'pending';

-- ───────────── Selkirk Bizz Bucks: append-only ledger + guarded balance ─────────────
CREATE TABLE loyalty_accounts (
  user_id bigint PRIMARY KEY REFERENCES users,
  balance bigint NOT NULL DEFAULT 0 CHECK (balance >= 0)   -- DB itself refuses overdraft
);

CREATE TABLE loyalty_ledger (
  id bigserial PRIMARY KEY,
  user_id bigint NOT NULL REFERENCES users,
  delta bigint NOT NULL CHECK (delta <> 0),
  balance_after bigint NOT NULL CHECK (balance_after >= 0),
  reason text NOT NULL,                          -- 'earn_order','redeem_order','adjustment'
  order_id bigint REFERENCES orders,
  idempotency_key text NOT NULL UNIQUE,          -- retries can never double-apply
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX loyalty_ledger_user_ix ON loyalty_ledger (user_id, id DESC);

-- Ledger rows can never be edited or deleted
CREATE OR REPLACE FUNCTION loyalty_ledger_immutable() RETURNS trigger
LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'loyalty_ledger is append-only'; END $$;
CREATE TRIGGER loyalty_ledger_no_mutate
  BEFORE UPDATE OR DELETE ON loyalty_ledger
  FOR EACH ROW EXECUTE FUNCTION loyalty_ledger_immutable();

-- The ONLY way points change. Row lock serialises concurrent spends.
CREATE OR REPLACE FUNCTION loyalty_apply(
  p_user bigint, p_delta bigint, p_reason text, p_order bigint, p_key text)
RETURNS bigint LANGUAGE plpgsql AS $$
DECLARE v_balance bigint;
BEGIN
  -- idempotent replay: return the stored result
  SELECT balance_after INTO v_balance FROM loyalty_ledger WHERE idempotency_key = p_key;
  IF FOUND THEN RETURN v_balance; END IF;

  INSERT INTO loyalty_accounts (user_id) VALUES (p_user) ON CONFLICT DO NOTHING;
  SELECT balance INTO v_balance FROM loyalty_accounts WHERE user_id = p_user FOR UPDATE;

  IF v_balance + p_delta < 0 THEN
    RAISE EXCEPTION 'insufficient_points' USING ERRCODE = 'P0001';
  END IF;

  v_balance := v_balance + p_delta;
  UPDATE loyalty_accounts SET balance = v_balance WHERE user_id = p_user;
  INSERT INTO loyalty_ledger (user_id, delta, balance_after, reason, order_id, idempotency_key)
  VALUES (p_user, p_delta, v_balance, p_reason, p_order, p_key);
  RETURN v_balance;
END $$;

-- ───────────── Driver payouts (one row per delivered order) ─────────────
CREATE TABLE driver_payouts (
  id bigserial PRIMARY KEY,
  order_id bigint NOT NULL UNIQUE REFERENCES orders,
  driver_id bigint NOT NULL REFERENCES drivers,
  base_cents int NOT NULL,
  tip_cents int NOT NULL,
  total_cents int GENERATED ALWAYS AS (base_cents + tip_cents) STORED,
  paid_at timestamptz,                          -- set when you have paid the driver
  created_at timestamptz NOT NULL DEFAULT now()
);

-- ───────────── Accounts / auth (one login table, role decides which ref_id it points to) ─────────────
CREATE TYPE account_role AS ENUM ('customer','driver','merchant','owner','admin');
CREATE TABLE accounts (
  id bigserial PRIMARY KEY,
  email text UNIQUE NOT NULL,
  password_hash text NOT NULL,
  role account_role NOT NULL,
  ref_id bigint NOT NULL,                 -- users.id | drivers.id | merchants.id, by role
  created_at timestamptz NOT NULL DEFAULT now(),
  terms_accepted_at timestamptz,
  email_verified_at timestamptz,               -- customers must confirm their email before ordering
  UNIQUE (role, ref_id)
);

-- ───────────── Menus (prices live here; the server never trusts client prices) ─────────────
CREATE TABLE menu_items (
  id bigserial PRIMARY KEY,
  merchant_id bigint NOT NULL REFERENCES merchants,
  name text NOT NULL,
  description text NOT NULL DEFAULT '',
  category text NOT NULL DEFAULT 'Menu',
  price_cents int NOT NULL CHECK (price_cents >= 0),
  is_available boolean NOT NULL DEFAULT true,
  price_confirmed boolean NOT NULL DEFAULT true,   -- false = draft: hidden until the restaurant confirms the price
  available_from time,                             -- optional serving hours (Winnipeg time), e.g. breakfast 06:00 to 10:30
  available_until time,
  photo bytea,                                     -- small photo, resized on the phone before upload
  photo_type text
);
CREATE INDEX menu_items_merchant_ix ON menu_items (merchant_id);

-- ───────────── Item options: sizes, drink choices, "no pickles" ─────────────
CREATE TABLE option_groups (
  id bigserial PRIMARY KEY,
  merchant_id bigint NOT NULL REFERENCES merchants,
  name text NOT NULL,                              -- e.g. "Choose your drink"
  min_select int NOT NULL DEFAULT 0 CHECK (min_select >= 0),   -- 1 or more = the customer must choose
  max_select int NOT NULL DEFAULT 1 CHECK (max_select >= 1),
  CHECK (min_select <= max_select),
  UNIQUE (merchant_id, name)
);
CREATE TABLE options (
  id bigserial PRIMARY KEY,
  group_id bigint NOT NULL REFERENCES option_groups ON DELETE CASCADE,
  name text NOT NULL,
  price_delta_cents int NOT NULL DEFAULT 0 CHECK (price_delta_cents BETWEEN -10000 AND 100000),
  is_available boolean NOT NULL DEFAULT true,
  sort int NOT NULL DEFAULT 0,
  UNIQUE (group_id, name)
);
CREATE TABLE menu_item_groups (                    -- which items offer which option groups
  item_id bigint NOT NULL REFERENCES menu_items ON DELETE CASCADE,
  group_id bigint NOT NULL REFERENCES option_groups ON DELETE CASCADE,
  PRIMARY KEY (item_id, group_id)
);

-- Snapshot of what was ordered, at the price charged
CREATE TABLE order_items (
  id bigserial PRIMARY KEY,
  order_id bigint NOT NULL REFERENCES orders,
  menu_item_id bigint NOT NULL REFERENCES menu_items,
  name text NOT NULL,
  unit_price_cents int NOT NULL,
  qty int NOT NULL CHECK (qty > 0),
  options jsonb NOT NULL DEFAULT '[]'::jsonb       -- the choices made, with their prices at the time
);
CREATE INDEX order_items_order_ix ON order_items (order_id);

-- ───────────── Password resets (only a hash of the emailed token is stored) ─────────────
CREATE TABLE password_resets (
  token_hash text PRIMARY KEY,
  account_id bigint NOT NULL REFERENCES accounts,
  expires_at timestamptz NOT NULL,
  used_at timestamptz
);

-- ───────────── Refunds (partial refunds recorded with a reason) ─────────────
CREATE TABLE order_refunds (
  id bigserial PRIMARY KEY,
  order_id bigint NOT NULL REFERENCES orders,
  amount_cents int NOT NULL CHECK (amount_cents > 0),
  reason text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);

-- ───────────── Busy mode: one row of system-wide state ─────────────
CREATE TABLE busy_state (
  id smallint PRIMARY KEY DEFAULT 1 CHECK (id = 1),
  is_busy boolean NOT NULL DEFAULT false,
  override text NOT NULL DEFAULT 'auto' CHECK (override IN ('auto','on','off')),
  since timestamptz,
  last_sms_at timestamptz
);
INSERT INTO busy_state (id) VALUES (1);

-- ───────────── Weekly opening hours (no rows = always open) ─────────────
CREATE TABLE merchant_hours (
  merchant_id bigint NOT NULL REFERENCES merchants,
  dow smallint NOT NULL CHECK (dow BETWEEN 0 AND 6),     -- 0 = Monday
  open_time time NOT NULL,
  close_time time NOT NULL,
  PRIMARY KEY (merchant_id, dow),
  CHECK (open_time < close_time)
);

-- ───────────── Ratings (one per order) ─────────────
CREATE TABLE ratings (
  order_id bigint PRIMARY KEY REFERENCES orders,
  user_id bigint NOT NULL REFERENCES users,
  driver_id bigint REFERENCES drivers,
  merchant_id bigint NOT NULL REFERENCES merchants,
  driver_stars int CHECK (driver_stars BETWEEN 1 AND 5),
  restaurant_stars int CHECK (restaurant_stars BETWEEN 1 AND 5),
  comment text NOT NULL DEFAULT '',
  created_at timestamptz NOT NULL DEFAULT now()
);

-- ───────────── Saved addresses ─────────────
CREATE TABLE saved_addresses (
  id bigserial PRIMARY KEY,
  user_id bigint NOT NULL REFERENCES users,
  label text NOT NULL,
  address text NOT NULL,
  lat double precision NOT NULL,
  lng double precision NOT NULL
);
CREATE INDEX saved_addresses_user_ix ON saved_addresses (user_id);

-- ───────────── Individual admin logins + a log of everything they change ─────────────
CREATE TABLE admins (
  id bigserial PRIMARY KEY,
  name text NOT NULL
);
CREATE TABLE admin_audit (
  id bigserial PRIMARY KEY,
  who text NOT NULL,                            -- 'admin:<id>' or 'admin-key'
  method text NOT NULL,
  path text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);

-- ───────────── Email confirmation links (only a hash of the token is stored) ─────────────
CREATE TABLE email_verifications (
  token_hash text PRIMARY KEY,
  account_id bigint NOT NULL REFERENCES accounts,
  expires_at timestamptz NOT NULL,
  used_at timestamptz
);

-- ───────────── Push notification subscriptions (one per device) ─────────────
CREATE TABLE push_subscriptions (
  id bigserial PRIMARY KEY,
  role text NOT NULL,
  ref_id bigint NOT NULL,
  endpoint text NOT NULL UNIQUE,
  p256dh text NOT NULL,
  auth text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX push_subscriptions_who_ix ON push_subscriptions (role, ref_id);
