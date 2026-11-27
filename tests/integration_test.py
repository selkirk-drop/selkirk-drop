"""End-to-end test of the DROP API with Stripe faked.

Run it against an EMPTY TEST database only (it creates orders, accounts and payouts):
  createdb drop_test && psql drop_test -f schema.sql -f seed_demo.sql
  pip install fastapi uvicorn asyncpg stripe pyjwt httpx pydantic
  DATABASE_URL=postgresql://user:pass@localhost:5432/drop_test python tests/integration_test.py
Needs the `psql` command on your PATH.
"""
import os, sys, subprocess, types, re, json, time
from datetime import datetime
from zoneinfo import ZoneInfo
assert "test" in os.environ.get("DATABASE_URL", ""), "Set DATABASE_URL to a database whose name contains 'test'"
os.environ.update(JWT_SECRET="x" * 32, ADMIN_KEY="adminkey", STRIPE_SECRET_KEY="sk_test_x")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import main
n = {"i": 0}
def fake_create(**kw):
    n["i"] += 1
    return types.SimpleNamespace(id=f"pi_{n['i']}", client_secret="cs_x")
main.stripe.PaymentIntent.create = staticmethod(fake_create)
main.stripe.PaymentIntent.cancel = staticmethod(lambda *a, **k: None)
main.stripe.PaymentIntent.capture = staticmethod(lambda *a, **k: None)
mails = []
main._send_mail = lambda to, subject, body: mails.append((to, subject, body))   # capture emails instead of sending
from fastapi.testclient import TestClient
def sql(q):
    return subprocess.run(["psql", os.environ["DATABASE_URL"], "-At", "-c", q], capture_output=True, text=True).stdout.strip()
H = lambda t: {"Authorization": "Bearer " + t}
ADM = {"X-Admin-Key": "adminkey"}
fails = []
def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{detail}]" if not cond or detail else ""))
    if not cond: fails.append(name)

with TestClient(main.app) as c:
    check("signup requires accepting the terms", c.post("/auth/register", json={"email": "cust@x.ca", "password": "password1", "name": "Cust"}).status_code == 422)
    r = c.post("/auth/register", json={"email": "cust@x.ca", "password": "password1", "name": "Cust", "accept_terms": True}); cust = r.json()["token"]
    check("customer registers", r.status_code == 200)
    check("admin creates merchant login", c.post("/admin/accounts", headers=ADM, json={"email": "owner@x.ca", "password": "password1", "role": "merchant", "ref_id": 1}).status_code == 200)
    check("admin creates driver login", c.post("/admin/accounts", headers=ADM, json={"email": "drv@x.ca", "password": "password1", "role": "driver", "ref_id": 1}).status_code == 200)
    mt = c.post("/auth/login", json={"email": "owner@x.ca", "password": "password1"}).json()["token"]
    dt = c.post("/auth/login", json={"email": "drv@x.ca", "password": "password1"}).json()["token"]
    pushes = []
    main.VAPID_PRIVATE, main.VAPID_PUBLIC = "test-private-key", "test-public-key"
    main._do_webpush = lambda sub, payload: pushes.append((sub["endpoint"], json.loads(payload))) or None
    check("the app hands out the public push key", c.get("/config").json()["vapid_public"] == "test-public-key")
    check("a driver device can subscribe to notifications", c.post("/push/subscribe", headers=H(dt), json={"endpoint": "https://push.example/driver", "keys": {"p256dh": "k", "auth": "a"}}).status_code == 200)
    check("a customer device can subscribe", c.post("/push/subscribe", headers=H(cust), json={"endpoint": "https://push.example/customer", "keys": {"p256dh": "k", "auth": "a"}}).status_code == 200)
    check("an insecure subscription is refused", c.post("/push/subscribe", headers=H(dt), json={"endpoint": "http://insecure", "keys": {}}).status_code == 422)
    check("wrong password rejected", c.post("/auth/login", json={"email": "owner@x.ca", "password": "nope"}).status_code == 401)
    check("customer cannot use merchant endpoint", c.get("/merchant/menu", headers=H(cust)).status_code == 403)
    check("outside geofence rejected", c.post("/geo/check", json={"lat": 50.9, "lng": -96.88}).json().get("deliverable") is False)
    check("restaurants + menu visible", len(c.get("/merchants").json()) == 1 and len(c.get("/merchants/1/menu").json()) == 3)

    body = {"merchant_id": 1, "dropoff": {"lat": 50.16, "lng": -96.89}, "dropoff_address": "1 Test St",
            "items": [{"menu_item_id": 1, "qty": 2}, {"menu_item_id": 2, "qty": 1}], "tip_cents": 400, "points": 0,
            "phone": "204-555-0123", "delivery_instructions": "Blue door", "kitchen_notes": "No onions"}
    check("a new customer cannot order before confirming their email", c.post("/orders", headers=H(cust), json=body).status_code == 403)
    vmail = [m for m in mails if "#verify=" in m[2]]
    check("the confirmation email was sent with a link", len(vmail) >= 1 and vmail[-1][0] == "cust@x.ca")
    vtok = re.search(r"#verify=([\w-]+)", vmail[-1][2]).group(1)
    check("a wrong confirmation link is refused", c.post("/auth/verify", json={"token": "nope"}).status_code == 400)
    check("the confirmation link works", c.post("/auth/verify", json={"token": vtok}).json()["verified"] is True)
    check("the link cannot be used twice", c.post("/auth/verify", json={"token": vtok}).status_code == 400)
    check("who-am-i reports the customer as confirmed", c.get("/auth/me", headers=H(cust)).json() == {"role": "customer", "email": "cust@x.ca", "verified": True})
    r = c.post("/orders", headers=H(cust), json=body); o = r.json()
    check("order created", r.status_code == 200, str(o)[:200])
    check("bad phone number rejected", c.post("/orders", headers=H(cust), json={**body, "phone": "123"}).status_code == 422)
    check("phone normalised and stored", sql("SELECT customer_phone FROM orders WHERE id=1") == "+12045550123")
    b = o.get("breakdown", {})
    check("food priced on the server (2x1299 + 499)", b.get("food") == 3097, b)
    check("service fee is 12% of food", b.get("service") == 372, b)
    check("total = food + delivery + service + tip", o.get("total_cents") == b["food"] + b["delivery"] + b["service"] + b["tip"], o.get("total_cents"))
    print("   breakdown:", b, "total", o.get("total_cents"))
    row = sql("SELECT status, commission_cents, service_fee_cents FROM orders WHERE id=1")
    check("order stored awaiting_payment with 16% commission (496)", row == "awaiting_payment|496|372", row)
    small = c.post("/orders", headers=H(cust), json={**body, "items": [{"menu_item_id": 2, "qty": 1}]}).json()
    check("small order fee ($1.60) added under $12", small["breakdown"]["service"] == 60 + 160, small.get("breakdown"))
    check("cheating price field ignored / bad item rejected", c.post("/orders", headers=H(cust), json={**body, "items": [{"menu_item_id": 99, "qty": 1}]}).status_code == 422)
    cx = c.post("/orders/2/cancel", headers=H(cust)); check("customer cancels before restaurant accepts", cx.status_code == 200, cx.text[:100])

    sql("UPDATE orders SET status='pending_merchant', paid_at=now() WHERE id=1")   # what the Stripe webhook does
    mo = c.get("/merchants/1/orders", headers=H(mt)).json()[0]
    check("merchant sees order with items and kitchen note, not the phone", mo["items"][0]["qty"] == 2 and mo["kitchen_notes"] == "No onions" and "customer_phone" not in mo, mo)
    check("driver goes online", c.post("/drivers/1/status", headers=H(dt), json={"online": True}).status_code == 200)
    c.post("/drivers/1/location", headers=H(dt), json={"lat": 50.15, "lng": -96.88})
    check("merchant accepts", c.post("/merchants/orders/1/accept", headers=H(mt)).status_code == 200)
    off = c.get("/drivers/1/offer", headers=H(dt)).json()
    check("driver gets offer with exact payout (500 + 400)", off and off["payout_total_cents"] == 900, off)
    check("driver accepts offer", c.post(f"/offers/{off['offer_id']}/accept", headers=H(dt)).status_code == 200)
    act = c.get("/drivers/1/active", headers=H(dt)).json()
    check("driver sees pickup, customer phone and instructions after accepting", act and act["pickup_name"] == "Demo Diner" and act["customer_phone"] == "+12045550123" and act["delivery_instructions"] == "Blue door", act)
    check("merchant marks food ready", c.post("/merchants/orders/1/ready", headers=H(mt)).status_code == 200)
    check("driver picks up", c.post("/orders/1/picked-up", headers=H(dt)).status_code == 200)
    trk = [x for x in c.get("/orders/mine", headers=H(cust)).json() if x["id"] == 1][0]
    check("customer sees live driver on map data", trk["status"] == "picked_up" and trk["driver_lat"] is not None, trk.get("status"))
    d = c.post("/orders/1/delivered", headers=H(dt)); check("driver delivers", d.status_code == 200, d.text[:100])
    time.sleep(1.5)
    titles = [(e, p["title"]) for e, p in pushes]
    check("the driver was pushed the new offer", ("https://push.example/driver", "New delivery offer") in titles, titles)
    got = {tt for e, tt in titles if e == "https://push.example/customer"}
    check("the customer was pushed accepted, on the way and delivered", {"Order accepted", "Your order is on the way", "Delivered"} <= got, titles)
    check("customer earned Bizz Bucks (30)", c.get("/loyalty/me", headers=H(cust)).json()["balance"] == 30)

    check("driver picks daily payouts", c.post("/drivers/1/payout-frequency", headers=H(dt), json={"frequency": "daily"}).status_code == 200)
    pr = c.get("/admin/payouts", headers=ADM).json()
    check("today's delivery is accruing, not due", pr["merchants"][0]["owed_cents"] == 0 and pr["merchants"][0]["accruing_cents"] == 3097 - 496, pr["merchants"])
    sql("UPDATE orders SET delivered_at = now() - interval '9 days' WHERE id=1")
    sql("UPDATE driver_payouts SET created_at = now() - interval '1 day'")
    pr = c.get("/admin/payouts", headers=ADM).json(); m, dr = pr["merchants"][0], pr["drivers"][0]
    check("last week's restaurant earnings due: food - commission = 2601", m["owed_cents"] == 2601, m)
    check("daily driver: yesterday is due (900)", dr["owed_cents"] == 900 and dr["frequency"] == "daily", dr)
    mp = c.post("/admin/payouts/mark-paid", headers=ADM, json={"kind": "merchant", "id": 1, "cutoff": m["cutoff"]}).json()
    check("mark restaurant paid", mp["marked"] == 1, mp)
    check("marking again changes nothing", c.post("/admin/payouts/mark-paid", headers=ADM, json={"kind": "merchant", "id": 1, "cutoff": m["cutoff"]}).json()["marked"] == 0)
    dp = c.post("/admin/payouts/mark-paid", headers=ADM, json={"kind": "driver", "id": 1, "cutoff": dr["cutoff"]}).json()
    check("mark driver paid", dp["marked"] == 1, dp)
    # a second delivery made yesterday: due for a DAILY driver, but only accruing for a WEEKLY driver (unless today is Monday)
    sql("INSERT INTO orders (user_id, merchant_id, driver_id, status, dropoff, dropoff_address, zone, subtotal_cents, delivery_fee_cents, driver_base_pay_cents, stripe_payment_intent, delivered_at) VALUES (1,1,1,'delivered', ST_SetSRID(ST_MakePoint(-96.89,50.16),4326)::geography, 'x','core',1000,449,500,'pi_t3', now() - interval '1 day')")
    sql("INSERT INTO driver_payouts (order_id, driver_id, base_cents, tip_cents, created_at) VALUES ((SELECT max(id) FROM orders),1,500,0, now() - interval '1 day')")
    c.post("/drivers/1/payout-frequency", headers=H(dt), json={"frequency": "weekly"})
    wd = c.get("/admin/payouts", headers=ADM).json()["drivers"][0]
    monday = datetime.now(ZoneInfo("America/Winnipeg")).weekday() == 0
    check("weekly driver: yesterday not due yet" + (" (it is Monday, so due)" if monday else ""),
          wd["owed_cents"] == (500 if monday else 0) and wd["frequency"] == "weekly", wd)
    c.post("/drivers/1/payout-frequency", headers=H(dt), json={"frequency": "daily"})
    check("same delivery is due for a daily driver", c.get("/admin/payouts", headers=ADM).json()["drivers"][0]["owed_cents"] == 500)
    ov = c.get("/admin/overview", headers=ADM).json(); check("admin overview works", "orders_24h" in ov, ov)
    check("admin orders list works", c.get("/admin/orders", headers=ADM).status_code == 200)
    e = c.get("/drivers/1/earnings", headers=H(dt)).json(); check("driver earnings show 500 unpaid and a paid 900", e["unpaid_cents"] == 500 and e["frequency"] == "daily", e)

    # ── owner with several locations ──
    ow = c.post("/admin/owners", headers=ADM, json={"name": "Selkirk Franchise Group"}).json()["owner_id"]
    m2 = c.post("/admin/merchants", headers=ADM, json={"name": "Second Location", "lat": 50.15, "lng": -96.87, "phone": "+12045550999", "owner_id": ow}).json()["merchant_id"]
    sql(f"UPDATE merchants SET owner_id={ow} WHERE id=1")
    check("admin creates an owner login", c.post("/admin/accounts", headers=ADM, json={"email": "boss@x.ca", "password": "password1", "role": "owner", "ref_id": ow}).status_code == 200)
    ot = c.post("/auth/login", json={"email": "boss@x.ca", "password": "password1"}).json()["token"]
    check("owner sees both locations", len(c.get("/owner/locations", headers=H(ot)).json()) == 2)
    sw = c.post(f"/owner/switch/{m2}", headers=H(ot)).json()
    check("owner switches into a location and manages it", sw["role"] == "merchant" and c.get("/merchant/menu", headers=H(sw["token"])).status_code == 200)
    check("owner copies the menu to the second location", c.post("/owner/copy-menu", headers=H(ot), json={"from_id": 1, "to_id": m2}).json()["copied"] == 3)
    check("a second copy does not duplicate", c.post("/owner/copy-menu", headers=H(ot), json={"from_id": 1, "to_id": m2}).json()["copied"] == 0)
    o2 = c.post("/admin/owners", headers=ADM, json={"name": "Someone Else"}).json()["owner_id"]
    c.post("/admin/accounts", headers=ADM, json={"email": "other@x.ca", "password": "password1", "role": "owner", "ref_id": o2})
    ot2 = c.post("/auth/login", json={"email": "other@x.ca", "password": "password1"}).json()["token"]
    check("another owner cannot enter these locations", c.post("/owner/switch/1", headers=H(ot2)).status_code == 403)
    check("payout report shows the owner", any(x.get("owner_name") == "Selkirk Franchise Group" for x in c.get("/admin/payouts", headers=ADM).json()["merchants"]))

    # ── big-menu import with categories ──
    mi = c.post("/merchant/menu/import", headers=H(mt), json={"text": "category,name,price,description\nBurgers,Double Burger,$15.49,Two patties\nDrinks,Cola,2.50,\nbad line"}).json()
    check("menu import adds 2 items and reports the bad line", mi["added"] == 2 and len(mi["errors"]) == 1, mi)
    mi2 = c.post("/merchant/menu/import", headers=H(mt), json={"text": "Drinks,Cola,2.75,"}).json()
    check("re-import updates the price, no duplicate", mi2["updated"] == 1 and mi2["added"] == 0, mi2)
    cats = {x["category"] for x in c.get("/merchants/1/menu").json()}
    check("customer menu is grouped by category", {"Burgers", "Drinks"} <= cats, cats)

    # ── nobody takes the order: cancel and refund everything ──
    import time
    refunded = []
    main.stripe.PaymentIntent.retrieve = staticmethod(lambda pid: types.SimpleNamespace(status="succeeded", id=pid))
    main.stripe.Refund.create = staticmethod(lambda **k: refunded.append(k))
    r6 = c.post("/orders", headers=H(cust), json={**body, "points": 10}).json()
    sql(f"UPDATE orders SET status='dispatching', paid_at=now(), dispatching_at=now() - interval '21 minutes' WHERE id={r6['order_id']}")
    for _ in range(40):
        if sql(f"SELECT status FROM orders WHERE id={r6['order_id']}") == "cancelled": break
        time.sleep(1)
    check("no driver in 20 minutes: order cancelled and card refunded", sql(f"SELECT status FROM orders WHERE id={r6['order_id']}") == "cancelled" and len(refunded) == 1, refunded)
    check("no driver: Bizz Bucks returned", c.get("/loyalty/me", headers=H(cust)).json()["balance"] == 30)

    # ── support tools ──
    rf = c.post("/admin/orders/1/refund", headers=ADM, json={"amount_cents": 500, "reason": "Missing fries"})
    check("partial refund on a delivered order", rf.status_code == 200 and len(refunded) == 2 and refunded[-1]["amount"] == 500, rf.text[:100])
    check("refund larger than the order is refused", c.post("/admin/orders/1/refund", headers=ADM, json={"amount_cents": 999999, "reason": "x"}).status_code == 422)
    r7 = c.post("/orders", headers=H(cust), json=body).json()["order_id"]
    sql(f"UPDATE orders SET status='assigned', driver_id=1, paid_at=now(), dispatching_at=now() WHERE id={r7}")
    check("driver reports a problem", c.post(f"/orders/{r7}/issue", headers=H(dt), json={"kind": "no_show", "note": "Nobody answers"}).status_code == 200)
    att = c.get("/admin/overview", headers=ADM).json()["needs_attention"]
    check("the problem shows in Needs attention", any(a["id"] == r7 and "no_show" in (a.get("issue") or "") for a in att), att)
    check("admin reassigns the order", c.post(f"/admin/orders/{r7}/reassign", headers=ADM).status_code == 200 and sql(f"SELECT status FROM orders WHERE id={r7}") in ("dispatching", "assigned"))
    check("admin cancels it and the card is refunded", c.post(f"/admin/orders/{r7}/cancel", headers=ADM).status_code == 200 and len(refunded) == 3, refunded)

    # ── busy mode: more than 10 orders in progress ──
    st0 = c.get("/status").json()
    check("a quiet system is not busy and sends no messages", st0["busy"] is False and st0["messages"] == {}, st0)
    sent = []
    async def fake_twilio(endpoint, data): sent.append(data)
    main.twilio = fake_twilio
    sql("UPDATE drivers SET status='offline', phone='+12045550777' WHERE id=1")
    def wait_busy(want):
        for _ in range(30):
            if c.get("/status").json()["busy"] is want: return True
            time.sleep(1)
        return False
    sql("INSERT INTO orders (user_id, merchant_id, status, dropoff, dropoff_address, zone, subtotal_cents, delivery_fee_cents, driver_base_pay_cents, stripe_payment_intent, paid_at) SELECT 1,1,'assigned', ST_SetSRID(ST_MakePoint(-96.89,50.16),4326)::geography,'x','core',1000,449,500,'pi_busy_'||g, now() FROM generate_series(1,10) g")
    time.sleep(12)
    check("exactly 10 orders in progress is NOT busy", c.get("/status").json()["busy"] is False)
    sql("INSERT INTO orders (user_id, merchant_id, status, dropoff, dropoff_address, zone, subtotal_cents, delivery_fee_cents, driver_base_pay_cents, stripe_payment_intent, paid_at) SELECT 1,1,'assigned', ST_SetSRID(ST_MakePoint(-96.89,50.16),4326)::geography,'x','core',1000,449,500,'pi_busy_11', now()")
    check("11 orders in progress turns busy mode on", wait_busy(True))
    st1 = c.get("/status").json()
    check("customer, driver and restaurant each get a message", {"customer", "driver", "merchant"} <= set(st1["messages"]), st1)
    check("offline drivers are texted to come online", any(d.get("To") == "+12045550777" for d in sent), sent)
    check("admin overview shows busy mode", c.get("/admin/overview", headers=ADM).json()["busy"]["is_busy"] is True)
    sql("UPDATE orders SET status='cancelled' WHERE stripe_payment_intent IN ('pi_busy_1','pi_busy_2','pi_busy_3')")
    time.sleep(12)
    check("busy mode stays on while the count is still above 7 (no flicker)", c.get("/status").json()["busy"] is True)
    sql("UPDATE orders SET status='cancelled' WHERE stripe_payment_intent LIKE 'pi_busy_%'")
    check("busy mode clears when orders fall to 7 or fewer", wait_busy(False))
    check("admin can force busy mode on", c.post("/admin/busy", headers=ADM, json={"mode": "on"}).status_code == 200 and wait_busy(True))
    c.post("/admin/busy", headers=ADM, json={"mode": "auto"})
    check("back to automatic, it clears again", wait_busy(False))

    # ── restaurant order cap and pause ──
    check("restaurant list says who is accepting orders", all(r["accepting"] for r in c.get("/merchants").json()))
    check("admin sets an order cap of 1", c.post("/admin/merchants/1/cap", headers=ADM, json={"max_active_orders": 1}).status_code == 200)
    r8 = c.post("/orders", headers=H(cust), json=body).json()["order_id"]
    sql(f"UPDATE orders SET status='pending_merchant', paid_at=now() WHERE id={r8}")
    capped = c.post("/orders", headers=H(cust), json=body)
    check("a restaurant at its cap refuses new orders", capped.status_code == 422 and "busy" in capped.text, capped.text[:100])
    check("customers see it as busy", [r for r in c.get("/merchants").json() if r["id"] == 1][0]["accepting"] is False)
    c.post("/admin/merchants/1/cap", headers=ADM, json={"max_active_orders": None})
    check("removing the cap lets orders through", c.post("/orders", headers=H(cust), json=body).status_code == 200)
    check("a restaurant pauses itself for 15 minutes", c.post("/merchant/pause", headers=H(mt), json={"minutes": 15}).status_code == 200 and c.get("/merchant/menu", headers=H(mt)).json()["paused_until"] is not None)
    check("a paused restaurant refuses orders", c.post("/orders", headers=H(cust), json=body).status_code == 422)
    c.post("/merchant/pause", headers=H(mt), json={"minutes": 0})
    check("resume lets orders through again", c.post("/orders", headers=H(cust), json=body).status_code == 200)
    sql("UPDATE orders SET status='cancelled' WHERE status IN ('pending_merchant','awaiting_payment')")

    # ── menu drafts, price confirmation and serving hours ──
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo as _Z
    now_w = datetime.now(_Z("America/Winnipeg"))
    hm = lambda d: d.strftime("%H:%M")
    away = f"{hm(now_w + timedelta(hours=2))}-{hm(now_w + timedelta(hours=3))}"
    around = f"{hm(now_w - timedelta(hours=1))}-{hm(now_w + timedelta(hours=1))}"
    csvtxt = f"Burgers,Big Mac,7.79,,draft,\nBurgers,Mystery Burger,0.00,,draft,\nBreakfast,Egg McMuffin,3.99,,live,{away}\nDrinks,Morning Juice,2.00,,live,{around}"
    r = c.post("/merchant/menu/import", headers=H(mt), json={"text": csvtxt}).json()
    check("draft import adds 4 items", r["added"] == 4 and not r["errors"], r)
    names = {x["name"] for x in c.get("/merchants/1/menu").json()}
    check("drafts and out-of-hours items are hidden from customers", not ({"Big Mac", "Mystery Burger", "Egg McMuffin"} & names), names)
    check("an item inside its serving hours is shown", "Morning Juice" in names)
    mine = {i["name"]: i for i in c.get("/merchant/menu", headers=H(mt)).json()["items"]}
    check("a draft cannot be switched on before its price is confirmed", c.post(f"/merchant/menu/{mine['Big Mac']['id']}/toggle", headers=H(mt)).status_code == 409)
    check("a customer cannot order a draft item", c.post("/orders", headers=H(cust), json={**body, "items": [{"menu_item_id": mine["Big Mac"]["id"], "qty": 1}]}).status_code == 422)
    check("an item outside its hours cannot be ordered", c.post("/orders", headers=H(cust), json={**body, "items": [{"menu_item_id": mine["Egg McMuffin"]["id"], "qty": 1}]}).status_code == 422)
    check("confirming with a price makes it live", c.post(f"/merchant/menu/{mine['Big Mac']['id']}/confirm", headers=H(mt), json={"price_cents": 779}).status_code == 200 and "Big Mac" in {x["name"] for x in c.get("/merchants/1/menu").json()})
    ca = c.post("/merchant/menu/confirm-all", headers=H(mt)).json()
    check("confirm-all skips items still at $0.00", ca == {"confirmed": 0, "still_need_a_price": 1}, ca)
    check("a $0.00 price cannot be confirmed", c.post(f"/merchant/menu/{mine['Mystery Burger']['id']}/confirm", headers=H(mt), json={"price_cents": 0}).status_code == 422)
    check("a live item at $0.00 is rejected on import", len(c.post("/merchant/menu/import", headers=H(mt), json={"text": "Drinks,Free Thing,0.00,,live,"}).json()["errors"]) == 1)
    check("bad serving hours are reported", len(c.post("/merchant/menu/import", headers=H(mt), json={"text": "Drinks,Odd,1.00,,live,25:99-26:00"}).json()["errors"]) == 1)

    # the real McDonald's Selkirk draft menu file, imported at the owner's second location
    mt2 = sw["token"]
    csvfile = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "menus", "mcdonalds_selkirk_menu.csv")).read()
    import csv as _csv
    mrows = list(_csv.reader(csvfile.splitlines()))[1:]
    n_items, n_priced = len(mrows), sum(1 for r_ in mrows if float(r_[2]) > 0)
    def in_hours(h, now):
        if not h: return True
        a, b = [x.split(":") for x in h.split("-")]
        lo, hi, cur = int(a[0]) * 60 + int(a[1]), int(b[0]) * 60 + int(b[1]), now.hour * 60 + now.minute
        return lo <= cur <= hi if lo <= hi else (cur >= lo or cur <= hi)
    imp = c.post("/merchant/menu/import", headers=H(mt2), json={"text": csvfile}).json()
    check(f"the McDonald's menu file imports cleanly as {n_items} drafts", imp["added"] == n_items and not imp["errors"], imp)
    check("none of the drafts are visible to customers", len(c.get(f"/merchants/{m2}/menu").json()) == 3)
    ca2 = c.post("/merchant/menu/confirm-all", headers=H(mt2)).json()
    check(f"confirm-all publishes the {n_priced} priced items and leaves {n_items - n_priced} hidden", ca2 == {"confirmed": n_priced, "still_need_a_price": n_items - n_priced}, ca2)
    shown_now = 3 + sum(1 for r_ in mrows if float(r_[2]) > 0 and in_hours(r_[5], datetime.now(_Z("America/Winnipeg"))))
    check("published items show only during their serving hours", len(c.get(f"/merchants/{m2}/menu").json()) == shown_now, (shown_now, len(c.get(f"/merchants/{m2}/menu").json())))

    # ── item options ──
    opt_csv = ("group,min,max,option,price,applies_to\n"
               "Make it your way,0,3,No pickles,0.00,Burgers\n"
               "Make it your way,0,3,No onions,0.00,Burgers\n"
               "Make it your way,0,3,Extra cheese,0.75,Burgers\n"
               "Choose your drink,1,1,Cola,0.00,item:Double Burger\n"
               "Choose your drink,1,1,Orange juice,1.25,item:Double Burger\n"
               "Nowhere,0,1,Test,0.00,Nothing Here")
    oi = c.post("/merchant/options/import", headers=H(mt), json={"text": opt_csv}).json()
    check("options import: 3 groups, 6 choices, 4 links, one warning", oi["groups"] == 3 and oi["options"] == 6 and oi["links"] == 4 and len(oi["warnings"]) == 1 and not oi["errors"], oi)
    menu1 = {x["name"]: x for x in c.get("/merchants/1/menu").json()}
    db = menu1["Double Burger"]
    check("customers see the option groups on the item", [g["name"] for g in db["groups"]] == ["Make it your way", "Choose your drink"] and menu1["Morning Juice"]["groups"] == [], [g["name"] for g in db["groups"]])
    opt = {o["name"]: o["id"] for g in db["groups"] for o in g["options"]}
    def order_with(opts, qty=1):
        return c.post("/orders", headers=H(cust), json={**body, "items": [{"menu_item_id": db["id"], "qty": qty, "option_ids": opts}]})
    check("a required choice cannot be skipped", order_with([opt["No pickles"]]).status_code == 422)
    ok = order_with([opt["No pickles"], opt["Cola"]])
    check("valid choices are accepted and priced", ok.status_code == 200 and ok.json()["breakdown"]["food"] == 1549, ok.text[:150])
    ok2 = order_with([opt["Extra cheese"], opt["Orange juice"]], qty=2)
    check("choice prices are added per item: (15.49 + 0.75 + 1.25) x 2", ok2.status_code == 200 and ok2.json()["breakdown"]["food"] == (1549 + 75 + 125) * 2, ok2.text[:150])
    check("two drinks is refused (most is one)", order_with([opt["Cola"], opt["Orange juice"]]).status_code == 422)
    check("the same choice twice is refused", order_with([opt["Cola"], opt["Cola"]]).status_code == 422)
    check("a choice belonging to another item is refused", c.post("/orders", headers=H(cust), json={**body, "items": [{"menu_item_id": menu1["Morning Juice"]["id"], "qty": 1, "option_ids": [opt["No pickles"]]}]}).status_code == 422)
    check("an item without options still orders normally", c.post("/orders", headers=H(cust), json={**body, "items": [{"menu_item_id": menu1["Morning Juice"]["id"], "qty": 1}]}).status_code == 200)
    oid = ok.json()["order_id"]
    sql(f"UPDATE orders SET status='pending_merchant', paid_at=now() WHERE id={oid}")
    mo = [x for x in c.get("/merchants/1/orders", headers=H(mt)).json() if x["id"] == oid][0]
    check("the restaurant sees the choices on the order", {o["name"] for o in mo["items"][0]["options"]} == {"No pickles", "Cola"}, mo["items"])
    sql(f"UPDATE orders SET status='cancelled' WHERE id={oid}")
    check("restaurant marks a choice sold out", c.post(f"/merchant/options/{opt['Orange juice']}/toggle", headers=H(mt)).json()["is_available"] is False)
    check("a sold-out choice cannot be ordered", order_with([opt["Orange juice"]]).status_code == 422)
    c.post(f"/merchant/options/{opt['Cola']}/toggle", headers=H(mt))
    check("an item whose required choices are all sold out is hidden", "Double Burger" not in {x["name"] for x in c.get("/merchants/1/menu").json()})
    c.post(f"/merchant/options/{opt['Orange juice']}/toggle", headers=H(mt)); c.post(f"/merchant/options/{opt['Cola']}/toggle", headers=H(mt))
    check("restocked, the item is back", "Double Burger" in {x["name"] for x in c.get("/merchants/1/menu").json()})
    c.post("/owner/copy-menu", headers=H(ot), json={"from_id": 1, "to_id": m2})
    og = {g["name"]: g for g in c.get("/merchant/options", headers=H(mt2)).json()}
    check("copying a menu copies its option groups too", "Make it your way" in og and len(og["Make it your way"]["options"]) == 3 and og["Make it your way"]["items"] >= 1, list(og))
    mcd_opts = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "menus", "mcdonalds_selkirk_options.csv")).read()
    mo2 = c.post("/merchant/options/import", headers=H(mt2), json={"text": mcd_opts}).json()
    check("the McDonald's options file imports with no errors or warnings", mo2["groups"] == 3 and mo2["options"] == 14 and not mo2["errors"] and not mo2["warnings"], mo2)
    sql("UPDATE orders SET status='cancelled' WHERE status IN ('pending_merchant','awaiting_payment')")

    # ── opening hours ──
    now_w2 = datetime.now(_Z("America/Winnipeg")); today = now_w2.weekday(); other = (today + 1) % 7
    check("a schedule closed today is saved", c.put("/merchant/hours", headers=H(mt), json={"days": [{"dow": other, "open": "09:00", "close": "17:00"}]}).status_code == 200)
    lst = [r for r in c.get("/merchants").json() if r["id"] == 1][0]
    check("closed today: not accepting, reason closed", lst["accepting"] is False and lst["reason"] == "closed", lst)
    cl = c.post("/orders", headers=H(cust), json=body)
    check("an order outside opening hours is refused", cl.status_code == 422 and "opening hours" in cl.text, cl.text[:100])
    check("open all of today: accepting again", c.put("/merchant/hours", headers=H(mt), json={"days": [{"dow": today, "open": "00:00", "close": "23:59"}]}).status_code == 200 and [r for r in c.get("/merchants").json() if r["id"] == 1][0]["accepting"] is True)
    check("closing before opening is refused", c.put("/merchant/hours", headers=H(mt), json={"days": [{"dow": today, "open": "18:00", "close": "09:00"}]}).status_code == 422)
    check("clearing the schedule means always open", c.put("/merchant/hours", headers=H(mt), json={"days": []}).status_code == 200 and c.get("/merchant/hours", headers=H(mt)).json()["always_open"] is True)

    # ── arrived, delivery photo, ratings ──
    c2 = c.post("/auth/register", json={"email": "cust2@x.ca", "password": "password1", "name": "C2", "accept_terms": True}).json()["token"]
    r9 = c.post("/orders", headers=H(cust), json=body).json()["order_id"]
    sql(f"UPDATE orders SET status='picked_up', driver_id=1, paid_at=now() WHERE id={r9}")
    check("driver marks arrived", c.post(f"/orders/{r9}/arrived", headers=H(dt)).status_code == 200)
    check("arriving twice is refused", c.post(f"/orders/{r9}/arrived", headers=H(dt)).status_code == 409)
    mine9 = [x for x in c.get("/orders/mine", headers=H(cust)).json() if x["id"] == r9][0]
    check("the customer sees the driver has arrived", mine9["arrived"] is True)
    import base64 as _b64
    jpg = "data:image/jpeg;base64," + _b64.b64encode(b"\xff\xd8\xff\xe0" + b"0" * 50 + b"\xff\xd9").decode()
    check("driver uploads a delivery photo", c.post(f"/orders/{r9}/delivery-photo", headers=H(dt), json={"image": jpg}).status_code == 200)
    check("a file that is not an image is refused", c.post(f"/orders/{r9}/delivery-photo", headers=H(dt), json={"image": "data:image/jpeg;base64," + _b64.b64encode(b"hello world").decode()}).status_code == 422)
    gp = c.get(f"/orders/{r9}/delivery-photo", headers=H(cust))
    check("the customer can view the delivery photo", gp.status_code == 200 and gp.headers["content-type"] == "image/jpeg" and gp.content[:2] == b"\xff\xd8")
    check("another customer cannot view it", c.get(f"/orders/{r9}/delivery-photo", headers=H(c2)).status_code == 403)
    check("the admin can view it", c.get(f"/admin/orders/{r9}/delivery-photo", headers=ADM).status_code == 200)
    sql(f"UPDATE orders SET status='delivered', delivered_at=now() WHERE id={r9}")
    check("customer rates the driver and restaurant", c.post(f"/orders/{r9}/rate", headers=H(cust), json={"driver_stars": 5, "restaurant_stars": 4, "comment": "Great"}).status_code == 200)
    check("a second rating is refused", c.post(f"/orders/{r9}/rate", headers=H(cust), json={"driver_stars": 1}).status_code == 409)
    check("a star value above 5 is refused", c.post("/orders/1/rate", headers=H(cust), json={"driver_stars": 9}).status_code == 422)
    check("someone else cannot rate this order", c.post(f"/orders/{r9}/rate", headers=H(c2), json={"driver_stars": 1}).status_code == 409)
    er = c.get("/drivers/1/earnings", headers=H(dt)).json()
    check("the driver sees their average rating", er["rating_avg"] == 5.0 and er["rating_count"] == 1, er)
    ar = c.get("/admin/ratings", headers=ADM).json()
    check("admin sees ratings by driver and restaurant", ar["drivers"][0]["rating"] == 5.0 and ar["merchants"][0]["rating"] == 4.0, ar)

    # ── menu photos ──
    big_id = mine["Big Mac"]["id"]
    check("restaurant adds a menu photo", c.post(f"/merchant/menu/{big_id}/photo", headers=H(mt), json={"image": jpg}).status_code == 200)
    check("the menu shows the item has a photo", {x["name"]: x for x in c.get("/merchants/1/menu").json()}["Big Mac"]["has_photo"] is True)
    ph = c.get(f"/menu-items/{big_id}/photo")
    check("the photo is served as an image", ph.status_code == 200 and ph.headers["content-type"] == "image/jpeg")
    check("another restaurant cannot change it", c.post(f"/merchant/menu/{big_id}/photo", headers=H(mt2), json={"image": jpg}).status_code == 404)
    check("removing the photo works", c.delete(f"/merchant/menu/{big_id}/photo", headers=H(mt)).status_code == 200 and c.get(f"/menu-items/{big_id}/photo").status_code == 404)

    # ── saved addresses, reorder, longer history ──
    sa = c.post("/me/addresses", headers=H(cust), json={"label": "Home", "address": "1 Test St, Selkirk, MB", "lat": 50.16, "lng": -96.89})
    check("customer saves an address", sa.status_code == 200 and len(c.get("/me/addresses", headers=H(cust)).json()) == 1)
    check("another customer cannot delete it", c.delete(f"/me/addresses/{sa.json()['id']}", headers=H(c2)).status_code == 404)
    check("the owner of the address can delete it", c.delete(f"/me/addresses/{sa.json()['id']}", headers=H(cust)).status_code == 200)
    ro = c.get("/orders/1/reorder", headers=H(cust)).json()
    check("reorder returns the lines of a past order", ro["merchant_id"] == 1 and len(ro["lines"]) == 2 and ro["lines"][0]["menu_item_id"] == 1, ro)
    check("someone else cannot reorder it", c.get("/orders/1/reorder", headers=H(c2)).status_code == 404)
    check("order history can be limited or extended", len(c.get("/orders/mine?limit=2", headers=H(cust)).json()) == 2 and len(c.get("/orders/mine?limit=50", headers=H(cust)).json()) > 2)
    sql("UPDATE orders SET status='cancelled' WHERE status IN ('pending_merchant','awaiting_payment')")

    # ── individual admin logins and the action log ──
    ad = c.post("/admin/admins", headers=ADM, json={"name": "Alex Admin"}).json()["admin_id"]
    check("the shared key creates an admin login", c.post("/admin/accounts", headers=ADM, json={"email": "alex@x.ca", "password": "password1", "role": "admin", "ref_id": ad}).status_code == 200)
    at = c.post("/auth/login", json={"email": "alex@x.ca", "password": "password1"}).json()
    check("an admin can sign in", at["role"] == "admin" and at["verified"] is True)
    AH = {"Authorization": "Bearer " + at["token"]}
    check("an admin login opens the admin pages", c.get("/admin/overview", headers=AH).status_code == 200)
    check("an admin login can make changes", c.post("/admin/busy", headers=AH, json={"mode": "auto"}).status_code == 200)
    check("a customer login cannot use admin pages", c.get("/admin/overview", headers=H(cust)).status_code == 403)
    check("no login at all is refused", c.get("/admin/overview").status_code == 403)
    check("a wrong admin key is refused", c.get("/admin/overview", headers={"X-Admin-Key": "wrong"}).status_code == 403)
    log = c.get("/admin/audit", headers=AH).json()
    check("the action log names who changed what", any(x["admin_name"] == "Alex Admin" and x["path"] == "/admin/busy" for x in log), log[:3])
    check("changes made with the shared key are logged too", any(x["who"] == "admin-key" for x in log))
    check("reads are not logged", not any(x["method"] == "GET" for x in log))
    check("a device can turn notifications off", c.post("/push/unsubscribe", headers=H(dt), json={"endpoint": "https://push.example/driver"}).status_code == 200 and sql("SELECT count(*) FROM push_subscriptions WHERE endpoint='https://push.example/driver'") == "0")

    # a failed card capture must NOT send a driver, and Bizz Bucks must come back
    r5 = c.post("/orders", headers=H(cust), json={**body, "points": 20}).json()
    sql(f"UPDATE orders SET status='pending_merchant', paid_at=now() WHERE id={r5['order_id']}")
    check("pending order holds 20 points", c.get("/loyalty/me", headers=H(cust)).json()["balance"] == 10)
    def boom(*a, **k): raise RuntimeError("card hold expired")
    main.stripe.PaymentIntent.capture = staticmethod(boom)
    ra = c.post(f"/merchants/orders/{r5['order_id']}/accept", headers=H(mt))
    check("failed capture: restaurant told, order cancelled, no driver sent", ra.status_code == 402 and sql(f"SELECT status FROM orders WHERE id={r5['order_id']}") == "cancelled", ra.text[:120])
    check("failed capture: points refunded", c.get("/loyalty/me", headers=H(cust)).json()["balance"] == 30)
    main.stripe.PaymentIntent.capture = staticmethod(lambda *a, **k: None)
    check("health endpoint", c.get("/health").json().get("ok") is True)
    check("customer deletes account", c.delete("/auth/me", headers=H(cust)).status_code == 200)
    check("deleted account cannot log in", c.post("/auth/login", json={"email": "cust@x.ca", "password": "password1"}).status_code == 401)
    check("phone numbers scrubbed from orders", sql("SELECT count(*) FROM orders WHERE customer_phone <> ''") == "0")

print("\nRESULT:", "ALL PASSED" if not fails else f"{len(fails)} FAILED: {fails}")
