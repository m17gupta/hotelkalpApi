from app.services.business_allocations import catalog


def test_hotel_catalog_keeps_property_settings_and_optional_addons_distinct():
    value = catalog()
    hotel = next(item for item in value["verticals"] if item["key"] == "hotel")
    definitions = value["moduleDefinitions"]
    assert set(hotel["modules"]["hotel.properties"]) >= {
        "hotel.properties.rooms", "hotel.properties.room_types",
        "hotel.properties.hotel_amenities", "hotel.properties.room_amenities",
    }
    assert definitions["hotel.kitchen"]["controlKind"] == "optional-add-on"
    assert definitions["hotel.kitchen"]["prerequisites"] == ["hotel.operations", "hotel.finance"]
    assert definitions["hotel.nearby"]["controlKind"] == "optional-add-on"
    assert definitions["hotel.nearby"]["prerequisites"] == ["hotel.properties"]


def test_travel_catalog_uses_tenant_modules_and_mixed_hotel_dependency():
    value = catalog()
    travel = next(item for item in value["verticals"] if item["key"] == "travel")
    definitions = value["moduleDefinitions"]
    assert set(travel["modules"]["travel.packages"]) >= {
        "travel.packages.packages", "travel.packages.departures",
        "travel.packages.locations", "travel.packages.hotel_accommodations",
    }
    assert definitions["travel.transfers"]["controlKind"] == "vertical-module"
    assert definitions["travel.transfers"]["prerequisites"] == ["travel.packages", "travel.bookings"]
    assert definitions["travel.hotel_allocations"]["controlKind"] == "vertical-module"
    assert definitions["travel.hotel_allocations"]["prerequisites"] == ["travel.bookings"]


def test_addon_prices_remain_unknown_without_commercial_catalog_evidence():
    prices = catalog()["addOnPricing"]
    for key in ("hotel.kitchen", "hotel.nearby", "hotel.rate_benchmarking"):
        assert prices[key] == {
            "status": "not-configured", "amountMinor": None,
            "currency": None, "billingInterval": None,
            "source": "no-governed-commercial-catalog-match",
        }


def test_media_library_is_one_shared_business_module_with_honest_metering():
    value = catalog()
    assert value["sharedModules"]["media.workspace"] == ["media.assets"]
    definition = value["moduleDefinitions"]["media.workspace"]
    assert definition["applicability"] == ["*"]
    assert definition["controlKind"] == "shared-module"
    assert value["featureDefinitions"]["media.assets"]["owner"] == "media.workspace"
    assert value["quotaSupport"]["media_storage_mb"]["enforcement"] == "not-yet-metered"
    assert value["quotaSupport"]["crm_contacts"] == {
        "scope": "shared", "enforcement": "atomic-contact-writes-and-imports"
    }


def test_hotel_presets_are_one_time_bundles_and_analytics_providers_are_honest():
    value = catalog()
    full = value["onboardingPresets"]["hotel.full_service"]
    assert "hotel.kitchen" in full["modules"]
    assert "businessType" not in full
    assert value["analyticsProviders"]["hotel"]["module"] == "hotel.analytics"
    assert value["analyticsProviders"]["travel"]["module"] == "travel.analytics"
    assert value["analyticsProviders"]["commerce"]["state"] == "unavailable"
    assert value["analyticsProviders"]["hotel"]["metrics"][0] == "in-range stays"
    from app.services.business_allocations import analytics_provider
    future = analytics_provider("future_vertical")
    assert future == {"id":"analytics.future_vertical","vertical":"future_vertical","state":"unavailable","module":None,"source":None,"scope":"selected business","reason":"No certified vertical analytics provider is registered."}
    assert value["moduleDefinitions"]["travel.transfers"]["controlKind"] == "vertical-module"


def test_mixed_vertical_analytics_are_independent_and_disabled_fails_closed():
    from types import SimpleNamespace
    from app.db.models import BusinessAllocationModel
    from app.services.business_allocations import require_feature, require_module
    row=SimpleNamespace(modules_json={"hotel.analytics":False,"travel.analytics":True},features_json={"hotel.analytics.bookings":False,"travel.analytics.bookings":True},assigned_packs_json=["hotel","travel"])
    class Db:
        def get(self,model,identity): return row if model is BusinessAllocationModel and identity=="business" else None
    try: require_module(Db(),"business","hotel.analytics")
    except PermissionError: pass
    else: raise AssertionError("Disabled Hotel analytics must fail closed")
    assert require_module(Db(),"business","travel.analytics") is True
    assert require_feature(Db(),"business","travel.analytics.bookings") is True
    try: require_feature(Db(),"business","hotel.analytics.bookings")
    except PermissionError: pass
    else: raise AssertionError("Disabled Hotel analytics feature must fail closed")


def test_legacy_hotel_projection_distinguishes_inferred_and_explicit_choices():
    from types import SimpleNamespace
    from app.services.business_allocations import serialize

    tenant = SimpleNamespace(
        id='fixture-hotel', slug='fixture-hotel', display_name='Fixture Hotel',
        vertical_packs='hospitality', feature_flags=['hotel.kitchen.menu'],
    )
    legacy = serialize(tenant, None)
    assert legacy['compatibility'] == 'legacy-tenant-fields'
    assert legacy['revision'] == 0
    assert legacy['assignedPacks'] == ['hotel']
    assert legacy['modules']['hotel.kitchen'] is True
    assert legacy['evidence']['hotel.kitchen'] == 'derived-from-legacy-pack'
    assert legacy['features']['hotel.kitchen.menu'] is True
    assert legacy['features']['hotel.kitchen.orders'] is None
    assert legacy['modules']['restaurant.workspace'] is None

    row = SimpleNamespace(
        revision=1, primary_vertical='hotel', assigned_packs_json=['hotel'],
        modules_json={'hotel.kitchen': True, 'hotel.operations': True,
                      'hotel.finance': True, 'restaurant.workspace': False},
        features_json={'hotel.kitchen.menu': True, 'restaurant.menu': False},
        usage_preset='normal', quotas_json={}, tags_json=[],
    )
    saved = serialize(tenant, row)
    assert saved['compatibility'] == 'allocation-v2'
    assert saved['revision'] == 1
    assert saved['modules']['restaurant.workspace'] is False
    assert saved['evidence']['restaurant.workspace'] == 'explicit'
    assert saved['modules']['hotel.kitchen'] is True
    assert saved['features']['hotel.kitchen.orders'] is None
    assert catalog()['moduleDefinitions']['hotel.kitchen']['label'] == 'Hotel Restaurant (legacy Kitchen)'
