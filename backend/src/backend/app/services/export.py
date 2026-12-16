import io
import json
import uuid
from datetime import datetime, timezone
from typing import Dict, Any, Optional, List

from html import escape
from reportlab.lib.pagesizes import letter
from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, HRFlowable

from src.backend.app.services.contracts import get_contract, get_contract_clauses_list
from src.backend.app.services.policies import get_policy
from src.backend.app.services.crag import execute_crag_audit_pipeline
from src.backend.app.utils.db import get_db_connection, release_db_connection
from src.backend.app.utils.metrics import audit_exports_total


class ContractNotFoundError(LookupError):
    """Raised when the requested contract does not exist."""


class PolicyNotFoundError(LookupError):
    """Raised when the requested policy does not exist."""


class AuditIncompleteError(ValueError):
    """Raised when a contract has no ingested clauses or no persisted audit result."""


_SATISFIED_STATUSES = {"SATISFIED", "WAIVED_BY_COUNSEL"}
_RISKY_STATUSES = {"DEVIATION", "MISSING_COVENANT", "UNVERIFIED_COVENANT", "AUDIT_ERROR"}


async def get_persisted_audit_result(contract_id: str, policy_id: int) -> Optional[Dict[str, Any]]:
    """Fetch the most recent persisted HitL/analysis thread result for (contract_id, policy_id)."""
    try:
        valid_uuid = str(uuid.UUID(str(contract_id)))
    except (ValueError, AttributeError):
        return None

    conn = get_db_connection()
    try:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT status, last_result
            FROM contract_analysis_threads
            WHERE contract_id = %s AND policy_id = %s AND last_result IS NOT NULL
            ORDER BY updated_at DESC
            LIMIT 1
            """,
            (valid_uuid, policy_id),
        )
        row = cursor.fetchone()
        cursor.close()
    finally:
        release_db_connection(conn)

    if not row or row[1] is None:
        return None

    thread_status, raw_result = row[0], row[1]
    if isinstance(raw_result, str):
        raw_result = json.loads(raw_result)
    if not isinstance(raw_result, dict):
        return None

    result = dict(raw_result)
    if thread_status and not result.get("status"):
        result["status"] = thread_status
    return result


def _normalize_finding(raw: Any) -> Dict[str, Any]:
    """Normalize a CRAGFinding model or serialized dict into export JSON format."""
    if hasattr(raw, "model_dump"):
        data = raw.model_dump()
    elif isinstance(raw, dict):
        data = dict(raw)
    else:
        raise AuditIncompleteError("Invalid persisted audit finding format")

    citations_list: List[Dict[str, Any]] = []
    for c in data.get("citations") or []:
        c_dict = c.model_dump() if hasattr(c, "model_dump") else dict(c)
        citations_list.append({
            "chunk_id": c_dict.get("chunk_id"),
            "chunk_index": c_dict.get("chunk_index", 0),
            "exact_quote": c_dict.get("exact_quote", ""),
            "section_reference": c_dict.get("section_reference", ""),
            "relevance_score": c_dict.get("relevance_score", 0.95),
        })

    return {
        "rule_name": data.get("rule_name", "Rule"),
        "status": str(data.get("status", "AUDIT_ERROR")),
        "confidence_score": float(data.get("confidence_score", 0.0)),
        "retrieval_grade": data.get("retrieval_grade", "AMBIGUOUS"),
        "rationale": data.get("rationale", ""),
        "suggested_redline": data.get("suggested_redline"),
        "citations": citations_list,
    }


async def _build_audit_report_data(contract_id: str, policy_id: Optional[int] = 1, org_id: Optional[str] = None) -> Dict[str, Any]:
    """Assemble fail-closed audit report payload from persisted contract, policy, clauses, and HitL state."""
    policy_id = policy_id or 1

    # 1. Fetch contract (fail closed)
    contract = await get_contract(contract_id)
    if not contract:
        raise ContractNotFoundError(f"Contract {contract_id} not found")

    # 2. Fetch policy (fail closed, scoped to org_id when provided)
    policy = await get_policy(policy_id, org_id=org_id)
    if not policy:
        raise PolicyNotFoundError(f"Policy {policy_id} not found")

    policy_name = policy.name
    rules = policy.rules or []

    # 3. Fetch contract clauses (fail closed on un-ingested contracts)
    clauses = await get_contract_clauses_list(contract_id)
    if not clauses:
        raise AuditIncompleteError(f"Contract {contract_id} has no ingested clauses")

    # 4. Read persisted HitL/thread results instead of re-running CRAG live
    persisted = await get_persisted_audit_result(contract_id, policy_id)
    if not persisted:
        raise AuditIncompleteError(
            f"Contract {contract_id} has no persisted audit results for policy {policy_id}"
        )

    raw_findings = persisted.get("crag_findings")
    if raw_findings is None:
        raw_findings = persisted.get("findings")
    if raw_findings is None:
        raise AuditIncompleteError(
            f"Contract {contract_id} persisted audit result is missing findings"
        )

    findings_json = [_normalize_finding(f) for f in raw_findings]
    if len(rules) > 0 and len(findings_json) == 0:
        raise AuditIncompleteError(
            f"Contract {contract_id} has no evaluated findings for policy {policy_id}"
        )

    # 5. Compute metrics (including MISSING_COVENANT, UNVERIFIED_COVENANT, AUDIT_ERROR in risk)
    satisfied_count = sum(1 for f in findings_json if f["status"] in _SATISFIED_STATUSES)
    deviation_count = sum(1 for f in findings_json if f["status"] == "DEVIATION")
    missing_count = sum(1 for f in findings_json if f["status"] == "MISSING_COVENANT")
    risky_count = sum(
        1 for f in findings_json
        if f["status"] in _RISKY_STATUSES or f["status"] not in _SATISFIED_STATUSES
    )
    total_rules = len(rules)

    if total_rules > 0:
        risk_score = round(min(1.0, risky_count / total_rules), 2)
    else:
        risk_score = 1.0

    persisted_status = str(persisted.get("status") or "").upper()
    human_action = str(persisted.get("human_action") or "").lower()

    if persisted_status == "REJECTED_BY_LEGAL" or human_action == "reject":
        compliance_status = "REJECTED_BY_LEGAL"
    elif persisted_status == "APPROVED_BY_LEGAL" or human_action == "approve":
        compliance_status = "APPROVED_BY_LEGAL"
    elif total_rules > 0 and risk_score == 0.0:
        compliance_status = "APPROVED"
    else:
        compliance_status = "REQUIRES_LEGAL_REVIEW"

    return {
        "export_metadata": {
            "platform": "Docusage AI Multi-Agent Compliance Engine",
            "export_timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "version": "v1.0.0",
        },
        "contract": {
            "id": contract_id,
            "name": contract.name,
            "file_path": contract.file_path,
            "total_clauses": len(clauses),
        },
        "policy": {
            "id": policy_id,
            "name": policy_name,
            "total_covenants": total_rules,
        },
        "compliance_summary": {
            "overall_risk_score": risk_score,
            "compliance_status": compliance_status,
            "total_covenants_evaluated": total_rules,
            "covenants_satisfied": satisfied_count,
            "deviations_detected": deviation_count,
            "missing_covenants": missing_count,
        },
        "findings": findings_json,
    }


async def generate_audit_json_data(contract_id: str, policy_id: Optional[int] = 1, org_id: Optional[str] = None) -> Dict[str, Any]:
    data = await _build_audit_report_data(contract_id, policy_id, org_id=org_id)
    try:
        audit_exports_total.labels(format="json").inc()
    except Exception:
        pass
    return data


async def generate_audit_pdf_bytes(contract_id: str, policy_id: Optional[int] = 1, org_id: Optional[str] = None) -> bytes:
    data = await _build_audit_report_data(contract_id, policy_id, org_id=org_id)
    try:
        audit_exports_total.labels(format="pdf").inc()
    except Exception:
        pass

    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=letter,
        rightMargin=36,
        leftMargin=36,
        topMargin=36,
        bottomMargin=36
    )

    styles = getSampleStyleSheet()

    # Custom styling tokens
    title_style = ParagraphStyle(
        'TitleStyle',
        parent=styles['Heading1'],
        fontName='Helvetica-Bold',
        fontSize=18,
        leading=22,
        textColor=colors.HexColor('#0f172a'),
        spaceAfter=4
    )

    subtitle_style = ParagraphStyle(
        'SubTitleStyle',
        parent=styles['Normal'],
        fontName='Helvetica',
        fontSize=10,
        leading=14,
        textColor=colors.HexColor('#64748b'),
        spaceAfter=12
    )

    section_heading = ParagraphStyle(
        'SectionHeading',
        parent=styles['Heading2'],
        fontName='Helvetica-Bold',
        fontSize=12,
        leading=16,
        textColor=colors.HexColor('#1e293b'),
        spaceBefore=10,
        spaceAfter=6
    )

    cell_style = ParagraphStyle(
        'CellStyle',
        parent=styles['Normal'],
        fontName='Helvetica',
        fontSize=8,
        leading=11,
        textColor=colors.HexColor('#334155')
    )

    cell_bold = ParagraphStyle(
        'CellBold',
        parent=styles['Normal'],
        fontName='Helvetica-Bold',
        fontSize=8,
        leading=11,
        textColor=colors.HexColor('#0f172a')
    )

    story = []

    # Title Banner
    story.append(Paragraph("DOCUSAGE LEGAL COMPLIANCE CERTIFICATE", title_style))
    story.append(Paragraph(f"Autonomous CRAG Audit Report • Generated {data['export_metadata']['export_timestamp'][:19]} UTC", subtitle_style))
    story.append(HRFlowable(width="100%", thickness=1.5, color=colors.HexColor('#3b82f6'), spaceAfter=12))

    # Summary Grid Table
    summary_data = [
        [
            Paragraph("<b>Target Document:</b>", cell_style),
            Paragraph(escape(str(data['contract']['name'])), cell_bold),
            Paragraph("<b>Policy Governed:</b>", cell_style),
            Paragraph(escape(str(data['policy']['name'])), cell_bold),
        ],
        [
            Paragraph("<b>Contract ID:</b>", cell_style),
            Paragraph(escape(str(data['contract']['id'][:16])) + "...", cell_style),
            Paragraph("<b>Risk Metric:</b>", cell_style),
            Paragraph(f"{data['compliance_summary']['overall_risk_score'] * 100:.0f}% ({escape(str(data['compliance_summary']['compliance_status']))})", cell_bold),
        ],
    ]

    summary_table = Table(summary_data, colWidths=[110, 160, 110, 160])
    summary_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor('#f8fafc')),
        ('BOX', (0, 0), (-1, -1), 0.5, colors.HexColor('#e2e8f0')),
        ('INNERGRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#cbd5e1')),
        ('PADDING', (0, 0), (-1, -1), 6),
    ]))
    story.append(summary_table)
    story.append(Spacer(1, 14))

    # Covenant Audit Findings Section
    story.append(Paragraph("EVALUATED COVENANTS & CRAG FINDINGS", section_heading))

    table_data = [
        [
            Paragraph("<b>Covenant Rule</b>", cell_bold),
            Paragraph("<b>Status</b>", cell_bold),
            Paragraph("<b>Conf.</b>", cell_bold),
            Paragraph("<b>Rationale & Citations</b>", cell_bold),
        ]
    ]

    for f in data["findings"]:
        status_str = f["status"]
        if status_str == "SATISFIED":
            status_text = f"<font color='#15803d'><b>{status_str}</b></font>"
        elif status_str == "DEVIATION":
            status_text = f"<font color='#b91c1c'><b>{status_str}</b></font>"
        else:
            status_text = f"<font color='#d97706'><b>{status_str}</b></font>"

        cit_html = ""
        if f["citations"]:
            for c in f["citations"]:
                sec_ref = escape(str(c['section_reference']))
                quote_text = escape(str(c['exact_quote'][:120]))
                cit_html += f"<br/><i>Quote ({sec_ref}):</i> \"{quote_text}\""

        redline_html = f"<br/><font color='#2563eb'><b>Suggested Redline:</b> {escape(str(f['suggested_redline']))}</font>" if f.get("suggested_redline") else ""
        escaped_rationale = escape(str(f['rationale']))

        rationale_p = Paragraph(f"{escaped_rationale}{cit_html}{redline_html}", cell_style)

        table_data.append([
            Paragraph(escape(str(f["rule_name"])), cell_bold),
            Paragraph(status_text, cell_style),
            Paragraph(f"{f['confidence_score']*100:.0f}%", cell_style),
            rationale_p
        ])

    findings_table = Table(table_data, colWidths=[120, 85, 45, 290])
    findings_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#f1f5f9')),
        ('GRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#cbd5e1')),
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('PADDING', (0, 0), (-1, -1), 6),
    ]))

    story.append(findings_table)
    story.append(Spacer(1, 18))

    # Legal Sign-off Block
    story.append(HRFlowable(width="100%", thickness=1, color=colors.HexColor('#cbd5e1'), spaceAfter=10))
    story.append(Paragraph("<b>LEGAL COUNSEL ARBITRATION SIGN-OFF</b>", section_heading))
    signoff_p = Paragraph(
        "This compliance certificate was generated automatically by Docusage Corrective RAG (CRAG). "
        "Verified citations match grounded clauses extracted from the target agreement. "
        "Formal sign-off requires review by designated Partner / Senior Legal Counsel.",
        cell_style
    )
    story.append(signoff_p)

    doc.build(story)
    pdf_bytes = buffer.getvalue()
    buffer.close()
    return pdf_bytes
