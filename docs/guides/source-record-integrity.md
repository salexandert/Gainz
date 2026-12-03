---
layout: default
title: Review source records before reconciling crypto
description: Preserve transfer types, restore excluded source rows, and carry unresolved questions into a private research packet.
---

# Review Source Records Before Reconciliation

Start by checking whether Gainz preserved the events in the files you supplied. A missing taxpayer record and an incorrectly interpreted import need different repairs.

On Import, the receipt counts source rows as imported, intentionally excluded, confirmed duplicates, or unresolved. A conversion can create two transaction records from one source row. If either leg is unexplained, the row stays unresolved. Files Gainz could not check are listed separately.

Retrying an identical CSV keeps the original file. If a corrected export has the same filename but different contents, Gainz stops before importing or replacing anything. Give the corrected copy a distinct filename. Review the earlier source and overlapping rows before counting activity from both exports.

## Transfers With USD Values

A Coinbase Send or Withdrawal stays a transfer even when the source includes a USD value. That value is preserved as a source transfer value; it does not create sale proceeds. A supported sale or conversion uses its event type to identify the disposal.

Gainz shows possible receiving-wallet records using asset, quantity, and timing. A nearby receipt is a candidate for confirmation. Confirm ownership before recording an own-account transfer. If the asset left your ownership, document the actual transaction and what was received.

Incoming records ask where the asset came from and whether earlier acquisition records exist. A missing or zero USD field does not prove a zero acquisition cost.

## Distinct Purchases And Earlier Imports

Different source transaction IDs preserve distinct events, including purchases close together in time. An exact re-import is excluded by identity. Similar quantities and nearby timestamps do not authorize deleting a transaction.

Open **Import → Review data sources and revisions → Check earlier imports / restore source rows** to inspect supported corrections. The preview shows the original source row, asset, quantity, fees, gross value, net value, and proposed transaction type. Applying a correction saves a revision and rebuilds FIFO allocations. Prior revisions remain available through History. Recorded professional treatments are protected from this correction path.

If the retained CSV no longer matches its saved import receipt, Gainz cannot verify that it is repairing the original event. Find the unchanged original and check again. If you have a corrected export instead, import it under a different filename and review possible overlaps; do not overwrite the earlier file.

## Research Without Inventing An Answer

Use **Check source coverage and duplicate events** from source review to reconcile source rows and normalized legs. Each asset shows retained, excluded, pending, and unaccounted-for quantities and USD values. Unknown USD fields are called out. An exclusion receipt accounts for a row; it does not prove the exclusion is correct. The side-by-side event question retains both records until you review the source. Decisions and coverage controls are preserved in `03_manifests/source_controls.json`.

Related warnings for one source event are reviewed together. Saving a research decision records the question and keeps the uncertainty visible. Use **I cannot answer this yet** to continue gathering evidence or prepare a draft research packet while remaining in guided mode.

Choose the target tax year and balance evidence date before entering holdings. If the balance cannot be verified, leave it unknown. Gainz records a task to retrieve dated evidence instead of entering zero. A dated holdings comparison uses imported movements through the selected cutoff. A current-price scenario for a historical balance does not establish that the assets are still owned today.

## Calculation Scope And Evidence

Source interpretation, completeness, and valuation issues take priority over holdings and headline gain totals. A source-repair blocker withholds affected calculations. A supported portion with missing acquisition quantities is identified as incomplete. Asset counts, sale-transaction counts, and lot-link counts measure different things.

Tax Evidence tracks federal filing confirmation, the full return, Form 8949 detail, Schedule D totals, payment evidence, and state evidence separately. A transcript or confirmed filing is stronger evidence than an estimate, but it does not replace missing lot detail. Filed totals may cover all capital assets, including stocks; record their scope and short-/long-term components before comparing them with crypto calculations.

Payment amounts, liability, withholding, refunds, and account balance have different meanings. An IRS account balance of zero is not a crypto-specific tax-payment amount. Keep the supporting document and describe what each amount represents.

In Tax Evidence, choose **Review document facts / assign tax years** for a document. Record each checked fact with its tax year, amount or confirmation, scope, page/line/cell reference, and reviewer name. One document can support several facts and years. These reviewed facts do not automatically replace filed numbers or become crypto tax paid. Corrections retain history; retract an incorrect fact rather than overwriting its trail. A changed source file invalidates the old hash-backed confirmation until reviewed again. Packets include `03_manifests/evidence_field_provenance.json`.

## Saved Receipts And Packets

Wait for the saved receipt after an import, warning decision, or FIFO rebuild. A full rebuild reports its scope, previous and resulting link counts, and saved revision. It preserves applied professional links.

Draft packets retain unresolved questions, grouped warning concerns, source-row receipts, calculation scope, and evidence facts. Reference-only documents are listed by path and are not copied. Select evidence for copying explicitly when the recipient needs the document itself.
