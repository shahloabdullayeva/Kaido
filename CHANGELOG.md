# Changelog

## 8 Dec 2026
- Fuel cards and trip fuel plans suggest only Pilot, Flying J and Love's; One9 only when none of those is in reach. TA and Petro are no longer suggested.

## 4 Dec 2026
- Low-fuel cards no longer step aside for a trip whose message never reached the driver.

## 2 Dec 2026
- PM sheet import as oil baselines; oil interval per company.
- New Telegram groups can start muted until an admin unmutes them.
- First fuel message in a group carries a short introduction; fuel-only groups get cards overnight.
- PTI video upload: frames reviewed by AI, sound transcribed, runs in the background with a bell note.
- Background jobs for uploads and AI checks (PTI video, recheck, EFS import, price list, station list).
- Low-fuel cards need a confirmed low tank, the truck on its way and the stop at least 50 miles out; owner-operator groups never get them.
- When one VIN is in two Samsara accounts, the copy with the freshest GPS wins; stale GPS points are skipped.
- Kaido bot answers owners in private chat like a chatbot, with company data and read-only database access.

## 1 Dec 2026
- Test-group-only mode: messages to every other group are held until rollout.
- Groups link themselves from their title (unit number, driver name or company name).
- Fuel card is one stop per message with a location pin; Skip deletes it and sends the next stop.
- Fuel-only groups; owner-operator groups are muted automatically.
- Alerts groups create their Telegram topics as soon as Topics are switched on.
- Safety events go to the alerts group as the Samsara video with the details as caption.
- Load screenshots posted in a truck group are read and planned like a typed load.
- Two companies merged; one company can hold two Samsara accounts.
- Fuel cards only while the engine is on, only for stops on the road the truck is driving.
- Fueled note waits for the tank to settle.
- Walkaround PTI steps wait for a good frame; the walkaround is filmed and the video saved with the report.
- Adding a person takes an optional Telegram username; pressing Start links them.
- Bell popup closes by itself.

## 27 Nov 2026
- Walkaround PTI with vision AI (pre-trip only; English, Russian and Uzbek).
- Form PTIs are AI-checked too; PTI page shows unreviewed checks first; per-driver PTI links.
- Invoice upload on a work order fills parts, labor, tax, fees, total and invoice number.
- Harsh turn and crash videos go to their own topic in the alerts group.
- Maintenance list: Owner and Resolved by columns, sortable headings, Person filter.
- Learn redesigned around 11 truck systems, with "See it" pages and issues by system.
- AI daily cap removed; AI pauses only when the credit runs low.

## 26 Nov 2026
- Shop spreadsheet imported into saved shops (`manage.py import-shops`).
- Fuel suggestions for every truck on Driver suggestions, with a map.
- Shop finder sort: closest, open now, cheapest we paid, best rated, used before.
- Delete button on maintenance rows; time at shop on work orders; work order PDF starts with the invoice.

## 25 Nov 2026
- Redesign along Fleetio lines: cases merged into work orders, short new-work-order form, comments with photos.
- One page for unit and driver, trailer pages, linked unit numbers and names everywhere.
- Idle time, carrier groups and labels, group filters.
- Hours view, grouped alerts with Acknowledge and Clear, speeding threshold.
- Comebacks and downtime, NHTSA recalls, top-bar search (/ and Ctrl+K).
- Map layers (dark, street, satellite, radar, weather alerts, shops, towing, parking, showers).
- Claude in the top bar on every page, with chat history and attachments.
- Samsara sync every 5 minutes.

## 23 Nov 2026
- Hours, service-due, MPG-drop, safety and speeding alerts; Safety tab and Alerts page.
- Trailers, documents with expiry alerts, status board, home yard.
- Shop finder place types (towing, tires, mobile mechanic, reefer, trailer, parking, truck wash), Text the job, shop ratings.
- Alerts group with one Telegram topic per issue.

## 22 Nov 2026
- Low-fuel card steps aside when the truck is on a trip with planned stops.
- Truck health alerts: idling, DEF, no signal, low battery, oil pressure.

## 20 Nov 2026
- Learn: fleet maintenance basics with pictures, diagrams and a glossary.
- Shorter menu; breakdowns renamed Cases.
- Daily fuel price fetch; EIA regional diesel averages; Diesel market section on Fuel insights.
- Every filter opens on All.

## 19 Nov 2026
- Live trip map with a no-login link.

## 18 Nov 2026
- Trip planning: route, cheapest fuel stops and gallons, hours simulated from the ELD, ETAs, one stop at a time, fill up before expensive states.
- Short driver messages; Fueled note after a fill-up.
- Fuel fraud and theft checks.
- Explanation text removed across the app.

## 17 Nov 2026
- Kaido made private: public front page removed, sign-in only.
- Fuel desk: tank level from Samsara, truck stop directory, EFS purchases split into pump price and discount, missed savings, fuel stop cards in truck groups, driver preferences, weekly reports.
- Love's, TA and Petro website prices.
- No emojis in any message Kaido sends.

## 13 Oct 2026
- New domain, kaidofleet.com.
- Editable preventive maintenance list per company and per truck.
- Notification bell; picture captcha on sign-in.

## 10 Oct 2026
- Billing: per-truck price, invoices, PDF.
- Account menu; longer saved-shop notes.

## 7 Oct 2026
- Sync fixes; the cat's notes tidied.

## 6 Oct 2026
- Second tracking provider (Horizon ELD); driver list cleaned of duplicates.

## 2 Oct 2026
- Pixel cat in the corner that brings notes; evening notes.

## 1 Oct 2026
- Dark mode.
- Pre-trip and post-trip inspections from a phone link, with photos and QR stickers.
- Twice-weekly backups with a Telegram summary.
- One Telegram group per truck.

## 30 Sep 2026
- Daily follow-up on Telegram, reminders on every record, stop-lamp alerts.
- Outside trucks and drivers on work orders.
- Reports as PDF, Excel or CSV; service baselines; EFS import.
- Claude fault explanations, oil suggestion from the VIN, chat on trucks and work orders.
- Row-level security per company; nightly backups.
- 81 work types in 13 systems; due tracking for 8 more services.

## 12 Sep 2026
- Where to send it: nearby shops from OpenStreetMap with a Claude pick, typed address or map click.
- Dashboard fleet map.

## 9 Sep 2026
- First version: trucks, drivers, work orders, faults, Samsara sync, Telegram sign-in.
