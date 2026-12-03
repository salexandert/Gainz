"""A professional triage brief derived from existing reconciliation safeguards."""
from app.services.packet_plan_service import (
    reconciliation_work_order_rows,
    tax_evidence_packet_counts,
    transaction_source_inventory,
)


def cpa_review_brief(transactions, readiness):
    from app.services.tax_evidence_service import get_tax_evidence_inventory_summary
    from app.services.input_integrity_service import calculation_scope
    from utils import get_tax_filing_alignment_summary

    alignment = get_tax_filing_alignment_summary(transactions)
    inventory = get_tax_evidence_inventory_summary(transactions, alignment)
    alignment_by_year = {row['year']: row for row in alignment['rows']}
    sources = transaction_source_inventory(transactions)
    missing_sources = [row for row in sources if row['status'] == 'MISSING']
    years = []
    for row in sorted(inventory['rows'], key=lambda item: item['year']):
        scope = calculation_scope(transactions, year=row['year'])
        comparison = alignment_by_year.get(row['year'], {})
        if scope['source_issue_count']:
            status = 'Source correction required'
            action = 'Correct source interpretation, values, or missing rows before relying on calculations.'
        elif missing_sources:
            status = 'Source documents unavailable'
            action = 'Restore the original imported files so the calculations can be independently checked.'
        elif scope['sales_missing_basis_count']:
            status = 'Acquisition support incomplete'
            action = 'Find acquisition records or record a supported professional-directed treatment for each affected sale.'
        elif row['status'] not in {'Ready', 'Not applicable / zero confirmed', 'Open tax year - filing not due'}:
            status = 'Evidence follow-up required'
            action = row['next_action']
        elif comparison.get('status') not in {'Aligned', 'Open tax year - filing not due'}:
            status = 'Filed comparison needs review'
            action = comparison.get('next_action') or 'Confirm the scope of filed totals before comparing them.'
        else:
            status = 'Professional review required'
            action = 'Review source completeness, classifications, lot detail, and filed scope before filing.'
        years.append({
            'year': row['year'], 'status': status, 'next_action': action,
            'calculation_scope': scope['status'],
            'sale_transaction_count': scope['sale_transaction_count'],
            'sales_missing_basis_count': scope['sales_missing_basis_count'],
            'excluded_quantities': scope['excluded_quantities'],
            'filing_facts': row['filing_facts'],
            'filed_comparison': comparison.get('status', 'Not compared'),
            'filed_totals_scope': comparison.get('totals_scope', 'Not confirmed'),
        })
    requests = [{
        'item_id': row['item_id'], 'category': row['blocker_type'],
        'asset': row['asset'], 'year': row['year'], 'source': row['source_file'],
        'question': row['suspected_issue'], 'next_action': row['next_action'],
        'decision': row.get('review_decision_label') or row['status'],
    } for row in reconciliation_work_order_rows(readiness, transactions)
        if row['blocker_type'] != 'No open blockers']
    return {
        'schema_version': '1.0',
        'status': 'Draft - not filing ready' if not readiness['is_ready'] else 'Professional filing review required',
        'summary': readiness['summary'], 'next_action': readiness['next_action'],
        'years': years, 'taxpayer_requests': requests, 'request_count': len(requests),
        'sources': sources, 'missing_source_count': len(missing_sources),
        'evidence_counts': tax_evidence_packet_counts(transactions),
        'limitations': [
            'This brief is a review workpaper, not a filing approval, tax calculation certification, or estimate of tax due.',
            'A filing transcript, payment, or zero account balance does not prove crypto acquisition basis or that reconstructed totals are correct.',
            'Reference-only evidence is not included in this packet. Local paths may not be accessible on the receiving computer; arrange a separate secure handoff.',
            'Professional direction is recorded by the user; Gainz does not verify credentials or independently approve the treatment.',
        ],
    }


def cpa_review_markdown(brief):
    lines = ['# CPA Review Brief', '', f"Status: {brief['status']}", '',
             brief['summary'], '', f"First action: {brief['next_action']}", '',
             '## Year-By-Year Review', '']
    for row in brief['years']:
        facts = row['filing_facts']
        lines.extend([
            f"### {row['year']}: {row['status']}", '',
            f"- Calculation scope: {row['calculation_scope']}",
            f"- Sale transactions: {row['sale_transaction_count']}; sales missing basis: {row['sales_missing_basis_count']}",
            f"- Unsupported quantities: {row['excluded_quantities'] or 'None identified'}",
            f"- Federal filing confirmed: {'Yes' if facts['federal_filing_confirmed'] else 'Not confirmed'}",
            f"- Form 8949 detail present: {'Yes' if facts['form_8949_detail_present'] else 'Not confirmed'}",
            f"- Filed comparison: {row['filed_comparison']}; scope: {row['filed_totals_scope']}",
            f"- Next action: {row['next_action']}", '',
        ])
    if not brief['years']:
        lines.extend(['No tax years are established by the current records. Import sources or assign reviewed evidence; no filing year is inferred here.', ''])
    lines.extend(['## Records To Request Or Investigate', '',
                  f"Open requests: {brief['request_count']}. Decision states do not establish that the underlying record exists.", ''])
    for row in brief['taxpayer_requests']:
        lines.extend([f"- [{row['item_id']}] {row['category']} - {row['asset']} {row['year']}",
                      f"  Question: {row['question']}", f"  Next: {row['next_action']}",
                      f"  Recorded state: {row['decision']}"])
    lines.extend(['', '## Missing Original Source Files', ''])
    lines.extend([f"- {row['source_path']}" for row in brief['sources'] if row['status'] == 'MISSING'] or ['- None identified'])
    evidence = brief['evidence_counts']
    lines.extend(['', '## Evidence Delivery', '',
                  f"Copied tax evidence: {evidence['copied']}; reference-only: {evidence['reference_only']}; missing evidence paths: {evidence['missing']}.",
                  '', '## Review Limits', ''])
    lines.extend(f'- {line}' for line in brief['limitations'])
    return '\n'.join(lines) + '\n'
