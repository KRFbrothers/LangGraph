"""20 sawaalon ki eval list ke offline checks (fake model/embedder ke saath).

Asli jawab ki quality live server par web page ke "Test chalao" button se
check hoti hai. Yahan sirf ye pakka karte hain ki list sahi hai, router har
sawaal ko sahi jagah bhejta hai, aur sample PDF mein sahi page milta hai.
"""

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage

from app.evals.runner import check, ensure_sample_pdf, load_questions, run_batch
from app.evals.sample import SAMPLE_FILENAME, SAMPLE_PAGES, sample_pdf_bytes
from app.graph.main_graph import build_graph
from app.graph.research import Researcher
from app.graph.router import decide_route
from app.llm.rate_limit import InMemoryDailyCounter
from app.main import create_app
from app.rag.extract import extract_pages
from app.rag.service import DocService
from tests.fakes import FakeEmbedder, FakeWeb, MemoryDocRepo, MemoryStorage, ScriptedChatModel

KEY = {"X-API-Key": "test-key"}


def test_question_list_is_complete():
    qs = load_questions()
    assert len(qs) == 20
    assert [q["id"] for q in qs] == list(range(1, 21))
    kinds = {q["kind"] for q in qs}
    assert kinds == {"pdf", "not_in_docs", "web", "both", "chat", "auto"}
    for q in qs:
        assert q["route"] in ("pdf", "web", "both", "chat", "auto")
        if q.get("pdf_page"):
            assert 1 <= q["pdf_page"] <= len(SAMPLE_PAGES)


def test_router_matches_every_eval_question():
    wrong = [
        (q["id"], decide_route(q["question"]).route, q["route"])
        for q in load_questions()
        if decide_route(q["question"]).route != q["route"]
    ]
    assert wrong == []


def test_sample_pdf_facts_are_on_the_right_pages():
    pages = extract_pages(sample_pdf_bytes())
    assert len(pages) == 4
    for q in load_questions():
        if q["kind"] == "pdf":
            fact = q["expect_all"][0]
            page_text = " ".join(pages[q["pdf_page"] - 1].text.lower().split())
            assert fact in page_text, (q["id"], fact)


async def test_pdf_search_finds_expected_page_in_top_2():
    svc = DocService(MemoryDocRepo(), MemoryStorage(), FakeEmbedder())
    assert await ensure_sample_pdf(svc) == "ready"
    assert await ensure_sample_pdf(svc) == "ready"  # dobara upload = duplicate, kharcha nahi
    researcher = Researcher(svc, None)
    for q in load_questions():
        if q.get("pdf_page"):
            _, sources = await researcher.search_pdfs(decide_route(q["question"]).query)
            top = [(s["filename"], s["page"]) for s in sources[:2]]
            assert (SAMPLE_FILENAME, q["pdf_page"]) in top, (q["id"], top)


def test_check_rules():
    q = {"route": "pdf", "pdf_page": 1, "expect_all": ["12 lakh", "page 1"]}
    good_src = [{"kind": "pdf", "filename": SAMPLE_FILENAME, "page": 1}]
    assert check(q, "pdf", good_src, "Budget 12  Lakh hai (eval-sample.pdf, Page 1)") == []
    problems = check(q, "web", [], "pata nahi")
    assert len(problems) == 4  # route, page, 2 shabd
    assert check({"route": "chat", "expect_none": ["http"]}, "chat", [], "see https://x") != []
    assert check({"route": "web", "web_source": True, "expect_any": ["http"]}, "web", [], "x") != []


async def make_eval_graph(answers):
    svc = DocService(MemoryDocRepo(), MemoryStorage(), FakeEmbedder())
    model = ScriptedChatModel(replies=[AIMessage(content=a) for a in answers], seen=[])
    graph = build_graph(model, InMemoryDailyCounter(limit=100), researcher=Researcher(svc, FakeWeb()))
    return graph, svc


async def test_runner_reports_pass_and_fail():
    graph, svc = await make_eval_graph(
        ["Total budget 12 lakh hai (eval-sample.pdf, page 1)", "pata nahi"]
    )
    await ensure_sample_pdf(svc)
    qs = load_questions()
    results = await run_batch(graph, [qs[0], qs[1]])
    assert results[0]["passed"] is True and results[0]["route"] == "pdf"
    assert results[1]["passed"] is False and any("15 march" in p for p in results[1]["problems"])


def test_eval_api(settings):
    import asyncio

    graph, svc = asyncio.run(make_eval_graph(["Namaste!"]))
    app = create_app(settings=settings, graph=graph, docs=svc, eval_graph=graph, web_enabled=True)
    with TestClient(app) as c:
        assert c.get("/v1/evals").status_code == 401
        info = c.get("/v1/evals", headers=KEY).json()
        assert info["total"] == 20 and info["docs_enabled"] and info["web_enabled"]
        r = c.post("/v1/evals/run", headers=KEY, json={"start": 18, "count": 1})
        body = r.json()
        assert r.status_code == 200 and body["results"][0]["id"] == 19
        assert body["results"][0]["passed"] is True
        assert body["sample_pdf_status"] is None  # chat sawaal ke liye PDF upload nahi
        assert c.post("/v1/evals/run", headers=KEY, json={"start": 0, "count": 9}).status_code == 422


async def test_runner_passes_recursion_limit():
    graph, svc = await make_eval_graph(["Namaste!"])
    seen = []

    class Spy:
        async def ainvoke(self, inputs, config, **kwargs):
            seen.append(config)
            return await graph.ainvoke(inputs, config, **kwargs)

    qs = load_questions()
    await run_batch(Spy(), [qs[18]], recursion_limit=9)
    assert seen[0]["recursion_limit"] == 9 and seen[0]["configurable"]["thread_id"] == "eval-19"
