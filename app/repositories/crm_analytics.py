"""Read model for CRM analytics. No mutation or authority inference."""
from app.core.config import get_settings
from app.db.mongo import get_runtime_motor_database

LIMIT = 10000
FIELDS = {
    "contacts": ("business_crm_contacts", "name entity_type relationship_types category_id acquisition_source next_follow_up_at stage createdAt updatedAt sampleData tags"),
    "enquiries": ("real_estate_enquiries", "name source status lead_id property_id createdAt updatedAt sampleData message"),
    "leads": ("real_estate_leads", "name source stage enquiry_id property_id assigned_to createdAt updatedAt sampleData requirements message"),
    "visits": ("real_estate_site_visits", "lead_id property_id scheduled_at status outcome createdAt updatedAt sampleData notes"),
}

async def read_rows(db_name, resource):
    collection, fields = FIELDS[resource]
    database = get_runtime_motor_database(get_settings(), database_name=db_name)
    rows = await database[collection].find({}, {field: 1 for field in fields.split()}).limit(LIMIT + 1).to_list(LIMIT + 1)
    if len(rows) > LIMIT:
        return None
    return [{"id": str(row["_id"]), **{k: v for k, v in row.items() if k != "_id"}} for row in rows]


async def read_links(db_name):
    database = get_runtime_motor_database(get_settings(), database_name=db_name)
    rows = await database["business_crm_source_links"].find({}, {"_id": 0, "source": 1, "contact_id": 1, "record_id": 1}).limit(LIMIT + 1).to_list(LIMIT + 1)
    return None if len(rows) > LIMIT else rows
