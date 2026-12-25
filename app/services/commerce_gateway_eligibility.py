"""Conservative provider setup assessment, reviewed 2026-11-03.

Published availability is not a merchant-account or service verification.
Unknown cases remain reviewable; never infer approval from customer destinations.
"""
STRIPE_COUNTRIES = set('AU AT BE BR BG CA HR CY CZ DK EE FI FR DE GI GR HK HU IE IT JP LV LI LT LU MY MT MX NL NZ NO PL PT RO SG SK SI ES SE CH TH AE GB US'.split())
PAYPAL_CURRENCIES = set('AUD BRL CAD CNY CZK DKK EUR HKD HUF ILS JPY MYR MXN TWD NZD NOK PHP PLN GBP RUB SGD SEK CHF THB USD'.split())


def assess(kind, provider, country, currency, origin_country=None):
    result = {'setupSupported': True, 'eligibility': 'Account review required',
              'note': 'Confirm merchant registration, receiving currency and enabled services with the provider.',
              'source': None, 'eligibilityReviewedAt': '2026-11-03', 'eligibilityStatus': 'review'}
    if kind == 'payments' and provider == 'stripe':
        result['source'] = 'https://stripe.com/global'
        if country in STRIPE_COUNTRIES:
            result.update(eligibility='Country listed · account review required', eligibilityStatus='country_listed')
        elif country in {'IN', 'ID'}:
            result.update(eligibility='Preview / invitation review', note='India and Indonesia are listed as preview markets. New Stripe accounts in India are invite-only; an existing approved account still needs verification.')
        elif country:
            result.update(setupSupported=False, eligibility='Country not in direct Stripe availability', eligibilityStatus='not_listed', note='The saved business country is not on the reviewed direct Stripe availability list. Extended-network providers require a separate integration.')
    elif kind == 'payments' and provider == 'paypal':
        result['source'] = 'https://developer.paypal.com/api/codes/currency/'
        if currency and currency not in PAYPAL_CURRENCIES:
            result.update(setupSupported=False, eligibility='Presentment currency not supported', eligibilityStatus='currency_not_listed', note='The saved currency is absent from the reviewed PayPal REST currency list. No currency conversion is applied.')
        else:
            result['note'] = 'The currency is listed by PayPal. Receiving-country rules, account approval and payment receiving preferences still need confirmation.'
            if currency in {'CNY', 'MYR'}:
                result['note'] = 'PayPal restricts this payment currency to in-country receiving accounts. Confirm the receiving account country before activation; the app performs no currency conversion.'
                result['eligibility'] = 'Receiving-country restriction'
            elif currency == 'BRL':
                result['note'] = 'PayPal restricts BRL holding to Brazilian accounts and may convert receipts for other accounts. Confirm receiving country, conversion and fees with the provider; the app performs no currency conversion.'
    elif kind == 'payments' and provider == 'authorizenet':
        result['source'] = 'https://support.authorize.net/knowledgebase/Knowledgearticle/?code=000001210'
        result['note'] = 'Confirm the merchant processor and settlement currency. Authorize.Net support specifies US/Canada merchant banking; other official marketing pages list broader regions, so overseas eligibility requires provider confirmation.'
    elif kind == 'payments' and provider == 'razorpay':
        result['source'] = 'https://razorpay.com/docs/payments/international-payments/'
        result['note'] = 'Confirm the account programme for the business registration country. International customer payments and international merchant onboarding have separate approval requirements.'
    elif kind == 'shipping':
        result['note'] = 'Confirm the ship-from country, carrier account, services and label permissions. Business registration and delivery destinations do not establish carrier availability.'
        if not origin_country:
            result.update(eligibility='Shipping origin required', eligibilityStatus='origin_missing')
        if provider in {'usps', 'indiapost'}:
            result.update(setupSupported=False, eligibility='Carrier-contract adapter required', eligibilityStatus='adapter_required', note='This integration requires an approved carrier-contract endpoint. Generic credential setup and activation are unavailable.')
    return result
