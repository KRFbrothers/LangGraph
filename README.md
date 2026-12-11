# Fareed ka Personal Agent (LangGraph) - Phase 1 starter

Ek single-user personal AI agent. Free tier par chalta hai:
**Render Free + Docker**, **Gemini free API**, **Supabase Postgres (free)**.

## Phase 1 kya karta hai

- Chat karo, jawab token-by-token aata hai (SSE streaming).
- Har chat ka history Supabase mein save hota hai (restart ke baad bhi rehta hai).
- `yaad rakho: ...` likho, to wo baat long-term memory mein save hoti hai aur agle chats mein kaam aati hai.
- Sirf owner (tum) use kar sakte ho: `X-API-Key` header, ya Google login se mila token.
- Roz ki LLM calls ki apni limit (default 200), taaki free quota cross na ho.

Abhi NAHI hai (baad ke phases): Telegram bot, PDF upload aur search, Gmail/Calendar morning brief, tasks DB, GitHub Actions jobs.
Dua AI alag app hai; ye repo usse nahi chhoota.

## Folder structure

```
app/
  main.py            FastAPI app, startup par DB + graph ready karta hai
  config.py          Saari settings (env vars se)
  api/               Endpoints: threads, streaming, Google login
  auth/owner.py      API key, Google token aur JWT check
  graph/             LangGraph: state + graph (load_context -> chat -> save_memory)
  llm/               Gemini model (fallback ke saath) + daily limit counter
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

## Settings jo abhi decide nahi hui

`MORNING_BRIEF_EMAIL_MODE` (Phase 3 ke liye): `none` (default), `subject` ya `snippet`.
Abhi ye use nahi hoti; tumhara faisla aane par Phase 3 mein lagegi.

## Agle phases

- Phase 2: PDF upload + search (20-50 PDFs)
- Phase 3: Gmail + Calendar morning brief, notes/tasks/follow-ups, GitHub Actions jobs
- Phase 4: Telegram bot (Approve/Reject buttons)
- Phase 5: Google Drive folder sync, Dua AI ke liye clean API

## Secrets ka rule

`.env` kabhi GitHub par mat daalo (`.gitignore` already rokta hai).
Asli values sirf local `.env` aur Render ke Environment tab mein.
