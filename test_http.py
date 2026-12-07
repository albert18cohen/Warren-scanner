import requests

from scanner.http import Client, HttpError, RateLimiter


class Clock:
    def __init__(self):
        self.t = 0.0
        self.slept = []

    def now(self):
        return self.t

    def sleep(self, s):
        self.slept.append(s)
        self.t += s


def test_rate_limiter_spaces_calls():
    c = Clock()
    lim = RateLimiter(5, 60.0, clock=c.now, sleep=c.sleep)   # 5 per minute -> every 12 s
    for _ in range(6):
        lim.wait()
    assert c.t == 60.0          # 6 calls need 5 gaps of 12 seconds
    assert all(abs(s - 12.0) < 1e-9 for s in c.slept)


class FakeResp:
    def __init__(self, status, body=None, headers=None):
        self.status_code, self._body, self.headers = status, body, headers or {}

    def json(self):
        return self._body


class FakeSession:
    def __init__(self, responses):
        self.responses, self.headers, self.calls = list(responses), {}, 0

    def get(self, url, params=None, timeout=None):
        self.calls += 1
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def client(responses, retries=3):
    c = Clock()
    return Client("Test", RateLimiter(1000, 1, clock=c.now, sleep=c.sleep), session=FakeSession(responses),
                  max_retries=retries, sleep=c.sleep), c


def test_retries_rate_limit_then_succeeds():
    cl, clock = client([FakeResp(429, headers={"Retry-After": "7"}), requests.ConnectionError("reset"),
                        FakeResp(200, {"ok": True})])
    assert cl.get_json("https://x") == {"ok": True}
    assert 7.0 in clock.slept


def test_gives_up_after_retries():
    cl, _ = client([FakeResp(503)] * 4, retries=3)
    try:
        cl.get_json("https://x")
        assert False
    except HttpError as e:
        assert e.status == 503 and cl.session.calls == 4


def test_does_not_retry_not_found():
    cl, _ = client([FakeResp(404)])
    try:
        cl.get_json("https://x")
    except HttpError as e:
        assert e.status == 404 and cl.session.calls == 1
