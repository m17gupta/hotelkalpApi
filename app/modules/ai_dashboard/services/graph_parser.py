"""
services/graph_parser.py
------------------------
GraphParserService — reads the raw React Flow graph and extracts a clean
NewBusinessProfile including the full 3-level taxonomy.

Design principle:
    Adding new wizard steps = updating ONLY this file.
    All downstream provisioning logic stays untouched.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from fastapi import HTTPException
from app.modules.ai_dashboard.schemas.onboarding import NewBusinessProfile, ReactFlowPayload

logger = logging.getLogger(__name__)


class GraphParserService:
    """
    Parses a React Flow graph payload into a validated NewBusinessProfile.

    Node types handled:
        - businessSetupNode   → industry, business_type, product_category, primary_domain
        - accountDetailsNode  → company_name, admin_name, admin_email, admin_password
        - brandingNode        → primary_color, accent_color  (optional)

    To add a new wizard step: add a new extraction block in parse() and
    add the fields to NewBusinessProfile in schemas/onboarding.py.
    """

    # Required fields per node type (validated before extraction)
    _REQUIRED_FIELDS: Dict[str, list[str]] = {
        "businessSetupNode":  ["industry"],          # business_type & product_category optional
        "accountDetailsNode": ["admin_email", "company_name"],
    }

    def parse(self, payload: ReactFlowPayload) -> NewBusinessProfile:
        """
        Main entry point. Iterates the nodes array and delegates to
        type-specific extractors.

        Raises:
            HTTPException(422) if a required node type is absent or
            a required field is missing from its data dict.
        """
        # Build a type → data map (last-writer-wins for duplicate types)
        node_map: Dict[str, Dict[str, Any]] = {}
        for node in payload.nodes:
            node_map[node.type] = node.data
            logger.debug("Parsed node: type=%s keys=%s", node.type, list(node.data.keys()))

        # ── businessSetupNode ────────────────────────────────────────────────
        setup_data = self._require_node(node_map, "businessSetupNode")
        industry = self._get_field(setup_data, "businessSetupNode", "industry")

        # Level 2 — optional
        business_type: Optional[str] = (
            setup_data.get("business_type")
            or setup_data.get("businessType")
            or None
        )

        # Level 3 — optional
        product_category: Optional[str] = (
            setup_data.get("product_category")
            or setup_data.get("productCategory")
            or None
        )

        # Accept both camelCase (frontend) and snake_case
        primary_domain: str = (
            setup_data.get("primaryDomain")
            or setup_data.get("primary_domain")
            or ""
        )

        # ── accountDetailsNode ───────────────────────────────────────────────
        acct_data = self._require_node(node_map, "accountDetailsNode")
        company_name   = self._get_field(acct_data, "accountDetailsNode", "company_name")
        admin_name     = acct_data.get("admin_name") or acct_data.get("adminName") or ""
        admin_email    = self._get_field(acct_data, "accountDetailsNode", "admin_email")
        admin_password = (
            acct_data.get("admin_password")
            or acct_data.get("adminPassword")
            or "changeme123"   # safe default; user should reset on first login
        )

        # ── brandingNode (optional — defaults applied in schema) ─────────────
        branding_data = node_map.get("brandingNode", {})
        primary_color = (
            branding_data.get("primary_color")
            or branding_data.get("primaryColor")
            or "#6366f1"
        )
        accent_color = (
            branding_data.get("accent_color")
            or branding_data.get("accentColor")
            or "#ec4899"
        )

        profile = NewBusinessProfile(
            industry=industry,
            business_type=business_type,
            product_category=product_category,
            primary_domain=primary_domain,
            company_name=company_name,
            admin_name=admin_name,
            admin_email=admin_email,
            admin_password=admin_password,
            primary_color=primary_color,
            accent_color=accent_color,
        )

        logger.info(
            "Graph parsed → company='%s' taxonomy='%s › %s › %s'",
            profile.company_name, profile.industry,
            profile.business_type or "—", profile.product_category or "—",
        )
        return profile

    # ── Private helpers ──────────────────────────────────────────────────────

    def _require_node(
        self, node_map: Dict[str, Dict[str, Any]], node_type: str
    ) -> Dict[str, Any]:
        """Raises 422 if the required node type is not present in the graph."""
        if node_type not in node_map:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"Required node '{node_type}' is missing from the workflow graph. "
                    f"Please add it to the canvas before submitting."
                ),
            )
        return node_map[node_type]

    def _get_field(
        self,
        data: Dict[str, Any],
        node_type: str,
        field: str,
        required: bool = True,
    ) -> Any:
        """Retrieves a field from node data, raising 422 if required and absent."""
        value = data.get(field)
        if required and not value:
            raise HTTPException(
                status_code=422,
                detail=f"Field '{field}' is required in node '{node_type}' but was not provided.",
            )
        return value
