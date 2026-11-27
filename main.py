"""
DROP - modular monolith (FastAPI + asyncpg + PostGIS)
Run:  pip install fastapi uvicorn asyncpg stripe pydantic pyjwt
      DATABASE_URL=... STRIPE_SECRET_KEY=... JWT_SECRET=... ADMIN_KEY=... uvicorn main:app --reload
Modules (split into folders later if needed): geo, orders, dispatch, loyalty, drivers
"""
import asyncio, base64, csv, hashlib, hmac, io, json, os, re, secrets, time
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from datetime import time as dtime

import asyncpg
import httpx
import jwt
import stripe
from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

stripe.api_key = os.getenv("STRIPE_SECRET_KEY", "")
DRIVER_BASE_PAY_CENTS = 500          # flat base; driver also gets 100% of tip
OFFER_SECONDS = 120
NO_DRIVER_CANCEL_MIN = 20      # cancel and refund if no driver accepts within this many minutes
REOFFER_AFTER_MIN = 3          # drivers who declined or timed out can be asked again after this long
BUSY_ON_ABOVE = 10             # busy mode turns ON when MORE than this many orders are in progress
BUSY_OFF_AT_OR_BELOW = 7       # ...and OFF again at this many or fewer (stops it flickering on and off)
BUSY_SMS_COOLDOWN_MIN = 30     # offline drivers are texted at most once per this many minutes
BUSY_MESSAGES = {
    "customer": "We are busy right now, so orders may take longer than usual. Thank you for your patience.",
    "driver": "Orders are stacking up in Selkirk. Demand is high, so now is a great time to be online and earn more. Drive safe.",
    "merchant": "The community is hungry right now. Expect a rush of orders. Stay alert and keep tickets moving.",
}
MENU_TZ = "America/Winnipeg"

def in_window(p: str = "") -> str:
    """SQL test: is a menu item inside its serving hours right now (Winnipeg time)? No hours set = always."""
    t = f"(now() AT TIME ZONE '{MENU_TZ}')::time"
    return (f"({p}available_from IS NULL OR {p}available_until IS NULL OR CASE WHEN {p}available_from <= {p}available_until "
            f"THEN {t} BETWEEN {p}available_from AND {p}available_until "
            f"ELSE {t} >= {p}available_from OR {t} <= {p}available_until END)")

HOURS_RE = re.compile(r"^(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})$")

def parse_hours(txt: str):
    """'06:00-10:30' -> (time, time). Blank -> (None, None). Anything else raises ValueError."""
    txt = txt.strip()
    if not txt:
        return None, None
    m = HOURS_RE.match(txt)
    if not m:
        raise ValueError
    h1, m1, h2, m2 = (int(x) for x in m.groups())
    if not (0 <= h1 < 24 and 0 <= h2 < 24 and 0 <= m1 < 60 and 0 <= m2 < 60):
        raise ValueError
    return dtime(h1, m1), dtime(h2, m2)

def open_now(mid: str) -> str:
    """SQL test: is the restaurant inside its weekly opening hours right now? No hours saved = always open."""
    t = f"(now() AT TIME ZONE '{MENU_TZ}')"
    return (f"(NOT EXISTS (SELECT 1 FROM merchant_hours h WHERE h.merchant_id = {mid}) OR EXISTS (SELECT 1 FROM merchant_hours h "
            f"WHERE h.merchant_id = {mid} AND h.dow = extract(isodow FROM {t})::int - 1 AND {t}::time BETWEEN h.open_time AND h.close_time))")

MAGIC = {"image/jpeg": b"\xff\xd8", "image/png": b"\x89PNG", "image/webp": b"RIFF"}

def parse_image(data_url: str, max_bytes: int = 400_000):
    """Accepts a data URL (JPEG, PNG or WebP). Returns (mime type, bytes) or raises 422."""
    m = re.match(r"^data:(image/(?:jpeg|png|webp));base64,(.+)$", data_url or "", re.S)
    if not m:
        raise HTTPException(422, "Send a JPEG, PNG or WebP image")
    try:
        raw = base64.b64decode(m.group(2), validate=True)
    except Exception:
        raise HTTPException(422, "That image could not be read")
    if len(raw) > max_bytes:
        raise HTTPException(422, "That image is too large; try a smaller photo")
    if not raw.startswith(MAGIC[m.group(1)]):
        raise HTTPException(422, "That file is not a real image")
    return m.group(1), raw

def image_response(raw: bytes, mime: str, private: bool = False):
    return Response(content=raw, media_type=mime, headers={"X-Content-Type-Options": "nosniff",
                    "Cache-Control": "private, max-age=300" if private else "public, max-age=3600"})
POINT_VALUE_CENTS = 1        # 1 Bizz Buck = 1 cent off food (100 points = $1)
pool: asyncpg.Pool

async def sx(fn, *a, **k):
    """Run a blocking Stripe call in a thread so it never freezes the server."""
    return await asyncio.to_thread(fn, *a, **k)


@asynccontextmanager
async def lifespan(app: FastAPI):
    global pool
    pool = await asyncpg.create_pool(os.environ["DATABASE_URL"])
    task = asyncio.create_task(dispatch_loop())
    task2 = asyncio.create_task(merchant_timeout_loop())
    task3 = asyncio.create_task(escalation_loop())
    task4 = asyncio.create_task(admin_alert_loop())
    task5 = asyncio.create_task(busy_loop())
    yield
    task.cancel(); task2.cancel(); task3.cancel(); task4.cancel(); task5.cancel()
    await pool.close()

app = FastAPI(title="DROP", lifespan=lifespan)
app.add_middleware(CORSMiddleware,
    allow_origins=os.getenv("ALLOWED_ORIGINS", "http://localhost:8080").split(","),
    allow_methods=["*"], allow_headers=["*"])


# ═════════════════════ AUTH ═════════════════════
JWT_SECRET = os.environ["JWT_SECRET"]
ADMIN_KEY = os.getenv("ADMIN_KEY", "")
TOKEN_HOURS = 12

def hash_pw(pw: str) -> str:
    salt = secrets.token_bytes(16)
    return salt.hex() + ":" + hashlib.scrypt(pw.encode(), salt=salt, n=2**14, r=8, p=1).hex()

def check_pw(pw: str, stored: str) -> bool:
    salt_hex, h = stored.split(":")
    got = hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt_hex), n=2**14, r=8, p=1).hex()
    return hmac.compare_digest(got, h)

DUMMY_HASH = hash_pw("not-a-real-password")   # keeps login timing the same for unknown emails

def make_token(account_id: int, role: str, ref_id: int) -> str:
    return jwt.encode({"sub": str(account_id), "role": role, "ref": ref_id,
                       "exp": int(time.time()) + TOKEN_HOURS * 3600}, JWT_SECRET, algorithm="HS256")

def auth(*roles):
    """Dependency: requires a valid token whose role is one of `roles`."""
    async def dep(authorization: str = Header(None)):
        if not authorization or not authorization.startswith("Bearer "):
            raise HTTPException(401, "Login required")
        try:
            claims = jwt.decode(authorization[7:], JWT_SECRET, algorithms=["HS256"])
        except jwt.PyJWTError:
            raise HTTPException(401, "Session expired, please log in again")
        if claims["role"] not in roles:
            raise HTTPException(403, "Not allowed")
        return claims
    return dep

def own(me, ref_id: int):
    if me["ref"] != ref_id:
        raise HTTPException(403, "Not your resource")

FAILS: dict[str, list[float]] = {}     # in-memory; move to Redis if you run several workers

def throttle(key: str):
    now = time.time()
    FAILS[key] = recent = [t for t in FAILS.get(key, []) if now - t < 900]
    if len(recent) >= 5:
        raise HTTPException(429, "Too many attempts. Try again in 15 minutes.")

class Creds(BaseModel):
    email: str
    password: str

class Register(Creds):
    name: str
    accept_terms: bool = False

@app.post("/auth/register")
async def register(r: Register):
    """Customer self-signup. Drivers and restaurants are created by you (see /admin/accounts)."""
    email = r.email.strip().lower()
    if not r.accept_terms:
        raise HTTPException(422, "Please accept the Terms and Privacy Policy to sign up")
    if len(r.password) < 8:
        raise HTTPException(422, "Password must be at least 8 characters")
    async with pool.acquire() as c, c.transaction():
        if await c.fetchval("SELECT 1 FROM accounts WHERE email=$1", email):
            raise HTTPException(409, "That email is already registered")
        uid = await c.fetchval("INSERT INTO users (email, name) VALUES ($1,$2) RETURNING id", email, r.name)
        aid = await c.fetchval("""INSERT INTO accounts (email, password_hash, role, ref_id, terms_accepted_at)
            VALUES ($1,$2,'customer',$3, now()) RETURNING id""", email, hash_pw(r.password), uid)
    try:
        await send_verification(aid, email)
    except Exception as e:                       # signup still works; they can ask for the link again
        print("verification email error:", e)
    return {"token": make_token(aid, "customer", uid), "role": "customer", "verified": False}

@app.post("/auth/login")
async def login(c: Creds):
    key = c.email.strip().lower()
    throttle(key)
    row = await pool.fetchrow("SELECT * FROM accounts WHERE email=$1", key)
    ok = check_pw(c.password, row["password_hash"] if row else DUMMY_HASH)
    if not row or not ok:
        FAILS.setdefault(key, []).append(time.time())
        raise HTTPException(401, "Wrong email or password")
    FAILS.pop(key, None)
    return {"token": make_token(row["id"], row["role"], row["ref_id"]), "role": row["role"],
            "verified": row["email_verified_at"] is not None}

REQUIRE_VERIFIED_EMAIL = os.getenv("REQUIRE_VERIFIED_EMAIL", "1") == "1"

async def admin_only(request: Request, x_admin_key: str = Header(None), authorization: str = Header(None)):
    """Admin access: an individual admin login (preferred) or the shared ADMIN_KEY (first setup and emergencies).
    Every change (anything other than a read) is written to the admin log with who made it."""
    who = None
    if x_admin_key and ADMIN_KEY and hmac.compare_digest(x_admin_key, ADMIN_KEY):
        who = "admin-key"
    elif authorization and authorization.startswith("Bearer "):
        try:
            claims = jwt.decode(authorization[7:], JWT_SECRET, algorithms=["HS256"])
        except jwt.PyJWTError:
            raise HTTPException(401, "Session expired, please log in again")
        if claims.get("role") == "admin":
            who = f"admin:{claims['ref']}"
    if not who:
        raise HTTPException(403, "Admin login required")
    if request.method != "GET":
        await pool.execute("INSERT INTO admin_audit (who, method, path) VALUES ($1,$2,$3)", who, request.method, request.url.path)
    return who

class AdminAccount(Creds):
    role: str            # driver, merchant, owner or admin
    ref_id: int          # the existing driver, merchant, owner or admin id

@app.post("/admin/accounts", dependencies=[Depends(admin_only)])
async def admin_create_account(a: AdminAccount):
    table = {"driver": "drivers", "merchant": "merchants", "owner": "owners", "admin": "admins"}.get(a.role)
    if not table:
        raise HTTPException(422, "role must be driver, merchant, owner or admin")
    if not await pool.fetchval(f"SELECT 1 FROM {table} WHERE id=$1", a.ref_id):
        raise HTTPException(404, f"No {a.role} with that id")
    if len(a.password) < 8:
        raise HTTPException(422, "Password must be at least 8 characters")
    aid = await pool.fetchval("""INSERT INTO accounts (email, password_hash, role, ref_id, email_verified_at)
        VALUES ($1,$2,$3::account_role,$4, now()) RETURNING id""",
        a.email.strip().lower(), hash_pw(a.password), a.role, a.ref_id)
    return {"account_id": aid}

class AdminIn(BaseModel):
    name: str

@app.post("/admin/admins", dependencies=[Depends(admin_only)])
async def admin_add_admin(b: AdminIn):
    return {"admin_id": await pool.fetchval("INSERT INTO admins (name) VALUES ($1) RETURNING id", b.name.strip())}

@app.get("/admin/audit", dependencies=[Depends(admin_only)])
async def admin_audit_log():
    rows = await pool.fetch("""SELECT a.id, a.created_at, a.method, a.path, a.who, ad.name AS admin_name
        FROM admin_audit a LEFT JOIN admins ad ON a.who = 'admin:' || ad.id ORDER BY a.id DESC LIMIT 200""")
    return [dict(r) for r in rows]


# ═════════════════════ GEO ═════════════════════
class Point(BaseModel):
    lat: float
    lng: float

@app.post("/geo/check")
async def geo_check(p: Point):
    """Called as soon as the customer sets an address."""
    row = await pool.fetchrow("SELECT * FROM check_zone($1,$2)", p.lng, p.lat)
    if row["zone"] == "outside":
        return {"deliverable": False, "alert": "geofence",
                "message": "Sorry, this address is outside our delivery area."}
    return {"deliverable": True, "zone": row["zone"],
            "extra_fee_cents": row["zone_fee_cents"],
            "distance_m": round(row["distance_m"])}


# ═════════════════════ ORDERS ═════════════════════
class CartItem(BaseModel):
    menu_item_id: int
    qty: int
    option_ids: list[int] = []

class OrderIn(BaseModel):
    merchant_id: int
    dropoff: Point
    dropoff_address: str
    items: list[CartItem]
    tip_cents: int = 0
    points: int = 0          # Bizz Bucks to spend
    phone: str
    delivery_instructions: str = ""
    kitchen_notes: str = ""

@app.post("/orders")
async def create_order(o: OrderIn, me=Depends(auth("customer"))):
    if REQUIRE_VERIFIED_EMAIL and not await pool.fetchval(
            "SELECT email_verified_at IS NOT NULL FROM accounts WHERE role='customer' AND ref_id=$1", me["ref"]):
        raise HTTPException(403, "Please confirm your email first. We sent you a link when you signed up.")
    # 1. Geofence gate - BEFORE any payment is touched
    z = await pool.fetchrow("SELECT * FROM check_zone($1,$2)", o.dropoff.lng, o.dropoff.lat)
    if z["zone"] == "outside":
        raise HTTPException(422, detail={"alert": "geofence",
                            "message": "Address is outside our delivery area."})

    # 1b. Price the cart on the server from the menu
    mrow = await pool.fetchrow(f"""SELECT is_open, commission_pct, commission_free_until, {open_now("merchants.id")} AS open_now,
        (paused_until IS NOT NULL AND paused_until > now()) AS paused,
        (max_active_orders IS NOT NULL AND (SELECT count(*) FROM orders k WHERE k.merchant_id = merchants.id
            AND k.status IN ('pending_merchant','dispatching','assigned')) >= max_active_orders) AS at_cap
        FROM merchants WHERE id=$1""", o.merchant_id)
    if not mrow or not mrow["is_open"]:
        raise HTTPException(422, "This restaurant is closed right now")
    if not mrow["open_now"]:
        raise HTTPException(422, "This restaurant is outside its opening hours right now")
    if mrow["paused"] or mrow["at_cap"]:
        raise HTTPException(422, "This restaurant is busy and not taking new orders for a few minutes. Please try again shortly.")
    if o.tip_cents < 0 or not o.items or any(not 1 <= i.qty <= 50 for i in o.items):
        raise HTTPException(422, "Invalid order")
    digits = "".join(ch for ch in o.phone if ch.isdigit())
    if len(digits) == 11 and digits[0] == "1":
        digits = digits[1:]
    if len(digits) != 10:
        raise HTTPException(422, "Enter a valid 10-digit phone number so your driver can reach you")
    phone, instr, notes = "+1" + digits, o.delivery_instructions.strip()[:300], o.kitchen_notes.strip()[:300]
    found = await pool.fetch(f"""SELECT id, name, price_cents FROM menu_items
        WHERE merchant_id=$1 AND is_available AND price_confirmed AND {in_window()} AND id = ANY($2::bigint[])""",
        o.merchant_id, [i.menu_item_id for i in o.items])
    by_id = {r["id"]: r for r in found}
    links = await pool.fetch("""SELECT l.item_id, g.id AS gid, g.name AS gname, g.min_select, g.max_select
        FROM menu_item_groups l JOIN option_groups g ON g.id = l.group_id
        WHERE g.merchant_id=$1 AND l.item_id = ANY($2::bigint[])""", o.merchant_id, [i.menu_item_id for i in o.items])
    opts = {r["id"]: r for r in await pool.fetch("""SELECT op.id, op.group_id, op.name, op.price_delta_cents FROM options op
        JOIN option_groups g ON g.id = op.group_id WHERE g.merchant_id=$1 AND op.is_available""", o.merchant_id)}
    groups_for = {}
    for l in links:
        groups_for.setdefault(l["item_id"], {})[l["gid"]] = l
    lines = []
    for i in o.items:
        r = by_id.get(i.menu_item_id)
        if not r:
            raise HTTPException(422, "An item in your cart is no longer available")
        if len(set(i.option_ids)) != len(i.option_ids):
            raise HTTPException(422, "Each choice can only be picked once")
        groups = groups_for.get(r["id"], {})
        chosen, counts = [], {}
        for oid in i.option_ids:
            op = opts.get(oid)
            if not op or op["group_id"] not in groups:
                raise HTTPException(422, "A choice in your cart is no longer available")
            counts[op["group_id"]] = counts.get(op["group_id"], 0) + 1
            chosen.append({"id": op["id"], "group": groups[op["group_id"]]["gname"], "name": op["name"], "price": op["price_delta_cents"]})
        for gid, g in groups.items():
            if not g["min_select"] <= counts.get(gid, 0) <= g["max_select"]:
                raise HTTPException(422, f"Please choose {g['min_select']} to {g['max_select']} for \"{g['gname']}\" on {r['name']}")
        unit = r["price_cents"] + sum(x["price"] for x in chosen)
        if unit < 0:
            raise HTTPException(422, "Invalid choices")
        lines.append({"id": r["id"], "name": r["name"], "price_cents": unit, "qty": i.qty, "options": chosen})
    subtotal = sum(l["price_cents"] * l["qty"] for l in lines)
    free = mrow["commission_free_until"] and mrow["commission_free_until"] >= date.today()
    commission = 0 if free else round(subtotal * mrow["commission_pct"] / 100)   # on full food price, before any Bizz Bucks

    fee = await pool.fetchval("SELECT delivery_fee_cents($1,$2,$3)",
                              o.merchant_id, o.dropoff.lng, o.dropoff.lat)
    # Bizz Bucks discount the FOOD only. The restaurant is still paid the full subtotal
    # and the driver's pay is unchanged: DROP absorbs the cost of the discount.
    if o.points < 0:
        raise HTTPException(422, "Invalid points")
    balance = await pool.fetchval("SELECT balance FROM loyalty_accounts WHERE user_id=$1", me["ref"]) or 0
    if o.points > balance:
        raise HTTPException(409, "Not enough Bizz Bucks")
    discount = min(o.points * POINT_VALUE_CENTS, subtotal)
    points_used = discount // POINT_VALUE_CENTS
    cfg = await pool.fetchrow("SELECT service_fee_pct, small_order_fee_cents, small_order_threshold_cents FROM service_area")
    service_fee = round(subtotal * cfg["service_fee_pct"] / 100)
    small_fee = cfg["small_order_fee_cents"] if subtotal < cfg["small_order_threshold_cents"] else 0
    total = subtotal - discount + fee + service_fee + small_fee + o.tip_cents

    # 2. Authorise only (manual capture). Capture when the restaurant accepts.
    intent = await sx(stripe.PaymentIntent.create,
        amount=total, currency="cad", capture_method="manual",
        metadata={"merchant_id": o.merchant_id})

    try:
        async with pool.acquire() as c, c.transaction():      # order, items and points move together
            order_id = await c.fetchval("""
                INSERT INTO orders (user_id, merchant_id, dropoff, dropoff_address, zone,
                  subtotal_cents, delivery_fee_cents, tip_cents, driver_base_pay_cents,
                  stripe_payment_intent, points_redeemed, discount_cents, commission_cents, service_fee_cents, small_order_fee_cents,
                  customer_phone, delivery_instructions, kitchen_notes)
                VALUES ($1,$2,ST_SetSRID(ST_MakePoint($3,$4),4326)::geography,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17,$18,$19)
                RETURNING id""",
                me["ref"], o.merchant_id, o.dropoff.lng, o.dropoff.lat, o.dropoff_address,
                z["zone"], subtotal, fee, o.tip_cents, DRIVER_BASE_PAY_CENTS, intent.id,
                points_used, discount, commission, service_fee, small_fee, phone, instr, notes)
            await c.executemany("""INSERT INTO order_items (order_id, menu_item_id, name, unit_price_cents, qty, options)
                VALUES ($1,$2,$3,$4,$5,$6::jsonb)""", [(order_id, l["id"], l["name"], l["price_cents"], l["qty"], json.dumps(l["options"])) for l in lines])
            if points_used:
                await c.fetchval("SELECT loyalty_apply($1,$2,'redeem_order',$3,$4)",
                                 me["ref"], -points_used, order_id, f"redeem-order-{order_id}")
    except asyncpg.PostgresError as e:
        await sx(stripe.PaymentIntent.cancel, intent.id)               # don't leave an orphan card hold
        if "insufficient_points" in str(e):
            raise HTTPException(409, "Not enough Bizz Bucks")
        raise
    return {"order_id": order_id, "total_cents": total, "discount_cents": discount,
            "points_used": points_used, "client_secret": intent.client_secret,
            "breakdown": {"food": subtotal, "discount": discount, "delivery": fee,
                          "service": service_fee + small_fee, "tip": o.tip_cents}}

@app.post("/merchants/orders/{order_id}/accept")
async def merchant_accept(order_id: int, me=Depends(auth("merchant"))):
    failed = False
    async with pool.acquire() as c, c.transaction():
        row = await c.fetchrow("""SELECT id, user_id, points_redeemed, stripe_payment_intent FROM orders
            WHERE id=$1 AND merchant_id=$2 AND status='pending_merchant' FOR UPDATE""", order_id, me["ref"])
        if not row:
            raise HTTPException(409, "Order not awaiting merchant")
        try:
            await sx(stripe.PaymentIntent.capture, row["stripe_payment_intent"])    # charge first
            await c.execute("UPDATE orders SET status='dispatching', dispatching_at=now() WHERE id=$1", order_id)
        except Exception as e:
            print("capture failed for order", order_id, e)
            await c.execute("UPDATE orders SET status='cancelled' WHERE id=$1", order_id)
            failed = True
    if failed:
        await refund_points(row)
        raise HTTPException(402, "The customer's payment could not be completed, so the order was cancelled. Nothing was charged.")
    await offer_next_driver(order_id)       # only now does a driver get sent
    asyncio.create_task(notify_customer(order_id, "Order accepted", "The restaurant is preparing your order."))
    return {"status": "dispatching"}


# ═════════════════════ DISPATCH (closest-first, 120s each) ═════════════════════
async def offer_next_driver(order_id: int):
    offered_phone = offered_driver = None
    async with pool.acquire() as c, c.transaction():
        order = await c.fetchrow(
            "SELECT * FROM orders WHERE id=$1 AND status='dispatching' FOR UPDATE", order_id)
        if not order:
            return
        # free drivers whose offers lapsed
        await c.execute("""
            WITH x AS (UPDATE dispatch_offers SET status='expired'
                       WHERE status='pending' AND expires_at < now() RETURNING driver_id)
            UPDATE drivers SET status='available'
            WHERE id IN (SELECT driver_id FROM x) AND status='offered'""")
        if await c.fetchval(
                "SELECT 1 FROM dispatch_offers WHERE order_id=$1 AND status='pending'", order_id):
            return                              # an offer is still live
        # nearest available driver not yet asked; SKIP LOCKED prevents double-offering
        d = await c.fetchrow("""
            SELECT d.id, d.phone, ST_Distance(d.location, m.location) AS dist
            FROM drivers d, merchants m
            WHERE m.id=$1 AND d.status='available' AND d.location IS NOT NULL
              AND d.location_updated_at > now() - interval '2 minutes'
              AND NOT EXISTS (SELECT 1 FROM dispatch_offers o
                              WHERE o.order_id=$2 AND o.driver_id=d.id)
            ORDER BY d.location <-> m.location
            LIMIT 1 FOR UPDATE OF d SKIP LOCKED""", order["merchant_id"], order_id)
        if not d:
            return                              # nobody left; loop retries / ops alert
        await c.execute("UPDATE drivers SET status='offered' WHERE id=$1", d["id"])
        await c.execute("""
            INSERT INTO dispatch_offers (order_id, driver_id, pickup_distance_m,
              payout_base_cents, payout_tip_cents, expires_at)
            VALUES ($1,$2,$3,$4,$5, now() + make_interval(secs => $6))""",
            order_id, d["id"], round(d["dist"]),
            order["driver_base_pay_cents"], order["tip_cents"], OFFER_SECONDS)
        offered_phone, offered_driver = d["phone"], d["id"]
    if offered_driver:
        await send_push("driver", offered_driver, "New delivery offer", f"You have {OFFER_SECONDS // 60} minutes to accept.", "/index.html")
    if offered_phone:
        await twilio("Messages", {"To": offered_phone,
            "Body": f"DROP: new delivery offer. You have {OFFER_SECONDS // 60} minutes to accept. Open the DROP app."})

async def refund_payment(pi_id: str):
    """Release the card hold if it was not charged yet, otherwise refund the full amount."""
    pi = await sx(stripe.PaymentIntent.retrieve, pi_id)
    if pi.status == "succeeded":
        await sx(stripe.Refund.create, payment_intent=pi_id)
    elif pi.status != "canceled":
        await sx(stripe.PaymentIntent.cancel, pi_id)

async def release_offers(order_id: int):
    await pool.execute("""UPDATE drivers SET status='available' WHERE status='offered' AND id IN
        (SELECT driver_id FROM dispatch_offers WHERE order_id=$1 AND status='pending')""", order_id)
    await pool.execute("UPDATE dispatch_offers SET status='expired' WHERE order_id=$1 AND status='pending'", order_id)

async def dispatch_loop():
    while True:
        try:
            stale = await pool.fetch("""UPDATE orders SET status='cancelled'
                WHERE status='dispatching' AND dispatching_at < now() - make_interval(mins => $1)
                RETURNING id, user_id, points_redeemed, stripe_payment_intent""", NO_DRIVER_CANCEL_MIN)
            for r in stale:                                   # nobody took it: refund everything
                await release_offers(r["id"])
                await refund_payment(r["stripe_payment_intent"])
                await refund_points(r)
                print(f"Order {r['id']} cancelled and refunded: no driver accepted within {NO_DRIVER_CANCEL_MIN} minutes")
            await pool.execute("""DELETE FROM dispatch_offers WHERE status IN ('declined','expired')
                AND offered_at < now() - make_interval(mins => $1)
                AND order_id IN (SELECT id FROM orders WHERE status='dispatching')""", REOFFER_AFTER_MIN)
            ids = await pool.fetch("SELECT id FROM orders WHERE status='dispatching'")
            for r in ids:
                await offer_next_driver(r["id"])
        except Exception as e:          # never let the worker die
            print("dispatch_loop error:", e)
        await asyncio.sleep(5)

@app.get("/drivers/{driver_id}/offer")
async def current_offer(driver_id: int, me=Depends(auth("driver"))):
    """Driver app polls (or use WebSocket/push). Shows exact payout upfront."""
    own(me, driver_id)
    r = await pool.fetchrow("""
        SELECT id AS offer_id, order_id, pickup_distance_m, payout_base_cents,
               payout_tip_cents, payout_base_cents + payout_tip_cents AS payout_total_cents,
               expires_at,
               (SELECT m.name FROM orders o JOIN merchants m ON m.id = o.merchant_id
                WHERE o.id = dispatch_offers.order_id) AS pickup_name
        FROM dispatch_offers WHERE driver_id=$1 AND status='pending' AND expires_at > now()""",
        driver_id)
    return dict(r) if r else None

@app.post("/offers/{offer_id}/accept")
async def accept_offer(offer_id: int, me=Depends(auth("driver"))):
    async with pool.acquire() as c, c.transaction():
        o = await c.fetchrow("""UPDATE dispatch_offers SET status='accepted'
            WHERE id=$1 AND driver_id=$2 AND status='pending' AND expires_at > now()
            RETURNING order_id, driver_id""", offer_id, me["ref"])
        if not o:
            raise HTTPException(409, "Offer expired or already handled")
        await c.execute("UPDATE orders SET status='assigned', driver_id=$2 WHERE id=$1",
                        o["order_id"], o["driver_id"])
        await c.execute("UPDATE drivers SET status='on_delivery' WHERE id=$1", o["driver_id"])
    return {"order_id": o["order_id"]}

@app.post("/offers/{offer_id}/decline")
async def decline_offer(offer_id: int, me=Depends(auth("driver"))):
    async with pool.acquire() as c, c.transaction():
        o = await c.fetchrow("""UPDATE dispatch_offers SET status='declined'
            WHERE id=$1 AND driver_id=$2 AND status='pending' RETURNING order_id, driver_id""", offer_id, me["ref"])
        if not o:
            raise HTTPException(409, "Nothing to decline")
        await c.execute("UPDATE drivers SET status='available' WHERE id=$1", o["driver_id"])
    await offer_next_driver(o["order_id"])      # pass to next closest immediately
    return {"ok": True}

class Loc(BaseModel):
    lat: float
    lng: float

@app.post("/drivers/{driver_id}/location")
async def driver_location(driver_id: int, p: Loc, me=Depends(auth("driver"))):
    own(me, driver_id)
    await pool.execute("""UPDATE drivers SET
        location=ST_SetSRID(ST_MakePoint($2,$3),4326)::geography, location_updated_at=now()
        WHERE id=$1""", driver_id, p.lng, p.lat)
    return {"ok": True}


# ═════════════════════ LOYALTY: Selkirk Bizz Bucks ═════════════════════
@app.get("/loyalty/me")
async def loyalty(me=Depends(auth("customer"))):
    user_id = me["ref"]
    bal = await pool.fetchval("SELECT balance FROM loyalty_accounts WHERE user_id=$1", user_id)
    hist = await pool.fetch("""SELECT delta, balance_after, reason, order_id, created_at
        FROM loyalty_ledger WHERE user_id=$1 ORDER BY id DESC LIMIT 50""", user_id)
    return {"balance": bal or 0, "history": [dict(h) for h in hist]}


# ═════════════════════ DELIVERY COMPLETION ═════════════════════
@app.post("/orders/{order_id}/picked-up")
async def picked_up(order_id: int, me=Depends(auth("driver"))):
    r = await pool.execute("UPDATE orders SET status='picked_up' WHERE id=$1 AND driver_id=$2 AND status='assigned'", order_id, me["ref"])
    if r.endswith("0"):
        raise HTTPException(409, "Order not in assigned state")
    asyncio.create_task(notify_customer(order_id, "Your order is on the way", "Your driver has picked up your food."))
    return {"status": "picked_up"}

@app.post("/orders/{order_id}/delivered")
async def delivered(order_id: int, me=Depends(auth("driver"))):
    """One transaction: mark delivered, record payout (base + 100% tip), award Bizz Bucks."""
    async with pool.acquire() as c, c.transaction():
        o = await c.fetchrow("""UPDATE orders SET status='delivered', delivered_at=now()
            WHERE id=$1 AND driver_id=$2 AND status='picked_up'
            RETURNING user_id, driver_id, subtotal_cents, tip_cents, driver_base_pay_cents""", order_id, me["ref"])
        if not o:
            raise HTTPException(409, "Order not in picked_up state")
        await c.execute("""INSERT INTO driver_payouts (order_id, driver_id, base_cents, tip_cents)
            VALUES ($1,$2,$3,$4)""", order_id, o["driver_id"], o["driver_base_pay_cents"], o["tip_cents"])
        await c.execute("UPDATE drivers SET status='available' WHERE id=$1", o["driver_id"])
        points = o["subtotal_cents"] // 100            # 1 Bizz Buck per $1 of food
        if points > 0:
            await c.fetchval("SELECT loyalty_apply($1,$2,'earn_order',$3,$4)",
                             o["user_id"], points, order_id, f"earn-order-{order_id}")
    asyncio.create_task(send_receipt(order_id))
    asyncio.create_task(notify_customer(order_id, "Delivered", "Enjoy your order! Tap to rate it."))
    return {"status": "delivered", "points_awarded": points}

@app.get("/drivers/{driver_id}/earnings")
async def earnings(driver_id: int, me=Depends(auth("driver"))):
    own(me, driver_id)
    rows = await pool.fetch("""SELECT order_id, base_cents, tip_cents, total_cents, created_at, paid_at
        FROM driver_payouts WHERE driver_id=$1 ORDER BY id DESC LIMIT 100""", driver_id)
    freq = await pool.fetchval("SELECT payout_frequency FROM drivers WHERE id=$1", driver_id)
    rating = await pool.fetchrow("""SELECT round(avg(driver_stars)::numeric, 2)::float AS avg, count(driver_stars)::int AS n
        FROM ratings WHERE driver_id=$1 AND driver_stars IS NOT NULL""", driver_id)
    return {"total_cents": sum(r["total_cents"] for r in rows),
            "unpaid_cents": sum(r["total_cents"] for r in rows if r["paid_at"] is None),
            "rating_avg": rating["avg"], "rating_count": rating["n"],
            "frequency": freq, "payouts": [dict(r) for r in rows]}


# ═════════════════════ MERCHANT ACKNOWLEDGEMENT ═════════════════════
MERCHANT_TIMEOUT_MIN = 4      # no response -> auto-cancel + release the card hold

@app.get("/merchants/{merchant_id}/orders")
async def merchant_orders(merchant_id: int, me=Depends(auth("merchant"))):
    """Dashboard polls this. Pending first, then orders in progress."""
    own(me, merchant_id)
    rows = await pool.fetch("""SELECT id, status, subtotal_cents, created_at, kitchen_notes,
        (SELECT json_agg(json_build_object('name', name, 'qty', qty, 'options', options)) FROM order_items oi WHERE oi.order_id = orders.id)::text AS items,
        (ready_at IS NOT NULL) AS ready,
        EXTRACT(EPOCH FROM (paid_at + make_interval(mins => $2) - now()))::int AS seconds_left
        FROM orders WHERE merchant_id=$1
          AND status IN ('pending_merchant','dispatching','assigned','picked_up')
        ORDER BY (status='pending_merchant') DESC, id DESC LIMIT 50""",
        merchant_id, MERCHANT_TIMEOUT_MIN)
    return [{**dict(r), "items": json.loads(r["items"]) if r["items"] else []} for r in rows]

@app.post("/merchants/orders/{order_id}/reject")
async def merchant_reject(order_id: int, me=Depends(auth("merchant"))):
    row = await pool.fetchrow("""UPDATE orders SET status='cancelled'
        WHERE id=$1 AND merchant_id=$2 AND status='pending_merchant'
        RETURNING id, user_id, points_redeemed, stripe_payment_intent""", order_id, me["ref"])
    if not row:
        raise HTTPException(409, "Order not awaiting merchant")
    await sx(stripe.PaymentIntent.cancel, row["stripe_payment_intent"])   # customer is never charged
    await refund_points(row)
    return {"status": "cancelled"}

async def merchant_timeout_loop():
    while True:
        try:
            rows = await pool.fetch("""UPDATE orders SET status='cancelled'
                WHERE status='pending_merchant'
                  AND paid_at < now() - make_interval(mins => $1)
                RETURNING id, user_id, points_redeemed, stripe_payment_intent""", MERCHANT_TIMEOUT_MIN)
            for r in rows:
                await sx(stripe.PaymentIntent.cancel, r["stripe_payment_intent"])
                await refund_points(r)
            gone = await pool.fetch("""UPDATE orders SET status='cancelled'
                WHERE status='awaiting_payment' AND created_at < now() - interval '30 minutes'
                RETURNING id, user_id, points_redeemed, stripe_payment_intent""")   # abandoned checkout
            for r in gone:
                await sx(stripe.PaymentIntent.cancel, r["stripe_payment_intent"])
                await refund_points(r)
        except Exception as e:
            print("merchant_timeout_loop error:", e)
        await asyncio.sleep(15)


# ═════════════════════ PAYMENTS: config + webhook ═════════════════════
@app.get("/config")
async def public_config():
    return {"stripe_pk": os.getenv("STRIPE_PUBLISHABLE_KEY", ""), "vapid_public": VAPID_PUBLIC}

@app.post("/webhooks/stripe")
async def stripe_webhook(request: Request, stripe_signature: str = Header(None)):
    """Card hold succeeded -> only now does the order reach the restaurant."""
    try:
        ev = stripe.Webhook.construct_event(await request.body(), stripe_signature,
                                            os.environ["STRIPE_WEBHOOK_SECRET"])
    except Exception:
        raise HTTPException(400, "Bad signature")
    if ev["type"] == "payment_intent.amount_capturable_updated":
        r = await pool.fetchrow("""UPDATE orders SET status='pending_merchant', paid_at=now()
            WHERE stripe_payment_intent=$1 AND status='awaiting_payment' RETURNING id, merchant_id""", ev["data"]["object"]["id"])
        if r:
            await send_push("merchant", r["merchant_id"], "New order", f"Order #{r['id']} is waiting. Open DROP to accept it.", "/merchant.html")
    elif ev["type"] == "payment_intent.canceled":      # hold expired or was voided by the bank
        r = await pool.fetchrow("""UPDATE orders SET status='cancelled' WHERE stripe_payment_intent=$1
            AND status IN ('awaiting_payment','pending_merchant') RETURNING id, user_id, points_redeemed""",
            ev["data"]["object"]["id"])
        if r:
            await refund_points(r)
    return {"ok": True}


# ═════════════════════ MENUS ═════════════════════
class MenuItemIn(BaseModel):
    name: str
    description: str = ""
    price_cents: int
    category: str = "Menu"

class OpenIn(BaseModel):
    is_open: bool

@app.get("/merchants")
async def list_merchants():
    rows = await pool.fetch(f"""SELECT m.id, m.name, {open_now("m.id")} AS open_now,
        NOT ((m.paused_until IS NOT NULL AND m.paused_until > now()) OR (m.max_active_orders IS NOT NULL AND
          (SELECT count(*) FROM orders k WHERE k.merchant_id = m.id
             AND k.status IN ('pending_merchant','dispatching','assigned')) >= m.max_active_orders)) AS not_busy
        FROM merchants m WHERE m.is_open ORDER BY m.name""")
    return [{"id": r["id"], "name": r["name"], "accepting": r["open_now"] and r["not_busy"],
             "reason": None if r["open_now"] and r["not_busy"] else ("closed" if not r["open_now"] else "busy")} for r in rows]

@app.get("/merchants/{merchant_id}/menu")
async def public_menu(merchant_id: int):
    rows = await pool.fetch(f"""SELECT mi.id, mi.name, mi.description, mi.price_cents, mi.category, mi.photo IS NOT NULL AS has_photo
        FROM menu_items mi JOIN merchants m ON m.id = mi.merchant_id
        WHERE mi.merchant_id=$1 AND m.is_open AND mi.is_available AND mi.price_confirmed AND {in_window("mi.")} ORDER BY mi.category, mi.id""", merchant_id)
    links = await pool.fetch("""SELECT l.item_id, g.id AS gid, g.name AS gname, g.min_select, g.max_select,
          o.id AS oid, o.name AS oname, o.price_delta_cents
        FROM menu_item_groups l JOIN option_groups g ON g.id = l.group_id
        LEFT JOIN options o ON o.group_id = g.id AND o.is_available
        WHERE g.merchant_id=$1 ORDER BY l.item_id, g.id, o.sort, o.id""", merchant_id)
    by_item = {}
    for l in links:
        g = by_item.setdefault(l["item_id"], {}).setdefault(l["gid"], {"id": l["gid"], "name": l["gname"],
            "min": l["min_select"], "max": l["max_select"], "options": []})
        if l["oid"] is not None:
            g["options"].append({"id": l["oid"], "name": l["oname"], "price_cents": l["price_delta_cents"]})
    out = []
    for r in rows:
        groups = list(by_item.get(r["id"], {}).values())
        if any(g["min"] > len(g["options"]) for g in groups):
            continue          # a required choice has nothing left to pick, so this item cannot be ordered right now
        out.append({**dict(r), "groups": groups})
    return out

@app.get("/merchant/menu")
async def my_menu(me=Depends(auth("merchant"))):
    items = await pool.fetch("""SELECT id, name, description, price_cents, is_available, category, price_confirmed, photo IS NOT NULL AS has_photo,
        to_char(available_from, 'HH24:MI') AS available_from, to_char(available_until, 'HH24:MI') AS available_until
        FROM menu_items WHERE merchant_id=$1 ORDER BY id""", me["ref"])
    m = await pool.fetchrow("""SELECT is_open, CASE WHEN paused_until > now() THEN paused_until END AS paused_until
        FROM merchants WHERE id=$1""", me["ref"])
    return {"is_open": m["is_open"], "paused_until": m["paused_until"], "items": [dict(i) for i in items]}

@app.post("/merchant/menu")
async def add_item(i: MenuItemIn, me=Depends(auth("merchant"))):
    if not i.name.strip() or not 0 <= i.price_cents <= 100000:
        raise HTTPException(422, "Invalid item")
    new_id = await pool.fetchval("""INSERT INTO menu_items (merchant_id, name, description, price_cents, category)
        VALUES ($1,$2,$3,$4,$5) RETURNING id""", me["ref"], i.name.strip(), i.description.strip(), i.price_cents, i.category.strip() or "Menu")
    return {"id": new_id}

@app.post("/merchant/menu/{item_id}/toggle")
async def toggle_item(item_id: int, me=Depends(auth("merchant"))):
    if await pool.fetchval("SELECT NOT price_confirmed FROM menu_items WHERE id=$1 AND merchant_id=$2", item_id, me["ref"]):
        raise HTTPException(409, "Confirm this item's price first")
    avail = await pool.fetchval("""UPDATE menu_items SET is_available = NOT is_available
        WHERE id=$1 AND merchant_id=$2 RETURNING is_available""", item_id, me["ref"])
    if avail is None:
        raise HTTPException(404, "No such item")
    return {"is_available": avail}

@app.post("/merchant/open")
async def set_open(b: OpenIn, me=Depends(auth("merchant"))):
    await pool.execute("UPDATE merchants SET is_open=$2 WHERE id=$1", me["ref"], b.is_open)
    return {"is_open": b.is_open}


# ═════════════════════ READY FOR PICKUP + DRIVER NAVIGATION ═════════════════════
@app.post("/merchants/orders/{order_id}/ready")
async def merchant_ready(order_id: int, me=Depends(auth("merchant"))):
    r = await pool.execute("""UPDATE orders SET ready_at=now()
        WHERE id=$1 AND merchant_id=$2 AND ready_at IS NULL
          AND status IN ('dispatching','assigned')""", order_id, me["ref"])
    if r.endswith("0"):
        raise HTTPException(409, "Order not found or already marked ready")
    return {"ready": True}

@app.get("/drivers/{driver_id}/active")
async def active_order(driver_id: int, me=Depends(auth("driver"))):
    """The driver's current job. Customer address is only revealed after they accept."""
    own(me, driver_id)
    r = await pool.fetchrow("""SELECT o.id AS order_id, o.status, o.dropoff_address, o.customer_phone, o.delivery_instructions,
        ST_Y(o.dropoff::geometry) AS dropoff_lat, ST_X(o.dropoff::geometry) AS dropoff_lng,
        m.name AS pickup_name, ST_Y(m.location::geometry) AS pickup_lat,
        ST_X(m.location::geometry) AS pickup_lng, (o.ready_at IS NOT NULL) AS ready,
        (o.arrived_at IS NOT NULL) AS arrived, (o.delivery_photo IS NOT NULL) AS has_photo
        FROM orders o JOIN merchants m ON m.id = o.merchant_id
        WHERE o.driver_id=$1 AND o.status IN ('assigned','picked_up')
        ORDER BY o.id DESC LIMIT 1""", driver_id)
    return dict(r) if r else None


async def refund_points(r):
    """Give Bizz Bucks back when an order is cancelled. Idempotent via the ledger key."""
    if r["points_redeemed"]:
        await pool.fetchval("SELECT loyalty_apply($1,$2,'refund_order',$3,$4)",
                            r["user_id"], r["points_redeemed"], r["id"], f"refund-order-{r['id']}")


# ═════════════════════ CUSTOMER ORDER TRACKING ═════════════════════
@app.get("/orders/mine")
async def my_orders(limit: int = 10, me=Depends(auth("customer"))):
    """Recent orders with live status. Driver distance only while out for delivery; no raw coordinates."""
    rows = await pool.fetch("""
        SELECT o.id, o.status, o.created_at, (o.ready_at IS NOT NULL) AS ready, (o.arrived_at IS NOT NULL) AS arrived,
          (o.delivery_photo IS NOT NULL) AS has_delivery_photo, EXISTS (SELECT 1 FROM ratings rt WHERE rt.order_id = o.id) AS rated,
          m.name AS merchant_name, split_part(d.name, ' ', 1) AS driver_name,
          CASE WHEN o.status='picked_up' AND d.location IS NOT NULL
               THEN round(ST_Distance(d.location, o.dropoff))::int END AS driver_distance_m,
          CASE WHEN o.status IN ('assigned','picked_up') AND d.location IS NOT NULL
               THEN ST_Y(d.location::geometry) END AS driver_lat,
          CASE WHEN o.status IN ('assigned','picked_up') AND d.location IS NOT NULL
               THEN ST_X(d.location::geometry) END AS driver_lng,
          ST_Y(o.dropoff::geometry) AS dropoff_lat, ST_X(o.dropoff::geometry) AS dropoff_lng,
          ST_Y(m.location::geometry) AS pickup_lat, ST_X(m.location::geometry) AS pickup_lng,
          o.subtotal_cents - o.discount_cents + o.delivery_fee_cents + o.service_fee_cents + o.small_order_fee_cents + o.tip_cents AS total_cents,
          (SELECT json_agg(json_build_object('name', name, 'qty', qty, 'options', options))
             FROM order_items oi WHERE oi.order_id = o.id)::text AS items
        FROM orders o JOIN merchants m ON m.id = o.merchant_id
        LEFT JOIN drivers d ON d.id = o.driver_id
        WHERE o.user_id=$1 AND o.status <> 'awaiting_payment'
        ORDER BY o.id DESC LIMIT $2""", me["ref"], min(max(limit, 1), 50))
    return [{**dict(r), "items": json.loads(r["items"]) if r["items"] else []} for r in rows]


# ═════════════════════ RESTAURANT ESCALATION (SMS at 60s, phone call at 120s) ═════════════════════
TWILIO_SID = os.getenv("TWILIO_SID", "")
TWILIO_TOKEN = os.getenv("TWILIO_TOKEN", "")
TWILIO_FROM = os.getenv("TWILIO_FROM", "")

async def twilio(endpoint: str, data: dict):
    if not (TWILIO_SID and TWILIO_TOKEN and TWILIO_FROM):
        print("Twilio not configured; would contact", data.get("To"), "via", endpoint)
        return
    async with httpx.AsyncClient(timeout=10) as c:
        r = await c.post(f"https://api.twilio.com/2010-04-01/Accounts/{TWILIO_SID}/{endpoint}.json",
                         data={**data, "From": TWILIO_FROM}, auth=(TWILIO_SID, TWILIO_TOKEN))
        if r.status_code >= 300:
            print("Twilio error", r.status_code, r.text[:200])

async def escalation_loop():
    while True:
        try:
            for r in await pool.fetch("""UPDATE orders o SET alert_sms_at = now() FROM merchants m
                WHERE m.id = o.merchant_id AND o.status='pending_merchant' AND o.alert_sms_at IS NULL
                  AND o.paid_at < now() - interval '60 seconds' AND m.phone IS NOT NULL
                RETURNING o.id, m.phone"""):
                await twilio("Messages", {"To": r["phone"],
                    "Body": f"DROP: order #{r['id']} is waiting. Open your DROP tablet to accept or reject it."})
            for r in await pool.fetch("""UPDATE orders o SET alert_call_at = now() FROM merchants m
                WHERE m.id = o.merchant_id AND o.status='pending_merchant' AND o.alert_call_at IS NULL
                  AND o.paid_at < now() - interval '120 seconds' AND m.phone IS NOT NULL
                RETURNING o.id, m.phone"""):
                await twilio("Calls", {"To": r["phone"], "Twiml":
                    '<Response><Say voice="alice">You have a DROP order waiting. Please check your tablet and accept or reject it.</Say></Response>'})
        except Exception as e:
            print("escalation_loop error:", e)
        await asyncio.sleep(10)


# ═════════════════════ PASSWORD RESET (email) ═════════════════════
APP_URL = os.getenv("APP_URL", "http://localhost:8080")
SMTP_HOST, SMTP_PORT = os.getenv("SMTP_HOST", ""), int(os.getenv("SMTP_PORT", "587"))
SMTP_USER, SMTP_PASS, MAIL_FROM = os.getenv("SMTP_USER", ""), os.getenv("SMTP_PASS", ""), os.getenv("MAIL_FROM", "")

def _send_mail(to: str, subject: str, body: str):
    if not SMTP_HOST:
        print(f"[mail not configured] To: {to}\n{subject}\n{body}")      # dev fallback: link prints in the server log
        return
    import smtplib
    from email.message import EmailMessage
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = MAIL_FROM or SMTP_USER, to, subject
    msg.set_content(body)
    with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=15) as srv:
        srv.starttls()
        if SMTP_USER:
            srv.login(SMTP_USER, SMTP_PASS)
        srv.send_message(msg)

class ForgotIn(BaseModel):
    email: str

class ResetIn(BaseModel):
    token: str
    password: str

@app.post("/auth/forgot")
async def forgot(b: ForgotIn):
    email = b.email.strip().lower()
    throttle("forgot:" + email)
    FAILS.setdefault("forgot:" + email, []).append(time.time())
    acct = await pool.fetchrow("SELECT id FROM accounts WHERE email=$1", email)
    if acct:
        try:
            token = secrets.token_urlsafe(32)
            await pool.execute("""INSERT INTO password_resets (token_hash, account_id, expires_at)
                VALUES ($1,$2, now() + interval '1 hour')""", hashlib.sha256(token.encode()).hexdigest(), acct["id"])
            await asyncio.to_thread(_send_mail, email, "Reset your DROP password",
                f"Tap to choose a new password (valid for 1 hour):\n{APP_URL}/index.html#reset={token}\n\n"
                "If you didn't ask for this, ignore this email.")
        except Exception as e:
            print("forgot error:", e)
    return {"ok": True}          # identical answer whether or not the email exists

@app.post("/auth/reset")
async def reset_password(b: ResetIn):
    if len(b.password) < 8:
        raise HTTPException(422, "Password must be at least 8 characters")
    async with pool.acquire() as c, c.transaction():
        row = await c.fetchrow("""UPDATE password_resets SET used_at=now()
            WHERE token_hash=$1 AND used_at IS NULL AND expires_at > now() RETURNING account_id""",
            hashlib.sha256(b.token.encode()).hexdigest())
        if not row:
            raise HTTPException(400, "This reset link is invalid or has expired")
        await c.execute("UPDATE accounts SET password_hash=$2 WHERE id=$1", row["account_id"], hash_pw(b.password))
    return {"ok": True}


# ═════════════════════ CUSTOMER CANCELLATION (until the restaurant accepts) ═════════════════════
@app.post("/orders/{order_id}/cancel")
async def customer_cancel(order_id: int, me=Depends(auth("customer"))):
    row = await pool.fetchrow("""UPDATE orders SET status='cancelled'
        WHERE id=$1 AND user_id=$2 AND status IN ('awaiting_payment','pending_merchant')
        RETURNING id, user_id, points_redeemed, stripe_payment_intent""", order_id, me["ref"])
    if not row:
        raise HTTPException(409, "This order can no longer be cancelled; the restaurant has already started it")
    await sx(stripe.PaymentIntent.cancel, row["stripe_payment_intent"])
    await refund_points(row)
    return {"status": "cancelled"}


# ═════════════════════ ADMIN (X-Admin-Key) ═════════════════════

@app.get("/admin/overview", dependencies=[Depends(admin_only)])
async def admin_overview():
    by_status = await pool.fetch("""SELECT status, count(*) AS n FROM orders
        WHERE created_at > now() - interval '24 hours' GROUP BY status""")
    done = await pool.fetchrow("""SELECT count(*) AS n, coalesce(sum(subtotal_cents - discount_cents
        + delivery_fee_cents + service_fee_cents + small_order_fee_cents + tip_cents),0) AS gross_cents FROM orders
        WHERE status='delivered' AND created_at > now() - interval '24 hours'""")
    drivers = await pool.fetch("SELECT status, count(*) AS n FROM drivers GROUP BY status")
    attention = await pool.fetch("""SELECT id, status, issue, EXTRACT(EPOCH FROM now() - paid_at)::int AS waiting_s
        FROM orders WHERE (status='pending_merchant' AND paid_at < now() - interval '3 minutes')
           OR (status='dispatching' AND paid_at < now() - interval '8 minutes')
           OR (status='assigned' AND ready_at < now() - interval '15 minutes')
           OR (issue IS NOT NULL AND status IN ('assigned','picked_up')) ORDER BY id""")
    return {"orders_24h": {r["status"]: r["n"] for r in by_status}, "delivered_24h": dict(done),
            "drivers": {r["status"]: r["n"] for r in drivers}, "needs_attention": [dict(r) for r in attention],
            "busy": await busy_snapshot()}

@app.get("/admin/orders", dependencies=[Depends(admin_only)])
async def admin_orders():
    rows = await pool.fetch("""SELECT o.id, o.status, o.created_at, o.zone, m.name AS merchant, d.name AS driver,
        o.subtotal_cents - o.discount_cents + o.delivery_fee_cents + o.service_fee_cents + o.small_order_fee_cents + o.tip_cents AS total_cents
        FROM orders o JOIN merchants m ON m.id = o.merchant_id LEFT JOIN drivers d ON d.id = o.driver_id
        ORDER BY o.id DESC LIMIT 50""")
    return [dict(r) for r in rows]

class MerchantIn(BaseModel):
    name: str
    lat: float
    lng: float
    phone: str | None = None
    commission_pct: float = 16
    free_months: int = 0
    owner_id: int | None = None
    max_active_orders: int | None = None

class DriverIn(BaseModel):
    name: str
    phone: str | None = None

@app.post("/admin/merchants", dependencies=[Depends(admin_only)])
async def admin_add_merchant(b: MerchantIn):
    if not 0 <= b.commission_pct <= 50 or not 0 <= b.free_months <= 24:
        raise HTTPException(422, "Commission must be 0 to 50% and free months 0 to 24")
    free_until = date.today() + timedelta(days=30 * b.free_months) if b.free_months else None
    mid = await pool.fetchval("""INSERT INTO merchants (name, location, phone, commission_pct, commission_free_until, owner_id, max_active_orders)
        VALUES ($1, ST_SetSRID(ST_MakePoint($3,$2),4326)::geography, $4, $5, $6, $7, $8) RETURNING id""",
        b.name.strip(), b.lat, b.lng, b.phone, b.commission_pct, free_until, b.owner_id, b.max_active_orders)
    return {"merchant_id": mid}

@app.post("/admin/drivers", dependencies=[Depends(admin_only)])
async def admin_add_driver(b: DriverIn):
    return {"driver_id": await pool.fetchval("INSERT INTO drivers (name, phone) VALUES ($1,$2) RETURNING id", b.name.strip(), b.phone)}

@app.post("/admin/orders/{order_id}/cancel", dependencies=[Depends(admin_only)])
async def admin_cancel(order_id: int):
    """Cancel at any stage before delivery. Releases the card hold, or refunds if already captured."""
    async with pool.acquire() as c, c.transaction():
        o = await c.fetchrow("""SELECT id, user_id, driver_id, status, points_redeemed, stripe_payment_intent
            FROM orders WHERE id=$1 FOR UPDATE""", order_id)
        if not o:
            raise HTTPException(404, "No such order")
        if o["status"] in ("delivered", "cancelled"):
            raise HTTPException(409, "Order already " + o["status"])
        await c.execute("""UPDATE drivers SET status='available' WHERE status='offered' AND id IN
            (SELECT driver_id FROM dispatch_offers WHERE order_id=$1 AND status='pending')""", order_id)
        await c.execute("UPDATE dispatch_offers SET status='expired' WHERE order_id=$1 AND status='pending'", order_id)
        if o["driver_id"]:
            await c.execute("UPDATE drivers SET status='available' WHERE id=$1 AND status='on_delivery'", o["driver_id"])
        await c.execute("UPDATE orders SET status='cancelled' WHERE id=$1", order_id)
    pi = await sx(stripe.PaymentIntent.retrieve, o["stripe_payment_intent"])
    if pi.status == "succeeded":
        await sx(stripe.Refund.create, payment_intent=pi.id)
    elif pi.status != "canceled":
        await sx(stripe.PaymentIntent.cancel, pi.id)
    await refund_points(o)
    return {"status": "cancelled"}


# ═════════════════════ OPERATOR ALERTS (stuck orders, e.g. no driver) ═════════════════════
ADMIN_PHONE = os.getenv("ADMIN_PHONE", "")
ADMIN_EMAIL = os.getenv("ADMIN_EMAIL", "")

async def admin_alert_loop():
    """Tell the operator once per order when it gets stuck. Same thresholds as the admin page."""
    while True:
        try:
            rows = await pool.fetch("""UPDATE orders SET admin_alert_at = now()
                WHERE admin_alert_at IS NULL AND (
                     (status='pending_merchant' AND paid_at < now() - interval '3 minutes')
                  OR (status='dispatching' AND paid_at < now() - interval '8 minutes')
                  OR (status='assigned' AND ready_at < now() - interval '15 minutes'))
                RETURNING id, status""")
            for r in rows:
                why = {"pending_merchant": "the restaurant has not responded",
                       "dispatching": "no driver has accepted it",
                       "assigned": "the food is ready but not picked up"}[r["status"]]
                text = f"DROP alert: order #{r['id']} is stuck, {why}. Open the admin page."
                if ADMIN_PHONE:
                    await twilio("Messages", {"To": ADMIN_PHONE, "Body": text})
                if ADMIN_EMAIL:
                    await asyncio.to_thread(_send_mail, ADMIN_EMAIL, "DROP order needs attention", text)
                if not (ADMIN_PHONE or ADMIN_EMAIL):
                    print(text)
        except Exception as e:
            print("admin_alert_loop error:", e)
        await asyncio.sleep(20)


# ═════════════════════ COMMISSION + PAYOUT REPORT (admin) ═════════════════════
class CommissionIn(BaseModel):
    commission_pct: float
    free_months: int = 0

class PaidIn(BaseModel):
    kind: str                 # 'merchant' or 'driver'
    id: int
    cutoff: datetime          # the cutoff shown in the report you paid from

@app.post("/admin/merchants/{merchant_id}/commission", dependencies=[Depends(admin_only)])
async def admin_set_commission(merchant_id: int, b: CommissionIn):
    """Applies to NEW orders only; existing orders keep the commission they were placed with."""
    if not 0 <= b.commission_pct <= 50 or not 0 <= b.free_months <= 24:
        raise HTTPException(422, "Commission must be 0 to 50% and free months 0 to 24")
    free_until = date.today() + timedelta(days=30 * b.free_months) if b.free_months else None
    r = await pool.execute("""UPDATE merchants SET commission_pct=$2, commission_free_until=$3
        WHERE id=$1""", merchant_id, b.commission_pct, free_until)
    if r.endswith("0"):
        raise HTTPException(404, "No such restaurant")
    return {"commission_pct": b.commission_pct, "free_until": str(free_until) if free_until else None}

TZ = "America/Winnipeg"
WEEK_START = f"(date_trunc('week', now() AT TIME ZONE '{TZ}') AT TIME ZONE '{TZ}')"   # this Monday 00:00, Winnipeg time
DAY_START = f"(date_trunc('day', now() AT TIME ZONE '{TZ}') AT TIME ZONE '{TZ}')"     # today 00:00, Winnipeg time

class FreqIn(BaseModel):
    frequency: str

@app.post("/drivers/{driver_id}/payout-frequency")
async def set_payout_frequency(driver_id: int, b: FreqIn, me=Depends(auth("driver"))):
    own(me, driver_id)
    if b.frequency not in ("daily", "weekly"):
        raise HTTPException(422, "frequency must be daily or weekly")
    await pool.execute("UPDATE drivers SET payout_frequency=$2 WHERE id=$1", driver_id, b.frequency)
    return {"frequency": b.frequency}

@app.get("/admin/payouts", dependencies=[Depends(admin_only)])
async def admin_payouts():
    """Restaurants are paid weekly (everything delivered before this Monday). Drivers choose: daily
    (everything before today) or weekly. 'owed' is due now; 'accruing' is not due yet."""
    merchants = await pool.fetch(f"""SELECT m.id, m.name, m.phone, a.email, m.owner_id, ow.name AS owner_name, oa.email AS owner_email, {WEEK_START} AS cutoff,
        count(*) FILTER (WHERE o.delivered_at < {WEEK_START}) AS orders,
        coalesce(sum(o.subtotal_cents) FILTER (WHERE o.delivered_at < {WEEK_START}),0)::int AS food_cents,
        coalesce(sum(o.commission_cents) FILTER (WHERE o.delivered_at < {WEEK_START}),0)::int AS commission_cents,
        coalesce(sum(o.subtotal_cents - o.commission_cents) FILTER (WHERE o.delivered_at < {WEEK_START}),0)::int AS owed_cents,
        coalesce(sum(o.subtotal_cents - o.commission_cents) FILTER (WHERE o.delivered_at >= {WEEK_START}),0)::int AS accruing_cents
        FROM orders o JOIN merchants m ON m.id = o.merchant_id
        LEFT JOIN accounts a ON a.role='merchant' AND a.ref_id = m.id
        LEFT JOIN owners ow ON ow.id = m.owner_id
        LEFT JOIN accounts oa ON oa.role='owner' AND oa.ref_id = m.owner_id
        WHERE o.status='delivered' AND o.merchant_paid_at IS NULL
        GROUP BY m.id, a.email, ow.id, oa.email ORDER BY m.name""")
    drivers = await pool.fetch(f"""SELECT d.id, d.name, d.payout_frequency AS frequency, a.email, c.cut AS cutoff,
        count(*) FILTER (WHERE p.created_at < c.cut) AS orders,
        coalesce(sum(p.base_cents) FILTER (WHERE p.created_at < c.cut),0)::int AS base_cents,
        coalesce(sum(p.tip_cents) FILTER (WHERE p.created_at < c.cut),0)::int AS tip_cents,
        coalesce(sum(p.total_cents) FILTER (WHERE p.created_at < c.cut),0)::int AS owed_cents,
        coalesce(sum(p.total_cents) FILTER (WHERE p.created_at >= c.cut),0)::int AS accruing_cents
        FROM driver_payouts p JOIN drivers d ON d.id = p.driver_id
        CROSS JOIN LATERAL (SELECT CASE d.payout_frequency WHEN 'daily' THEN {DAY_START} ELSE {WEEK_START} END AS cut) c
        LEFT JOIN accounts a ON a.role='driver' AND a.ref_id = d.id
        WHERE p.paid_at IS NULL
        GROUP BY d.id, a.email, c.cut ORDER BY d.name""")
    s = await pool.fetchrow("""SELECT count(*) AS orders,
        coalesce(sum(delivery_fee_cents),0)::int AS delivery_fees_cents,
        coalesce(sum(service_fee_cents + small_order_fee_cents),0)::int AS service_fees_cents,
        coalesce(sum(commission_cents),0)::int AS commission_cents,
        coalesce(sum(discount_cents),0)::int AS discounts_cents,
        coalesce(sum(driver_base_pay_cents),0)::int AS driver_base_cents,
        (SELECT coalesce(sum(amount_cents),0) FROM order_refunds WHERE created_at > now() - interval '30 days')::int AS refunds_cents,
        coalesce(sum(round((subtotal_cents - discount_cents + delivery_fee_cents + service_fee_cents
          + small_order_fee_cents + tip_cents) * 0.029 + 30)),0)::int AS est_card_fees_cents
        FROM orders WHERE status='delivered' AND created_at > now() - interval '30 days'""")
    summary = dict(s)
    summary["net_cents"] = (summary["delivery_fees_cents"] + summary["service_fees_cents"] + summary["commission_cents"]
        - summary["driver_base_cents"] - summary["discounts_cents"] - summary["est_card_fees_cents"] - summary["refunds_cents"])
    return {"merchants": [dict(r) for r in merchants], "drivers": [dict(r) for r in drivers], "last_30_days": summary}

@app.post("/admin/payouts/mark-paid", dependencies=[Depends(admin_only)])
async def admin_mark_paid(b: PaidIn):
    """Call after you have sent the e-Transfer. Marks only rows delivered before the report's cutoff,
    and never past the current period boundary, so nothing unseen gets marked paid."""
    if b.kind == "merchant":
        r = await pool.execute(f"""UPDATE orders SET merchant_paid_at=now()
            WHERE merchant_id=$1 AND status='delivered' AND merchant_paid_at IS NULL
              AND delivered_at < LEAST($2::timestamptz, {WEEK_START})""", b.id, b.cutoff)
    elif b.kind == "driver":
        r = await pool.execute(f"""UPDATE driver_payouts p SET paid_at=now() FROM drivers d
            WHERE d.id = p.driver_id AND p.driver_id=$1 AND p.paid_at IS NULL
              AND p.created_at < LEAST($2::timestamptz,
                  CASE d.payout_frequency WHEN 'daily' THEN {DAY_START} ELSE {WEEK_START} END)""", b.id, b.cutoff)
    else:
        raise HTTPException(422, "kind must be merchant or driver")
    return {"marked": int(r.split()[-1])}


# ═════════ DRIVER ONLINE / OFFLINE (a driver only receives offers while 'available') ═════════
class OnlineIn(BaseModel):
    online: bool

@app.post("/drivers/{driver_id}/status")
async def driver_status(driver_id: int, b: OnlineIn, me=Depends(auth("driver"))):
    own(me, driver_id)
    if b.online:
        await pool.execute("UPDATE drivers SET status='available' WHERE id=$1 AND status='offline'", driver_id)
    else:
        r = await pool.execute("UPDATE drivers SET status='offline' WHERE id=$1 AND status='available'", driver_id)
        if r.endswith("0"):
            raise HTTPException(409, "Finish your current offer or delivery first")
    return {"online": b.online}


# ═════════ HEALTH CHECK + ACCOUNT DELETION ═════════
@app.get("/health")
async def health():
    """For hosting uptime checks."""
    await pool.fetchval("SELECT 1")
    return {"ok": True}

@app.delete("/auth/me")
async def delete_my_account(me=Depends(auth("customer"))):
    """Removes the login and scrubs personal details. Orders are kept (for your accounting) without name, phone or address."""
    if await pool.fetchval("""SELECT count(*) FROM orders WHERE user_id=$1
            AND status IN ('pending_merchant','dispatching','assigned','picked_up')""", me["ref"]):
        raise HTTPException(409, "Finish or cancel your active order before deleting your account")
    async with pool.acquire() as c, c.transaction():
        await c.execute("""DELETE FROM password_resets WHERE account_id IN
            (SELECT id FROM accounts WHERE role='customer' AND ref_id=$1)""", me["ref"])
        await c.execute("""DELETE FROM email_verifications WHERE account_id IN
            (SELECT id FROM accounts WHERE role='customer' AND ref_id=$1)""", me["ref"])
        await c.execute("DELETE FROM accounts WHERE role='customer' AND ref_id=$1", me["ref"])
        await c.execute("UPDATE users SET email='deleted-' || id || '@deleted.invalid', name='Deleted user' WHERE id=$1", me["ref"])
        await c.execute("""UPDATE orders SET customer_phone='', delivery_instructions='', kitchen_notes='', delivery_photo=NULL, delivery_photo_type=NULL,
            dropoff_address='[deleted]', dropoff=(SELECT center FROM service_area) WHERE user_id=$1""", me["ref"])
        await c.execute("DELETE FROM saved_addresses WHERE user_id=$1", me["ref"])
        await c.execute("DELETE FROM push_subscriptions WHERE role='customer' AND ref_id=$1", me["ref"])
    return {"deleted": True}


# ═════════════════════ OWNERS WITH SEVERAL LOCATIONS ═════════════════════
class OwnerIn(BaseModel):
    name: str

class CopyMenuIn(BaseModel):
    from_id: int
    to_id: int

@app.post("/admin/owners", dependencies=[Depends(admin_only)])
async def admin_add_owner(b: OwnerIn):
    return {"owner_id": await pool.fetchval("INSERT INTO owners (name) VALUES ($1) RETURNING id", b.name.strip())}

@app.get("/owner/locations")
async def owner_locations(me=Depends(auth("owner"))):
    rows = await pool.fetch("SELECT id, name, is_open FROM merchants WHERE owner_id=$1 ORDER BY name", me["ref"])
    return [dict(r) for r in rows]

@app.post("/owner/switch/{merchant_id}")
async def owner_switch(merchant_id: int, me=Depends(auth("owner"))):
    """Gives the owner a normal restaurant session for one of their own locations."""
    if not await pool.fetchval("SELECT 1 FROM merchants WHERE id=$1 AND owner_id=$2", merchant_id, me["ref"]):
        raise HTTPException(403, "That location is not yours")
    return {"token": make_token(int(me["sub"]), "merchant", merchant_id), "role": "merchant"}

@app.post("/owner/copy-menu")
async def owner_copy_menu(b: CopyMenuIn, me=Depends(auth("owner"))):
    """Copies menu items to another of your locations. Items that already exist there are left alone."""
    mine = await pool.fetchval("SELECT count(*) FROM merchants WHERE id = ANY($1::bigint[]) AND owner_id=$2", [b.from_id, b.to_id], me["ref"])
    if b.from_id == b.to_id or mine != 2:
        raise HTTPException(403, "Both locations must be yours")
    async with pool.acquire() as c, c.transaction():
        r = await c.execute("""INSERT INTO menu_items (merchant_id, name, description, price_cents, category, is_available,
              price_confirmed, available_from, available_until)
            SELECT $2, name, description, price_cents, category, is_available, price_confirmed, available_from, available_until FROM menu_items
            WHERE merchant_id=$1 AND NOT EXISTS
              (SELECT 1 FROM menu_items t WHERE t.merchant_id=$2 AND t.name = menu_items.name AND t.category = menu_items.category)""",
            b.from_id, b.to_id)
        await c.execute("""INSERT INTO option_groups (merchant_id, name, min_select, max_select)
            SELECT $2, name, min_select, max_select FROM option_groups WHERE merchant_id=$1 ON CONFLICT DO NOTHING""", b.from_id, b.to_id)
        await c.execute("""INSERT INTO options (group_id, name, price_delta_cents, is_available, sort)
            SELECT tg.id, o.name, o.price_delta_cents, o.is_available, o.sort FROM options o
            JOIN option_groups sg ON sg.id = o.group_id AND sg.merchant_id=$1
            JOIN option_groups tg ON tg.merchant_id=$2 AND tg.name = sg.name ON CONFLICT DO NOTHING""", b.from_id, b.to_id)
        await c.execute("""INSERT INTO menu_item_groups (item_id, group_id)
            SELECT ti.id, tg.id FROM menu_item_groups l
            JOIN menu_items si ON si.id = l.item_id AND si.merchant_id=$1
            JOIN option_groups sg ON sg.id = l.group_id
            JOIN menu_items ti ON ti.merchant_id=$2 AND ti.name = si.name AND ti.category = si.category
            JOIN option_groups tg ON tg.merchant_id=$2 AND tg.name = sg.name ON CONFLICT DO NOTHING""", b.from_id, b.to_id)
    return {"copied": int(r.split()[-1])}


# ═════════════════════ MENU IMPORT (for big menus) ═════════════════════
class ImportIn(BaseModel):
    text: str

@app.post("/merchant/menu/import")
async def import_menu(b: ImportIn, me=Depends(auth("merchant"))):
    """One item per line: category, name, price, description, status, hours.
    status 'draft' = hidden until the price is confirmed; blank or 'live' = shown now (needs a price above $0.00).
    hours like 06:00-10:30 limits when it can be ordered (Winnipeg time). Same category + name updates the item."""
    rows = list(csv.reader(io.StringIO(b.text.strip())))
    if rows and rows[0] and rows[0][0].strip().lower() in ("category", "name"):
        rows = rows[1:]
    if not rows or len(rows) > 500:
        raise HTTPException(422, "Paste 1 to 500 lines: category, name, price, description, status, hours")
    added = updated = 0
    errors = []
    async with pool.acquire() as c, c.transaction():
        for n, row in enumerate(rows, 1):
            try:
                cat, name, price = row[0].strip() or "Menu", row[1].strip(), row[2].replace("$", "").strip()
                cents, desc = round(float(price) * 100), (row[3].strip() if len(row) > 3 else "")
                draft = len(row) > 4 and row[4].strip().lower() == "draft"
                h_from, h_until = parse_hours(row[5]) if len(row) > 5 else (None, None)
                if not name or not 0 <= cents <= 100000 or (cents == 0 and not draft):
                    raise ValueError
            except Exception:
                errors.append(f"Line {n}: expected category, name, price (above 0 unless draft), description, status, hours")
                continue
            r = await c.execute("""UPDATE menu_items SET price_cents=$3, description=$4, price_confirmed=$6, is_available=$6,
                available_from=$7, available_until=$8 WHERE merchant_id=$1 AND category=$2 AND name=$5""",
                me["ref"], cat, cents, desc, name, not draft, h_from, h_until)
            if r.endswith("0"):
                await c.execute("""INSERT INTO menu_items (merchant_id, category, name, description, price_cents,
                    price_confirmed, is_available, available_from, available_until) VALUES ($1,$2,$5,$4,$3,$6,$6,$7,$8)""",
                    me["ref"], cat, cents, desc, name, not draft, h_from, h_until)
                added += 1
            else:
                updated += 1
    return {"added": added, "updated": updated, "errors": errors[:20]}

class ConfirmIn(BaseModel):
    price_cents: int

@app.post("/merchant/menu/{item_id}/confirm")
async def confirm_item(item_id: int, b: ConfirmIn, me=Depends(auth("merchant"))):
    """The restaurant checks the price against its in-store menu and publishes the item."""
    if not 1 <= b.price_cents <= 100000:
        raise HTTPException(422, "Enter the price from your in-store menu")
    r = await pool.execute("""UPDATE menu_items SET price_cents=$3, price_confirmed=true, is_available=true
        WHERE id=$1 AND merchant_id=$2""", item_id, me["ref"], b.price_cents)
    if r.endswith("0"):
        raise HTTPException(404, "No such item")
    return {"ok": True}

@app.post("/merchant/menu/confirm-all")
async def confirm_all(me=Depends(auth("merchant"))):
    """Only for when every listed price already matches the in-store menu. Items still at $0.00 stay hidden."""
    r = await pool.execute("""UPDATE menu_items SET price_confirmed=true, is_available=true
        WHERE merchant_id=$1 AND NOT price_confirmed AND price_cents > 0""", me["ref"])
    left = await pool.fetchval("SELECT count(*) FROM menu_items WHERE merchant_id=$1 AND NOT price_confirmed", me["ref"])
    return {"confirmed": int(r.split()[-1]), "still_need_a_price": left}


# ═════════════════════ SUPPORT TOOLS ═════════════════════
async def notify_admin(text: str):
    if ADMIN_PHONE:
        await twilio("Messages", {"To": ADMIN_PHONE, "Body": text})
    if ADMIN_EMAIL:
        await asyncio.to_thread(_send_mail, ADMIN_EMAIL, "DROP order needs attention", text)
    if not (ADMIN_PHONE or ADMIN_EMAIL):
        print(text)

def _money(c: int) -> str:
    return f"${c / 100:.2f}"

class RefundIn(BaseModel):
    amount_cents: int
    reason: str

class IssueIn(BaseModel):
    kind: str
    note: str = ""

@app.post("/admin/orders/{order_id}/refund", dependencies=[Depends(admin_only)])
async def admin_partial_refund(order_id: int, b: RefundIn):
    """Refund part of a charged order (missing item, cold food). DROP absorbs it; it is recorded with a reason."""
    o = await pool.fetchrow("""SELECT status, stripe_payment_intent,
        subtotal_cents - discount_cents + delivery_fee_cents + service_fee_cents + small_order_fee_cents + tip_cents AS total,
        coalesce((SELECT sum(amount_cents) FROM order_refunds r WHERE r.order_id = orders.id), 0)::int AS refunded
        FROM orders WHERE id=$1""", order_id)
    if not o:
        raise HTTPException(404, "No such order")
    if o["status"] not in ("dispatching", "assigned", "picked_up", "delivered"):
        raise HTTPException(409, "Only an order that was charged can be refunded")
    left = o["total"] - o["refunded"]
    if not b.reason.strip():
        raise HTTPException(422, "Give a reason")
    if not 1 <= b.amount_cents <= left:
        raise HTTPException(422, f"Refund must be between $0.01 and {_money(left)}")
    await sx(stripe.Refund.create, payment_intent=o["stripe_payment_intent"], amount=b.amount_cents)
    await pool.execute("INSERT INTO order_refunds (order_id, amount_cents, reason) VALUES ($1,$2,$3)",
                       order_id, b.amount_cents, b.reason.strip()[:300])
    return {"refunded_cents": b.amount_cents, "still_refundable_cents": left - b.amount_cents}

@app.post("/orders/{order_id}/issue")
async def driver_issue(order_id: int, b: IssueIn, me=Depends(auth("driver"))):
    """Driver reports a problem (cannot find the address, nobody answers). Flags it for you."""
    if b.kind not in ("cant_find", "no_show", "unsafe", "other"):
        raise HTTPException(422, "Unknown problem type")
    r = await pool.execute("""UPDATE orders SET issue=$3, issue_at=now()
        WHERE id=$1 AND driver_id=$2 AND status IN ('assigned','picked_up')""", order_id, me["ref"], f"{b.kind}: {b.note.strip()[:300]}")
    if r.endswith("0"):
        raise HTTPException(409, "Not your active order")
    await notify_admin(f"DROP: the driver reported a problem on order #{order_id} ({b.kind}). Open the admin page.")
    return {"ok": True}

@app.post("/admin/orders/{order_id}/reassign", dependencies=[Depends(admin_only)])
async def admin_reassign(order_id: int):
    """Take an assigned (not yet picked up) order from its driver and offer it to the next closest one."""
    async with pool.acquire() as c, c.transaction():
        o = await c.fetchrow("SELECT driver_id FROM orders WHERE id=$1 AND status='assigned' FOR UPDATE", order_id)
        if not o:
            raise HTTPException(409, "Only an assigned order that has not been picked up can be reassigned")
        await c.execute("UPDATE drivers SET status='available' WHERE id=$1 AND status='on_delivery'", o["driver_id"])
        await c.execute("""UPDATE orders SET status='dispatching', driver_id=NULL, issue=NULL, issue_at=NULL,
            dispatching_at=now() WHERE id=$1""", order_id)
    await offer_next_driver(order_id)         # the previous driver is never offered this order again
    return {"status": "dispatching"}

async def send_receipt(order_id: int):
    try:
        o = await pool.fetchrow("""SELECT o.subtotal_cents, o.discount_cents, o.delivery_fee_cents, o.service_fee_cents,
            o.small_order_fee_cents, o.tip_cents, m.name AS merchant, u.email,
            (SELECT json_agg(json_build_object('name', name, 'qty', qty, 'price', unit_price_cents, 'options', options))
               FROM order_items oi WHERE oi.order_id = o.id)::text AS items
            FROM orders o JOIN merchants m ON m.id = o.merchant_id JOIN users u ON u.id = o.user_id WHERE o.id=$1""", order_id)
        if not o or o["email"].endswith("@deleted.invalid"):
            return
        lines = [f"{i['qty']}x {i['name']}" + (" (" + ", ".join(x["name"] for x in i["options"]) + ")" if i.get("options") else "")
                 + f"  {_money(i['price'] * i['qty'])}" for i in json.loads(o["items"] or "[]")]
        total = (o["subtotal_cents"] - o["discount_cents"] + o["delivery_fee_cents"] + o["service_fee_cents"]
                 + o["small_order_fee_cents"] + o["tip_cents"])
        body = (f"DROP receipt: order #{order_id} from {o['merchant']}\n\n" + "\n".join(lines) + "\n\n"
                f"Food {_money(o['subtotal_cents'])}\n"
                + (f"Bizz Bucks discount -{_money(o['discount_cents'])}\n" if o["discount_cents"] else "")
                + f"Delivery {_money(o['delivery_fee_cents'])}\nService {_money(o['service_fee_cents'] + o['small_order_fee_cents'])}\n"
                f"Tip {_money(o['tip_cents'])}\nTotal {_money(total)}\n\nThank you for ordering local.")
        await asyncio.to_thread(_send_mail, o["email"], f"Your DROP receipt, order #{order_id}", body)
    except Exception as e:
        print("receipt error:", e)


# ═════════════════════ BUSY MODE (system-wide) + RESTAURANT ORDER CAPS ═════════════════════
IN_PROGRESS = "('pending_merchant','dispatching','assigned','picked_up')"

async def busy_snapshot():
    st = await pool.fetchrow("SELECT is_busy, override, since FROM busy_state WHERE id=1")
    active = await pool.fetchval(f"SELECT count(*) FROM orders WHERE status IN {IN_PROGRESS}")
    return {"is_busy": st["is_busy"], "override": st["override"], "since": st["since"], "active_orders": active,
            "turns_on_above": BUSY_ON_ABOVE, "turns_off_at_or_below": BUSY_OFF_AT_OR_BELOW}

@app.get("/status")
async def public_status():
    """Polled by the customer, driver and restaurant pages. Messages are only sent while busy."""
    st = await pool.fetchrow("SELECT is_busy, since FROM busy_state WHERE id=1")
    return {"busy": st["is_busy"], "since": st["since"], "messages": BUSY_MESSAGES if st["is_busy"] else {}}

async def alert_offline_drivers():
    go = await pool.fetchval("""UPDATE busy_state SET last_sms_at=now() WHERE id=1
        AND (last_sms_at IS NULL OR last_sms_at < now() - make_interval(mins => $1)) RETURNING 1""", BUSY_SMS_COOLDOWN_MIN)
    if not go:
        return
    for r in await pool.fetch("SELECT phone FROM drivers WHERE status='offline' AND phone IS NOT NULL"):
        await twilio("Messages", {"To": r["phone"], "Body": "DROP: " + BUSY_MESSAGES["driver"] + " Open the DROP app and go online."})
    await send_push_role("driver", "High demand in Selkirk", BUSY_MESSAGES["driver"], "/index.html")
    await send_push_role("merchant", "Busy period", BUSY_MESSAGES["merchant"], "/merchant.html")

async def busy_loop():
    """More than BUSY_ON_ABOVE orders in progress turns busy mode on; it stays on until the count falls
    to BUSY_OFF_AT_OR_BELOW. An admin override can force it on or off."""
    while True:
        try:
            active = await pool.fetchval(f"SELECT count(*) FROM orders WHERE status IN {IN_PROGRESS}")
            st = await pool.fetchrow("SELECT is_busy, override FROM busy_state WHERE id=1")
            want = st["is_busy"]
            if st["override"] == "on":
                want = True
            elif st["override"] == "off":
                want = False
            elif active > BUSY_ON_ABOVE:
                want = True
            elif active <= BUSY_OFF_AT_OR_BELOW:
                want = False
            if want != st["is_busy"]:
                await pool.execute("UPDATE busy_state SET is_busy=$1, since=now() WHERE id=1", want)
                print(f"Busy mode {'ON' if want else 'off'} ({active} orders in progress)")
                if want:
                    await alert_offline_drivers()
        except Exception as e:
            print("busy_loop error:", e)
        await asyncio.sleep(10)

class BusyIn(BaseModel):
    mode: str            # auto, on or off

class PauseIn(BaseModel):
    minutes: int         # 0 resumes

class CapIn(BaseModel):
    max_active_orders: int | None = None

@app.post("/admin/busy", dependencies=[Depends(admin_only)])
async def admin_set_busy(b: BusyIn):
    if b.mode not in ("auto", "on", "off"):
        raise HTTPException(422, "mode must be auto, on or off")
    await pool.execute("UPDATE busy_state SET override=$1 WHERE id=1", b.mode)
    return {"mode": b.mode}

@app.post("/merchant/pause")
async def merchant_pause(b: PauseIn, me=Depends(auth("merchant"))):
    """The restaurant steps back from new orders for a while (orders already accepted continue)."""
    if not 0 <= b.minutes <= 120:
        raise HTTPException(422, "Pause between 0 and 120 minutes")
    await pool.execute("""UPDATE merchants SET paused_until = CASE WHEN $2 = 0 THEN NULL
        ELSE now() + make_interval(mins => $2) END WHERE id=$1""", me["ref"], b.minutes)
    return {"paused_minutes": b.minutes}

@app.post("/admin/merchants/{merchant_id}/cap", dependencies=[Depends(admin_only)])
async def admin_set_cap(merchant_id: int, b: CapIn):
    """Stops new orders while the kitchen already has this many open (waiting, being made, or waiting for pickup)."""
    if b.max_active_orders is not None and not 1 <= b.max_active_orders <= 200:
        raise HTTPException(422, "Cap must be between 1 and 200, or empty for no cap")
    r = await pool.execute("UPDATE merchants SET max_active_orders=$2 WHERE id=$1", merchant_id, b.max_active_orders)
    if r.endswith("0"):
        raise HTTPException(404, "No such restaurant")
    return {"max_active_orders": b.max_active_orders}


# ═════════════════════ ITEM OPTIONS (restaurant side) ═════════════════════
class OptionsImportIn(BaseModel):
    text: str

@app.get("/merchant/options")
async def my_options(me=Depends(auth("merchant"))):
    rows = await pool.fetch("""SELECT g.id AS gid, g.name AS gname, g.min_select, g.max_select,
        (SELECT count(*) FROM menu_item_groups l WHERE l.group_id = g.id)::int AS items,
        o.id AS oid, o.name AS oname, o.price_delta_cents, o.is_available
        FROM option_groups g LEFT JOIN options o ON o.group_id = g.id
        WHERE g.merchant_id=$1 ORDER BY g.name, o.sort, o.id""", me["ref"])
    groups = {}
    for r in rows:
        g = groups.setdefault(r["gid"], {"id": r["gid"], "name": r["gname"], "min": r["min_select"], "max": r["max_select"],
                                         "items": r["items"], "options": []})
        if r["oid"] is not None:
            g["options"].append({"id": r["oid"], "name": r["oname"], "price_cents": r["price_delta_cents"], "is_available": r["is_available"]})
    return list(groups.values())

@app.post("/merchant/options/{option_id}/toggle")
async def toggle_option(option_id: int, me=Depends(auth("merchant"))):
    """Mark a single choice sold out (or back)."""
    v = await pool.fetchval("""UPDATE options SET is_available = NOT is_available WHERE id=$1 AND group_id IN
        (SELECT id FROM option_groups WHERE merchant_id=$2) RETURNING is_available""", option_id, me["ref"])
    if v is None:
        raise HTTPException(404, "No such option")
    return {"is_available": v}

@app.delete("/merchant/options/group/{group_id}")
async def delete_option_group(group_id: int, me=Depends(auth("merchant"))):
    r = await pool.execute("DELETE FROM option_groups WHERE id=$1 AND merchant_id=$2", group_id, me["ref"])
    if r.endswith("0"):
        raise HTTPException(404, "No such option group")
    return {"deleted": True}

@app.post("/merchant/options/import")
async def import_options(b: OptionsImportIn, me=Depends(auth("merchant"))):
    """One choice per line: group, min, max, option, price, applies_to.
    min 1 or more = the customer must choose; max = most they can choose; price may be negative or 0.
    applies_to: category names and/or item:Exact Item Name, separated by |. Import the menu first.
    The same group name on several lines builds one group. Re-importing updates prices."""
    rows = list(csv.reader(io.StringIO(b.text.strip())))
    if rows and rows[0] and rows[0][0].strip().lower() == "group":
        rows = rows[1:]
    if not rows or len(rows) > 500:
        raise HTTPException(422, "Paste 1 to 500 lines: group, min, max, option, price, applies_to")
    seen, options_n, links_n, errors, warnings = set(), 0, 0, [], []
    async with pool.acquire() as c, c.transaction():
        for n, row in enumerate(rows, 1):
            try:
                gname, mn, mx, oname = row[0].strip(), int(row[1]), int(row[2]), row[3].strip()
                delta = round(float((row[4].replace("$", "").strip() or "0") if len(row) > 4 else "0") * 100)
                applies = [t.strip() for t in row[5].split("|") if t.strip()] if len(row) > 5 else []
                if not gname or not oname or not (0 <= mn <= mx <= 20 and mx >= 1) or not -10000 <= delta <= 100000:
                    raise ValueError
            except Exception:
                errors.append(f"Line {n}: expected group, min, max, option, price, applies_to")
                continue
            gid = await c.fetchval("""INSERT INTO option_groups (merchant_id, name, min_select, max_select) VALUES ($1,$2,$3,$4)
                ON CONFLICT (merchant_id, name) DO UPDATE SET min_select=EXCLUDED.min_select, max_select=EXCLUDED.max_select
                RETURNING id""", me["ref"], gname, mn, mx)
            seen.add(gid)
            await c.execute("""INSERT INTO options (group_id, name, price_delta_cents) VALUES ($1,$2,$3)
                ON CONFLICT (group_id, name) DO UPDATE SET price_delta_cents=EXCLUDED.price_delta_cents""", gid, oname, delta)
            options_n += 1
            for tok in applies:
                by_name = tok.lower().startswith("item:")
                key = tok[5:].strip() if by_name else tok
                col = "name" if by_name else "category"
                if not await c.fetchval(f"SELECT 1 FROM menu_items WHERE merchant_id=$1 AND {col}=$2 LIMIT 1", me["ref"], key):
                    warnings.append(f"Line {n}: no {'item' if by_name else 'category'} named '{key}'")
                    continue
                r = await c.execute(f"""INSERT INTO menu_item_groups (item_id, group_id)
                    SELECT id, $2 FROM menu_items WHERE merchant_id=$1 AND {col}=$3 ON CONFLICT DO NOTHING""", me["ref"], gid, key)
                links_n += int(r.split()[-1])
    return {"groups": len(seen), "options": options_n, "links": links_n, "errors": errors[:20], "warnings": warnings[:20]}


# ═════════════════════ OPENING HOURS ═════════════════════
class DayHours(BaseModel):
    dow: int
    closed: bool = False
    open: str = "00:00"
    close: str = "23:59"

class HoursIn(BaseModel):
    days: list[DayHours]

@app.get("/merchant/hours")
async def get_hours(me=Depends(auth("merchant"))):
    rows = await pool.fetch("""SELECT dow, to_char(open_time, 'HH24:MI') AS open, to_char(close_time, 'HH24:MI') AS close
        FROM merchant_hours WHERE merchant_id=$1 ORDER BY dow""", me["ref"])
    return {"always_open": not rows, "days": [dict(r) for r in rows]}

@app.put("/merchant/hours")
async def set_hours(b: HoursIn, me=Depends(auth("merchant"))):
    """Weekly opening hours in Winnipeg time. A day left out is closed. An empty list removes the schedule (always open)."""
    seen, rows = set(), []
    for d in b.days:
        if d.closed:
            continue
        try:
            h1, m1 = d.open.split(":"); h2, m2 = d.close.split(":")
            o_t, c_t = dtime(int(h1), int(m1)), dtime(int(h2), int(m2))
        except Exception:
            raise HTTPException(422, "Times must look like 09:30")
        if not 0 <= d.dow <= 6 or d.dow in seen or o_t >= c_t:
            raise HTTPException(422, "Each open day needs an opening time before its closing time (use 23:59 for late nights)")
        seen.add(d.dow)
        rows.append((me["ref"], d.dow, o_t, c_t))
    if b.days and not rows:
        raise HTTPException(422, "Leave at least one open day, or clear the schedule")
    async with pool.acquire() as c, c.transaction():
        await c.execute("DELETE FROM merchant_hours WHERE merchant_id=$1", me["ref"])
        if rows:
            await c.executemany("INSERT INTO merchant_hours (merchant_id, dow, open_time, close_time) VALUES ($1,$2,$3,$4)", rows)
    return {"saved": len(rows)}


# ═════════════════════ DRIVER: ARRIVED + DELIVERY PHOTO ═════════════════════
class PhotoIn(BaseModel):
    image: str

@app.post("/orders/{order_id}/arrived")
async def driver_arrived(order_id: int, me=Depends(auth("driver"))):
    r = await pool.execute("""UPDATE orders SET arrived_at=now()
        WHERE id=$1 AND driver_id=$2 AND status='picked_up' AND arrived_at IS NULL""", order_id, me["ref"])
    if r.endswith("0"):
        raise HTTPException(409, "Not your order, not picked up yet, or already marked arrived")
    asyncio.create_task(notify_customer(order_id, "Your driver has arrived", "Please meet them at the door."))
    return {"arrived": True}

@app.post("/orders/{order_id}/delivery-photo")
async def upload_delivery_photo(order_id: int, b: PhotoIn, me=Depends(auth("driver"))):
    mime, raw = parse_image(b.image)
    r = await pool.execute("""UPDATE orders SET delivery_photo=$3, delivery_photo_type=$4
        WHERE id=$1 AND driver_id=$2 AND status IN ('picked_up','delivered')""", order_id, me["ref"], raw, mime)
    if r.endswith("0"):
        raise HTTPException(409, "Not your active order")
    return {"saved": True}

@app.get("/orders/{order_id}/delivery-photo")
async def get_delivery_photo(order_id: int, me=Depends(auth("customer", "driver"))):
    row = await pool.fetchrow("SELECT user_id, driver_id, delivery_photo, delivery_photo_type FROM orders WHERE id=$1", order_id)
    if not row or not row["delivery_photo"]:
        raise HTTPException(404, "No photo")
    if (me["role"] == "customer" and row["user_id"] != me["ref"]) or (me["role"] == "driver" and row["driver_id"] != me["ref"]):
        raise HTTPException(403, "Not your order")
    return image_response(bytes(row["delivery_photo"]), row["delivery_photo_type"], True)

@app.get("/admin/orders/{order_id}/delivery-photo", dependencies=[Depends(admin_only)])
async def admin_delivery_photo(order_id: int):
    row = await pool.fetchrow("SELECT delivery_photo, delivery_photo_type FROM orders WHERE id=$1", order_id)
    if not row or not row["delivery_photo"]:
        raise HTTPException(404, "No photo")
    return image_response(bytes(row["delivery_photo"]), row["delivery_photo_type"], True)


# ═════════════════════ MENU PHOTOS ═════════════════════
@app.post("/merchant/menu/{item_id}/photo")
async def set_item_photo(item_id: int, b: PhotoIn, me=Depends(auth("merchant"))):
    mime, raw = parse_image(b.image)
    r = await pool.execute("UPDATE menu_items SET photo=$3, photo_type=$4 WHERE id=$1 AND merchant_id=$2", item_id, me["ref"], raw, mime)
    if r.endswith("0"):
        raise HTTPException(404, "No such item")
    return {"saved": True}

@app.delete("/merchant/menu/{item_id}/photo")
async def delete_item_photo(item_id: int, me=Depends(auth("merchant"))):
    r = await pool.execute("UPDATE menu_items SET photo=NULL, photo_type=NULL WHERE id=$1 AND merchant_id=$2", item_id, me["ref"])
    if r.endswith("0"):
        raise HTTPException(404, "No such item")
    return {"deleted": True}

@app.get("/menu-items/{item_id}/photo")
async def item_photo(item_id: int):
    row = await pool.fetchrow("SELECT photo, photo_type FROM menu_items WHERE id=$1", item_id)
    if not row or not row["photo"]:
        raise HTTPException(404, "No photo")
    return image_response(bytes(row["photo"]), row["photo_type"])


# ═════════════════════ RATINGS ═════════════════════
class RateIn(BaseModel):
    driver_stars: int | None = None
    restaurant_stars: int | None = None
    comment: str = ""

@app.post("/orders/{order_id}/rate")
async def rate_order(order_id: int, b: RateIn, me=Depends(auth("customer"))):
    for v in (b.driver_stars, b.restaurant_stars):
        if v is not None and not 1 <= v <= 5:
            raise HTTPException(422, "Stars must be 1 to 5")
    if b.driver_stars is None and b.restaurant_stars is None:
        raise HTTPException(422, "Give at least one rating")
    o = await pool.fetchrow("SELECT driver_id, merchant_id FROM orders WHERE id=$1 AND user_id=$2 AND status='delivered'", order_id, me["ref"])
    if not o:
        raise HTTPException(409, "Only your delivered orders can be rated")
    try:
        await pool.execute("""INSERT INTO ratings (order_id, user_id, driver_id, merchant_id, driver_stars, restaurant_stars, comment)
            VALUES ($1,$2,$3,$4,$5,$6,$7)""", order_id, me["ref"], o["driver_id"], o["merchant_id"],
            b.driver_stars, b.restaurant_stars, b.comment.strip()[:300])
    except asyncpg.UniqueViolationError:
        raise HTTPException(409, "You already rated this order")
    return {"ok": True}

@app.get("/admin/ratings", dependencies=[Depends(admin_only)])
async def admin_ratings():
    drivers = await pool.fetch("""SELECT d.id, d.name, round(avg(r.driver_stars)::numeric, 2)::float AS rating, count(r.driver_stars)::int AS n
        FROM ratings r JOIN drivers d ON d.id = r.driver_id WHERE r.driver_stars IS NOT NULL GROUP BY d.id ORDER BY rating, d.id""")
    merchants = await pool.fetch("""SELECT m.id, m.name, round(avg(r.restaurant_stars)::numeric, 2)::float AS rating, count(r.restaurant_stars)::int AS n
        FROM ratings r JOIN merchants m ON m.id = r.merchant_id WHERE r.restaurant_stars IS NOT NULL GROUP BY m.id ORDER BY rating, m.id""")
    low = await pool.fetch("""SELECT order_id, driver_stars, restaurant_stars, comment, created_at FROM ratings
        WHERE driver_stars <= 2 OR restaurant_stars <= 2 ORDER BY created_at DESC LIMIT 20""")
    return {"drivers": [dict(r) for r in drivers], "merchants": [dict(r) for r in merchants], "low": [dict(r) for r in low]}


# ═════════════════════ SAVED ADDRESSES + REORDER ═════════════════════
class AddressIn(BaseModel):
    label: str
    address: str
    lat: float
    lng: float

@app.get("/me/addresses")
async def my_addresses(me=Depends(auth("customer"))):
    rows = await pool.fetch("SELECT id, label, address, lat, lng FROM saved_addresses WHERE user_id=$1 ORDER BY id", me["ref"])
    return [dict(r) for r in rows]

@app.post("/me/addresses")
async def add_address(b: AddressIn, me=Depends(auth("customer"))):
    if not b.label.strip() or not b.address.strip() or not (-90 <= b.lat <= 90 and -180 <= b.lng <= 180):
        raise HTTPException(422, "Give the address a name and a valid location")
    if await pool.fetchval("SELECT count(*) FROM saved_addresses WHERE user_id=$1", me["ref"]) >= 10:
        raise HTTPException(409, "You can save up to 10 addresses")
    new_id = await pool.fetchval("""INSERT INTO saved_addresses (user_id, label, address, lat, lng) VALUES ($1,$2,$3,$4,$5) RETURNING id""",
                                 me["ref"], b.label.strip()[:40], b.address.strip()[:200], b.lat, b.lng)
    return {"id": new_id}

@app.delete("/me/addresses/{address_id}")
async def delete_address(address_id: int, me=Depends(auth("customer"))):
    r = await pool.execute("DELETE FROM saved_addresses WHERE id=$1 AND user_id=$2", address_id, me["ref"])
    if r.endswith("0"):
        raise HTTPException(404, "No such address")
    return {"deleted": True}

@app.get("/orders/{order_id}/reorder")
async def reorder(order_id: int, me=Depends(auth("customer"))):
    """The lines of a past order, for putting the same things in a new cart (items no longer sold are skipped by the page)."""
    o = await pool.fetchrow("SELECT merchant_id FROM orders WHERE id=$1 AND user_id=$2", order_id, me["ref"])
    if not o:
        raise HTTPException(404, "No such order")
    rows = await pool.fetch("SELECT menu_item_id, qty, options FROM order_items WHERE order_id=$1 ORDER BY id", order_id)
    return {"merchant_id": o["merchant_id"], "lines": [{"menu_item_id": r["menu_item_id"], "qty": r["qty"],
            "option_ids": [x["id"] for x in json.loads(r["options"])]} for r in rows]}


# ═════════════════════ EMAIL CONFIRMATION ═════════════════════
async def send_verification(account_id: int, email: str):
    token = secrets.token_urlsafe(32)
    await pool.execute("""INSERT INTO email_verifications (token_hash, account_id, expires_at)
        VALUES ($1,$2, now() + interval '3 days')""", hashlib.sha256(token.encode()).hexdigest(), account_id)
    await asyncio.to_thread(_send_mail, email, "Confirm your email for DROP",
        f"Welcome to DROP! Tap to confirm your email address:\n{APP_URL}/index.html#verify={token}\n\nThis link works for 3 days.")

class VerifyIn(BaseModel):
    token: str

@app.post("/auth/verify")
async def verify_email(b: VerifyIn):
    row = await pool.fetchrow("""UPDATE email_verifications SET used_at=now()
        WHERE token_hash=$1 AND used_at IS NULL AND expires_at > now() RETURNING account_id""",
        hashlib.sha256(b.token.encode()).hexdigest())
    if not row:
        raise HTTPException(400, "This link is invalid or has expired")
    await pool.execute("UPDATE accounts SET email_verified_at=now() WHERE id=$1 AND email_verified_at IS NULL", row["account_id"])
    return {"verified": True}

@app.post("/auth/resend-verification")
async def resend_verification(me=Depends(auth("customer"))):
    acct = await pool.fetchrow("SELECT id, email, email_verified_at FROM accounts WHERE id=$1", int(me["sub"]))
    if acct["email_verified_at"]:
        return {"verified": True}
    throttle("verify:" + acct["email"])
    FAILS.setdefault("verify:" + acct["email"], []).append(time.time())
    await send_verification(acct["id"], acct["email"])
    return {"sent": True}

@app.get("/auth/me")
async def whoami(me=Depends(auth("customer", "driver", "merchant", "owner", "admin"))):
    acct = await pool.fetchrow("SELECT email, email_verified_at FROM accounts WHERE id=$1", int(me["sub"]))
    return {"role": me["role"], "email": acct["email"], "verified": acct["email_verified_at"] is not None}


# ═════════════════════ PUSH NOTIFICATIONS (Web Push) ═════════════════════
VAPID_PUBLIC = os.getenv("VAPID_PUBLIC_KEY", "")
VAPID_PRIVATE = os.getenv("VAPID_PRIVATE_KEY", "")
VAPID_SUBJECT = os.getenv("VAPID_SUBJECT", "mailto:admin@example.com")

def _do_webpush(sub: dict, payload: str):
    """Sends one push message. Returns the HTTP status if the push service rejected it, otherwise None."""
    try:
        from pywebpush import webpush, WebPushException
    except ImportError:
        print("pywebpush is not installed; push skipped")
        return None
    try:
        webpush(subscription_info={"endpoint": sub["endpoint"], "keys": {"p256dh": sub["p256dh"], "auth": sub["auth"]}},
                data=payload, vapid_private_key=VAPID_PRIVATE, vapid_claims={"sub": VAPID_SUBJECT})
    except WebPushException as e:
        return getattr(e.response, "status_code", 0)
    except Exception as e:
        print("push error:", e)
    return None

async def send_push(role: str, ref_id: int, title: str, body: str, url: str = "/"):
    if not VAPID_PRIVATE:
        return
    subs = await pool.fetch("SELECT id, endpoint, p256dh, auth FROM push_subscriptions WHERE role=$1 AND ref_id=$2", role, ref_id)
    payload = json.dumps({"title": title, "body": body, "url": url})
    for s in subs:
        status = await asyncio.to_thread(_do_webpush, dict(s), payload)
        if status in (404, 410):                  # the device unsubscribed: forget it
            await pool.execute("DELETE FROM push_subscriptions WHERE id=$1", s["id"])

async def send_push_role(role: str, title: str, body: str, url: str = "/"):
    if not VAPID_PRIVATE:
        return
    for r in await pool.fetch("SELECT DISTINCT ref_id FROM push_subscriptions WHERE role=$1", role):
        await send_push(role, r["ref_id"], title, body, url)

async def notify_customer(order_id: int, title: str, body: str):
    try:
        uid = await pool.fetchval("SELECT user_id FROM orders WHERE id=$1", order_id)
        if uid:
            await send_push("customer", uid, title, body, "/index.html")
    except Exception as e:
        print("notify_customer error:", e)

class PushSubIn(BaseModel):
    endpoint: str
    keys: dict

class PushUnsubIn(BaseModel):
    endpoint: str

@app.post("/push/subscribe")
async def push_subscribe(b: PushSubIn, me=Depends(auth("customer", "driver", "merchant"))):
    if not b.endpoint.startswith("https://") or "p256dh" not in b.keys or "auth" not in b.keys:
        raise HTTPException(422, "Invalid subscription")
    await pool.execute("""INSERT INTO push_subscriptions (role, ref_id, endpoint, p256dh, auth) VALUES ($1,$2,$3,$4,$5)
        ON CONFLICT (endpoint) DO UPDATE SET role=EXCLUDED.role, ref_id=EXCLUDED.ref_id, p256dh=EXCLUDED.p256dh, auth=EXCLUDED.auth""",
        me["role"], me["ref"], b.endpoint, b.keys["p256dh"], b.keys["auth"])
    return {"ok": True}

@app.post("/push/unsubscribe")
async def push_unsubscribe(b: PushUnsubIn, me=Depends(auth("customer", "driver", "merchant"))):
    await pool.execute("DELETE FROM push_subscriptions WHERE endpoint=$1 AND role=$2 AND ref_id=$3", b.endpoint, me["role"], me["ref"])
    return {"ok": True}
