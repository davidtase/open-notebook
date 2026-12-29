"""F4: span citations on retrieved passages (P labels, quote verify, lenient
body markers), their storage on the AI message, the chat `citations` SSE event
and POST /api/search/citations/verify."""

import json
import sqlite3
from types import SimpleNamespace
from typing import Annotated, Optional, TypedDict
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages

from open_notebook.utils import citations as cit
from open_notebook.utils.citations import (
    CitationQuote,
    MessageCitations,
    _snap_to_words,
    body_passage_refs,
    build_citations,
    fuzzy_min,
    normalize_with_map,
    resolve_markers,
    resolve_quotes,
    resolve_ref,
    split_answer,
    verify_quote,
)
from open_notebook.utils.retrieval import RetrievalResult, RetrievedChunk

A1 = RetrievedChunk(
    "source_embedding:a1",
    "source:a",
    "Paper A",
    33,
    "We train jets. The detector resolution improves strongly with energy.",
    0.9,
)
A2 = RetrievedChunk(
    "source_embedding:a2",
    "source:a",
    "Paper A",
    40,
    "Larger models overfit sooner on smaller datasets.",
    0.8,
)
B1 = RetrievedChunk(
    "source_embedding:b1",
    "source:b",
    "Paper B",
    2,
    "Training took three days on eight GPUs.",
    0.7,
)
LABELED = [("P1", A1), ("P2", A2), ("P3", B1)]

# Real answers from the F4 re-spike (T=0.0), copied verbatim.
SPIKE_OK = (
    '<quotes>\n[1] P2 "The $\\eta$ and $\\phi$ marginals in Figure 10 (Appendix D) '
    'also reproduce the detector-dependent structure across the tested datasets."\n'
    "</quotes>\n\nThe $\\eta$ and $\\phi$ marginals in Figure 10 reproduce the "
    "detector-dependent structure across the tested datasets [1]."
)
SPIKE_LABEL_AS_MARKER = (
    '<quotes>\n[1] P8 "Particle multiplicity Jet m | CMS PFlow RQ-VAE AR (1B)"\n'
    '[2] P8 "multiplicity − Emiss [GeV] − Emiss [GeV] x y | 10−3 × 1.8 −10−1 1.2"\n'
    "</quotes>\n\nBasado en la información de las tablas y figuras proporcionadas, "
    "los valores para la multiplicidad de partículas y la emisión de energía "
    "(específicamente la energía faltante o *missing energy*) se presentan de la "
    "siguiente manera:\n\n*   **Multiplicidad de partículas (Particle multiplicity):"
    "** Los datos se comparan para los modelos CMS PFlow y RQ-VAE AR (1B) [8].\n"
    "*   **Emisión de energía (Missing energy - $E_{miss}$):** Los valores para los "
    "componentes $x$ e $y$ de la energía faltante se muestran en escalas de magnitud "
    "de $10^{-3}$ y $10^{-1}$ para los modelos en estudio [8].\n\nDebido a que los "
    "documentos contienen principalmente histogramas y representaciones gráficas de "
    "espectros normalizados a la unidad, los valores exactos dependen de la "
    "distribución de cada observable en los diferentes conjuntos de datos (como "
    "$t\\bar{t}H$ o procesos de fondo), pero las etiquetas de los ejes y las escalas "
    "de magnitud están definidas en las figuras de comparación [1][8]."
)


def _q(n, ref):
    return CitationQuote(n=n, ref=ref, quote="x")


# --- split_answer -------------------------------------------------------------


def test_split_answer_block():
    text = '<quotes>\n[1] P1 "a b c"\n[2] P3 "d e"\n</quotes>\nBody [1].'
    quotes, body, offset = split_answer(text)
    assert quotes == [(1, "P1", "a b c"), (2, "P3", "d e")]
    assert body == "\nBody [1]."
    assert text[offset:] == body


def test_split_answer_without_block_is_all_body():
    assert split_answer("Just text [1].") == ([], "Just text [1].", 0)


def test_split_answer_unclosed_block():
    quotes, body, _ = split_answer('<quotes>\n[1] P1 "a b c"\nThe answer starts')
    assert quotes == [(1, "P1", "a b c")]
    assert body == "The answer starts"


def test_split_answer_crlf_and_curly_quotes():
    text = "<quotes>\r\n[1] P1 “curly one”\r\n[2] P2: «guillemets»\r\n</quotes>\r\nB"
    quotes, body, _ = split_answer(text)
    assert quotes == [(1, "P1", "curly one"), (2, "P2", "guillemets")]
    assert body == "\nB"


def test_split_answer_skips_malformed_lines():
    quotes, _, _ = split_answer(
        '<quotes>\n[1] P1 no quotes here\n[2] P2 "ok"\n</quotes>'
    )
    assert quotes == [(2, "P2", "ok")]


@pytest.mark.parametrize(
    "line,ref",
    [
        ('[1] P3 "x y"', "P3"),
        ('[1] p3 "x y"', "p3"),
        ('[1] [P3] "x y"', "[P3]"),
        ('[1] P 3 "x y"', "P 3"),
        ('[1] passage 3 "x y"', "passage 3"),
        ('[1] source:a#33 "x y"', "source:a#33"),
        ('[1] a#33 "x y"', "a#33"),
        ('[1] source:a "x y"', "source:a"),
    ],
)
def test_split_answer_lenient_refs(line, ref):
    quotes, _, _ = split_answer(f"<quotes>\n{line}\n</quotes>")
    assert quotes == [(1, ref, "x y")]


# --- refs ---------------------------------------------------------------------


@pytest.mark.parametrize("ref", ["P3", "p3", "[P3]", "P 3", "passage 3"])
def test_resolve_ref_labels(ref):
    assert resolve_ref(ref, LABELED) == [("P3", B1)]


def test_resolve_ref_legacy_and_bare_source():
    assert resolve_ref("source:a#33", LABELED) == [("P1", A1)]
    assert resolve_ref("a#40", LABELED) == [("P2", A2)]
    assert resolve_ref("source:a", LABELED) == [("P1", A1), ("P2", A2)]
    assert resolve_ref("P99", LABELED) == []
    assert resolve_ref("source:zz#1", LABELED) == []


def test_unknown_label_not_found_anywhere_is_unknown_passage():
    (q,) = resolve_quotes([(1, "P99", "nothing like this text")], LABELED, 85)
    assert q.status == "unknown_passage"
    assert q.chunk_id is None and q.label is None


# --- normalization + verify ---------------------------------------------------


def test_normalize_with_map_offsets():
    s = "Hello  ﬁne\nwor-\n  ld “x”"
    norm, idx = normalize_with_map(s)
    assert norm == 'hello fine world "x"'
    assert len(norm) == len(idx)
    assert idx[norm.index("f")] == s.index("ﬁ")
    assert idx[norm.index("i")] == s.index("ﬁ")
    assert s[idx[norm.index("ld")]] == "l"


def test_verify_quote_exact():
    m = verify_quote("the detector resolution", A1.content, 85)
    assert m.status == "verified" and m.score == 100.0
    assert m.verbatim == A1.content[m.start : m.end] == "The detector resolution"


@pytest.mark.parametrize(
    "content,quote,expected",
    [
        ("the ﬁnal result was good", "the final result", "the ﬁnal result"),
        (
            "a measure-\nment of jets",
            "a measurement of jets",
            "a measure-\nment of jets",
        ),
        ("so  the   jets  are hard", "the jets are", "the   jets  are"),
        (
            "N.\nLargermodelsoverfit sooner on data",
            "Larger models overfit sooner",
            "Largermodelsoverfit sooner",
        ),
    ],
)
def test_verify_quote_normalization(content, quote, expected):
    m = verify_quote(quote, content, 85)
    assert m.status in ("verified", "fuzzy")
    assert m.verbatim == content[m.start : m.end] == expected


def test_verify_quote_fuzzy_and_not_found():
    m = verify_quote(
        "The detector resolution improve strongly with energy", A1.content, 85
    )
    assert m.status == "fuzzy" and 85 <= m.score < 100
    assert m.verbatim == A1.content[m.start : m.end]
    assert "detector resolution improves" in m.verbatim
    m = verify_quote("Built from gold foil in 1850 by monks.", A1.content, 85)
    assert m.status == "not_found" and m.verbatim is None


def test_verify_quote_fuzzy_slice_keeps_whole_words():
    content = (
        "It ran. The reactor was commissioned in the town of Velmora in 2019 "
        "by engineer Ada Quint. Then it stopped."
    )
    quote = (
        "The reactor was opened in the town of Velmora in 2019 by the "
        "engineer Ada Quint."
    )
    m = verify_quote(quote, content, 85.0)
    assert m.status == "fuzzy"
    assert m.start is not None and m.verbatim == content[m.start : m.end]
    assert m.verbatim.endswith(
        "The reactor was commissioned in the town of "
        "Velmora in 2019 by engineer Ada Quint."
    )
    assert not content[m.start - 1].isalnum()


def test_snap_leaves_text_without_spaces_alone():
    content = "a" * 200
    assert _snap_to_words(content, 100, 120) == (100, 120)


@pytest.mark.parametrize("score,status", [(86.0, "fuzzy"), (84.0, "not_found")])
def test_fuzzy_threshold_default_85(monkeypatch, score, status):
    monkeypatch.delenv("OPEN_NOTEBOOK_CITATION_FUZZY_MIN", raising=False)
    assert fuzzy_min() == 85.0
    fake = SimpleNamespace(score=score, dest_start=0, dest_end=6)
    with patch.object(cit.fuzz, "partial_ratio_alignment", return_value=fake):
        assert verify_quote("zzz qqq", A1.content, fuzzy_min()).status == status


def test_fuzzy_min_env(monkeypatch):
    monkeypatch.setenv("OPEN_NOTEBOOK_CITATION_FUZZY_MIN", "90")
    assert fuzzy_min() == 90.0
    monkeypatch.setenv("OPEN_NOTEBOOK_CITATION_FUZZY_MIN", "nope")
    assert fuzzy_min() == 85.0
    monkeypatch.setenv("OPEN_NOTEBOOK_CITATION_FUZZY_MIN", "0")
    assert fuzzy_min() == 85.0


def test_resolve_quotes_remap_and_duplicates():
    quotes = resolve_quotes(
        [
            (1, "P1", "Larger models overfit sooner"),  # really in P2
            (1, "P3", "ignored duplicate"),
            (2, "P3", "gold foil monks did it all"),
        ],
        LABELED,
        85,
    )
    assert [q.n for q in quotes] == [1, 2]
    assert quotes[0].remapped and quotes[0].status == "verified"
    assert quotes[0].label == "P2" and quotes[0].chunk_id == A2.id
    assert quotes[1].status == "not_found" and not quotes[1].remapped
    assert quotes[1].label == "P3" and quotes[1].chunk_id == B1.id


# --- markers ------------------------------------------------------------------


def test_resolve_markers_quote_number():
    assert resolve_markers("A [1].", [_q(1, "P4")]) == ({"1": 1}, [])


def test_resolve_markers_label_number_maps_to_quote():
    quotes = [_q(1, "P2"), _q(2, "P7")]
    assert resolve_markers("A [7].", quotes) == ({"7": 2}, [])


def test_resolve_markers_quote_number_wins_over_label():
    quotes = [_q(1, "P4"), _q(2, "P5"), _q(3, "P1")]
    assert resolve_markers("A [1].", quotes) == ({"1": 1}, [])


def test_resolve_markers_unresolved():
    assert resolve_markers("A [9]. B [9].", [_q(1, "P2")]) == ({}, [9])


@pytest.mark.parametrize("body", ["A [1, 7].", "A [1][7].", "A [1] [7]."])
def test_resolve_markers_groups(body):
    quotes = [_q(1, "P2"), _q(2, "P7")]
    assert resolve_markers(body, quotes) == ({"1": 1, "7": 2}, [])


def test_resolve_markers_first_quote_of_label():
    quotes = [_q(3, "P8"), _q(1, "P8")]
    assert resolve_markers("[8]", quotes) == ({"8": 1}, [])


def test_body_passage_refs():
    assert body_passage_refs("See [P3] and [P3, p5]; not [3].") == ["P3", "P5"]


# --- build_citations ----------------------------------------------------------


def test_build_citations_full():
    answer = (
        "<quotes>\n"
        '[1] P1 "The detector resolution improves strongly with energy."\n'
        '[2] P3 "took three days on eight GPUs"\n'
        "</quotes>\n"
        "Resolution improves [1]. Training was quick [2][9]. See [P2]."
    )
    c = build_citations(answer, [A1, A2, B1])
    assert [q.status for q in c.quotes] == ["verified", "verified"]
    assert c.marker_map == {"1": 1, "2": 2}
    assert c.unresolved_markers == [9]
    assert set(c.passages) == {"P1", "P2", "P3"}
    assert c.passages["P3"].chunk_id == B1.id
    for q in c.quotes:
        assert q.label is not None
        p = c.passages[q.label]
        assert q.verbatim == p.content[q.start : q.end]
    assert answer[c.body_offset :].startswith("\nResolution")


def test_build_citations_no_block():
    c = build_citations("Hi there [1].", [A1])
    assert c.quotes == [] and c.passages == {}
    assert c.unresolved_markers == [1]


def test_build_citations_uses_prompt_labels():
    # format_passages order: source a (doc order 33, 40) then b
    c = build_citations(
        '<quotes>\n[1] P3 "three days on eight GPUs"\n</quotes>', [A2, B1, A1]
    )
    assert c.quotes[0].label == "P3" and c.quotes[0].chunk_id == B1.id
    assert not c.quotes[0].remapped


def test_build_citations_spike_answers():
    c = build_citations(SPIKE_OK, [A1])
    assert c.marker_map == {"1": 1} and c.unresolved_markers == []
    c = build_citations(SPIKE_LABEL_AS_MARKER, [A1])
    assert c.marker_map == {"8": 1, "1": 1}
    assert c.unresolved_markers == []
    assert [q.status for q in c.quotes] == ["unknown_passage", "unknown_passage"]


def test_build_citations_caps_quotes():
    """B18: a looping / crafted answer verifies at most MAX_QUOTES quotes."""
    lines = [f'[{i}] P1 "random words {i} nowhere"' for i in range(1, 200)]
    answer = "<quotes>\n" + "\n".join(lines) + "\n</quotes>\nBody [1]."
    c = build_citations(answer, [A1, A2, B1])
    assert len(c.quotes) == cit.MAX_QUOTES
    assert c.marker_map == {"1": 1}


def test_message_citations_round_trip_sqlite(tmp_path):
    """additional_kwargs["citations"] survive the SqliteSaver checkpoint, and
    the graph keeps working after update_state."""
    from api.routers import chat as chat_router
    from api.routers._chat_shared import extract_chat_messages

    graph, conn = _graph(
        [
            '<quotes>\n[1] P1 "Larger models overfit sooner"\n</quotes>\nYes [1].',
            "Second.",
        ],
        str(tmp_path / "cp.sqlite"),
    )
    cfg = RunnableConfig(configurable={"thread_id": "t1"})
    result = graph.invoke({"messages": [HumanMessage(content="q", id="h1")]}, cfg)
    retrieval = RetrievalResult([A2], {}, "vector")
    with patch.object(chat_router, "chat_graph", graph):
        import asyncio

        c = asyncio.run(chat_router._attach_citations("t1", result, retrieval))
    assert c is not None and c.quotes[0].status == "verified"
    msgs = graph.get_state(cfg).values["messages"]
    assert len(msgs) == 2
    assert msgs[-1].content.endswith("Yes [1].")
    stored = MessageCitations.model_validate(msgs[-1].additional_kwargs["citations"])
    assert stored == c
    api_msgs = extract_chat_messages(msgs)
    assert api_msgs[0].citations is None
    assert api_msgs[1].citations == c
    graph.invoke({"messages": [HumanMessage(content="q2", id="h2")]}, cfg)
    assert len(graph.get_state(cfg).values["messages"]) == 4
    conn.close()


def test_extract_chat_messages_ignores_invalid_citations():
    from api.routers._chat_shared import extract_chat_messages

    msg = AIMessage(content="x", id="a", additional_kwargs={"citations": {"quotes": 5}})
    assert extract_chat_messages([msg])[0].citations is None


# --- chat router ----------------------------------------------------------------


class _State(TypedDict, total=False):
    messages: Annotated[list, add_messages]
    context: dict
    notebook: object
    model_override: str
    retrieved: Optional[str]


def _graph(replies, path=":memory:"):
    it = iter(replies)

    def node(state, config: RunnableConfig):
        model = GenericFakeChatModel(messages=iter([AIMessage(content=next(it))]))
        reply = model.invoke(state["messages"], config=config)
        return {"messages": AIMessage(content=reply.content, id=reply.id)}

    builder = StateGraph(_State)
    builder.add_node("agent", node)
    builder.add_edge(START, "agent")
    builder.add_edge("agent", END)
    conn = sqlite3.connect(path, check_same_thread=False)
    return builder.compile(checkpointer=SqliteSaver(conn)), conn


ANSWER = (
    "<quotes>\n"
    '[1] P1 "The detector resolution improves strongly with energy."\n'
    "</quotes>\n"
    "It improves [1]."
)


def _sse(text):
    return [json.loads(x[6:]) for x in text.splitlines() if x.startswith("data: ")]


@pytest.fixture
def client():
    from api.main import app

    return TestClient(app)


async def _repo(query, vars=None):
    if "refers_to" in query:
        return [{"out": "notebook:1"}]
    if "reference" in query:
        return ["source:a"]
    return []


def _patches(graph, retrieve):
    from open_notebook.domain.notebook import Notebook

    session = MagicMock(model_override=None, save=AsyncMock())
    nb = Notebook.model_construct(id="notebook:1", name="N", description="")
    return [
        patch("api.routers.chat.chat_graph", graph),
        patch(
            "api.routers.chat.get_session_or_404",
            new=AsyncMock(return_value=("chat_session:n", session)),
        ),
        patch("api.routers.chat.repo_query", new=_repo),
        patch("api.routers.chat.Notebook.get", new=AsyncMock(return_value=nb)),
        patch("api.routers.chat.retrieve_chunks", new=retrieve),
    ]


def _post(client, graph, retrieve, path="/api/chat/execute/stream", search=True):
    payload = {
        "session_id": "chat_session:n",
        "message": "What are the conclusions of the experiment?",
        "context": {"search_sources": ["source:a"]} if search else {},
    }
    ps = _patches(graph, retrieve)
    for p in ps:
        p.start()
    try:
        return client.post(path, json=payload)
    finally:
        for p in ps:
            p.stop()


def _retrieve():
    return AsyncMock(return_value=RetrievalResult([A1, A2], {"total": 1.0}, "vector"))


def test_stream_citations_event_before_complete(client):
    graph, _ = _graph([ANSWER])
    events = _sse(_post(client, graph, _retrieve()).text)
    types = [e["type"] for e in events]
    assert types[0] == "retrieval"
    assert types[-2:] == ["citations", "complete"]
    assert set(types[1:-2]) == {"ai_message"}
    cev = events[-2]
    msgs = graph.get_state(
        RunnableConfig(configurable={"thread_id": "chat_session:n"})
    ).values["messages"]
    assert cev["message_id"] == msgs[-1].id
    assert cev["quotes"][0]["status"] == "verified"
    assert cev["quotes"][0]["chunk_id"] == A1.id
    assert cev["marker_map"] == {"1": 1}
    stored = msgs[-1].additional_kwargs["citations"]
    assert stored == {k: v for k, v in cev.items() if k not in ("type", "message_id")}
    assert msgs[-1].content == ANSWER


def test_stream_build_citations_failure_still_completes(client):
    graph, _ = _graph([ANSWER])
    with patch("api.routers.chat.build_citations", side_effect=RuntimeError("boom")):
        events = _sse(_post(client, graph, _retrieve()).text)
    types = [e["type"] for e in events]
    assert "citations" not in types
    assert types[-1] == "complete"


def test_stream_without_retrieval_does_not_build_citations(client):
    graph, _ = _graph(["Plain answer."])
    build = MagicMock()
    with patch("api.routers.chat.build_citations", new=build):
        events = _sse(_post(client, graph, _retrieve(), search=False).text)
    assert [e["type"] for e in events][-1] == "complete"
    assert "citations" not in [e["type"] for e in events]
    build.assert_not_called()


def test_execute_returns_citations(client):
    graph, _ = _graph([ANSWER])
    resp = _post(client, graph, _retrieve(), path="/api/chat/execute")
    assert resp.status_code == 200
    msgs = resp.json()["messages"]
    assert msgs[0]["citations"] is None
    assert msgs[-1]["citations"]["quotes"][0]["label"] == "P1"


# --- POST /api/search/citations/verify ----------------------------------------


def test_verify_endpoint_400s(client):
    r = client.post(
        "/api/search/citations/verify", json={"answer": " ", "chunk_ids": ["x"]}
    )
    assert r.status_code == 400
    with patch("api.routers.search.load_chunks", new=AsyncMock(return_value=[])):
        r = client.post(
            "/api/search/citations/verify", json={"answer": "a", "chunk_ids": ["nope"]}
        )
    assert r.status_code == 400
    r = client.post(
        "/api/search/citations/verify", json={"answer": "a", "chunk_ids": []}
    )
    assert r.status_code == 400


def test_verify_endpoint_labels_in_given_order(client):
    loader = AsyncMock(return_value=[B1, A1])
    answer = (
        "<quotes>\n"
        '[1] P1 "three days on eight GPUs"\n'
        '[2] p2 "gold foil in 1850 built it"\n'
        '[3] source:a#33 "detector resolution improves"\n'
        '[4] P1 "detector resolution improves"\n'
        '[5] P9 "three days on eight GPUs"\n'
        "</quotes>\nBody [1][4]. Body [P2]. Lenient [2] and [9]."
    )
    with patch("api.routers.search.load_chunks", new=loader):
        r = client.post(
            "/api/search/citations/verify",
            json={"answer": answer, "chunk_ids": ["b1", "source_embedding:a1"]},
        )
    assert r.status_code == 200
    loader.assert_awaited_once_with(["source_embedding:b1", "source_embedding:a1"])
    body = r.json()
    q = {x["n"]: x for x in body["quotes"]}
    assert q[1]["status"] == "verified" and q[1]["chunk_id"] == B1.id
    assert q[2]["status"] == "not_found"
    assert q[3]["status"] == "verified" and q[3]["label"] == "P2"
    assert q[4]["remapped"] and q[4]["chunk_id"] == A1.id
    assert q[5]["remapped"] and q[5]["chunk_id"] == B1.id
    assert set(body["passages"]) == {"P1", "P2"}
    assert body["marker_map"] == {"1": 1, "4": 4, "2": 2, "9": 5}
    assert body["unresolved_markers"] == []
