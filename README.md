# Fareed ka Personal Agent (LangGraph) - Phase 1 + Phase 2

Ek single-user personal AI agent. Free tier par chalta hai:
**Render Free + Docker**, **Gemini free API**, **Supabase Postgres (free)**.

## Phase 1 kya karta hai

- Chat karo, jawab token-by-token aata hai (SSE streaming).
- Har chat ka history Supabase mein save hota hai (restart ke baad bhi rehta hai).
- `yaad rakho: ...` likho, to wo baat long-term memory mein save hoti hai aur agle chats mein kaam aati hai.
- Sirf owner (tum) use kar sakte ho: `X-API-Key` header, ya Google login se mila token.
- Roz ki LLM calls ki apni limit (default 200), taaki free quota cross na ho.

Abhi NAHI hai (baad ke phases): Telegram bot, tasks/follow-ups DB.
Dua AI alag app hai; ye repo usse nahi chhoota.

## Phase 2: PDF upload aur search

- Web page ke "Meri PDFs" section mein PDF upload karo (max 20 MB, 100 PDFs tak).
- PDF Supabase Storage ke private bucket `agent-docs` mein jaati hai. Uska text page-wise
  tukdon (chunks) mein toot kar Supabase database (`rag` schema, pgvector) mein jaata hai.
- Chat mein PDF ke baare mein poochho. Agent khud `search_my_pdfs` tool chalata hai aur
  jawab ke saath source deta hai, jaise "(report.pdf, page 3)". Kuch na mile to "docs mein nahi mila".
- Scan wali (sirf photo) PDF mein text nahi hota, uska status "text nahi mila" aata hai. OCR abhi nahi hai.
- Embeddings (text ko numbers mein badalna) Gemini `gemini-embedding-001` se, roz ki alag limit (`DAILY_EMBED_CALL_LIMIT`, default 1000 API calls).
- Supabase settings na hon, ya pgvector band ho, to sirf PDF feature band rehta hai. Chat chalti rehti hai.

Endpoints (sab par owner auth): `GET /v1/docs/status`, `POST /v1/docs/upload`, `GET /v1/docs`,
`DELETE /v1/docs/{id}`, `POST /v1/docs/search`.

Setup (ek baar):
1. Supabase > Database > Extensions > `vector` on karo.
2. Supabase > Project Settings > API Keys se Project URL aur Secret key (`sb_secret_...`) lo.
3. Cloud Run mein `SUPABASE_URL` aur `SUPABASE_SECRET_KEY` daalo (Variables & Secrets). Chat mein kabhi paste mat karo.
4. Bucket aur tables app khud banata hai.

## Phase 2 (aage): web search + router + 20 sawaalon ka test

- **Web search**: Tavily API se. Free plan: 1000 credits har mahine, card nahi chahiye,
  har "basic" search = 1 credit (Tavily ke pricing aur docs pages, 12 Dec 2026 ko dekha).
  Card nahi hai, to limit khatam hone par Tavily sirf error deta hai, bill nahi.
  App apni taraf se bhi roz max 30 web search karta hai (`DAILY_WEB_SEARCH_LIMIT`).
  Tavily 10 second mein jawab na de to search chhod diya jaata hai (`WEB_SEARCH_TIMEOUT_SECONDS`).
  Khabar wale sawaal (news, khabar, samachar, headlines) par Tavily ka news topic aur sirf aaj ki
  khabar (`time_range` day) aati hai. Kuch na mile to pichhla hafta (1 aur credit).
  Telegram par jawab 90 second mein na bane, par search ke links mil gaye hon, to bot wahi links bhejta hai.
- **Router**: har sawaal par pehle rules chalte hain (koi Gemini call nahi):
  - `/pdf sawaal`, `/web sawaal`, `/dono sawaal` likho to wahi jagah.
  - "pdf", "document", "meri report" jaise shabd -> PDF. "latest", "news", "internet",
    "web par", "mausam", "price" -> web. Dono tarah ke shabd -> dono jagah.
  - "namaste", "thanks" -> seedha jawab, koi search nahi.
  - Kuch saaf na ho to Gemini khud chunta hai ki PDF ya web search chahiye (auto).
- Jawab mein source: PDF se "(file.pdf, page 3)", web se "(source: https://...)".
  PDF mein na mile to "docs mein nahi mila", web par na mile to "web par nahi mila".
- **20 sawaalon ka test**: web page par "Test chalao" button. Ye `app/evals/questions.json`
  ke 20 sawaal live agent se poochhta hai aur pass/fail dikhata hai. Pehli baar ek
  kaalpanik PDF `eval-sample.pdf` upload hoti hai. Kharcha lagbhag 25-30 Gemini calls aur 7 Tavily credits.
  Endpoints: `GET /v1/evals`, `POST /v1/evals/run`.

Setup (ek baar):
1. tavily.com par free account banao, dashboard se API key copy karo (`tvly-...` se shuru).
2. Cloud Run > service > Edit & deploy new revision > Variables & Secrets mein
   `TAVILY_API_KEY` naam se daalo. Chat mein kabhi paste mat karo.
3. Key na ho to sirf web search band rehta hai; chat aur PDF chalte rehte hain.

## Google Drive folder se PDFs

PDF ab Google Drive ke ek folder mein rakh sakte ho. Asli file Drive mein hi rehti hai
(Supabase Storage mein copy nahi banti). Supabase mein sirf search index (text ke tukde +
vectors) jaata hai, isliye 500 MB wali limit par bojh kam rehta hai.

Kaise kaam karta hai:
- Cloud Run service ki apni ek Google pehchaan hai, "service account" (ek robot email,
  jaise `123456-compute@developer.gserviceaccount.com`). Tum apna Drive folder us email ke
  saath **Viewer** share karte ho. Koi password, key file ya Google login screen nahi.
- App Drive mein sirf padhta hai (`drive.readonly`). Kuch likhta, badalta ya delete nahi karta.
- Test page par **"Drive se sync karo"** dabao. Sync:
  - nayi PDF: download karke index karta hai
  - Drive mein badli hui PDF: purana index hata kar naya banata hai
  - sirf naam badla: naam update, koi Gemini call nahi
  - folder se hati (ya Trash mein gayi) PDF: uska index hatata hai
  - jo file pehle se upload hai (same content), use dobara index nahi karta
- Ek request mein max 5 PDFs (`DRIVE_SYNC_MAX_FILES`), kyunki Cloud Run par CPU sirf
  request ke dauraan milta hai. Button baaki ke liye khud dobara chalata hai.
- Sirf folder ke andar seedhi rakhi PDFs. Andar ke sub-folders abhi nahi padhe jaate.
- Purani upload wali PDFs pehle jaisi chalti hain (Supabase Storage mein). Upload button bhi chalta hai.
- Drive wali PDF list mein "Drive" link ke saath dikhti hai. Use hatana ho to Drive folder se hatao,
  agli sync mein index bhi hat jaayega.

Endpoints: `GET /v1/docs/drive/status` (folder dikh raha hai? kis email ke saath share karna hai?),
`POST /v1/docs/drive/sync`.

Setup (ek baar):
1. Google Cloud console > APIs & Services > Library > "Google Drive API" > Enable
   (wahi project jisme Cloud Run hai).
2. Cloud Run > service > Security tab: "Service account" ka email copy karo.
3. Google Drive mein folder banao (jaise "Agent PDFs") > Share > wo email daalo > Viewer.
4. Cloud Run mein `DRIVE_FOLDER_ID` daalo: folder ka link ya ID, dono chalega.
5. Test page > "Drive se sync karo".

## Folder structure

```
app/
  main.py            FastAPI app, startup par DB + graph ready karta hai
  config.py          Saari settings (env vars se)
  api/               Endpoints: threads, streaming, Google login
  auth/owner.py      API key, Google token aur JWT check
  graph/             LangGraph: state, graph, router, research, tools, write_flow (/mail, /event)
  approvals/         Phase 5B: write_actions ledger + Approve/Reject (decide)
  web/search.py      Tavily web search
  rag/               PDF: extract, chunk, embed, storage, search
  drive/             Google Drive folder: list, download, sync
  evals/             20 test sawaal + kaalpanik eval-sample.pdf + runner
  llm/               Gemini model (fallback ke saath) + daily limit counter
  db/daily_usage.py  rozana ginti Postgres mein (restart par 0 nahi hoti)
  db/pool.py         Supabase Postgres connection pool
  static/index.html  Chhota test chat page
tests/               Fake model ke saath tests (internet/DB nahi chahiye)
Dockerfile           Ek hi image, Render/Oracle/Cloud Run sab par
.env.example         Kaunse env vars chahiye (sirf naam)
```

## Naye shabd, simple mein

- **Checkpointer**: har chat (thread) ka message history DB mein save karta hai.
- **Store**: long-term memory, jaise "meri chai bina cheeni". Thread badalne par bhi yaad rehta hai.
- **SSE**: server ek hi response mein thoda thoda text bhejta hai, isliye jawab type hota hua dikhta hai.
- **JWT**: ek signed token. Google login ke baad milta hai, phir har request mein bhejte ho.
- **Router**: ek "chauraha" jo sawaal dekh kar raasta chunta hai: PDF, web, dono, ya seedha jawab.
- **Service account**: Google ka robot account. Cloud Run isi naam se Google APIs ko call karta hai.
- **Sync**: Drive folder aur search index ko aapas mein milana (nayi jodo, hati hui hatao).
- **Eval**: pehle se tay sawaal aur unke sahi jawab, taaki har change ke baad check ho ki agent bigda to nahi.

## Step 1: Local par chalao (tumhare computer par)

Ye commands tum khud chalao:

```
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
pytest                           # sab tests pass hone chahiye
cp .env.example .env             # phir .env mein asli values bharo
uvicorn app.main:create_app --factory --reload
```

GitHub par har PR aur main ke push par tests apne aap chalte hain
(`.github/workflows/tests.yml`). PR par hara tick = sab tests pass. Lal cross = kuch toota, merge mat karo.

Browser mein `http://localhost:8000` kholo, OWNER_API_KEY daalo, chat karo.
API docs: `http://localhost:8000/docs`.

## Step 2: Supabase

1. supabase.com par free project banao.
2. Project Settings > Database > Connection string > **Session pooler** (port 5432) copy karo.
3. Wo `DATABASE_URL` mein daalo.
4. Tables khud ban jaati hain (pehli baar server start hone par), `langgraph` naam ke alag schema mein.
   Isse `public` schema (jo Supabase ke REST API par khula hota hai) saaf rehta hai.

## Step 3: Gemini key

Google AI Studio se free API key lo, `GEMINI_API_KEY` mein daalo.
Free limits Google badalta rehta hai, isliye AI Studio mein apni asli limit dekh kar `DAILY_LLM_CALL_LIMIT` set karo.

## Step 4: Render par deploy

1. Render par New > Web Service > is GitHub repo ko chuno.
2. Runtime: **Docker**. Plan: **Free**.
3. Environment tab mein `.env.example` ke saare naam daalo, asli values ke saath.
4. Health check path: `/health`.
5. Deploy. Render ka `PORT` Dockerfile khud utha leta hai.

Note: Render Free 15 minute idle ke baad so jaata hai; pehli request par jaagne mein thoda time lagta hai.

## Step 5: Phase 1 pass hua ya nahi (gate)

- [ ] `pytest` local par pass
- [ ] Render URL par `/health` -> `{"status":"ok"}`
- [ ] Test page par chat ka jawab stream hota hai
- [ ] Server restart ke baad purana chat history dikhta hai
- [ ] `yaad rakho: ...` ke baad naye chat mein bhi wo baat yaad hai
- [ ] Galat API key par 401 aata hai

## Phase 3, PR A: Google connect (Gmail + Calendar, sirf padhna)

Morning brief ke liye app ko tumhare Gmail aur Calendar padhne ki permission chahiye.
Sirf 2 permissions: `gmail.readonly` aur `calendar.readonly`. App mail bhej, delete ya calendar badal nahi sakta.

Ek baar ka setup (sab tum khud karte ho):

1. Usi Google account se login karo jiska Gmail padhna hai (OWNER_EMAIL wala).
2. Google Cloud mein **naya project** banao (Cloud Run wala project mat chhuna).
3. Is naye project mein APIs & Services > Library: **Gmail API** aur **Google Calendar API** Enable karo.
4. Google Auth Platform > Branding/Audience: User type **Personal** chuno. Personal mein sirf banane wala
   account login kar sakta hai, verification nahi chahiye, aur 7 din wala token expiry nahi lagta.
   Ye faisla baad mein badla nahi ja sakta.
5. Clients > Create client > **Web application**. "Authorized redirect URIs" mein wo URI daalo jo test page
   ke Google section mein dikhta hai (jaise `https://<cloud-run-url>/v1/google/callback`).
6. Client ID aur Client secret ko Cloud Run mein `GOOGLE_OAUTH_CLIENT_ID` aur `GOOGLE_OAUTH_CLIENT_SECRET`
   mein daalo (jaise baaki keys daali thi). Deploy.
7. Test page > "Google connect karo" > Google par dono box tick karke khud **Allow** dabao.
8. Agle page par refresh token **sirf ek baar** dikhega. Use Cloud Run mein `GOOGLE_REFRESH_TOKEN` mein daalo. Deploy.
9. Test page > "Google check karo" > "Sab theek" aana chahiye.

Token kabhi revoke karna ho: Google account > Security > Third-party connections > is app ko hatao.

## Phase 5, PR 5A: Google write ki taiyaari (abhi band)

Is PR se user ko kuch naya nahi dikhta. Bas neeche ka saaman ready hota hai, Phase 5B/5C ke liye:

- `GOOGLE_WRITE_ENABLED` (default `false`). Off par sab bilkul aaj jaisa: Google screen sirf 2 read
  permissions maangti hai, aur writers kuch nahi likh sakte.
- On par Google screen 4 permissions maangti hai: upar ki 2 + `gmail.compose` (draft) aur
  `calendar.events` (event). "Google check karo" batata hai ki token mein write permission hai ya nahi.
- `app/google/gmail_write.py`: sirf Gmail **draft** banata hai. Send ka function hi nahi hai.
- `app/google/calendar_write.py`: sirf apne calendar mein **event** banata hai. Guests kabhi nahi,
  `sendUpdates=none`, time IST mein.
- Dono writers abhi kahin jude nahi hain (na chat ke tools, na koi API). Approve wala raasta 5B mein aayega.

Flag abhi on **mat** karna. On karne ke steps Phase 5 blueprint ke "Security aur verification gate" mein hain.

## Phase 5, PR 5B: /mail aur /event, tumhare Approve ke baad (flag abhi bhi band)

Flag `false` (default) par: `/mail` ya `/event` likhne par bas "Write band hai" aata hai. Na Gemini
call, na DB row. Baaki sab aaj jaisa.

Flag `true` hone par (neeche wala gate poora hone ke baad):

1. Test page par likho: `/mail ravi@example.com ko kal ki meeting ka reminder` ya
   `/event kal 5 baje dentist 30 min`.
2. Agent ek preview card dikhata hai (To, Subject, Body / Title, Date, Time) aur **ruk jaata hai**.
   Google ko abhi kuch nahi gaya.
3. **Approve** dabao: Gmail mein sirf DRAFT banta hai (mail jaata nahi), ya calendar mein event
   (koi guest nahi). **Reject** dabao: kuch nahi banta.
4. 15 minute baad Approve = "expire ho gaya", kuch nahi banta. Beech mein naya message bheja to
   purana Approve band ho jaata hai.

Safety jo code mein hai (prompt mein nahi):
- Sirf `/mail` aur `/event` se shuru hota hai. LLM ko koi write tool nahi milta; normal chat, PDF,
  web ya email ka text write shuru nahi kar sakta.
- Mail ka To address command se Python nikalta hai. Command mein exact 1 email hona chahiye.
- Har action ki row `langgraph.write_actions` table mein (startup par khud banti hai, hath se SQL
  nahi). Approve ek atomic claim hai, isliye double-click par bhi Google call ek hi baar.
- Telegram (Phase 5C): `/mail` ya `/event` par preview ke neeche **Approve** aur **Reject** buttons
  aate hain. Click sirf tumhara (TELEGRAM_OWNER_ID), private chat mein maana jaata hai, aur wahi
  atomic claim chalta hai jo test page par. Do baar jaldi tap = ek hi draft/event, doosre tap par
  "Pehle hi ho chuka". Naya message bheja to purane buttons hat jaate hain aur purana Approve kuch
  nahi karta. Buttons ke click Telegram tabhi bhejta hai jab deploy ke baad test page par
  "Telegram jodo" ek baar dabaya ho.

API (Android ke liye bhi):
- `POST /v1/threads/{id}/runs/stream` par `/mail` bhejo: SSE mein `approval_required`
  `{action_id, kind, preview, expires_at}`, phir `done` `{status: "awaiting_approval"}`.
- `POST /v1/threads/{id}/runs/resume` body `{"action_id": "...", "decision": "approve" | "reject"}`
  (owner key ya JWT). Jawab SSE: `token`, phir `done` `{status: "done" | "rejected" | "expired" | ...}`.
  Galat, purana ya pehle se decide hua action = `409`. Write band = `503`.

## Phase 3, PR B: Morning brief

Roz subah 7:00 baje (IST) app tumhara Gmail aur Calendar padhkar ek chhota brief banata hai:

- **Aaj ka calendar**: aaj ki meetings, aur do meetings takraayein to clash
- **Zaroori mails**: pichhle 24 ghante ke unread inbox mails (promotions/social chhodkar)
- **Jawab baaki**: jin mails ka jawab dena lagta hai
- **Kal ka preview**: kal ki pehli meeting

Brief test page ke "Aaj ka brief" section mein dikhta hai. "Abhi banao" button se kabhi bhi bana sakte ho.

Kya Gemini ko jaata hai (`MORNING_BRIEF_EMAIL_MODE`):

| Value | Gemini ko kya jaata hai |
|-------|-------------------------|
| `none` (default) | Mails bilkul nahi, sirf calendar |
| `subject` (tumhara faisla) | Har mail ka subject aur bhejne wale ka naam (naam na ho to email address) |
| `snippet` | Upar wala + mail ki pehli 160 characters |

Mail ka pura text kabhi nahi padha jaata, aur sirf bana hua brief save hota hai (table `langgraph.morning_briefs`).

Kharcha aur bachav:
- Din mein sirf **ek** Gemini call. Scheduler dobara bheje ya button dobara dabao, to save kiya hua brief wapas milta hai.
- Gemini ki roz ki limit poori ho ya Gemini error de, to bina Gemini ke seedhi list banti hai. Agli baar button dabane par Gemini dobara try hota hai.
- Gmail fail ho to sirf calendar se brief banta hai, aur ulta bhi. Dono fail hon tabhi error.
- Mails mein likhi koi "hidayat" Gemini nahi maanta: use sirf data bataya jaata hai, aur brief ke paas koi tool nahi.

### Ek baar ka setup (Cloud Scheduler, sab tum khud karte ho)

Cloud Run wale project mein hi karna hai (Google connect wala naya project nahi).

1. **Service account banao.** IAM & Admin > Service Accounts > Create service account.
   Naam: `brief-scheduler`. Koi role mat do (Continue, Done). Uska email copy karo,
   jaise `brief-scheduler@<project-id>.iam.gserviceaccount.com`.
2. **Cloud Run variables.** Cloud Run > service > Edit & deploy new revision > Variables:
   - `MORNING_BRIEF_EMAIL_MODE` = `subject`
   - `BRIEF_SCHEDULER_SA` = upar wala email

   Deploy.
3. **Test page check.** "Aaj ka brief" > "Abhi banao". Brief dikhna chahiye.
4. **Scheduler job banao.** Cloud Scheduler > Create job (API enable karne ko kahe to Enable):
   - Name: `morning-brief`, Region: `asia-northeast1` (Tokyo)
   - Frequency: `0 7 * * *`, Timezone: India Standard Time (Asia/Kolkata)
   - Target type: HTTP, URL: `https://<cloud-run-url>/v1/jobs/morning-brief`, HTTP method: POST
   - Auth header: **Add OIDC token**, Service account: `brief-scheduler`, Audience: khaali chhodo
   - Retry (optional): Max retry attempts 2
5. Job list mein `morning-brief` ke aage **Force run** dabao. Result "Success" aana chahiye.
   Same din dobara chalane par naya Gemini call nahi hota.

Agar Cloud Run ke liye apna domain lagao, to Scheduler wala URL hi `BRIEF_JOB_AUDIENCE` mein daalo.

Kaun job chala sakta hai: tum (API key ya login), ya sirf `BRIEF_SCHEDULER_SA` wala Scheduler.
Scheduler "force" (dobara banao) nahi kar sakta.

## Phase 3, PR C: Tasks, notes aur follow-ups

Chat mein ye commands likho. Inme Gemini call nahi hota (free quota bachta hai):

| Command | Kaam |
|---|---|
| `/task Ravi ko invoice bhejna` | naya task, number milta hai (jaise #3) |
| `/tasks` | khule tasks ki list |
| `/done 3` | task #3 poora |
| `/note Wifi ka plan 999 ka` | note save |
| `/notes` | pichhle 10 notes |

Morning brief mein 2 naye hisse:

- **Aaj ke tasks**: tumhare khule tasks
- **Follow-up baaki**: tumne mail bheja, 3+ din se jawab nahi aaya (pichhle 14 din ke bheje mails mein se)

Follow-up ke liye Gemini ko sirf kisko (naam), subject aur kitne din jaata hai. Mail ka andar ka text nahi.
`MORNING_BRIEF_EMAIL_MODE=none` ho to follow-ups band rehte hain.

Setup: kuch naya nahi. `tasks` aur `notes` tables app khud banata hai (Supabase "LangGraph Agent" mein).
Chaho to Cloud Run mein `MORNING_BRIEF_FOLLOWUP_DAYS` badlo (default 3, 0 = band).

Dhyan do: brief din mein ek baar banta hai. Aaj ka brief ban chuka ho to naye tasks dekhne ke liye
test page par "Abhi banao" dabao.

## Telegram bot

Agent se phone par Telegram mein baat karo. Bot sirf tumhari baat sunta hai (tumhara Telegram user ID),
baaki sab ko chup-chaap ignore karta hai. Groups mein kaam nahi karta.

Commands: `/task`, `/tasks`, `/done`, `/note`, `/notes` (same jaise test page par), `/brief` (aaj ka brief), `/id`, `/help`.
Write on ho (`GOOGLE_WRITE_ENABLED=true`) to `/mail` aur `/event` bhi, Approve/Reject buttons ke saath (upar dekho).
Baaki kuch bhi likho to normal chat (PDF, web search sab).
Roz subah Cloud Scheduler wala brief Telegram par bhi aata hai (`TELEGRAM_SEND_BRIEF=false` se band).

Setup (ek baar):

1. Telegram mein `@BotFather` kholo, `/newbot` bhejo, naam aur username do (username `bot` par khatam hona chahiye).
   Wo ek token dega. Ye SECRET hai: kisi chat mein paste mat karo.
2. Cloud Run > service > "Edit & deploy new revision" > Variables & Secrets: `TELEGRAM_BOT_TOKEN` = wo token. Deploy.
3. Test page kholo, API key daalo, "Telegram jodo" dabao. Bot ka naam dikhega.
4. Telegram mein apna bot kholo, Start dabao, kuch bhi likho. Bot tumhara user ID (number) bhejega.
5. Cloud Run mein `TELEGRAM_OWNER_ID` = wo number. Deploy.
6. Test page par phir "Telegram jodo" dabao. Telegram mein "Bot jud gaya" message aana chahiye.
   Ab chat karo, ya `/task` aur `/brief` try karo.

Kaise kaam karta hai: Telegram har message Cloud Run ke `/v1/telegram/webhook` par bhejta hai (webhook).
Ek secret header check hota hai jo token se banta hai, to koi aur is URL par fake message nahi bhej sakta.
"Status dekho" button batata hai webhook theek hai ya nahi, aur Telegram ka aakhri error.

## Phase 6A: alag Web aur Android UI ke liye

- `GET /v1/threads?limit=30` (owner login chahiye): chats ki list, naya pehle.
  Har item: `thread_id`, `title` (pehle message se, max 60 akshar), `client`, `created_at`, `updated_at`.
  List ek chhoti `threads` table se aati hai (app khud banata hai). Har `runs/stream` par
  `updated_at` badhta hai; title pehle message wala hi rehta hai.
- CORS: Cloud Run mein `CORS_ALLOWED_ORIGINS` = Web UI ke origins, comma se alag
  (jaise `http://localhost:3000,https://my-app.vercel.app`). Khaali = CORS band.
  `*` kabhi allow nahi hota, cookies band (auth `Authorization: Bearer` ya `X-API-Key` header se).
  Android app ko CORS ki zaroorat nahi (wo browser nahi hai).

## Agle phases

- Phase 2 (ye PR): PDF upload + search. Baaki: web search, router, 20-sawaal wali eval list
- Phase 3: Gmail + Calendar morning brief (Cloud Scheduler se roz 7 baje), notes/tasks/follow-ups
- Phase 4: Telegram bot (chat, commands, brief: ho gaya). Approve/Reject buttons Phase 5C mein aaye
- Phase 5: Google Drive folder sync, Dua AI ke liye clean API

## Secrets ka rule

`.env` kabhi GitHub par mat daalo (`.gitignore` already rokta hai).
Asli values sirf local `.env` aur Render ke Environment tab mein.
