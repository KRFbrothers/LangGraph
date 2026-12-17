# Fareed ka Personal Agent (LangGraph) - Phase 1 + Phase 2

Ek single-user personal AI agent. Free tier par chalta hai:
**Render Free + Docker**, **Gemini free API**, **Supabase Postgres (free)**.

## Phase 1 kya karta hai

- Chat karo, jawab token-by-token aata hai (SSE streaming).
- Har chat ka history Supabase mein save hota hai (restart ke baad bhi rehta hai).
- `yaad rakho: ...` likho, to wo baat long-term memory mein save hoti hai aur agle chats mein kaam aati hai.
- Sirf owner (tum) use kar sakte ho: `X-API-Key` header, ya Google login se mila token.
- Roz ki LLM calls ki apni limit (default 200), taaki free quota cross na ho.

Abhi NAHI hai (baad ke phases): Telegram bot, Gmail/Calendar morning brief, tasks DB, GitHub Actions jobs.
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
  graph/             LangGraph: state, graph, router, research, tools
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

## Settings jo abhi decide nahi hui

`MORNING_BRIEF_EMAIL_MODE` (Phase 3 ke liye): `none` (default), `subject` ya `snippet`.
Tumhara faisla: `subject`. Ye PR B (morning brief) mein use hogi; tab Cloud Run mein `subject` set karna.

## Agle phases

- Phase 2 (ye PR): PDF upload + search. Baaki: web search, router, 20-sawaal wali eval list
- Phase 3: Gmail + Calendar morning brief, notes/tasks/follow-ups, GitHub Actions jobs
- Phase 4: Telegram bot (Approve/Reject buttons)
- Phase 5: Google Drive folder sync, Dua AI ke liye clean API

## Secrets ka rule

`.env` kabhi GitHub par mat daalo (`.gitignore` already rokta hai).
Asli values sirf local `.env` aur Render ke Environment tab mein.
