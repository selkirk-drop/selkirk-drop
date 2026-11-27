-- DEMO DATA ONLY. Delete before launch. Run after schema.sql.
INSERT INTO merchants (name, location) VALUES
  ('Demo Diner', ST_SetSRID(ST_MakePoint(-96.8830, 50.1440), 4326)::geography);
INSERT INTO drivers (name) VALUES ('Demo Driver');
INSERT INTO menu_items (merchant_id, name, description, price_cents) VALUES
  (1, 'Classic Burger', 'Beef patty, cheddar, house sauce', 1299),
  (1, 'Fries', 'Crispy, salted', 499),
  (1, 'Chocolate Shake', '', 649);
-- Then create logins with POST /admin/accounts (see README steps).
