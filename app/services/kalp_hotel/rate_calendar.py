"""Pure effective-rate selection; saving rules never rewrites historical bookings."""
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP

def application_mode(rule: dict) -> str:
    mode=rule.get('applicationMode') or rule.get('application_mode')
    if mode in ('automatic','reference'): return mode
    # Legacy discount definitions are reference values, as in the Admin editor.
    if rule.get('type')=='calendar' or (not rule.get('type') and ('adjustmentMode' in rule or 'adjustment_mode' in rule)):
        return 'automatic'
    return 'reference'


def matching(rule: dict, night: date, occupancy: int) -> bool:
    if application_mode(rule) != 'automatic': return False
    if not rule.get("enabled", True): return False
    start, end = rule.get("startDate") or rule.get("start_date"), rule.get("endDate") or rule.get("end_date")
    if start and night < date.fromisoformat(str(start)): return False
    if end and night > date.fromisoformat(str(end)): return False
    weekdays = rule.get("weekdays") or []
    if weekdays and night.weekday() not in weekdays: return False
    minimum = int(rule.get("minimumOccupancy") or rule.get("minimum_occupancy") or 1)
    maximum = rule.get("maximumOccupancy") or rule.get("maximum_occupancy")
    return occupancy >= minimum and (maximum is None or occupancy <= int(maximum))


def effective_night(base: Decimal, night: date, occupancy: int, rules: list[dict]) -> tuple[Decimal, dict | None]:
    candidates = [rule for rule in rules if matching(rule, night, occupancy)]
    if not candidates: return base, None
    # Explicit priority wins; narrower date windows then stable ID resolve overlaps.
    def rank(rule):
        start, end = rule.get("startDate") or rule.get("start_date"), rule.get("endDate") or rule.get("end_date")
        span = (date.fromisoformat(str(end)) - date.fromisoformat(str(start))).days if start and end else 1000000
        return (-int(rule.get("priority") or 0), span, str(rule.get("id") or rule.get("_id") or ""))
    winner = sorted(candidates, key=rank)[0]
    mode = winner.get("adjustmentMode") or winner.get("adjustment_mode") or "percent"
    value = Decimal(str(winner.get("adjustmentValue") if winner.get("adjustmentValue") is not None else winner.get("adjustment_value", winner.get("discount", 0))))
    amount = value if mode == "fixed_rate" else base + value if mode == "amount" else base * (Decimal("1") + value / Decimal("100"))
    return max(Decimal("0"), amount).quantize(Decimal(".01"), rounding=ROUND_HALF_UP), winner


def calendar(base: Decimal, check_in: date, check_out: date, occupancy: int, rules: list[dict], extra_person_price: Decimal | None = None) -> list[dict]:
    rows=[]; night=check_in
    while night < check_out:
        amount, rule = effective_night(base, night, occupancy, rules)
        rows.append({"date": night.isoformat(), "rate": float(amount), "ruleId": str((rule or {}).get("id") or (rule or {}).get("_id") or "") or None,
                     "ruleLabel": (rule or {}).get("label")})
        if extra_person_price is not None:
            override = (rule or {}).get('extraPersonPrice', (rule or {}).get('extra_person_price'))
            rows[-1]['extraPersonPrice'] = float(extra_person_price if override is None else override)
        night += timedelta(days=1)
    return rows
