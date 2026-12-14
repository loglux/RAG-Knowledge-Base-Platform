"""Whose address a request is counted under."""

import pytest
from starlette.requests import Request

from app.config import settings
from app.core.client_address import client_address


def _request(peer: str, forwarded: str = "") -> Request:
    headers = [(b"x-forwarded-for", forwarded.encode())] if forwarded else []
    return Request({"type": "http", "headers": headers, "client": (peer, 1234)})


@pytest.fixture(autouse=True)
def proxies(monkeypatch):
    monkeypatch.setattr(settings, "TRUSTED_PROXIES", "172.20.0.4, 192.168.10.1")


@pytest.mark.parametrize(
    "peer,forwarded,expected",
    [
        # through the router, and through the router and the frontend
        ("192.168.10.1", "203.0.113.7", "203.0.113.7"),
        ("172.20.0.4", "203.0.113.7, 192.168.10.1", "203.0.113.7"),
        # a visitor's own header entries are ignored
        ("192.168.10.1", "1.2.3.4, 203.0.113.7", "203.0.113.7"),
        # nobody but a listed proxy is believed
        ("198.51.100.9", "1.2.3.4", "198.51.100.9"),
        ("192.168.10.1", "", "192.168.10.1"),
        ("192.168.10.1", "not-an-address", "192.168.10.1"),
    ],
)
def test_client_address(peer, forwarded, expected):
    assert client_address(_request(peer, forwarded)) == expected


def test_unknown_host_name_trusts_nobody(monkeypatch):
    monkeypatch.setattr(settings, "TRUSTED_PROXIES", "no-such-host.invalid")
    assert client_address(_request("192.168.10.1", "1.2.3.4")) == "192.168.10.1"
