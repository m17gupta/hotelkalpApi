"""Recovered enquiry links use current business authority and disposable stores."""
import asyncio
import html
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from mongomock_motor import AsyncMongoMockClient

from app.db.hotel_scope import property_scope
from app.repositories.kalp_hotel import booking_sources
from app.services.kalp_hotel import business_features, enquiry_forms


def control(status="active"):
    return SimpleNamespace(get=lambda model, tenant_id: SimpleNamespace(status=status, revision=1))


@pytest.fixture
def enquiry_store(monkeypatch):
    mongo = AsyncMongoMockClient()
    tenants = {
        slug: SimpleNamespace(id=slug, slug=slug, mongo_db_name="test_" + slug,
                              vertical_packs="hotel", display_name="Synthetic Hotel")
        for slug in ("hotel_a", "hotel_b")
    }
    monkeypatch.setattr(enquiry_forms, "database", lambda name: mongo[name])
    monkeypatch.setattr(enquiry_forms, "get_settings", lambda: SimpleNamespace(public_api_url="http://localhost:8000"))
    monkeypatch.setattr(enquiry_forms, "get_tenant_by_slug", lambda control, slug: tenants.get(slug))
    monkeypatch.setattr(booking_sources, "collection", lambda name: mongo[name]["hotel_booking_sources"])
    feature = AsyncMock(return_value=True)
    monkeypatch.setattr(business_features, "enabled", feature)
    token = property_scope.set(None)
    yield mongo, tenants, feature
    property_scope.reset(token)
    mongo.close()


async def seed_form(mongo, slug="hotel_a", identity="business"):
    db = mongo["test_" + slug]
    await db[enquiry_forms.COLLECTION].insert_one({
        "_id": identity, "enabled": True, "tenantSlug": slug, "pageSlug": "enquiry",
    })
    await db["site_pages"].insert_one({
        "_id": "enquiry-page", "slug": "enquiry", "isPublished": True,
        "provenance": {"hotelEnquiryForm": identity},
    })
    return db


def test_public_form_uses_registered_business_and_ignores_historical_property(enquiry_store):
    mongo, tenants, _ = enquiry_store
    async def scenario():
        await seed_form(mongo)
        stale_scope = {"database": "test_hotel_b", "id": "old-property", "legacy": False}
        token = property_scope.set(stale_scope)
        try:
            async with enquiry_forms.public_context(control(), "hotel_a", "business") as (name, tenant):
                assert name == "test_hotel_a" and tenant is tenants["hotel_a"]
                assert property_scope.get() == stale_scope
            with pytest.raises(HTTPException) as denied:
                async with enquiry_forms.public_context(control(), "hotel_b", "business"):
                    pytest.fail("A foreign business cannot use another business's saved form")
            assert denied.value.status_code == 404
            assert property_scope.get() == stale_scope
        finally:
            property_scope.reset(token)
    asyncio.run(scenario())


@pytest.mark.parametrize("reason", ["disabled", "unpublished", "provenance", "binding", "missing_tenant", "non_hotel", "missing_database"])
def test_public_form_requires_available_bound_published_business(enquiry_store, reason):
    mongo, tenants, feature = enquiry_store
    async def scenario():
        db = await seed_form(mongo)
        if reason == "disabled":
            await db[enquiry_forms.COLLECTION].update_one({}, {"$set": {"enabled": False}})
        elif reason == "unpublished":
            await db["site_pages"].update_one({}, {"$set": {"isPublished": False}})
        elif reason == "provenance":
            await db["site_pages"].update_one({}, {"$set": {"provenance.hotelEnquiryForm": "different-form"}})
        elif reason == "binding":
            await db[enquiry_forms.COLLECTION].update_one({}, {"$set": {"tenantSlug": "hotel_b"}})
        elif reason == "missing_tenant":
            tenants.pop("hotel_a")
        elif reason == "non_hotel":
            tenants["hotel_a"].vertical_packs = "commerce"
        elif reason == "missing_database":
            tenants["hotel_a"].mongo_db_name = None
        with pytest.raises(HTTPException) as denied:
            async with enquiry_forms.public_context(control(), "hotel_a", "business"):
                pytest.fail("Unavailable forms must not expose public options")
        assert denied.value.status_code in {403, 404}
    asyncio.run(scenario())


def test_suspended_business_cannot_expose_or_accept_public_enquiries(enquiry_store):
    from app.db.models import BusinessLifecycleModel
    mongo, _, _ = enquiry_store
    reads = []
    def lookup(model, tenant_id):
        reads.append((model, tenant_id))
        return SimpleNamespace(status="disabled", revision=2)
    async def scenario():
        await seed_form(mongo)
        with pytest.raises(HTTPException) as denied:
            async with enquiry_forms.public_context(SimpleNamespace(get=lookup), "hotel_a", "business"):
                pytest.fail("Suspended businesses must not accept public enquiries")
        assert denied.value.status_code in {403, 404}
        assert reads == [(BusinessLifecycleModel, "hotel_a")]
    asyncio.run(scenario())


def test_disabled_cms_blocks_setup_without_unpublishing_saved_public_link(enquiry_store):
    mongo, _, feature = enquiry_store
    feature.return_value = False
    async def scenario():
        await seed_form(mongo)
        with pytest.raises(HTTPException) as denied:
            await enquiry_forms.enable("test_hotel_b", "hotel_b", "fixture-editor")
        assert denied.value.status_code == 403
        assert await mongo.test_hotel_b.site_pages.count_documents({}) == 0
        async with enquiry_forms.public_context(control(), "hotel_a", "business") as (name, _):
            assert name == "test_hotel_a"
    asyncio.run(scenario())


def test_enable_creates_one_business_page_and_preserves_unrelated_pages(enquiry_store):
    mongo, _, _ = enquiry_store
    async def scenario():
        first = await enquiry_forms.enable("test_hotel_a", "hotel_a", "fixture-editor")
        second = await enquiry_forms.enable("test_hotel_a", "hotel_a", "fixture-editor")
        assert first == second and first["enabled"]
        assert first["formUrl"].endswith("/enquiry/hotel_a/business")
        assert await mongo.test_hotel_a.site_pages.count_documents({}) == 1
        unrelated = {"_id": "existing", "slug": "enquiry", "isPublished": True, "title": "Keep this page"}
        await mongo.test_hotel_b.site_pages.insert_one(unrelated)
        with pytest.raises(HTTPException) as conflict:
            await enquiry_forms.enable("test_hotel_b", "hotel_b", "fixture-editor")
        assert conflict.value.status_code == 409
        assert await mongo.test_hotel_b.site_pages.find_one({}) == unrelated
        assert await mongo.test_hotel_b[enquiry_forms.COLLECTION].count_documents({}) == 0
    asyncio.run(scenario())


@pytest.mark.parametrize("permissions", [[], ["hotel.properties.manage"], ["publishing.pages.manage"]])
def test_enabling_needs_both_management_permissions(monkeypatch, permissions):
    from app.api.routes.kalp_hotel import enquiry_form
    save = AsyncMock()
    monkeypatch.setattr(enquiry_forms, "enable", save)
    actor = SimpleNamespace(permissions=permissions, tenant_db_name="test_hotel_a", tenant_slug="hotel_a", user_id="fixture-editor")
    with pytest.raises(HTTPException) as denied:
        asyncio.run(enquiry_form.enable(actor))
    assert denied.value.status_code == 403
    save.assert_not_awaited()


def test_public_html_escapes_business_and_option_names(enquiry_store, monkeypatch):
    from app.api.routes import hotel_enquiry_public
    mongo, _, _ = enquiry_store
    dangerous = '</script><script>alert("fixture")</script>&'
    config = {"name": dangerous, "checkInTime": "11:00", "checkOutTime": "10:00",
              "meals": [{"id": "one", "name": dangerous}], "roomTypes": []}
    monkeypatch.setattr(enquiry_forms, "options", AsyncMock(return_value=config))
    async def scenario():
        await seed_form(mongo)
        response = await hotel_enquiry_public.page("hotel_a", "business", db=control())
        markup = response.body.decode()
        assert dangerous not in markup and html.escape(dangerous) in markup
        embedded = markup.split("const config=", 1)[1].split(",form=document", 1)[0]
        assert "<" not in embedded and json.loads(embedded) == config
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["x-content-type-options"] == "nosniff"
    asyncio.run(scenario())


def test_direct_sources_are_non_seeding_and_archival_is_business_scoped(enquiry_store):
    mongo, _, _ = enquiry_store
    async def scenario():
        sources = await booking_sources.list_all("test_hotel_a")
        direct = next(row for row in sources if row["id"] == "builtin:ta")
        assert direct["active"] and direct["category"] == "agent" and not direct["apiConnected"]
        assert await mongo.test_hotel_a.hotel_booking_sources.count_documents({}) == 0
        selected = await booking_sources.validate_selection("test_hotel_a", {"booking_source_id": direct["id"]})
        assert selected["booking_source"] == "TA"
        await booking_sources.save("test_hotel_a", "TA", False, id=direct["id"], category="agent")
        assert not next(row for row in await booking_sources.list_all("test_hotel_a") if row["id"] == direct["id"])["active"]
        assert next(row for row in await booking_sources.list_all("test_hotel_b") if row["id"] == direct["id"])["active"]
        with pytest.raises(HTTPException) as denied:
            await booking_sources.validate_selection("test_hotel_a", {"booking_source_id": direct["id"]})
        assert denied.value.status_code == 422
        historical = {"booking_source_id": direct["id"], "booking_source": "Original recorded source"}
        assert await booking_sources.validate_selection("test_hotel_a", {"booking_source_id": direct["id"]}, historical) == historical
        await booking_sources.save("test_hotel_a", "TA", True, id=direct["id"])
        assert len([row for row in await booking_sources.list_all("test_hotel_a") if row["id"] == direct["id"]]) == 1
    asyncio.run(scenario())
