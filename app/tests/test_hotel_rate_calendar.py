from datetime import date
from decimal import Decimal

from app.services.kalp_hotel.rate_calendar import calendar, effective_night
from app.services.kalp_hotel.competitive_rates import weekly_summary


def test_exact_date_and_priority_override_recurring_weekend():
    rules=[
        {'id':'weekend','label':'Weekend','weekdays':[5,6],'adjustmentMode':'percent','adjustmentValue':20,'priority':10,'enabled':True},
        {'id':'season','label':'Season','startDate':'2026-12-01','endDate':'2026-12-31','adjustmentMode':'amount','adjustmentValue':500,'priority':20,'enabled':True},
        {'id':'exact','label':'New Year','startDate':'2026-12-31','endDate':'2026-12-31','adjustmentMode':'fixed_rate','adjustmentValue':9000,'priority':100,'enabled':True},
    ]
    rate,rule=effective_night(Decimal('5000'),date(2026,12,31),2,rules)
    assert rate==Decimal('9000.00') and rule['id']=='exact'
    rows=calendar(Decimal('5000'),date(2026,12,30),date(2027,1,2),2,rules)
    assert [row['rate'] for row in rows]==[5500.0,9000.0,5000.0]


def test_weekly_comparison_deduplicates_refreshes_and_reports_coverage():
    rows=[
        {'competitorId':'one','stayDate':'2026-12-07','mappedRoomTypeId':'deluxe','occupancy':2,'currency':'INR','rateBasis':'room-night','amountMinor':10000,'observedAt':'2026-11-01T10:00:00Z','sourceLabel':'Public page'},
        {'competitorId':'one','stayDate':'2026-12-07','mappedRoomTypeId':'deluxe','occupancy':2,'currency':'INR','rateBasis':'room-night','amountMinor':12000,'observedAt':'2026-11-02T10:00:00Z','sourceLabel':'Public page'},
        {'competitorId':'one','stayDate':'2026-12-08','mappedRoomTypeId':'deluxe','occupancy':2,'currency':'INR','rateBasis':'room-night','amountMinor':14000,'observedAt':'2026-11-02T10:00:00Z','sourceLabel':'Public page'},
        {'competitorId':'one','stayDate':'2026-12-09','mappedRoomTypeId':'suite','occupancy':2,'currency':'INR','rateBasis':'room-night','amountMinor':99999,'observedAt':'2026-11-02T10:00:00Z','sourceLabel':'Other basis'},
    ]
    result=weekly_summary(rows,date(2026,12,7),'deluxe',2,'INR')
    assert result[0]['coverageDays']==2
    assert result[0]['selectedDayMinor']==12000
    assert result[0]['averageMinor']==13000
    assert result[0]['weekStart']=='2026-12-07' and result[0]['weekEnd']=='2026-12-13'
