"""Branding storage adapter over the existing tenant media provider configuration."""
from fastapi import HTTPException
from starlette.concurrency import run_in_threadpool
from app.core.config import get_settings
from app.services.server_storage import resolve_media_provider, save_tenant_file


class BrandAssetStorage:
    def __init__(self,database,session,request):
        self.database,self.session,self.request = database,session,request

    async def save(self,content,command,ext):
        # Compatibility bridge to the existing credential resolver. The new
        # upload use case receives only this provider-neutral save operation.
        from app.api.routes.media.routes import _get_cloudinary_config
        async def config(db):
            return await _get_cloudinary_config(db,tenant_id=self.session.tenant_id)
        provider,configuration = await resolve_media_provider(self.database,config,tenant_id=self.session.tenant_id)
        try:
            if provider == 'local':
                saved = save_tenant_file(tenant_slug=self.session.tenant_slug or self.session.tenant_id,
                    content=content,filename=command,ext=ext,foldername='branding',request=self.request,settings=get_settings())
                return {**saved,'providerKind':'server_storage'}
            import cloudinary.uploader
            saved = await run_in_threadpool(cloudinary.uploader.upload,content,cloud_name=configuration['cloudName'],
                api_key=configuration['apiKey'],api_secret=configuration['apiSecret'],resource_type='image',
                public_id='kalp/'+str(self.session.tenant_id)+'/branding/'+command,overwrite=False,timeout=20)
            return {'url':saved['secure_url'],'providerKind':'cloudinary','public_id':saved['public_id']}
        except Exception:
            raise HTTPException(503,'Brand asset upload outcome is uncertain. Reload the library before retrying the identical file and metadata.') from None
