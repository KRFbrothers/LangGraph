import pytest

from app.graph.router import decide_route


@pytest.mark.parametrize(
    "text,route",
    [
        ("meri pdf mein budget kitna hai", "pdf"),
        ("Document mein team lead kaun hai?", "pdf"),
        ("meri report mein risk", "pdf"),
        ("aaj ki latest news", "web"),
        ("Internet par dekho mausam", "web"),
        ("web par dekho iPhone ki price", "web"),
        ("meri pdf ka budget aur web par latest rate", "both"),
        ("dono jagah dekho: mango", "both"),
        ("namaste", "chat"),
        ("Thanks!", "chat"),
        ("yaad rakho: meri chai bina cheeni", "chat"),
        ("LangGraph kya hai", "auto"),
        ("updated plan batao", "auto"),  # "update" ka "pdf" se koi lena dena nahi
    ],
)
def test_rules(text, route):
    assert decide_route(text).route == route


def test_commands_strip_prefix():
    d = decide_route("/web  LangGraph ka version")
    assert d.route == "web" and d.query == "LangGraph ka version"
    assert decide_route("/dono x").route == "both"
    assert decide_route("/research x").route == "both"
    assert decide_route("/pdf").route == "chat"  # sawaal hi nahi


def test_unavailable_sources():
    assert decide_route("pdf aur web dono", web_on=False).route == "pdf"
    assert decide_route("pdf aur web dono", docs_on=False).route == "web"
    assert decide_route("LangGraph kya hai", docs_on=False, web_on=False).route == "chat"
    # pdf band ho to bhi pdf route rehta hai: research node wajah batata hai
    d = decide_route("meri pdf", docs_on=False)
    assert d.route == "pdf" and "band" in d.reason
