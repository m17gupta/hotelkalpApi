from app.services.restaurant_allocation_migration import preview, target_catalog


def fixture(legacy=True, shared=None, **features):
    return {'revision': 4, 'compatibility': 'allocation-v2',
            'modules': {'hotel.kitchen': legacy, 'hotel.operations': True,
                        'hotel.finance': True, 'restaurant.workspace': shared},
            'features': {'hotel.kitchen.menu': True, 'hotel.kitchen.orders': True,
                         'hotel.kitchen.order_invoices': True, 'hotel.kitchen.settings': True,
                         'restaurant.tables': None, **features}}


def test_candidate_catalog_has_one_food_module_and_independent_hotel_meal_plans():
    target = target_catalog()
    hotel = next(item for item in target['verticals'] if item['key'] == 'hotel')
    assert 'hotel.kitchen' not in hotel['modules']
    assert 'hotel.kitchen' not in target['moduleDefinitions']
    assert set(target['sharedModules']['restaurant.workspace']) == {
        'restaurant.menu', 'restaurant.orders', 'restaurant.tables',
        'restaurant.order_invoices', 'restaurant.settings'}
    assert 'hotel.properties.meal_plans' in hotel['modules']['hotel.properties']
    assert 'restaurant.workspace' in target['onboardingPresets']['hotel.full_service']['modules']
    assert 'restaurant.workspace' not in target['onboardingPresets']['hotel.independent_stay']['modules']


def test_legacy_food_migrates_as_proposal_without_enabling_tables():
    source = fixture()
    result = preview(source, {'flags': {'kitchen': True, 'mealPlans': False}})
    assert result['sourceRevision'] == 4 and result['requiresReview']
    assert 'hotel.kitchen' not in result['proposedModules']
    assert result['proposedModules']['restaurant.workspace'] is True
    assert result['proposedFeatures']['restaurant.menu'] is True
    assert result['proposedFeatures']['restaurant.order_invoices'] is True
    assert result['proposedFeatures']['restaurant.settings'] is True
    assert result['proposedFeatures']['restaurant.tables'] is False
    assert result['mealPlans'] is False
    assert source['modules']['hotel.kitchen'] is True


def test_grand_eagle_reported_conflict_preserves_explicit_off_until_review():
    result = preview(fixture(shared=False), {'flags': {'mealPlans': True}})
    assert result['conflicts'][0]['control'] == 'restaurant.workspace'
    assert result['proposedModules']['restaurant.workspace'] is False
    assert all(result['proposedFeatures'][key] is False for key in target_catalog()['sharedModules']['restaurant.workspace'])
    assert result['mealPlans'] is True


def test_missing_prerequisite_and_disabled_legacy_switch_cannot_propose_food_grant():
    source = fixture()
    source['modules']['hotel.finance'] = False
    result = preview(source, {'flags': {'kitchen': False}})
    assert result['conflicts']
    assert result['proposedModules']['restaurant.workspace'] is None
    assert result['proposedFeatures']['restaurant.menu'] is None
    assert result['mealPlans'] is False


def test_shared_standalone_restaurant_preserves_existing_billing_and_unknown_settings():
    source = {'revision': 2,'compatibility':'allocation-v2',
              'modules': {'restaurant.workspace': True},
              'features': {'restaurant.menu': True,'restaurant.orders': True,'restaurant.tables': False}}
    result = preview(source, {})
    assert result['proposedFeatures']['restaurant.order_invoices'] is True
    assert result['proposedFeatures']['restaurant.settings'] is None
    assert result['proposedFeatures']['restaurant.tables'] is False
    assert 'restaurant.settings' in result['unresolved']
