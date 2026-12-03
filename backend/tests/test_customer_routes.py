import asyncio

import pytest
from fastapi import HTTPException

import server


class FakeCustomers:
    def __init__(self, customer):
        self.customer = customer

    async def find_one(self, query):
        if query == {"_id": self.customer.get("_id")}:
            return self.customer
        return None


class FakeDB:
    def __init__(self, customer):
        self.customers = FakeCustomers(customer)

    def __getitem__(self, collection):
        return getattr(self, collection)


def test_get_customer_route_is_registered():
    route = next(
        route
        for route in server.api.routes
        if getattr(route, "path", None) == "/api/customers/{cid}"
    )
    assert route.methods == {"GET"}


def test_get_customer_returns_existing_customer(monkeypatch):
    monkeypatch.setattr(
        server,
        "db",
        FakeDB({"_id": "CUST-42", "name": "Budi", "points": 25}),
    )

    customer = asyncio.run(server.get_customer("CUST-42", _=None))

    assert customer.id == "CUST-42"
    assert customer.name == "Budi"
    assert customer.points == 25


def test_get_customer_returns_404_for_unknown_customer(monkeypatch):
    monkeypatch.setattr(
        server,
        "db",
        FakeDB({"_id": "CUST-42", "name": "Budi"}),
    )

    with pytest.raises(HTTPException) as error:
        asyncio.run(server.get_customer("CUST-missing", _=None))

    assert error.value.status_code == 404
