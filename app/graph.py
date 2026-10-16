import time

import httpx

GRAPH_BASE_URL = "https://graph.microsoft.com/v1.0"
RETRYABLE_STATUS = {429, 503, 504}


class GraphClient:
    def __init__(self, token: str, max_retries: int = 3):
        self._http = httpx.Client(
            base_url=GRAPH_BASE_URL,
            headers={"Authorization": f"Bearer {token}"},
            timeout=30,
        )
        self._max_retries = max_retries

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self._http.close()

    def request(self, method: str, url: str, **kwargs) -> httpx.Response:
        for attempt in range(self._max_retries + 1):
            response = self._http.request(method, url, **kwargs)
            if response.status_code not in RETRYABLE_STATUS or attempt == self._max_retries:
                response.raise_for_status()
                return response
            time.sleep(int(response.headers.get("Retry-After", 2**attempt)))
        raise AssertionError("unreachable")

    def get_all(self, url: str, **kwargs) -> list[dict]:
        items: list[dict] = []
        next_url: str | None = url
        while next_url:
            data = self.request("GET", next_url, **kwargs).json()
            items.extend(data.get("value", []))
            next_url = data.get("@odata.nextLink")
            kwargs.pop("params", None)
        return items

    def get_me(self, select: list[str]) -> dict:
        return self.request("GET", "/me", params={"$select": ",".join(select)}).json()

    def get_my_photo(self, size: str = "240x240") -> tuple[bytes, str] | None:
        """The signed-in user's photo and its content type, or None if they have no photo."""
        for url in (f"/me/photos/{size}/$value", "/me/photo/$value"):
            try:
                response = self.request("GET", url)
            except httpx.HTTPStatusError as error:
                if error.response.status_code == 404:
                    continue
                raise
            return response.content, response.headers.get("Content-Type", "image/jpeg")
        return None

    def get_user(self, user_id: str) -> dict:
        return self.request("GET", f"/users/{user_id}").json()

    def get_manager(self, user_id: str) -> dict | None:
        try:
            return self.request("GET", f"/users/{user_id}/manager").json()
        except httpx.HTTPStatusError as error:
            if error.response.status_code == 404:
                return None
            raise

    def get_direct_reports(self, user_id: str) -> list[dict]:
        return self.get_all(f"/users/{user_id}/directReports")

    def send_mail(self, to: list[str], subject: str, html_body: str) -> None:
        self.request(
            "POST",
            "/me/sendMail",
            json={
                "message": {
                    "subject": subject,
                    "body": {"contentType": "HTML", "content": html_body},
                    "toRecipients": [{"emailAddress": {"address": a}} for a in to],
                },
                "saveToSentItems": True,
            },
        )


def graph_client() -> GraphClient:
    from .auth import get_graph_token  # auth imports this module via services.users

    return GraphClient(get_graph_token())
