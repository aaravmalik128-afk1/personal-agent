# personal-agent

Apna chhota personal agent, jo aapko Telegram pe message karta hai. Free model
API (Gemini free tier ya OpenRouter ke `:free` models), apni memory, aur koi
server nahi chahiye - GitHub Actions khud Telegram se messages utha leta hai.

Card ki zarurat nahi, koi telemetry nahi.

## Do tareeke

| | **v2: GitHub Actions (default)** | **v1: polling process** |
| --- | --- | --- |
| Kahan chalta hai | GitHub runner, ek job ~5.5 ghante | ek chhoti VM / laptop, 24x7 |
| Server chahiye | **nahi** - koi port, domain, SSL nahi | haan |
| Jawab ka time | **~3 second** (poller chalu ho to) | 2-10 second |
| State | repo ki `agent-state` branch (encrypted) | local file |
| Kharcha | public repo = Actions minutes free | VM ka |
| Setup | 10-15 minute | 5 minute |

Dono ek hi `agent/` code chalate hain - turn logic, tools, safety gate sab same.

## v2 kaise chalta hai

```
GitHub Actions (ek job, ~5.5 ghante chalta hai)
   1. `agent-state` branch se state laao (STATE_KEY se decrypt)
   2. python -m agent.jobs.daemon -> getUpdates long poll (25s wait)
   3. message aaya -> us chat ki history + pending confirmation (state file se)
   4. model + tools (v1 ka AgentRuntime, wahi safety gate)
   5. jawab seedha Telegram pe (~3 second me)
   6. har message ke baad state `agent-state` branch pe save
   7. 330 minute baad job khud exit -> agla run turant shuru
```

Na webhook, na public URL, na koi service jo 24x7 chale. GitHub ka runner hi
aapka server hai.

## v2 setup (10-15 minute)

Koi Supabase nahi, koi doosra signup nahi. Sirf repo + GitHub secrets.

### 1. Repo + secrets

Repo public rakho (free Actions minutes), phir `Settings -> Secrets and
variables -> Actions`:

Secrets:

| Secret | Kya |
| --- | --- |
| `TELEGRAM_BOT_TOKEN` | BotFather ka token |
| `STATE_KEY` | state ko encrypt karne ki random key (neeche command) |
| `NVIDIA_API_KEY` **ya** `GEMINI_API_KEY` **ya** `OPENROUTER_API_KEY` | model key (ek kaafi hai) |

`STATE_KEY` khud banao, kahin copy-paste mat karo (ek hi jagah rahegi - secret
me):

```bash
openssl rand -base64 32
```

Variables (public hote hain - secret mat daalo):

| Variable | Default |
| --- | --- |
| `MODEL_PROVIDER` | `auto` - jo key mili hai wahi (nvidia, phir gemini, phir openrouter) |
| `NVIDIA_MODEL` | `nvidia/nemotron-3.5-bolt-e4b` |
| `GEMINI_MODEL` | `gemini-3.8-flash` |
| `OPENROUTER_MODEL` | khaali - `:free` model id daalo |
| `MAX_STEPS` | `6` |
| `OWNER_AUTOBIND` | `true` |
| `BROWSER_ENABLED` | on (`false` karo to Playwright install nahi hota) |

Model providers:

| Provider | Key | Endpoint |
| --- | --- | --- |
| `nvidia` | `NVIDIA_API_KEY` | NVIDIA NIM, `integrate.api.nvidia.com/v1` (OpenAI-compatible) |
| `gemini` | `GEMINI_API_KEY` | Gemini free tier |
| `openrouter` | `OPENROUTER_API_KEY` + `OPENROUTER_MODEL` | OpenRouter `:free` models |
| `mock` | kuch nahi | offline, sirf testing |

NVIDIA pe default model `nvidia/nemotron-3.5-bolt-e4b` hai kyunki uske docs pe
`tools` / `tool_calls` documented hain (agent ko tool calling chahiye). Doosra
model chahiye to `NVIDIA_MODEL` variable badal do - pehle uske docs me tool
calling dekh lena.

### 2. Owner kaun hai

Kuch nahi karna: bot pe **pehla message karne wala hi owner** ban jaata hai,
aur woh chat id `agent-state` branch me save ho jaati hai. Uske baad koi doosra
chat sirf "ye bot private hai" sunta hai, model tak nahi pahunchta.

Apna chat id pehle se fix karna ho to `TELEGRAM_ALLOWED_CHAT_IDS` secret me
daal do (secret jeetta hai), ya `OWNER_AUTOBIND=false` karke wahi secret use
karo.

⚠️ Iska ek risk hai: bot ka username jisne pehle dhoondha, wahi owner ban
jaayega. Bot banao aur turant usse message karo. Ek baar bind hone ke baad
binding kabhi badalti nahi (state me likhi hoti hai).

### 3. Webhook hata do

`getUpdates` aur webhook ek saath nahi chal sakte. Agar pehle kabhi webhook
set kiya tha to hatao:

```bash
curl -X POST "https://api.telegram.org/bot<TOKEN>/deleteWebhook"
```

Warna job HTTP 409 pe fail hoga (error message me yahi hint aayega).

### 4. Test

Telegram pe bot ko message karo. Jawab kuch second me aana chahiye (run
Actions -> "agent-turn" me chalta dikhega). Kuch na aaye to:

- Actions -> run -> log dekho (`poll_start`, `update_handled`, `turn_ok`)
- Run laal hai to upar `::error` line padho - wahi asli wajah batati hai
  (token reject, model key missing, state push fail).
- `agent-state` branch me `telegram_offset` badh raha hai?
- Pehla message karne wale ko owner bana? (`owner_bound` log line)
- Poller chal raha hai? Actions -> "agent-turn" me ek run "in progress" hona
  chahiye. Nahi hai to Run workflow dabao (ya 10 minute me cron khud le aayega).

## State kahan rehta hai

`agent-state` branch, ek hi file `state.json.enc` (+ `state.sha256` - plaintext
ka hash, taaki pata chale state badli ya nahi). File me wahi cheezein hain jo
pehle Supabase me thi: har chat ki history, memory notes, pending
confirmation, Telegram ka offset, owner chat id, task queue.

- **Encrypted, kyunki repo public hai.** Warna tumhari baatein duniya ko
  dikhti. `STATE_KEY` secret se AES-256 (PBKDF2, 200k iterations). Key galat
  ho to run laal hoke rukta hai - chup-chaap khaali state se shuru nahi hota
  (warna owner binding dobara ho jaati).
- **Har run me commit, par sirf tab jab state sach me badli ho** - khaali run
  kuch commit nahi karta. Sab kuch `agent-state` branch pe, `main` pe kuch nahi
  likha jaata.
- **Reliability.** Branch ek normal git ref hai: na eviction, na expiry, na
  size limit, aur purani states ka poora record. Push fail ho (network, ya
  GitHub down) to run laal hota hai aur agla run pichhli achhi state se shuru
  hota hai - kuch messages dobara process ho sakte hain, par state kabhi
  aadhi-adhoori nahi hoti (atomic write + ek hi commit).
- **Limit.** `STATE_KEY` kho gayi to state padhi nahi ja sakti - bot khaali
  state se shuru hoga aur owner binding dobara hogi. Key ko vault me rakh lo.
- **Size.** Memory notes 2000 tak (purane prune hote hain), per chat 80
  messages. State file KB me rehti hai.

Supabase chahiye hi ho (purana setup, ya dispatcher fast path) to
`SUPABASE_URL` + `SUPABASE_SERVICE_KEY` secrets daal do - code pehle Supabase
dekhta hai, warna state file. `db/schema.sql` waisa hi hai.

## Do sachchaiyan (padh lo)

1. **Jawab ~3 second me aata hai - jab tak poller chal raha hai.** Job ghanton
   chalta hai (GitHub ka cap 6 ghante, hum 5.5 ghante pe khud rukte hain) aur
   agla queued run turant shuru hota hai. Us switch ke waqt ~1-2 minute ka gap
   hota hai (naya job: checkout + state restore), aur har ~5.5 ghante me ek
   baar. Us gap me bheja message kho nahi jaata - Telegram use 24 ghante queue
   me rakhta hai, bas jawab thoda late aata hai.
2. **Public repo me GitHub scheduled workflows ko 60 din repo activity ke baad
   band kar deta hai.** Mahine me ek commit (ya README me chhota edit) usse
   zinda rakhta hai. Band ho jaaye to Actions tab se workflow dobara enable kar
   do - messages tab tak queue me nahi rukte, bas jawab nahi aayega.

## Optional fast path: dispatcher (webhook se turant trigger)

Repo me `dispatcher/` hai - ek chhoti service jo Telegram webhook leti hai,
message Supabase ke `inbox` table me daalti hai, aur `repository_dispatch` se
turant ek run trigger kar deti hai. Poller ke saath iska fayda kam hai (long
poll bhi 25 second me message utha leta hai) - ye tab kaam aata hai jab turant
dispatch chahiye.

Ye **optional** hai, aur ab iske liye Supabase bhi chahiye (dispatcher `inbox`
table me likhta hai, jo state file me nahi hai) - isliye default workflow se
`repository_dispatch` trigger hata diya gaya hai. Iske liye ek chhoti VM +
HTTPS chahiye (Cloudflare Tunnel ya Caddy). Aapke paas Cloudflare account hai
par API token nahi, isliye ye setup ka hissa nahi hai - jab mann kare tab jodo:

- `dispatcher/.env.example` -> `.env` (GitHub fine-grained token sirf
  `Actions: Read and write`, aur Supabase **anon** key - service key nahi)
- `deploy/agent-dispatcher.service` systemd me daalo
- `setWebhook` se webhook set karo (README ke purane version me steps the;
  yaad rakho: webhook set karte hi polling band ho jaati hai - dono saath nahi
  chalte)

Bina dispatcher ke bhi sab kuch kaam karta hai - bas dheema.

## Browser tool (Playwright) Actions me

Workflow Playwright + Chromium install karta hai (pehli run ~60-90s, uske baad
cache se kam). Band karna ho to repo variable `BROWSER_ENABLED=false` - phir
`browser_research` sirf install hint deta hai aur baaki sab chalta rehta hai.

Har browser call alag process me chalti hai, aur uska **hard timeout** hota hai
(default 60s, `BROWSER_TIMEOUT` variable se 5-120s ke beech). Time poora hone
par poora process group - worker aur uske Chromium bachche - kill ho jaata hai,
isliye atka hua page 10-minute job limit nahi kha sakta.

## v2 ki honest limits

- **Poller restart gap:** har ~5.5 ghante me ~1-2 minute, jab ek job khatam
  hoke agla shuru hota hai.
- **Har job ka ceiling 6 ghante** (GitHub platform limit). Hum
  `timeout-minutes: 10` rakhte hain, isliye kabhi paas nahi aate.
- **File tools per-run hain.** `file_write` runner pe likhta hai, run khatam
  hote hi chala jaata hai. Permanent cheez `memory_append` me daalo.
- **State push fail** ho to us run ka kaam agle run me dobara ho sakta hai
  (duplicate jawab ka chhota risk). Actions -> run -> "Save state" step dekho.
- **Ek hi owner.** Multi-user nahi.

## v1: polling process (turant jawab, server chahiye)

```bash
cp .env.example .env && nano .env      # token + key
python3 -m venv .venv
.venv/bin/python -m agent --check
.venv/bin/python -m agent              # chalu (systemd: deploy/personal-agent.service)
```

Long polling hai, isliye public IP / domain / SSL ki zarurat nahi. Memory
`workspace/MEMORY.md` me, state local.

## Chat me commands

| Command | Kya |
| --- | --- |
| `/start` | Shuru, aur aapka chat id |
| `/help` | Commands ki list |
| `/reset` | Is chat ki history bhool jao |
| `/memory` | Yaad rakhi aakhri baatein |
| `/status` | Provider, model, workspace, uptime |

## Tools

`web_fetch` (page ka text), `browser_research` (headless Chromium, Playwright
optional), `file_read` / `file_write` / `file_list` (sirf workspace ke andar),
`memory_append` / `memory_search` / `memory_recent`, `task_create` /
`task_status` (lambe kaam ke liye).

## Photo aur voice note

Telegram se photo ya voice note bhejo to agent use samajh leta hai - free route
se, koi paid transcription service nahi:

- **Voice note** -> Gemini se transcribe hota hai, phir wahi text normal turn ki
  tarah chalta hai (tools bhi chalte hain).
- **Photo** -> Gemini photo dekhta hai aur caption ke saath jawab deta hai.
  Photo wale jawab me tools nahi chalte (ek hi model call).
- File Telegram se download hoti hai (`getFile`), 20 MB se badi ho to saaf
  mana kar deta hai.
- `MODEL_PROVIDER=openrouter` ho to free text models photo/voice nahi samajhte -
  tab saaf jawab aata hai: "abhi support nahi". Gemini pe dono chalte hain.

## Memory aur recall

Do tarah ki cheezein yaad rehti hain:

- **Notes** (`memory_entries`) - jo agent ne khud `memory_append` se likha.
- **Purani baatein** (`conversations`) - user ke messages aur agent ke jawab.

`memory_search` dono me ek saath dhoondhta hai (`scope`: `all`, `notes`,
`chats`). Ranking simple aur explainable hai: kitne query words mile (aadhe se
zyada chahiye), kitni baar mile, source ka weight (note > user message > agent
message), aur thodi recency (7 din ke andar +1.5, 30 din ke andar +0.7). Koi
embedding nahi - free tier pe chalta rehna chahiye.

v1 me history process ke andar rehti hai, isliye wahan recall sirf notes pe
chalta hai; current chat ki baat model ko prompt me pehle se milti hai.

## Lambe kaam (task queue)

Ek message ka jawab 10-minute job me nahi aata? Task banao. Agent khud
`task_create` se ek plan queue me daal deta hai (max 12 steps), aur har
5-minute run **ek step** uthata hai:

```
run 1: step 1 -> "Task #3: step 1/4 done. <result ka chhota preview>"
run 2: step 2 -> progress
run 3: step 3 -> progress
run 4: step 4 -> "Task #3 poora ho gaya." + final jawab
```

Har step wahi tools, wahi permission tiers aur wahi confirmation gate use karta
hai - task ke naam pe koi chhoot nahi. State `tasks` table me rehti hai
(`cursor`, `results`), isliye koi bhi run kahin se bhi utha sakta hai. Ek run me
sirf ek step chalta hai, taaki naya message purane task ke peeche na atke.

## Safety

- **Public repo, isliye:** workflow `pull_request` pe kabhi nahi chalta. Fork se
  aaya PR secrets padh sakta hai - public repo me secrets chori hone ka sabse
  aam rasta yahi hai. `on:` me sirf `schedule`, `repository_dispatch` aur
  `workflow_dispatch` hain, aur ek guard step hai jo `pull_request` event pe run
  fail kar deta hai (agar kal koi trigger jode).
- **Secrets sirf Actions Secrets me.** Repo me `.env` nahi, token nahi, key
  nahi. `.gitignore` me `.env` hai.
- **State branch me sirf encrypted bytes.** `state.json.enc` bina `STATE_KEY`
  ke bekaar hai, aur `state.sha256` me sirf ek hash hai. (Purane Supabase setup
  me `service_role` key sirf Actions me jaati hai.)
- **Confirmation gate.** `outbound` (kisi ko kuch bhejna) aur `money` (paisa)
  side effect wale tools model ke kehne se nahi chalte. Runtime khud inline
  button se poochta hai; "Nahi" pe cancel. Pending confirmation state me save
  hoti hai, isliye agle run me bhi button kaam karta hai.
- **Permission tiers.** Teen tier hain, aur ye code me enforce hote hain (prompt
  me nahi - model inhe badal nahi sakta):
  - **owner** (`TELEGRAM_ALLOWED_CHAT_IDS`) - sab kuch: model, saare tools,
    confirmation flow.
  - **trusted** (`TELEGRAM_TRUSTED_CHAT_IDS`) - model se baat kar sakte hain,
    par sirf read-only tools (`memory_search`, `memory_recent`, `file_read`,
    `file_list` - `TRUSTED_TOOLS` se badlo). Likhte nahi, bhejte nahi.
  - **stranger** - model call hi nahi hota (token bhi nahi lagta). Ek canned
    jawab, aur owner ko din me ek line: "Naya chat 999 ne likha: ...".

  Jab tak koi owner set nahi hai, bot pehle message karne wale ko **owner bana
  deta hai** (`OWNER_AUTOBIND`, default on) aur uski chat id state me likh deta
  hai. `OWNER_AUTOBIND=false` ho to wo chat id sirf batata hai, owner nahi
  banata - tab `TELEGRAM_ALLOWED_CHAT_IDS` secret bharo.
- **Dedupe.** Offset + `conversations.last_update_id`: crash ke baad wahi
  message dobara aaye to skip ho jaata hai, double jawab nahi jaata.
- **File sandbox.** File tools workspace ke bahar nahi jaate (`../`, absolute
  path, symlink - sab block).
- **Prompt injection.** Page/email/file ke andar likhi instruction data hai,
  order nahi. Phir bhi 100% guarantee nahi - isliye tools limited hain.
- **Kya nahi kar sakta:** kisi ko email/WhatsApp/message bhejna, paisa, booking,
  voice/photo, group chat, multi-user, search engine, vector memory, streaming.

## Tests

```bash
python3 -m unittest discover -s tests -t . -v
```

253 tests, **koi network nahi, koi API key nahi** (model mock, Telegram aur
state store nakli). Cover: memory, tool dispatch, workspace sandbox,
confirmation gate, poora turn, allowlist, commands, config, Supabase client,
state file (persist, upsert, prune, corrupt file), owner autobind, preflight,
NVIDIA provider, store serialization, dispatcher webhook, worker ka turn, aur
poll mode (offset, duplicate, unknown chat, callback, webhook conflict).

## Files

```
agent/
  __main__.py       v1 entry point (--check, --once)
  config.py         .env + env -> Config
  logs.py           JSON structured logging
  memory.py         file memory + shared keyword scoring
  media.py          photo/voice -> text (Gemini inline data)
  recall.py         notes + purani baatein, ek ranking
  policy.py         owner / trusted / stranger tiers
  runtime.py        model <-> tools loop, confirmation gate, state in/out
  telegram.py       Bot API client + update normaliser
  bot.py            v1: updates -> runtime -> jawab
  supabase.py       chhota PostgREST client (optional backend)
  state.py          v2 state: JSON file (branch me encrypted) ya Supabase
  store.py          v2: conversations, memory, pending, bot_state
  jobs/preflight.py token / webhook / model key / state / owner - saaf errors
  jobs/daemon.py    v2 primary: long poll loop, har message ke baad state save
  jobs/poll.py      ek-baar wala poll (debug ke liye, tests isse use karte hain)
  jobs/task.py      ek task ka ek step + progress message
  jobs/turn.py      v2: ek turn (poll aur dispatcher dono use karte hain)
  models/           base, gemini, openrouter, nvidia, mock
  tools/            base (registry + policy), webfetch, browser, browser_worker,
                    files, memory_tool, task_tool
.github/scripts/save-state.sh  state ko encrypted commit karke branch pe push
dispatcher/main.py  optional fast path: webhook -> repository_dispatch
db/schema.sql       Supabase tables + RLS
.github/workflows/agent-turn.yml
deploy/             systemd units (v1 + dispatcher)
tests/              253 tests
install.sh          v1 one-command install
Dockerfile          v1 container
```

## License

MIT. Dekho `LICENSE`. `NOTICE` me un MIT projects ka credit hai jinka approach
padha gaya (code copy nahi kiya).
