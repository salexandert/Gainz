"""User-reviewed document facts, distinct from inferred file classification."""
import hashlib
import json
import math
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from uuid import uuid4

from app.services.tax_evidence_service import TAX_EVIDENCE_TYPE_CHOICES

DOCUMENT_TYPE_CHOICES = [(value, label) for value, label in TAX_EVIDENCE_TYPE_CHOICES
                         if value not in {'auto', 'zero_confirmation', 'federal_filing_confirmed'}]

FACT_TYPES = {
    'federal_filing_confirmed': 'Federal return filing confirmed',
    'full_return_present': 'Complete filed return present',
    'form_8949_detail_present': 'Form 8949 lot detail present',
    'schedule_d_totals_confirmed': 'Schedule D totals confirmed',
    'filed_proceeds': 'Filed proceeds', 'filed_cost_basis': 'Filed cost basis',
    'filed_gain_loss': 'Filed gain/loss', 'short_term_gain_loss': 'Filed short-term gain/loss',
    'long_term_gain_loss': 'Filed long-term gain/loss',
    'federal_liability': 'Total federal liability (not crypto tax paid)',
    'withholding': 'Withholding', 'federal_remittance': 'Federal remittance',
    'state_remittance': 'State remittance', 'refund': 'Refund',
    'account_balance': 'Account balance (not tax paid)', 'state_evidence_present': 'State filing / settlement evidence',
}
BOOLEAN_FACTS = {'federal_filing_confirmed', 'full_return_present', 'form_8949_detail_present',
                 'schedule_d_totals_confirmed', 'state_evidence_present'}
FACT_EVIDENCE_TYPES = {'federal_filing_confirmed': 'federal_filing_confirmed',
                       'full_return_present': 'filed_return', 'form_8949_detail_present': 'form_8949',
                       'schedule_d_totals_confirmed': 'schedule_d',
                       'state_evidence_present': 'state_evidence', 'federal_remittance': 'payment_receipt',
                       'state_remittance': 'payment_receipt', 'refund': 'payment_receipt'}


@lru_cache(maxsize=64)
def _file_hash(path, modified, size):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def document_hash(record):
    path = Path(record.get('evidence_path') or '')
    try:
        if not path.is_file():
            return ''
        stat = path.stat()
        return _file_hash(str(path), stat.st_mtime_ns, stat.st_size)
    except OSError:
        return ''


def document_facts(record):
    try:
        facts = json.loads(record.get('reviewed_facts_json') or '[]')
    except (ValueError, TypeError):
        return []
    if not isinstance(facts, list):
        return []
    current_hash = document_hash(record)
    output = []
    for fact in facts:
        if not isinstance(fact, dict) or fact.get('field') not in FACT_TYPES:
            continue
        stale = bool(fact.get('source_sha256') and fact['source_sha256'] != current_hash)
        output.append({**fact, 'field_label': FACT_TYPES[fact['field']], 'source_changed': stale,
                       'active': fact.get('state') == 'confirmed' and not stale,
                       'source_label': record.get('evidence_label'), 'evidence_id': record.get('evidence_id')})
    return output


def review_document_detection(transactions, record, year, evidence_type):
    if year not in (None, ''):
        try:
            year = int(year)
        except (TypeError, ValueError):
            raise ValueError('Enter a valid tax year or leave it unassigned.')
        if not 2009 <= year <= 2100:
            raise ValueError('Enter a supported tax year or leave it unassigned.')
    else:
        year = None
    if evidence_type not in dict(DOCUMENT_TYPE_CHOICES):
        raise ValueError('Choose the type of document you checked.')
    sha256 = document_hash(record)
    if not sha256:
        raise ValueError('Restore the original document before confirming its details.')
    previous = transactions.tax_evidence_records
    updated = transactions.set_tax_evidence_record(**{
        **{field: record[field] for field in ('evidence_id', 'evidence_label', 'evidence_path', 'copy_to_packet', 'notes')},
        'year': year, 'evidence_type': evidence_type,
        'detection_reviewed_at': datetime.now().isoformat(timespec='seconds'),
        'detection_source_sha256': sha256,
    })
    try:
        transactions.save(description='Reviewed local document year and type')
    except Exception:
        transactions.tax_evidence_records = previous
        raise
    return updated


def record_document_fact(transactions, evidence_id, year, field, value, scope, source_locator, reviewed_by):
    record = next((row for row in transactions.tax_evidence_records if row['evidence_id'] == evidence_id), None)
    if not record:
        raise ValueError('Choose a document already in the evidence inventory.')
    try:
        year = int(year)
    except (ValueError, TypeError):
        raise ValueError('Choose the tax year supported by this document.')
    if not 2009 <= year <= 2100 or field not in FACT_TYPES:
        raise ValueError('Choose a supported tax year and fact.')
    if not str(scope or '').strip() or not str(source_locator or '').strip() or not str(reviewed_by or '').strip():
        raise ValueError('Record the scope, page/line reference, and who reviewed it.')
    if field in BOOLEAN_FACTS:
        value = True
    else:
        try:
            value = float(value)
        except (TypeError, ValueError):
            raise ValueError('Enter the documented amount; leave unknown amounts unrecorded.')
        if not math.isfinite(value):
            raise ValueError('Enter a finite documented amount.')
    facts = document_facts(record)
    for fact in facts:
        if (fact['active'] and fact['year'] == year and fact['field'] == field and fact['value'] == value
                and fact['scope'] == scope.strip() and fact['source_locator'] == source_locator.strip()
                and fact['reviewed_by'] == reviewed_by.strip()):
            return fact
    for fact in facts:
        if fact['year'] == year and fact['field'] == field and fact['active']:
            fact['state'] = 'superseded'
    fact = {'fact_id': str(uuid4()), 'year': year, 'field': field, 'value': value,
            'scope': scope.strip(), 'source_locator': source_locator.strip(), 'reviewed_by': reviewed_by.strip(),
            'reviewed_at': datetime.now().isoformat(timespec='seconds'), 'state': 'confirmed',
            'source_sha256': document_hash(record)}
    facts.append(fact)
    previous = record.get('reviewed_facts_json', '')
    record['reviewed_facts_json'] = json.dumps(facts)
    try:
        transactions.save(description=f'Recorded document-supported {year} {FACT_TYPES[field]}')
    except Exception:
        record['reviewed_facts_json'] = previous
        raise
    return fact


def retract_document_fact(transactions, evidence_id, fact_id, reason, reviewed_by):
    record = next((row for row in transactions.tax_evidence_records if row['evidence_id'] == evidence_id), None)
    if not record or not str(reason or '').strip() or not str(reviewed_by or '').strip():
        raise ValueError('Record who is retracting the fact and why. History is retained.')
    facts = document_facts(record)
    fact = next((item for item in facts if item.get('fact_id') == fact_id and item.get('state') == 'confirmed'), None)
    if fact is None:
        raise ValueError('Choose a current fact to retract.')
    fact.update(state='retracted', retraction_reason=reason.strip(), retracted_by=reviewed_by.strip(),
                retracted_at=datetime.now().isoformat(timespec='seconds'))
    previous = record.get('reviewed_facts_json', '')
    record['reviewed_facts_json'] = json.dumps(facts)
    try:
        transactions.save(description='Retracted reviewed evidence fact; history retained')
    except Exception:
        record['reviewed_facts_json'] = previous
        raise
