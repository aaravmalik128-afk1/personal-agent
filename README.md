# personal-agent

Apna chhota personal agent, jo aapko Telegram pe message karta hai. Free model
API (Gemini free tier ya OpenRouter ke `:free` models), apni memory, aur koi
server nahi chahiye - GitHub Actions khud Telegram se messages utha leta hai.

Card ki zarurat nahi, koi telemetry nahi.

## Do tareeke

| | **v2: GitHub Actions (default)** | **v1: polling process** |
| --- | --- | --- |
| Kahan chalta hai | GitHub runner, har 5 minute | ek chhoti VM / laptop, 24x7 |
| Server chahiye | **nahi** - koi port, domain, SSL nahi | haan |
| Jawab ka time | **~5 minute** | 2-10 second |
| State | Supabase (Postgres) | local file |
| Kharcha | public repo = Actions minutes free | VM ka |
| Setup | 10-15 minute | 5 minute |

Dono ek hi `agent/` code chalate hain - turn logic, tools, safety gate sab same.

## v2 kaise chalta hai

```
GitHub Actions (cron: har 5 minute)
   1. python -m agent.jobs.poll
   2. Telegram getUpdates -> jo naya hai (offset Supabase me)
   3. Supabase se us chat ki history + pending confirmation
   4. model + tools (v1 ka AgentRuntime, wahi safety gate)
   5. jawab seedha Telegram pe
   6. history wapas Supabase me, offset aage, job band
```

Na webhook, na public URL, na koi service jo 24x7 chale. GitHub ka runner hi
aapka server hai.

## v2 setup (10-15 minute)

### 1. Supabase (free, card nahi)

1. supabase.com pe project banao.
2. SQL Editor me `db/schema.sql` ka poora content paste karke Run karo.
   Chaar tables banti hain: `conversations`, `memory_entries`, `bot_state`,
   `inbox`. RLS on rehti hai.
3. Settings -> API se **Project URL** aur **`service_role` key** copy karo.

`service_role` key RLS bypass karti hai. Wo sirf GitHub secret me jaati hai -
kabhi repo me ya kisi public jagah nahi.

### 2. Repo + secrets

Repo public rakho (free Actions minutes), phir `Settings -> Secrets and
variables -> Actions`:

Secrets:

| Secret | Kya |
| --- | --- |
| `TELEGRAM_BOT_TOKEN` | BotFather ka token |
| `TELEGRAM_ALLOWED_CHAT_IDS` | Aapka chat id (comma se zyada) |
| `SUPABASE_URL` | Project URL |
| `SUPABASE_SERVICE_KEY` | `service_role` key |
| `GEMINI_API_KEY` **ya** `OPENROUTER_API_KEY` | model key |

Variables (public hote hain - secret mat daalo):

| Variable | Default |
| --- | --- |
| `MODEL_PROVIDER` | `gemini` |
| `GEMINI_MODEL` | `gemini-3.8-flash` |
| `OPENROUTER_MODEL` | khaali - `:free` model id daalo |
| `MAX_STEPS` | `6` |

### 3. Webhook hata do

`getUpdates` aur webhook ek saath nahi chal sakte. Agar pehle kabhi webhook
set kiya tha to hatao:

```bash
curl -X POST "https://api.telegram.org/bot<TOKEN>/deleteWebhook"
```

Warna job HTTP 409 pe fail hoga (error message me yahi hint aayega).

### 4. Test

Telegram pe bot ko message karo. Actions -> "agent-turn" me run dikhega, aur
~5 minute me jawab aa jaayega. Kuch na aaye to:

- Actions -> run -> log dekho (`getUpdates`, `update_handled`, `turn_ok`)
- Supabase -> `bot_state` me `telegram_offset` badh raha hai?
- Supabase -> `conversations` me aapka chat_id hai?
- `TELEGRAM_ALLOWED_CHAT_IDS` me chat id sahi hai? (galat id = chup-chaap ignore)

## Do cron sachchaiyan (padh lo)

1. **Jawab ~5 minute me aata hai, kabhi 10-15 minute me.** GitHub ka cron
   best-effort hai: minimum 5 minute, par busy time me run late start hota hai.
   Turant jawab chahiye to neeche wala fast path lagao ya v1 chalao.
2. **Public repo me GitHub scheduled workflows ko 60 din repo activity ke baad
   band kar deta hai.** Mahine me ek commit (ya README me chhota edit) usse
   zinda rakhta hai. Band ho jaaye to Actions tab se workflow dobara enable kar
   do - messages tab tak queue me nahi rukte, bas jawab nahi aayega.

## Optional fast path: dispatcher (seconds instead of minutes)

Repo me `dispatcher/` hai - ek chhoti service jo Telegram webhook leti hai,
message Supabase ke `inbox` table me daalti hai, aur `repository_dispatch` se
turant ek run trigger kar deti hai. Isse jawab 5 minute ki jagah seconds me
aata hai.

Ye **optional** hai. Iske liye ek chhoti VM + HTTPS chahiye (Cloudflare Tunnel
ya Caddy). Aapke paas Cloudflare account hai par API token nahi, isliye ye
setup ka hissa nahi hai - jab mann kare tab jodo:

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

- **Cold start + cron delay:** ~5 minute typical, 10-15 minute possible.
- **Har job ka ceiling 6 ghante** (GitHub platform limit). Hum
  `timeout-minutes: 10` rakhte hain, isliye kabhi paas nahi aate.
- **File tools per-run hain.** `file_write` runner pe likhta hai, run khatam
  hote hi chala jaata hai. Permanent cheez `memory_append` me daalo.
- **Supabase free project** inactivity pe pause ho sakta hai. Bot chup ho jaaye
  to dashboard me project ka status dekho.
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
- **Do keys, do jagah.** `service_role` sirf Actions me. (Optional dispatcher ke
  paas sirf `anon` key hoti hai, jise RLS `inbox` me insert ke alawa kuch nahi
  karne deti.)
- **Confirmation gate.** `outbound` (kisi ko kuch bhejna) aur `money` (paisa)
  side effect wale tools model ke kehne se nahi chalte. Runtime khud inline
  button se poochta hai; "Nahi" pe cancel. Pending confirmation Supabase me
  save hoti hai, isliye agle run me bhi button kaam karta hai.
- **Permission tiers.** Teen tier hain, aur ye code me enforce hote hain (prompt
  me nahi - model inhe badal nahi sakta):
  - **owner** (`TELEGRAM_ALLOWED_CHAT_IDS`) - sab kuch: model, saare tools,
    confirmation flow.
  - **trusted** (`TELEGRAM_TRUSTED_CHAT_IDS`) - model se baat kar sakte hain,
    par sirf read-only tools (`memory_search`, `memory_recent`, `file_read`,
    `file_list` - `TRUSTED_TOOLS` se badlo). Likhte nahi, bhejte nahi.
  - **stranger** - model call hi nahi hota (token bhi nahi lagta). Ek canned
    jawab, aur owner ko din me ek line: "Naya chat 999 ne likha: ...".

  Jab tak koi owner set nahi hai, bot pehle message karne wale ko uska chat id
  bata deta hai - warna setup hi nahi ho sakta.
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

214 tests, **koi network nahi, koi API key nahi** (model mock, Telegram aur
Supabase nakli). Cover: memory, tool dispatch, workspace sandbox, confirmation
gate, poora turn, allowlist, commands, config, Supabase client, store
serialization, dispatcher webhook, worker ka turn, aur poll mode (offset,
duplicate, unknown chat, callback, webhook conflict).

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
  supabase.py       chhota PostgREST client
  store.py          v2: conversations, memory, pending, bot_state
  jobs/poll.py      v2 primary: getUpdates -> turn -> offset -> ek task step
  jobs/task.py      ek task ka ek step + progress message
  jobs/turn.py      v2: ek turn (poll aur dispatcher dono use karte hain)
  models/           base, gemini, openrouter, mock
  tools/            base (registry + policy), webfetch, browser, browser_worker,
                    files, memory_tool, task_tool
dispatcher/main.py  optional fast path: webhook -> repository_dispatch
db/schema.sql       Supabase tables + RLS
.github/workflows/agent-turn.yml
deploy/             systemd units (v1 + dispatcher)
tests/              214 tests
install.sh          v1 one-command install
Dockerfile          v1 container
```

## License

MIT. Dekho `LICENSE`. `NOTICE` me un MIT projects ka credit hai jinka approach
padha gaya (code copy nahi kiya).
