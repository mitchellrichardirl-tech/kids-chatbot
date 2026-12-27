# Kids Chatbot — Architecture

**Status:** Draft v0.5 (21 Nov 2026). Sections 1–4 are agreed. This version answers two more questions: what the chatbot looks like to each person (new, at the start of section 4) and whether the running containers can be locked (4.4, end). **Decision 18** (the "unlock at start" option) still needs your yes/no. Sections 5–10 are still headings only.

**What changed since v0.4**

- Wording: the document now says **host PC** everywhere for your Windows 11 laptop, instead of "notebook". Nothing else about it changed.
- New at the start of section 4: "What it looks like to each person" — the kids get an app-like icon on their devices; you get a shortcut to the parent page on the host PC.
- New at the end of 4.4: what can and cannot be done to lock down the containers while they run, and what we will do (decision 20).

**Working name:** "kids-chatbot" (rename freely).

**How to read this:** plain language where possible; a few technical terms are unavoidable and are explained in the short glossary at the end.

---

## 1. Purpose and Scope

### 1.1 Purpose

A private, family-run chat assistant for the kids in one household. It runs on the family's own PC, uses a small language model through Ollama, and is reached from any device on the home wifi through a normal web browser. Nothing a child types ever leaves the house, and a parent can see everything that was said.

The point is not to build a general-purpose AI product. It is to give the kids a safe place to ask questions, get help with homework, play with words and ideas, and learn what an AI assistant is — under rules the parents set, with the parents able to look over their shoulder.

### 1.2 Who uses it

| Role | Who | What they can do |
|---|---|---|
| **Child** | Three children, aged 10, 12 and 14, each with their own account | Log in, chat, look back at their own past conversations |
| **Parent (admin)** | One parent | Create/disable accounts, set each child's age band, read every conversation, export or delete data, change the model. The parent account has a password (never a PIN) and works only in a browser on the host PC itself, never from another device on the wifi (section 4.2). For chatting from a phone, the parent also has an ordinary chat account, with no parent powers. |

There is no anonymous use: every conversation belongs to a named account.

### 1.3 In scope (version 1)

1. **Chat in the browser** on Windows PC, Mac, Android tablet/phone, iPhone/iPad. No app to install; "Add to Home Screen" makes it feel like an app.
2. **Local model only**, served by Ollama. The model is chosen by the parent — a small one, about 3 billion parameters, so that it fits entirely on the host PC's 4 GB graphics card (section 4.9).
3. **Per-user accounts.** Each chat account signs in with either a **password or a PIN**. Each child chooses which, and can change it — or switch between PIN and password — themselves, after entering the current one. The parent can reset it when it is forgotten. A few wrong guesses lock the account for a short while, which is what makes a short PIN acceptable.
4. **Conversation archive**: every message in every conversation is stored with who said it and when. Kids can reopen their own; parents can read all of them. The assistant does **not** remember earlier conversations — each new conversation starts fresh (simpler, more predictable, and less for a small model to get confused by). Memory across conversations is a candidate for a later version.
5. **Age-appropriate guardrails**, layered (detailed in section 6 later):
    - a child-safe persona and rules given to the model (the "system prompt"), adjusted per age band;
    - checks on what the child sends *before* it reaches the model;
    - checks on what the model produces *before* the child sees it;
    - a safe fallback reply when a check fails or the model misbehaves;
    - on serious topics (being hurt, bullying, feeling very sad or unsafe) the assistant always points the child to a trusted grown-up rather than trying to handle it;
    - a **"needs a look" list** for parents: any conversation where a check fired is flagged, so a parent does not have to read everything to find the things that matter;
    - parent visibility of the whole archive as the final backstop.
    - All of these run on the server, never in the browser, so they cannot be switched off from a child's device.
6. **Security fit for a home network** (detailed in section 7 later): login required, encrypted connection (HTTPS), the model server never reachable directly from the network, a single entrance open to the wifi, rate limits and login lockout, no outbound internet calls from the app (once installed, the only downloads are the models themselves, started by a parent).
7. **Docker**: the whole thing starts with one `docker compose up`. The chat history is kept on the host PC's internal drive and copied to the external drive once a day.
8. **Parent admin pages** for the items in the table above — simple, not a full dashboard, and reachable only from the host PC.

### 1.4 Out of scope (version 1)

- Access from outside the home (no port forwarding, no VPN, no cloud relay). Can be revisited later, but it changes the security picture a lot.
- Voice input/output, image generation, file uploads, web search, or "tools" the model can call.
- Multiple households, or serving anyone other than this family.
- Training or fine-tuning a model.
- Time limits / screen-time quotas (possible later; noted as a candidate for version 2).
- Perfect safety. Small models can be tricked, and they make confident mistakes, including in homework answers; the guardrails reduce risk, they do not remove it. This is why the design keeps a parent in the loop rather than promising the software alone will be enough.
- Per-child choice of model, custom blocked-topic lists, or tone settings. Version 1 has one model for the household and an **age band** per child; finer controls can come later once we see what is actually needed.

### 1.5 What "done" looks like for version 1

- A parent can install Docker on the host PC, run one command to fetch the models and one to start, and open the chat from each family device.
- Each child logs in with their own name and gets a chat that stays polite and age-appropriate, and passes the guardrail test list in section 9 (a written set of things it must refuse, things it must answer, and things it must steer to a grown-up).
- A parent can log in, see every conversation, and change a child's settings.
- Turning the PC off and on again loses nothing.

---

## 2. Design Principles

These are the rules we will check every later decision against. Where two conflict, the earlier one wins.

1. **Safety in layers, with a parent at the end of the chain.** No single guardrail is trusted on its own. The model's instructions, the checks on input, the checks on output, and the parent reading the archive each catch what the others miss.

2. **Private by default.** The app makes no calls to the internet. No telemetry, no cloud AI, no analytics, no third-party logins. Conversations are stored only on the family PC.

3. **Treat the home wifi as only half-trusted.** Guests' phones, smart TVs and toys share that network. So the app still requires login, still encrypts traffic, and still hides the model server behind it — the same as if it were on the open internet, minus the exposure.

    **And treat the browser as the kid's, not ours.** The most likely person to poke at the guardrails is a clever child with the browser's developer tools, not a guest. So every rule — who may see what, what gets checked, what gets stored — is enforced on the server. The web page is only a window onto it.

4. **One parent can run it.** One start command, plain configuration files, and a clear page that says whether everything is working. Backups happen on their own, once a day, to the external drive; restoring is one documented command. Restarting never loses data.

5. **Smallest possible surface.** One entrance open to the wifi (plus a one-page helper for first-time device setup). Each container gets only the access and the files it needs (section 7 sets out how far each can be locked down). The model server is on an internal network only the app can reach.

6. **Honest with the kids.** The chat page says plainly that conversations are saved and parents can read them. The assistant says it is a computer program, not a person or a friend with feelings, and that it can be wrong — for homework, "check with a grown-up or your teacher" is part of its normal behaviour.

7. **Built for a small model.** The model is not assumed to be clever or obedient. Instructions to it are short; the safety checks around it do not depend on it following them; the context it is given is limited so it stays fast and on-topic.

8. **Fail closed, but say which kind of "no".** If the model returns something it should not, the child sees a short friendly refusal ("I can't help with that one"). If something simply breaks — the model is not running, a request times out, or the safety check itself is unavailable — no answer is shown and the child sees "I'm resting right now, try again later" or "Something went wrong, try again", so they do not think they asked a bad question. Raw model output or error screens are never shown.

    A consequence: because replies are checked *before* they are shown, the child does not see the answer appear word by word. They see a "thinking…" indicator, then the whole reply. On the host PC I expect typically 10–20 seconds from pressing Send to seeing a short answer, safety checks included (an estimate until we measure it on the machine), so replies are kept short and the indicator is friendly. (Showing words as they arrive and pulling them back afterwards is possible, but a child would have already read them. We choose the wait.)

9. **Boring technology.** A small number of well-known, well-maintained pieces (a web framework, SQLite, a reverse proxy, Ollama). No component that a parent could not understand the purpose of from one sentence. Prefer the simpler design over the more featureful one.

10. **Kid-sized interface.** Large text and buttons, works on a phone screen, few controls, no settings a child can break. Logging in is as easy as the parent wants it to be.

11. **The data is the family's.** Stored in open formats (a SQLite database, export to plain text), easy to read, easy to export, and easy to delete per child.

12. **Guardrails follow the child's age, set by the parent.** Each child has an age band chosen by a parent, and the assistant's rules, tone and strictness follow from it; a parent changes it as the child grows. Anything finer than that is deliberately left for later (principles 4 and 9).

---

## 3. Operating Environment

### 3.1 The host PC

- **The machine:** your Windows 11 laptop (you called it a notebook; this document calls it the **host PC**) — Intel i7-8750H (6 cores), 32 GB RAM, NVIDIA GTX 1050 Ti Mobile with 4 GB of graphics memory — plus a 1 TB external drive, E:\.
- **What this hardware means:**
    - The graphics card is the limit. A model only runs fast if it fits *entirely* in the card's 4 GB, together with working space for the conversation. That means a model of about 3 billion parameters; anything larger spills over to the processor and slows down a lot. Section 4.9 names candidates.
    - 32 GB of RAM is plenty. It leaves room to run a second, very small *safety model* on the processor alongside the chat model on the graphics card (section 4.3).
    - My expectation is typically 10–20 seconds from Send to a short answer: the chat model writing at some 10–20 words per second, plus a safety check before and after. **These are estimates from general experience, not measurements on your machine**; the first thing we do after installing is measure.
    - The GTX 1050 Ti is an older card that, as far as I know, NVIDIA has moved to its final driver series (we check at install). It should work today, but we will use the latest driver available *for this card* and fix the version of Ollama we install rather than always taking the newest, so a future update cannot quietly drop support for it.
- **What gets installed on it:** Docker Desktop (which on Windows runs containers inside a built-in Linux layer called WSL2) and the NVIDIA driver. No other program is installed; a few Windows settings are changed (firewall rules, one scheduled task, one graphics-driver setting — all listed in section 8).
- **What you need, as the person running it:** a password manager — yours is **Bitwarden** — holding the parent password and the keys from section 4.4. The software never talks to Bitwarden and does not know it exists; it is a dependency of *operating* the system safely, in the same way the router's address reservation is. Lose access to the vault and you lose the ability to restore backups (and, if you choose the option in 4.4, to unlock the chat history after a restart). **Ollama runs as a container, not as a normal Windows program** — the reasons are in section 4.2.

**Storage.** You offered E:\ for the models and possibly the chat history. I recommend using it for neither, and for backups instead:

| What | Size | Where it lives | Why |
|---|---|---|---|
| Live chat history (the database) | tiny — megabytes per year | The host PC's internal drive, inside Docker's own storage area | A database that is being written to must not sit on a drive that can be unplugged, and databases are known to misbehave on Windows folders shared into Docker. |
| Model files | about 4–6 GB in total | Internal drive, inside Docker's storage — **by default**. Where they are kept is one setting, so they can be moved to E:\ later if space on the internal drive runs short. | As far as I know, a container that depends on E:\ will not start if the drive is not plugged in, and may not recover by itself when it is plugged back. So the internal drive is the better home while there is room. If they move to E:\, the chatbot needs E:\ plugged in to work, and the first answer after start-up is slower. |
| Backups of the chat history | tiny | Made on the internal drive once a day, then copied to E:\ by a separate small job (section 4.2); the last 30 kept | This is the right job for the external drive: if the host PC dies, the history survives. If E:\ is unplugged, only the copy is skipped, and the parent status page says how old the newest copy on E:\ is. |
| The home certificate authority | tiny | Internal drive only; **not** copied to E:\ | Its secret key could be misused to impersonate websites to the family's devices, so it should not sit on a removable drive. If it is ever lost, the cost is installing the certificate on each device again. |

Docker, its container images and the models (including a few candidates to try) need roughly 20–25 GB free on the internal drive. Since space there is tight, candidate models we decide against are deleted straight after testing, and the status page shows how much space the models take.

Because the history lives inside Docker's storage, resetting or uninstalling Docker Desktop would erase it. The backups on E:\ are the protection against that, and the install notes will say so in bold.

**Running it day to day**

- **Availability:** the chatbot works only while the host PC is on, awake, at home, and **the parent's Windows account is signed in** (Docker Desktop starts when that account signs in, not at boot; locking the screen is fine, signing out stops it), with the lid open or sleep-on-lid-close turned off. This is a home appliance, not a 24/7 service, and the design does not pretend otherwise.
- **Start-up:** the containers restart automatically whenever Docker starts, so once Docker Desktop is set to launch at sign-in the chatbot comes back on its own (if the "unlock at start" option in 4.4 is on, it comes back locked and waits for you). The app loads the models as soon as it starts and keeps them loaded, so the first child of the day does not wait for that.
- **If the host PC ever travels.** It stays on the desk nearly all the time, but if it is ever connected to another network (work, a café, a hotel), the chatbot must not be offered to strangers there. Windows distinguishes "Private" networks (home) from "Public" ones, and the firewall will be set so the family entrance is open on Private networks only. Docker Desktop creates some firewall rules of its own that are broader than that, so this needs deliberate setup, covered in sections 7 and 8.
- **Who can sit at the host PC.** The software cannot defend itself against someone signed in to the parent's own Windows account — that person can reach Docker and its files directly. So the design assumes the parent's Windows account has a password, and that when a child uses the host PC they use their own (standard, non-administrator) Windows account — agreed. The parent pages ask for the parent password regardless.

### 3.2 The home network

- Ordinary home router, private address range (for example 192.168.1.x), wifi shared by family devices, guests, and smart-home gadgets.
- The host PC should have a **fixed address** on the wifi (a reservation in the router) so that the address the family bookmarks never changes. A friendly name such as `https://chat.home.arpa` is possible only if the router can hand out local names (many can; some cannot). Phones and tablets cannot be given a name any other way, so if the router cannot do it, every device bookmarks the numeric address instead (for example `https://192.168.1.50`) — which works fine.
- **What is open to the wifi:** the family entrance (HTTPS, port 443, so no port number is needed in the address) and a one-page first-time-setup helper (plain HTTP, port 80) that only hands out the public part of the home certificate and otherwise redirects to HTTPS. Nothing else: not the parent pages, not the model server, not the app's internal ports.
- **No port forwarding** on the router. The app is unreachable from the internet.
- **Encryption: HTTPS with a home certificate (agreed).** The front door creates its own certificate authority; the parent installs that one certificate on each family device once, including the host PC's own browser (a few taps on each; iPhones and iPads need an extra "trust" switch in Settings, and Android installs it through its Settings app). After that every device shows a normal padlock. Section 7 will carry the fiddly details that make every device accept it.

### 3.3 The family devices

- **Windows PC, Mac:** Edge, Chrome, Firefox or Safari — any current version.
- **Android tablet / phone:** Chrome.
- **iPhone / iPad:** Safari.
- The interface is a responsive web page, so one codebase serves all of them. "Add to Home Screen" gives an app-like icon and full-screen view on phones and tablets.
- Nothing is installed on the devices except, once, the home certificate described above.
- **Devices get swapped.** Each child has their own devices but they sometimes swap, or use a parent's. So identity comes from the login, never from the device:
    - the chat page always shows whose chat it is — name and a colour or picture — large enough that a child notices it is not theirs;
    - a "Switch person" button is always one tap away;
    - after a period without use the page asks for the PIN or password again (a PIN makes this painless);
    - nothing is remembered on the device except the login session itself, so a borrowed tablet holds no one's conversations.

### 3.4 Inside Docker

The container layout is now section 4.

### 3.5 Capacity

- The model server answers **one question at a time**. If two kids ask at once, the second sees "you're next" and waits for the first answer to finish — typically another 10–20 seconds. For a family this is fine and keeps memory use predictable.
- Expected load is three children and a few conversations a day. Nothing in the design needs to scale beyond that, and it will not be built as if it did.

### 3.6 Where it will be built and tested

- Development happens on this workspace machine (Node 22 and Python 3.12 available; Docker and Ollama are *not* installed here, so the full stack cannot run here).
- The application code and its tests can be built and run here, with a stand-in for the model. The Docker build, the graphics card, the real models and the family devices can only be tested on the host PC. Expect a "first run on the real PC" step with some back-and-forth; section 4.10 lists what we need to confirm there.

---

## 4. Components

This section says what the pieces are, what each one is responsible for, and how a message travels through them. How the guardrails decide, what the database tables look like, and the exact security settings come in sections 5–7; here they appear only as named boxes.

### What it looks like to each person

- **The kids (and your own chat account):** it behaves like an app on their phone, tablet or computer. Technically it is a web app — a website that, once added to the home screen (or pinned in the browser on a PC or Mac), opens full-screen with its own icon, like any other app. Nothing comes from an app store. The alternative, real store apps, would mean four separate apps (iPhone/iPad, Android, Windows, Mac), developer accounts with Apple and Google, and a Mac to build the iPhone version — a lot of cost for the same screens.
- **You, as the parent, on the host PC:** a desktop shortcut, "Chatbot — parent page", opens the parent pages in your browser. That is the only window you need.
- **On the host PC itself** there is no chatbot window. The containers run in the background, the way a printer service does; Docker Desktop shows an icon by the clock and you only open it when something needs fixing.

### 4.1 The picture

```
 Family devices on the wifi            Browser on the host PC itself
 (phones, tablets, PCs)                (parents only)
        │ HTTPS, port 443                     │ HTTPS, port 8443
        │ (port 80: certificate               │ (cannot be reached
        │  set-up page only)                  │  from the wifi)
        ▼                                     ▼
 ┌────────────────────────────────────────────────────────────┐
 │ 1. FRONT DOOR                                              │
 │    family entrance               parent entrance           │
 └──────────────┬──────────────────────────┬──────────────────┘
                │  private network         │
                │  "backend"               │
                ▼                          ▼
 ┌────────────────────────────────────────────────────────────┐
 │ 2. APP (one container, one program)                        │
 │    family side                   parent side               │
 │    pages · accounts · chat · guardrails · model gateway    │
 │    archive · backup · status · set-up                      │
 └────────┬──────────────────────────────────┬────────────────┘
          │ private network "model"          │ files, internal drive
          ▼                                  ▼
 ┌──────────────────────────┐     ┌────────────────────────────┐
 │ 3. MODEL SERVER (Ollama) │     │ chat database              │
 │    chat model   → GPU    │     │ daily backup snapshots     │
 │    safety model → CPU    │     └──────────────┬─────────────┘
 └──────────────────────────┘                    │
    model files, internal drive                   ▼
              ▲                   ┌────────────────────────────┐
              │                   │ 5. BACKUP COPIER           │
 ┌────────────┴─────────────┐     │    runs hourly, then       │───► E:\
 │ 4. MODEL FETCHER         │     │    exits                   │
 │    run by hand, then     │     └────────────────────────────┘
 │    exits                 │◄─── internet (only to download models)
 └──────────────────────────┘
```

Three containers run all the time (front door, app, model server). Two more start, do one job and exit: the model fetcher, when a parent downloads or updates a model, and the backup copier, which a scheduled task starts about once an hour.

### 4.2 The containers

**1. Front door** (Caddy, a small web server)

- The only piece that listens to the network. Handles the encryption (HTTPS) using the home certificate authority it creates and keeps, and passes requests inward to the app. It makes no decisions about users or content.
- It has **two entrances**:
    - the *family entrance*, open to the wifi on port 443. It serves sign-in, chat and history. The parent pages do not exist on this entrance — asking for them returns "not found", whoever is signed in.
    - the *parent entrance*, on port 8443, which Docker is told to attach to the host PC's own internal address only (`127.0.0.1`). Other devices on the wifi cannot connect to it at all; it is closed at the operating-system level, not by a rule inside the app.
- A third, tiny listener on port 80 serves the first-time-setup page (download the public part of the home certificate, with per-device instructions) and redirects everything else to HTTPS.
- Because it has ports open to the host PC, it is on an ordinary Docker network and so could technically reach the internet; it is configured never to.

> **Your question: does it make sense for the parent pages to work only from the host PC?** Yes, and I have designed it that way. What it buys: the pages that can read every conversation and change every setting are simply not on the wifi, so a child who learns or guesses the parent password still cannot use it from their own tablet, and no bug in those pages can be reached from a guest's device. What it costs: you can review conversations, unlock a locked-out child, or reset a PIN only while sitting at the host PC — not from your phone. One caveat, since the kids sometimes use your PC: "on the host PC" is not the same as "is a parent", so the parent pages still ask for the parent password and sign out after a short idle time. If host-only turns out to be a nuisance, allowing one named parent device later is a small change. *(You confirmed host-only on 20 Nov.)*

**2. App** (one container running one program)

- Everything the family sees and everything that enforces the rules: the pages, the sign-ins, the conversation logic, the guardrails, the archive. Section 4.3 breaks it into parts.
- Reachable only from the front door. It has no route to the internet.
- It has a *family side* and a *parent side*, listening on two separate internal ports. The front door's family entrance leads only to the first, its parent entrance only to the second. This is how the app knows, reliably, which entrance a request came through (section 4.5).
- Deliberately a single program, not several services: at family scale, more moving parts would only add things to break (principles 4 and 9).

**3. Model server** (Ollama, with the graphics card passed through to it)

- Runs two models, both kept loaded all the time: the **chat model** on the graphics card, and a much smaller **safety model** on the processor (section 4.3, "guardrails").
- Reachable only from the app, over a private network that has no route to the wifi, the internet, or the host PC's own desktop. There is no port to find.
- **Why in a container rather than installed normally on Windows** (the choice left open in the first draft):
    - You asked for the system to be containerised; this way no program other than Docker is installed on the host PC.
    - Isolation comes for free. An Ollama installed on Windows answers anyone on that PC at `localhost:11434`, with no guardrails — and it comes with its own chat window. Since the kids sometimes use the host PC, that would be an unguarded back door to the very model we are wrapping.
    - The price: the graphics card has to be handed through Docker to the container. Docker Desktop on Windows 11 supports this for NVIDIA cards, but it is the one thing I most want to confirm on your actual machine (section 4.10). If it does not work, the fallback is Ollama installed on Windows, locked down as far as possible; the app only needs a different address, nothing else changes.

**4. Model fetcher** (started by a parent, exits when done)

- Downloads the chosen models into Docker's storage. Technically it is the same Ollama program, started briefly with internet access while the main model server is stopped. It is the only piece whose job involves the internet, and it is not running the rest of the time. This is how "nothing calls out to the internet" stays true while still being able to install a model.

**5. Backup copier** (started about once an hour, exits when done)

- Copies any new (already encrypted) backup snapshots from the internal drive to E:\, removes copies beyond the last 30, and leaves a small receipt on the internal drive so the app's status page can say how fresh the copy on E:\ is. It is the only piece that touches E:\, so an unplugged drive can never stop the chatbot itself from starting. A Windows scheduled task starts it every hour or so while the parent's account is signed in; if there is nothing new, or E:\ is not there, it does nothing.

**Networks.** "backend" joins the front door and the app; "model" joins the app and the model server. Both are private Docker networks with no way out. The app and the model server are on private networks only.

### 4.3 Inside the app

| Part | What it is responsible for |
|---|---|
| **Pages** | Family side: sign-in ("who are you?" then PIN or password), chat, my past chats. Parent side: the "needs a look" list, reading any conversation, accounts (add, disable, unlock, reset PIN/password, age band), settings, status. Plain web pages with a little script; nothing is loaded from the internet. |
| **Accounts and sessions** | Checks PINs and passwords (stored only as slow one-way hashes), locks an account for a few minutes after repeated wrong tries, keeps track of who is signed in on which browser, signs people out when idle. Lets a child change their own PIN or password, or switch between the two, after entering the current one; lets the parent reset it. Two kinds of account: *chat accounts* (the three children, and the parent's own chat account), which work on the family side, and the single *parent account* (password only), which works on the parent side only — so the parent password is never typed on a device on the wifi. |
| **Chat** | Runs a conversation: takes the child's message, assembles what the model is shown (the rules for that child's age band plus the recent part of this conversation only), passes it through the guardrails and the model, stores the result. Produces the answer in the background, so it is saved even if the tablet goes to sleep while waiting. |
| **Guardrails** | Decides, for every message in and every answer out, one of: *fine*, *refuse*, or *point to a grown-up*. Three layers: (1) fixed rules — word and pattern lists, length limits — fast and predictable; (2) the safety model, a small model built for classifying text as safe or unsafe, which catches what word lists miss; (3) the age-band instructions given to the chat model itself. Every refusal or redirection is recorded and puts the conversation on the parent's "needs a look" list. Section 6 designs this properly. |
| **Model gateway** | The only part that talks to the model server. Keeps the one-at-a-time queue ("you're next"), enforces time limits, keeps both models loaded, notices when the model server is down. Because it is the single point of contact, changing the model — or where Ollama runs — touches nothing else. |
| **Archive** | The database (SQLite, a single file). Holds accounts, conversations, every message with its time and author, what the guardrails decided about it — including messages that were refused, and answers that were withheld, which only parents can see — and a log of parent actions. Also owns export (a child's conversations as plain text) and deletion (a conversation, or a child's whole history). Section 5 designs the tables. |
| **Backup** | Once a day — when the host PC starts or wakes, if the last one is more than a day old — and whenever a parent presses the button, writes a complete, consistent snapshot of the database, **encrypts it** (section 4.4), and leaves it on the internal drive for the backup copier to pick up. Restoring from a snapshot is a documented command (section 8). Note that something deleted from the archive still exists in older snapshots until they age out. |
| **Status** | One parent page answering "is it working?": models loaded, graphics card in use, newest backup, newest copy on E:\, accounts locked, anything failing. |
| **Set-up** | The first time the system starts, walks the parent — at the host PC — through creating the parent account, the children's accounts and the parent's chat account, and through creating the backup key and saving it in Bitwarden (section 4.4). After that it switches itself off. |

Configuration (which model, the host PC's address, time limits) lives in one plain settings file in the project folder on the host PC. Technical logs stay in Docker's own log; what parents need to see is in the archive and on the status page.

### 4.4 Keys, Bitwarden, and what is encrypted

**Backups.** You asked whether Bitwarden could be used instead of a passphrase. Yes (agreed 20 Nov) — and it allows a better arrangement than a passphrase would:

- Backups are encrypted with a **key pair**: a *locking key* and an *unlocking key*. Anything locked with the first can only be opened with the second. (This is called public-key encryption.)
- The app keeps only the **locking key**. That is enough to encrypt every backup automatically, every day, with nobody present — but not to open any of them.
- The **unlocking key** is a line of text shown to you once, during set-up at the host PC. You save it in Bitwarden (a secure note is the natural place), and the app then forgets it. It is needed only to restore from a backup or to read one.
- The result: the backup files on E:\ are unreadable to anyone without your Bitwarden vault — a child with the drive, or someone with access to the host PC. Even the chatbot itself cannot open them.
- During set-up we do one test restore, pasting the unlocking key from Bitwarden, so you know it works before you rely on it.
- The cost is the same as with a passphrase: if that Bitwarden entry is ever lost, the backups cannot be opened. Bitwarden's own sync and recovery are what protect it.
- The parent password can be generated and kept in Bitwarden too, and filled in from there on the host PC.

Two things I considered and am **not** proposing for version 1:

- *Using a Bitwarden passkey directly as the key.* Browsers have a way for a passkey to produce an encryption key, but whether Bitwarden and your browser support it for a site on your own computer is something I am not sure of, and it would make restoring depend on a browser. The key-pair approach needs nothing but copy and paste.
- *Signing in to the parent pages with a passkey from Bitwarden.* Plausible, but I am not sure it works for a site at a home address like this one; I have noted it for the roadmap (section 10) rather than promising it.

**The live chat database.** You asked whether it can be protected by more than your Windows account password. Partly, and it is worth being precise about what each measure does and does not do.

Who could read it today: anyone signed in to your Windows account (they can reach Docker), and anyone who gets the host PC's disk out and reads it elsewhere. A child on their own standard Windows account cannot; neither can anyone on the wifi.

| Measure | Protects against | Does not protect against | Cost |
|---|---|---|---|
| **Windows device encryption / BitLocker** on the internal drive (Windows 11 often has this on already; we check) | The disk being removed or the host PC stolen | Anyone signed in to your account | None, if it is already on |
| **Lock the screen when you step away** (Win+L) and the kids on their own accounts — already agreed | Casual use of your signed-in session | Someone who knows your Windows password | A habit |
| **Encrypt the chat text inside the database with a key the app keeps on the internal drive** | Reading the file directly, e.g. from a disk image or a copy of Docker's storage | Anyone with your account: they can read the key the same way the app does. With BitLocker on, this adds almost nothing | Some code; no effect on use |
| **Encrypt the chat text with a key that is held only in memory — the "unlock at start" option.** At each start (after a restart of the host PC or of Docker) the app comes up locked; the kids see "resting" until you open the parent page at the host PC and paste the unlock secret from Bitwarden. The secret never touches the disk | Reading the file from disk, Docker's storage, disk images or the host PC's own backups, even by someone with your account — *while the app is not running or not yet unlocked* | Someone with your account **while it is unlocked and running** — they can ask the running app, or pull the key from its memory. This is the limit no software option gets past: whatever can answer the kids can read the chats | You unlock it after every restart (rare on a desk-bound laptop — Windows updates, mostly). Until then the chatbot is down. It no longer "comes back on its own", which softens principle 4 |

**My recommendation:** the first two rows regardless; they cost nothing. Then **build the "unlock at start" option and turn it on** — it makes the stored history genuinely unreadable without a secret from your vault, which is the most that can honestly be done, and its cost is a paste after each restart. If that proves annoying, it is a setting: turning it off leaves the history protected by BitLocker and your account only. The same Bitwarden entry can hold both secrets (backup unlocking key and chat unlock secret) as two lines.

Not worth doing: tying the key to your Windows sign-in (possible in principle, but Docker's Linux layer cannot use it without a Windows-side helper program, which breaks "nothing else installed" for little gain over the option above).

One more lever, separate from encryption: **keep less**. A setting to delete conversations older than, say, a year limits what any break-in could expose. Section 5 will include it.

**Can the running containers themselves be locked?** Not against someone signed in as you. Docker has no password of its own: whoever is allowed to use Docker has full power over every container — they can open a command line inside one, copy files out, read its memory, or start a new container attached to the same storage. On Windows, "allowed to use Docker" means your account (members of the *docker-users* group) and any administrator account — and an administrator can always read everything on a PC. This is the same reason Bitwarden locks its own vault after a while: once you are in the unlocked session, software cannot tell you apart from someone using it. (Docker's paid business features do not change this; as far as I know they protect the PC from containers, not containers from the PC's own user.)

What we *can* do, and will (details in section 7):

- **Keep everyone else away from Docker.** The kids' Windows accounts are standard accounts, not administrators and not in docker-users, so they cannot touch Docker or its storage at all. For this family, this is the lock that matters most, and it is real.
- **Strip the containers down.** No command line or tools inside them, files read-only, no extra privileges. That turns "open a command line and have a look" into something that needs real know-how — a speed bump for a curious teenager at an unlocked PC, not a wall against a determined one.
- **Keep the data unreadable on disk** with the "unlock at start" option above, so the only copy of the key is in memory while it runs.
- **Lock the PC automatically** after a few minutes idle (a Windows setting), on top of Win+L by habit — the equivalent of Bitwarden's vault timeout.

Considered, not recommended: running Docker under a separate Windows account that you do not use day to day. It only helps if your everyday account is *also* turned into a standard (non-administrator) account, because an administrator can reach into the other account anyway; and keeping Docker Desktop running under a second, switched-out account is fiddly, and I am not confident it stays reliable. It is possible if you want it, but it is a bigger change to how you use your PC than the problem justifies.

### 4.5 Who talks to whom

| From → to | How | What crosses |
|---|---|---|
| Family device → front door, family entrance | HTTPS, port 443, over the wifi | Sign-in, messages, answers, a child's own history |
| Any device → front door, set-up page | Plain HTTP, port 80, over the wifi | Only the public part of the home certificate and instructions |
| Browser on the host PC → front door, parent entrance | HTTPS, port 8443, inside the host PC only | The parent pages |
| Front door → app | Inside the private "backend" network; family entrance to the app's family port, parent entrance to its parent port | Everything above. The app tells the two apart by *which of its own ports* the request arrived on — nothing a browser sends can fake that. |
| App → model server | Ollama's own interface, inside the private "model" network | What the model is shown, its answer; text to classify, the verdict |
| App → files | Docker storage on the internal drive | The database; backup snapshots |
| Backup copier → E:\ | File copy | Backup snapshots |
| Backup copier → app | A small receipt file in Docker storage | When the last copy reached E:\ |
| Model fetcher → internet | HTTPS to Ollama's model library | Model downloads, nothing else |

One consequence of how Docker works on Windows: the app cannot see *which device* a request came from — everything appears to come from Docker itself. So sign-in lockouts are per account, not per device, which means a sibling could lock a brother or sister out for a few minutes by guessing wrong on purpose. Locks therefore expire by themselves; section 7 deals with the rest.

### 4.6 One message, start to finish

1. A child types a message and presses Send. The browser sends it over HTTPS to the family entrance; the front door hands it to the app's family side.
2. **Accounts** confirms the browser is signed in as that child and not sending messages unusually fast.
3. **Archive** stores the message straight away — so it is on record even if everything after this fails.
4. **Guardrails, on the way in.** Fixed rules first, then the safety model. If the verdict is *refuse* or *point to a grown-up*, the chat model is never asked: the child gets the prepared reply, the conversation is flagged for parents, and the flow ends here.
5. **Chat** assembles the model's input; **model gateway** puts it in the queue. The child sees "thinking…" (or "you're next").
6. The **chat model** writes its answer. The app holds it; the child does not see it yet.
7. **Guardrails, on the way out.** The same checks, now on the answer. If it fails, the answer is stored for parents only, the child gets the refusal reply instead, and the conversation is flagged.
8. **Archive** stores what the child is shown. The browser, which has been asking "ready yet?" every second, displays it.

The child's device never talks to the model, and never receives anything the guardrails have not passed.

### 4.7 When something goes wrong

| What happens | What a child sees | What a parent sees |
|---|---|---|
| The model server is not running | "I'm resting right now — try again later" | Status page names the cause |
| The app has restarted and is waiting to be unlocked (if decision 18 is on) | "I'm resting right now — try again later" | The parent page asks for the unlock secret |
| The safety model cannot be reached | The same "resting" message. **No unchecked answer is ever shown** (principle 8), and because this is a fault, not something the child did, the conversation is not flagged | Status page warning |
| An answer takes too long | "Something went wrong, try again" | Logged; status page shows repeated time-outs |
| The app restarts mid-answer | "Something went wrong, try again"; the child's message is already saved | Logged |
| Too many wrong PINs | "Too many tries — wait a few minutes or ask a parent" | Account shown as locked; can unlock |
| E:\ is unplugged | Nothing — chat carries on | Status page: "newest copy on E:\ is N days old" |
| The host PC is asleep or away from home | The page does not load | — |

### 4.8 Technology choices

| Piece | Choice | Why | Considered instead |
|---|---|---|---|
| Front door | Caddy | Creates and renews the home certificates by itself; its whole configuration is a few readable lines | nginx (certificates would be made by hand), Traefik (more machinery than we need) |
| App language | Python, with the FastAPI framework | Widely known and readable, so you or someone else can check what the guardrails actually do; all needed libraries are mature | Node.js (equally capable; either would do) |
| Pages | Pages built on the server, plus a little plain JavaScript; no front-end framework and no build step | Fewer parts, loads fast on old tablets, nothing fetched from outside | React or similar (overkill for a handful of screens) |
| Database | SQLite | One file, no database server to run or secure, easily backed up | PostgreSQL (a whole extra container for three users) |
| PIN/password storage | Argon2 hashing | The current standard for storing passwords so they cannot be read back | bcrypt (also fine) |
| Model server | Ollama, official container image, version fixed | Your requirement; version fixed because of the older graphics card (3.1) | — |
| Backup and database encryption | A standard key-pair scheme (the "age" format or equivalent) for backups; a standard authenticated cipher for chat text, library chosen in section 5 | Well-known, reviewed building blocks, nothing invented here | SQLCipher (encrypts the whole database file; a heavier dependency) |
| Safekeeping of secrets | Your Bitwarden vault | Already in your life; the software never calls it | Any password manager would do |
| Packaging | Docker Compose, one file | One command to start everything | — |

### 4.9 Models for the host PC

These are starting candidates, not final choices. **All sizes and speeds are from my general knowledge, not measured on your machine, and the list of available models changes quickly** — we check what is current when we install, and pick by testing.

- **Chat model** — must fit in 4 GB of graphics memory *including* roughly 0.5–1 GB of working space for the conversation, so the download should be no more than about 2.5 GB: a model of about 3 billion parameters. Candidates I know: Llama 3.2 3B (about 2 GB), Qwen 2.5 3B (about 2 GB), Phi-4 mini (about 2.5 GB, a tight fit). Gemma 3 4B (about 3.3 GB) would most likely not fit entirely and so run slowly. We choose by running each against the guardrail test list (section 9) and a set of ordinary kid questions, and keeping the one that behaves best.
- **Safety model** — Llama Guard 3 in its 1B size (about 1.6 GB) is built for exactly this job: given a message, answer "safe" or "unsafe" with a category. It would run on the processor, adding (my estimate) one to a few seconds to each check. Two cautions: it judges general harm (violence, sexual content, self-harm, hate and so on), not "is this right for a ten-year-old", so the age-specific part still comes from the fixed rules and the chat model's instructions; and if it proves too slow on the processor, the alternative is to have the chat model do a second pass as its own checker. Section 6 decides, with measurements.
- **An honest limit:** a 3B model is good at simple questions, explanations, stories and word games, and noticeably weaker at multi-step maths and precise facts. The 14-year-old may find it limited for schoolwork. A larger model would not fit the graphics card and would answer several times more slowly. I suggest we accept this for version 1 and see how it is actually used.

### 4.10 What can only be confirmed on the host PC

None of these could be tested where this document was written. Each is a first-run check with a known fallback.

| To confirm | If it does not hold |
|---|---|
| Docker Desktop passes the GTX 1050 Ti through to the Ollama container, with the Ollama version we fix on | Run Ollama on Windows directly (section 4.2), or on the processor only (slow) |
| A 3B model fits entirely on the card and answers at an acceptable speed (Windows can silently overflow graphics memory into ordinary memory, which is very slow; there is a driver setting to prevent it) | Choose a smaller model or a more compressed version of it |
| The chat model on the graphics card and the safety model on the processor stay loaded side by side | Run the safety model in a second, processor-only model server, or use the chat model as its own checker (section 4.9) |
| The safety model on the processor adds only a few seconds | Use the chat model as its own checker |
| The parent entrance really is unreachable from another device on the wifi | Do not ship until it is; this one has no "accept it" option |
| Windows Firewall lets the family entrance through on the home (Private) network only | Tighten the firewall rules by hand; steps will be in section 8 |
| iPhone/iPad, Android and the host PC's own browser accept the home certificate, including straight after the host PC wakes from a long sleep | Adjust how the certificates are issued and how long they last (section 7) |
| Everything comes back by itself after a restart, after sleep, and with E:\ unplugged — and after sleep the chat model is still on the graphics card, not quietly running on the processor | Have the app restart the model server when it notices; fix anything else before relying on it |
| The backup copier can write to E:\ when the drive was plugged in after Docker started | Copy the snapshots out from the Windows side instead, which needs no link between Docker and E:\ |

---

## Decisions so far

| # | Decision | Status |
|---|---|---|
| 1 | Three children, aged 10, 12 and 14; each with their own login; an age band per child | Agreed |
| 2 | Host PC: Windows 11 laptop, i7-8750H, 32 GB RAM, GTX 1050 Ti (4 GB); external drive E:\; stays on the desk | Given |
| 3 | Sign-in by PIN or password; each child chooses and can change it; the parent can reset it | Agreed |
| 4 | HTTPS with a home certificate | Agreed |
| 5 | Parents can read every conversation; children can reopen their own | Agreed |
| 6 | Parent pages reachable only from the host PC | Agreed |
| 7 | No memory across conversations, for now | Agreed |
| 8 | Devices are sometimes swapped or borrowed, so identity comes from the login, not the device | Agreed |
| 9 | Out-of-scope list (section 1.4) | Agreed |
| 10 | Ollama runs in a container with the graphics card passed through | Agreed |
| 11 | Live chat history on the internal drive; daily backups to E:\ | Agreed |
| 12 | Models on the internal drive for now; their location is a setting so they can move to E:\ | Agreed |
| 13 | A second small "safety model" as one guardrail layer | Agreed |
| 14 | App in Python/FastAPI, server-built pages, SQLite, Caddy | Agreed |
| 15 | One parent account, password-only, usable only at the host PC; the parent also has an ordinary chat account | Agreed |
| 16 | Kids use their own Windows accounts on the host PC | Agreed |
| 17 | Backups encrypted with a key pair; the unlocking key is kept in Bitwarden (section 4.4) | Agreed |
| 18 | The chat text in the live database is encrypted with a key held only in memory; the parent unlocks the app at the host PC after each restart, with a secret from Bitwarden; switchable off | **Proposed — please confirm** |
| 19 | Windows device encryption (BitLocker) on the internal drive, screen lock when away | Recommended; nothing to build |
| 20 | Containers stripped down (no command line inside, read-only, no extra privileges); kids' accounts kept out of Docker; automatic screen lock. Running containers cannot be locked against your own signed-in account | Proposed — part of section 7; nothing for you to decide unless you want the separate-account option |

## Open questions

- **Protecting the live database (decision 18):** build the "unlock at start" option and have it on by default — yes or no?
- **What next?** The remaining sections are listed below. My suggestion is guardrails (section 6) next, since it is the heart of the project and shapes the data model, then security (section 7).

---

## Sections still to be written

- **Section 5** — Data model (users, conversations, messages, settings) and archive format
- **Section 6** — Guardrails in detail (age bands, persona, input/output checks, fallback, parent review)
- **Section 7** — Security in detail (authentication, sessions, HTTPS, rate limiting, container hardening, threat list)
- **Section 8** — Deployment and operations (install steps, compose file layout, backup, restore, updates, troubleshooting)
- **Section 9** — Testing plan (guardrail test cases, device matrix)
- **Section 10** — Roadmap / version 2 candidates (already noted: memory across conversations; time limits; allowing one named parent device; passkey sign-in for the parent pages)

---

## Glossary

- **Ollama** — a program that runs language models on your own computer and lets other programs ask it questions.
- **Model / LLM** — the language model itself, the file that does the "thinking". A "small" one has a few billion parameters and fits on a normal PC.
- **System prompt** — the standing instructions given to the model before every conversation ("you are a helpful assistant for children; never…").
- **Docker / container** — a way of packaging a program with everything it needs so it runs the same on any PC; a "container" is one such packaged program while it runs. **Docker Compose** starts several containers together from one file.
- **Reverse proxy** — the front door: the one program that listens on the network, handles the encryption, and passes requests inward to the app.
- **HTTPS / certificate / certificate authority** — HTTPS is the encrypted connection that gives the padlock in the browser. A certificate is what proves the site is who it says; a certificate authority is what issues certificates. Public websites use big public authorities; a home setup makes its own tiny one, and each device is told once to trust it.
- **SQLite** — a database that lives in a single ordinary file; no server to run.
- **GPU / graphics memory (VRAM)** — the graphics card and its own memory. Language models run far faster on a graphics card than on the processor, but only if the whole model fits in the card's memory.
- **GPU passthrough** — letting a container use the PC's graphics card.
- **WSL2** — the Linux layer built into Windows that Docker Desktop runs containers in.
- **Safety model (classifier)** — a small language model whose only job is to label a piece of text safe or unsafe.
- **Hash** — a one-way scramble of a password or PIN; the app stores the scramble, never the password itself.
- **localhost / 127.0.0.1** — a computer's address for talking to itself; something listening only there cannot be reached from other devices.
- **Port** — a numbered door on the PC that network connections arrive at. Opening as few as possible keeps the rest of the PC hidden.
- **Age band** — a group of ages that share the same rules, for example 9–11, 12–13 and 14–16. The actual bands are set in section 6.
- **Session** — the app's memory that a particular browser has signed in as a particular person, until they sign out or it times out.
- **Firewall** — the part of Windows that decides which network connections are allowed in.
- **Public-key encryption (key pair)** — encryption with two matching keys: one that can only lock, one that can only unlock. The app holds the locking key; you hold the unlocking key.
- **Bitwarden** — your password manager; here it keeps the parent password, the key that unlocks backups and, if chosen, the secret that unlocks the chat history after a restart.
- **Web app** — a website built to behave like an app: added to the home screen, it opens full-screen with its own icon.
- **Host PC** — your Windows 11 laptop, the computer the chatbot runs on.
- **Administrator / standard account** — Windows account types. An administrator can change anything on the PC, including other accounts' files; a standard account cannot.
- **docker-users** — the Windows group whose members are allowed to control Docker, and so every container.
- **BitLocker** — Windows' built-in way of encrypting a whole drive.
- **Docker's storage** — the private area on the internal drive where Docker keeps containers' data; it is not a normal folder you can browse in Explorer.
