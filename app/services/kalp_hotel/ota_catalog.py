"""Kalp-managed selectable source catalogue; listing never enables connectivity."""
import json
from pathlib import Path
from functools import lru_cache
from fastapi import HTTPException


def normalized(value):
    return ''.join(c for c in str(value or '').lower() if c.isalnum())


@lru_cache(maxsize=1)
def catalog():
    return json.loads((Path(__file__).resolve().parents[2]/'data'/'hotel_ota_catalog.json').read_text(encoding='utf-8'))


def provider(key=None, name=None):
    for row in catalog()['items']:
        if key and row['id']==key:return row
        if not key and name and normalized(name) in {normalized(n) for n in [row['name'],*row['aliases']]}:return row
    return None


def validate(name, category, key=None, active=True):
    if normalized(category) not in {'ota','onlinetravelagency'}:
        if key:raise HTTPException(422,'Only OTA sources can select an OTA platform.')
        return None
    chosen=provider(key,name)
    if not chosen and active:raise HTTPException(422,'Select an OTA from the Kalp OTA catalogue before activating it.')
    return chosen['id'] if chosen else None
