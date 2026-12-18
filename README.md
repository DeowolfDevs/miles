# M.I.L.E.S.

**MILES Manages Itineraries, Logistics, Errands, and Schedules** — or just *Miles*.

Miles is a family assistant for a household with a truck driver on the road. He lives on a computer
at home and talks to the family in **Telegram**: he keeps the family calendar, reminds you about
bills (with the link to pay), keeps the shopping list, logs road expenses from receipt photos, and
checks the weather along the route. Both parents talk to him from their own phones, and he works
with whichever AI you choose, including a **free** one.

It works just as well for **one person**: partners, roommates, kids and the truck-driver tools are all optional.
Setup asks, and anything you don't use stays out of the way.

---

## What you need

- **A computer at home that stays on** (Windows, Mac or Linux). Set it to never sleep.
- **Telegram** on each parent's phone.
- **Tailscale** (free) on that computer and both phones, for the family page and the phone calendar.
  Telegram works without it.

## Quick start (about 10 minutes, on the home computer)

1. **Download Miles** for that computer:
   - Windows: `Miles-Windows.exe`
   - Mac: `Miles-macOS.zip` (unzip it to get *Miles*)
   - Linux: `miles-linux`
2. **Open it.** A setup page opens in your browser and walks you through:
   - **Choosing a brain**: pick *Gemini — free (limited abilities)*, click **Get your key**, sign
     in with Google, click **Create API key**, copy and paste it.
   - **Making a Telegram bot**: the page shows exactly what to send to Telegram's BotFather.
   - **Saying hello**: open your bot on **your own phone** and press **Start**. The link carries a
     one-time code, so only you can claim Miles.
   - **About your family**: your name, the kids and pets (names, optional birthdays, school and
     grade), home town, time zone and how Miles should talk.
   - **Email and calendar** (optional): connect your Gmail and Google Calendar. See below.
3. Press **Start Miles**. He messages you in Telegram.

### Add your partner (Jordan)

On the settings page (open the Miles app again any time), under **Family**, type her name, pick
*Partner* and press **Add to Miles**. Send her the link it shows; she opens it on **her** phone and
presses **Start**. Miles says hi to her, and from then on he talks to both of you.

**Optional: a family group chat.** Make a Telegram group with both of you, add the bot, and send
`/familychat` in the group. Miles then posts shared things there too.

### On an Ubuntu server (no screen) — recommended

The easiest home for Miles is a small always-on Ubuntu Server box. On a fresh install, log in and run one command:

```
curl -fsSL https://raw.githubusercontent.com/DeowolfDevs/miles/main/install.sh | sudo bash
```

It installs Tailscale (and prints a link to sign the server in), Docker, and the latest Miles, sets Miles to start at
boot, and then shows a **QR code**. Scan it with your phone (Tailscale on, same account) and finish setup there, as
above. Lost the link later? Run `~/.local/share/miles/bin/miles setup-link` on the server.

**Photos and documents (optional):** on the settings page, **Home server** → choose the folder (a big second drive is
ideal) → **Install Immich** and **Install Paperless**. Miles downloads them, creates the admin logins (shown there so
you can write them down), makes his own read-only key and token, and connects himself. **Update both** keeps them
current.

On servers with less than 12 GB of memory, Immich's face recognition and smart search are left off (they need about
6 GB on their own); photos, albums, favorites and the slideshow all still work.

### "Windows protected your PC" / "Apple can't check it"

Miles is a free app made for friends, so it isn't signed with a paid certificate. The first time:

- **Windows:** click **More info → Run anyway**. If Windows later asks whether to let Miles use
  networks, click **Allow** (that's for the family page).
- **Mac:** right-click *Miles* → **Open** → **Open**.
- **Linux:** `chmod +x miles-linux && ./miles-linux`

---

## Connecting Gmail and Google Calendar

Miles can read each parent's Gmail for **bills, school news, appointments and deadlines**, and show
each parent's **Google Calendar** on the family calendar. Alex connects his during setup; Jordan
connects hers from her own family page (the **📧 Me** tab), or either can be done on the settings page.

**Gmail** (about 3 minutes):
1. Turn on [2-Step Verification](https://myaccount.google.com/signinoptions/two-step-verification)
   for the Google account, if it isn't on already.
2. Open [App passwords](https://myaccount.google.com/apppasswords), name it "Miles", press Create
   and copy the 16 letters. (Your normal Google password won't work, and Miles never sees it.)
3. Paste your Gmail address and the app password into Miles and press **Connect Gmail**.

**Google Calendar**: on a computer, open [Calendar settings](https://calendar.google.com/calendar/r/settings),
click your calendar under *Settings for my calendars* → *Integrate calendar*, copy **Secret
address in iCal format** and paste it into Miles. Keep that address private, like a password.

What happens next:
- Every 30 minutes Miles reads **new** email, skipping Promotions and Social. He only reads:
  nothing is marked read, moved, deleted or sent.
- Bills, events and deadlines he finds are **added automatically**, and the whole family gets a
  message saying what was added and from which email, so a mistake is easy to undo ("remove bill 7").
  A bill he already tracks is updated instead of duplicated. Deadlines (forms, sign-ups, money for
  school) also get a reminder the evening before.
- Emails can't make Miles do anything: the step that reads them can only return facts. A pay link
  from an email is kept only if it's on the sender's own website, so a fake invoice can't put a
  scam link behind a Pay button. Obvious scams are flagged instead.
- Ask anytime: *"Did the school email about the field trip?"*, *"What did Metro say my bill was?"*
- Google Calendar events show in `/today`, `/week`, the morning briefing and the family page. Each
  phone's Miles calendar feed includes the **other** parent's Google events (your phone already
  shows your own). Miles can't add events to Google Calendar; his own events reach phones through
  his feed.

**Privacy with free Gemini:** on Google's free tier, Google may use what Miles sends it (including
these emails) to improve its products, and people at Google may read it. To keep email private,
turn on billing for the Gemini key, or use Claude or OpenAI.

## The family page and phone calendar (Tailscale)

Tailscale is a free private network for your own devices. With it, both phones can reach Miles
on the home computer from anywhere, and nobody else can. Nothing is opened to the internet.

1. Install **Tailscale** on the home computer ([tailscale.com/download](https://tailscale.com/download))
   and sign in.
2. Install the **Tailscale** app on both phones and sign in with the **same account**. Keep it switched on.
3. In Telegram, each of you sends **/link** to Miles. You each get your own private link:
   - **The family page**: bills with **Pay** buttons, the calendar, the lists and road expenses.
     Bookmark it, or use the browser's **Add to Home screen**.
   - **The calendar feed** for your phone's calendar.

**Adding the calendar on Android:** Google Calendar can't subscribe to private feeds by itself, so
use the free **ICSx⁵** app from the Play Store: open it → **+** → paste the feed link from /link →
pick a color → done. "Family" appears in Google Calendar as its own calendar, with events, bills
due and birthdays, and refreshes every hour. (On an iPhone: Settings → Calendar → Accounts → Add
Subscribed Calendar.)

When Tailscale is off, Miles still sends each new event as a small calendar file in Telegram: tap
it to add it to your calendar.

---

## Talking to Miles

Just write, or send a voice note. Driving? Use voice notes, and only when it's safe.

| Say | What happens |
|---|---|
| "Leo has soccer Saturday at 10 at Riverside Park" | Added to the family calendar; both of you are told |
| "Maya has piano every Tuesday at 4 until May" | A repeating event |
| "Electric is due the 15th, about $140, pay at your-utility.com" | Tracked; reminders 3 days before, the day before and the day of, with the pay link |
| "Paid the electric" | Marked paid; moves to next month |
| "Add milk, eggs and bread to the list" | On the shared Groceries list |
| "Remind Jordan to sign the permission slip tomorrow at 7am" | Reminder goes to Jordan's phone |
| "Remind us Sunday at 6 to take the trash out" | Goes to both of you |
| 📷 a fuel receipt | Logged as fuel with the amount, gallons and place; the photo is kept |
| "I'm out Monday through Thursday" | Per-diem days logged |
| "Send me December's expenses" | A spreadsheet (CSV) arrives in the chat |
| "Weather on my route from Amarillo to OKC leaving at 5am?" | Forecast at each stretch of the drive at the time you'll be there, plus weather alerts |
| "Truck stops near Springfield" | Truck stops and truck parking with map links |
| "I'm in Amarillo tonight" | His weather and morning briefing follow him for 3 days |
| "Tell Jordan I'll be home Friday around 6" | Passed on to Jordan |
| 📷 a school flyer | Miles reads it and offers to add the events and reminders |

Commands: `/today` `/week` `/bills` `/lists` `/expenses` `/reminders` `/dates` `/link` `/status`
`/forget` (clears your chat history, keeps everything else) `/help`

Every morning (if you left it on) each of you gets your own briefing: weather where you are,
today's calendar and your reminders, bills due soon and birthdays this week.

**Miles never pays bills and never asks for bank logins.** He reminds, links to the company's own
payment page, and records it when someone says it's paid.

**Expenses and taxes:** the per-diem rate is a setting (default $80 a full day, partial days 75%).
Check the current IRS rate and what's deductible with your tax preparer. Miles keeps the records;
he doesn't give tax advice.

**Route info** uses free map services: driving times are car estimates adjusted for a truck, and the
route isn't truck-restricted (no low bridges or hazmat routing). Always follow your truck GPS and
call ahead about parking.

Miles only answers the people paired on the settings page. Anyone else who finds the bot gets
one polite "private assistant" reply and is then ignored.

---

## Choosing a brain

The setup page groups the choices: **Free** (a Gemini key), **a subscription you already pay for**
(sign in, no key) and **pay as you go** (paste an API key).

| Brain | Cost | Notes |
|---|---|---|
| **Gemini — free (limited abilities)** (recommended) | Free | A key from [aistudio.google.com](https://aistudio.google.com/apikey). Reads receipt photos and voice notes. No live web search on the free plan. Turn on billing for the same key for higher limits and privacy. |
| **Claude — Pro/Max subscription** | Your subscription | Needs [Claude Code](https://claude.com/claude-code) installed and signed in on the home computer. Live web search included. For receipt photos and voice notes, also save a free Gemini key (or Groq for voice). |
| **Claude — API key** | Pay per use | From [console.anthropic.com](https://console.anthropic.com/settings/keys). Reads photos. Voice notes need a free Groq key. |
| **OpenAI — API key** | Pay per use | From [platform.openai.com](https://platform.openai.com/api-keys). Reads photos and voice notes. |
| **Other (OpenAI-compatible)** | Depends on the provider | Any provider that works like OpenAI: you type its address, key and model name. See *Using another AI provider* below. |

Switch any time: settings page → **Change brain**. The calendar, bills, lists, expenses and notes stay.

### What the free Gemini tier can't do

- **Live web search isn't available.** Miles falls back to Wikipedia and DuckDuckGo for facts and
  says plainly when he can't check something current. Weather, route weather and truck stops use
  their own free services, so they work either way.
- **Daily and per-minute limits.** Heavy use can hit Google's free quota; it resets on its own.
- **Google may change the free tier** at any time.

### Using another AI provider

Choose **Other (OpenAI-compatible)** on the brain page, then type three things from your provider's
page: the **address** (the "base URL", usually ending in `/v1`), your **API key**, and the exact
**model name**. Press **Test**. Miles makes one tiny chat call and tells you in plain words what's wrong
if it fails. Nothing is saved until the test works. The key is stored only in the private `secrets.json`
on the home computer, like the other keys, and is never shown or logged.

**Examples only.** Addresses and model names change, so always copy them from the provider's own page:

| Provider | Address (example) |
|---|---|
| OpenRouter | `https://openrouter.ai/api/v1` |
| Alibaba DashScope (compatible mode) | `https://dashscope-intl.aliyuncs.com/compatible-mode/v1` |
| Groq | `https://api.groq.com/openai/v1` |
| Ollama on the same computer | `http://localhost:11434/v1` (no key needed) |

Things to know:

- **Your data goes to that provider.** Everything Miles sees (calendar, bills, receipts, email) is
  sent to whichever provider you pick, under their privacy terms. Choose one you're comfortable with.
- **`https://` only for the internet.** `http://` is accepted only for this computer or a machine on your
  own network (like a local Ollama), because it would send your key unprotected.
- **Tools.** Miles needs a model that supports tool calling (function calling) to save reminders, bills
  and notes. If the model doesn't, Miles still chats, says so, and never pretends he saved something.
- **Photos** need a model that can see. If yours can't, Miles says so, and uses a saved Gemini or OpenAI key
  for photos if you have one.
- **Voice notes** need speech to text, which many providers don't offer. Without it, add the free
  [Groq](https://console.groq.com/keys) key in the Voice notes box.
- **No live web search** with this brain (Miles falls back to Wikipedia and DuckDuckGo).
- `miles doctor` shows the address and model you chose and whether a test call worked. It never prints the key.

---

## Looking after Miles

The settings page (open the Miles app) has **Send a test message**, **Download a backup** (notes,
calendar, bills, expenses and receipt photos; no keys or passwords), **Show log**, **Stop** and
**Uninstall**.

**Updating:** download the new version and open it. It replaces the old one and keeps everything.

**Photos and documents (Immich, Paperless-ngx):** see *On an Ubuntu server* above. If you already run them, paste
their address and a key/token on the settings page instead (Photos and Documents boxes). The photo slideshow shows
favorites (♥ in Immich) after a few idle minutes. Paperless gets receipts, forms, bills and statement PDFs, and
"where's the truck insurance card?" sends the document in Telegram.

**Something wrong?** In a terminal, run Miles with `doctor`:

```
Windows:  "%LOCALAPPDATA%\Miles\bin\Miles.exe" doctor
Mac:      ~/Applications/Miles.app/Contents/MacOS/Miles doctor
Linux:    ~/.local/share/miles/bin/miles doctor
```

It checks each part (brain, Telegram, family, Tailscale, start-up) and says in plain English what to fix.

**Reminders when the computer was off:** Miles sends missed reminders as soon as he's back (marked
"Delayed"). Repeating reminders missed by more than a few hours are skipped rather than piled up.
**Miles only works while the computer is on and awake.**

**Time zones:** reminders use home time. If the driver is in another time zone, a "9am" reminder
arrives at 9am home time.

---

## Privacy

- **What's stored:** notes, the calendar, bills and payments, lists, expenses, receipt photos,
  reminders, settings and recent chat history, all in one folder on the home computer that only that
  user account can open. `/forget` clears your chat history.
- **Connected Gmail and Google Calendar:** Miles reads them read-only with the app password and
  secret calendar address you paste; both are kept in `secrets.json` and you can disconnect anytime
  (then revoke the app password in your Google account). New emails go to the AI you chose.
- **Where messages go:** to Telegram (it carries the chats) and to the AI you chose. Photos go to the
  AI that reads them (Gemini, OpenAI or Claude). Voice notes go to Groq, Gemini or OpenAI.
- **Other services Miles contacts**, only when needed:
  - **Open-Meteo** for weather and finding places (place names and coordinates)
  - **OSRM**, **OpenStreetMap Nominatim** and **Overpass** for routes, town names and truck stops
  - **National Weather Service** for weather alerts on a route
  - **Wikipedia** and **DuckDuckGo** for background facts when live search isn't available
  - **web pages** you or Miles look up (Miles won't open addresses on the home computer or network)
- **The family page** listens only on the computer's Tailscale address, and each person's link has
  its own secret code. **The settings page** only opens from the Miles app on the home computer.
- **Keys and tokens** are kept in `secrets.json`, readable only by that user account, and never
  included in backups.

---

## For tinkerers

```
miles/
  __main__.py      command line: run, doctor, status, backup, mcp
  server.py        local settings page + setup wizard API (web/index.html)
  pages.py         family page + calendar feed on the Tailscale address (web/family.html)
  assistant.py     Telegram conversations + scheduler (reminders, briefings, bills, birthdays)
  family.py        who's in the family, who's talking, private page links
  brains/          gemini_api, anthropic_api, openai_api, groq (voice), cli (Claude Code)
  tools.py         what Miles can do — every brain gets the same tools
  cal.py bills.py lists.py expenses.py road.py    the family features
  mail.py gcal.py  connected Gmail (IMAP, read-only) and Google Calendar (secret iCal address)
  todos.py         household to-dos and kids' chores
  photos.py        Immich favorites for the slideshow (read-only key)
  paperless.py     filing in / finding from Paperless-ngx (queued, retried)
  homeserver.py    installs Immich + Paperless with Docker on Ubuntu (`sudo miles server-setup` first)
  mcp_server.py    the tools as an MCP server for CLI brains
  notes.py people.py clock.py web.py telegram.py config.py db.py autostart.py
```

No third-party Python packages at runtime — just the standard library.

```
python -m miles                 # opens the setup page
python -m miles run --no-install --no-browser --port 47900   # test copy: no login item, no install
MILES_HOME=/tmp/miles-test python -m miles                 # keep test data separate
python -m unittest discover -s tests
```

**Build the apps:** `pyinstaller packaging/miles.spec`. GitHub Actions builds Windows, Mac and
Linux on every tag (`v0.1.0`) and attaches them to a release.

---

Built on [A.L.F.R.E.D.](https://github.com/DeowolfDevs/alfred) (MIT). MIT licensed. Made by
DeowolfDevs for friends.
