from typing import Optional, Dict, Any
from pydantic import BaseModel, ConfigDict, Field
from app.modules.ai_dashboard.models.pyobjectid import PyObjectId

class Token(BaseModel):
    access_token: str
    token_type: str = "bearer"

class LoginRequest(BaseModel):
    username: str
    password: str

class KalptreeItem(BaseModel):
    """
    Generic model for a Kalptree document. 
    It ensures the _id is serialized back to a string id.
    Extra fields are permitted to capture full BSON structures.
    """
    id: Optional[PyObjectId] = Field(alias="_id", default=None)

    model_config = ConfigDict(
        populate_by_name=True,
        arbitrary_types_allowed=True,
        extra="allow",
    )
