from typing import Dict, Any, List, Optional
from pydantic import BaseModel, EmailStr, Field

class EmailPayload(BaseModel):
    """
    Model representing an email delivery request.
    """
    to_emails: List[str] = Field(..., description="Recipients of the email")
    subject: str = Field(..., description="Subject line of the email")
    html_content: Optional[str] = Field(None, description="HTML body content")
    text_content: Optional[str] = Field(None, description="Plain text fallback body content")
    sender_email: Optional[str] = Field(None, description="Custom sender email address")
    sender_name: Optional[str] = Field(None, description="Custom sender display name")
    reply_to: Optional[str] = Field(None, description="Reply-To address")
    attachments: Optional[List[Dict[str, Any]]] = Field(None, description="Attachments dictionary list")
