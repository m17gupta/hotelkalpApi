from app.models.commerce.categories import CommerceCategory
from app.models.commerce.manufacturers import CommerceManufacturer
from app.models.commerce.vendors import CommerceVendor
from app.models.commerce.collections import CommerceCollection
from app.models.commerce.attribute_sets import CommerceAttributeSet
from app.models.commerce.brands import CommerceBrand
from app.models.commerce.products import CommerceProduct, CommerceVariant
from app.models.commerce.warehouses import CommerceWarehouse, CommerceWarehouseStock
from app.models.commerce.stock import CommerceStockLedgerEntry
from app.models.commerce.tax_profiles import CommerceTaxProfile
from app.models.commerce.price_lists import CommercePriceList, CommercePriceListItem
from app.models.commerce.coupons import CommerceCoupon
from app.models.commerce.orders import CommerceOrder, CommerceOrderLine
from app.models.commerce.fulfillments import CommerceFulfillment, CommerceFulfillmentLine
from app.models.commerce.shipments import CommerceShipment
from app.models.commerce.payments import CommercePayment
from app.models.commerce.refunds import CommerceRefund
from app.models.commerce.invoices import CommerceInvoice
from app.models.commerce.returns import CommerceReturn, CommerceReturnLine
from app.models.commerce.settlements import CommerceSettlement, CommerceSettlementEntry

COMMERCE_MODELS = [
    CommerceCategory,
    CommerceManufacturer,
    CommerceBrand,
    CommerceVendor,
    CommerceCollection,
    CommerceAttributeSet,
    CommerceProduct,
    CommerceVariant,
    CommerceWarehouse,
    CommerceWarehouseStock,
    CommerceStockLedgerEntry,
    CommerceTaxProfile,
    CommercePriceList,
    CommercePriceListItem,
    CommerceCoupon,
    CommerceOrder,
    CommerceOrderLine,
    CommerceFulfillment,
    CommerceFulfillmentLine,
    CommerceShipment,
    CommercePayment,
    CommerceRefund,
    CommerceInvoice,
    CommerceReturn,
    CommerceReturnLine,
    CommerceSettlement,
    CommerceSettlementEntry,
]
