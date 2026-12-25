from bson import ObjectId, Decimal128
from datetime import datetime
from typing import Any, Dict, List

class BsonConverter:
    """
    A recursive utility to serialize unpredictable BSON data into JSON.
    Converts ObjectId, datetime, and Decimal128 into safe strings.
    """
    @classmethod
    def convert(cls, data: Any) -> Any:
        if isinstance(data, dict):
            return {k: cls.convert(v) for k, v in data.items()}
        elif isinstance(data, list):
            return [cls.convert(item) for item in data]
        elif isinstance(data, ObjectId):
            return str(data)
        elif isinstance(data, Decimal128):
            return str(data.to_decimal())
        elif isinstance(data, datetime):
            return data.isoformat()
        else:
            return data
