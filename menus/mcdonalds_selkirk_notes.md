# McDonald's Selkirk: menu file notes

**Status: draft. Not safe to publish until the franchisee confirms every price.**
`mcdonalds_selkirk_menu.csv` (109 items) goes in the restaurant page's "Import a whole menu" box. Every line is a hidden draft: customers cannot see or order an item until the restaurant types the in-store price and presses Confirm. Then paste `mcdonalds_selkirk_options.csv` into the Options box.

## The two locations
| Location | Address | Notes |
|---|---|---|
| McDonald's (WM Selkirk) | 1016 Manitoba Ave., Selkirk, MB R1A 4M1 | Inside the Walmart. DoorDash shows a **Lunch & Dinner menu from 11:00 am to 9:30 pm**; a listing site shows (204) 785-9844 and 6:00 AM to 10:00 PM. Confirm all of it. |
| McDonald's (Selkirk) | 172 Main Street, Selkirk, MB R1A 1R3 | Stand-alone restaurant. |

The DoorDash link you were given is the Manitoba Ave. store (the same store number appears on its DoorDash page). My tools cannot open DoorDash pages directly: the site blocks automated access and that link is longer than the tool accepts. See "Getting the full menu" below.

## Pasted from the DoorDash page (Manitoba Ave. store)
Sections pasted so far: Featured Items, Most Ordered, and Breakfast Wraps & Burritos. **15 items added**, 14 of them new and 1 price applied to an item already in the file (Sausage 'N Egg McMuffin Extra Value Meal, 8.38). Calorie counts were left out. Things to check:
- **Four items are all $5.75**, including two named "Extra Value Meal": Chicken McGriddle Extra Value Meal, Chicken McMuffin Extra Value Meal, Sausage McMuffin McValue Meal and Sausage McGriddles McValue Meal. Other Extra Value Meals on the same page are $8.38 to $9.87. They may be McValue-priced items with an "Extra Value Meal" label, or a promotion. Confirm.
- The paste's "Breakfast Sandwiches" heading had no items under it, so the sandwiches came only from Featured Items and Most Ordered. That section still needs pasting.
- I grouped items under these categories: Breakfast Sandwiches (McMuffins, McGriddles, bagels), Breakfast Wraps & Burritos, Breakfast Extras (Hotcakes, Hash Brown) and Muffins & McPops. Featured Items and Most Ordered are promo rows, not real categories, so I sorted those items by name.
- "Pick Your Own 6" (muffins, McPops) needs a choice of which six. Add an options group once the flavours are known.
- Everything is still a hidden draft until confirmed.

## Second paste: McValue Snacks
Added **McValue Snacks**: five muffins (Fruit & Fibre, Chocolate Brownie, Blueberry, Cranberry Orange, Carrot) at 2.89 each and 2 Baked Apple Pies at 2.52. The Cranberry Orange Muffin carries "Now contains soy" as its description, because allergen wording should reach customers. The Breakfast Burrito (3.67) appeared again under McValue Snacks with the same price as before, which confirms it; it stays in Breakfast Wraps & Burritos only, so it is not listed twice. The file also still has my guessed "Apple Pie" at $0.00; delete it if the restaurant only sells the 2 Baked Apple Pies.
- The "McValue Meals" heading in the paste had no items under it, so that section is still missing. Four items at $5.75 elsewhere in the file (two labelled Extra Value Meal) probably belong there.
- "Pick Your Own 6 Baked Muffins" cannot be set up properly yet. The flavours are now known, but choosing six with repeats (for example three Blueberry and three Carrot) needs a quantity per choice, which the options feature does not have.

## Third paste: Hot Drinks
Added **Hot Drinks**: Americano 2.97, Espresso 1.71, Double Espresso 2.40, Long Espresso 2.40, Premium Roast Coffee 1.15 and Premium Roast Decaf Coffee 1.15. I removed my guessed "Hot Coffee (Medium)" because the real coffee items replace it.
- DoorDash shows one price per drink, which is probably the **smallest size**. Coffee usually comes in sizes at different prices. Until the sizes and their extra cost are known, publishing these would charge the small price for any size. Find out the sizes and add a "Choose your size" option with the price difference.
- The "Happy Meals" and "Hotcakes & Snacks & Sides" headings came through with no items, so those sections are still missing.

## Fourth paste: Cold Drinks
Added **Cold Drinks**: Fruitopia Orange 1.94, Red Bull Energy Drink 4.99, Red Bull Zero Energy Drink 4.99, 1% Milk Bottle 2.29, Red Bull Dragonberry Energizer 6.19 and Red Bull Tropicberry Energizer 6.19. My guessed drinks (Soft Drink in three sizes, Iced Tea, Orange Juice, Chocolate Milk, Bottled Water, Iced Coffee) now sit in the same category at $0.00; delete any the restaurant does not sell. Fountain drinks almost certainly come in sizes, so those need sizes and prices. The "New McCafé Drinks" heading came through empty.

## What the delivery apps showed, and why it is not enough
- For the Manitoba Ave. store, **DoorDash and Uber Eats agree** on the prices I could read (for example 10 Chicken McNuggets $11.19 and Big Mac Extra Value Meal $14.19).
- **The two locations differ.** Skip's page for 172 Main Street showed 10 Chicken McNuggets at $10.89 and Happy Meal 4 McNuggets at $6.79, against $11.19 and $6.69 at Manitoba Ave. So do not copy one location's prices to the other without checking.
- One Uber Eats page showed prices about 4% lower than the others (a Big Mac at $7.46 instead of $7.79), which looks like a discounted or membership view. **Seven items were only seen at those lower prices, so I left them at $0.00** rather than risk an underprice: Quarter Pounder with Cheese (saw 9.42), McChicken (6.89), Quarter Pounder with Cheese Extra Value Meal (15.17), McChicken Extra Value Meal (11.49), McDouble McValue Meal (5.75), Value Bundle Meal (26.32), and the Cadbury Creme Egg McFlurry (6.31). Expect the real prices to be a little higher.
- These are delivery-app prices, which may include markups over in-store prices.

## Prices in the CSV (53 items; everything else is $0.00 and must be entered)
Manitoba Ave. (DoorDash and Uber Eats): Big Mac 7.79, Double Big Mac 10.39, Big Mac (No Meat) 6.29, Big Mac Extra Value Meal 14.19, Double Big Mac Extra Value Meal 16.59, Big Mac (No Meat) Extra Value Meal 12.39, 10 McNuggets Extra Value Meal 17.39, 6 Chicken McNuggets 7.79, 10 Chicken McNuggets 11.19, 20 Chicken McNuggets 19.39, 40 Chicken McNuggets 23.69, 20 Chicken McNuggets Meal 24.49, Family Bundle 25.79, Happy Meal 4 McNuggets 6.69 (mini or small fries), Regular Oreo and Smarties McFlurry 5.89.
172 Main Street (Skip) only: Late Night Bundle 34.79 and Who-Hash Bites 5.89 (possibly limited-time).

## Serving hours in the file
- Burgers, meals, McNuggets and bundles: **11:00-21:30**, from the DoorDash "Lunch & Dinner Menu" hours. Sides, drinks, desserts and Happy Meals have no limit.
- Breakfast items: **06:00-11:00**. The start is a guess and the end follows the lunch start. Get the real times from the franchisee.
- Hours here are the same every day. If weekends differ, adjust them per item.

## What I could not confirm
- That every item is sold at both locations right now (the list is the standard range plus items seen in the Selkirk listings; remove anything not sold).
- Sizes, upgrade prices and paid extras (see the options file).
- Whether McDonald's corporate allows or requires particular delivery prices. The franchisee has to answer that.

## Getting the full menu (the quickest way to finish)
Open the DoorDash link in your own browser. Either copy the menu text (select the page, copy, paste it to me) or send screenshots of each section. I will turn it into the CSV with the exact item names and prices shown. Those would still be DoorDash prices, so the franchisee still confirms them against the in-store menu. A POS export from the franchisee is better.

## Item options file (`mcdonalds_selkirk_options.csv`)
- **Make it your way** (choose any): No pickles, No onions, No cheese, No lettuce, No sauce, No ketchup, No mustard. For burgers and sandwiches, Extra Value Meals and McValue Meals.
- **Choose your drink** (choose one, required): Coca-Cola, Diet Coke, Sprite, Fanta Orange, at no extra charge. For meals, the 20 McNuggets Meal and the breakfast meals.
- **Dipping sauce** (choose up to one): Sweet 'N Sour, Honey Mustard, Tangy BBQ. For McNuggets and the McNuggets meals.

These choice names are examples from the standard range, not confirmed for these restaurants. **Not included:** size upgrades, paid extras and drink surcharges, because I have no prices. They are added as lines in the same format, for example `Choose your size,1,1,Large,0.90,Extra Value Meals`.
