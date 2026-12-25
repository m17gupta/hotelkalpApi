"""Review-only bulk traveller CSV parsing; normal booking save owns persistence."""
import csv
import io
from datetime import date
from hashlib import sha256
from fastapi import HTTPException
from pydantic import Field, ValidationError
from app.services.travel_lifecycle import Strict, Traveler


class RosterImport(Strict):
    csv_text: str = Field(min_length=1, max_length=200000)
    import_key: str = Field(pattern=r'^[A-Za-z0-9_-]{8,100}$')


def preview(payload):
    allowed = {'name', 'age_group', 'date_of_birth', 'phone', 'requirements'}
    try:
        reader = csv.reader(io.StringIO(payload.csv_text.lstrip('\ufeff')), strict=True)
        headers = [field.strip().lower() for field in next(reader)]
        if len(headers) != len(set(headers)) or not {'name', 'age_group'}.issubset(headers) or set(headers) - allowed:
            raise HTTPException(422, 'Use unique name and age_group columns, with optional date_of_birth, phone and requirements columns.')
        travelers, errors, warnings, seen_names = [], [], [], set()
        count = 0
        for cells in reader:
            if not cells or all(not cell.strip() for cell in cells):
                continue
            count += 1
            if count > 200:
                raise HTTPException(422, 'Import at most 200 travellers per booking.')
            row_number = reader.line_num
            if len(cells) != len(headers):
                errors.append({'row': row_number, 'message': 'Column count does not match the header.'})
                continue
            values = {key: value.strip() for key, value in zip(headers, cells)}
            if not values.get('date_of_birth'):
                values['date_of_birth'] = None
            try:
                traveler = Traveler(**values, id='roster-' + sha256(
                    f'{payload.import_key}:{count}:{payload.csv_text}'.encode()).hexdigest()[:32])
                if traveler.date_of_birth and traveler.date_of_birth > date.today():
                    raise ValueError('Birth date cannot be in the future.')
            except ValidationError as error:
                errors.append({'row': row_number, 'message': '; '.join(
                    f'{".".join(str(part) for part in issue["loc"])}: {issue["msg"]}' for issue in error.errors())})
                continue
            except ValueError as error:
                errors.append({'row': row_number, 'message': str(error)})
                continue
            normalized_name = traveler.name.casefold()
            if normalized_name in seen_names:
                warnings.append({'row': row_number, 'message': 'Repeated name; check these are different travellers before applying.'})
            seen_names.add(normalized_name)
            travelers.append(traveler.model_dump(mode='json'))
        if not count:
            raise HTTPException(422, 'Add at least one traveller below the header.')
        return {'travelers': travelers, 'errors': errors, 'warnings': warnings,
                'rowCount': count, 'canApply': not errors, 'persisted': False}
    except (csv.Error, StopIteration):
        raise HTTPException(422, 'The CSV could not be read. Check its header, commas and quoted fields.') from None
