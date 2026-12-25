import secrets
from fastapi import HTTPException
from app.services.kalp_hotel.room_attributes import ensure_capacity
from app.repositories.kalp_hotel.booking_sources import validate_selection
from app.services.kalp_hotel.booking_times import normalize_times
from app.services.kalp_hotel.inventory_lock import inventory_lock
from app.services.kalp_hotel.inventory_calendar import ensure_booking_available
from app.repositories.kalp_hotel import bookings as repo
from app.services.kalp_hotel.base_quote import apply as apply_base_quote
from app.services.kalp_hotel.booking_guests import validate_guests, require_registration_for_checkin
from app.core.config import get_settings
from app.db.hotel_scope import get_hotel_database as get_runtime_motor_database
from app.services.kalp_hotel.booking_edit import pending_without_room, room_number
from app.schemas.kalp_hotel.visit_purpose import VISIT_PURPOSE_NAMES


def normalize_visit_purpose(data, *, creating=False):
    """Validate direct canonical callers too; omission keeps old retry fingerprints."""
    data = dict(data)
    if 'visit_purpose' not in data and 'visitPurpose' not in data:
        return data
    if 'visit_purpose' in data and 'visitPurpose' in data and data['visit_purpose'] != data['visitPurpose']:
        raise HTTPException(422, 'Conflicting visit-purpose aliases.')
    purpose = data.pop('visitPurpose', data.get('visit_purpose'))
    if purpose is not None and (not isinstance(purpose, str) or purpose not in VISIT_PURPOSE_NAMES):
        raise HTTPException(422, 'Choose a supported visit purpose or leave it unrecorded.')
    if purpose is None and creating:
        data.pop('visit_purpose', None)
    else:
        data['visit_purpose'] = purpose
    return data


def _serialize_booking(item) -> dict:
    dump = pending_without_room(item.model_dump(by_alias=True))
    dump['roomAssignmentPending'] = not room_number(dump) and dump.get('status') == 'pending'
    ref = dump.get("bookingRef") or dump.get("booking_ref")
    if ref:
        if "bookingRef" not in dump or not dump["bookingRef"]:
            dump["bookingRef"] = ref
        if "booking_ref" not in dump or not dump["booking_ref"]:
            dump["booking_ref"] = ref
        if "pin" not in dump or not dump["pin"]:
            dump["pin"] = ref
    return dump


async def generate_unique_booking_ref(db_name: str) -> str:
    database = get_runtime_motor_database(get_settings(), database_name=db_name)
    coll = database["bookings"]
    for _ in range(15):
        num = secrets.randbelow(900000) + 100000
        ref = f"BK{num}"
        try:
            existing = await coll.find_one({"bookingRef": ref})
            if not existing:
                return ref
        except (KeyError, TypeError, Exception):
            return ref
    return f"BK{secrets.randbelow(900000) + 100000}"


async def list_all(db_name: str) -> list[dict]:
    items = await repo.list_all(db_name)
    return [_serialize_booking(item) for item in items]


async def get_by_id(db_name: str, id: str) -> dict | None:
    item = await repo.get_by_id(db_name, id)
    from app.services.kalp_hotel.reservation_status import booking_rows
    return (await booking_rows(db_name, [_serialize_booking(item)]))[0] if item else None


async def create(db_name: str, data: dict, *, request_key: str | None = None, actor_id: str | None = None) -> dict:
    data = normalize_visit_purpose(data, creating=True)
    data = pending_without_room(data)
    if data.get('meal_quantity') is None: data.pop('meal_quantity', None)
    if not data.get('coupon_code'): data.pop('coupon_code', None)
    if data.get('coupon_code') and not request_key:
        raise HTTPException(422, 'Use Idempotency-Key when saving a coupon booking.')
    if not room_number(data) and str(data.get('status', '')).lower().replace('_', '-') == 'checked-in':
        raise HTTPException(422, 'Assign a room number before check-in. Room type alone is not an assignment.')
    if str(data.get('status','')).lower().replace('_','-') in {'checked-out','completed'} or data.get('check_out_actual') or data.get('checkOutActual'):
        raise HTTPException(409,'Create the booking and record payment before checkout.')
    require_registration_for_checkin(data)
    # The authenticated caller supplies the actor, never the request body.
    # Store the retry identity in the booking insert itself so a process failure
    # between insertion and response cannot create another reservation.
    identity = fingerprint = None
    if request_key is not None:
        import re, json
        from hashlib import sha256
        from app.db.hotel_scope import property_identity
        if not actor_id or not re.fullmatch(r'[A-Za-z0-9_-]{8,100}', request_key):
            raise HTTPException(422, 'Use an 8–100 character reservation request key.')
        identity = 'web_' + sha256(json.dumps([property_identity(db_name), actor_id, request_key]).encode()).hexdigest()
        fingerprint = sha256(json.dumps(data, sort_keys=True, separators=(',', ':'), default=str).encode()).hexdigest()
    async with inventory_lock(db_name):
        if identity:
            database = get_runtime_motor_database(get_settings(), database_name=db_name)
            from app.services.kalp_hotel.business_compatibility import command_identity
            identity = await command_identity(database,'bookings',lambda name:'web_'+sha256(json.dumps([name,actor_id,request_key]).encode()).hexdigest())
            existing = await database['bookings'].find_one({'_id': identity})
            if existing:
                if existing.get('_requestFingerprint') != fingerprint:
                    raise HTTPException(409, 'This request key was already used for different reservation details.')
                saved = await repo.get_by_id(db_name, identity)
                if not saved: raise HTTPException(409, 'Reservation identity requires reconciliation.')
                return _serialize_booking(saved)

        # Normalize optional room_number
        num = data.get("room_number") or data.get("roomNumber")
        if num in (None, "", "null") or (isinstance(num, str) and not num.strip()):
            data["room_number"] = None
            data["roomNumber"] = None
        elif isinstance(num, str):
            data["room_number"] = num.strip()
            data["roomNumber"] = num.strip()

        # Ensure booking reference and pin (e.g. BK199529)
        ref = data.get("booking_ref") or data.get("bookingRef") or data.get("pin")
        if not ref:
            ref = await generate_unique_booking_ref(db_name)
        data["booking_ref"] = str(ref).strip()
        data["bookingRef"] = str(ref).strip()
        pin = data.get("pin")
        data["pin"] = str(pin).strip() if pin else str(ref).strip()

        if data.get('meal_plan_id'):
            from app.services.kalp_hotel.meal_plans import require_active
            await require_active(db_name, data['meal_plan_id'])
        from app.services.kalp_hotel.room_type_options import validate_booking
        await validate_booking(db_name, data)
        await ensure_capacity(db_name, data)
        data = await validate_selection(db_name, data)
        data = await normalize_times(db_name, data)
        data = await apply_base_quote(db_name, data)
        if not data.get("apply_base_quote"):
            from decimal import Decimal
            from app.services.kalp_hotel.base_quote import compute_blueprint_tax
            subtotal = Decimal(str(data.get("total_room_cost") or 0)) + Decimal(str(data.get("total_meal_cost") or 0))
            if subtotal > 0:
                tax_info = await compute_blueprint_tax(db_name, subtotal)
                data |= {
                    "subtotal_before_tax": tax_info["subtotalBeforeTax"],
                    "tax_rate": tax_info["taxRate"],
                    "tax_amount": tax_info["taxAmount"],
                    "prices_include_tax": tax_info["pricesIncludeTax"],
                    "tax_breakdown": tax_info["taxBreakdown"],
                    "grand_total": tax_info["totalWithTax"],
                }
        data = await validate_guests(db_name, data)
        await ensure_booking_available(db_name, data)
        if identity:
            data = data | {'_id': identity, '_requestFingerprint': fingerprint, '_requestActor': actor_id}
        coupon = (data.get('base_quote') or {}).get('coupon')
        if coupon:
            from app.services.kalp_hotel.transaction_support import require_transactions
            from app.repositories.kalp_hotel.coupons import consume
            await require_transactions(database)
            try:
                async with await database.client.start_session() as transaction:
                    async with transaction.start_transaction():
                        await consume(db_name, coupon, identity, actor_id, transaction)
                        item = await repo.create(db_name, data, session=transaction)
            except HTTPException: raise
            except Exception as error:
                raise HTTPException(503, 'Coupon booking outcome is uncertain. Retry the same Idempotency-Key and payload to reconcile.') from error
        else:
            item = await repo.create(db_name, data)
        return _serialize_booking(item)


async def update(db_name: str, id: str, data: dict, *, enquiry_quote_hash: str | None = None) -> dict | None:
    data = normalize_visit_purpose(data)
    async with inventory_lock(db_name):
        existing = await repo.get_by_id(db_name, id)
        if not existing: return None
        if enquiry_quote_hash:
            from app.services.kalp_hotel.enquiries import conversion_quote
            quote, _ = await conversion_quote(db_name,id,data['room_type_id'],data.get('room_number') or '',data['booking_source_id'],data['status'])
            if quote['enquiryHash'] != enquiry_quote_hash:
                raise HTTPException(409,'The enquiry or price changed. Review the charges again.')
        elif existing.is_enquiry:
            allowed={'guest_name','guest_email','guest_phone','special_requests','booking_source_id','booking_source_detail','status'}
            if set(data)-allowed or data.get('status',existing.status) not in {'pending','cancelled'}:
                raise HTTPException(409,'Review this enquiry and its charges before converting it to a booking.')
            data=await validate_selection(db_name,data,existing.model_dump())
            item=await repo.update(db_name,id,data)
            return _serialize_booking(item)
        merged_room = existing.model_dump() | data
        if not room_number(merged_room) and str(data.get('status', '')).lower().replace('_', '-') in {'confirmed', 'checked-in', 'checked-out', 'completed'}:
            raise HTTPException(422, 'Assign a room number first. This booking remains pending until a room is assigned.')
        if not enquiry_quote_hash and room_number(merged_room) != room_number(existing.model_dump()):
            raise HTTPException(409, 'Use booking edit to review the room assignment and updated charges before saving.')
        if not room_number(merged_room) and existing.status in {'pending', 'confirmed'} and data.get('status', existing.status) in {'pending', 'confirmed'}:
            data = data | {'status': 'pending'}
        if 'coupon_code' in data and data['coupon_code'].strip().upper() != existing.coupon_code.strip().upper():
            raise HTTPException(409, 'A saved booking keeps its original coupon binding. Reconcile discounts separately.')
        pricing_inputs={'check_in','check_out','adults','children','room_type_id','meal_plan_id','meal_quantity','total_room_cost','total_meal_cost','grand_total'}
        if (existing.meal_quantity is not None or existing.coupon_code) and any(k in data and data[k] != getattr(existing,k,None) for k in pricing_inputs) and not data.get('apply_base_quote'):
            raise HTTPException(422, 'Review a server quote before changing this booking price or meal basis.')
        if any(key in data and data[key] != getattr(existing, key, None) for key in ('meal_quantity','coupon_code')) and not data.get('apply_base_quote'):
            raise HTTPException(422, 'Review a fresh quote before changing meal quantity or coupon.')
        financial={'currency','total_room_cost','total_meal_cost','grand_total'}
        if any(key in data and data[key]!=getattr(existing,key,None) for key in financial):
            database=get_runtime_motor_database(get_settings(),database_name=db_name)
            claim=await database['hotel_invoice_claims'].find_one({'_id':id})
            invoice_id=(claim or {}).get('invoiceId',id)
            if await database['hotel_invoices'].find_one({'_id':invoice_id,'status':'issued'}):
                raise HTTPException(409,'Issued charges are immutable. Use the invoice credit/refund reconciliation workflow.')
        checkout=str(data.get('status','')).lower().replace('_','-') in {'checked-out','completed'} or bool(data.get('check_out_actual') or data.get('checkOutActual'))
        was_closed=str(existing.status).lower().replace('_','-') in {'checked-out','completed'}
        if checkout and not was_closed:
            changed={key for key,value in data.items() if value!=existing.model_dump().get(key)}
            if changed-{'status','check_in_actual','check_out_actual'}:
                raise HTTPException(409,'Save booking changes first, then refresh payment and check out.')
            from app.services.kalp_hotel.payment_policy import require_paid
            await require_paid(db_name,id)
        require_registration_for_checkin(existing.model_dump() | data)
        if (existing.customer_cancellation or {}).get('status')=='requested' and str(data.get('status','')).lower().replace('_','-') in {'cancelled','canceled'}:
            raise HTTPException(409,'Resolve this customer cancellation through the cancellation review panel.')
        if existing.group_id:
            changed={key for key,value in data.items() if value!=existing.model_dump().get(key) and key not in {'apply_base_quote','manual_adjustment','manual_adjustment_reason','quote_source','base_quote_hash'}}
            if data.get('apply_base_quote') or changed-{'status','check_in_actual','check_out_actual'} or data.get('status') in {'cancelled','canceled'}:
                raise HTTPException(409,'Edit or cancel this room allocation through its group reservation to preserve the shared quote.')
        from app.services.kalp_hotel.room_type_options import validate_booking
        await validate_booking(db_name, data, existing.model_dump())
        data = await validate_selection(db_name, data, existing.model_dump())
        merged = await normalize_times(db_name, existing.model_dump() | data)
        if data.get('nightly_rate_override') is not None and not data.get('apply_base_quote'):
            raise HTTPException(422, 'Calculate and accept a server quote before changing the room rate.')
        if data.get("apply_base_quote"):
            merged = await apply_base_quote(db_name, merged)
            database=get_runtime_motor_database(get_settings(),database_name=db_name)
            if await database['hotel_invoices'].find_one({'status':'issued','$or':[{'bookingId':id},{'bookingIds':id},{'_id':id}]}):
                raise HTTPException(409, 'Issued charges cannot be repriced. Use invoice reconciliation.')
            data |= {key: merged[key] for key in ("currency","total_room_cost","total_meal_cost","meal_plan_code","subtotal_before_tax","tax_rate","tax_amount","prices_include_tax","tax_breakdown","grand_total","nights","base_quote")}
        elif "total_room_cost" in data or "total_meal_cost" in data:
            from decimal import Decimal
            from app.services.kalp_hotel.base_quote import compute_blueprint_tax
            subtotal = Decimal(str(merged.get("total_room_cost") or 0)) + Decimal(str(merged.get("total_meal_cost") or 0))
            if subtotal > 0:
                tax_info = await compute_blueprint_tax(db_name, subtotal)
                data |= {
                    "subtotal_before_tax": tax_info["subtotalBeforeTax"],
                    "tax_rate": tax_info["taxRate"],
                    "tax_amount": tax_info["taxAmount"],
                    "prices_include_tax": tax_info["pricesIncludeTax"],
                    "tax_breakdown": tax_info["taxBreakdown"],
                    "grand_total": tax_info["totalWithTax"],
                }
        if merged.get("arrival_time"):
            data |= {key: merged[key] for key in ("arrival_time","departure_time","booking_timezone","arrival_at","departure_at","nights")}
        if any(key in data for key in ("customer_id", "co_guests", "adults", "children", "room_type_id")) and (merged.get("customer_id") or merged.get("co_guests")):
            validated = await validate_guests(db_name, merged)
            data |= {key: validated[key] for key in ("customer_id", "co_guests", "guest_name", "guest_email", "guest_phone")}
        await ensure_capacity(db_name, existing.model_dump() | data)
        await ensure_booking_available(db_name, existing.model_dump() | data, id)
        if "room_number" in data or "roomNumber" in data:
            num = data.get("room_number") or data.get("roomNumber")
            if num in (None, "", "null") or (isinstance(num, str) and not num.strip()):
                data["room_number"] = None
                data["roomNumber"] = None
            elif isinstance(num, str):
                data["room_number"] = num.strip()
                data["roomNumber"] = num.strip()
        item = await repo.update(db_name, id, data)
        return _serialize_booking(item) if item else None


async def delete(db_name: str, id: str) -> bool:
    async with inventory_lock(db_name):
        existing=await repo.get_by_id(db_name,id)
        if existing and existing.group_id: raise HTTPException(409,'Cancel this allocation through its group reservation; group booking history cannot be deleted.')
        if existing:
            from app.repositories.kalp_hotel.compatibility import identity_filter
            database=get_runtime_motor_database(get_settings(),database_name=db_name)
            raw=await database['bookings'].find_one(await identity_filter(database['bookings'],id))
            if (raw or {}).get('portalCustomerId') or await database['hotel_invoices'].find_one({'bookingId':str(existing.id)}):
                raise HTTPException(409,'Website reservations and bookings with invoices retain their history. Use the cancellation workflow.')
        return await repo.delete(db_name, id)


async def list_by_customer(db_name: str, customer_id: str) -> list[dict]:
    items = await repo.list_by_customer(db_name, customer_id)
    return [_serialize_booking(item) for item in items]


async def resolve_cancellation(db_name, booking_id, payload, actor_id, permissions):
    from datetime import datetime, UTC
    from app.repositories.kalp_hotel.compatibility import identity_filter
    async with inventory_lock(db_name):
        database=get_runtime_motor_database(get_settings(),database_name=db_name)
        query=await identity_filter(database['bookings'],booking_id)
        booking=await database['bookings'].find_one(query)
        if not booking:raise HTTPException(404,'Booking not found.')
        request=booking.get('customerCancellation')
        if not request or request.get('requestedAt')!=payload['expected_requested_at']:
            raise HTTPException(409,'Cancellation request changed. Reload before resolving.')
        if request.get('status')!='requested':
            if request.get('status')==payload['decision'] and request.get('resolutionReason')==payload['reason']:
                saved = await repo.get_by_id(db_name, booking_id)
                return _serialize_booking(saved) if saved else None
            raise HTTPException(409,'This cancellation request has already been resolved.')
        if booking.get('groupId'):raise HTTPException(409,'Resolve group cancellations through the group workspace.')
        if booking.get('status') not in {'pending','confirmed'}:raise HTTPException(409,'Booking status changed. Review its current lifecycle before resolving.')
        issued=await database['hotel_invoices'].find_one({'bookingId':booking_id,'status':'issued'})
        if payload['decision']=='approved' and issued:
            if 'hotel.finance.manage' not in permissions:raise HTTPException(403,'Finance management is required to cancel a booking with an issued invoice.')
            if not payload.get('acknowledge_invoice_review'):raise HTTPException(422,'Acknowledge that the issued invoice requires separate finance review; cancellation does not void or refund it.')
        resolved=request|{'status':payload['decision'],'resolutionReason':payload['reason'],'resolvedAt':datetime.now(UTC).isoformat(),'resolvedBy':actor_id,'invoiceReviewRequired':bool(issued) and payload['decision']=='approved'}
        changes={'customerCancellation':resolved,'updatedAt':datetime.now(UTC)}
        if payload['decision']=='approved':changes['status']='cancelled'
        await database['bookings'].update_one(query,{'$set':changes})
        saved = await repo.get_by_id(db_name, booking_id)
        return _serialize_booking(saved) if saved else None
