"""Eval ke endpoints (Phase 2): 20 sawaalon ka test live server par.

GET  /v1/evals        -> sawaalon ki list
POST /v1/evals/run    -> kuch sawaal chalao (start, count), pass/fail lautao

Ek request mein max 5 sawaal, taaki request jaldi khatam ho (Cloud Run ka
time limit) aur Gemini ki per-minute limit na tute. Web page 20 sawaal
4-4 karke chalata hai.

Chat history mein kuch save nahi hota (eval graph bina checkpointer ke hai).
PDF wale sawaalon se pehle "eval-sample.pdf" ek baar upload hoti hai, jo
"Meri PDFs" list mein dikhegi. Test ke baad chaho to delete kar do.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, status

from app.api.deps import require_owner
from app.api.schemas import EvalList, EvalQuestionOut, EvalRunRequest, EvalRunResponse
from app.evals.runner import ensure_sample_pdf, load_questions, run_batch

router = APIRouter(prefix="/v1/evals", tags=["evals"])


@router.get("", response_model=EvalList)
async def list_questions(request: Request, _: str = Depends(require_owner)) -> EvalList:
    qs = load_questions()
    return EvalList(
        total=len(qs),
        docs_enabled=getattr(request.app.state, "docs", None) is not None,
        web_enabled=bool(getattr(request.app.state, "web_enabled", False)),
        questions=[EvalQuestionOut(id=q["id"], kind=q["kind"], question=q["question"]) for q in qs],
    )


@router.post("/run", response_model=EvalRunResponse)
async def run(
    body: EvalRunRequest, request: Request, _: str = Depends(require_owner)
) -> EvalRunResponse:
    graph = getattr(request.app.state, "eval_graph", None)
    if graph is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Agent abhi ready nahi.")
    qs = load_questions()
    batch = qs[body.start : body.start + body.count]
    sample_status = None
    docs = getattr(request.app.state, "docs", None)
    if docs is not None and any(q.get("pdf_page") or q["route"] in ("pdf", "both") for q in batch):
        sample_status = await ensure_sample_pdf(docs)
    settings = getattr(request.app.state, "settings", None)
    limit = settings.graph_recursion_limit if settings is not None else None
    results = await run_batch(graph, batch, recursion_limit=limit)
    return EvalRunResponse(
        total=len(qs),
        start=body.start,
        sample_pdf_status=sample_status,
        docs_enabled=docs is not None,
        web_enabled=bool(getattr(request.app.state, "web_enabled", False)),
        results=results,
    )
