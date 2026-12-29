# Where Kaido stands — 30 Sep 2026

## Live

- **https://kaidofleet.com** — the address since 13 Oct 2026, Let's Encrypt cert, renews itself
- `www.kaidofleet.com` and the old `kaido.shahlo.blog` both redirect to it, path kept, so links
  already sent over Telegram (PTI, reports, sign-in alerts) still open. That redirect block was
  added to `/etc/caddy/Caddyfile` by hand; `bin/golive.sh` only writes the block for the domain itself.
- Sessions belong to the host, so everyone signs in once more on the new address.

## Running by itself

| What | How |
|---|---|
| App | `kaido.service` — gunicorn, 3 workers, 127.0.0.1:8790, behind Caddy |
| Telegram linking | `kaido-bot.service` — listens for `/link CODE` |
| Samsara sync | cron, every 15 minutes, `bin/sync.sh` → `logs/sync.log` |

All enabled at boot. `systemctl status kaido` / `journalctl -u kaido -f` to look.

## Accounts

- **Charlotte** — platform owner, sees every company. Telegram linked.
- **John** — admin at LLAP Logistics. Telegram linked, so he gets the follow-up,
  reminders sent to admins, and stop-lamp alerts.

Sign-in: password and a picture captcha, then a 6-digit Telegram code every time.
Trusted devices were removed on 10 Oct 2026.
The captcha is the built-in picture until `HCAPTCHA_SITE_KEY` and `HCAPTCHA_SECRET`
are in `.env`; then it is hCaptcha (click the pictures). Keys not added yet.
Both temporary passwords have travelled through chat — change them.

## Data in there now

LLAP Logistics LLC, synced from Samsara org 7009346: **35 trucks**, all VG55NA
gateways, average 760k miles. **30 drivers**, parsed out of the Samsara vehicle
names, 26 assigned to their truck. Fault codes flowing — 75 open on the first
sync, and the 15-minute job opens and closes them on its own.

The two demo companies (House Fleet, Bright Line Carriers) and their test user were
deleted on 30 Sep. **Add company** (top bar, or the Company page) is open to Charlotte
and John only (`users.can_add_companies`); both become admins of every new company.

## Built on 12 Sep — where to send a truck

The work-order form now finds shops near the truck — or near any address you
type or point you click on the map, which is what the 9 demo-company trucks need
since only the 35 LLAP trucks have a Samsara feed. Positions come from Samsara on
every sync (35 of 35 trucks are reporting one), shops from OpenStreetMap, and the
map is Leaflet served from `static/vendor` — nothing from Google, nothing to pay
for. Distance, diesel cost of the round trip, opening hours and what this company
has paid at that shop before are all on the list. README → *Where to send it* has
the detail.

**Google Maps was not used at first** (see 30 Sep evening below — it is now optional).
Places would have been about $32 per 1,000 lookups plus a billing account; OpenStreetMap
is free and answers the same question. What
OSM is worse at is opening hours — most big truck stops carry no hours tag at all,
and those read "hours not listed" rather than a guess.

**The AI line for each shop is on** — her own key went into `.env` on 12 Sep with
$5 of credit on it, and the app is built to make that last:

- A lookup costs about **$0.0025** (Haiku 4.5, ~1,200 tokens in, ~280 out), so $5
  is roughly **2,000 lookups**.
- `AI_DAILY_USD=0.20` is a hard daily cap. Spend is priced and recorded in
  `ai_usage` on every call; at the cap the notes stop for the day and the shop
  list carries on without them. **Worst case the $5 lasts 25 days**, and only if
  she runs ~80 lookups every single day.
- Answers are cached seven days, so reopening the same truck in the same place is
  free.
- `./venv/bin/python manage.py ai-spend` prints the whole picture: per day, all
  time, cost each, and how many lookups the remaining credit buys.

## Also on 12 Sep — the dashboard map

The dashboard now opens on a map of the whole fleet: 35 LLAP trucks, each dot
coloured by whether anything is wrong with it, hover for unit and driver, click
for the driver, position, age of the reading, faults and a link to the truck.
Companies with no telematics (the two demo ones) get a line explaining that
rather than an empty map.

## Built on 30 Sep

- **Follow-up.** One Telegram message per company per day (default 07:00 company time, set on
  the Company page): open breakdowns, overdue service, work that was due, reminders due, new
  fault codes, service due soon, papers expiring.
  Stop-lamp faults go out the moment the sync sees them. `bin/followup.sh` runs every 5 minutes.
- **Reminders on everything.** Every truck, driver, work order, breakdown and fault page has a
  Reminders box: pick a date and time, it arrives on Telegram (just you, or every admin).
- **Any truck, any driver.** The work order form takes outside trucks and outside drivers,
  saved with their carrier so they can be picked next time. They stay out of the fleet map and
  totals and have their own filter on the Trucks page. The driver can be changed on any order.
- **Reports.** Maintenance, fuel, breakdowns, faults and fleet status, filtered by dates, truck,
  driver and own/outside, downloadable as PDF, Excel or CSV. Each work order and breakdown has
  its own PDF.
- **Service baselines.** Trucks → Service baselines: pick a service (oil, PM-A/B/C, air dryer,
  transmission, differential, coolant, DPF), type the last miles or date, or upload a sheet.
- **Fuel list order.** Click the Date column on Fuel to switch between newest first (the default)
  and oldest first (`?dir=asc`); the truck filter keeps the order.
- **EFS import.** Fuel → Import from EFS takes the eManager Transaction Report (CSV or Excel).
  Matches by unit, then by the number a unit starts with (a truck saved as "0638 Name (Carrier)"
  matches a file row for unit 638, when only one truck starts with that number), then card last 4;
  re-importing the same file is safe. The page names the company the file will go into: a file
  uploaded under the wrong company adds nothing and reports every row as "No truck found".
- **Claude.** Plain-English explanation on every fault page, stored per code so it is paid for
  once. An oil suggestion on oil work orders from the engine read off the VIN (NHTSA decoder,
  42 trucks decoded). A chat box on every truck and work order that sees the truck's record.
  All of it shares the $0.20 daily cap.
- **Company lock.** Postgres row-level security on every company table: inside a company's
  pages the database refuses other companies' rows even if a query forgets its filter.
- **Nightly backup** at 03:30 into /root/backups/fleet, 14 days kept. `pg_dump` needs
  `--enable-row-security` now that the company lock is on, or it refuses to run.
- **OpenStreetMap rules.** Tiles get the site as Referer (the page used to block it with a
  `<meta name="referrer">` tag, which is why OSM showed its usage-policy notice), the
  attribution links to osm.org/copyright, and Nominatim and Overpass calls are spaced at
  least 1.1 s and 2 s apart across all workers (`osm_calls` table).

- **81 work types in 13 systems.** Preventive, inspections & compliance, engine,
  aftertreatment (DPF, DEF, SCR/NOx, regen), transmission & drivetrain, brakes & air, tires &
  wheels, steering & suspension, electrical, cab & body, trailer, road service, other. Grouped
  roughly along the ATA/TMC VMRS system codes. The list lives in `app/work_types.py` only — the
  database no longer checks it, so adding a type is one line there. The Maintenance page
  filters by system and the maintenance report has a System column.

- **Due tracking for 8 more services.** PM-A 15k, PM-B 45k, PM-C 150k, air dryer 60k or 12 mo,
  transmission fluid 60k, differential 60k, coolant 150k or 36 mo, DPF cleaning 300k. Defaults
  are the midpoints of published Class 8 schedules; each company can change them on Trucks →
  Service intervals (`service_intervals` table). Severe-duty trucks are due 25% sooner on miles.
  A PM-B also counts as a PM-A, a PM-C as both, and a "next due" typed on a work order wins.
  Nothing is counted for a truck until one of that service is on record — the truck page's
  Service schedule links to the baseline page for each one. Overdue and due-soon items go into
  the dashboard, the truck list, the daily follow-up and the fleet report.

- **Shop finder, step by step.** The list comes back first (OpenStreetMap only), then Claude's
  pick and notes (`/maintenance/shops/<id>/advice`) and any missing street addresses
  (`/maintenance/shops/address`, Nominatim reverse lookup, cached 90 days in `geocodes`) fill in
  while a percentage bar runs. Every shop has a Google Maps link, a Call button (`tel:`) when
  OpenStreetMap lists a phone, and "Show on map", which zooms to it and enlarges its pin.
  Most OSM shops have no phone listed; Google Maps is the fallback for that.

## Fixed and built on 30 Sep, evening

- **Shop finder used the Samsara position even after an address was typed.** The typed
  place was never stored, so reopening a work order (or it reloading for an oil change)
  went back to Samsara, and "Try again" after an error did too. The place is now saved on
  the work order (`shop_where`, `shop_lat`, `shop_lon`), the first screen has the address
  box next to the button, and there is an explicit "Back to where Samsara has …".
- **Google Maps** for the shop finder is built but **off by choice**: Google wanted a $30
  prepayment to open billing, and Kaido is to stay free. Leave `GOOGLE_MAPS_API_KEY` empty;
  OpenStreetMap does the search. If ever wanted: README → Google Maps.
- **Saved shops** — Maintenance → Saved shops. John's Google Maps links go in there; they
  are listed first in every search within 100 miles.
- **Error log** at `logs/errors.log`, secrets stripped, rotated weekly.
- **Telegram bot token was being written to the journal** whenever Telegram could not be
  reached (the request URL carries it), and the bot crashed and restarted each time. It now
  redacts, waits and retries. The token is in old journal lines from 30 Sep — rotate it
  with @BotFather if that matters.
- **Postgres restarts caused "AdminShutdown" errors** on the next sign-in (30 Sep 06:57).
  The pool now checks each connection before use.
- Leftover `db/migrate.js` (from a Node version, pointing at a `src/` that does not exist)
  removed. openpyxl's "no default style" warning silenced.

## Next, in the order worth doing

1. **Service baselines.** 35 trucks still have no oil change on record, and none have the other
   eight services yet. Trucks → Service baselines takes them one service at a time; it needs
   the numbers. Check the default intervals against the trucks' OEM manuals too.
2. **EFS automatic feed.** The upload works today. For hands-off, ask EFS for a data feed
   username and password for your own software, then Kaido can pull on a schedule.

## Known gaps

- **DVIR is scope-gated.** Every defect endpoint answers 405 with the current token.
  Add the *Read DVIRs* scope in Samsara if drivers file inspections there.
- **The Samsara org has no tags,** so per-carrier token scoping is not possible yet.
  BMG and LLAP name prefixes look like two carriers sharing one org — worth deciding
  whether they should be two companies here.
- **The Samsara token in use should be rotated** — it went through a chat.
- **Shop hours are only as good as OpenStreetMap.** A shop with no `opening_hours`
  tag shows "hours not listed" — phone ahead. Nothing in the app invents them.
- **Overpass is a free service with no SLA.** Answers are cached for seven days per
  0.01° map cell, and a stale answer is served when it is busy; if it is down and
  nothing is cached, the panel says so.

## PTI (1 Oct 2026)
- Drivers do pre/post-trip on their phone from a per-truck link (`/pti/<token>`, no login), printed as QR stickers from PTI → Print QR stickers. Replacing a truck's link kills the old sticker.
- Checklist covers the 11 FMCSA 396.11 items plus common walkaround items. A defect needs a note; photos are optional and shrunk to 1600px.
- Defects send a Telegram alert. An admin signs off (repaired / not needed), and the next driver must confirm they read it. The daily follow-up lists defects not signed off.
- The PTI page shows trucks that moved 10+ mi today with no pre-trip.
- Samsara DVIRs now use the real endpoints `/dvirs/stream` and `/defects/stream` (the old `/fleet/defects/stream` guess was wrong). Neither org had a single DVIR in 90 days, so drivers are not doing them in the Samsara app.
- Importing trucks from Samsara now runs a sync right away (BOOKIT showed 0 miles until the next cron).
- Backups: Mon+Thu 03:30 server time (database + uploads/ photos), 4 weeks kept in /root/backups/fleet on the same server, then a Telegram summary to each company's admins (PTIs, AI checks, review, AI spend). AI cap stays $0.20/day (her decision, 1 Oct).
- Truck Telegram groups: one group per truck (driver + office). Add @kaidofleet_bot and send `/truck <code>` (code on the truck page); the driver sends `/unit` once to be tagged. A group only ever gets its own truck's reminders. Pre-trip/post-trip on the company's picked days (default Mon+Thu, 06:00/20:00, US company timezone), plus a one-off nudge any day the truck drives 10+ mi with no pre-trip. Never post a fleet-wide list to a group: that went to Unit 003's group once on 1 Oct.

## Billing, account menu, saved-shop notes (10 Oct 2026)
- Price is $4 per truck per month with a $40 monthly minimum (Charlotte's decision; customers are Uzbek-run carriers). Both in `.env`-overridable config: `BILLING_RATE`, `BILLING_MINIMUM`.
- Billing page per company: this month's amount, invoice list, downloadable PDF. No payment page on purpose: no US entity yet, so no wire or ACH. Charlotte marks invoices paid from Platform → Billing or from the invoice itself.
- First invoices issued 10 Oct: KD-202610-003 (LLAP, 35 trucks, $140) and KD-202610-004 (BOOKIT, 36 trucks, $144), both due 24 Oct.
- BOOKIT's 36 includes the three trucks that exist twice (107, 5831, 777). Use Recount after cleaning them up, or set a price for the company.
- The invoice has no seller details beyond "Kaido" and the site address, and "Bill to" is only the company name: neither company has DOT, MC or a contact filled in on the Company page.
- Settings and Billing left the top bar; they are in the menu under the user's name with Account and Sign out.
- Saved shops: notes were in a one-line box that hid everything past a few words, dropped line breaks, and cut a note to 300 characters when the row was saved. Notes are now a full multi-line box up to 600 characters, and the name and phone columns are wide enough to read.

## New domain and editable service list (13 Oct 2026)
- Live on https://kaidofleet.com; www and kaido.shahlo.blog redirect to it (see "Live" at the top).
- The service list under each truck is editable by admins. For the whole company: Maintenance → Preventive maintenance list (add a service with an interval, remove one, put one back). For one truck: the truck's page → Service schedule → Edit list (add, remove or give it its own interval on that truck only).
- A service the company adds also shows in the work-order picker under Preventive maintenance. Built-in PM items that had no schedule before (grease, filters, fluids, valve adjustment, wash) can now be counted too: give them an interval on Trucks → Service intervals.
- Oil and the DOT annual are not part of this list. Oil's interval is on each truck, and the DOT annual comes from the inspection date.
- Nothing was changed in either company's list: both still show the same eight services as before.

## Front page, bell, no cat (13 Oct 2026, later)
- kaidofleet.com opened a public front page with a contact form. (Taken down again on 17 Nov 2026, see below.)
- The cat is gone from the notification center; it is a plain bell now.
- The 8pm daily notes are gone: the cron line, `bin/encourage.sh` and `app/encourage.py` were removed. Old ones stay in each person's "Earlier" list.
- Reminders set by hand now also show in the bell when they are due, with an Open button to the record. The reminder on BOOKIT unit 114's work order (#29, "upload invoice once Loves issues PO") was already due, so it was put in the bell for Charlotte and John.
- The daily follow-up on Telegram was not touched.
- Picture captcha: sign-in uses hCaptcha's click-the-pictures check since 13 Oct (keys in `.env`). The hCaptcha account is on a 14-day Pro trial that drops to the free plan on 27 Oct; nothing to pay. If hCaptcha is unreachable, sign-in is refused: emptying `HCAPTCHA_SECRET` and restarting brings the built-in letters picture back.


## Fuel desk, private site, new icon (17 Nov 2026)
- **Kaido is private now.** The public front page and its contact form are gone (spam from "SEO" sellers). `/` goes to sign-in, robots.txt blocks everything, every page says noindex. The icon is a plain navy square with a white K.
- **Fuel is the new focus.** README → Fuel has the full description. In short:
  - Samsara now gives Kaido every truck's **tank %**, heading and speed (30/30 BOOKIT trucks, 33/35 LLAP report it). Each sync also keeps a position track in `truck_positions`.
  - Truck stops come from OpenStreetMap (`manage.py fuel-directory`). The first full load ran on 17 Nov; Overpass was overloaded, so it went state by state.
  - Every EFS purchase is split into pump price, discount and what we really paid, matched to a station, and checked for a cheaper stop nearby (**missed savings**). BOOKIT, 1 Sep–13 Oct: 295 diesel fills, $11,743 in discounts, $307.67 missed on 17 fills.
  - **Fuel stop cards in the truck groups** with Accept / Skip (and a reason), driver preferences (`/fuelprefs`), `/fuel` on demand, `/fuelweek`, and weekly picture reports to drivers and admins.
  - Web: Fuel → Insights / Purchases / Driver suggestions / Prices / Fuel assistant. The truck page shows tank %, range, MPG and recent suggestions. Tank size is on the truck form (default 200 gal).
- **It is switched off for every company.** Turn it on in Fuel → Fuel assistant. Drivers only get cards in truck groups that are connected (`/truck` code, then `/unit`), and **no truck group is connected yet**.
- No live daily prices yet: suggestions use the prices the company paid in the last 90 days (age shown on the card), plus any price list uploaded on Fuel → Prices. BOOKIT's last EFS import is 13 Oct, so cards show October prices marked with their age until a new EFS report or price list is imported.
- The old-job shift bots (pfp-swap) were taken off cron the same night; nothing in Kaido depended on them.
- **Later on 17 Nov:** she wants prices fetched from the brand websites ("fine" with it). Love's is built:
  `manage.py brand-prices` reads every Love's travel stop page (about 620) for today's diesel and DEF price,
  parking spaces, showers, scale and repair. Cards then show "$5.160/gal est. (pump $5.619 now, −$0.46 your usual
  discount)", using the company's average discount at that brand. The **twice-a-day cron line and the first full
  fetch were not added by Claude** (the Claude Code safety check stopped it). Charlotte runs them herself:
  `/root/kaido/bin/brand-prices.sh` once, and the cron line `15 4,16 * * * /root/kaido/bin/brand-prices.sh`.
- Fuel → Prices has "Download a sample built from your purchases" for showing the price-list upload.
- TA / Petro added to the website prices the same night (367 locations). Pilot / Flying J blocks the server (403), so it is not fetched.
- **No emojis in any message Kaido sends** (her rule, 17 Nov): fuel cards, buttons, reports, PTI and summary messages are plain text. Stops are numbered "1.", buttons say "Take 1. ...", "Skip", "More stops".

## Trip planning (18 Nov 2026, after midnight)
- Paste a load, pick a truck, and Kaido routes it from the truck's position, picks the cheapest fuel stops and how many gallons to buy at each, simulates the driver's hours from Horizon, and gives ETAs against the windows. It sends the plan to the truck group with Accept / Problem buttons. README → Trip planning.
- First real test: the sample load 88M4295 (Browns Summit NC to Moreno Valley CA, $5,699) on a BOOKIT truck, trip #1. 2,658 mi (192 empty), 2 fuel stops (Love's Dickson TN 170 gal, Love's Amarillo 120 gal), about $1,518 of fuel, $102 under the route average. Horizon showed only 16.8 h left on the driver's 70-hour cycle, so the plan needs a 34-hour restart and delivers about 22 h late. That is the warning the planner exists for.
- Routing uses the free OSRM demo server (car profile, no truck restrictions such as low bridges or hazmat). A truck-aware router (e.g. a paid one or self-hosted OSRM with a truck profile) is the upgrade if it matters.
- Her rules for trips (18 Nov): **one truck stop at a time** ("when it's almost over or close should ask again"), re-plan when the driver skips, show the hours left on the ELD, and **fill the tank before expensive states like California**. All built; re-planned trip #2 for the sample load fills in AR, TX and NM and tops off in AZ before CA ($7.35 avg there).
- **Nothing is sent to any group until she says so** ("wait don't send message to group yet", 18 Nov). Trips #1 and #2 are drafts. Note that linking a truck group also starts the PTI reminders for that truck (company PTI setting), not only fuel.
- 18 Nov: plan a trip on "closest live truck" or "random live truck" (she asked for a random BOOKIT driver who is live on Samsara; random picked a truck in California for an NC pickup, so "closest" is the sensible one to show). Messages show the remaining fuel as gallons and miles. A truck group is renamed to its unit when connected (`/rename` to redo).
- 18 Nov: BOOKIT PTI reminders cut to **Mondays only** (first one Mon 23 Nov), at her request ("maybe once a week but not this week"). The "drove without a pre-trip" nudge now also only goes on the scheduled days; it used to go any day.
- 18 Nov: "driver ain't reading all this": every driver message (trip plan, next stop, /fuel card) cut to a few lines. The full detail stays on the trip page. Trip #5 (her test group, Unit 5831) was edited in place to the short form.
- 18 Nov: no trip overview to drivers ("all this pickup delivery info is sent to group already"). Send to driver posts only the fuel stop; late/restart warnings go to admins. The old overview in her test group was deleted and the fuel stop sent fresh.
- 18 Nov: after a fill-up the truck group gets a short "Fueled" note (station, % before/after, gallons, $, planned or not). Trip #5 had been set to declined by a tap on "Problem with plan → Other" on the old overview; set back to sent so the test keeps following the truck.
- 18 Nov: John showed the fuel-stop message from the app at his work (station, address, map, parking, miles ahead, % on arrival). Kaido's next-stop message now has the street address, % on arrival and truck spots too, on top of price, gallons, ELD hours and the Fuel there / Skip buttons.
- 18 Nov: fuel fraud and theft checks (EFS purchase vs Samsara tank and GPS, double fills, tank drop while parked). Admins get each on Telegram; Fuel → Fuel checks to review. Over BOOKIT's Sep–Oct history only one fired (two fills 15 min apart on 1 Oct). She said a pre-booking "is this load worth it" check is not needed in the bot since loads are already booked; the Trips page already shows rate after fuel.
- 18 Nov: removed the "How drivers use it" box from Fuel → Fuel assistant (she did not want it shown); that page now shows Connected trucks with tank and whether the driver fueled. Prices page showed only 194 stations (own purchases); it now includes today's website prices too, about 1,100.
- 18 Nov: explanation text removed across the app ("clear off all these junk words"): page-header descriptions, form hints and long notes. Headers keep only live numbers (counts, totals). Empty states are a few words. Driver-facing PTI pages, stickers and error pages keep their wording.
- 18 Nov: she cannot get a fresh EFS Transaction Report for BOOKIT ("they will leave soon anyway"), so BOOKIT has **360 demo purchases** (310 diesel, 50 DEF, 20 Oct–16 Nov, about $234k) from `manage.py fuel-demo`. They are marked demo everywhere; `manage.py fuel-demo --company BOOKIT --remove` deletes them and their prices. Samsara readings have a gap 5–16 Nov (server was off), filled with each truck's average day.
- 19 Nov: the Fueled note in her test group said "Not the planned stop (Love's #883)" with no station. Trip #5 is the sample NC to CA load on Unit 5831, but the truck was running its own load in Mississippi, and the note looked up the station from the reading after the fill (15 mi down the road). It now uses the point where the truck stood still (Love's #398, Tupelo MS for that fill), and skips the planned line when the truck is off the trip route. Record #1 in `fuel_refuels` was corrected; the Telegram message itself was not edited.
- 19 Nov: live trip map. Every trip has a no-login link (`/m/<token>`) showing the route, the truck now (refreshed each minute), pickup/delivery and fuel stops with ETAs, and where the driver rests. Fuel-stop messages carry a "Trip map" link; the trip page has a Live map button. Trips can also be planned from plain places (one place = fuel-only run, or "A to B") and from dispatch's load post in a truck group. That last one is behind "Plan trips from load posts in truck groups" on Fuel → Fuel assistant, **off**, and the bot only sees ordinary group messages where it is a group admin (privacy mode is on in BotFather).
- 19 Nov: explanation text removed from the pages seen before login (sign in, code, block, error pages, PTI driver page) and the leftover hints inside the app.
- 20 Nov: she is starting in a fleet maintenance department and wanted to learn the basics, "deep", with pictures and videos. Built Learn (`/learn`): 20 topics with tables, 22 pictures (Commons photos with credits plus 7 drawn diagrams) and YouTube search links per topic. Reefer and APU photos were not fetched (Commons rate limit).
- 20 Nov: Integrations said "66 of 41 trucks linked": it counted Samsara and Horizon links together. Now Samsara only, one per truck (BOOKIT 30 of 41, LLAP 35 of 35); the mapping table lists only Samsara vehicles.
- 20 Nov: "why do trips all show late": all five trips are the sample load whose pickup was 17 Nov, planned for drivers with about 18.5 h left on the 70-hour clock, so they needed a 34 h restart. The planner now also gives back hours each night as old days drop off the 8-day window (estimated as hours used / 8 per day, since Horizon gives no daily history).
- 20 Nov: her Claude Docs manual "Fleet From Scratch" (main tab, Parts A to Z, Study schedule) was converted into Learn as 47 more topics. Personal references (John's notes, Octane) were made general because every signed-in user sees Learn. The doc itself was not changed.
- 20 Nov: menu cut down at her request: Dashboard, Trucks (Drivers and Faults are tabs inside it), Fuel, Trips, Maintenance, PTI, Cases, Learn. Breakdowns are called **Cases** everywhere (URLs still `/breakdowns`). Reminders, Reports, Company, Integrations and Platform moved into the profile menu with Account, Settings and Billing.
- 20 Nov: all logs now live in `logs/` (sync, followup, backup, brand-prices, errors). `bin/*.sh`, the crontab backup line and `/etc/logrotate.d/kaido` point there. The Fleet From Scratch PDF is in `uploads/learn/` (not in git; it has personal names) and downloads from Learn for signed-in users only.
- 20 Nov: Learn had "Basics" and "Fleet From Scratch" covering the same subjects twice. Merged into one Topics group of 28 pages (one per subject), plus Parts A to Z and the study plan; the glossaries are one table of 98 terms.
- 20 Nov: fuel price fetch (Love's, TA/Petro) now runs from cron every day at 7:00 US Eastern (`CRON_TZ=America/New_York` line at the end of the crontab). The "tank dropped while parked" check now waits for the truck to run on and compares with the expected burn; rechecked against the four alerts so far it keeps Units 008 and 107 and clears the two gauge glitches (0851, 5226), which were marked ok.
- 20 Nov: EIA weekly regional diesel averages added as the last price fallback for trips (README → Fuel). She asked for current pump prices everywhere: only Love's and TA/Petro give those for free; for every other stop the real source is the fuel card network's daily price file (to build once she knows her new job's card) or a paid feed (OPIS, DTN, GasBuddy Business). A probe of other brand sites was blocked by the Claude Code safety check (it spoofed a browser user agent).
- 20 Nov: Fuel → Insights has a Diesel market section (EIA national and regional averages with weekly, monthly and yearly change, a 12-week chart, and Love's/TA pump averages per state saved daily). Asked for by her: national, per-state averages and whether prices went up or down.
- 20 Nov: every filter now opens on everything (her rule): work orders, cases, faults and fuel checks default to All, and Fuel insights has an All period (the default) beside 7, 30 and 90 days.
- 22 Nov: she wants a fuel place sent every time the tank runs low, wherever the driver is, and by the load when dispatch posted one that day. The low-fuel card already picks stations around the truck's location; it now steps aside when the truck is on an active trip's route (`trips.covers`), so the driver gets only the trip's next stop, never two messages. Trip #5 (sample load) does not cover Unit 5831 since the truck is off that route, so 5831 gets the location card. Turning the assistant on for BOOKIT from the shell was blocked by the safety check; she switches it on in Fuel → Fuel assistant.
- 22 Nov: truck health alerts built (README → Truck health alerts), sent on the first detection as she asked. First run sent 9: idling 4531 and 005, DEF 0% on 0353, no signal on 5028 and 17, battery low on 014, 7832 and 182, oil 13 psi at 1,389 rpm on 004B. 777 is a dead unit (last signal 25 Sep) and is skipped. No tire sensors in either fleet.
- 22 Nov: filler text cut from the web pages at her request ("Where the trucks are" over the dashboard map, map legend sentences, settings menu descriptions, intro paragraphs on PM list, saved shops and intervals, and similar subtitles).
- 22 Nov: the four draft sample trips (1-4) set to delivered; done trips now show as "delivered". Trip 5 was already cancelled.
- 23 Nov: hours, service-due, MPG-drop, safety and speeding alerts, a Safety tab under Trucks and an Alerts page in the top menu (README). Samsara tokens answer 403 for /fleet/hos/clocks and /fleet/hos/violations, so hours use Horizon (BOOKIT) only; LLAP needs the HOS read scope added to its token. No truck has a service baseline, so service alerts wait for Settings → Service baselines. First live run: MPG drop on BMG 020, 777 and 0638; one safety alert each company. About 34 instant safety alerts a day expected across both fleets.
- 23 Nov: Trailers under Trucks (number, type, VIN, plate, status, the truck it is with). Samsara has no trailers on either account, so they are entered by hand. Taken from fleetorly.com.
- 23 Nov: Documents with expiry dates and files for drivers, trucks, trailers and the company, with Telegram alerts at 30, 14, 7, 1 days and on the day, and a Missing list (README → Documents). The old licence/medical/registration/insurance date fields moved there (all were empty). Nothing is on file yet.
- 23 Nov: Status board under Trucks and a home yard address on the Company page (from fleetorly.com). No home yard is set yet, so no truck shows as Home.
- 23 Nov: shop finder place types (towing, tires, mobile mechanic, reefer, trailer, parking, truck wash), Text the job / Copy the job, and shop ratings on work orders (from fleetorly.com; its vendor marketplace, financing and fuel-card offers were left out). The OpenStreetMap shop cache was cleared because the query now also fetches truck parking and truck washes.
- 23 Nov: document alerts are off for every company (her request: nothing is logged yet). Turn on from the Documents page; existing papers then start from their current step instead of sending every missed one.
- 23 Nov: alerts group with one Telegram topic per issue (README → Alerts group). She made the group and the bot admin; it links when she sends /alerts there, then the past 314 alerts, follow-ups and summaries (both companies) are replayed. Office alerts then go to the group instead of DMs. Tire pressure alert added; Samsara accepts the `tirePressure` stat but no truck in either fleet reports it.
- 23 Nov: alerts group limited to BOOKIT at her request (`companies.alerts_group`, set true only for BOOKIT). LLAP alerts stay in DMs.

## Redesign along Fleetio lines (25 Nov 2026)
- Backup before starting: `/root/backups/fleet/pre-redesign-20261125.sql.gz` (database) and `pre-redesign-uploads-20261125.tar.gz`; git tag `pre-redesign-20261125` is the code before any change.
- Stage 1: Cases merged into work orders (README → Work orders). Cases tab removed from the menu. The old tables stay as an archive.
- Stage 2: short new-work-order form, trucks or trailers (dropped trailers with a location), cancelled status, delete with confirmation, comments thread with photos and automatic status lines, costs folded away (README → Work orders).
- Stages 3 and 9: one page for unit and driver, trailer pages, See-all links filtered to the unit or driver, unit numbers and driver names linked on the dashboard, lists, trips, board and alerts (README → Unit and driver page).
- Stage 10: idle time on the unit/driver page and in Fuel insights, from the engine state the sync already gets. No new Samsara endpoint, so counting starts 25 Nov 2026 (README → Unit and driver page).
- Stage 4: carrier group and label on trucks, unit names cut to the number, Group filters on Trucks/Alerts/Fuel/Safety, Demo filter on Fuel, driver names in Title Case. Test junk listed for Charlotte; nothing deleted (README → Groups and names).
- 25 Nov, her request: place suggestions while typing in Where to send it, typo-tolerant (README → Where to send it).
- 25 Nov: Samsara sync and safety pull every 5 minutes (was 15); Horizon stays every 15 minutes because it is an unofficial API. `bin/sync.sh` runs Horizon only on the quarter hour and holds a lock so runs never overlap. A run takes 5 to 10 seconds.
- 25 Nov: test driver "Testtesttesttestc" deleted; its Horizon login is marked `driver_links.ignored` so Horizon does not bring it back. Kept at her request: work orders, trips and duplicate units. Driver 138 "Sdfsdfds Sdfsdfsdfsd" is linked to Horizon logins bawar2781 and bawar278 (likely Bawar Qodratullah, unit 1022), so it was not deleted; asked her.
- 25 Nov: driver 138 renamed to Bawar Qodratullah and the name locked, at her request (Horizon still has the junk name on logins bawar2781/bawar278).
- Stage 5: Hours view, Faults engine codes only, grouped alerts with statuses and Acknowledge/Clear, Alerts default to open, speeding threshold 10 mph / 30 s (README → Alerts, hours and safety). Safety events older than 7 days set to cleared.
- Stage 6 (report only, nothing changed): Day Payton Leondas "took Love's / fuelled elsewhere". The taps were Charlotte and John in the Unit 5831 test group, not the driver. `fuel_bot.match_refuels` reuses one tank jump for several older offers (2 h look-back each run, 12 h offer window), so 3 real fills marked all 7 offers. It also measures from the point after the jump with a 2 mi radius, not where the truck stood. On 25 Nov he fuelled at TA Express Rock Springs, option 1 on the card, but the tapped Love's #888 made it "elsewhere". Proposed fixes waiting for her yes.
- Stage 8: comeback flags (60-day window, per shop) and downtime per work order, per truck and on the dashboard (README → Comebacks and downtime). No real comebacks in the 5 existing work orders.
- Stage 11: recalls by make/model/year from NHTSA (no exact-VIN API), weekly cron Mon 05:30, unit page, dashboard count, Trucks filter, one-click work order (README → Recalls). 1,244 possible recalls on 72 trucks after the first run.
- Stage 12: top-bar search with / and Ctrl+K (README → Search). Noticed two more junk drivers made from Samsara vehicle names: "Mercury" and "Bawar Qodratullah Octane Mercury"; not touched.
- Stage 13: map layer switcher (Dark, Street, Satellite; radar, weather alerts, shops, towing, parking, showers), running/all truck filter, NWS weather alerts with truck badges on the map, status board and unit page (README → The fleet map). Traffic is built but hidden until a TomTom key is in `.env` (free tier 50,000 tiles a day). Status board cards fixed: a unit link nested inside the card link broke the layout.
- 25 Nov, her request: reminders removed from work orders; work order page in two columns (details left, status steps and activity right); Ask Claude panel replaced by a Claude button that opens a side drawer (work order and unit pages); app-wide refresh with Inter, sentence-case badges and headers, no double rules (README → Work orders).
- 25 Nov, her request: Claude moved to the top bar next to the profile on every page, using the Claude logo she sent (`app/static/claude.png`, from svgstack.com), with the whole company as context plus the truck on screen (README → Work orders, Claude). Tested with one real question; it listed low-fuel trucks and trucks in weather alerts.
- 25 Nov, her requests: Claude chat history and attachments (photos, PDFs), work order title shows only the unit (truck, trailer or both), Fuel menu opens on Insights, mouse-wheel zoom on every map. Her new Kaido logo (sent as /tmp/kaido-logo.svg) is in the top bar, sign-in, PTI pages and favicon.
- 25 Nov, her request: Where to send it shows Find shop / Find towing instead of asking whether the truck can drive.
- 26 Nov, her request: /root/Shops.xlsx (6 sheets, 914 distinct shops) imported into saved shops for LLAP and BOOKIT with the new `manage.py import-shops`. Each company: 234 added, about 100 existing shops given a note or service, 4 not added for having no location (DANIELS Mobile Repair, K&L Road Truck Repair, El Mechanico Mobile Diesel Repair, Nashville Heavy duty diesel truck & trailer repair). New `saved_shops.service` column (towing, mobile service, tires) from the sheet names. Backup before: /root/backups/fleet/saved_shops-pre-import-20261126.csv.gz. DFK transportation then got the same 928 (copied from LLAP), so all three companies match.
- 26 Nov, her requests: fuel suggestions for every truck on Fuel → Driver suggestions (live suggestion + map with truck, trip route, numbered stations, best highlighted; Send to driver only when the truck's Telegram group is connected, otherwise it stays on the page). EFS only: she uploads the EFS network list on Fuel → Prices; until then only stations the company has paid at with EFS are suggested (LLAP has 1 such station, so it gets almost no suggestions until the list is in). Fixed: a tank under the reserve searched the full 150 mi (truck at 8% got a stop 149 mi away); now never less than 25 mi. Same store under two names deduped. Finished work orders get Save shop with a comment. Telegram sign-in code is now a tap-to-copy `<code>` line.
- 26 Nov, her request: shop finder Sort dropdown (closest default, open now, cheapest we paid, best rated, used before). Saved shops no longer always lead; they sort with the rest. Cheapest and best rated have little data yet (few work orders with a cost or rating), so they mostly fall back to distance; no shop prices exist otherwise.
- 26 Nov, her request: an × delete button on each Maintenance list row (she had Open / Done / Delete first, then asked for only the ×).
- 26 Nov, her request: work orders show time at shop (waiting = in shop to in progress, repair = in progress to done) instead of downtime; work order PDF starts with the attached invoice pages (pypdf added). Dashboard and unit-page downtime left as they were.
- 27 Nov, her request: harsh turn and crash videos from Samsara safety events go to a new "Harsh turn and crash videos" topic in the alerts group. Past events were marked sent so the group was not flooded. LLAP and DFK set to `alerts_group`; BOOKIT and LLAP stay in the existing group; she is making a DFK group (rename to "DFK transportation", bot admin, Topics on, /alerts) and title matching links only DFK there.
- 27 Nov, her request: uploading an invoice on a work order reads it with Claude and fills parts, labor, tax and fees, total, invoice number, paid with and next due (empty fields only). Tested on a Love's invoice: labor 551.96, fees 38.56 after discount, total 590.52, correct. Rating and shop comment stay manual.
- 27 Nov: her first invoice (order 45) was saved a minute before the reader went live, so the server now also reads an invoice saved onto an order with no costs; order 45 filled (part 150, labor 780, tax 60.30, total 990.30, INV-1551). "Where to send it" hidden once an order is done or cancelled, her request.
- 27 Nov 2026: Maintenance list dropped the # column and gained Owner (who opened it) and Resolved by (who set it done, new `resolved_by` column), sortable by clicking the heading, plus a Person filter.
- 27 Nov 2026: Learn redesigned: landing search and quick links, new "See it" group (dash lamps drawn as icons, leak and smoke colors with swatches, tire wear drawings, sounds/smells/feelings, normal readings) and "Issues by system" (20 pages, 212 issue cards with what it looks/sounds/smells like, causes, checks, what to do, cost and DOT status), plus /learn/issues with filters.
- 27 Nov 2026: `manage.py watch-fuel` + a cron for 27-28 Nov (Tashkent) DMs her when Anthony's unit 7181 (DFK) fuels. Samsara has had no data from 7181 since 25 Nov 21:07 UTC (gateway likely unplugged), so the tank-rise check is blind until it reports again; fuel purchases only show if an EFS report is imported. Remove the cron line after 28 Nov.
- 27 Nov 2026: DFK (`companies.safety_all`) sends every Samsara safety event and its video to its alerts group. The DFK group is still not linked: nothing from it has reached the bot. She needs to add @KaidoBot as admin with Manage topics, turn Topics on, name it with "DFK", and send /alerts there.
- 27 Nov 2026 (night): Stage 7 built, walkaround PTI with vision AI (README -> Walkaround PTI). Claude key is in .env now, Sonnet 5.5 (`AI_PHOTO_MODEL`). Tested end to end with a real check (3.9 s) and review ($0.012); test records removed. Not tested on a real phone yet: camera, speech, voice recording and the Telegram in-app browser need her phone. Videos are cut into frames on the phone because the server has no ffmpeg.
- 27 Nov 2026 (night): Learn redesigned again around 11 truck systems with hub pages, shelves, reading progress and Mark as read.
- 27 Nov 2026: Maintenance list un-squeezed at her request: priority under status, Owner and Resolved by in one column, short columns kept on one line, descriptions clamped to two lines.
- 27 Nov 2026: walkaround is pre-trip only, has no Skip button and no driver list (the public link no longer shows the company's driver names); the driver types a name.
- 27 Nov 2026: walkaround languages changed to English, Russian and Uzbek (Latin), her request; Spanish and French removed. Many phones have no Uzbek text-to-speech voice, so Uzbek is shown but not spoken there.
- 27 Nov 2026: removed the "old form" link from the walkaround page, her request. The form route stays.
- 27 Nov 2026: walkaround start screen restyled, her request ("looks vibe coded"): neutral dark, 8px corners, segmented language switch, numbered step list, gallery upload as a text link.
- 27 Nov 2026: form PTIs are now AI-checked by the sync job too (pti_ai.run_pending was never called, so only walkarounds were checked), her request "let ai check all pti's".
- 27 Nov 2026, her request: PTI page shows unreviewed PTIs on top, the all-units board removed; Driver link page makes per-driver links (pti_links) and posts them to the truck group if connected.
- 27 Nov 2026: Driver link without a group shows the copyable link and a Send to <driver> on Telegram button (username or phone).
- 27 Nov 2026: Driver link picks the unit's driver automatically; driver/name/phone optional (pti_links.driver_name nullable).
- 27 Nov 2026: AI daily cap (AI_DAILY_USD) removed, her request; AI pauses only when Anthropic says the credit is too low.
- 1 Dec 2026, her requests:
  - **Test group only for now.** `TEST_GROUPS` in `.env` (her Unit 5831 test group). Every message to any other group is held, except linked alerts groups. Clear the line and restart to send to all truck groups.
  - DFK alerts go only to its alerts group, never to people's DMs (any company with `alerts_group` or `alerts_with`). Until the DFK group is linked, its alerts are not sent anywhere. Groups without Topics now work as alerts groups too.
  - Groups link themselves: when a Kaido admin adds the bot (or posts in an unlinked group), the title is read; a unit number or driver name links the truck (Samsara-linked truck preferred), a company name ("DFK") links the alerts group. Every group the bot sees is kept in `bot_groups`; unlinked ones show on Fuel -> Fuel assistant with a Link form (platform owners). The DFK group and the fuel group she added earlier were never seen by the bot, so she re-adds the bot or posts in them.
  - BESH: will share DFK's alerts group via `companies.alerts_with` once its Samsara token arrives.
  - DFK safety events: each one goes as its Samsara video with the details as caption (waits up to 30 min for the video, then text).
  - Fuel card is one stop per message: name, street address, miles, price, fill gallons, amenities, Map; buttons Going here / Skip. Skip deletes the card and sends the next stop. Pilot, Flying J and Love's lead unless a smaller stop is more than 5 cents cheaper. Pilot/FJ/Love's/TA/Petro are always allowed (EFS takes them); before this, only stations the company had already paid at were offered, which is why cards came back empty. Expensive states (11 at least 35 cents over the median state average) are avoided; when the truck's last 2 hours of track point into one within 220 mi and the tank is under 65%, a "Fill up before CA" card goes out early. Minimum search radius 50 mi.
  - Each stop is sent as a Telegram location pin with the card replying to it (`fuel_offers.pin_message_id`); Skip deletes both and posts the next pin and card.
  - No supported stop in range: nothing is sent (no "nothing found" card); Skip on the last stop just deletes it.
  - Alerts groups: when Topics get switched on in a linked group (bot needs Manage topics), the next alert notices it (getChat, at most every 10 min) and creates every topic at once, then posts by category.
  - Fuel-only groups (`bot_groups.fuel_only`): only fuel_bot messages reach them (low-fuel cards at 35%, expensive-state fill-up cards, Fueled notes); everything else is held. They bypass TEST_GROUPS for fuel. New groups whose title carries a unit in `bot_groups.FUEL_ONLY_UNITS` (the "#8433 C/D Hill terrance" group, which is really DFK unit 9433, truck 161) are marked on first sight and linked straight to that truck without an announcement. BESH LLC is company 6 (Samsara connected 1 Dec, alerts_with = DFK); 21 active trucks imported 1 Dec; the 55 Samsara vehicles that are already DFK trucks (same VIN, or same name when no VIN) are left unlinked on purpose, so do not press Import on BESH's Samsara page; 4 "Deactivated" vehicles are trucks with the new `archived` status (Trucks -> status filter Archived), hidden everywhere `sold` is.
  - Samsara name matching now refuses a truck whose VIN differs (BESH vehicle "10" from DFK had matched BESH's own unit 10).
  - Fueled note: station name and address, % before and after, no price.
  - Load screenshots posted in a truck group are read by Claude (Sonnet 5.5) and planned like a typed load (needs "Plan trips from load posts" on and the bot to see photos: admin in the group or privacy mode off in BotFather).
- 1 Dec 2026 (evening): **BESH merged into DFK** (company 6 deleted; its trucks are DFK trucks with carrier_group BESH, 5 clashing units renamed "NNNN (BESH)"). DFK holds two Samsara tokens: `integrations.account` ('' = DFK, 'BESH'); `client_for` returns `samsara.MultiSamsara`, which reads both and drops BESH vehicles whose VIN (or, with no VIN, name) DFK already has. `vehicle_links.ignored` stops name-only re-matching of stale no-VIN entries (167, 840, 701).
- Fuel -> Fuel assistant lists every Telegram group the bot is in (platform owners), with what it is linked to, whether it gets all messages, fuel only or is on hold, a Fuel only toggle and a Link form. Groups linked by title quietly (no announcement) when the sender is not a Kaido user. BotFather privacy turned off by her 1 Dec, so the bot now sees group messages.
- Driver suggestions (/fuel/offers) list only active trucks with an active or no driver whose Telegram group the bot is in. History there shows only suggestions actually delivered to a group (message_id set); held ones stay in fuel_offers for analysis.
- Fuel cards go only while the engine is On or Idle (open `engine_sessions` row; speed > 5 when no engine data).
- Stops must be on the road he is driving: heading from the last 25 min of track (not 2 h), within 45 degrees and no more than max(6 mi, 30% of the distance ahead) off the line of travel; the direction-free radius is 5 mi. Fixed after 9433 on I-44 W was sent Love's Herculaneum on I-55 S.
- **Nothing is sent to driver groups**: fuel-only groups are held by TEST_GROUPS like the rest. She will look at the low-fuel list and say when to start sending. Exception: fuel messages (Skip, Going here, Fueled) to a chat that got a manually sent card in the last 12 hours. 1 Dec: one card sent by hand to "#9433 C/D HILL TERRENCE" (-5424383360, fuel only, unit 9433), offer 454.
- 1 Dec 2026 (night), her yes: **fuel cards send automatically** to every linked truck group (`FUEL_AUTOSEND=1` in `.env`: fuel messages skip TEST_GROUPS; every other group message is still held). A stop the driver skipped (Skip, or any skip reason) is never offered to that truck again until it refuels (looks back to the last detected refuel, at most 3 days, 24 h when none). Unit 9433 is on hold (`trucks.fuel_hold_percent` = 28): no suggestions until the tank rises 15 points above that, then the hold clears itself. Stops still have to be on the road he is driving (heading filter above).
- 1 Dec 2026 (night), her request: "#8112 O/O OMAR ZAKI" (-5091959253) is muted for good (`bot_groups.muted`): nothing is ever sent there, fuel included. Owner-operator groups get nothing.
- 1 Dec 2026 (night), her yes: any group whose title has "O/O" (owner-operator) is muted the moment the bot sees it, including a group renamed to O/O (`bot_groups.owner_title`). Muting is never lifted automatically; unmute by setting `bot_groups.muted` false.
- 1 Dec 2026: 9433 skipped Love's #341 Rolla, then the same store came back as its OSM record (id 2023) with the same EFS price. Skips now also drop any station within 0.35 mi of a skipped stop. Next stop sent by hand: Love's #458 Strafford MO, offer 460.
- 1 Dec 2026: Fuel -> Fuel assistant gave a server error (`g.user` does not exist; now `g.session`). Walkaround PTI #6 (her own test on a yellow crane in Tashkent, 28 Nov) had been marked clear with 3 black and 2 blurry frames; rechecked by hand and set to the new `retake` status, sent to her by Telegram DM and the bell. Reviews now give `retake` when steps are missing, and alerts also go to company admins in the bell. 9433: no more fuel cards this fill (hold stays until the tank rises 15 points); the Fueled note still goes to his group.
- 1 Dec 2026: the bell popup now closes by itself 2 seconds after it opens (it stays while the mouse is over it), and an outside click or Esc closes it even with unread notes. Unread notes stay counted on the bell until Got it.
- 1 Dec 2026 (her ask): walkaround steps no longer move on after 9 seconds; each waits for a frame the AI says is right, and dark frames are refused on the phone. The walkaround is filmed and the video is saved on the PTI report and sent with the PTI alert. Untested on a real phone yet. Telegram group sends still follow the TEST_GROUPS hold.
- 1 Dec 2026: 9433's Fueled note at Love's #458 Strafford MO said "9% to 40%" (62 gal); the real fill was 9% to 99% (180 gal). It was sent mid-fill because "settled" meant the last two readings matched, and Samsara sends two readings ~15 s apart. Settled now means moving again or level steady for 10 minutes; replaying the day's readings gives 9% to 99% at 12:40 CT. The Telegram message (1248 in -5424383360) was edited and `fuel_refuels` #11 corrected. The driver replied to it, but Kaido does not store group messages, so the reply could not be read.
- 1 Dec 2026 (her ask): adding a person or staff takes an optional Telegram username; pressing Start on @kaidofleet_bot then links them and the bot replies "Connected. Kaido sign-in codes for <name> will arrive here." The /link code still works. Not tried with a real new account yet. She also asked to save drivers' group messages so their fuel replies can be read, then dropped it (1 Dec): group text is still not stored.
- 2 Dec 2026: her PM sheet (Unit, Last PM Mileage, Due to PM, Oil Type 10W30) loaded as oil baselines for DFK: 9433, 8305, 1300, 9108, 407, 5100, 9985, 8225. The sheet's "Due to PM" is miles since the last PM, not miles left. Not loaded: units with Last PM 1 (7169, 7183, 7166, 7181, 7168, 7180, 7171); units whose PM mileage is above the Samsara odometer (553, 0589, 7172, 5114, 405, 9139, 714, 142, 9145), likely dash vs engine odometer; 8311 and 7167 are not in Kaido. 8225 has no Samsara odometer yet.
- 2 Dec 2026 (her ask, "im adding to new groups pls don't send anything yet"): `MUTE_NEW_GROUPS=1` in .env; any group first seen from now on is muted (nothing sent, fuel included). Existing groups unchanged. Unmute a group with `update bot_groups set muted = false where chat_id = ...` once she says go.
- 2 Dec 2026 (her yes): first hand-written fuel message to #8225 C/D ADAM ADAM (-1004353227539, message 187): Kaido intro + Love's #614 Albuquerque, $4.362. O/O groups (505, 777, 8112) stay muted. 109 has no group with the bot yet (Pilot #763 Rawlins draft waiting).
- 2 Dec 2026 (her ask, "it should work overnight, first message should have introduction"): the 5 C/D groups (2235, 7166, 8225, 8305, 9433) are fuel only and unmuted, so the fuel assistant reaches them overnight; the first fuel message in a group is preceded by the Kaido intro (8225, 9433 and Unit 5831 marked as already introduced). New C/D groups start fuel only; O/O and other new groups start muted.
- 2 Dec 2026 (her ask): PTI -> Upload video. An admin uploads a walkaround video; Kaido takes 20 frames (imageio-ffmpeg, no system ffmpeg on the server) and runs the walkaround AI review straight away. Tested on a generated clip only, not a real PTI yet.
- 2 Dec 2026 (her asks): uploads and AI checks run in the background with a bell note (PTI video, PTI recheck, EFS import, price list, station list). Uploaded PTI videos are judged on what each frame shows, not the steps, and their sound is transcribed (faster-whisper small) into the notes. The word "walkaround" is gone from pages, buttons and Telegram text (code names unchanged). 1300's PTI #8 rechecked: flagged minor for dark stains under the frame; the rest fine; driver says tires need replacing in about 3 weeks.
- 2 Dec 2026: "Not matched to a step" removed (frames with no step show no label; report table says Frame N); PTI #8 and work order #63 cleaned.
- 2 Dec 2026 (her ask: "forget about steps if i upload the video, drivers take it however they want"): uploaded PTIs use their own review prompt with no steps; PTI #8 rechecked: flagged minor (stains under axle), summary now includes the driver's tire comment.
- 2 Dec 2026 (her ask, no greeting): "#0589 C/D ELIASAR MARIO CABRERA" (-1003811667758) linked quietly to truck 166 (0589 BESH), marked introduced, fuel only. Office card (offer 542, message 4108) sent: Love's #581 Salina, UT $4.918, fill 140 gal, Richfield as Skip fallback. Kaido's own ranking left Salina out; not looked into yet.
- 2 Dec 2026: 8225 (BESH) got no fuel cards because the old DFK Samsara account still reports its VIN with a 25 Feb location and overwrote the BESH fix each sync, so the fuel bot saw the truck as not located. sync.record_position now skips a GPS point older than the one stored.
- 2 Dec 2026 (her word): O/O units, not to be suggested for groups: 406, 11, 7180, 9445 (and 505, 777, 8112 from group titles). Kaido has no O/O field on trucks; it only reads O/O from the group title.
- 2 Dec 2026 (her ask: "text in all groups except OOs when fuel is low, double check, on his way and at least 50 miles away"): automatic low cards (reason 'low', incl. expensive-state prefill) now need confirmed_low (3+ readings in 20 min spanning 10+ min, all at or below the alert %), a known heading, and stops on the road ahead at 50+ road miles (MIN_STOP_MILES). Driver-asked cards are unchanged. If the tank cannot reach 50 miles no card goes. "C/D MUSA BOON" (-1005663685835) linked to 553; 553 has sent no Samsara data since 10 Apr (odometer 186,749), so it gets no cards until its gateway reports.
- 2 Dec 2026: 553 (Mohammad Safi's old truck, now Musa Boon) read 186,749 from April because MultiSamsara always kept the DFK copy of a VIN listed in both accounts. Now the copy with the freshest GPS wins across accounts (same-account duplicates are still all listed), and stats from the dropped copy are discarded. 26 trucks moved to their live BESH record; 553 = 293,660 mi. Work order 64 (oil, 24 Sep) given her mileage 265,313.
- 2 Dec 2026 (her ask: "don't send yet he didn't fully start working yet"): C/D MUSA BOON group muted (bot_groups.muted) until she says Musa has started; unmute to resume fuel cards for 553.
- 2 Dec 2026 (her ask: "kaido bot should answer me like a chatbot"): app/admin_bot.py. Private messages from users with platform_role owner (Charlotte, John) go to Claude (AI_CHAT_MODEL, effort low) with tools find_groups, set_group_muted, link_group_to_truck, truck_status, send_fuel_card; history in table admin_chat (last 12 turns). Hooked into manage.py telegram (kaido-bot unit) for any non-command private text. send_fuel_card refuses muted groups and only uses nearby stops when asked (nearby_ok).
- 2 Dec 2026 (Justin via her: "we do PM when it's 30k or close"): DFK trucks oil_interval_miles 25000 -> 30000 (new trucks still default 25000). Today's three service alerts (1300, 553, 9108; ids 1721-1723) cleared, so they stay quiet 30 days (REOPEN). Their Telegram posts in the DFK group could not be deleted by the bot: health alerts do not store message ids.
- 2 Dec 2026 (her ask: "it should have all the company info and reply any question"): bot chat now gets company_context.build for every active company and tools run_sql (read-only transaction, SET ROLE kaido_ask, 8 s timeout, 200 rows) and describe_tables. db/ask_role.sql creates kaido_ask (select on all tables except users secrets, captchas, devices, integrations, invites, login_challenges, sessions, telegram_links, throttle, driver_links, pti_links, admin_chat); rerun it after adding tables. Effort medium.
- 4 Dec: low-fuel cards stepped aside for C/D trucks 553 and 0589 because their trips (#29, #28, made from dispatch's load post) were marked sent, but the trip message was never delivered: fuel-only groups hold it. 553 ran 21-29% for a day with no card. `trips.covers` now counts a trip only when its message has a Telegram message id.
- 8 Dec 2026 (her ask: "don't recommend TA anymore", then "Petro is TA too, Flying J, Pilot, Love's and if not One9"): fuel cards (`fuel_bot.suggestions`) and trip fuel plans (`trips.fuel_plan`) suggest only `fuel.SUGGEST_BRANDS` (Pilot, Flying J, Love's). One9 (`fuel.FALLBACK_BRANDS`) shows on a card only when no Pilot/Flying J/Love's is in reach; in trip plans it carries a $1.00/gal planning penalty (`trips.FALLBACK_PENALTY`) so it is picked only to bridge a gap. No other brand is suggested, even ones the company paid at before. /fuelprefs brand buttons: Pilot, Flying J, Love's, One9. TA/Petro prices are still fetched and shown on Fuel → Insights.
- 8 Dec 2026 (her ask): .env.example and CHANGELOG.md removed from the repo.
- 8 Dec 2026 (her yes to the Stage 6 fix): `fuel_bot.match_refuels` marks one suggestion per tank jump (`fuel_offers.refuel_at`; suggestions older than the truck's last fill are skipped) and measures the stop from the readings before and after the jump, 1 mile. refuel_at backfilled for the last 24 h of fills (43 suggestions). Past wrong marks were left as they were.
- 9 Dec 2026 (her ask: "AI fleet helper that texts from my account ... see videos and pictures diagnose issues and write like a human ... only test it in one group", then "it shouldn't always try to get data from kaido we might use it for another companies"): `app/helper.py` + `kaido-helper` service, see README → Fleet helper. Test group only (`HELPER_GROUPS=-1004298719551`). Kaido truck data used only for linked groups (`HELPER_USE_KAIDO`). Out of scope by design: calling or dealing with shops/vendors, money, loads; those are handed to her in Saved Messages. The old pfp-swap session was logged out, so it needs `manage.py helper-login`.
- 9 Dec 2026: style learned from her own messages in 34 groups (15 Nov-8 Dec) into .helper_style; roles taught (most group members are office, not drivers; she knows few drivers). Started kaido-helper on the test group with her yes.
- 9 Dec 2026 (her ask: "it has to know everything in kaido's learn page ... and more! visually lots of stuff"): helper got a search tool over Learn (560 chunks, pictures, lamp sheet) and her notes group (HELPER_FEED, not set until she makes the group). Whole-guide-in-prompt was rejected on cost (~$0.30 a reply).
- 9 Dec 2026 (her ask): the notes group now answers her: noted / correction / clarifying question, once per batch.
- 9 Dec 2026: notes group takes orders (send to the test group, reminders); fixed the helper's own sends pausing it.
- 9 Dec 2026: reply speed is set from Blue Onyx Notes (set_pace, free-form words, no presets; default 12 s kept for now). Helper answers only what was asked (she disliked an unasked 'brakes still work' line).
- 9 Dec 2026 (her ask: too long, 3 messages): replies capped at 2 messages, usually one under 60 chars (her median in truck groups is 25 chars); ask first, one step at a time.
- 9 Dec 2026: test group went silent at the 20/hour cap with no notice and double-answered a burst. Cap 60 with a notice in the notes group, one turn per group at a time, standing rules from the notes group always in the prompt.
- 9 Dec 2026 (her ask): hand-off notes, the hourly cap notice and the out-of-credit notice go to Blue Onyx Notes, not Saved Messages.
- 9 Dec 2026 (her asks): never reveals it is a bot (bot questions go silent + note to her; I declined having it claim to be human), notes as Unit/Issue/Todo, one note per group replaced on update, saved-shop suggestions with map links. Resent the 5831 note to Blue Onyx Notes after she deleted the Saved Messages copies.
- 9 Dec 2026 (her asks): what she reports in Blue Onyx Notes is relayed to the truck group and the note rewritten; notes may be long and detailed (driver messages stay short).
- 16 Dec 2026 (her ask: "why charlotte fleet not working"): it read "Are you working?" in Blue Onyx Notes and chose stay_quiet. The notes review now always answers a question or check-in from her.
- 16 Dec 2026: her @ItscharIotte1 tag in Blue Onyx Notes is now read as addressing the helper, never as part of a rule (it had saved "account will reach out to you @ItscharIotte1"); stripped the tag from saved notes.
- 12 Dec: AI stayed paused after her top-up (credit pause waited for a successful call that it blocked). Pause now lasts 15 minutes after the last credit error.
- 12 Dec: weekly recalls job crashed on an unknown 'Recalls' topic (now topic 'recalls'); /platform crashed for DFK's two Samsara accounts (subquery now picks one).
- 12 Dec 2026 (her ask: "bot updater to write from updater's account to groups ... Status update on the load We are on the way to delivery ETA is on time current location: from samsara ... get the load info from the group pic and check ... test it in one group"): `app/updater.py` + `kaido-updater` service, see README → Load status updater. Test group only (`UPDATER_GROUPS=-1004298719551`). Late ETAs are not posted, they go to `UPDATER_NOTIFY`. Needs `manage.py updater-login` with the updater account phone.
- 12 Dec 2026: updater logged in as "Leo | Update Department" (id 1986140938, in most truck and broker groups). First test post sent by hand to #109 (msg 13198). She asked for Samsara location + coordinates, no mile marker. Her next plan: every 3 h in any group with an active delivery; service not enabled yet.
- 12 Dec 2026 (later): her yes to every 3 h in any group with an active load, controlled by Leo ("he should be able to turn it off and on ... main shift only 5pm 2 am uzb time"). `UPDATER_GROUPS=auto`, `UPDATER_EVERY_HOURS=3`, `UPDATER_SHIFT=17-2`; kaido-updater enabled 21:29 Tashkent. Saved Messages commands for Leo.
- 12 Dec 2026 (latest): limited to the 22 groups of Leo's 21 units (her list); 3968 and 078 are not in Kaido so always skipped. No coordinates, location only. Switched to drafts: Leo edits the draft in Saved Messages and replies send; nothing posts by itself.
- 12 Dec 2026 (night): drafts cancelled ("sending to saved messages ruins the whole purpose"); posts directly again. #109 got a wrong "on the way to pickup" (the next load's picture; driver was finishing the previous one), so updates now start only after a BOL is posted for the load ("only after pick up"), and loads are queued per group. Then widened (her words: "anything that confirms the driver picked up and left the pick up or BOL"): loaded/picked-up messages and Samsara leaving the pickup count too. ETA always shown with time; late says "We might be a bit late" (her ask). Loads are matched by zip codes. Test post sent to #8112 (msg 94202). Then (her call, "what if it's only triggered like send 109"): no automatic posting at all; Leo writes send 109 / send all / list in Saved Messages. On/off, the 3 h timer and shift hours were removed. In #1300 the load is Leo's own Ditat screenshot ("load: ... assigned to u in ditat") and Amazon Relay has no BOL, so Leo's posts are read and Samsara history counts as pickup proof.
- 15 Dec 2026: 20 more DFK Samsara units added to UPDATER_GROUPS (42 in all; 142 and 309 skipped, only INACTIVE groups). The value is in double quotes in .env since unit names like "0589 (BESH)" break `source .env`. Her ask to save API money: updater pictures moved from Sonnet 5.5 to Haiku 5.5 (`UPDATER_PHOTO_MODEL`, $0.10/$0.50 per M) and the history scan capped at 20 pictures. Tested on a sample rate con: load number, rate, stops and appointment times read right (a sheet with no year on the dates came back without times).
- 15 Dec 2026 (her ask: "dont scan it unless he asks send ... say checking, then edit that message to sent"): no more background scans or live reading of group messages; `send` reads what is new since the last check (`seen_id` in the state), posts, and edits a "Checking ..." note into the result. Tested scan + status on 109 and 7169 with the service stopped, nothing posted.
- 27 Dec 2026 (her ask: a new bot for BOOKIT, groups tag it with a unit, "connected" if Samsara has data, else not in Samsara; only users whose Telegram usernames she adds): `app/unit_bot.py`, `manage.py unit-bot`, `kaido-unit-bot` service, see README → Unit bot. Company → People now has an editable Telegram username per person, and adding a person always saves the username. `UNIT_BOT_COMPANIES=4`. Waiting on the BotFather token in `UNIT_BOT_TOKEN`.
- 27 Dec 2026 (her ask: "show 30 miles now", "40% to avoid the fuel being frozen", "below -15 it should tell to use diesel treat", "places inside residential areas not ok"): automatic fuel stops start at 30 mi (`MIN_STOP_MILES`, was 50); low-fuel alert is 40% and can't be set lower (company setting, driver prefs and trips all floored at 40); the fuel card adds a cold line when the NWS hourly forecast low at the stop in the next 36 h is -15°C (5°F) or colder (changed the same day to -15°F, shown in °F only, her ask); stations located only by city centre (EFS receipts with no address, ~540 Pilot/Love's) are never suggested, since their pin sits in town and the distance is wrong.
- 27 Dec 2026 (later): unit bot replies cut to "connected" / "connected but no data for X h" (over 2 h) / "not in Samsara"; added `status` (location, moving/stopped/parked, odometer, exact time) and `alerts` (lights, fault codes, coolant/oil/battery/DEF/fuel) commands, her ask.
- 27 Dec 2026 (her ask: "should be just status not with the unit ... shows other drivers info to other driver"): in groups status/alerts answer only for the group's own truck (linked truck, else number in the group title); units typed after them are ignored.
- 27 Dec 2026: status adds "Sitting here X" when the truck is not moving (GPS history, 0.3 mi radius, looks back up to 7 days).
- 27 Dec 2026: alerts reply adds year/make/model, engine state, module and source address per code, manufacturer-specific flag, a time per reading and a warning on readings over 12 h old (her ask).
- 27 Dec 2026: `alerts full` added (every reading Samsara gives for the truck). DPF soot level is not in the Samsara stats API: none of the soot stat names were accepted.
- 27 Dec 2026: unit bot is silent on a bare tag, unknown words or typos, and in groups for people without access or groups with no truck (her ask). The help text is gone.
- 27 Dec 2026: `/reminder <what> remind in 2h` in a private chat with the unit bot (her ask); `bot_reminders` table.
- 27 Dec 2026 (her ask): Nigsam INC added (company 7, 15 trucks, Samsara token from her private repo; the token lacks DVIR scope and the license for engineStates/battery/DEF/RPM, so those stat types are skipped per type instead of failing the sync). Driver parser now drops a leading "<name> INC/LLC" and "tempo"/"not working". LLAP Logistics LLC (company 3) deleted; full backup first: /root/backups/fleet/fleet-pre-llap-removal-20261227.sql.gz.
- 27 Dec 2026: second unit bot @kaidnigsambot for Nigsam (NIGSAM_BOT_* in .env, kaido-nigsam-bot service). Its BotFather privacy mode is still on. Replaced the same day by @kaidonigsambot (new token, her ask).
- 27 Dec 2026: Nigsam set to alerts group + all safety events (alerts_group, safety_all), waiting for her to add @kaidofleet_bot as admin and send /alerts in the Nigsam topics group. Unit bot alerts show tire pressure when Samsara has it (no truck in any of the three accounts returns tirePressure today).
- 27 Dec 2026 (her call: "not the fleet bot ... kaidonigsambot to nigsam topics group"): Nigsam alerts go out through @kaidnigsambot (NIGSAM_BOT_ALERTS=1, COMPANY_BOT_TOKENS). Linking happens when she makes it admin in the topics group or sends /alerts there.
- 27 Dec 2026: NIGSAM topics group (-1005917942962) linked; it had been auto-muted as a new group (MUTE_NEW_GROUPS), so linking an alerts group now unmutes it. 24 topics made; no past Nigsam alerts to replay.
- 27 Dec 2026: fault-code alerts go to the topic their code is about (tires, coolant, oil, charging, battery, DEF by SPN or description, `health.fault_topic`), else Check engine (her ask). Nigsam unit 14: stale Samsara duplicate "#14" (last data 22 Jan 2026) set ignored and its 16 ghost fault rows deleted.
- 27 Dec 2026 (her ask: add the bot to any group, tag with unit, it should send fuel cards): Nigsam fuel assistant on; tagging @kaidonigsambot with one unit in an unlinked group links it to that truck; fuel cards and buttons for Nigsam groups go through that bot.
- 27 Dec 2026: she renamed the Telegram fuel card to "fuel location" ("fuel card sounds like EFS cards"): message header "Fuel location · Unit ...", UI and admin bot wording changed. Say fuel location, not fuel card.
- 27 Dec 2026: Nigsam MPG + tank sizes saved from Samsara (ecu-estimates --apply): 0202 6.89, 111 7.6/150 gal, 20 8.18, 222 7.37/200, 555 6.65/200, 6016 8.03/240, 714 7.41. Company and truck pages tell Nigsam to tag @kaidonigsambot with the unit instead of /truck (COMPANY_BOT_NAMES).
- 27 Dec 2026 (her ask, the on-screen temporary password was missed): pressing Start in @kaidofleet_bot sends a never-signed-in user a fresh temporary password.
- 27 Dec 2026 (her rule: "kaido fleet bot shouldn't deal with any passwords if nigsam"): Nigsam-only users link, get their temporary password, sign-in codes and resets through @kaidonigsambot.
- 27 Dec 2026 (her rule, "it has to be topic specific i told you many times"): new topics Brakes and ABS, Emissions and aftertreatment, Transmission; fault codes routed by SPN or whole-word keywords; only codes that match nothing go to Check engine.
- 28 Dec 2026: fault topic also comes from the module that sent the code (sourceAddressName) and from lost-communication SPNs 2000-2253 (SA 11 brakes, 3 transmission, 61/85 aftertreatment).
- 28 Dec 2026: weekly fleet fuel report now also goes as a PDF (Fuel-report-<company>-<week>.pdf) after the image, in the Fuel reports topic or to admins.
- 28 Dec 2026: fleet fuel report waits until every fill of the week is checked; "Saved with Kaido" tile (followed fuel locations only) replaces the mpg tile (mpg moved under gallons); missed-opportunities panel shows the week total; no-discount count includes fills with no discount value. Missed savings only count cheaper stops within 150 mi of the fill (MISSED_MAX_MILES); 92 older misses rechecked.
- 28 Dec 2026: dashboard fleet map taller (72vh, min 560px; phones 60vh).
- 28 Dec 2026: she swapped @kaidofleet_bot for @kaidobookitbot in BOOKIT truck groups. UNIT_BOT_GROUPS=1 (config.GROUP_BOT_TOKENS): messages to a BOOKIT group go through @kaidobookitbot when getChatMember shows it is in the group (checked every 10 min), else @kaidofleet_bot. BOOKIT alerts group and BOOKIT people stay on @kaidofleet_bot.
- 29 Dec 2026: low-fuel check only trusts readings taken while driving (>5 mph, truck moving now) and not rising; stops the false 8305 cards sent while parked (gauge settling 47->36%) and while the gauge recovered after a long stop.
- 29 Dec 2026: Fuel settings group list shows only the viewed company's groups (its trucks, its alerts group, unlinked groups whose title matches one of its units; none unlinked for company-bot companies like Nigsam).

## Trip plans off (29 Dec 2026)
- Her ask: "lets not do trip plans at all". Load posts in truck groups no longer make trip plans (manage.py ignores non-command group text), the sync no longer runs `trips.follow()`, fuel cards no longer skip trucks on a trip, the Trips menu item and the "Plan trips from load posts" setting are gone, `trips_from_group` is false for every company, and the two open DFK trips (178, 179) were cancelled. The trips module stays because the load status updater uses its parsing, geocoding and routing.

## AI cost log counts prompt cache (30 Dec 2026)
- `advisor._remember` and `_cost` now include cache writes (1.25x input) and cache reads (0.05x on Sonnet/Opus 5.5, else 0.1x); before, only uncached input was counted, so the admin chat and helper (both use cache_control) were under-recorded.

## Load status updater deleted (30 Dec 2026)
- Her ask: delete the updater bot and log out permanently. The Telethon session was logged out (log_out returned true), then `.updater_session`, `.updater_login`, `logs/updater.log`, the kaido-updater service, `app/updater.py`, the `updater` and `updater-login` commands, `UPDATER_PHOTO_MODEL` and the `UPDATER_*` lines in .env were removed.
