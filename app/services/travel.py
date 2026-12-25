from collections import Counter, defaultdict
from datetime import date

from sqlalchemy.orm import Session

from app.repositories import platform as platform_repository
from app.repositories import travel as travel_repository
from app.services.errors import ConflictError, NotFoundError
from app.services.platform import get_tenant_or_raise


def _tenant(db: Session, tenant_slug: str):
    return get_tenant_or_raise(db, tenant_slug=tenant_slug)


async def _package_or_raise(db_name: str, *, tenant_id: str, package_id: str):
    package = await travel_repository.get_package(db_name, package_id=package_id)
    if package is None:
        raise NotFoundError(f"Travel package '{package_id}' was not found.")
    return package


async def _departure_or_raise(db_name: str, *, tenant_id: str, departure_id: str):
    departure = await travel_repository.get_departure(db_name, departure_id=departure_id)
    if departure is None:
        raise NotFoundError(f"Travel departure '{departure_id}' was not found.")
    return departure


async def _lead_or_raise(db_name: str, *, tenant_id: str, lead_id: str):
    lead = await travel_repository.get_lead(db_name, lead_id=lead_id)
    if lead is None:
        raise NotFoundError(f"Travel lead '{lead_id}' was not found.")
    return lead


def _tenant_record_id(db: Session, tenant_slug: str) -> str:
    return str(get_tenant_or_raise(db, tenant_slug=tenant_slug).id)


def _serialize_itinerary_day(model) -> dict[str, object]:
    # Support both object and dict (models return dicts now)
    if isinstance(model, dict):
        res = model.copy()
        res["id"] = str(res["id"])
        res["package_id"] = str(res["package_id"])
        return res
    return {
        "id": str(model.id),
                "package_id": str(model.package_id),
        "day_number": model.day_number,
        "title": model.title,
        "summary": model.summary,
        "hotel_ref_id": str(model.hotel_ref_id) if model.hotel_ref_id else None,
        "activity_ref_ids": [str(rid) for rid in model.activity_ref_ids] if model.activity_ref_ids else [],
        "transfer_ref_ids": [str(rid) for rid in model.transfer_ref_ids] if model.transfer_ref_ids else [],
    }


def _serialize_package(model, itinerary_by_package: dict[str, list[dict[str, object]]]) -> dict[str, object]:
    return {
        "id": str(model.id),
                "code": model.code,
        "slug": model.slug,
        "title": model.title,
        "summary": model.summary,
        "origin_city": model.origin_city,
        "destination_city": model.destination_city,
        "destination_country": model.destination_country,
        "duration_days": model.duration_days,
        "base_price_minor": model.base_price_minor,
        "currency": model.currency,
        "status": model.status,
        "category": getattr(model, "category", "holiday"),
        "markup_percent": getattr(model, "markup_percent", 0.0),
        "pricing_breakdown": getattr(model, "pricing_breakdown", None),
        "tiered_options": getattr(model, "tiered_options", []) or [],
        "inclusions": getattr(model, "inclusions", []) or [],
        "exclusions": getattr(model, "exclusions", []) or [],
        "featured": bool(getattr(model, "featured", False)),
        "min_pax": getattr(model, "min_pax", 1),
        "max_pax": getattr(model, "max_pax", None),
        "itinerary_days": model.itinerary_days if model.itinerary_days is not None else itinerary_by_package.get(str(model.id), []),
        "source_details": model.source_details,
        "import_issues": model.import_issues,
        "created_at": model.created_at.isoformat(),
    }


def _serialize_departure(model) -> dict[str, object]:
    return {
        "id": str(model.id),
                "package_id": str(model.package_id),
        "departure_date": model.departure_date.isoformat(),
        "return_date": model.return_date.isoformat(),
        "seats_total": model.seats_total,
        "seats_available": model.seats_available,
        "price_override_minor": model.price_override_minor,
        "status": model.status,
        "created_at": model.created_at.isoformat(),
    }


def _serialize_lead(model) -> dict[str, object]:
    return {
        "website_customer_linkable": bool(model.portal_customer_id),
        "id": str(model.id),
        "booking_id": model.booking_id,
                "source": model.source,
        "interested_package_id": str(model.interested_package_id) if model.interested_package_id else None,
        "departure_id": str(model.departure_id) if model.departure_id else None,
        "customer_id": str(model.customer_id) if model.customer_id else None,
        "contact_name": model.contact_name,
        "contact_phone": model.contact_phone,
        "travelers_count": model.travelers_count,
        "desired_departure_date": model.desired_departure_date.isoformat() if model.desired_departure_date else None,
        "budget_minor": model.budget_minor,
        "currency": model.currency,
        "status": model.status,
        "notes": model.notes,
        "created_at": model.created_at.isoformat(),
    }


def _audit(db: Session, *, tenant_id: str, actor_user_id: str, action: str, subject_type: str, subject_id: str, metadata: dict[str, object]) -> None:
    platform_repository.create_audit_event(
        db,
        tenant_id=tenant_id,
        actor_user_id=actor_user_id,
        action=action,
        subject_type=subject_type,
        subject_id=subject_id,
        metadata_json=metadata)


def _outbox_lead(db: Session, *, tenant_id: str, lead) -> None:
    platform_repository.enqueue_outbox_event(
        db,
        tenant_id=tenant_id,
        aggregate_id=str(lead.id),
        event_name="travel.lead.updated",
        payload_json={
            "lead_id": str(lead.id),
            "interested_package_id": str(lead.interested_package_id) if lead.interested_package_id else None,
            "departure_id": str(lead.departure_id) if lead.departure_id else None,
            "status": lead.status,
        })


def _normalize_departure_status(*, requested_status: str, seats_available: int) -> str:
    if requested_status == "closed":
        return "closed"
    if seats_available == 0:
        return "sold_out"
    return "scheduled"


def _build_itinerary_map(itinerary_days: list) -> dict[str, list[dict[str, object]]]:
    itinerary_by_package: dict[str, list[dict[str, object]]] = defaultdict(list)
    for item in itinerary_days:
        itinerary_by_package[str(item.package_id)].append(_serialize_itinerary_day(item))
    return itinerary_by_package


async def get_overview(db: Session, *, db_name: str, tenant_slug: str) -> dict[str, object]:
    tenant = _tenant(db, tenant_slug)
    packages = await travel_repository.list_packages(db_name)
    departures = await travel_repository.list_departures(db_name)
    leads = await travel_repository.list_leads(db_name)

    departure_statuses = Counter(item.status for item in departures)
    lead_pipeline = Counter(item.status for item in leads)
    package_statuses = Counter(item.status for item in packages)
    upcoming_departures = sum(1 for item in departures if item.status == "scheduled" and item.departure_date >= date.today())

    return {
        "tenant_id": tenant.slug,
        "tenant_record_id": str(tenant.id),
        "packages": len(packages),
        "package_statuses": dict(package_statuses),
        "departures": dict(departure_statuses),
        "lead_pipeline": dict(lead_pipeline),
        "upcoming_departures": upcoming_departures,
        "focus": [
            "package and itinerary governance",
            "departure seat control",
            "lead qualification and quote workflow",
        ],
    }


async def list_packages(
    db: Session,
    *,
    db_name: str,
    tenant_slug: str,
    q: str | None = None,
    status: str | None = None,
    destination: str | None = None,
    category: str | None = None,
    min_days: int | None = None,
    max_days: int | None = None,
    min_price: int | None = None,
    max_price: int | None = None,
    featured: bool | None = None,
    sort: str | None = None,
) -> list[dict[str, object]]:
    tenant = _tenant(db, tenant_slug)
    packages = await travel_repository.list_packages(db_name)
    itinerary = await travel_repository.list_itinerary_days(db_name, package_ids=[item.id for item in packages])
    itinerary_by_package = _build_itinerary_map(itinerary)
    rows = [_serialize_package(item, itinerary_by_package) for item in packages]
    needle = (q or "").strip().lower()
    dest_filter = (destination or "").strip().lower()
    cat_filter = (category or "").strip().lower()
    filtered = []
    for row in rows:
        if status and row.get("status") != status:
            continue
        if cat_filter and str(row.get("category") or "").lower() != cat_filter:
            continue
        if dest_filter and dest_filter not in f"{row.get('destination_city', '')} {row.get('destination_country', '')}".lower():
            continue
        if featured is not None and bool(row.get("featured")) != featured:
            continue
        days = int(row.get("duration_days") or 0)
        if min_days is not None and days < min_days:
            continue
        if max_days is not None and days > max_days:
            continue
        price = int(row.get("base_price_minor") or 0)
        if min_price is not None and price < min_price:
            continue
        if max_price is not None and price > max_price:
            continue
        if needle and needle not in f"{row.get('title', '')} {row.get('code', '')} {row.get('destination_city', '')} {row.get('origin_city', '')}".lower():
            continue
        filtered.append(row)
    if sort == "price_low":
        filtered.sort(key=lambda r: int(r.get("base_price_minor") or 0))
    elif sort == "price_high":
        filtered.sort(key=lambda r: int(r.get("base_price_minor") or 0), reverse=True)
    elif sort == "duration_low":
        filtered.sort(key=lambda r: int(r.get("duration_days") or 0))
    elif sort == "duration_high":
        filtered.sort(key=lambda r: int(r.get("duration_days") or 0), reverse=True)
    elif sort == "title_asc":
        filtered.sort(key=lambda r: str(r.get("title") or "").lower())
    return filtered


async def create_package(db: Session, *, db_name: str, tenant_slug: str, actor_user_id: str, code: str, slug: str, title: str, summary: str | None, origin_city: str, destination_city: str, destination_country: str, duration_days: int, base_price_minor: int, currency: str, status: str, itinerary_days: list[dict[str, object]], source_details: dict | None = None, extra: dict[str, object] | None = None) -> dict[str, object]:
    tenant = _tenant(db, tenant_slug)
    if await travel_repository.find_package_by_code(db_name, code=code):
        raise ConflictError(f"Travel package code '{code}' already exists.")
    if await travel_repository.find_package_by_slug(db_name, slug=slug):
        raise ConflictError(f"Travel package slug '{slug}' already exists.")

    if not itinerary_days:
        raise ConflictError("Travel packages require at least one itinerary day.")

    seen_day_numbers: set[int] = set()
    for item in itinerary_days:
        day_number = int(item["day_number"])
        if day_number > duration_days:
            raise ConflictError("Itinerary day number cannot exceed package duration.")
        if day_number in seen_day_numbers:
            raise ConflictError("Itinerary day numbers must be unique within a package.")
        seen_day_numbers.add(day_number)

    await travel_repository.validate_itinerary_references(db_name, itinerary_days)
    from app.services.travel_media import index_record_media
    await index_record_media(db_name,'travel_packages','',{'itinerary_days':itinerary_days,'source_details':source_details},validate_only=True)
    package = await travel_repository.create_package(
        db_name,
        code=code,
        slug=slug,
        title=title,
        summary=summary,
        origin_city=origin_city,
        destination_city=destination_city,
        destination_country=destination_country,
        duration_days=duration_days,
        base_price_minor=base_price_minor,
        currency=currency,
        status=status, itinerary_days=sorted(itinerary_days, key=lambda day: day["day_number"]), source_details=source_details, extra=extra)


    # _audit(
        # db,
        # tenant_id=tenant_slug,
        # actor_user_id=actor_user_id,
        # action="travel.package.created",
        # subject_type="travel_package",
        # subject_id=str(package.id),
        # metadata={"code": code, "slug": slug, "itinerary_days": len(created_itinerary)})
    db.commit()
    from app.services.travel_locations import sync_location_usage
    await sync_location_usage(db_name)
    from app.services.travel_media import index_record_media
    await index_record_media(db_name,'travel_packages',str(package.id),_serialize_package(package, {}))
    return _serialize_package(package, {})


async def list_departures(
    db: Session,
    *,
    db_name: str,
    tenant_slug: str,
    package_id: str | None,
    status: str | None,
    sort: str | None = None,
) -> list[dict[str, object]]:
    tenant = _tenant(db, tenant_slug)
    if package_id:
        await _package_or_raise(db_name, tenant_id=tenant_slug, package_id=package_id)
    rows = [
        _serialize_departure(item)
        for item in await travel_repository.list_departures(db_name, package_id=package_id, status=status)
    ]
    if sort == "departure_desc":
        rows.sort(key=lambda r: str(r.get("departure_date") or ""), reverse=True)
    elif sort == "seats_low":
        rows.sort(key=lambda r: int(r.get("seats_available") or 0))
    elif sort == "price_low":
        rows.sort(key=lambda r: int(r.get("price_override_minor") or 0))
    return rows


async def create_departure(db: Session, *, db_name: str, tenant_slug: str, actor_user_id: str, package_id: str, departure_date: date, return_date: date, seats_total: int, seats_available: int, price_override_minor: int | None, status: str) -> dict[str, object]:
    tenant = _tenant(db, tenant_slug)
    await _package_or_raise(db_name, tenant_id=tenant_slug, package_id=package_id)

    if return_date <= departure_date:
        raise ConflictError("Return date must be later than departure date.")
    if seats_available > seats_total:
        raise ConflictError("Available seats cannot exceed total seats.")

    effective_status = _normalize_departure_status(requested_status=status, seats_available=seats_available)
    departure = await travel_repository.create_departure(
        db_name,
        package_id=package_id,
        departure_date=departure_date,
        return_date=return_date,
        seats_total=seats_total,
        seats_available=seats_available,
        price_override_minor=price_override_minor,
        status=effective_status)
    # _audit(
        # db,
        # tenant_id=tenant_slug,
        # actor_user_id=actor_user_id,
        # action="travel.departure.created",
        # subject_type="travel_departure",
        # subject_id=str(departure.id),
        # metadata={"package_id": str(package_id), "status": effective_status})
    db.commit()
    return _serialize_departure(departure)


async def update_departure_status(db: Session, *, db_name: str, tenant_slug: str, actor_user_id: str, departure_id: str, status: str) -> dict[str, object]:
    tenant = _tenant(db, tenant_slug)
    departure = await _departure_or_raise(db_name, tenant_id=tenant_slug, departure_id=departure_id)
    if status == "scheduled" and departure.seats_available == 0:
        raise ConflictError("A departure with zero available seats cannot be scheduled.")

    departure = await travel_repository.update_departure(
        db_name,
        departure_id=str(departure.id),
        data={
            "status": _normalize_departure_status(requested_status=status, seats_available=departure.seats_available),
        },
    )
    if departure is None:
        raise NotFoundError(f"Travel departure '{departure_id}' was not found.")
    # _audit(
        # db,
        # tenant_id=tenant_slug,
        # actor_user_id=actor_user_id,
        # action="travel.departure.updated",
        # subject_type="travel_departure",
        # subject_id=str(departure.id),
        # metadata={"status": departure.status})
    db.commit()
    return _serialize_departure(departure)


async def list_leads(
    db: Session,
    *,
    db_name: str,
    tenant_slug: str,
    status: str | None,
    interested_package_id: str | None,
    source: str | None = None,
    q: str | None = None,
    sort: str | None = None,
) -> list[dict[str, object]]:
    tenant = _tenant(db, tenant_slug)
    if interested_package_id:
        await _package_or_raise(db_name, tenant_id=tenant_slug, package_id=interested_package_id)
    rows = [
        _serialize_lead(item)
        for item in await travel_repository.list_leads(
            db_name,
            status=status,
            interested_package_id=interested_package_id)
    ]
    needle = (q or "").strip().lower()
    if source or needle:
        rows = [
            r for r in rows
            if (not source or str(r.get("source") or "").lower() == source.lower())
            and (not needle or needle in f"{r.get('contact_name', '')} {r.get('contact_phone', '')} {r.get('notes', '')}".lower())
        ]
    if sort == "budget_high":
        rows.sort(key=lambda r: int(r.get("budget_minor") or 0), reverse=True)
    elif sort == "travelers_high":
        rows.sort(key=lambda r: int(r.get("travelers_count") or 0), reverse=True)
    elif sort == "name_asc":
        rows.sort(key=lambda r: str(r.get("contact_name") or "").lower())
    return rows


async def create_lead(db: Session, *, db_name: str, tenant_slug: str, actor_user_id: str, source: str, interested_package_id: str | None, departure_id: str | None, customer_id: str | None, contact_name: str, contact_phone: str, travelers_count: int, desired_departure_date: date | None, budget_minor: int | None, currency: str, status: str, notes: str | None) -> dict[str, object]:
    tenant = _tenant(db, tenant_slug)
    if customer_id:
        from app.services.travel_lifecycle import database, find
        await find(database(db_name), 'travel_customers', customer_id)
    package = None
    departure = None
    if interested_package_id:
        package = await _package_or_raise(db_name, tenant_id=tenant_slug, package_id=interested_package_id)
    if departure_id:
        departure = await _departure_or_raise(db_name, tenant_id=tenant_slug, departure_id=departure_id)
    if package and departure and departure.package_id != str(package.id):
        raise ConflictError("Travel lead departure does not belong to the selected package.")

    lead = await travel_repository.create_lead(
        db_name,
        source=source,
        interested_package_id=str(package.id) if package else None,
        departure_id=str(departure.id) if departure else None,
        customer_id=customer_id,
        contact_name=contact_name,
        contact_phone=contact_phone,
        travelers_count=travelers_count,
        desired_departure_date=desired_departure_date,
        budget_minor=budget_minor,
        currency=currency,
        status=status,
        notes=notes)
    # _audit(
        # db,
        # tenant_id=tenant_slug,
        # actor_user_id=actor_user_id,
        # action="travel.lead.created",
        # subject_type="travel_lead",
        # subject_id=str(lead.id),
        # metadata={"source": source, "status": status})
    _outbox_lead(db, tenant_id=str(tenant.id), lead=lead)
    db.commit()
    return _serialize_lead(lead)


async def update_lead_status(db: Session, *, db_name: str, tenant_slug: str, actor_user_id: str, lead_id: str, status: str) -> dict[str, object]:
    tenant = _tenant(db, tenant_slug)
    lead = await _lead_or_raise(db_name, tenant_id=tenant_slug, lead_id=lead_id)
    if lead.booking_id: raise ConflictError('Converted lead history is retained; edit the linked booking.')
    lead = await travel_repository.update_lead(
        db_name,
        lead_id=str(lead.id),
        data={"status": status},
    )
    if lead is None:
        raise NotFoundError(f"Travel lead '{lead_id}' was not found.")
    # _audit(
        # db,
        # tenant_id=tenant_slug,
        # actor_user_id=actor_user_id,
        # action="travel.lead.updated",
        # subject_type="travel_lead",
        # subject_id=str(lead.id),
        # metadata={"status": status})
    _outbox_lead(db, tenant_id=str(tenant.id), lead=lead)
    db.commit()
    return _serialize_lead(lead)


async def update_package(db: Session, *, db_name: str, tenant_slug: str, actor_user_id: str, package_id: str, data: dict[str, object]) -> dict[str, object]:
    tenant = _tenant(db, tenant_slug)
    package = await _package_or_raise(db_name, tenant_id=tenant_slug, package_id=package_id)
    from app.schemas.requests import CreateTravelPackageRequest
    from pydantic import ValidationError
    prior_days = await travel_repository.list_itinerary_days(db_name, package_ids=[package_id])
    prior = _serialize_package(package, _build_itinerary_map(prior_days))
    fields = set(CreateTravelPackageRequest.model_fields)
    if set(data) - fields:
        raise ConflictError("Package update contains unsupported fields.")
    try:
        validated = CreateTravelPackageRequest.model_validate({**{k:v for k,v in prior.items() if k in fields}, **data})
    except ValidationError as exc:
        raise ConflictError("Invalid Travel package fields.") from exc
    data = validated.model_dump()
    days = data['itinerary_days']
    numbers = [day['day_number'] for day in days]
    if len(numbers) != len(set(numbers)) or max(numbers) > data['duration_days']:
        raise ConflictError("Itinerary days must be unique and within package duration.")
    await travel_repository.validate_itinerary_references(db_name, days, prior_days=prior.get('itinerary_days', []))
    from app.services.travel_media import index_record_media
    await index_record_media(db_name,'travel_packages',package_id,data,validate_only=True)
    for key in ['code', 'slug']:
        finder = travel_repository.find_package_by_code if key == 'code' else travel_repository.find_package_by_slug
        duplicate = await finder(db_name, **{key:data[key]})
        if duplicate and str(duplicate.id) != str(package.id):
            raise ConflictError("Travel package code or slug already exists.")
    # Embedded itinerary and listing relationships commit in the same Mongo document.
    updated = await travel_repository.update_package(
        db_name,
        package_id=package_id,
        data={k: v for k, v in data.items() if v is not None},
    )
    if updated is None:
        raise NotFoundError(f"Travel package '{package_id}' was not found.")
    itinerary = await travel_repository.list_itinerary_days(db_name, package_ids=[updated.id])
    itinerary_by_package = _build_itinerary_map(itinerary)
    db.commit()
    from app.services.travel_locations import sync_location_usage
    await sync_location_usage(db_name)
    from app.services.travel_media import index_record_media
    await index_record_media(db_name,'travel_packages',str(updated.id),_serialize_package(updated,itinerary_by_package))
    return _serialize_package(updated, itinerary_by_package)


async def delete_package(db: Session, *, db_name: str, tenant_slug: str, package_id: str) -> dict[str, object]:
    tenant = _tenant(db, tenant_slug)
    await _package_or_raise(db_name, tenant_id=tenant_slug, package_id=package_id)
    success = await travel_repository.delete_package(db_name, package_id=package_id)
    if not success:
        raise NotFoundError(f"Travel package '{package_id}' was not found.")
    from app.services.travel_locations import sync_location_usage
    from app.services.travel_media import index_record_media
    await sync_location_usage(db_name)
    await index_record_media(db_name,'travel_packages',package_id,{})
    db.commit()
    return {"deleted": True, "package_id": package_id}


async def update_departure(db: Session, *, db_name: str, tenant_slug: str, actor_user_id: str, departure_id: str, data: dict[str, object]) -> dict[str, object]:
    tenant = _tenant(db, tenant_slug)
    await _departure_or_raise(db_name, tenant_id=tenant_slug, departure_id=departure_id)
    clean_data = {k: v for k, v in data.items() if v is not None}
    if "status" in clean_data and "seats_available" not in clean_data:
        dep = await travel_repository.get_departure(db_name, departure_id=departure_id)
        if dep:
            clean_data["status"] = _normalize_departure_status(
                requested_status=str(clean_data["status"]),
                seats_available=dep.seats_available
            )
    departure = await travel_repository.update_departure(
        db_name, departure_id=departure_id, data=clean_data
    )
    if departure is None:
        raise NotFoundError(f"Travel departure '{departure_id}' was not found.")
    db.commit()
    return _serialize_departure(departure)


async def delete_departure(db: Session, *, db_name: str, tenant_slug: str, departure_id: str) -> dict[str, object]:
    tenant = _tenant(db, tenant_slug)
    await _departure_or_raise(db_name, tenant_id=tenant_slug, departure_id=departure_id)
    success = await travel_repository.delete_departure(db_name, departure_id=departure_id)
    if not success:
        raise NotFoundError(f"Travel departure '{departure_id}' was not found.")
    db.commit()
    return {"deleted": True, "departure_id": departure_id}


async def update_lead(db: Session, *, db_name: str, tenant_slug: str, actor_user_id: str, lead_id: str, data: dict[str, object]) -> dict[str, object]:
    tenant = _tenant(db, tenant_slug)
    prior = await _lead_or_raise(db_name, tenant_id=tenant_slug, lead_id=lead_id)
    from app.schemas.requests import CreateTravelLeadRequest
    from pydantic import ValidationError
    fields = set(CreateTravelLeadRequest.model_fields)
    if set(data) - fields: raise ConflictError('Unsupported lead fields.')
    if prior.booking_id: raise ConflictError('Converted lead history is retained; edit the linked booking.')
    try:
        validated = CreateTravelLeadRequest.model_validate({**{k:v for k,v in _serialize_lead(prior).items() if k in fields}, **data})
    except ValidationError as exc:
        raise ConflictError('Invalid lead fields.') from exc
    clean_data = validated.model_dump(mode='json')
    if validated.customer_id:
        from app.services.travel_lifecycle import database, find
        await find(database(db_name), 'travel_customers', validated.customer_id)
    if validated.interested_package_id:
        await _package_or_raise(db_name, tenant_id=tenant_slug, package_id=validated.interested_package_id)
    if validated.departure_id:
        departure = await _departure_or_raise(db_name, tenant_id=tenant_slug, departure_id=validated.departure_id)
        if validated.interested_package_id and departure.package_id != validated.interested_package_id:
            raise ConflictError('Departure does not belong to the selected package.')
    lead = await travel_repository.update_lead(
        db_name, lead_id=lead_id, data=clean_data
    )
    if lead is None:
        raise NotFoundError(f"Travel lead '{lead_id}' was not found.")
    _outbox_lead(db, tenant_id=str(tenant.id), lead=lead)
    db.commit()
    return _serialize_lead(lead)


async def delete_lead(db: Session, *, db_name: str, tenant_slug: str, lead_id: str) -> dict[str, object]:
    tenant = _tenant(db, tenant_slug)
    prior = await _lead_or_raise(db_name, tenant_id=tenant_slug, lead_id=lead_id)
    if prior.booking_id: raise ConflictError('A converted lead cannot be deleted.')
    source_record = await travel_repository._find_one_by_id(db_name, 'travel_leads', lead_id)
    if source_record and source_record.get('portalCustomerId'):
        raise ConflictError('Website trip request history is retained; update its status instead of deleting it.')
    success = await travel_repository.delete_lead(db_name, lead_id=lead_id)
    if not success:
        raise NotFoundError(f"Travel lead '{lead_id}' was not found.")
    db.commit()
    return {"deleted": True, "lead_id": lead_id}


