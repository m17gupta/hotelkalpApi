"""A business-owned drawn signature image, never a claim of digital verification."""
import base64
from io import BytesIO
import re
from PIL import Image
from pydantic import BaseModel, Field, model_validator


class InvoiceSignature(BaseModel):
    enabled: bool = False
    signerName: str = Field(default='', max_length=100)
    imageData: str = Field(default='', max_length=360_000)

    @model_validator(mode='after')
    def validate_image(self):
        self.signerName = self.signerName.strip()
        if self.enabled and (not self.imageData or not self.signerName):
            raise ValueError('Add the signer name and draw a signature before enabling it')
        if self.imageData:
            try:
                if not re.fullmatch(r'data:image/png;base64,[A-Za-z0-9+/=]+', self.imageData):
                    raise ValueError('Use a PNG signature')
                raw = base64.b64decode(self.imageData.split(',', 1)[1], validate=True)
                if len(raw) > 262144:
                    raise ValueError('Signature exceeds 256 KiB')
                with Image.open(BytesIO(raw)) as image:
                    if image.format != 'PNG' or not (1 <= image.width <= 2048 and 1 <= image.height <= 1024):
                        raise ValueError('Invalid signature dimensions')
                    image.verify()
                from app.services.brand_assets import image_snapshot
                self.imageData = image_snapshot(raw)['image']
            except Exception as error:
                raise ValueError('Draw a valid PNG signature, at most 256 KiB and 2048 × 1024 pixels') from error
        return self
