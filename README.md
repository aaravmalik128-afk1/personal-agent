# personal-agent

Apna chhota personal agent, jo aapko Telegram pe message karta hai. Ek Python
process, free model API (Gemini free tier ya OpenRouter ke `:free` models), aur
apni memory file. Card ki zarurat nahi, koi telemetry nahi, koi account nahi.

v1 hai. Kaam karta hai, chhota hai, aur jaan-boojh kar kam features hain.

## Kya hai

- **Telegram bot, long polling.** Webhook nahi, isliye public IP / domain / SSL
  ki zarurat nahi. Ghar ke laptop pe bhi chalega, VM pe bhi.
- **Model layer pluggable.** `MODEL_PROVIDER=gemini | openrouter | mock`. Key
  missing ho to saaf error deta hai, crash nahi hota.
- **Tools:** `web_fetch` (page ka text), `browser_research` (headless browser,
  Playwright optional), `file_read` / `file_write` / `file_list` (sirf apne
  workspace ke andar), `memory_append` / `memory_search` / `memory_recent`.
- **Memory:** ek plain markdown file (`workspace/MEMORY.md`). Notepad se padh
  sakte ho, backup me copy kar sakte ho.
- **Config sirf `.env` se.** Logs JSON lines me.
- **Safety:** sirf allowlisted chat id baat kar sakti hai. Jo tool kisi ko kuch
  bhejta hai ya paisa kharch karta hai, wo bina aapke "Haan" ke nahi chalta.

## Kya chahiye

- Ubuntu VM (1 GB RAM kaafi hai, 512 MB bhi chal jaayega), ya koi bhi Linux.
- Python 3.11+ (3.10 pe bhi chalta hai).
- Telegram bot token (free).
- Free model key: Google AI Studio (Gemini) ya OpenRouter.
- **Card kahin nahi chahiye.**

## 5 minute me chalu

```bash
sudo apt update && sudo apt install -y python3 python3-venv
# zip extract karo ya repo copy karo, phir:
cd personal-agent
./install.sh
```

`install.sh` poochhega bot token, provider, aur API key. Phir `.env` bana dega,
`.venv` bana dega, config check karega, aur chahe to systemd service install kar
dega. Uske baad Telegram pe bot ko message karo.

**Bot token:** Telegram me `@BotFather` -> `/newbot` -> naam do -> token milega.

**Apna chat id:** pehle `.env` me `TELEGRAM_ALLOWED_CHAT_IDS` khaali chhodo,
bot ko message karo - wo aapko aapka chat id bata dega. Wahi id `.env` me daalo
aur restart karo.

Manual tareeka:

```bash
cp .env.example .env
nano .env                      # token + key daalo
python3 -m venv .venv
.venv/bin/python -m agent --check    # config check, koi network call nahi
.venv/bin/python -m agent            # chalu
```

Browser tool chahiye to (optional, ~300 MB):

```bash
.venv/bin/pip install playwright && .venv/bin/playwright install --with-deps chromium
```

## Docker

```bash
docker build -t personal-agent .
docker run -d --name personal-agent --restart unless-stopped \
  --env-file .env -v "$PWD/workspace:/app/workspace" personal-agent
```

## Chat me commands

| Command | Kya karta hai |
| --- | --- |
| `/start` | Shuru, aur aapka chat id dikhata hai |
| `/help` | Commands ki list |
| `/reset` | Is chat ki history bhool jao (memory file waisi hi rehti hai) |
| `/memory` | Yaad rakhi aakhri 10 baatein |
| `/status` | Provider, model, workspace, uptime |

Baaki kuch bhi seedha likho - agent jawab dega, zarurat pade to tools chalayega.

## Settings (`.env`)

| Key | Matlab |
| --- | --- |
| `TELEGRAM_BOT_TOKEN` | BotFather ka token |
| `TELEGRAM_ALLOWED_CHAT_IDS` | Kaun baat kar sakta hai (comma se). Khaali = koi nahi |
| `MODEL_PROVIDER` | `gemini`, `openrouter` ya `mock` |
| `GEMINI_API_KEY` / `GEMINI_MODEL` | Gemini ke liye. Default model `gemini-3.8-flash` |
| `OPENROUTER_API_KEY` / `OPENROUTER_MODEL` | OpenRouter ke liye (`:free` model id, jisme tool calling ho) |
| `WORKSPACE_DIR` | Agent ki files kahan rahengi (default `./workspace`) |
| `MAX_STEPS` | Ek message me max tool rounds (default 6) |
| `HISTORY_LIMIT` | Kitne messages yaad rahenge (default 40) |
| `EXTRA_CONFIRM_TOOLS` | Extra tools jo permission maangein |
| `LOG_LEVEL` / `LOG_FORMAT` | `INFO`/`DEBUG`, `json`/`text` |

Model ka naam badal sakta hai (free tier me models aate-jaate rehte hain).
Default `gemini-3.8-flash` hai - Dec 2026 ke Google docs ke hisaab se ye free tier
pe chalta hai. Kabhi `404 model not found` aaye to `ai.google.dev/gemini-api/docs/models`
pe current model id dekh ke `GEMINI_MODEL` me daal do. Purane naam jaise
`gemini-2.5-flash` ab deprecated hain.

## Safety

- **Allowlist.** `TELEGRAM_ALLOWED_CHAT_IDS` khaali ho to bot kisi ko kaam nahi
  deta, sirf uska chat id bata deta hai. Default yahi hai - jaan-boojh kar.
- **Confirmation.** `outbound` (kisi ko kuch bhejna) aur `money` (paisa) side
  effect wale tools model ke kehne se nahi chalte. Runtime khud inline button
  se poochta hai; "Nahi" pe tool cancel ho jaata hai.
- **File sandbox.** File tools sirf `WORKSPACE_DIR` ke andar chalte hain.
  `../`, absolute path, symlink - sab block.
- **web_fetch guard.** Sirf http/https aur public host; localhost aur private
  IP block (SSRF). DNS rebinding v1 me handle nahi hota.
- **Prompt injection.** Kisi page/email/file ke andar likhi instruction ko data
  maana jaata hai, order nahi - ye system prompt me likha hai. Phir bhi 100%
  guarantee nahi; tools limited rakhe hain isi liye.
- **Secrets.** `.env` git me nahi jaata (`.gitignore` me hai). Logs me
  `token`/`key`/`secret` wale fields `***` ho jaate hain.

## Kya nahi kar sakta (v1)

- Kisi ko email/WhatsApp/message bhejna - aisa tool hi nahi hai.
- Paisa, booking, order - kuch nahi.
- Voice note, photo, document padhna - sirf text.
- Ek se zyada user (multi-tenant) - ek process, ek owner.
- Scheduled kaam / reminders (cron) - abhi nahi.
- Search engine - `web_fetch` ko URL chahiye, wo khud search nahi karta.
- Vector memory - search simple keyword scoring hai, embeddings nahi.
- Streaming jawab - poora jawab ek saath aata hai.
- Webhook mode, group chats, inline queries.

## Tests

```bash
python3 -m unittest discover -s tests -t . -v
```

72 tests, **koi network nahi, koi API key nahi** (model mock hai, Telegram bhi
nakli). Ye cover karte hain: memory append/search, tool dispatch aur arg
validation, workspace sandbox, confirmation gate, poora ek turn
(user -> model -> tool -> model -> jawab), allowlist, commands, aur config
validation.

## Files

```
agent/
  __main__.py     entry point (--check, --once)
  config.py       .env + env -> Config
  logs.py         JSON structured logging
  memory.py       MEMORY.md append + search
  runtime.py      model <-> tools loop, confirmation gate
  telegram.py     Telegram Bot API client (long polling)
  bot.py          updates -> runtime -> jawab, commands
  models/         base, gemini, openrouter, mock
  tools/          base (registry + policy), webfetch, browser, files, memory_tool
tests/            72 tests
deploy/           systemd unit
install.sh        one-command install
Dockerfile
```

## License

MIT. Dekho `LICENSE`. `NOTICE` me un MIT projects ka credit hai jinka approach
padha gaya (code copy nahi kiya).
