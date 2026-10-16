import httpx
import pytest
import respx

from app.graph import GRAPH_BASE_URL, GraphClient


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr("app.graph.time.sleep", lambda _: None)


@respx.mock
def test_retries_after_throttling():
    route = respx.get(f"{GRAPH_BASE_URL}/users/u1").mock(
        side_effect=[
            httpx.Response(429, headers={"Retry-After": "1"}),
            httpx.Response(200, json={"id": "u1"}),
        ]
    )
    with GraphClient("token") as graph:
        assert graph.get_user("u1") == {"id": "u1"}
    assert route.call_count == 2


@respx.mock
def test_get_all_follows_next_link():
    next_link = f"{GRAPH_BASE_URL}/users/u1/directReports?$skiptoken=abc"
    respx.get(next_link).mock(return_value=httpx.Response(200, json={"value": [{"id": "b"}]}))
    respx.get(f"{GRAPH_BASE_URL}/users/u1/directReports").mock(
        return_value=httpx.Response(
            200, json={"value": [{"id": "a"}], "@odata.nextLink": next_link}
        )
    )
    with GraphClient("token") as graph:
        assert graph.get_direct_reports("u1") == [{"id": "a"}, {"id": "b"}]


@respx.mock
def test_get_manager_returns_none_when_missing():
    respx.get(f"{GRAPH_BASE_URL}/users/u1/manager").mock(return_value=httpx.Response(404))
    with GraphClient("token") as graph:
        assert graph.get_manager("u1") is None
