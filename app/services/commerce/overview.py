from sqlalchemy.orm import Session
from app.db.mongo import get_runtime_motor_database
from app.core.config import get_settings


async def get_overview(db: Session, *, tenant_slug: str, db_name: str) -> dict:
    mongo_db = get_runtime_motor_database(get_settings(), database_name=db_name)
    
    product_count = await mongo_db["commerce_products"].count_documents({})
    order_count = await mongo_db["commerce_orders"].count_documents({})
    category_count = await mongo_db["commerce_categories"].count_documents({})
    vendor_count = await mongo_db["commerce_vendors"].count_documents({})
    
    return {
        "tenant_slug": tenant_slug,
        "products": product_count,
        "orders": order_count,
        "categories": category_count,
        "vendors": vendor_count,
    }
