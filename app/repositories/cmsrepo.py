import re
from datetime import UTC, datetime
from typing import Any
from bson import ObjectId
from app.core.config import get_settings
from app.db.mongo import get_runtime_mongo_database, get_runtime_motor_database
from app.db.mongo_serialization import serialize_mongo
from pymongo import ReturnDocument
from app.schemas.cms import PageCreate, ContentEntryCreate, ContentEntryUpdate,ContentTypeCreate, ContentTypeUpdate,PageUpdate, HeaderCreate, ProposalCreate, HeaderUpdate, MenuCreate, MenuUpdate, FooterCreate, FooterUpdate, BlogCategoryCreate, BlogCategoryUpdate, TagCreate, TagUpdate, BlogCreate, BlogUpdate
from fastapi import HTTPException
import json
import uuid
from jinja2 import Template
from app.utlis.template import templates, titleTemplate
from app.services.capability_definitions import content_type_coherence_projection


CONTENT_TYPE_SECTION_RENDERERS = {"content.collection-grid"}


def _to_object_id(val: Any) -> ObjectId | None:
    if isinstance(val, ObjectId):
        return val
    if isinstance(val, str) and ObjectId.is_valid(val):
        return ObjectId(val)
    return None


def compile_page_references(db, page_data: dict[str, Any] | None) -> dict[str, Any] | None:
    """Compile and hydrate referenced entities (Forms, Products, Testimonials, Projects) into page sections."""
    if not page_data or not isinstance(page_data, dict) or db is None:
        return page_data

    form_cache: dict[str, Any] = {}
    product_cache: dict[str, Any] = {}
    testimonial_cache: dict[str, Any] = {}
    project_cache: dict[str, Any] = {}
    blog_cache: dict[str, Any] = {}

    try:
        available_cols = set(db.list_collection_names())
    except Exception:
        available_cols = set()

    has_forms = "forms" in available_cols
    has_commerce_products = "commerce_products" in available_cols
    has_CommerceProduct = "CommerceProduct" in available_cols
    has_products = "products" in available_cols
    has_cms_testimonials = "cms_testimonials" in available_cols
    has_testimonials = "testimonials" in available_cols
    has_cms_projects = "cms_projects" in available_cols
    has_projects = "projects" in available_cols
    has_blogs = "blogs" in available_cols
    has_cms_blogs = "cms_blogs" in available_cols

    def _extract_ids(val: Any) -> list[str]:
        if val is None:
            return []
        if isinstance(val, (int, float)):
            return [str(val)]
        if isinstance(val, str):
            s = val.strip()
            return [s] if s else []
        if isinstance(val, ObjectId):
            return [str(val)]
        if isinstance(val, list):
            res = []
            for item in val:
                res.extend(_extract_ids(item))
            return res
        if isinstance(val, dict):
            if "value" in val:
                return _extract_ids(val["value"])
            if "id" in val or "_id" in val:
                id_val = val.get("id") or val.get("_id")
                if id_val and isinstance(id_val, (str, ObjectId, int, float)):
                    return [str(id_val)]
            if any(k in val for k in ["en", "hi", "hr", "es", "fr", "de"]):
                for k in ["en", "hi", "hr", "es", "fr", "de"]:
                    if k in val:
                        return _extract_ids(val[k])
                for v in val.values():
                    if isinstance(v, str) and v.strip():
                        return [v.strip()]
        return []

    def _fetch_forms_batch(ids: list[str]) -> list[dict[str, Any]]:
        missing = [x for x in ids if x and x not in form_cache]
        if missing and has_forms:
            oids = [_to_object_id(x) for x in missing]
            valid_oids = [o for o in oids if o is not None]
            query = {
                "$or": [
                    {"_id": {"$in": valid_oids}},
                    {"id": {"$in": missing}},
                    {"document_key": {"$in": missing}},
                    {"slug": {"$in": missing}},
                    {"name": {"$in": missing}},
                ]
            }
            try:
                for doc in db["forms"].find(query):
                    s = serialize_mongo(doc)
                    for k in [str(doc.get("_id")), doc.get("id"), doc.get("document_key"), doc.get("slug"), doc.get("name")]:
                        if k:
                            form_cache[str(k)] = s
            except Exception:
                pass
            for m in missing:
                if m not in form_cache:
                    form_cache[m] = None
        return [form_cache[x] for x in ids if form_cache.get(x)]

    def _fetch_products_batch(ids: list[str]) -> list[dict[str, Any]]:
        missing = [x for x in ids if x and x not in product_cache]
        if missing and (has_commerce_products or has_CommerceProduct or has_products):
            oids = [_to_object_id(x) for x in missing]
            valid_oids = [o for o in oids if o is not None]
            query = {
                "$or": [
                    {"_id": {"$in": valid_oids}},
                    {"id": {"$in": missing}},
                    {"slug": {"$in": missing}},
                    {"sku": {"$in": missing}},
                    {"document_key": {"$in": missing}},
                ]
            }
            coll_name = "commerce_products" if has_commerce_products else ("CommerceProduct" if has_CommerceProduct else "products")
            try:
                for doc in db[coll_name].find(query):
                    s = serialize_mongo(doc)
                    for k in [str(doc.get("_id")), doc.get("id"), doc.get("slug"), doc.get("sku"), doc.get("document_key")]:
                        if k:
                            product_cache[str(k)] = s
            except Exception:
                pass
            for m in missing:
                if m not in product_cache:
                    product_cache[m] = None
        return [product_cache[x] for x in ids if product_cache.get(x)]

    def _fetch_testimonials_batch(ids: list[str]) -> list[dict[str, Any]]:
        missing = [x for x in ids if x and x not in testimonial_cache]
        if missing and (has_cms_testimonials or has_testimonials):
            oids = [_to_object_id(x) for x in missing]
            valid_oids = [o for o in oids if o is not None]
            query = {
                "$or": [
                    {"_id": {"$in": valid_oids}},
                    {"id": {"$in": missing}},
                    {"document_key": {"$in": missing}},
                    {"name": {"$in": missing}},
                ]
            }
            coll_name = "cms_testimonials" if has_cms_testimonials else "testimonials"
            try:
                for doc in db[coll_name].find(query):
                    s = serialize_mongo(doc)
                    for k in [str(doc.get("_id")), doc.get("id"), doc.get("document_key"), doc.get("name")]:
                        if k:
                            testimonial_cache[str(k)] = s
            except Exception:
                pass
            for m in missing:
                if m not in testimonial_cache:
                    testimonial_cache[m] = None
        return [testimonial_cache[x] for x in ids if testimonial_cache.get(x)]

    def _fetch_projects_batch(ids: list[str]) -> list[dict[str, Any]]:
        missing = [x for x in ids if x and x not in project_cache]
        if missing and (has_cms_projects or has_projects):
            oids = [_to_object_id(x) for x in missing]
            valid_oids = [o for o in oids if o is not None]
            query = {
                "$or": [
                    {"_id": {"$in": valid_oids}},
                    {"id": {"$in": missing}},
                    {"document_key": {"$in": missing}},
                    {"slug": {"$in": missing}},
                    {"title": {"$in": missing}},
                ]
            }
            coll_name = "cms_projects" if has_cms_projects else "projects"
            try:
                for doc in db[coll_name].find(query):
                    s = serialize_mongo(doc)
                    for k in [str(doc.get("_id")), doc.get("id"), doc.get("document_key"), doc.get("slug"), doc.get("title")]:
                        if k:
                            project_cache[str(k)] = s
            except Exception:
                pass
            for m in missing:
                if m not in project_cache:
                    project_cache[m] = None
        return [project_cache[x] for x in ids if project_cache.get(x)]

    def _fetch_blogs_batch(ids: list[str]) -> list[dict[str, Any]]:
        missing = [x for x in ids if x and x not in blog_cache]
        if missing and (has_blogs or has_cms_blogs):
            oids = [_to_object_id(x) for x in missing]
            valid_oids = [o for o in oids if o is not None]
            query = {
                "$or": [
                    {"_id": {"$in": valid_oids}},
                    {"id": {"$in": missing}},
                    {"slug": {"$in": missing}},
                    {"title": {"$in": missing}},
                ]
            }
            coll_name = "blogs" if has_blogs else "cms_blogs"
            try:
                for doc in db[coll_name].find(query):
                    s = serialize_mongo(doc)
                    for k in [str(doc.get("_id")), doc.get("id"), doc.get("slug"), doc.get("title")]:
                        if k and not isinstance(k, dict):
                            blog_cache[str(k)] = s
            except Exception:
                pass
            for m in missing:
                if m not in blog_cache:
                    blog_cache[m] = None
        return [blog_cache[x] for x in ids if blog_cache.get(x)]

    def _hydrate_section(sec: dict[str, Any]):
        if not isinstance(sec, dict):
            return
        props = sec.get("props")
        if not isinstance(props, dict):
            props = {}
            sec["props"] = props
        refs = sec.get("references")
        if not isinstance(refs, dict):
            refs = {}

        # 1. Forms
        form_ids = []
        for k in ["formId", "form_id", "formSlug", "form_slug", "form"]:
            if k in refs:
                form_ids.extend(_extract_ids(refs[k]))
            if k in props:
                form_ids.extend(_extract_ids(props[k]))
            if k in sec:
                form_ids.extend(_extract_ids(sec[k]))
        seen_f = set()
        unique_form_ids = [x for x in form_ids if not (x in seen_f or seen_f.add(x))]
        if unique_form_ids:
            f_docs = _fetch_forms_batch(unique_form_ids)
            if f_docs:
                sec["compiledForm"] = f_docs[0]
                sec["form"] = f_docs[0]
                props["compiledForm"] = f_docs[0]
                props["form"] = f_docs[0]

        # 2. Products
        prod_ids = []
        for k in ["productIds", "product_ids", "products", "productId", "product_id", "product"]:
            if k in refs:
                prod_ids.extend(_extract_ids(refs[k]))
            if k in props:
                prod_ids.extend(_extract_ids(props[k]))
            if k in sec:
                prod_ids.extend(_extract_ids(sec[k]))
        seen_p = set()
        unique_prod_ids = [x for x in prod_ids if not (x in seen_p or seen_p.add(x))]
        if unique_prod_ids:
            p_docs = _fetch_products_batch(unique_prod_ids)
            if p_docs:
                sec["compiledProducts"] = p_docs
                sec["products"] = p_docs
                props["compiledProducts"] = p_docs
                sec["compiledProduct"] = p_docs[0]
                sec["product"] = p_docs[0]
                props["compiledProduct"] = p_docs[0]
        elif (has_commerce_products or has_CommerceProduct or has_products) and (sec.get("type") in ["product-grid", "product-carousel", "products"] or sec.get("adminTitle") in ["Products", "Product Grid", "Featured Products"]):
            coll_name = "commerce_products" if has_commerce_products else ("CommerceProduct" if has_CommerceProduct else "products")
            try:
                p_docs = [serialize_mongo(d) for d in db[coll_name].find({"status": {"$in": ["active", "published"]}}).sort("createdAt", -1).limit(10)]
                if not p_docs:
                    p_docs = [serialize_mongo(d) for d in db[coll_name].find({}).sort("createdAt", -1).limit(10)]
                if p_docs:
                    sec["compiledProducts"] = p_docs
                    sec["products"] = p_docs
                    props["compiledProducts"] = p_docs
                    sec["compiledProduct"] = p_docs[0]
                    sec["product"] = p_docs[0]
                    props["compiledProduct"] = p_docs[0]
            except Exception:
                pass

        # 3. Testimonials
        test_ids = []
        for k in ["testimonialIds", "testimonial_ids", "testimonials", "testimonialId", "testimonial_id", "testimonial"]:
            if k in refs:
                test_ids.extend(_extract_ids(refs[k]))
            if k in props:
                test_ids.extend(_extract_ids(props[k]))
            if k in sec:
                test_ids.extend(_extract_ids(sec[k]))
        seen_t = set()
        unique_test_ids = [x for x in test_ids if not (x in seen_t or seen_t.add(x))]
        if unique_test_ids:
            t_docs = _fetch_testimonials_batch(unique_test_ids)
            if t_docs:
                sec["compiledTestimonials"] = t_docs
                sec["testimonials"] = t_docs
                props["compiledTestimonials"] = t_docs
                sec["compiledTestimonial"] = t_docs[0]
                sec["testimonial"] = t_docs[0]
                props["compiledTestimonial"] = t_docs[0]
        elif (has_cms_testimonials or has_testimonials) and (sec.get("type") in ["testimonials", "reviews", "testimonial-carousel"] or sec.get("adminTitle") in ["Testimonials", "Reviews", "Customer Reviews"]):
            coll_name = "cms_testimonials" if has_cms_testimonials else "testimonials"
            try:
                t_docs = [serialize_mongo(d) for d in db[coll_name].find({"status": {"$in": ["approved", "published", "active"]}}).sort("createdAt", -1).limit(10)]
                if not t_docs:
                    t_docs = [serialize_mongo(d) for d in db[coll_name].find({}).sort("createdAt", -1).limit(10)]
                if t_docs:
                    sec["compiledTestimonials"] = t_docs
                    sec["testimonials"] = t_docs
                    props["compiledTestimonials"] = t_docs
                    sec["compiledTestimonial"] = t_docs[0]
                    sec["testimonial"] = t_docs[0]
                    props["compiledTestimonial"] = t_docs[0]
            except Exception:
                pass

        # 4. Projects
        proj_ids = []
        for k in ["projectIds", "project_ids", "projects", "projectId", "project_id", "project"]:
            if k in refs:
                proj_ids.extend(_extract_ids(refs[k]))
            if k in props:
                proj_ids.extend(_extract_ids(props[k]))
            if k in sec:
                proj_ids.extend(_extract_ids(sec[k]))
        seen_pr = set()
        unique_proj_ids = [x for x in proj_ids if not (x in seen_pr or seen_pr.add(x))]
        if unique_proj_ids:
            pr_docs = _fetch_projects_batch(unique_proj_ids)
            if pr_docs:
                sec["compiledProjects"] = pr_docs
                sec["projects"] = pr_docs
                props["compiledProjects"] = pr_docs
                sec["compiledProject"] = pr_docs[0]
                sec["project"] = pr_docs[0]
                props["compiledProject"] = pr_docs[0]

        # 5. Blogs
        blog_ids = []
        for k in ["blogIds", "blog_ids", "blogs", "blogId", "blog_id", "blog", "articles", "articleIds"]:
            if k in refs:
                blog_ids.extend(_extract_ids(refs[k]))
            if k in props:
                blog_ids.extend(_extract_ids(props[k]))
            if k in sec:
                blog_ids.extend(_extract_ids(sec[k]))
        seen_b = set()
        unique_blog_ids = [x for x in blog_ids if not (x in seen_b or seen_b.add(x))]
        if unique_blog_ids:
            b_docs = _fetch_blogs_batch(unique_blog_ids)
            if b_docs:
                sec["compiledBlogs"] = b_docs
                sec["blogs"] = b_docs
                props["compiledBlogs"] = b_docs
                sec["compiledBlog"] = b_docs[0]
                sec["blog"] = b_docs[0]
                props["compiledBlog"] = b_docs[0]
        elif (has_blogs or has_cms_blogs) and (sec.get("type") in ["blog-grid", "blogs", "blog", "blog-section"] or sec.get("adminTitle") in ["Blog / News", "Blogs", "News"]):
            coll_name = "blogs" if has_blogs else "cms_blogs"
            try:
                b_docs = [serialize_mongo(d) for d in db[coll_name].find({"status": {"$in": ["published", "active"]}}).sort("createdAt", -1).limit(10)]
                if not b_docs:
                    b_docs = [serialize_mongo(d) for d in db[coll_name].find({}).sort("createdAt", -1).limit(10)]
                if b_docs:
                    sec["compiledBlogs"] = b_docs
                    sec["blogs"] = b_docs
                    props["compiledBlogs"] = b_docs
                    sec["compiledBlog"] = b_docs[0]
                    sec["blog"] = b_docs[0]
                    props["compiledBlog"] = b_docs[0]
            except Exception:
                pass

        cols = sec.get("columns")
        if isinstance(cols, list):
            for col in cols:
                if isinstance(col, list):
                    for subitem in col:
                        if isinstance(subitem, dict):
                            _hydrate_section(subitem)
        subcontent = sec.get("content")
        if isinstance(subcontent, list):
            for subitem in subcontent:
                if isinstance(subitem, dict):
                    _hydrate_section(subitem)

    sections = page_data.get("content")
    if isinstance(sections, list):
        for s in sections:
            if isinstance(s, dict):
                _hydrate_section(s)

    blocks = page_data.get("blocks")
    if isinstance(blocks, list):
        for s in blocks:
            if isinstance(s, dict):
                _hydrate_section(s)

    payload = page_data.get("payload")
    if isinstance(payload, dict):
        p_blocks = payload.get("blocks")
        if isinstance(p_blocks, list):
            for s in p_blocks:
                if isinstance(s, dict):
                    _hydrate_section(s)

    return page_data


def _project_page_head_sync(
    db,
    document: dict[str, Any],
    compile_refs: bool = True,
    revisions_cache: dict[str, dict] | None = None,
) -> dict[str, Any]:
    slug_val = str(document.get("slug") or document.get("document_key") or "").strip("/")
    is_home = bool(
        document.get("isHomePage")
        or document.get("isHome")
        or document.get("isHomepage")
        or slug_val == "home"
    )
    pointer = document.get("publishedRevisionId") if (is_home or document.get("isPublished")) else (document.get("currentRevisionId") or document.get("publishedRevisionId"))
    if not pointer:
        res = serialize_mongo(document)
        res["isHomePage"] = is_home
        res["isHome"] = is_home
        res["isHomepage"] = is_home
        if is_home:
            res["type"] = "home-page"
            res["isPublished"] = True
            res["status"] = "published"
        out = compile_page_references(db, res) if compile_refs else res
        return serialize_mongo(out)

    revision = None
    if revisions_cache is not None:
        revision = revisions_cache.get(pointer)
    else:
        revision = db["cms_page_revisions"].find_one({"revisionId": pointer})

    if not revision:
        res = serialize_mongo(document)
        res["isHomePage"] = is_home
        res["isHome"] = is_home
        res["isHomepage"] = is_home
        if is_home:
            res["type"] = "home-page"
            res["isPublished"] = True
            res["status"] = "published"
        out = compile_page_references(db, res) if compile_refs else res
        return serialize_mongo(out)
    snapshot = revision.get("snapshot") or {}
    snap_blocks = snapshot.get("blocks") or []
    doc_content = (
        (document.get("content") if isinstance(document.get("content"), list) and len(document["content"]) > 0 else None)
        or (document.get("blocks") if isinstance(document.get("blocks"), list) and len(document["blocks"]) > 0 else None)
        or (document.get("payload", {}).get("blocks") if isinstance(document.get("payload"), dict) and isinstance(document.get("payload", {}).get("blocks"), list) and len(document["payload"]["blocks"]) > 0 else None)
        or snap_blocks
        or []
    )
    content = doc_content
    if content is snap_blocks and doc_content:
        doc_by_id = {b.get("id"): b for b in doc_content if isinstance(b, dict) and b.get("id")}
        for b in content:
            if isinstance(b, dict) and b.get("id") in doc_by_id:
                d_sec = doc_by_id[b["id"]]
                if d_sec.get("references") and not b.get("references"):
                    b["references"] = d_sec["references"]
    elif content is doc_content and snap_blocks:
        snap_by_id = {b.get("id"): b for b in snap_blocks if isinstance(b, dict) and b.get("id")}
        for b in content:
            if isinstance(b, dict) and b.get("id") in snap_by_id:
                s_sec = snap_by_id[b["id"]]
                if s_sec.get("references") and not b.get("references"):
                    b["references"] = s_sec["references"]

    is_published = True if is_home else bool(document.get("publishedRevisionId") or document.get("isPublished"))
    status_val = "published" if is_home else (document.get("status") or revision.get("state") or ("published" if is_published else "draft"))

    def _to_localized_dict(val: Any, fallback: str = "") -> dict[str, str]:
        if isinstance(val, dict):
            return val
        if isinstance(val, str) and val:
            return {"en": val}
        return {"en": fallback}

    title_val = _to_localized_dict(document.get("title"), snapshot.get("title") or "")
    meta_title_val = _to_localized_dict(document.get("metaTitle"), snapshot.get("seo_title") or "")
    meta_desc_val = _to_localized_dict(document.get("metaDescription"), snapshot.get("seo_description") or "")

    res = {
        "id": str(document.get("_id") or document.get("pageId") or revision.get("pageId")),
        "_id": str(document.get("_id") or ""),
        "slug": document.get("slug") or document.get("document_key"),
        "title": title_val,
        "content": content,
        "metaTitle": meta_title_val,
        "metaDescription": meta_desc_val,
        "isPublished": is_published,
        "status": status_val,
        "isHomePage": is_home,
        "isHome": is_home,
        "isHomepage": is_home,
        "type": "home-page" if is_home else (document.get("type") or "page"),
        "currentRevisionId": document.get("currentRevisionId"),
        "publishedRevisionId": document.get("publishedRevisionId"),
        "headVersion": document.get("headVersion"),
        "updatedAt": document.get("updatedAt") or revision.get("createdAt"),
    }
    out = compile_page_references(db, res) if compile_refs else res
    return serialize_mongo(out)


def extract_slugs(menu):
    slugs = set()
    def walk_links(links):
        for link in links:
            if isinstance(link, dict):
                slugs.add(link.get("slug"))
                if link.get("children"):
                    walk_links(link["children"])
            else:
                slugs.add(link)  # plain string slug
    for m in menu:
        for column in m.get("columns", []):
            for section in column.get("sections", []):
                walk_links(section.get("links", []))

    return list(slugs)  # return as list


def content_type_alignment(content_type: dict[str, Any]) -> dict[str, Any]:
    fields = content_type.get("fields") or []
    features = content_type.get("features") or {}
    ecosystem = (content_type.get("settings") or {}).get("ecosystem") or {}
    route_ready = bool(ecosystem.get("frontendRoute"))
    templates_ready = bool(ecosystem.get("listTemplateKey") and ecosystem.get("detailTemplateKey"))
    studio_ready = bool(ecosystem.get("studioEnabled") and ecosystem.get("sectionTemplateKey") in CONTENT_TYPE_SECTION_RENDERERS)
    public_requested = features.get("publicApiAccess") is True
    public_ready = public_requested and route_ready and bool(ecosystem.get("listTemplateKey"))
    workflow = ecosystem.get("submissionWorkflow") or "none"
    workflow_ready = workflow == "none" or (workflow == "email" and bool(ecosystem.get("notificationRecipient"))) or (workflow == "webhook" and bool(ecosystem.get("workflowReference")))

    stages = {
        "schema": "configured" if fields else "blocked",
        "admin": "implemented",
        "database": "implemented",
        "publicProjection": "configured" if public_ready else ("disabled" if not public_requested else "blocked"),
        "templates": "configured" if templates_ready else "blocked",
        "studio": "configured" if studio_ready else "blocked",
        "workflow": "disabled" if workflow == "none" else ("configured" if workflow_ready else "blocked"),
        "frontendRuntime": "unverified",
        "analytics": "missing",
    }
    missing_inputs: list[dict[str, str]] = []
    checks = [
        (not fields, "Schema fields", "Entries cannot be validated or edited without fields.", "Content Types > Create/Edit Schema > Schema Builder", "Create a draft and verify every configured field renders."),
        (not route_ready, "Frontend route", "The public renderer has no canonical destination.", "Content Types > Create/Edit Schema > Content Ecosystem > Frontend route", "Open the route and verify published entries render."),
        (not templates_ready, "List and detail template keys", "Content cannot resolve a stable presentation contract.", "Content Types > Create/Edit Schema > Content Ecosystem > Template keys", "Resolve both keys in the template registry and render previews."),
        (not studio_ready, "Registered Studio renderer", "Studio cannot insert a governed collection section from an unknown template key.", "Content Types > Create/Edit Schema > Content Ecosystem > Studio section renderer", "Select a registered renderer, bind a published entry and verify the section preview."),
        (studio_ready, "Immutable KCP renderer promotion evidence", "The Admin renderer registry and preview do not prove that generated sites can execute the same artifact.", "Developer Console > R&D > KCP Registry", "Publish an integrity-pinned KCP release containing content.collection-grid, insert it in Kalp Studio, and render the same tenant projection in a generated-site harness."),
        (not workflow_ready, "Workflow destination", "The requested workflow has no governed delivery target.", "Content Types > Create/Edit Schema > Content Ecosystem > After submission", "Trigger the workflow and inspect delivery/audit evidence."),
        (True, "Frontend runtime evidence", "Configuration does not prove that the registered route and templates render this type.", "Studio > bind the Content Type, then open its configured frontend route", "Render a published entry on desktop and mobile and retain route/template evidence."),
        (True, "Content analytics evidence", "The platform cannot measure use, conversion or failures without a tenant-scoped analytics projection.", "Kalp Admin > Analytics > Content Types", "Confirm views and configured conversions are attributed to this business and Content Type."),
        (workflow != "none" and workflow_ready, "Workflow delivery evidence", "A configured destination does not prove delivery or retry behavior.", "Content Types > Entries > Workflow evidence", "Trigger the workflow and verify delivery, failure and retry audit records."),
    ]
    for missing, value, why, location, verify in checks:
        if missing:
            missing_inputs.append({"input": value, "why": why, "uiLocation": location, "verify": verify})

    configured = sum(value in {"implemented", "configured", "disabled"} for value in stages.values())
    return {
        "contractVersion": "1.0.0",
        "status": "partial" if missing_inputs or "unverified" in stages.values() or "missing" in stages.values() else "aligned",
        "configuredStages": configured,
        "totalStages": len(stages),
        "stages": stages,
        "missingInputs": missing_inputs,
    }


def serialize_content_type(content_type: dict[str, Any]) -> dict[str, Any]:
    serialized = serialize_mongo(content_type)
    alignment = content_type_alignment(serialized)
    serialized["ecosystemAlignment"] = alignment
    serialized["coherence"] = content_type_coherence_projection(
        serialized,
        ecosystem_alignment=alignment,
    )
    return serialized


def replace_links_with_db(menu, db_results):
    # Build a lookup map: slug -> db item
    slug_map = {item["slug"]: item for item in db_results}

    def resolve_title(item):
        if "name" in item:
            return item["name"]
        title = item.get("title")
        if isinstance(title, dict):
            return title.get("en", "Unknown")
        return title or "Unknown"

    def walk_and_replace(links):
        result = []
        for link in links:
            slug = link if isinstance(link, str) else link.get("slug")
            raw = slug_map.get(slug)

            if raw:
                if "content" in raw:
                    resolved = {"title": resolve_title(raw), "href": f"/{slug}"}
                else:
                    resolved = {"title": resolve_title(raw), "href": f"/category/{slug}"}
                db_item = {**(link if isinstance(link, dict) else {}), **resolved}
            elif isinstance(link, dict) and link.get("href"):
                db_item = dict(link)
            else:
                db_item = {"title": "Unknown", "href": f"/{slug}"}
            result.append(db_item)
        return result

    for m in menu:
        m["createdAt"] = datetime.now(UTC)
        m["updatedAt"] = datetime.now(UTC)
        for column in m.get("columns", []):
            for section in column.get("sections", []):
                section["links"] = walk_and_replace(section.get("links", []))

    return menu


async def get_pages(db_name: str, slug: str | None = None) -> list[dict[str, Any]] | dict[str, Any] | None:
    """Read legacy CMS pages without binding a cached Motor client to a stale event loop.

    Local provisioning and test utilities may touch the Mongo adapters from a
    worker thread before this async route runs. The shared cached Motor client
    can then wait on a different loop indefinitely. A bounded synchronous read
    in Starlette's worker pool keeps this compatibility endpoint responsive;
    canonical Publishing APIs remain the preferred public authority.
    """
    from starlette.concurrency import run_in_threadpool

    def read_pages():
        db = get_runtime_mongo_database(get_settings(), database_name=db_name)
        if slug:
            clean = slug.strip("/") if slug else ""
            if clean in ["home", ""]:
                doc = db["site_pages"].find_one({
                    "$or": [
                        {"isHomePage": True},
                        {"isHome": True},
                        {"isHomepage": True},
                        {"slug": "home"},
                        {"slug": "/home"},
                        {"document_key": "home"},
                    ]
                })
            else:
                doc = db["site_pages"].find_one({"$or": [{"slug": clean}, {"slug": f"/{clean}"}, {"slug": slug}, {"document_key": clean}]})
            if not doc and clean:
                doc = db["site_pages"].find_one({"document_key": clean})
            return _project_page_head_sync(db, doc) if doc else None
        docs = list(db["site_pages"].find({}).sort("createdAt", -1).limit(100))
        if not docs:
            return []

        # Batch-fetch all revisions in 1 single query instead of N sequential queries
        pointers = []
        for doc in docs:
            s_val = str(doc.get("slug") or doc.get("document_key") or "").strip("/")
            is_h = bool(doc.get("isHomePage") or doc.get("isHome") or doc.get("isHomepage") or s_val == "home")
            ptr = doc.get("publishedRevisionId") if (is_h or doc.get("isPublished")) else (doc.get("currentRevisionId") or doc.get("publishedRevisionId"))
            if ptr:
                pointers.append(ptr)

        revisions_cache: dict[str, dict] = {}
        if pointers:
            for rev in db["cms_page_revisions"].find({"revisionId": {"$in": pointers}}):
                if rev.get("revisionId"):
                    revisions_cache[rev["revisionId"]] = rev

        return [_project_page_head_sync(db, doc, compile_refs=False, revisions_cache=revisions_cache) for doc in docs]

    return await run_in_threadpool(read_pages)

async def get_page_by_id(db_name: str, page_id: str) -> dict[str, Any] | None:
    from starlette.concurrency import run_in_threadpool

    def read_page():
        db = get_runtime_mongo_database(get_settings(), database_name=db_name)
        oid = _to_object_id(page_id)
        doc = None
        if oid:
            doc = db["site_pages"].find_one({"_id": oid})
        if not doc:
            doc = db["site_pages"].find_one({"$or": [{"pageId": page_id}, {"id": page_id}, {"slug": page_id}, {"document_key": page_id}]})
        return _project_page_head_sync(db, doc) if doc else None

    return await run_in_threadpool(read_page)

async def update_page_by_slug(db_name: str, slug: str, page_data: PageUpdate) -> dict[str, Any] | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    page = page_data.model_dump(exclude_unset=True)
    page.pop("_id", None)
    page.pop("id", None)
    now = datetime.now(UTC)
    page["updatedAt"] = now

    blocks = page.get("content") or page.get("blocks")
    if blocks:
        page["content"] = blocks
        page["blocks"] = blocks
        if "payload" in page and isinstance(page["payload"], dict):
            page["payload"]["blocks"] = blocks
            page["payload"]["content"] = blocks
        else:
            page["payload"] = {"blocks": blocks, "content": blocks}

    is_home_req = page.get("isHomePage") or page.get("isHome") or page.get("isHomepage")
    if is_home_req is True or slug.strip("/") == "home":
        await db["site_pages"].update_many({}, {"$set": {"isHomePage": False, "isHome": False, "isHomepage": False}})
        if "pages" in await db.list_collection_names():
            await db["pages"].update_many({}, {"$set": {"isHomePage": False, "isHome": False, "isHomepage": False}})
        page["isHomePage"] = True
        page["isHome"] = True
        page["isHomepage"] = True
        page["type"] = "home-page"
        page["isPublished"] = True
        page["status"] = "published"
    elif is_home_req is False:
        page["isHomePage"] = False
        page["isHome"] = False
        page["isHomepage"] = False
        if page.get("type") == "home-page":
            page["type"] = "page"
    
    existing = await db["site_pages"].find_one({"slug": slug})
    if existing:
        result = await db["site_pages"].find_one_and_update(
            {"slug": slug},
            {"$set": page},
            return_document=ReturnDocument.AFTER
        )
        if "pages" in await db.list_collection_names():
            await db["pages"].update_many({"slug": slug}, {"$set": page})
        return serialize_mongo(result)
        
    doc = {
        **page,
        "slug": slug,
        "createdAt": now,
        "updatedAt": now
    }
    result = await db["site_pages"].insert_one(doc)
    new_page = await db["site_pages"].find_one({"_id": result.inserted_id})
    if "pages" in await db.list_collection_names():
        await db["pages"].update_many({"slug": slug}, {"$set": page}, upsert=True)
    return serialize_mongo(new_page)

async def update_page(db_name: str, page_id: str, page_data: PageUpdate) -> dict[str, Any] | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    oid = _to_object_id(page_id)
    doc = None
    if oid:
        doc = await db["site_pages"].find_one({"_id": oid})
    if not doc:
        doc = await db["site_pages"].find_one({"$or": [{"pageId": page_id}, {"id": page_id}, {"slug": page_id}, {"document_key": page_id}]})
    slug = (doc.get("slug") if doc else page_data.slug) or page_id
    return await update_page_by_slug(db_name, slug, page_data)

async def create_page(db_name: str, page: PageCreate) -> dict[str, Any] | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    page_dict = page.model_dump()
    existing_slug = await db["site_pages"].find_one({"slug": page_dict["slug"]})
    if existing_slug:
        raise HTTPException(status_code=400, detail="Slug already exists")

    is_home_req = page_dict.get("isHomePage") or page_dict.get("isHome") or page_dict.get("isHomepage")
    if is_home_req is True or str(page_dict.get("slug", "")).strip("/") == "home":
        await db["site_pages"].update_many({}, {"$set": {"isHomePage": False, "isHome": False, "isHomepage": False}})
        if "pages" in await db.list_collection_names():
            await db["pages"].update_many({}, {"$set": {"isHomePage": False, "isHome": False, "isHomepage": False}})
        page_dict["isHomePage"] = True
        page_dict["isHome"] = True
        page_dict["isHomepage"] = True
        page_dict["type"] = "home-page"
        page_dict["isPublished"] = True
        page_dict["status"] = "published"

    result = await db["site_pages"].insert_one(
        {
            "title": page_dict.get("title"),
            "slug": page_dict.get("slug"),
            "content": page_dict.get("content"),
            "isPublished": page_dict.get("isPublished"),
            "metaTitle": page_dict.get("metaTitle"),
            "metaDescription": page_dict.get("metaDescription"),
            "status": page_dict.get("status"),
            "type": page_dict.get("type"),
            "template": page_dict.get("template"),
            "isHomepage": page_dict.get("isHomepage"),
            "isHomePage": page_dict.get("isHomePage"),
            "isHome": page_dict.get("isHome"),
            "schemaVersion": page_dict.get("schemaVersion"),
            "templateFamily": page_dict.get("templateFamily"),
            "templateVersion": page_dict.get("templateVersion"),
            "seedRevision": page_dict.get("seedRevision"),
            "provenance": page_dict.get("provenance"),
            "fallbackPolicy": page_dict.get("fallbackPolicy"),
            "createdAt": datetime.now(UTC),
            "updatedAt": datetime.now(UTC),
        }
    )

    new_page = await db["site_pages"].find_one({"_id": result.inserted_id})

    return serialize_mongo(new_page)


async def delete_page(db_name: str, page_id: str) -> bool:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    clean_id = str(page_id).split(":")[-1] if ":" in str(page_id) else str(page_id)
    if clean_id.startswith("peekeeper-page-"):
        clean_id = clean_id.replace("peekeeper-page-", "")
    try:
        del_query = {"$or": [{"_id": ObjectId(page_id)}, {"slug": clean_id}, {"document_key": clean_id}, {"id": str(page_id)}, {"slug": str(page_id)}]}
    except Exception:
        del_query = {"$or": [{"slug": clean_id}, {"document_key": clean_id}, {"id": str(page_id)}, {"slug": str(page_id)}]}
    result = await db["site_pages"].delete_one(del_query)
    try:
        await db["cms_page_revisions"].delete_many({"pageSlug": {"$in": [clean_id, str(page_id)]}})
    except Exception:
        pass
    return result.deleted_count > 0

async def update_page(db_name: str, page_id: str, page_data: PageUpdate) -> dict[str, Any] | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    page = page_data.model_dump(exclude_unset=True)
    clean_id = str(page_id).split(":")[-1] if ":" in str(page_id) else str(page_id)
    if clean_id.startswith("peekeeper-page-"):
        clean_id = clean_id.replace("peekeeper-page-", "")
    target_slug = page.get("slug") or clean_id

    oid = _to_object_id(page_id)
    target_doc = None
    if oid:
        target_doc = await db["site_pages"].find_one({"_id": oid})
        if not target_doc and "pages" in await db.list_collection_names():
            target_doc = await db["pages"].find_one({"_id": oid})

    if not target_doc:
        candidate_slugs = [target_slug, clean_id, str(page_id)]
        search_query = {
            "$or": [
                {"slug": {"$in": candidate_slugs}},
                {"document_key": {"$in": candidate_slugs}},
                {"id": {"$in": candidate_slugs}},
            ]
        }
        target_doc = await db["site_pages"].find_one(search_query)
        if not target_doc and "pages" in await db.list_collection_names():
            target_doc = await db["pages"].find_one(search_query)

    if "slug" in page and page["slug"]:
        existing_slug_doc = await db["site_pages"].find_one({"slug": page["slug"]})
        if existing_slug_doc and target_doc:
            if str(existing_slug_doc.get("_id")) != str(target_doc.get("_id")):
                raise HTTPException(status_code=400, detail="Slug already exists")

    target_oid = target_doc.get("_id") if target_doc else (oid or None)
    now = datetime.now(UTC)
    update_set = {
        **page,
        "updatedAt": now,
    }
    update_set.pop("_id", None)
    update_set.pop("id", None)

    blocks = page.get("content") or page.get("blocks")
    if blocks:
        update_set["content"] = blocks
        update_set["blocks"] = blocks
        if "payload" in update_set and isinstance(update_set["payload"], dict):
            update_set["payload"]["blocks"] = blocks
            update_set["payload"]["content"] = blocks
        else:
            update_set["payload"] = {"blocks": blocks, "content": blocks}

    is_home_req = page.get("isHomePage") or page.get("isHome") or page.get("isHomepage")
    if is_home_req is True or str(target_slug).strip("/") == "home":
        await db["site_pages"].update_many({}, {"$set": {"isHomePage": False, "isHome": False, "isHomepage": False}})
        if "pages" in await db.list_collection_names():
            await db["pages"].update_many({}, {"$set": {"isHomePage": False, "isHome": False, "isHomepage": False}})
        update_set["isHomePage"] = True
        update_set["isHome"] = True
        update_set["isHomepage"] = True
        update_set["type"] = "home-page"
        update_set["isPublished"] = True
        update_set["status"] = "published"
    elif is_home_req is False:
        update_set["isHomePage"] = False
        update_set["isHome"] = False
        update_set["isHomepage"] = False
        if update_set.get("type") == "home-page":
            update_set["type"] = "page"

    if target_oid:
        update_query = {"_id": target_oid}
    else:
        update_query = {"$or": [{"slug": target_slug}, {"document_key": target_slug}]}

    result = await db["site_pages"].find_one_and_update(
        update_query,
        {"$set": update_set},
        return_document=ReturnDocument.AFTER
    )
    if not result:
        clean_slug = page.get("slug") or clean_id
        doc = {
            **page,
            "slug": clean_slug,
            "document_key": clean_slug,
            "createdAt": now,
            "updatedAt": now,
        }
        res = await db["site_pages"].insert_one(doc)
        result = await db["site_pages"].find_one({"_id": res.inserted_id})

    # Keep pages collection in sync if it exists
    if "pages" in await db.list_collection_names():
        sync_query = {"$or": [{"slug": target_slug}, {"document_key": target_slug}, {"page_slug": target_slug}]}
        await db["pages"].update_many(sync_query, {"$set": update_set})

    return serialize_mongo(result) if result else None

async def get_headers(db_name: str) -> list[dict[str, Any]]:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    cursor = db["cms_header"].find({}).sort("createdAt", -1)
    docs = await cursor.to_list(length=100)
    res = [serialize_mongo(doc) for doc in docs]
    return res

async def get_header_by_id(db_name: str, header_id: str) -> dict[str, Any] | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    try:
        query = {"_id": ObjectId(header_id)}
    except Exception:
        query = {"id": header_id}
    doc = await db["cms_header"].find_one(query)
    return serialize_mongo(doc) if doc else None

async def _sync_header_to_blueprint_v2(db, header_dict: dict[str, Any]):
    try:
        clean_header = {k: v for k, v in header_dict.items() if k != "_id"}
        update_fields: dict[str, Any] = {"header": clean_header}
        if "menu" in header_dict and isinstance(header_dict["menu"], list):
            update_fields["public_navigation"] = {"public": header_dict["menu"]}
        await db["business_blueprints_v2"].update_many(
            {},
            {"$set": update_fields}
        )
    except Exception:
        pass


async def _sync_footer_to_blueprint_v2(db, footer_dict: dict[str, Any]):
    try:
        clean_footer = {k: v for k, v in footer_dict.items() if k != "_id"}
        await db["business_blueprints_v2"].update_many(
            {},
            {"$set": {"footer": clean_footer}}
        )
    except Exception:
        pass


async def create_header(db_name: str, header: HeaderCreate) -> dict[str, Any] | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    header_dict = header.model_dump()
    
    tenant_slug = db_name.replace("kp_", "") if db_name.startswith("kp_") else db_name
    header_dict.setdefault("tenant_slug", tenant_slug)
    header_dict.setdefault("document_key", f"header_{uuid.uuid4().hex[:12]}")
    header_dict["createdAt"] = datetime.now(UTC)
    header_dict["updatedAt"] = datetime.now(UTC)
    
    result = await db["cms_header"].insert_one(header_dict)
    new_header = await db["cms_header"].find_one({"_id": result.inserted_id})
    if new_header:
        await _sync_header_to_blueprint_v2(db, new_header)
    return serialize_mongo(new_header)

async def delete_header(db_name: str, header_id: str) -> bool:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    try:
        query = {"_id": ObjectId(header_id)}
    except Exception:
        query = {"id": header_id}
    result = await db["cms_header"].delete_one(query)
    return result.deleted_count > 0

async def update_header(db_name: str, header_id: str, header_data: HeaderUpdate) -> dict[str, Any] | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    header_dict = header_data.model_dump(exclude_unset=True)
    header_dict["updatedAt"] = datetime.now(UTC)
    
    try:
        query = {"_id": ObjectId(header_id)}
    except Exception:
        query = {"id": header_id}

    result = await db["cms_header"].find_one_and_update(
        query,
        {"$set": header_dict},
        return_document=ReturnDocument.AFTER
    )
    if result:
        await _sync_header_to_blueprint_v2(db, result)
    return serialize_mongo(result)


async def get_menus(db_name: str) -> list[dict[str, Any]]:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    cursor = db["cms_menus"].find({}).sort("createdAt", -1)
    docs = await cursor.to_list(length=100)
    res = [serialize_mongo(doc) for doc in docs]
    return res


async def create_menu(db_name: str, menu: MenuCreate) -> dict[str, Any] | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    menu_dict = menu.model_dump()

    existing_menu = await db["cms_menus"].find_one({"key": menu_dict["key"]})
    if existing_menu:
        raise HTTPException(status_code=400, detail="Menu key already exists")

    menu_dict["createdAt"] = datetime.now(UTC)
    menu_dict["updatedAt"] = datetime.now(UTC)

    result = await db["cms_menus"].insert_one(menu_dict)
    new_menu = await db["cms_menus"].find_one({"_id": result.inserted_id})
    return serialize_mongo(new_menu)

async def import_menu(db_name: str, menu: Any) -> list[dict[str, Any]] | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    menu_dict = json.loads(menu) if isinstance(menu, str) else menu
    if isinstance(menu_dict, dict):
        menu_dict = [menu_dict]
    if not isinstance(menu_dict, list) or not menu_dict:
        raise HTTPException(status_code=400, detail="Menu import must contain one menu or a list of menus")

    slugs = {slug for slug in extract_slugs(menu_dict) if slug}

    existing_pages = await db["site_pages"].find({"slug": {"$in": list(slugs)}}).to_list(length=None)
    existing_categories = await db["commerce_categories"].find({"slug": {"$in": list(slugs)}}).to_list(length=None)
    db_results = existing_pages + existing_categories  # combine both
    enriched_menus = [
        MenuCreate.model_validate(item).model_dump()
        for item in replace_links_with_db(menu_dict, db_results)
    ]
    imported = []
    now = datetime.now(UTC)
    for imported_menu in enriched_menus:
        imported_menu["updatedAt"] = now
        saved = await db["cms_menus"].find_one_and_update(
            {"key": imported_menu["key"]},
            {
                "$set": imported_menu,
                "$setOnInsert": {"createdAt": now},
            },
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
        if saved:
            imported.append(saved)
    return serialize_mongo(imported)

async def delete_menu(db_name: str, menu_key: str) -> bool:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    query = {"key": menu_key}
    if ObjectId.is_valid(menu_key):
        query = {"$or": [{"_id": ObjectId(menu_key)}, {"key": menu_key}]}
    result = await db["cms_menus"].delete_one(query)
    return result.deleted_count > 0


async def update_menu(db_name: str, menu_key: str, menu_data: MenuUpdate) -> dict[str, Any] | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    menu_dict = menu_data.model_dump(exclude_unset=True)
    menu_dict["updatedAt"] = datetime.now(UTC)

    query = {"key": menu_key}
    if ObjectId.is_valid(menu_key):
        query = {"$or": [{"_id": ObjectId(menu_key)}, {"key": menu_key}]}

    result = await db["cms_menus"].find_one_and_update(
        query,
        {"$set": menu_dict},
        return_document=ReturnDocument.AFTER
    )
    if not result:
        return None
    return serialize_mongo(result)


async def get_footers(db_name: str) -> list[dict[str, Any]]:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    cursor = db["cms_footer"].find({}).sort("createdAt", -1)
    docs = await cursor.to_list(length=100)
    res = [serialize_mongo(doc) for doc in docs]
    return res


async def create_footer(db_name: str, footer: FooterCreate) -> dict[str, Any] | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    footer_dict = footer.model_dump(exclude_unset=True)
    tenant_slug = footer_dict.get("tenant_slug")
    document_key = footer_dict.get("document_key")
    now = datetime.now(UTC)
    try:
        result = await db["cms_footer"].find_one_and_update(
            {"tenant_slug": tenant_slug, "document_key": document_key},
            {
                "$set": {**footer_dict, "updatedAt": now},
                "$setOnInsert": {"createdAt": now},
            },
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
    except Exception as e:
        import logging
        logging.error(f"Failed to upsert footer in db={db_name}: {type(e).__name__}: {e}")
        logging.error(f"footer_dict keys: {list(footer_dict.keys())}")
        raise
    if result:
        await _sync_footer_to_blueprint_v2(db, result)
    return serialize_mongo(result)


async def delete_footer(db_name: str, footer_id: str) -> bool:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    result = await db["cms_footer"].delete_one({"_id": ObjectId(footer_id)})
    if result.deleted_count > 0:
        try:
            await db["business_blueprints_v2"].update_many({}, {"$unset": {"footer": ""}})
        except Exception:
            pass
    return result.deleted_count > 0


async def update_footer(db_name: str, footer_id: str, footer_data: FooterUpdate) -> dict[str, Any] | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    footer_dict = footer_data.model_dump(exclude_unset=True)
    footer_dict["updatedAt"] = datetime.now(UTC)
    result = await db["cms_footer"].find_one_and_update(
        {"_id": ObjectId(footer_id)},
        {"$set": footer_dict},
        return_document=ReturnDocument.AFTER
    )
    if result:
        await _sync_footer_to_blueprint_v2(db, result)
    return serialize_mongo(result)


async def create_proposal(db_name: str, proposal: ProposalCreate) -> dict[str, Any] | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    proposal_dict = proposal.model_dump(exclude_unset=True)
    if("id" in proposal_dict):
        proposal_dict.pop("id")
    if("createdAt" in proposal_dict):
        proposal_dict.pop("createdAt")
    if("updatedAt" in proposal_dict):
        proposal_dict.pop("updatedAt")
    proposal_dict["createdAt"] = datetime.now(UTC)
    proposal_dict["updatedAt"] = datetime.now(UTC)

    # If this proposal is active for an event type, deactivate all other proposals of the same event type
    if proposal_dict.get("isActive") and proposal_dict.get("eventType"):
        await db["cms_proposal"].update_many(
            {"eventType": proposal_dict["eventType"]},
            {"$set": {"isActive": False}}
        )

    result = await db["cms_proposal"].insert_one(proposal_dict)
    new_proposal = await db["cms_proposal"].find_one({"_id": result.inserted_id})
    return serialize_mongo(new_proposal)

async def list_proposal(db_name: str) -> list[dict[str, Any]] | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    cursor = db["cms_proposal"].find({}).sort("createdAt", -1)
    docs = await cursor.to_list(length=None)
    res = [serialize_mongo(doc) for doc in docs]
    return res

async def delete_proposal(db_name: str, proposal_id: str) -> bool:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    result = await db["cms_proposal"].delete_one({"_id": ObjectId(proposal_id)})
    return result.deleted_count > 0

async def update_proposal(db_name: str, proposal_id: str, proposal_data: ProposalCreate) -> dict[str, Any] | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    proposal_dict = proposal_data.model_dump(exclude_unset=True)
    if("id" in proposal_dict):
        proposal_dict.pop("id")
    proposal_dict["updatedAt"] = datetime.now(UTC)

    # If this proposal is active for an event type, deactivate all other proposals of the same event type
    if proposal_dict.get("isActive") and proposal_dict.get("eventType"):
        await db["cms_proposal"].update_many(
            {"eventType": proposal_dict["eventType"], "_id": {"$ne": ObjectId(proposal_id)}},
            {"$set": {"isActive": False}}
        )

    result = await db["cms_proposal"].find_one_and_update(
        {"_id": ObjectId(proposal_id)},
        {"$set": proposal_dict},
        return_document=ReturnDocument.AFTER
    )
    return serialize_mongo(result)


async def get_proposal_by_id(db_name: str, proposal_id: str) -> dict[str, Any] | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    doc = await db["cms_proposal"].find_one({"_id": ObjectId(proposal_id)})
    if not doc:
        return None
    return serialize_mongo(doc)


async def update_compiled_proposal(db_name: str, proposal_id: str, proposal: ProposalCreate, expected_revision: int):
    """Compare-and-swap prevents a stale editor from silently replacing a copy."""
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    payload = proposal.model_dump(exclude_unset=True)
    for key in ("id", "createdAt"):
        payload.pop(key, None)
    payload["updatedAt"] = datetime.now(UTC)
    result = await db["cms_proposal"].find_one_and_update(
        {"_id": ObjectId(proposal_id), "meta.revision": expected_revision},
        {"$set": payload}, return_document=ReturnDocument.AFTER,
    )
    if not result:
        raise HTTPException(status_code=409, detail="Document changed or was removed. Reload before saving.")
    return serialize_mongo(result)


async def get_blog_categories(db_name: str) -> list[dict[str, Any]]:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    cursor = db["blog_categories"].find({}).sort("createdAt", -1)
    docs = await cursor.to_list(length=100)
    return [serialize_mongo(doc) for doc in docs]


async def create_blog_category(db_name: str, category: BlogCategoryCreate) -> dict[str, Any] | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    category_dict = category.model_dump()
    existing = await db["blog_categories"].find_one({"slug": category_dict["slug"]})
    if existing:
        raise HTTPException(status_code=400, detail="Slug already exists")
    category_dict["createdAt"] = datetime.now(UTC)
    category_dict["updatedAt"] = datetime.now(UTC)
    result = await db["blog_categories"].insert_one(category_dict)
    new_category = await db["blog_categories"].find_one({"_id": result.inserted_id})
    return serialize_mongo(new_category)


async def update_blog_category(db_name: str, category_id: str, category_data: BlogCategoryUpdate) -> dict[str, Any] | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    category_dict = category_data.model_dump(exclude_unset=True)
    if "slug" in category_dict:
        existing = await db["blog_categories"].find_one({"slug": category_dict["slug"], "_id": {"$ne": ObjectId(category_id)}})
        if existing:
            raise HTTPException(status_code=400, detail="Slug already exists")
    category_dict["updatedAt"] = datetime.now(UTC)
    result = await db["blog_categories"].find_one_and_update(
        {"_id": ObjectId(category_id)},
        {"$set": category_dict},
        return_document=ReturnDocument.AFTER
    )
    return serialize_mongo(result) if result else None


async def delete_blog_category(db_name: str, category_id: str) -> bool:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    result = await db["blog_categories"].delete_one({"_id": ObjectId(category_id)})
    return result.deleted_count > 0


async def get_tags(db_name: str) -> list[dict[str, Any]]:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    cursor = db["blog_tags"].find({}).sort("createdAt", -1)
    docs = await cursor.to_list(length=100)
    return [serialize_mongo(doc) for doc in docs]


async def create_tag(db_name: str, tag: TagCreate) -> dict[str, Any] | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    tag_dict = tag.model_dump()
    existing = await db["blog_tags"].find_one({"slug": tag_dict["slug"]})
    if existing:
        raise HTTPException(status_code=400, detail="Slug already exists")
    tag_dict["createdAt"] = datetime.now(UTC)
    tag_dict["updatedAt"] = datetime.now(UTC)
    result = await db["blog_tags"].insert_one(tag_dict)
    new_tag = await db["blog_tags"].find_one({"_id": result.inserted_id})
    return serialize_mongo(new_tag)


async def update_tag(db_name: str, tag_id: str, tag_data: TagUpdate) -> dict[str, Any] | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    tag_dict = tag_data.model_dump(exclude_unset=True)
    if "slug" in tag_dict:
        existing = await db["blog_tags"].find_one({"slug": tag_dict["slug"], "_id": {"$ne": ObjectId(tag_id)}})
        if existing:
            raise HTTPException(status_code=400, detail="Slug already exists")
    tag_dict["updatedAt"] = datetime.now(UTC)
    result = await db["blog_tags"].find_one_and_update(
        {"_id": ObjectId(tag_id)},
        {"$set": tag_dict},
        return_document=ReturnDocument.AFTER
    )
    return serialize_mongo(result) if result else None


async def delete_tag(db_name: str, tag_id: str) -> bool:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    result = await db["blog_tags"].delete_one({"_id": ObjectId(tag_id)})
    return result.deleted_count > 0


def _parse_blog_object_id(blog_id: str) -> ObjectId | None:
    if not ObjectId.is_valid(blog_id):
        return None
    return ObjectId(blog_id)


async def get_blogs(db_name: str) -> list[dict[str, Any]]:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    cursor = db["blogs"].find({}).sort("createdAt", -1)
    docs = await cursor.to_list(length=100)
    return [serialize_mongo(doc) for doc in docs]


async def get_blog_by_id(db_name: str, blog_id: str) -> dict[str, Any] | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    oid = _parse_blog_object_id(blog_id)
    doc = await db["blogs"].find_one({"_id": oid}) if oid is not None else await db["blogs"].find_one({"slug": blog_id})
    return serialize_mongo(doc) if doc else None


async def create_blog(db_name: str, blog: BlogCreate) -> dict[str, Any] | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    blog_dict = blog.model_dump()
    existing = await db["blogs"].find_one({"slug": blog_dict["slug"]})
    if existing:
        raise HTTPException(status_code=400, detail="Slug already exists")
    blog_dict["createdAt"] = datetime.now(UTC)
    blog_dict["updatedAt"] = datetime.now(UTC)
    result = await db["blogs"].insert_one(blog_dict)
    new_blog = await db["blogs"].find_one({"_id": result.inserted_id})
    return serialize_mongo(new_blog)


async def update_blog(db_name: str, blog_id: str, blog_data: BlogUpdate) -> dict[str, Any] | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    oid = _parse_blog_object_id(blog_id)
    if oid is None:
        raise HTTPException(status_code=400, detail="Invalid blog ID")
    blog_dict = blog_data.model_dump(exclude_unset=True)
    if "slug" in blog_dict:
        existing = await db["blogs"].find_one({"slug": blog_dict["slug"], "_id": {"$ne": oid}})
        if existing:
            raise HTTPException(status_code=400, detail="Slug already exists")
    blog_dict["updatedAt"] = datetime.now(UTC)
    result = await db["blogs"].find_one_and_update(
        {"_id": oid},
        {"$set": blog_dict},
        return_document=ReturnDocument.AFTER
    )
    return serialize_mongo(result) if result else None


async def delete_blog(db_name: str, blog_id: str) -> bool:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    oid = _parse_blog_object_id(blog_id)
    if oid is None:
        raise HTTPException(status_code=400, detail="Invalid blog ID")
    result = await db["blogs"].delete_one({"_id": oid})
    return result.deleted_count > 0


async def parse_proposal_html(db, data: dict) -> dict:
    html = data.get("html", "")
    templateId = data.get("templateId", "")

    if not templateId:
        raise HTTPException(status_code=404, detail="Template ID not found")

    temp = templates.get(templateId)
    if temp is None:
        temp = {}

    titleTemp = titleTemplate.get(templateId)
    if titleTemp is None:
        titleTemp = {}
    from app.utlis.template_utils import build_rendered_notification_html, get_admin_theme
    theme = await get_admin_theme(db)

    if theme:
        temp["theme"] = theme
        if titleTemp:
            titleTemp["theme"] = theme
    
    if templateId not in ["header", "footer"]:
        
        rendered_html = await build_rendered_notification_html(db, html, temp, titleTemp)
        data["html"] = rendered_html
    else:
        template = Template(html)
        data["html"] = template.render(**temp)

    return data

async def create_content_type(db_name: str, content_type: ContentTypeCreate) -> dict[str, Any] | None:
    payload = content_type.model_dump()
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    existing = await db["content_type"].find_one({"slug": payload["slug"]})
    if existing:
        raise HTTPException(status_code=400, detail="Slug already exists")
    payload["createdAt"] = datetime.now(UTC)
    payload["updatedAt"] = datetime.now(UTC)
    del payload["id"]
    result = await db["content_type"].insert_one(payload)
    new_content_type = await db["content_type"].find_one({"_id": result.inserted_id})
    return serialize_content_type(new_content_type)

async def get_content_types(db_name: str) -> list[dict[str, Any]]:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    cursor = db["content_type"].find()
    types = await cursor.to_list(length=None)
    return [serialize_content_type(ct) for ct in types]

async def get_content_type_by_slug(db_name: str, slug: str) -> dict[str, Any] | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    content_type = await db["content_type"].find_one({"slug": slug})
    if not content_type:
        return None
    return serialize_content_type(content_type)

async def update_content_type(db_name: str, content_type_id: str, content_type: ContentTypeUpdate) -> dict[str, Any] | None:
    from bson import ObjectId
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    payload = content_type.model_dump(exclude_unset=True)
    payload["updatedAt"] = datetime.now(UTC)
    del payload["id"]
    # Try by _id, or by custom string id
    query = {"_id": ObjectId(content_type_id)} if len(content_type_id) == 24 else {"id": content_type_id}
    result = await db["content_type"].update_one(query, {"$set": payload})
    if result.modified_count == 0 and result.matched_count == 0:
        return None  
    updated = await db["content_type"].find_one(query)
    return serialize_content_type(updated)

async def delete_content_type(db_name: str, content_type_id: str) -> bool:
    from bson import ObjectId
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    query = {"_id": ObjectId(content_type_id)} if len(content_type_id) == 24 else {"id": content_type_id}
    existing = await db["content_type"].find_one(query)
    result = await db["content_type"].delete_one(query)
    if result.deleted_count > 0 and existing:
        await db["content_entries"].delete_many({"contentType": existing.get("slug")})
    return result.deleted_count > 0


def _validate_content_entry(content_type: dict[str, Any], data: dict[str, Any], status: str) -> None:
    if status not in {"draft", "published"}:
        raise HTTPException(status_code=422, detail="Content entry status must be draft or published")
    if status == "draft":
        return
    missing = [
        str(field.get("name"))
        for field in content_type.get("fields") or []
        if field.get("required")
        and (field.get("name") not in data or data.get(field.get("name")) in (None, "", []))
    ]
    if missing:
        raise HTTPException(status_code=422, detail={"message": "Required content fields are missing", "fields": missing})

async def create_content_entry(db_name: str, slug: str, entry: ContentEntryCreate) -> dict[str, Any] | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    payload = entry.model_dump()
    content_type = await db["content_type"].find_one({"slug": slug})
    if not content_type:
        raise HTTPException(status_code=404, detail="Content Type not found")
    _validate_content_entry(content_type, payload["data"], payload["status"])
    payload["contentType"] = slug
    payload["createdAt"] = datetime.now(UTC)
    payload["updatedAt"] = datetime.now(UTC)
    result = await db["content_entries"].insert_one(payload)
    new_entry = await db["content_entries"].find_one({"_id": result.inserted_id})
    return serialize_mongo(new_entry)

async def get_content_entries(db_name: str, slug: str, limit: int | None = None) -> list[dict[str, Any]]:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    cursor = db["content_entries"].find({"contentType": slug}).sort("createdAt", -1)
    if limit is not None:
        cursor = cursor.limit(limit)
    entries = await cursor.to_list(length=limit)
    return [serialize_mongo(e) for e in entries]


def _public_content_type_projection(content_type: dict[str, Any]) -> dict[str, Any]:
    settings = content_type.get("settings") or {}
    ecosystem = settings.get("ecosystem") or {}
    return {
        "name": content_type.get("name"),
        "slug": content_type.get("slug"),
        "frontendRoute": ecosystem.get("frontendRoute"),
        "templates": {
            "list": ecosystem.get("listTemplateKey"),
            "detail": ecosystem.get("detailTemplateKey"),
            "section": ecosystem.get("sectionTemplateKey"),
        },
    }


async def _public_content_type(db_name: str, slug: str) -> tuple[Any, dict[str, Any]]:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    content_type = await db["content_type"].find_one({"slug": slug})
    if not content_type:
        raise HTTPException(status_code=404, detail="Content Type not found")
    features = content_type.get("features") or {}
    if features.get("publicApiAccess") is not True:
        raise HTTPException(status_code=404, detail="Content Type is not publicly available")
    ecosystem = (content_type.get("settings") or {}).get("ecosystem") or {}
    if not ecosystem.get("frontendRoute") or not ecosystem.get("listTemplateKey"):
        raise HTTPException(status_code=409, detail="Public content route and list template are not configured")
    return db, content_type


async def get_public_content_entries(db_name: str, slug: str, *, limit: int = 24) -> dict[str, Any]:
    db, content_type = await _public_content_type(db_name, slug)
    cursor = db["content_entries"].find({"contentType": slug, "status": "published"}).sort("createdAt", -1)
    entries = await cursor.to_list(length=limit)
    return {
        "contentType": _public_content_type_projection(content_type),
        "entries": [serialize_mongo(entry) for entry in entries],
        "count": len(entries),
    }


async def get_public_content_entry(db_name: str, slug: str, entry_id: str) -> dict[str, Any]:
    db, content_type = await _public_content_type(db_name, slug)
    query = {"_id": ObjectId(entry_id), "contentType": slug, "status": "published"} if len(entry_id) == 24 else {"id": entry_id, "contentType": slug, "status": "published"}
    entry = await db["content_entries"].find_one(query)
    if not entry:
        raise HTTPException(status_code=404, detail="Published content entry not found")
    return {"contentType": _public_content_type_projection(content_type), "entry": serialize_mongo(entry)}

async def get_content_entry_by_id(db_name: str, slug: str, entry_id: str) -> dict[str, Any] | None:
    from bson import ObjectId
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    query = {"_id": ObjectId(entry_id), "contentType": slug} if len(entry_id) == 24 else {"id": entry_id, "contentType": slug}
    entry = await db["content_entries"].find_one(query)
    if not entry:
        return None
    return serialize_mongo(entry)

async def update_content_entry(db_name: str, slug: str, entry_id: str, entry: ContentEntryUpdate) -> dict[str, Any] | None:
    from bson import ObjectId
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    payload = entry.model_dump(exclude_unset=True)
    payload["updatedAt"] = datetime.now(UTC)
    query = {"_id": ObjectId(entry_id), "contentType": slug} if len(entry_id) == 24 else {"id": entry_id, "contentType": slug}
    existing = await db["content_entries"].find_one(query)
    if not existing:
        return None
    content_type = await db["content_type"].find_one({"slug": slug})
    if not content_type:
        raise HTTPException(status_code=404, detail="Content Type not found")
    next_data = {**(existing.get("data") or {}), **(payload.get("data") or {})}
    next_status = str(payload.get("status") or existing.get("status") or "draft")
    _validate_content_entry(content_type, next_data, next_status)
    
    result = await db["content_entries"].update_one(query, {"$set": payload})
    if result.modified_count == 0 and result.matched_count == 0:
        return None
    
    updated = await db["content_entries"].find_one(query)
    return serialize_mongo(updated)

async def delete_content_entry(db_name: str, slug: str, entry_id: str) -> bool:
    from bson import ObjectId
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    query = {"_id": ObjectId(entry_id), "contentType": slug} if len(entry_id) == 24 else {"id": entry_id, "contentType": slug}
    result = await db["content_entries"].delete_one(query)
    return result.deleted_count > 0
