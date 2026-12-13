# Finance Tracker

A personal finance tracker for a Canara Bank account. You record each transaction
yourself — on your laptop or your phone — tag it with a category, note what it was for,
and see where your money went.

**Total running cost: ₹0.** Everything runs on this Mac. No bank API, no Gmail, no
accounts to sign up for.

---

## Table of contents

1. [How it works](#how-it-works)
2. [Try it with demo data](#try-it-with-demo-data)
3. [Entering transactions](#entering-transactions)
4. [Use it on your phone](#use-it-on-your-phone)
5. [Running on the Oracle server](#running-on-the-oracle-server)
6. [Adding transactions while the Mac is off](#adding-transactions-while-the-mac-is-off)
7. [The Splitwise tab](#the-splitwise-tab)
8. [Importing from bank SMS](#importing-from-bank-sms)
9. [Importing from the group Splitwise app](#importing-from-the-group-splitwise-app)
10. [Keeping it running](#keeping-it-running)
11. [Looking after your data](#looking-after-your-data)
12. [Troubleshooting](#troubleshooting)
13. [Configuration reference](#configuration-reference)
14. [Development](#development)
15. [If you ever want automatic import back](#if-you-ever-want-automatic-import-back)

---

## How it works

```
You type a transaction ─────────┐
   (laptop or phone)            │
SMS Relay app on the phone ─────┼──►  FastAPI  ──►  SQLite (data/finance.db)
   (each Canara SMS)            │                          │
Group Splitwise app ────────────┘                  React dashboard
   (pulled daily)                              (edit, categorize, charts)
```

One Python process, one database file, one web page — plus a small app of your own on
the phone that sends bank SMS across.

**Why manual?** Automatic import was tried and abandoned for good reasons: Canara offers
no personal API, its e-statement is monthly at best, the ai1 and e-Passbook apps actively
block automation, bank SMS silently misses transactions, and every free SMS-forwarding app
either caps monthly forwards or wants your email password. Typing an entry takes about ten
seconds and the data is correct by construction.

Most of that still holds — but two reasons have since expired. A forwarder was only ever
needed to carry an SMS from the phone to the Mac; with both on the same tailnet the phone
can post it directly, and a free app built here (**SMS Relay**, in `android/`) does exactly
that without anyone else's caps or passwords. So bank SMS is back as a shortcut that fills
in the amount, date and merchant for you — see
[Importing from bank SMS](#importing-from-bank-sms). It doesn't replace typing: measured
against real data in September 2026, only about a third of bank payments had an alert, SMS
or chat.

**Three shortcuts keep it quick:**

- **Merchant autocomplete** — start typing a merchant you've used before and it completes,
  bringing across the category you last gave it.
- **One-tap chips** — a row of merchants above the form. Tap one, type the amount, done.
  The first five are pinned in a fixed order (Swiggy, Uber, Swiggy Instamart, Blinkit, BigBasket) and
  the rest follow by how often you use them. A pinned merchant appears even if you've never
  used it, so it's tappable from day one.
- **Recurring templates** — rent, salary, subscriptions saved once and added with a single
  tap on the ↻ chip.

Categories are sticky: tag ZOMATO as Food & Dining once and every future ZOMATO entry is
categorized automatically, along with any past ones still untagged.

**Not all your money is in the bank**, so three pots are tracked separately — mixing them
would make the balance lie:

- **Bank** — the Canara account. The default for everything.
- **YuLife** — rupees earned through work. Real money, spendable, but not from the account,
  so it has its own tab and its own balance.
- **At source** — money that never passed through an account at all, like the PF your
  employer pays in directly. It grows your investments without moving any balance.

On top of that sits a single **Splitwise** figure for what's owed either way. Any
transaction feeds it by recording your share, and the **Splitwise** category settles up in
one pick when the money changes hands. If you split things in a shared
Splitwise app, those shares can be [imported
automatically](#importing-from-the-group-splitwise-app) rather than retyped.

---

## Try it with demo data

```bash
./.venv/bin/python -m backend.seed_demo
```

```bash
./run.sh
```

Open **http://localhost:8000**. That's ~3 months of realistic transactions plus two
recurring templates — including split dinners, a monthly SIP and PF, named holdings and a
YuLife pot, so every feature has something to show. AMAZON PAY is left uncategorized on purpose — tag it once and watch
every other AMAZON PAY row follow.

Clear it when you're ready for real data:

```bash
./.venv/bin/python -m backend.seed_demo --clear
```

---

## Entering transactions

**On the laptop**, the add form sits above the transaction list. Tab between fields and
press Enter to save; the form stays open with the date preserved, so a run of entries from
one day is quick.

**On the phone**, tap the floating **+** to slide up an entry sheet sized for thumbs.

Either way: amount, Spent/Received, date (defaults to today), merchant, category, note.
Only the amount is required — and even that can be ₹0 if you tick *Split with others* and
give a share, for the times a friend covered your part outright.

**Your balance.** The tracker can't see your bank account — it only knows what you type in.
So the **Current balance** card starts empty: tap *Set your balance*, enter the real figure
from your bank, and every transaction after that adjusts it. When it drifts from reality,
tap *update* and enter the true figure again; it re-anchors from there, so you don't need to
have logged everything perfectly.

Back-dating is handled correctly: if you enter a spend from last week *after* anchoring, the
balance doesn't change — your bank had already counted it. Something entered later the same
day does count.

**Splitting a transaction.** Tick **Split with others** on the entry form and enter
**your share** — how much of it was actually yours. Everything follows from that one
number, and the form spells out what it will do before you save:

> Counts as ₹1,000 spent · owed to you **+₹2,000**

A ₹3,000 dinner where your share was ₹1,000 counts as **₹1,000 of spending**, not ₹3,000 —
the rest was never your money. Your bank balance still drops the full ₹3,000, because it
did, and the ₹2,000 becomes money owed to you. The **½ ⅓ ¼ ⅕ ⅙** buttons fill in an even
share for two up to six people, rounded to the paisa.

The same field handles the other three cases without any extra thought:

| What happened | You paid | Your share | Counts as | Splitwise |
|---|---|---|---|---|
| You fronted a ₹3,000 dinner, your share ₹1,000 | 3000 | 1000 | ₹1,000 spent | +₹2,000 owed to you |
| A friend covered your ₹500 share | 0 | 500 | ₹500 spent | −₹500 you owe |
| A friend repaid you ₹2,000 | 2000 *(received)* | 0 | nothing | −₹2,000 settled |
| You repaid ₹2,000 you owed | 2000 | 0 | nothing | +₹2,000 settled |

**Settling up is quicker than that.** For the last two rows you don't need the split control
at all — just pick the **Splitwise** category. Tag a *Received* transaction with it and the
money lands in your bank while what you're owed drops by the same amount; tag a *Spent* one
and it leaves your bank and you owe that much less. Either way it counts as neither income
nor spending, because settling a debt isn't either, and the form says so when you pick it.
Settled rows are labelled *settled up* in the list, and they stay out of the category pie
and top merchants.

Note the second row: **a ₹0 entry is allowed** when there's a share. Nothing left your
account, but you owe someone, and that's worth recording.

**The Splitwise card** starts from a figure you copy across from the Splitwise app and
moves on its own from there, exactly like your bank balance. Tap *update* and enter it
**signed**: positive if you're owed money (`2400`), negative if you owe (`-800`). The card
reads "owed to you" or "you owe" so the sign can't be misread. Re-anchor whenever it drifts
from what the app says — back-dated splits are ignored, since the figure you copied already
included them. Splitwise stays the source of truth for who owes what per person; this is
just the one number that matters for your own position.

**When it already agrees**, don't retype it: **still matches** on the Splitwise tab records
that you checked and found nothing wrong. It moves the date to today and starts the list of
splits again from here, leaving the figure alone to the paisa.

**Net balance** is `bank balance + Splitwise` — your true spendable position, since money
owed to you is money you'll get back. Investments are deliberately excluded: that money
isn't available today. It shows a dash until you've set a bank balance, because a figure
made only of your Splitwise total would look like a bank balance and mislead.

**Investments aren't expenses.** Anything you tag with a category listed in
`investment_categories` is treated as money *moved*, not spent. It's excluded from Expenses,
the category pie, daily spend and top merchants, and reported on its own — but it still
reduces your balance, because the money did leave the account. So
`Net = Income − Expenses − Investments`.

**The category is the investment type.** `PF`, `Mutual Funds`, `Stocks`, `NPS` and
`Fixed Deposit` all ship as investment categories, so picking one is all it takes. When you
do, a **Fund / stock** field appears on the form for the specific holding — *Parag Parikh
Flexi Cap*, *INFY*. That gives you two levels in Insights: **Where your investments sit**
breaks the total down by type, and **Holdings** lists each named fund or stock with what's
currently in it, net of anything you've redeemed. Naming a fund you've bought before fills
in its type automatically, the same way a known merchant fills in its category.

**What they're actually worth.** Everything above is what you *put in* — the tracker can
add up your contributions, but it has no way to know a fund's NAV or what the EPFO has
credited as interest. So mark them to market yourself: the **Total invested** card has a
**set value** link, and each type has its own in the Insights table. Open your fund app or passbook, type the figure, and the table
shows what went in, what it's worth, and the gain both in rupees and as a percentage.

**You can value a single fund instead of the whole type.** Each row in **Holdings** has
its own *set value* link, so *Parag Parikh Flexi Cap* can carry its own gain rather than
hiding inside *Mutual Funds*. The two levels coexist with a fixed precedence, so the
figures can't contradict each other: a value set on the whole type wins outright;
otherwise the type adds up from its holdings, counting any you haven't valued at cost.
Nothing is ever assumed to be worth zero because you didn't look it up.

It's an anchor, exactly like your bank balance: contributions made after you set a value
roll it forward, so a ₹5,000 SIP the next week makes the corpus ₹5,000 bigger without
pretending it earned anything. The **gain only moves when you enter a new figure**, because
only the market can move it — and each type carries the date it was last valued, so a stale
number says so. Anything you haven't valued reads *not valued* rather than ₹0, and the
portfolio total below the table counts only the types you have valued, on both sides.

**Shares can be counted.** For `Stocks` the add form also
asks for **Quantity** and **Price per unit**; type both and the amount fills itself in
(quantity × price). The amount is still the cash that actually left your account, so type over
it to include brokerage and duties, and the form shows the difference as charges. Both fields
are optional. Selling is a *Received* entry with the quantity sold. Holdings then shows how
many you hold and your average buy price. (Mutual funds don't ask for it, since their units are worked out from the price history; add `"Mutual Funds"` to `unit_categories` if you'd rather type the exact units.)
A holding where only some entries have a quantity shows none rather than a wrong total.

**Mutual funds can value themselves.** Groww has no feed to read your holdings from, but
every fund's daily price (NAV) is public, and the tracker already knows what you put into
each fund. So it works out your units from your purchases (amount ÷ the NAV on that day)
and values them at the latest NAV, from the free api.mfapi.in. It runs once a week (Sunday
10:00 by default, so it picks up Friday's closing price) and the **update prices now** link
under Holdings does it on demand. Units are an estimate, a fraction of a percent off the
Groww figure, so each fund has a *set exact* link to type the units from Groww once; buys
after that are added on top. Some funds are published without saying which plan is which,
every variant carrying the same name; of the two growth plans the dearer one is Direct, so
that is the one used. A fund the search can't place with certainty is listed for you to give
its scheme code rather than guessed at. A purchase newer than the latest published
price counts at cost until the next run. Off by default: set `mf_nav_sync_mode` to `live`.

**Stocks value themselves too.** Every stock entry records a quantity, so a stock's value is
shares held × its latest NSE price. The price comes from Yahoo Finance's public endpoint (no
key, no Groww involved) and the stock's name is matched to its NSE symbol automatically, shown
next to the price so a wrong match is visible. It runs in the same weekly slot as the fund
prices, and **update prices now** on the Stocks tab does it on demand. A name that can't be
matched with certainty is listed for you to give its symbol (for example `POWERGRID`)
rather than guessed. Typing the symbol itself as the stock's name always works if the search
knows it; a cut-off name or a stray plural is usually found too. A stock with any entry missing a quantity isn't valued, because a partial
count would understate it. Yahoo's endpoint is free and unofficial, so if it stops working the
old figures stay and the error is shown. It can't see splits or bonus issues: after one, edit
the quantity. A value you typed for the same date is never overwritten; a different price
lands beside it as the newer figure.

A valuation records an observation, not a transaction. It never touches your balance,
Expenses, Splitwise or **Total invested** — that card stays as money you actually put in.

**PF is deducted at source.** Your salary entry is the in-hand figure that reaches the bank,
but PF goes straight in without ever passing through your account — so a PF entry marked
*Spent* deliberately **doesn't touch your bank balance**, and the form says so when you pick
the category. It still grows *Total invested* and your PF holding, which is the point.

It also stays out of the monthly Income, Expenses, Investments and Net cards. Those are
about money you actually handled, so `Net = in-hand − expenses` — what you really kept. If
PF were subtracted from in-hand pay it was never part of, Net would read low every month.

Being a category, it works as a **recurring template** with no extra setup: save one named
PF with the amount and the day it lands, and the ↻ chip fills it in each month.

A PF *withdrawal* is the opposite case and behaves normally — mark it **Received** and it
lands in your bank like any other credit, reducing the corpus.

Add your own types in `data/config.json` if you want something tracked separately:

```json
{ "investment_categories": ["Investments", "PF", "Mutual Funds", "Stocks", "Gold"] }
```

**YuLife.** Money you earn through YuLife at work is real rupees, but it isn't in your
Canara account — so logging it as ordinary income would inflate your bank balance. Tag an
entry with the **YuLife** category and it goes into its own pot instead: it counts toward
Income and Expenses like anything else, and appears in the charts, but your **Current
balance** doesn't move.

The **YuLife** tab has its own balance (anchored the same way as the bank one — tap
*Set your balance* and enter the real figure), what you've earned and spent this month, and
the YuLife entries themselves.

**YuLife spends can be split**, same as anything else. Put ₹1,000 of credit towards a group
lunch where ₹500 was yours and the whole ₹1,000 leaves the YuLife pot, ₹500 counts as your
spending, and ₹500 goes down as owed to you — your friend repays that in real money, into
your bank, because YuLife credit isn't something they can hand back.

One consequence looks odd the first time: splitting a YuLife spend **raises your Net
balance**. Your bank balance hasn't moved but you're owed ₹500 more, so `bank + Splitwise`
goes up. That's right — credit you couldn't spend from your account has turned into a claim
on money that will land in it. Net balance stays `bank + Splitwise` and leaves YuLife out,
since it isn't money you can spend from the account.

Change the category that routes there with `{"yulife_categories": ["YuLife"]}` in
`data/config.json`.

**Your own categories.** The category dropdown ends with **＋ New category…**. Pick it and
the dropdown becomes a text box: type the name and press Enter, or just tap away. The new
category is used immediately and joins the list for next time, and — like any other — it
sticks to that merchant, so the next entry for them is tagged automatically.

**Editing.** Category and note are editable inline on any row — that's the evening habit:
scan the day's entries and write what each one was for. On a row still waiting for your ✓,
the **merchant** is editable in place too, since that's the field an import most often gets
wrong.

For anything else, **✎** opens the row in the entry form with everything filled in: amount,
date, merchant, the split and its share, the fund name. Change what's wrong and press
**Save changes**, and the cards follow — correcting a ₹500 shop to ₹650 moves both the
balance and Expenses by ₹150, with no second row. **Cancel** or the backdrop discards.

The **✕** deletes a row after a confirmation. A queued entry that hasn't reached the Mac yet
has ✕ only — there's nothing on the Mac to edit, and discarding costs nothing since it never
left your phone.

**The charts** (Insights tab): income vs expenses, balance over time, **net worth**, this
month vs last as cumulative spend, category breakdown, daily spend, top merchants, savings
rate, category trends, and — for money that isn't spending — **Where your investments sit**
and **Holdings**.

**Net worth** is the one chart that includes investments: `bank + Splitwise + what your
investments are worth`. It answers what you own, where the Net balance card answers what
you can spend today.

It's sampled on the **1st, 8th, 16th and 24th** of each month — fixed days, so the spacing
stays even across month boundaries; an irregular gap on a line chart reads as a change of
slope that never happened. Nothing is plotted in the future, and today isn't added as an
extra point, so the line can trail the cards by up to a week. Points before you first
valued an investment count it at cost, so the line can step up when a real figure replaces
the estimate — that step is information about how long a holding went unmeasured.

Each point reads through **the balance you had anchored on that date**, not your latest
one, so re-anchoring builds history rather than overwriting it. The **Balance over time**
chart works the same way. Two notes on reading them — the savings-rate chart counts money invested as *saved*
(unlike the Net card, which treats it as money that left the account), and the balance line
is only meaningful from the point you first set a balance, since earlier balances are
genuinely unknowable.

**Export CSV** in the header downloads every transaction as a spreadsheet — date, amount,
your share, direction, merchant, category, fund/stock, pot, note, source and when it was
entered. Useful for tax time or your own analysis, and the simplest way to get a portable
copy of your data.

**Recurring templates** live under the Recurring tab. Give one a name, amount, type and
optionally the day of the month it lands, and it appears as a ↻ chip on the add form. A
template carries its category, so a PF template stays at-source and a YuLife one stays in
the YuLife pot — the form tells you when that's about to be the case.

**✎ opens a template for editing** — when the rent goes up, change the amount rather than
deleting and retyping it. The row being edited is highlighted, the button becomes *Save
changes*, and **Cancel** backs out. Editing a template only changes what the chip fills in
next time; transactions already added from it are left exactly as they are.

---

### Money you lent, or paid on someone's behalf

Tag a payment **Lending** (money lent to a friend) or **Reimbursed** (a cab,
a meal or a bill you paid that someone owes you back). It still leaves the bank
balance, but it isn't spending. It's left out of Expenses, the category pie,
top merchants and every chart, by the same rule that keeps investments out.

- **To get back** (top row) adds up everything lent, less what's been paid back.
  **see list** shows each entry. It counts toward **Net balance**, because it's
  still your money.
- **Lent out** (monthly row) is this month's lending, net of repayments, and
  **Net** subtracts it, so the cards still explain where the month's money went.
- When the money comes back, tag the **credit** with the same category. It
  comes off To get back and isn't counted as income.

Only rows dated on or after `"receivable_since"` count this way (for example
`"2026-12-01"`). Earlier ones stay ordinary spending, so past months don't
change. Change the categories with `"receivable_categories": [...]`.

## Use it on your phone

The dashboard binds to `127.0.0.1`, so it isn't exposed to your home network. **Tailscale**
carries it to your phone privately — at home and on mobile data — for free.

### Why Tailscale rather than a public URL

Tailscale is a private encrypted link between *your own devices*. Nothing is published to
the internet, so the dashboard needs no password. A public tunnel (Cloudflare, ngrok) would
put your bank transactions behind a URL anyone could stumble on.

**Do not run `tailscale funnel`** — that publishes to the open internet, which is exactly
what we're avoiding.

Free plan facts (checked August 2026): **unlimited devices**, MagicDNS included, and real
Let's Encrypt certificates for `*.ts.net`.

### Setup

1. Install **Tailscale** on the Mac (`brew install --cask tailscale` or from
   tailscale.com) and the **Tailscale app** on your Android phone. Sign both into the same
   account.
2. In the [admin console](https://login.tailscale.com/admin/dns), enable **MagicDNS** and
   **HTTPS Certificates**.
3. On the Mac, expose the dashboard inside your tailnet:

```bash
tailscale serve --bg 8000
```

`--bg` makes it persist across reboots. Check it with `tailscale serve status`, which
prints your URL — something like `https://your-mac.tailXXXX.ts.net`.

4. Open that URL on your phone. It's the same address at home and on mobile data, and it
   never changes — unlike the LAN IP, which your router reassigns.

### Add it to your home screen

On the `ts.net` URL (HTTPS is what makes this work), Chrome's menu offers **Install app**
or **Add to Home Screen**. You get a ₹ icon that opens fullscreen with no browser chrome.

### If Tailscale is ever down

```bash
HOST=0.0.0.0 ./run.sh
```

That serves on your local network at `http://<mac-LAN-IP>:8000` (find it with
`ipconfig getifaddr en0`). Note this makes the dashboard readable by anyone else on your
Wi-Fi, so it's a fallback rather than the default.

---

## Running on the Oracle server

The alternative to everything above: the tracker on an always-on Oracle Cloud **Always Free**
VM (`VM.Standard.E2.1.Micro`, 1 GB RAM, Ubuntu 24.04), so it no longer depends on the Mac
being awake. No Tailscale, and no domain name needed: the phone reaches it at
`https://<server IP>`, or at a [hostname](#deploying-a-change) if you give it one.

```
phone ──HTTPS──► Caddy :443 ── password (except /api/sms) ──┬─ frontend/dist (static)
                  Let's Encrypt IP certificate               └─ /api/* → uvicorn 127.0.0.1:8000 → SQLite
```

**Why it's shaped like this**

- **Caddy serves the frontend itself.** It also handles HTTPS and the password, so Python
  only ever answers `/api`. The frontend is built on the Mac, so the server never needs Node.
- **The server installs only what the running app imports:**
  [`backend/requirements-server.txt`](backend/requirements-server.txt) (FastAPI, uvicorn,
  requests). That's ~30 MB instead of the ~190 MB the full `requirements.txt` would cost a
  1 GB machine.
- **The password gate is basic auth over HTTPS.** Before this, the app had no login and
  relied on Tailscale; on a public IP that's no longer enough. `/api/sms` and
  `/api/notifications/capture` skip the password: the SMS Relay can't type one, and those
  two routes already check `X-Finance-Token`. The manifest, icons and `sw.js` skip it too,
  because Chrome fetches them without sending a remembered password. None of them hold data.
- **No domain name is needed.** Let's Encrypt issues certificates for a bare IP address under
  its 6-day `shortlived` profile, and Caddy renews them every couple of days. That needs
  ports 80 and 443 open (see below). The SMS Relay accepts only system-trusted HTTPS, which
  rules out self-signed certificates.
- **Typical memory use:** uvicorn ~50 MB, Caddy ~50 MB, about 530 MB of the 954 MB left free,
  plus 2 GB of swap.

Everything machine-specific stays off GitHub:
- The server's address is in `deploy/server.env`, which is gitignored; copy
  [`deploy/server.env.example`](deploy/server.env.example) to create it.
- The address and the password hash Caddy uses are in `/etc/caddy/finance.env`, which exists
  only on the server.

### First-time setup

1. **Open ports 80 and 443 in the VCN security list.** Use the console or the OCI CLI, and
   add ingress TCP 80 and 443 from `0.0.0.0/0`. Oracle's Ubuntu images *also* reject
   everything except SSH in iptables; the setup script handles that half.
2. Run `./scripts/deploy.sh`. On a fresh server it copies the files, then tells you to run the
   one-time setup:

   ```bash
   ssh -i ~/.ssh/oracle_vm ubuntu@<server IP> sudo bash /opt/finance/deploy/server-setup.sh
   ```

   The setup script is safe to re-run. It:
   - installs Caddy (from Caddy's own repository), `python3-venv` and `sqlite3`
   - creates the `finance` user that runs the app
   - opens 80 and 443 in iptables
   - turns off `multipathd` and `iscsid`, which do nothing on this VM and use ~40 MB
   - caps the system log at 100 MB
3. Create `/etc/caddy/finance.env` (mode 640, group `caddy`). The variables are listed at the
   top of [`deploy/Caddyfile`](deploy/Caddyfile). Hash the password with
   `htpasswd -nbBC 8 <user> <password>`. A cost of 8 keeps each check fast on the VM's small
   CPU, and with a long random password the cost adds no meaningful safety.
4. Put `finance.db` and `config.json` in `/opt/finance/data/`, owned by `finance`. Then run
   `./scripts/deploy.sh` again.

### Deploying a change

**Push to `main`.** [`.github/workflows/deploy.yml`](.github/workflows/deploy.yml) then runs on
GitHub's machine, and the live server only ever runs a commit that's on GitHub:
1. runs the backend tests on Python 3.12, the server's version (**a failing test means no deploy**);
2. builds the frontend there, so the 1 GB server never needs Node;
3. sends `backend/` (no tests), `frontend/dist`, `deploy/` and the commit id to the server as one
   tarball. Nothing in `data/` is ever part of a deploy;
4. the server installs it with `deploy/remote-install.sh`, which reinstalls Python packages only if
   `requirements-server.txt` changed, restarts the app and waits until it answers.

A deploy takes 2–3 minutes and uses a few of the 2,000 free Actions minutes a private repo gets
each month. The commit that's live is in `/opt/finance/DEPLOYED_COMMIT`.

**The deploy key can only deliver a release.** Its public half is in the server's
`authorized_keys` as `restrict,command="/bin/bash /opt/finance/deploy/ci-receive.sh"`, so it gets no shell
and no other command. [`ci-receive.sh`](deploy/ci-receive.sh) refuses anything that isn't a
tarball of exactly those folders, under 20 MB, with no links. The server's SSH host key is
pinned in the workflow's secrets. The repository needs:

| Setting | Kind | What |
|---|---|---|
| `DEPLOY_HOST` | secret | the server's IP |
| `DEPLOY_SSH_KEY` | secret | private half of the deploy key |
| `DEPLOY_KNOWN_HOSTS` | secret | the server's host-key line |
| `DEPLOY_LIVE` | variable | `true` to let pushes deploy to the live app |

**Run workflow** (Actions tab) deploys by hand, to the live app or to **staging**. Staging is a
second copy at `/opt/finance-staging` on `127.0.0.1:8001`, with its own venv and its own copy
of the data. It isn't public, so it's for checking a deploy against the live app before
switching.

**Rolling back:**
- re-run an older successful run in the Actions tab, or
- on the server, run `bash /opt/finance/deploy/rollback.sh` to list the last three releases,
  then `… rollback.sh <commit>` to go back to one.

**If GitHub Actions is down,** `./scripts/deploy.sh` does the same from the Mac in about 10
seconds. It still only deploys a commit that's on GitHub's `main`, and refuses uncommitted or
unpushed work.

**To use a hostname instead of the IP** (for a nicer address, or if the IP certificate ever
can't be issued):
1. Pick the name. A DuckDNS name pointed at the server's IP works.
   `<ip-with-dashes>.sslip.io` resolves to the IP by itself and needs no account.
2. In `finance.env`, set `FINANCE_SITE=<name>` and `FINANCE_TLS=name`, then run
   `sudo systemctl restart caddy`. The certificate is then an ordinary one, and the old
   address stops working.
3. In `deploy/server.env` on the Mac, set `FINANCE_URL=https://<name>`, so `pair_phone.sh`
   uses it.
4. On the phone, open the new address and **Install app** again. In the SMS Relay, change the
   tracker address under **Settings**, or re-run `./scripts/pair_phone.sh`.

### Moving over from the Mac

1. On the phone, make sure the dashboard shows **no entries saved on this phone**. The offline
   queue belongs to the old address and doesn't follow you.
2. Stop `./run.sh`. Copy the database with `sqlite3 data/finance.db ".backup /tmp/cutover.db"`;
   that gives a consistent copy, which `cp` doesn't guarantee. Move it and `data/config.json`
   to the server.
3. On the phone, open `https://<server IP>`, log in, and **Install app**. Re-pair the relay
   with `./scripts/pair_phone.sh https://<server IP>`; the token moves with `config.json`.
4. Never run the Mac and the server live at the same time. SMS and Splitwise would land in
   two different databases.

### Backups

| Where | When | Kept |
|---|---|---|
| **Server:** `/var/backups/finance`, via `deploy/backup.sh` | 03:00, `finance-backup.timer` | 14 days |
| **Mac:** `~/Backups/finance`, via `scripts/pull_backup.sh` | 22:00, or on wake if asleep | newest 14 + the first of every month, forever |

Details:
- **Every copy is the whole history,** not one day's changes. Retention only decides how far
  back a mistake can be undone: on the Mac, any of the last 14 days, and the start of any
  month before that. About 4 MB a year for the tracker and 1 MB for Splitwise.
- **The server snapshot** is taken with `sqlite3 .backup`, checked with `integrity_check`
  before it's kept, and stored alongside the latest `config.json`. It protects against
  mistakes (a bad delete, a bug), not against losing the server.
- **The Mac's copy is the one outside Oracle.** Each pull asks the server for a fresh snapshot
  first, so the copy is current as of that pull, and losing the server loses at most a day.
  The Mac's pull is installed with `./scripts/pull_backup.sh --install`. That copies the
  script outside `~/Desktop` (launchd can't read there; see below) and loads a launchd job.
- **The group Splitwise app** on the same server is backed up the same way, at 21:00 into
  `~/Backups/splitwise` (same retention), by `./scripts/pull_splitwise_backup.sh --install`. Each
  run takes a fresh snapshot of its database and web-push key; restoring is in the script.

### Adding another person

A friend can have a tracker of their own on the same server: their own address, password,
database and Splitwise identity, running the same code as yours. A deploy updates and
restarts every copy, and checks each one comes back.

1. **Give them an address.** Create a DuckDNS name (e.g. `samfinance.duckdns.org`) and point
   it at the server's IP. Their site needs a hostname of its own.
2. **Run the setup script on the server.** Pick a free port; 8000 is yours and 8001 is staging.
   ```bash
   ssh -i ~/.ssh/oracle_vm ubuntu@<server> -t sudo bash /opt/finance/deploy/add-instance.sh sam 8002 samfinance.duckdns.org
   ```
   It asks for their password at the prompt, so the password never sits in a file or a
   shell history. The name doubles as their username in the Splitwise app. Use
   `SPLITWISE_USER=<username or id>` before `bash` if they're called something else there.
3. **Open their site, log in and press Sync** on the Splitwise card. The card shows the app's
   own figure straight away. The first import creates nothing, because imports start from the
   moment it goes live, like yours did.
4. **Hand over the link and password.** They set their bank balance once, using **set** on
   Current balance, and add the page to their home screen.
5. **Re-run `./scripts/pull_backup.sh --install` on the Mac** so the installed copy also pulls
   their backups into `~/Backups/finance-<name>`.

Each person gets:

| Their | Where |
|---|---|
| Database and `config.json` | `/var/lib/finance/<name>`, readable only by their Linux user `finance-<name>` |
| Process | `finance-user@<name>.service` on `127.0.0.1:<port>`, MemoryMax 300M (about 85 MB in use) |
| Address and password hash | `/etc/caddy/sites/finance-<name>.caddy`, using the shared `finance-app` snippet in `deploy/Caddyfile` |
| Port | `/etc/finance/instances/<name>.env` |
| Backups | `/var/backups/finance-<name>` at 03:10, plus the Mac's pull |

Things they start with:
- **Splitwise imports are held for review** (`splitwise_review_all: true`). They can turn it off
  in their `config.json` once they trust it.
- **No bank SMS** (`sms_ingest_mode: off`) until their phone is paired (below). The parser
  has patterns for Canara Bank and DCB Bank; another bank's messages need patterns written
  from real examples first (`TEMPLATES` in `backend/ingest/parser.py`).

**Their bank SMS.** The same relay app, on their Android phone, pointed at their tracker. With
the phone plugged into this Mac and USB debugging on (see
[Setting it up](#setting-it-up)):

```bash
./scripts/pair_phone.sh --instance sam --senders EXBANK
```

`--senders` is their bank's sender ids (DCB Bank: `DCBANK,DCBBNK`). The script takes their address and token from the
server, switches import to `capture` (log only, nothing created), installs the app and pairs
it, without touching your `data/config.json`. Once the parser reads their bank's wording,
re-run it with `--mode live`; rows are still held for a ✓. It refuses a phone that's already
paired with another tracker.
- **No YuLife pot** (`yulife_categories: []`), which also hides the YuLife tab.

To change their password, re-run step 2 with `NEW_PASSWORD=1` before `bash`. To remove them,
run these on the server:
- `systemctl disable --now finance-user@<name> finance-backup@<name>.timer`
- delete their site file and env file
- `systemctl reload caddy`

Their data directory and backups stay until you delete them.

**Be upfront with them:** whoever runs the server can read their data, and their backups
land on your Mac.

---

## Adding transactions while the Mac is off

You don't have to wait for the Mac. If you open the app and it can't reach it, the entry
form still works — transactions are saved on the phone and sent across automatically the
next time the Mac is on and you open the app.

**What you'll see.** An amber banner: *"Mac unreachable. Showing data from 9:15 pm. 2
entries saved on this phone."* Queued transactions appear at the top of the list with a
`PENDING` tag, and they're counted in the Income/Expenses/Net cards with a `+2 pending`
note — you recorded them, so they count. The **✕** on a pending row discards it before it
ever reaches the Mac, which is how you fix a typo.

**How it syncs.** Whenever you open or return to the app it retries in the background, and
the banner has a **Retry now** button if you want to force it. Entries go across in the
order you made them. When it succeeds you get a *"Synced 2 queued entries"* confirmation
and the tags clear.

**It can't create duplicates.** Each entry gets an id on your phone that travels with it,
and the Mac uses that id to recognise an entry it already has. If a send half-succeeds —
the Mac receives it but goes to sleep before replying — the retry is recognised and
discarded rather than recorded twice.

**What still needs the Mac awake:** correcting a transaction — whether that's a category
inline or the whole row through ✎ — deleting one, and the Insights charts. Adding is the
only thing that works offline, because adding can never conflict with anything, while an
edit made on two devices at once could.

**One caveat:** while offline you're looking at a snapshot from the last time the app
reached the Mac — the banner always tells you when that was. Anything you entered on the
laptop since then won't show until it syncs.

---

## The Splitwise tab

The **Splitwise** card gives you one number. This tab tells you where that number came
from: every transaction that has moved your position since you last copied the figure
across from the Splitwise app.

Newest first, like every other list here. When the tracker says ₹972 and the app says
something else, the row where they diverge is on this page — you can fix it instead of
re-anchoring and throwing the discrepancy away.

More often the two agree, and **still matches** on the *Last matched to the app* card
records exactly that: the date moves to today, this list starts again from here, and the
figure doesn't change. It reads the figure on the Mac rather than the one your screen is
showing, so a split that arrived while the page sat open is counted rather than quietly
swallowed.

It asks first if any split is **still waiting for your ✓**. Those aren't in the figure yet,
and a new starting point leaves them behind it for good — confirming one afterwards would
move nothing. Clear the review strip first unless you mean to leave a row unconfirmed.

Each row shows what it did to your position rather than just what it cost, alongside the
note so you can see what it was for:

| | Paid | Your share | Effect | Note |
|---|---|---|---|---|
| You fronted dinner | ₹3,000 | ₹1,000 | **+₹2,000** owed to you | Rahul's birthday |
| A friend covered your chai | ₹0 | ₹400 | **−₹400** you owe | |
| A YuLife lunch, split | ₹1,200 | ₹600 | **+₹600** owed to you | Priya owes me |
| A friend repaid you | ₹2,000 | ₹0 | **−₹2,000** settled up | settled the dinner |

Notes are editable in place, exactly as in the transaction list — annotating a split while
you're reconciling it is most of what you want to do here.

**This tab ignores the month selector**, unlike every other list in the app. A debt from
July is still owed in September, so month-scoping it would answer the wrong question.

**YuLife splits appear here too.** Spending YuLife credit on a shared meal still leaves
someone owing real rupees they'll repay into your bank, so the debt counts whichever pot
funded it — the row is tagged so you can see which one did.

Two things worth knowing when a figure won't reconcile:

- **Rows marked *no effect*.** If your share equals the full amount, nothing was owed
  either way. That's usually a slip — you meant to enter a smaller share — so the row is
  listed rather than hidden.
- **Splits not counted yet.** An imported split still awaiting ✓ — from a bank SMS, or
  from the group Splitwise app where it may duplicate something you typed — shows as an
  ordinary split in the transaction list but stays out of your position. They get their own
  section here, because this is the most common reason the two numbers disagree.

If you've connected the [group Splitwise app](#importing-from-the-group-splitwise-app), a
line under the cards says when it last checked for new splits and when it will check next.
**Sync now** there — or **Sync** in the header, or on the **Splitwise** card — pulls
anything new straight away, for when you've just added something and don't want to wait
for tonight's run.

---

## Importing from bank SMS

Canara sends an alert when you pay by UPI — as a **chat message** from the verified *Canara
Bank ✓* sender when it can, and as an **SMS** from `…-CANBNK-S` otherwise. A small app on the
phone, **SMS Relay**, sends both kinds to the Mac as they arrive, and the Mac parses each
into a transaction — amount, date and merchant filled in — waiting in a review strip for
your ✓.

This is a shortcut, not a replacement. An SMS can never know your share of a split, what a
purchase was for, or that a debit was a mutual fund SIP, and YuLife and at-source PF never
touch the account, so no SMS exists for them at all.

### What the bank does and doesn't text

**Most alerts are chat messages, not SMS.** Measured over four months of real traffic,
roughly three in four of Canara's transaction alerts arrived as chat messages and only one in
four as SMS. (Before chat support was added the relay read SMS alone, so it saw about a
quarter of them.)

Most alerts carry the account balance, so they can be checked against each other — and that
shows what never gets an alert at all. On a real account fewer than half of the back-to-back
balances tied out: substantial sums had left and arrived with no alert in between. Of the bank
payments typed over one sample week, only about **a third had an alert**. Rent, a gym
membership and several food-delivery orders had none, and a search of the Messages app
confirmed Canara never sent them.

Most alerts are UPI payments; about one in nine names no payee. So: **UPI payments arrive on
their own; keep typing everything else** — rent and other transfers, card payments,
auto-debits, plus YuLife, at-source PF and shares a friend covered.

### Why it's an app of its own

The dashboard is a web page, and **a web page cannot read your SMS** — there is no browser
API for it, on Android or anywhere else. Every ready-made SMS forwarder was either paid,
capped at a handful of forwards a month, or wanted an email password. So the relay is
built here, in `android/`: about a thousand lines of Kotlin with no dependencies, installed
straight from this Mac. No Play Store, no account, ₹0.

**The phone's own message store is its queue.** The app remembers where it got to — the last
bank SMS and the last bank chat message the Mac accepted — and each time it runs, it sends
everything from the bank after those, oldest first. So a Mac that's asleep, Tailscale being
off, the phone rebooting, or OxygenOS killing the app all just *delay* a message; none of
them can lose one. It runs:

- **the moment an SMS arrives** from a bank sender (`CANBNK`, whatever the `AD-`/`JD-`
  prefix), trying for a few seconds to deliver it straight away;
- **every 15 minutes**, which is Android's minimum — this is what picks up the bank's chat
  messages, which send no SMS signal of their own, and whatever queued while the Mac slept
  goes across within a quarter of an hour of it waking;
- whenever you press **Send now**, or open the app.

**Sending the same message twice never creates two rows** — the Mac recognises a message it
has already seen, and a payment it already has by its UPI reference even if the message
comes back under a new id after an SMS backup is restored — which is what lets the app
simply keep trying.

**Only bank messages are read.** For SMS the sender filter is part of the inbox query
itself; for chat messages the app reads each one's sender first and reads the text only if
it's the bank's. Either way, personal messages never enter the app. OTPs from the bank are
skipped on the phone and never sent at all; the server drops any that get through regardless.

### What leaves the phone (and what doesn't)

The tracker runs on a public server, so the phone decides what reaches it rather than
trusting the server to throw things away. Version 1.2 of the relay
([`RelayRules.kt`](android/app/src/main/kotlin/com/akash/smsrelay/RelayRules.kt)) goes further
than "the bank's messages, minus OTPs":

- **Only money movements are sent.** A message needs an amount (`INR`/`Rs.`/`₹`) *and* a word
  saying which way (`Dr.`, `Cr.`, `debited`, `credited`, `paid`, …). Login alerts, passcode and
  MPIN resets, wrong-passcode warnings and service notices never leave the phone. None of them is
  a transaction, and each says when you use your bank.
- **A credential vetoes even a money message.** That covers OTP, one-time password,
  verification code, PIN/MPIN, passcode, password, CVV and "do not share", so a
  payment-authorisation OTP that names an amount still stays put.
- **The balance and account digits are removed before sending.** `Bal INR 84,230.15` becomes
  `Bal ****`, and `XXX123` becomes `XXX***` (the sender's account in NEFT credits too). Nothing in
  the tracker used either. Amount, date, payee and UPI reference stay, because the tracker parses
  and de-duplicates on them.
- **"Send history" only reads the bank's own senders.** It used to also pick up any SMS that
  mentioned "Canara", which could include a friend's text.

**The server enforces the same rules again on arrival.** `parser.redact` strips balance and
account digits, and a message that isn't a transaction is logged without its text. So a relay
older than 1.2 still can't leave either on the server. Both sides are pinned to the same
samples: `RelayRulesTest` and `test_parser.py`.

**The trade-off:** a transaction alert in a *new* Canara wording, with no amount or no direction
word, stays on the phone. You'd type that one by hand until the rule learns it.

### Chat messages from Canara

The *Canara Bank ✓* messages in Google Messages are **RCS business chat messages**, not SMS.
Their sender is an agent address — `canara_bank_rl0i4xa6_agent@rbm.goog` — and Google Messages
files them in the phone's MMS store rather than the SMS inbox, which is why the first
version of the relay never saw them even with *Canara Bank* in its settings. Their wording is
exactly the SMS wording, so the same parser reads them.

- **They have a bookmark of their own**, which started when the update that added them was
  installed (22 September 2026): only chat messages from then on come in, as with SMS.
- **They go across at the 15-minute check**, not the moment they arrive: a chat message sends
  no SMS signal to wake the relay. (A bank SMS arriving, opening the app, or **Send now** also
  picks them up.) Version 1.1 made them instant by waking on every Google Messages
  notification; that kept the relay loaded all day and read the message store on every
  personal chat too, which isn't worth it for a tracker you annotate in the evening. It was
  removed in September 2026 — updating the app switches notification access off by itself.
- **A one-off catch-up** of chat messages since a date, without re-sending any SMS, is run from
  the Mac with the phone plugged in:

  ```bash
  /opt/homebrew/share/android-commandlinetools/platform-tools/adb shell am start -n com.akash.smsrelay/.PairActivity --es rcs_since 2026-09-19
  ```

  That's how a four-day catch-up came in: a credit and a payment that were missing, plus two
  more flagged as duplicates of rows already typed or imported from Splitwise.

### Setting it up

**1. Build it** (once, on the Mac). The Android tools are free, about 1 GB with the SDK:

```bash
brew install openjdk@17 && brew install --cask android-commandlinetools
```

```bash
export JAVA_HOME=/opt/homebrew/opt/openjdk@17 ANDROID_HOME=/opt/homebrew/share/android-commandlinetools
```

```bash
$ANDROID_HOME/cmdline-tools/latest/bin/sdkmanager --licenses
```

```bash
$ANDROID_HOME/cmdline-tools/latest/bin/sdkmanager "platform-tools" "platforms;android-35" "build-tools;35.0.0"
```

```bash
(cd android && ./gradlew assembleDebug)
```

**2. Pair the phone.** First turn on USB debugging. On a OnePlus:

- **Settings → About device → Version**, then tap **Version No** seven times (it's called
  *Build number* on most other phones) until it says you're a developer.
- **Settings → System settings → Developer options** → turn on **USB debugging**, and
  **Install via USB** if that option is there.
- Plug the phone into the Mac. The **Allow USB debugging?** prompt only appears once the
  Mac actually tries to connect — the script below does that, or run
  `/opt/homebrew/share/android-commandlinetools/platform-tools/adb devices`. Tick *Always
  allow from this computer* and tap **Allow**.

Then:

```bash
./scripts/pair_phone.sh
```

That generates the shared secret in `data/config.json` if there isn't one, installs the
app, and hands it the tracker's address and the secret over the cable — the token is never
typed on the phone and never printed. The address comes from `deploy/server.env` if you run
[the server setup](#running-on-the-oracle-server), otherwise it's the Mac's `ts.net` one.
Restart `./run.sh` if it was running before you updated. If the install fails with
`INSTALL_FAILED_USER_RESTRICTED`, turn on **Install via USB** in Developer options and run it
again.

**Developer options can go off again once it's paired.** The relay doesn't need them — only
installing an update from the Mac does. **Settings → System settings → Developer options**,
switch off the toggle at the top (that turns USB debugging off with it). If the menu has
disappeared by the time you need it again, tap Version No seven times again.

**An empty token disables the endpoint entirely.** That's deliberate: it's the only route in
the app that checks anything, because it's the only one that lets an outside caller *write*.
Everything else relies on Tailscale being the boundary, which stops being true the moment
you use the `HOST=0.0.0.0` fallback.

**3. On the phone**, open **SMS Relay** and work down its checklist:

- **Allow reading bank SMS.** Android 15 treats SMS access as a *restricted setting* for
  apps that didn't come from the Play Store. If it refuses, open **App info → ⋮ → Allow
  restricted settings**, then allow it again.
- **Stop battery optimisation**, and in **App info** turn on **Auto-launch** / allow
  background activity. OnePlus phones stop background apps aggressively; without these the
  relay only runs when you open it.
- Open **Recents** and lock SMS Relay there, so a "clear all" doesn't close it.
- In Android's **Settings → Connection & sharing → VPN → ⚙ next to Tailscale**, turn on
  **Always-on VPN** so the Mac's address is reachable whenever the phone has signal. Leave
  *Block connections without VPN* off, or your internet stops whenever Tailscale does.
- **Test connection.** It should say *Connected — the Mac accepted the token.*

### Which senders count

The relay sends a message only if its sender matches one of the entries in its settings —
`CANBNK, Canara Bank` by default. Matching ignores case, spaces and punctuation, so:

- `CANBNK` covers every SMS header. Canara rotates the prefix and suffix — in three months it
  used `AX-`, `AD-`, `JD-`, `VK-`, `VM-`, `JM-` and `VA-CANBNK-S`.
- `Canara Bank` covers the chat agent, `canara_bank_rl0i4xa6_agent@rbm.goog` — "canarabank"
  either way once spaces and underscores are ignored.

If a new sender id ever shows up, add it in **both** places — in the app under **Settings →
Bank sender ids** (comma-separated, then **Save settings**), and on the Mac as
`"sms_senders": ["CANBNK", "NEWID"]` in `data/config.json`. The Mac ignores a sender it
doesn't list even if the phone sends it.

All of this is for **one account**. The relay masks the account digits before sending, and
alerts for a second Canara account would come from the same senders and land in the same
bank balance, so the tracker couldn't tell them apart.

### What it costs the phone

- **SMS Relay isn't running all the time.** Android wakes it when an SMS arrives; for
  anything but a bank message it stops at once, and for a bank message it does one inbox
  lookup and one small upload. The 15-minute check is a local lookup that uses no network
  unless something is waiting, and Android bundles those checks while the phone is idle.
- **Nothing stays loaded.** Between an SMS, the 15-minute check and you opening it, Android is
  free to unload the relay. (Version 1.1's notification listener kept it resident — about
  21 MB, all day — for instant chat messages; measured on the phone in September 2026 it cost
  about 30 s of CPU and 1 mAh over 17 hours, so it wasn't a drain, just always there.)
- **Its screen is cheap too.** While open it redraws every 10 seconds from what it already
  knows, and counts what's waiting only when you open it or press **Send now**.
- **Tailscale** keeps a light encrypted connection open. WireGuard, underneath, is efficient,
  so the drain is usually small — it's the number to watch in **Settings → Battery → Battery
  usage**. Only your Mac's traffic goes through it; everything else goes direct. Android
  allows one VPN at a time, so another VPN or VPN-based ad blocker can't run alongside it,
  and the odd banking app warns about VPNs — pause Tailscale for that moment if one does.

**It doesn't have to be automatic.** **Send now** — or simply opening the app — sends every
bank SMS after the last one the Mac accepted, like the Splitwise **Sync** button but started
from the phone. The Mac can't pull instead, as it does from Splitwise, because a phone can't
reliably act as a server in the background. The automatic sending is what makes a payment
appear as the money leaves, and it costs little.

### Step 1: capture what the bank actually sends

The endpoint starts in **capture mode**, where it records every message to
`data/sms_capture.jsonl` and creates nothing at all.

You don't have to wait days for a corpus. **Send last 90 days for parser tuning** (under
**History** in the app) sends your bank's messages from the past three months marked
*capture only*: the Mac logs them — including from any Canara sender id nobody listed — and
creates nothing, even in live mode.

That's how the parser got its templates. The first version *guessed* Canara's wording and
recognised 5 of 52 real messages; rewritten against those 52 in September 2026, it reads
all 42 transactions among them and ignores the other 10 (log-in and passcode alerts). The
shapes it knows:

| Template | Real wording |
|---|---|
| `upi_debit` | *Acct XXX123 Dr. INR 477.00 on 22/06/26 to NAME; UPI: …; Bal INR …* — the usual one |
| `upi_credit` | *Acct XXX123 credited with INR 625.00 on 05/08/26 from NAME; UPI:…; Bal INR …* |
| `upi_paid` | *Rs.100.00 paid thru A/C XX1123 on 16-6-26 17:51:33 to NAME, UPI Ref …* — until late June 2026 |
| `neft_credit` | *An amount of INR … has been credited to XXX123 … towards NEFT by Sender NAME, … UTR …* — salary |
| `amount_of` | *An amount of INR … has been DEBITED to your account XXX123 on …* — no payee named |

Between them they give the amount, direction and date, plus the payee, UPI or UTR reference
and balance wherever the message includes them. Guessed
templates that never matched a real message were deleted rather than kept: a confident
template is what lets a row skip review, so only wording actually seen gets one. Anything
new falls through to review.

**If Canara changes its wording**, press *Send last 90 days for parser tuning* again, add
the new message to `backend/tests/test_parser.py` (names and numbers changed, shape kept
exactly), and only then adjust `backend/ingest/parser.py`.

### Step 2: go live

Change `sms_ingest_mode` to `"live"` in `data/config.json`. No restart needed.

**From that moment, only SMS that arrive afterwards are imported.** The history sent for
tuning was marked capture-only and can never become rows, and the app only sends messages
newer than the last one the Mac accepted. Before going live, check the app's status says
*Waiting: 0 bank SMS* — anything waiting there would come in too.

**Resend from a date…** (under **History**) is *not* a start date. It winds the app back and
sends every bank SMS since the day you pick, so older messages get imported — anything the
Mac already has is ignored, and it can't pick a date after today. Use it only if you do want
older messages in, such as ones that arrived while the Mac was still in capture mode. If
you only want new ones, never press it.

Now each message takes one of three paths:

| What the parser found | What happens |
|---|---|
| A known Canara sentence, with amount, direction and date | The transaction is created, badged `sms` in the list |
| An amount it can see but can't place | Created, flagged **check**, and **left out of every balance and chart** until you confirm it |
| An OTP, a promo, an AutoPay notice, a login or passcode alert | Ignored. Nothing is created, and the message body is not even written to the capture log; only the decision is |

**While you're still deciding whether to trust it**, `"sms_review_all": true` (which
`pair_phone.sh` sets) holds *every* SMS row for a ✓, even ones the parser read cleanly. A
held row changes no balance, card or chart. Set it to `false` when the review strip has
stopped surprising you, and clean parses will count the moment they arrive.

**The review strip** sits at the top of the Transactions tab with a count and the raw SMS
text of each row, so you can see what the message actually said. **✓** confirms a row and it
starts counting; **✎** opens it in the entry form, and saving a correction confirms it too;
**✕** deletes it. Until you do one of those, the row changes none of your figures — which is
what makes it safe to let the parser guess.

**Fix the merchant before you accept it.** While a row is in the strip its merchant is an
editable field, like the category and note beside it: type over what the bank called the
shop and press Enter. Banks name a payment provider or the shop's owner rather than the shop
itself — the same mismatch described above — and a row named the way you'd type it
matches your other rows, your chips and your rules. If the row has no category yet, renaming
it to a merchant you've tagged before tags it on the spot. Once you've accepted a row, **✎**
is the way in, as it is for the amount and the date.

**Categories come free.** A merchant you've already tagged is tagged again automatically, the
same sticky-category rule that applies to typing — so a forwarded SWIGGY message arrives
already marked Groceries.

Rules match anywhere in the payee's name, so check the category on the first SMS from
someone new. If salary arrives from a payroll name like *ACME RESEARCH PAYROLL*, a short rule
like *Acme* — taught by tagging PF entries — would mark it as a PF withdrawal. Re-tag that row
**Salary** before ✓ and the longer name wins from then on. SMS payee names often aren't what
you'd type, either: a café's QR code can arrive under the shopping centre's name, or a
person's.

**Merchant names match your other rows.** Canara cuts payee names to 12 characters, so
Instamart arrives as *SWIGGY INSTA*; it's stored as **SWIGGY INSTAMART**, the name the
Splitwise import already uses. If another cut-off name starts showing up, add its full
name to `FULL_MERCHANT_NAMES` in `backend/ingest/parser.py`.

**The dashboard picks new rows up on its own.** Switch back to the app on your phone and it
reloads, so a payment made a minute ago is already there.

### It won't double-count what you type

Typing still works alongside it, in either order:

- **Typed first, SMS second.** The import notices a hand-typed row for the same amount and
  direction within two days, and sends the SMS copy to review with a note naming the row it
  might duplicate.
- **SMS first, typed second.** Saving shows a warning that a bank SMS already looks like
  the same payment, and — if that SMS row is still waiting for ✓ — its note says *possible
  duplicate of* your new row. It's saved either way, because two identical spends close
  together are sometimes both real; delete whichever is the copy.

Either way, **✓ on a flagged row removes the *possible duplicate* label** from its note —
you've answered the question by keeping it. So does **Accept all**, and so does saving the
row from **✎**.

**An order you pay for yourself arrives twice: once from the bank, once from Splitwise.**
Usually the bank's alert comes first and the Splitwise import is flagged as a *possible
duplicate of* it. If Splitwise gets there first — a chat message arriving late, or the Mac
asleep when it arrived — the bank's alert is the one flagged instead. Either way, keep the
Splitwise row — it knows your share and what you bought — and delete the other with ✕. A
deleted bank row stays deleted, unless you use *Resend from a date* over that day.

A ₹0 entry for a share a friend covered is never matched: nothing left your account, so no
SMS exists for it.

### Google Pay notifications (switched off)

Some payments send no alert at all — **UPI Lite** payments in Google Pay are the common case.
There's no way to read Google Pay's history directly: it has no API for your own
transactions, Google Takeout is a manual export, and scripting the app's screens is the kind
of automation that gets a payments account flagged. The one live view was the notifications
it posts, so for a week the relay logged them to `data/notification_capture.jsonl`.

It was switched off on 22 September 2026: eleven of the twelve were loan and cashback
promotions, and the one payment ("… paid you ₹3,500.00") also arrived as a bank alert. The
relay no longer reads any other app's notifications, and the update deleted anything still
queued. The Mac's `POST /api/notifications/capture` and `backend/notification_capture.py`
remain but nothing sends to them — dormant, like the Gmail code.

### If something stops arriving

Open **SMS Relay**. The status block says when it last checked, what it last delivered,
how many bank messages are waiting, and — in words — what stopped it: *Can't reach the
Mac*, *the Mac rejected the token*, *SMS import is off*. Waiting messages are safe; fix the
cause and press **Send now** — or just open the app, which sends anything waiting.

If it says it last checked hours ago while the phone was in use, OxygenOS is stopping it:
recheck battery optimisation and Auto-launch in **App info**.

---

## Importing from the group Splitwise app

If you and your friends split groceries in a shared Splitwise app, it already
knows exactly who paid each bill and exactly whose share is whose. Those are the
same two numbers a transaction here stores, so they can come straight across —
amount, your share, merchant, date and category, no typing.

This is the half of splitting you're least likely to record by hand. You tend to
enter what left your account; the orders *someone else* paid, where you simply
owe them, leave no trace until you notice your Splitwise figure has drifted.
Those are exactly the rows this brings in.

### It pulls; it can't be pushed to

The dashboard binds to `127.0.0.1` and reaches your phone through Tailscale, and
`tailscale funnel` is off the table for the reasons in
[Use it on your phone](#use-it-on-your-phone). So the app's server has no route
back here — this Mac fetches instead, **once a day at 9:00 pm**, and whenever you
press **Sync**.

Group splits are a once-a-day thing rather than a live feed, so a schedule beats
a poll. But the Mac is usually asleep at nine and the dashboard is started by
hand, so a fixed time on its own would quietly skip most days. Instead the
question asked is *"has the latest 9:00 pm run happened yet?"* — if it hasn't,
the import runs the next time you open the dashboard. A slot slept through is
caught up, not lost.

**Sync** sits in the header and on the **Splitwise** card, so it's one tap from
any tab when you've just added something and don't want to wait for tonight.
Change the time with `"splitwise_sync_at": "08:00"`.

Refetching costs nothing: each expense is recognised by its id, so the same one
arriving a hundred times is still one row. That's what lets the schedule be a
plain "is a run owed?" check with no queue and no cursor to lose.

### Splitting a payment from here

The one exception to "pull only". Any debit that isn't split yet (a bank SMS
still waiting for ✓, an accepted row, or one you typed) has a **split** link
under its amount. It opens a small version of the app's *add expense* form:
description, the group's people, and *equally*, *exact amounts* or *by shares*.
You're always the payer, because it's money that left your account.

**Add to Splitwise** posts the expense to the app, where your friends get the
usual notification. The same row then *becomes* that expense's import: it's
accepted, "your share" comes from the app's own figure, and it carries the
expense's id. So tonight's import finds it and creates nothing, and if a friend
later changes the split in the app, the row follows like any imported one. Your
merchant, category and note stay. With no note, the description becomes the note.

If the app refuses (say, exact amounts that don't add up), the row is left
untouched. To undo a split, delete the expense in the app. The next import
flags the row as removed, and you can ✕ it or re-type it.

### What each expense becomes

| In the app | Recorded here | Which means |
|---|---|---|
| You paid ₹600, your share ₹400 | ₹600 spent, share ₹400 | ₹400 of spending, **+₹200** owed to you |
| A friend paid, your share ₹150 | ₹0 spent, share ₹150 | ₹150 of spending, **−₹150** you owe |
| You paid ₹250 and it was all yours | ₹250, no split | an ordinary ₹250 expense |
| You're not on the bill at all | nothing | it isn't your transaction |

The second row is the ₹0 entry described under
[Entering transactions](#entering-transactions) — nothing left your account, but
you owe someone, and that's worth recording.

**The note says what it was for.** If whoever added the expense typed a
description — *Dinner at The Bistro* — that's the note, word for word. Swiggy and Blinkit
orders arrive with a generated *"Swiggy Instamart Order #…"* instead, so for those
the note lists the three products that cost *you* the most, with your part of each:

> Greek Yogurt - Blueberry ₹55 · Set Curd ₹44.80 · Lassi Bottle ₹18

"Your part" is the product's price divided by the people it was assigned to, which
is how the app builds your share — so the ₹224 curd split five ways ranks below a
₹55 yogurt that was entirely yours. The figures don't include delivery fees, so
they add up to a little less than the share on the row. Past three products the
note ends *+N more*. Pack sizes and bracketed details are trimmed from names —
*"iD Idli & Dosa Batter - 1 kg"* becomes *"iD Idli & Dosa Batter"* — though only the
bracketed part goes, never what follows it.

The note keeps up with the app until you edit it. If a friend moves the curd off
your share, the next sync rewrites the note along with the amount; once you've
written your own note, it's yours and no sync touches it again.

**Settling up comes across too.** A settlement in the app becomes a transaction
tagged **Splitwise**: the money moves your bank balance, your position moves the
other way, and neither Income nor Expenses changes — because settling a debt is
neither.

**Categories come free**, the same sticky rule as everywhere else. A merchant
you've already tagged is tagged again automatically; anything new falls back to
the app's own category (its *Food* becomes *Food & Dining*). Re-tag one row and
every later import for that merchant follows — and a longer merchant name wins
over a shorter one, so teaching *Swiggy Instamart* doesn't disturb *Swiggy*.

### It won't double-count what you already typed

**The first sync deliberately imports nothing.** It records the moment you
switched it on, and only expenses added after that come in. Everything already
in the app is history you've either typed already or settled already, and your
Splitwise figure was copied across with it counted — pulling it in would count it
twice.

Note that's the *moment*, not the day. An expense a friend added that morning,
before you switched the import on at lunchtime, is left out with the rest of the
history — even though a Splitwise figure you copied the day before can't include
it. If your last copied figure predates something that's missing, bring it in
with a date:

```json
{ "splitwise_since": "2026-09-13" }
```

Everything dated on or after it is imported on the next sync, held for review
like any other import, with the duplicate check catching whatever you'd already
typed. Pick the day *after* the date on your last Splitwise figure, and nothing
already in that figure comes in.

After that, an import that looks like something you already recorded — same
amount, same direction, within two days — is still created, but flagged **check**
and left out of every balance and chart, with a note naming the row it might
duplicate. **✓** accepts it, **✕** drops it. Nothing moves until you choose. Accepting it answers the question, so
the *possible duplicate of #…* label comes off the note and only the products stay.

**✕ is remembered.** The import refetches the app's whole expense list every
time, so it has to know you rejected something or it would bring it straight
back the next night. A deleted import stays gone even if a friend later edits
that expense, and even under `splitwise_since`. To bring one back after deleting
it by mistake, forget the dismissal and press **Sync**:

```bash
sqlite3 data/finance.db "DELETE FROM import_dismissals WHERE dedupe_hash = 'splitwise:48'"
```

(the number is the expense's id in the app).

**To hold everything for review**, not just the suspected duplicates, set
`"splitwise_review_all": true`. Every imported row then waits in the review strip
until you accept it — useful while you're still deciding whether to trust the
import, since a held row changes no balance, card or chart. **Accept all** in the
review strip clears the whole day's batch at once when you've read them; it
accepts exactly the rows you're looking at, so it never touches another month.

**Accept all accepts suspected duplicates too** — it can't know which of them you
meant to keep, and it clears their labels like ✓ does. Delete any row whose note
says *possible duplicate of #…* first, or you'll count that spend twice.

If a friend later changes an expense — reassigns an item, corrects a price — the
row here follows, because what you owe really did change. But only the money
follows: a category you re-tagged and a note you wrote are yours and are never
overwritten, and a row whose amount or share *you* corrected by hand stops
tracking the app entirely. An expense deleted in the app doesn't delete anything
here; the row is flagged **check** so you can decide.

### Turning it on

Find the API's address (the app's web page and its API are usually on
neighbouring ports) and add to `data/config.json`:

```json
{
  "splitwise_api_url": "http://<host>:5002/api",
  "splitwise_user": "your-username",
  "splitwise_sync_mode": "live",
  "splitwise_sync_at": "21:00",
  "splitwise_review_all": true
}
```

Then restart with `./run.sh`. Before going live you can see exactly what it would
do without writing anything:

```bash
./.venv/bin/python -m backend.splitwise_sync --dry-run
```

Only groups you're a member of are read, and only those kept in ₹ — a group in
another currency is skipped rather than converted, since there's no rate here.

**To import history after all**, add `"splitwise_since": "2026-09-01"` and
restart. Everything dated on or after that comes in, with the duplicate check
above catching whatever you'd already typed. Take a snapshot of the database
first; it's the one setting that can create a lot of rows at once.

---

## Keeping it running

The Mac still has to be awake to *serve* the dashboard — browsing history, editing, and
charts all need it. Adding transactions is the exception, as described above.

**Start it with `./run.sh` after a reboot.** There's no auto-start, for a reason worth
knowing about.

### Why there's no auto-start (macOS Desktop protection)

`launchd/com.akash.financetracker.web.plist` exists and would start the dashboard at login
and restart it on crash — but **it cannot work while this project lives in `~/Desktop`**.
macOS TCC protects Desktop, Documents and Downloads from background processes. Your
Terminal has been granted access, which is why `./run.sh` works; a launchd agent has no
such grant and fails before Python even starts:

```
PermissionError: [Errno 1] Operation not permitted: '.../.venv/pyvenv.cfg'
```

This was verified directly: a launchd agent reading that exact file gets "Operation not
permitted", while reading an identical copy in `/tmp` succeeds. It's the location, nothing
else.

To enable auto-start you'd have to either **move the project somewhere unprotected** (e.g.
`~/Projects/`, recreating the venv afterwards since it stores absolute paths) or grant Full
Disk Access to the Python interpreter — a broad permission for a small gain. Note the
project's current location is also what gives you an iCloud copy of the database, so moving
it means arranging backups separately.

Meanwhile, nothing is lost when the dashboard is down: the phone queues any transactions
you enter and syncs them once you're back, and SMS Relay holds bank SMS until the Mac
answers again.

**After changing anything under `backend/`, restart `./run.sh`** — it doesn't reload itself,
and the parser, routes and settings code are only read at start-up (`data/config.json` is the
exception: it's read on every request). A frontend-only change needs just a reload.

To stop the Mac sleeping while the lid is open, either set Energy Saver accordingly or run:

```bash
caffeinate -s
```

Logs are at `data/logs/web.log`.

---

## Looking after your data

Everything lives in **one file: `data/finance.db`**. Copy that file and you've copied your
entire financial history; lose it and it's gone.

**On the Oracle server, backups are automatic.** It keeps 14 daily snapshots on the server and
on the Mac; see [Backups](#backups). The rest of this section is about
running on the Mac.

**On the Mac there are no automatic backups.** The project sits on your iCloud-synced Desktop, which does
give it an off-machine copy, but iCloud faithfully replicates deletions and corruption too —
it is not a backup, and there's no way to roll back to yesterday. Time Machine isn't
configured either. Worth knowing before you rely on this.

The simplest protection today is **Export CSV** from the header: a portable copy that
outlives the app and opens in any spreadsheet. Doing it monthly costs seconds.

To take a quick snapshot before anything risky:

```bash
cp data/finance.db "data/finance.db.backup-$(date +%Y%m%d)"
```

**Starting over from nothing.** Stop the server, delete the database, and restart — the
schema rebuilds itself empty:

```bash
lsof -ti :8000 | xargs kill; rm data/finance.db; ./run.sh
```

That clears transactions, categories learned from merchants, recurring templates, your
balance and your Splitwise figure. Take a snapshot first if there's any chance you want it
back. To remove only the *demo* data while keeping anything you entered yourself, use
`python -m backend.seed_demo --clear` instead.

---

## Troubleshooting

**Page won't load.** Check the server is up: `lsof -nP -iTCP:8000 -sTCP:LISTEN`. If not,
run `./run.sh` or load the launchd agent above.

**Phone can't reach it.** Confirm Tailscale is connected on *both* devices, then
`tailscale serve status` on the Mac. If that's empty, re-run `tailscale serve --bg 8000`.
Also confirm the Mac is awake. Note you can still *add* transactions meanwhile — they
queue on the phone and sync later.

**`./run.sh` stops with `[Errno 8] nodename nor servname provided`.** Something in your
shell exported a `HOST` that isn't an address — conda's `(base)` environment sets
`HOST=arm64-apple-darwin20.0.0`. `run.sh` now ignores a `HOST` that isn't an IP and binds to
`127.0.0.1`, so this shouldn't recur; `HOST=127.0.0.1 ./run.sh` forces it if it does.

**Bank payments aren't showing up.** Open **SMS Relay** and read its status — it counts
waiting bank SMS and chat messages separately: *Can't reach the Mac* (is it awake, is
`./run.sh` running, is Tailscale on on both?), *the Mac rejected the token* (run
`./scripts/pair_phone.sh` again), *SMS import is off*. *Canara Bank ✓* chat messages
arrive at the 15-minute check rather than instantly — opening the app sends anything waiting. Remember that payments made other than by UPI often get no SMS at all —
see [What the bank does and doesn't text](#what-the-bank-does-and-doesnt-text).

**`pair_phone.sh` says no phone is connected, or the phone never asks to allow USB
debugging.** Unlock the phone and look again — the prompt appears only once the Mac tries to
connect. Otherwise set the USB notification to **File transfer**, or **Revoke USB debugging
authorisations** in Developer options, toggle USB debugging off and on, and replug.

**Queued entries aren't syncing.** Open the app with the Mac on and press **Retry now** in
the banner. If an entry is invalid it'll be reported and dropped from the queue rather than
retried forever.

**I changed something but the dashboard looks the same.** The dashboard is a PWA, so your
browser holds a cached copy in a service worker. Hard-reload (**Cmd+Shift+R**); if it's
still stale, reload once more — the first load installs the new version, the second serves
it. On the phone, fully close the app and reopen it. Each browser caches independently, so
Chrome and Brave need doing separately. `npm run build` stamps the cache name from the built
filenames, so rebuilding is always enough to trigger the update. To force it, open
`brave://serviceworker-internals` (or `chrome://serviceworker-internals`), find
`localhost:8000` and hit **Unregister**.

**No install option on the phone.** Chrome only offers installation over HTTPS, so use the
`ts.net` URL, not a LAN IP.

**A transaction is wrong.** Category and note are editable in place, and **✎** opens the
whole row for correction — amount, date, merchant, split, fund. **✕** deletes it outright.

**Start over from nothing.** See [Looking after your data](#looking-after-your-data) —
stop the server, delete the database, restart.

---

## Configuration reference

All optional. Copy `config.example.json` to `data/config.json` (gitignored) and keep
what you need — or create it from scratch with any of these:

```json
{
  "pinned_merchants": ["SWIGGY", "UBER INDIA", "SWIGGY INSTAMART", "BLINKIT", "BIGBASKET"],
  "investment_categories": ["Investments", "PF", "Mutual Funds", "Stocks", "Gold"],
  "yulife_categories": ["YuLife"],
  "at_source_categories": ["PF"],
  "settlement_categories": ["Splitwise"],
  "sms_ingest_mode": "capture",
  "sms_ingest_token": "",
  "sms_senders": ["CANBNK", "Canara Bank"],
  "sms_review_all": false
}
```

| Key | Default | Purpose |
|---|---|---|
| `pinned_merchants` | Swiggy, Uber India, Swiggy Instamart, Blinkit, BigBasket | Merchants pinned to the front of the one-tap chips, in this order. Matched case-insensitively against stored names, so a pinned merchant keeps the category it already learned. |
| `investment_categories` | Investments, PF, Mutual Funds, Stocks, Bonds, NPS, Fixed Deposit | Categories treated as money moved rather than spent — excluded from every spending figure, reported separately, still reduce your balance. Each one is an investment *type* in the Insights breakdown. |
| `settlement_categories` | `["Splitwise"]` | Categories that settle a debt rather than being income or spending. The full amount moves your bank balance and your Splitwise position in opposite directions, and nothing lands in Income or Expenses. |
| `at_source_categories` | `["PF"]` | Categories deducted at source. A **Spent** entry in one of these never moves the bank balance and stays out of the monthly cards, but still grows Total invested. A **Received** entry behaves normally. Add employer NPS here if you get one. |
| `yulife_categories` | `["YuLife"]` | Categories whose money lives in the YuLife pot. They count toward Income and Expenses but never move the bank balance. Setting this decides which entries land in the YuLife tab. |
| `sms_ingest_mode` | `"capture"` | What `POST /api/sms` does with a forwarded message. `capture` logs it to `data/sms_capture.jsonl` and creates nothing; `live` also creates the transaction; `off` refuses the route. |
| `sms_ingest_token` | none | Shared secret the phone sends as the `X-Finance-Token` header. **Empty or unset disables the endpoint** — it fails closed rather than open. `pair_phone.sh` generates one. |
| `sms_senders` | `["CANBNK", "Canara Bank"]` | Senders treated as bank alerts, matched ignoring case, spaces and punctuation — `CANBNK` finds every rotating `AD-`/`VM-`/`JD-…-S` SMS header, `Canara Bank` the bank's chat agent `canara_bank_…@rbm.goog`. A new entry also has to be added in the SMS Relay app's settings. |
| `sms_review_all` | `false` | Hold **every** SMS-created row in the review strip until you ✓ it, not only the ones the parser wasn't sure of. `pair_phone.sh` turns it on for a new relay. |
| `unit_categories` | `["Stocks"]` | Investment categories whose entries take a quantity and price per unit. |
| `mf_nav_sync_mode` | `"off"` | `"live"` refreshes mutual-fund and stock values from their public prices once a week. The *update prices now* link works either way. |
| `mf_nav_sync_day` / `mf_nav_sync_at` | `"sunday"` / `"10:00"` | When the weekly price refresh runs (server's local time). A missed slot runs as soon as the server is back. |
| `splitwise_api_url` | none | Base URL of the group Splitwise app's API. **Empty disables the import entirely.** |
| `splitwise_user` | none | Which user in that app is you — your username, your display name, or the numeric id. A wrong one would import somebody else's shares, so nothing runs until it resolves. |
| `splitwise_sync_mode` | `"off"` | `live` runs the daily import while the dashboard is up; `off` means only the **Sync** button imports anything. |
| `splitwise_sync_at` | `"21:00"` | Local time of day the daily import runs. A run missed because the Mac was asleep happens the next time you open the dashboard, rather than being skipped. |
| `splitwise_review_all` | `false` | Hold **every** imported row in the review strip until you ✓ it, not only the ones that look like a duplicate. Nothing counts until you accept it. |
| `splitwise_currency` | `"₹"` | Only groups kept in this currency are imported. |
| `splitwise_since` | none | ISO date. Imports everything dated on or after it, ignoring the "from now on" rule — the one-line way to backfill history. |
| `splitwise_category_map` | Food → Food & Dining, etc. | The app's own categories mapped onto yours. Only a fallback: a merchant rule you've taught wins. |

Note that ATM withdrawals and transfers **do** count as spending, by choice — withdrawing
cash shows up in Expenses at the moment you withdraw it, rather than when you spend the
cash. Add `"Cash Withdrawal"` and `"Transfers"` to `investment_categories` if you'd rather
they were treated as money moved instead.

These three only matter if you re-enable the dormant import code, and are ignored otherwise:

| Key | Default | Purpose |
|---|---|---|
| `gmail_query` | `label:bank-alerts` | Which Gmail messages a sync would read. |
| `sms_subject_marker` | `[BANKSMS]` | Subject text marking a message as a forwarded SMS. |
| `statement_pdf_password` | none | Password for encrypted statement PDFs. |

---

## Development

```bash
./.venv/bin/python -m pytest backend/tests/
```

```bash
npm --prefix frontend run build
```

The build runs Vite and then stamps `dist/sw.js` with a cache name hashed from the built
filenames (`frontend/scripts/stamp-sw.mjs`). That stamp is what makes a browser notice a new
version and drop the old one, so **never hand-edit the `CACHE` constant in
`frontend/public/sw.js`** — it's a placeholder. Skipping the stamp strands browsers on the
previous bundle silently, because the cached `index.html` points at a hashed file the new
build has already deleted.

`npm --prefix frontend run dev` runs the Vite dev server with `/api` proxied to port 8000.
Regenerate the app icons with `./.venv/bin/python scripts/make_icons.py`.

The phone relay has its own build and tests (needs `JAVA_HOME` and `ANDROID_HOME` set as in
[Setting it up](#setting-it-up)):

```bash
(cd android && ./gradlew test lintDebug assembleDebug)
```

`assembleEmulator` builds a variant that may also talk plain HTTP to `10.0.2.2`, so the
Android emulator can reach a scratch server on this Mac. Never install that one on the phone
— the normal build refuses anything but HTTPS.

To test the relay end to end without touching real data: run a second tracker on port 8001
with `config.DATA_DIR`, `db.DATA_DIR` and `db.DB_PATH` pointed at a copy of `data/`, boot an
emulator (`sdkmanager "emulator" "system-images;android-35;google_apis;arm64-v8a"`, then
`avdmanager create avd`), and pair it with

```bash
CONFIG=/path/to/scratch/config.json APK=android/app/build/outputs/apk/emulator/app-emulator.apk ./scripts/pair_phone.sh http://10.0.2.2:8001
```

`adb emu sms send CANBNK "…"` then delivers a fake bank SMS. That's how the Android 14+
`ACCESS_NETWORK_STATE` crash and the Android 15 edge-to-edge layout were caught — neither
shows up in unit tests. The emulator and its image take about 5 GB; remove them with
`sdkmanager --uninstall emulator "system-images;android-35;google_apis;arm64-v8a"`.

```
backend/
  app.py          FastAPI: transactions, balance, splitwise, recurring, instruments,
                  stats, CSV export
  db.py           SQLite schema, queries, migrations, all dashboard aggregates, and
                  the review labels imports put on notes ("possible duplicate of #…")
  config.py       defaults and data/config.json overrides — categories, pinned
                  merchants, which of them are investments / YuLife / at source,
                  and the SMS ingest mode, token and sender list
  sms_ingest.py   bank SMS and chat messages sent by the phone's relay: sender
                  matching, the capture log, the confidence gate, the duplicate
                  guards (typed or Splitwise rows either side)
  notification_capture.py  dormant: the Google Pay notification log, switched off
  splitwise_sync.py  splits pulled from the group Splitwise app: the mapping onto
                  own_share, the first-run floor, the duplicate guard
  seed_demo.py    demo data
  ingest/         the message parsers. parser.py is live (sms_ingest uses it) —
                  templates for real Canara wording, and FULL_MERCHANT_NAMES for
                  payees the bank cuts to 12 characters; the Gmail and statement
                  halves are dormant (see below)
  tests/          pytest suite, one file per behaviour (splits, YuLife, at source,
                  balance and investments, …)
frontend/src/
  App.jsx                         cards, tabs, offline banner
  api.js                          fetch wrapper, timeouts, offline queueing
  offline.js                      IndexedDB queue for entries made offline
  components/AddTransaction.jsx   the entry form, splits and holdings included
  components/CategoryField.jsx    category picker + inline "new category" input
  components/Transactions.jsx     list, inline category/note, edit and delete
  components/Recurring.jsx        saved templates
  components/YuLife.jsx           the YuLife pot: balance and its own history
  components/Insights.jsx         the charts, including the investment breakdown
frontend/public/    manifest, service worker template, icons
frontend/scripts/   stamp-sw.mjs — stamps the service worker cache name at build time
scripts/make_icons.py             regenerates the PWA icons
scripts/pair_phone.sh             generates the SMS token and pairs the phone's relay over adb
android/          SMS Relay, the phone app that sends bank SMS to the Mac:
  RelayRules.kt     what may leave the phone, what a server reply means (unit-tested)
  Inbox.kt          reads the SMS inbox, and bank chat messages from the MMS store
  Relay.kt          the drain: SMS after one cursor, chat messages after another
  Receivers.kt      new SMS → deliver now; boot/update → make sure the job exists
  Jobs.kt           the 15-minute safety net and the history backfill
launchd/          the (currently unusable) auto-start agent — see above
data/             database, logs, config — gitignored
```

A few invariants the tests exist to protect, worth knowing before changing `db.py`:

- **The category pie must sum exactly to the Expenses card.** Eight separate queries build
  the monthly figures, and `EFFECTIVE_AMOUNT` (your share, not the full amount) has to
  appear in all of them or they quietly disagree.
- **`live` vs `handled`.** `handled` excludes at-source rows and drives every monthly card;
  `live` includes them and drives `total_invested` and the holdings breakdown. Using the
  wrong one is how PF ends up subtracted from pay it was never part of.
- **A balance moves by the full amount, a split changes only who owes whom.**
- **A `<select>` value must exist as an `<option>`.** Set a controlled select to a value
  with no matching option and the browser silently resolves it back to the empty one — how
  a freshly typed category used to vanish the moment it was entered. `CategoryField`
  handles this in one place; don't hand-roll another category picker.
- **Local state seeded from a prop goes stale.** `useState(txn.note)` seeds once and the
  row keeps its instance across refreshes, so a value changed elsewhere kept displaying the
  old text until reload. Either sync it with an effect on the prop, as `NoteInput` now does,
  or drive the field from props entirely, as `CategoryField` does.
- **Every GET the dashboard loads must be in `CACHEABLE_API` in
  `frontend/public/sw.js`.** Miss one and that data is simply absent when the Mac is
  off. `backend/tests/test_offline_cache.py` pins the two lists together and fails if
  they drift.
- **Every parser template needs a real message in `test_parser.py`.** A template nothing
  real matches is a guess, and a confident guess skips review. `sms_ingest.CONFIDENT_TEMPLATES`
  must name every template too, or its rows all land in review — both are pinned by tests.
- **Review labels are written and read in one place.** `db.DUPLICATE_LABEL`, `with_status`
  and `split_status` are shared by both importers and by accepting a row; accepting strips
  *possible duplicate* but keeps *removed in the Splitwise app*, and the stripped note must
  still equal what the Splitwise import generates, or the note stops following the app.
  That surviving label is also the "already asked" marker: `_flag_removed` skips any row
  carrying it, so a kept row isn't re-flagged every sync, and it's stripped again if the
  expense reappears in the app.
- **Tests read the real `data/config.json`** for any setting they don't monkeypatch. A new
  flag must be pinned in the fixtures, or a test passes on one machine and fails once your
  own config turns that flag on.

Your data lives in `data/`, which is gitignored and never leaves this machine.

---

## If you ever want automatic import back

Part of it is already back: `backend/ingest/parser.py` is what reads the SMS your phone
forwards, so the message parsing is live and exercised daily. What's still disconnected is
the *Gmail* transport and the *statement* half — `backend/ingest/statement_parser.py`,
`gmail_client.py` and the SMS-to-statement reconciliation — which would give you the
authoritative monthly figures that catch whatever SMS missed. `backend/run_sync.py` still
runs from the command line:

```bash
./.venv/bin/python -m backend.run_sync
```

Re-enabling it means configuring Gmail API credentials, restoring the `/api/sync` route in
`backend/app.py`, and installing `launchd/com.akash.financetracker.sync.plist`. Nothing was
deleted, so it's configuration rather than a rewrite.
