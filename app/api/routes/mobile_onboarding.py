"""Compact platform onboarding adapter over the existing provisioning workflow."""
from datetime import UTC, datetime
from typing import Literal
from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator
from sqlalchemy import select, update, or_
from sqlalchemy.orm import Session
from app.api.routes.mobile_agencies import administrator
from app.core.config import get_settings
from app.core.security import get_current_session
from app.db.models import AgencyModel, ProvisioningWorkflowModel, TenantModel, TenantWebsiteDeploymentModel, OperationalResourceModel, HealthObservationModel
from app.db.session import get_db_session, get_session_factory
from app.db.mongo import get_runtime_mongo_database
from app.schemas.provisioning import ProvisioningIntent
from app.services.capabilities import onboarding_capability_catalog
from app.services.instant_access import InstantAccessInput, checked_password
from app.services.platform import get_onboarding_readiness_report
from app.services.provisioning import accept_workflow, execute_workflow, serialize_workflow
from app.services.errors import ConflictError, NotFoundError, ValidationError
from app.services.operations import serialize_observation
from app.services.business_profile import CURRENCIES
from app.api.routes.mobile_localization import LANGUAGES

router=APIRouter(prefix='/platform-onboarding')


def enabled(settings):
    return settings.provisioning_profile=='non-production' and settings.env in {'development','test','testing','staging'} and bool(settings.environment_id)


def readiness(db,settings,vertical):
    report=get_onboarding_readiness_report(settings,db=db,requested_vertical_pack=vertical,infra_mode='shared')
    catalogue=onboarding_capability_catalog(settings,vertical=vertical)
    return {'canStart':bool(enabled(settings) and report['ready']), 'environmentEnabled':bool(enabled(settings)), 'environmentId':settings.environment_id,
        'verticals': [code for code in ('portfolio', 'commerce', 'hotel', 'travel', 'rental') if code in set(report['supported_vertical_packs']) | set(report.get('planned_vertical_packs', []))],
        'supportedVerticals': report['supported_vertical_packs'],
        'currencies': sorted(CURRENCIES), 'languages': LANGUAGES,
        'blockers':report['blockers'] + ([] if enabled(settings) else ['Onboarding is not enabled for this connection.']),
        'checks':[{'name':item['key'].replace('_',' ').title(),'status':'configured' if item['status']=='pass' else item['status']} for item in report['checks']],
        'catalogueVersion':catalogue['schemaVersion'],'defaultCodes':catalogue['defaultCodes'],
        'verticalAuthority':report.get('vertical_readiness',{}).get(vertical)}


@router.get('/options')
def options(request:Request,response:Response,vertical:str='hotel',session=Depends(get_current_session),db:Session=Depends(get_db_session),settings=Depends(get_settings)):
    administrator(db,session,request,'platform.onboarding.manage')
    response.headers['Cache-Control']='private, no-store'
    return readiness(db,settings,vertical)


class StartOnboarding(BaseModel):
    model_config=ConfigDict(extra='forbid',str_strip_whitespace=True)
    environmentId:str=Field(min_length=1,max_length=160)
    agencyId:str=Field(min_length=1,max_length=36)
    name:str=Field(min_length=2,max_length=255)
    slug:str=Field(min_length=3,max_length=120,pattern=r'^[a-z0-9]+(?:-[a-z0-9]+)*$')
    vertical:Literal['portfolio','hotel','commerce','ecommerce','cms','travel','rental']
    businessType:str=Field(default='',max_length=120)
    ownerEmail:str=Field(min_length=3,max_length=255)
    ownerName:str=Field(default='',max_length=255)
    ownerPassword:SecretStr
    currency:str=Field(default='INR',pattern=r'^[A-Z]{3}$')
    language:str=Field(default='en',min_length=2,max_length=35)
    languages:list[str] | None=Field(default=None,min_length=1,max_length=50)

    @model_validator(mode='after')
    def validate_localization(self):
        if self.currency not in CURRENCIES:
            raise ValueError('Choose a currency from the available currency options.')
        allowed = {item['code'] for item in LANGUAGES}
        selected = list(dict.fromkeys(['en', *(self.languages if self.languages is not None else [self.language])]))
        if any(code not in allowed for code in selected) or self.language not in selected:
            raise ValueError('Choose supported languages and a default language included in that selection.')
        self.languages = selected
        if self.vertical == 'ecommerce': self.vertical = 'commerce'
        return self


def run_workflow(settings,workflow_id,intent):
    # The response is already delivered; each existing workflow stage commits
    # its evidence, which the UI polls. No Git or public deployment is started.
    with get_session_factory(settings.database_url)() as db:
        row=db.get(ProvisioningWorkflowModel,workflow_id)
        if row and row.status=='queued':execute_workflow(db,settings,row,intent=intent)


@router.post('',status_code=202)
def start(payload:StartOnboarding,request:Request,response:Response,background_tasks:BackgroundTasks,
        idempotency_key:str=Header(alias='Idempotency-Key',min_length=8,max_length=160),
        session=Depends(get_current_session),db:Session=Depends(get_db_session),settings=Depends(get_settings)):
    administrator(db,session,request,'platform.onboarding.manage')
    if not enabled(settings):raise HTTPException(409,'Onboarding is not enabled for this connection.')
    if payload.environmentId!=settings.environment_id:raise HTTPException(403,'Onboarding environment changed. Reload before continuing.')
    if not db.get(AgencyModel,payload.agencyId):raise HTTPException(404,'Agency not found.')
    try:
        owner=InstantAccessInput(email=payload.ownerEmail,name=payload.ownerName,role='business_admin',password=payload.ownerPassword)
    except ValueError as exc:
        raise HTTPException(422,'Enter a valid owner email address.') from exc
    password=checked_password(owner.password)
    config=readiness(db,settings,payload.vertical)
    if not config['canStart']:raise HTTPException(409,{'message':'Onboarding prerequisites are incomplete.','blockers':config['blockers']})
    authority=config.get('verticalAuthority') or {}
    intent=ProvisioningIntent.model_validate({'agency':{'mode':'existing','agencyId':payload.agencyId},
        'business':{'requestedSlug':payload.slug,'displayName':payload.name,'verticalCode':payload.vertical,'infraMode':'shared',
            'businessType':payload.businessType or payload.vertical,
            **({'verticalAuthority':{'definitionVersion':authority['version'],'definitionChecksum':authority['checksum'],'lifecycleStatus':'approved'}} if authority.get('source')=='approved-vertical-definition' else {})},
        'owner':{'email':owner.email,'name':owner.name,'password':password},
        'capabilities':{'catalogueVersion':config['catalogueVersion'],'requestedCodes':config['defaultCodes']},
        'localization':{'languages':payload.languages,'primaryLanguage':payload.language,'currencies':[payload.currency],'primaryCurrency':payload.currency}})
    try:
        row=accept_workflow(db,settings,actor_id=session.user_id,actor_email=session.email,actor_role=session.role,idempotency_key=idempotency_key,intent=intent)
        # Compare-and-set avoids queueing a second worker on duplicate submits.
        claimed=db.execute(update(ProvisioningWorkflowModel).where(ProvisioningWorkflowModel.id==row.id,
            ProvisioningWorkflowModel.status=='accepted').values(status='queued')).rowcount
        db.commit();db.refresh(row)
        if claimed:background_tasks.add_task(run_workflow,settings,row.id,intent)
    except (ConflictError,ValidationError,NotFoundError) as exc:
        db.rollback();raise HTTPException(409,str(exc)) from exc
    response.headers['Cache-Control']='private, no-store'
    return serialize_workflow(row)


@router.get('')
def recent(request:Request,response:Response,agencyId:str,session=Depends(get_current_session),db:Session=Depends(get_db_session)):
    administrator(db,session,request,'platform.onboarding.manage')
    # The accepted intent carries agencyId before the worker stores row.agency_id.
    rows=db.scalars(select(ProvisioningWorkflowModel).where(or_(ProvisioningWorkflowModel.agency_id==agencyId,
        ProvisioningWorkflowModel.intent_json['agency']['agencyId'].as_string()==agencyId)).order_by(ProvisioningWorkflowModel.created_at.desc()).limit(20)).all()
    response.headers['Cache-Control']='private, no-store'
    return {'items':[serialize_workflow(row) for row in rows]}


@router.get('/{workflow_id}')
def progress(workflow_id:str,request:Request,response:Response,session=Depends(get_current_session),db:Session=Depends(get_db_session),settings=Depends(get_settings)):
    administrator(db,session,request,'platform.onboarding.manage')
    row=db.get(ProvisioningWorkflowModel,workflow_id)
    if not row:raise HTTPException(404,'Onboarding not found.')
    response.headers['Cache-Control']='private, no-store'
    result=serialize_workflow(row)
    result['environmentId']=settings.environment_id
    result['stepsPending']=[*result['requiresAction'],'database_connectivity_check','repository_setup','server_connectivity_check','frontend_api_check']
    base=(settings.public_web_url or '').rstrip('/')
    result['repositorySetupUrl']=f'{base}/platform/onboarding/repository-bootstrap?provisioningId={row.id}' if base.startswith(('https://','http://')) else None
    return result


class RetryOnboarding(BaseModel):
    model_config=ConfigDict(extra='forbid')
    environmentId:str=Field(min_length=1,max_length=160)
    ownerPassword:SecretStr


@router.post('/{workflow_id}/retry',status_code=202)
def retry(workflow_id:str,payload:RetryOnboarding,request:Request,response:Response,background_tasks:BackgroundTasks,
        session=Depends(get_current_session),db:Session=Depends(get_db_session),settings=Depends(get_settings)):
    administrator(db,session,request,'platform.onboarding.manage')
    if not enabled(settings):raise HTTPException(409,'Onboarding is not enabled for this connection.')
    if payload.environmentId!=settings.environment_id:raise HTTPException(403,'Onboarding environment changed. Reload before continuing.')
    row=db.get(ProvisioningWorkflowModel,workflow_id)
    if not row:raise HTTPException(404,'Onboarding not found.')
    if row.status not in {'failed','compensation_failed','blocked'}:raise HTTPException(409,'Only a stopped workflow can be resumed.')
    intent=ProvisioningIntent.model_validate(row.intent_json)
    intent.owner.password=checked_password(payload.ownerPassword)
    claimed=db.execute(update(ProvisioningWorkflowModel).where(ProvisioningWorkflowModel.id==row.id,
        ProvisioningWorkflowModel.status==row.status).values(status='queued')).rowcount
    db.commit();db.refresh(row)
    if claimed:background_tasks.add_task(run_workflow,settings,row.id,intent)
    response.headers['Cache-Control']='private, no-store'
    return serialize_workflow(row)


@router.get('/{workflow_id}/connectivity')
def connectivity(workflow_id:str,request:Request,response:Response,session=Depends(get_current_session),db:Session=Depends(get_db_session),settings=Depends(get_settings)):
    administrator(db,session,request,'platform.onboarding.manage')
    row=db.get(ProvisioningWorkflowModel,workflow_id)
    if not row:raise HTTPException(404,'Onboarding not found.')
    tenant=db.get(TenantModel,row.tenant_id) if row.tenant_id else None
    checks=[{'name':'Business API','status':'verified','source':'Authenticated response'},
            {'name':'Control database','status':'verified','source':'Workflow record read'}]
    runtime_status='pending'
    if tenant and tenant.mongo_db_name:
        try:
            runtime=get_runtime_mongo_database(settings,database_name=tenant.mongo_db_name)
            runtime.command('ping')
            runtime_status='verified' if runtime.list_collection_names() else 'connected_empty'
        except Exception:
            runtime_status='unreachable'
    checks.append({'name':'Business database','status':runtime_status,'source':'Business-scoped database read'})
    deployment=db.scalar(select(TenantWebsiteDeploymentModel).where(TenantWebsiteDeploymentModel.tenant_id==tenant.id)) if tenant else None
    checks.append({'name':'Git repository','status':'configured' if deployment and deployment.repo_url else 'pending','source':'Deployment record'})
    resources=db.scalars(select(OperationalResourceModel).where(OperationalResourceModel.tenant_id==tenant.id,OperationalResourceModel.active.is_(True))).all() if tenant else []
    for label,markers in [('Server',{'server','runtime','compute','hosting'}),('Frontend',{'frontend','website','storefront'}),('Frontend API',{'frontend_api','frontend-api','api-integration'})]:
        observations=[]
        expected=0
        for resource in resources:
            if resource.resource_type.lower() not in markers and resource.service.lower() not in markers:continue
            expected+=1
            observation=db.scalar(select(HealthObservationModel).where(HealthObservationModel.resource_id==resource.id).order_by(HealthObservationModel.observed_at.desc()).limit(1))
            if observation:observations.append(serialize_observation(observation))
        latest=max(observations,key=lambda item:item['observedAt']) if observations else None
        state='unverified' if not latest or len(observations)<expected else 'stale' if any(not item['fresh'] for item in observations) else 'verified' if all(item['status']=='healthy' for item in observations) else 'degraded'
        checks.append({'name':label,'status':state,'source':'Operations health evidence','observedAt':latest['observedAt'] if latest else None})
    response.headers['Cache-Control']='private, no-store'
    return {'checkedAt':datetime.now(UTC).isoformat(),'checks':checks,'complete':all(c['status']=='verified' for c in checks),
        'pending':[c['name'] for c in checks if c['status']!='verified']}
